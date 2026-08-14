"""Camera health — FS-104 periods, FS-102 floor, FS-504 skew (SAC-11 AC3–AC5).

Written to fail if the *meaning* changes, not merely if the code changes. The
banner strings are compared against literals rather than the constants that
produce them (FR-1002/FR-1003 mandate exact text, so an assertion that imports
the constant proves only that the constant equals itself); every threshold is
exercised at its boundary and at a non-default value; and the negative cases —
dead-at-startup, unmeasured quality, non-monotonic timestamps, a foreground
truck, an unusable reference — get as much room as the happy path, because those
are the paths where a degraded camera turns into a silently trusted one.
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from app.vision.health import (
    BANNER_BELOW_FLOOR,
    BANNER_OFFLINE,
    BANNER_POOR_VIEW,
    REASON_BLURRED,
    REASON_CAMERA_MOVED,
    REASON_DARK_OR_BLOCKED,
    REASON_LOW_BRIGHTNESS,
    CameraHealth,
    FrameQuality,
    HealthPeriod,
    QualityThresholds,
    SkewMonitor,
    below_quality_floor,
    measure_quality,
    scene_change_fraction,
    static_cell_mask,
)

# The exact operator-facing text FR-1002/FR-1003/FS-601 require.
OFFLINE_TEXT = "Camera Offline — Sack Count May Be Incomplete"
POOR_VIEW_TEXT = "Poor Camera View — Counting Accuracy May Be Affected"
FLOOR_TEXT = "Below recommended quality — accuracy not warranted"

LIMITS = QualityThresholds()


def quality(
    *,
    brightness: float = 120.0,
    blur: float = 500.0,
    dark: float = 0.05,
    change: float | None = 0.0,
) -> FrameQuality:
    return FrameQuality(brightness=brightness, blur=blur, dark_frac=dark, scene_change=change)


GOOD = quality()
DARK = quality(brightness=10.0)
BLURRY = quality(blur=20.0)
BLOCKED = quality(dark=0.85)
MOVED = quality(change=0.55)
UNKNOWN_SHIFT = quality(change=None)


class TestMandatedText:
    """TG-3 — the banners are contractual strings, not internal constants."""

    def test_banner_constants_are_the_specified_text(self) -> None:
        assert BANNER_OFFLINE == OFFLINE_TEXT
        assert BANNER_POOR_VIEW == POOR_VIEW_TEXT
        assert BANNER_BELOW_FLOOR == FLOOR_TEXT

    def test_offline_banner_is_rendered_verbatim(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(11.0)
        assert health.banners() == [OFFLINE_TEXT]

    def test_poor_view_banner_is_rendered_verbatim(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(16.0, DARK)
        assert health.banners() == [POOR_VIEW_TEXT]

    def test_period_exposes_the_banner_separately_from_the_diagnosis(self) -> None:
        """MINOR-11 — persisting `reason` as an alert message must not be possible."""
        health = CameraHealth(poor_view_after_s=1.0)
        health.on_frame(0.0, DARK)
        health.on_frame(2.0, DARK)
        period = health.open_periods()[0]
        assert period.reason == REASON_LOW_BRIGHTNESS
        assert period.banner == POOR_VIEW_TEXT
        assert HealthPeriod(kind="OFFLINE", started_at=0.0).banner == OFFLINE_TEXT


class TestFailingReasons:
    def test_good_frame_has_no_reasons(self) -> None:
        assert GOOD.failing_reasons() == []

    def test_each_condition_is_named(self) -> None:
        assert DARK.failing_reasons() == [REASON_LOW_BRIGHTNESS]
        assert BLURRY.failing_reasons() == [REASON_BLURRED]
        assert BLOCKED.failing_reasons() == [REASON_DARK_OR_BLOCKED]
        assert MOVED.failing_reasons() == [REASON_CAMERA_MOVED]

    def test_reason_wording_does_not_claim_an_obstruction_it_cannot_see(self) -> None:
        """MINOR-4 — a dark-pixel fraction cannot distinguish night from a tarpaulin."""
        assert REASON_DARK_OR_BLOCKED == "lens blocked or scene dark"

    def test_multiple_conditions_all_reported_in_order(self) -> None:
        both = quality(brightness=5.0, blur=1.0, dark=0.9, change=0.9)
        assert both.failing_reasons() == [
            REASON_LOW_BRIGHTNESS,
            REASON_BLURRED,
            REASON_DARK_OR_BLOCKED,
            REASON_CAMERA_MOVED,
        ]

    def test_thresholds_come_from_the_passed_object(self) -> None:
        lenient = QualityThresholds(brightness_min=5.0)
        assert DARK.failing_reasons(lenient) == []
        strict = QualityThresholds(brightness_min=200.0)
        assert GOOD.failing_reasons(strict) == [REASON_LOW_BRIGHTNESS]

    def test_an_unknown_signal_makes_no_claim_in_either_direction(self) -> None:
        assert UNKNOWN_SHIFT.failing_reasons() == []
        assert UNKNOWN_SHIFT.fully_measured is False
        assert UNKNOWN_SHIFT.unknown_signals == ["camera-movement check unavailable"]
        assert MOVED.fully_measured is True
        assert MOVED.unknown_signals == []

    def test_thresholds_from_config(self) -> None:
        class Cfg:
            offline_after_s = 10.0
            poor_view_after_s = 15.0
            brightness_min = 55.0
            blur_min = 90.0
            dark_max = 0.4
            scene_change_max = 0.22
            scene_grid_cols = 32
            scene_grid_rows = 18
            scene_cell_tolerance = 0.4

        built = QualityThresholds.from_config(Cfg())
        assert built.brightness_min == 55.0
        assert built.blur_min == 90.0
        assert built.dark_max == 0.4
        assert built.scene_change_max == 0.22
        assert built.grid == (32, 18)
        assert built.cell_tolerance == 0.4
        health = CameraHealth.from_config(Cfg(), camera_name="bay-1")
        assert health.thresholds == built
        assert health.offline_after_s == 10.0
        assert health.poor_view_after_s == 15.0

    def test_real_config_file_supplies_every_threshold(self) -> None:
        from pathlib import Path

        import yaml

        from app.core.settings import FileConfig

        root = Path(__file__).resolve().parents[2]
        cfg = FileConfig.model_validate(
            yaml.safe_load((root / "config" / "config.yaml").read_text(encoding="utf-8"))
        )
        built = QualityThresholds.from_config(cfg.health)
        assert built.brightness_min == 40.0
        assert built.blur_min == 100.0
        assert built.dark_max == 0.60
        assert built.scene_change_max == 0.15
        assert built.grid == (48, 27)
        assert built.cell_tolerance == 0.35


class TestBoundaries:
    """TG-7 — every threshold at exactly its limit."""

    def test_brightness_boundary(self) -> None:
        assert quality(brightness=LIMITS.brightness_min).failing_reasons() == []
        assert quality(brightness=LIMITS.brightness_min - 0.001).failing_reasons() == [
            REASON_LOW_BRIGHTNESS
        ]

    def test_blur_boundary(self) -> None:
        assert quality(blur=LIMITS.blur_min).failing_reasons() == []
        assert quality(blur=LIMITS.blur_min - 0.001).failing_reasons() == [REASON_BLURRED]

    def test_dark_fraction_boundary(self) -> None:
        assert quality(dark=LIMITS.dark_max).failing_reasons() == []
        assert quality(dark=LIMITS.dark_max + 0.001).failing_reasons() == [REASON_DARK_OR_BLOCKED]

    def test_scene_change_boundary(self) -> None:
        assert quality(change=LIMITS.scene_change_max).failing_reasons() == []
        assert quality(change=LIMITS.scene_change_max + 0.001).failing_reasons() == [
            REASON_CAMERA_MOVED
        ]

    def test_offline_threshold_is_strictly_greater(self) -> None:
        """FS-104 says "no decodable frame for > 10 s"."""
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(10.0)
        assert health.status == "OK"
        health.on_tick(10.001)
        assert health.status == "OFFLINE"

    def test_poor_view_threshold_is_strictly_greater(self) -> None:
        """FS-104 says "sustained (> 15 s)"."""
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(15.0, DARK)
        assert health.status == "OK"
        health.on_frame(15.001, DARK)
        assert health.status == "POOR_VIEW"


class TestNonDefaultThresholds:
    """TG-6 — the configured value must be the one that is used."""

    def test_poor_view_after_s_is_honoured(self) -> None:
        health = CameraHealth(poor_view_after_s=30.0)
        health.on_frame(0.0, DARK)
        health.on_frame(20.0, DARK)
        assert health.status == "OK", "the default 15 s must not be hard-coded"
        health.on_frame(31.0, DARK)
        assert health.status == "POOR_VIEW"

    def test_offline_after_s_is_honoured(self) -> None:
        health = CameraHealth(offline_after_s=45.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(30.0)
        assert health.status == "OK"
        health.on_tick(46.0)
        assert health.status == "OFFLINE"


class TestDeadAtStartup:
    """B1 — a camera already down when the worker starts is an outage."""

    def test_camera_that_never_delivers_a_frame_goes_offline(self) -> None:
        health = CameraHealth(offline_after_s=10.0, started_at=100.0)
        health.on_tick(105.0)
        assert health.status == "UNREACHABLE"
        assert health.periods == []
        health.on_tick(111.0)
        assert health.status == "OFFLINE"
        period = health.open_periods()[0]
        assert period.started_at == 100.0, "dated from when we began expecting frames"
        assert health.banners() == [OFFLINE_TEXT]

    def test_unreachable_camera_shows_the_offline_banner(self) -> None:
        health = CameraHealth()
        assert health.status == "UNREACHABLE"
        assert health.banners() == [OFFLINE_TEXT]

    def test_watch_start_defaults_to_the_first_tick(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_tick(50.0)  # no started_at given: anchor here
        assert health.periods == []
        health.on_tick(61.0)
        assert health.status == "OFFLINE"
        assert health.open_periods()[0].started_at == 50.0

    def test_a_late_first_frame_closes_the_startup_outage(self) -> None:
        health = CameraHealth(offline_after_s=10.0, started_at=0.0)
        health.on_tick(20.0)
        assert health.status == "OFFLINE"
        health.on_frame(25.0, GOOD)
        assert health.status == "OK" and health.banners() == []
        assert health.periods[0].ended_at == 25.0


class TestOfflinePeriods:
    def test_offline_after_threshold_with_outage_start_stored(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        assert health.status == "OK"
        health.on_tick(9.0)
        assert health.status == "OK"  # gap not yet real
        health.on_tick(11.0)
        assert health.status == "OFFLINE"
        period = health.open_periods()[0]
        assert period.kind == "OFFLINE"
        assert period.started_at == 0.0  # dated from the LAST good frame
        assert OFFLINE_TEXT in health.banners()

    def test_recovery_closes_the_period_and_clears_the_banner(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(12.0)
        health.on_frame(15.0, GOOD)
        assert health.status == "OK"
        assert health.banners() == []
        closed = health.periods[0]
        assert closed.ended_at == 15.0 and not closed.open

    def test_repeated_ticks_do_not_open_duplicate_periods(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        for ts in (11.0, 12.0, 30.0, 300.0):
            health.on_tick(ts)
        assert len([p for p in health.periods if p.kind == "OFFLINE"]) == 1

    def test_two_outages_are_two_periods(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(11.0)
        health.on_frame(12.0, GOOD)
        health.on_tick(30.0)
        offline = [p for p in health.periods if p.kind == "OFFLINE"]
        assert len(offline) == 2
        assert offline[0].ended_at == 12.0 and offline[1].open

    def test_open_periods_returns_only_open_ones(self) -> None:
        """TG-9 — a closed period leaking into open_periods() reads as a live fault."""
        health = CameraHealth(offline_after_s=10.0, poor_view_after_s=1.0)
        health.on_frame(0.0, DARK)
        health.on_frame(2.0, DARK)  # POOR_VIEW opens
        health.on_frame(3.0, GOOD)  # and closes
        assert health.open_periods() == []
        health.on_tick(20.0)
        assert [p.kind for p in health.open_periods()] == ["OFFLINE"]


class TestNonMonotonicTimestamps:
    """M7 — a reordered frame must not fabricate an outage."""

    def test_backwards_frame_is_ignored(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(100.0, GOOD)
        health.on_frame(50.0, GOOD)  # clock stepped back / reordered packet
        health.on_tick(101.0)
        assert health.status == "OK"
        assert health.periods == [], "no 51-second outage on a healthy camera"

    def test_an_outage_ending_before_its_own_start_is_widened_not_collapsed(self) -> None:
        """Clamping to started_at recorded 0.0 s for a real 20 s outage."""
        health = CameraHealth(offline_after_s=10.0, started_at=100.0)
        health.on_tick(120.0)
        assert health.open_periods()[0].started_at == 100.0
        health.on_frame(90.0, GOOD)  # first ever frame, older than the watch start
        stored = health.periods[0]
        assert stored.ended_at is not None
        assert stored.ended_at >= stored.started_at
        assert stored.started_at == 90.0, "dated from when evidence actually resumed"


class TestPoorViewPeriods:
    def test_requires_sustained_degradation(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        assert health.status == "OK"  # brief dip is not a period
        health.on_frame(10.0, DARK)
        assert health.status == "OK"
        health.on_frame(16.0, DARK)
        assert health.status == "POOR_VIEW"
        period = health.open_periods()[0]
        assert period.started_at == 0.0  # dated from onset, not detection
        assert period.reason == REASON_LOW_BRIGHTNESS
        assert POOR_VIEW_TEXT in health.banners()

    def test_transient_degradation_resets_the_timer(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(10.0, GOOD)  # cleared
        health.on_frame(20.0, DARK)  # onset restarts here
        assert health.status == "OK"
        health.on_frame(34.0, DARK)
        assert health.status == "OK"
        health.on_frame(36.0, DARK)
        assert health.status == "POOR_VIEW"

    def test_recovery_closes_poor_view(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, BLURRY)
        health.on_frame(16.0, BLURRY)
        assert health.status == "POOR_VIEW"
        health.on_frame(20.0, GOOD)
        assert health.status == "OK" and health.banners() == []
        assert health.periods[0].ended_at == 20.0

    def test_each_condition_gets_its_own_period_reason(self) -> None:
        """TG-8 — the reason must describe the actual fault."""
        for degraded, expected in (
            (DARK, REASON_LOW_BRIGHTNESS),
            (BLURRY, REASON_BLURRED),
            (BLOCKED, REASON_DARK_OR_BLOCKED),
        ):
            health = CameraHealth(poor_view_after_s=1.0)
            health.on_frame(0.0, degraded)
            health.on_frame(2.0, degraded)
            assert health.open_periods()[0].reason == expected

    def test_the_reason_follows_the_fault_when_it_changes(self) -> None:
        """M1 — CAMERA_MOVED must not stay masked by whatever failed first.

        A dusk dip starts the clock; the brightness recovers but the camera has
        been knocked. The period must end up naming the movement, because that is
        what gates the FS-103 recalibration notice — and every later count is
        computed against a stale bed band until someone recalibrates.
        """
        dark_and_moved = quality(brightness=10.0, change=0.55)
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)  # dusk dip starts the clock
        health.on_frame(1.0, dark_and_moved)  # knocked; still dark, no gap in the fault
        health.on_frame(2.0, dark_and_moved)  # movement now confirmed by agreement
        assert health.status == "OK", "not sustained yet"
        for step in range(3, 40):
            health.on_frame(float(step), MOVED)  # brightness recovers, the knock remains
        period = health.open_periods()[0]
        assert period.started_at == 0.0, "onset is still the first degraded frame"
        assert period.reason == REASON_CAMERA_MOVED
        assert REASON_LOW_BRIGHTNESS not in period.reason

    def test_an_open_period_is_relabelled_when_the_fault_changes(self) -> None:
        """The in-place update path: the period exists BEFORE the reason changes."""
        health = CameraHealth(poor_view_after_s=1.0)
        health.on_frame(0.0, DARK)
        health.on_frame(2.0, DARK)
        assert health.open_periods()[0].reason == REASON_LOW_BRIGHTNESS
        dark_and_moved = quality(brightness=10.0, change=0.55)
        health.on_frame(3.0, dark_and_moved)
        assert health.open_periods()[0].reason == f"{REASON_LOW_BRIGHTNESS}, {REASON_CAMERA_MOVED}"
        health.on_frame(4.0, MOVED)
        period = health.open_periods()[0]
        assert period.reason == REASON_CAMERA_MOVED
        assert period.started_at == 0.0, "still one period, relabelled in place"
        assert len([p for p in health.periods if p.kind == "POOR_VIEW"]) == 1

    def test_a_multi_reason_period_names_every_fault(self) -> None:
        health = CameraHealth(poor_view_after_s=1.0)
        both = quality(brightness=10.0, blur=20.0)
        health.on_frame(0.0, both)
        health.on_frame(2.0, both)
        assert health.open_periods()[0].reason == f"{REASON_LOW_BRIGHTNESS}, {REASON_BLURRED}"

    def test_a_fault_that_genuinely_clears_restarts_the_onset(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(1.0, GOOD)  # nothing is failing at this instant
        for step in range(2, 40):
            health.on_frame(float(step), MOVED)
        period = health.open_periods()[0]
        assert period.started_at == 2.0, "dated from the new fault, not the cleared dip"
        assert period.reason == REASON_CAMERA_MOVED

    def test_offline_outranks_poor_view_and_closes_it_at_the_last_evidence(self) -> None:
        """MINOR-3 — no "poor view" claim over a window with no frames in it."""
        health = CameraHealth(offline_after_s=10.0, poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(16.0, DARK)
        assert health.status == "POOR_VIEW"
        health.on_tick(300.0)
        assert health.status == "OFFLINE"
        assert POOR_VIEW_TEXT not in health.banners()
        poor = next(p for p in health.periods if p.kind == "POOR_VIEW")
        assert poor.ended_at == 16.0, "closed at the last frame, not at tick time"
        offline = next(p for p in health.periods if p.kind == "OFFLINE")
        assert offline.started_at == 16.0
        assert poor.ended_at <= offline.started_at, "the periods must not overlap"

    def test_duplicate_poor_view_periods_are_suppressed(self) -> None:
        """TG-9 — 12 frames/s of POOR_VIEW must not be 12 periods/s."""
        health = CameraHealth(poor_view_after_s=1.0)
        for step in range(200):
            health.on_frame(step * 0.1, DARK)
        assert len([p for p in health.periods if p.kind == "POOR_VIEW"]) == 1


class TestUnmeasuredQuality:
    """B2 — "not measured" is not "measured and fine"."""

    def test_a_frame_without_quality_does_not_close_an_open_poor_view(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(16.0, DARK)
        assert health.status == "POOR_VIEW"
        health.on_frame(17.0, None)
        assert health.status == "POOR_VIEW", "an unmeasured frame proved nothing"
        assert health.open_periods()[0].open
        assert health.banners() == [POOR_VIEW_TEXT]

    def test_interleaved_unmeasured_frames_do_not_reset_the_onset_clock(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        step = 0.0
        while step <= 40.0:
            health.on_frame(step, DARK)
            health.on_frame(step + 0.5, None)
            step += 1.0
        assert health.status == "POOR_VIEW", "200 s of darkness must not read as OK"

    def test_unmeasured_frames_still_prove_reachability(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(12.0)
        assert health.status == "OFFLINE"
        health.on_frame(15.0, None)
        assert health.status == "OK"
        assert health.periods[0].ended_at == 15.0

    def test_an_unarmed_detector_says_so(self) -> None:
        health = CameraHealth()
        health.on_frame(0.0, None)
        assert health.status == "OK"
        assert health.poor_view_armed is False
        assert health.frames_without_quality == 1
        health.on_frame(1.0, GOOD)
        assert health.poor_view_armed is True
        assert health.quality_measured_frames == 1


class TestPeriodRetention:
    """M5 — an unattended worker cannot accumulate periods forever."""

    def test_drain_hands_over_closed_periods_and_forgets_them(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(11.0)
        health.on_frame(12.0, GOOD)
        health.on_tick(23.0)
        health.on_frame(24.0, GOOD)
        drained = health.drain_periods()
        assert len(drained) == 2 and all(not p.open for p in drained)
        assert health.periods == []
        assert health.drain_periods() == []

    def test_drain_keeps_an_open_period_and_can_still_close_it(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        health.on_tick(11.0)
        health.on_frame(12.0, GOOD)
        health.on_tick(23.0)  # second outage, still open
        drained = health.drain_periods()
        assert len(drained) == 1
        assert len(health.open_periods()) == 1
        health.on_frame(30.0, GOOD)
        assert health.periods[0].ended_at == 30.0
        assert health.open_periods() == []

    def test_a_flapping_camera_does_not_accumulate_unboundedly(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        ts = 0.0
        for _ in range(200):
            health.on_frame(ts, GOOD)
            health.on_tick(ts + 11.0)
            ts += 12.0
            health.drain_periods()
        assert len(health.periods) <= 1


class TestMeasureQuality:
    def test_bright_textured_frame_passes(self) -> None:
        rng = np.random.default_rng(1234)
        noisy = rng.integers(80, 200, size=(64, 64, 3), dtype=np.uint8)
        measured = measure_quality(noisy)
        assert measured.brightness > 100
        assert measured.blur > 100
        assert measured.failing_reasons() == []

    def test_black_frame_fails_brightness_and_darkness(self) -> None:
        measured = measure_quality(np.zeros((64, 64, 3), np.uint8))
        reasons = measured.failing_reasons()
        assert REASON_LOW_BRIGHTNESS in reasons and REASON_DARK_OR_BLOCKED in reasons

    def test_flat_grey_frame_fails_blur(self) -> None:
        measured = measure_quality(np.full((64, 64, 3), 128, np.uint8))
        assert REASON_BLURRED in measured.failing_reasons()

    def test_grayscale_input_is_accepted(self) -> None:
        measured = measure_quality(np.full((32, 32), 100, np.uint8))
        assert measured.brightness == pytest.approx(100.0)


def plant_scene(height: int = 300, width: int = 400, seed: int = 11) -> np.ndarray:
    """A non-periodic textured scene — what a real bay actually looks like.

    TG-11: the previous test used uniform random noise, which decorrelates
    completely at a one-pixel shift, so it would pass against almost any
    implementation.
    """
    rng = np.random.default_rng(seed)
    base = cv2.GaussianBlur(rng.integers(0, 255, (height, width)).astype(np.uint8), (0, 0), 6)
    base = cv2.normalize(base, None, 20, 235, cv2.NORM_MINMAX).astype(np.uint8)
    for _ in range(12):
        x, y = int(rng.integers(0, width - 40)), int(rng.integers(0, height - 40))
        cv2.rectangle(
            base,
            (x, y),
            (x + int(rng.integers(10, 40)), y + int(rng.integers(10, 40))),
            int(rng.integers(0, 255)),
            -1,
        )
    return np.dstack([base] * 3)


LOADING_ZONE_PX = [(540.0, 350.0), (1730.0, 350.0), (1730.0, 1080.0), (540.0, 1080.0)]


def warp(
    image: np.ndarray, *, angle: float = 0.0, scale: float = 1.0, dx: float = 0.0
) -> np.ndarray:
    height, width = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, scale)
    matrix[0, 2] += dx
    return cv2.warpAffine(image, matrix, (width, height), borderMode=cv2.BORDER_REFLECT)


def hd_scene() -> np.ndarray:
    return plant_scene(1080, 1920, seed=11)


def hd_mask(grid: tuple[int, int] = (48, 27)) -> np.ndarray:
    return static_cell_mask(grid, LOADING_ZONE_PX, (1920, 1080))


def change(current: np.ndarray, reference: np.ndarray) -> float | None:
    return scene_change_fraction(
        cv2.cvtColor(current, cv2.COLOR_BGR2GRAY), reference, static_mask=hd_mask()
    )


class TestStaticCellMask:
    def test_cells_inside_the_loading_zone_are_excluded(self) -> None:
        mask = hd_mask()
        assert mask.shape == (27, 48)
        assert 0 < int(mask.sum()) < mask.size, "some cells in, some out"

    def test_an_uncalibrated_camera_has_no_static_background(self) -> None:
        """Nothing is known to be static, so the check must report unavailable."""
        assert static_cell_mask((48, 27), [], (1920, 1080)).sum() == 0

    def test_a_degenerate_frame_size_yields_no_mask(self) -> None:
        assert static_cell_mask((48, 27), LOADING_ZONE_PX, (0, 0)).sum() == 0


class TestSceneChange:
    """FS-104/FR-1003 camera movement, measured on the static background only."""

    def test_an_unmoved_camera_measures_zero(self) -> None:
        scene = hd_scene()
        assert change(scene, cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)) == pytest.approx(0.0)

    def test_a_global_light_change_is_not_movement(self) -> None:
        scene = hd_scene()
        reference = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        dimmed = (scene * 0.5).astype(np.uint8)
        measured = change(dimmed, reference)
        assert measured is not None and measured <= LIMITS.scene_change_max

    def test_a_truck_filling_the_bay_is_not_movement(self) -> None:
        """The false-alarm direction: a POOR_VIEW banner up during every session."""
        scene = hd_scene()
        reference = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        with_truck = scene.copy()
        with_truck[380:1060, 580:1700] = 70
        measured = change(with_truck, reference)
        assert measured is not None and measured <= LIMITS.scene_change_max

    def test_sacks_moving_in_the_bay_are_not_movement(self) -> None:
        scene = hd_scene()
        reference = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        loading = scene.copy()
        for index in range(14):
            cv2.circle(loading, (700 + index * 60, 800), 30, (90, 90, 90), -1)
        measured = change(loading, reference)
        assert measured is not None and measured <= LIMITS.scene_change_max

    @pytest.mark.parametrize(
        ("name", "kwargs"),
        [
            ("pan 20px", {"dx": 20.0}),
            ("pan 60px", {"dx": 60.0}),
            ("tilt 15px", {"angle": 0.0, "scale": 1.0}),
            ("rotate 2deg", {"angle": 2.0}),
            ("rotate 5deg", {"angle": 5.0}),
            ("zoom x1.02", {"scale": 1.02}),
            ("zoom x1.05", {"scale": 1.05}),
        ],
    )
    def test_every_framing_change_is_detected(self, name: str, kwargs: dict) -> None:
        """Rotation and zoom included — phase correlation was blind to both, and a
        twisted mount invalidates the FS-306 interior zone exactly like a pan."""
        scene = hd_scene()
        reference = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        if name.startswith("tilt"):
            moved = np.roll(scene, 15, axis=0)
        else:
            moved = warp(scene, **kwargs)
        measured = change(moved, reference)
        assert measured is not None
        assert measured > LIMITS.scene_change_max, f"{name} read as unmoved ({measured:.3f})"

    def test_no_reference_is_unknown_not_unmoved(self) -> None:
        assert measure_quality(hd_scene()).scene_change is None
        assert scene_change_fraction(cv2.cvtColor(hd_scene(), cv2.COLOR_BGR2GRAY), None) is None

    def test_a_squashed_substream_reference_still_compares(self) -> None:
        """Same framing at another resolution is a legitimate reference."""
        scene = hd_scene()
        substream = cv2.resize(cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY), (1280, 720))
        measured = scene_change_fraction(
            cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY), substream, static_mask=hd_mask()
        )
        assert measured is not None and measured <= LIMITS.scene_change_max

    def test_a_differently_framed_reference_is_refused_not_resized(self) -> None:
        """Resizing across a mismatch produced a steady false CAMERA_MOVED."""
        scene = hd_scene()
        gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        cropped = cv2.resize(gray[100:900, :], (704, 576))
        assert scene_change_fraction(gray, cropped, static_mask=hd_mask()) is None
        letterboxed = np.zeros((576, 704), np.uint8)
        letterboxed[72:504, :] = cv2.resize(gray, (704, 432))
        assert scene_change_fraction(gray, letterboxed, static_mask=hd_mask()) is None

    def test_too_few_static_cells_reports_unknown(self) -> None:
        scene = hd_scene()
        gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        whole_frame_zone = [(0.0, 0.0), (1920.0, 0.0), (1920.0, 1080.0), (0.0, 1080.0)]
        mask = static_cell_mask((48, 27), whole_frame_zone, (1920, 1080))
        assert scene_change_fraction(gray, gray, static_mask=mask) is None

    def test_featureless_frames_report_unknown(self) -> None:
        flat = np.full((1080, 1920), 50, np.uint8)
        assert scene_change_fraction(flat, flat, static_mask=hd_mask()) is None

    def test_a_mask_of_the_wrong_shape_reports_unknown(self) -> None:
        gray = cv2.cvtColor(hd_scene(), cv2.COLOR_BGR2GRAY)
        assert scene_change_fraction(gray, gray, static_mask=np.ones((4, 4), bool)) is None

    def test_the_measurement_fits_the_frame_budget_at_1080p(self) -> None:
        """The previous implementation cost 235 ms — 15x the whole inference budget."""
        import time

        scene = hd_scene()
        gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        mask = hd_mask()
        scene_change_fraction(gray, gray, static_mask=mask)  # warm up
        started = time.perf_counter()
        for _ in range(20):
            scene_change_fraction(gray, gray, static_mask=mask)
        per_frame_ms = (time.perf_counter() - started) / 20 * 1000
        assert per_frame_ms < 25.0, f"{per_frame_ms:.1f} ms per 1080p frame"


class TestMovementIsAnswerable:
    def test_a_sustained_change_becomes_a_poor_view_period(self) -> None:
        health = CameraHealth(poor_view_after_s=1.0)
        health.on_frame(0.0, MOVED)
        health.on_frame(2.0, MOVED)
        assert health.status == "POOR_VIEW"
        assert health.open_periods()[0].reason == REASON_CAMERA_MOVED

    def test_the_check_reports_itself_inert_until_it_answers_once(self) -> None:
        """Rule: OK must never be read as "the camera has not moved"."""
        health = CameraHealth()
        assert health.movement_check_active is False
        health.on_frame(0.0, UNKNOWN_SHIFT)
        assert health.status == "OK"
        assert health.movement_check_active is False, "an unknown answer arms nothing"
        assert health.unmeasured_signal_frames == 1
        health.on_frame(1.0, quality(change=0.0))
        assert health.movement_check_active is True

    def test_an_unknown_estimate_does_not_break_a_sustained_fault(self) -> None:
        """The failure this replaced: every unknown frame reset the 15 s clock."""
        health = CameraHealth(poor_view_after_s=15.0)
        step = 0.0
        while step <= 40.0:
            health.on_frame(step, MOVED)
            health.on_frame(step + 0.5, UNKNOWN_SHIFT)
            step += 1.0
        assert health.status == "POOR_VIEW"
        assert health.open_periods()[0].reason == REASON_CAMERA_MOVED


class TestSkewMonitor:
    def test_within_tolerance_is_silent(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.0)
        assert monitor.observe(1000.0, 999.0) is None
        assert monitor.alerting is False

    def test_exceeding_tolerance_alerts_once(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.0)
        message = monitor.observe(1000.0, 995.0)
        assert message is not None and "5.0 s" in message
        assert monitor.observe(1000.5, 995.0) is None  # no repeat spam
        assert monitor.alerting is True

    def test_the_alert_names_the_camera(self) -> None:
        """The FSD error matrix requires a SYSTEM alert *naming the camera*."""
        monitor = SkewMonitor(skew_alert_s=2.0, camera_name="bay-2-east")
        message = monitor.observe(1000.0, 995.0)
        assert message is not None and "bay-2-east" in message

    def test_the_threshold_is_printed_exactly(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.5)
        message = monitor.observe(1000.0, 990.0)
        assert message is not None and "2.5 s" in message, "2.5 must not print as '2 s'"

    def test_recovery_requires_a_real_return_not_one_good_sample(self) -> None:
        """M4 — a stream hovering at the limit must not alert every other sample."""
        monitor = SkewMonitor(skew_alert_s=2.0)
        assert monitor.observe(1000.0, 995.0) is not None
        assert monitor.observe(1001.0, 999.1) is None  # 1.9 s: below alert, above re-arm
        assert monitor.alerting is True
        assert monitor.observe(1002.0, 999.5) is None  # 2.5 s skew again → still latched
        assert monitor.observe(1003.0, 1002.6) is None  # 0.4 s: genuinely recovered
        assert monitor.alerting is False
        assert monitor.observe(1004.0, 994.0) is not None  # alerts again

    def test_threshold_jitter_produces_exactly_one_alert(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.0)
        alerts = 0
        for index in range(1000):
            skew = 2.4 if index % 2 == 0 else 1.9
            if monitor.observe(1000.0 + index, 1000.0 + index - skew) is not None:
                alerts += 1
        assert alerts == 1, f"{alerts} alerts would bury the review queue"

    def test_recover_threshold_is_a_fraction_of_the_alert_threshold(self) -> None:
        assert SkewMonitor(skew_alert_s=2.0).recover_below_s == pytest.approx(1.5)

    def test_skew_is_absolute(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.0)
        assert monitor.observe(1000.0, 1005.0) is not None
        assert monitor.last_skew_s == pytest.approx(5.0)

    def test_last_skew_is_recorded_even_when_silent(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.0)
        monitor.observe(1000.0, 999.3)
        assert monitor.last_skew_s == pytest.approx(0.7)


class TestQualityFloor:
    def test_full_hd_15fps_passes(self) -> None:
        assert not below_quality_floor(
            1920, 1080, 15.0, min_width=1920, min_height=1080, min_fps=15
        )

    def test_each_dimension_can_fail(self) -> None:
        args = {"min_width": 1920, "min_height": 1080, "min_fps": 15}
        assert below_quality_floor(1280, 1080, 15.0, **args)
        assert below_quality_floor(1920, 720, 15.0, **args)
        assert below_quality_floor(1920, 1080, 10.0, **args)

    def test_boundaries_are_exact(self) -> None:
        args = {"min_width": 1920, "min_height": 1080, "min_fps": 15}
        assert not below_quality_floor(1920, 1080, 15.0, **args)
        assert below_quality_floor(1919, 1080, 15.0, **args)
        assert below_quality_floor(1920, 1079, 15.0, **args)
        assert below_quality_floor(1920, 1080, 14.999, **args)

    def test_an_unknown_frame_rate_is_below_the_floor(self) -> None:
        """MINOR-5 — NaN fails every `<`, so it would otherwise pass silently."""
        args = {"min_width": 1920, "min_height": 1080, "min_fps": 15}
        assert below_quality_floor(1920, 1080, float("nan"), **args) is True
        # inf is not finite either: an implausible probe result is not a warrant.
        assert below_quality_floor(1920, 1080, float("inf"), **args) is True
        assert below_quality_floor(1920, 1080, float("-inf"), **args) is True

    def test_below_floor_badge_is_always_shown(self) -> None:
        health = CameraHealth(below_floor=True)
        health.on_frame(0.0, GOOD)
        assert health.banners() == [FLOOR_TEXT]

    def test_below_floor_badge_stacks_under_an_outage_banner(self) -> None:
        health = CameraHealth(offline_after_s=10.0, below_floor=True)
        health.on_frame(0.0, GOOD)
        health.on_tick(11.0)
        assert health.banners() == [OFFLINE_TEXT, FLOOR_TEXT]


class TestKnownLimitation:
    def test_a_frozen_stream_is_not_detected(self) -> None:
        """Documented gap, not a passing grade.

        A camera that keeps delivering the *same* decodable frame is reachable
        and its image quality is fine, so FS-104's four signals all pass. FS-104
        specifies no frozen-stream check and none is invented here; the deviation
        is recorded for the Gate 5 package instead of being hidden behind a test
        that asserts health.
        """
        scene = plant_scene()
        health = CameraHealth(poor_view_after_s=1.0)
        for step in range(50):
            health.on_frame(float(step), measure_quality(scene, scene))
        assert health.status == "OK"
        assert health.periods == []
