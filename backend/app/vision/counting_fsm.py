"""The counting engine — FS-301…FS-307; BR-01…BR-07, BR-09, BR-16.

A pure state machine: ``step(FrameInput)`` is a function of previous state and
the injected frame timestamp only — no wall clock, no randomness, no I/O.
Every business rule about what counts lives HERE and nowhere else; the
pipeline moves data, the database enforces the same dedup once more as a
platform constraint (FS-304 / uq_count_events_dedup).

State model (FS-301):

    OUTSIDE ── enter zone ──▶ CROSSING ─▶ INSIDE_PENDING ── dwell+conf ──▶ COUNTED_INSIDE  (+1)
       ▲                        │              │                              │
       └──── leaves zone ───────┴──────────────┘            exit zone ──▶ EXIT_PENDING
                                                                 │  re-enter: back, no events
                                                     dwell-out+conf ──▶ REMOVED  (−1)

    LOST_FROM_<state>: no detection for > track_buffer; FS-302 decides the
    consequence. A re-identified track (same id) resumes its pre-loss state
    and inherits its commit history (FS-304).

Ghosts (FS-404): pre-existing sacks registered at session start participate
in no counting — in-zone movement is ignored and a completed exit emits an
INFO note, never a −1.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.vision.geometry import BBox, Box, center, iou, overlap_area

# Track states (FSD FS-301 table; LOST_* per FS-302).
OUTSIDE = "OUTSIDE"
CROSSING = "CROSSING"
INSIDE_PENDING = "INSIDE_PENDING"
COUNTED_INSIDE = "COUNTED_INSIDE"
EXIT_PENDING = "EXIT_PENDING"
REMOVED = "REMOVED"
GHOST_INSIDE = "GHOST_INSIDE"
GHOST_EXIT_PENDING = "GHOST_EXIT_PENDING"
GHOST_OUTSIDE = "GHOST_OUTSIDE"
LOST_PREFIX = "LOST_FROM_"

AlertCode = Literal["UNCERTAIN_CROSSING", "UNCERTAIN_EXIT", "UNCERTAIN_ASSIGNMENT"]


@dataclass(frozen=True)
class SackObservation:
    track_id: int
    bbox: BBox
    confidence: float


@dataclass(frozen=True)
class VehicleZone:
    """One vehicle's interior zone this frame, plus its person-occlusion level."""

    vehicle_key: str
    zone: Box
    occlusion_frac: float = 0.0


@dataclass(frozen=True)
class FrameInput:
    ts: float
    sacks: list[SackObservation]
    vehicles: list[VehicleZone]


@dataclass(frozen=True)
class FsmEvent:
    kind: Literal["LOAD", "REMOVE"]
    track_id: int
    vehicle_key: str
    ts: float
    confidence: float


@dataclass(frozen=True)
class FsmAlert:
    code: AlertCode
    track_id: int
    ts: float
    vehicle_key: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class FsmNote:
    kind: Literal["GHOST_EXIT"]
    track_id: int
    ts: float
    vehicle_key: str | None = None


@dataclass(frozen=True)
class StepResult:
    events: list[FsmEvent] = field(default_factory=list)
    alerts: list[FsmAlert] = field(default_factory=list)
    notes: list[FsmNote] = field(default_factory=list)


@dataclass
class FsmParams:
    """FSD §13 keys relevant to counting; mirror config.fsm + config.pipeline."""

    t_confirm_in_s: float = 1.5
    t_confirm_out_s: float = 1.5
    track_buffer_s: float = 2.5
    iou_ambig: float = 0.6
    occl_frac: float = 0.5
    occl_secs: float = 3.0
    conf_display: float = 0.40
    conf_commit: float = 0.65


@dataclass
class _Track:
    state: str = OUTSIDE
    is_ghost: bool = False
    vehicle_key: str | None = None  # candidate (entry) or owner (counted/exit)
    dwell: float = 0.0  # accumulated non-ambiguous seconds in the current phase
    last_seen_ts: float = 0.0
    last_bbox: BBox = (0.0, 0.0, 0.0, 0.0)
    last_confidence: float = 0.0
    ambiguity_active: bool = False
    ambiguity_since: float | None = None
    low_conf_alerted: bool = False  # once per attempt (FS-303 decision-time gate)
    committed: set[tuple[str, str]] = field(default_factory=set)  # (vehicle, kind) — FS-304


class CountingFsm:
    """Per-camera counting engine. One instance per (camera, session) scope."""

    def __init__(self, params: FsmParams) -> None:
        self.params = params
        self.tracks: dict[int, _Track] = {}
        # Per-vehicle occlusion episodes: vehicle_key -> occlusion start ts.
        self._occl_since: dict[str, float] = {}

    # ── Session integration ────────────────────────────────────────────────

    def register_ghost(self, track_id: int, vehicle_key: str, ts: float) -> None:
        """FS-404: a pre-existing sack — counted-equivalent with contribution 0."""
        self.tracks[track_id] = _Track(
            state=GHOST_INSIDE, is_ghost=True, vehicle_key=vehicle_key, last_seen_ts=ts
        )

    def states(self) -> dict[int, str]:
        """Snapshot for overlay coloring and shadow-mode corroboration."""
        return {tid: t.state for tid, t in self.tracks.items()}

    # ── Core step ──────────────────────────────────────────────────────────

    def step(self, frame: FrameInput) -> StepResult:
        result = StepResult()
        zones = {v.vehicle_key: v for v in frame.vehicles}
        occluded_long = self._update_occlusion(frame, zones)

        seen_ids = set()
        for obs in frame.sacks:
            seen_ids.add(obs.track_id)
            self._step_track(obs, frame, zones, occluded_long, result)

        self._detect_losses(frame.ts, seen_ids, result)
        return result

    # ── Occlusion bookkeeping (FS-303: >occl_frac person-occluded >occl_secs) ─

    def _update_occlusion(
        self, frame: FrameInput, zones: dict[str, VehicleZone]
    ) -> dict[str, bool]:
        occluded_long: dict[str, bool] = {}
        for key, vz in zones.items():
            if vz.occlusion_frac > self.params.occl_frac:
                since = self._occl_since.setdefault(key, frame.ts)
                occluded_long[key] = (frame.ts - since) >= self.params.occl_secs
            else:
                self._occl_since.pop(key, None)
                occluded_long[key] = False
        return occluded_long

    # ── Per-track transition logic ─────────────────────────────────────────

    def _step_track(
        self,
        obs: SackObservation,
        frame: FrameInput,
        zones: dict[str, VehicleZone],
        occluded_long: dict[str, bool],
        result: StepResult,
    ) -> None:
        track = self.tracks.get(obs.track_id)
        if track is None:
            track = _Track(state=OUTSIDE, last_seen_ts=frame.ts)
            self.tracks[obs.track_id] = track

        # Re-identification within the tracker: resume the pre-loss state with
        # full history (FS-304 — committed events are inherited).
        if track.state.startswith(LOST_PREFIX):
            track.state = track.state[len(LOST_PREFIX) :]

        dt = frame.ts - track.last_seen_ts if track.last_seen_ts else 0.0
        containing = [
            vz
            for vz in zones.values()
            if not vz.zone.is_degenerate() and vz.zone.contains(center(obs.bbox))
        ]
        inside_any = bool(containing)

        if track.is_ghost:
            self._step_ghost(track, obs, frame.ts, dt, inside_any, result)
        elif track.state in (OUTSIDE, REMOVED):
            if inside_any:
                self._begin_entry(track, containing[0].vehicle_key, frame.ts)
        elif track.state == CROSSING:
            if inside_any:
                track.state = INSIDE_PENDING
                self._advance_entry(track, obs, frame, containing, occluded_long, dt, result)
            else:
                self._abandon_entry(track)  # touch without dwell — BR-04
        elif track.state == INSIDE_PENDING:
            if inside_any:
                self._advance_entry(track, obs, frame, containing, occluded_long, dt, result)
            else:
                self._abandon_entry(track)
        elif track.state == COUNTED_INSIDE:
            owner_zone = zones.get(track.vehicle_key or "")
            still_inside = (
                owner_zone is not None
                and not owner_zone.zone.is_degenerate()
                and owner_zone.zone.contains(center(obs.bbox))
            )
            if not still_inside:
                track.state = EXIT_PENDING
                track.dwell = 0.0
                track.ambiguity_active = False
                track.low_conf_alerted = False
            # else: movement inside the zone — no events (BR-03)
        else:  # EXIT_PENDING — the only state left after the chain above
            owner_zone = zones.get(track.vehicle_key or "")
            back_inside = (
                owner_zone is not None
                and not owner_zone.zone.is_degenerate()
                and owner_zone.zone.contains(center(obs.bbox))
            )
            if back_inside:
                # Edge rearrangement — return with zero events (BR-03).
                track.state = COUNTED_INSIDE
                track.dwell = 0.0
                track.ambiguity_active = False
                track.low_conf_alerted = False
            else:
                self._advance_exit(track, obs, frame, occluded_long, dt, result)

        track.last_seen_ts = frame.ts
        track.last_bbox = obs.bbox
        track.last_confidence = obs.confidence

    def _begin_entry(self, track: _Track, vehicle_key: str, ts: float) -> None:
        track.state = CROSSING
        track.vehicle_key = vehicle_key
        track.dwell = 0.0
        track.ambiguity_active = False
        track.ambiguity_since = None
        track.low_conf_alerted = False

    def _abandon_entry(self, track: _Track) -> None:
        # Left the zone before confirmation: nothing counted (BR-04); a later
        # completed entry counts once at that final entry (BR-05).
        track.state = OUTSIDE
        track.vehicle_key = None
        track.dwell = 0.0
        track.ambiguity_active = False
        track.ambiguity_since = None
        track.low_conf_alerted = False

    def _advance_entry(
        self,
        track: _Track,
        obs: SackObservation,
        frame: FrameInput,
        containing: list[VehicleZone],
        occluded_long: dict[str, bool],
        dt: float,
        result: StepResult,
    ) -> None:
        ambiguous = self._ambiguity(track, obs, frame, occluded_long)
        if ambiguous:
            self._on_ambiguity(track, obs, frame.ts, "UNCERTAIN_CROSSING", result)
            return
        track.ambiguity_active = False
        track.ambiguity_since = None

        track.dwell += dt
        if track.dwell < self.params.t_confirm_in_s:
            return

        # Decision time (FS-301/FS-303/BR-16).
        if obs.confidence < self.params.conf_commit:
            if not track.low_conf_alerted:
                result.alerts.append(
                    FsmAlert(
                        code="UNCERTAIN_CROSSING",
                        track_id=obs.track_id,
                        ts=frame.ts,
                        vehicle_key=track.vehicle_key,
                        detail=f"confidence {obs.confidence:.2f} below commit threshold",
                    )
                )
                track.low_conf_alerted = True
            track.dwell = 0.0  # retry when confidence recovers
            return

        vehicle_key = self._attribute(track, obs, containing, frame.ts, result)
        track.state = COUNTED_INSIDE
        track.vehicle_key = vehicle_key
        track.dwell = 0.0
        track.low_conf_alerted = False
        if (vehicle_key, "LOAD") not in track.committed:
            track.committed.add((vehicle_key, "LOAD"))
            result.events.append(
                FsmEvent(
                    kind="LOAD",
                    track_id=obs.track_id,
                    vehicle_key=vehicle_key,
                    ts=frame.ts,
                    confidence=obs.confidence,
                )
            )
        # else: FS-304 — this (track, vehicle, LOAD) already committed once.

    def _advance_exit(
        self,
        track: _Track,
        obs: SackObservation,
        frame: FrameInput,
        occluded_long: dict[str, bool],
        dt: float,
        result: StepResult,
    ) -> None:
        ambiguous = self._ambiguity(track, obs, frame, occluded_long)
        if ambiguous:
            self._on_ambiguity(track, obs, frame.ts, "UNCERTAIN_EXIT", result)
            return
        track.ambiguity_active = False
        track.ambiguity_since = None

        track.dwell += dt
        if track.dwell < self.params.t_confirm_out_s:
            return

        if obs.confidence < self.params.conf_commit:
            if not track.low_conf_alerted:
                result.alerts.append(
                    FsmAlert(
                        code="UNCERTAIN_EXIT",
                        track_id=obs.track_id,
                        ts=frame.ts,
                        vehicle_key=track.vehicle_key,
                        detail=f"confidence {obs.confidence:.2f} below commit threshold",
                    )
                )
                track.low_conf_alerted = True
            track.dwell = 0.0
            return

        vehicle_key = track.vehicle_key or ""
        track.state = REMOVED
        track.dwell = 0.0
        track.low_conf_alerted = False
        if (vehicle_key, "REMOVE") not in track.committed:
            track.committed.add((vehicle_key, "REMOVE"))
            result.events.append(
                FsmEvent(
                    kind="REMOVE",
                    track_id=obs.track_id,
                    vehicle_key=vehicle_key,
                    ts=frame.ts,
                    confidence=obs.confidence,
                )
            )

    def _step_ghost(
        self,
        track: _Track,
        obs: SackObservation,
        ts: float,
        dt: float,
        inside_any: bool,
        result: StepResult,
    ) -> None:
        # FS-404: ghosts never produce count events.
        if track.state == GHOST_INSIDE:
            if not inside_any:
                track.state = GHOST_EXIT_PENDING
                track.dwell = 0.0
        elif track.state == GHOST_EXIT_PENDING:
            if inside_any:
                track.state = GHOST_INSIDE
                track.dwell = 0.0
            else:
                track.dwell += dt
                if track.dwell >= self.params.t_confirm_out_s:
                    track.state = GHOST_OUTSIDE
                    track.dwell = 0.0
                    result.notes.append(
                        FsmNote(
                            kind="GHOST_EXIT",
                            track_id=obs.track_id,
                            ts=ts,
                            vehicle_key=track.vehicle_key,
                        )
                    )
        else:  # GHOST_OUTSIDE — the only ghost state left
            if inside_any:
                track.state = GHOST_INSIDE  # returned — still never counted

    # ── Ambiguity (FS-303) ─────────────────────────────────────────────────

    def _ambiguity(
        self,
        track: _Track,
        obs: SackObservation,
        frame: FrameInput,
        occluded_long: dict[str, bool],
    ) -> bool:
        overlap = any(
            other.track_id != obs.track_id and iou(obs.bbox, other.bbox) > self.params.iou_ambig
            for other in frame.sacks
        )
        occluded = bool(track.vehicle_key) and occluded_long.get(track.vehicle_key or "", False)
        return overlap or occluded

    def _on_ambiguity(
        self,
        track: _Track,
        obs: SackObservation,
        ts: float,
        code: AlertCode,
        result: StepResult,
    ) -> None:
        if not track.ambiguity_active:
            track.ambiguity_active = True
            track.ambiguity_since = ts
            result.alerts.append(
                FsmAlert(
                    code=code,
                    track_id=obs.track_id,
                    ts=ts,
                    vehicle_key=track.vehicle_key,
                    detail="dwell paused: overlapping tracks or occluded zone",
                )
            )
        elif (
            track.ambiguity_since is not None
            and (ts - track.ambiguity_since) > self.params.track_buffer_s
            and track.dwell > 0.0
        ):
            # FS-303: the timer resumes only if ambiguity clears within
            # track_buffer; beyond it the attempt starts over.
            track.dwell = 0.0

    # ── Vehicle attribution (FS-307) ───────────────────────────────────────

    def _attribute(
        self,
        track: _Track,
        obs: SackObservation,
        containing: list[VehicleZone],
        ts: float,
        result: StepResult,
    ) -> str:
        # Callers guarantee ``containing`` is non-empty (attribution happens
        # only on frames where the center is inside at least one zone).
        if len(containing) == 1:
            return containing[0].vehicle_key
        # Overlapping zones: greater bbox overlap wins; reviewed by a human.
        winner = max(containing, key=lambda vz: overlap_area(obs.bbox, vz.zone))
        result.alerts.append(
            FsmAlert(
                code="UNCERTAIN_ASSIGNMENT",
                track_id=obs.track_id,
                ts=ts,
                vehicle_key=winner.vehicle_key,
                detail=f"{len(containing)} overlapping vehicle zones at commit",
            )
        )
        return winner.vehicle_key

    # ── Loss handling (FS-302) ─────────────────────────────────────────────

    def _detect_losses(self, ts: float, seen_ids: set[int], result: StepResult) -> None:
        for track_id, track in list(self.tracks.items()):
            if track_id in seen_ids or track.state.startswith(LOST_PREFIX):
                continue
            if (ts - track.last_seen_ts) <= self.params.track_buffer_s:
                continue
            if track.is_ghost:
                del self.tracks[track_id]  # ghosts never count either way
            elif track.state == OUTSIDE or track.state == REMOVED:
                del self.tracks[track_id]  # no effect (FS-302)
            elif track.state in (CROSSING, INSIDE_PENDING):
                result.alerts.append(
                    FsmAlert(
                        code="UNCERTAIN_CROSSING",
                        track_id=track_id,
                        ts=ts,
                        vehicle_key=track.vehicle_key,
                        detail=f"track lost from {track.state}",
                    )
                )
                track.state = LOST_PREFIX + track.state
            elif track.state == COUNTED_INSIDE:
                # Presumed placed and occluded by cargo — the count stands.
                track.state = LOST_PREFIX + track.state
            else:  # EXIT_PENDING — the only state left
                result.alerts.append(
                    FsmAlert(
                        code="UNCERTAIN_EXIT",
                        track_id=track_id,
                        ts=ts,
                        vehicle_key=track.vehicle_key,
                        detail="track lost from EXIT_PENDING; count stands until reviewed",
                    )
                )
                track.state = LOST_PREFIX + track.state
