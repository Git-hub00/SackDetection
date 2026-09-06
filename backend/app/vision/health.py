"""Camera health — FS-104 (OFFLINE / POOR_VIEW) and FS-504 (clock skew).

The rule these detectors serve is the BRD's central honesty requirement: when
conditions defeat reliable vision the system SAYS SO (FR-1002/FR-1003,
NFR-701) instead of quietly producing a number. Every condition therefore
carries its start and end timestamps so the affected period is auditable
against a session (BR-17/BR-18).

All detectors are pure state machines over injected timestamps — no clocks
inside, so periods are testable exactly.

Three distinctions in here are load-bearing, and collapsing any of them turns a
degraded camera into a silently-trusted one:

* **"Never saw a frame" is an outage, not a pending state.** A camera that is
  already down when the worker starts must raise the same banner and record the
  same period as one that dies later; otherwise a power-cut camera contributes
  zero sacks with nothing to show for it, and FS-502 never promotes a Secondary.
* **"Quality not measured" is not "quality is fine".** ``on_frame(ts, None)``
  says nothing about the view, so it must leave the poor-view state exactly as
  it was. Treating it as good lets a single unmeasured frame close an open
  POOR_VIEW period and reset its onset clock — FR-1003 then never fires at all.
* **"Cannot compare to the reference" is not "unmoved", and it does not clear a
  fault either.** An unusable reference makes ``scene_change`` ``None`` (unknown),
  never ``0.0`` — a knocked camera that reads as unmoved invalidates every later
  count through the FS-306 interior zone. Crucially, a frame with an unknown signal
  also may not close an open POOR_VIEW period or reset its onset clock: a trailer
  filling the view makes the movement check unanswerable on most frames of a real
  load, and treating each one as clean kept the 15 s timer permanently at zero.
  :attr:`CameraHealth.movement_check_active` exists so no caller can read
  ``status == "OK"`` as "the camera has not moved" while the check is inert.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Literal, Protocol

import numpy as np

from app.vision.geometry import point_in_polygon

CameraStatus = Literal["OK", "OFFLINE", "POOR_VIEW", "UNREACHABLE"]

BANNER_OFFLINE = "Camera Offline — Sack Count May Be Incomplete"
BANNER_POOR_VIEW = "Poor Camera View — Counting Accuracy May Be Affected"
BANNER_BELOW_FLOOR = "Below recommended quality — accuracy not warranted"
#: SAC-48. Shown INSTEAD of BANNER_OFFLINE when the stream server answers but nothing is
#: publishing yet. The two are different facts and send somebody to different places:
#: "offline" starts a hunt for a network fault, and this one says press start on the phone.
#: Classified orange by `banner_color` because it is an advisory about a camera that is
#: about to work, not an outage.
BANNER_WAITING = "Waiting for the camera to start — no video yet"


def low_rate_banner(fps: float, floor: float, dwell_s: float) -> str:
    """SAC-45: the analysis rate, stated in the terms that make it matter.

    A rate is not self-explanatory to an operator — "2.1 fps" reads like a detail.
    What it means is how many times the system looked at a sack during the window it
    has to decide, so the banner says that instead. Below about five looks the tracker
    starts losing a dropping sack between frames and the count drifts down silently,
    which is the failure this exists to make visible.
    """
    looks = max(1, round(fps * dwell_s))
    return (
        f"Analysing at {fps:.1f} fps — only {looks} look"
        f"{'' if looks == 1 else 's'} per sack, counts may be low "
        f"(needs {floor:.0f} fps)"
    )


def host_capacity_banner(rates: list[float], cameras: int, floor: float) -> str | None:
    """SAC-87: the shared cause behind several slow cameras, said on every one of them.

    `low_rate_banner` is one camera's own measurement and says nothing about why. On a
    CPU-only host the why is usually the OTHER cameras: every camera worker runs the same
    detector on the same cores, so a second camera does not arrive with a second budget and
    every camera on the host drops below the floor together. Measured on 4 vCPU with no GPU
    (docs/release-notes.md): one camera analysed at 4.07-5.31 fps; three at 0.93 / 1.00 /
    0.93 fps — and three loads over about forty minutes counted 0 sacks each, with the
    per-camera banners up the whole time and nothing naming what they had in common.

    So this compares what the host manages IN TOTAL — the sum of the rates the workers have
    measured — against what `cameras` cameras need, which is the floor each. One sentence for
    the whole host, attached to every camera on it, because the remedy (fewer cameras here,
    or more cores or a GPU) is a remedy for the host and not for any one camera. It is built
    from the same measured rates and the same floor `low_rate_banner` uses: nothing here is a
    prediction read off a table.

    `None` — nothing to say — when the host has one camera (SAC-45 covers it, and there is
    nothing to share), when no worker has measured a rate yet (a fleet nobody has measured is
    not a fleet known to be slow), when the floor is turned off, or when the measured total
    covers what the fleet needs.

    At the moment a camera is ADDED its own rate is still unmeasured, so the sum is the other
    cameras' rates while `cameras` already counts the new one: a host measured at 4.7 fps with
    one camera says so on the response that confirms the second, before the second camera's
    rate has been measured. That is what SAC-87 asked for, on the surfaces that already
    exist. In the recorded measurements the total did not rise when a camera was added —
    `_session_options` in app/vision/detect.py: 6.82 fps with one camera, 6.70 with two after
    the thread split; docs/release-notes.md: ~4.7 with one and ~2.86 with three — so a total
    that is short before the new worker starts is not one the new worker will make good.
    """
    if floor <= 0 or cameras < 2 or not rates:
        return None
    total = sum(rates)
    needed = floor * cameras
    if total >= needed:
        return None
    return (
        f"{cameras} cameras share this host — together they are analysed at about "
        f"{total:.1f} fps, and {cameras} cameras need {needed:.0f} fps ({floor:.0f} each) "
        f"to count reliably. Run fewer cameras on this host, or give it more cores or a GPU"
    )


#: FS-104 defaults, mirrored by the ``health`` section of config.yaml (TDD §13).
#: These are fallbacks for tests; production values arrive via ``from_config``.
DEFAULT_BRIGHTNESS_MIN = 40.0  # mean luma
DEFAULT_BLUR_MIN = 100.0  # variance of Laplacian
DEFAULT_DARK_MAX = 0.60  # fraction of the frame that is near-black
#: Coarse grid the view is compared on. Fine texture and sensor noise average
#: out; framing changes do not.
DEFAULT_SCENE_GRID = (48, 27)
#: A cell counts as changed when its standardised intensity moves by more than
#: this many standard deviations.
DEFAULT_SCENE_CELL_TOLERANCE = 0.35
#: Fraction of static cells that must change before the view is "moved".
DEFAULT_SCENE_CHANGE_MAX = 0.15

# Numerical-validity guards, deliberately NOT config keys: they bound whether the
# measurement is *possible*, not where the FS-104 line sits. Retuning them cannot
# make a camera more or less "moved", only make an unanswerable comparison return
# a number — which is the failure they exist to prevent.
MIN_STATIC_CELLS = 16
#: Aspect ratios differing by more than this cannot be compared. Resizing across
#: a mismatch produced a stable false CAMERA_MOVED on a healthy camera, and a
#: stability gate cannot filter it: every systematic error is steadier than noise.
MAX_ASPECT_MISMATCH = 0.05

REASON_LOW_BRIGHTNESS = "low brightness"
REASON_BLURRED = "blurred image"
REASON_DARK_OR_BLOCKED = "lens blocked or scene dark"
REASON_CAMERA_MOVED = "camera moved"
REASON_SHIFT_UNKNOWN = "camera-movement check unavailable"


class _HealthCfgLike(Protocol):
    """The config fields this module reads — typed so a renamed key fails
    statically instead of at runtime."""

    offline_after_s: float
    poor_view_after_s: float
    brightness_min: float
    blur_min: float
    dark_max: float
    scene_change_max: float
    scene_grid_cols: int
    scene_grid_rows: int
    scene_cell_tolerance: float


@dataclass(frozen=True)
class QualityThresholds:
    """FS-104 limits. Every field is a config.yaml key (TDD §13)."""

    brightness_min: float = DEFAULT_BRIGHTNESS_MIN
    blur_min: float = DEFAULT_BLUR_MIN
    dark_max: float = DEFAULT_DARK_MAX
    scene_change_max: float = DEFAULT_SCENE_CHANGE_MAX
    grid: tuple[int, int] = DEFAULT_SCENE_GRID
    cell_tolerance: float = DEFAULT_SCENE_CELL_TOLERANCE

    @classmethod
    def from_config(cls, health: _HealthCfgLike) -> QualityThresholds:
        return cls(
            brightness_min=health.brightness_min,
            blur_min=health.blur_min,
            dark_max=health.dark_max,
            scene_change_max=health.scene_change_max,
            grid=(health.scene_grid_cols, health.scene_grid_rows),
            cell_tolerance=health.scene_cell_tolerance,
        )


@dataclass(frozen=True)
class HealthPeriod:
    """A closed or open degradation window, ready to persist (BR-17/BR-18).

    ``reason`` is the *diagnostic* ("low brightness, camera moved"); the
    operator-facing text is :attr:`banner`, derived from ``kind``. Persisting
    ``reason`` into an alert message would show FR-1003's mandated banner as a
    debug string.
    """

    kind: Literal["OFFLINE", "POOR_VIEW"]
    started_at: float
    ended_at: float | None = None
    reason: str = ""

    @property
    def open(self) -> bool:
        return self.ended_at is None

    @property
    def banner(self) -> str:
        return BANNER_OFFLINE if self.kind == "OFFLINE" else BANNER_POOR_VIEW


@dataclass(frozen=True)
class FrameQuality:
    """Measured per frame — the raw numbers behind a POOR_VIEW verdict.

    ``scene_change`` is the fraction of static grid cells that no longer match the
    calibration reference, or ``None`` when that comparison could not be made at
    all (no reference, an incompatible reference, or too little static area to
    measure). ``None`` is emphatically **not** a pass: see :attr:`unknown_signals`.
    """

    brightness: float
    blur: float
    dark_frac: float
    scene_change: float | None

    def failing_reasons(self, thresholds: QualityThresholds | None = None) -> list[str]:
        """Which FS-104 limits this frame breaks. Silent about what it could not see."""
        limits = thresholds or QualityThresholds()
        reasons: list[str] = []
        if self.brightness < limits.brightness_min:
            reasons.append(REASON_LOW_BRIGHTNESS)
        if self.blur < limits.blur_min:
            reasons.append(REASON_BLURRED)
        if self.dark_frac > limits.dark_max:
            reasons.append(REASON_DARK_OR_BLOCKED)
        if self.scene_change is not None and self.scene_change > limits.scene_change_max:
            reasons.append(REASON_CAMERA_MOVED)
        return reasons

    @property
    def unknown_signals(self) -> list[str]:
        """FS-104 signals this frame could not evaluate.

        Reported separately from :meth:`failing_reasons` so a caller can never
        confuse "measured and fine" with "not measurable" — the distinction that
        decides whether an open POOR_VIEW period may be closed.
        """
        return [] if self.scene_change is not None else [REASON_SHIFT_UNKNOWN]

    @property
    def fully_measured(self) -> bool:
        return not self.unknown_signals


def _cell_grid(gray: np.ndarray, grid: tuple[int, int]) -> np.ndarray:
    import cv2

    return cv2.resize(gray, grid, interpolation=cv2.INTER_AREA).astype(np.float32)


def static_cell_mask(
    grid: tuple[int, int], loading_zone: list[tuple[float, float]], size: tuple[int, int]
) -> np.ndarray:
    """Grid cells OUTSIDE the calibrated loading zone — the static background.

    Movement is measured here and nowhere else. Inside the loading zone a truck
    legitimately replaces most of the view, and no cheap comparison against a
    stored snapshot can tell "a trailer arrived" from "the camera was knocked":
    measured on a 1080p scene, a truck in the bay changed 94% of whole-frame cells
    while a real 20 px pan changed 29%. Restricting the comparison to the area the
    product itself says nothing should move in separates them completely — 0.00 for
    the truck against 0.21–0.66 for every pan, tilt, rotation and zoom tried.

    ``size`` is the frame's (width, height); ``loading_zone`` is in pixels.
    """
    cols, rows = grid
    mask = np.ones((rows, cols), dtype=bool)
    if not loading_zone:
        # An uncalibrated camera monitors the whole frame, so there is no static
        # background to measure and the check must report itself unavailable.
        return np.zeros((rows, cols), dtype=bool)
    width, height = size
    if width <= 0 or height <= 0:
        return np.zeros((rows, cols), dtype=bool)
    for row in range(rows):
        for col in range(cols):
            point = ((col + 0.5) * width / cols, (row + 0.5) * height / rows)
            if point_in_polygon(point, loading_zone):
                mask[row, col] = False
    return mask


def scene_change_fraction(
    gray: np.ndarray,
    reference: np.ndarray | None,
    *,
    grid: tuple[int, int] = DEFAULT_SCENE_GRID,
    cell_tolerance: float = DEFAULT_SCENE_CELL_TOLERANCE,
    static_mask: np.ndarray | None = None,
) -> float | None:
    """Fraction of static cells whose standardised intensity no longer matches.

    Sensitive to any change of framing — translation, rotation and zoom alike —
    because all three move content out of the cells it was in. That breadth is the
    point: the previous implementations were a global correlation score (which
    missed a 600 px pan on a striped wall and called a 1 px vibration a total
    change) and phase correlation (accurate for translation, but blind to rotation
    and zoom, and 235 ms per 1080p frame — 15x the entire TDD §15 inference
    budget). This costs ~1.8 ms and is throttled by the caller besides.

    Returns ``None`` — never a number — when the comparison cannot be made:
    no reference, an aspect ratio that does not match, too few static cells, or a
    featureless region. A caller must treat that as "unknown", not "unmoved".
    """
    if reference is None:
        return None
    import cv2

    ref_gray = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY) if reference.ndim == 3 else reference
    if ref_gray.size == 0 or gray.size == 0:
        return None
    frame_aspect = gray.shape[1] / gray.shape[0]
    ref_aspect = ref_gray.shape[1] / ref_gray.shape[0]
    if abs(frame_aspect - ref_aspect) / frame_aspect > MAX_ASPECT_MISMATCH:
        # Refused rather than resized: a cropped or letterboxed reference produced
        # a steady 13-22 px false "camera moved" on a camera that had not moved.
        return None
    current = _cell_grid(gray, grid)
    stored = _cell_grid(ref_gray, grid)
    selected = static_mask if static_mask is not None else np.ones(current.shape, dtype=bool)
    if selected.shape != current.shape or int(selected.sum()) < MIN_STATIC_CELLS:
        return None
    a, b = current[selected], stored[selected]
    if a.std() < 1e-6 or b.std() < 1e-6:
        return None
    # Standardised over the SELECTED cells only. Using whole-frame statistics let a
    # truck inside the loading zone shift the mean and so change every cell outside
    # it — the excluded region leaked back in and read 1.00 for a stationary camera.
    a_norm = (a - a.mean()) / a.std()
    b_norm = (b - b.mean()) / b.std()
    return float((np.abs(a_norm - b_norm) > cell_tolerance).mean())


def measure_quality(
    frame: np.ndarray,
    reference: np.ndarray | None = None,
    *,
    thresholds: QualityThresholds | None = None,
    static_mask: np.ndarray | None = None,
) -> FrameQuality:
    """Compute the FS-104 quality signals for one frame. Thresholds are not
    applied here — :meth:`FrameQuality.failing_reasons` owns those."""
    import cv2

    limits = thresholds or QualityThresholds()
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    brightness = float(gray.mean())
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    # Not an occlusion measure and no longer named like one: this is the fraction
    # of near-black pixels. A tarpaulin over the lens and a dark night both raise
    # it, so the reason string says "blocked or dark" rather than asserting an
    # obstruction the pixels cannot distinguish. FS-104's ">60% frame occlusion"
    # is approximated by it — recorded as a deviation in TDD §2.2.
    dark_frac = float((gray < 25).mean())
    return FrameQuality(
        brightness=brightness,
        blur=blur,
        dark_frac=dark_frac,
        scene_change=scene_change_fraction(
            gray,
            reference,
            grid=limits.grid,
            cell_tolerance=limits.cell_tolerance,
            static_mask=static_mask,
        ),
    )


class CameraHealth:
    """FS-104 state machine: OK ↔ OFFLINE ↔ POOR_VIEW with stored periods.

    OFFLINE outranks POOR_VIEW: a camera with no frames cannot be judged on
    image quality.

    ``started_at`` is when this worker began watching. It exists so a camera
    that never delivers a first frame still produces an outage period dated from
    the moment we started expecting frames — the alternative is an invisible
    dead camera (see the module docstring).
    """

    def __init__(
        self,
        *,
        offline_after_s: float = 10.0,
        poor_view_after_s: float = 15.0,
        below_floor: bool = False,
        thresholds: QualityThresholds | None = None,
        started_at: float | None = None,
        camera_name: str = "",
    ) -> None:
        self.offline_after_s = offline_after_s
        self.poor_view_after_s = poor_view_after_s
        self.below_floor = below_floor
        self.thresholds = thresholds or QualityThresholds()
        self.camera_name = camera_name
        self.status: CameraStatus = "UNREACHABLE"
        #: Set by whoever measures the analysis rate; empty when the rate is fine or
        #: has not been measured. Held rather than computed here because this class is
        #: a pure state machine over image quality and has no view of throughput.
        self.low_rate_message = ""
        self.periods: list[HealthPeriod] = []
        self.quality_measured_frames = 0
        self.frames_without_quality = 0
        #: Frames measured but with at least one FS-104 signal unavailable.
        self.unmeasured_signal_frames = 0
        #: False until the movement check has produced a real answer even once.
        self.movement_armed = False
        self._watch_started_at = started_at
        self._last_tick_ts: float | None = None
        self._last_frame_ts: float | None = None
        self._poor_since: float | None = None
        self._poor_reasons: list[str] = []
        # Index into ``periods`` so closing is O(1); list.index made every close
        # scan every period ever recorded.
        self._open: dict[str, int] = {}

    @classmethod
    def from_config(
        cls,
        health: _HealthCfgLike,
        *,
        below_floor: bool = False,
        started_at: float | None = None,
        camera_name: str = "",
    ) -> CameraHealth:
        return cls(
            offline_after_s=health.offline_after_s,
            poor_view_after_s=health.poor_view_after_s,
            below_floor=below_floor,
            thresholds=QualityThresholds.from_config(health),
            started_at=started_at,
            camera_name=camera_name,
        )

    @property
    def movement_check_active(self) -> bool:
        """Whether FS-104's camera-movement signal has ever been answerable.

        A caller must not read ``status == "OK"`` as "the camera has not moved"
        while this is False: with no stored reference frame, or a loading zone
        covering the whole view, the check is inert and reports nothing at all.
        """
        return self.movement_armed

    @property
    def poor_view_armed(self) -> bool:
        """False while nothing has ever been measured — FR-1003 is then inactive.

        Callers must not read a bare ``status == "OK"`` as "the view is good"
        without checking this: an unarmed detector reports OK forever.
        """
        return self.quality_measured_frames > 0

    # ── Frame events ───────────────────────────────────────────────────────

    def on_frame(self, ts: float, quality: FrameQuality | None = None) -> None:
        if self._last_frame_ts is not None and ts < self._last_frame_ts:
            # A reordered or clock-stepped frame must not rewrite history: dating
            # an outage from a backwards timestamp fabricates a minutes-long
            # interruption on a camera that is healthy right now (and can write
            # ended_at < started_at).
            return
        # A decodable frame arrived: the camera is reachable and any outage is
        # over — true regardless of the previous status, including UNREACHABLE
        # at startup and OFFLINE during recovery.
        self._last_frame_ts = ts
        self._close("OFFLINE", ts)

        if quality is None:
            # Reachability is all a frame proves when nothing was measured. The
            # poor-view state — onset clock, reasons, and any open period — is
            # left exactly as it was.
            self.frames_without_quality += 1
            self.status = "POOR_VIEW" if "POOR_VIEW" in self._open else "OK"
            return

        self.quality_measured_frames += 1
        if quality.fully_measured:
            self.movement_armed = True
        reasons = quality.failing_reasons(self.thresholds)
        if not reasons:
            if quality.fully_measured:
                self._clear_poor(ts)
                self.status = "OK"
                return
            # Some FS-104 signal could not be evaluated, so "no reasons" does not
            # mean "the view is good". Clearing here closed an open POOR_VIEW period
            # and wiped its onset clock, which is how a knocked camera stayed OK for
            # a whole session: a trailer filling the view makes the movement check
            # unavailable on most frames, and each one reset the 15 s timer.
            self.unmeasured_signal_frames += 1
            if "POOR_VIEW" in self._open:
                self.status = "POOR_VIEW"
            else:
                # Reachability is the one thing this frame did prove.
                self.status = "OK"
            return

        if self._poor_since is None:
            self._poor_since = ts
        # Reasons are refreshed every degraded frame, not frozen at onset: a
        # brightness dip that starts the clock must not mask the CAMERA_MOVED
        # that follows it, or the operator is never told to recalibrate while
        # every count is computed against a stale bed band.
        self._poor_reasons = reasons
        if (ts - self._poor_since) > self.poor_view_after_s:
            # Sustained (FS-104 says "> 15 s"): only now is it a period.
            self._open_or_update_period(
                "POOR_VIEW", self._poor_since, ", ".join(self._poor_reasons)
            )
            self.status = "POOR_VIEW"
        else:
            # Degraded but not yet sustained — online, and not yet a period.
            self.status = "OK"

    def on_tick(self, ts: float) -> None:
        """Called when no frame arrived; opens OFFLINE once the gap is real."""
        # A camera that has never delivered a frame is dated from the moment we
        # started watching it, so a dead-at-startup camera raises the banner and
        # records the period exactly like one that dies mid-session.
        if self._last_tick_ts is not None and ts < self._last_tick_ts:
            # Same guard as on_frame: a supervisor timer or a historical
            # UPLOAD/CATCHUP clock must not be able to date an outage in the past
            # on a camera that is delivering frames now.
            return
        self._last_tick_ts = ts
        reference = (
            self._last_frame_ts if self._last_frame_ts is not None else self._watch_started_at
        )
        if reference is None:
            self._watch_started_at = ts
            return
        if (ts - reference) > self.offline_after_s and "OFFLINE" not in self._open:
            self._open_or_update_period("OFFLINE", reference, BANNER_OFFLINE)
            self.status = "OFFLINE"
            # Closed at the last moment there was evidence, not at tick time:
            # asserting "poor view" across a window in which no frame arrived
            # puts an unevidenced period in front of an operator auditing a
            # disputed session (FS-705).
            self._clear_poor(self._last_frame_ts if self._last_frame_ts is not None else reference)

    # ── Presentation ───────────────────────────────────────────────────────

    def banners(self) -> list[str]:
        out: list[str] = []
        if self.status in ("OFFLINE", "UNREACHABLE"):
            # UNREACHABLE is an outage the operator must see. Before the first
            # tick it is indistinguishable from "starting up", which is why
            # on_tick opens the period rather than banners() inventing one.
            out.append(BANNER_OFFLINE)
        elif self.status == "POOR_VIEW":
            out.append(BANNER_POOR_VIEW)
        if self.below_floor:
            out.append(BANNER_BELOW_FLOOR)
        # SAC-45. Burned into the video as well as shown on the camera card, because
        # the video is what an operator watches while a truck is loading and a warning
        # on another screen is a warning nobody sees. A camera can be OK, sharp and
        # above the quality floor while being analysed too slowly to follow a sack.
        if self.low_rate_message:
            out.append(self.low_rate_message)
        return out

    def open_periods(self) -> list[HealthPeriod]:
        return [self.periods[index] for index in sorted(self._open.values())]

    def drain_periods(self) -> list[HealthPeriod]:
        """Hand over every CLOSED period and forget it.

        Without this the list grows for the process's lifetime: a camera
        flapping just past the threshold produced thousands of periods per day
        in review, in a worker designed to run unattended for months. Open
        periods are retained — they are still the current truth.
        """
        closed = [p for p in self.periods if not p.open]
        if not closed:
            return []
        remaining = [p for p in self.periods if p.open]
        self.periods = remaining
        self._open = {p.kind: index for index, p in enumerate(remaining)}
        return closed

    # ── Internals ──────────────────────────────────────────────────────────

    def _open_or_update_period(self, kind: str, started_at: float, reason: str) -> None:
        index = self._open.get(kind)
        if index is not None:
            existing = self.periods[index]
            if existing.reason != reason:
                self.periods[index] = replace(existing, reason=reason)
            return
        period = HealthPeriod(kind=kind, started_at=started_at, reason=reason)  # type: ignore[arg-type]
        self.periods.append(period)
        self._open[kind] = len(self.periods) - 1

    def _close(self, kind: str, ts: float) -> None:
        index = self._open.pop(kind, None)
        if index is None:
            return
        period = self.periods[index]
        if ts < period.started_at:
            # The outage was dated from the watch start and the first ever frame is
            # older than that. Clamping to started_at recorded a 0.0 s period for a
            # real 20 s outage; the honest end is the moment evidence resumed, so
            # the window is widened backwards instead of collapsed.
            self.periods[index] = replace(period, started_at=ts, ended_at=ts)
            return
        self.periods[index] = replace(period, ended_at=ts)

    def _clear_poor(self, ts: float) -> None:
        self._poor_since = None
        self._poor_reasons = []
        self._close("POOR_VIEW", ts)


class SkewMonitor:
    """FS-504: stream-embedded time must not drift from the system clock.

    Camera timestamps are recorded but NEVER used for ordering; this monitor
    exists so a drifting camera is visible instead of quietly corrupting
    cross-camera de-duplication and catch-up windows.

    The alert re-arms only well below the threshold. A bare "one good sample
    clears it" rule turned a stream hovering at the limit into one alert every
    other sample — 500 per 1000 in review — and FS-604 never auto-expires them,
    so the real signal is buried under the noise.
    """

    #: Re-arm only once the skew falls to this fraction of the alert threshold.
    RECOVER_FRACTION = 0.75

    def __init__(self, *, skew_alert_s: float = 2.0, camera_name: str = "") -> None:
        self.skew_alert_s = skew_alert_s
        self.camera_name = camera_name
        self.alerting = False
        self.last_skew_s = 0.0

    @property
    def recover_below_s(self) -> float:
        return self.skew_alert_s * self.RECOVER_FRACTION

    def observe(self, system_ts: float, stream_ts: float) -> str | None:
        """Returns an alert message when the skew first exceeds the threshold."""
        self.last_skew_s = abs(system_ts - stream_ts)
        if self.last_skew_s > self.skew_alert_s:
            if not self.alerting:
                self.alerting = True
                subject = f"Camera {self.camera_name}" if self.camera_name else "Camera"
                return (
                    f"{subject}: clock skew {self.last_skew_s:.1f} s exceeds "
                    f"{self.skew_alert_s:.1f} s — camera time ignored for ordering"
                )
            return None
        if self.alerting and self.last_skew_s <= self.recover_below_s:
            self.alerting = False
        return None


def below_quality_floor(
    width: int, height: int, fps: float, *, min_width: int, min_height: int, min_fps: int
) -> bool:
    """FS-102: the feed is accepted but flagged; accuracy is not warranted."""
    if not math.isfinite(fps):
        # An undeterminable frame rate cannot be warranted for accuracy. NaN
        # fails every `<` comparison, so without this a feed whose fps could not
        # be probed would pass the floor silently.
        return True
    return width < min_width or height < min_height or fps < min_fps
