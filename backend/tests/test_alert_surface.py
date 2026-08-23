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


def _break_one_write(factory: Any) -> Any:
    """A factory whose FIRST session cannot execute. Every later one is real."""
    calls = {"n": 0}

    def broken() -> Any:
        calls["n"] += 1
        real = factory()
        return BrokenSession(real) if calls["n"] == 1 else real

    return broken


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
        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: reset",
                    started_at=TS,
                    ended_at=TS,
                    extra={"fault": count_integrity.COUNT_WRITE_FAULT},
                )
            )
            db.commit()
            one = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert one == (
            "A sack counted on this load could not be saved, so this total may be lower "
            "than what was counted. Check it against the weighbridge before you use this "
            "figure, and see Alerts for what failed and when."
        )

        with factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    code="SYSTEM",
                    severity="red",
                    message="Event write failed — count unchanged: reset",
                    started_at=TS + timedelta(seconds=1),
                    ended_at=TS + timedelta(seconds=1),
                    extra={"fault": count_integrity.COUNT_WRITE_FAULT},
                )
            )
            db.commit()
            two = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert two == (
            "2 sacks counted on this load could not be saved, so this total may be lower "
            "than what was counted. Check it against the weighbridge before you use this "
            "figure, and see Alerts for what failed and when."
        )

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

    def test_two_lost_counts_are_counted_and_not_guessed_at(self, factory: Any) -> None:
        """It says how many attempts failed. It does NOT claim the total is short by N.

        FSD §13 re-attempts a failed draft, so an attempt that failed and then landed
        leaves a row behind with the count correct. "may be lower" is the honest strength.
        """
        _, session_id = _seed(factory)
        with factory() as db:
            for track in (5, 6):
                db.add(
                    Alert(
                        session_id=session_id,
                        code="SYSTEM",
                        severity="red",
                        message=f"Event write failed — count unchanged: track {track}",
                        started_at=TS + timedelta(seconds=track),
                        ended_at=TS + timedelta(seconds=track),
                        extra={"fault": count_integrity.COUNT_WRITE_FAULT},
                    )
                )
            db.commit()
            said = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert said is not None
        assert said.startswith("2 sacks counted on this load could not be saved")
        assert "may be lower" in said
        assert "short by 2" not in said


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

    def test_a_retry_that_finally_lands_leaves_the_total_right(self, factory: Any) -> None:
        """A failure followed by a success is one count, and the load says so.

        The alert row stays behind — it is the record that an attempt failed — which is why
        the sentence says the total MAY be lower rather than claiming a shortfall.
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
            said = count_integrity.sentence(list(db.execute(select(Alert)).scalars()))
        assert said is not None, "the failed attempt is still on the record"
        assert "may be lower" in said
