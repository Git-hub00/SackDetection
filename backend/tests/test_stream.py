"""SAC-10 AC1/AC2: source reconnect/offline behavior and frame sampling."""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import pytest

from app.core.timebase import FakeClock
from app.vision.stream import (
    RECONNECT_MAX_S,
    FileSource,
    RtspSource,
    Sampler,
    backoff_delay,
)

FRAME = np.zeros((4, 4, 3), dtype=np.uint8)


class FakeCapture:
    """Scripted VideoCapture: a list of (ok, image) reads, then failures.

    ``gate`` paces production. A real camera emits frames at its own rate and the
    reader keeps up; an ungated fake emits its whole script the instant it is asked,
    which since SAC-44 means the drainer overwrites frames the consumer never sees.
    Passing a gate makes the fake produce one frame per frame consumed, so a test
    about *which* frames arrive is testing the source rather than the fake's speed.
    Leave it unset when the point IS a producer that outruns the consumer.
    """

    def __init__(
        self,
        reads: list[bool],
        *,
        opened: bool = True,
        clock: FakeClock | None = None,
        tick: float = 0.0,
        gate: threading.Semaphore | None = None,
    ) -> None:
        self._reads = list(reads)
        self._opened = opened
        self.released = False
        self._clock = clock
        self._tick = tick
        self._gate = gate

    def isOpened(self) -> bool:  # noqa: N802 — OpenCV API name
        return self._opened

    def read(self):
        # Only a read that will PRODUCE waits for the gate. A read that reports the
        # stream has ended must not need a permit, or a test spanning a reconnect
        # would deadlock on the failure that triggers the reconnect.
        if self._reads and self._gate is not None and not self._gate.acquire(timeout=5.0):
            # A hung test is far harder to read than a failing one.
            raise AssertionError("FakeCapture gate was never released")
        if self._clock is not None and self._tick:
            self._clock.advance(self._tick)
        if not self._reads:
            return False, None
        ok = self._reads.pop(0)
        return (True, FRAME.copy()) if ok else (False, None)

    def release(self) -> None:
        self.released = True

    def get(self, prop: int) -> float:
        return 0.0


def paced(source, gate: threading.Semaphore) -> list:
    """Consume a gated source: one frame produced per frame consumed."""
    frames = []
    for frame in source.frames():
        frames.append(frame)
        gate.release()
    return frames


class TestBackoff:
    def test_sequence_is_2_4_8_16_32_then_capped(self) -> None:
        assert [backoff_delay(n) for n in range(1, 7)] == [2, 4, 8, 16, 32, RECONNECT_MAX_S]

    def test_cap_holds_forever(self) -> None:
        assert backoff_delay(50) == RECONNECT_MAX_S

    def test_attempt_zero_is_first_delay(self) -> None:
        assert backoff_delay(0) == 2.0


class TestSampler:
    def test_samples_to_pipeline_fps(self) -> None:
        sampler = Sampler(pipeline_fps=12)
        # 30 fps input over 1 s → 12 emitted.
        emitted = [t / 30 for t in range(30) if sampler.should_emit(t / 30)]
        assert len(emitted) == 12

    def test_first_frame_always_emits(self) -> None:
        assert Sampler(pipeline_fps=12).should_emit(0.0)

    def test_sheds_when_lag_exceeds_backlog(self) -> None:
        sampler = Sampler(pipeline_fps=12, shed_fps=8, max_backlog_s=3.0)
        assert sampler.interval() == pytest.approx(1 / 12)
        sampler.observe_lag(3.5, ts=0.0)
        assert sampler.shedding is True
        assert sampler.interval() == pytest.approx(1 / 8)
        sampler.observe_lag(0.2, ts=1.0)
        assert sampler.shedding is False

    def test_shedding_reduces_emitted_frames(self) -> None:
        sampler = Sampler(pipeline_fps=12, shed_fps=8, max_backlog_s=3.0)
        sampler.observe_lag(5.0, ts=0.0)
        emitted = [t / 30 for t in range(30) if sampler.should_emit(t / 30)]
        assert len(emitted) == 8

    def test_an_offline_sampler_never_sheds_however_far_behind_it_falls(self) -> None:
        """An upload takes longer; it does not count less.

        Shedding trades accuracy for real time, which a live stream must do and a
        file must not. With it on, an upload on any host slower than real time
        accumulates lag that never drains — media time runs at the file's fps while
        the CPU manages less — so it latches into a permanent shed, analyses a third
        fewer frames, and reports COMPLETED with a lower count and no explanation.
        """
        sampler = Sampler(pipeline_fps=12, shed_fps=8, max_backlog_s=3.0, may_shed=False)
        for lag in (0.5, 5.0, 60.0, 600.0):
            assert sampler.observe_lag(lag, ts=lag) is None
            assert sampler.shedding is False
            assert sampler.interval() == pytest.approx(1 / 12)
        emitted = [t / 30 for t in range(30) if sampler.should_emit(t / 30)]
        assert len(emitted) == 12, "the full configured rate, not the shed rate"

    def test_the_upload_worker_builds_an_offline_sampler(self) -> None:
        """The flag is worthless if the one caller that needs it does not pass it."""
        from app.core.settings import load_settings
        from app.services.upload_worker_main import build_pipeline_factory

        pipeline = build_pipeline_factory(load_settings(), lambda: None)(
            session_id=1, path=Path("unused.mp4")
        )
        assert pipeline.sampler.may_shed is False


class TestFileSource:
    def test_decodes_and_samples(self) -> None:
        clock = FakeClock(1000.0)
        capture = FakeCapture([True] * 30)
        source = FileSource(
            "movie.mp4",
            sampler=Sampler(pipeline_fps=12),
            nominal_fps=30.0,
            clock=clock,
            capture_factory=lambda _: capture,
        )
        frames = list(source.frames())
        assert len(frames) == 12
        assert frames[0].video_ts == 0.0
        assert frames[0].index == 0 and frames[-1].index == 11
        assert all(f.ts == 1000.0 for f in frames)  # system clock, not video time
        assert source.health.dropped_frames == 18
        assert capture.released is True

    def test_unopenable_file_raises(self) -> None:
        source = FileSource(
            "missing.mp4",
            sampler=Sampler(pipeline_fps=12),
            capture_factory=lambda _: FakeCapture([], opened=False),
        )
        with pytest.raises(OSError, match="cannot open video file"):
            list(source.frames())

    def test_falls_back_to_pipeline_fps_when_unknown(self) -> None:
        source = FileSource(
            "movie.mp4",
            sampler=Sampler(pipeline_fps=2),
            clock=FakeClock(0.0),
            capture_factory=lambda _: FakeCapture([True] * 4),
        )
        frames = list(source.frames())
        assert [f.video_ts for f in frames] == [0.0, 0.5, 1.0, 1.5]


class TestRtspSource:
    def test_yields_frames_and_tracks_last_frame_ts(self) -> None:
        clock = FakeClock(500.0)
        gate = threading.Semaphore(1)
        source = RtspSource(
            "rtsp://cam/1",
            sampler=Sampler(pipeline_fps=10),
            clock=clock,
            capture_factory=lambda _: FakeCapture([True] * 5, clock=clock, tick=0.1, gate=gate),
            reachable=lambda: False,
            sleep=lambda _: None,
            max_reconnects=0,
        )
        frames = paced(source, gate)
        assert len(frames) == 5
        assert source.health.last_frame_ts == pytest.approx(500.5)
        assert source.health.offline is False
        # Nothing was overwritten: the camera produced one frame per frame analysed.
        assert source.health.skipped_while_busy == 0

    def test_unreachable_url_goes_offline_after_threshold_and_backs_off(self) -> None:
        clock = FakeClock(0.0)
        delays: list[float] = []

        def sleep(seconds: float) -> None:
            delays.append(seconds)
            clock.advance(seconds)

        source = RtspSource(
            "rtsp://dead/1",
            sampler=Sampler(pipeline_fps=12),
            offline_after_s=10.0,
            clock=clock,
            capture_factory=lambda _: FakeCapture([], opened=False),
            reachable=lambda: False,
            sleep=sleep,
            max_reconnects=4,
        )
        assert list(source.frames()) == []
        assert delays == [2.0, 4.0, 8.0, 16.0]
        assert source.health.offline is True
        # Dated from the moment the feed went stale, not from the sparse check
        # that noticed it (the backoff makes checks minutes apart later on).
        assert source.health.offline_since == pytest.approx(10.0)
        assert source.health.reconnect_attempts == 5

    def test_not_offline_before_threshold(self) -> None:
        clock = FakeClock(0.0)
        source = RtspSource(
            "rtsp://dead/1",
            sampler=Sampler(pipeline_fps=12),
            offline_after_s=10.0,
            clock=clock,
            capture_factory=lambda _: FakeCapture([], opened=False),
            reachable=lambda: False,
            sleep=lambda s: clock.advance(s),
            max_reconnects=1,  # 2 s + 4 s of backoff — still under 10 s
        )
        list(source.frames())
        assert source.health.offline is False

    def test_mid_stream_drop_reconnects_and_resumes(self) -> None:
        clock = FakeClock(100.0)
        gate = threading.Semaphore(1)
        captures = [
            FakeCapture([True, True], clock=clock, tick=0.2, gate=gate),
            FakeCapture([True], clock=clock, tick=0.2, gate=gate),
        ]
        source = RtspSource(
            "rtsp://flaky/1",
            sampler=Sampler(pipeline_fps=5),
            clock=clock,
            capture_factory=lambda _: captures.pop(0) if captures else FakeCapture([]),
            reachable=lambda: False,
            sleep=lambda s: clock.advance(s),
            max_reconnects=2,
        )
        frames = paced(source, gate)
        assert len(frames) == 3
        assert source.health.reconnect_attempts >= 1


class TestSamplerReporting:
    def test_shedding_writes_health_state_and_reports_when_sustained(self) -> None:
        from app.vision.stream import SourceHealth

        health = SourceHealth()
        sampler = Sampler(pipeline_fps=12, shed_fps=8, max_backlog_s=3.0, health=health)
        assert sampler.observe_lag(5.0, ts=100.0) is None
        assert health.shedding is True and health.shedding_since == 100.0
        assert sampler.observe_lag(5.0, ts=150.0) is None  # 50 s — not yet
        message = sampler.observe_lag(5.0, ts=161.0)  # > 60 s sustained
        assert message is not None and "8 fps" in message
        assert sampler.observe_lag(5.0, ts=200.0) is None  # reported once

    def test_recovery_clears_health_state(self) -> None:
        from app.vision.stream import SourceHealth

        health = SourceHealth()
        sampler = Sampler(pipeline_fps=12, max_backlog_s=3.0, health=health)
        sampler.observe_lag(5.0, ts=0.0)
        sampler.observe_lag(0.1, ts=1.0)
        assert sampler.shedding is False
        assert health.shedding is False and health.shedding_since is None

    def test_hysteresis_prevents_flapping(self) -> None:
        sampler = Sampler(pipeline_fps=12, max_backlog_s=3.0, recover_backlog_s=1.5)
        sampler.observe_lag(3.05, ts=0.0)
        assert sampler.shedding is True
        for tick, lag in enumerate([2.95, 3.05, 2.95, 2.0], start=1):
            sampler.observe_lag(lag, ts=float(tick))
            assert sampler.shedding is True, "lag above the recover mark must keep shedding"
        sampler.observe_lag(1.0, ts=9.0)
        assert sampler.shedding is False


class TestStreamSecurity:
    def test_only_rtsp_schemes_are_accepted(self) -> None:
        for bad in (
            "file:///etc/hostname",
            "http://169.254.169.254/latest/meta-data/",
            "concat:/etc/passwd",
            "",
        ):
            with pytest.raises(ValueError, match="unsupported stream scheme"):
                RtspSource(bad, sampler=Sampler(pipeline_fps=12))
        RtspSource("rtsp://cam/1", sampler=Sampler(pipeline_fps=12))
        RtspSource("rtsps://cam/1", sampler=Sampler(pipeline_fps=12))

    def test_credentials_are_masked_for_logs(self) -> None:
        """The credential is gone, the address is still readable.

        **The marker changed from `***` to the shared one and the assertion moved with it,
        which is a strengthening rather than a weakening** — SAC-96's review found `_mask`
        was a THIRD copy of this redaction carrying both bugs the other two had been fixed
        for: it raised on a non-numeric port (killing the worker inside a handler whose whole
        job is to take the backoff path) and it returned a password containing `/`, `?` or
        `#` verbatim. `_mask` now delegates to `app.vision.urlsafe.redacted`, so there is one
        implementation and one marker.

        The property is asserted rather than one spelling of the output, and the marker is
        pinned to the shared constant instead of a literal, so the two cannot drift again.
        """
        from app.vision.stream import _mask
        from app.vision.urlsafe import MARKER

        masked = _mask("rtsp://admin:secret@10.0.0.5:554/ch1")
        assert "secret" not in masked and "admin" not in masked, masked
        assert masked == f"rtsp://{MARKER}@10.0.0.5:554/ch1"
        # No userinfo: unchanged, so every phone row that was never at risk is untouched.
        assert _mask("rtsp://10.0.0.5/ch1") == "rtsp://10.0.0.5/ch1"

    def test_masking_neither_raises_nor_leaks_on_the_shapes_that_defeated_it(self) -> None:
        """The two live bugs, as regression tests.

        A non-numeric port beside a real password raised `ValueError` out of `_mask` — and
        the call site is inside `except Exception` whose comment says a transient failure
        "must take the backoff path, not kill the worker (AC1)". A password holding `/`, `?`
        or `#` ends the netloc before the `@`, so `urlsplit` reported no userinfo at all and
        the credential went to the log in full.
        """
        from app.vision.stream import _mask

        for url, secret in (
            ("rtsp://admin:s3cretpw@10.0.0.5:abc/ch1", "s3cretpw"),
            ("rtsp://admin:pa/ss@10.0.0.5:554/ch1", "pa/ss"),
            ("rtsp://admin:pa?ss@10.0.0.5:554/ch1", "pa?ss"),
            ("rtsp://admin:pa#ss@10.0.0.5:554/ch1", "pa#ss"),
        ):
            out = _mask(url)  # must not raise
            assert secret not in out, f"{secret!r} reached a log line: {out!r}"
            assert "10.0.0.5" in out, out


class TestSourceCleanup:
    def test_file_source_releases_the_capture_when_abandoned(self, tmp_path: Path) -> None:
        capture = FakeCapture([True] * 10)
        source = FileSource(
            "movie.mp4",
            sampler=Sampler(pipeline_fps=12),
            nominal_fps=12.0,
            clock=FakeClock(0.0),
            capture_factory=lambda _: capture,
        )
        frames = source.frames()
        next(frames)
        frames.close()  # consumer walks away mid-iteration
        assert capture.released is True

    def test_unopenable_file_still_releases(self) -> None:
        capture = FakeCapture([], opened=False)
        source = FileSource(
            "missing.mp4",
            sampler=Sampler(pipeline_fps=12),
            capture_factory=lambda _: capture,
        )
        with pytest.raises(OSError):
            list(source.frames())
        assert capture.released is True

    def test_capture_construction_failure_takes_the_backoff_path(self) -> None:
        clock = FakeClock(0.0)
        attempts = {"n": 0}

        def exploding(_target):
            attempts["n"] += 1
            raise RuntimeError("cv2 exploded")

        source = RtspSource(
            "rtsp://flaky/1",
            sampler=Sampler(pipeline_fps=12),
            clock=clock,
            capture_factory=exploding,
            sleep=lambda s: clock.advance(s),
            max_reconnects=2,
        )
        assert list(source.frames()) == []  # no exception escaped
        assert attempts["n"] == 3


class TestRtspCleanup:
    def test_rtsp_source_releases_the_capture_when_abandoned(self) -> None:
        clock = FakeClock(0.0)
        capture = FakeCapture([True] * 50, clock=clock, tick=0.1)
        source = RtspSource(
            "rtsp://cam/1",
            sampler=Sampler(pipeline_fps=10),
            clock=clock,
            capture_factory=lambda _: capture,
            reachable=lambda: False,
            sleep=lambda _: None,
        )
        frames = source.frames()
        next(frames)
        frames.close()  # the worker is demoted mid-stream (TDD §8 failover)
        assert capture.released is True

    def test_backoff_bounds_are_configurable(self) -> None:
        clock = FakeClock(0.0)
        delays: list[float] = []
        source = RtspSource(
            "rtsp://dead/1",
            sampler=Sampler(pipeline_fps=12),
            clock=clock,
            capture_factory=lambda _: FakeCapture([], opened=False),
            reachable=lambda: False,
            sleep=lambda s: (delays.append(s), clock.advance(s)),
            max_reconnects=3,
            reconnect_start_s=1.0,
            reconnect_max_s=4.0,
        )
        list(source.frames())
        assert delays == [1.0, 2.0, 4.0]  # doubling, capped at the configured max


class TestTheCameraComesBackWhenThePhoneDoes:
    """SAC-43: "the mobile camera is off and again the camera was on … it didnt show
    the online".

    It did come back — up to a minute late, for ever, which is indistinguishable from
    never coming back. `attempt` only ever rose: a phone off for ten minutes drove the
    delay to its 60 s ceiling and left it there for the life of the worker, so every
    later dropout, however brief, also waited a full minute.

    The reset is keyed on FRAMES DELIVERED rather than on `isOpened()`, because a URL
    that opens and yields nothing is exactly the case that must keep backing off — a
    wrong address must not become a two-second reconnect storm.
    """

    @staticmethod
    def _source(scripted: list[list[bool]], sleeps: list[float]):  # noqa: ANN205
        """A capture whose reads follow `scripted`, one inner list per open()."""
        import numpy as np

        from app.vision.stream import RtspSource, Sampler

        frame = np.zeros((4, 4, 3), dtype=np.uint8)
        opens = iter(scripted)

        class Capture:
            def __init__(self) -> None:
                self._reads = iter(next(opens, [False]))

            @staticmethod
            def isOpened() -> bool:  # noqa: N802 - the cv2 name
                return True

            def read(self):  # noqa: ANN202
                return (True, frame) if next(self._reads, False) else (False, None)

            @staticmethod
            def release() -> None:
                return None

        return RtspSource(
            "rtsp://phone/live",
            sampler=Sampler(12),
            capture_factory=lambda _url: Capture(),
            reachable=lambda: False,
            sleep=sleeps.append,
            max_reconnects=len(scripted) - 1,
        )

    def test_a_dropout_after_good_frames_retries_from_the_floor(self) -> None:
        """Two failures climb to 4 s; a connection that delivers a frame then drops
        goes back to 2 s instead of continuing to 8 s."""
        sleeps: list[float] = []
        source = self._source([[False], [False], [True, False], [False]], sleeps)
        list(source.frames())
        assert sleeps[:3] == [2.0, 4.0, 2.0], (
            f"got {sleeps[:3]}; without the reset this climbs 2, 4, 8 and the camera "
            "stays OFFLINE for longer after every dropout"
        )

    def test_a_url_that_never_delivers_keeps_backing_off(self) -> None:
        """The property that makes the reset safe. A wrong address must not turn into
        a two-second reconnect storm against a host that cannot serve it."""
        sleeps: list[float] = []
        source = self._source([[False], [False], [False], [False]], sleeps)
        list(source.frames())
        assert sleeps == [2.0, 4.0, 8.0], sleeps

    def test_frames_after_a_long_outage_reset_the_ceiling(self) -> None:
        """The operator's exact sequence: a phone off long enough to pin the delay at
        its 60 s ceiling, then switched back on, then off again. That last wait is the
        one that used to be another full minute."""
        sleeps: list[float] = []
        source = self._source([[False]] * 7 + [[True, False], [False]], sleeps)
        list(source.frames())
        assert sleeps[:8] == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 2.0], sleeps

    def test_recovery_clears_the_reported_attempt_count(self) -> None:
        """`health.reconnect_attempts` is what the dashboard reports. Left high after
        a successful reconnect it tells an operator the camera is still struggling
        while it streams fine.

        Sampled AT each backoff rather than at the end, because the end of a run says
        nothing about whether the counter was ever cleared in the middle of one.
        """
        from app.vision.stream import Sampler

        seen: list[int] = []
        source: object = None
        sleeps: list[float] = []

        def record(_delay: float) -> None:
            assert source is not None
            seen.append(source.health.reconnect_attempts)
            sleeps.append(_delay)

        source = self._source([[False], [False], [True, False], [False]], sleeps)
        source._sleep = record  # noqa: SLF001
        assert isinstance(source.sampler, Sampler)
        list(source.frames())
        assert seen[:3] == [1, 2, 1], f"{seen} — the count never returned to 1"


class TestWaitingForACameraToStartSending:
    """SAC-47: switching a camera on must be noticed in seconds.

    SAC-43 reset the backoff once frames were DELIVERED, which fixed the case where a
    phone had come and gone. It left the case that produced the original complaint: a
    phone that has simply not started yet. The server answers, the path exists, no
    frames arrive, so the delay escalated to its 60 s ceiling — and the log from the
    deployment VM shows precisely that, retrying at 19:05:51, 19:06:51, 19:07:51,
    exactly a minute apart, while the operator waited for the camera to appear.

    "Reachable but nothing publishing" is not a failure, it is waiting for a person to
    press a button, and it needs the opposite response from a wrong address: poll
    briskly and say what is being waited for. The two are told apart by whether a TCP
    connection to the stream's host and port succeeds, which is why the probe is a
    seam here — a fake capture beside a real socket would make these tests depend on
    the sandbox's DNS.
    """

    @staticmethod
    def _source(scripted: list[list[bool]], sleeps: list[float], *, reachable: bool):  # noqa: ANN205
        frame = np.zeros((4, 4, 3), dtype=np.uint8)
        opens = iter(scripted)

        class Capture:
            def __init__(self) -> None:
                self._reads = iter(next(opens, [False]))

            @staticmethod
            def isOpened() -> bool:  # noqa: N802 — the cv2 name
                return True

            def read(self):  # noqa: ANN202
                return (True, frame) if next(self._reads, False) else (False, None)

            @staticmethod
            def release() -> None:
                return None

        return RtspSource(
            "rtsp://mediamtx:8554/phone/live",
            sampler=Sampler(12),
            capture_factory=lambda _url: Capture(),
            reachable=lambda: reachable,
            sleep=sleeps.append,
            max_reconnects=len(scripted) - 1,
            idle_poll_s=3.0,
        )

    def test_a_reachable_server_with_no_publisher_is_polled_not_backed_off(self) -> None:
        sleeps: list[float] = []
        source = self._source([[False]] * 6, sleeps, reachable=True)
        list(source.frames())
        assert sleeps == [3.0] * 5, (
            f"got {sleeps}; escalating here is what made 'I turned the camera on and "
            "it didn't show online' true — the sixth wait was a full minute"
        )

    def test_it_says_it_is_waiting_rather_than_reporting_the_camera_unreachable(self) -> None:
        """OFFLINE means "cannot be reached". Reporting it for a phone whose owner has
        not started broadcasting sends somebody to investigate a network that is fine."""
        sleeps: list[float] = []
        source = self._source([[False]] * 5, sleeps, reachable=True)
        list(source.frames())
        assert source.health.waiting_for_publisher is True
        assert source.health.offline is False

    def test_an_unreachable_server_still_escalates(self) -> None:
        """The property that keeps the brisk poll safe: a wrong address, or a network
        that is genuinely down, must not be hammered every three seconds for ever."""
        sleeps: list[float] = []
        source = self._source([[False]] * 5, sleeps, reachable=False)
        list(source.frames())
        assert sleeps == [2.0, 4.0, 8.0, 16.0]
        assert source.health.waiting_for_publisher is False

    def test_frames_arriving_clear_the_waiting_flag(self) -> None:
        """What the dashboard reads. Left set, the camera says "waiting for the camera
        to start sending" while it is streaming.

        Sampled AS the frame is delivered, not at the end of the run: the fake keeps
        offering an idle server afterwards, so by the end the flag is legitimately set
        again — the camera really has stopped a second time. Asserting on the end state
        would be asserting that a camera which stopped is not reported as stopped.
        """
        sleeps: list[float] = []
        source = self._source([[False], [False], [True, False]], sleeps, reachable=True)
        while_streaming: list[bool] = []
        for _ in source.frames():
            while_streaming.append(source.health.waiting_for_publisher)
        assert while_streaming == [False], (
            "the camera was delivering frames and still reported as waiting for a publisher"
        )

    def test_waiting_does_not_charge_the_backoff_for_a_later_genuine_outage(self) -> None:
        """A camera that waits, streams, then becomes unreachable starts its backoff
        from the floor. The two waiting polls must not have advanced it: had they
        counted, the first real failure would wait 8 s rather than 2 s, and every
        outage after a long wait would inherit a penalty for the waiting."""
        sleeps: list[float] = []
        reachable = [True]
        frame = np.zeros((4, 4, 3), dtype=np.uint8)
        opens = iter([[False], [False], [True, False], [False], [False]])

        class Capture:
            def __init__(self) -> None:
                self._reads = iter(next(opens, [False]))

            @staticmethod
            def isOpened() -> bool:  # noqa: N802 — the cv2 name
                return True

            def read(self):  # noqa: ANN202
                return (True, frame) if next(self._reads, False) else (False, None)

            @staticmethod
            def release() -> None:
                return None

        def sleep(delay: float) -> None:
            sleeps.append(delay)
            if len(sleeps) >= 3:  # the phone has streamed; now the network goes away
                reachable[0] = False

        source = RtspSource(
            "rtsp://mediamtx:8554/phone/live",
            sampler=Sampler(12),
            capture_factory=lambda _url: Capture(),
            reachable=lambda: reachable[0],
            sleep=sleep,
            max_reconnects=4,
            idle_poll_s=3.0,
        )
        list(source.frames())
        assert sleeps == [3.0, 3.0, 2.0, 4.0, 8.0, 16.0], (
            f"got {sleeps}; two waiting polls, then the floor once frames had arrived "
            "and the network went away, then ordinary escalation"
        )
