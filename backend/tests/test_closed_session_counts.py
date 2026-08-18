"""SAC-50: a count must never land in a session that has already been finalised.

Found on the deployed VM, in the operator's own data. Session 3 was finalised at
06:35:40, then took LOAD events at 09:32:33, 09:36:50 and 09:37:44 — hours after it was
closed — while the ACTIVE session 4 stayed at zero. The operator's sacks were being
added to a finished record, and the screen they were watching showed 0.

Two independent causes, so two independent defences:

* A camera worker holds its session id in memory, learned from ``session:assign``. The
  FS-405 End/Start Loading endpoints changed the session row and told nobody, so the
  worker kept committing to the session the operator had just closed.
* ``EventCommitter`` incremented ``sessions.loaded_count`` by id alone, with no
  condition on status, so the write succeeded against a COMPLETED row.

The guard lives in the committer because that is the one choke point every count passes
through — live, upload and catch-up alike — and because it must hold whatever any worker
believes. The announcement exists so the correct thing happens promptly rather than
merely being refused.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from app.models import CountEvent, LoadingArea, SessionRow
from app.services.events import EventDraft
from tests.dbutil import fresh_migrated_engine


class Spy:
    """A publisher that records instead of talking to Redis."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    def publish(self, channel: str, payload: str) -> None:
        self.published.append((channel, payload))


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine):  # noqa: ANN201
    return sessionmaker(bind=engine, expire_on_commit=False)


def _session(factory, status: str) -> int:  # noqa: ANN001
    now = datetime.now(UTC)
    with factory() as db:
        area = LoadingArea(name=f"sac50-{status}-{now.timestamp()}")
        db.add(area)
        db.flush()
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 1",
            status=status,
            mode="MANUAL",
            started_at=now - timedelta(hours=3),
            ended_at=None if status in ("ACTIVE", "DEPARTING") else now - timedelta(hours=2),
            finalized_at=None if status in ("ACTIVE", "DEPARTING") else now - timedelta(hours=2),
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _draft(session_id: int, track_id: int = 1) -> EventDraft:
    return EventDraft(
        session_id=session_id,
        camera_id=None,
        track_id=track_id,
        vehicle_label="Vehicle 1",
        type="LOAD",
        source="LIVE",
        ts=datetime.now(UTC),
        confidence=0.9,
    )


class TestACountCannotLandInAClosedSession:
    @pytest.mark.parametrize("status", ["COMPLETED", "FAILED", "CANCELLED"])
    def test_it_is_refused(self, factory, status: str) -> None:  # noqa: ANN001
        from app.services.events import EventCommitter

        session_id = _session(factory, status)
        result = EventCommitter(factory, Spy()).commit(_draft(session_id))
        assert result.status == "refused", (
            f"a {status} session accepted a count — this is the VM defect verbatim"
        )

    def test_neither_the_event_nor_the_counter_is_written(self, factory) -> None:  # noqa: ANN001
        """Rolled back together. An event row stored without its counter increment
        breaks the counters == event-log invariant (FS-1101), which would be a worse
        fault than the one being prevented."""
        from app.services.events import EventCommitter

        session_id = _session(factory, "COMPLETED")
        EventCommitter(factory, Spy()).commit(_draft(session_id))
        with factory() as db:
            events = db.execute(
                sa.select(sa.func.count())
                .select_from(CountEvent)
                .where(CountEvent.session_id == session_id)
            ).scalar_one()
            row = db.get(SessionRow, session_id)
            assert events == 0, "the event row survived the refusal"
            assert row is not None and row.loaded_count == 0

    def test_the_refusal_is_visible_and_not_just_logged(self, factory) -> None:  # noqa: ANN001
        """A count that could not be recorded is exactly what an operator must be told
        about, and a log line inside a worker container tells nobody."""
        from app.models import Alert
        from app.services.events import EventCommitter

        session_id = _session(factory, "COMPLETED")
        EventCommitter(factory, Spy()).commit(_draft(session_id))
        with factory() as db:
            alerts = list(
                db.execute(sa.select(Alert).where(Alert.session_id == session_id)).scalars()
            )
        assert alerts, "the refusal raised no alert"

    def test_refused_is_not_failed(self, factory) -> None:  # noqa: ANN001
        """`failed` events are retried. A finalised session never reopens, so retrying
        would grow the queue forever with events that can never land."""
        from app.services.events import EventCommitter

        session_id = _session(factory, "COMPLETED")
        assert EventCommitter(factory, Spy()).commit(_draft(session_id)).status != "failed"

    def test_a_missing_session_is_also_refused(self, factory) -> None:  # noqa: ANN001
        """Same answer for a deleted session: the previous behaviour was a
        ForeignKeyViolation reported as `failed`, which put it on the retry queue."""
        from app.services.events import EventCommitter

        assert EventCommitter(factory, Spy()).commit(_draft(9_999_999)).status == "refused"

    @pytest.mark.parametrize("status", ["ACTIVE", "DEPARTING"])
    def test_an_open_session_still_counts_normally(self, factory, status: str) -> None:  # noqa: ANN001
        """The guard must not have closed the ordinary path. DEPARTING counts too —
        a truck pulling away is still being loaded until the session finalises."""
        from app.services.events import EventCommitter

        session_id = _session(factory, status)
        result = EventCommitter(factory, Spy()).commit(_draft(session_id))
        assert result.status == "committed"
        assert result.loaded == 1
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.loaded_count == 1
