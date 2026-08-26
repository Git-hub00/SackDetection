"""Tracking — frame-to-frame identity (FR-301/FR-302, TDD §7 step 4).

Two trackers, both deterministic:

- ``SackTracker``: greedy IoU association with a loss buffer. Tracks survive
  ``track_buffer_s`` without a matching detection and keep their id when they
  reappear within the buffer, the gating distance, and a plausible jump for
  their size — which is what FS-202's occlusion tolerance requires.
- ``VehicleTracker``: IoU tracker with ``t_vehicle_absent`` patience, since
  vehicles are large, slow, and must not flicker between frames.

**This is a documented deviation from TDD §7.4's ByteTrack — see docs/tdd.md
§2.1 for what is gained and, more importantly, what is lost.** Track identity
IS counting semantics (FS-304 deduplicates by track id), so an identity swap
is a counting defect, not a cosmetic one.

Determinism matters: candidates are ranked by descending IoU, then by centre
proximity for the no-overlap branch, with stable tie-breaking on track id — so
the same inputs always give the same ids regardless of detector output order.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.vision.detect import Detection
from app.vision.geometry import BBox, center, iou
from app.vision.observations import FrameObservation, TrackedObject


def _box_size(bbox: BBox) -> float:
    """The larger box dimension — the scale a plausible jump is measured against."""
    x1, y1, x2, y2 = bbox
    return max(x2 - x1, y2 - y1)


@dataclass
class _Slot:
    track_id: int
    bbox: BBox
    confidence: float
    last_seen_ts: float
    hits: int = 1


@dataclass
class TrackerParams:
    min_iou: float = 0.2  # association floor
    max_center_distance_px: float = 250.0  # gating for re-identification
    track_buffer_s: float = 2.5
    activation_confidence: float = 0.40  # conf_display — below this: not tracked
    # Re-identification is gated on MOTION PLAUSIBILITY, not elapsed time: the
    # allowance is this multiple of the box size PER MISSED FRAME, capped by
    # max_center_distance_px. Scaling with the gap is what makes it physical —
    # a sack occluded for two seconds may legitimately be much further away,
    # while a 12x-box-size jump in a single frame is a different object.
    #
    # A purely time-based gate (which this replaces) looked equivalent but was
    # not: it made the branch ineligible against last frame's slot yet eligible
    # against the slot two frames back, so a fast sack alternated between two
    # simultaneously-live ids and was counted TWICE.
    max_jump_box_multiple: float = 1.5
    nominal_interval_s: float = 1.0 / 12


class _GreedyIouTracker:
    """Shared association core; subclasses set patience and class name."""

    def __init__(self, params: TrackerParams, *, patience_s: float, class_name: str) -> None:
        self.params = params
        self.patience_s = patience_s
        self.class_name = class_name
        self._slots: dict[int, _Slot] = {}
        self._next_id = 1
        self.lost_track_ids: list[int] = []

    def reset(self) -> None:
        """Drop live tracks; the id counter keeps rising so ids never collide."""
        self._slots.clear()
        self.lost_track_ids.clear()

    def seed_next_id(self, floor: int) -> None:
        """Never reissue an id a previous PROCESS already committed against (SAC-95).

        `reset` above keeps the counter rising, so ids never collide within one worker's
        life. A restarted worker builds a new tracker and the counter goes back to 1 — and
        `count_events` is unique on (session, camera, track_id, type), so the first sack
        after a restart collided with the first sack before it and was suppressed as a
        duplicate. Measured: eight physical sacks, four stored.

        Raising the floor to just past what is already stored for this load makes the id
        space monotonic across restarts, in exactly the scope the constraint uses.

        `max`, never assignment: a stale or racing read must not be able to LOWER the
        counter onto ids this tracker has already handed out and may still have live.
        """
        self._next_id = max(self._next_id, int(floor) + 1)

    def update(self, detections: list[Detection], ts: float) -> list[TrackedObject]:
        # Expire FIRST. Associating before expiry would let a stale slot be
        # matched and its last_seen_ts refreshed, so the gap would measure 0 and
        # track_buffer_s would never bound anything — a track surviving an
        # arbitrarily long outage would hand its COUNTED_INSIDE history to a
        # different physical sack (FS-304 dedup ⇒ silent undercount).
        self._expire(ts)

        candidates = [
            d
            for d in detections
            if d.class_name == self.class_name and d.confidence >= self.params.activation_confidence
        ]

        pairs: list[tuple[float, int, int]] = []
        for det_idx, det in enumerate(candidates):
            for track_id, slot in self._slots.items():
                score = iou(det.bbox, slot.bbox)
                if score >= self.params.min_iou:
                    pairs.append((score, det_idx, track_id))
                    continue
                # Re-identification without overlap: near enough, and the
                # displacement plausible for an object of this size. Scored
                # below any real IoU yet ranked by proximity, so identity is
                # never decided by detector output order.
                distance = self._center_distance(det.bbox, slot.bbox)
                if distance > self._jump_allowance(det.bbox, ts - slot.last_seen_ts):
                    continue
                proximity = 1.0 - (distance / self.params.max_center_distance_px)
                pairs.append((self.params.min_iou * 1e-3 * proximity, det_idx, track_id))

        # Descending IoU, then stable by (det_idx, track_id) for determinism.
        pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
        used_dets: set[int] = set()
        used_tracks: set[int] = set()
        assigned: dict[int, int] = {}  # det_idx -> track_id
        for _score, det_idx, track_id in pairs:
            if det_idx in used_dets or track_id in used_tracks:
                continue
            used_dets.add(det_idx)
            used_tracks.add(track_id)
            assigned[det_idx] = track_id

        out: list[TrackedObject] = []
        for det_idx, det in enumerate(candidates):
            matched = assigned.get(det_idx)
            if matched is None:
                track_id = self._next_id
                self._next_id += 1
                self._slots[track_id] = _Slot(
                    track_id=track_id, bbox=det.bbox, confidence=det.confidence, last_seen_ts=ts
                )
            else:
                track_id = matched
                slot = self._slots[track_id]
                slot.bbox = det.bbox
                slot.confidence = det.confidence
                slot.last_seen_ts = ts
                slot.hits += 1
            out.append(
                TrackedObject(
                    track_id=track_id,
                    class_name=self.class_name,
                    bbox=det.bbox,
                    confidence=det.confidence,
                )
            )

        return out

    def _jump_allowance(self, bbox: BBox, gap_s: float) -> float:
        """How far this object could plausibly have moved during ``gap_s``."""
        frames_missed = max(1.0, gap_s / self.params.nominal_interval_s)
        per_frame = self.params.max_jump_box_multiple * _box_size(bbox)
        return min(per_frame * frames_missed, self.params.max_center_distance_px)

    def _center_distance(self, a: BBox, b: BBox) -> float:
        ax, ay = center(a)
        bx, by = center(b)
        return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5

    def _expire(self, ts: float) -> None:
        self.lost_track_ids = [
            track_id
            for track_id, slot in self._slots.items()
            if (ts - slot.last_seen_ts) > self.patience_s
        ]
        for track_id in self.lost_track_ids:
            del self._slots[track_id]

    @property
    def live_track_ids(self) -> list[int]:
        return sorted(self._slots)

    def hits(self, track_id: int) -> int:
        """How many frames this track has been seen on; 0 if it is not live.

        Exposed because SAC-41 counts a person only after a few sightings, and the
        alternative was for the caller to reach into `_slots`. A private attribute read
        from another module is the same coupling with none of the documentation.
        """
        slot = self._slots.get(track_id)
        return slot.hits if slot is not None else 0


class SackTracker(_GreedyIouTracker):
    def __init__(self, params: TrackerParams | None = None) -> None:
        p = params or TrackerParams()
        super().__init__(p, patience_s=p.track_buffer_s, class_name="sack")


class VehicleTracker(_GreedyIouTracker):
    """Vehicles get their own patience: ``t_vehicle_absent`` (default 5 s)."""

    def __init__(
        self, params: TrackerParams | None = None, *, t_vehicle_absent_s: float = 5.0
    ) -> None:
        super().__init__(
            params or TrackerParams(), patience_s=t_vehicle_absent_s, class_name="vehicle"
        )


def params_from_config(tracker: object, pipeline: object, fsm: object) -> TrackerParams:
    """Build tracker params from configuration (TDD §13)."""
    return TrackerParams(
        min_iou=tracker.min_iou,  # type: ignore[attr-defined]
        max_center_distance_px=tracker.max_center_distance_px,  # type: ignore[attr-defined]
        track_buffer_s=fsm.track_buffer_s,  # type: ignore[attr-defined]
        activation_confidence=pipeline.conf_display,  # type: ignore[attr-defined]
        max_jump_box_multiple=tracker.max_jump_box_multiple,  # type: ignore[attr-defined]
        nominal_interval_s=1.0 / pipeline.fps,  # type: ignore[attr-defined]
    )


@dataclass
class TrackerBundle:
    """Both trackers plus the model version, producing FS-203 observations.

    ``observe`` is the FS-203 factory: it stamps the model version on every
    record, so provenance cannot be forgotten at a call site (OQ-19).
    """

    model_version_name: str = "unspecified"
    sacks: SackTracker = field(default_factory=SackTracker)
    vehicles: VehicleTracker = field(default_factory=VehicleTracker)

    def reset(self) -> None:
        """Drop every live track after the source's clock jumped.

        Identities cannot survive a timeline discontinuity: the gap-scaled motion
        gate has no meaningful gap to work with, so keeping tracks would associate
        across an unknown interval. The caller raises the uncertainty alert.
        """
        for tracker in (self.sacks, self.vehicles):
            tracker.reset()

    def seed_next_id(self, floor: int) -> None:
        """Raise BOTH trackers' id floors past what this load already stored (SAC-95).

        Vehicles as well as sacks, and not for symmetry: in the vehicle-derived counting
        mode a truck's zone key is ``f"vehicle-{track_id}"``, so a vehicle tracker that
        restarts at 1 makes a *different* truck answer to a previous truck's key.
        """
        for tracker in (self.sacks, self.vehicles):
            tracker.seed_next_id(floor)

    def update(
        self, detections: list[Detection], ts: float
    ) -> tuple[list[TrackedObject], list[TrackedObject]]:
        return self.sacks.update(detections, ts), self.vehicles.update(detections, ts)

    def observe(
        self, detections: list[Detection], *, camera_id: int, ts: float, video_ts: float
    ) -> FrameObservation:
        sacks, vehicles = self.update(detections, ts)
        return FrameObservation(
            camera_id=camera_id,
            ts=ts,
            video_ts=video_ts,
            sacks=sacks,
            vehicles=vehicles,
            model_version_name=self.model_version_name,
        )
