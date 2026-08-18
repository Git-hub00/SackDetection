"""SAC-8 AC2/AC3/AC4: atomic event commit, duplicate suppression, failure honesty.

Runs against real PostgreSQL — the UNIQUE constraint and transaction
semantics under test are database behavior, not Python behavior.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.db import make_session_factory
from app.models import Alert, CountEvent, SessionRow
from app.services.events import (
    EventCommitter,
    EventDraft,
    recompute_counters,
    restore_counters_from_events,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

TS = datetime(2026, 8, 14, 10, 0, 0, tzinfo=UTC)


class SpyPublisher:
    def __init__(self, fail: bool = False) -> None:
        self.published: list[tuple[str, str]] = []
        self.fail = fail

    def publish(self, channel: str, message: bytes | str) -> object:
        if self.fail:
            raise ConnectionError("redis down")
        self.published.append((channel, message if isinstance(message, str) else message.decode()))
        return 1


class ExplodingSession:
    """Delegates everything to a real session but detonates on execute() —
    simulates the DB dying between the event INSERT and the counter UPDATE."""

    def __init__(self, real: Session) -> None:
        self._real = real

    def add(self, obj: object) -> None:
        self._real.add(obj)

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("simulated write failure mid-transaction")

    def commit(self) -> None:
        self._real.commit()

    def rollback(self) -> None:
        self._real.rollback()

    def close(self) -> None:
        self._real.close()


@pytest.fixture()
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


@pytest.fixture()
def session_id(factory: Any) -> int:
    with factory() as db:
        row = SessionRow(type="LIVE", vehicle_label="Vehicle 1", status="ACTIVE", notes=[])
        db.add(row)
        db.commit()
        return row.id


def _draft(session_id: int, *, track: int = 1, type_: str = "LOAD", camera: int | None = None):
    return EventDraft(
        session_id=session_id,
        camera_id=camera,
        track_id=track,
        vehicle_label="Vehicle 1",
        type=type_,  # type: ignore[arg-type]
        ts=TS,
        confidence=0.9,
    )


def _counters(factory: Any, session_id: int) -> tuple[int, int, int]:
    with factory() as db:
        row = db.execute(
            select(SessionRow.loaded_count, SessionRow.removed_count, SessionRow.net_count).where(
                SessionRow.id == session_id
            )
        ).one()
        return tuple(row)  # type: ignore[return-value]


def test_commit_is_atomic_and_publishes_after_commit(factory: Any, session_id: int) -> None:
    spy = SpyPublisher()
    committer = EventCommitter(factory, spy)

    result = committer.commit(_draft(session_id, track=1))
    assert result.status == "committed"
    assert (result.loaded, result.removed, result.net) == (1, 0, 1)
    assert _counters(factory, session_id) == (1, 0, 1)
    with factory() as db:
        assert db.execute(select(sa.func.count(CountEvent.id))).scalar_one() == 1

    # The push carries the durable, post-commit numbers (FS-305).
    assert len(spy.published) == 1
    channel, payload = spy.published[0]
    assert channel == "ws:events"
    message = json.loads(payload)
    assert message["t"] == "count"
    assert (message["loaded"], message["removed"], message["net"]) == (1, 0, 1)
    assert message["event"] == "LOAD"


def test_duplicate_commit_is_idempotent_noop(factory: Any, session_id: int) -> None:
    spy = SpyPublisher()
    committer = EventCommitter(factory, spy)

    assert committer.commit(_draft(session_id, track=7)).status == "committed"
    dup = committer.commit(_draft(session_id, track=7))
    assert dup.status == "duplicate"
    assert _counters(factory, session_id) == (1, 0, 1)
    assert len(spy.published) == 1  # no second push for a suppressed duplicate


def test_load_then_remove_nets_out(factory: Any, session_id: int) -> None:
    committer = EventCommitter(factory, SpyPublisher())
    committer.commit(_draft(session_id, track=1, type_="LOAD"))
    committer.commit(_draft(session_id, track=2, type_="LOAD"))
    committer.commit(_draft(session_id, track=1, type_="REMOVE"))
    assert _counters(factory, session_id) == (2, 1, 1)


def test_same_track_load_and_remove_both_allowed(factory: Any, session_id: int) -> None:
    # The dedup key includes the event type: (track, LOAD) and (track, REMOVE)
    # are distinct facts; a second REMOVE for the same track is suppressed.
    committer = EventCommitter(factory, SpyPublisher())
    assert committer.commit(_draft(session_id, track=3, type_="LOAD")).status == "committed"
    assert committer.commit(_draft(session_id, track=3, type_="REMOVE")).status == "committed"
    assert committer.commit(_draft(session_id, track=3, type_="REMOVE")).status == "duplicate"
    assert _counters(factory, session_id) == (1, 1, 0)


def test_write_failure_changes_nothing_and_raises_system_alert(
    factory: Any, session_id: int
) -> None:
    spy = SpyPublisher()
    calls = {"n": 0}

    def exploding_factory() -> Any:
        calls["n"] += 1
        real = factory()
        return ExplodingSession(real) if calls["n"] == 1 else real

    committer = EventCommitter(exploding_factory, spy)  # type: ignore[arg-type]
    result = committer.commit(_draft(session_id, track=9))

    assert result.status == "failed"
    assert _counters(factory, session_id) == (0, 0, 0)
    with factory() as db:
        assert db.execute(select(sa.func.count(CountEvent.id))).scalar_one() == 0
        alert = db.execute(select(Alert)).scalars().one()
        assert alert.code == "SYSTEM"
        assert alert.severity == "red"
        assert "count unchanged" in alert.message
    assert spy.published == []  # nothing was pushed for a non-durable count


def test_unknown_event_type_is_rejected_before_touching_counters(
    factory: Any, session_id: int
) -> None:
    # The runtime guard: a junk type must never reach the counter ternary,
    # where it would corrupt the counters == event-log invariant (FS-1101).
    spy = SpyPublisher()
    committer = EventCommitter(factory, spy)
    result = committer.commit(_draft(session_id, track=1, type_="CORRECTION"))
    assert result.status == "failed"
    assert _counters(factory, session_id) == (0, 0, 0)
    with factory() as db:
        assert db.execute(select(sa.func.count(CountEvent.id))).scalar_one() == 0
        alert = db.execute(select(Alert)).scalars().one()
        assert alert.code == "SYSTEM" and "invalid event type" in alert.message
    assert spy.published == []
    with factory() as db:
        assert recompute_counters(db, session_id) == (0, 0)


def test_db_level_failure_rolls_back_the_flushed_insert(factory: Any, session_id: int) -> None:
    # Real DB-level atomicity: the INSERT autoflushes to PostgreSQL, then the
    # counter UPDATE fails server-side (integer out of range) — the flushed
    # insert must roll back with it.
    with factory() as db:
        db.execute(
            text("UPDATE sessions SET loaded_count = 2147483647 WHERE id = :id"),
            {"id": session_id},
        )
        db.commit()
    spy = SpyPublisher()
    committer = EventCommitter(factory, spy)
    result = committer.commit(_draft(session_id, track=21))
    assert result.status == "failed"
    with factory() as db:
        assert db.execute(select(sa.func.count(CountEvent.id))).scalar_one() == 0
        loaded = db.execute(
            select(SessionRow.loaded_count).where(SessionRow.id == session_id)
        ).scalar_one()
        assert loaded == 2147483647  # unchanged
        alert = db.execute(select(Alert)).scalars().one()
        assert alert.code == "SYSTEM"
    assert spy.published == []


def test_a_missing_session_is_never_reported_as_a_duplicate(factory: Any) -> None:
    """The property that matters: `duplicate` asserts the event is already durably
    stored, so answering it for a session that does not exist would silently drop a
    count.

    The answer is `refused` rather than `failed` since SAC-50. Both are honest about
    nothing being stored, but `failed` events are retried, and a session that does not
    exist will never come into existence — so retrying grows the queue forever with
    an event that can never land. The session-open guard now runs before the insert,
    so this case and the finalised-session case give the same answer.
    """
    spy = SpyPublisher()
    committer = EventCommitter(factory, spy)
    result = committer.commit(_draft(999_999, track=1))
    assert result.status == "refused"
    assert result.status != "duplicate"
    assert spy.published == []


def test_publish_failure_does_not_lose_the_count(factory: Any, session_id: int) -> None:
    committer = EventCommitter(factory, SpyPublisher(fail=True))
    result = committer.commit(_draft(session_id, track=4))
    assert result.status == "committed"  # count durable; dashboard resyncs (FS-707)
    assert _counters(factory, session_id) == (1, 0, 1)


def test_recompute_matches_stored_counters(factory: Any, session_id: int) -> None:
    committer = EventCommitter(factory, SpyPublisher())
    for track in (1, 2, 3):
        committer.commit(_draft(session_id, track=track, type_="LOAD"))
    committer.commit(_draft(session_id, track=2, type_="REMOVE"))

    with factory() as db:
        assert recompute_counters(db, session_id) == (3, 1)

    # Corrupt the stored counters, then restore from the event log (FS-1101).
    with factory() as db:
        db.execute(text("UPDATE sessions SET loaded_count = 42 WHERE id = :id"), {"id": session_id})
        db.commit()
    with factory() as db:
        assert restore_counters_from_events(db, session_id) == (3, 1)
        db.commit()
    assert _counters(factory, session_id) == (3, 1, 2)
