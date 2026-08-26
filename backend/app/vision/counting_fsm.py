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
from typing import Literal, Protocol

from app.vision.geometry import BBox, Box, Point, center, iou, overlap_area, width_fraction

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

# Float frame intervals accumulate; this absorbs the drift without ever
# shortening a dwell by a whole frame.
DWELL_EPSILON_S = 1e-6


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
    #: Whether this zone is a bed the operator TRACED (FS-103/OQ-18) rather than one
    #: derived from a detected vehicle (FS-306). Carried on the zone and not read from
    #: the calibration, because it is a property of the measurement this particular zone
    #: rests on, and `max_sack_bed_width_frac` is the one rule that needs to know.
    #:
    #: A traced bed is a real measurement of a real truck: the operator drew it on the
    #: picture and it does not move. A derived zone is 0.9 × whatever box the detector
    #: put round the truck this frame, so "0.8 of the zone" means 0.72 of a detection —
    #: a denominator that moves with the model. A rule that declines counts is allowed
    #: the first and not the second, and defaulting to False means a zone that never
    #: says where it came from is treated as the second.
    bed_traced: bool = False
    #: Whether the overlay draws this zone's box. False for the provisional full-frame
    #: region: it spans the whole picture, so a rectangle round it is only a border on the
    #: frame edge carrying an internal key ("frame-band") as its label — noise, not
    #: information. The zone still counts every sack inside it; only the drawing is
    #: suppressed. Every other zone (a traced bed, a vehicle-derived zone) stays drawn,
    #: because those DO mark out a part of the picture the operator benefits from seeing.
    draw: bool = True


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
    #: The box that crossed, in THIS frame's pixels, at the moment the count was decided.
    #:
    #: Carried so `pipeline._draft` — the only place that knows the frame size — can
    #: normalise it into the stored event, where cross-camera reconciliation needs a
    #: position it can compare. Pixels here and 0-1 there on purpose: the FSM is handed
    #: no frame size, and a normalisation done without one would be a guess.
    #:
    #: ``None`` for a hand-built event in a test that does not exercise position, and for
    #: any future caller that decides a count without a box behind it.
    bbox: BBox | None = None


@dataclass(frozen=True)
class FsmAlert:
    code: AlertCode
    track_id: int
    ts: float
    vehicle_key: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class FsmNote:
    kind: Literal[
        "GHOST_EXIT",
        "RELOAD_SUPPRESSED",
        "REMOVAL_SUPPRESSED",
        "DWELL_FORFEITED",
        "PREEXISTING_REDETECTED",
        "TOO_WIDE_FOR_ONE_SACK",
    ]
    track_id: int
    ts: float
    vehicle_key: str | None = None


@dataclass(frozen=True)
class StepResult:
    events: list[FsmEvent] = field(default_factory=list)
    alerts: list[FsmAlert] = field(default_factory=list)
    notes: list[FsmNote] = field(default_factory=list)


class _FsmCfgLike(Protocol):
    """The config fields this engine reads — typed so a renamed key fails
    statically instead of at runtime."""

    t_confirm_in_s: float
    t_confirm_out_s: float
    track_buffer_s: float
    iou_ambig: float
    occl_frac: float
    occl_secs: float
    max_dwell_credit_frames: float
    iou_ambig_exit_margin: float
    alert_cooldown_s: float
    lost_retention_s: float
    ghost_footprint_iou: float
    exit_continuity_iou: float


class _PipelineCfgLike(Protocol):
    fps: int
    conf_display: float
    conf_commit: float
    max_sack_bed_width_frac: float


@dataclass
class FsmParams:
    """FSD §13 keys relevant to counting; mirror config.fsm + config.pipeline.

    ``from_config`` is the only intended production constructor: every value
    here must come from ``config/config.yaml`` so validation can retune the
    engine without a code change (TDD §13).

    **Caller contract for ``nominal_interval_s``:** it must reflect the rate at
    which frames are ACTUALLY arriving, not only the configured rate. The
    sampler owns that value and must call
    :meth:`CountingFsm.set_nominal_interval` whenever it sheds or recovers
    (FSD §13 inference-overload row); a stale value re-introduces dwell
    inflation and its silently missed counts once the real rate drops below
    about a third of the configured one.
    """

    @classmethod
    def from_config(cls, fsm: _FsmCfgLike, pipeline: _PipelineCfgLike) -> FsmParams:
        return cls(
            t_confirm_in_s=fsm.t_confirm_in_s,
            t_confirm_out_s=fsm.t_confirm_out_s,
            track_buffer_s=fsm.track_buffer_s,
            iou_ambig=fsm.iou_ambig,
            occl_frac=fsm.occl_frac,
            occl_secs=fsm.occl_secs,
            conf_display=pipeline.conf_display,
            conf_commit=pipeline.conf_commit,
            nominal_interval_s=1.0 / pipeline.fps,
            max_dwell_credit_frames=fsm.max_dwell_credit_frames,
            iou_ambig_exit_margin=fsm.iou_ambig_exit_margin,
            alert_cooldown_s=fsm.alert_cooldown_s,
            lost_retention_s=fsm.lost_retention_s,
            ghost_footprint_iou=fsm.ghost_footprint_iou,
            exit_continuity_iou=fsm.exit_continuity_iou,
            max_sack_bed_width_frac=pipeline.max_sack_bed_width_frac,
            # Optional so a config predating the moving-only rule keeps the shipped default
            # rather than failing to load.
            min_load_travel_frac=getattr(fsm, "min_load_travel_frac", cls.min_load_travel_frac),
            min_travel_continuity_iou=getattr(
                fsm, "min_travel_continuity_iou", cls.min_travel_continuity_iou
            ),
        )

    t_confirm_in_s: float = 1.5
    t_confirm_out_s: float = 1.5
    track_buffer_s: float = 2.5
    iou_ambig: float = 0.6
    occl_frac: float = 0.5
    occl_secs: float = 3.0
    conf_display: float = 0.40
    conf_commit: float = 0.65
    # An ABSENCE must never be credited as presence, but the cap has to scale
    # with the sampling rate: an absolute cap inflates every dwell once the
    # pipeline sheds to a lower fps (FSD §13 inference-overload row), which
    # would silently stop counting short visits exactly when the system is
    # already degraded. Denominated in frames instead.
    nominal_interval_s: float = 1.0 / 12
    max_dwell_credit_frames: float = 3.0

    @property
    def max_dwell_credit_s(self) -> float:
        return self.max_dwell_credit_frames * self.nominal_interval_s

    # Ambiguity hysteresis: enter at iou_ambig, leave only below the margin, so
    # an IoU flickering across the threshold cannot restart an episode (and its
    # clip-bearing alert) every other frame.
    iou_ambig_exit_margin: float = 0.10
    # Minimum quiet time before the same track may raise another uncertainty.
    alert_cooldown_s: float = 5.0
    # How long a LOST_* track (and its dedup history) is retained; matches the
    # session re-association window so the table cannot grow without bound.
    lost_retention_s: float = 1800.0
    #: A brand-new track whose first box overlaps a known ghost's last box by at
    #: least this much IS that ghost, re-detected under a new id. 0 disables it.
    #:
    #: Measured on real mill footage: a camera looking into a truck bed sees the
    #: wall of already-stacked sacks, the detector finds two of them, drops them
    #: for a few seconds, finds them again — and the tracker, correctly, calls the
    #: re-detection a new object because the gap exceeded `track_buffer_s`. Each
    #: new id then earned its own +1. One stationary sack was counted three times
    #: in 148 seconds (t=1.8, t=48.4, t=118.5).
    #:
    #: `seen_outside` cannot catch this: under a fixed-bed calibration the zone is
    #: the whole frame, so nothing is ever observed outside it and the FS-404
    #: discriminator is vacuous by construction. Position is the evidence that is
    #: actually available.
    #:
    #: Sized so it cannot swallow a real load: IoU between boxes of very different
    #: size is bounded by their area ratio, and a carried sack is several times the
    #: area of one stacked in the wall behind it, so it cannot reach 0.5 against a
    #: pile footprint however precisely it passes over one.
    ghost_footprint_iou: float = 0.5
    #: A −1 says a counted sack left the bed. This is how much the observation that
    #: leaves has to overlap the same track's previous observation before that claim is
    #: believed. 0 disables the check.
    #:
    #: **Measured on the owner's own footage.** Over 3,726 consecutive observations of
    #: the same track id on clip 1 and 1,637 on clip 2, 98.1% and 95.0% overlap their
    #: predecessor at IoU >= 0.8: a sack carried across a bed at 12 fps moves a few
    #: pixels a frame, so the boxes sit almost on top of each other. Only 16 and 20
    #: pairs fall below 0.2, and every one inspected is the tracker's re-identification
    #: branch putting a live id onto a different object across the frame.
    #:
    #: One of those produced the only counting error on clip 1. A sack was counted at
    #: t=35.3 s, and at t=41.26 its id jumped from a box centred (218,161) to one
    #: centred (315,210) — the NEXT sack, still being carried up outside the bed, IoU
    #: 0.0, in a single frame. The engine read that as the counted sack leaving and
    #: booked −1 at t=42.8; FS-304 then refused the second sack's +1 as a duplicate.
    #: Two errors that cancel in the LOAD column and leave NET one short, with a
    #: `RELOAD_SUPPRESSED` note the only trace.
    #:
    #: **The default is "the boxes must overlap at all", not a fitted number.** 0.01 is
    #: how "greater than zero" is written in a float field that also uses 0 to mean off.
    #:
    #: It started at 0.2 — the tracker's own `min_iou`, the overlap at which it will call
    #: two boxes the same object without falling back to its distance gate — and it is
    #: NOT that any more, which an earlier draft of this project's config comment still
    #: claimed it was. That is a tidy argument and the product's own scenario table
    #: refuted it: `load_then_remove` glides a 24 px sack 20.6 px per frame, so
    #: consecutive boxes overlap at 0.076, and a perfectly legitimate exit was flagged.
    #: Real footage does not move like that —
    #: the measured 5,363 pairs above sit at 0.8+, about 0.04 box-lengths a frame — but a
    #: rule has to survive the fast case as well as the measured one, and a threshold
    #: chosen to sit just under 0.076 would be fitted to a fixture.
    #:
    #: Requiring only that the boxes touch keeps everything the measurement supports: the
    #: 20 real pairs at exactly 0.00 IoU are identity jumps, and the one that booked a
    #: wrong −1 is among them. Raise it towards 0.2 on footage where that is too lax.
    exit_continuity_iou: float = 0.01
    #: The widest a single sack box may be, as a fraction of the width of a bed the
    #: operator TRACED, before a +1 on it is declined. 0 disables the rule.
    #:
    #: **It applies to a traced bed and to nothing else** (`VehicleZone.bed_traced`).
    #: One sack is a bounded fraction of a truck bed, and a traced bed is the one thing
    #: about the truck somebody actually measured. The FS-306 default zone is not that:
    #: it is 0.9 × whichever box the detector drew round the truck this frame, so this
    #: bound applied there would be 0.72 of a detection on footage where nothing was
    #: measured at all. Restricting the rule removes that denominator rather than
    #: arguing about it, and it is what `core/settings.py` and `config/config.yaml` have
    #: claimed since the rule was written.
    #:
    #: `geometry.width_fraction` carries the figures. The short version, on the owner's
    #: two traced beds: the boxes that counted CORRECTLY span 0.23-0.36 (clip 1) and
    #: 0.47-0.65 (clip 2) at the frame they commit on, and the standing pile spans
    #: 0.85-1.00.
    #:
    #: How much this rule does differs enormously by camera, and the difference is not a
    #: detail. Counting TRACKED sack boxes whose centre falls inside the traced bed —
    #: the population this rule actually sees, which is not the raw detection set and is
    #: smaller — clip 1 has 0 of 441 over 0.80, its widest anything being 0.467, so the
    #: rule cannot fire on that camera at all; clip 2 has 219 of 373, fifty-nine per
    #: cent, and its widest is 1.043. On a camera like the second one this is refusing
    #: most of what the detector offers, and the commit-frame margin below is the whole of
    #: what keeps it from refusing a real sack as well.
    #:
    #: Those two denominators are stated because the same question has more than one
    #: honest answer and an unlabelled one is how a figure goes wrong: measured on the
    #: RAW detections instead, clip 2 is 667 of 829 and its widest is 1.060. The tracked
    #: population is the one quoted throughout, because it is the one the engine is
    #: handed.
    #:
    #: **0.80, and the reason is the shape of the cliff rather than the middle of a
    #: gap.** Swept on clip 2, every value from 0.70 to 0.85 produces the identical seven
    #: counts; 0.65 destroys the real load at t=12.75; 0.90 lets the whole-pile count at
    #: t=41.92 back in. So the usable band is 0.15 wide, the cost of being wrong is
    #: asymmetric — too low loses a real sack, too high lets a pile in — and 0.80 is the
    #: middle of the band instead of 0.05 from the edge where money is lost.
    #:
    #: The number that decides whether a real load survives is the fraction on the frame
    #: it COMMITS on, and on clip 2 those are 0.466, 0.556, 0.560 and 0.653 for the four
    #: undisputed real carries. 0.653 is why 0.65 destroys one: the bound has to clear the
    #: widest commit frame, and at 0.75 it cleared it by 0.097 rather than by 0.147.
    #:
    #: In-zone maxima are a different and larger set of numbers — 0.613, 0.716, 0.891 and
    #: 1.043 for those same four carries — and they do NOT bound the rule, because it
    #: declines rather than deletes. Two of those carries spend frames past any usable
    #: bound, are refused on those frames, and are counted on a later one. That is the
    #: mechanism working, and it is also why an in-zone maximum must not be quoted as a
    #: margin: it would make 0.80 look like it already loses two real counts, and it does
    #: not lose either.
    #:
    #: Declining rather than deleting: the dwell resets and the track tries again, the
    #: same shape as the confidence gate below. A box that later resolves into one sack
    #: still counts, and a box that never does never counts. The box also stays in
    #: tracking — this is a refusal at commit time, not a filter before it — so the same
    #: track can be declined at one moment and counted at another, and clip 2 does
    #: exactly that on track 15 (declined at 116.0 s, counted at 117.1 s).
    #:
    #: Which way this fails matters: it fails towards an UNDERCOUNT, the direction
    #: nobody can see. So a decline is recorded twice, once for each path that can show
    #: it to a person — a `TOO_WIDE_FOR_ONE_SACK` note, which `services/uploads.py`
    #: persists, and an `UNCERTAIN_CROSSING` alert, which `camera_worker.py` raises on a
    #: live camera. Notes are the only one an upload keeps and alerts are the only one a
    #: live camera keeps, so a rule that emitted either alone would be silent on one of
    #: the two paths the product ships.
    max_sack_bed_width_frac: float = 0.80

    #: Moving-only rule (owner request: count sacks being LOADED, not sacks already at
    #: rest on the bed). Before a +1, a sack that was never seen clear of a vehicle zone
    #: (`seen_outside` False) must have travelled at least this fraction of its OWN width
    #: from where it was first seen. A pre-existing stack or a sack placed before the camera
    #: saw it sits still — its `max_travel` stays at detector-jitter size — while a sack
    #: carried onto the truck crosses several times its width, so 0.5 (half a sack width)
    #: sits well clear of jitter and well below any real load's travel.
    #:
    #: WHERE IT APPLIES. The gate is on `seen_outside`, not on the calibration mode. It
    #: applies to ANY track never observed clear of a vehicle zone: most obviously under a
    #: fixed-bed calibration, where the zone is the whole frame and nothing is ever
    #: "outside", but also to a sack whose FIRST detection on a normal vehicle-derived
    #: camera is already inside the bed (an occluded approach). A load approaching a normal
    #: bed from outside is `seen_outside=True` before it lands and is UNAFFECTED — that is
    #: the common path and it counts exactly as before.
    #:
    #: KNOWN TRADEOFF (undercount direction, which is the invisible one). A genuine load
    #: whose only detections are already at rest inside a zone — tossed in and first seen
    #: after it stopped, or seen only through a gap once settled — has `max_travel ≈ 0` and
    #: is NOT counted. That is inherent to "count only moving sacks": a sack only ever seen
    #: at rest is indistinguishable from a pre-existing pile sack, and the owner's rule
    #: chooses not to count it. 0 disables the rule (every dwelling sack counts, the
    #: pre-SAC behaviour), which is why it is a tunable and not a literal.
    min_load_travel_frac: float = 0.5
    #: The moving-only rule feeds on `max_travel`, an all-time maximum of displacement from
    #: the origin. A single frame whose box does not overlap its own previous frame at all
    #: is a tracker identity jump (a live id landing on a different object — IoU 0.0, exactly
    #: what `exit_continuity_iou` documents), NOT the sack moving, and crediting it would arm
    #: the guard permanently and let an at-rest sack count. So a travel update is taken only
    #: when the box overlaps its predecessor by at least this much. 0.01 is "the boxes must
    #: overlap at all", the same bar `exit_continuity_iou` uses and for the same measured
    #: reason (real motion is a few px a frame, IoU 0.8+; identity jumps sit at exactly 0.0).
    #: It is a SEPARATE knob from `exit_continuity_iou` so that raising the exit threshold on
    #: jumpy footage cannot silently under-credit fast-but-real travel. 0 disables the gate.
    min_travel_continuity_iou: float = 0.01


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
    too_wide_noted: bool = False  # once per attempt, like low_conf_alerted
    last_alert_ts: float | None = None
    exit_frozen_since: float | None = None  # owner zone unobservable (see _step_track)
    exit_frozen_alerted: bool = False  # one alert per freeze EPISODE, not per cooldown
    #: Latched when the box this id is on jumped somewhere a sack could not have gone
    #: (see `FsmParams.exit_continuity_iou`).
    #:
    #: **It records a doubt; it does not withhold the −1.** The removal completes on its
    #: own schedule and the count changes — `_flag_exit_discontinuity` says why blocking
    #: it was measured and rejected. What the latch buys is one alert per episode instead
    #: of one per cooldown for the same unresolved doubt. It clears the moment the id is
    #: seen back inside the zone, on a fresh entry, or after a track loss, because each
    #: of those re-establishes where the object actually is and starts a new episode.
    exit_unverified: bool = False
    #: Ever observed clear of every vehicle zone. FS-404 turns on this and not on the
    #: current state: a pre-existing sack that has been visible for a few frames is
    #: CROSSING exactly like the sack that just arrived, so "is it inside now" cannot
    #: separate them — "did we watch it get there" can.
    seen_outside: bool = False
    #: The centroid this track was first seen at, and the greatest distance (px) it has
    #: since moved from it. Together they answer "did this sack actually move, or is it at
    #: rest" — the moving-only rule (`min_load_travel_frac`). A sack that only ever sat
    #: still in the bed (a pre-existing stack, or one placed before the camera saw it) keeps
    #: `max_travel` at detector-jitter size; a sack carried onto the truck travels several
    #: times its own width. Distance from the FIRST sighting, not frame-to-frame, so jitter
    #: cannot accumulate into false movement.
    origin_center: Point | None = None
    max_travel: float = 0.0
    committed: set[tuple[str, str]] = field(default_factory=set)  # (vehicle, kind) — FS-304


class CountingFsm:
    """Per-camera counting engine. One instance per (camera, session) scope."""

    def __init__(self, params: FsmParams) -> None:
        self.params = params
        self.tracks: dict[int, _Track] = {}
        # Per-vehicle occlusion episodes: vehicle_key -> occlusion start ts.
        self._occl_since: dict[str, float] = {}
        self._last_step_ts: float | None = None

    # ── Session integration ────────────────────────────────────────────────

    def register_ghost(self, track_id: int, vehicle_key: str, ts: float) -> bool:
        """FS-404: a pre-existing sack — counted-equivalent with contribution 0.

        Returns False and changes nothing if that track id is already live:
        overwriting would wipe a real track's state and its FS-304 dedup
        history, so the caller must resolve the collision instead.
        """
        existing = self.tracks.get(track_id)
        if existing is not None and not existing.is_ghost:
            return False
        self.tracks[track_id] = _Track(
            state=GHOST_INSIDE, is_ghost=True, vehicle_key=vehicle_key, last_seen_ts=ts
        )
        return True

    def adopt_preexisting(self, inside: dict[int, str], ts: float) -> list[int]:
        """FS-404. Register sacks already on the bed when a session opens.

        `inside` maps track id → vehicle key for every sack currently within a vehicle
        interior zone. Returns the ids actually adopted.

        A track that has ever been seen **outside** every vehicle zone is skipped: we
        watched it get onto the bed, so it is a load, and the one that just crossed is
        the sack whose entry opened the session. Adopting that one would suppress the
        very count that started the load, leaving the truck one short for its whole
        session with nothing on the record to explain it.

        Current state cannot make this distinction — a pre-existing sack visible for a
        few frames sits in CROSSING exactly like a newly arrived one — which is why
        `_Track.seen_outside` exists.

        Nothing called this before, so FS-404 did not exist in the running system: a
        truck arriving with sacks already aboard had each of them counted again the
        first time it shifted, and the session's `preexisting_sacks` badge — which is
        the operator's warning that the number needs a second look — was never set.
        """
        adopted: list[int] = []
        for track_id, vehicle_key in inside.items():
            existing = self.tracks.get(track_id)
            if existing is not None and (existing.seen_outside or existing.is_ghost):
                continue
            committed = existing.committed if existing is not None else set()
            self.tracks[track_id] = _Track(
                state=GHOST_INSIDE,
                is_ghost=True,
                vehicle_key=vehicle_key,
                last_seen_ts=ts,
                # Carried, not dropped: FS-304's dedup set is what stops a sack being
                # counted twice, and a fresh empty set would re-arm that possibility.
                committed=set(committed),
            )
            adopted.append(track_id)
        return adopted

    def reset_timeline(self) -> None:
        """Forget the last step time after the source's clock jumped.

        Only the monotonicity bound is cleared — track states and the committed
        set are kept, because a clock jump is not evidence that anything left the
        bed. The caller must raise an uncertainty alert for the discontinuity.
        """
        self._last_step_ts = None

    def set_nominal_interval(self, interval_s: float) -> None:
        """Track the sampler's ACTUAL frame interval (see FsmParams docstring).

        Called when the pipeline sheds to a lower rate or recovers, so the
        absence clamp keeps scaling with reality instead of with configuration.
        """
        if interval_s <= 0:
            raise ValueError(f"frame interval must be positive, got {interval_s}")
        self.params.nominal_interval_s = interval_s

    def rollback(self, event: FsmEvent) -> bool:
        """Undo an emitted event whose durable commit FAILED (FS-305).

        ``step`` marks an event committed the moment it decides, so a failed
        write must be reported back or the count could never be re-earned. The
        dedup mark is removed and the track returned to the state that will
        retry the same decision.
        """
        track = self.tracks.get(event.track_id)
        if track is None:
            # The caller must be able to tell "retryable" from "durably lost
            # and unknown to the engine" — the FS-305 hole this closes.
            return False
        key = (event.vehicle_key, event.kind)
        if key not in track.committed:
            return False
        track.committed.discard(key)
        if event.kind == "LOAD":
            track.state = INSIDE_PENDING
        else:
            track.state = EXIT_PENDING
        track.dwell = 0.0
        return True

    def _evict_stale(self, ts: float) -> None:
        """Bound the track table: LOST_* tracks expire after the retention
        horizon so a long-lived instance cannot grow without limit."""
        for track_id, track in list(self.tracks.items()):
            if track.is_ghost:
                # Ghost identity must outlive any retention clock: an evicted
                # ghost is rebuilt as a normal track and counted — the phantom
                # +1 this design exists to prevent. Ghosts end with the session.
                continue
            if (
                track.state.startswith(LOST_PREFIX)
                and (ts - track.last_seen_ts) > self.params.lost_retention_s
            ):
                del self.tracks[track_id]

    def states(self) -> dict[int, str]:
        """Snapshot for overlay coloring and shadow-mode corroboration."""
        return {tid: t.state for tid, t in self.tracks.items()}

    # ── Core step ──────────────────────────────────────────────────────────

    def step(self, frame: FrameInput) -> StepResult:
        # Validate at the choke point: a malformed frame from upstream must fail
        # loudly rather than miscompute a count quietly (the same discipline
        # EventCommitter applies to event types).
        if self._last_step_ts is not None and frame.ts < self._last_step_ts:
            raise ValueError(
                f"frame timestamps must be non-decreasing: {frame.ts} < {self._last_step_ts}"
            )
        keys = [v.vehicle_key for v in frame.vehicles]
        if len(set(keys)) != len(keys):
            raise ValueError(f"duplicate vehicle keys in one frame: {keys}")
        for observation in frame.sacks:
            if observation.confidence < self.params.conf_display:
                raise ValueError(
                    f"track {observation.track_id} confidence {observation.confidence} is below "
                    "conf_display; sub-display detections must be dropped upstream (FS-201)"
                )
        self._last_step_ts = frame.ts

        result = StepResult()
        zones = {v.vehicle_key: v for v in frame.vehicles}
        occluded_long = self._update_occlusion(frame, zones)

        seen_ids = set()
        for obs in frame.sacks:
            seen_ids.add(obs.track_id)
            self._step_track(obs, frame, zones, occluded_long, result)

        self._detect_losses(frame.ts, seen_ids, result)
        self._evict_stale(frame.ts)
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
            track = self._new_track(obs, frame.ts, result)
            self.tracks[obs.track_id] = track

        # Re-identification within the tracker: resume the pre-loss state with
        # full history (FS-304 — committed events are inherited) but NEVER with
        # the pre-loss dwell: presence must be re-earned after an absence, or a
        # flagged uncertain crossing would convert into an instant count.
        if track.state.startswith(LOST_PREFIX):
            track.state = track.state[len(LOST_PREFIX) :]
            track.dwell = 0.0
            track.ambiguity_active = False
            track.ambiguity_since = None
            track.exit_frozen_since = None
            # The latch must clear too: a second unverified-exit episode after
            # a track loss would otherwise go unflagged (M3 coverage).
            track.exit_frozen_alerted = False
            # And the continuity latch, for the same reason presence is re-earned: the
            # tracker has just vouched for this identity again, and the evidence bar for
            # a −1 after that is a fresh, full `t_confirm_out_s` of being outside.
            track.exit_unverified = False

        # Movement, updated BEFORE the state dispatch so `_advance_entry` sees this frame's
        # travel when it decides whether to count. Distance from the FIRST sighting (not the
        # previous frame) so a stationary box's detector jitter cannot accumulate into false
        # movement — the moving-only rule reads `max_travel` at commit time.
        #
        # `max_travel` is an all-time MAX, so it must be fed only by REAL motion: a single
        # frame where this id's box teleports (the tracker's re-identification branch putting
        # a live id onto a different object — IoU 0.0 with its own previous frame, the exact
        # jump `exit_continuity_iou` documents at t=41.26 on clip 1) would otherwise arm the
        # guard forever, and a sack that only ever sat still would then dwell and count — the
        # very +1 the moving-only rule exists to remove. So a frame whose box does not overlap
        # its own previous frame at all is not credited as travel. Displacement is measured
        # from the origin, not summed per-frame, so one continuous frame at the far position
        # still credits the whole distance — a genuinely moving sack loses nothing, only a
        # teleport-and-return is rejected. `min_travel_continuity_iou` (0.01 = "the boxes must
        # overlap at all", the same bar as `exit_continuity_iou`) is its own knob so raising
        # the exit threshold on jumpy footage cannot silently under-credit fast real motion;
        # 0 disables the gate (every frame credited, the pre-fix behaviour).
        here = center(obs.bbox)
        if track.origin_center is None:
            track.origin_center = here
        elif (
            self.params.min_travel_continuity_iou <= 0.0
            or iou(obs.bbox, track.last_bbox) >= self.params.min_travel_continuity_iou
        ):
            dx = here[0] - track.origin_center[0]
            dy = here[1] - track.origin_center[1]
            track.max_travel = max(track.max_travel, (dx * dx + dy * dy) ** 0.5)

        # Only elapsed time up to max_dwell_credit_s counts toward a dwell: a
        # detection gap is an absence, and an absence is not presence.
        elapsed = frame.ts - track.last_seen_ts if track.last_seen_ts is not None else 0.0
        dt = min(elapsed, self.params.max_dwell_credit_s)
        containing = [
            vz
            for vz in zones.values()
            if not vz.zone.is_degenerate() and vz.zone.contains(center(obs.bbox))
        ]
        inside_any = bool(containing)
        if not inside_any:
            # The FS-404 discriminator. A sack that was ever observed OUTSIDE every
            # vehicle zone got onto the bed while we were watching, so it is a load.
            # One that has only ever been seen inside was already there — and once a
            # pre-existing sack has been visible for a few frames it is CROSSING like
            # any other, so the current state cannot tell the two apart.
            track.seen_outside = True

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
            owner_zone = self._observable_owner_zone(track, zones)
            if owner_zone is None:
                # The vehicle was not detected this frame, so there is NO
                # evidence either way. A missed vehicle bbox must never be read
                # as "the sack left" — that would commit −1 for every counted
                # sack on a routine detection dropout.
                self._freeze_exit(obs.track_id, track, frame.ts, result)
            elif not owner_zone.zone.contains(center(obs.bbox)):
                self._flag_exit_discontinuity(track, obs, frame.ts, result)
                track.state = EXIT_PENDING
                track.dwell = 0.0
                track.ambiguity_active = False
                track.low_conf_alerted = False
                track.exit_frozen_since = None
                track.exit_frozen_alerted = False
            else:
                track.exit_frozen_since = None
                track.exit_frozen_alerted = False
                # Movement inside the zone — no events (BR-03).
        elif track.state == EXIT_PENDING:
            owner_zone = self._observable_owner_zone(track, zones)
            if owner_zone is None:
                # Exit in progress but unverifiable this frame: freeze the
                # dwell instead of counting down on missing evidence.
                self._freeze_exit(obs.track_id, track, frame.ts, result)
            elif owner_zone.zone.contains(center(obs.bbox)):
                # Edge rearrangement — return with zero events (BR-03).
                track.state = COUNTED_INSIDE
                track.dwell = 0.0
                track.ambiguity_active = False
                track.low_conf_alerted = False
                track.exit_frozen_since = None
                track.exit_frozen_alerted = False
                track.exit_unverified = False
            else:
                self._flag_exit_discontinuity(track, obs, frame.ts, result)
                track.exit_frozen_since = None
                track.exit_frozen_alerted = False
                self._advance_exit(track, obs, frame, occluded_long, dt, result)
        else:
            raise AssertionError(f"unreachable track state: {track.state!r}")

        track.last_seen_ts = frame.ts
        track.last_bbox = obs.bbox
        track.last_confidence = obs.confidence

    def _new_track(self, obs: SackObservation, ts: float, result: StepResult) -> _Track:
        """A track id seen for the first time — but not necessarily a new sack.

        A ghost whose detection dropped out for longer than `track_buffer_s` comes
        back with a fresh id, and a fresh id is a fresh sack as far as every rule
        downstream is concerned. That turned one stationary sack in the stacked wall
        at the back of a truck into three counts across a two-minute clip.

        Ghosts are retained forever as `LOST_FROM_GHOST_*` rather than deleted
        (see `_evict_stale`), precisely so their identity outlives a dropout — which
        means their last known box is still here to be compared against, and no
        extra bookkeeping is needed to do it.

        The note is not optional. Suppressing a +1 is a change to the number the
        mill acts on, and a suppression nobody can see is indistinguishable from a
        detector that missed the sack.
        """
        threshold = self.params.ghost_footprint_iou
        if threshold > 0.0:
            for ghost in self.tracks.values():
                if not ghost.is_ghost or iou(obs.bbox, ghost.last_bbox) < threshold:
                    continue
                result.notes.append(
                    FsmNote(
                        kind="PREEXISTING_REDETECTED",
                        track_id=obs.track_id,
                        ts=ts,
                        vehicle_key=ghost.vehicle_key,
                    )
                )
                log_state = GHOST_INSIDE if ghost.vehicle_key else GHOST_OUTSIDE
                return _Track(
                    state=log_state,
                    is_ghost=True,
                    vehicle_key=ghost.vehicle_key,
                    last_seen_ts=ts,
                    last_bbox=obs.bbox,
                    # Inherited so a chain of re-detections cannot launder the
                    # identity: ghost -> new id -> new id must stay a ghost, and
                    # each link is compared against the one before it.
                    committed=set(ghost.committed),
                    seen_outside=ghost.seen_outside,
                )
        return _Track(state=OUTSIDE, last_seen_ts=ts)

    def _observable_owner_zone(
        self, track: _Track, zones: dict[str, VehicleZone]
    ) -> VehicleZone | None:
        """The owner vehicle's zone, or None when it cannot be observed."""
        owner = zones.get(track.vehicle_key or "")
        if owner is None or owner.zone.is_degenerate():
            return None
        return owner

    def _flag_exit_discontinuity(
        self, track: _Track, obs: SackObservation, ts: float, result: StepResult
    ) -> None:
        """Flag a −1 whose exit began with the box jumping, and let it stand.

        **It flags and does not block, and that choice is the measured one.** A −1 on a
        track whose box jumped is usually wrong — the one wrong count on clip 1 is
        exactly this — so refusing it is tempting. What stops that is where the number
        this rule would have to trust comes from: the overlap distribution was measured
        on the UPLOAD path, which analyses every frame at the configured 12 fps, and on
        the deployed CPU-only host the live path manages about 1.8 (see
        `pipeline.min_analysis_fps`). Seven times the gap between looks is seven times
        the distance a carried sack covers between them, and neither clip contains a
        single genuine removal to measure that against. Blocking would trade one wrong
        −1 on an upload for an unknown number of missed real removals on a live camera.

        So the count stands and the doubt is recorded. UNCERTAIN_EXIT already means "this
        removal needs a human look", the reviewer gets an evidence clip with it, and BRD
        metric M3 counts it as a flagged error rather than a silent one.

        **On an UPLOAD it is recorded nowhere, and that is a real gap rather than a
        rounding error.** `services/uploads.py` persists `result.notes` and never
        `result.alerts`, so an upload's record reads `alert_count: 0` even on a clip
        where this fired. The owner's clip 1 is exactly that clip: nine sacks are
        carried, nine +1s are booked, this rule flags the wrong −1 at t=41.26 — and the
        upload still reports a net of 8 with nothing on the record to say which count is
        in doubt. An upload has no ring buffer to cut evidence from, which is why the
        alert path was never wired there; it is not why the flag is invisible. Fixing it
        means persisting FSM alerts on that path, and that is a change to the upload
        record's shape rather than to this engine.

        Latched per episode: the frame AFTER a jump overlaps the jumped-to box almost
        perfectly, so an unlatched test would fire once and then go quiet while the
        removal it doubted completed — and a latch that never cleared would silence the
        next genuine episode. It clears on re-entry to the zone and on re-identification.
        """
        if self.params.exit_continuity_iou <= 0.0 or track.exit_unverified:
            return
        if iou(obs.bbox, track.last_bbox) >= self.params.exit_continuity_iou:
            return
        track.exit_unverified = True
        if not self._may_alert(track, ts):
            return
        track.last_alert_ts = ts
        result.alerts.append(
            FsmAlert(
                code="UNCERTAIN_EXIT",
                track_id=obs.track_id,
                ts=ts,
                vehicle_key=track.vehicle_key,
                detail=(
                    f"exit began with the box jumping (overlap "
                    f"{iou(obs.bbox, track.last_bbox):.2f} with its own previous frame)"
                ),
            )
        )

    def _freeze_exit(self, track_id: int, track: _Track, ts: float, result: StepResult) -> None:
        """No evidence about the owner zone: hold state, alert ONCE if it persists.

        The alert is latched per episode. Without the latch a multi-minute
        vehicle-detector outage re-alerts every cooldown for every counted
        sack — measured at 1800 clip-bearing alerts for 30 sacks over five
        minutes, which is hours of burned-in video into a queue that never
        auto-expires (FS-604) and against the storage guard (FS-905).
        """
        if track.exit_frozen_since is None:
            track.exit_frozen_since = ts
            return
        if track.exit_frozen_alerted:
            return
        if (ts - track.exit_frozen_since) > self.params.track_buffer_s:
            track.exit_frozen_alerted = True
            track.last_alert_ts = ts
            result.alerts.append(
                FsmAlert(
                    code="UNCERTAIN_EXIT",
                    track_id=track_id,
                    ts=ts,
                    vehicle_key=track.vehicle_key,
                    detail="vehicle zone unobservable; count stands until reviewed",
                )
            )

    def _may_alert(self, track: _Track, ts: float) -> bool:
        """Alert cooldown — one clip-bearing alert per track per cooldown."""
        if track.last_alert_ts is None:
            return True
        return (ts - track.last_alert_ts) >= self.params.alert_cooldown_s

    def _begin_entry(self, track: _Track, vehicle_key: str, ts: float) -> None:
        track.state = CROSSING
        track.vehicle_key = vehicle_key
        track.dwell = 0.0
        track.ambiguity_active = False
        track.ambiguity_since = None
        track.low_conf_alerted = False
        # The other decision-time latch, and the ONLY place it is cleared. Every attempt
        # starts here — `_advance_entry` runs from CROSSING and INSIDE_PENDING, and both
        # are reached through this method — so one reset covers all of them. Clearing it
        # in `_abandon_entry` as well would be a second line, and `_abandon_entry` is
        # always followed by this one before another decision can be made, so no test
        # could tell that line from its absence. This PR was reviewed for exactly that
        # kind of line, so it is not here.
        #
        # A pile refused on one approach and a real sack refused on the next are two
        # refusals about two different objects, and each has to leave its own record.
        track.too_wide_noted = False
        # A fresh entry is a fresh exit story. Without this, a sack removed, re-loaded
        # and then removed again on a jumped box would have the second removal go
        # unflagged, because the latch from the first one was still set.
        track.exit_unverified = False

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
        # Epsilon: dwell is an accumulation of float frame intervals, so an exact
        # threshold (0.1 × 15) lands a hair short and would delay the commit by
        # a whole frame. The rule is dwell >= t_confirm_in, not >= plus jitter.
        if track.dwell + DWELL_EPSILON_S < self.params.t_confirm_in_s:
            return

        # Decision time (FS-301/FS-303/BR-16).
        #
        # Is this one sack at all? Asked before confidence, because "that box is the
        # whole pile" and "that box might not be a sack" are different objections, and
        # reporting the first as the second sends a reviewer looking for the wrong thing.
        #
        # Judged against the TRACED bed among the zones this box is in, selected by that
        # provenance and never by its position in the list. The two are the same thing
        # today — the pipeline builds exactly one zone in fixed-bed mode — and the
        # distinction is still written into the code rather than left to that, because
        # "the first zone that happens to contain the box" is not a statement about a
        # truck and would keep working while meaning something else.
        #
        # `obs.bbox` and not `track.last_bbox`: the box being counted is the one on the
        # frame the decision is made on. `last_bbox` is still the previous frame's here
        # (`_step_track` updates it at the end), so judging that would decide about one
        # box and count another.
        traced = next((vz for vz in containing if vz.bed_traced), None)
        bound = self.params.max_sack_bed_width_frac
        if traced is not None and bound > 0.0:
            spanned = width_fraction(obs.bbox, traced.zone)
            if spanned > bound:
                self._decline_too_wide(track, obs, frame.ts, traced, spanned, result)
                # Reset, so the retry has to earn a fresh `t_confirm_in_s` on a box that
                # is not too wide. Without it the dwell stays past the threshold and the
                # very next narrow frame counts, which turns "one sack was there for
                # 1.5 s" into "a pile was there for 1.5 s and then a sack appeared".
                track.dwell = 0.0
                return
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

        # Moving-only rule (owner: count sacks being LOADED, not sacks at rest). A sack
        # counts only if we watched it arrive from clear of every vehicle zone
        # (`seen_outside`, the FS-404 signal) OR it has visibly travelled at least
        # `min_load_travel_frac` of its own width. A box that only ever sat still on the bed
        # — a pre-existing stack, or one placed before the camera ever saw it — is at rest,
        # not a load being placed, and is held in INSIDE_PENDING without a count. Deliberately
        # NOT resetting the dwell: the instant such a sack does move past the threshold it
        # commits, having already earned its presence time. Measured against the sack's OWN
        # width so it is scale-independent; skipped entirely when the fraction is 0 (disabled).
        min_frac = self.params.min_load_travel_frac
        if min_frac > 0.0 and not track.seen_outside:
            sack_width = max(0.0, obs.bbox[2] - obs.bbox[0])
            if track.max_travel < min_frac * sack_width:
                return

        vehicle_key, tie_break_used = self._attribute(track, obs, containing)
        track.state = COUNTED_INSIDE
        track.vehicle_key = vehicle_key
        track.dwell = 0.0
        track.low_conf_alerted = False
        track.too_wide_noted = False
        if (vehicle_key, "LOAD") not in track.committed:
            track.committed.add((vehicle_key, "LOAD"))
            result.events.append(
                FsmEvent(
                    kind="LOAD",
                    track_id=obs.track_id,
                    vehicle_key=vehicle_key,
                    ts=frame.ts,
                    confidence=obs.confidence,
                    bbox=obs.bbox,
                )
            )
            if tie_break_used:
                # Only alert when an event actually rode on the tie-break;
                # otherwise reviewers chase a count that was never made.
                result.alerts.append(
                    FsmAlert(
                        code="UNCERTAIN_ASSIGNMENT",
                        track_id=obs.track_id,
                        ts=frame.ts,
                        vehicle_key=vehicle_key,
                        detail="overlapping vehicle zones at commit",
                    )
                )
        else:
            # FS-304 suppression is correct per spec, but a physically reloaded
            # sack keeping the same track id would go uncounted — so say so
            # instead of swallowing it (escalated in the SAC-9 solution note).
            result.notes.append(
                FsmNote(
                    kind="RELOAD_SUPPRESSED",
                    track_id=obs.track_id,
                    ts=frame.ts,
                    vehicle_key=vehicle_key,
                )
            )

    def _decline_too_wide(
        self,
        track: _Track,
        obs: SackObservation,
        ts: float,
        traced: VehicleZone,
        spanned: float,
        result: StepResult,
    ) -> None:
        """Record a refused +1 on both of the paths a person can see.

        This is the only rule in this engine that removes a sack from an operator's
        count, so being silent about it is the one failure it is not allowed. It is also
        the rule whose failure direction is invisible: a bed traced narrower than the
        sacks in view rejects real boxes, and an undercount looks exactly like a quiet
        afternoon.

        Two records, because the product has two paths and each keeps a different half:

        * a `TOO_WIDE_FOR_ONE_SACK` note — `services/uploads.py` is the one reader of
          `result.notes` in the tree, so this is what an upload's session record keeps;
        * an `UNCERTAIN_CROSSING` alert — `camera_worker.py` wires `on_uncertainty` to
          `AlertService.raise_uncertainty`, so this is what reaches a live operator's
          review queue. `PipelineResult` holds notes for a live worker and nothing reads
          them, so a note alone would make a refused count on a real camera produce no
          note, no alert and no log line.

        `UNCERTAIN_CROSSING` rather than a new code: it is already in the FS-601
        catalogue and already means "a crossing could not be judged", which is what
        happened. The detail is what separates this from the confidence gate's alert, so
        it names the measurement and not just the verdict.

        Once per attempt, like `low_conf_alerted`. The pile sits in the bed for minutes
        and would otherwise raise an alert every `t_confirm_in_s` for the same box.
        """
        if track.too_wide_noted:
            return
        track.too_wide_noted = True
        result.notes.append(
            FsmNote(
                kind="TOO_WIDE_FOR_ONE_SACK",
                track_id=obs.track_id,
                ts=ts,
                vehicle_key=traced.vehicle_key,
            )
        )
        result.alerts.append(
            FsmAlert(
                code="UNCERTAIN_CROSSING",
                track_id=obs.track_id,
                ts=ts,
                vehicle_key=traced.vehicle_key,
                detail=(
                    f"box spans {spanned:.2f} of the traced bed's width — too wide to be "
                    f"one sack, so no count was booked"
                ),
            )
        )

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
        if track.dwell + DWELL_EPSILON_S < self.params.t_confirm_out_s:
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
                    bbox=obs.bbox,
                )
            )
        else:
            # Symmetric with RELOAD_SUPPRESSED: a second removal of the same
            # track is suppressed per FS-304, but never silently.
            result.notes.append(
                FsmNote(
                    kind="REMOVAL_SUPPRESSED",
                    track_id=obs.track_id,
                    ts=frame.ts,
                    vehicle_key=vehicle_key,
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
                if track.dwell + DWELL_EPSILON_S >= self.params.t_confirm_out_s:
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
        elif track.state == GHOST_OUTSIDE:
            if inside_any:
                track.state = GHOST_INSIDE  # returned — still never counted
        else:
            raise AssertionError(f"unreachable ghost state: {track.state!r}")

    # ── Ambiguity (FS-303) ─────────────────────────────────────────────────

    def _ambiguity(
        self,
        track: _Track,
        obs: SackObservation,
        frame: FrameInput,
        occluded_long: dict[str, bool],
    ) -> bool:
        # Hysteresis: entering ambiguity needs IoU above the threshold, but
        # LEAVING it needs a clear margin — otherwise an IoU flickering across
        # the line restarts a clip-bearing episode every other frame.
        threshold = self.params.iou_ambig
        if track.ambiguity_active:
            threshold = max(0.0, self.params.iou_ambig - self.params.iou_ambig_exit_margin)
        overlap = any(
            other.track_id != obs.track_id and iou(obs.bbox, other.bbox) > threshold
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
            if self._may_alert(track, ts):
                track.last_alert_ts = ts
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
            # track_buffer; beyond it the attempt starts over. Destroying
            # accumulated presence is always recorded — the alert may be
            # cooled down, but the RECORD must never be, or a miscount can
            # land outside every flagged period (BR-16, M3).
            track.dwell = 0.0
            result.notes.append(
                FsmNote(
                    kind="DWELL_FORFEITED",
                    track_id=obs.track_id,
                    ts=ts,
                    vehicle_key=track.vehicle_key,
                )
            )

    # ── Vehicle attribution (FS-307) ───────────────────────────────────────

    def _attribute(
        self, track: _Track, obs: SackObservation, containing: list[VehicleZone]
    ) -> tuple[str, bool]:
        # Callers guarantee ``containing`` is non-empty (attribution happens
        # only on frames where the center is inside at least one zone).
        if len(containing) == 1:
            return containing[0].vehicle_key, False
        # Overlapping zones: greater bbox overlap wins; reviewed by a human.
        winner = max(containing, key=lambda vz: overlap_area(obs.bbox, vz.zone))
        return winner.vehicle_key, True

    # ── Loss handling (FS-302) ─────────────────────────────────────────────

    def _detect_losses(self, ts: float, seen_ids: set[int], result: StepResult) -> None:
        for track_id, track in list(self.tracks.items()):
            if track_id in seen_ids or track.state.startswith(LOST_PREFIX):
                continue
            if (ts - track.last_seen_ts) <= self.params.track_buffer_s:
                continue
            if track.is_ghost:
                # Ghosts are RETAINED as LOST_*, never deleted: a deleted ghost
                # is rebuilt as a fresh normal track on re-identification and
                # then counted — a phantom +1 for pre-existing cargo (FS-404).
                track.state = LOST_PREFIX + track.state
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
