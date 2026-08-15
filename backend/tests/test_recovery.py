"""Recovery, gaps and catch-up tests — FS-1101/1102/1103, BR-19/BR-20/BR-22.

BR-19 is the requirement every case here defends: **the system never assumes zero
movement in a gap.** A restart that resumed with the counters intact and no mark on
the session would produce a number that looks exactly as trustworthy as any other
and is quietly missing whatever moved while the process was dead. That is the worst
outcome this system can produce, so it is tested from several directions.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.models import Camera, CountEvent, Gap, LoadingArea, SessionRow, SystemState
from app.services.events import CommitResult, EventDraft
from app.services.recovery import (
    LAST_FRAME_KEY,
    RESTART_MARKER_KEY,
    catch_up_gap,
    gap_total_seconds,
    pending_gaps,
    recover_on_start,
    session_is_unverified,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

T0 = datetime(2026, 8, 14, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    from app.core.db import make_session_factory

    with make_session_factory(engine)() as db:
        # Gaps and last-frame markers are global state that changes what recovery
        # concludes, so each test starts from a clean slate rather than inheriting
        # another test's downtime.
        db.execute(sa.text("DELETE FROM gaps"))
        db.execute(sa.text("DELETE FROM system_state"))
        db.execute(sa.text("DELETE FROM count_events"))
        db.execute(sa.text("UPDATE sessions SET status = 'COMPLETED'"))
        db.commit()
    return make_session_factory(engine)


def seed(
    factory: Any, *, last_frame: datetime | None = None, session_status: str = "ACTIVE"
) -> tuple[int, int]:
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
            status=session_status,
            started_at=T0,
        )
        db.add(session)
        db.flush()
        if last_frame is not None:
            db.add(
                SystemState(
                    key=LAST_FRAME_KEY.format(camera_id=camera.id),
                    value={"ts": last_frame.timestamp()},
                )
            )
        db.commit()
        return camera.id, session.id


def add_events(factory: Any, session_id: int, camera_id: int, loads: int, removes: int) -> None:
    with factory() as db:
        track = 100
        for kind, count in (("LOAD", loads), ("REMOVE", removes)):
            for _ in range(count):
                track += 1
                db.add(
                    CountEvent(
                        session_id=session_id,
                        camera_id=camera_id,
                        track_id=track,
                        vehicle_label="Vehicle 1",
                        type=kind,
                        ts=T0 + timedelta(seconds=track),
                        confidence=0.9,
                    )
                )
        db.commit()


class RecordingSink:
    commits_events = True

    def __init__(self) -> None:
        self.drafts: list[EventDraft] = []

    def commit(self, draft: EventDraft) -> CommitResult:
        self.drafts.append(draft)
        return CommitResult(status="committed", event_id=len(self.drafts))


class Alerts:
    def __init__(self) -> None:
        self.opened: list[tuple[str, str | None]] = []
        self.closed: list[str] = []

    def open_alert(self, code: str, *, message: str | None = None, **kwargs: Any) -> Any:
        self.opened.append((code, message))
        return type("A", (), {"id": len(self.opened)})()

    def close_alert(self, code: str, **kwargs: Any) -> Any:
        self.closed.append(code)
        return None


class TestDefaultInstallHasNoCatchup:
    """The shipped stack, where FS-1103 has to work on its own.

    This class exists because the whole chain was inert in exactly this
    configuration and every test missed it. `recover_on_start` wrote gaps as PENDING;
    the only code that ever promoted PENDING to UNVERIFIED was `catch_up_gap`; and
    that runs in the `catchup` compose profile, which is opt-in and off by default.
    Every reader asked `status == "UNVERIFIED"`. So on a real install: no red flag in
    History, no MISSING_VIDEO in the review queue, `gap_total_seconds` = 0.0 — and
    Session detail showing the very same gap as an interruption. A count with an
    unwatched window in it read as clean everywhere an operator would look.

    The tests below are written against the DEFAULT arguments on purpose. Every other
    recovery test passes `catchup_available=True` because it is exercising the
    catch-up path, and that is precisely how the default path went unexercised.
    """

    def test_a_gap_nobody_will_ever_look_at_is_unverified_immediately(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=T0)
        alerts = Alerts()

        recover_on_start(factory, now=T0 + timedelta(minutes=10), alert_service=alerts)

        with factory() as db:
            statuses = [gap.status for gap in db.execute(sa.select(Gap)).scalars()]
            assert statuses == ["UNVERIFIED"], "PENDING waits for a worker that is not running"
            assert session_is_unverified(db, session_id) is True
            assert gap_total_seconds(db, session_id) == pytest.approx(600.0)
        assert "MISSING_VIDEO" in [code for code, _ in alerts.opened]

    def test_the_history_row_is_flagged_on_a_default_install(self, factory: Any) -> None:
        """The API's own predicate, not a re-implementation of it.

        `_unverified_sessions` is what the History list actually calls, so testing a
        copy of its WHERE clause would have passed against the broken version too.
        """
        from app.api.routers.sessions import _unverified_sessions

        _, session_id = seed(factory, last_frame=T0)
        recover_on_start(factory, now=T0 + timedelta(minutes=10))

        with factory() as db:
            assert _unverified_sessions(db, [session_id]) == {session_id}

    def test_a_recovered_gap_is_the_only_thing_that_clears_the_mark(self, factory: Any) -> None:
        """RECOVERED means somebody watched the footage. Nothing else does."""
        from app.api.routers.sessions import _unverified_sessions

        _, session_id = seed(factory, last_frame=T0)
        recover_on_start(factory, now=T0 + timedelta(minutes=10))
        with factory() as db:
            for gap in db.execute(sa.select(Gap)).scalars():
                gap.status = "RECOVERED"
            db.commit()

        with factory() as db:
            assert session_is_unverified(db, session_id) is False
            assert gap_total_seconds(db, session_id) == 0.0
            assert _unverified_sessions(db, [session_id]) == set()

    def test_the_alert_spans_the_blind_window_not_the_instant_it_ended(self, factory: Any) -> None:
        """A 10-minute outage recorded as an instant sends the reviewer to the wrong time.

        Opening and closing at `end` stamped started_at == ended_at, so the queue's
        "check the footage around this time" pointed at the moment the camera came
        back — past everything that was missed.
        """
        from app.models import Alert
        from app.services.alerts import AlertService

        seed(factory, last_frame=T0)
        end = T0 + timedelta(minutes=10)
        # The real service, not the recorder: the timestamps are the thing under test
        # and a fake that ignores `at=` would prove nothing about them.
        recover_on_start(factory, now=end, alert_service=AlertService(factory, None))

        with factory() as db:
            alert = (
                db.execute(sa.select(Alert).where(Alert.code == "MISSING_VIDEO")).scalars().one()
            )
            assert alert.started_at.replace(tzinfo=UTC) == T0
            assert alert.ended_at is not None, "a past window must not pin a live banner"
            assert alert.ended_at.replace(tzinfo=UTC) == end


# ── FS-1101 restart ────────────────────────────────────────────────────────


class TestRestart:
    def test_counters_are_rebuilt_from_the_event_log(self, factory: Any) -> None:
        """The events are truth; the counter columns are a cache (FS-1101/BR-22).

        A crash between the insert and the counter update leaves the cache wrong,
        and carrying it forward means the number stays wrong forever.
        """
        camera_id, session_id = seed(factory, last_frame=T0)
        add_events(factory, session_id, camera_id, loads=7, removes=2)
        with factory() as db:
            db.get(SessionRow, session_id).loaded_count = 3  # a stale cache
            db.commit()

        report = recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=1))

        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert (row.loaded_count, row.removed_count, row.net_count) == (7, 2, 5)
        assert report.counters_corrected == 1

    def test_a_correct_cache_is_not_reported_as_corrected(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=T0)
        add_events(factory, session_id, camera_id, loads=4, removes=1)
        with factory() as db:
            row = db.get(SessionRow, session_id)
            row.loaded_count, row.removed_count = 4, 1
            db.commit()

        assert recover_on_start(factory, now=T0 + timedelta(minutes=1)).counters_corrected == 0

    def test_completed_sessions_are_left_alone(self, factory: Any) -> None:
        """FS-1002: a COMPLETED record is immutable except through a correction."""
        camera_id, session_id = seed(factory, last_frame=T0, session_status="COMPLETED")
        add_events(factory, session_id, camera_id, loads=9, removes=0)
        with factory() as db:
            db.get(SessionRow, session_id).loaded_count = 5
            db.commit()

        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=1))

        with factory() as db:
            assert db.get(SessionRow, session_id).loaded_count == 5

    def test_downtime_opens_a_gap_with_the_exact_window(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=T0)
        recovered_at = T0 + timedelta(minutes=12)

        report = recover_on_start(factory, catchup_available=True, now=recovered_at)

        assert report.gaps_opened == 1
        with factory() as db:
            gap = db.execute(sa.select(Gap).where(Gap.camera_id == camera_id)).scalar_one()
            assert gap.started_at == T0
            assert gap.ended_at == recovered_at
            assert gap.status == "PENDING"
            assert gap.session_id == session_id

    def test_a_brief_restart_is_not_flagged_as_a_gap(self, factory: Any) -> None:
        """Flagging every two-second deploy restart trains operators to ignore the
        one mark that means the count may be wrong."""
        seed(factory, last_frame=T0)
        assert recover_on_start(factory, now=T0 + timedelta(seconds=2)).gaps_opened == 0

    def test_a_camera_that_never_ran_produces_no_gap(self, factory: Any) -> None:
        # No last_frame marker: nothing was ever watched, so there is no downtime to
        # claim. Inventing one would put a red mark on a brand-new install.
        seed(factory, last_frame=None)
        assert recover_on_start(factory, now=T0 + timedelta(hours=1)).gaps_opened == 0

    def test_an_unreadable_marker_does_not_crash_recovery(self, factory: Any) -> None:
        camera_id, _ = seed(factory, last_frame=None)
        with factory() as db:
            db.add(
                SystemState(
                    key=LAST_FRAME_KEY.format(camera_id=camera_id), value={"ts": "not-a-number"}
                )
            )
            db.commit()
        # Recovery must still complete: a corrupt marker cannot be what stops the
        # system from restarting.
        assert recover_on_start(factory, now=T0 + timedelta(hours=1)).gaps_opened == 0

    def test_a_restart_marker_records_downtime_and_recovery(self, factory: Any) -> None:
        seed(factory, last_frame=T0)
        recovered_at = T0 + timedelta(minutes=30)

        recover_on_start(factory, catchup_available=True, now=recovered_at)

        with factory() as db:
            marker = db.get(SystemState, RESTART_MARKER_KEY)
            assert marker is not None
            assert marker.value["downtime_start"] == T0.isoformat()
            assert marker.value["recovered_at"] == recovered_at.isoformat()

    def test_recovery_is_idempotent_on_the_marker(self, factory: Any) -> None:
        seed(factory, last_frame=T0)
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=5))
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=6))
        with factory() as db:
            markers = db.execute(
                sa.select(sa.func.count())
                .select_from(SystemState)
                .where(SystemState.key == RESTART_MARKER_KEY)
            ).scalar_one()
        assert markers == 1, "one marker row, updated in place"


# ── FS-1102 catch-up ───────────────────────────────────────────────────────


class Footage:
    def __init__(self, path: str | None, *, boom: bool = False) -> None:
        self.path = path
        self.boom = boom

    def fetch(self, camera_id: int, start: datetime, end: datetime) -> str | None:
        if self.boom:
            raise RuntimeError("NVR refused the connection")
        return self.path


class Analyser:
    def __init__(self, drafts: list[EventDraft], *, boom: bool = False) -> None:
        self.drafts = drafts
        self.boom = boom

    def analyse(
        self, camera_id: int, session_id: int, path: str, start: datetime, end: datetime
    ) -> list[EventDraft]:
        if self.boom:
            raise RuntimeError("the recovered file would not decode")
        return self.drafts


def a_draft(session_id: int, camera_id: int, ts: datetime, track: int) -> EventDraft:
    return EventDraft(
        session_id=session_id,
        camera_id=camera_id,
        track_id=track,
        vehicle_label="Vehicle 1",
        type="LOAD",
        ts=ts,
        confidence=0.88,
        source="CATCHUP",
    )


class TestCatchup:
    def _gap(self, factory: Any, camera_id: int) -> int:
        with factory() as db:
            return db.execute(sa.select(Gap.id).where(Gap.camera_id == camera_id)).scalar_one()

    def test_recovered_events_are_committed_and_the_gap_closes(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=T0)
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=10))
        gap_id = self._gap(factory, camera_id)
        sink, alerts = RecordingSink(), Alerts()
        drafts = [
            a_draft(session_id, camera_id, T0 + timedelta(minutes=m), 500 + m) for m in (1, 3, 7)
        ]

        report = catch_up_gap(
            factory,
            gap_id,
            footage=Footage("/nvr/clip.mp4"),
            analyser=Analyser(drafts),
            sink=sink,
            alert_service=alerts,
        )

        assert report.status == "RECOVERED"
        assert report.events_committed == 3
        assert len(sink.drafts) == 3
        assert all(draft.source == "CATCHUP" for draft in sink.drafts)
        with factory() as db:
            assert db.get(Gap, gap_id).status == "RECOVERED"
            messages = [note["message"] for note in db.get(SessionRow, session_id).notes or []]
            assert any("Recovered 3 events from footage" in message for message in messages)
        assert "MISSING_VIDEO" in alerts.closed

    def test_events_outside_the_window_are_discarded(self, factory: Any) -> None:
        """An NVR asked for 10 minutes routinely returns 12.

        Those frames produce NEW track ids, so the FS-304 dedup constraint does not
        catch them: without this clamp every sack in the overlap is counted twice.
        """
        camera_id, session_id = seed(factory, last_frame=T0)
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=10))
        gap_id = self._gap(factory, camera_id)
        sink = RecordingSink()
        drafts = [
            a_draft(session_id, camera_id, T0 - timedelta(minutes=2), 600),  # before
            a_draft(session_id, camera_id, T0 + timedelta(minutes=5), 601),  # inside
            a_draft(session_id, camera_id, T0 + timedelta(minutes=15), 602),  # after
        ]

        report = catch_up_gap(
            factory,
            gap_id,
            footage=Footage("/nvr/wide.mp4"),
            analyser=Analyser(drafts),
            sink=sink,
        )

        assert report.events_committed == 1
        assert report.events_outside_window == 2
        assert [draft.track_id for draft in sink.drafts] == [601]

    def test_the_window_boundaries_are_inclusive(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=T0)
        end = T0 + timedelta(minutes=10)
        recover_on_start(factory, catchup_available=True, now=end)
        gap_id = self._gap(factory, camera_id)
        sink = RecordingSink()

        report = catch_up_gap(
            factory,
            gap_id,
            footage=Footage("/nvr/edge.mp4"),
            analyser=Analyser(
                [a_draft(session_id, camera_id, T0, 700), a_draft(session_id, camera_id, end, 701)]
            ),
            sink=sink,
        )

        # A sack crossing exactly at the boundary happened during the gap.
        assert report.events_committed == 2

    def test_an_already_resolved_gap_is_not_reprocessed(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=T0)
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=10))
        gap_id = self._gap(factory, camera_id)
        sink = RecordingSink()
        drafts = [a_draft(session_id, camera_id, T0 + timedelta(minutes=1), 800)]
        catch_up_gap(
            factory, gap_id, footage=Footage("/a.mp4"), analyser=Analyser(drafts), sink=sink
        )

        again = catch_up_gap(
            factory, gap_id, footage=Footage("/a.mp4"), analyser=Analyser(drafts), sink=sink
        )

        assert again.reason == "already resolved"
        assert len(sink.drafts) == 1, "re-running must not double the count"


# ── FS-1103 unverified ─────────────────────────────────────────────────────


class TestUnverified:
    def _prepare(self, factory: Any) -> tuple[int, int, int]:
        camera_id, session_id = seed(factory, last_frame=T0)
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=10))
        with factory() as db:
            gap_id = db.execute(sa.select(Gap.id).where(Gap.camera_id == camera_id)).scalar_one()
        return camera_id, session_id, int(gap_id)

    @pytest.mark.parametrize(
        ("footage", "analyser", "fragment"),
        [
            (None, None, "no NVR source is configured"),
            (Footage(None), Analyser([]), "has no footage covering"),
            (Footage("/x.mp4", boom=True), Analyser([]), "NVR request failed"),
            (
                Footage("/x.mp4"),
                Analyser([], boom=True),
                "analysis of the recovered footage failed",
            ),
        ],
    )
    def test_every_failure_route_ends_unverified_and_never_silent(
        self, factory: Any, footage: Any, analyser: Any, fragment: str
    ) -> None:
        camera_id, session_id, gap_id = self._prepare(factory)
        alerts = Alerts()

        report = catch_up_gap(
            factory,
            gap_id,
            footage=footage,
            analyser=analyser,
            sink=RecordingSink(),
            alert_service=alerts,
        )

        assert report.status == "UNVERIFIED"
        assert fragment in (report.reason or "")
        with factory() as db:
            assert db.get(Gap, gap_id).status == "UNVERIFIED"
            notes = db.get(SessionRow, session_id).notes or []
            marks = [note for note in notes if note["kind"] == "MISSING_VIDEO"]
            assert marks, "the session must carry the red mark"
            # BR-19, stated in words an operator reads on the record.
            assert "may not be counted" in marks[0]["message"]
            assert T0.isoformat() in marks[0]["message"]
        # And it enters the review queue rather than only appearing in a log.
        raised = [message for code, message in alerts.opened if code == "MISSING_VIDEO"]
        assert raised, "an unverified gap must raise MISSING_VIDEO (FS-1103)"
        assert "Unverified / Missing Video" in (raised[0] or "")

    def test_a_very_long_gap_is_recorded_rather_than_chased(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=T0)
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(hours=9))
        with factory() as db:
            gap_id = int(
                db.execute(sa.select(Gap.id).where(Gap.camera_id == camera_id)).scalar_one()
            )

        report = catch_up_gap(
            factory,
            gap_id,
            footage=Footage("/nvr/overnight.mp4"),
            analyser=Analyser([]),
            sink=RecordingSink(),
        )

        assert report.status == "UNVERIFIED"
        assert "longer than catch-up will fetch" in (report.reason or "")

    def test_footage_with_no_open_session_is_still_recorded(self, factory: Any) -> None:
        """Something moved and nothing counted it; that fact must survive."""
        camera_id, _ = seed(factory, last_frame=T0, session_status="COMPLETED")
        recover_on_start(factory, catchup_available=True, now=T0 + timedelta(minutes=10))
        with factory() as db:
            gap_id = int(
                db.execute(sa.select(Gap.id).where(Gap.camera_id == camera_id)).scalar_one()
            )

        report = catch_up_gap(
            factory,
            gap_id,
            footage=Footage("/nvr/clip.mp4"),
            analyser=Analyser([]),
            sink=RecordingSink(),
        )

        assert report.status == "UNVERIFIED"
        assert "no session was open" in (report.reason or "")

    def test_the_red_mark_survives_a_later_successful_catchup(self, factory: Any) -> None:
        """A recovered *different* window does not make an earlier one verified."""
        camera_id, session_id, first_gap = self._prepare(factory)
        catch_up_gap(factory, first_gap, footage=None, analyser=None, sink=RecordingSink())
        with factory() as db:
            db.add(
                Gap(
                    camera_id=camera_id,
                    session_id=session_id,
                    started_at=T0 + timedelta(hours=1),
                    ended_at=T0 + timedelta(hours=1, minutes=5),
                    status="PENDING",
                )
            )
            db.commit()
            second_gap = int(
                db.execute(
                    sa.select(Gap.id).where(Gap.camera_id == camera_id, Gap.status == "PENDING")
                ).scalar_one()
            )

        catch_up_gap(
            factory,
            second_gap,
            footage=Footage("/nvr/later.mp4"),
            analyser=Analyser([]),
            sink=RecordingSink(),
        )

        with factory() as db:
            assert session_is_unverified(db, session_id) is True

    def test_pending_gaps_lists_only_unresolved_windows(self, factory: Any) -> None:
        _, _, gap_id = self._prepare(factory)
        assert pending_gaps(factory) == [gap_id]
        catch_up_gap(factory, gap_id, footage=None, analyser=None, sink=RecordingSink())
        assert pending_gaps(factory) == []


class TestGapArithmetic:
    def test_overlapping_gaps_are_merged_not_summed(self, factory: Any) -> None:
        """Two cameras down over the same minute is one unwatched minute.

        Summing per-camera durations would overstate the exposure, and the figure is
        quoted to an operator deciding whether to trust a count.
        """
        camera_id, session_id = seed(factory, last_frame=None)
        with factory() as db:
            other = Camera(
                name=f"Cam {uuid4().hex[:6]}",
                area_id=db.get(Camera, camera_id).area_id,
                stream_url="rtsp://fixture/2",
                is_primary=False,
                status="OK",
            )
            db.add(other)
            db.flush()
            for cam in (camera_id, other.id):
                db.add(
                    Gap(
                        camera_id=cam,
                        session_id=session_id,
                        started_at=T0,
                        ended_at=T0 + timedelta(seconds=60),
                        status="UNVERIFIED",
                    )
                )
            db.commit()

        with factory() as db:
            assert gap_total_seconds(db, session_id) == pytest.approx(60.0)

    def test_disjoint_gaps_add_up(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=None)
        with factory() as db:
            for offset in (0, 600):
                db.add(
                    Gap(
                        camera_id=camera_id,
                        session_id=session_id,
                        started_at=T0 + timedelta(seconds=offset),
                        ended_at=T0 + timedelta(seconds=offset + 30),
                        status="UNVERIFIED",
                    )
                )
            db.commit()
        with factory() as db:
            assert gap_total_seconds(db, session_id) == pytest.approx(60.0)

    def test_recovered_gaps_do_not_count_as_unwatched(self, factory: Any) -> None:
        camera_id, session_id = seed(factory, last_frame=None)
        with factory() as db:
            db.add(
                Gap(
                    camera_id=camera_id,
                    session_id=session_id,
                    started_at=T0,
                    ended_at=T0 + timedelta(seconds=90),
                    status="RECOVERED",
                )
            )
            db.commit()
        with factory() as db:
            assert gap_total_seconds(db, session_id) == 0.0
            assert session_is_unverified(db, session_id) is False

    def test_a_session_with_no_gaps_is_verified(self, factory: Any) -> None:
        _, session_id = seed(factory, last_frame=None)
        with factory() as db:
            assert session_is_unverified(db, session_id) is False
            assert gap_total_seconds(db, session_id) == 0.0


def _new_area(factory: Any) -> int:
    with factory() as db:
        area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
        db.add(area)
        db.commit()
        return int(area.id)


class TestSessionsRecordTheirModel:
    """OQ-19. Which model produced this count is the first question a dispute asks.

    `sessions.model_version_id` was in the schema and nothing wrote it, so the detail
    endpoint fell back to whatever is active *when the page is opened*. Once a
    validated model is activated, every session counted last month by a bring-up model
    renders with no bring-up banner and names the validated model as its producer —
    confidently, and wrongly.
    """

    def test_a_new_session_records_the_active_model(self, factory: Any) -> None:
        from app.models import ModelVersion
        from app.services.session_store import SqlSessionStore
        from app.services.sessions import OpenSessionSpec

        with factory() as db:
            db.execute(sa.text("UPDATE model_versions SET is_active = false"))
            model = ModelVersion(
                name=f"m-{uuid4().hex[:6]}", engine_path="/models/x.onnx", is_active=True
            )
            db.add(model)
            db.commit()
            model_id = int(model.id)

        area_id = _new_area(factory)
        session_id = SqlSessionStore(factory).open_session(
            OpenSessionSpec(
                area_id=area_id,
                vehicle_label="Vehicle 1",
                mode="AUTO",
                preexisting_sacks=False,
                started_at=T0,
            )
        )

        with factory() as db:
            assert db.get(SessionRow, session_id).model_version_id == model_id

    def test_the_stamp_survives_a_later_model_becoming_active(self, factory: Any) -> None:
        """The whole point: history must not be rewritten by today's configuration."""
        from app.models import ModelVersion
        from app.services.session_store import SqlSessionStore
        from app.services.sessions import OpenSessionSpec

        with factory() as db:
            db.execute(sa.text("UPDATE model_versions SET is_active = false"))
            first = ModelVersion(
                name=f"bringup-{uuid4().hex[:6]}", engine_path="/models/a.onnx", is_active=True
            )
            db.add(first)
            db.commit()
            first_id = int(first.id)

        area_id = _new_area(factory)
        session_id = SqlSessionStore(factory).open_session(
            OpenSessionSpec(
                area_id=area_id,
                vehicle_label="Vehicle 1",
                mode="AUTO",
                preexisting_sacks=False,
                started_at=T0,
            )
        )

        with factory() as db:
            db.get(ModelVersion, first_id).is_active = False
            db.add(
                ModelVersion(
                    name=f"validated-{uuid4().hex[:6]}",
                    engine_path="/models/b.onnx",
                    is_active=True,
                )
            )
            db.commit()

        with factory() as db:
            assert db.get(SessionRow, session_id).model_version_id == first_id

    def test_no_registered_model_stamps_nothing_rather_than_guessing(self, factory: Any) -> None:
        from app.services.session_store import SqlSessionStore
        from app.services.sessions import OpenSessionSpec

        with factory() as db:
            db.execute(sa.text("UPDATE model_versions SET is_active = false"))
            db.commit()

        area_id = _new_area(factory)
        session_id = SqlSessionStore(factory).open_session(
            OpenSessionSpec(
                area_id=area_id,
                vehicle_label="Vehicle 1",
                mode="AUTO",
                preexisting_sacks=False,
                started_at=T0,
            )
        )
        with factory() as db:
            assert db.get(SessionRow, session_id).model_version_id is None
