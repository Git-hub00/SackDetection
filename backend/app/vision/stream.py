"""Frame sources — RTSP and file decode with sampling (TDD §7 steps 1–2).

Two implementations behind one protocol:
- ``RtspSource``: live camera, FFmpeg/OpenCV over TCP, reconnect with
  exponential backoff 2→60 s, OFFLINE signalled after ``offline_after_s``
  without a decodable frame (FS-104 input). Also carries an Android phone
  running IP Webcam, whose picture arrives as HTTP MJPEG rather than RTSP —
  see ``is_mjpeg_url`` for why that is a widened allow-list and not an open one,
  and ``app.vision.sources`` for how the endpoint is chosen (FS-101).
- ``FileSource``: recorded file at max decode speed for uploads and catch-up.

Both sample to ``pipeline_fps`` and never let a backlog grow unbounded: when
processing falls behind by more than ``max_backlog_s`` the sampler sheds to
``shed_fps`` and reports it, so the pipeline degrades visibly instead of
silently queueing (FSD §13 error matrix).

Frames carry BOTH times: ``ts`` is the system clock (the only ordering time
base, FR-704/DR-104) and ``video_ts`` is the stream/file-relative position
used for upload results and catch-up gap windows.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

import numpy as np
import structlog

from app.core.timebase import Clock, SystemClock
from app.vision.urlsafe import redacted

log = structlog.get_logger("stream")

RECONNECT_START_S = 2.0
RECONNECT_MAX_S = 60.0
#: Socket read timeout for a live capture. Bounds how long a camera that goes quiet
#: mid-stream can hold the reader before it becomes an ordinary read failure and the
#: reconnect path runs (SAC-44).
READ_TIMEOUT_S = 10.0
#: How often to look again when the server answers but nothing is publishing yet
#: (SAC-47). This is the delay between an operator starting their camera and the
#: dashboard showing it, so it is short on purpose.
IDLE_POLL_S = 3.0
#: Budget for the TCP reachability probe that tells those two cases apart.
PROBE_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class Frame:
    image: np.ndarray
    ts: float  # system clock at decode
    video_ts: float  # seconds from stream/file start
    index: int


@dataclass
class SourceHealth:
    """What the source knows about itself; consumed by health.py (FS-104)."""

    offline: bool = False
    offline_since: float | None = None
    reconnect_attempts: int = 0
    last_frame_ts: float | None = None
    shedding: bool = False
    shedding_since: float | None = None
    dropped_frames: int = 0
    #: Frames the drainer decoded and discarded because the consumer was still busy
    #: with an earlier one (SAC-44). Separate from ``dropped_frames``, which is the
    #: sampler deliberately thinning to its target rate: one is "the hardware cannot
    #: keep up", the other is "we asked for fewer". Merging them would make an
    #: overloaded camera indistinguishable from a correctly configured one.
    skipped_while_busy: int = 0
    #: The server answers but nothing is publishing yet — a phone that has not started
    #: broadcasting, or has been switched off (SAC-47). Distinct from ``offline``,
    #: which covers "we cannot reach it at all": one is waiting for the operator, the
    #: other needs somebody to go and look at the network.
    waiting_for_publisher: bool = False


class FrameSource(Protocol):
    health: SourceHealth

    def frames(self) -> Iterator[Frame]: ...
    def close(self) -> None: ...


class Sampler:
    """Decides which decoded frames to process (TDD §7 step 2).

    Keeps a target interval of 1/pipeline_fps. If the consumer's reported lag
    exceeds ``max_backlog_s`` the target drops to ``shed_fps`` until lag
    recovers; ``shedding`` is exposed so a sustained shed can raise SYSTEM.

    ``may_shed=False`` turns that off, and offline sources must use it. Shedding
    trades accuracy for keeping up with real time, which is the only option on a
    live stream — you cannot ask a camera to wait. A recorded file *can* wait: the
    cost of running slower is wall-clock, not counts. Left on, an upload analysed
    on any host slower than real time accumulates lag that never drains (media time
    advances at 25 fps while the CPU manages less), latches into a permanent shed,
    silently analyses a third fewer frames, and reports COMPLETED. NFR-105's "live
    always wins" is served by the PREEMPTED yield, which stops an upload outright —
    not by quietly degrading its answer.
    """

    def __init__(
        self,
        pipeline_fps: int,
        *,
        shed_fps: int = 8,
        max_backlog_s: float = 3.0,
        recover_backlog_s: float | None = None,
        sustained_shed_s: float = 60.0,
        health: SourceHealth | None = None,
        may_shed: bool = True,
    ) -> None:
        self.pipeline_fps = pipeline_fps
        self.may_shed = may_shed
        self.shed_fps = shed_fps
        self.max_backlog_s = max_backlog_s
        # Hysteresis: shedding starts above max_backlog_s but only stops below
        # a lower mark, so lag oscillating around the threshold cannot flap the
        # sampling rate every frame.
        self.recover_backlog_s = (
            recover_backlog_s if recover_backlog_s is not None else max_backlog_s * 0.5
        )
        self.health = health
        # FSD §13: SYSTEM alert if sustained > 60 s. A constructor argument, not a
        # hard-coded constant: config.pipeline.sustained_shed_s is the named key
        # validation retunes, and a literal here would make that key inert.
        self.sustained_shed_s = sustained_shed_s
        self._next_due: float | None = None
        self.shedding = False
        self._shedding_since: float | None = None
        self._sustained_reported = False

    def interval(self) -> float:
        return 1.0 / (self.shed_fps if self.shedding else self.pipeline_fps)

    def observe_lag(self, lag_s: float, *, ts: float) -> str | None:
        """Feed the consumer's lag; returns a SYSTEM message when shedding has
        been sustained past ``sustained_shed_s`` (FSD §13 inference-overload
        row). The shed itself is a mitigation; the message is the only way an
        operator learns the counts are being taken at a reduced rate.
        """
        was_shedding = self.shedding
        if not self.may_shed:
            # An offline run reports its lag — health and progress still want it —
            # and simply takes longer instead of dropping frames.
            self.shedding = False
        elif self.shedding:
            self.shedding = lag_s > self.recover_backlog_s
        else:
            self.shedding = lag_s > self.max_backlog_s

        if self.shedding and not was_shedding:
            self._shedding_since = ts
            self._sustained_reported = False
            if self.health is not None:
                self.health.shedding = True
                self.health.shedding_since = ts
            log.warning("sampler_shedding", lag_s=round(lag_s, 3), shed_fps=self.shed_fps)
        elif was_shedding and not self.shedding:
            self._shedding_since = None
            self._sustained_reported = False
            if self.health is not None:
                self.health.shedding = False
                self.health.shedding_since = None
            log.info("sampler_recovered", lag_s=round(lag_s, 3), fps=self.pipeline_fps)

        if (
            self.shedding
            and not self._sustained_reported
            and self._shedding_since is not None
            and (ts - self._shedding_since) > self.sustained_shed_s
        ):
            self._sustained_reported = True
            message = (
                f"Frame backlog sustained for over {self.sustained_shed_s:.0f} s — "
                f"sampling reduced to {self.shed_fps} fps"
            )
            log.error("sampler_shedding_sustained", message=message)
            return message
        return None

    def should_emit(self, video_ts: float) -> bool:
        """Emit against a due-time schedule, not against the last emitted frame.

        Comparing to the last emitted frame quantizes the output down to the
        input's frame boundaries (30 fps → 12 fps would actually yield 10),
        which would silently starve the counting engine of frames.
        """
        interval = self.interval()
        if self._next_due is None:
            self._next_due = video_ts + interval
            return True
        if video_ts < self._next_due - 1e-9:
            return False
        self._next_due += interval
        if self._next_due <= video_ts:
            # Fell behind (long stall or a shed-rate change): resynchronize
            # instead of emitting a burst to catch up.
            self._next_due = video_ts + interval
        return True


def backoff_delay(
    attempt: int, *, start_s: float = RECONNECT_START_S, max_s: float = RECONNECT_MAX_S
) -> float:
    """2 s, 4, 8, 16, 32, 60, 60… (FSD §13 error matrix); bounds configurable."""
    return min(start_s * (2 ** max(0, attempt - 1)), max_s)


class _CaptureBase:
    """Shared decode loop over an OpenCV VideoCapture-like object."""

    def __init__(
        self,
        *,
        sampler: Sampler,
        clock: Clock | None = None,
        capture_factory: Any = None,
    ) -> None:
        self.sampler = sampler
        self.clock = clock or SystemClock()
        self.health = SourceHealth()
        self._capture_factory = capture_factory
        self._capture: Any = None
        self._index = 0

    #: RTSP transport for this source; None means the module default (tcp).
    rtsp_transport: str | None = None

    def _open(self) -> Any:
        if self._capture_factory is not None:
            return self._capture_factory(self._target())
        return open_capture(self._target(), transport=self.rtsp_transport)

    def _target(self) -> str:
        raise NotImplementedError

    def close(self) -> None:
        if self._capture is not None:
            self._capture.release()
            self._capture = None


class FileSource(_CaptureBase):
    """Recorded file, decoded as fast as possible (uploads, catch-up)."""

    def __init__(
        self,
        path: str,
        *,
        sampler: Sampler,
        nominal_fps: float | None = None,
        clock: Clock | None = None,
        capture_factory: Any = None,
    ) -> None:
        super().__init__(sampler=sampler, clock=clock, capture_factory=capture_factory)
        self.path = path
        self._nominal_fps = nominal_fps
        #: Frames READ from the file so far, whether or not the sampler chose to analyse
        #: them. Exposed because it is the only honest numerator for "how far through
        #: this file are we": the file's frame count is the denominator a progress bar
        #: has, and the count of ANALYSED frames is in different units — the sampler
        #: thins a 25 fps file to the pipeline's 12, so an upload that had read every
        #: frame of the product owner's own mill video reported 48% and stopped there,
        #: with an ETA twice as long as the work remaining. A bar that stops at 48% on a
        #: finished job is the same dishonesty as a count of zero with no reason beside
        #: it, in a smaller place.
        self.frames_decoded = 0

    def _target(self) -> str:
        return self.path

    @property
    def nominal_fps(self) -> float:
        if self._nominal_fps:
            return self._nominal_fps
        if self._capture is None:
            return 0.0
        import cv2

        return float(self._capture.get(cv2.CAP_PROP_FPS) or 0.0)

    def frames(self) -> Iterator[Frame]:
        self._capture = self._open()
        if not self._capture.isOpened():
            self.close()
            raise OSError(f"cannot open video file: {self.path}")
        fps = self.nominal_fps or float(self.sampler.pipeline_fps)
        decoded = 0
        self.frames_decoded = 0
        try:
            while True:
                ok, image = self._capture.read()
                if not ok:
                    break
                video_ts = decoded / fps
                decoded += 1
                self.frames_decoded = decoded
                if not self.sampler.should_emit(video_ts):
                    self.health.dropped_frames += 1
                    continue
                ts = self.clock.now_ts()
                self.health.last_frame_ts = ts
                yield Frame(image=image, ts=ts, video_ts=video_ts, index=self._index)
                self._index += 1
        finally:
            # Release even when the consumer abandons the generator or raises;
            # otherwise every cancelled upload leaks a decoder handle.
            self.close()


ALLOWED_STREAM_SCHEMES = frozenset({"rtsp", "rtsps"})

#: How RTSP media is carried. `auto` leaves FFmpeg to negotiate, which is what this
#: code did implicitly and which means **UDP**.
RTSP_TRANSPORTS = frozenset({"tcp", "udp", "auto"})
DEFAULT_RTSP_TRANSPORT = "tcp"

#: The IP Webcam endpoints (SAC-68, FS-101). The app serves several endpoints on one
#: port and **they differ between builds**, so which one exists is probed by
#: `app.vision.sources` rather than guessed — a hard-coded guess fails as a blank
#: screen (`ops/usb-to-cloud.md`). `/video` is the MJPEG stream every build serves;
#: `/videofeed` is what older builds call it.
IPWEBCAM_MJPEG_PATHS = ("/video", "/videofeed")
#: Served only when RTSP is switched on in the app, which is why it is the last resort.
IPWEBCAM_RTSP_PATH = "/h264_ulaw.sdp"
ALLOWED_MJPEG_SCHEMES = frozenset({"http", "https"})

#: Where the reachability probe connects when the URL carries no port. An IP Webcam URL
#: always carries one, so this is correctness rather than a code path anything relies on
#: — but a wrong default here would report a phone as OFFLINE (FS-104) for a reason that
#: is not true, which is the mistake SAC-48 exists to prevent.
_DEFAULT_PORTS = {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}


def is_mjpeg_url(url: str) -> bool:
    """Is this one of IP Webcam's MJPEG endpoints, and nothing else?

    The live source's scheme allow-list is defence in depth for threat-model surface 4:
    the operator-supplied URL is the one untrusted string that reaches a decoder, and it
    is what keeps a `file://` or a cloud metadata address out of FFmpeg. A phone's
    picture arrives over HTTP, so that list has to widen — but it widens by **exactly
    two paths on two schemes**, not by a scheme. `http://169.254.169.254/latest/meta-data/`
    stays refused, and so does every other http URL that is not the shape this product
    puts in the box: the resolver in `app.vision.sources` can only ever produce these
    two, so matching them is not a coincidence to be kept in step by hand.
    """
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ALLOWED_MJPEG_SCHEMES:
        return False
    return parsed.path.rstrip("/").lower() in IPWEBCAM_MJPEG_PATHS


def open_capture(
    target: str, *, timeout_s: float | None = None, transport: str | None = None
) -> Any:
    """The one place a decoder is opened, so every caller opens it the same way.

    **Why the transport is pinned.** FFmpeg negotiates RTSP over UDP unless told
    otherwise, and UDP RTP is the case that fails between containers: the RTP ports
    are negotiated dynamically and arrive at a different place from the RTSP control
    connection. The symptom is not an error — the stream *opens* and then yields no
    decodable frame, which `probe_stream` reports as exactly that, and which reads to
    an operator as "the camera is broken" rather than "the transport is wrong". TCP
    interleaves the media on the control connection, so there is nothing extra to
    route. Every IP camera and every RTSP server this could point at supports it.

    Configurable (`pipeline.rtsp_transport`) because a camera that only speaks UDP
    would be broken by the opposite mistake, and an operator must be able to fix that
    without waiting for a release.

    **Non-RTSP targets are opened exactly as before** — a local file needs none of
    this, and routing the whole upload path through a changed constructor to fix a
    live-stream problem would be trading a known bug for an unknown one.

    **HTTP MJPEG** (an IP Webcam phone) gets the timeout when one is asked for and
    nothing else: `rtsp_transport` means nothing over HTTP, and the environment variable
    that carries it is process-global. Measured against a local server, FFmpeg does
    honour `CAP_PROP_OPEN_TIMEOUT_MSEC` here — a listener that accepts the connection
    and then never answers is abandoned after the timeout instead of holding the caller
    (see `tests/test_camera_sources.py`), which is what stops a sleeping phone hanging a
    worker. Without a timeout the call is byte-for-byte the one that was made before.
    """
    import cv2

    scheme = urlsplit(target).scheme.lower()
    if scheme in ALLOWED_MJPEG_SCHEMES:
        if timeout_s is None:
            return cv2.VideoCapture(target)
        return _timed_capture(target, timeout_s)
    if scheme not in ALLOWED_STREAM_SCHEMES:
        return cv2.VideoCapture(target)

    chosen = transport or DEFAULT_RTSP_TRANSPORT
    if chosen not in RTSP_TRANSPORTS:
        raise ValueError(f"rtsp_transport must be one of {sorted(RTSP_TRANSPORTS)}, got {chosen!r}")
    if chosen != "auto":
        # FFmpeg reads this from the process environment when the capture is
        # CONSTRUCTED; there is no per-capture API for it, so it has to be set here
        # rather than passed as a property afterwards.
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = f"rtsp_transport;{chosen}"

    if timeout_s is None:
        return cv2.VideoCapture(target, cv2.CAP_FFMPEG)
    return _timed_capture(target, timeout_s)


def _timed_capture(target: str, timeout_s: float) -> Any:
    """An FFmpeg capture with both timeouts set, for RTSP and HTTP alike."""
    import cv2

    # int(0.0005 * 1000) is 0, and 0 means "no timeout" to FFmpeg — the opposite of
    # what the caller asked for.
    milliseconds = max(1, int(timeout_s * 1000))
    return cv2.VideoCapture(
        target,
        cv2.CAP_FFMPEG,
        [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
            milliseconds,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC,
            milliseconds,
        ],
    )


def _mask(url: str) -> str:
    """Strip credentials from a stream URL before it reaches a log line.

    Delegates. This used to be a third implementation of the same redaction, and it carried
    both of the bugs the other two had already been fixed for (SAC-96's review found it):

    * it read `parsed.port`, which RAISES for a port that is not a number. Measured:
      `_mask('rtsp://admin:s3cretpw@10.0.0.5:abc/ch1')` raised `ValueError`. The call at the
      log line below sits inside the `except Exception` whose own comment says "a transient
      capture-construction failure must take the backoff path, not kill the worker (AC1)" —
      so a raise from the redaction helper defeated AC1 exactly, and the worker died instead
      of backing off.
    * it keyed on `parsed.username or parsed.password`, which a password containing `/`, `?`
      or `#` defeats: the netloc ends at that character, the `@` falls outside it, both come
      back `None`, and the credential was written to the log verbatim.

    It exists as a name rather than being deleted because three call sites use it.
    """
    return redacted(url)


class _Drainer:
    """Reads a live capture continuously and keeps only the newest frame (SAC-44).

    **Why a live source cannot be read from the consumer's thread.** A generator that
    reads, yields, and only reads again once the consumer returns advances the stream
    by exactly one frame per unit of consumer work. At the measured 0.75 s per
    inference against a 15 fps camera that is 1.3 frames of video per second of real
    time, so the analysis falls behind at ~0.9 s per second — linearly, without bound.
    Measured on a 100-second run against a real RTSP server: behind by 13 s at t=14,
    54 s at t=60, 82 s at t=90. An hour into loading a truck, the "live" count is
    being taken from video from the start of the shift.

    It does not even stay connected. The server's per-reader queue fills, and
    MediaMTX logged ``write queue is full`` and then closed the session on an i/o
    timeout — so the worker reconnects, falls behind, is disconnected, and repeats,
    losing the video in between. Everything the operator sees says the camera is OK.

    Sampler shedding cannot fix this, which is the trap: it decides which decoded
    frames to *process*, and the deficit is in which frames get *read*. Under lag it
    reports ``shedding`` — a mitigation that cannot touch the cause — so the one
    signal pointing at the problem describes it as handled.

    Keeping only the newest frame is deliberate. A short queue would preserve
    consecutive frames for the tracker but reintroduce the lag it is meant to remove;
    bounded staleness with evenly spaced samples is the honest trade, and how many
    frames were skipped to get it is reported rather than absorbed.
    """

    def __init__(
        self, capture: Any, *, clock: Clock, spawn: Any = None, on_raw_frame: Any = None
    ) -> None:
        import threading

        self._capture = capture
        self._clock = clock
        #: SAC-112. Called with every raw frame decoded, at CAMERA rate, for the smooth
        #: live view. Best-effort and display-only (see `_run`); None disables it.
        self._on_raw_frame = on_raw_frame
        self._cv = threading.Condition()
        self._latest: tuple[np.ndarray, float] | None = None
        self._stop = threading.Event()
        self._failed = False
        self._thread: Any = None
        self.skipped = 0
        if spawn is None:

            def spawn(target: Any) -> Any:  # noqa: ANN401
                thread = threading.Thread(target=target, name="rtsp-drainer", daemon=True)
                thread.start()
                return thread

        self._spawn = spawn

    @property
    def failed(self) -> bool:
        with self._cv:
            return self._failed

    def start(self) -> None:
        self._thread = self._spawn(self._run)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                ok, image = self._capture.read()
            except Exception as exc:  # a decoder can raise as well as return False
                log.warning("rtsp_read_raised", error=str(exc))
                ok, image = False, None
            if ok and image is not None and self._on_raw_frame is not None:
                # SAC-112: hand the camera-rate raw frame to the smooth live view. OUTSIDE
                # the condition lock and swallowing every error on purpose — the drainer's
                # one job is to keep the analyser supplied with fresh frames, and a display
                # hiccup must never slow or stop it. Nothing here touches counting.
                try:
                    self._on_raw_frame(image)
                except Exception as exc:  # noqa: BLE001 - best-effort display path
                    log.warning("live_view_raw_hook_failed", error=str(exc))
            ts = self._clock.now_ts()
            with self._cv:
                if not ok:
                    self._failed = True
                    self._cv.notify_all()
                    return
                if self._latest is not None:
                    # Overwriting a frame the consumer never asked for. Counted, not
                    # silent: this number IS the gap between the camera's frame rate
                    # and what the hardware can actually analyse.
                    self.skipped += 1
                self._latest = (image, ts)
                self._cv.notify_all()

    def take(self, timeout_s: float) -> tuple[np.ndarray, float] | None:
        """The newest frame, or None on timeout or failure."""
        with self._cv:
            if self._latest is None and not self._failed:
                self._cv.wait(timeout_s)
            frame, self._latest = self._latest, None
            return frame

    def stop(self) -> tuple[bool, Any]:
        """Stop draining. Returns (joined, thread) — the caller must NOT release the
        capture unless ``joined`` is True.

        ``read()`` on a capture another thread is releasing is undefined behaviour in
        OpenCV, and the failure mode is a crashed worker rather than an exception, so
        a drainer that will not come back is leaked on purpose.
        """
        self._stop.set()
        thread = self._thread
        if thread is None:
            return True, None
        thread.join(timeout=self._join_timeout_s)
        joined = not thread.is_alive()
        if not joined:
            log.warning("rtsp_drainer_would_not_stop", join_timeout_s=self._join_timeout_s)
        return joined, thread

    #: Long enough for a blocked ``read()`` to hit the capture's own read timeout,
    #: which is why RtspSource sets one — without it a stalled camera blocks here
    #: for as long as FFmpeg feels like waiting.
    _join_timeout_s = 15.0


class RtspSource(_CaptureBase):
    """Live camera with reconnect backoff and offline detection (FS-104).

    The scheme allow-list is defence in depth for threat-model surface 4:
    camera registration (FS-101) validates operator input, and this refuses
    anything but rtsp/rtsps even if a bad URL reaches the worker — so a
    ``file://`` or metadata-IP target can never be opened by a decoder.

    **And one HTTP shape.** An Android phone running IP Webcam serves its picture as
    HTTP MJPEG, so ``http(s)`` on one of IP Webcam's two MJPEG endpoints is accepted as
    well (``is_mjpeg_url``). The name of the class is left alone deliberately: the
    reconnect backoff, the offline detector and the SAC-47/48 waiting-for-a-publisher
    split are the same for a phone as for a camera, and one live source that handles
    both is why the camera worker needs no change to run a phone.
    """

    def __init__(
        self,
        url: str,
        *,
        sampler: Sampler,
        offline_after_s: float = 10.0,
        clock: Clock | None = None,
        capture_factory: Any = None,
        sleep: Any = None,
        max_reconnects: int | None = None,
        reconnect_start_s: float = RECONNECT_START_S,
        reconnect_max_s: float = RECONNECT_MAX_S,
        read_timeout_s: float = READ_TIMEOUT_S,
        idle_poll_s: float = IDLE_POLL_S,
        probe_timeout_s: float = PROBE_TIMEOUT_S,
        reachable: Any = None,
        spawn: Any = None,
        on_waiting: Any = None,
    ) -> None:
        super().__init__(sampler=sampler, clock=clock, capture_factory=capture_factory)
        scheme = urlsplit(url).scheme.lower()
        if scheme not in ALLOWED_STREAM_SCHEMES and not is_mjpeg_url(url):
            raise ValueError(
                f"unsupported stream scheme {scheme!r}: allowed {sorted(ALLOWED_STREAM_SCHEMES)}, "
                f"or http(s) on one of IP Webcam's MJPEG endpoints "
                f"{list(IPWEBCAM_MJPEG_PATHS)}"
            )
        self.url = url
        self.offline_after_s = offline_after_s
        self.max_reconnects = max_reconnects
        self.reconnect_start_s = reconnect_start_s
        self.reconnect_max_s = reconnect_max_s
        self.read_timeout_s = read_timeout_s
        self.idle_poll_s = idle_poll_s
        self.probe_timeout_s = probe_timeout_s
        #: Overridable so a test driving a fake capture does not also make a real DNS
        #: lookup and TCP connect — an injected capture and a live socket in the same
        #: test is a hidden dependency, and a slow resolver would make it flaky.
        self._reachable = reachable or self.endpoint_reachable
        #: SAC-48. Called with True/False when the source starts or stops waiting for a
        #: publisher. It lives here rather than beside the frame callbacks because this is
        #: the one state that exists precisely WHEN THERE ARE NO FRAMES, so nothing driven
        #: by a frame can ever report it — which is why SAC-47 left it unsurfaced.
        self.on_waiting = on_waiting
        #: SAC-112. Set post-construction by the worker (like `on_waiting`) to the smooth
        #: live view's raw-frame sink; the drainer then calls it at camera rate. None = off,
        #: which is the exact pre-SAC-112 behaviour. Display-only, never touches counting.
        self.on_raw_frame: Any = None
        #: How the drainer's thread is started; a test substitutes a runner it drives.
        self._spawn = spawn
        if sleep is None:
            import time

            sleep = time.sleep
        self._sleep = sleep
        self._started_ts: float | None = None

    def _target(self) -> str:
        return self.url

    def _open(self) -> Any:
        """Live captures get a bounded read timeout; file captures must not.

        Without one, a camera that stops sending mid-stream leaves ``read()`` blocked
        inside FFmpeg indefinitely: the reconnect logic never runs, the offline
        detector never fires, and the drainer cannot be joined — so ``close()`` would
        have to choose between releasing a capture another thread is reading (a crash)
        and leaking it. A timeout turns an indefinite hang into an ordinary read
        failure, which every path here already handles.
        """
        if self._capture_factory is not None:
            return self._capture_factory(self._target())
        return open_capture(
            self._target(), timeout_s=self.read_timeout_s, transport=self.rtsp_transport
        )

    def _mark_offline_if_stale(self) -> None:
        now = self.clock.now_ts()
        # Explicit None checks, not truthiness: a timestamp of 0.0 is a real
        # time, and treating it as "unset" would silently disable the offline
        # detector (FS-104) for the first frames after epoch-relative starts.
        reference = self.health.last_frame_ts
        if reference is None:
            reference = self._started_ts if self._started_ts is not None else now
        if not self.health.offline and (now - reference) >= self.offline_after_s:
            self.health.offline = True
            # The outage began when the feed went stale, NOT when this check
            # happened to run: the reconnect backoff makes checks sparse, and a
            # late start silently shrinks every recorded gap (FS-104 timestamps
            # feed catch-up windows).
            self.health.offline_since = reference + self.offline_after_s

    def _mark_online(self, ts: float) -> None:
        self.health.offline = False
        self.health.offline_since = None
        self.health.reconnect_attempts = 0
        self.health.last_frame_ts = ts
        # Cleared on the FRAME, not when the connection ends. The reconnect loop only
        # revisits this after `_read_until_failure` returns, so a flag left set there
        # reads "waiting for the camera to start sending" for the whole time the camera
        # is streaming — which is the entire duration that matters.
        self.health.waiting_for_publisher = False

    def frames(self) -> Iterator[Frame]:
        self._started_ts = self.clock.now_ts()
        try:
            yield from self._reconnect_loop()
        finally:
            # The live worker is a long-running consumer and failover
            # promotes/demotes it (TDD §8); an abandoned generator would leak
            # an FFmpeg decoder handle per cycle.
            self.close()

    def endpoint_reachable(self) -> bool:
        """Can we open a TCP connection to the stream's host and port?

        The one question that separates the two reasons a live source produces
        nothing, which need opposite responses (SAC-47):

        * **unreachable** — wrong address, network down, server stopped. Escalating
          backoff is right; hammering a bad address every two seconds for the life of
          the worker is the thing the backoff exists to prevent.
        * **reachable, nothing publishing** — the phone has not started broadcasting,
          or was switched off. This is not an error, it is *waiting*, and the thing
          being waited for is a person about to press a button. Escalating to a 60 s
          ceiling here is what made "I turned the camera on and it didn't show online"
          true: the stream was there, and nobody looked for up to a minute.

        A TCP connect answers it without parsing FFmpeg's error strings, which differ
        by version and by server.
        """
        import socket

        parsed = urlsplit(self.url)
        host = parsed.hostname
        if not host:
            return False
        port = parsed.port or _DEFAULT_PORTS.get(parsed.scheme.lower(), 554)
        try:
            with socket.create_connection((host, port), timeout=self.probe_timeout_s):
                return True
        except OSError:
            return False

    def _reconnect_loop(self) -> Iterator[Frame]:
        attempt = 0  # loop counter: bounds max_reconnects
        backoff = 0  # delay counter: only failures that deserve escalation raise it
        while True:
            try:
                self._capture = self._open()
                opened = self._capture.isOpened()
            except Exception as exc:
                # A transient capture-construction failure must take the
                # backoff path, not kill the worker (AC1).
                log.warning("rtsp_open_failed", error=str(exc), camera=_mask(self.url))
                self._capture = None
                opened = False
            delivered = False
            if opened:
                before = self.health.last_frame_ts
                yield from self._read_until_failure()
                delivered = self.health.last_frame_ts != before
                if delivered:
                    # SAC-43. A connection that DELIVERED FRAMES resets the backoff.
                    #
                    # Without this, the delay only ever rises. A phone switched off for
                    # ten minutes drives it to its 60 s ceiling, and it stays there for
                    # the life of the worker — so every later dropout waits a full
                    # minute too, however brief.
                    attempt = 0
                    backoff = 0
                    self.health.reconnect_attempts = 0
            self.close()
            attempt += 1
            self.health.reconnect_attempts = attempt

            # A source that produced nothing: which of the two failures was it?
            waiting = not delivered and self._reachable()
            was_waiting = self.health.waiting_for_publisher
            self.health.waiting_for_publisher = waiting
            # SAC-48. Told to the caller on CHANGE only, and from here rather than from a
            # frame callback — because the whole point of this state is that no frames are
            # arriving, so anything driven by `on_frame` cannot report it. Edge-triggered
            # so a camera left waiting for an hour writes one row, not 1200.
            if waiting != was_waiting:
                self._announce_waiting(waiting)
            if waiting:
                # Deliberately NOT marked offline. FS-104's OFFLINE means the camera
                # cannot be reached, and reporting that for a phone whose owner has
                # not pressed start yet sends somebody to check a network that is fine.
                #
                # Logged on the TRANSITION, not on every poll. `backoff` stays 0 for the
                # whole wait (that is the point of SAC-47's split), so the original guard
                # let this fire every `idle_poll_s` — about 29,000 lines a day for a phone
                # left switched off, which is the same disk-filling failure the edge
                # trigger on `on_waiting` exists to avoid. Observed doing exactly that on
                # the deployed VM.
                if not was_waiting:
                    log.info("stream_waiting_for_publisher", camera=_mask(self.url))
            else:
                backoff += 1
                self._mark_offline_if_stale()

            if self.max_reconnects is not None and attempt > self.max_reconnects:
                return
            self._sleep(
                self.idle_poll_s
                if waiting
                else backoff_delay(
                    backoff, start_s=self.reconnect_start_s, max_s=self.reconnect_max_s
                )
            )

    def _announce_waiting(self, waiting: bool) -> None:
        """Hand the waiting/not-waiting transition to the worker, never raising.

        A reporting failure must not take the stream down: the camera is the product and
        the banner is a description of it. Swallowed and logged, in the same spirit as
        every other best-effort report in this file.
        """
        if self.on_waiting is None:
            return
        try:
            self.on_waiting(waiting)
        except Exception as exc:  # noqa: BLE001 - reporting must not stop reading
            log.warning("stream_waiting_report_failed", camera=_mask(self.url), error=str(exc))

    def _read_until_failure(self) -> Iterator[Frame]:
        drainer = _Drainer(
            self._capture,
            clock=self.clock,
            spawn=self._spawn,
            on_raw_frame=self.on_raw_frame,
        )
        drainer.start()
        try:
            yield from self._consume(drainer)
        finally:
            joined, _ = drainer.stop()
            self.health.skipped_while_busy += drainer.skipped
            if not joined:
                # close() must not release a capture the drainer may still be inside.
                self._capture = None

    def _consume(self, drainer: _Drainer) -> Iterator[Frame]:
        while True:
            taken = drainer.take(self.read_timeout_s)
            if taken is None:
                if drainer.failed:
                    self._mark_offline_if_stale()
                    return
                # No frame within a whole read timeout while the drainer is still
                # alive: treat it as a stall rather than spinning, so the reconnect
                # path can run and FS-104 sees the outage.
                self._mark_offline_if_stale()
                return
            image, ts = taken
            video_ts = ts - (self._started_ts if self._started_ts is not None else ts)
            self._mark_online(ts)
            if not self.sampler.should_emit(video_ts):
                self.health.dropped_frames += 1
                continue
            yield Frame(image=image, ts=ts, video_ts=video_ts, index=self._index)
            self._index += 1


def probe_stream(url: str, *, timeout_s: float = 8.0, transport: str | None = None) -> dict:
    """Open a stream once and report what it is (FS-101).

    Called before a camera row is created, so a URL that cannot be opened is a 422
    with the reason rather than a row that quietly never produces a frame. The
    quality floor is evaluated here too, so FS-102's badge is set from the moment
    the camera exists instead of after the first session.
    """
    scheme = urlsplit(url).scheme.lower()
    if scheme and scheme not in ALLOWED_STREAM_SCHEMES and scheme != "file":
        # Same allow-list the live source enforces: an operator-supplied URL is the
        # one untrusted string that reaches a decoder (threat model surface 4).
        return {
            "ok": False,
            "reason": f"unsupported stream scheme {scheme!r}",
            "allowed": sorted(ALLOWED_STREAM_SCHEMES),
        }
    # `timeout_s` did nothing before this: it was a parameter that read as a bound
    # and was never passed to anything, so a dead RTSP address held an API request
    # for FFmpeg's own default instead of the eight seconds the signature promised.
    capture = open_capture(
        url[len("file://") :] if scheme == "file" else url,
        timeout_s=timeout_s,
        transport=transport,
    )
    return _report_capture(capture, fps_is_real=True)


def probe_mjpeg(url: str, *, timeout_s: float = 8.0) -> dict:
    """Open one of IP Webcam's MJPEG endpoints once and report what came out (FS-101).

    Separate from `probe_stream` because that function's scheme allow-list is a security
    control and must go on refusing every bare `http://` URL; this one accepts exactly
    the two endpoints `is_mjpeg_url` names.

    **The frame rate is reported as unknown, not as 25.** FFmpeg's MJPEG demuxer has no
    timestamps to read, so `CAP_PROP_FPS` on a multipart stream is its default guess:
    measured against a local server sending as fast as it could, it said 25.0. Passing
    that on would put an invented number on a screen. Unknown is the truth, and FS-102
    already treats a rate that cannot be established as below the quality floor.
    """
    if not is_mjpeg_url(url):
        return {
            "ok": False,
            "reason": "not one of IP Webcam's MJPEG endpoints",
            "allowed": list(IPWEBCAM_MJPEG_PATHS),
        }
    capture = open_capture(url, timeout_s=timeout_s)
    return _report_capture(capture, fps_is_real=False)


def _report_capture(capture: Any, *, fps_is_real: bool) -> dict:  # noqa: ANN401
    """Read one frame off an already-opened capture and describe it (FS-101/FS-102)."""
    import cv2

    from app.vision.health import below_quality_floor

    try:
        if not capture.isOpened():
            return {"ok": False, "reason": "the stream could not be opened"}
        ok, frame = capture.read()
        if not ok or frame is None:
            return {"ok": False, "reason": "opened but produced no decodable frame"}
        height, width = frame.shape[:2]
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0) if fps_is_real else 0.0
        probe = {
            "ok": True,
            "width": int(width),
            "height": int(height),
            "fps": fps or None,
            "probed_at": datetime.now(UTC).isoformat(),
        }
        # An unreadable fps is reported as unknown AND treated as below the floor:
        # a feed whose rate cannot be established is not one whose accuracy can be
        # warranted (FS-102).
        probe["below_floor"] = below_quality_floor(
            int(width),
            int(height),
            fps if fps > 0 else float("nan"),
            min_width=1920,
            min_height=1080,
            min_fps=15,
        )
        return probe
    except Exception as exc:  # noqa: BLE001 - a probe reports, it does not raise
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        capture.release()
