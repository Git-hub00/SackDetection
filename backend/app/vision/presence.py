"""SAC-41 · FS-1203: counting distinct people, vehicles and animals, not frames.

One increment per individual, whether it crosses the view or stays in it. The two
overcounts this accepts — two cameras seeing one person, and a track lost beyond the
buffer and re-acquired — are stated in the FSD rather than hidden here.

A sack is counted when it is loaded. There is no equivalent event for a person, so the
only defensible thing "3 people" can mean is *three different people were seen*. Which
makes this a tracking problem, not a detection one: counting detections would report a
number that climbs with the frame rate, so one person standing in shot for two minutes
would read as several hundred.

Two properties this has to have, and both are the reason it is a module rather than four
lines in the pipeline:

**A flicker must not count.** A single-frame false positive is common on 352x288 CCTV,
and a counter that incremented on first sight would accumulate them all shift long. A
track has to be seen `min_hits` times before it is counted — the cost is that a person
who walks through the corner of frame in one frame is not counted, which is the right
side to err on for a number an operator reads.

**A count must never be withdrawn.** The tracker legitimately issues a new id after a
long enough gap, so the same physical person can arrive twice under two ids and be
counted twice. That is a known and accepted overcount, and it is preferable to the
alternative: a tracker that kept ids across arbitrary gaps hands one person's identity
to the next, which is how a *sack* count goes silently wrong (FS-304 dedups on track
id). The same trade is made here as there, deliberately, and it is stated on screen as
"seen" rather than "present".
"""

from __future__ import annotations

from dataclasses import dataclass, field

import structlog

from app.vision.categories import DETECTION_CLASS, Category
from app.vision.detect import Detection
from app.vision.observations import TrackedObject
from app.vision.tracker import TrackerParams, _GreedyIouTracker

log = structlog.get_logger("presence")

#: Frames a track must be seen on before it counts. 3 at 12 fps is a quarter of a
#: second — long enough to exclude single-frame noise, short enough that somebody
#: crossing the frame is still counted. Deliberately NOT expressed in seconds: the
#: thing being excluded is detector noise, which is per-frame, and on a camera analysing
#: at 1.5 fps a time-based threshold would demand the person stand still for it.
MIN_HITS = 3


@dataclass(frozen=True)
class Sighting:
    """One newly counted individual — what the caller turns into an event."""

    category: Category
    track_id: int
    bbox: tuple[float, float, float, float]
    confidence: float


class _PresenceTracker(_GreedyIouTracker):
    """A tracker for one category, with the same patience a sack gets.

    Reuses the tracker core rather than a second association algorithm, so identity
    behaves the same way for a person as for a sack — including the motion-plausibility
    gate that stopped a fast object alternating between two live ids and being counted
    twice.
    """

    def __init__(self, category: Category, params: TrackerParams) -> None:
        super().__init__(
            params, patience_s=params.track_buffer_s, class_name=DETECTION_CLASS[category]
        )
        self.category = category


@dataclass
class PresenceCounter:
    """Distinct-individual counting for every category except sacks.

    Holds no total of its own. The totals live in the database, incremented through the
    same `EventCommitter` a sack goes through, so a presence count is reconstructible
    from its event rows exactly like a sack count is (DR-103). A counter kept here as
    well would be a second answer to the same question.
    """

    params: TrackerParams = field(default_factory=TrackerParams)
    #: Which categories to count. A category absent from this set is not tracked at all,
    #: so an unselected one costs nothing and — more importantly — cannot be counted by
    #: a later code path that forgot to check.
    categories: frozenset[Category] = frozenset()
    _trackers: dict[Category, _PresenceTracker] = field(default_factory=dict, init=False)
    _counted: dict[Category, set[int]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self._rebuild()

    def _rebuild(self) -> None:
        self._trackers = {c: _PresenceTracker(c, self.params) for c in sorted(self.categories)}
        # Reset alongside the trackers: ids restart per tracker instance, so keeping the
        # old counted-set would suppress the first few genuine sightings after a change.
        self._counted = {c: set() for c in sorted(self.categories)}

    def set_categories(self, categories: frozenset[Category]) -> None:
        """Follow a change of checkbox mid-load.

        Rebuilt rather than patched. A category switched off and on again starts from a
        clean slate, which is the honest reading of the action — the operator stopped
        counting people and started again, and the tracker's ids from before the gap
        cannot be trusted to still mean the same people.
        """
        if categories == self.categories:
            return
        log.info(
            "presence_categories_changed",
            was=sorted(self.categories),
            now=sorted(categories),
        )
        self.categories = categories
        self._rebuild()

    def reset(self) -> None:
        """After a timeline discontinuity, for the same reason `TrackerBundle` does."""
        self._rebuild()

    def update(
        self, detections: list[Detection], ts: float
    ) -> tuple[list[TrackedObject], list[Sighting]]:
        """Advance every selected category's tracker.

        Returns (everything currently tracked, individuals counted for the first time).
        The first is for drawing, the second for committing — and they are separate
        because a person stays on screen long after their single count.
        """
        tracked: list[TrackedObject] = []
        fresh: list[Sighting] = []
        for category, tracker in self._trackers.items():
            objects = tracker.update(detections, ts)
            tracked.extend(objects)
            seen = self._counted[category]
            for obj in objects:
                if obj.track_id in seen:
                    continue
                if tracker.hits(obj.track_id) < MIN_HITS:
                    continue
                seen.add(obj.track_id)
                fresh.append(
                    Sighting(
                        category=category,
                        track_id=obj.track_id,
                        bbox=obj.bbox,
                        confidence=obj.confidence,
                    )
                )
        # Sorted so a frame yielding two sightings commits them in a stable order —
        # evidence clips are regenerated from stored events and must come out the same.
        fresh.sort(key=lambda s: (s.category, s.track_id))
        return tracked, fresh
