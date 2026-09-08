"""The per-camera pipeline — TDD §7, wiring only.

    source → sample → detect → track → geometry → counting FSM → commit
                                                        ↓
                                              overlay → frame bus

This module deliberately contains NO counting rules. It moves data between
components that were each proved on their own, so "what the camera sees" and
"what CI checks" cannot drift: the same FSM instance that passes the golden
scenario table decides every event here.

Zone derivation lives here because it needs both the camera calibration and
this frame's vehicle tracks (FS-306); the FSM receives ready-made zones.

**One clock decides identity and dwell: media time.** Everything that reasons
about *which object is which* or *how long it has been somewhere* — the tracker's
expiry and motion-plausibility gates, and every FSM threshold — runs on
``frame.video_ts``. Wall time (``frame.ts``) is used only where the real world is
the subject: camera health, the FS-1101 last-frame marker, and the stored event
timestamp (DR-104). Mixing the two is not a cosmetic error: a file decoded at
250× real time makes the tracker see gaps 250× too small, which both splits one
sack into two live ids (double count) and lets a second sack inherit the first
one's identity and its committed-event set (silent undercount).

**A failed commit is un-decided, not forgotten.** When the sink cannot persist an
event the FSM is rolled back so the count can be re-earned, and the failure is
surfaced; leaving the FSM latched means the sack is never counted again and
nothing says so.

**One bad frame does not end counting.** The frame loop classifies errors:
transient ones are counted and alerted past a threshold, fatal ones close the
source and raise a SYSTEM alert with a gap record (FSD §13, BR-19). An unguarded
loop meant a single NTP step or CUDA hiccup silently stopped the camera forever.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

import numpy as np
import structlog

from app.core.timebase import utc_from_ts
from app.services.events import CommitResult, CommitSink, EventDraft
from app.vision.counting_fsm import (
    CountingFsm,
    FrameInput,
    FsmAlert,
    FsmEvent,
    FsmNote,
    FsmParams,
    SackObservation,
    VehicleZone,
)
from app.vision.detect import Detection, Detector, counting_classes_of
from app.vision.geometry import (
    Box,
    bottom_center,
    bounding_box,
    center,
    interior_zone,
    point_in_polygon,
)
from app.vision.health import (
    BANNER_OFFLINE,
    CameraHealth,
    FrameQuality,
    HealthPeriod,
    measure_quality,
    static_cell_mask,
)
from app.vision.line_counter import CountingLine, LineCrossingCounter
from app.vision.observations import FrameObservation, TrackedObject
from app.vision.overlay import FlashEvent, OverlayInput, OverlayStyle, render
from app.vision.stream import Frame, FrameSource, Sampler
from app.vision.tracker import TrackerBundle

log = structlog.get_logger("pipeline")

#: FS-308. The `vehicle_key` used when counting against an operator-drawn bed rather than a
#: detected vehicle. Stable across frames on purpose: FS-304 dedups on
#: (track, vehicle, kind), so a key that changed per frame would let one sack be
#: counted repeatedly. It is deliberately not "vehicle-<n>" so a reader of the event
#: log can tell which mode produced a count.
FIXED_BED_KEY = "bed"

#: The `vehicle_key` for the PROVISIONAL region — the whole frame, used when nobody traced
#: a bed and the detector running cannot ever produce the `vehicle` a bed would otherwise
#: be derived from.
#:
#: One key for the camera, stable for the life of the run, for exactly the reason
#: `FIXED_BED_KEY` is: FS-304 dedups on (track, vehicle_key, kind), so a key that moved
#: would let one sack be counted twice. That is also why the mode it belongs to is chosen
#: from the DETECTOR's class map and not from "did this frame contain a vehicle" — see
#: `CameraPipeline.uses_provisional_region`.
#:
#: Its own value and not `FIXED_BED_KEY`, because the two are not the same claim: one
#: region is a bed somebody measured and this one is the whole picture, which nobody did.
#: A reader of a count row's `extra.vehicle_key` — there is no such column; `CountEvent`
#: carries it in the JSONB `extra` — can tell which of the three modes produced a count,
#: which is the only record of that fact the event rows carry.
#:
#: The VALUE is a historical name and stays (SAC-121). It was chosen on 24 August 2026 in
#: PR #31 (`36253ae`), when this region was `interior_zone((0, 0, w, h), bed_band,
#: bed_inset)` — the frame narrowed to the bed band — and PR #32 (`5a6332b`) the same day
#: made it `Box(0, 0, frame_w, frame_h)` while keeping the key. Read it as a label for the
#: mode and not as a description of the shape: it is written into the count rows this mode
#: produces, so renaming it without a migration would leave the mode of every count already
#: written unreadable, and a migration would rewrite event rows to change a word. The
#: comment beside the `Box` in `_derive_zones` is the statement of the shape.
PROVISIONAL_BED_KEY = "frame-band"


def counting_engine_for(calibration: Calibration, params: FsmParams):  # noqa: ANN201
    """The counting engine this camera's calibration asks for.

    A camera with a drawn counting line counts by line crossing
    (:class:`app.vision.line_counter.LineCrossingCounter`); every other camera keeps
    the zone FSM. One place makes the choice so the live worker and the upload worker
    cannot pick differently and break FS-804's "identical analysis pipeline" promise.
    """
    line = calibration.counting_line_in_use
    if line is not None:
        return LineCrossingCounter(line, params)
    return CountingFsm(params)


@dataclass(frozen=True)
class Calibration:
    """Per-camera geometry (FS-103): the monitored region and the bed band.

    Validated on construction because every malformed variant fails *silently*
    and identically — the camera counts zero and raises nothing:

    * a 1–2 vertex polygon (an FS-103 drawing left half-finished) filters out
      every detection forever, so the frame looks empty;
    * a zero-height or inverted bed band makes the interior zone degenerate, and
      the FSM reasonably reads "degenerate" as a transient dropout;
    * ``bed_inset`` at or above 0.5 collapses the zone; a negative inset *grows*
      it past the bed, defeating BR-04's edge-rest rule.

    **This class is in PIXELS.** `geometry.py` intersects these values with detection
    boxes directly, so a fractional band and a pixel bbox produce a degenerate zone
    for every vehicle — the camera counts nothing and reports healthy. The operator
    UI works in normalised 0–1 (a zone drawn once survives an encoder resolution
    change), so the conversion happens in exactly one place: `from_normalised`.
    `validate()` refuses values that look like the wrong unit, because "which space
    is this in" is otherwise unanswerable from the data.
    """

    loading_zone: list[tuple[float, float]]
    bed_band: tuple[float, float]
    bed_inset: float = 0.05
    #: FS-103/OQ-18 — a bed region drawn directly by the operator, in PIXELS, used
    #: **instead of** deriving one from a detected vehicle.
    #:
    #: FS-306 defines the counting region as `vehicle bbox ∩ bed band`, which assumes
    #: the whole truck is in shot. Real mill cameras are frequently not mounted that
    #: way: at an unloading point the camera looks down *into* the bed and the truck
    #: fills the entire frame, so there is no vehicle-shaped object to detect. On
    #: footage like that the derived zone is degenerate on every frame, no sack can
    #: ever be "inside a vehicle", no session opens, and the count is zero — with a
    #: perfect detector. It is a mounting problem, not a model problem.
    #:
    #: FR-101 requires the system to work with the mill's *existing* cameras, so this
    #: is the mode that makes such a camera usable: the operator draws the bed once
    #: and it becomes the counting region for as long as the camera does not move.
    #: None keeps the FS-306 behaviour, which stays the default because a derived
    #: zone follows a truck that parks slightly differently each time.
    fixed_bed_zone: list[tuple[float, float]] | None = None
    #: The same two shapes AS THE OPERATOR DREW THEM — normalised 0–1 — kept beside the pixel
    #: ones purely so `bed_covers_watched_share` can measure the numbers every other surface
    #: measures. None on a hand-built `Calibration` that never went through `from_normalised`.
    #:
    #: **This exists because "a ratio of two areas is scale-free" is true and was not enough.**
    #: The ratio is; the two guards ABOVE the division are not. `AREA_THAT_IS_NO_AREA` compares
    #: an absolute area against a constant, and `polygon_meets_itself` is float arithmetic on
    #: whatever coordinates it is handed. So one stored shape got three different answers:
    #:
    #:     [[2/3,2/3], [0.5,0.0], [1.0,0.5], [0.0,1.0]]   against an ordinary 0.3–0.7 bed
    #:       normalised (the screen, and the write path)   meets itself: no    share 0.230
    #:       pixels at 1920x1080 (the pipeline)            meets itself: YES   share None
    #:       pixels at 1280x720                            meets itself: no    share 0.230
    #:
    #: An operator can save that through the ordinary screen today. The camera page then shows
    #: a green pill while every load carries "the part of the picture this camera watches is not
    #: a shape that can be measured" — and whether the note appears at all depends on the
    #: camera's resolution, which no screen mentions. Measuring the drawn shapes makes the two
    #: surfaces bit-identical by construction rather than by luck.
    drawn_loading_zone: list[tuple[float, float]] | None = None
    drawn_fixed_bed_zone: list[tuple[float, float]] | None = None
    #: An optional hand-drawn counting LINE (in PIXELS). When present the camera counts
    #: a sack the instant its track crosses this line — the doorway-counter method the
    #: operator sees in a line-crossing demo — instead of when it settles inside a bed
    #: zone. None keeps the zone FSM, which stays the default: line counting is opt-in,
    #: chosen by drawing a line, so an existing camera's behaviour is unchanged.
    counting_line: CountingLine | None = None

    @property
    def uses_fixed_bed(self) -> bool:
        """Whether counting is against a drawn bed rather than a detected vehicle."""
        return bool(self.fixed_bed_zone) and len(self.fixed_bed_zone or []) >= 3

    @property
    def counting_line_in_use(self) -> CountingLine | None:
        """The line this camera counts on, or None if it does not count on one.

        Returns the line rather than a yes/no so a caller can use it without restating the
        test. Restating it was the alternative and it is worse two ways: the condition then
        has two homes that can drift apart, and a caller that leans on `counts_on_a_line`
        instead reads `counting_line` as `CountingLine | None` on the very next line — a
        checker cannot see that a boolean property already excluded the None, so the use
        either fails the type gate or gets a redundant second guard bolted on to satisfy it.
        """
        line = self.counting_line
        if line is None or line.is_degenerate():
            return None
        return line

    @property
    def counts_on_a_line(self) -> bool:
        """Whether this camera counts by line crossing rather than the zone FSM.

        Defined FROM `counting_line_in_use`, so the two can never disagree about which
        cameras count on a line.
        """
        return self.counting_line_in_use is not None

    def __post_init__(self) -> None:
        # On the dataclass itself, so `Calibration(...)` and `replace(...)` are
        # both covered. Round 1's record claimed this existed; it did not, and a
        # negative inset could still be introduced by replace().
        self.validate()

    @classmethod
    def from_normalised(
        cls,
        loading_zone: list[tuple[float, float]],
        bed_band: tuple[float, float],
        *,
        width: int,
        height: int,
        bed_inset: float = 0.05,
        fixed_bed_zone: list[tuple[float, float]] | None = None,
        counting_line: dict | None = None,
    ) -> Calibration:
        """Convert an operator-drawn 0–1 calibration to pixels for this frame size.

        The single conversion point between the two coordinate spaces. Called once
        the frame size is known, so a camera re-encoded from 1080p to 720p keeps the
        zone the operator drew instead of pointing at a quarter of the frame.

        `fixed_bed_zone` is scaled the same way and for the same reason — it is drawn
        in the same editor, on the same picture.

        `counting_line`, when given, is ``{"a": [x, y], "b": [x, y], "inside": [x, y]}``
        in 0–1 coordinates — the two line ends and a point on the truck side — scaled
        here into a pixel :class:`CountingLine` for the same single-conversion reason.
        """
        if width <= 0 or height <= 0:
            raise ValueError(f"frame size {width}x{height} cannot scale a calibration")
        line = None
        if counting_line:
            line = CountingLine.from_normalised(
                tuple(counting_line["a"]),
                tuple(counting_line["b"]),
                tuple(counting_line["inside"]),
                width=width,
                height=height,
            )
        return cls(
            loading_zone=[(x * width, y * height) for x, y in loading_zone],
            # Kept unscaled, so the coverage figure is measured on what was drawn. See the
            # field's own note for the three answers one shape gave before this.
            drawn_loading_zone=[(float(x), float(y)) for x, y in loading_zone],
            drawn_fixed_bed_zone=(
                [(float(x), float(y)) for x, y in fixed_bed_zone] if fixed_bed_zone else None
            ),
            bed_band=(bed_band[0] * height, bed_band[1] * height),
            bed_inset=bed_inset,
            fixed_bed_zone=(
                [(x * width, y * height) for x, y in fixed_bed_zone] if fixed_bed_zone else None
            ),
            counting_line=line,
        )

    @staticmethod
    def looks_normalised(
        loading_zone: list[tuple[float, float]], bed_band: tuple[float, float]
    ) -> bool:
        """True when every value is ≤ 1.0 — i.e. this is 0–1 data, not pixels.

        A real polygon drawn on any camera this system accepts (the quality floor is
        1920x1080) spans hundreds of pixels. A "polygon" one pixel across is not
        something an operator drew; it is normalised data in a pixel field.
        """
        values = [value for point in loading_zone for value in point] + list(bed_band)
        return bool(values) and all(abs(value) <= 1.0 for value in values)

    def validate(self) -> None:
        if self.loading_zone and len(self.loading_zone) < 3:
            raise ValueError(
                f"loading_zone has {len(self.loading_zone)} vertices: a polygon needs at "
                "least 3, and a half-drawn one silently rejects every detection"
            )
        low, high = self.bed_band
        if not high > low:
            raise ValueError(
                f"bed_band {self.bed_band} is degenerate or inverted — the interior zone "
                "would never contain a sack"
            )
        if not 0.0 <= self.bed_inset < 0.5:
            raise ValueError(
                f"bed_inset {self.bed_inset} must be within [0.0, 0.5): a negative inset "
                "grows the interior zone past the bed and a large one collapses it"
            )
        if self.looks_normalised(self.loading_zone, self.bed_band):
            # Refused rather than accepted-and-degenerate. This exact mistake made
            # every uploaded video count zero and every operator-calibrated camera
            # blind, in both cases with a green status dot.
            raise ValueError(
                f"calibration {self.loading_zone or self.bed_band} is in normalised 0-1 "
                "coordinates but Calibration is in PIXELS — use "
                "Calibration.from_normalised(..., width=..., height=...)"
            )
        if self.counting_line is not None and self.counting_line.is_degenerate():
            # A line whose two ends coincide, or whose marked truck side sits on the
            # line itself, has no side to cross and would count nothing — the same
            # silent zero every other guard here refuses rather than stores.
            raise ValueError(
                "the counting line's two ends are in the same place, or the side marked as "
                "the truck is on the line itself — draw a line with two distinct ends and mark "
                "a side clearly to one side of it"
            )

    @property
    def bed_covers_watched_share(self) -> float | None:
        """What share of the watched area this run's traced bed covers, or None (SAC-80).

        On the CALIBRATION rather than read back off the camera row, for the same reason
        `uses_fixed_bed` is: the row can be edited while a load or an analysis is in flight,
        and a coverage figure taken from a bed traced after the run started would describe a
        different run.

        **Measured on the shapes AS DRAWN, not on the pixel ones**, and the difference is a
        disagreement an operator could see. A ratio of two areas is scale-free, so the third
        line of this function is the same number either way — but the two GUARDS above it are
        not: one compares an absolute area against a constant and the other is float arithmetic
        on the coordinates it is given. One stored shape answered "fine" normalised, "not
        measurable" at 1920x1080 and "fine" again at 1280x720. `drawn_loading_zone` records why
        in full.

        Falls back to the pixel shapes when there are no drawn ones — a `Calibration` built by
        hand rather than through `from_normalised`, which in practice means a test double. That
        keeps such callers exactly where they were; every camera the product builds goes through
        `calibration_from_stored`, which goes through `from_normalised`.
        """
        from app.vision.calibration_store import (
            bed_covers_the_watched_area,
            watched_area_or_whole_frame,
        )

        if self.drawn_loading_zone is not None:
            return bed_covers_the_watched_area(
                self.drawn_fixed_bed_zone,
                # SAC-143, and the substitution is on the DRAWN branch only. An empty
                # `loading_zone` means watch the whole frame (`contains` returns True for
                # every box below), so the watched area of such a camera is the unit square
                # and not "unanswerable". The pixel fallback below gets no substitution
                # because `WHOLE_FRAME_WATCHED` is normalised: the unit square in pixels is
                # one pixel, which would answer 1.0 about every bed on earth.
                watched_area_or_whole_frame(self.drawn_loading_zone),
            )
        return bed_covers_the_watched_area(self.fixed_bed_zone, self.loading_zone)

    def contains(self, bbox: tuple[float, float, float, float]) -> bool:
        """Loading-zone membership uses the bbox bottom-center (ground plane)."""
        if not self.loading_zone:
            return True  # uncalibrated camera monitors the whole frame
        return point_in_polygon(bottom_center(bbox), self.loading_zone)


@dataclass
class PipelineResult:
    """What one run produced — for tests, upload results and catch-up.

    The per-frame collections are bounded by ``retain``: a live worker runs for
    months, and an unbounded observation list costs roughly 200 MB per camera per
    day, which ends counting by OOM. Offline runners (uploads, catch-up) set
    ``retain=None`` because they genuinely need the whole sequence and terminate.
    """

    frames_processed: int = 0
    events: list[FsmEvent] = field(default_factory=list)
    alerts: list[FsmAlert] = field(default_factory=list)
    notes: list[FsmNote] = field(default_factory=list)
    commit_results: list[CommitResult] = field(default_factory=list)
    observations: list[FrameObservation] = field(default_factory=list)
    last_frame_ts: float | None = None
    #: Worker-level SYSTEM conditions (FSD §13), distinct from per-track alerts.
    system_alerts: list[PipelineAlert] = field(default_factory=list)
    #: Errors caught inside the frame loop, newest last (never silently dropped).
    failures: list[str] = field(default_factory=list)
    #: How many events the FSM decided but the sink could not persist.
    commit_failures: int = 0
    #: Queued retries that later landed durably.
    retries_succeeded: int = 0
    #: Queued retries discarded because the queue was full — counts genuinely lost.
    retries_dropped: int = 0
    #: Frames that raised and were tolerated (distinct from frames_processed).
    frames_failed: int = 0
    #: Frames on which a counting region existed at all — a non-degenerate zone for the
    #: FSM to test a sack against. Counted because its absence is invisible in every
    #: other number a run produces: with no region no sack can be inside anything, so
    #: the FSM commits nothing, and the run reports a confident zero. Compared against
    #: `frames_processed` it separates "nothing crossed the bed" from "there was no bed".
    frames_with_region: int = 0
    #: Frames on which the detector produced at least one tracked sack. The other half
    #: of that comparison: sacks on almost every frame beside a region on none is a
    #: contradiction, and it is the one this project shipped in silence.
    frames_with_sacks: int = 0
    #: SAC-76. Frames on which the loading-zone filter threw a sack away — it was in the
    #: picture and outside the part of the frame this camera watches, so the tracker never
    #: received it and the bed test above never saw it. The third number the diagnosis
    #: needs, and the one that was missing: a bed drawn where the loading zone does not
    #: reach makes `frames_with_region` full, `frames_with_sacks` empty and the count zero,
    #: which is indistinguishable from a truck that was simply never loaded.
    #:
    #: Counted per FRAME and not per box, so that `frames_processed` is its denominator
    #: like the two above. A count of discarded BOXES would need a second denominator (how
    #: many boxes there were), and two denominators counted at two moments is how a
    #: proportion comes out above 1 — the mill video averaged 2.13 boxes a frame.
    frames_with_sacks_outside_zone: int = 0
    #: SAC-78. Frames on which the loading-zone filter threw away a detection that would
    #: otherwise have become a VEHICLE track. The other half of the same silence: with no
    #: hand-traced bed the counting region is derived from a detected vehicle (FS-306), so
    #: a watched part drawn to exclude the truck leaves `frames_with_region` at 0 for a
    #: reason that has nothing to do with the detector — and the diagnosis then reported
    #: "no whole truck was ever in shot", about a truck that was in shot and was thrown
    #: away by the operator's own drawn shape.
    #:
    #: **What counts is what the vehicle tracker would have accepted**, asked of that
    #: tracker: its own `class_name` and its own `activation_confidence`. Not the
    #: `road_vehicle` presence category (a different question — "how many vehicles came
    #: past" — which is counted over the whole frame further down), and not a vehicle-ish
    #: box at any confidence: a box below activation confidence would never have become a
    #: track and so never have derived a region, so counting it would blame the operator's
    #: drawing for a detector limit.
    #:
    #: Per FRAME and not per box, for the same reason as the counter above: `frames_processed`
    #: has to be its denominator.
    frames_with_vehicle_outside_zone: int = 0
    #: Caller-supplied callbacks that raised and were absorbed.
    callback_failures: int = 0
    #: Set when the loop stopped because of a fatal error rather than end-of-stream.
    stopped_on_error: str | None = None
    #: None keeps everything; an int keeps only the most recent N per collection.
    retain: int | None = None

    def _trim(self) -> None:
        if self.retain is None:
            return
        limit = self.retain
        for name in (
            "events",
            "alerts",
            "notes",
            "commit_results",
            "observations",
            "failures",
            "system_alerts",
        ):
            values = getattr(self, name)
            if len(values) > limit:
                del values[:-limit]


class _FatalPipelineError(RuntimeError):
    """Counting for this camera cannot continue (model gone, decoder dead)."""


@dataclass(frozen=True)
class PipelineAlert:
    """A SYSTEM-class condition the loop itself detected (FSD §13 error matrix).

    Kept separate from ``FsmAlert``: those are per-track counting uncertainties
    with an FS-601 code, while these are worker-level failures. Folding them
    together would put "the detector died" into the same list as "this crossing
    was ambiguous" and lose the distinction the review queue needs.
    """

    code: str  # FS-601 catalogue: SYSTEM here
    message: str
    ts: float  # wall clock (DR-104) — this is a real-world event
    media_ts: float


class ShadowSink(CommitSink):
    """Non-primary camera: runs the full FSM for display/alerts, commits nothing.

    Answers ``shadow``, not ``duplicate``: a retry or reconciliation caller that
    saw "duplicate" would conclude the event was durably stored somewhere, and a
    secondary promoted after its FSM had already latched a suppressed decision
    would never commit that load at all (FS-502).
    """

    _commits_events = False

    def __init__(self) -> None:
        self.suppressed: list[EventDraft] = []

    def commit(self, draft: EventDraft) -> CommitResult:
        self.suppressed.append(draft)
        return CommitResult(status="shadow")  # nothing durable, nothing published


@dataclass
class CameraPipeline:
    #: None for an offline run over a file (upload, catch-up): no camera produced
    #: those frames, and `count_events.camera_id` is a foreign key, so a placeholder
    #: integer makes every commit fail.
    camera_id: int | None
    session_id: int
    vehicle_label: str
    source: FrameSource
    detector: Detector
    tracker: TrackerBundle
    fsm: CountingFsm
    calibration: Calibration
    sink: CommitSink
    health: CameraHealth | None = None
    source_tag: str = "LIVE"  # LIVE | UPLOAD | CATCHUP
    #: The frame the FS-103 calibration was drawn on, against which movement is
    #: judged. Nothing assigned it before, so FR-1003's camera-movement check was
    #: inert on every camera while health still reported OK. When none is supplied
    #: the first frame is adopted, which makes the check relative to worker start —
    #: a camera moved BEFORE a restart then reads as unmoved, so a stored reference
    #: (media_assets.kind = REF_FRAME) is strongly preferred.
    reference_frame: object | None = None
    #: Called with the closed health periods to persist (BR-17/BR-18). Without a
    #: consumer the list grows for the worker's lifetime.
    persist_health_periods: Callable[[int, list[HealthPeriod]], None] | None = None
    #: FS-404 for a run that has no separate session-open moment — an uploaded file
    #: or a catch-up range, where the session begins with the footage.
    #:
    #: The live worker adopts pre-existing cargo when the session manager assigns a
    #: session (camera_worker._adopt_preexisting). An upload never reaches that call,
    #: so nothing did it there, and every sack already on the bed in the first frame
    #: was counted as a fresh load. Measured on real mill footage: two sacks in the
    #: stacked wall at the back of the truck were counted at t=1.8 s and t=3.0 s —
    #: both fully visible in frame one, so nothing could have been loaded yet.
    #:
    #: FS-804 promises an uploaded video is analysed by the identical pipeline. It
    #: was not: it was analysed by a pipeline missing one rule, in the direction that
    #: inflates the number a dispute is being settled with.
    adopt_preexisting_on_start: bool = False
    #: Called with the ids adopted, so the caller can set the session's
    #: `preexisting_sacks` badge — the operator's cue that NET means "loaded during
    #: this session" and not "sacks on this truck" (FS-306).
    on_preexisting: Callable[[list[int]], None] | None = None
    on_frame: Callable[[FrameObservation, object], None] | None = None
    #: SAC-112. Called with the frame's `OverlayInput` — the boxes/zones/counts/flashes the
    #: overlay is drawn FROM, not the pre-rendered image — so the smooth live view can redraw
    #: the SAME overlay onto the raw camera frames it publishes between (slow) analyses. It is
    #: display-only: it carries no decision and touches no counter, and a failure in it is
    #: absorbed exactly like `on_frame` (see `_safe_call`). None leaves the old path untouched.
    on_overlay: Callable[[object], None] | None = None
    #: (code, message, wall_ts) for every SYSTEM condition the loop detects.
    on_alert: Callable[[str, str, float], None] | None = None
    #: (code, track_id, detail, wall_ts) for every FS-601 counting uncertainty the FSM
    #: decides. Separate from `on_alert` because the two are different things — "the
    #: detector died" and "this crossing was ambiguous" belong in different queues —
    #: and because collapsing them would put a worker failure on a session's record.
    #:
    #: Without this hook the FSM's alerts went into `result.alerts` and were read by
    #: nothing: six of the ten catalogue codes had no producer, the `alerts` table
    #: stayed empty on the live path, no evidence clip was ever cut, and BRD metric M3
    #: (flagged-error coverage) was structurally zero. A possibly-wrong count with no
    #: flag on it is the exact outcome the whole alert catalogue exists to prevent.
    on_uncertainty: Callable[[str, int, str, float], None] | None = None
    overlay_style: OverlayStyle | None = None
    #: Default ON: with it off, FR-1003's poor-view detection never runs at all
    #: while camera health still reports OK — a degraded view with a green dot.
    measure_health: bool = True
    persist_last_frame_ts: Callable[[int, float], None] | None = None
    last_frame_ts_interval_s: float = 1.0
    #: Durable counters at start-up, so the burned-in NET is not 0 until this
    #: process happens to commit something (FS-1101 restarts mid-session).
    #:
    #: **Read once, in `__post_init__`.** Assigning to it on a live pipeline changes
    #: nothing and looks like it worked — which is exactly what happened: the worker
    #: set it after `build_pipeline` returned, the overlay kept drawing NET 0 over a
    #: half-loaded truck, and three tests passed because they exercised the helper
    #: that produces the value rather than the pipeline that consumes it. Use
    #: `seed_counters()` after construction.
    opening_counters: tuple[int, int] = (0, 0)
    session_status: str = ""
    #: Consecutive failing frames tolerated before the worker gives up and alerts.
    max_consecutive_failures: int = 30
    #: Bound on retained per-frame records. Defaults to a bound because the
    #: unbounded value is what caused the OOM; offline runners opt into None.
    retain: int | None = 512
    #: Consecutive out-of-order frames tolerated before the timeline is re-based.
    max_consecutive_skips: int = 12
    #: One worker-level alert per code per this many seconds.
    alert_cooldown_s: float = 30.0
    #: Minimum wall-clock gap between two frame-quality measurements.
    quality_interval_s: float = 1.0
    #: Bound on drafts awaiting retry after a write failure (FSD §13 retry queue).
    max_retry_queue: int = 256
    #: Drives FS-104 shed/recover and keeps the FSM's nominal interval truthful.
    sampler: Sampler | None = None
    #: Monotonic source for measuring per-frame processing cost (injectable).
    monotonic: Callable[[], float] = time.perf_counter

    def __post_init__(self) -> None:
        self.calibration.validate()
        self._counters = self.opening_counters
        style = self.overlay_style or OverlayStyle()
        self._flash_window_s = style.flash_ms / 1000.0
        self._max_flashes = 32
        self._lag_s = 0.0
        self._last_media_ts: float | None = None
        self._last_persist_ts: float | None = None
        self._last_quality_ts: float | None = None
        self._alerted_at: dict[str, float] = {}
        self._consecutive_failures = 0
        self._consecutive_skips = 0
        self._static_mask: tuple[tuple[tuple[int, int], int, int], np.ndarray] | None = None
        self._adopted_reference = False
        self._preexisting_done = False
        self._first_media_ts: float | None = None
        self._retry_queue: list[EventDraft] = []
        self._recent_media_ts: list[float] = []
        self._reset_run_state()
        self._nominal_interval_s = self.sampler.interval() if self.sampler else None
        if self._nominal_interval_s is not None:
            self.fsm.set_nominal_interval(self._nominal_interval_s)

    def run(self) -> PipelineResult:
        result = PipelineResult(retain=self.retain)
        for _ in self.iter_frames(result):
            pass
        return result

    def iter_frames(self, result: PipelineResult) -> Iterator[Frame]:
        """Process frames one at a time, yielding each after it is handled.

        The `finally` drains health periods one last time. Draining happens on a tick
        inside the loop, so any period that CLOSED after the final tick was handed to
        nobody: it sat in `health.periods` until the process exited and the record of that
        outage was lost. BR-17/BR-18 say these are persisted, and the last one before a
        worker stops is the one most likely to be the reason it stopped.

        Found by a test that asserted nothing is retained after draining. It had been
        passing on timing — with a 1 ms offline threshold, whether the last outage closed
        before or after the final tick depended on how busy the box was — so the fault
        surfaced as a flake rather than as a failure, which is how it survived.
        """
        self._reset_run_state()
        flashes: list[FlashEvent] = []

        try:
            yield from self._frames(result, flashes)
        finally:
            self.drain_health_periods()

    def _frames(self, result: PipelineResult, flashes: list[FlashEvent]) -> Iterator[Frame]:
        for frame in self.source.frames():
            try:
                if self._skip_out_of_order(frame, result):
                    yield frame
                    continue
                started = self.monotonic()
                self._process(frame, result, flashes)
                self._observe_backpressure(frame, self.monotonic() - started, result)
                self._last_media_ts = frame.video_ts
                self._consecutive_failures = 0
                self._consecutive_skips = 0
            except _FatalPipelineError as exc:
                # The detector or the model is gone: counting for this camera is
                # over until it is fixed, and FSD §13 requires an explicit alert
                # plus BR-19 gap handling rather than a quiet stop.
                result.stopped_on_error = str(exc)
                result.frames_failed += 1
                self._note_failure(result, f"fatal: {exc}")
                self._alert(
                    result,
                    "SYSTEM",
                    f"AI unavailable on this camera: {exc}",
                    frame,
                    kind="fatal",
                    force=True,
                )
                self._close_source()
                return
            except Exception as exc:  # noqa: BLE001 - deliberate boundary
                self._consecutive_failures += 1
                result.frames_failed += 1
                self._note_failure(result, f"{type(exc).__name__}: {exc}")
                if self._consecutive_failures >= self.max_consecutive_failures:
                    result.stopped_on_error = (
                        f"{self._consecutive_failures} consecutive frame failures"
                    )
                    self._alert(
                        result,
                        "SYSTEM",
                        f"camera worker stopped after {self._consecutive_failures} consecutive "
                        f"frame failures: {exc}",
                        frame,
                        kind="stopped",
                        force=True,
                    )
                    self._close_source()
                    return
                self._alert(
                    result, "SYSTEM", f"frame processing failed: {exc}", frame, kind="frame"
                )

            self._persist_marker(frame)
            result._trim()  # noqa: SLF001 - the dataclass owns its own bound
            yield frame

    def _reset_run_state(self) -> None:
        """Per-run counters. ``iter_frames`` is single-use per source, but the
        instance is not, and stale state made a second run fail every frame."""
        self._last_media_ts = None
        self._last_persist_ts = None
        self._consecutive_failures = 0
        self._consecutive_skips = 0
        self._last_quality_ts = None
        self._alerted_at = {}

    def _skip_out_of_order(self, frame: Frame, result: PipelineResult) -> bool:
        """True when this frame's media time cannot be reconciled with the last.

        The FSM rejects a decreasing timestamp by raising, and ``RtspSource``
        derives ``video_ts`` from a wall clock chrony can step in **either**
        direction. Skipping is right for a stray reordered frame, but skipping
        forever is not: a single forward step leaves every later frame "in the
        past" relative to a bound that only advances on success, so counting
        stops for the life of the worker while nothing looks like a stop. After
        ``max_consecutive_skips`` the timeline is re-based deliberately and the
        engines are told, once.
        """
        last = self._last_media_ts
        if last is None or frame.video_ts >= last:
            return False
        self._consecutive_skips += 1
        if self._consecutive_skips <= self.max_consecutive_skips:
            self._note_failure(
                result,
                f"media time went backwards ({frame.video_ts:.3f} < {last:.3f}) — frame skipped",
            )
            self._alert(
                result, "SYSTEM", "stream time went backwards", frame, kind="time-backwards"
            )
            return True
        # The stream's clock has genuinely moved. Re-base rather than skip: a
        # deliberate discontinuity with one alert beats an invisible dead camera.
        self._note_failure(
            result,
            f"media time did not recover after {self._consecutive_skips} frames — timeline "
            f"re-based to {frame.video_ts:.3f}; track identities do not carry across the jump",
        )
        self._alert(
            result,
            "SYSTEM",
            "stream timeline jumped and was re-based; counting resumed with new track identities",
            frame,
            kind="time-rebased",
            force=True,
        )
        self.fsm.reset_timeline()
        self.tracker.reset()
        self._last_media_ts = None
        self._consecutive_skips = 0
        return False

    def _persist_marker(self, frame: Frame) -> None:
        """FS-1101 needs this to compute the downtime window after a crash.

        LIVE only: an upload or catch-up run stamped with processing time would
        overwrite the real camera's marker and corrupt that window.
        """
        if self.persist_last_frame_ts is None or self.source_tag != "LIVE":
            return
        due = (
            self._last_persist_ts is None
            or (frame.ts - self._last_persist_ts) >= self.last_frame_ts_interval_s
        )
        if not due:
            return
        if self._safe_call(self.persist_last_frame_ts, self.camera_id, frame.ts):
            self._last_persist_ts = frame.ts

    def tick(self, ts: float) -> list[PipelineAlert]:
        """Advance wall-clock health with no frame — a stalled source is an input.

        The frame loop blocks inside the source's reconnect backoff, so nothing
        in here can notice an outage on its own. A supervisor timer calls this;
        without it ``CameraHealth.on_tick`` is never reached and the FS-104 /
        BR-17 "Camera Offline — Sack Count May Be Incomplete" banner is
        unreachable no matter how long the feed is dead.

        **Not thread-safe.** ``CameraHealth`` holds indices into its period list
        and has no lock, so a supervisor must call this on the same thread that
        drives ``iter_frames`` (or serialise the two itself). Two concurrent
        ticks can double-emit CAMERA_OFFLINE and corrupt the period indices.
        """
        out: list[PipelineAlert] = []
        if self.health is None:
            return out
        before = self.health.status
        self.health.on_tick(ts)
        if self.health.status == "OFFLINE" and before != "OFFLINE":
            alert = PipelineAlert(code="CAMERA_OFFLINE", message=BANNER_OFFLINE, ts=ts, media_ts=ts)
            out.append(alert)
            self._safe_call(self.on_alert, alert.code, alert.message, ts)
        self.drain_health_periods()
        return out

    def seed_counters(self, loaded: int, removed: int) -> None:
        """Set the running tally a restart resumes from (FS-1101).

        This exists because assigning `opening_counters` after construction does
        nothing — the field is consumed once, in `__post_init__`. The overlay is drawn
        from `_counters`, so the visible symptom of that no-op was "NET 0" burned into
        the evidence video of a truck with 57 sacks already on it: the count itself was
        safe in `count_events`, but the artefact used to settle a dispute was wrong.

        Both fields are set so the pipeline cannot end up in a state where the value it
        reports having started from and the value it is counting from disagree.
        """
        self.opening_counters = (int(loaded), int(removed))
        self._counters = self.opening_counters

    def _process(self, frame: Frame, result: PipelineResult, flashes: list[FlashEvent]) -> None:
        """Everything that happens to one frame. Raises on failure; the caller classifies."""
        loaded, removed = self._counters
        result.last_frame_ts = frame.ts

        if self.reference_frame is None and not self._adopted_reference:
            # Adopt the first frame so the movement check is active at all, and say
            # plainly what that costs: it detects movement since THIS start, not
            # since calibration.
            self.reference_frame = frame.image.copy()
            self._adopted_reference = True
            log.warning(
                "calibration_reference_adopted_from_first_frame",
                camera_id=self.camera_id,
                detail="camera movement is judged relative to worker start, not to calibration",
            )
        quality: FrameQuality | None = None
        if self.measure_health and self.health is not None and self._quality_due(frame.ts):
            # Throttled, and never computed when nothing consumes it. Measured at
            # 1080p: 28 ms without a reference frame and 225 ms WITH one (phase
            # correlation dominates) — 2.7x the whole 83 ms frame budget per
            # camera. poor_view_after_s is 15 s, so a ~1 Hz sample loses nothing,
            # and CameraHealth already treats an unmeasured frame as "unknown"
            # rather than "fine".
            quality = measure_quality(
                frame.image,
                self.reference_frame,  # type: ignore[arg-type]
                thresholds=self.health.thresholds,
                static_mask=self._static_mask_for(frame),
            )
            self._last_quality_ts = frame.ts
        if self.health is not None:
            # on_tick BEFORE on_frame: if frames stopped and have now resumed,
            # this is what records the outage that just ended. on_frame then
            # closes it, so the period lands in the record with both timestamps
            # instead of the gap vanishing (BR-17).
            result.system_alerts.extend(self.tick(frame.ts))
            # Wall time: health is about the real world, not the media timeline.
            self.health.on_frame(frame.ts, quality)

        try:
            detections = self.detector.detect(frame.image)
        except Exception as exc:
            raise _FatalPipelineError(f"detector failed: {exc}") from exc
        in_zone: list[Detection] = []
        # SAC-76. The rejected half of the same filter, counted instead of dropped in
        # silence. This tally is only sacks — the class counted as loading events — because
        # a sack thrown away by the loading-zone filter is a count that was in the picture
        # and never tested against the bed. Tallied here, where the fact is known, and
        # added to the result beside `frames_processed` at the end of the frame.
        sacks_thrown_out = 0
        # SAC-78. The same filter's other loss, and the one that made the diagnosis say
        # something false: with no hand-traced bed the counting region comes from a
        # detected vehicle (FS-306), so a vehicle discarded here is a region that never
        # exists — and the run then reported "no whole truck was ever in shot" about a
        # truck it had detected and thrown away itself.
        vehicles_thrown_out = 0
        for detection in detections:
            if self.calibration.contains(detection.bbox):
                in_zone.append(detection)
                continue
            # Two independent questions about one discarded box, so neither `if` can
            # silence the other.
            if detection.class_name == "sack":
                sacks_thrown_out += 1
            if self._would_have_been_tracked_as_a_vehicle(detection):
                vehicles_thrown_out += 1
        # Media time: association and expiry are identity questions, and the
        # tracker must see the same intervals the FSM does.
        sacks, vehicles = self.tracker.update(in_zone, ts=frame.video_ts)

        # The frame's own size, because the provisional mode's region IS the whole frame
        # and `Calibration` carries no size to build it from.
        # Read off the decoded image rather than the source's advertised resolution: a
        # region is only ever tested against boxes in this image's pixels, and the two
        # disagree on a stream that re-negotiates.
        zones = self._derive_zones(
            vehicles, frame_size=(frame.image.shape[1], frame.image.shape[0])
        )
        # FS-203 zone-membership flags: the tracker cannot fill these (it has no
        # calibration), so this stage — which owns it — does.
        observation = FrameObservation(
            camera_id=self.camera_id,
            ts=frame.ts,
            video_ts=frame.video_ts,
            model_version_name=self.detector.model_version_name,
            sacks=[self._with_zones(s, zones) for s in sacks],
            vehicles=[self._with_zones(v, zones) for v in vehicles],
        )
        result.observations.append(observation)
        self._maybe_adopt_preexisting(observation, zones)
        # Media time again: for a live stream video_ts is elapsed wall time so the
        # two agree, but for a file decoded at max speed they do not — wall time
        # here makes dwell thresholds unreachable and every upload session counts
        # zero, breaking FS-804's "identical analysis pipeline" guarantee.
        step = self.fsm.step(
            FrameInput(
                ts=frame.video_ts,
                sacks=[
                    SackObservation(track_id=s.track_id, bbox=s.bbox, confidence=s.confidence)
                    for s in sacks
                ],
                vehicles=list(zones.values()),
            )
        )
        result.events.extend(step.events)
        result.alerts.extend(step.alerts)
        result.notes.extend(step.notes)
        for uncertainty in step.alerts:
            # `frame.ts` (wall clock), not the FSM's media time: the consumer cuts a
            # 20-second evidence clip around this moment out of the ring buffer, and
            # the ring is indexed by the real world (DR-104).
            self._safe_call(
                self.on_uncertainty,
                uncertainty.code,
                uncertainty.track_id,
                uncertainty.detail,
                frame.ts,
            )

        loaded, removed = self._drain_retry_queue(result, frame, loaded, removed)

        for event in step.events:
            commit = self.sink.commit(self._draft(event, frame))
            result.commit_results.append(commit)
            if commit.status == "committed":
                # Only overwrite from a sink that actually reports session
                # counters; `or 0` turned an opening (57, 3) into (0, 0) for an
                # offline sink that reports none.
                if commit.loaded is not None:
                    loaded = commit.loaded
                if commit.removed is not None:
                    removed = commit.removed
                bbox = next((s.bbox for s in sacks if s.track_id == event.track_id), (0, 0, 0, 0))
                flashes.append(FlashEvent(kind=event.kind, ts=event.ts, bbox=bbox))
            elif commit.status == "failed":
                self._on_commit_failed(event, result, frame)
            elif commit.status == "duplicate":
                # The FSM only emits an event it considers new, so a committing
                # sink answering "already there" means the two disagree about what
                # is stored. FS-304's key is (track, vehicle_key, type) while the
                # table's is (session, camera, track, type), so this is reachable
                # for one sack moved between two trucks — and it drops a real
                # count. Never treated as benign.
                self._note_failure(
                    result,
                    f"sink reported a duplicate for a newly decided {event.kind} on track "
                    f"{event.track_id} ({event.vehicle_key}) — count not stored",
                )
                self._alert(
                    result,
                    "SYSTEM",
                    f"count event suppressed as a duplicate although the counting engine "
                    f"considered it new (track {event.track_id}, {event.vehicle_key})",
                    frame,
                    kind="unexpected-duplicate",
                )

        self._counters = (loaded, removed)

        if self.on_frame is not None or self.on_overlay is not None:
            drawn_line = self.calibration.counting_line_in_use
            overlay_input = OverlayInput(
                frame=frame.image,
                ts=frame.video_ts,  # same base as the flash timestamps
                sacks=sacks,
                vehicles=vehicles,
                track_states=self.fsm.states(),
                zones=self._drawable_zones(zones),
                net=loaded - removed,
                loaded=loaded,
                removed=removed,
                flashes=[f for f in flashes if frame.video_ts - f.ts <= self._flash_window_s],
                banners=self.health.banners() if self.health else [],
                vehicle_labels={v.track_id: self.vehicle_label for v in vehicles},
                session_status=self.session_status,
                commits_enabled=self.sink.commits_events,
                counting_line=((drawn_line.p1, drawn_line.p2) if drawn_line is not None else None),
            )
            if self.on_frame is not None:
                annotated = render(overlay_input, self.overlay_style)
                self._safe_call(self.on_frame, observation, annotated, result=result)
            # SAC-112. Hand the overlay INGREDIENTS (not the pre-rendered image) to the
            # smooth live view, which redraws them onto the raw camera frames it publishes
            # between analyses. Best-effort and display-only — a live-view failure must not
            # touch the count or stop the loop, exactly like `on_frame` above.
            if self.on_overlay is not None:
                self._safe_call(self.on_overlay, overlay_input, result=result)
        # Bounded to the flash window: trimming only the render left the list
        # growing for the life of the worker.
        del flashes[: max(0, len(flashes) - self._max_flashes)]
        # Counted last, so a frame that failed is not reported as processed: an
        # FS-804 progress bar built on this would otherwise read 100% having
        # counted nothing.
        #
        # The four region counters are incremented HERE, beside it, for the same reason:
        # they are reported as proportions of `frames_processed`, and incrementing them
        # next to `_derive_zones` or the zone filter (which is where the facts are known)
        # would let a frame that raised afterwards be counted in the numerator and not the
        # denominator — "a truck was in shot on 1,776 of 1,775 frames".
        if any(not vehicle_zone.zone.is_degenerate() for vehicle_zone in zones.values()):
            result.frames_with_region += 1
        if sacks:
            result.frames_with_sacks += 1
        if sacks_thrown_out:
            result.frames_with_sacks_outside_zone += 1
        if vehicles_thrown_out:
            result.frames_with_vehicle_outside_zone += 1
        result.frames_processed += 1

    def _observe_backpressure(self, frame: Frame, elapsed_s: float, result: PipelineResult) -> None:
        """Feed the sampler real processing lag and follow its rate decision.

        Nothing called ``observe_lag`` before, so ``shedding`` stayed False
        forever: the FSD §13 inference-overload row was unimplemented and its
        SYSTEM alert unreachable. And whenever the rate *does* change the FSM must
        be told, because ``FsmParams`` denominates the dwell credit in frames —
        a stale interval silently stops counting short visits exactly when the
        system is already struggling.
        """
        if self.sampler is None:
            return
        budget = self.sampler.interval()
        # ACCUMULATED deficit, not a smoothed instantaneous overshoot. max_backlog_s
        # is a backlog: an exponential average of per-frame overshoot converges to
        # the overshoot, so with the shipped 3.0 s threshold a machine running 3x
        # over budget never shed at all — it took a single 3.09 s frame. A deficit
        # that accumulates crosses the threshold in bounded time and drains when
        # the worker catches up, which is what the FSD row describes.
        self._lag_s = max(0.0, self._lag_s + elapsed_s - budget)
        message = self.sampler.observe_lag(self._lag_s, ts=frame.ts)
        if message is not None:
            self._note_failure(result, message)
            self._alert(result, "SYSTEM", message, frame, kind="shedding")
        # The FsmParams contract is the rate frames ACTUALLY arrive at, not the
        # configured one: under overload the real interval is what keeps the
        # frame-denominated dwell credit honest.
        measured = self._measured_interval(frame)
        interval = measured if measured is not None else self.sampler.interval()
        if self._nominal_interval_s is None or abs(interval - self._nominal_interval_s) > 1e-6:
            self._nominal_interval_s = interval
            self.fsm.set_nominal_interval(interval)
            log.info(
                "sampling_rate_changed",
                camera_id=self.camera_id,
                interval_s=round(interval, 4),
                shedding=self.sampler.shedding,
            )

    def _on_commit_failed(self, event: FsmEvent, result: PipelineResult, frame: Frame) -> None:
        """FSD §13: no count change, a retry queue, and a red SYSTEM alert.

        Two mechanisms, because neither alone is enough. The FSM rollback lets the
        decision be re-earned by re-observation, but only while the sack stays
        tracked; if the truck departs before the database returns, that count is
        gone. So the draft is *also* queued for retry, and the queue is bounded and
        loud when it overflows — a silently dropped retry is the same undercount by
        another route.
        """
        result.commit_failures += 1
        rolled_back = self.fsm.rollback(event)
        draft = self._draft(event, frame)
        if len(self._retry_queue) < self.max_retry_queue:
            self._retry_queue.append(draft)
            queued = f"queued for retry ({len(self._retry_queue)} pending)"
        else:
            result.retries_dropped += 1
            queued = (
                f"RETRY QUEUE FULL at {self.max_retry_queue} — this count is lost and the "
                "session total is now known to be low"
            )
            self._note_failure(result, queued)
        outcome = "rolled back" if rolled_back else "ROLLBACK FAILED"
        message = f"commit failed for {event.kind} on track {event.track_id}; {outcome}, {queued}"
        self._note_failure(result, message)
        self._alert(
            result,
            "SYSTEM",
            f"Event write failed — count unchanged. {message}",
            frame,
            kind="commit-failed",
        )

    def _drain_retry_queue(
        self, result: PipelineResult, frame: Frame, loaded: int, removed: int
    ) -> tuple[int, int]:
        """Re-attempt queued drafts. FS-304's UNIQUE makes a double-retry a no-op."""
        if not self._retry_queue:
            return loaded, removed
        still_failing: list[EventDraft] = []
        for draft in self._retry_queue:
            outcome = self.sink.commit(draft)
            result.commit_results.append(outcome)
            if outcome.status == "committed":
                if outcome.loaded is not None:
                    loaded = outcome.loaded
                if outcome.removed is not None:
                    removed = outcome.removed
                result.retries_succeeded += 1
                log.info("event_retry_succeeded", camera_id=self.camera_id, type=draft.type)
            elif outcome.status == "duplicate":
                # Already durable — the first attempt landed after all, or another
                # retry did. Dedup is why replaying a draft is safe (FS-304).
                result.retries_succeeded += 1
            else:
                still_failing.append(draft)
        self._retry_queue = still_failing
        if still_failing:
            self._alert(
                result,
                "SYSTEM",
                f"{len(still_failing)} count event(s) still unwritten — the displayed total is "
                "behind the counted total",
                frame,
                kind="retry-pending",
            )
        return loaded, removed

    def _static_mask_for(self, frame: Frame) -> np.ndarray | None:
        """Grid cells outside the loading zone, cached per frame geometry.

        The calibration is what tells us where nothing should move, so the
        movement check is confined to it — inside the zone a truck legitimately
        replaces the view and no snapshot comparison can tell that from a knock.
        """
        if self.health is None:
            return None
        height, width = frame.image.shape[:2]
        key = (self.health.thresholds.grid, width, height)
        if self._static_mask is None or self._static_mask[0] != key:
            mask = static_cell_mask(
                self.health.thresholds.grid, self.calibration.loading_zone, (width, height)
            )
            self._static_mask = (key, mask)
        return self._static_mask[1]

    def drain_health_periods(self) -> list[HealthPeriod]:
        """Hand closed health periods to the persistence callback and forget them."""
        if self.health is None:
            return []
        closed = self.health.drain_periods()
        if closed and self.persist_health_periods is not None:
            self._safe_call(self.persist_health_periods, self.camera_id, closed)
        return closed

    def _quality_due(self, ts: float) -> bool:
        last = self._last_quality_ts
        return last is None or (ts - last) >= self.quality_interval_s

    def _measured_interval(self, frame: Frame) -> float | None:
        """Mean media-time interval over a short window of recent frames."""
        self._recent_media_ts.append(frame.video_ts)
        if len(self._recent_media_ts) > 12:
            del self._recent_media_ts[0]
        if len(self._recent_media_ts) < 3:
            return None
        span = self._recent_media_ts[-1] - self._recent_media_ts[0]
        steps = len(self._recent_media_ts) - 1
        return span / steps if span > 0 else None

    @property
    def pending_retries(self) -> int:
        """Events decided but not yet durable. Non-zero means the count is low."""
        return len(self._retry_queue)

    def _note_failure(self, result: PipelineResult, message: str) -> None:
        result.failures.append(message)
        log.error("pipeline_frame_failure", camera_id=self.camera_id, detail=message)

    def _alert(
        self,
        result: PipelineResult,
        code: str,
        message: str,
        frame: Frame,
        *,
        kind: str | None = None,
        force: bool = False,
    ) -> None:
        """Record a worker-level condition, at most once per cooldown per kind.

        The cooldown is not cosmetic: a database outage produced ~2,400 identical
        SYSTEM alerts an hour in review, each delivered through ``on_alert`` to the
        very dependency that was down, into a queue FS-604 never expires.

        Two rules keep it from silencing anything that matters. It is keyed on
        ``kind``, not on the FS-601 ``code``, so "the stream jumped" cannot suppress
        "the commit failed" — every SYSTEM condition would otherwise share one
        bucket. And ``force`` bypasses it entirely for terminal alerts: suppressing
        "the worker stopped" is precisely the silence this cooldown must not cause.
        """
        bucket = kind or code
        last = self._alerted_at.get(bucket)
        if not force and last is not None and (frame.ts - last) < self.alert_cooldown_s:
            return
        self._alerted_at[bucket] = frame.ts
        result.system_alerts.append(
            PipelineAlert(code=code, message=message, ts=frame.ts, media_ts=frame.video_ts)
        )
        self._safe_call(self.on_alert, code, message, frame.ts)

    def _safe_call(
        self,
        callback: Callable[..., object] | None,
        *args: object,
        result: PipelineResult | None = None,
    ) -> bool:
        """Invoke a caller-supplied callback; a failure in it never stops counting.

        Every callback here is an I/O boundary — the alert sink writes a row, the
        frame bus publishes to Redis, the marker writes to PostgreSQL. Those are
        the same dependencies whose failure the error handling exists to absorb,
        so letting one escape from *inside* the handler killed the worker exactly
        as before it was guarded.
        """
        if callback is None:
            return False
        try:
            callback(*args)
        except Exception as exc:  # noqa: BLE001 - deliberate boundary
            name = getattr(callback, "__name__", type(callback).__name__)
            log.warning(
                "pipeline_callback_failed",
                camera_id=self.camera_id,
                callback=name,
                error=str(exc),
            )
            if result is not None:
                # Absorbed, but not hidden: a frame bus that has been failing for
                # an hour is something an operator needs to be able to see.
                result.callback_failures += 1
                result.failures.append(f"callback {name} failed: {type(exc).__name__}: {exc}")
            return False
        return True

    def _close_source(self) -> None:
        closer = getattr(self.source, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception as exc:  # noqa: BLE001 - shutdown must not mask the cause
                log.warning("source_close_failed", camera_id=self.camera_id, error=str(exc))

    def _with_zones(self, tracked: TrackedObject, zones: dict[str, VehicleZone]) -> TrackedObject:
        """Attach FS-203 membership flags for the loading zone and each vehicle.

        The ``loading`` flag is recomputed rather than assumed: detections are
        filtered by the loading zone before tracking today, so it is always True
        for a live track — but FS-203 specifies the flag per track, and an offline
        or catch-up caller that skips the pre-filter needs the real answer.
        """
        flags = {"loading": self.calibration.contains(tracked.bbox)}
        for key, vehicle_zone in zones.items():
            flags[key] = not vehicle_zone.zone.is_degenerate() and vehicle_zone.zone.contains(
                center(tracked.bbox)
            )
        return replace(tracked, zones=flags)

    def _maybe_adopt_preexisting(
        self, observation: FrameObservation, zones: dict[str, VehicleZone]
    ) -> None:
        """FS-404 for a run that begins with its own footage, over the whole window.

        Bounded by `t_confirm_in_s` from the first frame processed, because past that a
        sack could legitimately have arrived and earned its count, and adopting it then
        would suppress a real load instead of a phantom one. Nothing can be counted
        before the window closes either — `t_confirm_in_s` IS the dwell a load has to
        earn — so adopting anything found on the bed inside it cannot take a count away
        that would otherwise have been made.

        **Every frame of that window, not the first one that happens to hold a sack.**
        The earlier version latched on the first sack-bearing frame whether or not any
        of those sacks were on the bed, and that is not the same test: measured on the
        owner's tailgate footage, frame one holds exactly one sack box — the folded
        tarpaulin at the top of the picture, centred *above* the traced bed. So
        `inside` came out empty, adoption was spent, and the standing pile that was
        plainly in shot from the first frame was never adopted. `preexisting_sacks`
        read false on a truck that arrived part-loaded.

        `adopt_preexisting` skips a track it has already ghosted and a track that was
        ever seen outside a zone, so running it repeatedly inside the window adopts
        each sack at most once and still cannot swallow a sack that crossed in.
        """
        if not self.adopt_preexisting_on_start or self._preexisting_done:
            return
        if self._first_media_ts is None:
            self._first_media_ts = observation.video_ts
        if observation.video_ts - self._first_media_ts > self.fsm.params.t_confirm_in_s:
            self._preexisting_done = True
            return
        inside = {
            sack.track_id: key
            for sack in observation.sacks
            for key, is_inside in sack.zones.items()
            if is_inside and key in zones
        }
        if not inside:
            return
        adopted = self.fsm.adopt_preexisting(inside, observation.video_ts)
        if not adopted:
            return
        log.info(
            "preexisting_sacks_adopted",
            session_id=self.session_id,
            source=self.source_tag,
            tracks=adopted,
        )
        self._safe_call(self.on_preexisting, adopted)

    def _would_have_been_tracked_as_a_vehicle(self, detection: Detection) -> bool:
        """Whether the zone filter, in discarding this box, cost the run a vehicle track.

        SAC-78. Asked of the **vehicle tracker itself** — its own `class_name` and its own
        `activation_confidence` — and that is the whole correctness of the note this feeds.
        `VehicleTracker.update` keeps exactly the detections matching those two conditions,
        so exactly those detections are the ones that could have produced a vehicle track
        and therefore, through `_derive_zones`, a counting region.

        The near-miss to avoid: a `vehicle` box BELOW `activation_confidence` would have
        been dropped by the tracker whether the watched part kept it or not, so it never
        had a region in it. Counting it would fire the note on a camera where the truck was
        never trackable — which is why the tracker's own `activation_confidence` gates this
        rather than any vehicle-ish box at any confidence.
        """
        vehicles = self.tracker.vehicles
        return (
            detection.class_name == vehicles.class_name
            and detection.confidence >= vehicles.params.activation_confidence
        )

    def _detector_can_emit_vehicle(self) -> bool:
        """Whether the detector running here could EVER hand `_derive_zones` a vehicle.

        A property of the weights, asked once per frame of the detector's own class map
        (`detect.counting_classes_of`) and never of what this frame contained. That
        distinction is the correctness of the provisional mode below and not a detail:
        gate it on "no vehicle was tracked this frame" instead and a camera that sees a
        truck intermittently would alternate between `vehicle-<id>` and
        `PROVISIONAL_BED_KEY`, so one physical sack crossing one bed could be counted
        once under each — FS-304 dedups per (track, vehicle_key, kind) and would see two
        different vehicles. Read from the class map, the mode is fixed for the whole run
        and the keys cannot mix.

        **Unknown answers True**, which keeps every detector this cannot introspect on
        the FS-306 behaviour it has always had — including `CameraPipeline.__new__` test
        doubles that carry no detector at all, hence `getattr` for the attribute as well.
        """
        classes = counting_classes_of(getattr(self, "detector", None))
        if classes is None:
            return True
        return "vehicle" in classes

    @property
    def uses_provisional_region(self) -> bool:
        """Whether this run counts against a GUESSED region rather than a measured one.

        True when nobody traced a bed for this camera and the detector cannot ever emit
        the `vehicle` a region would otherwise be derived from. Public because the count
        it produces has to be reported as provisional wherever it is shown: `uploads` and
        `camera_worker` read it into `counting_region.RegionReport`, which is the only
        thing standing between a guessed count and a screen presenting it as a measured
        one.

        **This is the REGION-SELECTION switch, not a note flag**, and SAC-157 round 2 learned
        that the hard way. `_derive_zones` reads it below to decide whether to build the
        whole-frame provisional zone, so a version of this property that excluded
        line-counted cameras — written to stop a note firing — gave every line camera with
        no bed NO COUNTING REGION AT ALL, which is every camera calibrated through the UI.
        Measured consequences, before review caught it: `frames_with_region` fell to 0, so
        the note got WORSE (`TRUCK_BED_GUESSED`, filtered off the load page, became
        `NO_TRUCK_BED`, which is rendered under the figure); FS-404 adoption died, because
        `_maybe_adopt_preexisting` intersects with these zones, so a sack already on the
        truck at session open was counted as a REMOVE and **the net went negative**; and
        `sessions.preexisting_sacks` stopped being set — and that is worse than it sounds,
        which the first version of this paragraph got backwards. The column is
        `Boolean, nullable=False, default=False` (`app/models/tables.py:178-180`) and its
        readers test `is False` to **buy** the line-placement verdict, not to decline it. So a
        run whose adoption died reads as "arrived empty" and gets a backwards-line verdict
        ASSERTED over a truck that arrived part-loaded, rather than merely losing a badge.

        A wrong SIGN is the sharpest of those three, and the file that says why is
        `line_placement.py` at its own `:26-27`: "a misplaced *zone* costs recall, a
        misplaced *line* can invert the sign". (An earlier version of this paragraph said
        that file "calls it worse than a zero". It does not — `grep worse` over it returns
        two hits, neither about a negative count — and the phrasing was this author's own,
        from `counting_region.py:82-85`, re-attributed with a line cite. A fabricated
        citation reads as evidence that something was established.)

        If a note about line cameras needs suppressing, suppress it in the note
        predicates — `RegionReport.counts_on_a_line` — and never here.

        Fixed for the life of the run, because both of its inputs are: a `Calibration` is
        frozen and a class map belongs to a loaded file. So a caller may read it once, and
        both of them do.
        """
        return not self.calibration.uses_fixed_bed and not self._detector_can_emit_vehicle()

    @staticmethod
    def _drawable_zones(zones: dict[str, VehicleZone]) -> dict[str, Box]:
        """The zone boxes the overlay draws — every zone whose `draw` flag is set.

        The provisional full-frame region sets `draw=False`: it spans the whole picture, so
        drawing it is a border on the frame edge labelled with an internal key, not a
        counting region worth showing. It still counts; it is only not drawn. A traced bed
        and a vehicle-derived zone each mark out a real part of the picture and stay drawn.
        A named method, not an inline comprehension, so "the provisional region is not
        drawn" is a property a test can pin rather than a clause one edit could drop.
        """
        return {key: vz.zone for key, vz in zones.items() if vz.draw}

    def _derive_zones(
        self,
        vehicles: list[TrackedObject],
        *,
        frame_size: tuple[int, int] | None = None,
    ) -> dict[str, VehicleZone]:
        """The regions a sack must cross into to be counted (FS-306).

        Three modes, and which one applies is a property of how the camera is mounted and
        of what the detector running on it can see:

        * **Vehicle-derived** (default, FS-306): the zone is each detected truck's
          bbox intersected with the bed band, so it follows a truck that parks a
          little differently each time. Requires the whole truck to be in shot.
        * **Fixed bed** (FS-103/OQ-18): the operator drew the bed once and counting
          happens against that. This is the mode for a camera looking down *into* the
          bed — the truck fills the frame, nothing vehicle-shaped is detectable, and
          the derived zone would be degenerate on every frame. That produces a count
          of zero from a perfect detector, so without this mode such a camera cannot
          be used at all (FR-101 requires the mill's existing cameras to work).
        * **Provisional whole frame**: no bed was traced AND the detector cannot ever emit
          a `vehicle`, so the first mode has no input and the second has no drawing. The
          whole frame is used instead — NOT narrowed to the bed band; the comment beside
          the `Box` below says why, and `PROVISIONAL_BED_KEY` keeps the name of the
          narrower shape this started as.

        The third mode exists because the first two left a gap that swallowed every
        shipped install. `calibration_store.DEFAULT_BED_BAND` has always promised what
        happens with no zone drawn — "monitor the whole frame, with a band wide enough to
        cover any bed. Less accurate than a drawn zone **and it still counts**, which is
        the right trade — the Settings screen says 'not calibrated' so the operator can
        fix it, whereas a narrow guessed band would report a confident zero" — and the
        band was applied to a vehicle bbox that the shipped detector
        (`models/sack-detector-cuval-v1`, classes `{"0": "sack"}`) cannot produce. So
        `zones` came out empty on every frame, `counting_fsm._step_track` never found a
        sack inside anything, and a fresh install counted zero for ever from a detector
        that was seeing the sacks. The confident zero the docstring refused was what the
        code did.

        `frame_size` is `(width, height)` and is only read by the third mode: `Calibration`
        carries no frame size (it is scaled to one at construction), so the frame has to
        supply it. Optional so the two older modes keep the call signature they had, and
        **refused rather than guessed** when the third mode needs it and it is absent —
        inventing a frame size would put the counting region somewhere nobody chose.
        """
        if self.calibration.uses_fixed_bed:
            # One zone for the camera, present on every frame whether or not a truck
            # was recognised. `FIXED_BED_KEY` is a stable vehicle_key, so FS-304's
            # per-(track, vehicle) dedup and the FSM's attribution work unchanged.
            return {
                FIXED_BED_KEY: VehicleZone(
                    vehicle_key=FIXED_BED_KEY,
                    zone=bounding_box(self.calibration.fixed_bed_zone or []),
                    # The one place this is true. `FsmParams.max_sack_bed_width_frac`
                    # declines a count on a box too wide to be one sack, and it is
                    # allowed to do that only against a bed somebody measured — not
                    # against 0.9 of whatever box the detector drew round a truck.
                    bed_traced=True,
                )
            }
        if self.uses_provisional_region:
            if frame_size is None:
                raise ValueError(
                    "the provisional counting region needs the frame's size and none was "
                    "given: no bed is traced for this camera and its detector has no "
                    "`vehicle` class, so the region is the whole frame"
                )
            frame_w, frame_h = frame_size
            # One zone for the camera, on every frame, exactly like the fixed bed above —
            # and for the same reason: it depends on no detection, so it cannot come and go.
            #
            # It is the WHOLE frame, not narrowed to the bed band. Every camera points at its
            # own angle, so there is no one band that is "the bed" across cameras — a fixed
            # 0.35–0.95 strip is the bed on none of them — and a sack anywhere in shot is a
            # sack to count. A sack is still counted only ONCE: the FSM dedups per
            # (track, vehicle_key), and it commits only after a track has been seen stably,
            # so a still sack that was already in shot when the session opened is adopted as
            # a ghost (FS-404) rather than counted. `bed_band`/`bed_inset` are left for the
            # traced-bed and vehicle-derived zones, which are a measured or detected shape a
            # band legitimately trims; there is no such shape to trim here.
            return {
                PROVISIONAL_BED_KEY: VehicleZone(
                    vehicle_key=PROVISIONAL_BED_KEY,
                    zone=Box(0.0, 0.0, float(frame_w), float(frame_h)),
                    # **False, and it must stay False.** `bed_traced` is the single gate on
                    # `FsmParams.max_sack_bed_width_frac` — the one rule that takes a sack
                    # off a count — and that rule asks what fraction of a MEASURED bed's
                    # width one box spans. This zone is the whole picture, which nobody
                    # measured, so the rule has no denominator it could honestly apply.
                    bed_traced=False,
                    # Not drawn. A rectangle round the entire frame is a border on the
                    # picture edge, not a counting region worth showing — and it was being
                    # drawn labelled with the internal key "frame-band". `overlay.render`
                    # skips zones with draw=False; every other zone stays drawn.
                    draw=False,
                )
            }
        zones: dict[str, VehicleZone] = {}
        for vehicle in vehicles:
            key = f"vehicle-{vehicle.track_id}"
            zone: Box = interior_zone(
                vehicle.bbox, self.calibration.bed_band, self.calibration.bed_inset
            )
            zones[key] = VehicleZone(vehicle_key=key, zone=zone)
        return zones

    def _draft(self, event: FsmEvent, frame: Frame) -> EventDraft:
        # Stored ``ts`` is always the system clock (DR-104 single time base);
        # the media-relative time the FSM decided on travels in ``extra`` so
        # upload results and catch-up windows can be reconstructed exactly.
        return EventDraft(
            session_id=self.session_id,
            camera_id=self.camera_id,
            track_id=event.track_id,
            vehicle_label=self.vehicle_label,
            # `vehicle_label` above is ONE STRING PER SESSION — `self.vehicle_label` is a
            # single field, fed from the session's own label — so it says which load this is
            # and nothing about which truck the sack went onto. `vehicle_key` is the FSM's
            # per-truck discriminator and is the identity the count-write alert path keys on;
            # passing it only inside `extra` (as this did) kept it out of that path entirely.
            vehicle_key=event.vehicle_key,
            type=event.kind,
            ts=utc_from_ts(frame.ts),
            confidence=event.confidence,
            source=self.source_tag,  # type: ignore[arg-type]
            extra=_draft_extra(event, frame),
        )


def _draft_extra(event: FsmEvent, frame: Frame) -> dict:
    """The stored event's ``extra`` — media time, truck key, and where it crossed.

    The crossing position is normalised to 0-1 against THIS frame's decoded size, and
    that normalisation happens here because this is the only place that has both the
    FSM's chosen box (pixels) and the image it was measured in. A stream that
    re-negotiates its resolution mid-load would otherwise leave two events on one
    camera measured against different denominators.

    Recorded so two cameras watching one truck can be reconciled sack-by-sack rather
    than by comparing their totals. It is deliberately NOT presented as a
    cross-camera coordinate: two cameras at different angles do not share a frame,
    so a consumer may use this to tell crossings apart WITHIN a camera and must not
    read equality across cameras as the same sack. Absent when the event carries no
    box, and absent rather than zero — a position of (0, 0) is a corner of the
    picture, which is a claim, and no claim is the honest value.
    """
    extra: dict = {"video_ts": event.ts, "vehicle_key": event.vehicle_key}
    if event.bbox is None:
        return extra
    frame_h, frame_w = frame.image.shape[0], frame.image.shape[1]
    if frame_w <= 0 or frame_h <= 0:
        return extra
    x1, y1, x2, y2 = event.bbox
    extra["crossing"] = {
        "x": ((x1 + x2) / 2.0) / frame_w,
        "y": ((y1 + y2) / 2.0) / frame_h,
    }
    return extra
