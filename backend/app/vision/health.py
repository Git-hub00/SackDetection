"""Camera health — FS-104 (OFFLINE / POOR_VIEW) and FS-504 (clock skew).

The rule these detectors serve is the BRD's central honesty requirement: when
conditions defeat reliable vision the system SAYS SO (FR-1002/FR-1003,
NFR-701) instead of quietly producing a number. Every condition therefore
carries its start and end timestamps so the affected period is auditable
against a session (BR-17/BR-18).

All detectors are pure state machines over injected timestamps — no clocks
inside, so periods are testable exactly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

CameraStatus = Literal["OK", "OFFLINE", "POOR_VIEW", "UNREACHABLE"]

BANNER_OFFLINE = "Camera Offline — Sack Count May Be Incomplete"
BANNER_POOR_VIEW = "Poor Camera View — Counting Accuracy May Be Affected"
BANNER_BELOW_FLOOR = "Below recommended quality — accuracy not warranted"

# FS-104 defaults; every value is a config.yaml key (TDD §13).
DEFAULT_BRIGHTNESS_MIN = 40.0  # mean luma
DEFAULT_BLUR_MIN = 100.0  # variance of Laplacian
DEFAULT_OCCLUSION_MAX = 0.60  # fraction of frame covered
DEFAULT_SCENE_SHIFT_MAX = 0.45  # 1 − normalized correlation vs reference


@dataclass(frozen=True)
class HealthPeriod:
    """A closed or open degradation window, ready to persist (BR-17/BR-18)."""

    kind: Literal["OFFLINE", "POOR_VIEW"]
    started_at: float
    ended_at: float | None = None
    reason: str = ""

    @property
    def open(self) -> bool:
        return self.ended_at is None


@dataclass
class FrameQuality:
    """Measured per frame — the raw numbers behind a POOR_VIEW verdict."""

    brightness: float
    blur: float
    occlusion_frac: float
    scene_shift: float

    def failing_reasons(
        self,
        *,
        brightness_min: float = DEFAULT_BRIGHTNESS_MIN,
        blur_min: float = DEFAULT_BLUR_MIN,
        occlusion_max: float = DEFAULT_OCCLUSION_MAX,
        scene_shift_max: float = DEFAULT_SCENE_SHIFT_MAX,
    ) -> list[str]:
        reasons: list[str] = []
        if self.brightness < brightness_min:
            reasons.append("low brightness")
        if self.blur < blur_min:
            reasons.append("blurred image")
        if self.occlusion_frac > occlusion_max:
            reasons.append("view obstructed")
        if self.scene_shift > scene_shift_max:
            reasons.append("camera moved")
        return reasons


def measure_quality(frame: np.ndarray, reference: np.ndarray | None = None) -> FrameQuality:
    """Compute the four FS-104 quality signals for one frame."""
    import cv2

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    brightness = float(gray.mean())
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    # "Occlusion" proxy: the fraction of the frame that is near-uniform dark —
    # a body or tarpaulin filling the lens reads as a large flat region.
    occlusion_frac = float((gray < 25).mean())
    scene_shift = 0.0
    if reference is not None:
        ref_gray = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY) if reference.ndim == 3 else reference
        if ref_gray.shape == gray.shape:
            scene_shift = _scene_shift(gray, ref_gray)
    return FrameQuality(
        brightness=brightness, blur=blur, occlusion_frac=occlusion_frac, scene_shift=scene_shift
    )


def _scene_shift(gray: np.ndarray, reference: np.ndarray) -> float:
    a = gray.astype(np.float64).ravel()
    b = reference.astype(np.float64).ravel()
    a_dev, b_dev = a - a.mean(), b - b.mean()
    denominator = float(np.sqrt((a_dev**2).sum() * (b_dev**2).sum()))
    if denominator == 0.0:
        # Two featureless frames: identical means no shift, differing means total.
        return 0.0 if abs(a.mean() - b.mean()) < 1e-9 else 1.0
    correlation = float((a_dev * b_dev).sum() / denominator)
    return max(0.0, min(1.0, 1.0 - correlation))


class CameraHealth:
    """FS-104 state machine: OK ↔ OFFLINE ↔ POOR_VIEW with stored periods.

    OFFLINE outranks POOR_VIEW: a camera with no frames cannot be judged on
    image quality.
    """

    def __init__(
        self,
        *,
        offline_after_s: float = 10.0,
        poor_view_after_s: float = 15.0,
        below_floor: bool = False,
    ) -> None:
        self.offline_after_s = offline_after_s
        self.poor_view_after_s = poor_view_after_s
        self.below_floor = below_floor
        self.status: CameraStatus = "UNREACHABLE"
        self.periods: list[HealthPeriod] = []
        self._last_frame_ts: float | None = None
        self._poor_since: float | None = None
        self._poor_reasons: list[str] = []
        self._open: dict[str, HealthPeriod] = {}

    # ── Frame events ───────────────────────────────────────────────────────

    def on_frame(self, ts: float, quality: FrameQuality | None = None) -> None:
        # A decodable frame arrived: the camera is reachable and any outage is
        # over — that is true regardless of the previous status, including
        # UNREACHABLE at startup and OFFLINE during recovery.
        self._last_frame_ts = ts
        self._close("OFFLINE", ts)
        if quality is None:
            self._clear_poor(ts)
            self.status = "OK"
            return

        reasons = quality.failing_reasons()
        if not reasons:
            self._clear_poor(ts)
            self.status = "OK"
            return

        if self._poor_since is None:
            self._poor_since = ts
            self._poor_reasons = reasons
        if (ts - self._poor_since) >= self.poor_view_after_s:
            # Sustained (FS-104): only now is it a POOR_VIEW period.
            self._open_period("POOR_VIEW", self._poor_since, ", ".join(self._poor_reasons))
            self.status = "POOR_VIEW"
        else:
            # Degraded but not yet sustained — online, and not yet a period.
            self.status = "OK"

    def on_tick(self, ts: float) -> None:
        """Called when no frame arrived; opens OFFLINE once the gap is real."""
        reference = self._last_frame_ts
        if reference is None:
            return  # never had a frame: stays UNREACHABLE until one arrives
        if (ts - reference) >= self.offline_after_s and "OFFLINE" not in self._open:
            self._open_period("OFFLINE", reference, BANNER_OFFLINE)
            self.status = "OFFLINE"
            self._clear_poor(ts)

    # ── Presentation ───────────────────────────────────────────────────────

    def banners(self) -> list[str]:
        out: list[str] = []
        if self.status == "OFFLINE":
            out.append(BANNER_OFFLINE)
        elif self.status == "POOR_VIEW":
            out.append(BANNER_POOR_VIEW)
        if self.below_floor:
            out.append(BANNER_BELOW_FLOOR)
        return out

    def open_periods(self) -> list[HealthPeriod]:
        return [p for p in self.periods if p.open]

    # ── Internals ──────────────────────────────────────────────────────────

    def _open_period(self, kind: str, started_at: float, reason: str) -> None:
        if kind in self._open:
            return
        period = HealthPeriod(kind=kind, started_at=started_at, reason=reason)  # type: ignore[arg-type]
        self._open[kind] = period
        self.periods.append(period)

    def _close(self, kind: str, ts: float) -> None:
        period = self._open.pop(kind, None)
        if period is None:
            return
        index = self.periods.index(period)
        self.periods[index] = HealthPeriod(
            kind=period.kind, started_at=period.started_at, ended_at=ts, reason=period.reason
        )

    def _clear_poor(self, ts: float) -> None:
        self._poor_since = None
        self._poor_reasons = []
        self._close("POOR_VIEW", ts)


class SkewMonitor:
    """FS-504: stream-embedded time must not drift from the system clock.

    Camera timestamps are recorded but NEVER used for ordering; this monitor
    exists so a drifting camera is visible instead of quietly corrupting
    cross-camera de-duplication and catch-up windows.
    """

    def __init__(self, *, skew_alert_s: float = 2.0) -> None:
        self.skew_alert_s = skew_alert_s
        self.alerting = False
        self.last_skew_s = 0.0

    def observe(self, system_ts: float, stream_ts: float) -> str | None:
        """Returns an alert message when the skew first exceeds the threshold."""
        self.last_skew_s = abs(system_ts - stream_ts)
        if self.last_skew_s > self.skew_alert_s:
            if not self.alerting:
                self.alerting = True
                return (
                    f"Clock skew {self.last_skew_s:.1f} s exceeds "
                    f"{self.skew_alert_s:.0f} s — camera time ignored for ordering"
                )
            return None
        self.alerting = False
        return None


def below_quality_floor(
    width: int, height: int, fps: float, *, min_width: int, min_height: int, min_fps: int
) -> bool:
    """FS-102: the feed is accepted but flagged; accuracy is not warranted."""
    return width < min_width or height < min_height or fps < min_fps
