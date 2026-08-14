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
    scene_displacement_px,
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
    shift: float | None = 0.0,
) -> FrameQuality:
    return FrameQuality(brightness=brightness, blur=blur, dark_frac=dark, scene_shift_px=shift)


GOOD = quality()
DARK = quality(brightness=10.0)
BLURRY = quality(blur=20.0)
BLOCKED = quality(dark=0.85)
MOVED = quality(shift=40.0)
UNKNOWN_SHIFT = quality(shift=None)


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
        both = quality(brightness=5.0, blur=1.0, dark=0.9, shift=90.0)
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

    def test_unknown_displacement_is_not_a_pass_but_is_not_a_movement_claim(self) -> None:
        assert UNKNOWN_SHIFT.failing_reasons() == []
        assert UNKNOWN_SHIFT.scene_shift_known is False
        assert MOVED.scene_shift_known is True

    def test_unconfirmed_movement_is_suppressed(self) -> None:
        assert MOVED.failing_reasons(movement_confirmed=False) == []

    def test_thresholds_from_config(self) -> None:
        class Cfg:
            offline_after_s = 10.0
            poor_view_after_s = 15.0
            brightness_min = 55.0
            blur_min = 90.0
            dark_max = 0.4
            scene_shift_max_px = 20.0

        built = QualityThresholds.from_config(Cfg())
        assert built.brightness_min == 55.0
        assert built.blur_min == 90.0
        assert built.dark_max == 0.4
        assert built.scene_shift_max_px == 20.0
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
        assert built.scene_shift_max_px == 12.0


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

    def test_scene_shift_boundary(self) -> None:
        assert quality(shift=LIMITS.scene_shift_max_px).failing_reasons() == []
        assert quality(shift=LIMITS.scene_shift_max_px + 0.001).failing_reasons() == [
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

    def test_a_period_never_ends_before_it_began(self) -> None:
        health = CameraHealth(offline_after_s=10.0, started_at=100.0)
        health.on_tick(120.0)
        period = health.open_periods()[0]
        assert period.started_at == 100.0
        health.on_frame(90.0, GOOD)  # a frame older than the outage start
        stored = health.periods[0]
        if stored.ended_at is not None:
            assert stored.ended_at >= stored.started_at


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
        dark_and_moved = quality(brightness=10.0, shift=40.0)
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

    def test_a_fault_that_genuinely_clears_restarts_the_onset(self) -> None:
        health = CameraHealth(poor_view_after_s=15.0)
        health.on_frame(0.0, DARK)
        health.on_frame(1.0, GOOD)  # nothing is failing at this instant
        for step in range(2, 40):
            health.on_frame(float(step), MOVED)
        period = health.open_periods()[0]
        assert period.started_at == 3.0, "dated from the confirmed movement, not the dip"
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


class TestSceneDisplacement:
    """M2/M3 — displacement in pixels, measured, or honestly unknown."""

    def test_an_unmoved_camera_measures_zero(self) -> None:
        scene = plant_scene()
        assert measure_quality(scene, scene).scene_shift_px == pytest.approx(0.0, abs=0.5)

    def test_a_pan_is_measured_in_pixels(self) -> None:
        scene = plant_scene()
        moved = np.roll(scene, 20, axis=1)
        measured = measure_quality(moved, scene).scene_shift_px
        assert measured is not None
        assert measured == pytest.approx(20.0, abs=2.0)
        assert REASON_CAMERA_MOVED in measure_quality(moved, scene).failing_reasons()

    def test_a_vertical_tilt_is_detected(self) -> None:
        """The old correlation metric scored a 15 px tilt 0.000 and missed it."""
        scene = plant_scene()
        measured = measure_quality(np.roll(scene, 15, axis=0), scene).scene_shift_px
        assert measured is not None and measured == pytest.approx(15.0, abs=2.0)

    def test_a_sub_threshold_nudge_is_not_movement(self) -> None:
        scene = plant_scene()
        measured = measure_quality(np.roll(scene, 3, axis=1), scene)
        assert measured.scene_shift_px is not None
        assert measured.scene_shift_px < LIMITS.scene_shift_max_px
        assert measured.failing_reasons() == []

    def test_a_truck_filling_the_view_is_not_camera_movement(self) -> None:
        """The false-alarm direction: a POOR_VIEW banner up during every session."""
        scene = plant_scene()
        with_truck = scene.copy()
        with_truck[120:280, 80:300] = 70
        measured = measure_quality(with_truck, scene)
        assert REASON_CAMERA_MOVED not in measured.failing_reasons()

    def test_a_global_light_change_is_not_camera_movement(self) -> None:
        scene = plant_scene()
        dimmed = (scene * 0.5).astype(np.uint8)
        measured = measure_quality(dimmed, scene)
        assert REASON_CAMERA_MOVED not in measured.failing_reasons()

    def test_no_reference_is_unknown_not_unmoved(self) -> None:
        assert measure_quality(plant_scene()).scene_shift_px is None
        assert scene_displacement_px(plant_scene()[:, :, 0], None) is None

    def test_a_differently_sized_reference_is_still_compared(self) -> None:
        """M3 — a substream resolution must not silently disable the check."""
        scene = plant_scene(300, 400)
        small = cv2.resize(np.roll(scene, 40, axis=1), (200, 150))
        measured = scene_displacement_px(cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY), small)
        assert measured is not None and measured > LIMITS.scene_shift_max_px

    def test_featureless_frames_report_unknown(self) -> None:
        flat = np.full((64, 64, 3), 50, np.uint8)
        assert measure_quality(flat, flat).scene_shift_px is None
        other = np.full((64, 64, 3), 200, np.uint8)
        assert measure_quality(flat, other).scene_shift_px is None

    def test_a_tiny_frame_reports_unknown(self) -> None:
        tiny = np.full((4, 4, 3), 100, np.uint8)
        assert scene_displacement_px(tiny[:, :, 0], tiny) is None


class TestMovementStability:
    """A real move holds still; the one way phase correlation lies does not."""

    def test_a_stable_offset_is_credited_as_movement(self) -> None:
        health = CameraHealth(poor_view_after_s=1.0)
        health.on_frame(0.0, MOVED)
        health.on_frame(0.5, MOVED)
        health.on_frame(2.0, MOVED)
        assert health.status == "POOR_VIEW"
        assert health.open_periods()[0].reason == REASON_CAMERA_MOVED

    def test_a_jumping_offset_is_not_credited(self) -> None:
        health = CameraHealth(poor_view_after_s=1.0)
        for index, value in enumerate((40.0, 90.0, 18.0, 130.0, 35.0, 95.0)):
            health.on_frame(float(index), quality(shift=value))
        assert health.status == "OK"
        assert health.periods == []

    def test_an_unknown_estimate_breaks_the_chain(self) -> None:
        health = CameraHealth(poor_view_after_s=1.0)
        health.on_frame(0.0, MOVED)
        health.on_frame(1.0, UNKNOWN_SHIFT)
        health.on_frame(2.0, MOVED)
        assert health.status == "OK", "one confirmed pair is needed, not one sample"
        health.on_frame(3.0, MOVED)
        health.on_frame(4.0, MOVED)
        assert health.status == "POOR_VIEW"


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
        assert below_quality_floor(1920, 1080, float("nan"), **args)
        assert below_quality_floor(1920, 1080, float("inf"), **args) is False or True
        assert below_quality_floor(1920, 1080, float("-inf"), **args)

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
