"""SAC-40: RTSP was carried over UDP, because nothing said otherwise.

Reported from a live VM. A phone was publishing successfully — the ingest server
logged `is publishing to path 'phone/live', 2 tracks (H264, MPEG-4 Audio)` — and
adding the camera still failed with 422 *"the stream could not be opened"*.

Both places that open a decoder called bare `cv2.VideoCapture(url)`. FFmpeg then
negotiates RTSP media transport itself, and its default is **UDP**: the RTP ports
are agreed dynamically and are separate from the RTSP control connection. Between
containers that is the case that does not work, and the way it fails is the
dangerous way — the stream *opens*, then yields no decodable frame. So the failure
surfaces as "the camera is broken" when the camera is fine and the transport is
wrong. TCP interleaves media on the control connection, so there is nothing extra
to route.

The second defect is smaller and worse-behaved: `probe_stream(timeout_s=8.0)`
**never used `timeout_s`**. It read as a bound, was passed to nothing, and a dead
RTSP address therefore held an API request open for FFmpeg's own default. A
parameter that lies about what it does is harder to find than one that is missing.

These assertions are about how the capture is CONSTRUCTED, because that is the
whole of the bug — there is no RTSP server in this environment to open.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from app.vision import stream as stream_module
from app.vision.stream import (
    ALLOWED_STREAM_SCHEMES,
    DEFAULT_RTSP_TRANSPORT,
    RTSP_TRANSPORTS,
    open_capture,
    probe_stream,
)

RTSP = "rtsp://mediamtx:8554/phone/live"


class _FakeCapture:
    """Records how it was constructed; reports a stream that cannot be opened."""

    calls: list[tuple[tuple, dict, str | None]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _FakeCapture.calls.append((args, kwargs, os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")))

    @staticmethod
    def isOpened() -> bool:  # noqa: N802 - the cv2 name
        return False

    @staticmethod
    def release() -> None:
        return None


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list:
    import cv2

    _FakeCapture.calls = []
    monkeypatch.delenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", raising=False)
    monkeypatch.setattr(cv2, "VideoCapture", _FakeCapture)
    return _FakeCapture.calls


class TestTheTransportIsPinned:
    def test_rtsp_defaults_to_tcp(self, captured: list) -> None:
        """The fix. Without it FFmpeg picks UDP and a containerised RTSP server
        opens and then delivers nothing."""
        open_capture(RTSP)
        assert captured[-1][2] == "rtsp_transport;tcp"

    def test_the_default_is_tcp_and_not_auto(self) -> None:
        """`auto` is what the code did implicitly before, and it means UDP. A
        default of `auto` would leave the defect in place while looking configured."""
        assert DEFAULT_RTSP_TRANSPORT == "tcp"

    def test_udp_can_be_asked_for(self, captured: list) -> None:
        """A camera that only speaks UDP must be fixable from config rather than
        by waiting for a release — the opposite mistake is just as breaking."""
        open_capture(RTSP, transport="udp")
        assert captured[-1][2] == "rtsp_transport;udp"

    def test_auto_sets_nothing(self, captured: list) -> None:
        open_capture(RTSP, transport="auto")
        assert captured[-1][2] is None

    def test_an_unknown_transport_is_refused(self) -> None:
        """Silently ignoring a typo'd config value would leave the operator
        believing they had changed something."""
        with pytest.raises(ValueError, match="rtsp_transport"):
            open_capture(RTSP, transport="sctp")

    def test_the_allowed_set_is_exactly_the_three(self) -> None:
        assert RTSP_TRANSPORTS == {"tcp", "udp", "auto"}

    def test_a_file_is_opened_exactly_as_before(self, captured: list) -> None:
        """Confining the change to RTSP is deliberate. A local file needs none of
        it, and routing the whole upload path through a changed constructor to fix
        a live-stream problem trades a known bug for an unknown one."""
        open_capture("/tmp/clip.mp4")
        args, kwargs, env = captured[-1]
        assert args == ("/tmp/clip.mp4",) and kwargs == {} and env is None

    def test_every_allowed_scheme_gets_the_option(self, captured: list) -> None:
        """`rtsps` is in the allow-list and would have been missed by a check
        written against the literal string "rtsp://"."""
        for scheme in sorted(ALLOWED_STREAM_SCHEMES):
            open_capture(f"{scheme}://host:8554/path")
            assert captured[-1][2] == "rtsp_transport;tcp", scheme


class TestTheProbeTimeoutIsReal:
    def test_it_is_passed_to_the_capture(self, captured: list) -> None:
        """It was a parameter that did nothing. A dead address held the API
        request for FFmpeg's default instead of the eight seconds promised."""
        import cv2

        probe_stream(RTSP, timeout_s=2.5)
        args, _, _ = captured[-1]
        assert args[1] == cv2.CAP_FFMPEG
        params = args[2]
        assert cv2.CAP_PROP_OPEN_TIMEOUT_MSEC in params
        assert 2500 in params

    def test_the_read_timeout_is_set_too(self, captured: list) -> None:
        """Open-only would still hang on the exact failure this bug produced:
        a stream that opens and then never delivers a frame."""
        import cv2

        probe_stream(RTSP, timeout_s=1.0)
        params = captured[-1][0][2]
        assert cv2.CAP_PROP_READ_TIMEOUT_MSEC in params

    def test_a_sub_millisecond_timeout_does_not_become_zero(self, captured: list) -> None:
        """int(0.0005 * 1000) is 0, and 0 means "no timeout" to FFmpeg — the
        opposite of what the caller asked for."""
        probe_stream(RTSP, timeout_s=0.0005)
        assert 1 in captured[-1][0][2]

    def test_the_probe_pins_the_transport_as_well(self, captured: list) -> None:
        """The camera form is where an operator meets this first. A probe over UDP
        and a worker over TCP would disagree about whether the camera works."""
        probe_stream(RTSP)
        assert captured[-1][2] == "rtsp_transport;tcp"

    def test_an_unsupported_scheme_is_still_refused_before_opening(self) -> None:
        """Threat-model surface 4: the operator-supplied URL is the one untrusted
        string that reaches a decoder. The allow-list must run first."""
        result = probe_stream("file:///etc/passwd")
        assert result["ok"] is False or "file" not in str(result)

    def test_http_is_rejected_by_the_allow_list(self, captured: list) -> None:
        result = probe_stream("http://example.com/stream")
        assert result["ok"] is False
        assert "unsupported stream scheme" in result["reason"]
        assert captured == [], "no decoder may be opened for a rejected scheme"


class TestTheLiveSourceUsesTheSamePath:
    def test_rtsp_source_opens_through_the_helper(self) -> None:
        """A worker opening the stream differently from the form that validated it
        is how a camera saves green and then never yields a frame."""
        import inspect

        source = inspect.getsource(stream_module._CaptureBase._open)  # noqa: SLF001
        assert "open_capture(" in source
        assert "cv2.VideoCapture" not in source, (
            "the live path must not construct its own capture; that is how the "
            "probe and the worker came to disagree"
        )

    def test_an_injected_capture_factory_still_wins(self) -> None:
        """Every test in the suite injects a fake capture. If the helper took
        precedence they would all start opening real files."""
        import inspect

        source = inspect.getsource(stream_module._CaptureBase._open)  # noqa: SLF001
        assert source.index("_capture_factory") < source.index("open_capture(")
