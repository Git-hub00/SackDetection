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

from pathlib import Path

import pytest

from app.vision.health import (
    BANNER_BELOW_FLOOR,
    BANNER_OFFLINE,
    BANNER_POOR_VIEW,
    CameraHealth,
    host_capacity_banner,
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


class TestSeveralSlowCamerasNameTheirSharedCause:
    """SAC-87. `low_rate_banner` says a camera is slow; this says why, when the why is the
    other cameras on the host.

    The figures are the ticket's own, measured on 4 vCPU with no GPU and recorded in
    docs/release-notes.md: one camera at 4.07-5.31 fps; three at 0.93 / 1.00 / 0.93 fps,
    counting 0 sacks over about forty minutes with the per-camera banners up the whole time
    and nothing naming what they had in common. Two cameras after the thread split (f54c440):
    3.43 and 3.27 fps.
    """

    def test_one_camera_has_nothing_to_share(self) -> None:
        """A lone slow camera is SAC-45's sentence and nobody else's fault."""
        assert host_capacity_banner([2.0], 1, 4.0) is None

    def test_three_cameras_at_the_measured_rates_name_the_host(self) -> None:
        said = host_capacity_banner([0.93, 1.00, 0.93], 3, 4.0)
        assert said is not None
        assert said.startswith("3 cameras share this host")
        assert "about 2.9 fps" in said
        assert "need 12 fps (4 each)" in said

    def test_a_host_with_rate_to_spare_says_nothing(self) -> None:
        """Two cameras both clear of the floor: nothing is being divided short."""
        assert host_capacity_banner([5.0, 4.5], 2, 4.0) is None

    def test_the_boundary_is_the_floor_times_the_cameras(self) -> None:
        assert host_capacity_banner([4.0, 4.0], 2, 4.0) is None
        assert host_capacity_banner([4.0, 3.9], 2, 4.0) is not None

    def test_a_second_camera_is_warned_about_the_moment_it_exists(self) -> None:
        """At the add the new camera has no rate yet, so the sum is the first camera's 4.7 —
        the ticket's one-camera figure — against what two need. test_api pins that this
        reaches the response confirming the add, before the second camera's rate has been
        measured."""
        said = host_capacity_banner([4.7], 2, 4.0)
        assert said is not None
        assert "2 cameras share this host" in said
        assert "about 4.7 fps" in said

    def test_an_unmeasured_fleet_is_not_called_slow(self) -> None:
        """No rate from any worker is "not measured", not "0 fps" — the rule
        `test_an_unmeasured_rate_is_not_reported_as_slow` applies to one camera, for the
        whole host."""
        assert host_capacity_banner([], 3, 4.0) is None

    def test_a_zero_floor_turns_it_off(self) -> None:
        assert host_capacity_banner([0.5, 0.5], 2, 0.0) is None

    def test_the_exact_words_for_two_cameras_after_the_thread_split(self) -> None:
        """f54c440's two-camera figures, 3.43 and 3.27 fps, against the shipped floor. Quoted
        in docs/TROUBLESHOOTING.md §3.4 and pinned there by test_troubleshooting_guide.py; word
        for word here as well, so a rewording fails in the module that owns the sentence and
        not only in the guide's."""
        assert host_capacity_banner([3.43, 3.27], 2, 4.0) == (
            "2 cameras share this host — together they are analysed at about 6.7 fps, and "
            "2 cameras need 8 fps (4 each) to count reliably. Run fewer cameras on this host, "
            "or give it more cores or a GPU"
        )

    def test_the_setup_guide_quotes_the_sentence_this_builds(self) -> None:
        """`docs/LOCAL-SETUP.md` §10a quotes this sentence verbatim while retiring the claim
        that nothing named the shared cause. A quoted sentence nobody runs is how a doc goes
        stale in silence, which is what the retirement pattern in that file exists to stop —
        so the quote is compared against what the builder produces from the same two figures
        and the SHIPPED floor, not against a copy of itself.
        """
        import yaml

        repo = Path(__file__).resolve().parents[2]
        doc, config = repo / "docs" / "LOCAL-SETUP.md", repo / "config" / "config.yaml"
        if not doc.exists() or not config.exists():
            pytest.skip(
                "the prose pin needs docs/ and config/ from the whole repository, and is "
                "deliberately not a dependency of the backend suite"
            )
        floor = float(
            yaml.safe_load(config.read_text(encoding="utf-8"))["pipeline"]["min_analysis_fps"]
        )
        said = host_capacity_banner([3.43, 3.27], 2, floor)
        assert said is not None, "3.43 + 3.27 fps no longer falls short of two cameras' floor"
        assert said in doc.read_text(encoding="utf-8"), (
            "docs/LOCAL-SETUP.md §10a no longer quotes the sentence "
            f"host_capacity_banner builds: {said!r}"
        )

    def test_the_sentence_is_about_a_count_and_is_an_input_to_none(self) -> None:
        """SAC-87 is a sack-counting ticket, and this change alters no count.

        The sentence is built in the API response layer from rates the workers had already
        measured, and nothing that produces a count reads it. Pinned by name over the whole
        of `backend/app/`: the counting path must not acquire a dependency on it — a worker
        that skipped frames or narrowed its sampling "because the host is short" would be
        exactly the change to counting this ticket does not make.
        """
        app_dir = Path(__file__).resolve().parents[1] / "app"
        users = sorted(
            path.relative_to(app_dir).as_posix()
            for path in app_dir.rglob("*.py")
            if "host_capacity_banner" in path.read_text(encoding="utf-8")
        )
        assert users == ["api/routers/system.py", "vision/health.py"], (
            f"host_capacity_banner is named in {users}; it belongs in the module that builds "
            "it and the response layer that attaches it, and nowhere that counts"
        )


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
