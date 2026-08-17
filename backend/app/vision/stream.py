"""Frame sources — RTSP and file decode with sampling (TDD §7 steps 1–2).

Two implementations behind one protocol:
- ``RtspSource``: live camera, FFmpeg/OpenCV over TCP, reconnect with
  exponential backoff 2→60 s, OFFLINE signalled after ``offline_after_s``
  without a decodable frame (FS-104 input).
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
from urllib.parse import urlsplit, urlunsplit

import numpy as np
import structlog

from app.core.timebase import Clock, SystemClock

log = structlog.get_logger("stream")

RECONNECT_START_S = 2.0
RECONNECT_MAX_S = 60.0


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
        try:
            while True:
                ok, image = self._capture.read()
                if not ok:
                    break
                video_ts = decoded / fps
                decoded += 1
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
    """
    import cv2

    scheme = urlsplit(target).scheme.lower()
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
    """Strip credentials from a stream URL before it reaches a log line."""
    parsed = urlsplit(url)
    if parsed.username or parsed.password:
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, f"***@{host}", parsed.path, "", ""))
    return url


class RtspSource(_CaptureBase):
    """Live camera with reconnect backoff and offline detection (FS-104).

    The scheme allow-list is defence in depth for threat-model surface 4:
    camera registration (FS-101) validates operator input, and this refuses
    anything but rtsp/rtsps even if a bad URL reaches the worker — so a
    ``file://`` or metadata-IP target can never be opened by a decoder.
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
    ) -> None:
        super().__init__(sampler=sampler, clock=clock, capture_factory=capture_factory)
        scheme = urlsplit(url).scheme.lower()
        if scheme not in ALLOWED_STREAM_SCHEMES:
            raise ValueError(
                f"unsupported stream scheme {scheme!r}: allowed {sorted(ALLOWED_STREAM_SCHEMES)}"
            )
        self.url = url
        self.offline_after_s = offline_after_s
        self.max_reconnects = max_reconnects
        self.reconnect_start_s = reconnect_start_s
        self.reconnect_max_s = reconnect_max_s
        if sleep is None:
            import time

            sleep = time.sleep
        self._sleep = sleep
        self._started_ts: float | None = None

    def _target(self) -> str:
        return self.url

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

    def frames(self) -> Iterator[Frame]:
        self._started_ts = self.clock.now_ts()
        try:
            yield from self._reconnect_loop()
        finally:
            # The live worker is a long-running consumer and failover
            # promotes/demotes it (TDD §8); an abandoned generator would leak
            # an FFmpeg decoder handle per cycle.
            self.close()

    def _reconnect_loop(self) -> Iterator[Frame]:
        attempt = 0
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
            if opened:
                before = self.health.last_frame_ts
                yield from self._read_until_failure()
                if self.health.last_frame_ts != before:
                    # SAC-43. A connection that DELIVERED FRAMES resets the backoff.
                    #
                    # Without this, `attempt` only ever rises. A phone switched off for
                    # ten minutes drives the delay to its 60 s ceiling, and it stays
                    # there for the life of the worker — so when the phone comes back
                    # the camera can sit OFFLINE for another minute, and every later
                    # dropout waits a full minute too, however brief.
                    #
                    # The operator's report was "the camera was on again and it didn't
                    # show online". It did come back; a minute late, for ever, which is
                    # indistinguishable from never coming back at all.
                    #
                    # Keyed on frames delivered, not on `isOpened()`: a URL that opens
                    # and yields nothing is the failure that must KEEP backing off,
                    # or a wrong address becomes a 2-second reconnect storm — the exact
                    # thing the backoff exists to prevent.
                    attempt = 0
                    self.health.reconnect_attempts = 0
            self.close()
            self._mark_offline_if_stale()
            attempt += 1
            self.health.reconnect_attempts = attempt
            if self.max_reconnects is not None and attempt > self.max_reconnects:
                return
            self._sleep(
                backoff_delay(attempt, start_s=self.reconnect_start_s, max_s=self.reconnect_max_s)
            )

    def _read_until_failure(self) -> Iterator[Frame]:
        while True:
            ok, image = self._capture.read()
            if not ok:
                self._mark_offline_if_stale()
                return
            ts = self.clock.now_ts()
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
    import cv2

    from app.vision.health import below_quality_floor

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
    try:
        if not capture.isOpened():
            return {"ok": False, "reason": "the stream could not be opened"}
        ok, frame = capture.read()
        if not ok or frame is None:
            return {"ok": False, "reason": "opened but produced no decodable frame"}
        height, width = frame.shape[:2]
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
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
