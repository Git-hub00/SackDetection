"""Session lifecycle — FS-401…FS-405 (vehicles, sessions, manual control) and
FS-501…FS-503 (one session per area, primary-only commit, failover).

One coordinator owns one **loading area**. Every camera assigned to the area
reports into it, and it answers the only question the commit path may ask:
*which session does this event belong to, if any?* (FS-503 — one session per
area regardless of how many cameras see it.)

The decision logic here is pure: reports in, :class:`TickResult` out. Durable
writes go through the :class:`SessionStore` protocol, so the whole lifecycle is
provable in CI against an in-memory store and separately against PostgreSQL.

Four rules shape almost every branch below, and each exists because the naive
alternative loses counts silently — the one failure this product cannot have:

1. **Absence is only credible when a healthy camera is looking.** A vehicle
   sighting from a degraded camera still proves presence (positive evidence is
   safe to trust), but *not seeing* a vehicle proves nothing unless some camera
   in the area is healthy. Otherwise an offline camera reads as "vehicle left",
   the session finalizes mid-load, and the remaining sacks are counted nowhere
   (BR-19: never assume zero movement in a gap).
2. **A count event never has nowhere to go.** The auto-start trigger (BR-11) and
   the first committed count can arrive in the same frame. Dropping an event
   because the session did not exist yet would undercount with no trace, so
   :meth:`SessionCoordinator.session_for_event` opens the session retroactively
   instead — and refuses in exactly the one case the BRD forbids outright: sack
   movement with no vehicle present at all (BR-12).
3. **A marginal vehicle match is never treated as the same vehicle.** Merging
   two trucks into one finalized record corrupts data that is immutable
   afterwards (FS-1002); a duplicate session is visibly wrong and fixable. A
   match below ``reassoc_match_min`` therefore opens a new session and raises
   UNCERTAIN_ASSIGNMENT rather than guessing (FR-302/BR-16 principle).
4. **Some camera is always Primary.** FS-501 makes the Primary the only committer,
   which is also how FR-303 (cross-camera identity) is satisfied: rather than trying
   to match one physical sack across three views — which no 2D tracker does reliably
   — only one camera per area may commit, so three cameras seeing one sack still
   produce one count. FR-503's simultaneous vehicles are kept apart by area and by
   vehicle track, so two trucks loading at once hold two independent live counts.
   so an area with no Primary counts nothing at all. If configuration leaves one
   unset, this coordinator elects the first healthy camera and says so, rather
   than sitting silent.

Time base: every duration here is real-world (FS-402's 5 s / 15 s, FS-403's
30 min, FS-502's 10 s), so this machine runs on the **system clock** — unlike the
counting FSM, which runs on media time. Feeding media time here would finalize
sessions 8× too early on a file replayed at 8×.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

import numpy as np
import structlog

from app.core.timebase import utc_from_ts

log = structlog.get_logger("sessions")

# FS-402 session states. PROCESSING/FAILED belong to uploads (FS-803) and never
# appear here.
MONITORING = "MONITORING"
ACTIVE = "ACTIVE"
DEPARTING = "DEPARTING"
COMPLETED = "COMPLETED"

AUTO = "AUTO"
MANUAL = "MANUAL"

#: FS-405 — a manual session started with no vehicle in view.
NO_VEHICLE_LABEL = "Vehicle —"

# Note kinds recorded on sessions.notes; FS-1002 keeps them in the record.
NOTE_VEHICLE_RETURNED = "VEHICLE_RETURNED"
NOTE_VEHICLE_REPLACED = "VEHICLE_REPLACED"
NOTE_HANDOVER = "HANDOVER"
NOTE_PRIMARY_ELECTED = "PRIMARY_ELECTED"
NOTE_PRIMARY_SET = "PRIMARY_SET"
NOTE_MANUAL_START = "MANUAL_START"
NOTE_MANUAL_END = "MANUAL_END"
NOTE_MODE_CHANGED = "MODE_CHANGED"
NOTE_RETRO_OPEN = "RETRO_OPEN"
NOTE_ACTIVITY_DURING_DEPARTING = "ACTIVITY_DURING_DEPARTING"
NOTE_PREEXISTING_SACKS = "PREEXISTING_SACKS"
NOTE_BLIND_WINDOW = "BLIND_WINDOW"
NOTE_UNVERIFIED_FINALIZE = "UNVERIFIED_FINALIZE"

MatchVerdict = Literal["match", "ambiguous", "different"]


@dataclass(frozen=True)
class VehicleSignature:
    """Appearance + size fingerprint for FS-403 re-association.

    ``histogram`` is L1-normalised, so :meth:`similarity` (histogram
    intersection) lands in [0, 1] with no further scaling.
    """

    histogram: tuple[float, ...]
    area: float

    def similarity(self, other: VehicleSignature) -> float:
        if not self.histogram or len(self.histogram) != len(other.histogram):
            # Different bin counts cannot be compared; claiming similarity 0
            # (rather than raising) keeps a mixed-configuration deployment
            # counting — it just never merges sessions on appearance.
            return 0.0
        return float(sum(min(a, b) for a, b in zip(self.histogram, other.histogram, strict=True)))

    def size_delta(self, other: VehicleSignature) -> float:
        """Relative area difference in [0, 1]; 0.0 means identical size."""
        largest = max(self.area, other.area)
        if largest <= 0.0:
            return 1.0
        return abs(self.area - other.area) / largest


def signature_from_crop(
    image: np.ndarray,
    bbox: tuple[float, float, float, float],
    *,
    bins: int = 8,
) -> VehicleSignature | None:
    """Coarse colour fingerprint of a vehicle crop, or ``None`` if unusable.

    ``None`` is not a soft failure: a vehicle with no signature can never be a
    *confident* re-association match (see :meth:`SessionCoordinator._match`),
    because size alone happily equates two different trucks of similar size.
    """
    height, width = image.shape[:2]
    x1 = max(0, int(bbox[0]))
    y1 = max(0, int(bbox[1]))
    x2 = min(width, int(round(bbox[2])))
    y2 = min(height, int(round(bbox[3])))
    if x2 <= x1 or y2 <= y1:
        return None
    crop = image[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    channels = crop.reshape(-1, crop.shape[-1]) if crop.ndim == 3 else crop.reshape(-1, 1)
    counts: list[float] = []
    for index in range(channels.shape[1]):
        hist, _ = np.histogram(channels[:, index], bins=bins, range=(0, 256))
        counts.extend(float(v) for v in hist)
    total = sum(counts)
    if total <= 0.0:
        return None
    return VehicleSignature(
        histogram=tuple(v / total for v in counts),
        area=float((x2 - x1) * (y2 - y1)),
    )


@dataclass(frozen=True)
class VehicleSighting:
    track_id: int
    bbox: tuple[float, float, float, float]
    signature: VehicleSignature | None = None


@dataclass(frozen=True)
class CameraReport:
    """One camera's view of its area at one instant.

    ``healthy`` means the camera is usable *right now* — not OFFLINE, not
    POOR_VIEW, not below the quality floor. It gates whether this report's
    **absence** of vehicles is believable; ``vehicles`` is trusted for presence
    either way (rule 1).
    """

    camera_id: int
    ts: float  # system clock (DR-104)
    healthy: bool
    vehicles: list[VehicleSighting] = field(default_factory=list)
    #: A sack track reached INSIDE_PENDING for a present vehicle — the BR-11
    #: auto-start trigger. Parking alone must never set this.
    load_activity: bool = False
    #: Sack track id → owning vehicle key for tracks already inside the interior
    #: zone. Read only when a session opens (FS-404).
    sacks_inside: Mapping[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionNote:
    kind: str
    message: str
    ts: float

    def as_json(self) -> dict:
        return {"kind": self.kind, "message": self.message, "at": utc_from_ts(self.ts).isoformat()}


@dataclass(frozen=True)
class SessionAlert:
    code: str  # FS-601 catalogue
    severity: str  # "red" | "orange"
    message: str
    ts: float
    camera_id: int | None = None


@dataclass(frozen=True)
class GhostRegistration:
    """FS-404 — sacks already inside the bed when the session opened.

    The caller registers these with the named camera's counting FSM so their
    later movement contributes 0 and their exit emits an INFO note, never a −1.
    """

    camera_id: int
    ts: float
    tracks: Mapping[int, str]


@dataclass(frozen=True)
class BlindWindow:
    """A period in which no healthy camera watched the area (FS-502 → BR-19)."""

    started_at: float
    ended_at: float
    camera_ids: tuple[int, ...]

    @property
    def duration_s(self) -> float:
        return self.ended_at - self.started_at


@dataclass
class TickResult:
    """What one input did. Mutable by design — the evaluation fills it in."""

    status: str
    session_id: int | None = None
    opened: bool = False
    reopened: bool = False
    departing: bool = False
    completed: bool = False
    blind: bool = False
    promoted_camera_id: int | None = None
    demoted_camera_id: int | None = None
    notes: list[SessionNote] = field(default_factory=list)
    alerts: list[SessionAlert] = field(default_factory=list)
    ghosts: list[GhostRegistration] = field(default_factory=list)
    blind_windows: list[BlindWindow] = field(default_factory=list)


class _SessionsCfgLike(Protocol):
    """The config fields this service reads — typed so a renamed key fails
    statically instead of at runtime."""

    t_vehicle_absent_s: float
    t_vehicle_confirm_s: float
    t_finalize_s: float
    t_reassociate_min: float
    t_primary_unhealthy_s: float
    failover_cooldown_s: float
    reassoc_size_tolerance: float
    reassoc_match_min: float
    reassoc_ambiguous_min: float


@dataclass
class SessionParams:
    """FSD §13 ``sessions`` keys. ``from_config`` is the production constructor."""

    t_vehicle_absent_s: float = 5.0
    #: SAC-104 — seconds of continuous vehicle presence before an auto session
    #: opens (BR-11 relaxed). Time-based so it survives the adaptive sampling
    #: that varies FPS; a flicker resets it (see ``_step_monitoring``).
    t_vehicle_confirm_s: float = 3.0
    t_finalize_s: float = 15.0
    t_reassociate_s: float = 1800.0
    t_primary_unhealthy_s: float = 10.0
    failover_cooldown_s: float = 30.0
    reassoc_size_tolerance: float = 0.35
    reassoc_match_min: float = 0.72
    reassoc_ambiguous_min: float = 0.55

    @classmethod
    def from_config(cls, sessions: _SessionsCfgLike) -> SessionParams:
        return cls(
            t_vehicle_absent_s=sessions.t_vehicle_absent_s,
            t_vehicle_confirm_s=sessions.t_vehicle_confirm_s,
            t_finalize_s=sessions.t_finalize_s,
            # The only unit conversion in this file; config states minutes.
            t_reassociate_s=sessions.t_reassociate_min * 60.0,
            t_primary_unhealthy_s=sessions.t_primary_unhealthy_s,
            failover_cooldown_s=sessions.failover_cooldown_s,
            reassoc_size_tolerance=sessions.reassoc_size_tolerance,
            reassoc_match_min=sessions.reassoc_match_min,
            reassoc_ambiguous_min=sessions.reassoc_ambiguous_min,
        )

    @property
    def report_stale_s(self) -> float:
        """After this long, a camera's last report stops counting as evidence.

        Deliberately derived from ``t_vehicle_absent_s`` rather than being its
        own key: the FSD names no such threshold, and a camera that has not
        spoken for longer than the absence window is not evidence of anything.
        Without it, a crashed worker's final report would assert "vehicle
        present" forever and the session would never finalize.
        """
        return self.t_vehicle_absent_s


@dataclass(frozen=True)
class OpenSessionSpec:
    area_id: int
    vehicle_label: str
    started_at: datetime
    mode: str
    preexisting_sacks: bool


class SessionStore(Protocol):
    """Durable side of the lifecycle. Each method is one transaction."""

    def allocate_vehicle_label(self, local_day: date) -> str:
        """FS-401 — next ``Vehicle N`` for the given local calendar day.

        Must be atomic: two areas allocating in the same instant may not
        receive the same label.
        """
        ...

    def open_session(self, spec: OpenSessionSpec) -> int: ...

    def set_status(
        self,
        session_id: int,
        status: str,
        *,
        ended_at: datetime | None = None,
        finalized_at: datetime | None = None,
        clear_end: bool = False,
    ) -> None: ...

    def append_note(self, session_id: int, note: SessionNote) -> None: ...

    def raise_alert(self, alert: SessionAlert, session_id: int | None) -> None: ...

    def set_primary_camera(self, area_id: int, camera_id: int) -> None: ...

    def record_gap(self, camera_id: int, window: BlindWindow, session_id: int | None) -> None: ...


@dataclass
class _Completed:
    """A finalized session still inside its FS-403 re-association window."""

    session_id: int
    vehicle_label: str
    signature: VehicleSignature | None
    finalized_at: float


class SessionCoordinator:
    """The session state machine for one loading area (FS-402, FS-503)."""

    def __init__(
        self,
        *,
        area_id: int,
        store: SessionStore,
        params: SessionParams | None = None,
        timezone: str = "UTC",
        primary_camera_id: int | None = None,
        mode: str = AUTO,
    ) -> None:
        if mode not in (AUTO, MANUAL):
            raise ValueError(f"mode must be {AUTO} or {MANUAL}, got {mode!r}")
        self.area_id = area_id
        self.params = params or SessionParams()
        self._store = store
        self._tz = ZoneInfo(timezone)
        self.primary_camera_id = primary_camera_id
        self.mode = mode

        self.status = MONITORING
        self.session_id: int | None = None
        self.vehicle_label: str | None = None
        self.preexisting_sacks = False

        self._reports: dict[int, CameraReport] = {}
        self._signature: VehicleSignature | None = None
        self._vehicle_last_seen: float | None = None
        # SAC-104 — onset of the current *continuous* vehicle presence while
        # MONITORING. Distinct from ``_vehicle_last_seen`` (which is the most
        # recent sighting): this is dated once, when presence begins, and is
        # cleared the moment a tick sees no vehicle, so a flicker never
        # accumulates toward the confirmation threshold. Only meaningful in
        # MONITORING; a session's own timers take over once it is ACTIVE.
        self._vehicle_present_since: float | None = None
        self._departing_since: float | None = None
        self._recent: list[_Completed] = []
        self._blind_since: float | None = None
        self._blind_cameras: set[int] = set()
        self._session_had_blind_window = False
        self._primary_unhealthy_since: float | None = None
        self._last_promotion_ts: float | None = None
        self._ghosts_done = False
        # One UNCERTAIN_ASSIGNMENT per departing episode. Without this latch a
        # 15 s finalization with an ambiguous vehicle in view raises an alert on
        # every frame of every camera — and a review queue with 200 copies of
        # one doubt is a queue nobody reads (the FS-604 signal drowns).
        self._ambiguity_alerted = False

    # -------------------------------------------------------------- FS-501 API

    def is_primary(self, camera_id: int) -> bool:
        """FS-501 — only this camera's engine may commit for the area."""
        return self.primary_camera_id == camera_id

    def set_primary_camera(self, camera_id: int, ts: float) -> TickResult:
        """Operator/configuration path. Automatic promotion is FS-502, below."""
        result = self._result()
        previous = self.primary_camera_id
        if previous == camera_id:
            return result
        self.primary_camera_id = camera_id
        self._primary_unhealthy_since = None
        self._store.set_primary_camera(self.area_id, camera_id)
        result.promoted_camera_id = camera_id
        result.demoted_camera_id = previous
        self._note(result, NOTE_PRIMARY_SET, ts, f"primary camera set to {camera_id} by operator")
        return result

    def set_mode(self, mode: str, ts: float) -> TickResult:
        """FS-405 — Automatic or Manual per loading area."""
        if mode not in (AUTO, MANUAL):
            raise ValueError(f"mode must be {AUTO} or {MANUAL}, got {mode!r}")
        result = self._result()
        if mode == self.mode:
            return result
        self.mode = mode
        # The record must show which mode produced the count (FS-702/FS-1002).
        self._note(result, NOTE_MODE_CHANGED, ts, f"area mode changed to {mode}")
        return result

    # ------------------------------------------------------------- main inputs

    def observe(self, report: CameraReport) -> TickResult:
        """Absorb one camera's view and advance the lifecycle."""
        previous = self._reports.get(report.camera_id)
        if previous is not None and report.ts < previous.ts:
            # A worker whose clock jumped backwards must not rewind the area's
            # timers; the newest report wins and the stale one is dropped.
            log.warning(
                "report_out_of_order",
                camera_id=report.camera_id,
                ts=report.ts,
                previous_ts=previous.ts,
            )
            return self._result()
        self._reports[report.camera_id] = report
        return self._evaluate(report.ts)

    def tick(self, ts: float) -> TickResult:
        """Advance timers with no new frame — a camera going quiet is an input."""
        return self._evaluate(ts)

    # -------------------------------------------------------------- evaluation

    def _evaluate(self, ts: float) -> TickResult:
        result = self._result()
        self._prune_recent(ts)

        fresh = self._fresh(ts)
        seeing = [r for r in fresh if r.healthy]
        vehicles = [v for r in fresh for v in r.vehicles]
        blind = not seeing
        result.blind = blind

        self._track_blind(ts, blind, result)
        self._maybe_promote(ts, fresh, result)

        if vehicles:
            # Dated from the sighting itself, not from this tick: crediting a
            # 1 s-old report as "seen now" quietly stretches every presence and
            # pushes the departure threshold past the value BR-15 was tuned to.
            self._vehicle_last_seen = max(r.ts for r in fresh if r.vehicles)

        if self.status == MONITORING:
            self._step_monitoring(ts, fresh, vehicles, result)
        elif self.status == ACTIVE:
            self._step_active(ts, vehicles, blind, result)
        elif self.status == DEPARTING:
            self._step_departing(ts, vehicles, result)

        result.status = self.status
        if result.session_id is None:
            result.session_id = self.session_id
        return result

    def _step_monitoring(
        self,
        ts: float,
        fresh: list[CameraReport],
        vehicles: list[VehicleSighting],
        result: TickResult,
    ) -> None:
        if not vehicles:
            # Presence is broken this tick, so the confirmation debounce restarts
            # from scratch: a one-frame/flicker detection must never accumulate
            # toward the confirm threshold (SAC-104 rule 18).
            self._vehicle_present_since = None
            return
        candidate = self._best_signature(vehicles)
        target, ambiguous = self._reopen_target(candidate)
        # FS-403 reopens on the vehicle's RETURN, not on its next load: the
        # alternative splits one truck's load across two records, which BR-14
        # exists to prevent. Reopen is unchanged and needs no confirmation — the
        # vehicle was already established as this session's when it first opened.
        if target is not None:
            self._vehicle_present_since = None
            self._do_reopen(ts, target, candidate, result)
            return
        # Date the start of continuous presence from the sighting itself (mirrors
        # `_vehicle_last_seen`), fixed once until presence breaks. Time-based, so
        # the confirmation window is measured in real seconds regardless of how
        # many frames the adaptive sampler delivered inside it.
        if self._vehicle_present_since is None:
            self._vehicle_present_since = min(r.ts for r in fresh if r.vehicles)
        if self.mode == MANUAL:
            return  # FS-405: auto-start disabled; manual_start still works.
        # SAC-104 — BR-11 CHANGED, by explicit owner request, from "a parked
        # vehicle alone never starts a session" to "a CONFIRMED vehicle presence
        # starts a session". A session now opens on EITHER trigger:
        #   * confirmed presence — the vehicle has been continuously present for
        #     t_vehicle_confirm_s (the debounce that keeps a flicker from opening
        #     a session, rule 18); or
        #   * load activity — a sack already reached INSIDE_PENDING for a present
        #     vehicle, which is definitive evidence of loading and confirms at
        #     once. This is the pre-SAC-104 auto-start trigger, kept intact.
        # The load-activity SIGNAL is untouched everywhere else; only this START
        # gate is relaxed. No ambiguity alert is raised before a session opens —
        # nothing has been decided yet, and alerting per idle tick buries the queue.
        # Measure the presence from the vehicle's OWN sightings — newest sighting minus
        # first — NOT from wall-clock-since-first. A single detection keeps its stored
        # report "fresh" for report_stale_s (= t_vehicle_absent_s, 5 s) which is LONGER
        # than the 3 s confirm window, so `ts - _vehicle_present_since` would confirm a
        # ONE-FRAME vehicle the moment 3 s of clock passed — even if it was never seen
        # again — whenever a tick (a quiet camera, an adaptive-sampling gap, another
        # camera's report) advanced the clock while that lone report was still fresh.
        # `_vehicle_last_seen` is max(r.ts for r in fresh if r.vehicles), refreshed this
        # tick above, so a lone/stuck frame has last_seen == present_since (span 0, never
        # confirms) while a genuinely continuous presence advances last_seen and confirms
        # after t_vehicle_confirm_s of REAL sightings — robust to adaptive sampling, and
        # tied to the same "latest sighting" quantity BR-15 uses for departure.
        # `_vehicle_last_seen` is set by `tick()` under the same `vehicles` truthiness that
        # got us past this method's own `if not vehicles: return`, so on this path it always
        # holds a real time. That invariant lives across two methods and nothing but reading
        # both enforces it, so it is checked here rather than assumed. A missing time
        # confirms nothing, which is the safe direction: presence auto-start is declined and
        # the load-activity trigger below is untouched.
        last_seen = self._vehicle_last_seen
        confirmed = (
            last_seen is not None
            and last_seen - self._vehicle_present_since >= self.params.t_vehicle_confirm_s
        )
        if not confirmed and not any(r.load_activity for r in fresh):
            return
        # Deliberately not gated on `blind`: a POOR_VIEW camera that still sees
        # loading gets a session (flagged as unverified at finalize) rather than
        # counts with nowhere to go. Once this opens, status becomes ACTIVE and
        # `_step_monitoring` no longer runs for this vehicle, so a single presence
        # yields exactly one session (rule 19); a second is impossible while ACTIVE
        # (rule 20, dispatched by status in `_evaluate`).
        self._open(ts, fresh, candidate, result, trigger="auto")
        if ambiguous:
            self._alert_ambiguous_reassociation(result, ts)

    def _step_active(
        self,
        ts: float,
        vehicles: list[VehicleSighting],
        blind: bool,
        result: TickResult,
    ) -> None:
        if vehicles:
            return  # BR-13: a loading pause with the vehicle present changes nothing.
        if blind:
            return  # Not evidence of departure — we cannot see (rule 1).
        last_seen = self._vehicle_last_seen
        if last_seen is None:
            # Only reachable from a manual start with no vehicle in view
            # (FS-405). Absence cannot finalize a session whose vehicle was
            # never seen; the operator ends it with End Loading.
            return
        if ts - last_seen > self.params.t_vehicle_absent_s:
            self.status = DEPARTING
            self._departing_since = ts
            self._ambiguity_alerted = False
            if self.session_id is not None:
                self._store.set_status(self.session_id, DEPARTING, ended_at=utc_from_ts(ts))
            result.departing = True

    def _step_departing(
        self, ts: float, vehicles: list[VehicleSighting], result: TickResult
    ) -> None:
        if vehicles:
            self._departing_vehicle_seen(ts, vehicles, result)
            return
        started = self._departing_since
        if started is None:  # defensive: entering DEPARTING always sets the timer
            self._departing_since = ts
            return
        if ts - started >= self.params.t_finalize_s:
            self._finalize(ts, result)

    def _departing_vehicle_seen(
        self, ts: float, vehicles: list[VehicleSighting], result: TickResult
    ) -> None:
        """A vehicle is back in the area while we were finalizing (FS-403)."""
        candidate = self._best_signature(vehicles)
        verdict = self._match(self._signature, candidate)
        if verdict == "match":
            self.status = ACTIVE
            self._departing_since = None
            if candidate is not None:
                self._signature = candidate
            if self.session_id is not None:
                self._store.set_status(self.session_id, ACTIVE, clear_end=True)
            self._note(result, NOTE_VEHICLE_RETURNED, ts, "vehicle returned during finalization")
            return
        if verdict == "ambiguous":
            # Do not guess: keep finalizing this session and flag the doubt once
            # so a human can merge the records if it really was the same truck.
            if not self._ambiguity_alerted:
                self._ambiguity_alerted = True
                self._alert(
                    result,
                    "UNCERTAIN_ASSIGNMENT",
                    "orange",
                    "A vehicle returned during finalization but could not be confidently "
                    "matched to this session's vehicle",
                    ts,
                )
            return
        # A confidently different vehicle occupies the bay, so ours cannot move
        # any more sacks and the quiet period has served its purpose. Finalize
        # now; the new vehicle opens its own session on its own load activity,
        # keeping one session per area (FS-503).
        self._note(result, NOTE_VEHICLE_REPLACED, ts, "a different vehicle entered the area")
        self._finalize(ts, result)

    # --------------------------------------------------------------- lifecycle

    def _reopen_target(self, candidate: VehicleSignature | None) -> tuple[_Completed | None, bool]:
        """Best confident FS-403 match, plus whether any near-miss was seen.

        Pure: no state change, no alert. The callers decide, so the ambiguity
        alert is raised exactly once — when a new session is actually opened —
        instead of on every tick a truck happens to be in view.
        """
        best: _Completed | None = None
        best_score = -1.0
        ambiguous = False
        for entry in self._recent:
            verdict = self._match(entry.signature, candidate)
            if verdict == "match":
                # A "match" verdict implies both signatures exist (_match returns
                # "ambiguous" when either is None). Checked rather than asserted:
                # an assert vanishes under python -O, and this narrows a type.
                if entry.signature is None or candidate is None:  # pragma: no cover - unreachable
                    continue
                score = entry.signature.similarity(candidate)
                if score > best_score:
                    best, best_score = entry, score
            elif verdict == "ambiguous":
                ambiguous = True
        return best, ambiguous

    def _do_reopen(
        self,
        ts: float,
        target: _Completed,
        candidate: VehicleSignature | None,
        result: TickResult,
    ) -> None:
        """Continue a completed session for a returning vehicle (BR-14, FS-403)."""
        self._recent.remove(target)
        self.session_id = target.session_id
        self.vehicle_label = target.vehicle_label
        self.status = ACTIVE
        self._departing_since = None
        self._vehicle_last_seen = ts
        self._signature = candidate or target.signature
        self._session_had_blind_window = self._blind_since is not None
        self._ambiguity_alerted = False
        # Ghosts are NOT re-registered: this session's pre-existing sacks were
        # established when it first opened, and re-registering would turn sacks
        # it legitimately counted into zero-contribution ghosts — every one of
        # them then leaving without the matching −1.
        self._ghosts_done = True
        self._store.set_status(target.session_id, ACTIVE, clear_end=True)
        result.reopened = True
        result.session_id = target.session_id
        self._note(result, NOTE_VEHICLE_RETURNED, ts, "vehicle returned; session reopened")
        log.info("session_reopened", session_id=target.session_id, area_id=self.area_id)

    def _alert_ambiguous_reassociation(self, result: TickResult, ts: float) -> None:
        self._alert(
            result,
            "UNCERTAIN_ASSIGNMENT",
            "orange",
            "A vehicle resembling a recently completed session's vehicle returned but could "
            "not be confidently matched; it was not merged into that session",
            ts,
        )

    def _open(
        self,
        ts: float,
        fresh: list[CameraReport],
        candidate: VehicleSignature | None,
        result: TickResult,
        *,
        trigger: str,
        label: str | None = None,
        with_ghosts: bool = True,
    ) -> None:
        ghosts = self._collect_ghosts(fresh, ts) if with_ghosts else []
        preexisting = any(g.tracks for g in ghosts)
        # A label is consumed before the insert; if the insert then fails the
        # number is skipped. Monotonic-with-gaps is the right trade — reusing a
        # label would put two vehicles under one name in the same day.
        vehicle_label = label or self._store.allocate_vehicle_label(self._local_day(ts))
        session_id = self._store.open_session(
            OpenSessionSpec(
                area_id=self.area_id,
                vehicle_label=vehicle_label,
                started_at=utc_from_ts(ts),
                mode=self.mode,
                preexisting_sacks=preexisting,
            )
        )
        self.session_id = session_id
        self.vehicle_label = vehicle_label
        self.status = ACTIVE
        self.preexisting_sacks = preexisting
        self._signature = candidate
        self._departing_since = None
        # Presence has been consumed into a session; the confirm debounce is only
        # meaningful in MONITORING, and starts clean when the area returns there.
        self._vehicle_present_since = None
        # A session that opens while the area is already unwatched is unverified
        # from its first frame, not only from the next blind tick.
        self._session_had_blind_window = self._blind_since is not None
        self._ambiguity_alerted = False
        self._ghosts_done = True
        result.opened = True
        result.session_id = session_id
        result.ghosts.extend(ghosts)
        if preexisting:
            # FS-404/BR-10: the count starts at 0 and reflects only this
            # session's events; the note explains why the bed is not empty at 0.
            self._note(
                result,
                NOTE_PREEXISTING_SACKS,
                ts,
                f"{sum(len(g.tracks) for g in ghosts)} sack(s) already in the bed at session "
                "start; recorded as pre-existing, count starts at 0",
            )
        log.info(
            "session_opened",
            session_id=session_id,
            area_id=self.area_id,
            vehicle_label=vehicle_label,
            trigger=trigger,
            preexisting_sacks=preexisting,
        )

    def _finalize(self, ts: float, result: TickResult) -> None:
        """COMPLETED and back to MONITORING; notes are written before state clears."""
        session_id = self.session_id
        if session_id is not None:
            if self._session_had_blind_window:
                # BR-19/FS-1103: this count is not fully verified and the record
                # must say so rather than reading as a clean total.
                self._note(
                    result,
                    NOTE_UNVERIFIED_FINALIZE,
                    ts,
                    "no healthy camera watched part of this session — count may be incomplete",
                )
                self._alert(
                    result,
                    "MISSING_VIDEO",
                    "red",
                    "Unverified / Missing Video — the area was unwatched during this session",
                    ts,
                )
            self._store.set_status(
                session_id, COMPLETED, ended_at=utc_from_ts(ts), finalized_at=utc_from_ts(ts)
            )
            self._recent.append(
                _Completed(
                    session_id=session_id,
                    vehicle_label=self.vehicle_label or NO_VEHICLE_LABEL,
                    signature=self._signature,
                    finalized_at=ts,
                )
            )
        result.completed = True
        result.session_id = session_id
        log.info("session_completed", session_id=session_id, area_id=self.area_id)
        # The area returns to monitoring; the completed session stays
        # re-associable for t_reassociate (FS-403).
        self.status = MONITORING
        self.session_id = None
        self.vehicle_label = None
        self.preexisting_sacks = False
        self._departing_since = None
        self._vehicle_last_seen = None
        # Fresh MONITORING cycle: any lingering confirm debounce must not carry
        # a pre-finalize timestamp into the next vehicle's confirmation.
        self._vehicle_present_since = None
        self._signature = None
        self._ghosts_done = False
        self._session_had_blind_window = False
        self._ambiguity_alerted = False

    # -------------------------------------------------------- FS-405 manual UI

    def manual_start(self, ts: float) -> TickResult:
        """Start Loading — binds to the present vehicle, or "Vehicle —" if none."""
        result = self._result()
        if self.status in (ACTIVE, DEPARTING):
            # Already loading: a second Start must not orphan the open session.
            if self.status == DEPARTING:
                self.status = ACTIVE
                self._departing_since = None
                self._vehicle_last_seen = ts
                if self.session_id is not None:
                    self._store.set_status(self.session_id, ACTIVE, clear_end=True)
            self._note(result, NOTE_MANUAL_START, ts, "operator pressed Start on an open session")
            result.status = self.status
            result.session_id = self.session_id
            return result

        fresh = self._fresh(ts)
        result.blind = not any(r.healthy for r in fresh)
        vehicles = [v for r in fresh for v in r.vehicles]
        candidate = self._best_signature(vehicles)
        if vehicles:
            self._vehicle_last_seen = ts
            target, ambiguous = self._reopen_target(candidate)
            if target is not None:
                self._do_reopen(ts, target, candidate, result)
            else:
                self._open(ts, fresh, candidate, result, trigger="manual")
                if ambiguous:
                    self._alert_ambiguous_reassociation(result, ts)
        else:
            self._open(ts, fresh, None, result, trigger="manual", label=NO_VEHICLE_LABEL)
        self._note(result, NOTE_MANUAL_START, ts, "operator pressed Start Loading")
        result.status = self.status
        return result

    def manual_end(self, ts: float) -> TickResult:
        """End Loading — immediate COMPLETED, skipping DEPARTING."""
        result = self._result()
        if self.session_id is None:
            return result
        self._note(result, NOTE_MANUAL_END, ts, "operator pressed End Loading")
        self._finalize(ts, result)
        result.status = self.status
        return result

    # ------------------------------------------------------------- commit path

    def session_for_event(self, ts: float) -> int | None:
        """The session a count event belongs to, or ``None`` if it must not commit.

        ``None`` happens in exactly one situation: no vehicle is present, which
        BR-12 says produces no session and no count. In every other case this
        returns a session — opening one retroactively if need be — because a
        dropped event is an invisible undercount (rule 2).
        """
        if self.status in (ACTIVE, DEPARTING):
            if self.status == DEPARTING:
                # BR-15: the quiet period must confirm *no further sack
                # movement*, so activity restarts it instead of racing it.
                self.status = ACTIVE
                self._departing_since = None
                if self.session_id is not None:
                    self._store.set_status(self.session_id, ACTIVE, clear_end=True)
                    self._store.append_note(
                        self.session_id,
                        SessionNote(
                            NOTE_ACTIVITY_DURING_DEPARTING,
                            "sack movement during finalization — session kept open",
                            ts,
                        ),
                    )
            return self.session_id

        fresh = self._fresh(ts)
        vehicles = [v for r in fresh for v in r.vehicles]
        if not vehicles:
            log.info("event_without_vehicle_ignored", area_id=self.area_id, ts=ts)
            return None  # BR-12
        result = self._result()
        self._vehicle_last_seen = ts
        candidate = self._best_signature(vehicles)
        target, ambiguous = self._reopen_target(candidate)
        if target is not None:
            self._do_reopen(ts, target, candidate, result)
        else:
            # No ghosts on this path: a committed count proves loading is under
            # way, so the sacks in the bed belong to this session. Ghosting them
            # would silence the −1 for the very sack that just counted +1.
            self._open(ts, fresh, candidate, result, trigger="event", with_ghosts=False)
            if ambiguous:
                self._alert_ambiguous_reassociation(result, ts)
            if self.session_id is not None:
                self._store.append_note(
                    self.session_id,
                    SessionNote(
                        NOTE_RETRO_OPEN,
                        "session opened by the first committed count of this vehicle",
                        ts,
                    ),
                )
        return self.session_id

    # ------------------------------------------------------------ FS-502 failover

    def _maybe_promote(self, ts: float, fresh: list[CameraReport], result: TickResult) -> None:
        primary = self.primary_camera_id
        if primary is None:
            self._elect_primary(ts, fresh, result)
            return
        current = next((r for r in fresh if r.camera_id == primary), None)
        if current is not None and current.healthy:
            self._primary_unhealthy_since = None
            return
        if self._primary_unhealthy_since is None:
            # Onset-dated from the primary's own last report, not from when we
            # noticed: a worker that dies silently must not buy itself another
            # 10 s of unchallenged primacy.
            stale = self._reports.get(primary)
            onset = ts if current is not None else (stale.ts if stale is not None else ts)
            self._primary_unhealthy_since = min(onset, ts)
        if ts - self._primary_unhealthy_since <= self.params.t_primary_unhealthy_s:
            return
        if (
            self._last_promotion_ts is not None
            and ts - self._last_promotion_ts < self.params.failover_cooldown_s
        ):
            return  # anti-flap: a marginal camera must not ping-pong primacy
        replacement = next(
            (r.camera_id for r in fresh if r.healthy and r.camera_id != primary), None
        )
        if replacement is None:
            # FS-502: no healthy camera remains. BR-17/BR-19 behaviour is the
            # blind window recorded by _track_blind; primacy does not move to a
            # camera that also cannot see.
            return
        self.primary_camera_id = replacement
        self._primary_unhealthy_since = None
        self._last_promotion_ts = ts
        self._store.set_primary_camera(self.area_id, replacement)
        result.promoted_camera_id = replacement
        result.demoted_camera_id = primary
        self._note(
            result,
            NOTE_HANDOVER,
            ts,
            f"primary camera {primary} unhealthy — promoted camera {replacement}",
        )
        self._alert(
            result,
            "UNCERTAIN_HANDOVER",
            "orange",
            f"Counting moved from camera {primary} to camera {replacement}; track identities "
            "do not carry across cameras",
            ts,
            camera_id=replacement,
        )
        log.warning("primary_promoted", area_id=self.area_id, demoted=primary, promoted=replacement)

    def _elect_primary(self, ts: float, fresh: list[CameraReport], result: TickResult) -> None:
        """Rule 4 — an area with no Primary commits nothing at all."""
        replacement = next((r.camera_id for r in fresh if r.healthy), None)
        if replacement is None:
            return
        self.primary_camera_id = replacement
        self._last_promotion_ts = ts
        self._store.set_primary_camera(self.area_id, replacement)
        result.promoted_camera_id = replacement
        self._note(
            result,
            NOTE_PRIMARY_ELECTED,
            ts,
            f"no primary camera was configured for this area — elected camera {replacement}",
        )
        log.warning("primary_elected", area_id=self.area_id, promoted=replacement)

    # ----------------------------------------------------------------- helpers

    def _fresh(self, ts: float) -> list[CameraReport]:
        return [r for r in self._reports.values() if ts - r.ts <= self.params.report_stale_s]

    def _track_blind(self, ts: float, blind: bool, result: TickResult) -> None:
        if blind:
            if self._blind_since is None:
                # Date the window from the newest healthy report we ever had, so
                # the gap is not shortened by the time it took to notice.
                healthy_ts = [r.ts for r in self._reports.values() if r.healthy]
                self._blind_since = max(healthy_ts) if healthy_ts else ts
                self._blind_cameras = set(self._reports)
            self._blind_cameras.update(self._reports)
            if self.session_id is not None:
                self._session_had_blind_window = True
            return
        if self._blind_since is None:
            return
        window = BlindWindow(
            started_at=self._blind_since,
            ended_at=ts,
            camera_ids=tuple(sorted(self._blind_cameras)),
        )
        self._blind_since = None
        self._blind_cameras = set()
        if window.duration_s <= 0.0:
            return  # nothing durable to record for a zero-length window
        result.blind_windows.append(window)
        for camera_id in window.camera_ids:
            self._store.record_gap(camera_id, window, self.session_id)
        self._note(
            result,
            NOTE_BLIND_WINDOW,
            ts,
            f"no healthy camera watched this area for {window.duration_s:.1f} s",
        )

    def _collect_ghosts(self, fresh: list[CameraReport], ts: float) -> list[GhostRegistration]:
        if self._ghosts_done:
            return []
        return [
            GhostRegistration(camera_id=r.camera_id, ts=ts, tracks=dict(r.sacks_inside))
            for r in fresh
            if r.sacks_inside
        ]

    def _match(
        self, known: VehicleSignature | None, candidate: VehicleSignature | None
    ) -> MatchVerdict:
        """FS-403 verdict. Both gates must pass for a confident match.

        A missing signature can never be confident: size alone equates any two
        similar trucks, and a wrong merge corrupts an immutable record (rule 3).
        """
        if known is None or candidate is None:
            return "ambiguous"
        if known.size_delta(candidate) > self.params.reassoc_size_tolerance:
            return "different"
        score = known.similarity(candidate)
        if score >= self.params.reassoc_match_min:
            return "match"
        if score >= self.params.reassoc_ambiguous_min:
            return "ambiguous"
        return "different"

    def _best_signature(self, vehicles: list[VehicleSighting]) -> VehicleSignature | None:
        """The largest vehicle's signature — the one actually being loaded."""
        signatures = [v.signature for v in vehicles if v.signature is not None]
        if not signatures:
            return None
        return max(signatures, key=lambda s: s.area)

    def _prune_recent(self, ts: float) -> None:
        """Bound the re-association table by its own window (FS-403)."""
        self._recent = [
            entry
            for entry in self._recent
            if ts - entry.finalized_at <= self.params.t_reassociate_s
        ]

    def _local_day(self, ts: float) -> date:
        """FS-401 labels reset on the **plant's** calendar day, not UTC's."""
        return utc_from_ts(ts).astimezone(self._tz).date()

    def _result(self) -> TickResult:
        return TickResult(status=self.status, session_id=self.session_id)

    def _note(self, result: TickResult, kind: str, ts: float, message: str) -> None:
        """Record a note on the currently open session and report it upward.

        Written immediately rather than at the end of the tick: ``_finalize``
        clears ``session_id``, and a deferred write would attach the finalizing
        session's notes to nothing.
        """
        note = SessionNote(kind=kind, message=message, ts=ts)
        result.notes.append(note)
        target = self.session_id if self.session_id is not None else result.session_id
        if target is not None:
            self._store.append_note(target, note)

    def _alert(
        self,
        result: TickResult,
        code: str,
        severity: str,
        message: str,
        ts: float,
        *,
        camera_id: int | None = None,
    ) -> None:
        alert = SessionAlert(
            code=code, severity=severity, message=message, ts=ts, camera_id=camera_id
        )
        result.alerts.append(alert)
        target = self.session_id if self.session_id is not None else result.session_id
        self._store.raise_alert(alert, target)
