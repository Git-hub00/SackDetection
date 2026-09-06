"""SAC-134. The live path gets the sentence the upload path already had.

`line_placement` shipped wired to `uploads._analyse` only, and named that as the first of
its own three limits: *"THE LIVE PATH GETS NOTHING. This is wired to the upload path
only."* A live load on a camera whose counting line is in the wrong place reported a
figure of the wrong sign in silence. This file proves the wiring that closes it.

A separate file from `test_line_placement_wiring.py` for the reason that file gives about
`test_line_placement.py`: that one proves the same rule over the UPLOAD path, and the two
paths differ in a way that matters — a live load can have two cameras attached, each with
its own line drawn in its own place, while an upload writes `camera_id = NULL` and has one.
So the live reader must filter on `camera_id`, and half of what is proved here is that it
does.

`test_line_placement.py` proves the rule itself in memory and needs no database.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import Camera, CountEvent, LoadingArea, SessionRow
from app.services.line_placement import FAULT_ALONG_PATH, FAULT_WENT_BACKWARDS
from app.services.session_store import SqlSessionStore
from app.services.sessions import OpenSessionSpec
from app.vision.camera_worker import NO_SESSION, LoadCoverage

#: The crossings measured off the owner's own clip, the same tuple
#: `test_line_placement_wiring.py` uses for the upload path — a REMOVE and a LOAD on the
#: SAME track 0.48 s apart (a sack over the line and straight back), and one lone REMOVE.
#: `video_ts` is media time, which for a live stream is elapsed time since the stream
#: started; the `ts` column beside it is the system clock (DR-104) and must not be read.
MEASURED = (
    ("REMOVE", 1, 36.66),
    ("LOAD", 1, 37.14),
    ("REMOVE", 4, 47.05),
)

#: A line doing its job: every crossing a LOAD, none cancelling, net positive.
CLEAN = (
    ("LOAD", 1, 10.0),
    ("LOAD", 2, 20.0),
    ("LOAD", 3, 30.0),
    ("LOAD", 4, 40.0),
)


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


class _Calibration:
    """Only what `LoadCoverage` reads off a calibration for THIS note.

    `counting_line` is the whole switch, exactly as it is in `uploads._line_notes`. The
    other fields exist because `__init__` reads them for the SAC-80 coverage note and
    would otherwise take their `getattr` defaults — which is fine, but stating them keeps
    this stub from silently becoming a test of the defaults.
    """

    def __init__(self, *, counting_line: object | None) -> None:
        self.counting_line = counting_line
        self.uses_fixed_bed = True
        self.bed_covers_watched_share = 0.5
        self.loading_zone = None


class _Result:
    """`RegionCounters.read` is documented as reading a stub result as zeros."""


def _seed(
    factory: Any,
    crossings: tuple[tuple[str, int, float], ...],
    *,
    camera_id: int | None = None,
    preexisting: bool = False,
    extra_rows: tuple[tuple[str, int, float, int | None], ...] = (),
) -> tuple[int, int]:
    """One live session, one camera, and `count_events` rows exactly as the live path writes.

    `camera_id` is a REAL id on every row this camera owns, which is the difference from
    the upload path — `events.py` sets it from the draft and only an upload leaves it NULL.
    """
    with factory() as db:
        area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"north-out-{uuid4().hex[:6]}",
            area_id=area.id,
            stream_url="rtsp://192.0.2.10:554/stream",
            is_primary=True,
            status="OK",
        )
        db.add(camera)
        db.commit()
        area_id, mine = int(area.id), int(camera.id)

    # Through the store, the way `SessionCoordinator._open` opens one: the direction rule
    # is gated on `preexisting_sacks`, so it is set on the real write path rather than
    # poked into a hand-built row.
    session_id = SqlSessionStore(factory).open_session(
        OpenSessionSpec(
            area_id=area_id,
            vehicle_label="Vehicle 1",
            started_at=datetime.now(UTC),
            mode="AUTO",
            preexisting_sacks=preexisting,
        )
    )
    owner_of_mine = camera_id if camera_id is not None else mine
    with factory() as db:
        rows = [(k, t, ts, owner_of_mine) for k, t, ts in crossings] + list(extra_rows)
        for kind, track_id, media_ts, owner in rows:
            db.add(
                CountEvent(
                    session_id=session_id,
                    camera_id=owner,
                    track_id=track_id,
                    vehicle_label="Vehicle 1",
                    type=kind,
                    ts=datetime.now(UTC),
                    confidence=0.9,
                    extra={"video_ts": media_ts, "vehicle_key": "counting-line"},
                )
            )
        db.commit()
    return mine, session_id


def _notes(factory: Any, session_id: int) -> list[dict]:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        return list(row.notes or [])


def _close_load(
    factory: Any,
    *,
    camera_id: int,
    session_id: int,
    counting_line: object | None,
) -> LoadCoverage:
    """Drive the REAL seam: open the load on the worker, then move it off.

    Through `follow` rather than by calling the writer, because the point of this file is
    that something CALLS it. `test_line_placement_wiring.py` says why in its own header —
    the last time this project added a rule and wired it in, review deleted the wiring
    line and ten suites still passed.
    """
    coverage = LoadCoverage(
        factory,
        camera_id=camera_id,
        calibration=_Calibration(counting_line=counting_line),
    )
    result = _Result()
    coverage.follow(session_id, result)
    coverage.follow(NO_SESSION, result)
    return coverage


class TestTheLiveLoadNowGetsItsSentence:
    def test_a_misplaced_line_on_a_live_load_is_named(self, factory: Any) -> None:
        """The defect SAC-134 was raised for, answered.

        Before this change these same rows on this same path produced no note at all.
        """
        camera_id, session_id = _seed(factory, MEASURED)
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        kinds = [note["kind"] for note in _notes(factory, session_id)]
        assert FAULT_WENT_BACKWARDS in kinds, (
            "a live load whose net went backwards from an empty truck must say so; these "
            f"rows produced {kinds!r}"
        )

    def test_the_note_is_shaped_like_every_other_note_on_this_path(self, factory: Any) -> None:
        """`Caveats.tsx` keys each rendered note on `note.at`, and the archive carries it."""
        camera_id, session_id = _seed(factory, MEASURED)
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        note = _notes(factory, session_id)[0]
        assert set(note) == {"kind", "message", "at"}, f"unexpected note shape: {note!r}"
        assert isinstance(note["at"], str) and note["at"], "a note with no timestamp"
        assert note["message"].strip(), "a note with no sentence is not a note"


class TestOnlyThisCamerasOwnCrossingsAreJudged:
    """The one real difference from the upload path, and the reason it is load-bearing."""

    def test_a_second_cameras_crossings_are_not_pooled_into_this_verdict(
        self, factory: Any
    ) -> None:
        """Two cameras on one truck, each with its own line in its own place.

        The second camera's rows are a clean run of LOADs. If the reader filtered on
        `session_id` alone it would judge camera 1's placement using camera 2's crossings
        and reach a different verdict — and report it against a camera whose line it never
        measured.
        """
        camera_id, session_id = _seed(
            factory,
            MEASURED,
            extra_rows=tuple((k, t + 100, ts, 9_999) for k, t, ts in CLEAN),
        )
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        kinds = [note["kind"] for note in _notes(factory, session_id)]
        assert FAULT_WENT_BACKWARDS in kinds, (
            "another camera's clean crossings changed this camera's verdict, so the reader "
            f"is not filtering on camera_id; got {kinds!r}"
        )

    def test_an_uploads_rows_can_never_reach_the_live_reader(self, factory: Any) -> None:
        """An upload writes `camera_id = NULL` (`events.py` skips it for those).

        **The first version of this test proved nothing, and review measured that.** It gave
        this camera four clean LOADs and put the oscillating rows on `camera_id = NULL`;
        pooled, that is 7 crossings with 2 cancelling — a share of 0.286, under the 1/3
        `along_path` needs — and `removes` never exceeds `loads`, so NEITHER fault fires
        whether the rows are pooled or not. It passed with the filter deleted.

        The row set below is chosen so the two answers DIFFER. This camera contributes one
        lone LOAD, which is silent on its own. Pooled with the NULL rows it becomes 4
        crossings of which 2 cancel — a share of 0.5, over the threshold — so a reader that
        ignored `camera_id` would raise `LINE_ALONG_PATH` here.
        """
        camera_id, session_id = _seed(
            factory,
            (("LOAD", 1, 5.0),),
            extra_rows=tuple((k, t + 200, ts, None) for k, t, ts in MEASURED),
        )
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        assert _notes(factory, session_id) == [], (
            "an upload's NULL-camera rows reached the live reader: pooled they raise "
            "LINE_ALONG_PATH, and this camera's own single crossing cannot"
        )


class TestSilenceWhereSilenceIsRight:
    def test_a_zone_counted_camera_gets_nothing(self, factory: Any) -> None:
        """No counting line means the question does not apply.

        Its LOAD/REMOVE pattern means something else entirely, and a sentence naming a
        line it has no line for would be worse than saying nothing. Same rule as
        `uploads._line_notes`.
        """
        camera_id, session_id = _seed(factory, MEASURED)
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=None)

        assert _notes(factory, session_id) == [], (
            "a camera counting on a zone was handed a note about a counting line"
        )

    def test_a_line_doing_its_job_produces_no_note(self, factory: Any) -> None:
        """A warning printed on every load is worth exactly what no warning is worth."""
        camera_id, session_id = _seed(factory, CLEAN)
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        assert _notes(factory, session_id) == [], (
            "a clean line produced a fault, which would make the note meaningless"
        )

    def test_a_part_loaded_truck_is_not_accused_of_an_inverted_line(self, factory: Any) -> None:
        """`preexisting_sacks` narrows the direction rule, and it is read live.

        A truck that arrived part-loaded and was emptied has a negative net that is a
        legitimate delta, not evidence of anything.
        """
        camera_id, session_id = _seed(factory, MEASURED, preexisting=True)
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        kinds = [note["kind"] for note in _notes(factory, session_id)]
        # The EXACT verdict, not just the absence of one fault: measured, these rows with
        # `preexisting_sacks=True` give ('LINE_ALONG_PATH',). Asserting only the absence
        # would pass just as well if nothing at all were written, which is how review found
        # the sibling test in this file proving nothing.
        assert kinds == [FAULT_ALONG_PATH], (
            f"expected the along-path fault alone for a part-loaded truck; got {kinds!r}"
        )


class TestNothingIsSaidUntilTheLoadIsOver:
    """SAC-134's acceptance item 1, answered by construction and now pinned.

    The ticket's worry: `report()` judges a COMPLETED set of crossings, a live load
    accumulates, and `went_backwards` needs three crossings — so a verdict evaluated
    continuously would fire partway through a load and un-fire as more sacks cross.
    *"A sentence that appears, disappears and reappears is worse than silence."*

    The implementation never evaluates continuously: `follow` writes only on the transition
    AWAY from a session id. This class is the assertion that makes that a fact rather than
    my claim about my own code — without it the whole no-flicker argument rests on nothing.
    """

    def test_no_note_appears_while_the_load_is_still_open(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory, MEASURED)
        coverage = LoadCoverage(
            factory,
            camera_id=camera_id,
            calibration=_Calibration(counting_line=object()),
        )
        result = _Result()
        # Every frame of an open load, including re-delivery of the same assignment, which
        # is what the session manager actually does — it republishes on any change to an area.
        for _ in range(25):
            coverage.follow(session_id, result)
            assert _notes(factory, session_id) == [], (
                "a verdict was written while the load was still open, so it can flicker as "
                "later crossings change the answer"
            )
        coverage.follow(NO_SESSION, result)
        kinds = [note["kind"] for note in _notes(factory, session_id)]
        assert FAULT_WENT_BACKWARDS in kinds, (
            "nothing was written when the load closed either, so the loop above is "
            f"vacuous: {kinds!r}"
        )


class TestTheSentenceSaysWhoseCrossingsItMeasured:
    """Review's blocker: the shared message says "this LOAD's count", and on a live load
    that premise is false as soon as two cameras commit — which SAC-67 makes the shipped
    behaviour for any camera with `counts_sacks` ticked."""

    def test_a_single_camera_load_names_the_camera(self, factory: Any) -> None:
        camera_id, session_id = _seed(factory, MEASURED)
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        message = _notes(factory, session_id)[0]["message"]
        assert message.startswith(f"Camera {camera_id}: "), (
            f"the note does not say which camera it measured: {message[:120]!r}"
        )
        assert "more than one camera counted this load" not in message, (
            "a one-camera load was given the shared-load caveat"
        )

    def test_a_two_camera_load_does_not_claim_to_be_the_loads_figure(self, factory: Any) -> None:
        """The measured defect: the load's own figure was 8 while this note said -1 is wrong."""
        camera_id, session_id = _seed(
            factory,
            MEASURED,
            extra_rows=tuple((k, t + 100, ts, 9_999) for k, t, ts in CLEAN),
        )
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        notes = _notes(factory, session_id)
        assert notes, "the fault must still be raised — suppressing it loses the warning"
        for note in notes:
            assert "more than one camera counted this load" in note["message"], (
                "on a load several cameras counted, the note still presents this camera's "
                f"arithmetic as the load's figure: {note['message'][:200]!r}"
            )


class TestTheNoteCostsNothingItShouldNotCost:
    def test_the_count_itself_is_untouched(self, factory: Any) -> None:
        """`line_placement` states it outright: neither fault changes a count.

        The owner's constraint on this whole change is that the counting must not move, so
        it is asserted rather than assumed.
        """
        camera_id, session_id = _seed(factory, MEASURED)
        before = _net(factory, session_id)
        _close_load(factory, camera_id=camera_id, session_id=session_id, counting_line=object())

        assert _net(factory, session_id) == before, "composing a note changed the count"
        assert _notes(factory, session_id), "and the note was written, so this is not vacuous"

    def test_the_coverage_note_does_not_suppress_the_line_note(self, factory: Any) -> None:
        """The two writers keep separate once-per-load guards, and this is why.

        `_write` appends the session id to its own deque BEFORE it composes. A shared
        deque would mean the coverage note always suppressed the line note for the same
        load — the line note would never be written at all, on any load, and every test
        above would still pass if it were the only one reached.
        """
        camera_id, session_id = _seed(factory, MEASURED)
        coverage = _close_load(
            factory, camera_id=camera_id, session_id=session_id, counting_line=object()
        )

        assert session_id in coverage._reported, "the coverage writer did not run"  # noqa: SLF001
        assert session_id in coverage._line_reported, "the line writer did not run"  # noqa: SLF001
        assert _notes(factory, session_id), "and the line note survived the coverage note"

    def test_a_reopened_load_does_not_collect_a_second_copy(self, factory: Any) -> None:
        """FS-403 lets a completed session reopen inside half an hour.

        The worker sees that as an attach to an id it has already closed. Without the
        guard the same truck would carry two identical notes disagreeing about nothing.
        """
        camera_id, session_id = _seed(factory, MEASURED)
        coverage = LoadCoverage(
            factory,
            camera_id=camera_id,
            calibration=_Calibration(counting_line=object()),
        )
        result = _Result()
        for _ in range(3):
            coverage.follow(session_id, result)
            coverage.follow(NO_SESSION, result)

        kinds = [note["kind"] for note in _notes(factory, session_id)]
        assert len(kinds) == len(set(kinds)), f"the same load collected duplicates: {kinds!r}"

    def test_an_unreadable_database_costs_the_note_and_nothing_else(self, factory: Any) -> None:
        """Guarded whole, for the reason `_write` is guarded whole.

        This runs inside `CameraPipeline.on_frame`, and the frame callback goes on to
        publish the live view and offer the FS-901 stills. A brief database outage must
        cost a sentence, never the picture on the wall.
        """

        def broken() -> Any:
            raise RuntimeError("database is briefly unreachable")

        coverage = LoadCoverage(
            broken,
            camera_id=1,
            calibration=_Calibration(counting_line=object()),
        )
        result = _Result()
        coverage.follow(7, result)
        coverage.follow(NO_SESSION, result)  # must not raise


def _net(factory: Any, session_id: int) -> int:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        return int(row.net_count or 0)
