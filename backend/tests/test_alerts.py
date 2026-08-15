"""Alerts and retention tests — FS-601…604, FS-904/905.

The properties under test are the ones that decide whether a degraded system looks
degraded:

* one row per condition *episode* — neither a flood nor a swallowed second outage;
* severity from the catalogue, never from the caller;
* a partial clip is labelled partial (BR-19), and a missing clip is recorded as
  missing rather than left to be inferred from a null column;
* purge runs before the storage threshold is judged (FS-905);
* first/final images and upload media are never auto-deleted;
* counting is never in the set of things a full disk stops.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.models import Alert, Camera, LoadingArea, MediaAsset, SessionRow
from app.services.alerts import CATALOGUE, AlertService, spec_for
from app.services.retention import (
    EXPIRABLE_KINDS,
    PROTECTED_KINDS,
    purge_expired,
    run_once,
    storage_verdict,
    unreviewed_count,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    from app.core.db import make_session_factory

    return make_session_factory(engine)


@pytest.fixture()
def seeded(factory: Any) -> tuple[int, int]:
    """A camera and a session to hang alerts on."""
    with factory() as db:
        area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"Cam {uuid4().hex[:6]}",
            area_id=area.id,
            stream_url="rtsp://fixture/1",
            is_primary=True,
            status="OK",
        )
        db.add(camera)
        db.flush()
        session = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 1",
            status="ACTIVE",
            started_at=datetime(2026, 8, 14, 9, 0, tzinfo=UTC),
        )
        db.add(session)
        db.commit()
        return camera.id, session.id


class Spy:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def publish(self, channel: str, message: bytes | str) -> object:
        self.messages.append((channel, message if isinstance(message, str) else message.decode()))
        return None


# ── Catalogue ──────────────────────────────────────────────────────────────


class TestCatalogue:
    def test_every_fs601_code_is_present(self) -> None:
        assert set(CATALOGUE) == {
            "UNCERTAIN_CROSSING",
            "UNCERTAIN_EXIT",
            "UNCERTAIN_ASSIGNMENT",
            "UNCERTAIN_HANDOVER",
            "CAMERA_OFFLINE",
            "POOR_VIEW",
            "MISSING_VIDEO",
            "BELOW_FLOOR",
            "STORAGE",
            "SYSTEM",
        }

    def test_the_red_codes_are_exactly_the_fsd_s_red_codes(self) -> None:
        red = {code for code, spec in CATALOGUE.items() if spec.severity == "red"}
        assert red == {"CAMERA_OFFLINE", "MISSING_VIDEO", "STORAGE", "SYSTEM"}

    def test_banner_text_matches_the_fsd_verbatim(self) -> None:
        assert CATALOGUE["CAMERA_OFFLINE"].banner == "Camera Offline — Sack Count May Be Incomplete"
        assert (
            CATALOGUE["POOR_VIEW"].banner == "Poor Camera View — Counting Accuracy May Be Affected"
        )
        assert CATALOGUE["MISSING_VIDEO"].banner == "Unverified / Missing Video"
        assert CATALOGUE["UNCERTAIN_CROSSING"].banner == "Attention / Possible Counting Issue"

    def test_only_the_uncertainty_codes_carry_clips(self) -> None:
        """FS-601's Evidence column. A code with no clip must not be reported as
        'clip missing' — there was never going to be one."""
        clip_codes = {code for code, spec in CATALOGUE.items() if spec.clip}
        assert clip_codes == {
            "UNCERTAIN_CROSSING",
            "UNCERTAIN_EXIT",
            "UNCERTAIN_ASSIGNMENT",
            "UNCERTAIN_HANDOVER",
        }

    def test_an_unknown_code_is_refused_not_defaulted(self) -> None:
        # Defaulting to orange would render a red condition as a soft warning.
        with pytest.raises(ValueError, match="not in the FS-601 catalogue"):
            spec_for("CAMERA_ON_FIRE")


# ── Episodes ───────────────────────────────────────────────────────────────


class TestEpisodes:
    def test_a_persistent_condition_writes_one_row(self, factory: Any, seeded: Any) -> None:
        camera_id, _ = seeded
        service = AlertService(factory)
        first = service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        for _ in range(50):
            service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        with factory() as db:
            rows = (
                db.execute(
                    sa.select(Alert).where(
                        Alert.camera_id == camera_id, Alert.code == "CAMERA_OFFLINE"
                    )
                )
                .scalars()
                .all()
            )
        assert len(rows) == 1
        assert rows[0].id == first.id

    def test_a_second_episode_opens_a_new_row(self, factory: Any, seeded: Any) -> None:
        """The second outage of the day must not be swallowed by the first."""
        camera_id, _ = seeded
        service = AlertService(factory)
        first = service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        service.close_alert("CAMERA_OFFLINE", camera_id=camera_id)
        second = service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        assert second.id != first.id

    def test_two_cameras_do_not_share_an_episode(self, factory: Any, seeded: Any) -> None:
        camera_id, _ = seeded
        with factory() as db:
            other = Camera(
                name=f"Cam {uuid4().hex[:6]}",
                area_id=db.get(Camera, camera_id).area_id,
                stream_url="rtsp://fixture/2",
                is_primary=False,
                status="OK",
            )
            db.add(other)
            db.commit()
            other_id = other.id
        service = AlertService(factory)
        a = service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        b = service.open_alert("CAMERA_OFFLINE", camera_id=other_id)
        assert a.id != b.id

    def test_closing_does_not_mark_reviewed(self, factory: Any, seeded: Any) -> None:
        """A condition ending is not a person having looked at it (FS-604)."""
        camera_id, _ = seeded
        service = AlertService(factory)
        service.open_alert("POOR_VIEW", camera_id=camera_id)
        closed = service.close_alert("POOR_VIEW", camera_id=camera_id)
        assert closed is not None
        assert closed.ended_at is not None
        assert closed.reviewed_at is None
        with factory() as db:
            assert unreviewed_count(db) >= 1

    def test_closing_an_unopened_condition_is_a_no_op(self, factory: Any, seeded: Any) -> None:
        camera_id, _ = seeded
        assert AlertService(factory).close_alert("POOR_VIEW", camera_id=camera_id) is None

    def test_a_backwards_clock_cannot_store_a_negative_duration(
        self, factory: Any, seeded: Any
    ) -> None:
        camera_id, _ = seeded
        service = AlertService(factory)
        start = datetime(2026, 8, 14, 12, 0, tzinfo=UTC)
        service.open_alert("POOR_VIEW", camera_id=camera_id, at=start)
        closed = service.close_alert(
            "POOR_VIEW", camera_id=camera_id, at=start - timedelta(minutes=5)
        )
        assert closed is not None
        assert closed.ended_at >= closed.started_at

    def test_severity_comes_from_the_catalogue(self, factory: Any, seeded: Any) -> None:
        camera_id, _ = seeded
        row = AlertService(factory).open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        assert row.severity == "red"

    def test_each_unverified_window_gets_its_own_episode(self, factory: Any, seeded: Any) -> None:
        """FS-1103: *each* gap enters the review queue.

        MISSING_VIDEO is the one code nothing closes on its own, so without an
        explicit close the second unwatched window folds into the first row: no new
        alert, no push, no queue entry, and the surviving message still names the
        first window's times. A session interrupted three times would show one.
        """
        from app.models import Gap
        from app.services.recovery import catch_up_gap

        camera_id, session_id = seeded
        service = AlertService(factory)
        windows = [
            (
                datetime(2026, 8, 14, 10, 0, tzinfo=UTC),
                datetime(2026, 8, 14, 10, 0, 40, tzinfo=UTC),
            ),
            (
                datetime(2026, 8, 14, 11, 0, tzinfo=UTC),
                datetime(2026, 8, 14, 11, 0, 40, tzinfo=UTC),
            ),
        ]
        gap_ids = []
        with factory() as db:
            for start, end in windows:
                gap = Gap(
                    camera_id=camera_id,
                    session_id=session_id,
                    started_at=start,
                    ended_at=end,
                    status="PENDING",
                )
                db.add(gap)
                db.flush()
                gap_ids.append(gap.id)
            db.commit()

        class NoSink:
            commits_events = True

            def commit(self, draft: Any) -> Any:  # pragma: no cover - never reached
                raise AssertionError("no events to commit")

        for gap_id in gap_ids:
            catch_up_gap(
                factory, gap_id, footage=None, analyser=None, sink=NoSink(), alert_service=service
            )

        with factory() as db:
            rows = (
                db.execute(
                    sa.select(Alert)
                    .where(Alert.code == "MISSING_VIDEO", Alert.session_id == session_id)
                    .order_by(Alert.started_at)
                )
                .scalars()
                .all()
            )
        assert len(rows) == 2, "one alert per unwatched window"
        # And both are in the FS-604 queue, which is what an operator works from.
        assert all(row.reviewed_at is None for row in rows)
        assert "11:00:00" in rows[1].message, "the second names its OWN window"

    def test_active_lists_only_open_alerts(self, factory: Any, seeded: Any) -> None:
        camera_id, session_id = seeded
        service = AlertService(factory)
        service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        service.open_alert("POOR_VIEW", camera_id=camera_id)
        service.close_alert("POOR_VIEW", camera_id=camera_id)
        codes = {row.code for row in service.active(camera_id=camera_id)}
        assert codes == {"CAMERA_OFFLINE"}

    def test_opening_publishes_for_the_banner_strip(self, factory: Any, seeded: Any) -> None:
        camera_id, _ = seeded
        spy = Spy()
        AlertService(factory, spy).open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        assert spy.messages, "the banner strip is driven by this publish"
        channel, payload = spy.messages[0]
        assert channel == "ws:alerts"
        assert '"severity": "red"' in payload

    def test_a_publish_failure_does_not_lose_the_alert(self, factory: Any, seeded: Any) -> None:
        class Broken:
            def publish(self, channel: str, message: bytes | str) -> object:
                raise RuntimeError("redis down")

        camera_id, _ = seeded
        row = AlertService(factory, Broken()).open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        with factory() as db:
            assert db.get(Alert, row.id) is not None


# ── Evidence ───────────────────────────────────────────────────────────────


class FakeClips:
    def __init__(self, result: tuple[Path, float] | None, *, boom: bool = False) -> None:
        self.result = result
        self.boom = boom
        self.calls: list[tuple[int, float]] = []

    def clip_for(
        self, camera_id: int, trigger_ts: float, *, pre_s: float, post_s: float
    ) -> tuple[Path, float] | None:
        self.calls.append((camera_id, trigger_ts))
        if self.boom:
            raise RuntimeError("ffmpeg exploded")
        return self.result


class TestEvidence:
    def _service(self, factory: Any, clips: Any, tmp_path: Path) -> AlertService:
        return AlertService(factory, clip_source=clips, media_root=tmp_path)

    def test_a_complete_clip_is_linked_and_labelled_complete(
        self, factory: Any, seeded: Any, tmp_path: Path
    ) -> None:
        camera_id, session_id = seeded
        clip = tmp_path / "clip.mp4"
        clip.write_bytes(b"x" * 4096)
        service = self._service(factory, FakeClips((clip, 1.0)), tmp_path)
        alert = service.open_alert("UNCERTAIN_CROSSING", session_id=session_id, camera_id=camera_id)

        asset = service.attach_evidence(alert.id, 1_770_000_000.0)

        assert asset is not None and asset.kind == "CLIP"
        with factory() as db:
            row = db.get(Alert, alert.id)
            assert row.evidence_asset_id == asset.id
            assert row.extra["clip"] == "complete"
            stored = db.get(MediaAsset, asset.id)
            assert stored.size_bytes == 4096
            assert stored.session_id == session_id
            assert stored.retention_until is not None  # FS-904: clips do expire

    def test_a_partial_clip_says_it_is_partial(
        self, factory: Any, seeded: Any, tmp_path: Path
    ) -> None:
        """BR-19: a 40%-covered clip that looks complete makes a reviewer conclude
        the sack never crossed, when the frames showing it were never recorded."""
        camera_id, session_id = seeded
        clip = tmp_path / "partial.mp4"
        clip.write_bytes(b"y" * 128)
        service = self._service(factory, FakeClips((clip, 0.42)), tmp_path)
        alert = service.open_alert("UNCERTAIN_EXIT", session_id=session_id, camera_id=camera_id)

        service.attach_evidence(alert.id, 1_770_000_000.0)

        with factory() as db:
            extra = db.get(Alert, alert.id).extra
        assert extra["clip"] == "partial"
        assert extra["clip_coverage"] == pytest.approx(0.42)

    def test_an_unavailable_clip_is_recorded_as_unavailable(
        self, factory: Any, seeded: Any, tmp_path: Path
    ) -> None:
        camera_id, session_id = seeded
        service = self._service(factory, FakeClips(None), tmp_path)
        alert = service.open_alert("UNCERTAIN_CROSSING", session_id=session_id, camera_id=camera_id)

        assert service.attach_evidence(alert.id, 1_770_000_000.0) is None

        with factory() as db:
            row = db.get(Alert, alert.id)
            assert row.evidence_asset_id is None
            # Written down, not left to be inferred from a null column.
            assert row.extra["clip"] == "unavailable"

    def test_a_cutter_crash_keeps_the_alert_and_records_the_failure(
        self, factory: Any, seeded: Any, tmp_path: Path
    ) -> None:
        camera_id, session_id = seeded
        service = self._service(factory, FakeClips(None, boom=True), tmp_path)
        alert = service.open_alert("UNCERTAIN_CROSSING", session_id=session_id, camera_id=camera_id)

        assert service.attach_evidence(alert.id, 1_770_000_000.0) is None

        with factory() as db:
            row = db.get(Alert, alert.id)
            assert row is not None, "an evidence failure must never lose the alert"
            assert row.extra["clip"] == "failed"
            assert "ffmpeg exploded" in row.extra["reason"]

    def test_a_clipless_code_does_not_ask_for_a_clip(
        self, factory: Any, seeded: Any, tmp_path: Path
    ) -> None:
        """CAMERA_OFFLINE has no footage by definition; asking would be pointless
        and recording 'clip unavailable' on it would be noise."""
        camera_id, _ = seeded
        clips = FakeClips(None)
        service = self._service(factory, clips, tmp_path)
        alert = service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)

        assert service.attach_evidence(alert.id, 1_770_000_000.0) is None
        assert clips.calls == []

    def test_an_uncertainty_alert_is_opened_closed_and_evidenced_at_once(
        self, factory: Any, seeded: Any, tmp_path: Path
    ) -> None:
        camera_id, session_id = seeded
        clip = tmp_path / "u.mp4"
        clip.write_bytes(b"z" * 64)
        service = self._service(factory, FakeClips((clip, 1.0)), tmp_path)

        row = service.raise_uncertainty(
            "UNCERTAIN_ASSIGNMENT",
            session_id=session_id,
            camera_id=camera_id,
            message="tie-break used between Vehicle 1 and Vehicle 2",
            trigger_ts=1_770_000_000.0,
        )

        with factory() as db:
            stored = db.get(Alert, row.id)
            # Closed immediately: a moment that has passed must not pin a banner.
            assert stored.ended_at is not None
            assert stored.evidence_asset_id is not None
            # Still unreviewed — nothing auto-expires from the queue (FS-604).
            assert stored.reviewed_at is None


# ── Retention ──────────────────────────────────────────────────────────────


class TestRetention:
    def _asset(self, factory: Any, kind: str, path: Path, *, retention: datetime | None) -> int:
        with factory() as db:
            asset = MediaAsset(
                kind=kind,
                path=str(path),
                size_bytes=path.stat().st_size if path.is_file() else 0,
                retention_until=retention,
            )
            db.add(asset)
            db.commit()
            return asset.id

    def test_an_expired_clip_is_deleted_from_disk_and_database(
        self, factory: Any, tmp_path: Path
    ) -> None:
        clip = tmp_path / "old.mp4"
        clip.write_bytes(b"a" * 1024)
        asset_id = self._asset(factory, "CLIP", clip, retention=datetime(2020, 1, 1, tzinfo=UTC))

        report = purge_expired(factory)

        assert report.deleted >= 1
        assert not clip.exists()
        with factory() as db:
            assert db.get(MediaAsset, asset_id) is None

    def test_an_unexpired_clip_is_left_alone(self, factory: Any, tmp_path: Path) -> None:
        clip = tmp_path / "fresh.mp4"
        clip.write_bytes(b"b" * 512)
        asset_id = self._asset(
            factory, "CLIP", clip, retention=datetime.now(UTC) + timedelta(days=30)
        )

        purge_expired(factory)

        assert clip.exists()
        with factory() as db:
            assert db.get(MediaAsset, asset_id) is not None

    @pytest.mark.parametrize("kind", sorted(PROTECTED_KINDS))
    def test_protected_kinds_survive_even_with_a_past_retention_date(
        self, factory: Any, tmp_path: Path, kind: str
    ) -> None:
        """A retention date on a first/final image or an upload is a bug upstream,
        not an instruction. FS-904 and FS-808."""
        path = tmp_path / f"{kind.lower()}.bin"
        path.write_bytes(b"c" * 256)
        asset_id = self._asset(factory, kind, path, retention=datetime(2020, 1, 1, tzinfo=UTC))

        report = purge_expired(factory)

        assert path.exists(), f"{kind} must never be auto-deleted"
        assert report.skipped_protected >= 1
        with factory() as db:
            assert db.get(MediaAsset, asset_id) is not None

    def test_a_null_retention_never_expires(self, factory: Any, tmp_path: Path) -> None:
        clip = tmp_path / "keep.mp4"
        clip.write_bytes(b"d" * 128)
        self._asset(factory, "CLIP", clip, retention=None)
        purge_expired(factory)
        assert clip.exists()

    def test_a_row_whose_file_is_already_gone_is_still_cleaned_up(
        self, factory: Any, tmp_path: Path
    ) -> None:
        ghost = tmp_path / "ghost.mp4"
        ghost.write_bytes(b"e")
        asset_id = self._asset(factory, "CLIP", ghost, retention=datetime(2020, 1, 1, tzinfo=UTC))
        ghost.unlink()

        report = purge_expired(factory)

        assert report.missing_on_disk >= 1
        with factory() as db:
            assert db.get(MediaAsset, asset_id) is None

    def test_an_unlink_failure_keeps_the_row_for_a_retry(
        self, factory: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Dropping the row would leave a file nothing knows about — space that can
        never be reclaimed."""
        clip = tmp_path / "locked.mp4"
        clip.write_bytes(b"f" * 64)
        asset_id = self._asset(factory, "CLIP", clip, retention=datetime(2020, 1, 1, tzinfo=UTC))

        def boom(self: Path) -> None:
            raise OSError("read-only file system")

        monkeypatch.setattr(Path, "unlink", boom)
        report = purge_expired(factory)

        assert report.errors >= 1
        with factory() as db:
            assert db.get(MediaAsset, asset_id) is not None

    def test_expirable_and_protected_kinds_do_not_overlap(self) -> None:
        assert EXPIRABLE_KINDS.isdisjoint(PROTECTED_KINDS)


class TestStorageGuard:
    def test_levels_map_to_the_fs905_thresholds(self, tmp_path: Path) -> None:
        import shutil as sh

        def usage(pct: float):
            total = 1000
            return sh._ntuple_diskusage(
                total, int(total * pct / 100), total - int(total * pct / 100)
            )  # type: ignore[attr-defined]

        cases = {50.0: "OK", 80.0: "WARN", 85.0: "WARN", 90.0: "ALERT", 94.9: "ALERT", 95.0: "STOP"}
        for pct, expected in cases.items():
            original = sh.disk_usage
            try:
                sh.disk_usage = lambda _p, _pct=pct: usage(_pct)  # type: ignore[assignment]
                assert storage_verdict(tmp_path).level == expected, f"{pct}% -> {expected}"
            finally:
                sh.disk_usage = original  # type: ignore[assignment]

    def test_only_the_stop_level_refuses_new_media(self, tmp_path: Path) -> None:
        import shutil as sh

        original = sh.disk_usage
        try:
            sh.disk_usage = lambda _p: sh._ntuple_diskusage(1000, 970, 30)  # type: ignore[assignment,attr-defined]
            verdict = storage_verdict(tmp_path)
        finally:
            sh.disk_usage = original  # type: ignore[assignment]
        assert verdict.level == "STOP"
        assert verdict.stop_recording and verdict.stop_uploads
        # FS-905 is explicit: counting always continues. The verdict has no field
        # that could stop it, and the message says so to the operator.
        assert "Counting continues" in verdict.message
        assert not hasattr(verdict, "stop_counting")

    def test_purge_runs_before_the_threshold_is_judged(self, factory: Any, tmp_path: Path) -> None:
        """FS-905's ordering. A disk at 96% with expired clips on it needs the clips
        deleted, not recording stopped."""
        order: list[str] = []
        clip = tmp_path / "expired.mp4"
        clip.write_bytes(b"g" * 32)
        with factory() as db:
            db.add(
                MediaAsset(
                    kind="CLIP",
                    path=str(clip),
                    size_bytes=32,
                    retention_until=datetime(2020, 1, 1, tzinfo=UTC),
                )
            )
            db.commit()

        import shutil as sh

        original = sh.disk_usage

        def watched(path: str):
            order.append("measured")
            return original(path)

        try:
            sh.disk_usage = watched  # type: ignore[assignment]
            # The unlink is what proves the purge happened first.
            assert clip.exists()
            report, verdict = run_once(factory, tmp_path)
        finally:
            sh.disk_usage = original  # type: ignore[assignment]

        assert report.deleted >= 1
        assert not clip.exists()
        assert order == ["measured"], "measured exactly once, after the purge"
        assert verdict.level in ("OK", "WARN", "ALERT", "STOP")

    def test_a_storage_alert_is_raised_and_cleared_by_level(
        self, factory: Any, tmp_path: Path
    ) -> None:
        import shutil as sh

        service = AlertService(factory)
        original = sh.disk_usage
        try:
            sh.disk_usage = lambda _p: sh._ntuple_diskusage(1000, 960, 40)  # type: ignore[assignment,attr-defined]
            run_once(factory, tmp_path, alert_service=service)
            assert any(row.code == "STORAGE" for row in service.active())

            sh.disk_usage = lambda _p: sh._ntuple_diskusage(1000, 100, 900)  # type: ignore[assignment,attr-defined]
            run_once(factory, tmp_path, alert_service=service)
            assert not any(row.code == "STORAGE" for row in service.active())
        finally:
            sh.disk_usage = original  # type: ignore[assignment]


class TestMessagesStayCurrent:
    """A folded alert keeps one row; it must not keep stale text.

    The disk filling is one STORAGE episode from 81% to 96%, so folding is right.
    But "storage at 90%, recording will stop at 95%" and "storage at 95%, recording
    and uploads have STOPPED" are different facts, and the second is the only one
    with a consequence an operator can act on. Silently keeping the first meant the
    level that actually does something was never announced.
    """

    def test_a_worsening_condition_updates_the_text_without_a_new_row(self, factory: Any) -> None:
        service = AlertService(factory, Spy())
        first = service.open_alert("STORAGE", message="Storage 90% full — free space urgently.")
        second = service.open_alert(
            "STORAGE",
            message="Storage 96% full — new recording and uploads are stopped.",
        )

        assert second.id == first.id, "still one episode"
        with factory() as db:
            # By id: the engine is module-scoped and earlier tests leave STORAGE rows.
            row = db.get(Alert, first.id)
            assert "stopped" in row.message
            assert row.ended_at is None, "the disk is still full"

    def test_an_unchanged_message_writes_nothing(self, factory: Any) -> None:
        """Called every tick of a four-hour outage; it must not churn the row."""
        publisher = Spy()
        service = AlertService(factory, publisher)
        service.open_alert("CAMERA_OFFLINE", camera_id=1, message="Camera Offline")
        before = len(publisher.messages)
        service.open_alert("CAMERA_OFFLINE", camera_id=1, message="Camera Offline")
        assert len(publisher.messages) == before


class TestPointInTimeAlertsDoNotPinBanners:
    def test_the_catalogue_says_which_codes_last(self) -> None:
        """The banner strip renders `ended_at IS NULL`, so this is what keeps it usable."""
        lasting = {code for code, spec in CATALOGUE.items() if spec.lasting}
        assert lasting == {"CAMERA_OFFLINE", "POOR_VIEW", "BELOW_FLOOR", "STORAGE"}
        # MISSING_VIDEO names a window that has already ended by the time it is
        # written; leaving it open pinned a red banner nothing could ever clear.
        assert CATALOGUE["MISSING_VIDEO"].lasting is False
        assert CATALOGUE["SYSTEM"].lasting is False
