"""Why a LINE-counted figure is the number it is, when the reason is where the line is.

## The failure this exists to end

Measured on the product owner's own footage — `Unload point North out`, 352x288, eight
carries hand-counted over 45 s (`training/sites/owner-clips/clip1.handcount.json`) — run
through the shipping detector, tracker and
:class:`~app.vision.line_counter.LineCrossingCounter` on the line that camera was actually
calibrated with::

    hand count                          8 carries
    LOAD events                         1
    REMOVE events                       2
    NET, which is the figure reported  -1

Minus one. The figure is `loaded_count - removed_count`, a generated column
(`app/models/tables.py`) — on an upload it is `sessions.net_count`; see limit 3 below for why
it is not the per-camera one. Either way a mill reading its screen for those 45 seconds is
told the truck **lost** a sack while eight were carried onto it. No alert, no note, no
sentence anywhere. That silence is the defect; the counter itself is behaving exactly as
specified.

This is the SAC-80 ruling carried to the other counting engine. `counting_region.py` gives
eight named states for why a **zone**-counted figure is what it is, precisely so a zero
that could not be attempted is never indistinguishable from a real zero. Line counting had
no equivalent at all, and it needs one for the same reason with a sharper edge: a misplaced
*zone* costs recall, a misplaced *line* can invert the sign.

## The two faults, and how each was measured

**1. The marked side is on the wrong side of the line (`LINE_INVERTED`).**

`CountingLineIn`'s docstring promises the side "is marked rather than inferred from the
order of the endpoints, so the drawing order cannot silently flip which direction of
crossing scores +1". That is true of the endpoint *order* and says nothing about the marked
*point*, which flips the sign just as silently — and on this camera it did. The line was
`a=(0.05,0.32) b=(0.95,0.32)` with `inside=(0.5,0.85)`: the truck bed is at the TOP of the
frame, above the line, and `(0.5,0.85)` is the ramp the sacks come up. Re-running with
nothing changed but that point moved onto the bed::

    inside=(0.5,0.85), the ramp — as calibrated    LOAD 1  REMOVE 2  NET -1
    inside=(0.5,0.10), the truck bed               LOAD 2  REMOVE 1  NET +1

The signs invert exactly, which is what makes this diagnosable rather than a guess.

**What can and cannot be asserted from the counts.** Not "removals outnumber loads", which
review measured firing on a correctly-placed line. Two mechanisms produce a bare `REMOVE`
with no `LOAD` on a *correct* line, and neither is a fault:

* `line_counter.py:213-219` — a track whose first definite side is the IN side is **seeded,
  not counted**, and emits no `LOAD`; crossing back out then emits a `REMOVE`. Any sack first
  seen already over the bed contributes a bare removal by design.
* A truck can arrive **part-loaded** (`sessions.preexisting_sacks`, surfaced to the operator
  as "This truck already had sacks on it when the load started"). Over such a load the net
  is a DELTA, so a negative figure is a legitimate reading and "a load cannot put on a
  negative number of sacks" is simply false there.

So the assertion is narrowed with `sessions.preexisting_sacks`: over a load whose truck
arrived part-loaded the net is a delta and nothing can be read from its sign, so the rule is
not evaluated there at all.

**That gate covers the part-loaded half and NOT the seeding half, and the difference is
measured.** Review drove the real counter on a correctly-marked line and a truck that
genuinely arrived empty: two sacks carried up across the line gave 2 real `LOAD`s, and three
sacks *this load had already placed* lost their tracks to `_evict_stale`, were re-detected as
fresh ids whose first confirmed side was IN — seeded, no `LOAD` — and later dipped back over
the line as the stack was worked, giving 3 bare `REMOVE`s. `LOAD 2 / REMOVE 3 / NET -1`, on an
empty truck, with the line marked correctly. The truck ended with **five** sacks on it.

So this fault does NOT mean "impossible". It means **the arithmetic went backwards**, which is
worth saying either way — the figure in that run is wrong by six — but the earlier version of
this docstring claimed "the one case with no legitimate reading" and the sentence told the
operator their truck "cannot have ended with fewer sacks than it began with". Both were false
and both are gone. The sentence now names the two causes and says which is likelier, and this
camera makes the second one live: at recall 0.375, with two static detections on the
already-stacked sacks present in all 376 frames, seeded-in-side tracks are exactly what this
footage produces.

An earlier version of this docstring said "there is no session type or direction field
anywhere in `app/models/tables.py`". Half of that was wrong: `tables.py:168` is
`type: Mapped[str]  # LIVE | UPLOAD`. What is true is narrower and is all that is needed —
there is no load-versus-unload **direction**, so `REMOVE` models a sack coming back off
rather than an unloading operation. **If an unload session type is ever added, this rule
must be conditioned on it and is wrong until it is.**

**2. The line is drawn along the path of travel (`LINE_ALONG_PATH`).**

The other window of the same clip counts zero, and the tempting reading is that the
hysteresis band is too tight: the one real carry the tracker held reaches 4.3 px past the
line against a 4.55 px margin, so its side is never re-confirmed. Loosening the band is
not the fix, measured::

    margin_px 4.55 (shipped)   LOAD 0  REMOVE 0  NET 0
    margin_px 3.0              LOAD 1  REMOVE 1  NET 0    L@3.8s  R@4.2s
    margin_px 2.0              LOAD 1  REMOVE 1  NET 0
    margin_px 1.0              LOAD 1  REMOVE 1  NET 0
    margin_px 0.0              LOAD 2  REMOVE 2  NET 0    L@3.5 R@3.6 L@3.7 R@4.2

**Net is zero at every margin from the shipped value down to zero.** The band does not
decide whether the carry is counted, only whether the oscillation is visible: the line sits
at 32% frame height, which is the height a sack rides at on a worker's head and shoulder,
so carries travel ALONG it and cross back and forth. The same signature appears in the
window that does count — `REMOVE@36.66` then `LOAD@37.14` on the **same track**, 0.48 s
apart. As shipped the clip yields three crossings in total and two of them are that
one pair.

Neither fault changes a count. Both name something an operator can act on in about a
minute, at the one place it is fixable: the calibration screen.

## Three limits of this module, named rather than left to be discovered

**1. THE LIVE PATH NOW GETS THIS TOO — SAC-134, and this limit is retired rather than
deleted.** It read: *"THE LIVE PATH GETS NOTHING. This is wired to the upload path only."*
That was true when written and is false now. `camera_worker.LoadCoverage._write_line_note`
calls `report` and `messages` on the closing load's own `count_events` rows and appends the
same two faults through `SqlSessionStore.append_note` — the seam this limit named as existing
and unused. `LiveLoadReport`'s docstring was the precedent and the warning, and the warning
was warranted: *"SAC-75. `80d68cd` gave an uploaded video a sentence explaining its zero and
left the live path silent, and the live path is the one a mill meets first."*

**One thing differs between the two paths, and it is not cosmetic.** The live reader filters
on `camera_id` as well as `session_id`; `uploads._line_notes` filters on `session_id` alone
and must not start. An upload writes `camera_id = NULL` and has one line; a live load can
have two cameras attached, each with its OWN line drawn in its own place, and pooling their
crossings would judge one camera's placement from another camera's evidence. Both directions
are pinned in `tests/test_line_placement_live.py` — and the second of them only became a real
test after review measured the first attempt passing with the filter deleted, because the row
set it used reached the same verdict pooled or filtered.

**2. FS-304's dedup flattens repeated oscillation in STORED rows.** `count_events` is unique
on `(session_id, camera_id, track_id, type)` with `NULLS NOT DISTINCT`
(`models/tables.py`), so from stored rows one track carries at most one `LOAD` and one
`REMOVE`. A track that crossed back and forth six times is therefore stored identically to
one that did it once, `cancelling` is capped at 2 per track, and the SEVERITY of the
oscillation is lost before `report` ever sees it. The share still works — it is a share of
crossings, and every oscillating track still contributes its pair — but a load cannot be
ranked as worse than another on this evidence, and `cancelling_pairs`'s reasoning about "a
track that oscillates three times" describes a live stream, not the stored path.

**3. The figure named above reaches the screen by a different route on an upload than the
one first cited.** `SessionCameraCount.net_count` and `counts.resolve_load_count`'s ranking
are both real, but uploads write `camera_id = NULL` and `events.py` skips
`record_camera_count` for those — so an upload has no per-camera rows and nothing to rank,
and the `-1` comes from `sessions.net_count`, which is the same generated expression
(`loaded_count - removed_count`) one scope out. The number is unchanged; the mechanism is
not the one originally named.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

#: Two opposite crossings of the SAME track closer together than this are treated as one
#: sack going over the line and straight back, rather than as a load and an unload.
#:
#: Where the number comes from, stated exactly, because review caught the earlier claim
#: overstating it. `clip1.handcount.json`'s shortest carry spans 39.0-40.2 s. That is 1.2 s,
#: but the contact sheets it was read from were rendered at **0.6 s intervals** and every
#: span in that file is a multiple of 0.6 — so 1.2 s is the shortest carry the ruler can
#: RESOLVE, a lower bound quantised to the sampling grid, not a measured carry duration.
#:
#: The earlier justification was also unsound and is withdrawn: "two genuine crossings of one
#: physical sack are two carries, so they cannot be closer than one carry apart" is false. A
#: sack set down astride the line, or handed over the tailgate and taken back, gives two
#: genuine crossings inside one carry. That case is real and this rule WILL fire on it —
#: which is why the share below exists, and why the fault names the line rather than the
#: count: one such pair among many crossings says nothing, and a load where most crossings
#: are such pairs is a line in the wrong place whatever any single pair meant.
#:
#: One camera, one ruler, one grid. This belongs in config the moment a second site
#: disagrees with it.
CANCELLING_PAIR_S = 1.2

#: Share of ALL of a load's crossings that must be caught up in cancelling pairs before the
#: LINE, rather than the traffic, is the explanation.
#:
#: A share and not a count, because one spurious pair from a tracker hiccup is 2% of a busy
#: load and 67% of the measured clip — and a rule keyed on "at least one pair" would fire on
#: the busy load forever, which is the mistake this project has already made once (SAC-118's
#: guard raised its fault on 597 of 600 clean loads).
#:
#: The denominator is every crossing, NOT only the ones that carried a media time. An earlier
#: version divided by the timed ones on the reasoning that a wider denominator "would hide
#: the fault on the loads with the least information". Review measured the opposite: forty
#: correct carries whose rows carry no media time, plus one spurious timed pair, gave a share
#: of 1.0 and raised the fault — the narrow denominator INVENTED a fault on exactly the
#: least-informed loads, reproducing SAC-118's signature. Widening it is the conservative
#: direction: a load whose rows have no media time cannot be judged for oscillation, and not
#: judging it is the right answer.
MIN_CANCELLING_SHARE = 1 / 3

#: Crossings a load needs before its direction is judged at all, on top of the
#: `preexisting_sacks` condition above. One or two crossings is not a load's shape; it is a
#: fragment, and a fragment whose net happens to be negative is noise.
#:
#: Three is the LARGEST value that still covers the measured case, which had exactly three
#: crossings — the earlier comment said "smallest", which was backwards. Largest is the
#: conservative choice and therefore the right one, but it is still fitted to a single
#: example, and the cost is stated rather than hidden: a load with one or two crossings is
#: not checked for direction at all.
MIN_CROSSINGS_TO_JUDGE_DIRECTION = 3

#: Named for what is OBSERVED, not for the diagnosis. The sentence offers inversion as the
#: likely cause; the fault itself only claims the count went the wrong way, which is worth
#: saying whatever caused it.
FAULT_WENT_BACKWARDS = "LINE_COUNT_WENT_BACKWARDS"
FAULT_ALONG_PATH = "LINE_ALONG_PATH"

#: Every kind this module can write, declared once. `LinePlacementReport.faults` is built from
#: this tuple and cannot return a kind outside it, which is what makes the frontend parity
#: guard in `tests/test_alert_surface.py` mean something.
#:
#: A tuple and not a naming convention. Review defeated the first version of that guard by
#: adding a kind under a name that did not start with `FAULT_` — it discovered nothing and
#: passed. Anything reachable from `faults` is reachable from here by construction.
FAULT_KINDS = (FAULT_WENT_BACKWARDS, FAULT_ALONG_PATH)


@dataclass(frozen=True)
class Crossing:
    """One line-crossing event, as much of it as this module needs.

    Deliberately not `FsmEvent`: this runs over events that have already been *stored*, so
    it must be constructible from database rows as well as from a live stream, and a
    dependency on the FSM's own type would make the stored path awkward for no gain.
    """

    kind: Literal["LOAD", "REMOVE"]
    track_id: int
    #: MEDIA time, in seconds from the start of the stream or file — not the wall clock.
    #:
    #: This matters more than it looks. The stored row's `ts` column is the system clock
    #: (DR-104, `models/tables.py`: "uploads carry video-relative time in extra.video_ts"),
    #: and an upload analysed faster than real time has wall-clock gaps compressed by
    #: whatever that factor was. Pairing on the wall clock would make every crossing on
    #: every upload look instantaneous, so `LINE_ALONG_PATH` would fire on all of them.
    #:
    #: `None` when the row carries no media time — a hand-built event, or a row written
    #: before `extra.video_ts` existed. That is the ABSENCE of a measurement, not a
    #: measurement of zero, and it is kept distinct for the reason SAC-92 was raised:
    #: collapsing "unknown" into a value is how a missing fact gets acted on as a real one.
    #: Such a crossing still counts toward DIRECTION, which needs no clock at all.
    ts: float | None


@dataclass(frozen=True)
class LinePlacementReport:
    """What the crossings say about where the line is. Never about the count itself."""

    loads: int
    removes: int
    #: Crossings caught up in a cancelling pair — counted per EVENT, not per pair, so the
    #: share below has the same denominator as `loads + removes`.
    cancelling: int
    #: The pairs themselves, so a message can quote one.
    pairs: tuple[tuple[Crossing, Crossing], ...] = ()
    #: Crossings that carried a media time, and so could be paired at all.
    #:
    #: Reported but NOT part of the share, which is the correction of two opposite mistakes.
    #: Dividing BY it invented faults on the least-informed loads (round 1's B4: forty
    #: untimed carries plus one spurious timed pair gave a share of 1.0). Ignoring it
    #: entirely then hid a real fault the other way, measured: three oscillating tracks whose
    #: every timed crossing cancels go silent once untimed rows outnumber timed ones by about
    #: 3:1, because the absent measurements are counted as evidence of no oscillation. That is
    #: SAC-92's shape with the sign flipped — an unknown spent as a fact.
    #:
    #: So the share stays wide and `along_path` ABSTAINS when the evidence is mostly absent.
    #: Defaults to `crossings` for a caller building this by hand from fully-timed events.
    timed: int | None = None
    #: Whether this load's truck arrived EMPTY (`sessions.preexisting_sacks` is false).
    #:
    #: The gate on the direction rule, and it defaults to `False` — "we do not know the truck
    #: was empty" — so a caller that cannot answer gets silence rather than a fault. That is
    #: the direction the SAC-92 lesson points: an unknown must not be spent as a fact, and
    #: here the fact it would buy is telling an operator their calibration is wrong.
    truck_arrived_empty: bool = False

    def __post_init__(self) -> None:
        """Resolve `timed`'s default once, here, rather than in every property that reads it."""
        if self.timed is None:
            object.__setattr__(self, "timed", self.loads + self.removes)

    @property
    def crossings(self) -> int:
        return self.loads + self.removes

    @property
    def net(self) -> int:
        """The figure the product reports — `loaded_count - removed_count`."""
        return self.loads - self.removes

    @property
    def cancelling_share(self) -> float:
        """Share of EVERY crossing that turned out to cancel. See `MIN_CANCELLING_SHARE`."""
        if self.crossings == 0:
            return 0.0
        return self.cancelling / self.crossings

    @property
    def went_backwards(self) -> bool:
        """Whether this load ended with fewer sacks than it started with, impossibly.

        All three clauses are load-bearing and each was put there by a measured false
        positive: `truck_arrived_empty` because a part-loaded truck's net is a legitimate
        delta, the crossings floor because a two-crossing fragment's sign is noise, and
        `removes > loads` because that is the observation itself.
        """
        return (
            self.truck_arrived_empty
            and self.crossings >= MIN_CROSSINGS_TO_JUDGE_DIRECTION
            and self.removes > self.loads
        )

    @property
    def judgeable_for_oscillation(self) -> bool:
        """Whether enough crossings carry a media time for the share to mean anything.

        Half. Below it the share is dominated by crossings the pairing never saw, and a
        verdict computed from mostly-absent evidence is a verdict about the evidence.
        """
        return self.crossings > 0 and (self.timed or 0) * 2 >= self.crossings

    @property
    def along_path(self) -> bool:
        """Whether the line looks to be drawn along the path sacks travel.

        False both when the line is fine and when the load cannot say — the two are not
        distinguished here because neither earns a sentence. `judgeable_for_oscillation` is
        what a caller reads to tell them apart.
        """
        return (
            self.judgeable_for_oscillation
            and bool(self.pairs)
            and self.cancelling_share >= MIN_CANCELLING_SHARE
        )

    @property
    def faults(self) -> tuple[str, ...]:
        by_kind = {FAULT_WENT_BACKWARDS: self.went_backwards, FAULT_ALONG_PATH: self.along_path}
        # Iterating FAULT_KINDS rather than a local list: the order is the declaration's, and a
        # kind added to the module without a rule here raises a KeyError instead of silently
        # never firing.
        return tuple(kind for kind in FAULT_KINDS if by_kind[kind])


def _media_time(crossing: Crossing) -> float:
    """`crossing.ts`, proved present rather than assumed.

    Every crossing in `LinePlacementReport.pairs` has a media time, because `cancelling_pairs`
    only ever pairs crossings it has already filtered on `ts is not None`. That guarantee is
    held by nothing but the order of two functions, and `along_path_message` reads the pairs
    off a public field — so a report built by hand with an untimed pair reaches the same
    subtraction and raises `TypeError: unsupported operand type(s) for -: 'NoneType' and
    'float'`, naming neither the field nor the reason.

    So it is checked, and checked three ways deliberately:

    * not `assert`, which `python -O` compiles out — the invariant would then hold in the
      test run and not in the deployment;
    * not `typing.cast`, which tells the checker to stop looking and leaves the runtime
      exactly as exposed as it was;
    * not a default of `0.0`, which turns a missing time into a real-looking gap of zero
      seconds and reports a cancelling pair that the ruler never measured.
    """
    if crossing.ts is None:
        raise ValueError(
            f"crossing on track {crossing.track_id} has no media time; "
            f"LinePlacementReport.pairs may hold only crossings with one "
            f"(see Crossing.ts and cancelling_pairs)"
        )
    return crossing.ts


def cancelling_pairs(
    crossings: Sequence[Crossing], *, within_s: float = CANCELLING_PAIR_S
) -> list[tuple[Crossing, Crossing]]:
    """Pairs of opposite crossings on the SAME track, closer together than `within_s`.

    Same track id is the whole point: two DIFFERENT sacks crossing in opposite directions
    within a second is ordinary at a busy line — one going on while a rejected one comes
    off — and pairing those would invent a fault out of normal traffic. It is one sack
    reversing over the line that cannot be real.

    Each event is used at most once, so a track that oscillates three times yields one pair
    and a spare rather than three overlapping pairs, and the share cannot exceed 1.0.

    The pair test is `{LOAD, REMOVE}` and not merely "the two kinds differ". Today
    `FsmEvent.kind` is `Literal["LOAD", "REMOVE"]` so the two are equivalent — but
    `count_events.type` is free text written straight from the draft (`events.py`), so a third
    kind added later would pair with a `LOAD` under the looser test and be counted as a sack
    reversing over the line. Naming the two kinds costs nothing and cannot rot.

    Crossings with no media time are skipped rather than assumed simultaneous: see
    `Crossing.ts`. They still count toward direction, which is why they are dropped here and
    not by the caller.
    """
    # Each crossing is carried with its media time alongside it, narrowed to `float` once,
    # in the comprehension that does the filtering. `[c for c in crossings if c.ts is not
    # None]` narrows nothing: the elements are still `Crossing`, `.ts` is `float | None`
    # again on the next line, and subtracting two of them is a type error a checker is right
    # to raise. Reading `c.ts` in the element expression, under that same guard, is what
    # makes the filter and the arithmetic provably about one value.
    timed: list[tuple[Crossing, float]] = [(c, c.ts) for c in crossings if c.ts is not None]
    by_track: dict[int, list[tuple[Crossing, float]]] = {}
    for crossing, crossing_ts in sorted(timed, key=lambda item: (item[1], item[0].track_id)):
        by_track.setdefault(crossing.track_id, []).append((crossing, crossing_ts))

    pairs: list[tuple[Crossing, Crossing]] = []
    for events in by_track.values():
        i = 0
        while i < len(events) - 1:
            (first, first_ts), (second, second_ts) = events[i], events[i + 1]
            gap = second_ts - first_ts
            # No lower bound on `gap`, and that is deliberate rather than an omission: the
            # `sorted()` above is what guarantees it is never negative, and it is the single
            # guarantee rather than one of two. An earlier version added `0 <= gap` as well;
            # review found it unreachable through this function — the sort makes it dead — and
            # the test written for it passed for the wrong reason. Untestable defence is worse
            # than none, because it reads as covered.
            if {first.kind, second.kind} == {"LOAD", "REMOVE"} and gap <= within_s:
                pairs.append((first, second))
                i += 2  # both consumed; the next pair starts after them
            else:
                i += 1
    return sorted(pairs, key=lambda pair: _media_time(pair[0]))


def report(
    crossings: Sequence[Crossing], *, truck_arrived_empty: bool = False
) -> LinePlacementReport:
    """Read a load's line crossings for what they say about the line's placement.

    `truck_arrived_empty` defaults to False so a caller that does not pass it gets no
    direction verdict. See `LinePlacementReport.truck_arrived_empty`.
    """
    pairs = cancelling_pairs(crossings)
    return LinePlacementReport(
        loads=sum(1 for c in crossings if c.kind == "LOAD"),
        removes=sum(1 for c in crossings if c.kind == "REMOVE"),
        cancelling=2 * len(pairs),
        pairs=tuple(pairs),
        timed=sum(1 for c in crossings if c.ts is not None),
        truck_arrived_empty=truck_arrived_empty,
    )


def went_backwards_message(placement: LinePlacementReport) -> str:
    """The sentence for a load whose count ran backwards on a truck that started empty.

    Names the observation first and the likely cause second, in that order and with that
    hedge, because the observation is certain and the cause is not: an inverted marked side
    is much the commonest explanation, but spurious removals from a jittery detector produce
    the same arithmetic. Telling an operator their calibration is definitely wrong when it
    might be their camera is how a true sentence becomes a wasted afternoon.

    `sacks` is not pluralised: `went_backwards` needs `removes > loads` and at least three
    crossings, so `removes` is always 2 or more. An earlier version branched on it and the
    singular arm was unreachable.
    """
    return (
        f"This load's count ran BACKWARDS: {placement.removes} sacks were recorded leaving "
        f"the truck and only {placement.loads} arriving, so the figure reads "
        f"{placement.net:+d} on a truck that started empty. Whatever the cause, that figure "
        f"is wrong. There are two common causes. Most often this camera's counting line has "
        f"its loaded side marked on the wrong side — open Calibration and check that the point "
        f"you tapped is on the truck's own side of the line, not the side sacks are carried "
        f"from. The other is a camera that keeps losing sight of sacks already on the bed and "
        f"re-finding them, which reads their next move as a removal; that one shows up as a "
        f"low analysis rate on the camera card, or a partly blocked view. The count is "
        f"not corrected "
        f"retrospectively — re-run this load from the recording once it is fixed."
    )


def along_path_message(placement: LinePlacementReport) -> str:
    """The sentence for a line drawn along the path sacks travel, not across it.

    Quotes the FIRST pair chronologically, so an operator scrubbing the recording finds it
    without hunting, and quotes the ruler's figure beside it so the gap means something
    rather than being a bare number.
    """
    first, second = placement.pairs[0]
    gap = _media_time(second) - _media_time(first)
    times = "s" if len(placement.pairs) != 1 else ""
    return (
        f"This camera's counting line looks to be drawn ALONG the path sacks travel rather "
        f"than across it: {placement.cancelling} of {placement.crossings} crossings are the "
        f"same sack going over the line and straight back, {len(placement.pairs)} "
        f"time{times} — one of them {gap:.2f} s apart, against {CANCELLING_PAIR_S:.1f} s for "
        f"the shortest carry this site's hand count can resolve. Those pairs cancel, so the "
        f"load counts short however good the detector is. Open Calibration and redraw the "
        f"line so sacks cross it square on, well away from the height they are carried at."
    )


def messages(placement: LinePlacementReport) -> tuple[str, ...]:
    """Every sentence this load has earned, in the order an operator should read them.

    The backwards count first: it is the one that makes a figure point the wrong way, and its
    likeliest fix is thirty seconds on the calibration screen. Both can be true at once — the
    measured camera has both — and reporting only the first would leave the second load wrong.
    """
    said = []
    if placement.went_backwards:
        said.append(went_backwards_message(placement))
    if placement.along_path:
        said.append(along_path_message(placement))
    return tuple(said)
