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

**That structural zero has since been fixed rather than only explained**, and this module
had to change with it. `CameraPipeline._derive_zones` now has a third mode: with no bed
traced and a detector that can never emit `vehicle`, the counting region is the whole frame,
so such a camera counts. It is a **guess** — the whole picture, which nobody measured — and
a guessed count presented as a measured one is this module's own failure wearing the
opposite sign. Hence state 6.

## The ruling

**A count of zero must never be indistinguishable from a count that could not be
attempted, and a count taken against a guessed region must never be indistinguishable
from one taken against a measured bed.** When an analysis finishes there are exactly seven
states, and it must say which:

1. **No counting region could exist.** Nothing was ever there for a sack to be inside of.
   Say so, and name the fix — the bed has to be traced for this camera. Necessarily a zero:
   `counting_fsm._step_track` only begins an entry when a sack is inside a non-degenerate
   zone, so a run with no region cannot commit a LOAD however many sacks it saw.

   Its precondition narrowed when the third mode arrived and it is still reachable, by
   three routes that are worth naming because "which runs does state 1 still hold?" is now
   a real question rather than "all of them": a camera whose detector CAN emit `vehicle`
   (`models/sack-detector-north-out-v1`, `{"0": "sack", "1": "vehicle"}`) on footage where
   no truck was ever tracked; a traced bed whose shape covers no area at this video's frame
   size (`_cause`'s third branch); and the same vehicle-capable camera with the truck thrown
   away by the watched part, which is state 5. What it no longer holds is the run this
   module was written about — the shipped sack-only detector with no traced bed — because
   that run now has a region and a count instead of a sentence about why it had neither.
2. **A region existed throughout and nothing crossed it.** A genuine zero, which is a real
   answer to a real question. Nothing is added — a warning on every zero is worth exactly
   as much as no warning at all.
3. **A region existed for part of the run.** The proportion is reported, because a count
   from a region that appeared late is a partial count of the file.
4. **A region existed throughout, and every sack was thrown away before it could reach
   it.** SAC-76. The fourth route, and the one that hides inside case 2: on a camera with
   a hand-traced bed, a loading zone drawn so that it misses that bed leaves the bed
   region present on every frame and the sack list empty on all of them, because the
   zone filter discards each sack before the bed is ever tested. Case 2 then holds its
   tongue — correctly, by its own rule — over a zero that was never a measurement. The
   only thing that separates the two is how much the zone threw away, which is why this
   state could not exist until `PipelineResult.frames_with_sacks_outside_zone` did.

   This is the one state whose sentence is not about something the operator drew or
   failed to draw: **both** shapes exist and they disagree. Named as such, and it can only
   ever turn silence into a sentence — cases 1 and 3 describe runs this state's own
   conditions exclude, so it never overwrites either. Guarded twice on purpose: it is
   checked last AND `bed_was_never_watched` refuses those runs itself. Moving it to the
   front of the chain changes no answer, which was verified by mutation rather than
   assumed — and the belt is there because the braces are one edit from being cut.

5. **No region was ever derived, and the truck the region would have come from was
   discarded by the watched part.** SAC-78, and the one state here that existed to correct
   a sentence rather than to break a silence. With no traced bed the counting region is
   *a detected vehicle's bbox ∩ the bed band* (FS-306), so the vehicle detection is the
   region's only source — and the zone filter discards a vehicle outside the watched part
   exactly as silently as it used to discard a sack. No vehicle survives, no region is
   derived, `region_never_existed` holds, and case 1 said **"no whole truck was ever in
   shot for the system to work it out on its own"** over footage where a truck was in
   shot, was detected, and was thrown away by the operator's own drawn shape. A silent
   zero makes somebody investigate; a confidently wrong explanation makes them
   investigate the wrong thing, with the authority of a system that appears to have
   diagnosed itself.

   What counts as "the truck the region would have come from" is not "a vehicle-ish box":
   it is a detection the **vehicle tracker itself** would have kept — its own class and
   its own activation confidence (`CameraPipeline._would_have_been_tracked_as_a_vehicle`).
   A box under that confidence would never have become a track and so never have derived
   a region, and counting it would fire this note on a camera where the truck was never
   trackable — blaming an operator's drawing for a detector limit.

   Unlike case 4, this state cannot be given its runs by where it sits in the chain: it
   shares `region_never_existed` with case 1, which is tested first. So the edit that
   decides between the two is **case 1's own condition**, `not truck_was_never_watched`,
   and dropping it hands every case-5 run back the sentence this ticket exists to remove —
   which is a named test failing, not a silence. Case 5 is still tested last, keeping the
   convention that a state added later cannot quietly take a load from one added earlier,
   and moving it to the front changes no answer.

6. **A region existed throughout, and it was a guess.** No bed was traced and the detector
   cannot ever emit the vehicle a region would be derived from, so
   `CameraPipeline._derive_zones` used the whole frame and counting happened against
   that. The only state here that is **not about a zero**: it is reported whatever the
   count is, because what it says is not "this could not be counted" but "this number was
   taken against the whole picture, which nobody measured".

   It is the state the fix to the structural zero created. Before it, a camera with no
   traced bed and a sack-only detector produced no region and got case 1's sentence, which
   was true. Now it produces a region and a count — and with no sixth state the same camera
   produces *silence*, which reads as case 2: a region that was there throughout and a
   count of whatever crossed it. That is the module's own founding failure with the sign
   reversed, a guess presented in the same words as a measurement.

   Its predicate is disjoint from all five above it rather than ordered against them:
   `region_provisional and not bed_traced and region_existed_throughout` excludes cases 1
   and 5 (both need `region_never_existed`), case 3 (which needs a region on some frames
   and not others) and case 4 (which needs `bed_traced`). So it is tested last by the same
   convention cases 4 and 5 follow, and its position changes no answer — that is a property
   of the predicate here, not of the chain.

   One sub-state is deliberately left with case 3's sentence rather than guarded against:
   a **provisional** region present on only part of a run would be reported as "the truck
   was only in shot for part of this video", which names a truck the provisional mode never
   involves. It needs the region to be non-degenerate on some frames and degenerate on
   others, and the provisional region is a function of the frame's size and a frozen
   calibration alone — so it takes a source that changes resolution mid-run against a
   pixel calibration scaled to the first size, which no source in this build does. Stated
   rather than guarded, because a guard for it would be unreachable and this repo treats an
   unreachable guard as a defect.

7. **A region existed throughout, and it was the whole of the watched part.** SAC-80. A bed
   IS marked out, and it covers 95% or more of the part of the picture the camera watches —
   so it barely narrows anything down, and a sack seen almost anywhere the camera watches is
   inside it. Like case 6 this is **not about a zero**: it is reported whatever the count is,
   because what it says is that the number is not a count against the truck bed.

   It exists because the state satisfies every check above it individually and therefore
   arrived in **silence** — which reads as case 2, a measured zero. `NO_TRUCK_BED` cannot fire
   because a bed is traced, `TRUCK_SEEN_PART_OF_THE_TIME` cannot fire because a marked-out bed
   is on every frame, `TRUCK_BED_GUESSED` is about having no bed, and `TRUCK_OUTSIDE_WATCHED_PART`
   needs no bed either. That is the founding failure of this module once more, reached this
   time through a field being FILLED IN rather than left blank.

   Its predicate is disjoint from four of the six above it and **not** from case 4: a narrow
   watched part with the bed marked out over it and every sack somewhere else in the picture
   satisfies both measurements at once. Case 4 keeps that run, and `the_bed_covers_the_watched_part`
   gives the reason — case 7's fix would send the operator to retrace the bed when the watched
   part is what is in the wrong place. That is the one place in this chain where the ORDER
   decides an answer, and it is asserted in both directions rather than described.

The state that matters most is **1 with sacks detected**: sacks in the picture on almost
every frame beside a region on none is a contradiction the system can see in its own
numbers. It is reported whatever the count is — a load that counted 2 of 9 because the
truck was only in shot at the end is the same fault, quieter, and that is case 3.

Case 1 keeps that wording wherever it is **true**. That used to include the case measured
on the owner's own mill footage — the shipped detector has no `vehicle` class at all, so
nothing was discarded and nothing could have been — and that run is now case 6 instead,
because it has a region and a count. What case 1 keeps is the vehicle-capable camera on
which no truck was tracked, and case 5 takes only the runs where the discard count says the
watched part is why; the two fixtures for them differ in that count and not in a question
asked.

## Wording

Mill-owner English, matching `frontend/src/components/Caveats.tsx` and `countSheet.ts`: the
operator's word for the thing is **the truck bed**. Not "zone", not "calibration", not
"region", and no requirement identifiers. Each message states what happened and then what
to do about it, and every sentence in it has to be true in its own state and in no other —
a note that is nearly right about a load is a note that sends somebody to look at the
wrong thing.

The loading zone has no operator word to borrow: this product has no screen that draws one
(`frontend/src/api/client.ts` removed `setCalibration` "with the screens that called
them"), so nobody at a mill has ever been shown a name for it. Case 4 therefore calls it
what it is — **the part of the picture this camera watches** — and, where it has to name
the pair, **the two shapes marked out on this camera**. That phrase carries the whole
difference between this state and cases 1 and 3, which each name one thing the operator
drew or did not draw.

Case 5 borrows the same phrase for the watched part and says the opposite thing about the
truck: **a truck was in shot, and it was outside the part of the picture this camera
watches**. Where case 1 tells the operator no truck was there, this one tells them one was
— which is the only difference between the two sentences that matters, and the reason the
state exists.

Case 6 has the opposite problem from case 4: the thing it is about has no operator name
because it is not a shape anybody drew. It calls the region **the whole picture** — which
is what `CameraPipeline._derive_zones` returns for it, `Box(0, 0, frame_w, frame_h)` — and
says what that costs in the only terms a mill can act on — a sack that never went onto the
truck can be counted the same as one that did — then names the same fix cases 1 and 3
name. What it must not do is apologise in the abstract: "less accurate" on its own is a
judgement about how good the counting is, which is the thing this product refuses to print
beside a number (`Caveats.tsx`). What it prints is what the region IS and what marking out
the bed changes.

Until 6 September 2026 (SAC-121) the sentence called the region "a wide strip of the
picture", a name chosen in PR #31 (`36253ae`, 24 August 2026), which built the region as
`interior_zone((0, 0, w, h), bed_band, bed_inset)` — the frame narrowed to the bed band,
and where `PROVISIONAL_BED_KEY = "frame-band"` got its value. PR #32 (`5a6332b`) widened it
to `Box(0, 0, frame_w, frame_h)` the same day — 13:13 and 14:42 +0530 by their commit
dates — and the words stayed. A strip of the picture reads as a part of it, and the region
is all of it — an understatement that matters here precisely because the sentence's job is
to say how a sack that never went onto the truck can be counted: the bigger the region, the
truer that is.

That "true in its own state" rule is also why there are two report classes and not one. The
same seven states arise on an **uploaded file** and on a **live load** (SAC-75), decided
from the same counters by the same code — but a file can be put through again and a truck
that has already been driven away cannot, and "this video" is not what an operator calls
the load that was at the bay ten minutes ago. So the *judgement* is inherited whole and the
handful of *words* that differ are class attributes: `RegionReport` speaks about a file,
`LiveLoadReport` about a load, and neither can reach a verdict the other would not.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

#: The note kinds written to `sessions.notes`. FIVE, not one, because they are different
#: facts about a load: the first is a fault to go and fix, the second is the scope of a
#: count that did happen, the third is two drawings that do not meet, the fourth is one
#: drawing that shut the truck out, the fifth is a count taken against a guess. A single
#: kind covering them would have to be named for one, and `NO_TRUCK_BED` on a load whose
#: message says the truck WAS in shot for half the video is the sort of nearly-true label
#: this whole change exists to stop shipping.
NOTE_NO_TRUCK_BED = "NO_TRUCK_BED"
NOTE_PART_OF_THE_VIDEO = "TRUCK_SEEN_PART_OF_THE_TIME"
#: SAC-76. The bed was marked out, and every sack was outside the part of the picture the
#: camera watches — so nothing ever reached the bed to be counted onto it. Its own kind
#: for the reason the second has its own kind: the sentence under it names neither a
#: missing bed nor a partial count, and filing it under either label would contradict its
#: own text.
NOTE_BED_NOT_WATCHED = "TRUCK_BED_NOT_WATCHED"
#: SAC-78. No bed was marked out, so the region had to come from a detected truck — and the
#: truck was outside the part of the picture the camera watches, so it was thrown away
#: before a region could be derived from it. Emphatically NOT `NO_TRUCK_BED`: that kind's
#: sentence says no truck was ever in shot, and this state is the one where one was. Two
#: states sharing a kind would put the load page's rendering of one over the facts of the
#: other, which is the nearly-true label in its purest form.
NOTE_TRUCK_NOT_WATCHED = "TRUCK_OUTSIDE_WATCHED_PART"
#: No bed was marked out and the detector on this camera has no `vehicle` class, so the
#: count was taken against the whole picture — a guess, and it counts. The only kind here
#: that sits under a count that HAPPENED rather than one that could not, which is exactly
#: why it may not borrow `NO_TRUCK_BED`: that kind's sentence says no sacks were counted,
#: and this one is written over loads where they were.
NOTE_BED_GUESSED = "TRUCK_BED_GUESSED"
#: SAC-80. A bed WAS marked out — over all but a sliver of the watched part, so the bed barely
#: narrows anything down. **Four of the five kinds above cannot reach this state and one can**,
#: stated precisely because the first draft of this comment claimed all five and then named
#: only four: `NO_TRUCK_BED` cannot fire because a bed is traced, `TRUCK_SEEN_PART_OF_THE_TIME`
#: cannot fire because a marked-out bed is on every frame, `TRUCK_BED_GUESSED` cannot fire
#: because that state is about having NO bed, and `TRUCK_OUTSIDE_WATCHED_PART` needs no bed
#: either. `TRUCK_BED_NOT_WATCHED` **can** co-hold — a narrow watched part with the bed traced
#: over it and every sack somewhere else satisfies both measurements at once — and keeps its
#: run by the order of the chain; `the_bed_covers_the_watched_part` says why that resolution is
#: the right one. Every check being individually satisfiable is what made a count on such a
#: camera arrive with no note at all — a silent count, which is the one outcome this module
#: exists to make impossible.
NOTE_BED_COVERS_WATCHED = "TRUCK_BED_COVERS_WATCHED_PART"
#: SAC-80, round 5, and it is the SEVENTH kind's own fix leaving the same hole one shape over.
#:
#: The seventh state is measured by `bed_covers_the_watched_area`, which answers `None` —
#: "unanswerable" — when the WATCHED part is not a usable shape: it meets itself, or its
#: corners enclose no area. Round 4 found that refusing to measure a self-meeting BED produced
#: a load with no note at all, and round 5's fix narrowed the refusal to the watched part. That
#: is correct arithmetic and it left the identical silence behind it: `None` makes
#: `the_bed_covers_the_watched_part` false, the six kinds above are each excluded by their own
#: predicate, and the load says **nothing**.
#:
#: And the count is not merely unexplained, it is wrong. `Calibration.contains` is an even-odd
#: ray cast, so on a watched part that meets itself the region really tested is the odd-winding
#: lobes — not the shape the operator drew — and on one enclosing no area it is a line, which no
#: sack's bottom-centre lands on, so **every detection is discarded and
#: the count is always zero**. A guaranteed zero with no sentence under it is the exact outcome
#: this module exists to make impossible.
#:
#: One kind for all three causes because the operator's fix is one thing — retrace the watched
#: part — and because `None` cannot tell them apart anyway. It needs `watched_traced` to
#: separate them from the fourth cause of `None`, which is benign: a camera with no watched
#: part drawn watches the whole frame on purpose.
NOTE_WATCHED_UNUSABLE = "WATCHED_PART_UNUSABLE"
#: All of them together, for anything that wants every note bearing on whether the count
#: could be taken — the load page's filter and the tests. A ninth kind added below
#: belongs here too, or it will be written to the record and rendered by nothing.
COUNT_COVERAGE_KINDS = frozenset(
    {
        NOTE_NO_TRUCK_BED,
        NOTE_PART_OF_THE_VIDEO,
        NOTE_BED_NOT_WATCHED,
        NOTE_TRUCK_NOT_WATCHED,
        NOTE_BED_GUESSED,
        NOTE_BED_COVERS_WATCHED,
        NOTE_WATCHED_UNUSABLE,
    }
)

#: SAC-76. How much of a run the loading zone has to throw away before the two drawn
#: shapes are called disagreeing. A sack passing outside the watched part on a handful of
#: frames is ordinary yard traffic and says nothing about where the bed is; a fifth of the
#: whole run discarded with not one sack ever surviving to be tested against the bed is
#: not a coincidence. It is also the whole reason an empty yard says nothing: no sack seen
#: is nothing discarded, and nothing discarded is below any share above zero. A second
#: `> 0` test beside this one was removed for being unkillable — with the share positive it
#: could never change an answer, and it hid a mutation of this constant to 0.0 from the one
#: fixture written to catch it (`test_an_empty_yard_is_not_reported_as_a_badly_drawn_one`).
DISCARDED_SHARE_THAT_MEANS_DISAGREEMENT = 0.2

#: SAC-78. How much of a run has to have had a trackable truck thrown away by the watched
#: part before the watched part — rather than the absence of a truck — is named as the
#: reason no region existed.
#:
#: **Its own constant and not the one above**, though the number is the same today, because
#: it answers a different question about a different object. The one above asks when small,
#: numerous, transient boxes discarded around the edge of a yard stop being traffic; this
#: asks when a single large box, present on most frames it is present at all, was plainly
#: parked outside the shape somebody drew. Sharing one constant would mean a later
#: measurement on either object silently retuned the other, and the two have no reason to
#: move together.
#:
#: Above zero for the same reason as its neighbour, and it is what keeps case 1's wording:
#: a run with no truck detected has thrown none away, which is below any positive share, so
#: the mill footage that has no `vehicle` class at all is still diagnosed as case 1.
#:
#: Said plainly, because it is a hole in the proof rather than a claim: **while the two hold
#: the same value, no test can tell which of them the state below reads.** Substituting one
#: for the other kills nothing, and that was verified by mutation rather than hoped. What is
#: pinned is that a constant of this name exists at this value, that both boundaries sit
#: where it puts them, and — separately and killably — which measured FIELD is compared
#: against it. Give the two different values and the substitution becomes killable; do it
#: because a measurement says so, never to close this gap.
VEHICLE_SHARE_THAT_MEANS_THE_TRUCK_WAS_SHUT_OUT = 0.2


def _plural(count: int) -> str:
    """`1,770` — grouped, because these run to four digits and get read off a screen."""
    return f"{count:,}"


@dataclass(frozen=True)
class RegionReport:
    """What one finished analysis can say about whether counting was possible at all.

    Every field is a measurement, not an opinion: `frames_with_region`,
    `frames_with_sacks`, `frames_with_sacks_thrown_away` and
    `frames_with_truck_thrown_away` are counted by `CameraPipeline._process` frame by
    frame, and `bed_traced`/`camera_named` are read off the upload row and the camera it
    names. The decision and the wording are both derived here so that there is one place
    where "this zero is unexplained" is defined, and one place where it is put into words.

    No field has a default. A missing measurement would default to a number that reads as
    "nothing to report", so a caller that forgot one would be given silence — which is the
    fault this module exists to end, one layer further out. Better a TypeError naming the
    field it wants.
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
    #: silent zero of its own (a region existed, so this reports nothing); it is case 4
    #: below, and the field under this one is the measurement it was waiting for.
    frames_with_sacks: int
    #: SAC-76. Frames on which a sack was in the picture and the loading-zone filter threw
    #: it away before the tracker — and so the bed test — could see it
    #: (`PipelineResult.frames_with_sacks_outside_zone`). The measurement that makes case 4
    #: distinguishable from case 2: on a genuine zero over an overlapping zone and bed this
    #: is 0 while `frames_with_sacks` is full, and on the misconfiguration the two swap
    #: places. On the same denominator as everything else here, `frames_analysed`.
    frames_with_sacks_thrown_away: int
    #: SAC-78. Frames on which a detection the **vehicle tracker would have kept** was in
    #: the picture and the loading-zone filter threw it away
    #: (`PipelineResult.frames_with_vehicle_outside_zone`). The measurement that separates
    #: case 5 from case 1: with no traced bed the region can only come from a detected
    #: vehicle, so on the misconfiguration this is full while `frames_with_region` is 0,
    #: and on genuinely truckless footage — the owner's own mill video, whose detector has
    #: no `vehicle` class at all — it is 0 while `frames_with_region` is also 0. Those two
    #: runs are told apart by this number and by nothing else, which is why it is required
    #: rather than defaulted: a caller that forgot it would hand every case-5 run case 1's
    #: sentence, and case 1's sentence about that run is false.
    frames_with_truck_thrown_away: int
    #: Whether the camera this footage was attributed to has a hand-traced truck bed.
    bed_traced: bool
    #: SAC-80 round 5. Whether a WATCHED part was drawn at all — three or more corners in
    #: `Calibration.loading_zone`.
    #:
    #: It exists to split the two meanings of `bed_covers_watched is None`, which are opposite
    #: in what they ask of an operator. With no watched part drawn the camera watches the whole
    #: frame deliberately, the coverage question is meaningless, and silence is right. With one
    #: drawn that cannot be measured — it meets itself, or encloses no area at all — the
    #: region really being counted in is not the shape on the screen, and saying nothing is the
    #: silent count this module exists to end.
    #:
    #: Required rather than defaulted, like every field here: defaulting it to True would put
    #: every camera with no watched part into the new state and hand them all a note about a
    #: shape they never drew; defaulting it to False would restore exactly the silence this
    #: field was added to remove, and no test would notice.
    watched_traced: bool
    #: Whether the upload named a camera at all. False changes the fix, not the fault:
    #: with no camera named there is no stored bed to use and none to draw on either.
    camera_named: bool
    #: Whether whatever region existed was the PROVISIONAL one — the whole frame, used when
    #: no bed was traced and the detector cannot ever emit the `vehicle` FS-306 would derive
    #: a region from (`CameraPipeline.uses_provisional_region`).
    #:
    #: A capability of the run and not a per-frame count, which is why it is a bool where
    #: its five neighbours are integers: the mode is chosen from a frozen calibration and a
    #: loaded model's class map, so it cannot change between two frames of one run. That is
    #: itself deliberate — see `CameraPipeline._detector_can_emit_vehicle` for why a
    #: per-frame choice would double-count.
    #:
    #: Required, and with the same reasoning as `frames_with_truck_thrown_away`: False is
    #: the value that reads as "nothing to report", so a caller that forgot it would have
    #: every guessed count reported as a measured one — case 6 collapsing into case 2's
    #: silence, which is the founding failure of this module with its sign reversed.
    #:
    #: It is NOT the same question as `not bed_traced`. A camera with a vehicle-capable
    #: detector and no traced bed counts against a region derived from a truck the model
    #: actually found; that is FS-306 working as specified and it gets no note. This says
    #: the region came from nothing anybody or anything measured.
    region_provisional: bool
    #: SAC-80. What share of the WATCHED part the marked-out bed covers, or None when the
    #: question is unanswerable — no bed, no watched part, or a watched part of no area.
    #: `Calibration.bed_covers_watched_share`, read off the calibration this run actually
    #: counted with, so a bed retraced mid-run cannot change what is said about the run.
    #:
    #: None rather than 0.0 for "no bed", for the reason the shared helper gives: a camera
    #: with no bed is `NO_TRUCK_BED`, a different state with its own sentence, and a number
    #: here would let this case treat an absent bed as a small one and take that load.
    #:
    #: Required, like its eight neighbours, and here the "nothing to report" default would be
    #: None — which is exactly the silence SAC-80 is about. A caller that forgot it would
    #: reintroduce the defect while every test that does pass it went on passing.
    bed_covers_watched: float | None

    # ── The words that are not the same for a live load ────────────────────────
    #
    # SAC-75. Deliberately class attributes and NOT fields: a field would put the choice
    # of words in every caller's argument list, where the two that matter (`uploads.py`
    # and the live worker) would each be free to pick either — and a live load told to
    # "put the file through again" names a screen that holds no such file. As attributes,
    # the choice is the class, `LiveLoadReport` overrides exactly these seven, and the case
    # analysis below is inherited whole so the two cannot come to different verdicts.
    #
    # Unannotated on purpose: an annotation would make each of them a dataclass field.

    #: What was analysed, in the operator's word for it.
    SUBJECT = "video"
    #: The thing a partial count does not cover the whole of.
    WHOLE = "file"
    #: What the contradiction rules OUT, having ruled the truck bed in.
    NOT_ABOUT = "the video"
    #: Whose picture a bed that covers nothing was measured against.
    PICTURE = "this video's picture"
    #: What to do once the bed has been marked out.
    AFTER_MARKING = "and put the file through again."
    #: What to do once a bed that covers nothing has been looked at.
    AFTER_CHECKING = "and put the file through again."
    #: The fix for cases 6 AND 7 — the two whose reward is a BETTER count rather than a count
    #: at all, because both are written over a load that produced a total. Its own attribute
    #: and not `AFTER_MARKING` because that sentence answers a different question on the live
    #: path ("so the next load can be counted") and these loads were counted.
    FOR_ACCURACY = "and put the file through again for a count taken against the bed itself."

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
    def region_existed_throughout(self) -> bool:
        """Case 2's shape: something to count onto on every frame the run analysed.

        Stated as its own property rather than left implicit in the order the cases are
        tested, so that case 4 asserts the fact it depends on instead of inheriting it
        from its position in a chain.
        """
        return self.frames_analysed > 0 and self.frames_with_region == self.frames_analysed

    @property
    def sacks_were_seen(self) -> bool:
        return self.frames_with_sacks > 0

    @property
    def bed_was_never_watched(self) -> bool:
        """Case 4. The bed was drawn, the watched part was drawn, and they do not meet.

        Four conditions, and each one is load-bearing:

        * `bed_traced` — the sentence names the marked-out bed, so this state may only be
          reached on a camera that has one. Without it the run is case 1, whose own
          sentence is about a bed nobody drew.
        * `region_existed_throughout` — anything less is case 1 or case 3, which are
          already reported and are not this.
        * `frames_with_sacks == 0` — not one sack survived the filter, so the bed was
          never once tested against a sack. A run where sacks DID reach the bed and simply
          never settled on it is a genuine zero and must stay silent, however much the
          zone threw away elsewhere in the yard.
        * a substantial share thrown away — see the constant. This is also what keeps an
          empty yard silent: nothing seen is nothing discarded, and the share of a run
          that discarded nothing is below any threshold worth having.

        `region_existed_throughout` is pinned on THIS property by its own tests, not only
        through the verdict: the verdict tries cases 1 and 3 first, so dropping that clause
        changes no note anybody reads and a suite that only asked for the note would not
        notice. The other three clauses each change a note, and the tests for them go
        through the verdict as an operator would.
        """
        return (
            self.bed_traced
            and self.region_existed_throughout
            and self.frames_with_sacks == 0
            and self.frames_with_sacks_thrown_away
            >= self.frames_analysed * DISCARDED_SHARE_THAT_MEANS_DISAGREEMENT
        )

    @property
    def truck_was_never_watched(self) -> bool:
        """Case 5. No bed was drawn, and the watched part shut out the truck the region
        would have been derived from.

        Three conditions, and each one is load-bearing:

        * `not bed_traced` — with a bed drawn, `_derive_zones` returns it on every frame
          whatever the detector saw, so a discarded truck costs the run nothing and a
          sentence blaming it would be false. A traced bed that still yielded no region is
          case 1's third cause (a bed covering no area), and case 4 is the state for a
          traced bed the watched part misses.
        * `region_never_existed` — a region on any frame means a truck did survive the
          filter, so the watched part is not shutting the truck out. Anything less than
          "never" is case 3, which is already reported and is not this.
        * a substantial share of the run with a trackable truck thrown away — see
          `VEHICLE_SHARE_THAT_MEANS_THE_TRUCK_WAS_SHUT_OUT`. This is the clause that keeps
          case 1's wording where it is true: footage with no truck detected at all has
          thrown none away, and zero is below any positive share.

        Both of the first two clauses are pinned on THIS property by their own tests as
        well as through the verdict. `region_never_existed` is shared with case 1, so the
        verdict alone cannot tell whether this state or the order of the chain refused a
        run — and a clause that changes no note anybody reads is a clause a suite that only
        asks for notes will not defend.
        """
        return (
            not self.bed_traced
            and self.region_never_existed
            and self.frames_with_truck_thrown_away
            >= self.frames_analysed * VEHICLE_SHARE_THAT_MEANS_THE_TRUCK_WAS_SHUT_OUT
        )

    @property
    def the_bed_was_guessed(self) -> bool:
        """Case 6. Counting happened, against the whole picture.

        Three conditions, and each one is load-bearing:

        * `region_provisional` — the run's own statement that this is the mode it used. It
          is the only clause that distinguishes this from FS-306 working as designed: a
          camera with a vehicle-capable detector and no traced bed also has
          `not bed_traced` and a region throughout, and its region came from a truck the
          model found. Telling that operator their count was a guess would be false.
        * `not bed_traced` — a run cannot be provisional AND have a traced bed; the
          pipeline tests the traced bed first and returns it. Asserted anyway rather than
          left implied, because this class is a plain dataclass that any caller can fill
          in, and the sentence under this state opens by saying no bed has been marked out.
          A note saying that on a camera whose bed IS marked out sends its operator to draw
          a shape they have already drawn — case 1's `_cause` exists for exactly that
          hazard.
        * `region_existed_throughout` — the sentence says sacks *were counted against* the
          whole picture, so there has to have been a region on the frames. `_derive_zones`
          builds the provisional region from the decoded frame's own size, so it never
          produces a provisional run with no region — but this is a plain dataclass any
          caller can fill in, and a report saying so is case 1, whose sentence — no bed
          marked out, nothing for a sack to be counted onto — is true of it.

        Disjoint from every state above it rather than ordered after them: cases 1 and 5
        need `region_never_existed`, case 3 needs a region on some frames and not others,
        and case 4 needs `bed_traced`. So the position of this state in `_verdict` changes
        no answer, and that is a property of these three clauses — remove the third and it
        starts taking case 1's and case 5's runs.
        """
        return self.region_provisional and not self.bed_traced and self.region_existed_throughout

    @property
    def the_bed_covers_the_watched_part(self) -> bool:
        """Case 7 (SAC-80). A bed WAS marked out — over the whole of the watched part.

        Three clauses, and each one is load-bearing:

        * `bed_covers_watched is not None` and at or above the shared threshold — the
          measurement, and the same constant the API refuses a write on. A camera cannot be
          refused a shape on Tuesday and told nothing about the identical stored shape on
          Wednesday.
        * `bed_traced` — a second lock on the same fact. The measurement is `None` without a
          bed, so this clause changes no answer today; it is here because a future reader
          asking "can this state be reached with no bed?" gets the answer from the predicate
          rather than from the helper two modules away.
        * `region_existed_throughout` — states the fact the sentence rests on rather than
          inheriting it from a position in a chain, exactly as case 4 does. A marked-out bed
          is the region on every frame (`CameraPipeline._derive_zones`), so a run whose
          region came and went is not this state whatever its calibration says.

        **Disjoint from four of the six states above it** by predicate, so those four cannot
        be reached from here whatever the order of the chain:

        * cases 1 and 5 need `region_never_existed`, and this needs the opposite;
        * case 3 needs a region on some frames and not others, likewise;
        * case 6 needs `not bed_traced`, and this needs a bed.

        **Case 4 is the exception, and it is separated by ORDER — deliberately.** Both can
        hold at once, on a real camera and not only on a hand-built dataclass: a NARROW
        watched part with the bed traced identically over it, and the sacks somewhere else in
        the picture. Then the bed covers 100% of the watched part *and* every sack was thrown
        away before reaching it. Case 4 keeps that run, and should:

        * its measurement is the bigger and more actionable finding — a count of frames on
          which a sack was seen and discarded, against a ratio of two areas;
        * the run genuinely is a run where nothing ever reached the bed, which is what case
          4's sentence says, and that sentence remains true;
        * case 7's own fix — "mark the bed out around the truck bed itself" — is the wrong
          first move there. The watched part is what is in the wrong place.

        So case 4's sentence is incomplete on that camera rather than false, which is the
        right way round: an operator who widens the watched part on case 4's advice will then
        be told about the bed by this case on the next load, whereas one sent to retrace the
        bed first would find the sacks still outside the watched part and nothing new said.

        `test_unexplained_zero.py` pins both halves: the four that are unreachable stay
        unreachable with the branch moved to the FRONT of the chain, and case 4 is asserted to
        keep its run — so this docstring's one exception is a test and not a claim.
        """
        from app.vision.calibration_store import BED_COVERS_WATCHED_AREA_RATIO

        if self.bed_covers_watched is None or not self.bed_traced:
            return False
        return (
            self.bed_covers_watched >= BED_COVERS_WATCHED_AREA_RATIO
            and self.region_existed_throughout
        )

    @property
    def the_watched_part_cannot_be_measured(self) -> bool:
        """A watched part WAS drawn and is not a usable shape (SAC-80, round 5).

        The other half of `the_bed_covers_the_watched_part`. That one asks how much of the
        watched part the counting box covers; this one fires when the question has no answer
        at all — `bed_covers_the_watched_area` returned `None` with both shapes present.

        **Three of the four causes of `None` are faults and one is not**, which is the whole
        reason `watched_traced` exists:

        * the watched part meets itself                     — fault
        * its corners enclose no area                       — fault
        * **no watched part was drawn at all**              — NOT a fault: the camera watches
          the whole frame on purpose, and a note here would be about a shape that was never
          drawn.

        A fourth cause — fewer than three corners stored — is listed by
        `bed_covers_the_watched_area` and cannot reach here: `watched_traced` is itself
        `len(loading_zone) >= MIN_ZONE_POINTS`, and `Calibration.validate()` raises on a one-
        or two-vertex polygon before a pipeline ever runs. Two reachable causes, and the
        sentence below names exactly those two.

        **Six of the seven earlier states are ruled out by the clauses above; case 4 co-holds
        and is kept by the order of the chain.** That is not what the first two drafts of this
        docstring said, and how the truth was arrived at is worth keeping:

        * Draft one claimed `bed_traced` alone kept this away from cases 1, 5 and 6. False for
          case 1, whose third `_cause()` branch is a bed that covers nothing.
        * Draft two named a hand-listed five and was contradicted by case 3 on the first run.
        * Only then did `region_existed_throughout` — the clause case 7 has for the same
          reason — turn out to close cases 1, 3 and 5 at once.
        * And a search over the field space, once it was no longer vacuous, found case 4 still
          co-holding: a watched part that shuts every sack out is still a watched part, and it
          can be an unmeasurable one.

        Case 4 keeping that run is the right resolution and case 7's own docstring says why: an
        operator who widens the watched part on case 4's advice is told about this state on the
        next load, whereas the reverse order strands them. The branch sits LAST, so every load
        reaching it was given silence before this state existed and none can lose a note.

        `test_unexplained_zero.py` measures all of it —
        `test_only_case_four_overlaps_it_over_the_whole_field_space` enumerates 432 field
        combinations rather than naming states, because a hand-written list of "the ones that
        cannot reach it" is exactly what was wrong twice.
        """
        return (
            self.bed_traced
            and self.watched_traced
            and self.bed_covers_watched is None
            # `region_existed_throughout`, exactly as case 7 requires it, and added because
            # the counterfactual test found case 3 co-holding without it. It costs nothing
            # real: a traced bed with a usable box IS the region on every frame, so the only
            # way a bed-traced run is partial is a degenerate box — and that is
            # `region_never_existed`, which case 1 answers with the more immediate fact.
            and self.region_existed_throughout
        )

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

        Case 4 is tested AFTER the two states that describe a different run, so that
        cases 1 and 3 keep every load they had before this state existed. Its predicate
        refuses those runs on its own as well, so the order here is the second lock rather
        than the only one.

        Case 5 is the only state here that takes runs case 1 used to have, because the two
        share `region_never_existed` and are separated by nothing but whether the truck was
        thrown away. So it is **case 1's own condition** that gives case 5 its runs, not the
        order of the chain: `not self.truck_was_never_watched` there is the single edit that
        decides between the two, and it fails a test the moment it is dropped. Case 5 is
        then tested last like case 4, which keeps the convention that a state added later
        cannot quietly take a load from one added earlier — and, as with case 4, moving it
        to the front changes no answer.

        Case 1 losing those runs is not a general state yielding to a specific one. Its
        sentence on a case-5 run is not vaguer than case 5's, it is false: it says no truck
        was ever in shot about footage in which one was detected and discarded.
        """
        if self.region_never_existed and not self.truck_was_never_watched:
            parts = [
                f"No sacks were counted on this {self.SUBJECT}: {self._cause()}, so "
                "there was nowhere for a sack to be counted onto.",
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
                f"The truck was only in shot for part of this {self.SUBJECT} — "
                f"{_plural(self.frames_with_region)} of the "
                f"{_plural(self.frames_analysed)} frames looked at — so this is a count of "
                f"that part and not of the whole {self.WHOLE}.",
            )
        if self.bed_was_never_watched:
            # Same three parts in the same order as case 1 — what happened, the numbers,
            # what to do — and written out rather than assembled from `_cause`/`_fix`,
            # because none of it varies: there is exactly one way for two drawn shapes to
            # miss each other. "Two shapes marked out on this camera" is the whole point
            # of the sentence and the one thing the other four never say; the fix is a
            # "check that", not a "do this", because what is measured is that every sack
            # fell outside the watched part, and the bed sitting outside it is the
            # explanation the operator has to confirm on their own picture.
            return (
                NOTE_BED_NOT_WATCHED,
                f"No sacks were counted on this {self.SUBJECT}: every sack seen was "
                "outside the part of the picture this camera watches, so none of them "
                "could be counted onto "
                "the truck bed marked out for this camera. Sacks were in the picture and "
                f"outside the watched part on {_plural(self.frames_with_sacks_thrown_away)} "
                f"of the {_plural(self.frames_analysed)} frames looked at, so this count of "
                "nothing is about the two shapes marked out on this camera and not about "
                f"{self.NOT_ABOUT}. Check that the part of the picture being watched takes "
                f"in the whole truck bed, {self.AFTER_CHECKING}",
            )
        if self.truck_was_never_watched:
            # SAC-78. The three parts of case 1 in the same order — what happened, the
            # numbers, what to do — saying the OPPOSITE thing about the truck, and written
            # out rather than assembled from `_cause`/`_fix` because nothing in it varies:
            # there is one way for a watched part to shut a truck out and the fix is the
            # same "check that" on every camera it happens on.
            #
            # "A truck WAS in shot" is the whole point of the sentence and the exact claim
            # case 1 makes the other way round. The fix names the whole TRUCK and not the
            # truck bed, which is what tells this sentence from case 4's: with no bed marked
            # out the region is derived from the truck itself (FS-306), so a watched part
            # taking in only part of the truck is the same fault as one missing it entirely.
            return (
                NOTE_TRUCK_NOT_WATCHED,
                f"No sacks were counted on this {self.SUBJECT}: a truck was in shot but "
                "outside the part of the picture this camera watches, so the system could "
                "not work out where its truck bed was and there was nowhere for a sack to "
                "be counted onto. A truck was in the picture and outside the watched part "
                f"on {_plural(self.frames_with_truck_thrown_away)} of the "
                f"{_plural(self.frames_analysed)} frames looked at, so this count of "
                "nothing is about the part of the picture this camera watches and not "
                f"about {self.NOT_ABOUT}. Check that the part of the picture being watched "
                f"takes in the whole truck, {self.AFTER_CHECKING}",
            )
        if self.the_bed_was_guessed:
            # The three parts of case 1 in the same order — what happened, what it costs,
            # what to do — over a count that HAPPENED. That is the difference this sentence
            # has to carry and the reason it cannot borrow any of the four above: all of
            # them open "No sacks were counted", and this one is written over loads whose
            # total is not nought.
            #
            # The middle part is a MECHANISM and not a verdict on the number, which is the
            # register `Caveats.tsx` requires of everything printed beside a total: "less
            # accurate" is a judgement about how good the counting is, while "a sack that
            # never went onto the truck can be counted the same as one that did" is a fact
            # about what was watched, and the second is the one a mill can act on.
            #
            # Tested last by the convention cases 4 and 5 set, and — unlike case 5 — it
            # takes no run from any state above it: `the_bed_was_guessed` is disjoint from
            # all five, so moving it to the front changes no answer.
            parts = [
                f"The sacks on this {self.SUBJECT} were counted against the whole picture and "
                f"not against the truck bed: {self._guessed_cause()}.",
                "A sack that never went onto the truck can be counted the same as one that did.",
                self._guessed_fix(),
            ]
            return (NOTE_BED_GUESSED, " ".join(parts))
        if self.the_bed_covers_the_watched_part:
            # SAC-80. Three parts in the order the other six use — what happened, what it
            # costs, what to do — and, like case 6, written over a count that may not be
            # nought. That is the reason it cannot borrow a word from cases 1, 4 or 5: all
            # three open "No sacks were counted", and this state says nothing about the
            # total either way. It says the total is not about the truck bed.
            #
            # The middle part is a MECHANISM and a LOSS, not a verdict on the number. The
            # loss is the part no other note here has to state: the other five say a count
            # could not be taken and why, and this one says the diagnosis itself is gone —
            # every check that would have explained a count of nothing on this camera
            # compares the bed against the watched part, and on this camera there is next to
            # nothing between them. An operator who reads only that the shapes nearly match
            # would retrace and move on without learning that the silence they may have been
            # living with was this, which is the whole of SAC-80.
            #
            # This comment said "on this camera they are one shape" while the sentence under
            # it was being reworded to stop saying exactly that — an explanation drifting from
            # the thing it explains, which is the same defect one layer in.
            #
            # The percentage is printed. A sentence that said "covers the whole watched
            # part" about a bed measuring 96% would be the nearly-true label this module
            # refuses, and the figure is also what an operator checks their retrace against.
            # Bound rather than read twice: the predicate guarantees it is not None, and
            # `mypy` cannot see that through an attribute access (`mypy app` is a CI step).
            covers = self.bed_covers_watched
            assert covers is not None  # noqa: S101 - guaranteed by the predicate above
            parts = [
                f"The box the counting happens inside covers {covers * 100:.0f}% of the "
                "part of the picture this camera watches, so it barely narrows anything "
                "down. (Counting happens inside the box around the marked-out bed, not "
                "inside its outline, so a bed that is not a rectangle has a bigger box "
                "than shape.)",
                f"A sack seen almost anywhere in the watched part is inside that box, so the "
                f"count on this {self.SUBJECT} is not a count against the truck bed — and "
                "neither is a count of nothing: every check that would explain one compares "
                "the bed against the watched part, and here there is next to nothing between "
                "them.",
                f"Mark the bed out around the truck bed itself {self.FOR_ACCURACY}",
            ]
            return (NOTE_BED_COVERS_WATCHED, " ".join(parts))
        if self.the_watched_part_cannot_be_measured:
            # LAST, and that placement is the whole safety argument for adding a case at all:
            # every load reaching this line was given silence before this state existed, so
            # nothing that had a note can lose or change one. The predicate rules out six of
            # the seven on its own; case 4 overlaps and is held off by this order alone, and
            # `test_unexplained_zero.py` searches the field space for exactly which is which
            # rather than taking the predicate's word for it.
            #
            # No percentage, because there is no percentage: the measurement is exactly what
            # could not be taken. Naming a number here — "covers 0%" — would be this project's
            # own defect, a figure printed under a rule that did not produce it.
            return (
                NOTE_WATCHED_UNUSABLE,
                f"The part of the picture this camera watches is not a shape that can be "
                f"measured, so nothing about the count on this {self.SUBJECT} could be "
                "checked against the truck bed. Its outline either meets itself or encloses "
                "no area at all. What the camera really counted inside is not the shape "
                "anybody drew — and where it encloses no area, nothing could be inside it "
                f"at all, which makes a count of zero certain rather than measured. Retrace "
                f"the watched part on the camera's own screen {self.FOR_ACCURACY}",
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
        return f"the truck bed marked out for this camera covers nothing on {self.PICTURE}"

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
            f"about the truck bed and not about {self.NOT_ABOUT}."
        )

    def _fix(self) -> str:
        """What to do, in the same order as the cause it answers."""
        if not self.camera_named:
            return (
                "Say which camera this footage came from, mark out the truck bed on that "
                "camera's picture, and put the file through again."
            )
        if not self.bed_traced:
            return f"Mark out the truck bed on this camera's picture {self.AFTER_MARKING}"
        return f"Check the marked-out bed on this camera {self.AFTER_CHECKING}"

    # ── The two parts of the case-6 sentence that vary ─────────────────────────

    def _guessed_cause(self) -> str:
        """Why the whole picture was used. Two states, and case 1's pair minus the third.

        The same fork as `_cause`, one branch shorter: a bed that IS marked out cannot
        reach case 6 at all — `the_bed_was_guessed` requires `not bed_traced` — so there is
        no third branch to write and none is left as a dead one.

        Both branches say the system could not work the bed out on its own, and that claim
        is about the CAMERA rather than about this footage: case 6 is only reached when the
        detector running here has no `vehicle` class, so no video from this camera would
        have produced a truck to derive a bed from. Case 1's "no whole truck was ever in
        shot" is the same shape of sentence about one run, and saying it here would invite
        the operator to try a clip with a truck in it, which would change nothing.
        """
        # Shared by both branches and deliberately without "on this camera": the second
        # branch is the one where no camera was named, and "on this camera" there names a
        # camera the sentence has just said nothing identified.
        cannot_work_it_out = (
            "and the system cannot recognise the truck itself to work out where the bed is"
        )
        if not self.camera_named:
            return (
                f"this {self.WHOLE} was not attributed to a camera, so nothing said which "
                f"part of the picture is the truck bed, {cannot_work_it_out}"
            )
        return f"no truck bed has been marked out for this camera, {cannot_work_it_out}"

    def _guessed_fix(self) -> str:
        """What to do. The same two branches as `_fix`, ending in `FOR_ACCURACY`.

        Not `_fix` itself: its `not bed_traced` branch ends in `AFTER_MARKING`, whose live
        wording is "so the next load can be counted" — and this load WAS counted. The
        difference between "so it can be counted" and "so it is counted against the bed"
        is the whole of what case 6 says, so the two fixes cannot share a tail.
        """
        if not self.camera_named:
            return (
                "Say which camera this footage came from, mark out the truck bed on that "
                f"camera's picture, {self.FOR_ACCURACY}"
            )
        return f"Mark out the truck bed on this camera's picture {self.FOR_ACCURACY}"


@dataclass(frozen=True)
class LiveLoadReport(RegionReport):
    """The same seven states, said about a **live load** instead of an uploaded file.

    SAC-75. `80d68cd` gave an uploaded video a sentence explaining its zero and left the
    live path silent, and the live path is the one a mill meets first: somebody connects a
    bed-mounted camera, before anybody has told them a bed has to be traced, and the first
    real truck of the day closes at 0 with a green dot and nothing said.

    **It overrides words, never judgement.** Every property and method that decides
    anything — `region_never_existed`, `region_was_partial`, `the_bed_was_guessed`,
    `_verdict`, the three parts of case 1's sentence and the two of case 6's — is
    inherited unchanged, so a state that speaks on an upload
    speaks here and a genuine zero stays silent on both. A subclass that overrode
    `_verdict` would be the second copy of the decision this module exists to prevent, and
    a note kind is *not* overridden either: the load page matches on the same literals
    whichever path wrote them.

    What differs is what is true. There is no file to put through again — the truck has
    gone — so the fix names the next load; and the count is a load's, not a video's.

    `camera_named` is always True on this path and there is no branch for False: a live
    load is opened by a camera worker for one camera, so the state "no camera was named"
    cannot arise. Passing False here would produce a sentence telling somebody to say
    which camera a live feed came from.
    """

    SUBJECT = "load"
    WHOLE = "load"
    #: Not "the video": there is none to be about. What the contradiction rules out on a
    #: live load is the camera's view of the bay — sacks were plainly in it, so a count of
    #: nothing is about the bed that was never marked out and not about what was seen.
    NOT_ABOUT = "what the camera saw"
    PICTURE = "this camera's picture"
    #: The load is over and cannot be recounted; what marking the bed out buys is the next
    #: one. Saying "put the file through again" here would send an operator looking for an
    #: upload of a live truck.
    AFTER_MARKING = "so the next load can be counted."
    AFTER_CHECKING = "before the next load."
    #: Case 6's reward, said about the next load rather than about this one. "can be
    #: counted" would be false here in a way that matters: this load WAS counted, against
    #: the whole picture, and an operator told the count needs the bed marked out before it
    #: can happen at all would go looking for a total that is already on their screen.
    FOR_ACCURACY = "so the next load is counted against the bed itself."
