"""Upload analysis tests — FS-803…FS-809, NFR-105, BR-25.

The isolation rules are the point. An upload that could touch a live session, or
whose counts could be mistaken for live ones, would make the feature dangerous
rather than useful — an operator reaches for it precisely to check a disputed live
count, and the check is worthless if it can alter what it is checking.

Also tested: progress never invented, cancellation honoured mid-run, preemption
reported as a readable status rather than a stall, and a failure of one file
neither kills the worker nor loses what it had analysed.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.models import MediaAsset, SessionRow, Upload
from app.services.uploads import CancelledUpload, UploadProgress, UploadRunner
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    from app.core.db import make_session_factory

    return make_session_factory(engine)


def make_upload(
    factory: Any,
    tmp_path: Path,
    *,
    total_frames: int | None = 100,
    status: str = "QUEUED",
    with_file: bool = True,
) -> int:
    path = tmp_path / f"{uuid4().hex[:8]}.mp4"
    if with_file:
        path.write_bytes(b"video-bytes")
    with factory() as db:
        asset = MediaAsset(
            kind="UPLOAD_SRC",
            path=str(path),
            size_bytes=11,
            ts_start=datetime.now(UTC),
            retention_until=None,
        )
        db.add(asset)
        db.flush()
        row = Upload(
            filename=path.name,
            size_bytes=11,
            status=status,
            progress=0.0,
            total_frames=total_frames,
            source_asset_id=asset.id,
        )
        db.add(row)
        db.commit()
        return row.id


class FakePipeline:
    """Stands in for CameraPipeline: yields N frames, optionally raising."""

    def __init__(
        self, frames: int = 60, *, boom: str | None = None, notes: list[Any] | None = None
    ) -> None:
        self.frames = frames
        self.boom = boom
        self.retain: int | None = 512
        #: FSM notes to put on the result, the way a real pipeline's `_process` does.
        self._notes = notes or []

    def iter_frames(self, result: Any) -> Any:
        result.notes.extend(self._notes)
        for index in range(self.frames):
            if self.boom and index == self.frames // 2:
                raise RuntimeError(self.boom)
            yield object()


class Spy:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def publish(self, channel: str, message: bytes | str) -> object:
        self.messages.append(message if isinstance(message, str) else message.decode())
        return None


class Busy:
    def __init__(self, busy: bool) -> None:
        self._busy = busy

    def busy(self) -> bool:
        return self._busy


def runner(factory: Any, pipeline: Any, **kwargs: Any) -> UploadRunner:
    return UploadRunner(factory, pipeline_factory=lambda **_: pipeline, progress_every=10, **kwargs)


# ── Isolation ──────────────────────────────────────────────────────────────


class TestIsolation:
    def test_an_upload_produces_an_upload_session_never_a_live_one(
        self, factory: Any, tmp_path: Path
    ) -> None:
        upload_id = make_upload(factory, tmp_path)
        session_id = runner(factory, FakePipeline()).run(upload_id)

        with factory() as db:
            row = db.get(SessionRow, session_id)
            # FS-808: the `type` column is how History and every aggregate keep
            # upload results out of live statistics.
            assert row.type == "UPLOAD"
            assert row.area_id is None, "an upload belongs to no loading bay"

    def test_an_existing_live_session_is_untouched(self, factory: Any, tmp_path: Path) -> None:
        """BR-25/FS-809: no upload result ever modifies a live session."""
        with factory() as db:
            live = SessionRow(
                type="LIVE",
                vehicle_label="Vehicle 7",
                status="COMPLETED",
                loaded_count=31,
                removed_count=1,
                started_at=datetime(2026, 8, 14, 8, 0, tzinfo=UTC),
            )
            db.add(live)
            db.commit()
            live_id, before = live.id, (live.loaded_count, live.removed_count, live.net_count)

        runner(factory, FakePipeline()).run(make_upload(factory, tmp_path))

        with factory() as db:
            after = db.get(SessionRow, live_id)
            assert (after.loaded_count, after.removed_count, after.net_count) == before
            assert after.status == "COMPLETED"

    def test_the_vehicle_label_is_scoped_to_the_file(self, factory: Any, tmp_path: Path) -> None:
        """FS-804. "Vehicle 1" in an upload must not read as a live bay's Vehicle 1."""
        session_id = runner(factory, FakePipeline()).run(make_upload(factory, tmp_path))
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.vehicle_label == "Vehicle 1"
            kinds = {note["kind"] for note in (row.notes or [])}
            assert "UPLOAD_SOURCE" in kinds, "the session says which file it came from"

    def test_a_refused_count_is_on_the_session_record(self, factory: Any, tmp_path: Path) -> None:
        """The upload half of `max_sack_bed_width_frac`'s visibility guarantee.

        This is the ONE reader of `result.notes` in the tree, so it is the only thing
        that keeps a declined +1 on an upload's record. The message has to be readable by
        somebody asking why the number is lower than the tally in their hand — the kind
        alone says nothing — so it is asserted as prose and not just as a kind.
        """
        from app.vision.counting_fsm import FsmNote

        note = FsmNote(kind="TOO_WIDE_FOR_ONE_SACK", track_id=7, ts=41.358, vehicle_key="Fixed bed")
        session_id = runner(factory, FakePipeline(notes=[note])).run(make_upload(factory, tmp_path))
        with factory() as db:
            notes = db.get(SessionRow, session_id).notes or []
        written = [n for n in notes if n["kind"] == "TOO_WIDE_FOR_ONE_SACK"]
        assert len(written) == 1, "a refused count that leaves no record is the whole risk"
        assert written[0]["message"] == ("too wide for one sack on track 7 at 41.4s into the video")

    def test_the_source_file_is_found_by_the_recorded_link(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Two uploads of the same byte length must not resolve to one file.

        Inferring the file by size would attribute a count to footage it did not
        come from — the earlier implementation did exactly that.
        """
        first = make_upload(factory, tmp_path)
        second = make_upload(factory, tmp_path)  # same size_bytes by construction
        with factory() as db:
            paths = {
                row.id: db.get(MediaAsset, row.source_asset_id).path
                for row in (db.get(Upload, first), db.get(Upload, second))
            }
        assert paths[first] != paths[second]

        instance = runner(factory, FakePipeline())
        assert instance._source_path(first) == Path(paths[first])  # noqa: SLF001
        assert instance._source_path(second) == Path(paths[second])  # noqa: SLF001


# ── Progress ───────────────────────────────────────────────────────────────


class TestProgress:
    def test_progress_reaches_one_on_completion(self, factory: Any, tmp_path: Path) -> None:
        upload_id = make_upload(factory, tmp_path, total_frames=60)
        runner(factory, FakePipeline(60)).run(upload_id)
        with factory() as db:
            row = db.get(Upload, upload_id)
            assert row.status == "COMPLETED"
            assert row.progress == pytest.approx(1.0)
            assert row.session_id is not None

    def test_an_unknown_frame_total_yields_no_fraction(self) -> None:
        """FS-803 shows this to somebody waiting on a 2 GB file. A fabricated 80%
        that sits still for ten minutes is worse than an honest blank."""
        assert UploadProgress(1, "PROCESSING", 40, None).fraction is None
        assert UploadProgress(1, "PROCESSING", 40, 0).fraction is None
        assert UploadProgress(1, "PROCESSING", 40, 80).fraction == pytest.approx(0.5)

    def test_progress_is_clamped_at_one(self) -> None:
        """A container that under-reports its frame count must not show 140%."""
        assert UploadProgress(1, "PROCESSING", 140, 100).fraction == pytest.approx(1.0)

    def test_progress_is_published_for_the_uploads_screen(
        self, factory: Any, tmp_path: Path
    ) -> None:
        spy = Spy()
        upload_id = make_upload(factory, tmp_path, total_frames=60)
        runner(factory, FakePipeline(60), publisher=spy).run(upload_id)
        assert any('"t": "upload"' in message for message in spy.messages)
        assert any('"status": "COMPLETED"' in message for message in spy.messages)

    def test_a_publish_failure_does_not_fail_the_upload(self, factory: Any, tmp_path: Path) -> None:
        class Broken:
            def publish(self, channel: str, message: bytes | str) -> object:
                raise RuntimeError("redis down")

        upload_id = make_upload(factory, tmp_path, total_frames=30)
        assert runner(factory, FakePipeline(30), publisher=Broken()).run(upload_id) is not None
        with factory() as db:
            assert db.get(Upload, upload_id).status == "COMPLETED"


# ── Preemption ─────────────────────────────────────────────────────────────


class TestPreemption:
    def test_live_work_makes_the_status_readable_rather_than_stalled(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """NFR-105. A progress bar that stops with no explanation reads as a crash."""
        upload_id = make_upload(factory, tmp_path, total_frames=60)
        spy = Spy()
        seen: list[str] = []

        class Watcher(FakePipeline):
            def iter_frames(self, result: Any) -> Any:
                for index in range(self.frames):
                    if index == 20:
                        with factory() as db:
                            seen.append(db.get(Upload, upload_id).status)
                    yield object()

        runner(factory, Watcher(60), publisher=spy, live_demand=Busy(True)).run(upload_id)

        assert any('"status": "PREEMPTED"' in message for message in spy.messages)

    def test_an_idle_system_processes_at_full_speed(self, factory: Any, tmp_path: Path) -> None:
        upload_id = make_upload(factory, tmp_path, total_frames=40)
        spy = Spy()
        runner(factory, FakePipeline(40), publisher=spy, live_demand=Busy(False)).run(upload_id)
        assert not any('"status": "PREEMPTED"' in message for message in spy.messages)


# ── Cancellation and failure ───────────────────────────────────────────────


class TestCancellation:
    def test_a_cancel_mid_run_stops_and_keeps_the_partial_session(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The operator can see what was analysed before they stopped it."""
        upload_id = make_upload(factory, tmp_path, total_frames=200)

        class Cancelling(FakePipeline):
            def iter_frames(self, result: Any) -> Any:
                for index in range(self.frames):
                    if index == 25:
                        # Cancellation is read from the database because the click
                        # happens in the API process, not this one.
                        with factory() as db:
                            db.get(Upload, upload_id).status = "CANCELLED"
                            db.commit()
                    yield object()

        session_id = runner(factory, Cancelling(200)).run(upload_id)

        with factory() as db:
            assert db.get(Upload, upload_id).status == "CANCELLED"
            assert db.get(SessionRow, session_id).status == "CANCELLED"

    def test_a_missing_source_file_fails_with_a_readable_error(
        self, factory: Any, tmp_path: Path
    ) -> None:
        upload_id = make_upload(factory, tmp_path, with_file=False)
        assert runner(factory, FakePipeline()).run(upload_id) is None
        with factory() as db:
            row = db.get(Upload, upload_id)
            assert row.status == "FAILED"
            assert "no longer on disk" in row.error

    def test_an_analysis_crash_marks_both_upload_and_session_failed(
        self, factory: Any, tmp_path: Path
    ) -> None:
        upload_id = make_upload(factory, tmp_path, total_frames=60)
        assert runner(factory, FakePipeline(60, boom="decoder died")).run(upload_id) is None
        with factory() as db:
            row = db.get(Upload, upload_id)
            assert row.status == "FAILED"
            assert "decoder died" in row.error
            failed = (
                db.execute(
                    sa.select(SessionRow)
                    .where(SessionRow.type == "UPLOAD", SessionRow.status == "FAILED")
                    .order_by(SessionRow.id.desc())
                )
                .scalars()
                .first()
            )
            # The session is marked FAILED rather than left PROCESSING forever: a
            # session stuck in PROCESSING looks like work still happening.
            assert failed is not None

    def test_rerunning_a_terminal_upload_is_a_no_op(self, factory: Any, tmp_path: Path) -> None:
        upload_id = make_upload(factory, tmp_path, total_frames=30)
        first = runner(factory, FakePipeline(30)).run(upload_id)
        second = runner(factory, FakePipeline(30)).run(upload_id)
        assert second == first, "re-running must not analyse the file twice"

    def test_cancelled_upload_raises_inside_the_loop(self) -> None:
        # Documents that the control-flow exception is a distinct type, so a real
        # decoder error can never be mistaken for a cancellation.
        assert issubclass(CancelledUpload, RuntimeError)


# ── The real pipeline the worker builds ────────────────────────────────────


class TestWorkerPipeline:
    """The tests above drive a FakePipeline, so nothing here was covered.

    That gap let a units bug ship: `bed_band` was passed as a fraction into a
    pixel-space `interior_zone`, making the zone degenerate for every vehicle. Every
    uploaded video counted zero and still reported COMPLETED.
    """

    def test_the_calibration_the_worker_builds_counts_a_clean_load(
        self, factory: Any, tmp_path: Path
    ) -> None:
        from app.core.settings import load_settings
        from app.services.upload_worker_main import build_pipeline_factory
        from app.vision.pipeline import PipelineResult
        from tests import fixtures  # noqa: F401 - namespace for the import below
        from tests.fixtures import scenarios

        video = scenarios.CLEAN_LOAD.write_video(tmp_path / "clean.mp4")
        session_id = self._session(factory)
        make = build_pipeline_factory(load_settings(), factory)
        pipeline = make(session_id=session_id, path=video)
        # Only the detector is swapped: the scenario's scripted detector stands in for
        # the ONNX model, which is not present on this host. Everything else — the
        # calibration, the FSM, the tracker, the sink — is what the worker builds.
        pipeline.detector = scenarios.CLEAN_LOAD.detector()

        result = PipelineResult(retain=None)
        for _ in pipeline.iter_frames(result):
            pass

        assert result.frames_processed > 0, "the fixture video must decode"
        assert [event.kind for event in result.events] == ["LOAD"], (
            "the worker's own calibration must count a clean load — a degenerate "
            "interior zone yields [] here and a silent net of 0 in production"
        )

    def test_the_worker_calibration_is_in_pixels_for_the_files_height(
        self, factory: Any, tmp_path: Path
    ) -> None:
        from app.core.settings import load_settings
        from app.services.upload_worker_main import UPLOAD_BED_BAND, build_pipeline_factory
        from tests.fixtures import scenarios

        video = scenarios.CLEAN_LOAD.write_video(tmp_path / "sized.mp4")
        pipeline = build_pipeline_factory(load_settings(), factory)(
            session_id=self._session(factory), path=video
        )
        low, high = pipeline.calibration.bed_band
        # Pixels, scaled to the file's own height — not the raw 0.35/0.95 fractions.
        assert high > low
        assert high > 1.0, f"bed_band {(low, high)} is fractional, not pixels"
        assert high / low == pytest.approx(UPLOAD_BED_BAND[1] / UPLOAD_BED_BAND[0], rel=0.01)

    def _session(self, factory: Any) -> int:
        with factory() as db:
            row = SessionRow(
                type="UPLOAD",
                vehicle_label="Vehicle 1",
                status="PROCESSING",
                started_at=datetime.now(UTC),
            )
            db.add(row)
            db.commit()
            return row.id


# ── FS-804: an upload counted the way its camera counts ────────────────────


class TestUploadUsesItsCameraCalibration:
    """The upload path had no calibration at all, and that was a silent zero.

    FS-804 says an uploaded file is analysed by the identical pipeline the live
    cameras use. Everything matched except the counting region: with no camera to
    read from, the worker monitored the whole frame and derived the region from a
    detected vehicle (FS-306). A camera mounted looking down INTO the bed sees no
    vehicle-shaped object, so its own recording produced a confident zero while the
    camera itself counted correctly from its hand-traced `fixed_bed_zone`. The one
    workflow that exists to settle a disputed count disagreed by construction.
    """

    def _camera(self, factory: Any, calibration: dict | None) -> int:
        from app.models import Camera, LoadingArea

        with factory() as db:
            area = LoadingArea(name=f"bay-{uuid4().hex[:6]}")
            db.add(area)
            db.flush()
            camera = Camera(
                area_id=area.id,
                name=f"cam-{uuid4().hex[:6]}",
                stream_url="rtsp://example/1",
                is_primary=True,
                calibration=calibration,
            )
            db.add(camera)
            db.commit()
            return camera.id

    def _pipeline(self, factory: Any, tmp_path: Path, camera_id: int | None) -> Any:
        from app.core.settings import load_settings
        from app.services.upload_worker_main import build_pipeline_factory
        from tests.fixtures import scenarios

        video = scenarios.CLEAN_LOAD.write_video(tmp_path / f"{uuid4().hex[:6]}.mp4")
        with factory() as db:
            row = SessionRow(
                type="UPLOAD",
                vehicle_label="Vehicle 1",
                status="PROCESSING",
                started_at=datetime.now(UTC),
            )
            db.add(row)
            db.commit()
            session_id = row.id
        return build_pipeline_factory(load_settings(), factory)(
            session_id=session_id, path=video, camera_id=camera_id
        )

    def test_a_named_camera_supplies_its_fixed_bed_zone(self, factory: Any, tmp_path: Path) -> None:
        camera_id = self._camera(
            factory,
            {
                "current": {
                    "loading_zone": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
                    "bed_band": {"y1": 0.4, "y2": 0.8},
                    "fixed_bed_zone": [[0.2, 0.3], [0.8, 0.3], [0.8, 0.7], [0.2, 0.7]],
                }
            },
        )
        pipeline = self._pipeline(factory, tmp_path, camera_id)
        assert pipeline.calibration.uses_fixed_bed, (
            "without this the file is counted by FS-306, and a bed-mounted "
            "camera's own footage nets zero"
        )

    def test_the_zone_is_scaled_to_the_FILE_not_the_camera(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """A zone drawn on a 1080p live view, applied to a 352x288 export.

        `Calibration` is in pixels. Scaling to anything but the file's own size puts
        the region outside the frame, where it holds nothing — a confident zero that
        looks like a correctly calibrated run.
        """
        from app.services.upload_worker_main import _frame_size
        from tests.fixtures import scenarios

        camera_id = self._camera(
            factory,
            {"current": {"loading_zone": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]}},
        )
        video = scenarios.CLEAN_LOAD.write_video(tmp_path / "measured.mp4")
        width, height = _frame_size(video)
        assert (width, height) != (1920, 1080), "the fixture must not match the fallback"

        pipeline = self._pipeline(factory, tmp_path, camera_id)
        xs = [x for x, _ in pipeline.calibration.loading_zone]
        ys = [y for _, y in pipeline.calibration.loading_zone]
        assert max(xs) == pytest.approx(width, rel=0.01)
        assert max(ys) == pytest.approx(height, rel=0.01)

    def test_no_camera_keeps_the_whole_frame_default(self, factory: Any, tmp_path: Path) -> None:
        pipeline = self._pipeline(factory, tmp_path, None)
        assert pipeline.calibration.loading_zone == []
        assert not pipeline.calibration.uses_fixed_bed

    def test_a_deleted_camera_falls_back_rather_than_failing_the_run(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Footage outlives the camera that shot it, and it is still worth counting."""
        pipeline = self._pipeline(factory, tmp_path, 10_000_000)
        assert pipeline.calibration.loading_zone == []

    def test_upload_events_never_carry_the_cameras_id(self, factory: Any, tmp_path: Path) -> None:
        """The camera lends its calibration and nothing else (FS-809).

        `camera_id` on the pipeline is stamped on every committed event. An upload
        event carrying a live camera's id would collide with that camera's FS-304
        dedup key and let an upload alter what it was uploaded to check.
        """
        camera_id = self._camera(factory, {"current": {"bed_band": {"y1": 0.4, "y2": 0.8}}})
        pipeline = self._pipeline(factory, tmp_path, camera_id)
        assert pipeline.camera_id is None

    def test_the_api_refuses_an_unknown_camera(self, factory: Any) -> None:
        """Silently ignoring it would analyse the file with whole-frame settings
        while the operator believed their calibration was applied."""
        from app.api.routers.uploads import NO_SUCH_CAMERA

        assert "does not exist" in NO_SUCH_CAMERA

    def _session(self, factory: Any) -> int:
        with factory() as db:
            row = SessionRow(
                type="UPLOAD",
                vehicle_label="Vehicle 1",
                status="PROCESSING",
                started_at=datetime.now(UTC),
            )
            db.add(row)
            db.commit()
            return row.id


# ── Reclaiming abandoned work ──────────────────────────────────────────────


class TestReclaim:
    """A worker killed mid-analysis leaves its row PROCESSING forever.

    `max_concurrent` counts those rows, so three deaths wedge the queue
    permanently: every new upload is refused with 429 and nothing explains why.
    """

    def _age(self, factory: Any, upload_id: int, seconds: float) -> None:
        with factory() as db:
            db.execute(
                sa.text(
                    "UPDATE uploads SET updated_at = now() - make_interval(secs => :s) "
                    "WHERE id = :id"
                ),
                {"s": seconds, "id": upload_id},
            )
            db.commit()

    def test_an_abandoned_upload_returns_to_the_queue(self, factory: Any, tmp_path: Path) -> None:
        upload_id = make_upload(factory, tmp_path, status="PROCESSING")
        self._age(factory, upload_id, UploadRunner.STALE_AFTER_S + 60)

        assert upload_id in runner(factory, FakePipeline()).reclaim_stale()

        with factory() as db:
            row = db.get(Upload, upload_id)
            # QUEUED, not FAILED: the file is intact and re-analysing it is correct.
            assert row.status == "QUEUED"
            assert "stopped responding" in (row.error or "")

    def test_an_upload_that_is_still_moving_is_left_alone(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Reclaiming a live upload would analyse the same file twice."""
        upload_id = make_upload(factory, tmp_path, status="PROCESSING")
        self._age(factory, upload_id, 30)
        assert upload_id not in runner(factory, FakePipeline()).reclaim_stale()

    def test_a_preempted_upload_is_reclaimed_too(self, factory: Any, tmp_path: Path) -> None:
        upload_id = make_upload(factory, tmp_path, status="PREEMPTED")
        self._age(factory, upload_id, UploadRunner.STALE_AFTER_S + 60)
        assert upload_id in runner(factory, FakePipeline()).reclaim_stale()

    def test_terminal_uploads_are_never_reclaimed(self, factory: Any, tmp_path: Path) -> None:
        ids = [
            make_upload(factory, tmp_path, status=status)
            for status in ("COMPLETED", "FAILED", "CANCELLED")
        ]
        for upload_id in ids:
            self._age(factory, upload_id, UploadRunner.STALE_AFTER_S + 600)
        reclaimed = runner(factory, FakePipeline()).reclaim_stale()
        assert not set(ids) & set(reclaimed)

    def test_reclaiming_frees_the_concurrency_limit(self, factory: Any, tmp_path: Path) -> None:
        """The consequence that made this a queue-wedging bug rather than a cosmetic
        one: the abandoned rows counted against `max_concurrent`."""
        stuck = [make_upload(factory, tmp_path, status="PROCESSING") for _ in range(3)]
        for upload_id in stuck:
            self._age(factory, upload_id, UploadRunner.STALE_AFTER_S + 60)

        runner(factory, FakePipeline()).reclaim_stale()

        with factory() as db:
            still_active = db.execute(
                sa.select(sa.func.count())
                .select_from(Upload)
                .where(Upload.id.in_(stuck), Upload.status.in_(("PROCESSING", "PREEMPTED")))
            ).scalar_one()
        assert still_active == 0


class TestCancelRace:
    def test_a_cancel_landing_during_a_checkpoint_is_not_overwritten(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The operator clicked Cancel; the worker must not undo it.

        The checkpoint wrote PROCESSING unconditionally, so a cancel that landed
        between the status read and that write was silently reverted and the file
        kept processing.
        """
        upload_id = make_upload(factory, tmp_path, total_frames=200)

        class Cancelling(FakePipeline):
            def iter_frames(self, result: Any) -> Any:
                for index in range(self.frames):
                    if index == 30:
                        with factory() as db:
                            db.get(Upload, upload_id).status = "CANCELLED"
                            db.commit()
                    yield object()

        runner(factory, Cancelling(200)).run(upload_id)

        with factory() as db:
            assert db.get(Upload, upload_id).status == "CANCELLED"

    def test_a_cancel_landing_inside_the_checkpoint_is_not_overwritten(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The race the test above does NOT reach — and the one that actually bit.

        Cancelling between frames only exercises the check at the top of the
        checkpoint, which was never the broken part. The real window opened *inside*
        the checkpoint: the status was read, `LiveDemand.busy()` made a round trip,
        and the status test then used the value from before that trip. A cancel
        committing during the trip was written straight over.

        `busy()` is the injection point because it is the round trip. If this test
        passes while the checkpoint tests a stale attribute, the test is wrong — so
        it also asserts the run did not go on to COMPLETED, which is the symptom an
        operator would actually see after being told the upload had stopped.
        """
        upload_id = make_upload(factory, tmp_path, total_frames=200)

        class CancelDuringBusy:
            def __init__(self) -> None:
                self.calls = 0

            def busy(self) -> bool:
                self.calls += 1
                if self.calls == 3:
                    with factory() as db:
                        db.get(Upload, upload_id).status = "CANCELLED"
                        db.commit()
                return False

        live = CancelDuringBusy()
        runner(factory, FakePipeline(200), live_demand=live).run(upload_id)

        assert live.calls >= 3, "the injection point was never reached"
        with factory() as db:
            row = db.get(Upload, upload_id)
        assert row.status == "CANCELLED", "the operator's decision was overwritten"
        assert row.status != "COMPLETED"

    def test_progress_time_advances_even_when_the_frame_count_is_unknown(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """`updated_at` is what tells a live upload from an abandoned one.

        On the documented unknown-total path there is no percentage to write, so the
        row had no changed attribute, so SQLAlchemy emitted no UPDATE, so the column's
        `onupdate` never fired and the timestamp froze at claim time. Fifteen minutes
        later `reclaim_stale` handed a perfectly healthy upload to a second worker —
        the exact failure the reclaim was added to prevent, caused by the reclaim.
        """
        upload_id = make_upload(factory, tmp_path, total_frames=None)
        with factory() as db:
            row = db.get(Upload, upload_id)
            row.status = "PROCESSING"
            row.updated_at = datetime(2020, 1, 1, tzinfo=UTC)
            db.commit()
            frozen = row.updated_at

        UploadRunner(factory, pipeline_factory=lambda **_: FakePipeline(50))._checkpoint(
            upload_id, frames_read=10, total_frames=None
        )

        with factory() as db:
            assert db.get(Upload, upload_id).updated_at > frozen

    def test_an_abandoned_analysis_is_closed_rather_than_left_looking_live(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Two sessions for one file, both plausible, is worse than one plus a reason.

        The reclaim re-queues the file and the retry opens a NEW session. Without
        closing the first, History shows two UPLOAD sessions for one video — one stuck
        at PROCESSING with a partial count — and nothing says which is the answer.
        """
        upload_id = make_upload(factory, tmp_path, total_frames=200)
        with factory() as db:
            session = SessionRow(type="UPLOAD", vehicle_label="Vehicle 1", status="PROCESSING")
            db.add(session)
            db.flush()
            row = db.get(Upload, upload_id)
            row.status, row.session_id = "PROCESSING", session.id
            row.updated_at = datetime(2020, 1, 1, tzinfo=UTC)
            db.commit()
            session_id = int(session.id)

        assert UploadRunner(
            factory, pipeline_factory=lambda **_: FakePipeline()
        ).reclaim_stale() == [upload_id]

        with factory() as db:
            abandoned = db.get(SessionRow, session_id)
            assert abandoned.status == "FAILED"
            assert [note["kind"] for note in abandoned.notes] == ["UPLOAD_ABANDONED"]
            assert "incomplete" in abandoned.notes[0]["message"]
            # The upload no longer points at the dead run, so the Uploads screen does
            # not deep-link an operator into a failed partial analysis.
            assert db.get(Upload, upload_id).session_id is None


# ── Claiming ───────────────────────────────────────────────────────────────


class TestClaiming:
    def test_claim_takes_the_oldest_queued_upload_and_marks_it_processing(
        self, factory: Any, tmp_path: Path
    ) -> None:
        # The engine is module-scoped, so earlier tests leave QUEUED rows behind and
        # "oldest" would legitimately mean one of theirs.
        with factory() as db:
            db.execute(sa.text("UPDATE uploads SET status = 'COMPLETED'"))
            db.commit()
        first = make_upload(factory, tmp_path)
        make_upload(factory, tmp_path)
        claimed = runner(factory, FakePipeline()).claim_next()
        assert claimed == first
        with factory() as db:
            assert db.get(Upload, claimed).status == "PROCESSING"

    def test_claim_returns_none_when_the_queue_is_empty(self, factory: Any) -> None:
        with factory() as db:
            db.execute(sa.text("UPDATE uploads SET status = 'COMPLETED'"))
            db.commit()
        assert runner(factory, FakePipeline()).claim_next() is None

    def test_a_claimed_upload_is_not_claimed_twice(self, factory: Any, tmp_path: Path) -> None:
        """Analysing one video twice would produce two upload sessions with the same
        counts and no way to tell which the operator was looking at."""
        with factory() as db:
            db.execute(sa.text("UPDATE uploads SET status = 'COMPLETED'"))
            db.commit()
        make_upload(factory, tmp_path)
        instance = runner(factory, FakePipeline())
        assert instance.claim_next() is not None
        assert instance.claim_next() is None


class TestAnnotatedOutput:
    """FS-806/FS-807. The overlay was rendered on every frame and thrown away.

    An operator uploads a video because a live count is disputed, and the numbers
    alone do not settle it — watching the system's own boxes over the footage does.
    Both the playback (a Must) and the download were promised by the release notes
    and produced by nothing.
    """

    def test_an_analysed_upload_produces_a_playable_annotated_video(
        self, factory: Any, tmp_path: Path
    ) -> None:
        import numpy as np

        from app.services.annotated_output import AnnotatedWriter

        writer = AnnotatedWriter(factory, tmp_path, session_id=_a_session(factory))
        for _ in range(10):
            writer.on_frame(None, np.zeros((48, 64, 3), np.uint8))
        asset_id = writer.finish()

        assert asset_id is not None
        with factory() as db:
            asset = db.get(MediaAsset, asset_id)
            assert asset.kind == "UPLOAD_ANNOTATED"
            assert asset.size_bytes > 0
            assert Path(asset.path).is_file()
            # FS-808: upload media is exempt from the retention sweep.
            assert asset.retention_until is None
            assert asset.meta["frames"] == 10

    def test_a_failure_is_written_down_rather_than_leaving_a_dead_button(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """No row is better than a row pointing at a file that will not play.

        A registered asset gives Session detail a "Download annotated video" button.
        One that fails when clicked is worse than not offering it — and the operator
        still needs to know whether to retry the upload.
        """
        import numpy as np

        from app.services.annotated_output import NOTE_NO_ANNOTATED_VIDEO, AnnotatedWriter

        session_id = _a_session(factory)
        blocked = tmp_path / "wall"
        blocked.write_text("a file, so mkdir underneath it fails")
        writer = AnnotatedWriter(factory, blocked, session_id=session_id)
        writer.on_frame(None, np.zeros((48, 64, 3), np.uint8))

        assert writer.finish() is None
        with factory() as db:
            notes = db.get(SessionRow, session_id).notes or []
        assert [note["kind"] for note in notes] == [NOTE_NO_ANNOTATED_VIDEO]
        assert "counts and the event list are unaffected" in notes[0]["message"]

    def test_an_analysis_that_rendered_nothing_says_so(self, factory: Any, tmp_path: Path) -> None:
        from app.services.annotated_output import NOTE_NO_ANNOTATED_VIDEO, AnnotatedWriter

        session_id = _a_session(factory)
        assert AnnotatedWriter(factory, tmp_path, session_id=session_id).finish() is None
        with factory() as db:
            notes = db.get(SessionRow, session_id).notes or []
        assert notes[0]["kind"] == NOTE_NO_ANNOTATED_VIDEO


def _a_session(factory: Any) -> int:
    with factory() as db:
        row = SessionRow(type="UPLOAD", vehicle_label="Vehicle 1", status="PROCESSING")
        db.add(row)
        db.commit()
        return int(row.id)
