"""SAC-45: a count taken at an unusable frame rate must say so.

Measured on the deployment VM: YOLOv5m at 640x640 on four shared vCPUs takes
0.75-0.82 s per frame, so a 15 fps phone was analysed at about 2 fps. The FSM's dwell
windows are in seconds — a 1.5 s confirm window at 2 fps is three looks at a sack that
is falling through it — so the tracker loses identity between frames and the count
drifts down.

Nothing in the product said any of this. The camera reported OK, its probe reported
15 fps, frames arrived, the count rose. The only trace was ``"shedding": true`` in a
worker log, and shedding is not even the right description: it selects which decoded
frames to process while the deficit was in which frames got read (SAC-44).

So the rate is measured, stored, shown on the camera, and burned into the video — the
video being what somebody actually watches while a truck is loading.
"""

from __future__ import annotations

import pytest

from app.vision.health import (
    BANNER_BELOW_FLOOR,
    BANNER_OFFLINE,
    BANNER_POOR_VIEW,
    CameraHealth,
    low_rate_banner,
)


class TestTheWarningText:
    def test_it_states_the_rate_and_what_it_means_for_a_sack(self) -> None:
        """A bare "2.1 fps" reads as a detail. Looks-per-sack reads as a problem."""
        message = low_rate_banner(2.1, 4.0, 1.5)
        assert "2.1 fps" in message
        assert "3 looks" in message
        assert "counts may be low" in message
        assert "needs 4 fps" in message

    def test_a_single_look_is_not_pluralised(self) -> None:
        assert "only 1 look per sack" in low_rate_banner(0.6, 4.0, 1.5)

    def test_the_dwell_window_drives_the_count_of_looks(self) -> None:
        """The number is derived from the FSM's own confirm window, so retuning the
        window keeps the message true instead of quietly making it wrong."""
        assert "6 looks" in low_rate_banner(4.0, 8.0, 1.5)
        assert "12 looks" in low_rate_banner(4.0, 8.0, 3.0)


class TestTheWarningReachesTheVideo:
    def test_the_message_is_burned_in_alongside_the_other_banners(self) -> None:
        health = CameraHealth()
        health.status = "OK"
        health.low_rate_message = low_rate_banner(2.0, 4.0, 1.5)
        assert health.banners() == [health.low_rate_message]

    def test_it_does_not_displace_an_outage(self) -> None:
        """Both facts at once: a camera can be down AND have been slow. Dropping either
        would let an operator conclude the other was the whole story."""
        health = CameraHealth()
        health.status = "OFFLINE"
        health.low_rate_message = low_rate_banner(2.0, 4.0, 1.5)
        assert health.banners() == [BANNER_OFFLINE, health.low_rate_message]

    def test_a_healthy_rate_adds_nothing(self) -> None:
        health = CameraHealth()
        health.status = "OK"
        assert health.banners() == []

    def test_the_overlay_draws_it_as_a_warning_not_an_outage(self) -> None:
        """Red is reserved for an outage. Drawing every banner red made "the camera is
        gone" indistinguishable from "accuracy is affected", which is the whole point
        of having two colours."""
        from app.vision.overlay import COLOR_CRITICAL, COLOR_PENDING, banner_color

        assert banner_color(low_rate_banner(2.0, 4.0, 1.5)) == COLOR_PENDING
        assert banner_color(BANNER_POOR_VIEW) == COLOR_PENDING
        assert banner_color(BANNER_BELOW_FLOOR) == COLOR_PENDING
        assert banner_color(BANNER_OFFLINE) == COLOR_CRITICAL


class TestMeasuringTheRate:
    """The rolling measurement in the live worker.

    Driven through the real ``LiveReporter`` method rather than a reimplementation of
    the arithmetic, because a test that recomputes the average proves only that two
    copies of a formula agree.
    """

    @staticmethod
    def _reporter(min_fps: float = 4.0):  # noqa: ANN205
        from app.core.settings import load_settings
        from app.vision.camera_worker import LiveReporter
        from app.vision.health import CameraHealth

        settings = load_settings()
        settings = settings.model_copy(
            update={
                "pipeline": settings.pipeline.model_copy(update={"min_analysis_fps": min_fps}),
            }
        )

        written: list[float] = []
        health = CameraHealth()

        class Reporter(LiveReporter):
            def __init__(self) -> None:  # noqa: D107
                self._factory = None
                self._redis = None
                self._camera_id = 1
                self._area_id = 1
                self._quality = 80
                self._last_beat = 0.0
                self._status = "OK"
                from collections import deque

                self._frame_times = deque(maxlen=30)
                self._reported_fps = None
                self._min_fps = settings.pipeline.min_analysis_fps
                self._dwell_s = settings.fsm.t_confirm_in_s
                self._health = health

            def _write_rate(self, fps: float) -> None:
                written.append(fps)

        return Reporter(), health, written

    def test_one_frame_reports_nothing(self) -> None:
        """A rate needs two timestamps. Reporting 0 fps from the first frame would put
        the loudest possible warning on every camera at every start-up."""
        reporter, health, written = self._reporter()
        reporter.observe_rate(100.0)
        assert written == []
        assert health.low_rate_message == ""

    def test_a_slow_camera_is_measured_and_warned_about(self) -> None:
        reporter, health, written = self._reporter()
        for index in range(10):
            reporter.observe_rate(100.0 + index * 0.5)  # 2 fps, the VM's real rate
        assert written, "a rate this low was never reported"
        assert written[-1] == pytest.approx(2.0, abs=0.01)
        assert "2.0 fps" in health.low_rate_message

    def test_a_healthy_camera_is_measured_and_left_alone(self) -> None:
        reporter, health, written = self._reporter()
        for index in range(20):
            reporter.observe_rate(100.0 + index / 12.0)  # the configured 12 fps
        assert written[-1] == pytest.approx(12.0, abs=0.1)
        assert health.low_rate_message == ""

    def test_recovering_clears_the_warning(self) -> None:
        """Left set, the video carries "counts may be low" over a camera that is now
        running at full rate — and an operator who has seen a false warning stops
        believing the true one."""
        reporter, health, written = self._reporter()
        for index in range(10):
            reporter.observe_rate(100.0 + index * 0.5)
        assert health.low_rate_message != ""
        # 30 frames at the healthy rate flush the window completely.
        base = reporter._frame_times[-1]  # noqa: SLF001
        for index in range(1, 31):
            reporter.observe_rate(base + index / 12.0)
        assert health.low_rate_message == "", "the warning outlived the condition"

    def test_a_negligible_change_is_not_written_again(self) -> None:
        """Each write is a database round trip and a websocket publish per camera. The
        difference between 2.10 and 2.13 fps is not news."""
        reporter, _health, written = self._reporter()
        for index in range(30):
            reporter.observe_rate(100.0 + index * 0.5)
        assert len(written) <= 3, f"{len(written)} writes for a steady rate"

    def test_repeated_timestamps_cannot_divide_by_zero(self) -> None:
        """A clock that does not advance between frames is a stalled source, not a
        reason to crash the only process that counts."""
        reporter, _health, written = self._reporter()
        for _ in range(5):
            reporter.observe_rate(100.0)
        assert written == []

    def test_a_zero_floor_turns_the_warning_off(self) -> None:
        """An operator who has decided to accept a slow host can silence it, and that
        decision is a config value rather than a code change."""
        reporter, health, _written = self._reporter(min_fps=0.0)
        for index in range(10):
            reporter.observe_rate(100.0 + index * 0.5)
        assert health.low_rate_message == ""
