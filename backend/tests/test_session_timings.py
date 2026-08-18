"""SAC-58 — what the session row records about time, and when it records it.

The operator asked for two things, and only one of them was a change:

    "if sack count is increment in one session in that session row it should increment
     instantly, not update after ending of the session, and save the session duration
     and the start time end time and other necessary details store in the db"

**The instant increment was already true**, and this file is where that claim is
checked rather than asserted. `EventCommitter.commit` updates the counter in the same
statement it validates the session with, and inserts the event in the same transaction
— so there is no window in which a committed count is missing from the row. A test
that read the row only after ending the session would pass either way and prove
nothing, so every assertion here reads the row while the session is still ACTIVE.

**The duration and the last-count time were not there.** `duration_s` is a generated
column, so the tests hold it to the property that matters: it cannot disagree with the
two timestamps it comes from, whoever writes them and however often.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.db import make_session_factory
from app.models import CountEvent, LoadingArea, SessionRow
from app.services.events import EventCommitter, EventDraft, restore_counters_from_events
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

AT = datetime(2026, 8, 19, 6, 30, tzinfo=UTC)


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


@pytest.fixture()
def open_session(factory: Any) -> int:
    """One ACTIVE session, started but very much not finished."""
    with factory() as db:
        area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 1",
            status="ACTIVE",
            mode="MANUAL",
            started_at=AT,
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _draft(session_id: int, *, track: int, at: datetime, kind: str = "LOAD") -> EventDraft:
    return EventDraft(
        session_id=session_id,
        camera_id=None,
        track_id=track,
        vehicle_label="Vehicle 1",
        type=kind,
        ts=at,
        confidence=0.91,
    )


def _row(factory: Any, session_id: int) -> SessionRow:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        db.expunge(row)
        return row


class TestTheCountLandsBeforeTheSessionEnds:
    def test_the_counter_moves_while_the_session_is_still_active(
        self, factory: Any, open_session: int
    ) -> None:
        """The whole of the operator's complaint, as one assertion.

        Read while `status == 'ACTIVE'` and `ended_at IS NULL`: if the counter were
        reconciled at finalize time this would be 0 here and 1 later, which is exactly
        the behaviour being ruled out.
        """
        committer = EventCommitter(factory, publisher=None)

        assert committer.commit(_draft(open_session, track=1, at=AT)).status == "committed"

        row = _row(factory, open_session)
        assert row.status == "ACTIVE"
        assert row.ended_at is None
        assert row.loaded_count == 1
        assert row.net_count == 1

    def test_each_commit_is_visible_before_the_next_one_is_made(
        self, factory: Any, open_session: int
    ) -> None:
        """Not just "eventually 3" — 1 then 2 then 3, checked between commits.

        A batched flush at the end of a burst would satisfy a final count of 3 and
        still leave the screen wrong for the whole burst, which is when an operator is
        actually watching.
        """
        committer = EventCommitter(factory, publisher=None)
        for expected, track in enumerate((11, 12, 13), start=1):
            committer.commit(_draft(open_session, track=track, at=AT))
            assert _row(factory, open_session).loaded_count == expected

    def test_last_count_at_is_the_events_time_not_the_write_time(
        self, factory: Any, open_session: int
    ) -> None:
        """A catch-up replay writes rows hours after the sack crossed. The row must
        name when the sack crossed, or "has this load gone quiet?" is answered with
        the depth of the retry queue."""
        crossed = AT + timedelta(minutes=4)
        EventCommitter(factory, publisher=None).commit(_draft(open_session, track=21, at=crossed))
        assert _row(factory, open_session).last_count_at == crossed

    def test_last_count_at_tracks_the_newest_count(self, factory: Any, open_session: int) -> None:
        committer = EventCommitter(factory, publisher=None)
        first, second = AT + timedelta(minutes=1), AT + timedelta(minutes=9)
        committer.commit(_draft(open_session, track=31, at=first))
        committer.commit(_draft(open_session, track=32, at=second))
        assert _row(factory, open_session).last_count_at == second

    def test_a_refused_commit_moves_neither_the_count_nor_the_clock(
        self, factory: Any, open_session: int
    ) -> None:
        """SAC-50's guard and SAC-58's timestamp are in one statement, so they have to
        fail together. A `last_count_at` that advanced on a refused count would report
        a load as counting when nothing was recorded."""
        committer = EventCommitter(factory, publisher=None)
        committer.commit(_draft(open_session, track=41, at=AT))
        with factory() as db:
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == open_session)
                .values(status="COMPLETED", ended_at=AT + timedelta(minutes=30))
            )
            db.commit()

        later = AT + timedelta(hours=3)
        assert committer.commit(_draft(open_session, track=42, at=later)).status == "refused"

        row = _row(factory, open_session)
        assert row.loaded_count == 1
        assert row.last_count_at == AT


class TestDuration:
    def test_an_open_session_has_no_duration(self, factory: Any, open_session: int) -> None:
        """NULL, not 0. A zero would say the load took no time, which is a claim; NULL
        says the question does not have an answer yet, which is the truth."""
        assert _row(factory, open_session).duration_s is None

    def test_the_duration_appears_when_the_session_ends(
        self, factory: Any, open_session: int
    ) -> None:
        with factory() as db:
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == open_session)
                .values(status="COMPLETED", ended_at=AT + timedelta(minutes=12, seconds=30))
            )
            db.commit()
        assert _row(factory, open_session).duration_s == 750

    def test_the_duration_cannot_be_written_independently_of_the_timestamps(
        self, factory: Any, open_session: int
    ) -> None:
        """The reason it is a generated column rather than an application field.

        The finalize path is reached from four places, and a duration any of them can
        set is a duration one of them will eventually set wrongly — invisibly, because
        a wrong duration looks exactly like a right one. Postgres refuses the write.
        """
        with factory() as db, pytest.raises(sa.exc.ProgrammingError):
            db.execute(
                sa.update(SessionRow).where(SessionRow.id == open_session).values(duration_s=99)
            )

    def test_a_corrected_end_time_recomputes_the_duration(
        self, factory: Any, open_session: int
    ) -> None:
        """Follows from the column being generated, and worth pinning: an end time
        fixed after the fact must not leave the old duration behind."""
        for minutes, expected in ((10, 600), (25, 1500)):
            with factory() as db:
                db.execute(
                    sa.update(SessionRow)
                    .where(SessionRow.id == open_session)
                    .values(ended_at=AT + timedelta(minutes=minutes))
                )
                db.commit()
            assert _row(factory, open_session).duration_s == expected


class TestRecovery:
    def test_restoring_counters_from_events_also_restores_the_clock(
        self, factory: Any, open_session: int
    ) -> None:
        """FS-1101 rebuilds counters from the event log after a crash. A row whose
        totals came from its events but whose `last_count_at` survived the crash would
        name a moment its own event log does not contain."""
        crossed = AT + timedelta(minutes=7)
        with factory() as db:
            db.add(
                CountEvent(
                    session_id=open_session,
                    camera_id=None,
                    track_id=51,
                    vehicle_label="Vehicle 1",
                    type="LOAD",
                    ts=crossed,
                    confidence=0.8,
                )
            )
            # A plausible post-crash row: stale totals, and a clock from before it.
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == open_session)
                .values(loaded_count=0, last_count_at=AT - timedelta(hours=1))
            )
            db.commit()

        with factory() as db:
            restore_counters_from_events(db, open_session)
            db.commit()

        row = _row(factory, open_session)
        assert row.loaded_count == 1
        assert row.last_count_at == crossed

    def test_a_session_with_no_events_has_no_last_count(
        self, factory: Any, open_session: int
    ) -> None:
        """The NULL has to survive recovery too. A load that counted nothing must not
        come back from a restart claiming it counted at the moment of the restart."""
        with factory() as db:
            restore_counters_from_events(db, open_session)
            db.commit()
        row = _row(factory, open_session)
        assert row.loaded_count == 0
        assert row.last_count_at is None


class TestTheRowCarriesWhatAnOperatorNeeds:
    def test_every_detail_the_operator_asked_for_is_on_the_row(
        self, factory: Any, open_session: int
    ) -> None:
        """Named one by one rather than trusted to the model. Each of these has to
        survive a schema change, and a `hasattr` sweep would pass on a column that had
        been renamed out from under the API."""
        EventCommitter(factory, publisher=None).commit(_draft(open_session, track=61, at=AT))
        with factory() as db:
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == open_session)
                .values(status="COMPLETED", ended_at=AT + timedelta(minutes=5))
            )
            db.commit()

        row = _row(factory, open_session)
        assert row.started_at == AT
        assert row.ended_at == AT + timedelta(minutes=5)
        assert row.duration_s == 300
        assert row.last_count_at == AT
        assert row.loaded_count == 1
        assert row.removed_count == 0
        assert row.net_count == 1
        assert row.human_count == 0
        assert row.vehicle_count == 0
        assert row.animal_count == 0
        assert row.vehicle_label == "Vehicle 1"
        assert row.status == "COMPLETED"
        assert row.mode == "MANUAL"
        assert row.type == "LIVE"

    def test_the_count_is_reconstructable_from_the_event_log(
        self, factory: Any, open_session: int
    ) -> None:
        """The counters are a cache; `count_events` is the record (DR-103). Storing the
        count "in the table" is only worth anything if the two agree."""
        committer = EventCommitter(factory, publisher=None)
        for track in (71, 72, 73):
            committer.commit(_draft(open_session, track=track, at=AT))
        committer.commit(_draft(open_session, track=71, at=AT, kind="REMOVE"))

        with factory() as db:
            events = (
                db.execute(select(CountEvent.type).where(CountEvent.session_id == open_session))
                .scalars()
                .all()
            )
        row = _row(factory, open_session)
        assert sorted(events) == ["LOAD", "LOAD", "LOAD", "REMOVE"]
        assert row.loaded_count == events.count("LOAD")
        assert row.removed_count == events.count("REMOVE")
        assert row.net_count == 2
