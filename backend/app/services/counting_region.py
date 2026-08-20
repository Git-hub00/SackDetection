"""Why a count is the number it is, when the reason is that there was nowhere to count.

## The failure this exists to end

A count of zero and a count that could not be attempted are different answers, and this
system used to give them in the same words: `net 0`, status COMPLETED, a green dot, and
nothing said. The product owner's own mill video went through `POST /api/uploads`, the
detector found sacks on 99.7% of the frames it looked at — 1,770 of 1,775, mean 2.13 boxes
a frame, carried sacks at 0.84-0.92 confidence — and the system reported **0**, COMPLETED,
no alerts, no notes. A hand tally of the same clip is 9.

The mechanism was already known and already written down. FS-306 defines the counting
region as *a detected vehicle's bbox ∩ the bed band*, so with no hand-traced bed the region
comes from a **detected vehicle** — and the shipped detector has no `vehicle` class at all
(`models/sack-detector-cuval-v1.meta.json`: `{"0": "sack"}`). No vehicle, no region; no
region, and `counting_fsm` can never find a sack *inside* anything, so it commits nothing.
`upload_worker_main._upload_calibration`'s own docstring calls it "a region that holds
nothing, which reads as a confident zero". With the bed traced once, the same clip returned
8.

So the mechanism was understood and the *silence* was the defect. This module is the
system saying it.

## The ruling

**A count of zero must never be indistinguishable from a count that could not be
attempted.** When an analysis finishes there are exactly three states, and it must say
which:

1. **No counting region could exist.** Nothing was ever there for a sack to be inside of.
   Say so, and name the fix — the bed has to be traced for this camera. Necessarily a zero:
   `counting_fsm._step_track` only begins an entry when a sack is inside a non-degenerate
   zone, so a run with no region cannot commit a LOAD however many sacks it saw.
2. **A region existed throughout and nothing crossed it.** A genuine zero, which is a real
   answer to a real question. Nothing is added — a warning on every zero is worth exactly
   as much as no warning at all.
3. **A region existed for part of the run.** The proportion is reported, because a count
   from a region that appeared late is a partial count of the file.

The state that matters most is **1 with sacks detected**: sacks in the picture on almost
every frame beside a region on none is a contradiction the system can see in its own
numbers. It is reported whatever the count is — a load that counted 2 of 9 because the
truck was only in shot at the end is the same fault, quieter, and that is case 3.

## Wording

Mill-owner English, matching `frontend/src/components/Caveats.tsx` and `countSheet.ts`: the
operator's word for the thing is **the truck bed**. Not "zone", not "calibration", not
"region", and no requirement identifiers. Each message states what happened and then what
to do about it, and every sentence in it has to be true in its own state and in no other —
a note that is nearly right about a load is a note that sends somebody to look at the
wrong thing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

#: The note kinds written to `sessions.notes`. TWO, not one, because they are different
#: facts about a load: the first is a fault to go and fix, the second is the scope of a
#: count that did happen. A single kind covering both would have to be named for one of
#: them, and `NO_TRUCK_BED` on a load whose message says the truck WAS in shot for half
#: the video is the sort of nearly-true label this whole change exists to stop shipping.
NOTE_NO_TRUCK_BED = "NO_TRUCK_BED"
NOTE_PART_OF_THE_VIDEO = "TRUCK_SEEN_PART_OF_THE_TIME"
#: Both together, for anything that wants every note bearing on whether the count could be
#: taken — the load page's filter and the tests. A third kind added below belongs here too,
#: or it will be written to the record and rendered by nothing.
COUNT_COVERAGE_KINDS = frozenset({NOTE_NO_TRUCK_BED, NOTE_PART_OF_THE_VIDEO})


def _plural(count: int) -> str:
    """`1,770` — grouped, because these run to four digits and get read off a screen."""
    return f"{count:,}"


@dataclass(frozen=True)
class RegionReport:
    """What one finished analysis can say about whether counting was possible at all.

    Every field is a measurement, not an opinion: `frames_with_region` and
    `frames_with_sacks` are counted by `CameraPipeline._process` frame by frame, and
    `bed_traced`/`camera_named` are read off the upload row and the camera it names. The
    decision and the wording are both derived here so that there is one place where "this
    zero is unexplained" is defined, and one place where it is put into words.
    """

    #: Frames the run actually analysed (`PipelineResult.frames_processed`) — the
    #: denominator of every proportion below. Note this is NOT the file's frame count:
    #: the sampler analyses at `pipeline.fps`, so a 25 fps file yields ~12 frames a second.
    frames_analysed: int
    #: Frames on which a non-degenerate counting region existed.
    frames_with_region: int
    #: Frames on which at least one sack was tracked. **After the loading-zone filter**,
    #: because that is where the pipeline's own sack list is formed: a loading zone drawn
    #: so that it excludes the bed leaves this at 0, and the contradiction sentence is then
    #: correctly withheld — the run genuinely saw no sack it could act on. That case is a
    #: silent zero of its own (a region existed, so this reports nothing) and diagnosing it
    #: needs a count of detections the loading zone discarded, which nothing measures yet.
    frames_with_sacks: int
    #: Whether the camera this footage was attributed to has a hand-traced truck bed.
    bed_traced: bool
    #: Whether the upload named a camera at all. False changes the fix, not the fault:
    #: with no camera named there is no stored bed to use and none to draw on either.
    camera_named: bool

    @property
    def region_never_existed(self) -> bool:
        """Case 1. A run that analysed nothing is not this case — it is a different fault.

        `frames_analysed == 0` is excluded deliberately: a file that decoded no frames has
        an empty region count for a reason that has nothing to do with the truck bed, and
        telling its operator to trace a bed would send them to fix the wrong thing.
        """
        return self.frames_analysed > 0 and self.frames_with_region == 0

    @property
    def region_was_partial(self) -> bool:
        """Case 3: the region came and went, so the count covers part of the file."""
        return self.frames_analysed > 0 and 0 < self.frames_with_region < self.frames_analysed

    @property
    def sacks_were_seen(self) -> bool:
        return self.frames_with_sacks > 0

    def _verdict(self) -> tuple[str, str] | None:
        """(kind, sentence), or None when the count needs no explaining.

        One method decides both, so a kind and the message under it cannot come from two
        different case analyses and disagree about which state the load is in.

        None is case 2 and is the common case: a region that was there throughout and a
        count of whatever crossed it. A real zero is a real answer and gets no note.

        Case 1's sentence is built in three parts — cause, contradiction, fix — because
        only the first and last vary, and stitching whole sentences per case is how the
        three drift apart. The contradiction sits in the middle deliberately: it is the
        reason the note exists, and it belongs between what happened and what to do.
        """
        if self.region_never_existed:
            parts = [
                f"No sacks were counted on this video: {self._cause()}, so there was "
                "nowhere for a sack to be counted onto.",
                self._contradiction(),
                self._fix(),
            ]
            return (NOTE_NO_TRUCK_BED, " ".join(part for part in parts if part))
        if self.region_was_partial:
            # "The truck" and not the marked-out bed: a bed drawn by hand is the counting
            # region on EVERY frame (`CameraPipeline._derive_zones` returns it whether or
            # not anything was recognised), so a region that came and went can only be a
            # truck the detector found for part of the run.
            return (
                NOTE_PART_OF_THE_VIDEO,
                "The truck was only in shot for part of this video — "
                f"{_plural(self.frames_with_region)} of the "
                f"{_plural(self.frames_analysed)} frames looked at — so this is a count of "
                "that part and not of the whole file.",
            )
        return None

    def message(self) -> str | None:
        """The sentence for a person, or None when there is nothing to say."""
        verdict = self._verdict()
        return None if verdict is None else verdict[1]

    def note(self) -> dict[str, str] | None:
        """The verdict as a `sessions.notes` entry, or None. Same shape as every other note."""
        verdict = self._verdict()
        if verdict is None:
            return None
        kind, message = verdict
        return {"kind": kind, "message": message, "at": datetime.now(UTC).isoformat()}

    # ── The three parts of the case-1 sentence ─────────────────────────────────

    def _cause(self) -> str:
        """What was missing. Three states, and the wrong one is worse than none.

        Telling an operator the bed is unmarked on a camera they never named sends them
        looking for a screen that is not there; telling them to mark out a bed they have
        already marked out leaves them with no next step at all.
        """
        if not self.camera_named:
            return (
                "this file was not attributed to a camera, so nothing said which part of "
                "the picture is the truck bed, and no whole truck was ever in shot for the "
                "system to work that out on its own"
            )
        if not self.bed_traced:
            return (
                "the truck bed has not been marked out for this camera, and no whole truck "
                "was ever in shot for the system to work it out on its own"
            )
        # The bed IS marked out and still nothing usable came of it — reachable only if the
        # marked-out shape covers no area at this video's frame size, which the calibration
        # endpoint refuses at save time. Said plainly rather than answered with either
        # sentence above, both of which would be false here.
        return "the truck bed marked out for this camera covers nothing on this video's picture"

    def _contradiction(self) -> str:
        """The run reporting on itself, and the whole point of this module.

        Added only when sacks were actually seen. Without it the note is a housekeeping
        remark; with it, the record says in its own numbers that the footage was fine and
        the setup was not — which is exactly what nobody could tell from `net 0, COMPLETED`.
        Claimed unconditionally it would be a fabrication on a video of an empty yard.

        "about the truck bed" rather than "about the missing bed": one of the three causes
        is a bed that IS marked out and covers nothing, and calling that one missing would
        send its operator looking for a drawing that exists.
        """
        if not self.sacks_were_seen:
            return ""
        return (
            f"Sacks were in the picture on {_plural(self.frames_with_sacks)} of the "
            f"{_plural(self.frames_analysed)} frames looked at, so this count of nothing is "
            "about the truck bed and not about the video."
        )

    def _fix(self) -> str:
        """What to do, in the same order as the cause it answers."""
        if not self.camera_named:
            return (
                "Say which camera this footage came from, mark out the truck bed on that "
                "camera's picture, and put the file through again."
            )
        if not self.bed_traced:
            return "Mark out the truck bed on this camera's picture and put the file through again."
        return "Check the marked-out bed on this camera and put the file through again."
