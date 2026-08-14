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
* **"Cannot compare to the reference" is not "unmoved".** An unusable reference
  makes ``scene_shift_px`` ``None`` (unknown), never ``0.0``, because a knocked
  camera that reads as unmoved invalidates every subsequent count via the
  FS-306 interior zone.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Literal, Protocol

import numpy as np

CameraStatus = Literal["OK", "OFFLINE", "POOR_VIEW", "UNREACHABLE"]

BANNER_OFFLINE = "Camera Offline — Sack Count May Be Incomplete"
BANNER_POOR_VIEW = "Poor Camera View — Counting Accuracy May Be Affected"
BANNER_BELOW_FLOOR = "Below recommended quality — accuracy not warranted"

#: FS-104 defaults, mirrored by the ``health`` section of config.yaml (TDD §13).
#: These are fallbacks for tests; production values arrive via ``from_config``.
DEFAULT_BRIGHTNESS_MIN = 40.0  # mean luma
DEFAULT_BLUR_MIN = 100.0  # variance of Laplacian
DEFAULT_DARK_MAX = 0.60  # fraction of the frame that is near-black
DEFAULT_SCENE_SHIFT_MAX_PX = 12.0  # camera displacement vs the reference frame
#: Below this phase-correlation response the displacement estimate is noise, so
#: the answer is "unknown" rather than a number nobody should act on.
MIN_PHASE_RESPONSE = 0.05
#: Two consecutive displacement estimates must agree within this fraction of the
#: threshold before movement is credited. A camera that was knocked reads the
#: same offset frame after frame; the one way phase correlation lies — aliasing
#: on a periodic scene such as a corrugated wall — produces an offset that jumps
#: between stripe multiples. Requiring agreement keeps real detections and drops
#: that false positive, which would otherwise hold a POOR_VIEW banner up for the
#: whole session it was counting.
SCENE_SHIFT_AGREE_FRACTION = 0.25
SCENE_SHIFT_AGREE_MIN_PX = 3.0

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
    scene_shift_max_px: float


@dataclass(frozen=True)
class QualityThresholds:
    """FS-104 limits. Every field is a config.yaml key (TDD §13)."""

    brightness_min: float = DEFAULT_BRIGHTNESS_MIN
    blur_min: float = DEFAULT_BLUR_MIN
    dark_max: float = DEFAULT_DARK_MAX
    scene_shift_max_px: float = DEFAULT_SCENE_SHIFT_MAX_PX

    @classmethod
    def from_config(cls, health: _HealthCfgLike) -> QualityThresholds:
        return cls(
            brightness_min=health.brightness_min,
            blur_min=health.blur_min,
            dark_max=health.dark_max,
            scene_shift_max_px=health.scene_shift_max_px,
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


@dataclass
class FrameQuality:
    """Measured per frame — the raw numbers behind a POOR_VIEW verdict.

    ``scene_shift_px`` is ``None`` when displacement could not be estimated (no
    reference, or a correlation too weak to trust). ``None`` is not a pass.
    """

    brightness: float
    blur: float
    dark_frac: float
    scene_shift_px: float | None

    def failing_reasons(
        self,
        thresholds: QualityThresholds | None = None,
        *,
        movement_confirmed: bool = True,
    ) -> list[str]:
        """Which FS-104 limits this frame breaks.

        ``movement_confirmed=False`` suppresses the camera-movement reason when
        the caller knows the displacement estimate has not stabilised yet; see
        :data:`SCENE_SHIFT_AGREE_FRACTION`.
        """
        limits = thresholds or QualityThresholds()
        reasons: list[str] = []
        if self.brightness < limits.brightness_min:
            reasons.append(REASON_LOW_BRIGHTNESS)
        if self.blur < limits.blur_min:
            reasons.append(REASON_BLURRED)
        if self.dark_frac > limits.dark_max:
            reasons.append(REASON_DARK_OR_BLOCKED)
        if (
            movement_confirmed
            and self.scene_shift_px is not None
            and self.scene_shift_px > limits.scene_shift_max_px
        ):
            reasons.append(REASON_CAMERA_MOVED)
        return reasons

    @property
    def scene_shift_known(self) -> bool:
        return self.scene_shift_px is not None


def measure_quality(frame: np.ndarray, reference: np.ndarray | None = None) -> FrameQuality:
    """Compute the FS-104 quality signals for one frame. Thresholds are not
    applied here — :meth:`FrameQuality.failing_reasons` owns those."""
    import cv2

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    brightness = float(gray.mean())
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    # Not an occlusion measure and no longer named like one: this is the fraction
    # of near-black pixels. A tarpaulin over the lens and a dark night both raise
    # it, so the reason string says "blocked or dark" rather than asserting an
    # obstruction the pixels cannot distinguish.
    dark_frac = float((gray < 25).mean())
    return FrameQuality(
        brightness=brightness,
        blur=blur,
        dark_frac=dark_frac,
        scene_shift_px=scene_displacement_px(gray, reference),
    )


def scene_displacement_px(gray: np.ndarray, reference: np.ndarray | None) -> float | None:
    """How far the view has moved, in pixels, or ``None`` if unknowable.

    Phase correlation measures actual displacement. The previous
    global-correlation score did not: its sensitivity depended entirely on the
    scene's spatial autocorrelation, so it read a 600 px pan across a striped
    wall as unmoved (0.02) while calling a 1 px vibration on fine texture a
    total shift (1.00) — wrong in both directions, and the missed-pan direction
    silently invalidates the FS-306 interior zone.
    """
    if reference is None:
        return None
    import cv2

    ref_gray = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY) if reference.ndim == 3 else reference
    if ref_gray.shape != gray.shape:
        # A substream at another resolution, or a downscaled stored reference.
        # Resize rather than silently skipping the check — but scale the answer
        # back to the live frame's pixels so the threshold keeps its meaning.
        if ref_gray.size == 0 or gray.size == 0:
            return None
        ref_gray = cv2.resize(ref_gray, (gray.shape[1], gray.shape[0]))
    if gray.shape[0] < 8 or gray.shape[1] < 8:
        return None
    current = gray.astype(np.float64)
    previous = ref_gray.astype(np.float64)
    if current.std() == 0.0 or previous.std() == 0.0:
        # A featureless frame carries no displacement information at all.
        return None
    window = cv2.createHanningWindow((gray.shape[1], gray.shape[0]), cv2.CV_64F)
    (shift_x, shift_y), response = cv2.phaseCorrelate(previous, current, window)
    if not math.isfinite(response) or response < MIN_PHASE_RESPONSE:
        return None
    distance = math.hypot(float(shift_x), float(shift_y))
    return distance if math.isfinite(distance) else None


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
        self.periods: list[HealthPeriod] = []
        self.quality_measured_frames = 0
        self.frames_without_quality = 0
        self._watch_started_at = started_at
        self._last_frame_ts: float | None = None
        self._poor_since: float | None = None
        self._poor_reasons: list[str] = []
        self._last_known_shift_px: float | None = None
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
        if self._watch_started_at is None:
            self._watch_started_at = ts
        self._close("OFFLINE", ts)

        if quality is None:
            # Reachability is all a frame proves when nothing was measured. The
            # poor-view state — onset clock, reasons, and any open period — is
            # left exactly as it was.
            self.frames_without_quality += 1
            if self.status in ("OFFLINE", "UNREACHABLE"):
                self.status = "POOR_VIEW" if "POOR_VIEW" in self._open else "OK"
            return

        self.quality_measured_frames += 1
        reasons = quality.failing_reasons(
            self.thresholds, movement_confirmed=self._movement_confirmed(quality.scene_shift_px)
        )
        if not reasons:
            self._clear_poor(ts)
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
            self._open_or_update_period("POOR_VIEW", self._poor_since, ", ".join(reasons))
            self.status = "POOR_VIEW"
        else:
            # Degraded but not yet sustained — online, and not yet a period.
            self.status = "OK"

    def on_tick(self, ts: float) -> None:
        """Called when no frame arrived; opens OFFLINE once the gap is real."""
        # A camera that has never delivered a frame is dated from the moment we
        # started watching it, so a dead-at-startup camera raises the banner and
        # records the period exactly like one that dies mid-session.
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
        # Never let a period end before it began, whatever the caller's clock did.
        self.periods[index] = replace(period, ended_at=max(ts, period.started_at))

    def _clear_poor(self, ts: float) -> None:
        self._poor_since = None
        self._poor_reasons = []
        self._close("POOR_VIEW", ts)

    def _movement_confirmed(self, displacement: float | None) -> bool:
        """True once two successive known estimates agree on the same offset."""
        previous = self._last_known_shift_px
        if displacement is not None:
            self._last_known_shift_px = displacement
        if displacement is None or previous is None:
            return False
        tolerance = max(
            SCENE_SHIFT_AGREE_MIN_PX,
            self.thresholds.scene_shift_max_px * SCENE_SHIFT_AGREE_FRACTION,
        )
        return abs(displacement - previous) <= tolerance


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
