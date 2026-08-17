"""SAC-44: a live camera must be analysed from the present, not from a growing backlog.

The defect these cover was found on the deployment VM and then reproduced exactly
against a real RTSP server. A generator that reads one frame, yields it, and reads
again only when the consumer returns advances the stream by one frame per unit of
consumer work. Measured: 0.75 s per ONNX inference against a 15 fps camera is 1.3 s
of video per 15.3 s of wall clock, so the analysis falls behind at ~0.9 s per second,
linearly, with no bound —

    t= 14.3s  frames=  20  media=   1.3s  behind=  13.1s
    t= 59.5s  frames=  80  media=   5.3s  behind=  54.2s
    t= 89.5s  frames= 120  media=   7.9s  behind=  81.6s

and then MediaMTX logged ``write queue is full`` and closed the session on an i/o
timeout, so the worker reconnected and began falling behind again. Throughout, the
camera reported OK, frames were arriving, and the count was rising: a wrong answer
with nothing to indicate it. An hour into loading a truck the operator would be shown
a confident total taken from the beginning of the shift, interrupted by gaps.

Sampler shedding looks like the mitigation and is not: it selects which decoded frames
to *process*, while the deficit is in which frames get *read*. Under lag it reported
``shedding: true`` — describing as handled the thing it cannot touch.

The unit tests below pin the semantics; ``TestAgainstARealRtspServer`` is the one that
would have caught the original defect, because the fault was in the interaction with a
real server's bounded queue and no test of our own objects could show it.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from app.core.timebase import FakeClock, SystemClock
from app.vision.stream import RtspSource, Sampler, _Drainer

FRAME = np.zeros((4, 4, 3), dtype=np.uint8)


class CountingCapture:
    """A camera that keeps producing whether or not anybody is reading."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.reads = 0
        self.released = False

    def isOpened(self) -> bool:  # noqa: N802 — OpenCV API name
        return True

    def read(self):
        if self.reads >= self.total:
            return False, None
        self.reads += 1
        return True, FRAME.copy()

    def release(self) -> None:
        self.released = True

    def get(self, prop: int) -> float:
        return 0.0


class TestTheDrainerKeepsReading:
    def test_it_reads_past_a_frame_the_consumer_has_not_taken(self) -> None:
        capture = CountingCapture(50)
        drainer = _Drainer(capture, clock=SystemClock())
        drainer.start()
        deadline = time.monotonic() + 5.0
        while capture.reads < 50 and time.monotonic() < deadline:
            time.sleep(0.01)
        drainer.stop()
        # The consumer took nothing at all, and the stream still ran to the end.
        assert capture.reads == 50

    def test_it_hands_over_the_newest_frame_and_counts_what_it_skipped(self) -> None:
        capture = CountingCapture(30)
        drainer = _Drainer(capture, clock=SystemClock())
        drainer.start()
        deadline = time.monotonic() + 5.0
        while capture.reads < 30 and time.monotonic() < deadline:
            time.sleep(0.01)
        taken = drainer.take(1.0)
        drainer.stop()
        assert taken is not None
        # 30 read, one held for the consumer, so 29 were overwritten — and that
        # number is the honest measure of what the hardware could not keep up with.
        assert drainer.skipped == 29

    def test_a_read_failure_is_reported_rather_than_looping(self) -> None:
        drainer = _Drainer(CountingCapture(0), clock=SystemClock())
        drainer.start()
        deadline = time.monotonic() + 5.0
        while not drainer.failed and time.monotonic() < deadline:
            time.sleep(0.01)
        assert drainer.failed is True
        assert drainer.take(0.1) is None
        drainer.stop()

    def test_a_capture_that_raises_is_a_failure_not_a_crashed_worker(self) -> None:
        class Exploding(CountingCapture):
            def read(self):
                raise RuntimeError("decoder went away")

        drainer = _Drainer(Exploding(1), clock=SystemClock())
        drainer.start()
        deadline = time.monotonic() + 5.0
        while not drainer.failed and time.monotonic() < deadline:
            time.sleep(0.01)
        drainer.stop()
        assert drainer.failed is True

    def test_stopping_reports_whether_the_thread_actually_ended(self) -> None:
        """``close()`` releases the capture, and OpenCV does not survive a release
        under a concurrent ``read()``. So ``stop()`` has to say whether it is safe."""
        blocked = threading.Event()

        class Wedged(CountingCapture):
            def read(self):
                blocked.set()
                time.sleep(30)  # never returns within the join window
                return False, None

        drainer = _Drainer(Wedged(1), clock=SystemClock())
        drainer._join_timeout_s = 0.2
        drainer.start()
        assert blocked.wait(5.0)
        joined, thread = drainer.stop()
        assert joined is False
        assert thread is not None and thread.is_alive()


class TestTheSourceStaysInThePresent:
    def test_a_slow_consumer_gets_recent_frames_not_the_backlog(self) -> None:
        """The regression proper: a producer far faster than the consumer.

        Before SAC-44 the consumer received frames 1, 2, 3 … in arrival order however
        far behind it fell. It must now receive late ones.
        """
        capture = CountingCapture(400)
        source = RtspSource(
            "rtsp://cam/1",
            sampler=Sampler(pipeline_fps=1000),  # never the limiting factor here
            clock=SystemClock(),
            capture_factory=lambda _: capture,
            reachable=lambda: False,
            sleep=lambda _: None,
            max_reconnects=0,
        )
        seen = 0
        for _ in source.frames():
            seen += 1
            time.sleep(0.02)  # stand in for inference
            if seen == 5:
                break
        source.close()
        # Five frames analysed, but the stream is far past frame five: the reader was
        # never gated on the consumer. The old loop could not have read more than six.
        assert capture.reads > 20, f"the drainer only advanced to frame {capture.reads}"
        assert source.health.skipped_while_busy + seen <= capture.reads

    def test_frames_skipped_while_busy_are_reported_separately_from_sampling(self) -> None:
        """Two different facts. ``dropped_frames`` is "we asked for fewer"; this is
        "the hardware could not keep up". One is a setting, the other is a warning."""
        capture = CountingCapture(200)
        source = RtspSource(
            "rtsp://cam/1",
            sampler=Sampler(pipeline_fps=1000),
            clock=SystemClock(),
            capture_factory=lambda _: capture,
            reachable=lambda: False,
            sleep=lambda _: None,
            max_reconnects=0,
        )
        for index, _ in enumerate(source.frames()):
            time.sleep(0.02)
            if index == 3:
                break
        source.close()
        assert source.health.skipped_while_busy > 0
        assert source.health.dropped_frames == 0

    def test_a_stalled_camera_reconnects_instead_of_hanging(self) -> None:
        """A camera that stops sending mid-stream must not hold the worker for ever.

        The old loop sat inside ``read()`` for as long as FFmpeg felt like waiting, so
        a phone that went quiet without closing its connection produced no frames, no
        reconnect and no OFFLINE — the worker simply stopped, alive and idle.
        """
        stalled = threading.Event()

        class Silent(CountingCapture):
            def read(self):
                stalled.set()
                time.sleep(0.4)  # returns eventually, but long after the read timeout
                return False, None

        clock = FakeClock(0.0)
        source = RtspSource(
            "rtsp://quiet/1",
            sampler=Sampler(pipeline_fps=12),
            offline_after_s=1.0,
            clock=clock,
            capture_factory=lambda _: Silent(1),
            reachable=lambda: False,
            sleep=lambda seconds: clock.advance(seconds),
            max_reconnects=2,
            read_timeout_s=0.05,  # stop waiting for the drainer almost at once
        )
        started = time.monotonic()
        frames = list(source.frames())
        elapsed = time.monotonic() - started

        assert stalled.is_set(), "the capture was never read"
        assert frames == []
        assert source.health.reconnect_attempts >= 1
        # The guarantee is a bound, not a duration: three attempts at a 0.05 s read
        # timeout must not take anything like FFmpeg's own default wait.
        assert elapsed < 10.0, f"a stalled camera held the reader for {elapsed:.1f}s"
        # The backoff sleeps moved the fake clock past the offline threshold.
        assert source.health.offline is True

    def test_the_capture_is_not_released_while_the_drainer_might_be_reading(self) -> None:
        released_while_alive: list[bool] = []
        blocked = threading.Event()

        class Wedged(CountingCapture):
            def read(self):
                blocked.set()
                time.sleep(30)
                return False, None

            def release(self) -> None:
                released_while_alive.append(True)

        source = RtspSource(
            "rtsp://wedged/1",
            sampler=Sampler(pipeline_fps=12),
            clock=FakeClock(0.0),
            capture_factory=lambda _: Wedged(1),
            reachable=lambda: False,
            sleep=lambda _: None,
            max_reconnects=0,
            read_timeout_s=0.05,
        )
        with _short_join():
            assert list(source.frames()) == []
        assert released_while_alive == [], "released a capture a live thread was reading"


class _short_join:  # noqa: N801 — a context manager used as a statement reads better
    """Shrink the drainer join window so the wedged-thread cases stay quick."""

    def __enter__(self) -> None:
        self._was = _Drainer._join_timeout_s
        _Drainer._join_timeout_s = 0.2

    def __exit__(self, *exc: object) -> None:
        _Drainer._join_timeout_s = self._was


# ---------------------------------------------------------------------------
# The test that would actually have caught it.
# ---------------------------------------------------------------------------

RTSP_PORT = 18999


def _mediamtx() -> str | None:
    """Where to find an RTSP server, without committing a 30 MB binary.

    ``MEDIAMTX_BIN`` first so CI can point at whatever it downloaded, then PATH, then
    the untracked ``ops/bin`` a developer running ``ops/get-mediamtx.sh`` ends up with.
    """
    from_env = os.environ.get("MEDIAMTX_BIN")
    if from_env and Path(from_env).exists():
        return from_env
    on_path = shutil.which("mediamtx")
    if on_path:
        return on_path
    local = Path(__file__).resolve().parents[2] / "ops" / "bin" / "mediamtx"
    return str(local) if local.exists() else None


def _free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


@pytest.fixture(scope="module")
def live_rtsp_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A real RTSP server with a real H264 publisher, or skip.

    Every object in this module can be satisfied by a fake capture, and the original
    defect still shipped: it lived in the interaction between our read cadence and a
    real server's bounded per-reader queue. Only a real server shows that.
    """
    binary = _mediamtx()
    if binary is None:
        pytest.skip("no mediamtx binary (set MEDIAMTX_BIN or run ops/get-mediamtx.sh)")
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not available")
    if not _free(RTSP_PORT):
        pytest.skip(f"port {RTSP_PORT} already in use")

    work = tmp_path_factory.mktemp("mtx")
    config = work / "mtx.yml"
    config.write_text(
        f"logLevel: warn\nrtsp: yes\nrtspAddress: :{RTSP_PORT}\nprotocols: [tcp]\n"
        "rtmp: no\nhls: no\nwebrtc: no\nsrt: no\napi: no\npaths:\n  live:\n"
    )
    server = subprocess.Popen(  # noqa: S603 — fixed argv, no shell
        [binary, str(config)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"rtsp://127.0.0.1:{RTSP_PORT}/live"
    publisher = None
    try:
        deadline = time.monotonic() + 10
        while _free(RTSP_PORT) and time.monotonic() < deadline:
            time.sleep(0.1)
        publisher = subprocess.Popen(  # noqa: S603 — fixed argv, no shell
            [
                "ffmpeg",
                "-nostdin",
                "-re",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=640x360:rate=15",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-g",
                "30",
                "-b:v",
                "800k",
                "-an",
                "-f",
                "rtsp",
                "-rtsp_transport",
                "tcp",
                url,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(4)  # let the publisher establish before anybody reads
        yield url
    finally:
        for process in (publisher, server):
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


@pytest.mark.slow
class TestAgainstARealRtspServer:
    def test_the_stream_is_consumed_in_real_time_under_a_slow_consumer(
        self, live_rtsp_url: str
    ) -> None:
        """The whole stream must be read as fast as the camera produces it.

        Frames read per second of wall clock IS how far behind the analysis is: a
        15 fps camera fully drained means media time tracks the clock, and anything
        much less means a backlog growing at the difference. Before the fix the reader
        advanced one frame per consumer turn — 15 frames over 9.5 s, about 1.6 fps
        against a 15 fps source, hence the ~0.9 s of lag accumulated per second.

        Deliberately not measured with ``CAP_PROP_POS_MSEC``: the property reports
        the position of whatever the *drainer* last decoded, not of the frame the
        consumer was handed, so reading it here compares two different frames and
        returns nonsense (it produced a negative duration on the first attempt).
        """
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
        source = RtspSource(
            live_rtsp_url,
            sampler=Sampler(pipeline_fps=1000),  # never the limiting factor here
            max_reconnects=0,
            read_timeout_s=10.0,
        )
        started = time.monotonic()
        analysed = 0
        try:
            for _ in source.frames():
                analysed += 1
                time.sleep(0.4)  # a slow consumer, as on the CPU-only VM
                if analysed >= 15:
                    break
        finally:
            source.close()

        wall = time.monotonic() - started
        drained = analysed + source.health.skipped_while_busy
        rate = drained / wall
        assert analysed == 15, "the live server did not deliver enough frames"
        # 8 fps against a 15 fps source: loose enough for a shared machine, an order
        # of magnitude clear of the ~1.6 fps the defect produced.
        assert rate > 8.0, (
            f"drained {drained} frames in {wall:.1f}s ({rate:.1f} fps) from a 15 fps "
            f"camera: the reader is falling behind and the backlog is growing"
        )
        # It kept up by skipping, and says how much rather than absorbing it.
        assert source.health.skipped_while_busy > 0
