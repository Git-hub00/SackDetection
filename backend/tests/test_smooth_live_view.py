"""SAC-112 — the smooth live view: publish raw frames at mjpeg_fps with the last overlay.

The worker used to write the browser's frame key once per ANALYSED frame, so on a CPU host
where V2 analyses at ~0.1 fps the picture froze between analyses and a browser refresh jumped
to a much later frame. These tests pin the pieces that decouple the DISPLAY rate from the
analysis rate, and — the property that makes the change safe — that none of it can touch a count.

They are deterministic (no real threads, no sleeps): the publish tick is driven by hand, and
the drainer runs under a synchronous spawn.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app.vision.camera_worker import LiveReporter, LiveView
from app.vision.overlay import OverlayInput, OverlayStyle
from app.vision.stream import Frame, RtspSource, Sampler, SourceHealth, _Drainer

# ---- small self-contained fakes -------------------------------------------------------------


class _Clock:
    def now_ts(self) -> float:
        return 0.0


class _ScriptedCapture:
    """A VideoCapture that returns `count` good reads (a fresh frame each), then failure."""

    def __init__(self, count: int, frame: np.ndarray) -> None:
        self._left = count
        self._frame = frame
        self.released = False

    def isOpened(self) -> bool:  # noqa: N802 - OpenCV API name
        return True

    def read(self):  # noqa: ANN201
        if self._left <= 0:
            return False, None
        self._left -= 1
        return True, self._frame.copy()

    def release(self) -> None:
        self.released = True

    def get(self, prop: int) -> float:  # noqa: ARG002
        return 0.0


class _DoneThread:
    def join(self, timeout: float | None = None) -> None:  # noqa: ARG002
        return None

    def is_alive(self) -> bool:
        return False


def _sync_spawn(target):  # noqa: ANN001, ANN202
    """Run the drainer loop to completion inline — the scripted capture ends it."""
    target()
    return _DoneThread()


def _raw(value: int = 0) -> np.ndarray:
    return np.full((32, 48, 3), value, dtype=np.uint8)


def _overlay_with_one_sack(frame: np.ndarray) -> OverlayInput:
    from app.vision.observations import TrackedObject

    return OverlayInput(
        frame=frame,
        ts=0.0,
        sacks=[
            TrackedObject(
                track_id=1, bbox=(6.0, 6.0, 26.0, 26.0), confidence=0.9, class_name="sack", zones={}
            )
        ],
        track_states={1: "CROSSING"},
        net=1,
        loaded=1,
    )


# ---- the compositor: LiveView -------------------------------------------------------------


class TestLiveViewComposesTheFrame:
    def _view(self, published: list, *, clock=None):  # noqa: ANN001, ANN202
        return LiveView(
            publish=published.append,
            overlay_style=OverlayStyle(show_counters=False, show_banners=False),
            mjpeg_fps=10,
            clock=clock,
        )

    def test_before_any_analysis_it_publishes_the_raw_frame_unchanged(self) -> None:
        published: list = []
        view = self._view(published)
        raw = _raw(0)
        view.submit_raw(raw)
        assert view.publish_tick() is True
        # The exact raw array, not a render: a black screen until the first slow analysis is
        # the bug this whole change exists to remove.
        assert published[-1] is raw

    def test_it_redraws_the_latest_overlay_onto_the_raw_frame(self) -> None:
        published: list = []
        view = self._view(published)
        raw = _raw(0)  # all-black, so any drawn box is visible as non-zero pixels
        view.submit_raw(raw)
        view.update_overlay(_overlay_with_one_sack(raw))
        assert view.publish_tick() is True
        out = published[-1]
        assert out.shape == raw.shape
        assert out is not raw  # a copy was drawn on (render copies), the raw is untouched
        assert np.count_nonzero(out) > 0  # the sack box was drawn
        assert np.count_nonzero(raw) == 0  # ...and it did NOT mutate the shared raw frame

    def test_the_newest_raw_frame_wins(self) -> None:
        published: list = []
        view = self._view(published)
        view.submit_raw(_raw(1))
        newest = _raw(2)
        view.submit_raw(newest)
        view.publish_tick()
        assert published[-1] is newest  # bounded staleness: never an older frame

    def test_a_stale_overlay_is_reused_on_new_raw_frames(self) -> None:
        # The heart of the decouple: the overlay updates slowly, the picture keeps moving,
        # and the last boxes trail onto each new raw frame until the next analysis lands.
        published: list = []
        view = self._view(published)
        first = _raw(0)
        view.submit_raw(first)
        view.update_overlay(_overlay_with_one_sack(first))
        view.publish_tick()
        later = _raw(0)
        view.submit_raw(later)  # a NEW raw frame, no new analysis
        view.publish_tick()
        assert np.count_nonzero(published[-1]) > 0  # the old boxes still drawn on the new frame

    def test_it_publishes_every_tick_even_with_no_new_analysis(self) -> None:
        # Decoupling, stated as a count: five ticks with raw frames arriving but ZERO overlay
        # updates still produce five published frames. The old path published once per analysis.
        published: list = []
        view = self._view(published)
        for _ in range(5):
            view.submit_raw(_raw(0))
            view.publish_tick()
        assert len(published) == 5

    def test_nothing_is_published_until_a_frame_arrives(self) -> None:
        published: list = []
        view = self._view(published)
        assert view.publish_tick() is False
        assert published == []

    def test_a_publish_failure_is_swallowed(self) -> None:
        def boom(_image) -> None:  # noqa: ANN001
            raise RuntimeError("redis down")

        view = LiveView(publish=boom, overlay_style=OverlayStyle(), mjpeg_fps=10)
        view.submit_raw(_raw(0))
        assert view.publish_tick() is False  # logged and dropped, never raised

    def test_a_compose_failure_is_swallowed(self) -> None:
        def bad_clock() -> float:
            raise RuntimeError("clock exploded")

        published: list = []
        view = self._view(published, clock=bad_clock)
        raw = _raw(0)
        view.submit_raw(raw)
        view.update_overlay(_overlay_with_one_sack(raw))  # forces the render path, which uses clock
        assert view.publish_tick() is False
        assert published == []

    def test_stop_joins_the_publish_thread(self) -> None:
        joined: list = []
        thread = SimpleNamespace(join=lambda timeout=None: joined.append(timeout))
        view = LiveView(
            publish=lambda _i: None,
            overlay_style=OverlayStyle(),
            mjpeg_fps=10,
            spawn=lambda target: thread,
        )  # noqa: ARG005
        view.start()
        view.stop()
        assert joined  # the tick thread is joined on shutdown

    def test_the_run_loop_ticks_repeatedly_and_stops(self) -> None:
        # Covers the tick-thread cadence loop itself (`_run`), not just `publish_tick`: it must
        # call the tick REPEATEDLY, derive its interval from mjpeg_fps, and use a BOUNDED wait so
        # stop() actually ends it. The stop is driven deterministically after three ticks; the
        # real _run runs in a thread and the join timeout turns a missing wait-timeout into a
        # clean failure (thread still alive) instead of a hang.
        import threading

        view = LiveView(publish=lambda _i: None, overlay_style=OverlayStyle(), mjpeg_fps=500)
        assert view._interval == 1.0 / 500  # the cadence interval is derived from mjpeg_fps
        ticks = {"n": 0}
        real_tick = view.publish_tick

        def counting_tick() -> bool:
            ticks["n"] += 1
            if ticks["n"] >= 3:
                view._stop.set()
            return real_tick()  # exercise the real tick too (no raw yet -> False, harmless)

        view.publish_tick = counting_tick
        thread = threading.Thread(target=view._run)
        thread.start()
        thread.join(timeout=2.0)
        assert not thread.is_alive()  # the loop exited on stop; its wait() is bounded
        assert ticks["n"] == 3  # it ticked repeatedly, not once


# ---- camera-rate raw frames: the drainer hook ---------------------------------------------


class TestTheDrainerFeedsRawFrames:
    def test_every_decoded_frame_reaches_the_hook(self) -> None:
        got: list = []
        drainer = _Drainer(
            _ScriptedCapture(3, _raw(0)), clock=_Clock(), spawn=_sync_spawn, on_raw_frame=got.append
        )
        drainer.start()  # runs to completion under the synchronous spawn
        assert len(got) == 3  # one call per decoded frame, at camera rate

    def test_a_failing_hook_never_stops_draining(self) -> None:
        calls = {"n": 0}

        def angry(_image) -> None:  # noqa: ANN001
            calls["n"] += 1
            raise RuntimeError("live view fell over")

        drainer = _Drainer(
            _ScriptedCapture(3, _raw(0)), clock=_Clock(), spawn=_sync_spawn, on_raw_frame=angry
        )
        drainer.start()
        # Called for all three frames despite raising every time: the drainer's job — keep the
        # analyser supplied — is never sacrificed to a display hiccup.
        assert calls["n"] == 3

    def test_the_live_source_wires_the_hook_through_to_the_drainer(self) -> None:
        got: list = []
        source = RtspSource(
            "rtsp://camera/stream",
            sampler=Sampler(pipeline_fps=12),
            capture_factory=lambda _t: _ScriptedCapture(3, _raw(0)),
            spawn=_sync_spawn,
            clock=_Clock(),
            max_reconnects=0,
            reachable=lambda: False,
        )
        source.on_raw_frame = got.append
        list(source.frames())
        assert len(got) == 3  # RtspSource → _Drainer → on_raw_frame, end to end


# ---- the two writers of one key do not fight: reporter hand-off ----------------------------


class TestTheReporterHandsOffPublishing:
    def _reporter(self, published: list):  # noqa: ANN202
        # Bypass __init__ (it builds a redis client and reads a Camera row); set only what
        # on_frame touches on the publish path.
        import time

        r = LiveReporter.__new__(LiveReporter)
        r._status = "OK"
        r._area_id = None  # _publish_observation returns immediately
        r._suppress_frame_publish = False
        # A beat time in the FUTURE, so `now - last_beat` stays below the interval and the
        # heartbeat branch (which would need a real redis client) is skipped this call.
        r._last_beat = time.time() + 1_000_000.0
        r.observe_rate = lambda ts: None  # rate/banner path is orthogonal to this test
        r._publish_frame = published.append
        return r

    def test_on_frame_publishes_the_key_until_the_handoff(self) -> None:
        published: list = []
        r = self._reporter(published)
        r.on_frame(SimpleNamespace(ts=1.0), "IMG")
        assert published == ["IMG"]

    def test_after_handoff_on_frame_stops_publishing_and_returns_the_publisher(self) -> None:
        published: list = []
        r = self._reporter(published)
        fn = r.take_over_frame_publishing()
        assert fn is r._publish_frame  # the live view reuses the one JPEG/key path
        r.on_frame(SimpleNamespace(ts=2.0), "IMG")
        assert published == []  # suppressed: the live view now owns the frame key


# ---- the pipeline hands the overlay ingredients to on_overlay ------------------------------


class TestThePipelineFeedsOnOverlay:
    def _run_one_frame(self, *, on_frame=None, on_overlay=None):  # noqa: ANN001, ANN202
        from app.vision.calibration_store import calibration_from_stored
        from app.vision.counting_fsm import CountingFsm, FsmParams
        from app.vision.health import CameraHealth
        from app.vision.pipeline import CameraPipeline
        from app.vision.tracker import TrackerBundle

        img = _raw(0)

        class _OneFrameSource:
            health = SourceHealth()

            def frames(self):  # noqa: ANN202
                yield Frame(image=img, ts=1.0, video_ts=0.0, index=0)

        class _NullDetector:
            model_version_name = "test"

            def detect(self, image):  # noqa: ANN001, ANN202, ARG002
                return []

        class _NullSink:
            commits_events = False

            def commit(self, draft):  # noqa: ANN001, ANN202, ARG002
                raise AssertionError("no counts expected in this test")

        pipeline = CameraPipeline(
            camera_id=None,
            session_id=1,
            vehicle_label="Vehicle 1",
            source=_OneFrameSource(),
            detector=_NullDetector(),
            tracker=TrackerBundle(),
            fsm=CountingFsm(FsmParams()),
            calibration=calibration_from_stored(None, 48, 32),
            sink=_NullSink(),
            health=CameraHealth(),
            measure_health=False,
            sampler=Sampler(pipeline_fps=12),
            on_frame=on_frame,
            on_overlay=on_overlay,
        )
        pipeline.run()
        return img

    def test_on_overlay_receives_the_overlay_input_for_the_frame(self) -> None:
        seen: list = []
        img = self._run_one_frame(on_overlay=seen.append)
        assert len(seen) == 1
        overlay = seen[0]
        assert isinstance(overlay, OverlayInput)
        assert overlay.frame is img  # the ingredients carry the RAW frame, to redraw on later

    def test_on_frame_still_fires_unchanged_alongside_on_overlay(self) -> None:
        annotated: list = []
        overlays: list = []
        self._run_one_frame(
            on_frame=lambda obs, image: annotated.append(image),
            on_overlay=overlays.append,
        )
        assert len(annotated) == 1  # the existing analysed-frame path is untouched
        assert len(overlays) == 1  # and the new ingredients path fires beside it
        # The distinction that matters: on_frame gets a RENDERED image, on_overlay gets the
        # INGREDIENTS to render later — not two copies of the same thing.
        assert isinstance(annotated[0], np.ndarray)
        assert isinstance(overlays[0], OverlayInput)


# ---- the off switch --------------------------------------------------------------------------


class TestTheConfigFlag:
    def test_smooth_live_defaults_on(self) -> None:
        from app.core.settings import load_settings

        assert load_settings().stream_out.smooth_live is True

    def test_it_can_be_turned_off(self) -> None:
        from app.core.settings import StreamOutCfg

        cfg = StreamOutCfg(mjpeg_fps=10, jpeg_quality=70, smooth_live=False)
        assert cfg.smooth_live is False


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
