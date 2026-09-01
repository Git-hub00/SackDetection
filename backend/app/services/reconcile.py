"""One truck, several cameras, one count — reconciled sack by sack (SAC-117, FS-507).

`counts.py` resolves a load's figure by RANKING whole totals: an operator's correction,
else the highest per-camera tally, else the session's own counters. Taking the highest
total is a defensible heuristic and it is not a reconciliation — it assumes a camera can
only ever MISS a sack, never count one twice. That assumption needs the detector's
precision to be exactly 1.0, which no real detector has: whatever model is running, the
camera that double-counts is exactly the one the highest-total rule crowns, and its error
becomes the load's figure. (The model this was written against measured ~0.83 precision,
which is the evidence; the argument does not depend on that number, and a better model
changes how OFTEN it matters, not whether the rule is sound.)

**Nothing here is tied to a particular model.** This module reads `count_events` and
knows nothing about how they were produced — no weights, no class names, no thresholds of
its own beyond the two documented below, both of which come from config. Swapping the
counting model changes the events it reconciles, not the reconciliation.

This module reconciles the EVENTS instead of the totals. Two cameras watching one bed
produce two event streams over the same physical sacks; grouping those streams into
clusters — at most one event per camera per cluster — and counting each cluster once
yields the number of DISTINCT sacks, which is the number the mill wants. A sack both
cameras saw counts once, not twice. A sack only one camera saw still counts, because the
other camera missing it is the ordinary case this whole exercise exists to fix.

**Time is the matcher, and that is a deliberate limit.** Both cameras stamp events from
one system clock (DR-104), so closeness in time is a signal that means the same thing on
every camera. Position is NOT: two cameras at different angles do not share a coordinate
frame, and `extra.crossing` from camera A cannot be compared with camera B's without a
homography between them that nobody has measured. So position is recorded (SAC-117 phase
A), is used here only to order otherwise-tied candidates deterministically, and is never
allowed to reject a pairing. Claiming a geometric match across uncalibrated cameras would
be the same class of mistake as claiming the highest total is the truth.

**A single-camera cluster is checked before it is kept.** "Only one camera saw it" has two
causes that must not be conflated: the other camera was blocked (a real sack — keep it),
or the one camera drew a false box (not a sack — drop it). There is no way to tell these
apart from the event alone, so the only honest discriminator available is the confidence
the detector reported, and clusters below `min_singleton_confidence` are dropped and
COUNTED AS DROPPED rather than silently discarded. The number appears in the breakdown so
an operator can see what the reconciliation refused, which is the difference between a
figure with a margin and a figure that hides one.

**What this module does not do.** It does not touch `sessions.net_count`, which keeps its
FS-1101 meaning (LOAD minus REMOVE events on this session, the invariant recovery rebuilds
from). With two cameras committing, that total is the sum of both cameras' events and is
not the number of sacks on the truck — which is the whole reason this reconciliation and
the per-camera rows exist.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

EventType = Literal["LOAD", "REMOVE"]

#: How far apart in seconds two cameras may stamp the same physical sack.
#:
#: **Sized on the CAMERAS' skew, not on the sacks' spacing.** That distinction is the whole
#: correctness of this module, and getting it wrong the other way is a measured defect: at
#: 1.5 s — chosen to sit "between" a 2-5 s sack spacing — six sacks carried a second apart,
#: three seen only by one camera and three only by the other, reconciled to THREE and
#: reported "both cameras agreed on every one". Two different sacks a second apart had been
#: paired as one, because the window was wide enough to reach the next sack.
#:
#: The window's only job is to absorb the difference between two cameras stamping the SAME
#: crossing. Both stamp from one system clock (DR-104); what separates them is frame
#: quantisation at a few fps plus commit latency — a fraction of a second. 0.5 s is several
#: times that and still comfortably below the spacing of a hand-carried line, so a pairing
#: means "these two are the same sack" rather than "these two are near each other".
#:
#: The two failure directions differ in VISIBILITY, and that is why the window errs narrow —
#: but they do NOT differ in size, and the earlier version of this comment implied they did.
#: Measured, 40 sacks both cameras saw, camera 2 lagging by a constant skew:
#:
#:     skew 0.5 s  ->  40   (40 corroborated, 0 single)   exactly right
#:     skew 0.6 s  ->  80   ( 0 corroborated, 80 single)  exactly double
#:
#: Too wide undercounts by up to half. Too narrow overcounts by up to double, in a hard cliff
#: the moment the skew passes the window. Neither error is the safe one.
#:
#: **The cliff is an OPEN RISK this module does not defend against, and that is deliberate.**
#: A guard was written and withdrawn: it declined to report a figure when the cameras
#: corroborated less than half of what they saw. Measured, that rule fires whenever
#: per-camera recall is below 2/3 — and this project's own measured sack recall is 0.676
#: (`programs/sack-detection/brd.md`), with real-clip figures as low as 0.33. It therefore
#: declined ~38% of ORDINARY loads, and on those it roughly DOUBLED the mean error, because
#: the figure it threw away was the better one. It also could not tell the cliff from two
#: cameras with genuinely complementary coverage: 20 sacks each, none shared, reconciles
#: correctly to 40 and would have been declined and reported as 20.
#:
#: The cliff is a property of the INSTALLATION — a constant lag between two pipelines — not
#: of a load, so a per-load verdict is the wrong instrument for it. What separates it from
#: poor recall is that the lag is constant and sharp: cross-correlating the two cameras'
#: event streams shows a clear peak outside the window, which no amount of independent
#: missing produces. That measurement, and an alert on the camera pair rather than a
#: silently changed count, is the fix. Tracked as **SAC-118**.
#:
#: **SAC-118 UPDATE, 1 September 2026: the cross-correlation detector was BUILT, MEASURED
#: and WITHDRAWN — for the same reason as the guard before it.** It is recorded here so it
#: is not built a third time. `estimate_lag` cross-correlated the two cameras' crossing
#: times, capped the search below the observed sack spacing to kill the one-sack alias, and
#: raised a fault only when the peak was sharp and outside this window. On the trials it was
#: written against it looked clean: 0 false positives over 3,600 ordinary loads spanning
#: this project's own recall figures. Then it was run against the case named four paragraphs
#: up — two cameras with genuinely complementary coverage, 20 sacks each, none shared:
#:
#:     interleaved coverage, no lag, truth exact:  597 false faults / 600 loads  (99.5%)
#:
#: Six variants were measured on the same trials. Tightening the alias cap to 0.45x the
#: observed spacing left 83.8%; 0.40x left 28.3%; deriving the cap from the union of both
#: streams left 100%; the best rule found — vetoing a lag close to the union's median gap —
#: still left 6.8%, and paid for it by dropping real-lag detection from 72.6% to 53.8%.
#: Nothing reached zero.
#:
#: That is not a tuning failure, it is an identifiability limit, which is why no further
#: work here will help. Two cameras that share NO crossings carry no information about WHY
#: they share none. "B lags A by one sack interval" and "B sees the sacks A missed" produce
#: the identical pair of event streams — same times, same pairing curve, same sharp peak,
#: same zero at zero lag. Nor is the skew measurable from the frames: for a live source
#: `video_ts = ts - _started_ts` off ONE host clock (`vision/stream.py:852`, where the
#: expression is `ts - (self._started_ts if self._started_ts is not None else ts)`), so
#: `ts - video_ts` is a per-camera START constant and carries no cross-camera skew at all.
#:
#: The true-positive claim the withdrawn version made is corrected here too: not "every
#: constant lag from 0.6 to 1.2 s detected and measured to within one search step" but
#: 72.6% of 576 such trials, and 43 of the detections reported the WRONG SIGN — naming the
#: early camera as the late one, which sends an operator to the wrong host.
#:
#: So the cliff stays an OPEN RISK, named rather than defended, and the check moves OUTSIDE
#: the counting path where it is unambiguous: compare the two hosts' clock offsets directly
#: (`chronyc tracking` on each), which measures the skew instead of inferring it from
#: sacks. See `docs/TROUBLESHOOTING.md`. This module still does not alter a count or
#: withhold one.
#:
#: **On frame quantisation, and the ~1.8 fps in `config.yaml`'s `fsm` block.** One frame at
#: 1.8 fps is 0.556 s, wider than this window — so at that rate two cameras cannot reliably
#: land the same crossing inside it. That rate is a MEASURED SHORTFALL against
#: `pipeline.min_analysis_fps` (4.0), the floor below which SAC-45 already raises
#: `BELOW_FLOOR` and the product already says counting is not reliable. At the required 4.0
#: fps one frame is 0.25 s and this window is two frames wide. The window is therefore sized
#: against the rate the product REQUIRES, and a deployment running under that floor has a
#: named, alerted problem upstream of this module rather than a window to widen.
#:
#: A config value (`pipeline.reconcile_window_s`) because a site whose cameras are further
#: out of step — a slower host, a laggier stream — needs room, and a faster line needs less.
DEFAULT_WINDOW_S = 0.5

#: The confidence a crossing only ONE camera reported must clear to be counted.
#:
#: Deliberately the same value as the FSM's own commit gate: a crossing that would have
#: been counted had it been the only camera on the bed is not made less real by a second
#: camera having missed it. A separate, stricter number here would mean a site that adds a
#: camera silently loses counts it used to make, which is the opposite of the point.
DEFAULT_MIN_SINGLETON_CONFIDENCE = 0.65


@dataclass(frozen=True)
class CrossingEvent:
    """One camera's record of one crossing — the input this module reconciles.

    Built from a `count_events` row. `position` is the normalised crossing centre when the
    event carried a box, and ``None`` otherwise; see the module docstring for why it is
    never compared across cameras.
    """

    camera_id: int
    type: EventType
    #: Epoch seconds. The stored `ts` is the system clock on every path (DR-104), which is
    #: what makes closeness in time comparable between two cameras at all.
    ts: float
    confidence: float
    position: tuple[float, float] | None = None


@dataclass(frozen=True)
class SackCluster:
    """The events one physical sack produced, and whether it was counted.

    `camera_ids` is sorted and duplicate-free: a cluster holds at most one event per
    camera, because two events from ONE camera are two crossings that camera decided were
    different sacks, and this module has no grounds to overrule the engine that watched
    them.
    """

    type: EventType
    camera_ids: tuple[int, ...]
    ts: float
    #: Highest confidence any camera reported for this sack.
    confidence: float
    #: Seen by two or more cameras — the cross-check actually corroborated it.
    corroborated: bool
    #: Kept in the count. False only for an unconfident single-camera crossing.
    counted: bool


@dataclass(frozen=True)
class Reconciliation:
    """A load's count as distinct sacks, and the evidence for it."""

    loaded: int
    removed: int
    net: int
    #: Sacks two or more cameras both saw. Counted once each, not once per camera.
    corroborated: int
    #: Sacks exactly one camera saw and that were confident enough to keep.
    single_camera: int
    #: Single-camera LOAD crossings dropped as too unconfident to assert. Never hidden.
    dropped_unconfident: int
    #: Single-camera REMOVE crossings dropped for want of corroboration — see the
    #: asymmetry in `reconcile`. Counted apart from the unconfident ones because they are a
    #: DIFFERENT claim about the truck: an unconfident LOAD probably never happened, while
    #: an uncorroborated REMOVE probably did and this figure therefore reads high by that
    #: many sacks. Rolled into one number these two are indistinguishable, and a truck
    #: emptied out of one camera's view then reads as "10 put on, 0 taken off".
    dropped_uncorroborated_remove: int
    #: How many cameras contributed events. Reconciliation is only meaningful from two.
    camera_count: int
    #: The sentence shown verbatim on every surface, worded server-side so the load's page
    #: and the count sheet cannot describe one reconciliation two different ways.
    note: str

    @property
    def dropped(self) -> int:
        """Every crossing not counted, both reasons together.

        Kept as the total because that is what "the margin on this figure" means, and
        because a stored document written before the split carries only this key. Anything
        deciding what to TELL an operator must read the two reasons apart: they are
        different claims about the truck.
        """
        return self.dropped_unconfident + self.dropped_uncorroborated_remove

    def as_json(self) -> dict:
        """The stored/served shape. Explicit rather than `asdict` so adding a field here
        is a deliberate change to a persisted document, not an accident of a dataclass."""
        return {
            "loaded": self.loaded,
            "removed": self.removed,
            "net": self.net,
            "corroborated": self.corroborated,
            "single_camera": self.single_camera,
            "dropped": self.dropped,
            "dropped_unconfident": self.dropped_unconfident,
            "dropped_uncorroborated_remove": self.dropped_uncorroborated_remove,
            "camera_count": self.camera_count,
            "note": self.note,
        }


def _sort_key(event: CrossingEvent) -> tuple:
    """Total order over events, so clustering is deterministic.

    Time first because time is the matcher. Then camera id, then position, then
    confidence: every later term exists only to break a tie that time left, so that two
    runs over the same rows — and the Python and the stored figure — cannot disagree
    about which of two simultaneous crossings was grouped first. `position` is a
    tie-breaker HERE and nothing more; it is never compared across cameras to decide
    whether two events are the same sack.
    """
    px, py = event.position if event.position is not None else (-1.0, -1.0)
    return (event.ts, event.camera_id, px, py, -event.confidence)


def cluster_crossings(
    events: Sequence[CrossingEvent], *, window_s: float = DEFAULT_WINDOW_S
) -> list[SackCluster]:
    """Group one load's crossings into one cluster per distinct physical sack.

    LOAD and REMOVE are clustered separately: a sack going on and a sack coming off within
    the window are two different facts about the load, and merging them would net a real
    pair of events to nothing.

    The sweep takes the earliest unclustered event as a seed and attaches, from each OTHER
    camera, that camera's nearest-in-time unclustered event within `window_s` of the seed.
    Anchoring every member to the SEED rather than chaining member-to-member is what stops
    a busy minute from single-linking into one giant cluster: with chaining, sacks 1.4 s
    apart would transitively merge across an entire load and report a count of one.
    """
    clusters: list[SackCluster] = []
    for kind in ("LOAD", "REMOVE"):
        same_kind = sorted((e for e in events if e.type == kind), key=_sort_key)
        used: set[int] = set()
        for index, seed in enumerate(same_kind):
            if index in used:
                continue
            used.add(index)
            members = [seed]
            claimed_cameras = {seed.camera_id}
            for other_index, candidate in enumerate(same_kind):
                if other_index in used or candidate.camera_id in claimed_cameras:
                    continue
                if abs(candidate.ts - seed.ts) > window_s:
                    continue
                used.add(other_index)
                claimed_cameras.add(candidate.camera_id)
                members.append(candidate)
            camera_ids = tuple(sorted(claimed_cameras))
            clusters.append(
                SackCluster(
                    type=kind,  # type: ignore[arg-type]
                    camera_ids=camera_ids,
                    # The seed's time, not the members' mean: the seed is a real moment a
                    # real camera recorded, and an average is a timestamp no camera saw.
                    ts=seed.ts,
                    confidence=max(m.confidence for m in members),
                    corroborated=len(camera_ids) >= 2,
                    # Decided in `reconcile`, which owns the confidence policy. A cluster
                    # is provisionally counted here and re-stamped there.
                    counted=True,
                )
            )
    clusters.sort(key=lambda c: (c.ts, c.type, c.camera_ids))
    return clusters


def reconcile(
    events: Iterable[CrossingEvent],
    *,
    window_s: float = DEFAULT_WINDOW_S,
    min_singleton_confidence: float = DEFAULT_MIN_SINGLETON_CONFIDENCE,
) -> Reconciliation | None:
    """A load's distinct-sack count, or ``None`` when there is nothing to reconcile.

    ``None`` — not a zero, and not a Reconciliation with one camera in it — is returned
    when fewer than two cameras produced events. With one camera there is no cross-check
    to perform, and a reconciliation reporting "1 camera, all corroborated" would claim a
    corroboration that never happened. The caller must fall back to the existing ranking,
    which is exactly what `counts.resolve_load_count` does with a null.
    """
    all_events = list(events)
    cameras = {e.camera_id for e in all_events}
    if len(cameras) < 2:
        return None

    clusters = cluster_crossings(all_events, window_s=window_s)
    decided: list[SackCluster] = []
    dropped_unconfident = 0
    dropped_uncorroborated_remove = 0
    for cluster in clusters:
        # **A REMOVE is held to a higher bar than a LOAD, and the asymmetry is the point.**
        #
        # Treating them alike let a single camera SUBTRACT a real sack on its own word: ten
        # sacks both cameras saw, plus two uncorroborated REMOVEs from one camera,
        # reconciled to 8 while the old highest-tally rule said 10 and the truck held 10.
        # A reconciliation that can report BELOW the rule it outranks is not a refinement.
        #
        # And a one-camera REMOVE is the EXPECTED artefact on a two-camera bed: the cameras
        # sit at different angles, so one sees a sack leave the bed edge and the other does
        # not. Believing it costs a sack that is still on the truck. Believing a one-camera
        # LOAD only ever costs a sack that was carried and missed by the other camera —
        # which is the ordinary case this whole feature exists to recover.
        #
        # So an uncorroborated REMOVE is not counted, and it is reported as dropped rather
        # than discarded quietly: if a load really did have sacks taken off where only one
        # camera could see it, the operator's correction is the right instrument, not a
        # subtraction nothing agreed with.
        if cluster.type == "REMOVE":
            keep = cluster.corroborated
        else:
            keep = cluster.corroborated or cluster.confidence >= min_singleton_confidence
        if not keep:
            if cluster.type == "REMOVE":
                dropped_uncorroborated_remove += 1
            else:
                dropped_unconfident += 1
        decided.append(
            SackCluster(
                type=cluster.type,
                camera_ids=cluster.camera_ids,
                ts=cluster.ts,
                confidence=cluster.confidence,
                corroborated=cluster.corroborated,
                counted=keep,
            )
        )

    counted = [c for c in decided if c.counted]
    loaded = sum(1 for c in counted if c.type == "LOAD")
    removed = sum(1 for c in counted if c.type == "REMOVE")
    # Counted over the LOADS only, because that is what the sentence prints them against.
    # Summed over both types they described 12 sightings for a total of 8 — a breakdown
    # whose parts do not add up to the figure beside them is worse than no breakdown,
    # because an operator checking the arithmetic concludes the count is wrong.
    loads = [c for c in counted if c.type == "LOAD"]
    corroborated = sum(1 for c in loads if c.corroborated)
    single = len(loads) - corroborated
    return Reconciliation(
        loaded=loaded,
        removed=removed,
        net=loaded - removed,
        corroborated=corroborated,
        single_camera=single,
        dropped_unconfident=dropped_unconfident,
        dropped_uncorroborated_remove=dropped_uncorroborated_remove,
        camera_count=len(cameras),
        note=_note(
            camera_count=len(cameras),
            # `loaded`, NOT `net`. `corroborated` and `single` are counted over the LOADS,
            # so they sum to `loaded` and to nothing else. Printed against `net` the
            # sentence describes 11 sightings for a figure of 10 the moment a load has one
            # corroborated REMOVE — the same broken arithmetic as before, one case over.
            # The headline figure is `net` and is stated on the card above this sentence;
            # this sentence's job is to break DOWN what was put on.
            loaded=loaded,
            removed=removed,
            corroborated=corroborated,
            single=single,
            dropped_unconfident=dropped_unconfident,
            dropped_uncorroborated_remove=dropped_uncorroborated_remove,
        ),
    )


def _note(
    *,
    camera_count: int,
    loaded: int,
    removed: int,
    corroborated: int,
    single: int,
    dropped_unconfident: int,
    dropped_uncorroborated_remove: int,
) -> str:
    """The operator's sentence: what was put on, then what is behind it.

    **It opens on `loaded`, not on the net figure.** `corroborated` and `single` are counted
    over the LOAD clusters, so they sum to `loaded` and to nothing else. Opening on the net
    would describe 11 sightings for a figure of 10 the moment a load has one corroborated
    REMOVE — a breakdown whose parts exceed the number beside them, which is worse than no
    breakdown because an operator checking the arithmetic concludes the count is wrong. The
    net figure is the headline on the card above; this sentence breaks down what went on and
    then says what came off.

    Written so the two facts an operator acts on are never implied. "Both cameras saw" is the
    corroborated part and is the strong evidence; "one camera only" is the part a second
    camera could not confirm, and a load where that share is large deserves a hand count.

    **The two kinds of dropped crossing are named apart**, because they are different claims
    about the truck. A LOAD below the confidence bar probably never happened and the figure
    is right without it. An uncorroborated REMOVE probably DID happen — one camera saw a sack
    come off where the other could not — so the figure reads HIGH by that many sacks, and a
    truck emptied out of one camera's view would otherwise read as "10 put on, 0 taken off"
    with the reason rolled into a number nothing renders.
    """
    # "Both cameras saw" is only true of a two-camera bed. With three, a corroborated sack
    # is one that TWO OR MORE cameras saw — not one all three did — and saying "all 3
    # cameras saw 22" about a mixed set is a stronger claim than the clustering makes.
    both = "Both cameras saw" if camera_count == 2 else "More than one camera saw"
    unit = "sack" if loaded == 1 else "sacks"
    parts = [f"{loaded:,} {unit} put on, counted once each across {camera_count} cameras."]
    if corroborated and single:
        tail = (
            f"{single:,} was seen by one camera only."
            if single == 1
            else f"{single:,} were seen by one camera only."
        )
        parts.append(f"{both} {corroborated:,}; {tail}")
    elif corroborated and not single:
        parts.append(
            "Both cameras agreed on every one."
            if camera_count == 2
            else "Every sack was seen by more than one camera."
        )
    elif single and not corroborated:
        parts.append(
            # "1 crossings" — pre-existing, found by review round 3. A sentence an operator
            # reads about their own truck should not be ungrammatical.
            f"No sack was seen by more than one camera — {single:,} "
            + ("crossing" if single == 1 else "crossings")
            + ", none corroborated."
        )
    if removed:
        # "again" presumes the sacks were put on during THIS load. With nothing loaded they
        # were not — a truck can arrive loaded and be emptied (`sessions.preexisting_sacks`
        # models exactly that), and the reconciled net is then negative. Same class as the
        # "still counted here" contradiction one clause down; that one was fixed and this
        # sibling was left.
        again = " again" if loaded else ""
        parts.append(f"{removed:,} taken off{again}." if removed > 1 else f"1 taken off{again}.")
    if dropped_unconfident:
        parts.append(
            f"{dropped_unconfident:,} crossing seen by one camera was too unconfident to count."
            if dropped_unconfident == 1
            else f"{dropped_unconfident:,} crossings seen by one camera were too unconfident "
            "to count."
        )
    if dropped_uncorroborated_remove:
        # Named as its own sentence, and pointed AT the correction, because this is the one
        # drop that makes the figure too HIGH. Everything else here narrows a total that is
        # already at or below the truth.
        #
        # `loaded` gates the "still counted here" clause. With nothing loaded there is nothing
        # for the removal to be counted IN — the figure is 0 — so the sentence asserted a
        # thing that was not true and pointed at a correction of minus two against a total of
        # zero. Review caught it on this module's OWN test fixture for a load that counted
        # nothing, which had never read the sentence it produced.
        n = dropped_uncorroborated_remove
        lead = "1 sack was" if n == 1 else f"{n:,} sacks were"
        if loaded:
            parts.append(
                f"{lead} recorded as taken off by one camera only and "
                + ("is" if n == 1 else "are")
                + " still counted here — check the footage and correct this load if "
                + ("it" if n == 1 else "they")
                + " left the truck."
            )
        else:
            parts.append(
                f"{lead} recorded as taken off by one camera only, with nothing corroborating "
                + ("it" if n == 1 else "them")
                + " — check the footage before relying on this."
            )
    return " ".join(parts)
