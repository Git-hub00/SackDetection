"""SAC-68 · FS-106: connecting a CCTV camera and a phone, and saying which one answered.

FS-106 is the id for what is under test — the two kinds, the candidate order a phone is
probed in, and the six failures each named with its own fix. FS-101 is kept beside it below
because that is the narrower sentence these probe-failure assertions were first written
against, and both are held here.

The product owner asked for this by name: "dont forget the camera connecting cctv and
the mobile camera by ip webcame". Two kinds of camera, one of which is an Android phone
running **IP Webcam**, whose endpoints differ between builds of the app.

**Why this file stands up a real HTTP server.** The claim that `cv2.VideoCapture` opens
an MJPEG HTTP URL is the load-bearing one — everything else here is arranged around it
— and it is exactly the kind of claim that is comfortable to assert and wrong. So a
threaded `http.server` serves a real `multipart/x-mixed-replace` stream of synthetic
JPEG frames, and the tests read a **frame with the dimensions those frames were encoded
at** back out of the decoder. A test that only checked "ok is True" would pass against a
function that returned `{"ok": True}` and nothing else, which is the mistake that shipped
SAC-62 with 1,349 tests passing.

The same server answers the other ways a phone fails, because those are what an operator
actually meets and each one has a *different* fix:

| what the phone does | what it means | the fix the message must name |
|---|---|---|
| nothing listening | **Start server** was never pressed | press it |
| `401` | a Login/Password is set in the app | clear them |
| `200 text/html` or `404` | this build serves a different endpoint | use the other one |
| multipart headers, no frames | it is serving, the picture is not coming | lower the resolution |

`ops/usb-to-cloud.md` records "cannot reach the camera" with no detail as the message
that wasted hours, so the failure tests assert on the **text an operator reads**, not on
a boolean.
"""

from __future__ import annotations

import http.server
import socket
import socketserver
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import cv2
import numpy as np
import pytest

from app.vision.sources import (
    AUTH_REQUIRED,
    KIND_IPWEBCAM,
    KIND_RTSP,
    NO_LISTENER,
    NOT_DECODABLE,
    NOT_VIDEO,
    TIMED_OUT,
    AddressError,
    Attempt,
    candidate_urls,
    failure_detail,
    parse_endpoint,
    redacted,
    resolve_source,
)
from app.vision.stream import RtspSource, Sampler, is_mjpeg_url, probe_mjpeg, probe_stream

#: The synthetic frames are encoded at this size, and the assertions read it back out of
#: the decoder. A different number here must make the tests fail.
FRAME_W, FRAME_H = 320, 240
BOUNDARY = "sackboundary"


def _jpeg_frames(count: int = 12) -> list[bytes]:
    """A few frames that differ from each other, so a decoded one is not a coincidence."""
    frames = []
    for index in range(count):
        image = np.full((FRAME_H, FRAME_W, 3), 24, dtype=np.uint8)
        image[:, :, 1] = (index * 17) % 256
        cv2.rectangle(image, (8, 8), (24 + index * 4, 64), (255, 255, 255), -1)
        ok, buffer = cv2.imencode(".jpg", image)
        assert ok, "the test's own encoder failed"
        frames.append(buffer.tobytes())
    return frames


FRAMES = _jpeg_frames()


@dataclass
class Phone:
    """A local stand-in for the IP Webcam app: a *server*, which is the whole point.

    `ops/phone-over-internet.md`: "IP Webcam is a *server*: something has to dial it."
    So the tests dial it, exactly as the product does.
    """

    port: int
    #: path → one of "mjpeg", "auth", "html", "silent-mjpeg". Anything absent is a 404,
    #: which is how a build that does not have that endpoint behaves.
    routes: dict[str, str] = field(default_factory=dict)

    def url(self, path: str = "") -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    @property
    def address(self) -> str:
        """What an operator types: host and port, no scheme, no path."""
        return f"127.0.0.1:{self.port}"


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server: _Server

    def log_message(self, *args: object) -> None:  # keep the test output readable
        return

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        mode = self.server.phone.routes.get(self.path.split("?", 1)[0])
        if mode is None:
            self.send_error(404, "Not Found")
            return
        if mode == "auth":
            # What IP Webcam does when a Login/Password is set in the app.
            self.send_response(401, "Unauthorized")
            self.send_header("WWW-Authenticate", 'Basic realm="IP Webcam"')
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>401</html>")
            return
        if mode == "html":
            # The app's own index page: a server that is up, on the wrong endpoint.
            body = b"<html><body>IP Webcam</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.end_headers()
        if mode == "silent-mjpeg":
            # Headers that promise video and then no picture at all.
            time.sleep(1.5)
            return
        try:
            # Endless, because the app it stands in for is: "the body of an MJPEG
            # response never ends on its own" (see the OSError below, which is how
            # every caller here finishes). It used to stop after 20 passes over
            # FRAMES, and against a long-running reader — the live relay serving a
            # browser, rather than a probe taking one frame — that end-of-body is a
            # dropped connection: the source reconnects, and the gap it leaves in the
            # picture reads as a fault in the relay instead of an artifact of the
            # stand-in. A phone streams until somebody stops it, so this does too.
            while True:
                for jpeg in FRAMES:
                    self.wfile.write(f"--{BOUNDARY}\r\n".encode())
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(b"Content-Length: %d\r\n\r\n" % len(jpeg))
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.005)
        except OSError:
            # The client closed the stream, which every caller here does: the body of
            # an MJPEG response never ends on its own.
            return


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    phone: Phone


def _serve(routes: dict[str, str]) -> Iterator[Phone]:
    server = _Server(("127.0.0.1", 0), _Handler)
    phone = Phone(port=server.server_address[1], routes=routes)
    server.phone = phone
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield phone
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def phone() -> Iterator[Phone]:
    """A phone with **Start server** pressed, serving both MJPEG endpoints."""
    yield from _serve({"/video": "mjpeg", "/videofeed": "mjpeg"})


@pytest.fixture
def old_build_phone() -> Iterator[Phone]:
    """An older build: no `/video`, only `/videofeed` (`ops/usb-to-cloud.md`)."""
    yield from _serve({"/videofeed": "mjpeg"})


@pytest.fixture
def locked_phone() -> Iterator[Phone]:
    """A phone with a Login/Password set in the app, which breaks capture."""
    yield from _serve({"/video": "auth", "/videofeed": "auth"})


@pytest.fixture
def wrong_app_phone() -> Iterator[Phone]:
    """Something on the port answers, with a web page rather than a picture."""
    yield from _serve({"/video": "html", "/videofeed": "html"})


@pytest.fixture
def silent_phone() -> Iterator[Phone]:
    """Serving, promising MJPEG, and sending no picture."""
    yield from _serve({"/video": "silent-mjpeg", "/videofeed": "silent-mjpeg"})


@pytest.fixture
def dead_port() -> Iterator[int]:
    """A port with nothing on it: the app installed but never started."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    yield port


@pytest.fixture
def sleeping_phone() -> Iterator[int]:
    """Accepts the connection and then says nothing — a phone that went to sleep."""
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    # A timeout rather than a blocking accept, so closing the listener is not the only
    # thing that can end this thread — on Linux it does not reliably wake `accept()`.
    listener.settimeout(0.1)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            held.append(connection)

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        for connection in held:
            connection.close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# What the operator typed
# ---------------------------------------------------------------------------


class TestTheAddressAnOperatorTyped:
    """All three forms get typed, so all three have to work."""

    def test_a_bare_address_gets_ip_webcams_own_port(self) -> None:
        assert parse_endpoint("192.168.1.42") == parse_endpoint("192.168.1.42:8080")
        assert str(parse_endpoint("192.168.1.42")) == "192.168.1.42:8080"

    def test_a_port_that_was_typed_is_the_port_used(self) -> None:
        endpoint = parse_endpoint("192.168.1.42:8081")
        assert (endpoint.host, endpoint.port) == ("192.168.1.42", 8081)

    def test_a_whole_url_copied_out_of_the_app_works(self) -> None:
        endpoint = parse_endpoint("http://192.168.1.42:8080/video")
        assert (endpoint.host, endpoint.port) == ("192.168.1.42", 8080)

    def test_a_url_without_its_scheme_works(self) -> None:
        """`192.168.1.42:8080/video` parses as a *path* to urlsplit, not a host."""
        endpoint = parse_endpoint("192.168.1.42:8080/video")
        assert (endpoint.host, endpoint.port) == ("192.168.1.42", 8080)

    def test_an_rtsp_url_for_the_same_phone_works(self) -> None:
        endpoint = parse_endpoint("rtsp://192.168.1.42:8080/h264_ulaw.sdp")
        assert (endpoint.host, endpoint.port) == ("192.168.1.42", 8080)

    def test_surrounding_whitespace_is_ignored(self) -> None:
        assert str(parse_endpoint("  192.168.1.42:8080  ")) == "192.168.1.42:8080"

    def test_a_url_with_no_port_still_means_the_phone(self) -> None:
        """The field is the phone's address. `http://host/` on a phone is a dropped
        `:8080` far more often than a real server on port 80."""
        assert parse_endpoint("http://192.168.1.42/video").port == 8080

    def test_an_ipv6_address_keeps_its_brackets(self) -> None:
        endpoint = parse_endpoint("[fe80::1]:8080")
        assert endpoint.host == "fe80::1"
        assert str(endpoint) == "[fe80::1]:8080"

    def test_credentials_are_refused_and_the_reason_names_the_app(self) -> None:
        """`ops/usb-to-cloud.md`: leave Login and Password blank. Dropping them
        silently would produce the 401 later with nothing to connect it to."""
        with pytest.raises(AddressError) as raised:
            parse_endpoint("http://admin:secret@192.168.1.42:8080/video")
        message = str(raised.value)
        assert "Login and Password" in message
        # Absent from the WHOLE message, with no carve-out. The previous form of this
        # assertion excised the echoed address before searching it, which meant the test
        # passed while the password sat inside the string it had just deleted — and that
        # string reaches an HTTP response body and structlog on a stack with no login of
        # its own, whose port 80 answers the internet.
        assert "secret" not in message
        assert "admin" not in message
        # The host and port still have to be there: an operator trying several addresses
        # has to be able to tell which one was refused.
        assert "192.168.1.42:8080" in message

    def test_a_password_containing_at_and_colon_is_still_redacted(self) -> None:
        """The case a substring removal leaks.

        `p$s@w:rd` contains both delimiters `urlsplit` uses, so any redaction that edits
        the raw text rather than rebuilding from the parse will leave part of it behind —
        which is the shape of redaction bug that leaks the thing it was written to hide.
        """
        with pytest.raises(AddressError) as raised:
            parse_endpoint("admin:p$s@w:rd@10.1.2.3:8080")
        message = str(raised.value)
        for fragment in ("p$s", "w:rd", "admin"):
            assert fragment not in message, f"{fragment!r} survived redaction"
        assert "10.1.2.3:8080" in message

    def test_a_username_with_no_password_is_refused_and_redacted_too(self) -> None:
        """Half a credential is still a credential, and still names the operator."""
        with pytest.raises(AddressError) as raised:
            parse_endpoint("http://admin@192.168.1.42:8080")
        message = str(raised.value)
        assert "admin" not in message
        assert "192.168.1.42:8080" in message

    @pytest.mark.parametrize("bad", ["", "   ", "http://", "192.168.1.42:notaport", ":8080"])
    def test_an_unusable_address_is_refused_with_a_reason(self, bad: str) -> None:
        with pytest.raises(AddressError) as raised:
            parse_endpoint(bad)
        assert str(raised.value)


class TestNoFailureMessageEchoesACredential:
    """RTSP is the case that matters, and it is the one that was leaking.

    A CCTV camera's URL legitimately carries `user:pass@` — `resolve_source` accepts one and
    never inspects RTSP first, precisely so a server that 401s an unauthenticated DESCRIBE
    cannot get a working camera rejected with "clear the password". So the addresses most
    likely to hold a credential are exactly the ones this product is built to accept, and
    every failure message quoting one back published it to an HTTP body on a stack with no
    authentication of its own, and to structlog.
    """

    def test_an_rtsp_credential_is_redacted_from_the_failure_detail(self) -> None:
        detail = failure_detail(
            KIND_RTSP,
            "rtsp://cctv:s3cret@10.0.0.5:554/ch1",
            (
                Attempt(
                    url="rtsp://cctv:s3cret@10.0.0.5:554/ch1",
                    ok=False,
                    failure="unopenable",
                    detail="the stream could not be opened",
                ),
            ),
        )
        assert "s3cret" not in detail
        assert "cctv" not in detail
        # The host, port and path survive: an operator with several cameras has to be able
        # to tell which one failed, and the path is how they tell two channels apart.
        assert "10.0.0.5:554/ch1" in detail

    def test_a_password_holding_both_delimiters_is_redacted(self) -> None:
        """The case a substring removal leaks."""
        url = "rtsp://admin:p$s@w:rd@10.0.0.5:554/Streaming/101"
        detail = failure_detail(
            KIND_RTSP,
            url,
            (
                Attempt(
                    url=url, ok=False, failure="unopenable", detail="the stream could not be opened"
                ),
            ),
        )
        for fragment in ("p$s", "w:rd", "admin"):
            assert fragment not in detail, f"{fragment!r} survived redaction"
        assert "10.0.0.5:554/Streaming/101" in detail

    def test_an_ip_webcam_message_names_every_candidate_without_credentials(self) -> None:
        """The numbered list is the diagnostic; it must stay complete AND clean."""
        attempts = tuple(
            Attempt(url=url, ok=False, failure="refused", detail="nothing is listening")
            for url in (
                "http://user:pw@192.168.1.42:8080/video",
                "http://user:pw@192.168.1.42:8080/videofeed",
                "rtsp://user:pw@192.168.1.42:8080/h264_ulaw.sdp",
            )
        )
        detail = failure_detail(KIND_IPWEBCAM, "192.168.1.42:8080", attempts)
        assert "pw" not in detail.replace("192.168.1.42", "")
        assert "user" not in detail
        for suffix in ("/video", "/videofeed", "/h264_ulaw.sdp"):
            assert suffix in detail, f"{suffix} dropped from the candidate list"

    def test_a_username_with_no_password_is_redacted_too(self) -> None:
        """The case that separates rebuilding from editing, and the reason for rebuilding.

        A substring form — `url.replace(f"{username}:{password}@", "...@")` — looks for
        `operator:@`, which is not in the string, so it silently returns the URL untouched
        and the account name survives. It passes every other test in this class, because
        wherever both a username and a password exist `urlsplit` hands back exactly the
        substring that is present.

        An account name alone is worth hiding: it is half a credential, it names a person,
        and on a system with no login of its own it is the half an attacker does not have to
        guess.
        """
        url = "rtsp://operator@10.0.0.5:554/ch1"
        assert "operator" not in redacted(url)
        assert "10.0.0.5:554/ch1" in redacted(url)
        detail = failure_detail(
            KIND_RTSP,
            url,
            (Attempt(url=url, ok=False, failure="unopenable", detail="could not be opened"),),
        )
        assert "operator" not in detail

    def test_an_address_with_no_credential_is_passed_through_unchanged(self) -> None:
        """No second code path deciding whether to redact — so this must be a no-op."""
        assert redacted("rtsp://10.0.0.5:554/ch1") == "rtsp://10.0.0.5:554/ch1"
        assert redacted("http://192.168.1.42:8080/video") == "http://192.168.1.42:8080/video"


class TestTheCandidatesAndTheirOrder:
    def test_the_three_candidates_are_in_the_documented_order(self) -> None:
        """Decreasing reliability, which is a fact about the app: `/video` is the
        MJPEG stream every build serves, `/videofeed` is the older name, and RTSP
        exists only when it is switched on in the app's settings."""
        assert candidate_urls(KIND_IPWEBCAM, "192.168.1.42") == [
            "http://192.168.1.42:8080/video",
            "http://192.168.1.42:8080/videofeed",
            "rtsp://192.168.1.42:8080/h264_ulaw.sdp",
        ]

    def test_a_typed_port_reaches_every_candidate(self) -> None:
        assert candidate_urls(KIND_IPWEBCAM, "10.0.0.9:8099") == [
            "http://10.0.0.9:8099/video",
            "http://10.0.0.9:8099/videofeed",
            "rtsp://10.0.0.9:8099/h264_ulaw.sdp",
        ]

    def test_an_unknown_kind_is_refused_rather_than_guessed(self) -> None:
        with pytest.raises(AddressError, match="unknown camera kind"):
            candidate_urls("USB", "192.168.1.42")


# ---------------------------------------------------------------------------
# The load-bearing claim, against a real server
# ---------------------------------------------------------------------------


class TestOpenCvReallyOpensAnMjpegHttpUrl:
    """The claim the contract asked to be verified rather than asserted (§4)."""

    def test_a_real_frame_comes_back_at_the_expected_size(self, phone: Phone) -> None:
        probe = probe_mjpeg(phone.url("/video"), timeout_s=8.0)
        assert probe["ok"] is True, probe
        assert (probe["width"], probe["height"]) == (FRAME_W, FRAME_H)

    def test_the_live_source_yields_a_decoded_frame_from_the_same_url(self, phone: Phone) -> None:
        """Not the probe — the class the camera worker actually runs. This is what
        makes a phone a camera the worker can count from without any change to it.
        """
        source = RtspSource(
            phone.url("/video"),
            sampler=Sampler(pipeline_fps=12),
            read_timeout_s=8.0,
            max_reconnects=0,
        )
        frames = source.frames()
        try:
            frame = next(frames)
        finally:
            frames.close()
            source.close()
        assert frame.image.shape[:2] == (FRAME_H, FRAME_W)
        # The picture that came back is the picture the server sent: a white block in
        # the top-left corner on a dark ground. Shape alone would pass against any
        # frame of the right size, including a blank one.
        assert frame.image[30, 12].min() > 180, "the white block the server drew is missing"
        assert frame.image[200, 300].min() < 120, "the dark ground came back white"
        assert source.health.offline is False

    def test_the_frame_rate_is_not_invented(self, phone: Phone) -> None:
        """FFmpeg has no timestamps to read in a multipart MJPEG stream, so
        `CAP_PROP_FPS` is its own default guess — measured as 25.0 against this very
        server, whose frames are not 25 fps. Reporting it would put an invented number
        on a screen (contract §6.1), so it is reported as unknown."""
        raw = cv2.VideoCapture(phone.url("/video"), cv2.CAP_FFMPEG)
        try:
            guessed = raw.get(cv2.CAP_PROP_FPS)
        finally:
            raw.release()
        assert guessed, "if FFmpeg stops guessing a rate, this test's premise is gone"
        assert probe_mjpeg(phone.url("/video"), timeout_s=8.0)["fps"] is None

    def test_the_resolver_stores_the_candidate_that_answered(self, phone: Phone) -> None:
        resolution = resolve_source(KIND_IPWEBCAM, phone.address)
        assert resolution.ok is True, resolution.detail
        assert resolution.url == phone.url("/video")
        assert (resolution.width, resolution.height) == (FRAME_W, FRAME_H)
        assert resolution.detail.startswith(phone.url("/video"))
        assert f"{FRAME_W}x{FRAME_H}" in resolution.detail
        assert [attempt.ok for attempt in resolution.attempts] == [True]

    def test_the_stored_url_is_one_the_live_source_will_accept(self, phone: Phone) -> None:
        """A resolver that returned a URL the worker then refuses would save a camera
        that can never come up — the blank-screen failure `ops/` warns about, moved
        one step later."""
        resolution = resolve_source(KIND_IPWEBCAM, phone.address)
        assert resolution.url is not None
        assert is_mjpeg_url(resolution.url)
        RtspSource(resolution.url, sampler=Sampler(pipeline_fps=12), max_reconnects=0)

    def test_a_whole_url_and_a_bare_address_resolve_to_the_same_place(self, phone: Phone) -> None:
        typed_bare = resolve_source(KIND_IPWEBCAM, phone.address)
        typed_url = resolve_source(KIND_IPWEBCAM, phone.url("/video"))
        assert typed_bare.url == typed_url.url == phone.url("/video")


class TestTheFallbackOrder:
    def test_an_older_build_is_found_on_videofeed(self, old_build_phone: Phone) -> None:
        resolution = resolve_source(KIND_IPWEBCAM, old_build_phone.address)
        assert resolution.ok is True, resolution.detail
        assert resolution.url == old_build_phone.url("/videofeed")
        assert (resolution.width, resolution.height) == (FRAME_W, FRAME_H)

    def test_the_endpoint_that_did_not_exist_is_still_reported(
        self, old_build_phone: Phone
    ) -> None:
        """Success is not silence about what was ruled out: an operator comparing two
        phones needs to see that one of them answers on the older endpoint."""
        resolution = resolve_source(KIND_IPWEBCAM, old_build_phone.address)
        tried = [(attempt.url, attempt.ok, attempt.failure) for attempt in resolution.attempts]
        assert tried == [
            (old_build_phone.url("/video"), False, NOT_VIDEO),
            (old_build_phone.url("/videofeed"), True, None),
        ]
        assert "404" in resolution.attempts[0].detail
        assert old_build_phone.url("/video") in resolution.detail

    def test_the_working_endpoint_wins_and_the_rtsp_one_is_never_dialled(
        self, phone: Phone
    ) -> None:
        """The order is a cost as well as a preference: nothing should touch the RTSP
        endpoint of a phone that is already serving MJPEG."""
        dialled: list[str] = []

        def watching_inspect(url: str, *, timeout_s: float) -> Attempt:
            dialled.append(url)
            from app.vision.sources import inspect_endpoint

            return inspect_endpoint(url, timeout_s=timeout_s)

        resolution = resolve_source(KIND_IPWEBCAM, phone.address, inspect=watching_inspect)
        assert resolution.url == phone.url("/video")
        assert dialled == [phone.url("/video")]

    def test_the_rtsp_endpoint_can_win_and_says_so(self) -> None:
        """A phone with RTSP switched on in the app and neither MJPEG endpoint
        serving. There is no RTSP server in this environment, so the two network
        steps are stubbed — but the ordering, the stored URL and the reported reasons
        are the code's own."""
        rtsp = "rtsp://192.168.1.42:8080/h264_ulaw.sdp"

        def inspect(url: str, *, timeout_s: float) -> Attempt:
            if url == rtsp:
                return Attempt(url=url, ok=True, detail="answered RTSP 200", status=200)
            return Attempt(
                url=url,
                ok=False,
                failure=NOT_VIDEO,
                detail="answered HTTP 404 Not Found",
                status=404,
            )

        resolution = resolve_source(
            KIND_IPWEBCAM,
            "192.168.1.42",
            inspect=inspect,
            decode=lambda url, *, timeout_s: {"ok": True, "width": 1280, "height": 720},
        )
        assert resolution.url == rtsp
        assert [attempt.ok for attempt in resolution.attempts] == [False, False, True]
        assert "404" in resolution.detail, "what was ruled out is part of the answer"


# ---------------------------------------------------------------------------
# The three failures that must never be conflated
# ---------------------------------------------------------------------------


class TestNothingIsListening:
    def test_every_candidate_is_named_with_how_it_failed(self, dead_port: int) -> None:
        """ "cannot reach the camera" with no detail is what `ops/usb-to-cloud.md`
        records as having wasted hours."""
        resolution = resolve_source(KIND_IPWEBCAM, f"127.0.0.1:{dead_port}", connect_timeout_s=1.0)
        assert resolution.ok is False
        assert resolution.url is None, "a camera must never be left pointing at a guess"
        assert [attempt.url for attempt in resolution.attempts] == [
            f"http://127.0.0.1:{dead_port}/video",
            f"http://127.0.0.1:{dead_port}/videofeed",
            f"rtsp://127.0.0.1:{dead_port}/h264_ulaw.sdp",
        ]
        for attempt in resolution.attempts:
            assert attempt.failure == NO_LISTENER
            assert attempt.url in resolution.detail
            assert attempt.detail in resolution.detail
        assert "Tried 3 addresses" in resolution.detail

    def test_the_message_names_pressing_start_server(self, dead_port: int) -> None:
        """The app is a server, not a publisher: until **Start server** is pressed
        nothing is listening at all (`ops/usb-camera.md`, `ops/phone-over-internet.md`).
        """
        detail = resolve_source(
            KIND_IPWEBCAM, f"127.0.0.1:{dead_port}", connect_timeout_s=1.0
        ).detail
        assert "Start server" in detail
        assert "connection refused" in detail
        assert "password" not in detail.lower(), "the wrong fix sends somebody to the wrong screen"

    def test_no_decoder_is_opened_for_an_address_that_never_answered(
        self, dead_port: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The bound that matters for a sleeping phone: the decoder is the slow part
        and it is never reached."""
        opened: list[str] = []
        monkeypatch.setattr(
            "app.vision.sources.decode_endpoint",
            lambda url, **_: opened.append(url) or {"ok": False},
        )
        resolve_source(KIND_IPWEBCAM, f"127.0.0.1:{dead_port}", connect_timeout_s=1.0)
        assert opened == []


class TestAPasswordIsSetInTheApp:
    def test_the_fix_is_clearing_it_and_not_starting_the_server(self, locked_phone: Phone) -> None:
        """`ops/usb-to-cloud.md`: "no video stream could be opened — a
        username/password is set in IP Webcam. Clear both."""
        resolution = resolve_source(KIND_IPWEBCAM, locked_phone.address, connect_timeout_s=2.0)
        assert resolution.ok is False
        assert resolution.attempts[0].failure == AUTH_REQUIRED
        assert resolution.attempts[0].status == 401
        assert "Clear Login and Password" in resolution.detail
        assert "Start server" not in resolution.detail

    def test_it_outranks_a_neighbour_that_merely_refused(self) -> None:
        """A 401 is the most specific thing anyone learned. If `/video` asks for a
        password and the RTSP port is simply shut, the password is the fix."""
        attempts = (
            Attempt(url="http://p:8080/video", ok=False, failure=AUTH_REQUIRED, detail="401"),
            Attempt(url="http://p:8080/videofeed", ok=False, failure=NO_LISTENER, detail="shut"),
        )
        from app.vision.sources import failure_detail

        assert "Clear Login and Password" in failure_detail(KIND_IPWEBCAM, "p:8080", attempts)


class TestSomethingAnsweredButNotWithVideo:
    def test_a_web_page_is_not_mistaken_for_a_stream(self, wrong_app_phone: Phone) -> None:
        resolution = resolve_source(KIND_IPWEBCAM, wrong_app_phone.address, connect_timeout_s=2.0)
        assert resolution.ok is False
        assert resolution.attempts[0].failure == NOT_VIDEO
        assert "text/html" in resolution.attempts[0].detail
        assert "not with video" in resolution.detail
        assert "Start server" in resolution.detail  # named as one thing to check
        assert "Clear Login and Password" not in resolution.detail

    def test_headers_that_promise_video_are_not_evidence_of_video(
        self, silent_phone: Phone
    ) -> None:
        """A `200 multipart/x-mixed-replace` is a claim; the frame is the evidence.
        This is the blank screen `ops/usb-to-cloud.md` warns about, and it must not
        save as a working camera."""
        resolution = resolve_source(
            KIND_IPWEBCAM, silent_phone.address, connect_timeout_s=2.0, decode_timeout_s=0.5
        )
        assert resolution.ok is False
        assert resolution.url is None
        assert resolution.attempts[0].failure == NOT_DECODABLE
        assert "multipart/x-mixed-replace" in resolution.attempts[0].detail
        assert "no frame could be decoded" in resolution.attempts[0].detail

    def test_a_port_that_answers_nothing_at_all_is_not_a_listener_failure(
        self, sleeping_phone: int
    ) -> None:
        """Accepted and then silent. "Nothing is listening" would be a lie — something
        is — and the fix is on the phone's screen, not in the app's settings."""
        started = time.monotonic()
        resolution = resolve_source(
            KIND_IPWEBCAM, f"127.0.0.1:{sleeping_phone}", connect_timeout_s=1.0
        )
        elapsed = time.monotonic() - started
        assert resolution.ok is False
        assert {attempt.failure for attempt in resolution.attempts} == {TIMED_OUT}
        assert "did not answer within 1s" in resolution.detail
        assert "awake" in resolution.detail
        assert elapsed < 10, f"the probe must be bounded; took {elapsed:.1f}s"


class TestTheProbeCannotHang:
    def test_a_decoder_pointed_at_a_silent_listener_gives_up(self, sleeping_phone: int) -> None:
        """The timeout is real, not decorative: FFmpeg honours
        `CAP_PROP_OPEN_TIMEOUT_MSEC` on an HTTP URL. Without this a phone that went to
        sleep mid-connection holds the worker."""
        started = time.monotonic()
        probe = probe_mjpeg(f"http://127.0.0.1:{sleeping_phone}/video", timeout_s=1.0)
        elapsed = time.monotonic() - started
        assert probe["ok"] is False
        assert elapsed < 8, f"open timeout not honoured; took {elapsed:.1f}s"

    def test_the_timeout_reaches_the_capture_for_an_mjpeg_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A parameter that reads as a bound and is passed to nothing is harder to find
        than one that is missing (SAC-40)."""
        seen: list[tuple] = []

        class _Fake:
            def __init__(self, *args: object, **kwargs: object) -> None:
                seen.append(args)

            @staticmethod
            def isOpened() -> bool:  # noqa: N802 - the cv2 name
                return False

            @staticmethod
            def release() -> None:
                return None

        monkeypatch.setattr(cv2, "VideoCapture", _Fake)
        probe_mjpeg("http://192.168.1.42:8080/video", timeout_s=2.5)
        assert seen, "no capture was constructed"
        params = seen[-1][2]
        assert cv2.CAP_PROP_OPEN_TIMEOUT_MSEC in params
        assert cv2.CAP_PROP_READ_TIMEOUT_MSEC in params
        assert 2500 in params


# ---------------------------------------------------------------------------
# The camera that already exists
# ---------------------------------------------------------------------------


class TestRtspIsUnchanged:
    """Every camera in the field has `kind='RTSP'` (contract §1 server_default), so
    "unchanged" is the requirement, not "compatible"."""

    def test_the_kind_strings_are_the_ones_the_column_stores(self) -> None:
        """Tied to the column rather than to a copy of its spelling: the whole of
        "unchanged" rests on an existing row reading `RTSP`, and two agents guessing
        differently about one string is the failure a parallel build cannot recover
        from (contract preamble)."""
        from app.models.tables import Camera

        assert (KIND_RTSP, KIND_IPWEBCAM) == ("RTSP", "IPWEBCAM")
        column = Camera.__table__.c.kind
        assert column.nullable is False
        assert KIND_RTSP in str(column.server_default.arg), (
            "every camera that exists takes this default, and this module's RTSP path "
            "is what it selects"
        )

    def test_an_rtsp_camera_has_exactly_one_candidate_and_it_is_what_was_typed(self) -> None:
        typed = "rtsp://admin:secret@10.0.0.5:554/Streaming/Channels/101"
        assert candidate_urls(KIND_RTSP, typed) == [typed]

    def test_no_port_is_invented_for_an_rtsp_camera(self) -> None:
        assert candidate_urls(KIND_RTSP, "rtsp://mediamtx:8554/phone/live") == [
            "rtsp://mediamtx:8554/phone/live"
        ]
        assert candidate_urls(KIND_RTSP, "rtsp://cam/1") == ["rtsp://cam/1"]

    def test_it_is_probed_by_probe_stream_with_the_same_timeout_as_before(self) -> None:
        """`probe_stream(timeout_s=8.0)` is what the camera form has always called.
        A shorter one here would fail a slow camera that used to save."""
        calls: list[tuple[str, float]] = []
        resolution = resolve_source(
            KIND_RTSP,
            "rtsp://cam/1",
            decode=lambda url, *, timeout_s: (
                calls.append((url, timeout_s)) or {"ok": True, "width": 1920, "height": 1080}
            ),
        )
        assert calls == [("rtsp://cam/1", 8.0)]
        assert resolution.ok is True
        assert resolution.url == "rtsp://cam/1"

    def test_it_is_never_inspected_first(self) -> None:
        """A CCTV URL carries its credentials, and an unauthenticated `DESCRIBE` to
        such a camera is answered 401 — which would refuse a camera that works with
        advice about clearing a password it needs."""

        def explode(url: str, *, timeout_s: float) -> Attempt:
            raise AssertionError(f"an RTSP camera must not be inspected: {url}")

        resolution = resolve_source(
            KIND_RTSP,
            "rtsp://admin:secret@10.0.0.5:554/ch1",
            inspect=explode,
            decode=lambda url, *, timeout_s: {"ok": True, "width": 1920, "height": 1080},
        )
        assert resolution.ok is True

    def test_a_failure_says_nothing_about_ip_webcam(self) -> None:
        resolution = resolve_source(
            KIND_RTSP,
            "rtsp://cam/1",
            decode=lambda url, *, timeout_s: {
                "ok": False,
                "reason": "the stream could not be opened",
            },
        )
        assert resolution.ok is False
        assert resolution.url is None
        assert (
            resolution.detail == "rtsp://cam/1 could not be opened: the stream could not be opened."
        )
        assert "IP Webcam" not in resolution.detail
        assert "Start server" not in resolution.detail

    def test_probe_stream_still_refuses_a_bare_http_url(self) -> None:
        """The allow-list in `probe_stream` is a security control (threat-model
        surface 4). Widening the live source for MJPEG must not have widened this."""
        result = probe_stream("http://example.com/stream")
        assert result["ok"] is False
        assert "unsupported stream scheme" in result["reason"]

    def test_probe_mjpeg_refuses_anything_but_the_two_endpoints(self) -> None:
        for url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://example.com/stream",
            "file:///etc/passwd",
            "rtsp://cam/1",
        ):
            assert probe_mjpeg(url)["ok"] is False

    def test_the_live_source_still_refuses_everything_but_rtsp_and_the_two_paths(self) -> None:
        for bad in (
            "file:///etc/hostname",
            "http://169.254.169.254/latest/meta-data/",
            "http://169.254.169.254/",
            "concat:/etc/passwd",
            "",
        ):
            with pytest.raises(ValueError, match="unsupported stream scheme"):
                RtspSource(bad, sampler=Sampler(pipeline_fps=12))
        for good in (
            "rtsp://cam/1",
            "rtsps://cam/1",
            "http://192.168.1.42:8080/video",
            "http://192.168.1.42:8080/videofeed",
            "https://192.168.1.42:8080/video",
        ):
            RtspSource(good, sampler=Sampler(pipeline_fps=12))

    def test_is_mjpeg_url_is_about_the_path_and_not_only_the_scheme(self) -> None:
        assert is_mjpeg_url("http://192.168.1.42:8080/video") is True
        assert is_mjpeg_url("http://192.168.1.42:8080/video/") is True
        assert is_mjpeg_url("http://192.168.1.42:8080/videofeed") is True
        assert is_mjpeg_url("http://192.168.1.42:8080/shot.jpg") is False
        assert is_mjpeg_url("http://192.168.1.42:8080/") is False
        assert is_mjpeg_url("rtsp://192.168.1.42:8080/video") is False


class TestTheOfflineAndUnreachableSplitSurvives:
    """SAC-47/48 drew a deliberate line between "cannot be reached" and "reachable,
    nothing publishing yet". A phone URL must land on the right side of it."""

    def test_the_reachability_probe_uses_the_phones_port(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[tuple[str, int]] = []

        class _Connection:
            def __enter__(self) -> _Connection:
                return self

            def __exit__(self, *_: object) -> None:
                return None

        def fake_create_connection(address: tuple[str, int], timeout: float = 0.0) -> _Connection:
            asked.append(address)
            return _Connection()

        monkeypatch.setattr(socket, "create_connection", fake_create_connection)
        for url, expected in (
            ("http://192.168.1.42:8080/video", ("192.168.1.42", 8080)),
            ("http://192.168.1.42/video", ("192.168.1.42", 80)),
            ("https://192.168.1.42/video", ("192.168.1.42", 443)),
            ("rtsp://cam/1", ("cam", 554)),
            ("rtsps://cam/1", ("cam", 322)),
        ):
            source = RtspSource(url, sampler=Sampler(pipeline_fps=12))
            assert source.endpoint_reachable() is True
            assert asked[-1] == expected, url

    def test_a_serving_phone_is_reachable(self, phone: Phone) -> None:
        source = RtspSource(phone.url("/video"), sampler=Sampler(pipeline_fps=12))
        assert source.endpoint_reachable() is True

    def test_a_phone_with_the_server_stopped_is_not(self, dead_port: int) -> None:
        source = RtspSource(
            f"http://127.0.0.1:{dead_port}/video",
            sampler=Sampler(pipeline_fps=12),
            probe_timeout_s=1.0,
        )
        assert source.endpoint_reachable() is False


class TestWhatTheCallerGetsBack:
    def test_the_test_route_shape_carries_the_attempts(self, old_build_phone: Phone) -> None:
        """`POST /api/cameras/{id}/test -> {ok, detail, width?, height?, fps?}`
        (contract §3). The attempts ride along because a caller that drops them turns
        this back into "cannot reach the camera"."""
        payload = resolve_source(KIND_IPWEBCAM, old_build_phone.address).as_dict()
        assert payload["ok"] is True
        assert payload["url"] == old_build_phone.url("/videofeed")
        assert (payload["width"], payload["height"]) == (FRAME_W, FRAME_H)
        assert payload["fps"] is None
        assert [attempt["url"] for attempt in payload["attempts"]] == [
            old_build_phone.url("/video"),
            old_build_phone.url("/videofeed"),
        ]
        assert payload["attempts"][0]["failure"] == NOT_VIDEO

    def test_the_probe_payload_is_the_one_cameras_probe_stores(self, phone: Phone) -> None:
        resolution = resolve_source(KIND_IPWEBCAM, phone.address)
        assert resolution.probe["ok"] is True
        assert "probed_at" in resolution.probe
        assert resolution.below_floor is True, (
            "720p or smaller with an unknown rate is below the FS-102 floor, and this "
            "phone is 320x240"
        )
