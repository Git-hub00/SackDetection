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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.db import make_session_factory
from app.models import Alert, Camera, CountEvent, LoadingArea, SessionRow
from app.schemas.api import AlertOut
from app.services import count_integrity
from app.services.alerts import CATALOGUE, AlertService
from app.services.events import EventCommitter, EventDraft
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

TS = datetime(2026, 8, 14, 10, 0, 0, tzinfo=UTC)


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


def _draft(session_id: int, camera_id: int | None, *, track: int = 4, type_: str = "LOAD"):
    return EventDraft(
        session_id=session_id,
        camera_id=camera_id,
        track_id=track,
        vehicle_label="Vehicle 1",
        type=type_,  # type: ignore[arg-type]
        ts=TS,
        confidence=0.9,
    )


def _lost_sack(
    factory: Any,
    session_id: int,
    *,
    track: int,
    camera_id: int | None = None,
    type_: str = "LOAD",
    at: datetime = TS,
    resolved_at: str | None = None,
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
            "figure, and see Alerts for what failed and when."
        )

        # A SECOND sack, not a second attempt at the first — see the test below, which is
        # the one that used to pass for the wrong reason.
        _lost_sack(factory, session_id, track=8, at=TS + timedelta(seconds=1))
        with factory() as db:
            two = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert two == (
            "2 sacks counted on this load could not be saved, so this total may be lower "
            "than what was counted. Check it against the weighbridge before you use this "
            "figure, and see Alerts for what failed and when."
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
            "against the weighbridge before you use this figure, and see Alerts for what "
            "failed and when."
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

    def test_the_coverage_note_kinds_are_unchanged(self) -> None:
        """The parity test's own set, restated as a guard on this change.

        `Caveats.tsx` holds `COUNT_NOTE_KINDS` and `FLAGGED_EVENT_NOTE_KINDS` and
        `test_unexplained_zero.py` / `test_upload_alerts.py` read them out of that file to
        prove the page renders every kind the server writes. Widening either list is how a
        new channel makes the old silence noisy, so this asserts neither grew.
        """
        source = (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Caveats.tsx"
        ).read_text()
        coverage = source[source.index("export const COUNT_NOTE_KINDS = [") :]
        coverage = coverage[: coverage.index("]")]
        assert sorted(re.findall(r"'([A-Z_]+)'", coverage)) == [
            "NO_TRUCK_BED",
            "TRUCK_BED_NOT_WATCHED",
            "TRUCK_OUTSIDE_WATCHED_PART",
            "TRUCK_SEEN_PART_OF_THE_TIME",
        ]
        flagged = source[source.index("export const FLAGGED_EVENT_NOTE_KINDS = [") :]
        flagged = flagged[: flagged.index("]")]
        assert re.findall(r"'([A-Z_]+)'", flagged) == ["COUNTS_FLAGGED_AS_DOUBTFUL"]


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
