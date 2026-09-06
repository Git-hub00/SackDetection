"""The alert surface — FS-602, FS-604, and the count-write failure that reached no screen.

`docs/failure-messages.md` row 2j: a count event whose write fails raises *"Event write
failed — count unchanged"*, the row is served by `GET /api/alerts` and carried on
`SessionDetail.alerts`, **and nothing in the browser fetched either**. So the sack was
counted, the total was low by one, and no screen said so.

These tests are written against the two facts that made that possible and that must not
come back:

1. **"Still happening" and "nobody has looked" are different questions.** The FS-602 banner
   strip renders the first; the FS-604 queue renders the second. Answering either with the
   other is what removed the "Camera Offline" banner from a camera that was still down.
2. **The count-write failure is not on the banner strip and never can be.** It is written
   closed, because the write failed at an instant. Its surfaces are the load's own page and
   the review queue, and a test that only checked the banner strip would have passed over
   the P1 it was written for.

Driven through the REAL committer against real PostgreSQL wherever the question is what a
write failure produces. The message this closes was correct in `events.py` and reached no
screen, so a test that constructs the alert row by hand proves the serialiser and nothing
about the path that writes it.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.db import make_session_factory
from app.models import Alert, Camera, CountEvent, LoadingArea, SessionRow
from app.schemas.api import AlertOut
from app.services import count_integrity
from app.services.alerts import CATALOGUE, AlertService
from app.services.events import EventCommitter, EventDraft
from app.vision.counting_fsm import FsmEvent
from app.vision.pipeline import FIXED_BED_KEY, CameraPipeline
from app.vision.stream import Frame
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

TS = datetime(2026, 8, 14, 10, 0, 0, tzinfo=UTC)
#: A SECOND crossing. Distinct from `TS` because a crossing is part of the sack
#: identity: two drafts differing only in truck are two sacks, and two differing only
#: in instant are also two sacks. A retry re-commits one draft and keeps its own `ts`.
TS2 = TS + timedelta(seconds=90)


class SpyPublisher:
    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    def publish(self, channel: str, message: bytes | str) -> object:
        self.published.append((channel, message if isinstance(message, str) else message.decode()))
        return 1


class BrokenSession:
    """A real session that refuses the counter UPDATE.

    The same shape as `test_events.ExplodingSession`, restated here rather than imported:
    that file's copy is part of its own fixture set and a shared helper between two test
    modules is a helper that gets widened for one of them.
    """

    def __init__(self, real: Any) -> None:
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


def _seed(factory: Any, *, loaded: int = 9) -> tuple[int, int]:
    """One loading point, one camera, one open live load. Returns (camera_id, session_id)."""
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
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 1",
            status="ACTIVE",
            loaded_count=loaded,
            removed_count=0,
            started_at=TS - timedelta(minutes=30),
            notes=[],
        )
        db.add(row)
        db.commit()
        return int(camera.id), int(row.id)


@dataclass
class _AlertLike:
    """A row shaped like `count_integrity.AlertRow` and nothing more.

    Used only where the question is what the READER does with a given ``extra`` — including
    the shapes no writer produces but JSONB permits. Where the question is what the write
    path produces, these tests drive the real committer instead.

    ``extra`` is deliberately typed `Any`: the whole point is the values the column allows
    and the protocol's ``dict | None`` does not.
    """

    code: str
    message: str
    started_at: datetime
    camera_id: int | None
    extra: Any


class _PipelineFields:
    """Exactly the four fields `CameraPipeline._draft` reads off ``self``.

    A stand-in rather than a whole `CameraPipeline`, which needs a detector, a tracker, an
    FSM and a frame source to construct. What matters is that the draft is built by the
    PRODUCTION constructor, so this carries the pipeline's fields and nothing else.

    ``vehicle_label`` is ONE field, exactly as it is on the real pipeline — which is the
    point. It is allocated once per session and stamped onto every draft the session
    produces, so a fixture cannot use it to tell two trucks apart, because production
    cannot either.
    """

    def __init__(self, session_id: int, camera_id: int | None, label: str = "Vehicle 1") -> None:
        self.session_id = session_id
        self.camera_id = camera_id
        self.vehicle_label = label
        self.source_tag = "LIVE"


def _draft(
    session_id: int,
    camera_id: int | None,
    *,
    track: int = 4,
    type_: str = "LOAD",
    vehicle_key: str | None = "veh-1",
    at: datetime = TS,
    label: str = "Vehicle 1",
) -> EventDraft:
    """One decided count, built the way a camera worker builds it.

    Through `CameraPipeline._draft`, deliberately, and this is round three's blocker written
    as a fixture rule. The version this replaces constructed `EventDraft` directly with a
    per-truck ``vehicle`` argument — so the tests exercised a distinction the mill cannot
    produce, and the identity built on ``vehicle_label`` passed a suite while being a
    per-session constant in the field. Building through the pipeline's own constructor means
    this fixture can express only what a camera worker can express: one label per session,
    and ``vehicle_key`` as the per-truck discriminator.

    It also means a `_draft` that stops threading ``vehicle_key`` onto the draft FAILS these
    tests rather than passing them, which is the property the old fixture lacked.

    ``at`` is the crossing's instant. Two calls that differ only in ``at`` are two genuine
    crossings; re-committing ONE returned draft is a retry of one crossing.
    """
    frame = Frame(
        image=np.zeros((1, 1, 3), dtype=np.uint8),
        ts=at.timestamp(),
        video_ts=at.timestamp() - 1_000.0,
        index=0,
    )
    event = FsmEvent(
        kind=type_,  # type: ignore[arg-type]
        track_id=track,
        vehicle_key=vehicle_key,  # type: ignore[arg-type]
        ts=frame.video_ts,
        confidence=0.9,
    )
    return CameraPipeline._draft(_PipelineFields(session_id, camera_id, label), event, frame)  # type: ignore[arg-type]


def _lost_sack(
    factory: Any,
    session_id: int,
    *,
    track: int,
    camera_id: int | None = None,
    type_: str = "LOAD",
    at: datetime = TS,
    resolved_at: str | None = None,
    vehicle_key: str | None = "veh-1",
    crossing_at: datetime | None = TS,
    label: str | None = "Vehicle 1",
) -> int:
    """One count-write alert row, shaped exactly as `_raise_system_alert` writes it.

    Written by hand where the question is what the SENTENCE says about a given set of rows,
    and driven through the real committer wherever the question is what the write path
    produces. Both matter: the sentence has to be right over rows a deployed database
    already holds, and the write path has to stop producing one row per frame.
    """
    extra: dict[str, Any] = {
        "fault": count_integrity.COUNT_WRITE_FAULT,
        count_integrity.EVENT_TYPE: type_,
        count_integrity.TRACK_ID: track,
        count_integrity.ATTEMPTS: 1,
    }
    # Defaults match `_draft`'s, so a row written here and a draft committed there are the
    # same sack. `vehicle_key=None` / `crossing_at=None` write the shape an OLDER BUILD
    # produced — a row that cannot be attributed to a truck, or to a crossing — which is
    # what a deployed database already holds and what the floor form of the sentence exists
    # for. `label` is written for a reader of the queue and is part of no key.
    if vehicle_key is not None:
        extra[count_integrity.VEHICLE_KEY] = vehicle_key
    if crossing_at is not None:
        extra[count_integrity.CROSSING_TS] = count_integrity.crossing_stamp(crossing_at)
    if label is not None:
        extra[count_integrity.VEHICLE] = label
    if resolved_at is not None:
        extra[count_integrity.RESOLVED_AT] = resolved_at
    with factory() as db:
        row = Alert(
            session_id=session_id,
            camera_id=camera_id,
            code="SYSTEM",
            severity="red",
            message=f"Event write failed — count unchanged: track {track}",
            started_at=at,
            ended_at=at,
            extra=extra,
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _break_one_write(factory: Any) -> Any:
    """A factory whose FIRST session cannot execute. Every later one is real."""
    calls = {"n": 0}

    def broken() -> Any:
        calls["n"] += 1
        real = factory()
        return BrokenSession(real) if calls["n"] == 1 else real

    return broken


#: Row 2j's own trigger, in SQL: *"Break the `count_events` insert."*
#:
#: A real database trigger rather than a stubbed session, and the difference matters for
#: SAC-91. The retry queue's actual situation is a database that refuses the count while
#: still accepting the alert row saying so — they are separate transactions, and the usual
#: causes (a constraint, one full tablespace, a statement timeout on the hot table) hit one
#: and not the other. `BrokenSession` refuses *every* statement, so it cannot express five
#: consecutive failed attempts, which is exactly what one frame-by-frame drain of the retry
#: queue looks like. It is also the only shape a browser can be driven against.
_REFUSE_INSERTS = """
CREATE OR REPLACE FUNCTION refuse_count_events() RETURNS trigger AS $fn$
BEGIN RAISE EXCEPTION 'simulated write failure mid-transaction'; END;
$fn$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS refuse_count_events ON count_events;
CREATE TRIGGER refuse_count_events BEFORE INSERT ON count_events
FOR EACH ROW EXECUTE FUNCTION refuse_count_events();
"""

_ALLOW_INSERTS = "DROP TRIGGER IF EXISTS refuse_count_events ON count_events;"


def _refuse_count_events(factory: Any) -> None:
    with factory() as db:
        db.execute(sa.text(_REFUSE_INSERTS))
        db.commit()


def _allow_count_events(factory: Any) -> None:
    with factory() as db:
        db.execute(sa.text(_ALLOW_INSERTS))
        db.commit()


# ── The load's own page ─────────────────────────────────────────────────────


class TestTheLoadSaysItsTotalIsShort:
    """Row 2j, from the write failure to the payload a browser reads."""

    def test_a_real_write_failure_puts_a_sentence_on_the_loads_payload(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory)
        committer = EventCommitter(_break_one_write(factory), SpyPublisher())

        assert committer.commit(_draft(session_id, camera_id)).status == "failed"

        with factory() as db:
            alerts = list(db.execute(select(Alert)).scalars())
            # The count really is unchanged: this is the fact the sentence is about.
            assert db.execute(sa.select(sa.func.count(CountEvent.id))).scalar_one() == 0
        said = count_integrity.sentence(alerts)
        assert said is not None
        # Mill-owner English about sacks and totals, not a driver's exception. The alert's
        # own message ends in the exception text and is the machine record; this is what a
        # person on the weighbridge reads.
        assert "could not be saved" in said
        assert "lower than what was counted" in said
        assert "weighbridge" in said
        assert "simulated write failure" not in said, "the exception must not reach the mill"

    def test_the_sentence_is_pinned_word_for_word(self, factory: Any) -> None:
        """Both numbers of it, against literals.

        The same rule `alerts.py` states about the FS-601 banner strings: these are the
        operator-facing text, so they are asserted as text. A mutation that dropped the
        singular branch put "1 sacks counted on this load" in front of a mill and every
        test still passed — measured, and this is the test that closes it.
        """
        _, session_id = _seed(factory)
        _lost_sack(factory, session_id, track=7)
        with factory() as db:
            one = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert one == (
            "A sack counted on this load could not be saved, so this total may be lower "
            "than what was counted. Check it against the weighbridge before you use this "
            "figure."
        )

        # A SECOND sack, not a second attempt at the first — see the test below, which is
        # the one that used to pass for the wrong reason.
        _lost_sack(factory, session_id, track=8, at=TS + timedelta(seconds=1))
        with factory() as db:
            two = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert two == (
            "2 sacks counted on this load could not be saved, so this total may be lower "
            "than what was counted. Check it against the weighbridge before you use this "
            "figure."
        )

    def test_a_row_with_no_sack_on_it_gives_a_floor_and_says_so(self, factory: Any) -> None:
        """SAC-91. A legacy row cannot say which sack, so the sentence must not name a count.

        Rows written before `extra` carried anything are sitting in deployed databases —
        the pilot's own table is six of them with `extra` NULL — and counting them was how
        one lost sack came to be reported as five. They are still worth a sentence, because
        the load really is short; what they cannot support is a number.
        """
        _, session_id = _seed(factory)
        with factory() as db:
            for offset in (0, 1, 2):
                db.add(
                    Alert(
                        session_id=session_id,
                        code="SYSTEM",
                        severity="red",
                        message="Event write failed — count unchanged: reset",
                        started_at=TS + timedelta(seconds=offset),
                        ended_at=TS + timedelta(seconds=offset),
                        extra=None,
                    )
                )
            db.commit()
            said = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert said == (
            "At least one sack counted on this load could not be saved, and the record does "
            "not say how many. This total may be lower than what was counted. Check it "
            "against the weighbridge before you use this figure."
        )
        assert "3 sacks" not in said, "three rows with no identity are not three sacks"

    def test_the_alert_row_carries_which_count_went_missing(self, factory: Any) -> None:
        """The event never landed, so this row is the only record that it existed.

        Without `event_type` and `track_id` on it, a reviewer reading the queue knows a
        count was lost and cannot say which — and there is nothing in `count_events` to
        join to, because the whole point is that the insert did not happen.
        """
        camera_id, session_id = _seed(factory)
        committer = EventCommitter(_break_one_write(factory), SpyPublisher())
        committer.commit(_draft(session_id, camera_id, track=41, type_="REMOVE"))

        with factory() as db:
            row = db.execute(select(Alert)).scalars().one()
        assert row.code == "SYSTEM"
        assert row.severity == "red"
        assert (row.extra or {})["fault"] == count_integrity.COUNT_WRITE_FAULT
        assert (row.extra or {})["event_type"] == "REMOVE"
        assert (row.extra or {})["track_id"] == 41

    def test_a_clean_load_gains_nothing(self, factory: Any) -> None:
        """The half most likely to be broken by an over-eager fix.

        A mark on every load is worth exactly what no mark is worth. This is the test that
        fails if the sentence is ever built from "this load has alerts" rather than from
        "this load lost a count".
        """
        camera_id, session_id = _seed(factory)
        committer = EventCommitter(factory, SpyPublisher())
        assert committer.commit(_draft(session_id, camera_id)).status == "committed"

        with factory() as db:
            assert count_integrity.sentence(list(db.execute(select(Alert)).scalars())) is None

    def test_an_uncertainty_is_not_a_lost_count(self, factory: Any) -> None:
        """A flagged crossing says CHECK this event; a lost write says the total is WRONG.

        Both are alerts on the load. Collapsing them would put "check the weighbridge" on
        every ambiguous carry, which is the same as putting it on none.
        """
        camera_id, session_id = _seed(factory)
        alerts = AlertService(factory)
        alerts.raise_uncertainty(
            "UNCERTAIN_CROSSING",
            session_id=session_id,
            camera_id=camera_id,
            message="a sack going onto the truck could not be judged with confidence",
        )
        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        assert rows, "the uncertainty was written"
        assert count_integrity.sentence(rows) is None

    def test_a_storage_alert_is_not_a_lost_count(self, factory: Any) -> None:
        """SYSTEM covers three unrelated faults; only one of them means the total is short.

        Keyed on the marker AND the code, so a STORAGE-shaped SYSTEM row on a load cannot
        make its page claim a sack went missing.
        """
        _, session_id = _seed(factory)
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    code="SYSTEM",
                    severity="red",
                    message="the plant clock stepped 4 s backwards",
                    started_at=TS,
                    ended_at=TS,
                )
            )
            db.commit()
            assert count_integrity.sentence(list(db.execute(select(Alert)).scalars())) is None

    def test_a_row_written_before_the_marker_existed_is_still_recognised(
        self, factory: Any
    ) -> None:
        """A deployed database already holds these rows, with no `extra` on them.

        A load whose total is short must not stop saying so because the build that wrote
        its alert was older than the marker.
        """
        _, session_id = _seed(factory)
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: connection reset",
                    started_at=TS,
                    ended_at=TS,
                    extra=None,
                )
            )
            db.commit()
            said = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert said is not None

    def test_two_lost_sacks_are_two_and_not_a_count_of_attempts(self, factory: Any) -> None:
        """Two DIFFERENT sacks. Two is the answer, and it is about sacks.

        The number has to move with the sacks, not with the rows — which is the half the
        test below pins from the other side.
        """
        _, session_id = _seed(factory)
        _lost_sack(factory, session_id, track=5, at=TS + timedelta(seconds=5))
        _lost_sack(factory, session_id, track=6, at=TS + timedelta(seconds=6))
        with factory() as db:
            said = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert said is not None
        assert said.startswith("2 sacks counted on this load could not be saved")
        assert "may be lower" in said
        assert "short by 2" not in said

    def test_five_rows_for_one_sack_say_one_sack(self, factory: Any) -> None:
        """SAC-91, the defect this file shipped with, pinned from the reporting end.

        `_drain_retry_queue` re-attempts every queued draft once per frame, and the first
        version of `count_integrity` counted alert rows. So one lost sack said *"5 sacks
        counted on this load could not be saved"*, and the operator went to the weighbridge
        hunting four sacks that were never lost. Six rows in 69 seconds were measured on one
        pilot session.

        Written as five separate rows on purpose, rather than as five calls to the writer:
        this pins the READER independently of whether the writer coalesces, because a
        worker restart loses the in-memory retry queue and can legitimately write a second
        row for the same sack. The count must be right either way.
        """
        _, session_id = _seed(factory)
        for offset in range(5):
            _lost_sack(factory, session_id, track=12, at=TS + timedelta(seconds=offset))
        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 5, "the rows are all there — this is about what they are counted as"
        assert said is not None
        assert said.startswith("A sack counted on this load could not be saved"), said
        assert "5 sacks" not in said
        assert "2 sacks" not in said

    def test_the_same_track_on_two_cameras_is_two_sacks(self, factory: Any) -> None:
        """Track ids are per camera, so the camera is part of the sack's identity.

        Dropping it from the key would fold two cameras' losses into one on a cross-checked
        load — an undercount of the undercount, on the one screen that exists to state it.
        """
        camera_id, session_id = _seed(factory)
        _lost_sack(factory, session_id, track=3, camera_id=camera_id)
        _lost_sack(factory, session_id, track=3, camera_id=None, at=TS + timedelta(seconds=1))
        with factory() as db:
            said = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert said is not None
        assert said.startswith("2 sacks counted on this load could not be saved"), said

    def test_a_resolved_row_stops_the_load_claiming_a_shortfall(self, factory: Any) -> None:
        """SAC-91's other half, at the reader. A recovered sack is not an outstanding one."""
        _, session_id = _seed(factory)
        _lost_sack(factory, session_id, track=21, resolved_at="2026-08-14T10:00:05+00:00")
        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        assert len(rows) == 1, "the record of the episode stays for the FS-604 queue"
        assert count_integrity.sentence(rows) is None
        # And it is still recognised as the same kind of episode — the queue renders it.
        assert count_integrity.is_count_write_failure(rows[0])
        assert not count_integrity.is_outstanding(rows[0])

    def test_one_recovered_sack_beside_one_lost_one_counts_only_the_lost(
        self, factory: Any
    ) -> None:
        """The mixed case, which is the ordinary one while a retry queue is draining."""
        _, session_id = _seed(factory)
        _lost_sack(factory, session_id, track=31, resolved_at="2026-08-14T10:00:05+00:00")
        _lost_sack(factory, session_id, track=32, at=TS + timedelta(seconds=1))
        with factory() as db:
            said = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert said is not None
        assert said.startswith("A sack counted on this load could not be saved"), said

    def test_an_uncertainty_carrying_the_marker_is_still_not_a_short_count(
        self, factory: Any
    ) -> None:
        """The one guard, pinned — MY-1 and M2b.

        Two copies of this rule used to exist, one in SQL in `_count_integrity` and one in
        Python in `is_count_write_failure`, and a mutation deleting EITHER survived the whole
        suite: each was justified by the other being tested and neither was. The SQL copy is
        gone; this is the test the survivor never had.

        An uncertainty says an event inside the count is doubtful. This sentence says the
        count is missing one, and sends somebody to a weighbridge. A row filed under another
        code must not be able to produce it, however it is marked.
        """
        _, session_id = _seed(factory)
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    code="UNCERTAIN_CROSSING",
                    severity="orange",
                    # Both routes into the predicate at once: the structural marker AND the
                    # message prefix the legacy fallback keys on. Neither may get in.
                    message="Event write failed — count unchanged: not really",
                    started_at=TS,
                    ended_at=TS,
                    extra={
                        "fault": count_integrity.COUNT_WRITE_FAULT,
                        count_integrity.EVENT_TYPE: "LOAD",
                        count_integrity.TRACK_ID: 4,
                    },
                )
            )
            db.commit()
            rows = list(db.execute(select(Alert)).scalars())
        assert count_integrity.is_count_write_failure(rows[0]) is False
        assert count_integrity.sentence(rows) is None


class TestTheDeliberateSilenceOverAGenuineZeroIsUntouched:
    """`counting_region.py` case 2: a region existed throughout and nothing crossed it.

    That is a real answer to a real question, and it says NOTHING — "a warning on every
    zero is worth exactly as much as no warning at all". Five states, one of them silent
    on purpose, and this change must not make that silence noisy.

    Held by construction rather than by care: this work added no note kind and writes
    nothing to `sessions.notes`. The test is here so that stays true — a later version that
    reached for the note channel would have to break this to do it.
    """

    def test_a_genuine_zero_gains_no_note_and_no_sentence(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory, loaded=0)
        # A whole clean run: the sink works, and nothing crossed. There is nothing to say.
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            assert row.notes == [], "the seed starts with an empty record"
            assert count_integrity.sentence([]) is None

        # And a load that DID lose a count still gains no note — only the derived sentence,
        # which is computed from the alerts table and stored nowhere.
        EventCommitter(_break_one_write(factory), SpyPublisher()).commit(
            _draft(session_id, camera_id)
        )
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            assert row.notes == [], (
                "the count-integrity channel must not write to `sessions.notes` — "
                "`counting_region.py`'s deliberate silence lives on that channel"
            )

    def test_the_coverage_note_kinds_are_the_seven_that_are_meant_to_be_there(self) -> None:
        """The parity test's own set, restated as a guard on this change.

        `Caveats.tsx` holds `COUNT_NOTE_KINDS` and `FLAGGED_EVENT_NOTE_KINDS` and
        `test_unexplained_zero.py` / `test_upload_alerts.py` read them out of that file to
        prove the page renders every kind the server writes. Widening either list is how a
        new channel makes the old silence noisy, so this pins both exactly.

        `TRUCK_BED_GUESSED` is the fifth, and it is a *deliberate* widening rather than a
        drifted one: with no bed marked out and a detector that has no `vehicle` class the
        server now counts against the whole picture instead of counting nothing, and a
        guessed count rendered in the same silence as a measured one is the failure the four
        beside it exist to end. It is listed here as a literal for the same reason the other
        four are — the set is the contract, and a kind arriving without this line being
        edited is the drift this test is for.

        `TRUCK_BED_COVERS_WATCHED_PART` is the sixth (SAC-80), and it is deliberate in the
        same way and for a sharper reason: a truck bed traced over the whole of the watched
        part satisfies every one of the five checks above it individually, so that camera was
        reported in the SAME silence this class exists to protect — the silence that means "a
        real zero, measured". Widening the set is how a new channel makes the old silence
        noisy; this entry is the opposite, a state that was wrongly inside the silence being
        taken out of it.

        `WATCHED_PART_UNUSABLE` is the seventh, and it is the SIXTH one's fix leaving the same
        state inside the silence one shape over. The sixth is measured against the watched
        part, and that measurement answers "unanswerable" when the watched part is not a shape
        that can be measured — so for one round a camera in THAT state was returned to exactly
        the silence the sixth had just been taken out of. It is the sharpest case of the lot:
        membership is an even-odd ray cast, so the region really counted in is not the one
        drawn, and on a watched part with no area nothing can be inside it at all, which makes
        a count of zero certain rather than measured.
        """
        source = (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Caveats.tsx"
        ).read_text()
        coverage = source[source.index("export const COUNT_NOTE_KINDS = [") :]
        coverage = coverage[: coverage.index("]")]
        assert sorted(re.findall(r"'([A-Z_]+)'", coverage)) == [
            "NO_TRUCK_BED",
            "TRUCK_BED_COVERS_WATCHED_PART",
            "TRUCK_BED_GUESSED",
            "TRUCK_BED_NOT_WATCHED",
            "TRUCK_OUTSIDE_WATCHED_PART",
            "TRUCK_SEEN_PART_OF_THE_TIME",
            "WATCHED_PART_UNUSABLE",
        ]
        flagged = source[source.index("export const FLAGGED_EVENT_NOTE_KINDS = [") :]
        flagged = flagged[: flagged.index("]")]
        assert re.findall(r"'([A-Z_]+)'", flagged) == ["COUNTS_FLAGGED_AS_DOUBTFUL"]
        # SAC-130. The third list, pinned the same way and for the same reason.
        placement = source[source.index("export const LINE_PLACEMENT_NOTE_KINDS = [") :]
        placement = placement[: placement.index("]")]
        assert sorted(re.findall(r"'([A-Z_]+)'", placement)) == [
            "LINE_ALONG_PATH",
            "LINE_COUNT_WENT_BACKWARDS",
        ]

    def test_every_note_kind_the_server_writes_is_rendered_by_something(self) -> None:
        """No kind may be written to `sessions.notes` that no component matches.

        The general guard the three exact-set assertions above do not give. Each of those
        pins ONE list against ONE writer, so a NEW writer with a NEW kind and no list passes
        all of them — which is exactly what the first version of SAC-130 did: it wrote
        `LINE_COUNT_WENT_BACKWARDS` and `LINE_ALONG_PATH` to the record, added them to no
        list, and `Caveats.tsx:408` calls that case out by name — "A note kind nothing on
        screen matches is a note nobody sees."

        Read out of the two sources rather than imported, because the point is the
        correspondence between two files that cannot import each other.
        """
        source = (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Caveats.tsx"
        ).read_text()
        rendered = set()
        for declaration in (
            "export const COUNT_NOTE_KINDS = [",
            "export const FLAGGED_EVENT_NOTE_KINDS = [",
            "export const LINE_PLACEMENT_NOTE_KINDS = [",
        ):
            block = source[source.index(declaration) :]
            rendered.update(re.findall(r"'([A-Z_]+)'", block[: block.index("]")]))

        from app.services.line_placement import FAULT_KINDS

        written = set(FAULT_KINDS)
        assert written, "the fault constants must be discoverable, or this test proves nothing"
        assert written <= rendered, (
            f"{sorted(written - rendered)} is written to sessions.notes and matched by no "
            f"list in Caveats.tsx, so the server says the count is wrong and the page shows "
            f"nothing. Add it to a rendered kind list."
        )

    def test_the_load_page_actually_calls_the_line_placement_renderer(self) -> None:
        """A third declaration nothing renders would satisfy the test above and show the
        operator nothing — which is precisely what SAC-130's first version shipped.

        Copied from `test_upload_alerts.py::test_the_load_page_actually_calls_the_renderer`,
        which the project had already written for the note kind before this one and which was
        not copied the first time. It is the MINIMUM: a grep proves a string is in a file, and
        `frontend/src/__tests__/alerts.test.tsx` records why that is not enough — "a reviewer
        neutered the prop on five components while leaving the tag in place, and all five
        survived vitest and tsc, both exit 0". The real render lives there.
        """
        source = (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "LoadDetail.tsx"
        ).read_text(encoding="utf-8")
        assert "<LinePlacementNotes load={detail} />" in source
        assert "LinePlacementNotes" in source.split("from '../components/Caveats'", 1)[0], (
            "the component is rendered but never imported"
        )


# ── FS-602 and FS-604 are different questions ──────────────────────────────


class TestActiveAndUnreviewedAreNotTheSameList:
    def test_a_lost_count_is_unreviewed_and_never_active(self, factory: Any) -> None:
        """The reason a banner strip alone would not have closed row 2j.

        The row is written `ended_at = started_at` because the write failed at an instant
        rather than being an ongoing condition — so `active=true` will never return it,
        by design. Its surfaces are the load's page and the queue.
        """
        camera_id, session_id = _seed(factory)
        EventCommitter(_break_one_write(factory), SpyPublisher()).commit(
            _draft(session_id, camera_id)
        )
        with factory() as db:
            row = db.execute(select(Alert)).scalars().one()
        assert row.ended_at is not None, "closed as written — invisible to the banner strip"
        assert row.reviewed_at is None, "and in the FS-604 queue until somebody looks"

    def test_reviewing_an_offline_camera_leaves_its_banner_up(self, factory: Any) -> None:
        """FS-602: banners clear on condition END. `system.py` carries this scar.

        Driving the strip off `unreviewed` removed "Camera Offline — Sack Count May Be
        Incomplete" from a camera that was still down.
        """
        camera_id, _ = _seed(factory)
        service = AlertService(factory)
        opened = service.open_alert("CAMERA_OFFLINE", camera_id=camera_id)
        with factory() as db:
            row = db.get(Alert, opened.id)
            assert row is not None
            row.reviewed_at = datetime.now(UTC)
            db.commit()

        still_up = [a.id for a in service.active(camera_id=camera_id)]
        assert opened.id in still_up, "a read receipt is not the camera coming back"

        service.close_alert("CAMERA_OFFLINE", camera_id=camera_id)
        assert opened.id not in [a.id for a in service.active(camera_id=camera_id)]


# ── The words the catalogue owns ────────────────────────────────────────────


class TestTheCatalogueHeadingTravels:
    def test_every_catalogue_code_serialises_its_own_banner(self) -> None:
        """The strip renders `banner` verbatim, so a code without one renders a blank line.

        Asserted over the whole catalogue rather than one row: a code added to FS-601
        without a heading would otherwise ship a banner nobody can read.
        """
        for code, spec in CATALOGUE.items():
            out = AlertOut.model_validate(
                {
                    "id": 1,
                    "code": code,
                    "severity": spec.severity,
                    "message": "detail",
                    "started_at": TS,
                }
            )
            assert out.banner == spec.banner
            assert out.banner.strip() != ""

    def test_an_unknown_code_serialises_rather_than_taking_the_list_down(self) -> None:
        """One unrecognised row must not remove every other diagnosis from the screen."""
        out = AlertOut.model_validate(
            {
                "id": 1,
                "code": "NOT_IN_THE_CATALOGUE",
                "severity": "red",
                "message": "detail",
                "started_at": TS,
            }
        )
        assert out.banner == ""

    def test_the_offline_heading_is_the_sentence_the_fsd_quotes(self) -> None:
        out = AlertOut.model_validate(
            {
                "id": 1,
                "code": "CAMERA_OFFLINE",
                "severity": "red",
                "message": "nothing since 06:31",
                "started_at": TS,
            }
        )
        assert out.banner == "Camera Offline — Sack Count May Be Incomplete"


# ── Whether a retry is safe, which is a correctness question ────────────────


class TestReplayingAFailedDraftCannotDoubleCount:
    """FSD §13's retry queue already exists. This is the proof it cannot double-commit.

    A double count is the one error nothing downstream can detect — a total that is too
    high has no alert, no note and no gap to explain it — so the retry is only safe if
    FS-304's key makes a replay a no-op. `_drain_retry_queue`'s comment asserts exactly
    that and nothing tested it from the dangerous end.
    """

    def test_the_dangerous_case_the_key_has_to_cover(self, factory: Any) -> None:
        """The row landed and the CALLER saw a failure.

        This is the shape a dropped connection produces, and it is the one that would
        double-count if the key did not hold: the retry queue re-attempts a draft whose
        first attempt is already durable. The second attempt must answer `duplicate` and
        move nothing.
        """
        camera_id, session_id = _seed(factory)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=12)

        assert committer.commit(draft).status == "committed"
        with factory() as db:
            before = db.execute(
                select(SessionRow.loaded_count).where(SessionRow.id == session_id)
            ).scalar_one()

        # The pipeline replays the SAME draft object it queued, so this is the real
        # operation and not an approximation of it.
        assert committer.commit(draft).status == "duplicate"

        with factory() as db:
            after = db.execute(
                select(SessionRow.loaded_count).where(SessionRow.id == session_id)
            ).scalar_one()
            assert db.execute(sa.select(sa.func.count(CountEvent.id))).scalar_one() == 1
        assert after == before, "a replay must not move the total"

    def test_the_key_holds_when_no_camera_produced_the_frames(self, factory: Any) -> None:
        """Upload and catch-up drafts carry `camera_id = NULL`.

        Plain SQL UNIQUE treats every NULL as distinct, which would disable dedup exactly
        where replays happen. `NULLS NOT DISTINCT` is what stops that, and it is a
        property of the database rather than of Python — so it is asserted here against
        real PostgreSQL.
        """
        _, session_id = _seed(factory)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, None, track=88)

        assert committer.commit(draft).status == "committed"
        assert committer.commit(draft).status == "duplicate"
        with factory() as db:
            assert db.execute(sa.select(sa.func.count(CountEvent.id))).scalar_one() == 1

    def test_a_retry_that_finally_lands_leaves_the_total_right_and_the_load_unflagged(
        self, factory: Any
    ) -> None:
        """SAC-91. A recovered count is not a short one, and the page must stop saying it is.

        This test used to assert the opposite — *"the failed attempt is still on the
        record"* — and that assertion was the defect. A retry that succeeds left the load
        flagged red for ever over a total that was by then CORRECT: the same class of
        untruth as the silence this area exists to close, and it also destroyed the argument
        `Caveats.tsx` used for showing this one caveat in red, which was that the total "*is*
        smaller than what was observed, by a known mechanism". After a landed retry it is not.

        The ROW stays, stamped. FS-604 says nothing auto-expires from the queue, and a write
        that failed and recovered is an episode a reviewer should see. What it is not is a
        reason to send anybody to a weighbridge.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(_break_one_write(factory), SpyPublisher())
        draft = _draft(session_id, camera_id, track=3)

        assert committer.commit(draft).status == "failed"
        assert committer.commit(draft).status == "committed"

        with factory() as db:
            assert db.execute(sa.select(sa.func.count(CountEvent.id))).scalar_one() == 1
            assert (
                db.execute(
                    select(SessionRow.loaded_count).where(SessionRow.id == session_id)
                ).scalar_one()
                == 1
            )
            rows = list(db.execute(select(Alert)).scalars())
        assert len(rows) == 1, "the episode is still on the record for the review queue"
        assert (rows[0].extra or {}).get(count_integrity.RESOLVED_AT) is not None
        assert "retried and stored" in rows[0].message
        assert count_integrity.sentence(rows) is None, "the total is right; nothing to say"

    def test_a_duplicate_answer_clears_the_flag_too(self, factory: Any) -> None:
        """`duplicate` is FS-304 saying the event IS stored, so the load is not short.

        This is the answer `_drain_retry_queue` gets most often on a draft whose first
        attempt landed after the caller had already seen a failure. Leaving it out would
        leave the red flag standing on exactly the loads that recovered.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=77)

        # ORDER MATTERS, and the first version of this test had it wrong: it wrote the alert
        # row, then committed, then retried — so the `committed` call resolved the row and
        # the `duplicate` call had nothing left to do. A mutation deleting the resolve on the
        # duplicate path survived it. This is the real sequence instead: the event reaches the
        # database while the caller sees a failure (a timeout on the response, not on the
        # write), the caller files the alert, and the retry queue comes round to a draft that
        # is already durable. `duplicate` is the ONLY answer that can clear this flag.
        assert committer.commit(draft).status == "committed"
        _lost_sack(factory, session_id, track=77, camera_id=camera_id)
        assert committer.commit(draft).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        assert count_integrity.sentence(rows) is None

    def test_the_writer_files_one_row_per_lost_sack_not_one_per_attempt(self, factory: Any) -> None:
        """SAC-91 at the writer, through the real committer against real PostgreSQL.

        `_drain_retry_queue` calls `sink.commit(draft)` for every queued draft once per
        frame. Five frames with the database still refusing is five calls with ONE lost
        sack, and it used to be five alert rows. `attempts` is where that five belongs.
        """
        camera_id, session_id = _seed(factory)
        _refuse_count_events(factory)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=9)

        for _ in range(5):
            assert committer.commit(draft).status == "failed"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 1, "one lost sack is one row, however many frames retried it"
        assert (rows[0].extra or {})[count_integrity.ATTEMPTS] == 5
        assert said is not None
        assert said.startswith("A sack counted on this load could not be saved"), said

    def test_two_sacks_lost_in_one_outage_are_two_rows(self, factory: Any) -> None:
        """Coalescing must fold ATTEMPTS, never sacks. The failure mode in the other
        direction is an undercount of the undercount."""
        camera_id, session_id = _seed(factory)
        _refuse_count_events(factory)
        committer = EventCommitter(factory, SpyPublisher())

        for _ in range(3):
            for track in (14, 15):
                assert committer.commit(_draft(session_id, camera_id, track=track)).status == (
                    "failed"
                )

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 2
        assert said is not None
        assert said.startswith("2 sacks counted on this load could not be saved"), said

    def test_a_sack_lost_again_after_recovering_opens_a_second_episode(self, factory: Any) -> None:
        """A resolved row is closed business, so it must not absorb a later failure.

        The same rule `alerts.open_alert` follows for a condition that ends and recurs: the
        second outage of the day must not be swallowed by the first.
        """
        camera_id, session_id = _seed(factory)
        draft = _draft(session_id, camera_id, track=55)
        committer = EventCommitter(factory, SpyPublisher())

        _refuse_count_events(factory)
        assert committer.commit(draft).status == "failed"
        # Recovered.
        _allow_count_events(factory)
        assert committer.commit(draft).status == "committed"
        # And lost again on a later crossing of the same track. The event is durable now, so
        # the refusal has to bite before the dedup constraint does — a fresh track on the
        # same sack identity is not available, so the count row is removed first, exactly as
        # a rolled-back attempt leaves it.
        with factory() as db:
            db.execute(sa.text("DELETE FROM count_events"))
            db.commit()
        _refuse_count_events(factory)
        assert committer.commit(draft).status == "failed"
        _allow_count_events(factory)

        with factory() as db:
            rows = list(db.execute(select(Alert).order_by(Alert.id)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 2, "two episodes, not one row edited twice"
        assert (rows[0].extra or {}).get(count_integrity.RESOLVED_AT) is not None
        assert (rows[1].extra or {}).get(count_integrity.RESOLVED_AT) is None
        assert said is not None
        assert said.startswith("A sack counted on this load could not be saved"), said


class TestADuplicateIsNotAlwaysProofTheCountIsStored:
    """Review B1 — the fix for a correct total flagged short opened a short total flagged
    nothing.

    `duplicate` says a row exists for the table's ``(session, camera, track, type)``. The
    counting engine decides an event on ``(track, vehicle, type)``, and `SackPipeline` says
    of exactly this answer that it "drops a real count. Never treated as benign." Clearing
    the load's short-count flag on it produced a load short by two whose page, table, camera
    screen, live card, running card, Finish dialog, grid tile and count sheet all read clean.

    **Every test here commits a DIFFERENT draft from the one whose loss is on the record**,
    and that is the whole reason it can see the defect: on the same draft the count really is
    durable, so right and wrong produce the same value. `test_a_duplicate_answer_clears_the_
    flag_too` is that same-draft case and still passes, unchanged — the two together are the
    distinction the code now makes.
    """

    def test_a_duplicate_owned_by_another_sack_leaves_the_load_saying_it_is_short(
        self, factory: Any
    ) -> None:
        """One sack moved between two trucks: the second is decided, refused and lost.

        The sequence, all against real PostgreSQL:

        1. ``Vehicle 1`` on track 5 is decided and its write fails — the load correctly says
           a sack could not be saved.
        2. ``Vehicle 1``'s retry lands. One sack stored, one still lost.
        3. ``Vehicle 2`` crosses on the same track. The FSM calls it new; the constraint
           refuses it as a duplicate; the count is dropped.

        Two decided sacks, one stored. The load must still say so.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        # Two TRUCKS on one track. Both drafts carry the session's single
        # `vehicle_label` — production cannot do otherwise — so `vehicle_key` is the only
        # thing that tells them apart, which is the point of the fixture.
        first = _draft(session_id, camera_id, track=5, vehicle_key="veh-A")
        second = _draft(session_id, camera_id, track=5, vehicle_key="veh-B", at=TS2)

        _refuse_count_events(factory)
        assert committer.commit(second).status == "failed"
        _allow_count_events(factory)
        # A different sack's write landing. This is the answer that used to clear the row
        # above, because the identity did not include which vehicle the sack was going onto.
        assert committer.commit(first).status == "committed"
        # And the retry for the sack that was lost, which the table now refuses.
        assert committer.commit(second).status == "duplicate"

        with factory() as db:
            stored = list(
                db.execute(
                    select(
                        CountEvent.track_id,
                        CountEvent.extra[count_integrity.VEHICLE_KEY].astext,
                    )
                ).all()
            )
            loaded = db.execute(
                select(SessionRow.loaded_count).where(SessionRow.id == session_id)
            ).scalar_one()
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert stored == [(5, "veh-A")], "only the first truck's sack is in the table"
        assert loaded == 1, "two sacks were decided and the total is 1"
        assert said is not None, "the load lost a sack and every surface would read clean"
        assert said.startswith("A sack counted on this load could not be saved"), said

    def test_the_dropped_duplicate_files_its_own_loss_when_nothing_was_on_the_record(
        self, factory: Any
    ) -> None:
        """Row 2l, closed. A suppression the engine thought was new is a LOW total.

        `docs/failure-messages.md` left 2l open on the reasoning that this channel is for a
        count-write fault and never for "a sack counted twice". A suppressed count is not a
        sack counted twice — it is a sack counted once and stored zero times, which is this
        channel exactly. Before the fix the only trace was a pipeline note and a SYSTEM row
        no load sentence claimed.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())

        stored = _draft(session_id, camera_id, track=6, vehicle_key="veh-A")
        dropped = _draft(session_id, camera_id, track=6, vehicle_key="veh-B", at=TS2)
        assert committer.commit(stored).status == "committed"
        assert committer.commit(dropped).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 1
        # On `vehicle_key`, not on `vehicle`: the label is the session's and is the SAME on
        # both drafts, so asserting on it could not tell the dropped sack from the stored one.
        assert (rows[0].extra or {})[count_integrity.VEHICLE_KEY] == "veh-B", (
            "the row names the sack that was dropped, not the one that was stored"
        )
        assert (rows[0].extra or {})[count_integrity.CROSSING_TS] == (
            count_integrity.crossing_stamp(TS2)
        ), "and which crossing of that track it was"
        assert (rows[0].extra or {}).get(count_integrity.RESOLVED_AT) is None
        assert said is not None
        assert said.startswith("A sack counted on this load could not be saved"), said

    def test_one_sacks_write_landing_does_not_clear_another_sacks_loss(self, factory: Any) -> None:
        """The same root cause on the `committed` path, which is reachable on its own.

        The identity is what is wrong, not only the branch that reads it: a `committed`
        answer for ``Vehicle 1`` on track 5 cleared ``Vehicle 2``'s outstanding loss on
        track 5, with no duplicate involved at all.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        # The lost sack is on the record before the other one is even attempted.
        _lost_sack(factory, session_id, track=5, camera_id=camera_id, vehicle_key="veh-B")

        assert (
            committer.commit(_draft(session_id, camera_id, track=5, vehicle_key="veh-A")).status
            == "committed"
        )

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        assert (rows[0].extra or {}).get(count_integrity.RESOLVED_AT) is None, (
            "a different sack's success is not this sack's recovery"
        )
        assert count_integrity.sentence(rows) is not None

    def test_two_sacks_lost_on_one_track_are_two_sacks(self, factory: Any) -> None:
        """Coalescing on the table's quadruple folded them into one row and one sack.

        The undercount of the undercount, on the one screen that exists to state it.
        """
        camera_id, session_id = _seed(factory)
        _refuse_count_events(factory)
        committer = EventCommitter(factory, SpyPublisher())

        for vehicle in ("Vehicle 1", "Vehicle 2"):
            assert (
                committer.commit(_draft(session_id, camera_id, track=8, vehicle_key=vehicle)).status
                == "failed"
            )
        _allow_count_events(factory)

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 2, "two crossings of one track are two sacks, not two attempts"
        assert said is not None
        assert said.startswith("2 sacks counted on this load could not be saved"), said


class TestTheSqlNarrowingAndThePythonGuardAgree:
    """Review Mi3. The page's alert read is bounded, and the bound is not a second rule.

    A `where` that narrows to count-write failures is a copy of
    `count_integrity.is_count_write_failure`, and this repository has already been bitten
    once by two copies of one rule with neither pinned — a mutation deleting either survived
    the whole suite. So the copy is allowed to exist and is held to selecting EXACTLY what
    the predicate accepts, over rows built for every way the two could drift apart.

    The direction that matters is the SQL dropping a row Python would accept: that is a load
    that silently stops saying its total is short.
    """

    def test_the_same_rows_either_way(self, factory: Any) -> None:
        from app.api.routers.sessions import _COUNT_WRITE_CLAUSE

        _, session_id = _seed(factory)
        #: (label, code, extra, message) — every way the two expressions could drift.
        cases: list[tuple[str, str, dict | None, str]] = [
            ("marker", "SYSTEM", {"fault": count_integrity.COUNT_WRITE_FAULT}, "anything"),
            ("legacy, no extra", "SYSTEM", None, "Event write failed — count unchanged: reset"),
            ("system, unrelated", "SYSTEM", {"clip": "partial"}, "storage is filling up"),
            ("system, other fault", "SYSTEM", {"fault": "storage_low"}, "the disk is nearly full"),
            (
                "uncertainty carrying the marker",
                "UNCERTAIN_CROSSING",
                {"fault": count_integrity.COUNT_WRITE_FAULT},
                "a carry could not be judged",
            ),
            (
                "uncertainty carrying the message too",
                "UNCERTAIN_CROSSING",
                None,
                "Event write failed — count unchanged: reset",
            ),
            ("camera offline", "CAMERA_OFFLINE", None, "nothing since 06:31"),
        ]
        with factory() as db:
            for index, (_label, code, extra, message) in enumerate(cases):
                db.add(
                    Alert(
                        session_id=session_id,
                        code=code,
                        severity="red",
                        message=message,
                        started_at=TS + timedelta(seconds=index),
                        ended_at=TS + timedelta(seconds=index),
                        extra=extra,
                    )
                )
            db.commit()

        with factory() as db:
            everything = list(db.execute(select(Alert)).scalars())
            by_python = {
                row.id for row in everything if count_integrity.is_count_write_failure(row)
            }
            by_sql = set(db.execute(select(Alert.id).where(_COUNT_WRITE_CLAUSE)).scalars().all())
        assert len(by_python) == 2, "the marker row and the legacy row, and nothing else"
        assert by_sql == by_python, (
            "the SQL narrowing and the Python guard must select the same rows — a row the "
            "narrowing drops is a load that stops saying its total is short"
        )

    def test_a_page_of_loads_reads_only_the_rows_that_can_carry_this_fault(
        self, factory: Any
    ) -> None:
        """The bound itself: the uncertainties on a busy load are not read to be discarded."""
        from app.api.routers.sessions import _COUNT_WRITE_CLAUSE

        camera_id, session_id = _seed(factory)
        with factory() as db:
            for index in range(40):
                db.add(
                    Alert(
                        session_id=session_id,
                        camera_id=camera_id,
                        code="UNCERTAIN_CROSSING",
                        severity="amber",
                        message=f"a carry could not be judged ({index})",
                        started_at=TS + timedelta(seconds=index),
                        ended_at=None,
                    )
                )
            db.commit()
        _lost_sack(factory, session_id, track=3, camera_id=camera_id)

        with factory() as db:
            selected = list(db.execute(select(Alert).where(_COUNT_WRITE_CLAUSE)).scalars())
            said = count_integrity.sentence(selected)
        assert len(selected) == 1, "41 rows on the load, one of them this fault"
        assert said is not None
        assert said.startswith("A sack counted on this load could not be saved"), said


class TestTheFloorNeverStatesMoreThanTheRecordSupports:
    """Review Mo1. An identity-less row cannot be shown to be a DIFFERENT sack.

    `len(identified) + 1` reported three identified sacks plus one legacy row as *"At least
    4"*. The record supports "at least 3": that fourth row may be a fourth sack, or it may be
    one of the three seen again from a build that did not record which. Overstating a
    shortfall is the same defect as understating one — a number the stored rows cannot
    support, in the colour reserved for "this is wrong".
    """

    def test_three_identified_plus_one_legacy_row_says_at_least_three(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory)
        for track in (11, 12, 13):
            _lost_sack(factory, session_id, track=track, camera_id=camera_id)
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: connection reset",
                    started_at=TS + timedelta(seconds=9),
                    ended_at=TS + timedelta(seconds=9),
                    extra=None,
                )
            )
            db.commit()
            rows = list(db.execute(select(Alert)).scalars())
            missing = count_integrity.outstanding(rows)
            said = count_integrity.sentence(rows)
        assert (missing.sacks, missing.exact) == (3, False)
        assert said is not None
        assert said.startswith("At least 3 sacks counted on this load could not be saved"), said
        assert "At least 4" not in said
        assert "and the record does not say how many" in said

    def test_a_legacy_row_on_its_own_is_still_a_floor_of_one(self, factory: Any) -> None:
        """The floor is still at least one: a row saying a write failed says a sack was lost,
        and the honest form of "I cannot count them" is not zero."""
        _, session_id = _seed(factory)
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: connection reset",
                    started_at=TS,
                    ended_at=TS,
                    extra=None,
                )
            )
            db.commit()
            rows = list(db.execute(select(Alert)).scalars())
            missing = count_integrity.outstanding(rows)
            said = count_integrity.sentence(rows)
        assert (missing.sacks, missing.exact) == (1, False)
        assert said is not None
        assert said.startswith("At least one sack counted on this load could not be saved"), said


class TestTheSentenceIsAboutTheCountAndNotAboutTheBookkeeping:
    """Review M3. `resolved_at` is a stored description of durability; the count is the fact.

    `_resolve_system_alert` is a separate, best-effort transaction after the count commits,
    wrapped in `except Exception: log.warning(...)`. Two reachable ways for it not to run: the
    worker dies between the two transactions, or the write fails — and the most likely cause
    of that is the very database unhealthiness that produced the original failure, since a
    flapping database can accept the count insert and refuse the alert update moments later.

    Round one's F2 was "a load whose total is CORRECT is marked red, permanently". Stamping
    `resolved_at` narrowed it to "…whenever one more write succeeds". The API's serialiser now
    reads `count_events` — the durable thing, joinable on the identity the row already carries
    — so the class is closed rather than narrowed.

    Driven through `_count_integrity`, which is the function BOTH endpoints call (the list
    payload and the detail one), so this is the sentence a browser is served and not a
    re-derivation of it. The `client` fixture is deliberately not used here: it migrates the
    same database this module's `engine` fixture wipes per test, and two owners of one schema
    is a flaky suite.
    """

    def test_a_recovered_count_whose_stamp_never_landed_stops_flagging_the_load(
        self, factory: Any
    ) -> None:
        """The exact shape the review reproduced: the sack IS stored, the stamp is absent."""
        from app.api.routers.sessions import _count_integrity

        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=77)

        _refuse_count_events(factory)
        assert committer.commit(draft).status == "failed"
        _allow_count_events(factory)
        # The count lands and the bookkeeping transaction does not run at all — the worker
        # dying between the two, which is the failure this is about.
        original = committer._resolve_system_alert  # noqa: SLF001
        committer._resolve_system_alert = lambda _draft: None  # type: ignore[method-assign]
        try:
            assert committer.commit(draft).status == "committed"
        finally:
            committer._resolve_system_alert = original  # type: ignore[method-assign]

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            events = db.execute(sa.select(sa.func.count(CountEvent.id))).scalar_one()
            loaded = db.execute(
                select(SessionRow.loaded_count).where(SessionRow.id == session_id)
            ).scalar_one()
            served = _count_integrity(db, [session_id])
        assert events == 1, "the sack IS stored"
        assert loaded == 1, "the total is CORRECT"
        assert (rows[0].extra or {}).get(count_integrity.RESOLVED_AT) is None, (
            "and the bookkeeping stamp is absent, which is the whole scenario"
        )
        # The row on its own still says outstanding — that is what makes the join necessary,
        # and what the previous behaviour served to every one of the eight surfaces.
        assert count_integrity.sentence(rows) is not None
        assert served.get(session_id) is None, (
            "the payload an operator reads asked the database, not the row"
        )

    def test_a_sack_that_really_is_missing_is_not_reconciled_away(self, factory: Any) -> None:
        """The half an over-eager join would break, and the one that matters.

        Two crossings of one track on two trucks: one stored, one dropped. Matching on the
        FS-304 quadruple would find the stored row and clear the lost one — review B1 arriving
        through the read path instead of the write path.
        """
        from app.api.routers.sessions import _count_integrity

        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())

        _refuse_count_events(factory)
        assert (
            committer.commit(_draft(session_id, camera_id, track=5, vehicle_key="veh-B")).status
            == "failed"
        )
        _allow_count_events(factory)
        assert (
            committer.commit(_draft(session_id, camera_id, track=5, vehicle_key="veh-A")).status
            == "committed"
        )

        with factory() as db:
            served = _count_integrity(db, [session_id])
        said = served.get(session_id)
        assert said is not None, "one sack of the two is not stored and nothing said so"
        assert said.startswith("A sack counted on this load could not be saved"), said

    def test_a_row_that_cannot_name_its_sack_is_never_reconciled(self, factory: Any) -> None:
        """A legacy row has no identity to look up, so the join cannot clear it.

        Clearing it would need a guess, and the guess that clears is the one that drops a sack
        from a total with nothing on screen to say so. The floor form says the record does not
        settle it, which is the honest answer.
        """
        from app.api.routers.sessions import _count_integrity

        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        assert committer.commit(_draft(session_id, camera_id, track=5)).status == "committed"
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: connection reset",
                    started_at=TS,
                    ended_at=TS,
                    extra=None,
                )
            )
            db.commit()
            served = _count_integrity(db, [session_id])
        said = served.get(session_id)
        assert said is not None
        assert said.startswith("At least one sack counted on this load could not be saved"), said

    def test_the_join_runs_over_the_named_sacks_and_not_a_loads_event_log(
        self, factory: Any
    ) -> None:
        """Bounded, and bounded by the thing that makes it rare.

        A clean load asks `count_events` nothing at all, and a flagged one asks only about the
        tracks its own rows name — not for its event log, which is the unbounded read Mi3
        closed on the alert side.
        """
        from app.api.routers.sessions import _durable_sacks

        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        for track in range(200, 260):
            assert committer.commit(_draft(session_id, camera_id, track=track)).status == (
                "committed"
            )

        with factory() as db:
            assert _durable_sacks(db, {session_id: []}) == {}, "a clean load asks nothing"
            rows = [
                row
                for row in db.execute(select(Alert)).scalars()
                if count_integrity.is_count_write_failure(row)
            ]
            assert rows == [], "sixty clean commits, no count-write rows"

        _lost_sack(factory, session_id, track=205, camera_id=camera_id)
        with factory() as db:
            grouped = {session_id: list(db.execute(select(Alert)).scalars())}
            found = _durable_sacks(db, grouped)
        assert found == {
            session_id: {(camera_id, "LOAD", 205, "veh-1", count_integrity.crossing_stamp(TS))}
        }, "one identity asked about, one durable answer — not sixty events"


class TestTheIdentityIsPerTruckAndNotPerSession:
    """Round three's blocker: the discriminator was a per-session constant.

    The fix for review B1 keyed the count-write identity on ``draft.vehicle_label``. That
    field is allocated once per session (`session_store.allocate_vehicle_label`), reaches
    `CameraPipeline` as ONE attribute, and is stamped onto every draft the session produces
    — so the identity compared two copies of one string and could not discriminate anything
    a camera worker can emit. Two sacks decided, one stored, and every surface read clean:
    byte for byte what the code did before any of this existed.

    It survived three rounds of review because the fixtures were **more discriminating than
    production** — they hand-built drafts with ``vehicle="Vehicle 1"`` and ``"Vehicle 2"``
    inside one session, a distinction the mill cannot produce. So every test here builds its
    drafts through `CameraPipeline._draft`, and the first one pins the constant itself: if the
    identity ever collapses back onto the session's label, these fail.
    """

    def test_two_trucks_in_one_session_share_one_label_and_are_still_two_sacks(
        self, factory: Any
    ) -> None:
        """The load-bearing test. It fails if the identity degenerates to the session label.

        Both drafts come out of the production constructor, so both carry the SAME
        ``vehicle_label`` — that is asserted here rather than assumed, because it is the fact
        that made the old identity inert. What must still differ is the sack identity the
        alert path keys on.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        truck_a = _draft(session_id, camera_id, track=5, vehicle_key="veh-A")
        truck_b = _draft(session_id, camera_id, track=5, vehicle_key="veh-B", at=TS2)

        assert truck_a.vehicle_label == truck_b.vehicle_label, (
            "production allocates one label per session — if this ever differs, the premise "
            "of this test class has changed and the identity must be re-examined"
        )
        assert truck_a.vehicle_key != truck_b.vehicle_key, "the FSM's discriminator differs"

        committer = EventCommitter(factory, SpyPublisher())
        _refuse_count_events(factory)
        assert committer.commit(truck_a).status == "failed"
        assert committer.commit(truck_b).status == "failed"
        _allow_count_events(factory)

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
            keys = {count_integrity.sack_key(row) for row in rows}
        assert len(keys) == 2, f"two trucks, two sack identities, got {keys}"
        assert said is not None and said.startswith("2 sacks"), said

    def test_a_dropped_count_on_a_second_truck_is_not_cleared_by_the_first_ones_write(
        self, factory: Any
    ) -> None:
        """The end-to-end shape of the blocker, through the real committer.

        Truck B's write fails, truck A's lands, truck B's retry comes back ``duplicate``
        because the table's FS-304 key does not mention the truck. On the shipped code
        `_durable_row_is_this_sack` said "same sack" — because it compared the session label
        with itself — and the loss was stamped resolved. The load then read clean while its
        total was short by one.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        truck_a = _draft(session_id, camera_id, track=7, vehicle_key="veh-A")
        truck_b = _draft(session_id, camera_id, track=7, vehicle_key="veh-B", at=TS2)

        _refuse_count_events(factory)
        assert committer.commit(truck_b).status == "failed"
        _allow_count_events(factory)
        assert committer.commit(truck_a).status == "committed"
        assert committer.commit(truck_b).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        outstanding = [row for row in rows if count_integrity.is_outstanding(row)]
        assert len(outstanding) == 1, "truck B's loss is still outstanding"
        assert said is not None, "the load lost a sack and nothing said so"
        assert said.startswith("A sack counted on this load could not be saved"), said

    def test_the_durable_check_says_no_for_a_different_truck_and_yes_for_this_one(
        self, factory: Any
    ) -> None:
        """`_durable_row_is_this_sack` over the two drafts one session can actually produce.

        Called directly, because this is the single predicate the blocker turned into a
        constant. On the shipped code both calls returned True.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        mine = _draft(session_id, camera_id, track=9, vehicle_key="veh-A")
        other = _draft(session_id, camera_id, track=9, vehicle_key="veh-B", at=TS2)
        assert committer.commit(mine).status == "committed"

        assert committer._durable_row_is_this_sack(mine) is True, "the stored row IS this crossing"
        assert committer._durable_row_is_this_sack(other) is False, (
            "the stored row is a different truck's sack — this count was dropped"
        )

    def test_two_trucks_on_one_track_at_one_INSTANT_are_still_two_sacks(self, factory: Any) -> None:
        """The truck half of the key, pinned on its own.

        Written because a mutation deleting the ``vehicle_key`` comparison from
        `_durable_row_is_this_sack` SURVIVED the rest of this file: every other test gives its
        two trucks two different crossing instants, so the crossing comparison caught the
        mutation and the truck comparison was never exercised. A guard nothing tests is a
        guard that silently stops applying, which is the shape of defect this whole area
        exists to close — so here the two drafts share an instant and differ ONLY in truck.

        Reachable: `draft.ts` comes from ``frame.ts``, and two frames decoded inside one tick
        of a coarse clock carry the same value. But the reason this test exists is not that
        the collision is likely — it is that the identity must not depend on two fields where
        only one of them is checked.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        truck_a = _draft(session_id, camera_id, track=4, vehicle_key="veh-A", at=TS)
        truck_b = _draft(session_id, camera_id, track=4, vehicle_key="veh-B", at=TS)
        assert truck_a.ts == truck_b.ts, "same instant, so only the truck can tell them apart"
        assert truck_a.vehicle_label == truck_b.vehicle_label, "one label per session"

        assert committer.commit(truck_a).status == "committed"
        assert committer._durable_row_is_this_sack(truck_b) is False, (
            "the stored row is a DIFFERENT truck's sack — this count was dropped"
        )
        assert committer.commit(truck_b).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert said is not None, "two sacks decided, one stored, and nothing said so"
        assert said.startswith("A sack counted on this load could not be saved"), said

    def test_two_crossings_on_one_truck_at_one_instant_cannot_be_told_apart(
        self, factory: Any
    ) -> None:
        """The honest limit of this identity, stated as a test rather than left implied.

        Same truck, same track, same instant is the ONE case the key cannot separate — and it
        is also the case that cannot be distinguished from a retry, because a retry is
        literally the same draft re-committed. So it coalesces, and the load reports one sack.
        That is a deliberate choice in favour of not multiplying a retry into a count; it is
        recorded here so the next reader does not have to rediscover it from the key.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        one = _draft(session_id, camera_id, track=6, vehicle_key="veh-A", at=TS)
        two = _draft(session_id, camera_id, track=6, vehicle_key="veh-A", at=TS)
        _refuse_count_events(factory)
        assert committer.commit(one).status == "failed"
        assert committer.commit(two).status == "failed"
        _allow_count_events(factory)
        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        assert len(rows) == 1, "indistinguishable from a retry of one crossing, so one row"


class TestTwoCrossingsSharingATrackAndATruckAreTwoSacks:
    """Round three's M-A: an identity of ``(camera, type, track, vehicle_key)`` still folds.

    `tracker.py` sets ``_next_id = 1`` at construction, so a camera-worker restart mid-session
    reissues track ids while the session keeps its single label; and one truck can be
    attributed two genuine crossings of one track. Both give two sacks the same four-part
    key, so both coalesced into one row and the load was told it lost one.

    The crossing itself is therefore part of the identity — and the test in the other
    direction matters just as much, because a retry must NOT become a second sack. That is
    what `SackPipeline` does once per frame while the queue drains, and counting those as
    sacks is the SAC-91 defect this file exists to keep closed.
    """

    def test_two_crossings_of_one_track_on_one_truck_are_two_rows(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        first = _draft(session_id, camera_id, track=1, vehicle_key="veh-A", at=TS)
        second = _draft(session_id, camera_id, track=1, vehicle_key="veh-A", at=TS2)
        assert first.vehicle_key == second.vehicle_key, "same truck, same track"

        _refuse_count_events(factory)
        assert committer.commit(first).status == "failed"
        assert committer.commit(second).status == "failed"
        _allow_count_events(factory)

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 2, "two crossings, two rows — not one row saying 'attempts: 2'"
        assert said is not None and said.startswith("2 sacks"), said

    def test_a_retry_of_one_crossing_is_still_one_sack(self, factory: Any) -> None:
        """The other direction. Re-committing ONE draft is what the retry queue does."""
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=2, vehicle_key="veh-A")

        _refuse_count_events(factory)
        for _ in range(5):
            assert committer.commit(draft).status == "failed"
        _allow_count_events(factory)

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 1, "five attempts at one crossing is one lost sack"
        assert (rows[0].extra or {})[count_integrity.ATTEMPTS] == 5
        assert said is not None and said.startswith("A sack counted"), said

    def test_a_genuine_duplicate_retransmission_of_one_crossing_still_dedups(
        self, factory: Any
    ) -> None:
        """The retry lands, and a further replay of the same draft keeps the load clean.

        The case the crossing component must not break: the count for THIS crossing really is
        durable, and the load must stop saying it is short.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=3, vehicle_key="veh-A")

        _refuse_count_events(factory)
        assert committer.commit(draft).status == "failed"
        _allow_count_events(factory)
        assert committer.commit(draft).status == "committed"
        assert committer.commit(draft).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 1, "the episode stays in the FS-604 queue"
        assert said is None, "the count is durable, so no load sentence"

    def test_the_durable_check_says_no_for_a_different_crossing_of_one_truck(
        self, factory: Any
    ) -> None:
        """The crossing half of `_durable_row_is_this_sack`, pinned on its own.

        The mirror of `TestTheIdentityIsPerTruckAndNotPerSession`'s instant test, and it
        exists for the same measured reason with the halves swapped: a mutation replacing
        the crossing comparison in `_durable_row_is_this_sack` with ``return True``
        SURVIVED the whole suite. Every other test that expects that predicate to say "not
        this sack" gives its two drafts two different TRUCKS — so the truck comparison
        answered, and the crossing comparison was never the thing under test.

        Each half was covering for the other, which is why a single mutation to either
        survived. Here the two drafts share a truck and a track and differ ONLY in the
        crossing, so nothing but the crossing comparison can answer.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        first = _draft(session_id, camera_id, track=11, vehicle_key="veh-A", at=TS)
        second = _draft(session_id, camera_id, track=11, vehicle_key="veh-A", at=TS2)
        assert first.vehicle_key == second.vehicle_key, (
            "one truck, so only the crossing can tell these two apart"
        )
        assert first.track_id == second.track_id, "one track"
        assert first.ts != second.ts, "two crossings"

        assert committer.commit(first).status == "committed"
        assert committer._durable_row_is_this_sack(first) is True, "the stored row IS this crossing"
        assert committer._durable_row_is_this_sack(second) is False, (
            "the stored row is a DIFFERENT crossing of the same truck"
        )

    def test_a_second_crossing_refused_as_a_duplicate_is_still_its_own_lost_sack(
        self, factory: Any
    ) -> None:
        """The same hole end to end, so its cost is stated in sacks and not in booleans.

        Crossing one lands. Crossing two hits the table's FS-304 key — which names the
        track and the type and not the crossing — and comes back ``duplicate``. That answer
        is not durability for THIS crossing, and reading it as durability is a decided
        count that no surface ever mentions again.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        first = _draft(session_id, camera_id, track=13, vehicle_key="veh-A", at=TS)
        second = _draft(session_id, camera_id, track=13, vehicle_key="veh-A", at=TS2)

        assert committer.commit(first).status == "committed"
        assert committer.commit(second).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        outstanding = count_integrity.outstanding_sack_keys(rows)
        assert len(outstanding) == 1, (
            "the second crossing was decided and never stored — one outstanding sack, "
            f"got {outstanding}"
        )
        assert said is not None, "a crossing was dropped and nothing said so"
        assert said.startswith("A sack counted on this load could not be saved"), said


class TestALoadAndARemoveAreNotTheSameSack:
    """The fifth identity component, pinned on its own — the one that was not.

    The sack identity is ``(camera, event_type, track, vehicle_key, crossing_ts)``. Four of
    those five had a test that failed when that component alone stopped discriminating.
    ``event_type`` did not: a mutation making the identity blind to it — carrying the
    literal ``"LOAD"`` every existing assertion spells out, so nothing was killed by tuple
    shape — passed the whole suite. So did the same mutation applied to the alert row's
    coalescing key, and to the row lookup inside `_durable_row_is_this_sack`.

    It survived for one reason: of the sixty-odd tests in this file exactly one ever
    produced a ``REMOVE``, and it asserts the value the writer put in ``extra`` rather than
    anything the key does with it. Nothing anywhere put a LOAD and a REMOVE in collision.

    Reachable, and not obscurely: `counting_fsm` keys ``(vehicle_key, kind)`` per track, so
    one truck on one track is exactly where a LOAD and a REMOVE both come from, and
    ``draft.ts`` is ``frame.ts`` — two decisions inside one tick of a coarse clock carry the
    same instant. Then camera, track, truck and crossing all match and only the type
    differs, and a sack put on and a sack taken off are one row, one identity, one sack.
    Which is the wrong number, in the one colour reserved for saying a number is wrong.
    """

    def test_a_load_and_a_remove_on_one_track_at_one_instant_are_two_sacks(
        self, factory: Any
    ) -> None:
        """Everything but the type is identical — asserted, not assumed."""
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        put_on = _draft(session_id, camera_id, track=8, type_="LOAD", vehicle_key="veh-A", at=TS)
        taken_off = _draft(
            session_id, camera_id, track=8, type_="REMOVE", vehicle_key="veh-A", at=TS
        )
        assert put_on.camera_id == taken_off.camera_id, "one camera"
        assert put_on.track_id == taken_off.track_id, "one track"
        assert put_on.vehicle_key == taken_off.vehicle_key, "one truck"
        assert put_on.ts == taken_off.ts, "one instant"
        assert put_on.type != taken_off.type, "the type is the only thing left to tell them apart"

        _refuse_count_events(factory)
        assert committer.commit(put_on).status == "failed"
        assert committer.commit(taken_off).status == "failed"
        _allow_count_events(factory)

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
            keys = {count_integrity.sack_key(row) for row in rows}
        assert len(rows) == 2, (
            "a lost LOAD and a lost REMOVE are two episodes, not one row saying 'attempts: 2'"
        )
        assert len(keys) == 2, f"two sacks, two sack identities, got {keys}"
        assert said is not None and said.startswith("2 sacks"), said

    def test_the_durable_check_will_not_let_a_stored_load_vouch_for_a_remove(
        self, factory: Any
    ) -> None:
        """The same component inside `_durable_row_is_this_sack`, whose lookup also names it.

        The stored row is a LOAD. The draft asking is a REMOVE on the same camera, track,
        truck and instant. Without the type in the lookup that LOAD answers for the REMOVE,
        the duplicate reads as durability, and the taken-off sack is cleared by the put-on
        sack's row.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        put_on = _draft(session_id, camera_id, track=10, type_="LOAD", vehicle_key="veh-A", at=TS)
        taken_off = _draft(
            session_id, camera_id, track=10, type_="REMOVE", vehicle_key="veh-A", at=TS
        )
        assert committer.commit(put_on).status == "committed"

        assert committer._durable_row_is_this_sack(put_on) is True, "the stored row IS this sack"
        assert committer._durable_row_is_this_sack(taken_off) is False, (
            "the stored row is a LOAD — this REMOVE was never stored"
        )


class TestAMalformedExtraStillMakesTheLoadSayItIsShort:
    """Round three's M-B: a non-object JSONB ``extra`` took the loads page down.

    ``alerts.extra`` is JSONB, so the column permits ``null``, ``1``, ``"str"``, ``[]`` and
    ``true``. Every read did ``row.extra or {}`` and then ``.get``, which is an
    ``AttributeError`` on any truthy non-object — HTTP 500 for the whole page, for every load
    on it, because of one malformed row.

    The module's own thesis is that a row it cannot read must still make its load say the
    total is short. So the requirement is three-part and each part is asserted below: it must
    not crash, it must still surface the load as short, and it must NOT claim an exact count
    it cannot support.
    """

    SHAPES = [None, 1, "str", [], True, [1, 2, 3], "", 0]

    @pytest.mark.parametrize("shape", SHAPES)
    def test_the_sentence_survives_and_says_the_record_does_not_settle_it(self, shape: Any) -> None:
        row = _AlertLike(
            code="SYSTEM",
            message="Event write failed — count unchanged: boom",
            started_at=TS,
            camera_id=1,
            extra=shape,
        )
        assert count_integrity.is_count_write_failure(row) is True, (
            "the message-prefix fallback is exactly what an unreadable row is for"
        )
        assert count_integrity.sack_key(row) is None, "no identity can be read off it"
        said = count_integrity.sentence([row])
        assert said is not None, "a load with an unreadable row is still short"
        assert said.startswith("At least one sack"), said
        assert "the record does not say how many" in said, (
            "missing information is surfaced as missing, not silently as an exact count"
        )

    @pytest.mark.parametrize("shape", SHAPES)
    def test_the_loads_page_renders_instead_of_500ing(self, factory: Any, shape: Any) -> None:
        """Through the API helper the page actually calls, which is where the 500 came from."""
        from app.api.routers.sessions import _count_integrity

        camera_id, session_id = _seed(factory, loaded=7)
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: boom",
                    started_at=TS,
                    ended_at=TS,
                    extra=shape,
                )
            )
            db.commit()
        with factory() as db:
            found = _count_integrity(db, [session_id])
        assert session_id in found, "the load still says its total is short"
        assert found[session_id].startswith("At least one sack"), found[session_id]

    def test_a_readable_row_beside_a_malformed_one_does_not_become_exact(
        self, factory: Any
    ) -> None:
        """One identified sack plus one unreadable row is a FLOOR, not two.

        The unreadable row cannot be shown to be a DIFFERENT sack from the identified one, so
        the record supports "at least 1" — review Mo1's rule, over the new failure shape.
        """
        camera_id, session_id = _seed(factory, loaded=7)
        _lost_sack(factory, session_id, track=11, camera_id=camera_id)
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: boom",
                    started_at=TS,
                    ended_at=TS,
                    extra="not an object",
                )
            )
            db.commit()
            rows = list(db.execute(select(Alert)).scalars())
        assert count_integrity.outstanding(rows) == count_integrity.Outstanding(
            sacks=1, exact=False
        )


class TestARowThatCannotNameItsCrossingIsAFloor:
    """A row from an older build names a track but not WHICH crossing of it.

    Two such rows on one track are indistinguishable — they may be two sacks or one sack seen
    twice — so the count they contribute to is a floor and the sentence has to say so.
    Reporting it as exact is how two lost sacks read as one, and rows in this shape are
    sitting in deployed databases now.
    """

    def test_a_row_with_no_crossing_makes_the_answer_inexact(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory, loaded=7)
        _lost_sack(factory, session_id, track=12, camera_id=camera_id, crossing_at=None)
        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        key = count_integrity.sack_key(rows[0])
        assert key is not None, "it still names a sack"
        assert count_integrity.is_discriminating(key) is False
        said = count_integrity.sentence(rows)
        assert said is not None and said.startswith("At least one sack"), said

    def test_a_row_with_both_halves_is_exact(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory, loaded=7)
        _lost_sack(factory, session_id, track=12, camera_id=camera_id)
        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        key = count_integrity.sack_key(rows[0])
        assert key is not None and count_integrity.is_discriminating(key) is True
        said = count_integrity.sentence(rows)
        assert said is not None and said.startswith("A sack counted"), said


#: The session timezones the durable comparison is exercised under. Two, with offsets of
#: opposite sign and one of them not a whole number of hours, because a normalisation that
#: happened to work for one sign or one granularity would not be pinned by the other.
NON_UTC_ZONES = ["Asia/Kolkata", "America/New_York"]


@pytest.fixture(params=NON_UTC_ZONES)
def non_utc_factory(engine: sa.engine.Engine, request: Any) -> Any:
    """A session factory whose connection renders ``timestamptz`` at a NON-UTC offset.

    Over the schema the `engine` fixture already migrated — a second
    `fresh_migrated_engine` would wipe it out from under this one.

    `app.core.db.make_engine` passes no ``connect_args`` and sets no ``TimeZone``, so the
    offset a connection renders is whatever the server, the role or ``PGTZ`` says. Every
    other test in this file runs against a database whose ``TimeZone`` is ``Etc/UTC``, which
    is why the normalisation `crossing_stamp` performs was load-bearing and exercised by
    nothing. This fixture supplies the deployment that is not UTC.
    """
    tz = request.param
    off_engine = sa.create_engine(
        engine.url, future=True, connect_args={"options": f"-c TimeZone={tz}"}
    )
    try:
        yield make_session_factory(off_engine), tz
    finally:
        off_engine.dispose()


class TestTheCrossingComparisonSurvivesTheConnectionsOwnTimezone:
    """`crossing_stamp`'s UTC normalisation, exercised rather than described.

    The comparison in `_durable_row_is_this_sack` puts a ``timestamptz`` READ BACK FROM
    POSTGRES beside a `datetime` the pipeline built in UTC. psycopg renders the first at the
    session's ``TimeZone``, and `make_engine` sets no ``TimeZone`` and passes no
    ``connect_args`` — so on a deployment whose server, role or ``PGTZ`` is not UTC the two
    ends arrive as ``2026-08-14T15:30:00+05:30`` and ``2026-08-14T10:00:00+00:00``. Those are
    the same instant and different strings.

    `crossing_stamp` is what reconciles them, and if that normalisation regressed the
    durable check would answer False for every recovered sack: the retry landed, the total is
    right, and the load's page goes on saying it is short **in red, for ever**. That is the
    Mo1 direction — a stated wrong number, not a silent undercount — and it was pinned by
    nothing, because every other test in this file runs at ``Etc/UTC`` where the
    normalisation is a no-op.

    A test asserting that the normalisation is *called* would be a check on a description.
    These set the session ``TimeZone`` instead and assert the precondition they depend on,
    so they cannot keep passing while quietly exercising nothing.
    """

    def test_the_durable_check_holds_when_the_connection_renders_a_non_utc_offset(
        self, non_utc_factory: Any
    ) -> None:
        factory, tz = non_utc_factory
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=41, vehicle_key="veh-A")
        assert committer.commit(draft).status == "committed"

        with factory() as db:
            stored_ts = db.execute(select(CountEvent.ts)).scalar_one()
        # The precondition, ASSERTED and not assumed. Without these three the test would go
        # on passing against a UTC connection while exercising none of what it is for.
        assert stored_ts.utcoffset() != timedelta(0), (
            f"TimeZone={tz} should make psycopg render a non-UTC offset, "
            f"got {stored_ts.isoformat()} — this test is no longer exercising anything"
        )
        assert stored_ts == draft.ts, "the same instant at both ends"
        assert stored_ts.isoformat() != draft.ts.isoformat(), (
            f"the two ends must render that instant as DIFFERENT strings for this to be a "
            f"test: {stored_ts.isoformat()} vs {draft.ts.isoformat()}"
        )

        assert committer._durable_row_is_this_sack(draft) is True, (
            f"under TimeZone={tz} the stored row IS this crossing, and saying otherwise "
            f"leaves a recovered sack claiming its load is short for ever"
        )

    def test_a_recovered_sack_does_not_go_on_claiming_the_load_is_short(
        self, non_utc_factory: Any
    ) -> None:
        """The consequence, end to end through the real committer.

        The sequence `_drain_retry_queue` actually produces: the write reached the database
        while the caller saw a failure, the alert was filed, and the retry comes round to a
        draft that is already durable. `duplicate` is the only answer that can clear the
        flag, and it can only clear it if the crossing comparison holds.
        """
        factory, tz = non_utc_factory
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        draft = _draft(session_id, camera_id, track=42, vehicle_key="veh-A")
        assert committer.commit(draft).status == "committed"
        _lost_sack(factory, session_id, track=42, camera_id=camera_id, vehicle_key="veh-A")
        assert committer.commit(draft).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        assert len(rows) == 1, "the episode stays on the review queue"
        assert (rows[0].extra or {}).get(count_integrity.RESOLVED_AT) is not None, (
            f"under TimeZone={tz} the recovered count was never stamped durable"
        )
        assert count_integrity.sentence(rows) is None, (
            f"under TimeZone={tz} a load whose total is RIGHT was left saying it is short"
        )


def _second_load_on_the_same_camera(factory: Any, camera_id: int) -> int:
    """A second open load in the same area, watched by the SAME camera.

    Two loads can run in one area across a shift, and a camera-worker restart reissues track
    ids from 1 (`tracker.py`), so one camera can hand two loads the same track id. Nothing
    stops the two rows coexisting: `count_events`' FS-304 UNIQUE is
    ``(session, camera, track, type)``, and the session is what separates them.
    """
    with factory() as db:
        area_id = db.execute(select(Camera.area_id).where(Camera.id == camera_id)).scalar_one()
        row = SessionRow(
            type="LIVE",
            area_id=area_id,
            vehicle_label="Vehicle 2",
            status="ACTIVE",
            loaded_count=0,
            removed_count=0,
            started_at=TS - timedelta(minutes=10),
            notes=[],
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _second_camera_in_the_same_area(factory: Any, camera_id: int) -> int:
    """A second camera on the same loading point — the cross-checked shape of FS-304."""
    with factory() as db:
        area_id = db.execute(select(Camera.area_id).where(Camera.id == camera_id)).scalar_one()
        camera = Camera(
            name=f"Cam {uuid4().hex[:6]}",
            area_id=area_id,
            stream_url="rtsp://fixture/2",
            is_primary=False,
            status="OK",
        )
        db.add(camera)
        db.commit()
        return int(camera.id)


class TestEveryComparisonInTheDurableCheckSelectsTheRightRow:
    """All SIX comparisons in `_durable_row_is_this_sack`, one mutation each.

    The predicate narrows `count_events` on **session, camera, track and type**, then
    compares **vehicle_key and crossing_ts** on the row it found. Round five pinned the last
    three. The first three were not pinned, and the rule this file works to is that a guard
    nothing tests is a guard that silently stops applying.

    The reviewer's mitigation — that FS-304's quadruple already selects the row, so these
    three merely *find* it rather than *decide* identity — does not survive being written
    down: the query has **no ``ORDER BY``** and takes ``.first()``, so with any one of the
    three narrowings gone it reads whatever row PostgreSQL hands back first. Where that row
    happens to carry this sack's truck and this sack's instant — which is precisely the
    reissued-track-id and two-loads-one-camera shape the rest of this file is about — the
    answer flips from "this count was dropped" to "already stored", and the sack disappears
    with nothing on screen to say so. That is the Mo1 direction, so each is pinned rather
    than argued about.

    Each test asks the predicate about a draft whose sack is **not** in `count_events`, while
    a row that differs from it in exactly one of the three narrowed columns IS. The right
    answer is False every time; the mutant that drops that narrowing finds the wrong row,
    matches on truck and crossing, and answers True.
    """

    def test_another_tracks_row_does_not_vouch_for_this_sack(self, factory: Any) -> None:
        """Same load, same camera, same truck, same instant — a DIFFERENT track."""
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        stored = _draft(session_id, camera_id, track=61, vehicle_key="veh-A", at=TS)
        assert committer.commit(stored).status == "committed"

        mine = _draft(session_id, camera_id, track=62, vehicle_key="veh-A", at=TS)
        assert committer._durable_row_is_this_sack(mine) is False, (
            "track 61's row says nothing about track 62's sack"
        )

    def test_another_loads_row_does_not_vouch_for_this_sack(self, factory: Any) -> None:
        """One camera, two loads, a reissued track id — a DIFFERENT session."""
        camera_id, session_a = _seed(factory, loaded=0)
        session_b = _second_load_on_the_same_camera(factory, camera_id)
        committer = EventCommitter(factory, SpyPublisher())
        stored = _draft(session_a, camera_id, track=63, vehicle_key="veh-A", at=TS)
        assert committer.commit(stored).status == "committed"

        mine = _draft(session_b, camera_id, track=63, vehicle_key="veh-A", at=TS)
        assert committer._durable_row_is_this_sack(mine) is False, (
            "the other load's stored sack must not make this load's total look whole"
        )

    def test_another_cameras_row_does_not_vouch_for_this_sack(self, factory: Any) -> None:
        """A cross-checked loading point: same load, same track id, a DIFFERENT camera.

        Track ids are per camera, which is the reason the camera is in the key at all.
        """
        camera_a, session_id = _seed(factory, loaded=0)
        camera_b = _second_camera_in_the_same_area(factory, camera_a)
        committer = EventCommitter(factory, SpyPublisher())
        stored = _draft(session_id, camera_a, track=64, vehicle_key="veh-A", at=TS)
        assert committer.commit(stored).status == "committed"

        mine = _draft(session_id, camera_b, track=64, vehicle_key="veh-A", at=TS)
        assert committer._durable_row_is_this_sack(mine) is False, (
            "camera A's row says nothing about camera B's sack"
        )

    def test_a_cameras_row_does_not_vouch_for_a_cameraless_draft(self, factory: Any) -> None:
        """The ``is_(None)`` branch of the camera narrowing, which is a second code path.

        An upload or catch-up replay carries ``camera_id = NULL``. Dropping the narrowing
        altogether lets a live camera's row answer for it; that is the direction that hides
        a lost sack, and it is what this pins.
        """
        camera_a, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        stored = _draft(session_id, camera_a, track=65, vehicle_key="veh-A", at=TS)
        assert committer.commit(stored).status == "committed"

        replay = _draft(session_id, None, track=65, vehicle_key="veh-A", at=TS)
        assert committer._durable_row_is_this_sack(replay) is False, (
            "a camera's row must not vouch for a replay that no camera produced"
        )


class TestTheCoalescingKeysCameraHoldsOnTheWriterSide:
    """The writer's own camera comparison, through the real committer.

    `test_the_same_track_on_two_cameras_is_two_sacks` pins this on the READER, over rows
    `_lost_sack` writes by hand. That leaves `_outstanding_alert_query`'s camera clause —
    the writer's half of the same key — exercised by nothing, which is the pair-covering
    shape round five removed everywhere else: the reader can be right about hand-built rows
    while the writer folds two cameras' losses into one row before the reader ever sees them.

    Two cameras on one loading point, one track id, one truck, one instant. Two sacks, so
    two rows.
    """

    def test_two_cameras_losing_one_track_each_are_two_rows(self, factory: Any) -> None:
        camera_a, session_id = _seed(factory, loaded=0)
        camera_b = _second_camera_in_the_same_area(factory, camera_a)
        _refuse_count_events(factory)
        committer = EventCommitter(factory, SpyPublisher())

        # Three drains of the retry queue, both cameras' drafts each time: the attempts
        # coalesce onto their own rows and the sacks do not coalesce onto each other.
        for _ in range(3):
            for camera_id in (camera_a, camera_b):
                assert (
                    committer.commit(
                        _draft(session_id, camera_id, track=70, vehicle_key="veh-A", at=TS)
                    ).status
                    == "failed"
                )

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 2, (
            f"one row per camera, {len(rows)} found — the writer folded two cameras' "
            f"losses into one before the reader could count them"
        )
        assert {row.camera_id for row in rows} == {camera_a, camera_b}
        assert [(row.extra or {})[count_integrity.ATTEMPTS] for row in rows] == [3, 3]
        assert said is not None
        assert said.startswith("2 sacks counted on this load could not be saved"), said

    def test_a_cameraless_replay_does_not_share_a_camera_s_row(self, factory: Any) -> None:
        """The writer's ``is_(None)`` branch. An upload's loss is its own row."""
        camera_a, session_id = _seed(factory, loaded=0)
        _refuse_count_events(factory)
        committer = EventCommitter(factory, SpyPublisher())

        for _ in range(2):
            for camera_id in (camera_a, None):
                assert (
                    committer.commit(
                        _draft(session_id, camera_id, track=71, vehicle_key="veh-A", at=TS)
                    ).status
                    == "failed"
                )

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
        assert len(rows) == 2, f"the replay's loss is its own row, {len(rows)} found"
        assert {row.camera_id for row in rows} == {camera_a, None}
        assert [(row.extra or {})[count_integrity.ATTEMPTS] for row in rows] == [2, 2]


class TestAFixedBedCameraHasOnlyTheCrossingToSeparateSacks:
    """`FIXED_BED_KEY` — the shape production actually produces on a fixed-bed camera.

    FS-308: where the count is made against an operator-drawn bed rather than a detected
    truck, `pipeline.py` uses the constant ``vehicle_key = FIXED_BED_KEY = "bed"`` — for
    every truck, on every frame, for the whole session. And derived-mode track ids restart at
    1 on a camera-worker restart. So on a fixed-bed camera the identity's five components
    reduce to four that are constant or reusable, and **``crossing_ts`` is the sole
    separator**. That is not a defect — the crossing IS the sack — but a reader who assumes
    ``vehicle_key`` always discriminates will make a wrong change here later, so it is
    written down where they will meet it.

    It is also round three's fixture rule, only partly enforced. `_draft` goes through the
    production constructor, but the ``vehicle_key`` *value* is still test-chosen, and no
    camera emits ``"veh-1"`` or ``"veh-A"``. A suite whose every truck has a distinct key is
    a suite more discriminating than a fixed-bed deployment — a weaker form of exactly what
    blocked round three. These cases use the real constant instead.
    """

    def test_the_constant_really_is_one_string_for_every_truck(self) -> None:
        """The premise, asserted rather than assumed, so it cannot quietly stop being true."""
        assert FIXED_BED_KEY == "bed"
        assert isinstance(FIXED_BED_KEY, str) and FIXED_BED_KEY != ""

    def test_two_crossings_on_a_fixed_bed_camera_are_two_sacks(self, factory: Any) -> None:
        """One track id, one ``vehicle_key``, two instants — and it must be two rows.

        Every other component of the identity is identical here, because on a fixed-bed
        camera that is what production produces. If the crossing left the key this load
        would be told it lost one sack when it lost two.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        _refuse_count_events(factory)
        committer = EventCommitter(factory, SpyPublisher())
        first = _draft(session_id, camera_id, track=1, vehicle_key=FIXED_BED_KEY, at=TS)
        second = _draft(session_id, camera_id, track=1, vehicle_key=FIXED_BED_KEY, at=TS2)

        for _ in range(2):
            for draft in (first, second):
                assert committer.commit(draft).status == "failed"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 2, (
            f"two crossings of one bed are two sacks, {len(rows)} row(s) found — on a "
            f"fixed-bed camera the crossing is the ONLY thing separating them"
        )
        keys = {count_integrity.sack_key(row) for row in rows}
        assert len(keys) == 2 and all(
            key is not None and count_integrity.is_discriminating(key) for key in keys
        )
        assert said is not None
        assert said.startswith("2 sacks counted on this load could not be saved"), said

    def test_the_durable_check_separates_two_bed_crossings(self, factory: Any) -> None:
        """The same shape at the durable check, where `vehicle_key` can no longer help it.

        The stored row and the asked-about draft agree on session, camera, track, type AND
        truck. Only the crossing differs, and on a fixed-bed camera that is the whole of the
        answer.
        """
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        first = _draft(session_id, camera_id, track=1, vehicle_key=FIXED_BED_KEY, at=TS)
        second = _draft(session_id, camera_id, track=1, vehicle_key=FIXED_BED_KEY, at=TS2)
        assert committer.commit(first).status == "committed"

        assert committer._durable_row_is_this_sack(first) is True, "this crossing is stored"
        assert committer._durable_row_is_this_sack(second) is False, (
            "the second crossing of the same bed on the same track was NOT stored, and "
            "vehicle_key cannot tell them apart — only the crossing can"
        )

    def test_a_bed_crossing_refused_as_a_duplicate_is_still_its_own_lost_sack(
        self, factory: Any
    ) -> None:
        """FS-304 refuses the second crossing; the load must still say it is short."""
        camera_id, session_id = _seed(factory, loaded=0)
        committer = EventCommitter(factory, SpyPublisher())
        first = _draft(session_id, camera_id, track=1, vehicle_key=FIXED_BED_KEY, at=TS)
        second = _draft(session_id, camera_id, track=1, vehicle_key=FIXED_BED_KEY, at=TS2)
        assert committer.commit(first).status == "committed"
        assert committer.commit(second).status == "duplicate"

        with factory() as db:
            rows = list(db.execute(select(Alert)).scalars())
            said = count_integrity.sentence(rows)
        assert len(rows) == 1, "the dropped second crossing files its own loss"
        assert (rows[0].extra or {})[count_integrity.VEHICLE_KEY] == FIXED_BED_KEY
        assert (rows[0].extra or {})[count_integrity.CROSSING_TS] == (
            count_integrity.crossing_stamp(TS2)
        )
        assert said is not None
        assert said.startswith("A sack counted on this load could not be saved"), said
