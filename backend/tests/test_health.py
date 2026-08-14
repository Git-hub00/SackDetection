"""SAC-11 AC3/AC4/AC5: offline/poor-view periods, quality measures, skew."""

from __future__ import annotations

import numpy as np
import pytest

from app.vision.health import (
    BANNER_BELOW_FLOOR,
    BANNER_OFFLINE,
    BANNER_POOR_VIEW,
    CameraHealth,
    FrameQuality,
    SkewMonitor,
    below_quality_floor,
    measure_quality,
)

GOOD = FrameQuality(brightness=120.0, blur=500.0, occlusion_frac=0.05, scene_shift=0.0)
DARK = FrameQuality(brightness=10.0, blur=500.0, occlusion_frac=0.05, scene_shift=0.0)
BLURRY = FrameQuality(brightness=120.0, blur=20.0, occlusion_frac=0.05, scene_shift=0.0)
BLOCKED = FrameQuality(brightness=120.0, blur=500.0, occlusion_frac=0.85, scene_shift=0.0)
MOVED = FrameQuality(brightness=120.0, blur=500.0, occlusion_frac=0.05, scene_shift=0.9)


class TestFailingReasons:
    def test_good_frame_has_no_reasons(self) -> None:
        assert GOOD.failing_reasons() == []

    def test_each_condition_is_named(self) -> None:
        assert DARK.failing_reasons() == ["low brightness"]
        assert BLURRY.failing_reasons() == ["blurred image"]
        assert BLOCKED.failing_reasons() == ["view obstructed"]
        assert MOVED.failing_reasons() == ["camera moved"]

    def test_multiple_conditions_all_reported(self) -> None:
        both = FrameQuality(brightness=5.0, blur=1.0, occlusion_frac=0.9, scene_shift=0.9)
        assert both.failing_reasons() == [
            "low brightness",
            "blurred image",
            "view obstructed",
            "camera moved",
        ]

    def test_thresholds_are_configurable(self) -> None:
        assert DARK.failing_reasons(brightness_min=5.0) == []


class TestOfflinePeriods:
    def test_stays_unreachable_until_first_frame(self) -> None:
        health = CameraHealth()
        health.on_tick(100.0)
        assert health.status == "UNREACHABLE"
        assert health.periods == []

    def test_offline_after_threshold_with_outage_start_stored(self) -> None:
        health = CameraHealth(offline_after_s=10.0)
        health.on_frame(0.0, GOOD)
        assert health.status == "OK"
        health.on_tick(9.0)
        assert health.status == "OK"  # gap not yet real
        health.on_tick(10.0)
        assert health.status == "OFFLINE"
        period = health.open_periods()[0]
        assert period.kind == "OFFLINE"
        assert period.started_at == 0.0  # dated from the LAST good frame
        assert BANNER_OFFLINE in health.banners()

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


class TestPoorViewPeriods:
    def test_requires_sustained_degradation(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        assert health.status == "OK"  # brief dip is not a period
        health.on_frame(10.0, DARK)
        assert health.status == "OK"
        health.on_frame(15.0, DARK)
        assert health.status == "POOR_VIEW"
        period = health.open_periods()[0]
        assert period.started_at == 0.0  # dated from onset, not detection
        assert "low brightness" in period.reason
        assert BANNER_POOR_VIEW in health.banners()

    def test_transient_degradation_resets_the_timer(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(10.0, GOOD)  # cleared
        health.on_frame(20.0, DARK)  # onset restarts here
        assert health.status == "OK"
        health.on_frame(34.0, DARK)
        assert health.status == "OK"
        health.on_frame(35.0, DARK)
        assert health.status == "POOR_VIEW"

    def test_recovery_closes_poor_view(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, BLURRY)
        health.on_frame(16.0, BLURRY)
        assert health.status == "POOR_VIEW"
        health.on_frame(20.0, GOOD)
        assert health.status == "OK" and health.banners() == []
        assert health.periods[0].ended_at == 20.0

    def test_offline_outranks_poor_view(self) -> None:
        health = CameraHealth(offline_after_s=10.0, poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(16.0, DARK)
        assert health.status == "POOR_VIEW"
        health.on_tick(30.0)
        assert health.status == "OFFLINE"
        assert BANNER_POOR_VIEW not in health.banners()
        poor = next(p for p in health.periods if p.kind == "POOR_VIEW")
        assert poor.ended_at == 30.0  # closed, not left dangling

    def test_frame_without_quality_is_treated_as_healthy(self) -> None:
        health = CameraHealth()
        health.on_frame(0.0, None)
        assert health.status == "OK"

    def test_below_floor_badge_is_always_shown(self) -> None:
        health = CameraHealth(below_floor=True)
        health.on_frame(0.0, GOOD)
        assert health.banners() == [BANNER_BELOW_FLOOR]


class TestMeasureQuality:
    def test_bright_textured_frame_passes(self) -> None:
        rng = np.random.default_rng(1234)
        noisy = rng.integers(80, 200, size=(64, 64, 3), dtype=np.uint8)
        quality = measure_quality(noisy)
        assert quality.brightness > 100
        assert quality.blur > 100
        assert quality.failing_reasons() == []

    def test_black_frame_fails_brightness_and_occlusion(self) -> None:
        quality = measure_quality(np.zeros((64, 64, 3), np.uint8))
        reasons = quality.failing_reasons()
        assert "low brightness" in reasons and "view obstructed" in reasons

    def test_flat_grey_frame_fails_blur(self) -> None:
        quality = measure_quality(np.full((64, 64, 3), 128, np.uint8))
        assert "blurred image" in quality.failing_reasons()

    def test_scene_shift_detects_a_moved_camera(self) -> None:
        rng = np.random.default_rng(7)
        reference = rng.integers(0, 255, size=(64, 64, 3), dtype=np.uint8)
        same = measure_quality(reference, reference)
        assert same.scene_shift == pytest.approx(0.0, abs=1e-6)
        shifted = measure_quality(np.roll(reference, 30, axis=1), reference)
        assert shifted.scene_shift > 0.45

    def test_grayscale_input_is_accepted(self) -> None:
        quality = measure_quality(np.full((32, 32), 100, np.uint8))
        assert quality.brightness == pytest.approx(100.0)

    def test_mismatched_reference_shape_is_ignored(self) -> None:
        quality = measure_quality(np.zeros((64, 64, 3), np.uint8), np.zeros((32, 32, 3), np.uint8))
        assert quality.scene_shift == 0.0

    def test_two_identical_flat_frames_report_no_shift(self) -> None:
        flat = np.full((16, 16, 3), 50, np.uint8)
        assert measure_quality(flat, flat).scene_shift == 0.0

    def test_two_different_flat_frames_report_total_shift(self) -> None:
        assert (
            measure_quality(
                np.full((16, 16, 3), 50, np.uint8), np.full((16, 16, 3), 200, np.uint8)
            ).scene_shift
            == 1.0
        )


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

    def test_recovery_rearms_the_alert(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.0)
        assert monitor.observe(1000.0, 995.0) is not None
        assert monitor.observe(1001.0, 1000.9) is None
        assert monitor.alerting is False
        assert monitor.observe(1002.0, 990.0) is not None  # alerts again

    def test_skew_is_absolute(self) -> None:
        monitor = SkewMonitor(skew_alert_s=2.0)
        assert monitor.observe(1000.0, 1005.0) is not None
        assert monitor.last_skew_s == pytest.approx(5.0)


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
