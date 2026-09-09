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
from one taken against a measured bed.** When an analysis finishes there are exactly eight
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
   gives the reason — case 7's fix would point the operator at the bed when the watched
   part is what is in the wrong place. That is the one place in this chain where the ORDER
   decides an answer, and it is asserted in both directions rather than described.

8. **A watched part was marked out and it is not a shape that can be measured.** SAC-80,
   round 5, and the other half of state 7: that one asks what share of the watched part the
   counting box covers, this one fires when the question has no answer — the outline meets
   itself, or its corners enclose no area. A count of nothing is then CERTAIN rather than
   measured, because nothing can be inside a shape with no inside, and every check that
   would have explained the zero measures the bed against the watched part. It is tested
   LAST, which is the whole safety argument for adding it: every load reaching that line
   was given silence before the state existed, so none could lose or change a note. State 4
   co-holds and keeps its runs by that order; `the_watched_part_cannot_be_measured` records
   how the six that cannot reach it were established, which was by enumerating the field
   space after two hand-written lists had each been contradicted.

9. **Sacks were seen and the watched part threw them away.** SAC-160, and the one state
   here that is not about a counting region at all — which is why it is the only one that
   survives on a line camera without a bed. `CameraPipeline.contains()` discards a
   detection outside the watched part before `counting_engine_for` picks an engine, so the
   loss happens upstream of both engines and the shape that caused it is the watched part
   rather than the bed. It needs no traced bed, mentions none, and reports a LOSS and never
   a zero: it fires at a fifth of the run's frames, so a load that counted five is not a
   load that counted nothing. It is tested LAST, after state 8, for the same safety
   argument state 8 was added on — every load reaching that line was given silence before
   this state existed, so none can lose or change a note it already had. Disjointness was
   established by enumerating the field space rather than by a hand-written list of the
   states that cannot reach it, because two such lists in this file have each been
   contradicted.

**All nine states are about a counting REGION except the ninth, and four are declined on a
camera that counts on a LINE.** `counting_engine_for` hands such a camera a `LineCrossingCounter`,
whose `step` never reads `frame.vehicles` — so the region decided nothing about the total,
while states 1, 3, 5 and 6 each say it decided everything: "there was nowhere for a sack to
be counted onto", "a count of that part and not of the whole file", "counted against the
whole picture". `RegionReport.counts_on_a_line` declines those four. State 2 is silence and
needs no decision — a genuine zero on a line camera is a genuine zero.

**States 4, 7 and 8 keep every load they had, and for TWO different reasons, not one.** An
earlier version of this paragraph gave the upstream-fault reason for all three, which case
7's own docstring withdraws:

* **States 4 and 8 are upstream faults.** `contains()` throws a detection outside the watched
  part away on every frame, so `LineCrossingCounter.step` only ever sees the survivors — and
  a watched part that shuts every sack out, or that cannot be measured, produces the same
  certain zero whichever engine would have counted.
* **State 7 is not.** Two of its four clauses are FALSE on a line camera — the coverage
  percentage, and "counting happens inside the box around the marked-out bed". What keeps it
  safe to fire is that its FIX is curative either way: saving the line clears the bed, which
  is this state's own precondition. `the_bed_covers_the_watched_part` sets that out.

Only their wording drifts, and that is SAC-158.

That clause belongs in these predicates and nowhere else. Round 2 of SAC-157 put it on
`CameraPipeline.uses_provisional_region` instead — one property, three consumers, and the
third of them BUILDS the counting region — which left every line camera with no region at
all: the note got worse rather than going away (`TRUCK_BED_GUESSED`, filtered off the load
page, became `NO_TRUCK_BED`, which is rendered under the figure), FS-404 adoption died so a
pre-loaded sack carried off made the net NEGATIVE, and `sessions.preexisting_sacks` stopped
being set — which is worse than it sounds, because that column defaults False and its readers
test `is False` to BUY the line-placement verdict, so the load reads as "arrived empty" and
gets a backwards-line verdict ASSERTED rather than merely losing a badge.

The test that separates the two placements — ask every consumer of the predicate
whether it wants the same answer for a line camera — is written out at `counts_on_a_line`.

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
same nine states arise on an **uploaded file** and on a **live load** (SAC-75), decided
from the same counters by the same code — but a file can be put through again and a truck
that has already been driven away cannot, and "this video" is not what an operator calls
the load that was at the bay ten minutes ago. So the *judgement* is inherited whole and the
handful of *words* that differ are class attributes: `RegionReport` speaks about a file,
`LiveLoadReport` about a load, and neither can reach a verdict the other would not.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

#: The note kinds written to `sessions.notes`. EIGHT, not one, because they are different
#: facts about a load: the first is a fault to go and fix, the second is the scope of a
#: count that did happen, the third is two drawings that do not meet, the fourth is one
#: drawing that shut the truck out, the fifth is a count taken against a guess, the sixth
#: is a bed marked out over the whole of the watched part, the seventh is a watched part
#: that is not a shape at all, and the eighth is sacks thrown away by that shape before
#: anything could count them. A single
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
#: SAC-80, round 5, and it is the previous kind's own fix leaving the same hole one shape
#: over. ("The SEVENTH kind" stood here and this is the sixth of seven — a wrong count of
#: this module's own enumerations, in the file whose miscounts SAC-157 spent four rounds on,
#: found by review in round 7 and pre-existing on `main`.)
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
#: One kind for all three causes because the operator's fix is one thing — redraw the watched
#: part — and because `None` cannot tell them apart anyway. It needs `watched_traced` to
#: separate them from the fourth cause of `None`, which is benign: a camera with no watched
#: part drawn watches the whole frame on purpose.
NOTE_WATCHED_UNUSABLE = "WATCHED_PART_UNUSABLE"
#: SAC-160, and the state exists because SAC-157 created its silence. Sacks were in the
#: picture, outside the part of it this camera watches, and thrown away by that shape before
#: they could reach the counting line. Emphatically NOT `TRUCK_BED_NOT_WATCHED`: that kind's
#: sentence names a bed the operator marked out, and this state requires there to be none.
#: Nor `TRUCK_OUTSIDE_WATCHED_PART`, whose sentence is about the TRUCK and about a region
#: that could not be derived from it — on a line camera no region is consulted at all.
#:
#: **It reports a LOSS and never a zero.** It fires at a fifth of the run's frames, so most
#: of them may hold sacks that reached the line and crossed it; a load that counted five is
#: not a load that counted nothing. That is why it may borrow no word from the three kinds
#: that open "No sacks were counted", and it is the same rule cases 6 and 7 follow.
NOTE_SACKS_SHUT_OUT = "SACKS_OUTSIDE_WATCHED_PART"
#: All of them together, for anything that wants every note bearing on whether the count
#: could be taken — the load page's filter and the tests. There are EIGHT above, so a
#: NINTH kind added below belongs here too, or it will be written to the record and
#: rendered by nothing. That is not hypothetical: SAC-160 added `NOTE_SACKS_SHUT_OUT`
#: above and left this set alone, and the note would have been stored on every load that
#: earned it and shown on none. Falsifiable by `grep -c "^NOTE_"` on this file, which must
#: equal the number of members below.
COUNT_COVERAGE_KINDS = frozenset(
    {
        NOTE_NO_TRUCK_BED,
        NOTE_PART_OF_THE_VIDEO,
        NOTE_BED_NOT_WATCHED,
        NOTE_TRUCK_NOT_WATCHED,
        NOTE_BED_GUESSED,
        NOTE_BED_COVERS_WATCHED,
        NOTE_WATCHED_UNUSABLE,
        NOTE_SACKS_SHUT_OUT,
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

#: SAC-160. The share of a run's frames that must hold a sack thrown away by the watched
#: part before state 9 says so. Same value as its neighbour above and **deliberately not the
#: same constant**, for the reason that comment gives about its own twin: a later measurement
#: on one object must not silently retune the other, and a sack shut out of the watched part
#: and a truck shut out of it have no reason to move together.
#:
#: The same hole in the proof applies here and is stated for the same reason: while all three
#: hold 0.2, no test can tell which of them state 9 reads. What is pinned is that a constant
#: of this name exists at this value, and — separately and killably — which measured FIELD is
#: compared against it.
#:
#: It is NOT the whole of the floor. `sacks_were_shut_out` also requires the count itself to
#: be above zero, because `0 >= 0 * 0.2` is true and a file that decoded no frames would
#: otherwise satisfy this test vacuously and be told its watched part shut the sacks out over
#: a run in which no sack was seen at all. Case 1 excludes `frames_analysed == 0` by name for
#: exactly that reason.
SACK_SHARE_THAT_MEANS_THE_SACKS_WERE_SHUT_OUT = 0.2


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

    No MEASUREMENT has a default. A missing one would default to a number that reads as
    "nothing to report", so a caller that forgot it would be given silence — which is the
    fault this module exists to end, one layer further out. Better a TypeError naming the
    field it wants.

    `counts_on_a_line` is the one defaulted field, and the rule above is the reason it is
    allowed to be: it is a capability rather than a measurement, and its default runs the
    other way. A caller that forgets it describes a camera counting by region, so every
    state below still speaks — the loud direction. Defaulting a measurement buys silence;
    defaulting this buys a sentence that may be unnecessary, and that asymmetry is the
    whole argument for the exception.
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
    #: Required, like its nine neighbours, and here the "nothing to report" default would be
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
    #: What to do once the calibration has been redrawn. Named for the bed because that is
    #: what it once said; its only consumer now offers the counting line (SAC-157).
    AFTER_MARKING = "and put the file through again."
    #: What to do once a bed that covers nothing has been looked at.
    AFTER_CHECKING = "and put the file through again."
    #: The fix for cases 6, 7 AND 8. Six and seven are the two whose reward is a BETTER count
    #: rather than a count at all, because both are written over a load that produced a total;
    #: case 8 is the exception — its count is always zero, so for that one the tail promises
    #: less than it delivers. **SAC-157 corrected the COUNT here, not the membership.** The
    #: comment said "cases 6 AND 7" while three branches used the attribute; case 8's use
    #: predates this change (`git show 3c4e62e` has it in the `NOTE_WATCHED_UNUSABLE`
    #: branch), and an earlier version of this correction claimed SAC-157 had added it — a
    #: false statement about the change's own scope, inside the fix for a miscount.
    #:
    #: Its own attribute and not
    #: `AFTER_MARKING` because that sentence answers a different question on the live path
    #: ("so the next load can be counted") and cases 6 and 7's loads were counted.
    FOR_ACCURACY = (
        "and put the file through again for a count that is not taken against the whole picture."
    )

    #: SAC-157 round 2. Whether this run counted by LINE CROSSING rather than by membership
    #: of a region. `LineCrossingCounter.step` never reads `frame.vehicles`, so on such a run
    #: the derived region decided nothing about the total — which makes every state below
    #: that explains a count "against the whole picture and not against the truck bed" false
    #: about it, and FOUR of them are declined for it by name — states 1, 3, 5 and 6. Three
    #: PREDICATES carry the clause, not four, because `region_never_existed` serves case 1
    #: and case 5 both; an earlier version of this comment counted the predicates and said
    #: "three of them", where "them" is states.
    #:
    #: **It lives HERE, in the note predicates, and never on
    #: `CameraPipeline.uses_provisional_region`**, where the first attempt put it. That
    #: property is the region-SELECTION switch, so excluding line cameras there left them
    #: with no counting region at all: the note got worse rather than going away
    #: (`TRUCK_BED_GUESSED`, filtered off the load page, became `NO_TRUCK_BED`, which is
    #: rendered under the figure), FS-404 adoption died so a pre-loaded sack carried off made
    #: the net NEGATIVE, and `sessions.preexisting_sacks` stopped being set — which is not
    #: a lost badge but an asserted falsehood, since the column defaults False and its
    #: readers test `is False` to BUY the line-placement verdict.
    #:
    #: The rule that separates the two, and the one to apply before adding a clause like this
    #: anywhere: **ask every consumer of the predicate whether it wants the same answer for a
    #: line camera.** `uses_provisional_region` has three and only one of them did.
    #: `region_never_existed` has two — `_verdict`'s case 1 and `truck_was_never_watched` —
    #: and both want it declined, because both sentences end in "there was nowhere for a sack
    #: to be counted onto" and on a line camera there was.
    #:
    #: LAST rather than beside `region_provisional`, where it belongs in meaning, because a
    #: defaulted field cannot precede a non-defaulted one: the first attempt got
    #: `TypeError: non-default argument 'bed_covers_watched' follows default argument`.
    counts_on_a_line: bool = False

    @property
    def region_never_existed(self) -> bool:
        """Case 1. A run that analysed nothing is not this case — it is a different fault.

        `frames_analysed == 0` is excluded deliberately: a file that decoded no frames has
        an empty region count for a reason that has nothing to do with the truck bed, and
        telling its operator to trace a bed would send them to fix the wrong thing.

        SAC-157 round 2. `counts_on_a_line` is excluded for a stronger reason: this state's
        sentence is "there was nowhere for a sack to be counted onto", and on a line camera
        there was — the line, which `LineCrossingCounter.step` tests every sack against
        without consulting a region at all. Review measured the alternative: with the region
        suppressed instead of the note, an operator read "No sacks were counted on this
        video" directly under a total of 1, and the fix it offered was to draw the line they
        had just drawn.

        **This property has a second consumer inside the class — `truck_was_never_watched`,
        case 5 — and the clause is deliberately here rather than at case 1's branch in
        `_verdict` so that case 5 inherits it.** Case 5's sentence carries the identical
        false clause ("could not work out where its truck bed was and there was nowhere for
        a sack to be counted onto") and opens, as this one does, by asserting a total of
        nothing that no field here measures. Both want the same answer, which is what makes
        the shared predicate the right place; see `counts_on_a_line` for the rule and for
        the property one layer out where that test came back the other way.
        """
        if self.counts_on_a_line:
            return False
        return self.frames_analysed > 0 and self.frames_with_region == 0

    @property
    def region_was_partial(self) -> bool:
        """Case 3: the region came and went, so the count covers part of the file.

        SAC-157 round 3. Declined on a line camera, and this one was missed in round 2 —
        found only by asking the same question of every state rather than of the two a
        review had probed. The sentence's whole claim is "this is a count of that part and
        not of the whole file", and on a line camera it is false: the line counted every
        crossing on every frame whether or not a truck was in shot, so the count covers the
        whole file. Telling an operator otherwise would have them re-shoot footage to fix a
        completeness problem their count does not have.

        One consumer, `_verdict`, so the rule in `counts_on_a_line` is satisfied trivially.
        """
        if self.counts_on_a_line:
            return False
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

        SAC-157 round 3. **Not declined on a line camera, and that is a decision rather than
        an omission.** Cases 1, 3 and 6 are, because their sentences are false there. This
        one's fault survives the change of engine intact: `contains()` throws a detection
        outside the watched part away in `_process`, and the engine — whichever one
        `counting_engine_for` chose at construction — only ever sees what survives that
        filter. So every sack shut out of the watched part is shut out of the line as well,
        the count really is nothing, and widening the watched part really is the fix.
        What drifts on a line camera is the WORDING — "could be counted onto the truck bed
        marked out for this camera" names the engine that is not running — **and, review
        found, the FIX as well**: the sentence says "this count of nothing is about the two
        shapes marked out on this camera" where a line camera has three, and "check that the
        part of the picture being watched takes in the whole truck bed" does not guarantee it
        takes in the LINE. Both are SAC-158's, and its reach is narrow: it needs a bed AND a
        line on one camera, which only `PUT /api/cameras/{id}/calibration` can produce,
        because `BedTracer` always posts `bed: []`. A note declined here would be
        silence on a live misconfiguration, which is the fault this module exists to end.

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

        **SAC-157 round 3 declines this state on a line camera, through `region_never_existed`
        rather than by a clause here, and that leaves a silence — SAC-160.** Declining it is
        right for the SENTENCE: on a line camera "could not work out where its truck bed was
        and there was nowhere for a sack to be counted onto" is false, and the opening "No
        sacks were counted" asserts a total no field in this report measures. But the fault
        underneath is real on both engines — a watched part that shuts the truck out very
        probably shuts the sacks out too, and `contains()` discards those before any engine
        sees them — and no other state picks it up, because case 4 and case 8 both require
        `bed_traced` and a camera calibrated through the dashboard has no bed.

        **Round 4 measured how much silence the exclusion really creates, because round 3's
        account of it covered one row of four — 384 of 5,184 points, 7.4% of it.** ("An
        eighth" stood here and is wrong by 1.7x; the release note's "a factor of thirteen"
        is the right order, 5,184 / 384 = 13.5.) Flipping `counts_on_a_line` over 13,824
        field-space points across both report classes moves **5,184** from a note to silence:

            TRUCK_SEEN_PART_OF_THE_TIME   2,304    of which bed_traced: 1,152
            NO_TRUCK_BED                  1,920    of which bed_traced: 1,152
            TRUCK_BED_GUESSED               576                            0
            TRUCK_OUTSIDE_WATCHED_PART      384                            0

        **The grid, because a figure whose axes are written down nowhere is a figure nobody
        can check** — round 5's review reproduced all six numbers exactly, but only on its
        second guess at what was swept, which is a review doing the author's work:

            frames_analysed               0, 48
            frames_with_region            0, 20, 48
            frames_with_sacks             0, 48
            frames_with_sacks_thrown_away 0, 2, 40
            frames_with_truck_thrown_away 0, 2, 40
            bed_traced                    False, True
            camera_named                  False, True
            region_provisional            False, True
            watched_traced                False, True
            bed_covers_watched            None, 0.0, 0.62, 1.0

        2·3·2·3·3 = 108 frame-count combinations, ×2⁴ booleans = 1,728, ×4 coverage values
        = 6,912, ×2 report classes = **13,824**. Each point is built twice — once with
        `counts_on_a_line` False and once True — and counted as silenced when `note()`
        returns a note in the first and `None` in the second.

        SAC-160 as filed described only the last row — 384 of 5,184, 7.4% of it. Three of the
        four are intended and their sentences are false on a line camera, which is the whole
        point of the exclusion. **The row that is not fully intended is the 1,152 silenced
        `NO_TRUCK_BED` points with a traced bed**: that is case 1's THIRD cause, a bed that
        covers no area, whose `_cause` ("the truck bed marked out for this camera covers
        nothing on {PICTURE}", which each report class fills in as its own — "this video's
        picture" for a file, "this camera's picture" for a live load) and `_fix` ("Check the
        marked-out bed on this camera") are
        both still TRUE and still curative on a line camera. Only case 1's shared opener is
        false there. Those loads now say nothing, and they are also the configuration where
        `frames_with_region == 0`, so `_maybe_adopt_preexisting` adopts nothing — the harm
        this change's own postmortem calls round 2's worst.

        Narrowing case 1 rather than silencing that branch is the right fix and is NOT done
        here: it is new behaviour, and this is a round fixing a DO-NOT-MERGE. SAC-160 carries
        it with these numbers.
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

        SAC-157 round 2. A fourth clause, for the same reason as case 1: this state says the
        sacks "were counted against the whole picture and not against the truck bed", and on
        a line camera they were counted as they crossed a line. The sentence is not merely
        unhelpful there, it is wrong about how the number was reached — and its own remedy is
        "draw the counting line", so on a camera that already has one it told the operator to
        re-create the state that produced it.

        One consumer, `_verdict`, so the rule in `counts_on_a_line` is satisfied trivially —
        unlike case 1's predicate, which is shared and whose second consumer had to be
        checked before the clause could go there.
        """
        if self.counts_on_a_line:
            return False
        return self.region_provisional and not self.bed_traced and self.region_existed_throughout

    @property
    def the_bed_covers_the_watched_part(self) -> bool:
        """Case 7 (SAC-80). A bed WAS marked out — over the whole of the watched part.

        SAC-157 round 3, corrected in round 4. **Not declined on a line camera** — but the
        first version of this paragraph said "everything it states stays true there", and
        that is false. It enumerated the two clauses that hold and silently dropped the two
        that do not, while `counting_region.py`'s own header, written in the same commit,
        said the opposite: "Only their wording drifts, and that is SAC-158."

        What is TRUE on a line camera: the count is not a count against the bed, and no count
        of nothing on this camera can be explained, because every check compares the bed
        against the watched part and here there is next to nothing between them. Both are
        this state's whole diagnostic value and both survive the change of engine.

        What is FALSE there, and is SAC-158's: "The box the counting happens inside covers
        96% of the part of the picture this camera watches" and "Counting happens inside the
        box around the marked-out bed". On a line camera counting happens inside nothing —
        `LineCrossingCounter.step` contains no reference to `vehicles` or `zones` at all, so
        the derived box decides no part of the total.

        The FIX is curative either way, which is what makes the state safe to keep while its
        wording is wrong: saving the line CLEARS the bed (`CameraDetail.saveTracing` sends
        `fixed_bed_zone: null`, since `BedTracer` builds its tracing with `bed: []`), and the
        bed is this state's precondition. Re-saving the line ends the condition rather than
        re-creating it.

        That is also the answer to the round-2 finding that neither new sentence said the
        save clears the bed. This state and case 8 are the only two that both require a bed
        and now offer the line, so they are the only two that say it. `_fix`'s and
        `_guessed_fix`'s branches offer the line too, and deliberately stay silent about the
        bed: case 6 requires `not bed_traced`, `_fix`'s line-offering branch requires it as
        well, and their "no camera was named" branches point at a camera whose bed, had it
        one, would have given the run a region and so a different state entirely.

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
        * case 7's own fix — now the counting line, once "mark the bed out" — is the wrong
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

        SAC-157 round 3. **Not declined on a line camera**, for the reason case 4 is not:
        `contains()` throws every detection outside the watched part away on every frame
        and the engine only sees the survivors, and a shape enclosing no area holds nothing —
        so the zero is as certain on a line as on a bed. The remedy is curative on both, and
        both halves of it were verified rather than reasoned: `BedTracer.WHOLE_FRAME` is sent
        as `loading_zone` on every save from that screen, and the Save button's
        `disabled={busy || problem !== null || !complete}` reads `tracingProblem` against
        `{watched: WHOLE_FRAME, bed: []}` — not against the stored shape — so an unusable
        stored watched part cannot block the save that replaces it.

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

    @property
    def sacks_were_shut_out(self) -> bool:
        """Case 9 (SAC-160). Sacks thrown away by the watched part on a LINE camera.

        The state SAC-157 created the hole for. Declining case 5 on a line camera is right
        for its sentence — "the system could not work out where its truck bed was and there
        was nowhere for a sack to be counted onto" is false where a line decides every
        crossing — but the fault underneath is real on both engines and was then reported on
        neither: `contains()` discards a detection outside the watched part before
        `counting_engine_for` picks an engine at all, so those sacks never reach the line,
        and no other state picks it up because cases 4 and 8 both require `bed_traced` and a
        camera calibrated through the dashboard has no bed.

        Four clauses, and each one is load-bearing:

        * `counts_on_a_line` — **and this is also the whole of the disjointness argument.**
          Cases 1, 3, 5 and 6 are all declined when it holds, and cases 4, 7 and 8 all
          require `bed_traced`, which the clause below refuses. So no earlier state can be
          reached at the same time and this one can only ever turn silence into a sentence —
          the guarantee case 4 has. It is NOT widened to bed-counted cameras: there a
          sack-only camera with no bed gets case 6, whose remedy is to draw the counting
          line, and the dashboard save that draws it writes the whole frame as the watched
          part — so case 6's advice already fixes this on that camera and widening would take
          its load for nothing.
        * `not bed_traced` — case 4 is the bed-traced version of this state and keeps those
          runs; a sentence here would be a second, vaguer wording of one that already exists.
        * `watched_traced` — no shape drawn, nothing to blame. A camera with no watched part
          watches the whole frame on purpose and can throw nothing away by it, so this is a
          belt on a measurement that should already be zero.
        * a substantial share of the run with a sack thrown away, **and the count above
          zero.** The share alone is not enough: `0 >= 0 * 0.2` is true, so a file that
          decoded no frames satisfies it vacuously and would be told its watched part shut
          the sacks out over a run in which no sack was seen. The floor is on
          `frames_with_sacks_thrown_away` rather than on `frames_analysed` because that is
          the measurement the SENTENCE QUOTES — with the other clause it could still print
          "on 0 of the 0 frames looked at" — and it implies frames were analysed anyway.

        Both the disjointness and the floor were established by SEARCH before this was
        written, not by the argument above: over 11 fields and both report classes the
        predicate holds at 1,728 points and the existing chain speaks at none of them, and
        the floor removes 576 points rather than sitting there decoratively.
        `test_unexplained_zero.py` runs that search rather than taking this docstring's word,
        because a hand-written list of "the ones that cannot reach it" is what was wrong twice
        in `the_watched_part_cannot_be_measured`'s own history.
        """
        return (
            self.counts_on_a_line
            and not self.bed_traced
            and self.watched_traced
            and self.frames_with_sacks_thrown_away > 0
            and self.frames_with_sacks_thrown_away
            >= self.frames_analysed * SACK_SHARE_THAT_MEANS_THE_SACKS_WERE_SHUT_OUT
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
                f"could ever reach {self._what_a_sack_has_to_reach()}. Sacks were in the "
                f"picture and outside the watched part on "
                f"{_plural(self.frames_with_sacks_thrown_away)} "
                f"of the {_plural(self.frames_analysed)} frames looked at, so this count of "
                "nothing is about the two shapes marked out on this camera and not about "
                f"{self.NOT_ABOUT}. Check that the part of the picture being watched takes "
                f"in {self._what_the_watched_part_must_take_in()}, {self.AFTER_CHECKING}",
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
                (
                    "Save the counting line on this camera's page again"
                    if self.counts_on_a_line
                    else "Draw the counting line on this camera's page instead"
                )
                + " — a line counts each sack as it crosses rather than testing it against "
                + f"the bed — {self.FOR_ACCURACY} Saving the line clears this camera's "
                + "marked-out bed, which is the shape this note is about.",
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
                f"checked against {self._what_a_sack_has_to_reach()}. Its outline either "
                "meets itself or encloses "
                "no area at all. What the camera really counted inside is not the shape "
                "anybody drew — and where it encloses no area, nothing could be inside it "
                f"at all, which makes a count of zero certain rather than measured. Draw the "
                f"counting line on this camera's page — saving it drops the shape that cannot "
                f"be measured so the camera watches everything it can see — "
                f"{self.FOR_ACCURACY} Saving the line also clears the truck bed marked out "
                f"for this camera, which the line does not count against.",
            )
        if self.sacks_were_shut_out:
            # SAC-160, and LAST for the reason case 8 is: every load reaching this line was
            # given silence before this state existed, so none can lose or change a note.
            # Unlike case 8 nothing co-holds here — the predicate's first clause closes the
            # four states the line exclusion declines and its second closes the three that
            # need a bed — so this position is a convention rather than the safety argument.
            #
            # It opens with the MEASUREMENT and not with a verdict on the total, which is the
            # one thing this sentence must not borrow from cases 1, 4 and 5. Nothing in this
            # report measures the count; those three assert it anyway and are wrong wherever
            # it is not nought, and a fourth is not being added. "however many did cross" is
            # the true statement at a threshold of one frame in five.
            #
            # **It says MAY BE SHORT, not IS SHORT, and the difference is a defect review
            # found in the first version of this sentence.** That version ended "Every one of
            # them is missing from the count on this video". Two things make that false.
            # `frames_with_sacks_thrown_away` counts FRAMES, not sacks — `pipeline.py` raises
            # it once per frame holding any discarded sack — and this state, unlike case 4,
            # does NOT require `frames_with_sacks == 0`. So a watched part narrower than the
            # frame but straddling the line gives: a sack detected on approach outside it
            # (discarded, tallied here), then inside it on the out-side of the line, then
            # across. `LineCrossingCounter.step` counts that sack, the total is complete, and
            # the stronger sentence told the operator it was short.
            #
            # This module's own header forbids exactly that — a sentence asserting a total no
            # field in the report measures — and the first draft did it in different grammar
            # from the three it names. What IS measured is that sacks were discarded, so that
            # is what the sentence claims, with the shortfall stated as possible.
            #
            # The tail is `AFTER_CHECKING` and NOT `FOR_ACCURACY`, which is the mistake the
            # second draft made: `FOR_ACCURACY` promises "a count that is not taken against
            # the whole picture", and that is case 6's fault. This state's fault is the
            # opposite direction — a watched part too NARROW — and its own remedy widens it
            # to the whole frame, so that tail would promise relief from what the fix does.
            return (
                NOTE_SACKS_SHUT_OUT,
                f"Sacks were in the picture and outside the part of the picture this camera "
                f"watches on {_plural(self.frames_with_sacks_thrown_away)} of the "
                f"{_plural(self.frames_analysed)} frames looked at. Those sacks were "
                f"thrown away before they could reach the counting line, so the count on "
                f"this {self.SUBJECT} may be short by however many of them never came back "
                f"into it. "
                f"Save the counting line on this camera's page again: saving it has the "
                f"camera watch everything it can see, {self.AFTER_CHECKING}",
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

    def _what_a_sack_has_to_reach(self) -> str:
        """Where a sack has to get to before it can be counted, on THIS camera.

        SAC-158. Cases 4, 7 and 8 all fire on a camera with a traced bed, and all three said
        the count was taken against that bed. On a line camera it was not:
        `counting_engine_for` hands it a `LineCrossingCounter` and `step` never reads
        `frame.vehicles`, so the bed decided nothing. The fault each of those three reports
        is real on both engines — `contains()` discards a detection outside the watched part
        before an engine is chosen at all — so what needed fixing was the mechanism they
        name, not the states themselves. SAC-157 round 3 declined the four states whose
        sentences were false; these three were left with wording that was merely misleading,
        and this is that wording.
        """
        if self.counts_on_a_line:
            return "the counting line drawn for this camera"
        return "the truck bed marked out for this camera"

    def _what_the_watched_part_must_take_in(self) -> str:
        """What the operator has to confirm the watched part covers. SAC-158, and it is the
        same fork as the method above with the article the sentence needs."""
        if self.counts_on_a_line:
            return "the whole counting line"
        return "the whole truck bed"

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
                "Say which camera this footage came from, then draw the counting line on "
                "that camera's page, and put the file through again."
            )
        if not self.bed_traced:
            return f"Draw the counting line on this camera's page {self.AFTER_MARKING}"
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
        difference between "so it can be counted" and "so it is not counted against the whole
        picture" is the whole of what case 6 says, so the two fixes cannot share a tail. Both
        tails lost the words "against the bed itself" in SAC-157: they promised an outcome that
        is false when the remedy is a counting line, which it now is.
        """
        if not self.camera_named:
            return (
                "Say which camera this footage came from, then draw the counting line on "
                f"that camera's page, {self.FOR_ACCURACY}"
            )
        return f"Draw the counting line on this camera's page {self.FOR_ACCURACY}"


@dataclass(frozen=True)
class LiveLoadReport(RegionReport):
    """The same nine states, said about a **live load** instead of an uploaded file.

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
    FOR_ACCURACY = "so the next load is not counted against the whole picture."
