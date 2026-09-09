"""A count of zero must never be indistinguishable from a count that could not be attempted.

## The measured failure

The product owner's own mill video went through `POST /api/uploads` with the shipped
`sack-detector-cuval-v1.onnx`:

    frames analysed        1775 of 3699
    frames with sack boxes 1770  (99.7%), mean 2.13 per frame, 0.84-0.92 confidence
    blue "+1" boxes        0
    net count              0
    status                 COMPLETED
    alerts                 0
    notes                  none explaining it

A hand tally of the same clip is **9**. The detector saw sacks on virtually every frame,
the system counted zero, and it reported COMPLETED with green dots and nothing said.

The mechanism was never in doubt. Without a hand-traced bed, FS-306 derives the counting
region from a **detected vehicle**, and the shipped detector has no `vehicle` class at all
(`{"0": "sack"}`) — a class histogram over 11 frames of that clip: `sack` 31, `human` 4,
`road_vehicle` 1, `vehicle` **0**. No vehicle, no region; no region and `counting_fsm` can
never find a sack inside anything. With the bed traced once, the same clip returned 8.
`upload_worker_main._upload_calibration`'s own docstring already called it "a region that
holds nothing, which reads as a confident zero".

So the mechanism was understood and **the silence was the defect**. These tests are about
the silence.

## Why the suite missed it

`tests/fixtures/scenarios.py` has carried `NO_VEHICLE` — sacks moving with no vehicle in
the frame — since SAC-12, with `expected_loads=0`, and `test_pipeline.py` asserts that zero
on every run. The suite therefore *pinned the fault as correct behaviour*: it checked that
the number was 0 and never asked whether anything said why. That scenario is reused below
for the opposite purpose, because the geometry is exactly right and only the question was
wrong.

## What each part pins

1. **The decision** (`RegionReport`) — which of the eight states a run ended in, including
   the one that must stay silent. A note on every zero is worth what no note is worth.
   (It said "four" until SAC-157 round 5 — one of a run of wrong statements of this module's
   own state count, this one in the feature's test file, found after a release note had
   claimed the whole run was corrected. **No ordinal**: round 5 called this "the eighth" and
   round 7 gave the same number to a different one, so the tally became its own miscount.
   What the run argues for is the method — count by `grep -c`, not by memory.)
2. **The measurement** (`CameraPipeline`) — that the five per-frame counters the decision
   rests on are the real thing, taken over a real MP4 with a real FSM, and that they come
   out DIFFERENT for footage that could be counted and footage that could not.
3. **The report** (`UploadRunner`) — that the sentence reaches `sessions.notes`, which is
   what the load's page renders, for the same footage that produced the zero.
4. **The progress bar** — the smaller version of the same dishonesty, in the same run.

Every fixture is paired: the failing case and its neighbour that must NOT fire, with
different values, because a fixture where right and wrong agree is this project's most
repeated defect.

## SAC-76, the fourth state

The state added later is the one that hid *inside* the silent case. On a camera with a
hand-traced bed, a loading zone drawn so that it misses that bed leaves a region on every
frame and no sack on any of them — because the zone filter threw every sack away before
the bed was ever tested — so the diagnosis reads case 2 and correctly says nothing about a
zero that was never a measurement. Reproduced before it was fixed, over the real pipeline:
48 frames analysed, a region on 48, sacks tracked on 0, net 0, no note; the identical clip
with the watched part drawn over the bed returned 1. Its fixtures are paired the same way,
and the pairing is the point — an overlapping-zone fixture that discards nothing cannot
tell the fourth state from the second, because right and wrong would both be 0.

## SAC-78, the fifth state

The state added after that is the only one of the five that existed to correct a *sentence*
rather than to break a silence, and it is the one this file's own headline measurement can
be mistaken for. With no hand-traced bed the counting region is derived from a detected
vehicle (FS-306), so the vehicle detection is the region's only source — and the loading
zone filter discards a vehicle outside the watched part exactly as silently as it used to
discard a sack. Nothing survives to derive a region from, `region_never_existed` holds, and
case 1 then told the operator:

    ...and no whole truck was ever in shot for the system to work it out on its own.

A truck WAS in shot. It was detected and thrown away by the operator's own drawn shape, and
that sentence sends them hunting for a truck that was there all along while saying nothing
about the shape that caused it.

**The two runs are told apart by one number and by nothing else**, which makes the fixture
pairing here load-bearing rather than decorative: the new state is trucks-discarded high
with a region on no frame; the genuine no-truck case — the one measured on the owner's mill
footage, whose detector's `vehicle` class count is **0** — is trucks-discarded 0 with a
region on no frame. Zeros on both sides of the pair would make right and wrong the same
value, which is what `TestATruckTheWatchedPartShutOut` exists not to do.

And *which* detections count is the correctness of the whole state. The measurement counts
only what the vehicle tracker itself would have kept — its own class name, its own
activation confidence — because a box below that confidence would never have become a track
and so never have derived a region. Counting one would fire the new sentence on a camera
where the truck was never trackable, blaming an operator's drawing for a detector limit.
That is pinned by its own pair of fixtures over the real pipeline.
"""

from __future__ import annotations

import itertools
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import Camera, LoadingArea, MediaAsset, SessionRow, Upload
from app.services.counting_region import (
    COUNT_COVERAGE_KINDS,
    DISCARDED_SHARE_THAT_MEANS_DISAGREEMENT,
    NOTE_BED_COVERS_WATCHED,
    NOTE_BED_GUESSED,
    NOTE_BED_NOT_WATCHED,
    NOTE_NO_TRUCK_BED,
    NOTE_PART_OF_THE_VIDEO,
    NOTE_SACKS_SHUT_OUT,
    NOTE_TRUCK_NOT_WATCHED,
    NOTE_WATCHED_UNUSABLE,
    VEHICLE_SHARE_THAT_MEANS_THE_TRUCK_WAS_SHUT_OUT,
    LiveLoadReport,
    RegionReport,
)
from app.services.events import EventCommitter
from app.services.upload_worker_main import _upload_calibration
from app.services.uploads import UploadRunner
from app.vision.counting_fsm import CountingFsm, FsmParams
from app.vision.pipeline import CameraPipeline, PipelineResult
from app.vision.stream import FileSource, Frame, Sampler, SourceHealth
from app.vision.tracker import TrackerBundle
from tests.fixtures import scenarios
from tests.fixtures.scenarios import BED_BAND, FPS, FRAME_H, FRAME_W, LOADING_ZONE, Scenario

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


# ── Part 1: which kind of zero is this ─────────────────────────────────────────


#: SAC-157 round 10. The sweep the release note's counts are derived from, shared by
#: `TestTheReleaseNoteAgreesWithTheCode` below. Cached because it builds 27,648 reports.
_VANISHED: frozenset[str] | None = None

#: This module's own source, for the counts that are falsifiable by counting.
SOURCE = (Path(__file__).resolve().parents[1] / "app/services/counting_region.py").read_text(
    encoding="utf-8"
)


#: Number words, because the release note is prose and the assertions have to check the
#: words it uses. Small and closed on purpose: a figure needing a word outside this range is
#: a figure that should not be in a release note.
_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
}


def _kinds_that_vanish_on_a_line_camera() -> frozenset[str]:
    """Which note kinds are reachable with the flag off and unreachable with it on.

    The whole field space, both report classes, so the answer is measured rather than read
    off the three gated predicates — a predicate can be shared, which is exactly the
    distinction four rounds of prose got wrong.
    """
    global _VANISHED
    if _VANISHED is None:
        axes: dict[str, tuple[Any, ...]] = {
            "frames_analysed": (0, 48),
            "frames_with_region": (0, 20, 48),
            "frames_with_sacks": (0, 48),
            "frames_with_sacks_thrown_away": (0, 2, 40),
            "frames_with_truck_thrown_away": (0, 2, 40),
            "bed_traced": (False, True),
            "camera_named": (False, True),
            "region_provisional": (False, True),
            "watched_traced": (False, True),
            "bed_covers_watched": (None, 0.0, 0.62, 1.0),
        }
        keys = list(axes)
        off: set[str] = set()
        on: set[str] = set()
        for cls in (RegionReport, LiveLoadReport):
            for combo in itertools.product(*(axes[k] for k in keys)):
                fields = dict(zip(keys, combo, strict=True))
                lit = cls(counts_on_a_line=False, **fields).note()
                line = cls(counts_on_a_line=True, **fields).note()
                if lit:
                    off.add(lit["kind"])
                if line:
                    on.add(line["kind"])
        _VANISHED = frozenset(off - on)
    return _VANISHED


def _report(**overrides: Any) -> RegionReport:
    """A run that COULD count: region on every frame, sacks throughout, bed traced.

    Deliberately the silent case, so every test below has to move a field to make its
    message appear. A helper whose default already fired would let a mutation that fires
    on everything pass every test in this class.
    """
    return RegionReport(
        **{
            "frames_analysed": 1775,
            "frames_with_region": 1775,
            "frames_with_sacks": 1770,
            # Nothing thrown away by the watched part either: the two shapes the operator
            # drew agree, which is the other half of "a run that could count" and the
            # default case 4 has to be moved off to fire.
            "frames_with_sacks_thrown_away": 0,
            # SAC-78. Nor was the truck thrown away — on this run there is a region on
            # every frame, so one plainly survived. Case 5 has to move this AND
            # `frames_with_region` to fire, which is what makes its fixture a pair.
            "frames_with_truck_thrown_away": 0,
            "bed_traced": True,
            "camera_named": True,
            # The region came from a bed somebody drew, so it is not the guessed region
            # case 6 is about. Part of "a run that COULD count" for the same reason
            # `bed_traced` is: a helper whose default already fired would let a mutation
            # that fires on everything pass every test in this class.
            "region_provisional": False,
            # SAC-80 round 5. True, so the only thing gating case 8 in these tests is
            # `bed_covers_watched` — which the line below keeps measurable. Defaulted the
            # other way, every test in this file would silently stop exercising the state at
            # all, which is the failure mode `RegionReport`'s no-defaults rule exists for.
            "watched_traced": True,
            # SAC-80. A bed covering 62% of the watched part: generously traced — the
            # runbook's own example measures 0.876 — and comfortably below the threshold, so
            # case 7 has to be moved off to fire, exactly like the two fields above it. NOT
            # None here: None means "unanswerable", and a default of None would let a
            # mutation that fires on every measurable bed pass every test in this class.
            "bed_covers_watched": 0.62,
            **overrides,
        }
    )


def _unwatched_bed(**overrides: Any) -> RegionReport:
    """SAC-76: the bed traced on one part of the picture and the watched part on another.

    Every number here comes off the reproduction, scaled to the mill video's frame count:
    a region on all 1,775 frames (a drawn bed is there whether or not anything is
    recognised), not one sack ever reaching it, and 1,770 frames on which a sack was in
    the picture and thrown out before the bed could be tested.

    It differs from `_report()` in TWO fields and they move in opposite directions, which
    is what makes the pair worth having: the sacks that `_report` counts as tracked are
    the sacks this one counts as discarded, so no single wrong number satisfies both.
    """
    return _report(**{"frames_with_sacks": 0, "frames_with_sacks_thrown_away": 1770, **overrides})


def _truck_shut_out(**overrides: Any) -> RegionReport:
    """SAC-78: no bed traced, and the watched part drawn so that the truck falls outside it.

    Scaled to the mill video's frame count like its neighbours. A region on NO frame — with
    no bed traced there is nothing to derive one from once the truck is discarded — and a
    truck in the picture and thrown out on 1,770 of the 1,775 frames analysed.

    It differs from `_no_truck_at_all()` below in exactly ONE field, and that is the point
    of the pair: the two runs are the same shape, the same missing bed and the same count of
    nothing, and the only thing separating "a truck was in shot and you drew round it" from
    "no truck was ever in shot" is how many frames threw one away. Both being zero is the
    fixture defect this pairing exists to avoid.

    1,743 and not 1,770: every other frame count in this file is 1,770, so a sentence that
    read its numerator off `frames_with_sacks` or off the sack discard count would produce
    the same string as one that read it off the truck discard count. The three numbers here
    are deliberately 1,770 sack frames, 0 sacks discarded and 1,743 trucks discarded — a
    truck that rolled in a couple of seconds into the clip — so each can only come from its
    own field.
    """
    return _report(
        **{
            "frames_with_region": 0,
            "bed_traced": False,
            "frames_with_truck_thrown_away": 1743,
            **overrides,
        }
    )


def _no_truck_at_all(**overrides: Any) -> RegionReport:
    """Case 1: no bed traced, and no truck was ever tracked to derive one from.

    A **vehicle-capable** camera — `models/sack-detector-north-out-v1`, classes
    `{"0": "sack", "1": "vehicle"}` — on footage where the model found no truck. Nothing was
    discarded by the watched part and nothing could have been, which is the one field
    separating this from `_truck_shut_out` above, and this is the run whose wording SAC-78
    must not touch.

    It used to be described as the product owner's own mill footage, and it is no longer
    that run. That clip's detector has no `vehicle` class at all — a class histogram over 11
    frames of it: `sack` 31, `human` 4, `road_vehicle` 1, `vehicle` **0** — so
    `_derive_zones` now gives it the provisional whole-frame region and a count, and its
    report is `_guessed_bed()` below. What is left in case 1 is a camera that COULD have seen
    a truck and did not.
    """
    return _truck_shut_out(**{"frames_with_truck_thrown_away": 0, **overrides})


def _guessed_bed(**overrides: Any) -> RegionReport:
    """Case 6: no bed traced, a detector with no `vehicle` class, so the whole frame — a guess.

    The product owner's own mill footage, as it is now analysed. Every field except the last
    is what `_report` calls "a run that could count" — a region on all 1,775 frames and
    sacks tracked on 1,770 of them — because that is exactly what the provisional region
    produces: it depends on no detection, so it is there on every frame, and sacks reach it.

    It differs from `_report()` in TWO fields, `bed_traced` and `region_provisional`, and
    both are needed: drop the first and the run claims a bed was drawn AND guessed, drop the
    second and it is an ordinary FS-306 camera whose truck was in shot throughout, which is
    silent and correctly so.
    """
    return _report(**{"bed_traced": False, "region_provisional": True, **overrides})


class TestWhichKindOfZeroThisIs:
    def test_a_genuine_zero_is_left_alone(self) -> None:
        """Case 2, and the constraint the other cases are worth nothing without.

        A region that was there throughout and nothing crossing it is a real answer to a
        real question. A warning printed on every zero is exactly as informative as no
        warning, so this must stay None — and it is the assertion that fails if the
        diagnosis is widened to "the count was zero".
        """
        assert _report().note() is None
        assert _report().message() is None

    def test_a_zero_with_nowhere_to_count_names_the_missing_bed(self) -> None:
        message = _report(frames_with_region=0, bed_traced=False).message()
        assert message is not None
        assert "truck bed has not been marked out for this camera" in message
        assert "put the file through again" in message

    def test_and_says_the_sacks_were_there_all_along(self) -> None:
        """The contradiction, in the system's own numbers. This is the whole ticket.

        Sacks in the picture on 1,770 of 1,775 frames beside a count of nothing is
        something the run can see about itself, and reporting the missing bed without it
        leaves the operator unable to tell this from a video of an empty yard.
        """
        message = _report(frames_with_region=0, bed_traced=False).message()
        assert message is not None
        assert "1,770 of the 1,775 frames looked at" in message
        assert "not about the video" in message

    def test_a_zero_with_no_sacks_in_it_does_not_claim_there_were_sacks(self) -> None:
        """The same state with an honest difference: nothing was seen, so nothing is said.

        Paired with the test above and differing in one field, because a message that
        mentioned sacks unconditionally would pass that one and be false here.
        """
        message = _report(frames_with_region=0, bed_traced=False, frames_with_sacks=0).message()
        assert message is not None
        assert "truck bed has not been marked out" in message
        assert "frames looked at" not in message
        assert "Sacks were in the picture" not in message

    def test_a_file_with_no_camera_named_is_told_to_name_one(self) -> None:
        """A different fix, because a different thing is missing.

        Telling somebody to mark out the bed on a camera they never named sends them
        looking for a screen that is not there.
        """
        message = _report(frames_with_region=0, bed_traced=False, camera_named=False).message()
        assert message is not None
        assert "Say which camera this footage came from" in message
        assert "has not been marked out for this camera" not in message

    def test_a_bed_that_covers_nothing_is_not_reported_as_an_unmarked_one(self) -> None:
        """The third fix. Reachable only through a bed that scales to no area on this
        frame size — the calibration endpoint refuses one at save time — and worth a
        branch anyway: answering it with either sentence above would send an operator to
        redo work they had already done, or to a camera they had already named."""
        message = _report(frames_with_region=0).message()
        assert message is not None
        assert "covers nothing on this video's picture" in message
        assert "has not been marked out" not in message

    def test_a_region_that_came_and_went_reports_the_proportion(self) -> None:
        """Case 3. Not gated on the count: a load that counted 2 of 9 because the truck
        was only in shot at the end is the same fault, quieter."""
        note = _report(frames_with_region=412).note()
        assert note is not None
        assert note["kind"] == NOTE_PART_OF_THE_VIDEO
        message = _report(frames_with_region=412).message()
        assert message is not None
        assert "412 of the 1,775 frames looked at" in message
        assert "not of the whole file" in message

    def test_a_region_present_throughout_is_not_reported_as_partial(self) -> None:
        """The boundary, from the other side: 1,775 of 1,775 is not a partial count."""
        assert _report(frames_with_region=1775).message() is None

    def test_a_run_that_analysed_nothing_is_a_different_fault(self) -> None:
        """A file that decoded no frames has an empty region count for a reason that has
        nothing to do with the truck bed, and sending its operator to trace one would send
        them to fix the wrong thing."""
        assert _report(frames_analysed=0, frames_with_region=0, frames_with_sacks=0).note() is None

    def test_the_note_is_shaped_like_every_other_session_note(self) -> None:
        note = _report(frames_with_region=0, bed_traced=False).note()
        assert note is not None
        assert set(note) == {"kind", "message", "at"}
        assert note["kind"] == NOTE_NO_TRUCK_BED
        # Parses as a timestamp — the load page and the archive both read this field.
        datetime.fromisoformat(note["at"])

    def test_the_eight_kinds_are_distinct_and_pinned_as_stored(self) -> None:
        """The kinds are wire values, so they are asserted as LITERALS.

        Every other assertion here compares a note's kind against the constant that
        produced it, which cannot fail when the constant itself is what moved: mutation
        testing collapsed both kinds to one string and all 24 tests passed. A kind is
        written into `sessions.notes`, comes back out of `GET /api/sessions/{id}`, and is
        matched by name in `frontend/src/components/Caveats.tsx` — the literals are the
        contract, and their being DISTINCT is the point of there being more than one.

        The count in this method's name is derived nowhere, so it is asserted below
        against `COUNT_COVERAGE_KINDS` itself rather than trusted: adding a kind without
        adding it here fails on the set comparison, whatever the name says.
        """
        assert NOTE_NO_TRUCK_BED == "NO_TRUCK_BED"
        assert NOTE_PART_OF_THE_VIDEO == "TRUCK_SEEN_PART_OF_THE_TIME"
        assert NOTE_BED_NOT_WATCHED == "TRUCK_BED_NOT_WATCHED"
        assert NOTE_TRUCK_NOT_WATCHED == "TRUCK_OUTSIDE_WATCHED_PART"
        assert NOTE_BED_GUESSED == "TRUCK_BED_GUESSED"
        assert NOTE_BED_COVERS_WATCHED == "TRUCK_BED_COVERS_WATCHED_PART"
        assert NOTE_WATCHED_UNUSABLE == "WATCHED_PART_UNUSABLE"
        assert NOTE_SACKS_SHUT_OUT == "SACKS_OUTSIDE_WATCHED_PART"
        assert COUNT_COVERAGE_KINDS == {
            "NO_TRUCK_BED",
            "TRUCK_SEEN_PART_OF_THE_TIME",
            "TRUCK_BED_NOT_WATCHED",
            "TRUCK_OUTSIDE_WATCHED_PART",
            "TRUCK_BED_GUESSED",
            "TRUCK_BED_COVERS_WATCHED_PART",
            "WATCHED_PART_UNUSABLE",
            "SACKS_OUTSIDE_WATCHED_PART",
        }

        nowhere = _report(frames_with_region=0, bed_traced=False).note()
        partial = _report(frames_with_region=412).note()
        unwatched = _unwatched_bed().note()
        shut_out = _truck_shut_out().note()
        guessed = _guessed_bed().note()
        assert nowhere is not None and partial is not None
        assert unwatched is not None and shut_out is not None and guessed is not None
        assert nowhere["kind"] == "NO_TRUCK_BED"
        assert partial["kind"] == "TRUCK_SEEN_PART_OF_THE_TIME"
        assert unwatched["kind"] == "TRUCK_BED_NOT_WATCHED"
        assert shut_out["kind"] == "TRUCK_OUTSIDE_WATCHED_PART"
        assert guessed["kind"] == "TRUCK_BED_GUESSED"

    def test_the_load_page_renders_every_kind_this_module_writes(self) -> None:
        """A note kind nothing on screen matches is a note nobody sees.

        The load page filters `sessions.notes` by kind (`Caveats.tsx`, `COUNT_NOTE_KINDS`),
        so a kind added here and not added there is written to the record and rendered by
        nothing — which is the exact failure this whole change exists to end, reintroduced
        one layer further out. Read from the real file, in the manner of
        `test_palette_parity.py`: it is the weaker claim that the two DECLARATIONS agree,
        and it catches the realistic mistake, which is editing one of them.
        """
        source = (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Caveats.tsx"
        ).read_text(encoding="utf-8")
        declared = source.split("COUNT_NOTE_KINDS = [", 1)[1].split("]", 1)[0]
        rendered = {value.strip().strip("'\"") for value in declared.split(",") if value.strip()}
        assert rendered == set(COUNT_COVERAGE_KINDS), (
            f"the load page renders {sorted(rendered)} but this module writes "
            f"{sorted(COUNT_COVERAGE_KINDS)}"
        )

    def test_the_wording_carries_no_jargon(self) -> None:
        """The operator's word for it is the truck bed. Checked because every earlier
        attempt at this message reached for the words in the code."""
        banned = (
            "zone",
            "calibration",
            "FS-306",
            "FS-103",
            "region",
            "degenerate",
            "bbox",
            "strip",
            "band",
        )
        for report in (
            _report(frames_with_region=0, bed_traced=False),
            _report(frames_with_region=0, camera_named=False, bed_traced=False),
            _report(frames_with_region=0),
            _report(frames_with_region=412),
            # The fourth, and the hardest of the four to say without the code's words:
            # the thing it is about has no operator-facing name anywhere in the product.
            _unwatched_bed(),
            # The fifth, which names the same nameless shape and the truck it shut out.
            _truck_shut_out(),
            # Case 6, whose subject has no operator name either — it is not a shape anybody
            # drew — so "the whole picture" is doing the same job as case 4's "the part of
            # the picture this camera watches", and reaching for "the counting region" is
            # the same failure. "strip" and "band" are banned because the sentence used to
            # call this region "a wide strip of the picture" when `_derive_zones` returns
            # the whole frame (SAC-121): the code's names for a narrower shape it once had.
            _guessed_bed(),
            _guessed_bed(camera_named=False),
        ):
            message = report.message() or ""
            assert message
            for word in banned:
                assert word.lower() not in message.lower(), f"{word!r} in {message!r}"


class TestABedNothingWasWatchingOverIt:
    """SAC-76 · case 4: both shapes drawn, and they do not meet.

    The state that escaped the first three. Every test here is paired with one that must
    stay silent, and the pairs differ in the numbers rather than in the question asked —
    the fixture this project has most often got wrong is the one where the right answer
    and the wrong answer are the same value.
    """

    def test_a_bed_no_sack_could_reach_is_reported(self) -> None:
        """The zero the system used to agree with. Sacks in the picture, a bed on every
        frame, not one sack ever getting to it, and the reason said out loud."""
        note = _unwatched_bed().note()
        assert note is not None
        assert note["kind"] == NOTE_BED_NOT_WATCHED
        assert set(note) == {"kind", "message", "at"}
        datetime.fromisoformat(note["at"])
        message = note["message"]
        # What happened, and it names the part of the picture rather than the bed alone.
        assert "every sack seen was outside the part of the picture this camera watches" in message
        # The numbers, on the same denominator as every other sentence here.
        assert "1,770 of the 1,775 frames looked at" in message
        # The disagreement — the one thing none of the other three notes ever says.
        assert "the two shapes marked out on this camera" in message
        # And what to do about it.
        assert "takes in the whole truck bed" in message
        assert "put the file through again" in message

    def test_a_genuine_zero_over_a_bed_that_was_watched_stays_silent(self) -> None:
        """**The criterion this fix is most likely to break.**

        A bed drawn where the watched part does reach it, sacks tracked throughout, and
        nothing put on the bed: a real zero, a real answer, and case 2 must keep its
        silence. Differs from the test above in the two numbers that matter and in nothing
        else, so a fourth state that fired on any zero would fail here.
        """
        assert _report(frames_with_sacks=1770, frames_with_sacks_thrown_away=0).note() is None

    def test_a_sack_that_did_reach_the_bed_settles_it_however_much_was_discarded(self) -> None:
        """One sack surviving the filter proves the two shapes meet.

        Sacks thrown away on most of the run AND sacks tracked on some of it is a watched
        part that reaches the bed and a yard with sacks in the corners of it. Whatever
        else that load is, it is not two drawings that miss each other, and claiming so
        would send an operator to redraw a picture that is right.
        """
        assert _unwatched_bed(frames_with_sacks=1).note() is None

    def test_an_empty_yard_is_not_reported_as_a_badly_drawn_one(self) -> None:
        """Nothing seen, nothing thrown away, nothing to say.

        This is what stops the state firing on every fixed-bed camera watching an empty
        bay, and it is one of the assertions that fails if the share is mutated to zero:
        `0 >= 0` is true, and a run with no evidence in it would start accusing the
        operator's drawing of a fault nothing was observed to cause.
        """
        assert _report(frames_with_sacks=0, frames_with_sacks_thrown_away=0).note() is None

    def test_a_handful_thrown_away_is_yard_traffic_and_not_a_disagreement(self) -> None:
        """Below the share: a sack carried past the edge of the watched part on a few
        frames of a long run says nothing about where anybody drew the bed.

        A thousand frames and 199 of them, in LITERALS rather than derived from
        `DISCARDED_SHARE_THAT_MEANS_DISAGREEMENT`. A boundary computed from the constant
        moves when the constant moves and pins nothing — the same trap that let two note
        kinds be collapsed into one with the whole suite green. The share is a product
        decision about when to accuse an operator's drawing, so it is pinned as a number.
        """
        assert (
            _unwatched_bed(
                frames_analysed=1000, frames_with_region=1000, frames_with_sacks_thrown_away=199
            ).note()
            is None
        )

    def test_and_the_share_that_does_mean_it_fires(self) -> None:
        """The same boundary from the other side: one frame more and the note appears."""
        note = _unwatched_bed(
            frames_analysed=1000, frames_with_region=1000, frames_with_sacks_thrown_away=200
        ).note()
        assert note is not None
        assert note["kind"] == NOTE_BED_NOT_WATCHED

    def test_the_share_itself_is_a_fifth_of_the_run(self) -> None:
        """And the constant, as a literal, for the reason the kinds are literals.

        The pair of tests above would both pass at any threshold if they computed their
        fixtures from it. This is the assertion that fails when somebody widens the state
        to fire on any run at all (0.0) or narrows it to fire on none (1.1).
        """
        assert DISCARDED_SHARE_THAT_MEANS_DISAGREEMENT == 0.2

    def test_a_camera_with_no_bed_marked_out_is_not_told_its_bed_is_unwatched(self) -> None:
        """The sentence names a bed the operator drew, so the state needs one.

        A region on every frame without a traced bed is a truck the detector found on
        every frame, and telling that operator to check a bed they never marked out sends
        them looking for a drawing that does not exist. Silence is the honest answer here,
        and this is the assertion that fails if `bed_traced` is dropped from the state.
        """
        assert _unwatched_bed(bed_traced=False).note() is None

    def test_a_run_with_no_bed_at_all_still_reports_the_missing_bed(self) -> None:
        """Case 1 keeps its loads: a run with nowhere to count is diagnosed as such even
        when the watched part also threw sacks away, because "no bed" is a bigger fact
        about it than "the bed was missed".

        The second assertion is on the PREDICATE and not on the verdict, and it is the one
        that matters. Two guards protect case 1 here — the order the cases are tried, and
        this state requiring a region throughout — and either alone lets the whole suite
        pass, so neither is tested by the verdict. A bed that IS traced and still produced
        no region on any frame is case 1's third cause; it is not two shapes that miss.
        """
        note = _unwatched_bed(frames_with_region=0, bed_traced=False).note()
        assert note is not None
        assert note["kind"] == NOTE_NO_TRUCK_BED
        assert _unwatched_bed(frames_with_region=0).bed_was_never_watched is False

    def test_a_partial_run_still_reports_the_proportion(self) -> None:
        """And case 3 keeps its loads, predicate first for the same reason."""
        report = _unwatched_bed(frames_with_region=412)
        assert report.bed_was_never_watched is False
        note = report.note()
        assert note is not None
        assert note["kind"] == NOTE_PART_OF_THE_VIDEO

    def test_a_run_that_analysed_nothing_says_nothing(self) -> None:
        """A file that decoded no frames cannot have thrown anything away — but a
        proportion of zero frames is not a fact about anybody's drawing either."""
        empty = _unwatched_bed(
            frames_analysed=0, frames_with_region=0, frames_with_sacks_thrown_away=0
        )
        assert empty.note() is None
        assert empty.region_existed_throughout is False


class TestATruckTheWatchedPartShutOut:
    """SAC-78 · case 5: a truck was in shot, and the watched part threw it away.

    Case 1's sentence — "no whole truck was ever in shot for the system to work it out on
    its own" — was reachable on footage where one was. This class is about the run where
    that sentence is FALSE and the run where it is TRUE, and about the single number that
    separates them.

    Every fixture is paired with the neighbour that must keep case 1, and the pairs differ
    in that number rather than in the question asked. A pair with zeros on both sides would
    make right and wrong the same value, which is the fixture defect this project has
    shipped most often.
    """

    def test_a_truck_thrown_out_by_the_watched_part_is_reported(self) -> None:
        """The sentence that had to exist. Its own kind, and its own three parts."""
        note = _truck_shut_out().note()
        assert note is not None
        assert note["kind"] == NOTE_TRUCK_NOT_WATCHED
        assert set(note) == {"kind", "message", "at"}
        datetime.fromisoformat(note["at"])
        message = note["message"]
        # What happened, and it says the truck WAS there.
        assert "a truck was in shot but outside the part of the picture this camera" in message
        # The numbers, off the truck discard count and on the run's own denominator. 1,743
        # can only have come from `frames_with_truck_thrown_away`.
        assert "1,743 of the 1,775 frames looked at" in message
        # What this count of nothing is about — the shape, not the footage.
        assert "about the part of the picture this camera watches and not about" in message
        assert "not about the video" in message
        # And what to do: check the shape takes in the whole TRUCK, which is what tells this
        # fix from case 4's "takes in the whole truck bed".
        assert "takes in the whole truck, and put the file through again." in message

    def test_footage_with_no_truck_in_it_keeps_case_ones_wording(self) -> None:
        """**The criterion this fix is most likely to break**, and the run the product owner
        measured: a detector with no `vehicle` class at all, so nothing was discarded.

        Differs from the test above in one number and in nothing else. A fifth state that
        fired on any run with no region would satisfy that test and fail this one.
        """
        note = _no_truck_at_all().note()
        assert note is not None
        assert note["kind"] == NOTE_NO_TRUCK_BED
        message = note["message"]
        assert "the truck bed has not been marked out for this camera" in message
        assert "no whole truck was ever in shot for the system to work it out on its own" in message
        assert "put the file through again" in message

    def test_the_new_sentence_never_says_no_truck_was_in_shot(self) -> None:
        """The two sentences must contradict each other, because the runs do.

        Asserted from both sides on both messages: the claim SAC-78 is about is not that
        case 5 says something extra, it is that case 1's claim is false here and gone.
        """
        shut_out = _truck_shut_out().message() or ""
        no_truck = _no_truck_at_all().message() or ""

        assert "no whole truck was ever in shot" not in shut_out
        assert "has not been marked out for this camera" not in shut_out
        assert "no whole truck was ever in shot" in no_truck
        assert "a truck was in shot" not in no_truck
        # And they really are two different sentences about the same count of nothing.
        assert shut_out != no_truck

    def test_a_camera_with_a_traced_bed_is_not_told_its_truck_was_shut_out(self) -> None:
        """The sentence is about a region derived from a truck, so it needs there to be no
        bed. With a bed traced, `_derive_zones` returns it on every frame whatever the
        detector saw, so a discarded truck cost that run nothing — and a bed traced with no
        region on any frame is case 1's third cause, a bed covering no area.

        Predicate as well as verdict: case 1 is tried before this state, so dropping
        `not bed_traced` changes no note anybody reads and a suite that only asked for the
        note would not notice.
        """
        report = _truck_shut_out(bed_traced=True)
        assert report.truck_was_never_watched is False
        note = report.note()
        assert note is not None
        assert note["kind"] == NOTE_NO_TRUCK_BED
        assert "covers nothing on this video's picture" in note["message"]

    def test_a_region_on_any_frame_settles_it_however_many_trucks_were_discarded(self) -> None:
        """One truck surviving the filter proves the watched part is not shutting them out.

        A region for part of the run is case 3 — a truck in shot for part of it — and a
        yard where another truck was also parked outside the watched part does not change
        what that load's count covers. Predicate first, for the reason above.
        """
        report = _truck_shut_out(frames_with_region=412)
        assert report.truck_was_never_watched is False
        note = report.note()
        assert note is not None
        assert note["kind"] == NOTE_PART_OF_THE_VIDEO

    def test_a_truck_past_the_edge_on_a_few_frames_is_not_the_watched_part_shutting_it_out(
        self,
    ) -> None:
        """Below the share: a truck crossing the corner of the watched part on a handful of
        frames of a long run is a vehicle driving past, and the run still has no bed and no
        truck it could have derived a region from — so case 1, unchanged.

        A thousand frames and 199 of them, in LITERALS rather than derived from the
        constant. A boundary computed from the constant moves when the constant moves and
        pins nothing, which is the trap that let two note kinds be collapsed into one with
        the whole suite green.
        """
        note = _truck_shut_out(frames_analysed=1000, frames_with_truck_thrown_away=199).note()
        assert note is not None
        assert note["kind"] == NOTE_NO_TRUCK_BED

    def test_and_the_share_that_does_mean_it_fires(self) -> None:
        """The same boundary from the other side: one frame more and the sentence changes."""
        note = _truck_shut_out(frames_analysed=1000, frames_with_truck_thrown_away=200).note()
        assert note is not None
        assert note["kind"] == NOTE_TRUCK_NOT_WATCHED

    def test_the_share_is_a_fifth_of_the_run(self) -> None:
        """The constant as a literal, for the reason the kinds are literals: the pair of
        boundary tests above would both pass at any threshold if they computed their
        fixtures from it. This is the assertion that fails when somebody widens the state to
        fire on any run at all (0.0) or narrows it to fire on none (1.1).

        It is a SEPARATE constant from the sack share, and honestly: while the two hold the
        same value no test can tell which of them this state reads. What is pinned here is
        that a constant of this name exists and is 0.2, so retuning the sack share is an
        edit that has to be made to a differently named line. Which FIELD the state reads is
        pinned, and by the assertion below rather than by this one.
        """
        assert VEHICLE_SHARE_THAT_MEANS_THE_TRUCK_WAS_SHUT_OUT == 0.2
        assert DISCARDED_SHARE_THAT_MEANS_DISAGREEMENT == 0.2

    def test_it_is_the_truck_discards_that_decide_and_not_the_sack_discards(self) -> None:
        """The other measurement must not be able to fire this state.

        A whole run of sacks thrown away by the watched part with NO truck ever discarded is
        SAC-76's fault on a camera with no bed traced — and with no bed there is no
        "two shapes that do not meet" to report, so it is case 1. A state that read the sack
        counter would call it case 5 and tell the operator a truck was in shot.
        """
        note = _truck_shut_out(
            frames_with_truck_thrown_away=0, frames_with_sacks_thrown_away=1775
        ).note()
        assert note is not None
        assert note["kind"] == NOTE_NO_TRUCK_BED

    def test_case_ones_own_condition_is_what_yields_the_run(self) -> None:
        """The lock, asserted where it lives.

        Case 1 and case 5 share `region_never_existed`, and case 1 is tested first — so
        `not truck_was_never_watched` in case 1's branch is the single edit that decides
        between the two. This asserts both predicates hold at once and that the verdict is
        still case 5, which is what fails the moment that clause is dropped.
        """
        report = _truck_shut_out()
        assert report.region_never_existed is True
        assert report.truck_was_never_watched is True
        note = report.note()
        assert note is not None
        assert note["kind"] == NOTE_TRUCK_NOT_WATCHED

    def test_a_run_that_analysed_nothing_says_nothing(self) -> None:
        """A file that decoded no frames cannot have thrown a truck away either, and a
        proportion of zero frames is not a fact about anybody's drawing."""
        empty = _truck_shut_out(
            frames_analysed=0, frames_with_sacks=0, frames_with_truck_thrown_away=0
        )
        assert empty.truck_was_never_watched is False
        assert empty.note() is None


def _covers_first(report: RegionReport) -> str | None:
    """The kind this report would get if case 7 were tried FIRST, instead of last.

    A subclass rather than an edit to the chain, so the real order stays under test while the
    counterfactual is measured. Used by the two tests below to state exactly which of the six
    earlier states are unreachable from case 7 and which one is separated only by the order.
    """
    from app.services.counting_region import NOTE_BED_COVERS_WATCHED as _COVERS
    from app.services.counting_region import RegionReport as _Report

    class CoversFirst(_Report):
        def _verdict(self) -> tuple[str, str] | None:
            if self.the_bed_covers_the_watched_part:
                return (_COVERS, "reordered")
            return super()._verdict()

    note = CoversFirst(
        **{field: getattr(report, field) for field in report.__dataclass_fields__}
    ).note()
    return None if note is None else note["kind"]


def _unusable_first(report: RegionReport) -> str | None:
    """The kind this report would get if case 8 were tried FIRST, instead of last.

    The counterfactual case 8's docstring promises, written the same way as `_covers_first`
    and for a sharper reason: case 8's first draft claimed `bed_traced` alone kept it away
    from cases 1, 5 and 6, and that was false of case 1 — whose third `_cause()` branch is a
    bed that covers nothing, which a run with an unmeasurable watched part can satisfy at the
    same time. Order is what separates them, and an order-only separation has to be measured
    rather than asserted.
    """
    from app.services.counting_region import NOTE_WATCHED_UNUSABLE as _UNUSABLE
    from app.services.counting_region import RegionReport as _Report

    class UnusableFirst(_Report):
        def _verdict(self) -> tuple[str, str] | None:
            if self.the_watched_part_cannot_be_measured:
                return (_UNUSABLE, "reordered")
            return super()._verdict()

    note = UnusableFirst(
        **{field: getattr(report, field) for field in report.__dataclass_fields__}
    ).note()
    return None if note is None else note["kind"]


class TestAWatchedPartThatCannotBeMeasured:
    """SAC-80 case 8 — the seventh state's own fix leaving the same silence one shape over.

    Case 7 is measured by `bed_covers_the_watched_area`, which answers None when the WATCHED
    part is not a usable shape. Round 4 found that refusing to measure a self-meeting BED left
    a load with no note; round 5 narrowed the refusal to the watched part, which is correct
    arithmetic and left the identical silence behind it. This class is the state that closes.
    """

    def test_a_drawn_watched_part_that_cannot_be_measured_gets_the_note(self) -> None:
        assert (_report(bed_covers_watched=None).note() or {}).get("kind") == NOTE_WATCHED_UNUSABLE

    def test_a_camera_with_no_watched_part_drawn_stays_silent(self) -> None:
        """The benign fourth cause of None, and the whole reason `watched_traced` exists.

        A camera with nothing drawn watches the entire frame on purpose. A note here would be
        about a shape nobody drew — which is this project's own defect, aimed the other way.
        """
        assert _report(bed_covers_watched=None, watched_traced=False).note() is None

    def test_a_camera_with_no_bed_is_not_told_about_its_watched_part(self) -> None:
        """The predicate's `bed_traced` lock, exercised. Such a run is case 1 or case 6."""
        assert (
            _report(bed_covers_watched=None, bed_traced=False, frames_with_region=0).note() or {}
        ).get("kind") == NOTE_NO_TRUCK_BED

    def test_only_case_four_overlaps_it_over_the_whole_field_space(self) -> None:
        """Which earlier states can co-hold with case 8 — searched, not argued.

        The answer is ONE, case 4, and it is the same overlap case 7 has for the same reason.
        Every other state is ruled out by the predicate itself.

        **The predicate needed a third clause to make this true, and the search is what found
        it.** The first draft claimed `bed_traced` alone kept case 8 away from cases 1, 5 and
        6 — false for case 1, whose third `_cause()` branch is a bed that covers nothing. The
        second draft added a hand-listed five and immediately failed on case 3. Only then did
        it become clear that case 8 wants `region_existed_throughout` for exactly the reason
        case 7 does, and with that clause every overlap closes at once.

        So this enumerates the field space instead of naming states: 432 combinations of the
        seven fields this test varies, filtered to those case 8's predicate holds for,
        and each must ALSO come out of the real chain as case 8. A hand-written list of "the
        ones that cannot reach it" is exactly what was wrong twice.
        """
        analysed = 48
        seen = 0
        overlapping = 0
        for region in (0, 20, analysed):
            for sacks in (0, analysed):
                for thrown in (0, 2, 40):
                    for trucks in (0, 2, 40):
                        for bed in (True, False):
                            for provisional in (True, False):
                                for watched in (True, False):
                                    report = _report(
                                        # BOTH, and that is not tidiness: `_report`'s default
                                        # `frames_analysed` is 1775, so a search that sets only
                                        # `frames_with_region` never satisfies
                                        # `region_existed_throughout` and finds nothing at all.
                                        # The first draft did exactly that and reported
                                        # "disjoint" over an empty set, which is why the floor
                                        # below is asserted rather than assumed.
                                        frames_analysed=analysed,
                                        frames_with_region=region,
                                        frames_with_sacks=sacks,
                                        frames_with_sacks_thrown_away=thrown,
                                        frames_with_truck_thrown_away=trucks,
                                        bed_traced=bed,
                                        region_provisional=provisional,
                                        watched_traced=watched,
                                        bed_covers_watched=None,
                                    )
                                    if not report.the_watched_part_cannot_be_measured:
                                        continue
                                    seen += 1
                                    kind = (report.note() or {}).get("kind")
                                    if kind == NOTE_BED_NOT_WATCHED:
                                        # The ONE overlap, and it is case 7's overlap exactly:
                                        # a watched part that shuts every sack out is still a
                                        # watched part, and it can be an unmeasurable one.
                                        # Case 4 keeps the run by the order of the chain, for
                                        # the reason `the_bed_covers_the_watched_part` gives —
                                        # an operator who widens the watched part on case 4's
                                        # advice is told about this one on the next load,
                                        # whereas the reverse order strands them.
                                        overlapping += 1
                                        assert report.bed_was_never_watched, kind
                                        continue
                                    assert kind == NOTE_WATCHED_UNUSABLE, (
                                        f"{kind} claims a run case 8's predicate holds for: "
                                        f"region={region} sacks={sacks} thrown={thrown} "
                                        f"trucks={trucks} bed={bed} provisional={provisional}"
                                    )
        assert seen >= 12, f"only {seen} combinations reached the predicate — check the search"
        assert overlapping > 0, "the case-4 overlap vanished — this test no longer measures it"

    def test_and_the_order_is_the_second_lock_rather_than_the_only_one(self) -> None:
        """Disjointness stated the other way round: moving the branch to the FRONT changes
        nothing. That is what makes "tested last" a convention here, and it is what would fail
        first if a later edit weakened the predicate back to its first or second draft."""
        for name, report in (
            ("no bed", _report(frames_with_region=0, bed_traced=False, bed_covers_watched=None)),
            ("part of the video", _report(frames_with_region=20, bed_covers_watched=None)),
            (
                "a bed covering nothing, no region",
                _report(frames_with_region=0, bed_covers_watched=None),
            ),
            (
                "bed not watched",
                _report(
                    frames_with_sacks=0,
                    frames_with_sacks_thrown_away=40,
                    bed_covers_watched=None,
                ),
            ),
            (
                "bed guessed",
                _report(region_provisional=True, bed_traced=False, bed_covers_watched=None),
            ),
        ):
            first = report.note()
            assert first is not None, name
            assert _unusable_first(report) == first["kind"], (
                f"case 8 tried first changes {name}'s note from {first['kind']} — it is not "
                "disjoint from that state after all"
            )


class TestABedTracedOverTheWholeWatchedPart:
    """SAC-80, case 7. The state the other six could not reach, and the reason for that.

    The pilot camera holds `fixed_bed_zone` byte-identical to its `loading_zone` — the whole
    picture, stored to get past a form that had no screen behind it. Before this case, every
    single check was individually satisfied on that camera and the load was therefore
    reported with **no note at all**: `NO_TRUCK_BED` cannot fire because a bed IS traced,
    `TRUCK_BED_NOT_WATCHED` cannot fire because two shapes that are one shape cannot
    disagree, `TRUCK_SEEN_PART_OF_THE_TIME` cannot fire because a traced bed is the region on
    every frame, and `TRUCK_BED_GUESSED` is about having no bed. Silence is case 2's answer,
    and case 2's answer means "a real zero, measured" — which about this camera is false.

    So this class is about a note that has to appear, and about five notes that must not
    change. The second half is the larger risk: a seventh state that took a load from one of
    the six would replace a true sentence with a different true-sounding one, which is this
    project's signature defect.
    """

    def test_a_bed_over_the_whole_watched_part_is_reported(self) -> None:
        note = _report(bed_covers_watched=1.0).note()
        assert note is not None, "the state the whole ticket is about must not be silent"
        assert note["kind"] == NOTE_BED_COVERS_WATCHED
        assert "100% of the part of the picture this camera watches" in note["message"]
        # And it names the BOX, because the box is what counting happens inside — a bed that
        # is not a rectangle has a bigger box than outline, and the figure is about the box.
        assert "The box the counting happens inside" in note["message"]

    def test_it_says_the_diagnosis_itself_is_gone_and_not_only_that_shapes_match(self) -> None:
        """The half an operator cannot work out for themselves.

        "The two shapes are the same" invites a retrace and nothing else. What it costs is
        that a count of nothing on this camera has had no explanation — and every explanation
        this product has compares the bed against the watched part. Without that sentence an
        operator retraces and never learns what the silence they were living with was.
        """
        message = _report(bed_covers_watched=1.0).message() or ""
        assert "every check that would explain one compares the bed" in message
        assert "next to nothing between them" in message
        # And it must not claim the count was nought. This state says nothing about the
        # total — it says the total is not about the truck bed.
        assert "No sacks were counted" not in message
        # Nor may it make the absolute claim it made first. The note fires from 95%, where a
        # twentieth of the watched part IS outside the bed, so "a sack anywhere in the watched
        # part is inside it" and "they are the same shape" are false at the boundary the
        # sentence is newest at. Asserted at 95% as well as at 100%, because a wording checked
        # only at the extreme is a wording checked where it happens to be true.
        for covers in (0.95, 1.0):
            said = _report(bed_covers_watched=covers).message() or ""
            assert "barely narrows anything down" in said
            assert "A sack seen almost anywhere" in said
            assert "the same shape" not in said
            assert "A sack anywhere in the watched part is inside it" not in said

    def test_the_percentage_is_printed_rather_than_rounded_to_a_claim(self) -> None:
        """A sentence saying "the whole watched part" about a bed measuring 96% would be the
        nearly-true label this module exists to stop shipping. It is also what an operator
        checks a retrace against."""
        assert "96% of the part of the picture" in (
            _report(bed_covers_watched=0.9612).message() or ""
        )
        assert "100% of the part of the picture" in (
            _report(bed_covers_watched=1.0).message() or ""
        )

    def test_a_generously_traced_bed_is_left_alone(self) -> None:
        """The runbook tells operators to trace GENEROUSLY, and its own worked example
        measures 0.876. A guard that fired on the shapes the documentation hands out would be
        the SAC-118 mistake repeated: a threshold set against one hand-picked example."""
        assert _report(bed_covers_watched=0.876).note() is None
        assert _report(bed_covers_watched=0.94).note() is None

    def test_the_threshold_is_the_one_the_endpoint_refuses_a_write_on(self) -> None:
        """One rule, two readers. A camera refused a shape by the API on Tuesday and told
        nothing about the identical STORED shape on Wednesday would be the same defect from
        the other end — and the two numbers living in two files is how that happens."""
        from app.vision.calibration_store import BED_COVERS_WATCHED_AREA_RATIO

        assert BED_COVERS_WATCHED_AREA_RATIO == 0.95
        assert _report(bed_covers_watched=BED_COVERS_WATCHED_AREA_RATIO).note() is not None
        assert _report(bed_covers_watched=BED_COVERS_WATCHED_AREA_RATIO - 0.001).note() is None

    def test_an_unanswerable_measurement_is_not_read_as_a_number(self) -> None:
        """None is never this note. A helper that read it as 0.0 would be harmless here; one
        that read it as 1.0 would put this note on every uncalibrated camera in the mill.

        It is no longer SILENCE either — that was true for one round and was the same hole
        this fix opened one shape over. With a watched part drawn, an unanswerable measurement
        is case 8; with none drawn, it stays silence. Both are asserted here so the two cannot
        be collapsed back into one.
        """
        from app.services.counting_region import NOTE_WATCHED_UNUSABLE

        assert (_report(bed_covers_watched=None).note() or {}).get("kind") == NOTE_WATCHED_UNUSABLE
        assert _report(bed_covers_watched=None, watched_traced=False).note() is None

    def test_a_camera_with_no_bed_is_not_told_its_bed_covers_everything(self) -> None:
        """The second lock in the predicate, exercised. A run with no traced bed is case 1 or
        case 6, whose sentences are about a bed nobody drew."""
        assert (
            _report(bed_covers_watched=1.0, bed_traced=False, frames_with_region=0).note() or {}
        ).get("kind") == NOTE_NO_TRUCK_BED

    def test_it_takes_no_load_from_any_of_the_six_states_before_it(self) -> None:
        """The claim in the predicate's docstring, enforced rather than asserted.

        Each of the six is set up in its own state AND handed a placeholder bed measurement,
        and each must keep its own note. This is what makes "tested last" a convention rather
        than the only thing holding the six in place: if the branch were reachable from any of
        these, the sentence an operator reads about their run would change.
        """
        placeholder = {"bed_covers_watched": 1.0}
        assert (_report(frames_with_region=0, bed_traced=False, **placeholder).note() or {})[
            "kind"
        ] == NOTE_NO_TRUCK_BED
        assert (_report(frames_with_region=412, **placeholder).note() or {})[
            "kind"
        ] == NOTE_PART_OF_THE_VIDEO
        assert (_unwatched_bed(**placeholder).note() or {})["kind"] == NOTE_BED_NOT_WATCHED
        assert (_truck_shut_out(**placeholder).note() or {})["kind"] == NOTE_TRUCK_NOT_WATCHED
        assert (_guessed_bed(**placeholder).note() or {})["kind"] == NOTE_BED_GUESSED
        # And case 2 — the genuine zero — is the one it IS allowed to take, because case 2's
        # answer is "measured, and real", which about this camera is the false claim.
        assert (_report(**placeholder).note() or {})["kind"] == NOTE_BED_COVERS_WATCHED

    def test_four_of_the_six_stay_unreachable_with_the_branch_moved_to_the_front(self) -> None:
        """ "Disjoint by predicate" as a fact rather than a comment.

        Cases 1, 3, 5 and 6 are re-verified against a subclass whose verdict tries case 7
        FIRST. If any of them could also satisfy case 7, this reordering would silently change
        the note on a real load — the thing the "test it last" convention protects against and
        the thing a comment claiming disjointness cannot catch.

        Case 4 is deliberately not in this list. See the test below it: case 4 CAN hold at the
        same time as case 7, and it keeps its run by the order of the chain.
        """
        placeholder = {"bed_covers_watched": 1.0}
        for report in (
            _report(frames_with_region=0, bed_traced=False, **placeholder),
            _report(frames_with_region=412, **placeholder),
            _truck_shut_out(**placeholder),
            _guessed_bed(**placeholder),
        ):
            first = report.note()
            assert first is not None
            assert _covers_first(report) == first["kind"], (
                f"case 7 tried first changes this run's note from {first['kind']} — it is "
                "not disjoint from that state after all"
            )

    def test_a_narrow_watched_part_traced_over_by_its_own_bed_stays_case_four(self) -> None:
        """The one overlap, and the one place the ORDER of the chain decides an answer.

        Reachable on a real camera, not just on a hand-built dataclass: a narrow watched part
        with the bed traced identically over it, and the sacks somewhere else in the picture.
        Then the bed covers 100% of the watched part AND every sack was thrown away before it
        could reach the bed — both measurements are true at once.

        Case 4 keeps it, and the reason is what an operator should do first. Case 7's fix is
        "mark the bed out around the truck bed itself", and on this camera that is the wrong
        first move: the watched part is what is in the wrong place, and retracing the bed
        inside it leaves every sack outside both shapes. Case 4's sentence is incomplete here
        rather than false — widen the watched part on its advice and the next load is told
        about the bed by case 7.

        Asserted in BOTH directions, because "case 4 wins" is only meaningful beside the fact
        that case 7 would otherwise have taken it. Without the second half this test would
        still pass if the case-7 predicate were deleted entirely.
        """
        both = _unwatched_bed(bed_covers_watched=1.0)
        assert (both.note() or {})["kind"] == NOTE_BED_NOT_WATCHED
        assert both.the_bed_covers_the_watched_part is True
        assert _covers_first(both) == NOTE_BED_COVERS_WATCHED


class TestTheThreeStatesALineCameraKeeps:
    """SAC-157 round 6. The three states this change deliberately did NOT decline.

    Cases 1, 3, 5 and 6 are declined on a line camera because their sentences are false
    there — FOUR states through THREE predicates, because `region_never_existed` serves
    case 1 and case 5 both. Counting the predicates and calling it three states is the
    conflation four rounds of prose kept making.

    Cases 4, 7 and 8 are kept, and each of their docstrings calls that "a decision
    rather than an omission" — case 4's adds that "a note declined here would be silence
    on a live misconfiguration, which is the fault this module exists to end".

    **Round 5's review found that decision defended by nothing.** It added the withheld
    clause — `if self.counts_on_a_line: return False` — to all three predicates and the
    full suite stayed byte-identically green — same pass count, same skip count, before and
    after. (The count itself is not quoted here: it changes on any commit that adds a test
    and no gate asserts it, which is how version after version of the release note shipped
    a wrong one. The load-bearing fact is that the two runs were identical.)
    The root cause was a gap in the fixtures rather than in the states: no test in the
    suite built a camera with a traced bed AND a counting line, so `counts_on_a_line` was
    False in every report that could reach cases 4, 7 or 8, and a clause reading it could
    not change an answer.

    That is round 3's B1 seen in the mirror. There, a clause that was present had no test
    that could fail; here, a clause that is absent has none either. Both leave the next
    round free to make the edit, and this class is the four assertions that stop it — one
    per state, plus the contrast that makes them mean something: the same flag on the same
    fixture DOES silence the three states that are gated. Without that last one the class
    would pass on a `counts_on_a_line` nobody reads at all.

    **Why these build the report directly instead of going through
    `UploadRunner._region_note`.** That is the trap `test_pipeline.py`'s `_note` names —
    identical by transcription, not by invocation — and the reviewer of round 5 asked the
    question here. The answer is that the two tests answer two different questions and this
    class is only the second one. Whether production *makes* the call is pinned by probes A
    and B and by the live pair, which go through `UploadRunner._region_note` and
    `LoadCoverage` respectively, and by `CONTENT_CITATIONS` in
    `test_line_placement_wiring.py`. What was undefended is the PREDICATE: whether the three
    kept states still answer True when the flag is set. That lives in `RegionReport`, so a
    direct construction is where a mutation of it dies — and the mutation was run to prove
    it, all three gates applied at once, failing each of these three tests. **No total**: two
    tests added in the same round as this sentence's previous version also fire on that
    mutation, which made "exactly three and nothing else" false in the commit that wrote it.

    ## The mutation matrix for the whole feature, measured, with its harness

    Moved here from `docs/release-notes.md` in SAC-157 round 9, on a reviewer's
    recommendation. A table in a release note has no defined scope: it was re-read round
    after round, and nobody noticed that rows under-reported, because
    `test_and_the_same_flag_on_the_same_fixture_does_silence_the_gated_three` fires on every
    gate-deletion row and was listed in none of them. Beside the tests it names, a reader can
    run it.

    **Harness** — from `backend/`, reverting between rows::

        python -m pytest tests/test_unexplained_zero.py tests/test_pipeline.py \
            tests/test_live_zero_note.py tests/test_line_placement_wiring.py \
            tests/test_line_placement_live.py -q -p no:randomly

    **A whole-suite run of any row also fails the packaging clearance gate**, because that
    gate measures the tree and every row below edits a tracked file. Expected, not a
    regression. Re-run `tools/measure-packaging.py` first if you want it green.

    Each row is a mutation. **No list of which tests fail**, and that is deliberate.

    Round 8 shipped such a list and it under-reported. Round 9 measured every row and
    shipped a correct one. Round 10 then added the sweep pair below, which fires on every
    gate-deletion row and on the ADD row, and made the list stale again in the commit that
    added it. A hand-maintained list of failures is a rotting figure by this
    project's own rule, and no gate can assert it: run the harness and read the failures,
    which is the same work and cannot go out of date.

    What each mutation must do is FAIL SOMETHING, and the rows exist so a reader knows which
    edits are covered:

    * delete `uploads.py`'s wiring
    * delete `camera_worker.py`'s wiring
    * delete case 1's gate
    * delete case 3's gate
    * delete case 6's gate
    * re-apply round 2's change to `uses_provisional_region`
    * delete the live pair's `fsm=` argument
    * **ADD** the gate to cases 4, 7 and 8

    Every one of them has been run at every round since round 4 and every one fails at least
    one test. Nothing in this list is a count, so nothing in it can rot.

    """

    def test_a_camera_can_hold_both_a_bed_and_a_line_and_the_api_is_how(self) -> None:
        """Reachability first, because a state nothing can reach needs no test at all.

        Case 4's docstring says the overlap "needs a bed AND a line on one camera, which
        only `PUT /api/cameras/{id}/calibration` can produce, because `BedTracer` always
        posts `bed: []`". That is an argument, and arguments are what this project keeps
        getting wrong. This constructs the object the way that endpoint does — one
        `Calibration.from_normalised` call carrying both `fixed_bed_zone` and
        `counting_line`, as the router's own single call site passes them — and reads the
        two properties back.

        Both come out True, so the camera the three states below describe exists.
        """
        from app.vision.pipeline import Calibration

        calibration = Calibration.from_normalised(
            [(0.05, 0.05), (0.95, 0.05), (0.95, 0.95), (0.05, 0.95)],
            (0.30, 0.70),
            width=FRAME_W,
            height=FRAME_H,
            fixed_bed_zone=[(0.10, 0.35), (0.60, 0.35), (0.60, 0.80), (0.10, 0.80)],
            counting_line={"a": [0.20, 0.10], "b": [0.80, 0.90], "inside": [0.10, 0.90]},
        )
        assert calibration.counts_on_a_line is True
        assert calibration.uses_fixed_bed is True

    def test_case_four_still_speaks_on_a_line_camera(self) -> None:
        """Two shapes that miss each other still cost every sack, whichever engine runs.

        `contains()` throws a detection outside the watched part away in `_process` before
        the engine is stepped, so the sacks are gone before the line could test them. The
        count really is nothing and widening the watched part really is the fix. Only the
        WORDING drifts, and that is SAC-158.
        """
        note = _unwatched_bed(counts_on_a_line=True).note()
        assert note is not None, "declining this note is silence on a live misconfiguration"
        assert note["kind"] == NOTE_BED_NOT_WATCHED

    def test_case_seven_still_speaks_on_a_line_camera(self) -> None:
        """A bed over the whole watched part still means no zero here can be explained.

        Every check this product has compares the bed against the watched part, and on this
        camera there is next to nothing between them — which is true on a line as on a bed.
        The fix is curative either way: saving the line clears the bed, and the bed is this
        state's precondition.
        """
        note = _report(bed_covers_watched=1.0, counts_on_a_line=True).note()
        assert note is not None, "the diagnosis this state reports gone is gone on a line too"
        assert note["kind"] == NOTE_BED_COVERS_WATCHED

    def test_case_eight_still_speaks_on_a_line_camera(self) -> None:
        """A watched part enclosing no area holds nothing, so the zero is as certain.

        And the remedy is the same on both: `BedTracer` sends `WHOLE_FRAME` as the watched
        part on every save from that screen, and the Save button's own guard reads the
        shape being sent rather than the stored one, so an unusable stored watched part
        cannot block the save that replaces it.
        """
        note = _report(bed_covers_watched=None, counts_on_a_line=True).note()
        assert note is not None, "a shape enclosing no area holds nothing on a line either"
        assert note["kind"] == NOTE_WATCHED_UNUSABLE

    def test_and_the_same_flag_on_the_same_fixture_does_silence_the_gated_three(self) -> None:
        """The contrast, without which the four assertions above prove nothing.

        A `counts_on_a_line` that no predicate read would satisfy every test in this class.
        These three are the states whose sentences ARE false on a line camera, asserted on
        the same fixtures the rest of the file uses, so the flag is shown to be selective
        rather than inert.
        """
        # Case 1: no bed traced, no truck ever tracked — "trace the bed" is not the fix
        # for a camera that counts on a line.
        assert _no_truck_at_all(counts_on_a_line=True).note() is None
        # Case 3: a region on part of the run is a fact about a region a line camera's
        # count does not come from.
        assert _report(frames_with_region=412, counts_on_a_line=True).note() is None
        # Case 6: the count was not taken against a guessed bed — it was taken on the line.
        assert _guessed_bed(counts_on_a_line=True).note() is None


class TestStateNineSpeaksWhereTheLossWasMeasured:
    """SAC-160. The half of the silence state 9 closes, driven through `note()` itself.

    Every case below is a real `RegionReport` through the real predicate chain. The point
    of the set is not that state 9 fires — one assertion would show that — but that it
    fires **only** where a sack loss was measured, and that it takes no load away from the
    eight states that already spoke.
    """

    LINE = {"counts_on_a_line": True, "bed_traced": False, "frames_with_region": 0}

    def _kind(self, **overrides: Any) -> str | None:
        note = _report(**overrides).note()
        return None if note is None else note["kind"]

    def test_a_line_camera_whose_watched_part_discarded_the_sacks_now_says_so(self) -> None:
        """The load SAC-160 was filed for: no bed, counting on a line, sacks thrown away.

        Before state 9 this was silence — case 4 and case 8 both require a traced bed, and
        a camera calibrated through the dashboard has none, because saving a counting line
        writes `fixed_bed_zone: null`.
        """
        assert (
            self._kind(**self.LINE, frames_with_sacks=1770, frames_with_sacks_thrown_away=1500)
            == NOTE_SACKS_SHUT_OUT
        )

    def test_and_its_sentence_names_no_bed_and_claims_no_zero(self) -> None:
        """Both halves of SAC-160's wording requirement, read off the sentence itself.

        A bed is the wrong yardstick here by construction — none is traced — and the state
        fires at a fifth of the frames, so most of the run may hold sacks that crossed the
        line. A sentence opening "No sacks were counted" would be false on a load that
        counted some.
        """
        note = _report(
            **self.LINE, frames_with_sacks=1770, frames_with_sacks_thrown_away=1500
        ).note()
        assert note is not None
        sentence = note["message"]
        assert "bed" not in sentence.lower(), f"state 9 names a bed: {sentence!r}"
        assert "No sacks were counted" not in sentence, (
            f"state 9 asserts a total it cannot measure: {sentence!r}"
        )

    def test_it_stays_silent_just_below_the_share_that_means_anything(self) -> None:
        """A sack outside the watched part on a handful of frames is ordinary yard traffic.

        Deliberately one frame under the boundary rather than a token 3, so a predicate
        using `>` where it should use `>=` — or the wrong denominator — is caught.
        """
        analysed = 1775
        boundary = int(analysed * 0.2)
        assert (
            self._kind(
                **self.LINE,
                frames_analysed=analysed,
                frames_with_sacks=1770,
                frames_with_sacks_thrown_away=boundary - 1,
            )
            is None
        )
        assert (
            self._kind(
                **self.LINE,
                frames_analysed=analysed,
                frames_with_sacks=1770,
                frames_with_sacks_thrown_away=boundary,
            )
            == NOTE_SACKS_SHUT_OUT
        )

    def test_a_run_that_analysed_nothing_is_not_told_its_sacks_were_discarded(self) -> None:
        """The vacuous threshold, which `0 >= 0 * 0.2` would have made true.

        A file that decoded no frames measured no loss. Deleting the floor clause in
        `counting_region.py` makes this fail, which is what makes the clause load-bearing
        rather than decorative.
        """
        assert (
            self._kind(
                **self.LINE,
                frames_analysed=0,
                frames_with_sacks=0,
                frames_with_sacks_thrown_away=0,
            )
            is None
        )

    def test_it_takes_no_load_from_a_state_that_already_spoke(self) -> None:
        """A bed camera with the same discarded-sack count still gets its own note.

        **This does NOT pin the ORDER, and an earlier version of this docstring said it
        did** — "reordering state 9 above the others in `_verdict` makes this fail". Review
        moved state 9 above case 4 and the whole suite stayed green. It cannot fail on a
        reorder: the fixture sets `counts_on_a_line=False`, so state 9's first clause is
        False wherever it sits in the chain, and a test that cannot fail for the reason it
        names is worth less than no test.

        What it does pin is real and worth keeping: a camera with a traced bed and
        discarded sacks gets the BED state's note, not state 9's.

        The order is not the safety argument and `counting_region.py` says so at the field —
        the states are DISJOINT, which the field-space sweep asserts, and being tested last
        is a convention on top of that. `TestStateNineDoesNotReachPastItsOwnBoundary` is
        where the exclusion that makes them disjoint is pinned.
        """
        assert (
            self._kind(
                counts_on_a_line=False,
                bed_traced=True,
                frames_with_region=0,
                frames_with_sacks=1770,
                frames_with_sacks_thrown_away=1500,
            )
            != NOTE_SACKS_SHUT_OUT
        )

    def test_the_new_kind_is_on_the_load_pages_filter(self) -> None:
        """Otherwise the note is written to `sessions.notes` and rendered by nothing.

        `Caveats.tsx` filters against an explicit allow-list and that file's own comment
        records this happening once already, to SAC-130. It happened again here: the patch
        that added the kind did not add it to either list, and this assertion is why that
        was found before it shipped rather than after.
        """
        assert NOTE_SACKS_SHUT_OUT in COUNT_COVERAGE_KINDS
        caveats = Path(__file__).resolve().parents[2] / "frontend/src/components/Caveats.tsx"
        assert NOTE_SACKS_SHUT_OUT in caveats.read_text(encoding="utf-8"), (
            "the load page's allow-list does not carry the kind, so the note would be "
            "stored on every load that earns it and shown on none."
        )


class TestSacOneFiveEightSentencesNameTheShapeTheCameraActuallyUses:
    """SAC-158, read off the SENTENCE rather than off the predicate.

    The ticket asks for exactly this — "pinned by a test that reads the sentence, not the
    predicate" — and mutation testing showed why the wording alone is not enough. Making
    both helpers return the bed phrase unconditionally left the whole suite green, because
    case 4's sentence mentions a counting line elsewhere too: a substring check for
    "counting line" passes whichever branch ran. What is asserted here is the helper's
    EXACT phrase, in both directions, so a helper that stops forking fails.

    Case 4 is the probe because it uses both helpers in one sentence and keeps every load
    on a line camera, so the same fixture differs in one field.
    """

    #: Case 4: a bed and a watched part that do not meet, and not one sack reached inside.
    CASE_4 = {
        "frames_with_region": 1775,
        "frames_with_sacks": 0,
        "frames_with_sacks_thrown_away": 1500,
        "bed_traced": True,
        "bed_covers_watched": 0.5,
    }

    def _message(self, *, on_a_line: bool) -> str:
        note = _report(**self.CASE_4, counts_on_a_line=on_a_line).note()
        assert note is not None, "case 4 must speak on both engines; the fixture is wrong"
        assert note["kind"] == NOTE_BED_NOT_WATCHED, note["kind"]
        return note["message"]

    def test_a_line_camera_is_told_about_its_counting_line(self) -> None:
        """Both helpers, both directions, on the engine that counts crossings."""
        message = self._message(on_a_line=True)
        assert "the counting line drawn for this camera" in message, message
        assert "the whole counting line" in message, message
        assert "the truck bed marked out for this camera" not in message, message
        assert "the whole truck bed" not in message, message

    def test_and_a_bed_camera_is_still_told_about_its_bed(self) -> None:
        """The negative control. Without it, a helper hard-coded to the LINE phrase passes.

        One field differs from the test above. Everything a reader might suspect of
        carrying the difference — the discarded share, the bed, the frame counts — is held
        identical, so the engine is the only thing that can explain the two sentences.
        """
        message = self._message(on_a_line=False)
        assert "the truck bed marked out for this camera" in message, message
        assert "the whole truck bed" in message, message
        assert "the counting line drawn for this camera" not in message, message

    def test_the_two_sentences_differ_only_in_the_shape_they_name(self) -> None:
        """Neither engine gets a different FAULT or a different REMEDY, only a different
        shape. SAC-158's whole claim is that the fault and the fix were already right.
        """
        on_line = self._message(on_a_line=True)
        on_bed = self._message(on_a_line=False)
        assert on_line != on_bed
        normalised = on_line.replace(
            "the counting line drawn for this camera", "the truck bed marked out for this camera"
        ).replace("the whole counting line", "the whole truck bed")
        assert normalised == on_bed, (
            "the two sentences differ by more than the shape they name:\n"
            f"  line: {normalised!r}\n  bed:  {on_bed!r}"
        )


class TestStateNineDoesNotReachPastItsOwnBoundary:
    """SAC-160's `not bed_traced` clause, which nothing defended until mutation said so.

    Deleting that clause left the whole suite green. The reason is that state 9 is tested
    LAST, so wherever an earlier state speaks it changes nothing — and the fixtures all
    had an earlier state speaking. The configuration where it DOES change an answer is
    narrow and had no test: a bed IS traced, a region existed throughout, some sacks got
    through and a fifth of the frames had one thrown away. Case 4 does not fire there
    because it requires that NO sack reached inside, and nothing else fires either.

    Today that load is silent, and the silence is the deliberate boundary: with a bed
    drawn, `_derive_zones` returns it on every frame whatever the detector saw, so the
    discarded sacks are case 4's subject and not this state's. Pinning it records the
    decision — which is the same rule the three kept states were pinned under.
    """

    def test_a_bed_camera_on_a_line_is_not_given_the_no_bed_states_note(self) -> None:
        """Delete `not self.bed_traced` from state 9 and this fails."""
        note = _report(
            frames_with_region=1775,
            frames_with_sacks=1770,
            frames_with_sacks_thrown_away=1500,
            bed_traced=True,
            bed_covers_watched=0.5,
            counts_on_a_line=True,
        ).note()
        assert note is None, (
            "state 9 claimed a load with a traced bed. Its sentence is about a watched "
            f"part on a camera with no bed, and case 4 owns the bed case: {note}"
        )

    def test_a_camera_with_no_watched_part_drawn_is_not_told_one_threw_sacks_away(
        self,
    ) -> None:
        """State 9's `watched_traced` clause, which review deleted with the suite green.

        Its own docstring calls the four clauses load-bearing and this one "a belt on a
        measurement that should already be zero" — which is a candid statement that nothing
        falsifies it. In a file whose discipline is that such clauses get pinned, that is a
        defect rather than a caveat.

        The belt is worth keeping and worth testing. With no watched part drawn there is no
        shape to discard a sack against, so `frames_with_sacks_thrown_away` should be 0 by
        construction; the clause exists for the case where it is NOT, because a stored
        calibration written straight through the API can disagree with what the run
        measured. A note blaming a watched part nobody drew would send the operator to
        widen a shape that does not exist.
        """
        assert (
            _report(
                frames_with_region=0,
                frames_with_sacks=1770,
                frames_with_sacks_thrown_away=1500,
                bed_traced=False,
                watched_traced=False,
                counts_on_a_line=True,
            ).note()
            is None
        ), "state 9 blamed a watched part that was never drawn"


class TestTheSilenceSacOneSixtyLeavesBehindOnPurpose:
    """What SAC-160 did NOT close, and why leaving it silent is the honest answer.

    Written as the class SAC-157 round 6 asked for — a record that these two silences are
    deliberate rather than accidental — and **corrected when SAC-160 landed, because its
    prediction was wrong.** That docstring said these two assertions "are written to FAIL
    when SAC-160 lands". They do not fail. State 9 leaves both silent, and it is right to.

    State 9 says *sacks were seen and the watched part threw them away*. It reads
    `frames_with_sacks_thrown_away`, which is a MEASUREMENT of sack loss. Neither fixture
    below has any:

    * `_truck_shut_out` discards 1,743 **trucks** and zero sacks. A truck shut out of the
      watched part is evidence about the truck, and SAC-160's own text only claims it
      "very probably" shuts the sacks out too. State 9 does not report a probability — on
      this run nothing measured a sack being thrown away, so a note claiming one would be
      asserting a loss the run did not see.
    * the second has `frames_with_sacks=0`: no sack was detected anywhere, so none could
      be discarded.

    **That is the boundary worth pinning, and it is the same rule the other eight states
    follow**: a note names what was measured. The silence that SAC-160 closed is the one
    where the loss IS measured, and `TestStateNineSpeaksWhereTheLossWasMeasured` below is
    that half. The two halves together are the whole claim.

    A load matching either fixture still gets nothing, and the reason it gets nothing is
    now a tested statement rather than an omission.
    """

    def test_a_truck_shut_out_with_no_sack_ever_discarded_still_says_nothing(self) -> None:
        """Case 5, declined — and state 9 declines it too, on the measurement.

        1,743 trucks thrown away, zero sacks. Flipping this assertion means state 9 has
        started reporting sack loss from a truck count, which is the one thing its
        docstring forbids.
        """
        assert _truck_shut_out(counts_on_a_line=True).note() is None

    def test_nor_does_a_bed_that_covers_no_area_when_no_sack_was_seen(self) -> None:
        """Case 1's third cause, declined, over a run that detected no sack at all.

        A bed IS traced and it still produced a region on no frame — `_cause`'s third
        branch on a bed camera. State 9 cannot speak here either: `frames_with_sacks` is
        0, so there is no discarded sack to report. Both halves of the silence are
        measured rather than assumed.
        """
        assert (
            _report(frames_with_region=0, frames_with_sacks=0, counts_on_a_line=True).note() is None
        )


# ── Part 2: the three numbers the diagnosis rests on ───────────────────────────


def _bed_calibration(
    box: tuple[float, float, float, float],
    zone: list[tuple[float, float]] | None = None,
) -> dict:
    """A camera calibration with the bed traced by hand, in stored 0-1 form.

    `zone` is the part of the picture the camera watches, defaulting to the scenario's
    own — which covers nearly the whole frame and therefore takes in the bed. SAC-76 is
    entirely about what happens when it does not, so it is a parameter rather than a
    constant: the two calibrations differ in this one list and in nothing else.
    """
    x1, y1, x2, y2 = box
    return {
        "current": {
            "loading_zone": [[x / FRAME_W, y / FRAME_H] for x, y in (zone or LOADING_ZONE)],
            "bed_band": {"y1": BED_BAND[0] / FRAME_H, "y2": BED_BAND[1] / FRAME_H},
            "fixed_bed_zone": [
                [x1 / FRAME_W, y1 / FRAME_H],
                [x2 / FRAME_W, y1 / FRAME_H],
                [x2 / FRAME_W, y2 / FRAME_H],
                [x1 / FRAME_W, y2 / FRAME_H],
            ],
        }
    }


def _watched_part_only(zone: list[tuple[float, float]]) -> dict:
    """A camera calibration with a watched part drawn and **no** hand-traced bed.

    SAC-78's setup, and the difference from `_bed_calibration` is the whole ticket: with no
    `fixed_bed_zone` the counting region has to be derived from a detected vehicle (FS-306),
    so the vehicle detection is the only thing that can produce one — and this filter is
    what decides whether it survives.
    """
    return {
        "current": {
            "loading_zone": [[x / FRAME_W, y / FRAME_H] for x, y in zone],
            "bed_band": {"y1": BED_BAND[0] / FRAME_H, "y2": BED_BAND[1] / FRAME_H},
        }
    }


#: The bed of the scenario truck, as an operator would trace it: the vehicle bbox
#: intersected with the bed band. `INSIDE` falls in it and `OUTSIDE` does not, so a clip
#: analysed against it must produce the SAME count the vehicle-derived region produces.
TRACED_BED = (150.0, 100.0, 300.0, 190.0)

#: SAC-76. The part of the picture the camera watches, drawn to the LEFT of `TRACED_BED`
#: and touching it nowhere: the misconfiguration this state exists for. Everything the
#: scenario's sack does happens at x >= 150, so every one of its detections is thrown out
#: by the zone filter before the tracker — and therefore the bed — ever sees it.
WATCHED_PART_LEFT_OF_THE_BED = [(10.0, 60.0), (140.0, 60.0), (140.0, 235.0), (10.0, 235.0)]
#: Where that sack starts: below the bed, so it is outside the bed AND outside the watched
#: part on the first frame as well as the last. A sack starting inside the watched part
#: would be tracked for a few frames, and `frames_with_sacks` would then be non-zero for a
#: reason that has nothing to do with the two shapes.
BELOW_THE_BED = (200.0, 215.0)


def _camera(factory: Any, *, calibration: dict | None) -> int:
    with factory() as db:
        area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"cam-{uuid4().hex[:8]}",
            area_id=area.id,
            stream_url="file://fixture",
            is_primary=True,
            status="OK",
            calibration=calibration,
        )
        db.add(camera)
        db.commit()
        return int(camera.id)


def _upload_session(factory: Any) -> int:
    with factory() as db:
        row = SessionRow(
            type="UPLOAD",
            vehicle_label="Vehicle 1",
            status="PROCESSING",
            started_at=datetime.now(UTC),
            notes=[],
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _pipeline(
    scenario: Scenario,
    video: Path,
    *,
    factory: Any,
    session_id: int,
    camera_id: int | None,
    fps: int = FPS,
) -> CameraPipeline:
    """The real upload pipeline over a real file, with only the detector scripted.

    Same components `upload_worker_main.build_pipeline_factory` assembles, and the same
    `_upload_calibration` — so the seam this ticket is about (a camera's traced bed, or its
    absence, reaching the counting region) is exercised rather than described. The detector
    is scripted for the reason the whole scenario suite scripts it: the counting outcome
    then follows from known geometry instead of from an unvalidated model.
    """
    sampler = Sampler(pipeline_fps=fps, may_shed=False)
    return CameraPipeline(
        camera_id=None,  # an upload event carries no camera id — FS-809
        session_id=session_id,
        vehicle_label="Vehicle 1",
        # No `nominal_fps` override, exactly as `build_pipeline_factory` builds it: the
        # source reads the file's OWN frame rate, which is what makes the sampler really
        # thin a 25 fps clip. Pinning it to the pipeline rate would emit every frame and
        # quietly delete the thinning these tests are partly about.
        source=FileSource(str(video), sampler=sampler),
        detector=scenario.detector(),
        tracker=TrackerBundle(),
        fsm=CountingFsm(FsmParams()),
        calibration=_upload_calibration(factory, camera_id, video),
        sink=EventCommitter(factory, publisher=None),
        source_tag="UPLOAD",
        retain=None,
        measure_health=False,
        sampler=sampler,
    )


class TestThePipelineMeasuresWhetherItCouldCountAtAll:
    """`frames_with_region` and `frames_with_sacks`, over a real MP4 and a real FSM."""

    def test_footage_with_no_truck_and_no_traced_bed_had_nowhere_to_count(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The shipped fault, measured: sacks on every frame, a region on none, net zero.

        `scenarios.NO_VEHICLE` is the mill camera's situation exactly — sacks moving with
        nothing vehicle-shaped in shot — and the suite has been asserting its zero as
        correct since SAC-12.
        """
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "no-truck.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenarios.NO_VEHICLE,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=None),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_region == 0
        # The contradiction, as two numbers from one run.
        assert result.frames_with_sacks == result.frames_processed
        # SAC-78. And nothing was thrown away to explain the missing region — this clip has
        # no truck in it at all, which is the mill camera's real situation and the run whose
        # wording case 1 must keep. It is the paired opposite of
        # `test_a_truck_the_watched_part_shuts_out_is_measured_as_thrown_away` below, and
        # the two differ in this number.
        assert result.frames_with_vehicle_outside_zone == 0
        assert [event.kind for event in result.events] == []

    def test_the_same_footage_with_the_bed_traced_counts_it(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The paired fixture. One field of the camera row differs and all three numbers
        move: a region on every frame, and a count where there was none."""
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "no-truck-traced.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenarios.NO_VEHICLE,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=_bed_calibration(TRACED_BED)),
        )
        result = pipeline.run()

        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_sacks == result.frames_processed
        assert [event.kind for event in result.events] == ["LOAD"]

    def test_a_truck_in_shot_for_part_of_the_run_is_measured_as_part(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Case 3's fixture, and it must be strictly between the other two.

        The truck arrives half way through, so a count taken from this file covers the
        second half. `0 < region < processed` is the whole distinction, so the assertion
        is on both bounds.
        """
        arriving = _late_truck_scenario()
        video = arriving.write_video(tmp_path / "late-truck.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            arriving,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=None),
        )
        result = pipeline.run()

        assert 0 < result.frames_with_region < result.frames_processed

    def test_a_frame_that_failed_is_in_neither_numerator_nor_denominator(self) -> None:
        """A proportion whose halves are counted at different moments can exceed 1.

        `_process` raises after the zones are derived AND after the zone filter has run
        for every frame here, so a numerator incremented where the facts are known —
        rather than beside `frames_processed` — would report a region, or a sack thrown
        away, or a truck thrown away, on frames the run never finished.
        """
        result = PipelineResult(retain=None)
        pipeline = _exploding_pipeline()
        for _ in pipeline.iter_frames(result):
            pass
        assert result.frames_failed > 0
        assert result.frames_processed == 0
        assert result.frames_with_region == 0
        assert result.frames_with_sacks == 0
        assert result.frames_with_sacks_outside_zone == 0
        assert result.frames_with_vehicle_outside_zone == 0

    def test_a_bed_the_watched_part_never_reaches_throws_every_sack_away(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """SAC-76, measured: the silent zero, over a real MP4 and a real FSM.

        A bed traced on the right of the picture and the watched part drawn on the left.
        The three numbers together are the whole fault: a region on every frame (so case 2
        holds its tongue), not one sack on any of them (so the contradiction sentence is
        correctly withheld), and a sack thrown away on every single frame — which is the
        number that was missing and the only one that tells this from a real zero.
        """
        scenario = _sack_onto_the_bed_scenario()
        video = scenario.write_video(tmp_path / "bed-not-watched.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(
                factory,
                calibration=_bed_calibration(TRACED_BED, WATCHED_PART_LEFT_OF_THE_BED),
            ),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_sacks == 0
        assert result.frames_with_sacks_outside_zone == result.frames_processed
        # SAC-78. And the two discard counters are not one counter: this clip has no truck
        # in it, so a run that tallied every discarded sack as a discarded truck would
        # report the whole run here. That is the pair for
        # `test_a_truck_the_watched_part_shuts_out_is_measured_as_thrown_away`, where these
        # two numbers come out the other way round.
        assert result.frames_with_vehicle_outside_zone == 0
        assert [event.kind for event in result.events] == []

    def test_the_same_footage_watched_over_the_bed_counts_it(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The paired fixture, and the proof the clip was countable all along.

        One list in the camera row differs — the part of the picture being watched — and
        all three numbers move: nothing thrown away, sacks tracked on every frame, and a
        count where there was none. Right and wrong are nowhere near each other here,
        which is the property the fourth state needed and did not have.
        """
        scenario = _sack_onto_the_bed_scenario()
        video = scenario.write_video(tmp_path / "bed-watched.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=_bed_calibration(TRACED_BED)),
        )
        result = pipeline.run()

        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_sacks == result.frames_processed
        assert result.frames_with_sacks_outside_zone == 0
        assert [event.kind for event in result.events] == ["LOAD"]

    def test_a_genuine_zero_over_a_watched_bed_throws_nothing_away(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The neighbour that must stay silent, measured rather than asserted.

        A sack in the yard beside the bed for the whole clip: inside the watched part on
        every frame, on the bed on none of them. The numbers come out the OPPOSITE way
        round from the fault — sacks tracked throughout, nothing discarded — and the
        diagnosis over them is silence.
        """
        scenario = _sack_beside_the_bed_scenario()
        video = scenario.write_video(tmp_path / "beside-the-bed.mp4")
        session_id = _upload_session(factory)
        camera_id = _camera(factory, calibration=_bed_calibration(TRACED_BED))
        pipeline = _pipeline(
            scenario, video, factory=factory, session_id=session_id, camera_id=camera_id
        )
        result = pipeline.run()

        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_sacks == result.frames_processed
        assert result.frames_with_sacks_outside_zone == 0
        assert [event.kind for event in result.events] == []
        assert (
            RegionReport(
                frames_analysed=result.frames_processed,
                frames_with_region=result.frames_with_region,
                frames_with_sacks=result.frames_with_sacks,
                frames_with_sacks_thrown_away=result.frames_with_sacks_outside_zone,
                frames_with_truck_thrown_away=result.frames_with_vehicle_outside_zone,
                bed_traced=True,
                # Off the same calibration, not asserted: this run's watched part is the real
                # one, so if it ever stopped being a usable shape the note would change and
                # this test would say so rather than describing a run that no longer happens.
                watched_traced=len(pipeline.calibration.loading_zone) >= 3,
                camera_named=True,
                # The bed was traced, so this run cannot be the provisional one — read off
                # the pipeline that produced the numbers rather than asserted, so a
                # pipeline that somehow chose the guessed region over a drawn bed fails
                # here instead of being described as a drawn bed.
                region_provisional=pipeline.uses_provisional_region,
                # SAC-80. Off the calibration this run actually counted with, which is the
                # real one built from `TRACED_BED` — so the figure here is measured by the
                # same code the endpoint's guard uses, not asserted from a literal.
                bed_covers_watched=pipeline.calibration.bed_covers_watched_share,
            ).note()
            is None
        )

    def test_a_truck_outside_the_watched_part_is_not_counted_as_sacks_thrown_away(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Only the category that gets counted onto the bed is tallied.

        A truck parked outside the watched part is discarded by the same filter on every
        frame, and it is not a lost sack: the presence categories are counted over the
        whole frame further down the pipeline, and reporting them here would put a number
        in front of the operator that no sack ever contributed to.
        """
        scenario = Scenario(name="only_a_truck_outside", frames=36, tracks=[], vehicle=True)
        video = scenario.write_video(tmp_path / "truck-outside.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(
                factory,
                calibration=_bed_calibration(TRACED_BED, WATCHED_PART_LEFT_OF_THE_BED),
            ),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_sacks == 0
        assert result.frames_with_sacks_outside_zone == 0
        # SAC-78. It is not a lost SACK, and it is not nothing either: the same discarded
        # truck is counted as a discarded truck, which is what stops the two counters being
        # satisfiable by one shared zero on this fixture.
        assert result.frames_with_vehicle_outside_zone == result.frames_processed

    # ── SAC-78: the truck the region would have come from ─────────────────────

    def test_a_truck_the_watched_part_shuts_out_is_measured_as_thrown_away(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """SAC-78, measured: the run whose diagnosis said no truck was ever in shot.

        No bed traced, so the counting region can only come from the detected truck — and
        the watched part is drawn to the left of where the truck is parked, so the filter
        discards it on every frame. The three numbers together are the fault: a region on
        NO frame (so case 1's shape holds), sacks tracked throughout (so the run was
        watching something), and a truck thrown away on every frame — the number that was
        missing and the only one that tells this from footage with no truck in it.
        """
        scenario = _truck_outside_the_watched_part()
        video = scenario.write_video(tmp_path / "truck-shut-out.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(
                factory, calibration=_watched_part_only(WATCHED_PART_LEFT_OF_THE_BED)
            ),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_region == 0
        assert result.frames_with_sacks == result.frames_processed
        assert result.frames_with_vehicle_outside_zone == result.frames_processed
        assert [event.kind for event in result.events] == []

    def test_the_same_footage_with_the_truck_in_the_watched_part_has_its_region(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The paired fixture, and the proof the truck was there all along.

        One list in the camera row differs — the part of the picture being watched — and
        both numbers move to the opposite end: a region on every frame, and nothing thrown
        away. Right and wrong are nowhere near each other, which is the property the fifth
        state needed and case 1 alone did not have.
        """
        scenario = _truck_outside_the_watched_part()
        video = scenario.write_video(tmp_path / "truck-watched.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=_watched_part_only(LOADING_ZONE)),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_vehicle_outside_zone == 0

    def test_a_truck_too_faint_to_track_is_not_counted_as_thrown_away(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """**The crux of the measurement.** The same truck outside the same watched part, at
        a confidence the vehicle tracker would have refused.

        `VehicleTracker.update` keeps only detections at or above `activation_confidence`,
        so a box below it would have derived no region whether the watched part kept it or
        not. Counting it would fire the new sentence on a camera where the truck was never
        trackable — telling a mill their drawn shape is wrong about a detector limit, which
        is the same class of false explanation this ticket exists to remove.
        """
        faint = TrackerBundle().vehicles.params.activation_confidence - 0.1
        scenario = _truck_outside_the_watched_part(confidence=faint)
        video = scenario.write_video(tmp_path / "faint-truck.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(
                factory, calibration=_watched_part_only(WATCHED_PART_LEFT_OF_THE_BED)
            ),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        # No region either way — which is exactly why the discard count has to be honest.
        assert result.frames_with_region == 0
        assert result.frames_with_vehicle_outside_zone == 0

    def test_but_the_same_box_above_that_confidence_is(self, factory: Any, tmp_path: Path) -> None:
        """The boundary from the other side, one step above the threshold rather than well
        clear of it: the pair differs in a tenth of a point of confidence and in nothing
        else, so neither test can be satisfied by a filter that ignores confidence.
        """
        just_enough = TrackerBundle().vehicles.params.activation_confidence
        scenario = _truck_outside_the_watched_part(confidence=just_enough)
        video = scenario.write_video(tmp_path / "just-enough-truck.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(
                factory, calibration=_watched_part_only(WATCHED_PART_LEFT_OF_THE_BED)
            ),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_vehicle_outside_zone == result.frames_processed

    def test_a_passing_road_vehicle_is_not_the_truck_the_region_comes_from(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The other near-miss, and it fails in the same direction.

        `road_vehicle` is the presence category's detection class (`categories.py`) — the
        answer to "how many vehicles came past", counted over the whole frame further down
        and never an input to the counting region. A car driving past outside the watched
        part costs the run no region, so counting it would accuse an operator's drawing of
        a fault nothing was observed to cause.
        """
        scenario = _truck_outside_the_watched_part(truck_class="road_vehicle")
        video = scenario.write_video(tmp_path / "road-vehicle.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenario,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(
                factory, calibration=_watched_part_only(WATCHED_PART_LEFT_OF_THE_BED)
            ),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_region == 0
        assert result.frames_with_vehicle_outside_zone == 0


def _truck_outside_the_watched_part(
    *, confidence: float = 0.95, truck_class: str = "vehicle", frames: int = 48
) -> Scenario:
    """A truck parked where the watched part is not, with a sack that stays inside it.

    One clip, analysed against two different watched parts, so the only difference between
    the pair is the shape somebody drew. The sack sits at `scenarios.OUTSIDE` for the whole
    clip — inside `WATCHED_PART_LEFT_OF_THE_BED` and never on the bed — so it is tracked
    throughout on both runs and cannot be what any of the numbers below are about.

    `confidence` and `truck_class` exist for the two near-misses that would make the note
    lie: a truck too faint for the vehicle tracker to have kept, and a `road_vehicle` box,
    neither of which could have derived a counting region in the first place.
    """
    from app.vision.detect import Detection, ScriptedDetector

    class _Truck(Scenario):
        def detection_script(self) -> list[list[Detection]]:
            return [
                [
                    Detection(
                        bbox=scenarios.VEHICLE_BBOX,
                        confidence=confidence,
                        class_name=truck_class,
                    )
                    if detection.class_name == "vehicle"
                    else detection
                    for detection in frame
                ]
                for frame in super().detection_script()
            ]

        def detector(self) -> ScriptedDetector:
            return ScriptedDetector(self.detection_script())

    return _Truck(
        name=f"truck_outside_{truck_class}_{int(confidence * 100)}",
        frames=frames,
        tracks=[scenarios.Track(track_id=1, waypoints=[(0, scenarios.OUTSIDE)])],
        vehicle=True,
    )


def _sack_onto_the_bed_scenario() -> Scenario:
    """A sack lifted from below the bed onto it, on a camera with no truck in shot.

    The bed-mounted camera FS-103's fixed bed exists for: the truck fills the frame, so
    nothing vehicle-shaped is detectable (`vehicle=False`) and the counting region is the
    drawn bed. One clip, and it is analysed twice — once with the watched part drawn over
    the bed and once beside it — so the only difference between the pair is the drawing.
    """
    return Scenario(
        name="sack_lifted_onto_a_drawn_bed",
        frames=48,
        tracks=[scenarios.Track(track_id=1, waypoints=[(0, BELOW_THE_BED), (2, scenarios.INSIDE)])],
        vehicle=False,
    )


def _sack_beside_the_bed_scenario() -> Scenario:
    """A sack that sits in the yard beside the bed for the whole clip.

    The genuine zero, and the neighbour that must NOT fire: the sack is inside the watched
    part on every frame, so nothing is thrown away, and it never touches the bed, so
    nothing is counted. Zero is the answer here, and case 2's silence is the right report.
    """
    return Scenario(
        name="sack_parked_beside_a_drawn_bed",
        frames=48,
        tracks=[scenarios.Track(track_id=1, waypoints=[(0, scenarios.OUTSIDE)])],
        vehicle=False,
    )


def _late_truck_scenario() -> Scenario:
    """A clip whose truck only appears half way through.

    Built by hand rather than added to `ALL_SCENARIOS`: that list is the golden counting
    table and every entry of it carries an expected count this scenario has no business
    asserting.
    """
    from app.vision.detect import Detection, ScriptedDetector

    frames = 60
    arrives = 30

    class _LateTruck(Scenario):
        def detection_script(self) -> list[list[Detection]]:
            script = super().detection_script()
            for index in range(arrives):
                script[index] = [d for d in script[index] if d.class_name != "vehicle"]
            return script

        def detector(self) -> ScriptedDetector:
            return ScriptedDetector(self.detection_script())

    return _LateTruck(
        name="truck_arrives_late",
        frames=frames,
        tracks=[scenarios.Track(track_id=1, waypoints=[(0, scenarios.INSIDE)])],
        vehicle=True,
    )


def _exploding_pipeline() -> CameraPipeline:
    """A pipeline whose every frame fails AFTER the zones for it are known.

    A truck and a sack inside the watched part, and a sack AND a truck outside it, are
    detected on each of the four frames — so all FOUR counters would be incremented by a
    numerator placed next to `_derive_zones` or next to the zone filter; the FSM then
    raises, so `frames_processed` stays 0. That is the mismatch the placement guards
    against, and every counter needs a reason to be non-zero here or its assertion below
    passes whether the increment is in the right place or the wrong one.
    """
    import numpy as np

    from app.services.events import CommitSink
    from app.vision.detect import Detection
    from app.vision.pipeline import Calibration

    class _Source:
        def __init__(self) -> None:
            self.health = SourceHealth()

        def frames(self) -> Any:
            for index in range(4):
                yield Frame(
                    image=np.zeros((FRAME_H, FRAME_W, 3), np.uint8),
                    ts=100.0 + index,
                    video_ts=float(index),
                    index=index,
                )

        def close(self) -> None:
            return None

    class _Detector:
        model_version_name = "boom"

        def detect(self, image: Any) -> list[Detection]:
            return [
                Detection(bbox=scenarios.VEHICLE_BBOX, confidence=0.95, class_name="vehicle"),
                Detection(bbox=(220.0, 140.0, 244.0, 164.0), confidence=0.9, class_name="sack"),
                # Above the top edge of `LOADING_ZONE`, so the zone filter throws it out:
                # without it the third counter would be 0 on this fixture whether it was
                # incremented in the right place or the wrong one.
                Detection(bbox=(2.0, 10.0, 26.0, 34.0), confidence=0.9, class_name="sack"),
                # SAC-78, and the same argument for the fourth counter: a truck above that
                # same edge, at a confidence the vehicle tracker would have accepted.
                Detection(bbox=(40.0, 8.0, 120.0, 40.0), confidence=0.95, class_name="vehicle"),
            ]

    class _AngryFsm(CountingFsm):
        def step(self, frame: Any) -> Any:
            raise RuntimeError("this frame is not going to finish")

    return CameraPipeline(
        camera_id=None,
        session_id=1,
        vehicle_label="Vehicle 1",
        source=_Source(),
        detector=_Detector(),
        tracker=TrackerBundle(),
        fsm=_AngryFsm(FsmParams()),
        calibration=Calibration(loading_zone=LOADING_ZONE, bed_band=BED_BAND),
        sink=CommitSink(),
        measure_health=False,
        retain=None,
    )


# ── Part 3: the sentence reaches the load's record ─────────────────────────────


def _queued_upload(factory: Any, video: Path, *, camera_id: int | None, frames: int) -> int:
    with factory() as db:
        asset = MediaAsset(
            kind="UPLOAD_SRC",
            path=str(video),
            size_bytes=video.stat().st_size,
            ts_start=datetime.now(UTC),
            retention_until=None,
        )
        db.add(asset)
        db.flush()
        row = Upload(
            filename=video.name,
            size_bytes=video.stat().st_size,
            status="QUEUED",
            progress=0.0,
            total_frames=frames,
            source_asset_id=asset.id,
            camera_id=camera_id,
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _queued_upload_without_file(factory: Any) -> int:
    """An upload row whose stored file is a stub.

    `UploadRunner.run` refuses to start when the file is gone, and a pipeline that never
    decodes anything does not care what is in it — so eighteen bytes is a video here.
    """
    import tempfile

    stub = Path(tempfile.mkdtemp()) / "stub.mp4"
    stub.write_bytes(b"not really a video")
    return _queued_upload(factory, stub, camera_id=None, frames=3)


def _run_upload(
    factory: Any,
    scenario: Scenario,
    video: Path,
    *,
    camera_id: int | None,
    publisher: Any = None,
    fps: int = FPS,
) -> tuple[int, SessionRow]:
    """One upload, all the way through the real `UploadRunner`."""
    upload_id = _queued_upload(factory, video, camera_id=camera_id, frames=scenario.frames)

    def make(*, session_id: int, path: Path, camera_id: int | None = None) -> CameraPipeline:
        return _pipeline(
            scenario,
            path,
            factory=factory,
            session_id=session_id,
            camera_id=camera_id,
            fps=fps,
        )

    runner = UploadRunner(factory, pipeline_factory=make, publisher=publisher, progress_every=5)
    session_id = runner.run(upload_id)
    assert session_id is not None
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        db.expunge(row)
    return upload_id, row


def _region_notes(row: SessionRow) -> list[dict]:
    return [note for note in (row.notes or []) if note["kind"] in COUNT_COVERAGE_KINDS]


def _frame_counts_in(message: str) -> tuple[int, int]:
    """The two frame counts out of a note's own sentence, "N of the M frames looked at".

    Read back out of the rendered sentence rather than off the result object: the point of
    the proportion is that a person reads it, and a numerator taken from a different
    denominator is invisible in every other assertion.
    """
    import re

    found = re.search(r"([\d,]+) of the ([\d,]+) frames looked at", message)
    assert found is not None, message
    return int(found.group(1).replace(",", "")), int(found.group(2).replace(",", ""))


class TestAnUploadSaysWhyItCountedNothing:
    """The assertion that could not have passed before: the reason lands on the record.

    `sessions.notes` is what `GET /api/sessions/{id}` returns and what the load's page
    renders (`frontend/src/components/Caveats.tsx`), so a note here is a sentence on the
    screen the operator is looking at when they ask why it says nothing.
    """

    def test_the_zero_arrives_with_its_reason(self, factory: Any, tmp_path: Path) -> None:
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "silent.mp4")
        _, row = _run_upload(
            factory,
            scenarios.NO_VEHICLE,
            video,
            camera_id=_camera(factory, calibration=None),
        )

        assert row.status == "COMPLETED"
        assert row.net_count == 0
        notes = _region_notes(row)
        assert len(notes) == 1
        assert notes[0]["kind"] == NOTE_NO_TRUCK_BED
        message = notes[0]["message"]
        assert "truck bed has not been marked out for this camera" in message
        assert "Sacks were in the picture on" in message
        # SAC-78. This clip really has no truck in it, so the claim is true and stays. It
        # is the sentence the new fifth state must not take from this run, and the pair for
        # `test_a_truck_shut_out_by_the_watched_part_arrives_with_its_reason` below.
        assert "no whole truck was ever in shot" in message

    def test_a_load_that_could_be_counted_says_nothing_extra(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The same footage, the same code path, one field of the camera row different —
        and no note at all, because the count is now an answer rather than an absence.

        This is the pair that makes the test above mean something: a diagnosis that fired
        on every finished upload would satisfy it and fail here.
        """
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "counted.mp4")
        _, row = _run_upload(
            factory,
            scenarios.NO_VEHICLE,
            video,
            camera_id=_camera(factory, calibration=_bed_calibration(TRACED_BED)),
        )

        assert row.status == "COMPLETED"
        assert row.net_count == 1
        assert _region_notes(row) == []

    def test_a_genuine_zero_stays_a_bare_zero(self, factory: Any, tmp_path: Path) -> None:
        """A truck in shot throughout and nothing put on it. The count is nothing and
        nothing is the answer, so the record gains no sentence."""
        empty = Scenario(name="empty_bed", frames=36, tracks=[], vehicle=True)
        video = empty.write_video(tmp_path / "empty.mp4")
        _, row = _run_upload(factory, empty, video, camera_id=_camera(factory, calibration=None))

        assert row.net_count == 0
        assert _region_notes(row) == []

    def test_a_file_with_no_camera_named_is_told_to_name_one(
        self, factory: Any, tmp_path: Path
    ) -> None:
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "no-camera.mp4")
        _, row = _run_upload(factory, scenarios.NO_VEHICLE, video, camera_id=None)

        notes = _region_notes(row)
        assert len(notes) == 1
        assert "Say which camera this footage came from" in notes[0]["message"]

    def test_a_partial_count_is_not_reported_as_a_whole_one(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The quieter half of the same fault: a count that IS non-zero and still covers
        only part of the file. Not gated on the count being zero, which is why this case
        exists at all."""
        arriving = _late_truck_scenario()
        video = arriving.write_video(tmp_path / "late.mp4")
        _, row = _run_upload(factory, arriving, video, camera_id=_camera(factory, calibration=None))

        notes = _region_notes(row)
        assert len(notes) == 1
        # Its OWN kind: `NO_TRUCK_BED` on a load whose message says the truck WAS in shot
        # would be a label contradicting the sentence under it.
        assert notes[0]["kind"] == NOTE_PART_OF_THE_VIDEO
        assert "only in shot for part of this video" in notes[0]["message"]
        assert "frames looked at" in notes[0]["message"]

    def test_a_bed_nothing_was_watching_over_arrives_with_its_reason(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """SAC-76 end to end: the sentence reaches the record the load's page renders.

        This is the assertion that could not have passed before: the same run that used to
        finish COMPLETED, net 0, notes empty, now carries the reason on the row the page
        reads. Its kind is its own — `NO_TRUCK_BED` on a load whose message says the bed
        IS marked out would be a label contradicting the sentence beneath it.
        """
        scenario = _sack_onto_the_bed_scenario()
        video = scenario.write_video(tmp_path / "unwatched.mp4")
        _, row = _run_upload(
            factory,
            scenario,
            video,
            camera_id=_camera(
                factory,
                calibration=_bed_calibration(TRACED_BED, WATCHED_PART_LEFT_OF_THE_BED),
            ),
        )

        assert row.status == "COMPLETED"
        assert row.net_count == 0
        notes = _region_notes(row)
        assert len(notes) == 1
        assert notes[0]["kind"] == NOTE_BED_NOT_WATCHED
        message = notes[0]["message"]
        assert "outside the part of the picture this camera watches" in message
        assert "the two shapes marked out on this camera" in message
        # The proportion is a real measurement off this run, not a constant: every frame
        # analysed threw a sack away, and the two numbers in the sentence are the same.
        analysed = _frame_counts_in(notes[0]["message"])
        assert analysed[0] == analysed[1]

    def test_the_same_footage_with_the_bed_in_view_says_nothing_extra(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The pair, through the whole runner: one list in the camera row differs, the
        count becomes 1, and the record gains no sentence."""
        scenario = _sack_onto_the_bed_scenario()
        video = scenario.write_video(tmp_path / "watched.mp4")
        _, row = _run_upload(
            factory,
            scenario,
            video,
            camera_id=_camera(factory, calibration=_bed_calibration(TRACED_BED)),
        )

        assert row.net_count == 1
        assert _region_notes(row) == []

    def test_a_genuine_zero_over_a_watched_bed_stays_a_bare_zero(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """**The criterion most likely to be broken by SAC-76's fix**, at the level the
        operator meets it: a bed the watched part does reach, a sack in the yard beside it
        all clip, nothing loaded. Zero is the answer, and the record must gain nothing.
        """
        scenario = _sack_beside_the_bed_scenario()
        video = scenario.write_video(tmp_path / "beside.mp4")
        _, row = _run_upload(
            factory,
            scenario,
            video,
            camera_id=_camera(factory, calibration=_bed_calibration(TRACED_BED)),
        )

        assert row.net_count == 0
        assert _region_notes(row) == []

    def test_a_truck_shut_out_by_the_watched_part_arrives_with_its_reason(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """SAC-78 end to end: the run that used to be told no truck was ever in shot.

        Same footage shape as the note above — a count of nothing, a bed nobody traced —
        and the opposite sentence, because a truck WAS in shot and the operator's own drawn
        shape is what threw it away. This is the assertion that could not have passed
        before: the record the load's page reads carried a statement about this footage
        that was false.
        """
        scenario = _truck_outside_the_watched_part()
        video = scenario.write_video(tmp_path / "shut-out.mp4")
        _, row = _run_upload(
            factory,
            scenario,
            video,
            camera_id=_camera(
                factory, calibration=_watched_part_only(WATCHED_PART_LEFT_OF_THE_BED)
            ),
        )

        assert row.status == "COMPLETED"
        assert row.net_count == 0
        notes = _region_notes(row)
        assert len(notes) == 1
        # Its OWN kind: `NO_TRUCK_BED` on a load whose message says a truck WAS in shot
        # would be a label contradicting the sentence under it.
        assert notes[0]["kind"] == NOTE_TRUCK_NOT_WATCHED
        message = notes[0]["message"]
        assert "a truck was in shot but outside the part of the picture" in message
        # And the claim that used to be made about this footage is gone.
        assert "no whole truck was ever in shot" not in message
        # The proportion is a real measurement off this run, not a constant: every frame
        # analysed threw the truck away, so the two numbers in the sentence are the same.
        numerator, denominator = _frame_counts_in(message)
        assert numerator == denominator > 20

    def test_the_same_footage_with_the_truck_in_view_says_nothing_extra(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The pair, through the whole runner: one list in the camera row differs, the
        truck survives, a region exists on every frame, and the record gains no sentence.

        The count is still 0 — the sack never reaches the bed — which is what makes this
        the pair worth having: the number is identical on both runs and only the record
        differs. A fifth state that fired on any zero would satisfy the test above and fail
        this one.
        """
        scenario = _truck_outside_the_watched_part()
        video = scenario.write_video(tmp_path / "in-view.mp4")
        _, row = _run_upload(
            factory,
            scenario,
            video,
            camera_id=_camera(factory, calibration=_watched_part_only(LOADING_ZONE)),
        )

        assert row.status == "COMPLETED"
        assert row.net_count == 0
        assert _region_notes(row) == []

    def test_a_yard_of_discarded_sacks_and_no_truck_is_still_told_no_truck_was_there(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The neighbour that decides whether the fifth state reads the right measurement.

        No bed traced, a watched part drawn away from everything, and sacks thrown away on
        every frame — but no truck in the footage at all. Case 1's sentence is true of this
        run and must be what the record carries. A pipeline that tallied a discarded sack as
        a discarded truck would put the new sentence here, telling the operator a truck was
        in shot on footage that has none: the same class of false explanation as the fault
        this ticket removes, pointing the other way.
        """
        scenario = _sack_onto_the_bed_scenario()
        video = scenario.write_video(tmp_path / "sacks-only.mp4")
        _, row = _run_upload(
            factory,
            scenario,
            video,
            camera_id=_camera(
                factory, calibration=_watched_part_only(WATCHED_PART_LEFT_OF_THE_BED)
            ),
        )

        assert row.net_count == 0
        notes = _region_notes(row)
        assert len(notes) == 1
        assert notes[0]["kind"] == NOTE_NO_TRUCK_BED
        assert "no whole truck was ever in shot" in notes[0]["message"]

    def test_the_reason_is_the_first_note_a_reader_meets(self, factory: Any) -> None:
        """Ordering, because it is a fact about a screen. The record opens with the file's
        name; the sentence that decides whether the number means anything must come before
        the per-track counting notes rather than after a list of them.

        Driven by a pipeline that produces BOTH kinds of note, and that is the point of the
        fixture. Asserted against a run of `scenarios.NO_VEHICLE` this test PASSED with the
        ordering reversed: that footage yields no per-track notes, so first and last are the
        same position and right and wrong are the same value. Found by mutation, which is
        the only way that class of fixture is ever found.
        """
        from app.vision.counting_fsm import FsmNote

        class _Noting:
            """No region, sacks throughout, and three per-track notes on the way."""

            retain: int | None = None

            def iter_frames(self, result: Any) -> Any:
                for index in range(3):
                    result.frames_processed += 1
                    result.frames_with_sacks += 1
                    result.notes.append(FsmNote(kind="GHOST_EXIT", track_id=7, ts=float(index)))
                    yield object()

        upload_id = _queued_upload_without_file(factory)
        runner = UploadRunner(factory, pipeline_factory=lambda **_: _Noting(), progress_every=5)
        session_id = runner.run(upload_id)
        assert session_id is not None
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            kinds = [note["kind"] for note in row.notes or []]

        assert kinds[0] == "UPLOAD_SOURCE"  # written when the session opens
        assert kinds[1] == NOTE_NO_TRUCK_BED
        assert kinds[2:] == ["GHOST_EXIT"] * 3


# ── Part 4: a bar that stops at 48% on a finished job ──────────────────────────


class Spy:
    """Records what the browser would be told. `set` is here because `UploadPreview`
    mirrors frames through the same client, and a publisher missing it would have this
    run logging a warning per analysis for a reason unrelated to what is being tested."""

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.keys: dict[str, Any] = {}

    def publish(self, channel: str, message: bytes | str) -> object:
        self.messages.append(json.loads(message if isinstance(message, str) else message.decode()))
        return None

    def set(self, key: str, value: Any, **kwargs: Any) -> object:
        self.keys[key] = value
        return None

    def delete(self, *keys: str) -> object:
        for key in keys:
            self.keys.pop(key, None)
        return None


def _clip_at(path: Path, *, frames: int, fps: int) -> Path:
    """A real MP4 at a chosen frame rate, so the sampler really thins it."""
    import cv2
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (FRAME_W, FRAME_H))
    try:
        for index in range(frames):
            image = np.full((FRAME_H, FRAME_W, 3), 90, dtype=np.uint8)
            image[::8, :, :] = 150
            cv2.putText(
                image, f"f{index}", (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1
            )
            writer.write(image)
    finally:
        writer.release()
    return path


class TestProgressIsInTheSameUnitAsItsDenominator:
    """The secondary fault from the same run, and the same shape as the first.

    Progress was *frames ANALYSED ÷ frames in the FILE*. The sampler analyses at
    `pipeline.fps`, so on the 25 fps mill video 1,775 of 3,699 frames were analysed and a
    finished job reported 48%; `_with_eta` derives its estimate from that same fraction, so
    it promised about twice the work that was left. A bar that stops at 48% on a completed
    job is the same dishonesty as a zero with no reason beside it, in a smaller place.
    """

    #: 25 fps in, 12 fps analysed. Chosen because it is the mill video's own ratio, and
    #: because the wrong answer (0.48) and the right one (1.0) are nowhere near each other.
    SOURCE_FPS = 25
    FRAMES = 100

    def test_a_finished_upload_reports_a_finished_bar(self, factory: Any, tmp_path: Path) -> None:
        video = _clip_at(tmp_path / "fast.mp4", frames=self.FRAMES, fps=self.SOURCE_FPS)
        blank = Scenario(name="blank", frames=self.FRAMES, tracks=[], vehicle=False)
        spy = Spy()
        upload_id, _ = _run_upload(factory, blank, video, camera_id=None, publisher=spy, fps=FPS)

        analysed = [m for m in spy.messages if m["status"] in ("PROCESSING", "COMPLETED")]
        # The last thing the browser is told, and the row the API reads back.
        assert analysed[-1]["progress"] == pytest.approx(1.0, abs=0.02)
        with factory() as db:
            assert db.get(Upload, upload_id).progress == pytest.approx(1.0, abs=0.001)

    def test_the_analysed_count_is_still_reported_honestly(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The fix must not paper over the thinning: fewer frames ARE looked at than the
        file holds, and that is a fact about the analysis worth keeping. What changed is
        which of the two numbers is divided by the file's frame count."""
        video = _clip_at(tmp_path / "fast2.mp4", frames=self.FRAMES, fps=self.SOURCE_FPS)
        blank = Scenario(name="blank2", frames=self.FRAMES, tracks=[], vehicle=False)
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            blank, video, factory=factory, session_id=session_id, camera_id=None, fps=FPS
        )
        result = pipeline.run()

        # Really thinned — this is what made the old numerator wrong.
        assert result.frames_processed < self.FRAMES * 0.75
        assert result.frames_processed > 10
        # And the source knows how much of the file it read, which is the honest numerator.
        assert pipeline.source.frames_decoded == self.FRAMES

    def test_progress_tracks_the_file_and_not_the_thinning(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Mid-run, not only at the end: an operator watches this bar move.

        Under the old numerator every intermediate reading was low by the same factor, so
        the bar crawled to 48% and stopped. Each reading here has to be at least the
        analysed fraction it replaced, and the last one has to be whole.
        """
        video = _clip_at(tmp_path / "fast3.mp4", frames=self.FRAMES, fps=self.SOURCE_FPS)
        blank = Scenario(name="blank3", frames=self.FRAMES, tracks=[], vehicle=False)
        spy = Spy()
        _run_upload(factory, blank, video, camera_id=None, publisher=spy, fps=FPS)

        readings = [
            m["progress"]
            for m in spy.messages
            if m["status"] == "PROCESSING" and m["progress"] is not None
        ]
        assert readings, "the run published no progress at all"
        # Non-decreasing, and it gets all the way there.
        assert readings == sorted(readings)
        assert max(readings) > 0.9
        # Every reading is the decode position: with `progress_every=5` analysed frames,
        # roughly 5 * 25/12 ≈ 10 frames of the file per checkpoint.
        assert readings[0] > 5 / self.FRAMES


class TestTheReleaseNoteAgreesWithTheCode:
    """SAC-157 round 10. The counts in the shipped release note, derived from the module.

    **Every blocker in round 9's replacement text was a count typed from memory** — notes
    confused with states, states declined confused with predicates declining them, messages
    miscounted, and a claim about how many tests go through production that was wrong. The
    numbers are not repeated here: they were facts about the code, they have since changed,
    and a corrected copy of them in this docstring would rot exactly as the originals did.

    The lesson is the one this class exists to enforce. A count that is a fact about the
    code CAN be derived and asserted, so quoting it without a gate is the same defect one
    layer in — and every figure below is derived from the module rather than typed.

    Ten rounds of review have found their blockers almost entirely in un-derived numbers.
    This is the smallest thing that ends that class for the release note: the sweep decides,
    and the document has to agree with it.
    """

    #: The paragraph these assertions guard. Matched by content, not by line.
    PARAGRAPH_MARK = "On a camera that counts by line crossing"

    def _paragraph(self) -> str:
        note = (Path(__file__).resolve().parents[2] / "docs/release-notes.md").read_text(
            encoding="utf-8"
        )
        assert self.PARAGRAPH_MARK in note, (
            "docs/release-notes.md no longer holds the paragraph these counts are about. If "
            "it was rewritten, re-derive the numbers and update this class; do not delete it."
        )
        start = note.index(self.PARAGRAPH_MARK)
        return note[start : note.index("\n\n", start)]

    def test_the_note_says_how_many_states_are_declined_and_the_sweep_agrees(self) -> None:
        """Four states, not three. Three PREDICATES, because one serves two states.

        The two are different numbers and the module's own comment exists because an earlier
        version of it conflated them. Both are asserted, from the code, in the words the
        paragraph uses.
        """
        # The EXCLUSION pattern, not every mention of the flag. SAC-158 added two
        # `if self.counts_on_a_line:` helpers that return a phrase — "the counting line
        # drawn for this camera" rather than "the truck bed marked out for this camera" —
        # and a bare occurrence count read those as two more declined states, which they
        # are not. What this paragraph claims is how many predicates DECLINE, so what is
        # counted is the clause that declines: the flag followed by `return False`.
        gates = len(
            re.findall(
                r"if self\.counts_on_a_line:\s*\n\s*return False",
                SOURCE,
            )
        )
        assert gates == 3, f"the number of gated predicates changed to {gates}"
        assert SOURCE.count("if self.counts_on_a_line:") >= gates, (
            "the exclusion regex matched more clauses than the flag appears in, which "
            "means the pattern above no longer describes the code."
        )

        declined = _kinds_that_vanish_on_a_line_camera()
        # Four note kinds vanish, and each belongs to one state — cases 1, 3, 5 and 6. Case
        # 1's predicate serves case 5 as well, which is why the predicate count is three.
        assert len(declined) == 4, f"the sweep finds {len(declined)} kinds vanishing: {declined}"

        # The STATE count, derived. It was a fixed literal inside the expected string below,
        # so a ninth silence-only state would have left the sentence false with the suite
        # green — and the document's own method paragraph names this grep.
        states = len(re.findall(r"^[0-9]+\. ", SOURCE, re.M))
        assert states == 9, f"the module now enumerates {states} states, not nine"

        paragraph = self._paragraph()
        assert f"FOUR of the {_WORDS[states]} states" in paragraph, (
            f"the release note must say FOUR of the {_WORDS[states]} states are declined; the "
            f"sweep finds {len(declined)} note kinds vanishing, one per state, over "
            f"{states} enumerated states."
        )
        assert "THREE predicates carry the" in paragraph, (
            f"the release note must say THREE predicates carry the exclusion; there are {gates}."
        )

        # **Every OTHER figure in that paragraph, because the paragraph says every one of
        # them is asserted here and an earlier version left figures nothing checked.** Each
        # restates a number derived above, and each is checked in the words the paragraph
        # uses — the promise is the thing under test, not the phrases easiest to pin.
        assert f"Those {_WORDS[len(declined)]} describe a region" in paragraph, (
            f"the paragraph must say those {_WORDS[len(declined)]} describe a region; the "
            f"sweep finds {len(declined)} kinds vanishing."
        )
        assert f"not {_WORDS[len(declined)]}, because one of them serves two states" in (
            paragraph
        ), (
            f"the paragraph contrasts {gates} predicates against {len(declined)} states and "
            "must name the second number in words."
        )
        kept = states - len(declined)
        # "the states a line camera KEEPS", not "keep every load they had" — which the
        # paragraph said until review pointed out that state 9 is among these five and had
        # no loads to keep. It GAINS them: before SAC-160 those runs were silent. The
        # arithmetic was right and the words were wrong about one of the five.
        assert f"Of the {_WORDS[kept]} states a line\ncamera keeps" in paragraph, (
            f"{kept} states survive on a line camera ({states} enumerated less "
            f"{len(declined)} declined); the paragraph disagrees."
        )
        # One of the kept states is silence by design — state 2, the genuine zero. Derived
        # as "kept states minus surviving note kinds" rather than asserted as a constant.
        silent = kept - (len(COUNT_COVERAGE_KINDS) - len(declined))
        assert silent == 1, f"{silent} kept states have no note, not one"
        assert f"{_WORDS[silent]} is silence by design" in paragraph, (
            f"the paragraph must say {_WORDS[silent]} of the kept states is silence by design."
        )

    def test_the_note_says_how_many_notes_survive_and_the_sweep_agrees(self) -> None:
        """How many kinds are defined, vanish and survive — every figure derived.

        And that exactly one kept state is silence by design.
        """
        assert len(COUNT_COVERAGE_KINDS) == 8, (
            f"{len(COUNT_COVERAGE_KINDS)} coverage kinds are defined, not the number "
            "this test expects"
        )
        # DERIVED from the set, not from a literal. This read `7 - len(...)` while eight
        # kinds were defined, so it computed 3 and reported "3 surviving of 8 defined" in
        # the same message — an ungated literal inside the gate whose whole purpose is to
        # catch ungated literals. SAC-160's eighth kind is what exposed it.
        vanished = _kinds_that_vanish_on_a_line_camera()
        survive = len(COUNT_COVERAGE_KINDS) - len(vanished)
        assert survive == 4, f"{survive} kinds survive on a line camera"
        assert "four of the eight notes survive on a line camera and four do not" in (
            self._paragraph()
        ), (
            "the release note must say how many notes survive and how many do not, in the words "
            "the paragraph uses; the "
            f"sweep finds {survive} surviving of {len(COUNT_COVERAGE_KINDS)} defined."
        )
