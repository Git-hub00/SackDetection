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

import errno
import http.server
import re
import socket
import socketserver
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

import cv2
import numpy as np
import pytest

from app.vision.sources import (
    AUTH_REQUIRED,
    CONNECT_TIMEOUT_S,
    DECODE_TIMEOUT_S,
    FIXES,
    KIND_IPWEBCAM,
    KIND_RTSP,
    KIND_SCHEMES,
    KIND_WORDS,
    KINDS,
    NO_LISTENER,
    NOT_DECODABLE,
    NOT_VIDEO,
    PUSH_ROUTE_DOC,
    RTSP_FIXES,
    TIMED_OUT,
    UNREACHABLE,
    UNRESOLVED,
    AddressError,
    Attempt,
    Failure,
    Resolution,
    accepts,
    candidate_urls,
    connect_only,
    failure_detail,
    kind_that_fits,
    parse_endpoint,
    redacted,
    resolve_source,
    well_formed,
    without_credentials,
    wrong_kind_advice,
)
from app.vision.stream import (
    ALLOWED_STREAM_SCHEMES,
    RtspSource,
    Sampler,
    is_mjpeg_url,
    probe_mjpeg,
    probe_stream,
)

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


def without_the_port(detail: str, port: int) -> str:
    """`detail` with the ephemeral port's digits blanked, so an assertion about a STATUS
    CODE cannot be answered by the digits of a randomly-chosen port.

    SAC-136, raised as latent on 1 September and fired for real in CI on the 2nd: the
    assertion `"401" not in resolution.detail` failed because the port drawn was **40183**,
    and the detail quotes the URL. Measured: **158 of the 28,232 ports** in Linux's default
    ephemeral range (32768-60999, read from `/proc/sys/net/ipv4/ip_local_port_range`)
    contain `401` — 0.56%, about 1 run in 179.

    The mirror image is the same arithmetic and worse consequences, because it is silent:
    `assert "404" in detail` PASSES on a port containing `404` even if the product stopped
    saying 404 at all. A flaky red test gets investigated; a flaky green one does not.

    Blanking the port rather than the whole URL keeps the rest of the message under
    assertion — the tests still check what the operator is actually told.
    """
    return detail.replace(str(port), "<port>")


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


#: RFC 5737 documentation space. Nothing routes it, so dialling it is answered by an ICMP
#: unreachable or by nothing at all — and those are exactly the two things the mill owner
#: met (`No route to host` from a laptop, a silent blackhole from inside Azure). A real
#: address rather than a monkeypatched socket, because the defect *was* a real network
#: condition being read as a wrong password.
BLACKHOLE = "192.0.2.99"

#: Small enough to keep the suite quick, large enough that a handshake to loopback wins the
#: race comfortably. Passed explicitly everywhere; the shipped default is bounded by
#: `test_site_api.py::test_the_shipped_probe_timeouts_are_bounded`.
QUICK_CONNECT_S = 0.4


@dataclass
class Cctv:
    """A stand-in for a CCTV camera, recording every byte anything sends it.

    Answers `RTSP/1.0 401 Unauthorized` to anything it is asked, which is the behaviour the
    whole design is built around: an unauthenticated `DESCRIBE` to a real camera is answered
    401, so a probe that inspected first would refuse a perfectly working camera with "clear
    the password".

    It records `heard` so "no `DESCRIBE` was sent" can be asserted against **the bytes that
    arrived at the camera**, not against which function the code called. A test that checked
    the call would pass against a `DESCRIBE` sent from anywhere else.
    """

    port: int
    heard: list[bytes] = field(default_factory=list)

    @property
    def bytes_received(self) -> int:
        return sum(len(chunk) for chunk in self.heard)


@pytest.fixture
def rtsp_camera() -> Iterator[Cctv]:
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    # A timeout rather than a blocking accept, for the reason `sleeping_phone` gives: on
    # Linux closing the listener does not reliably wake `accept()`.
    listener.settimeout(0.1)
    camera = Cctv(port=listener.getsockname()[1])
    held: list[socket.socket] = []
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            held.append(connection)
            connection.settimeout(0.5)
            try:
                chunk = connection.recv(4096)
            except OSError:
                continue
            if not chunk:
                # The connection was opened and closed without a word, which is what a
                # connect-only check looks like from the camera's side.
                continue
            camera.heard.append(chunk)
            try:
                connection.sendall(
                    b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n"
                    b'WWW-Authenticate: Digest realm="camera", nonce="x"\r\n\r\n'
                )
            except OSError:
                continue

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield camera
    finally:
        stop.set()
        listener.close()
        for connection in held:
            connection.close()
        thread.join(timeout=5)


def _undecodable(reason: str = "the stream could not be opened") -> Any:
    """A decoder that fails the way the deployed one did, with the same words every time.

    The same reason for every address on purpose: it is what makes the fixture able to fail.
    If the three classes below still produced one sentence, the sentences would be equal and
    the difference could only have come from the classification — which is the thing under
    test and the thing that was missing.
    """

    def decode(url: str, *, timeout_s: float) -> dict[str, Any]:
        return {"ok": False, "reason": reason}

    return decode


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

    def test_a_port_typo_beside_a_password_does_not_publish_the_password(self) -> None:
        """SAC-96's fifth surface, and the one the redaction helper itself choked on.

        A port typo is the only address fault that can coexist with a *correct* password:
        the credential parses, the port does not. `parse_endpoint` quoted the whole string
        into its `AddressError`, and `unusable_address_detail` put that into a 422 body —
        `wrong_kind_advice` returns `None` for an unusable port, because an unusable port is
        unusable for every kind, so the fallback is what an operator sees.

        Worse, `redacted()` **raised `ValueError`** on this same input: it reads
        `parsed.port` outside its own `try`, and `.port` throws for a port that is not a
        number. The one helper written to make this safe threw on the one input class that
        needed it, so no amount of calling it would have helped.

        The assertion is on the absence of the secret itself, not on the presence of a
        marker: a test that asserts `"…"` is in the output passes just as happily when the
        password is sitting next to it.
        """
        with pytest.raises(AddressError) as raised:
            parse_endpoint("rtsp://admin:s3cretpw@10.0.0.5:abc/ch1")

        message = str(raised.value)
        assert "s3cretpw" not in message, f"the password survived: {message!r}"
        assert "admin" not in message
        # Still diagnostic: which address, and what was wrong with it.
        assert "10.0.0.5:abc" in message
        assert "usable port" in message

    @pytest.mark.parametrize(
        "url",
        [
            "rtsp://admin:s3cretpw@10.0.0.5:abc/ch1",
            "rtsp://admin:s3cretpw@[2001:db8::1]:abc/ch1",
            "rtsp://admin:s3cretpw@10.0.0.5:99999/ch1",
        ],
    )
    def test_redacted_never_raises_on_an_address_whose_port_is_unreadable(self, url: str) -> None:
        """A redaction helper that throws on the address it is handed is not one.

        `redacted()` claims in its own docstring to be "safe to apply everywhere", and it
        was not: every caller wrapping it in a `try` would have been the sane response, and
        no caller had one. Both classes of unreadable port are here — not a number, and a
        number too large — because `.port` raises `ValueError` for each.
        """
        out = redacted(url)

        assert "s3cretpw" not in out, f"the password survived: {out!r}"
        assert "admin" not in out
        assert "2001:db8::1" in out or "10.0.0.5" in out, "and the host still identifies it"

    #: Every credential shape redaction has to survive, as a **grid** rather than a list:
    #: each scheme RTSP is dialled over, crossed with each authority form — and crucially
    #: with an explicit port *and* without one.
    #:
    #: The portless half is the half that was missing, and its absence hid a live leak.
    #: `_authority` finds the port by reading the text after the `@`. Drop the step that
    #: strips the userinfo first and `rpartition(":")` still lands on the real port whenever
    #: one was typed — so every *ported* row here keeps redacting perfectly, while
    #:
    #:     rtsp://admin:s3cretpw@10.0.0.5/ch1  ->  rtsp://\u2026@10.0.0.5:s3cretpw@10.0.0.5
    #:
    #: publishes the password in clear **with the `\u2026@` marker still sitting in front of
    #: it**. That is why not one assertion below looks for a marker and every one of them
    #: looks for the absence of the secret: a marker-presence assertion passes, happily and
    #: silently, on that exact string. The same class of gap shipped SAC-96.
    #:
    #: Portless is not the exotic half. It is the commonest way a CCTV URL is written, and
    #: it is the shape the setup dialog itself hands the operator: `EXAMPLE_ADDRESS.RTSP` is
    #: `rtsp://192.168.1.70/stream1`, which is the `rtsp-portless-dialog-example` row.
    #:
    #: Each row is (id, url, the secret that must not appear, the diagnostic that must).
    CREDENTIAL_SHAPES = [
        ("rtsp-ported", "rtsp://admin:s3cretpw@10.0.0.5:554/ch1", "s3cretpw", "10.0.0.5:554/ch1"),
        ("rtsp-portless", "rtsp://admin:s3cretpw@10.0.0.5/ch1", "s3cretpw", "10.0.0.5/ch1"),
        (
            "rtsp-portless-dialog-example",
            "rtsp://admin:s3cretpw@192.168.1.70/stream1",
            "s3cretpw",
            "192.168.1.70/stream1",
        ),
        ("rtsps-ported", "rtsps://admin:s3cretpw@10.0.0.5:322/ch1", "s3cretpw", "10.0.0.5:322/ch1"),
        ("rtsps-portless", "rtsps://admin:s3cretpw@10.0.0.5/ch1", "s3cretpw", "10.0.0.5/ch1"),
        (
            "ipv6-ported",
            "rtsp://admin:s3cretpw@[2001:db8::1]:554/ch1",
            "s3cretpw",
            "[2001:db8::1]:554/ch1",
        ),
        (
            "ipv6-portless",
            "rtsp://admin:s3cretpw@[2001:db8::1]/ch1",
            "s3cretpw",
            "[2001:db8::1]/ch1",
        ),
        ("username-only-portless", "rtsp://operator@10.0.0.5/ch1", "operator", "10.0.0.5/ch1"),
    ]

    #: The grid, ready for `parametrize`, with the id carried as the test id.
    SHAPES = pytest.mark.parametrize(
        ("url", "secret", "diagnostic"),
        [pytest.param(u, s, d, id=i) for i, u, s, d in CREDENTIAL_SHAPES],
    )

    @SHAPES
    def test_redacted_publishes_no_part_of_the_credential(
        self, url: str, secret: str, diagnostic: str
    ) -> None:
        """`redacted()` itself, over the whole grid — ported and portless alike.

        The portless rows are the ones that were never asked. They are also the ones a
        userinfo-stripping slip leaves leaking, because a typed port accidentally covers for
        the missing strip.
        """
        out = redacted(url)

        assert secret not in out, f"the credential survived redaction: {out!r}"
        assert "admin" not in out, f"the account name survived redaction: {out!r}"
        # Still diagnostic: an operator with several cameras must be able to tell which one.
        assert diagnostic in out, f"{diagnostic!r} was lost, so the message names no camera"

    @SHAPES
    def test_no_failure_detail_publishes_any_part_of_the_credential(
        self, url: str, secret: str, diagnostic: str
    ) -> None:
        """The same grid through the sentence an operator actually reads.

        `redacted()` being correct is not the claim that matters; the claim that matters is
        that nothing reaches an HTTP body or a log line with the password in it. So the
        grid is asked of the caller too, not only of the helper.
        """
        detail = failure_detail(
            KIND_RTSP,
            url,
            (
                Attempt(
                    url=url,
                    ok=False,
                    failure="unopenable",
                    detail="the stream could not be opened",
                ),
            ),
        )

        assert secret not in detail, f"the credential reached the operator: {detail!r}"
        assert "admin" not in detail
        assert diagnostic in detail, f"{diagnostic!r} was lost from the failure detail"

    @SHAPES
    def test_a_decoder_sentence_quoting_the_url_carries_no_credential(
        self, url: str, secret: str, diagnostic: str
    ) -> None:
        """And the third path: FFmpeg's own words, which quote the address as given.

        `without_credentials` substitutes `redacted(url)` for the URL, so it inherits
        `_authority` exactly and inherits the portless gap with it.
        """
        cleaned = without_credentials(f"Could not open {url}: 401 Unauthorized", url)

        assert secret not in cleaned, f"the credential survived the decoder sentence: {cleaned!r}"
        assert "admin" not in cleaned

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
        assert "404" in without_the_port(resolution.attempts[0].detail, old_build_phone.port)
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
        """The fix an `RTSP` camera gets is its own (SAC-81). It gained one — a CCTV camera
        on a pole has fixes too — and not one word of the phone's, because "press Start
        server at the bottom of its screen" is nonsense about a camera on a pole and sends
        somebody to a screen that does not exist."""
        resolution = resolve_source(
            KIND_RTSP,
            "rtsp://cam/1",
            decode=_undecodable(),
            # Injected, so this test is about the wording and not about a name lookup.
            classify=lambda url, *, timeout_s: Attempt(
                url=url, ok=False, failure=NO_LISTENER, detail="cam:554 refused the connection"
            ),
        )
        assert resolution.ok is False
        assert resolution.url is None
        assert resolution.detail.startswith(
            "rtsp://cam/1 could not be opened: cam:554 refused the connection "
            "(the decoder said: the stream could not be opened)."
        )
        assert "IP Webcam" not in resolution.detail
        assert "Start server" not in resolution.detail
        assert "phone" not in resolution.detail.lower()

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


# ---------------------------------------------------------------------------
# SAC-81 · FS-106 — the RTSP camera finally gets a diagnosis
# ---------------------------------------------------------------------------


class TestThreeFailuresThatUsedToBeOneSentence:
    """An `RTSP` decode failure now says which of three things happened (FS-106).

    Measured on the deployed code, twice, and identical to the operator both times:

    * against an unroutable address — 13.4 s, `not_decodable`, *"the stream could not be
      opened"*, with `Connection to tcp://192.0.2.99:554 failed: No route to host`
      underneath;
    * from inside the api container against the owner's real camera on a private LAN —
      8.0 s, `not_decodable`, *"the stream could not be opened"*, with `Stream timeout
      triggered after 8012.8 ms` underneath.

    Two completely different situations, needing two different actions, arriving as one
    sentence — and that sentence is also what a wrong password, a wrong stream path and an
    unsupported codec produce.

    **Why this fixture can fail.** Every case below decodes identically: the same injected
    decoder returning the same `"the stream could not be opened"` the real one returned. So
    the difference between the sentences cannot have come from the decoder, and a build that
    still produced one sentence for all three would make them equal. A fixture where the
    right and wrong answers are the same value is the recurring hole in this project's
    tests, and this is the shape of it that mattered here.
    """

    def _resolved(self, url: str) -> Resolution:
        return resolve_source(
            KIND_RTSP, url, connect_timeout_s=QUICK_CONNECT_S, decode=_undecodable()
        )

    def test_the_three_classes_say_three_different_things(
        self, dead_port: int, rtsp_camera: Cctv
    ) -> None:
        nothing_answered = self._resolved(f"rtsp://{BLACKHOLE}:554/ch1")
        refused = self._resolved(f"rtsp://127.0.0.1:{dead_port}/ch1")
        listening = self._resolved(f"rtsp://127.0.0.1:{rtsp_camera.port}/ch1")

        assert [r.attempts[0].failure for r in (nothing_answered, refused, listening)] == [
            UNREACHABLE,
            NO_LISTENER,
            NOT_DECODABLE,
        ]
        sentences = [r.detail for r in (nothing_answered, refused, listening)]
        assert len(set(sentences)) == 3, f"three failures, {len(set(sentences))} sentences"
        # Each one still carries the decoder's own words, which are the SAME words in all
        # three: the diagnosis is what differs, and it is what was missing.
        for sentence in sentences:
            assert "the stream could not be opened" in sentence

    def test_nothing_answering_names_the_situation_and_points_at_the_push_route(self) -> None:
        """The owner's actual case, and the single most likely pilot failure.

        The counting stack runs on a VM in Azure and the camera is on the mill's own cable.
        The address is *correct*; there is simply no route to it from where the server
        stands, and no amount of checking the password will change that. `ops/first-camera.md`
        §0b is the way out and nothing pointed at it.
        """
        detail = self._resolved(f"rtsp://{BLACKHOLE}:554/ch1").detail

        assert "cannot reach that address" in detail
        assert PUSH_ROUTE_DOC in detail, "the fix is a runbook section, so it must be named"
        assert "pushed to the server" in detail
        # And it must not send them looking at the credential, which is the misdirection the
        # old sentence caused.
        assert "password" not in detail.lower()

    def test_an_icmp_unreachable_is_the_same_class_as_a_silent_blackhole(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`No route to host` — the errno in the owner's ffmpeg log — pinned exactly.

        The blackhole case above reaches `unreachable` through a connect timeout. This one
        reaches it through `EHOSTUNREACH`, which is what a router that answers with an ICMP
        unreachable produces. The two must land on the same class because they have the same
        fix, and monkeypatched because an errno cannot be conjured out of loopback.
        """

        def refuse_to_route(address: tuple[str, int], timeout: float = 0.0) -> object:
            raise OSError(errno.EHOSTUNREACH, "No route to host")

        monkeypatch.setattr(socket, "create_connection", refuse_to_route)
        attempt = connect_only(f"rtsp://{BLACKHOLE}:554/ch1", timeout_s=QUICK_CONNECT_S)

        assert attempt.ok is False
        assert attempt.failure == UNREACHABLE
        assert "No route to host" in attempt.detail, "the OS's own words survive"
        detail = failure_detail(KIND_RTSP, f"rtsp://{BLACKHOLE}:554/ch1", (attempt,))
        assert PUSH_ROUTE_DOC in detail

    def test_a_refusal_is_reported_as_a_port_and_not_as_a_dead_network(
        self, dead_port: int
    ) -> None:
        """A refusal is *evidence the host is there*. Reporting it as unreachable would send
        somebody to change the network for a camera whose RTSP port is simply off."""
        detail = self._resolved(f"rtsp://127.0.0.1:{dead_port}/ch1").detail

        assert "refused the connection" in detail
        assert "IS reachable" in detail
        assert "RTSP is switched on in the camera" in detail
        assert PUSH_ROUTE_DOC not in detail, "nothing about this needs the push route"

    def test_something_listening_sends_them_to_the_credentials_and_the_path(
        self, rtsp_camera: Cctv
    ) -> None:
        """The one case where "check the password" IS the right advice — and the only one
        where it is now given."""
        detail = self._resolved(f"rtsp://127.0.0.1:{rtsp_camera.port}/ch1").detail

        assert "accepted a connection" in detail
        assert "Something IS listening there" in detail
        assert "username and password" in detail
        assert "stream path" in detail
        assert PUSH_ROUTE_DOC not in detail

    def test_a_name_that_cannot_be_looked_up_is_its_own_class(self) -> None:
        """`.invalid` is reserved by RFC 2606 and must never resolve."""
        resolution = self._resolved("rtsp://camera.invalid:554/ch1")

        assert resolution.attempts[0].failure == UNRESOLVED
        assert "could not be looked up" in resolution.detail
        assert "Check the address as typed" in resolution.detail
        assert PUSH_ROUTE_DOC not in resolution.detail

    def test_a_malformed_address_is_a_finding_rather_than_an_exception(self) -> None:
        """An `RTSP` address is used exactly as typed and nothing parses it before this, so
        the classifier is the first code to look inside it. A `ValueError` out of a probe
        would be a 500 where the old code gave a 422."""
        resolution = self._resolved("rtsp://127.0.0.1:notaport/ch1")

        assert resolution.ok is False
        assert resolution.attempts[0].failure == UNRESOLVED
        assert "no usable port" in resolution.detail

    def test_an_address_with_no_host_is_not_dialled_as_localhost(self) -> None:
        """`socket.create_connection(("", 554))` connects to **this machine**. Left
        unguarded, a `file://` URL would be classified against whatever is listening on the
        server's own port 554 and could report `not_decodable` — "something is listening,
        check your password" — about a camera that was never contacted."""
        resolution = self._resolved("file:///etc/hostname")

        assert resolution.attempts[0].failure == UNRESOLVED
        assert "no host in it to dial" in resolution.detail
        assert "accepted a connection" not in resolution.detail

    def test_every_failure_the_classifier_can_reach_has_a_fix_to_offer(self) -> None:
        """`FIXES[leading]` is a subscript, so a failure with no entry is a KeyError in the
        middle of building a refusal message — the worst possible place for one."""
        assert set(get_args(Failure)) == set(FIXES), (
            "every failure a phone can produce needs its own fix, or the message that "
            "explains the failure raises instead"
        )
        assert set(RTSP_FIXES) == {UNREACHABLE, NO_LISTENER, UNRESOLVED, NOT_DECODABLE}, (
            "exactly the verdicts a connect-only check can reach, and no more"
        )
        assert len(set(RTSP_FIXES.values())) == len(RTSP_FIXES), "four fixes, four sentences"


class TestTheCheckRunsOnlyAfterTheDecodeHasFailed:
    """The ordering is the safety property, not an implementation detail (SAC-81).

    `resolve_source`'s docstring is right that an `RTSP` camera must not be inspected first:
    a CCTV URL carries its credentials, an unauthenticated `DESCRIBE` is answered 401, and a
    working camera would be refused with "clear the password". Classifying **after** the
    decoder has already failed keeps all of that true — a camera that decodes never reaches
    the check, so the check cannot refuse one — while giving up nothing.

    Move the check ahead of the decode and both of these must fail.
    """

    def test_the_decoder_is_asked_first_and_the_check_second(self) -> None:
        order: list[str] = []

        def decode(url: str, *, timeout_s: float) -> dict[str, Any]:
            order.append("decode")
            return {"ok": False, "reason": "the stream could not be opened"}

        def classify(url: str, *, timeout_s: float) -> Attempt:
            order.append("classify")
            return Attempt(url=url, ok=True, detail="something is there")

        resolve_source(
            KIND_RTSP,
            "rtsp://admin:s3cret@10.0.0.5:554/ch1",
            decode=decode,
            classify=classify,
        )
        assert order == ["decode", "classify"]

    def test_a_camera_that_decodes_is_never_subjected_to_the_check(self) -> None:
        """The whole reason the order is safe. A working camera is never dialled a second
        time, so nothing the check could decide can take a working camera away."""

        def explode(url: str, *, timeout_s: float) -> Attempt:
            raise AssertionError(f"a working camera must not be classified: {url}")

        resolution = resolve_source(
            KIND_RTSP,
            "rtsp://admin:s3cret@10.0.0.5:554/ch1",
            decode=lambda url, *, timeout_s: {"ok": True, "width": 1920, "height": 1080},
            classify=explode,
        )
        assert resolution.ok is True
        assert resolution.url == "rtsp://admin:s3cret@10.0.0.5:554/ch1"

    def test_a_phone_is_not_classified_afterwards_because_it_was_inspected_before(
        self, silent_phone: Phone
    ) -> None:
        """An IP Webcam candidate arrives at the decoder already carrying a protocol-level
        verdict, so a second round trip would buy an answer already in hand — and would
        overwrite the *more specific* one with a less specific one."""

        def explode(url: str, *, timeout_s: float) -> Attempt:
            raise AssertionError(f"an inspected candidate must not be classified again: {url}")

        resolution = resolve_source(
            KIND_IPWEBCAM,
            silent_phone.address,
            connect_timeout_s=2.0,
            decode_timeout_s=0.5,
            classify=explode,
        )
        assert resolution.ok is False
        assert resolution.attempts[0].failure == NOT_DECODABLE
        # The wording a phone had before this ticket, unchanged.
        assert "multipart/x-mixed-replace" in resolution.attempts[0].detail
        assert "no frame could be decoded" in resolution.attempts[0].detail

    def test_the_classification_costs_at_most_one_connect_timeout(self, rtsp_camera: Cctv) -> None:
        """`len(candidates) × (connect + decode)` is the bound the screen promises, and the
        check has to fit inside it rather than extend it."""
        started = time.monotonic()
        resolve_source(
            KIND_RTSP,
            f"rtsp://{BLACKHOLE}:554/ch1",
            connect_timeout_s=QUICK_CONNECT_S,
            decode=_undecodable(),
        )
        elapsed = time.monotonic() - started
        assert elapsed < QUICK_CONNECT_S + 2.0, f"the check must be bounded; took {elapsed:.2f}s"


class TestNoUnauthenticatedDescribeIsEverSent:
    """Criterion 4, and the fault this design exists to avoid (SAC-81, FS-106).

    A camera whose URL carries `user:pass@` answers an unauthenticated `DESCRIBE` with 401.
    If that 401 could become a refusal reason, the fix would refuse exactly the cameras the
    product is built to accept — and it would say "clear the password" about a password the
    camera needs.
    """

    def test_not_one_byte_reaches_the_camera(self, rtsp_camera: Cctv) -> None:
        """Asserted on the wire, not on which function was called: the camera itself counts
        what it was sent. A `DESCRIBE` from anywhere at all fails this."""
        resolution = resolve_source(
            KIND_RTSP,
            f"rtsp://admin:s3cret@127.0.0.1:{rtsp_camera.port}/ch1",
            connect_timeout_s=QUICK_CONNECT_S,
            decode=_undecodable(),
        )

        assert rtsp_camera.bytes_received == 0, (
            f"the camera was sent {rtsp_camera.heard!r}; a connect-only check sends nothing"
        )
        assert resolution.attempts[0].failure == NOT_DECODABLE
        assert resolution.attempts[0].status is None, (
            "a status can only come from a protocol conversation, and there was none"
        )

    def test_a_status_code_assertion_cannot_be_answered_by_the_ports_digits(self) -> None:
        """SAC-136, pinned with the exact port that broke CI.

        Run 33694449149 drew port **40183** and `assert "401" not in resolution.detail`
        failed on the `401` inside those digits — the suite went red, and every static gate
        behind it was skipped. The behavioural half of that test had passed: the failure was
        correctly classified `not_decodable`, and the message said the port "accepted a
        connection, but no frame could be decoded".

        Both directions are pinned here, because the silent one is the dangerous one.
        """
        detail = (
            "rtsp://…@127.0.0.1:40183/ch1 could not be opened: 127.0.0.1:40183 accepted a "
            "connection, but no frame could be decoded from it."
        )
        assert "401" in detail, "the raw message really does contain the digits"
        assert "401" not in without_the_port(detail, 40183), (
            "a NEGATIVE status-code assertion must not be tripped by the port — this is the "
            "failure that turned CI red"
        )

        # The mirror image: a POSITIVE assertion must not be satisfied by the port either,
        # which is worse because a spuriously green test is never investigated.
        missing = "http://127.0.0.1:40412/video could not be opened: nothing was served"
        assert "404" in missing, "the port supplies the digits and the product does not"
        assert "404" not in without_the_port(missing, 40412), (
            "a POSITIVE status-code assertion must fail when the product stops saying it, "
            "even if the port happens to contain the digits"
        )

    def test_a_camera_that_401s_everything_is_not_refused_for_its_password(
        self, rtsp_camera: Cctv
    ) -> None:
        """This camera answers 401 to anything it hears. It must still be reported as
        "something is listening and would not give up a picture" — never as an auth failure,
        because nobody asked it for authentication."""
        resolution = resolve_source(
            KIND_RTSP,
            f"rtsp://admin:s3cret@127.0.0.1:{rtsp_camera.port}/ch1",
            connect_timeout_s=QUICK_CONNECT_S,
            decode=_undecodable(),
        )

        assert AUTH_REQUIRED not in [attempt.failure for attempt in resolution.attempts]
        detail = without_the_port(resolution.detail, rtsp_camera.port)
        assert "401" not in detail
        assert "Unauthorized" not in detail
        # The exact misdirection the docstring's reasoning was written to prevent.
        assert "clear" not in detail.lower()

    def test_a_401_has_no_rtsp_fix_to_be_selected_by(self) -> None:
        """Belt to the byte count's braces: even if an `auth_required` verdict were somehow
        produced for an `RTSP` camera, there is no sentence for it to print."""
        assert AUTH_REQUIRED not in RTSP_FIXES
        assert NOT_VIDEO not in RTSP_FIXES
        for sentence in RTSP_FIXES.values():
            assert "clear" not in sentence.lower()


class TestTheNewSentencesCarryNoCredential:
    """Three leak sites were closed once already, and every sentence here is new.

    `redacted()` rebuilds from the parse rather than editing the string, and everything that
    quotes an address goes through it — including the decoder's own reason, which comes from
    FFmpeg and which FFmpeg quotes the URL into.
    """

    URL = "rtsp://admin:p$s@w:rd@10.0.0.5:554/Streaming/101"

    def test_every_class_of_failure_redacts_the_url(
        self, dead_port: int, rtsp_camera: Cctv
    ) -> None:
        for host, port in (
            (BLACKHOLE, 554),
            ("127.0.0.1", dead_port),
            ("127.0.0.1", rtsp_camera.port),
        ):
            url = f"rtsp://admin:p$s@w:rd@{host}:{port}/Streaming/101"
            resolution = resolve_source(
                KIND_RTSP, url, connect_timeout_s=QUICK_CONNECT_S, decode=_undecodable()
            )
            whole = f"{resolution.detail} {resolution.as_dict()}"
            for fragment in ("p$s", "w:rd", "admin"):
                assert fragment not in whole, f"{fragment!r} survived for {host}:{port}"
            # And the diagnostic value survives: which address failed is still readable.
            assert f"{host}:{port}" in resolution.detail

    def test_a_decoder_that_quotes_the_url_back_is_cleaned(self) -> None:
        """FFmpeg's own log line, verbatim in shape: it prints the address it was handed,
        credentials included. The reason string is reported to the operator, so it is not
        trusted to be clean merely because the strings this module writes are."""
        resolution = resolve_source(
            KIND_RTSP,
            self.URL,
            connect_timeout_s=QUICK_CONNECT_S,
            decode=_undecodable(f"[tcp] Connection to {self.URL} failed: No route to host"),
            classify=lambda url, *, timeout_s: Attempt(
                url=url, ok=False, failure=UNREACHABLE, detail="nothing at 10.0.0.5:554 answered"
            ),
        )

        whole = f"{resolution.detail} {resolution.as_dict()}"
        for fragment in ("p$s", "w:rd", "admin"):
            assert fragment not in whole, f"{fragment!r} survived the decoder's reason"
        # The useful half of the decoder's words is kept, redacted rather than dropped.
        assert "No route to host" in resolution.detail
        assert "…@10.0.0.5:554/Streaming/101" in resolution.detail

    def test_a_reason_holding_only_the_password_is_withheld_rather_than_printed(self) -> None:
        """The case a whole-URL substitution cannot fix, because the URL is not there — only
        the password is. Withholding the wording loses a little and leaks nothing; the
        classification and the fix, which are what an operator acts on, are unaffected."""
        resolution = resolve_source(
            KIND_RTSP,
            self.URL,
            connect_timeout_s=QUICK_CONNECT_S,
            decode=_undecodable("authentication failed for user admin"),
            classify=lambda url, *, timeout_s: Attempt(url=url, ok=True, detail="accepted"),
        )

        assert "admin" not in resolution.detail
        assert "withheld" in resolution.detail
        assert resolution.attempts[0].failure == NOT_DECODABLE

    def test_a_reason_that_holds_no_credential_is_passed_through_word_for_word(self) -> None:
        """No second code path deciding whether to clean, so the clean case must be a
        no-op — otherwise the guard would quietly eat the diagnosis it exists to protect."""
        measured = "Stream timeout triggered after 8012.8 ms"
        assert without_credentials(measured, self.URL) == measured
        assert without_credentials(measured, "rtsp://10.0.0.5:554/ch1") == measured

    def test_an_unreadable_address_costs_the_reason_rather_than_leaking_it(self) -> None:
        """An address `urlsplit` refuses tells nothing about which part of it was secret,
        so the decoder's wording goes rather than being printed on a guess."""
        broken = "rtsp://admin:s3cret@[::1"
        cleaned = without_credentials(f"failed to open {broken}", broken)

        assert "s3cret" not in cleaned
        assert "withheld" in cleaned

    def test_the_runbook_section_the_fix_points_at_exists(self) -> None:
        """A fix naming a document is only a fix if the document says it.

        `PUSH_ROUTE_DOC` is the one sentence an operator with an unreachable camera is sent
        to act on, and a heading that has been renamed or removed turns it into a dead end
        that reads like an answer. Asserted against the runbook rather than against another
        copy of the string.
        """
        runbook, _, section = PUSH_ROUTE_DOC.partition(" §")
        path = Path(__file__).resolve().parents[2] / runbook
        assert path.is_file(), f"{PUSH_ROUTE_DOC} names a file that does not exist"
        headings = re.findall(r"^#+\s*(\S+)\.", path.read_text(encoding="utf-8"), re.M)
        assert section in headings, (
            f"{runbook} has no section {section}; the fix would send an operator nowhere. "
            f"Found: {headings}"
        )


class TestAnAddressThatIsRightForTheOtherKind:
    """FS-106. The refusal must not blame the address when the KIND is what is wrong.

    Measured on the deployed API before this fix — the dialog's default path, which is the
    one every operator meets first:

        POST /api/cameras {"stream_url": "127.0.0.1:8081", "kind": "RTSP"} -> 422
        "127.0.0.1:8081 could not be opened: that address has no host in it to dial
         (the decoder said: the stream could not be opened). Check the address as typed —
         this server could not turn it into a host and port to dial."

    Three sentences, all three about the address, and the address is exactly what the same
    dialog's help text tells operators to type for a phone. The owner's ticket is this:
    *"if i gave this rtsp link directly in the add camera section in that deployed systems
    project the camers should connect to the project and detect and no terminal run
    needed"*. Sending the kind from the browser was half of it; the other half is that
    picking the wrong option must produce a sentence about the OPTION.

    The asymmetry below is the point, and it is what makes this more than a string test: an
    address that is dialable as the kind that was chosen must keep its own diagnosis, because
    the pilot's most likely failure — a camera on the mill's LAN, unreachable from Azure —
    is a perfectly formed RTSP URL, and answering it with "that looks like a phone address"
    would trade one misdirection for a worse one.
    """

    def _refusal(self, kind: str, address: str) -> str:
        """The sentence the API would put in its 422, with nothing dialled."""
        resolution = resolve_source(
            kind, address, connect_timeout_s=QUICK_CONNECT_S, decode=_undecodable()
        )
        assert resolution.ok is False
        return resolution.detail

    def test_a_phone_address_typed_as_rtsp_names_the_kind_to_pick(self) -> None:
        detail = self._refusal(KIND_RTSP, "127.0.0.1:8081")

        # The two kinds are asserted in their PLACES, not merely present. Both names appear
        # in this sentence — one as what was tried, one as what to pick — so an assertion
        # that only looked for the name would pass with the two swapped, which is a refusal
        # sending the operator to the option they already had.
        assert f'is not an address for "{KIND_WORDS[KIND_RTSP]}"' in detail
        assert f'change "What kind of camera" to "{KIND_WORDS[KIND_IPWEBCAM]}"' in detail
        assert "127.0.0.1:8081" in detail, "and the address quoted so they know which one"

    def test_it_does_not_send_them_back_to_the_address_that_was_right(self) -> None:
        """The whole defect. Every sentence below is advice about the address."""
        detail = self._refusal(KIND_RTSP, "192.168.1.42:8080")

        assert "Check the address as typed" not in detail
        assert "has no host in it to dial" not in detail
        assert "does not need changing" in detail

    def test_the_candidate_that_failed_is_still_reported(self) -> None:
        """The advice changes; the evidence does not. `attempts` rides into the 422 body and
        is what an on-call engineer reads, so the parse-level finding must survive."""
        resolution = resolve_source(
            KIND_RTSP, "192.168.1.42:8080", connect_timeout_s=QUICK_CONNECT_S, decode=_undecodable()
        )

        assert resolution.attempts[0].failure == UNRESOLVED
        assert "no host in it to dial" in resolution.attempts[0].detail

    def test_an_unreachable_rtsp_camera_keeps_its_own_advice(self, dead_port: int) -> None:
        """`rtsp://cam/1` IS a complete IP Webcam address (host `cam`, port 8080 assumed).

        A check that only asked "would another kind take this?" would answer every refused
        CCTV camera with "that is a phone address" — and would replace the push-route
        sentence, which is the pilot's most likely failure, with a falsehood.
        """
        unreachable = self._refusal(KIND_RTSP, f"rtsp://{BLACKHOLE}:554/ch1")
        refused = self._refusal(KIND_RTSP, f"rtsp://127.0.0.1:{dead_port}/ch1")

        for detail in (unreachable, refused):
            assert KIND_WORDS[KIND_IPWEBCAM] not in detail
        assert PUSH_ROUTE_DOC in unreachable
        assert "RTSP is switched on in the camera" in refused

    def test_an_address_no_kind_can_use_is_still_the_addresss_fault(self) -> None:
        """`None` from `wrong_kind_advice` has to mean "say what you were going to say"."""
        detail = self._refusal(KIND_RTSP, "file:///etc/hostname")

        assert "no host in it to dial" in detail
        assert "Check the address as typed" in detail
        assert KIND_WORDS[KIND_IPWEBCAM] not in detail

    def test_it_works_in_the_other_direction_too(self) -> None:
        """Not an RTSP special case: a full RTSP URL chosen as a phone is the same defect.

        `parse_endpoint` refuses credentials — right for a phone, useless as advice when the
        operator has typed a CCTV URL and picked the wrong option.
        """
        advice = wrong_kind_advice(KIND_IPWEBCAM, "rtsp://cctv:s3cret@10.0.0.5:554/ch1")

        assert advice is not None
        assert f'is not an address for "{KIND_WORDS[KIND_IPWEBCAM]}"' in advice
        assert f'change "What kind of camera" to "{KIND_WORDS[KIND_RTSP]}"' in advice
        assert "s3cret" not in advice, "a refusal must never echo a credential"

    def test_it_is_driven_off_the_kinds_the_module_has(self) -> None:
        """`well_formed` and `kind_that_fits` are the whole mechanism, and both read `KINDS`.

        A kind added to `KINDS` is considered by the suggestion the day it is added. A
        hard-coded pair here would have to be remembered, and the thing being fixed is
        precisely a pair of kinds that was remembered in one place and not another.
        """
        assert accepts(KIND_RTSP, "rtsp://cam/1") is True
        assert accepts(KIND_RTSP, "192.168.1.42:8080") is False
        assert accepts(KIND_IPWEBCAM, "192.168.1.42:8080") is True
        assert accepts("NOT_A_KIND", "192.168.1.42:8080") is False, "unknown kind, not a 500"
        assert kind_that_fits("192.168.1.42:8080", other_than=KIND_RTSP) == KIND_IPWEBCAM
        assert kind_that_fits("rtsp:/10.0.0.5:554/ch1", other_than=KIND_RTSP) is None, (
            "dialable as a phone at host 'rtsp' — and no kind's address"
        )
        # Every kind is reachable as a suggestion — otherwise a kind exists that nobody can
        # ever be told to pick.
        suggestable = {
            kind_that_fits(address, other_than=other)
            for other in KINDS
            for address in ("192.168.1.42:8080", "rtsp://cctv:s3cret@10.0.0.5:554/ch1")
        }
        assert set(KINDS) <= suggestable | {None}


class TestAMistypedAddressIsReportedAsMistyped:
    """The defect the first fix introduced: a typo answered "your address is fine".

    `wrong_kind_advice` asked `accepts` — "could the other kind dial this?" — and
    `parse_endpoint` is deliberately lenient: it reads `//{everything before the first
    slash}`, so a scheme one character short leaves a bare word in front and that word
    becomes the host. Measured on the running server at 2aa2855, kind=RTSP:

        rtsp:/10.0.0.5:554/ch1   -> "… is a complete address for "Phone running the IP
        rtsp//10.0.0.5:554/ch1      Webcam app" … the address itself does not need
        10.0.0.5:554/ch1            changing."

    None of those three names a host called `10.0.0.5` to anything — the first two are
    dialled at host `rtsp`, port 8080 — so the sentence was a wrong answer stated as a
    fact, and it sent an operator who dropped a slash to change the one field that was
    right. It was test-blind because the suite's only negative case was
    `file:///etc/hostname`, where `accepts` is False for **both** kinds: the fixture so
    minimal that the right rule and the wrong one coincide on it.

    The rule now is `well_formed`, and these are its boundary in both directions.
    """

    #: The review's three, then `rtsp://` typos of this round's own devising: a colon with
    #: no port, a scheme with the colon lost, one with the slashes lost, a fragment of a
    #: scheme and nothing else, a phone path behind a broken scheme (the address a lenient
    #: parser is most likely to like), and a space in the scheme.
    MISTYPED = (
        "rtsp:/10.0.0.5:554/ch1",
        "rtsp//10.0.0.5:554/ch1",
        "10.0.0.5:554/ch1",
        "rtsp:10.0.0.5:554/ch1",
        "rtsp:/10.0.0.5",
        "rtsp//10.0.0.5",
        "rtsp:/",
        "rtsp//",
        "rtsp:/10.0.0.5:554/video",
        "rtsp//192.168.1.42:8080/video",
        "rtsp:/192.168.1.42:8080",
        "10.0.0.5:",
        "rtsp ://10.0.0.5:554/ch1",
        # ── The four rows the `well_formed` fix itself broke ─────────────────
        #
        # Every one of these was honest on `main` and honest under the `accepts`
        # rule, and every one of them was answered "the address itself does not
        # need changing" by the commit that introduced `well_formed`. They are
        # here because they are the round-three defect, and they belong in this
        # tuple for the same reason the first thirteen do: they are typos.
        #
        #   rtp://    - `rtsp` with a letter dropped, the likeliest typo of the
        #               scheme there is, and `rtp` is not a scheme this module
        #               streams: `inspect_endpoint` files everything that is not
        #               http/https under RTSP, so a wrong scheme was *dialled*
        #               as RTSP and thereby looked like a working one.
        #   rstp://   - the same letter dropped somewhere else.
        #   http://…?x=1 - a phone URL with a stray query string. Not a
        #               CCTV-over-RTSP address by any reading, and the query
        #               means it is not the phone's own endpoint either.
        #   rtsp://…:0/… - a port of 0. `_dial_target` reads 0 as falsy and
        #               substitutes 554, so the operator is told an address they
        #               did not type is fine; measured, it dials 10.0.0.5:554.
        "rtp://10.0.0.5:554/ch1",
        "rstp://10.0.0.5:554/ch1",
        "http://10.0.0.5:8080?x=1",
        "rtsp://10.0.0.5:0/ch1",
    )

    #: Well-formed addresses for the other kind, which must KEEP the advice: the ticket's
    #: own address, the one the dialog's help text asks for, the app's own URL and the two
    #: shapes `parse_endpoint` documents as the same phone.
    WELL_FORMED_ELSEWHERE = (
        "127.0.0.1:8081",
        "192.168.1.42:8080",
        "192.168.1.42",
        "192.168.1.42:8080/video",
        "[fe80::1]:8080",
    )

    #: **A residual that is kept on purpose, asserted as it currently behaves.**
    #:
    #: A bare single-label word chosen as `RTSP` is told it is a complete phone address.
    #: That is *true* of every string here — `KIND_HELP` invites a bare host and a
    #: single-label hostname is a real thing on a mill LAN — and an operator who typed
    #: `rtsp` and stopped almost certainly meant a URL. `wrong_kind_advice` cannot tell
    #: those two apart without a scheme-word blacklist — a list of single-label words that
    #: are schemes and therefore assumed not to be hostnames — which is a guess about
    #: intent; refusing to guess about intent is what the last two
    #: rounds bought, and the list would break the operator whose camera is called `http`.
    #:
    #: It is a **class, not a case**: `rtsp`, `rtsps`, `http` and `https` all behave
    #: identically, and `myphone` is here to show why — the honest single-label host is
    #: indistinguishable from the truncated scheme by anything this function can see.
    #:
    #: Asserted rather than merely mentioned so that changing it is a decision with a
    #: failing test attached. The previous round left this undocumented while describing it
    #: as disclosed: a grep for it found only the mechanism of the defect being *fixed*.
    KNOWN_RESIDUAL = ("rtsp", "rtsps", "http", "https", "myphone")

    @pytest.mark.parametrize("typed", KNOWN_RESIDUAL)
    def test_a_bare_word_still_reads_as_a_phone_address_and_that_is_known(self, typed: str) -> None:
        advice = wrong_kind_advice(KIND_RTSP, typed)

        assert advice is not None, (
            f"{typed!r} no longer gets the phone sentence. If that was deliberate, this "
            "test and the residual paragraph in `wrong_kind_advice` both need updating; if "
            "it was not, a scheme-word blacklist has crept in somewhere."
        )
        assert f'change "What kind of camera" to "{KIND_WORDS[KIND_IPWEBCAM]}"' in advice
        assert well_formed(KIND_IPWEBCAM, typed) is True, (
            "and it is well formed for a phone, which is why the sentence is true"
        )

    def test_the_residual_class_is_pinned_to_the_schemes_rather_than_to_itself(self) -> None:
        """`KNOWN_RESIDUAL` cannot be its own oracle, so it is pinned to `KIND_SCHEMES`.

        Both tests around this one are parametrised over `KNOWN_RESIDUAL` or loop across it,
        which means the tuple decides how much of itself gets checked. Measured: shrinking
        it to `("rtsp",)` leaves every one of them green — fewer parametrisations, fewer
        loop iterations, no failure. A fixture that is its own oracle asserts nothing.

        So the membership is derived instead. The residual is documented as *a class, not a
        case*, and the class has a definition: the single-label words that are also schemes
        this module knows, because those are exactly the words where a truncated URL and an
        honest hostname are indistinguishable. That definition lives in `KIND_SCHEMES`, so
        widening a scheme list without extending the residual paragraph now fails here.

        And the non-scheme witness is required separately: `myphone` is what makes the
        paragraph's argument, since without it the list reads as a scheme blacklist waiting
        to be written rather than as a class that cannot be told apart.
        """
        scheme_words = {s for schemes in KIND_SCHEMES.values() for s in schemes if s}
        residual = set(self.KNOWN_RESIDUAL)

        assert scheme_words <= residual, (
            f"{sorted(scheme_words - residual)} are schemes this module knows and are "
            "missing from the residual class. Either they no longer behave this way — in "
            "which case a scheme-word blacklist has crept in and the paragraph is wrong — "
            "or the class was trimmed without the behaviour changing."
        )
        honest_hosts = residual - scheme_words
        assert honest_hosts, (
            "the residual class has lost its non-scheme member, so it now reads as a list "
            "of schemes; the point of the paragraph is that an honest single-label host is "
            "indistinguishable from a truncated scheme, and nothing here shows that"
        )
        # And every member of the derived class really does behave alike, so the derivation
        # is a claim about behaviour and not a claim about a spelling.
        for word in scheme_words | honest_hosts:
            assert wrong_kind_advice(KIND_RTSP, word) is not None, (
                f"{word!r} is in the residual class but no longer gets the phone sentence"
            )
            assert well_formed(KIND_IPWEBCAM, word) is True, (
                f"{word!r} is in the residual class but is not well formed for a phone"
            )

    def test_the_residual_is_documented_where_a_maintainer_will_meet_it(self) -> None:
        """The claim that the residual is disclosed, checked instead of asserted in prose.

        Round three's finding was not that the residual should go — it was that leaving it
        was right and *the claim that it was stated was false*. So the statement itself is
        the thing under test: a grep that finds only the fixed defect's mechanism is what
        this exists to stop happening again.
        """
        doc = wrong_kind_advice.__doc__ or ""

        assert "residual" in doc.lower(), "the function that has it does not mention it"
        for word in self.KNOWN_RESIDUAL:
            assert word in doc, f"{word!r} is part of the class and is not named"
        assert "class rather than a case" in doc or "class rather than one case" in doc

    def _refusal(self, kind: str, address: str) -> str:
        """The sentence the operator reads, for any (kind, address) — including the ones
        that never reach a probe.

        Routed through `unusable_address_detail` rather than reimplementing its choice,
        because some of these rows raise out of `resolve_source` before anything is
        dialled: `rtsp:10.0.0.5:554/ch1` as a phone is an `AddressError` from
        `parse_endpoint`, and on the API that becomes the 422 body this function returns.
        Once `kind` is a parameter, half the table takes that path, and a helper that only
        knew the probe path would have skipped exactly those rows.
        """
        from app.api.routers.system import unusable_address_detail

        try:
            resolution = resolve_source(
                kind, address, connect_timeout_s=QUICK_CONNECT_S, decode=_undecodable()
            )
        except AddressError as exc:
            return unusable_address_detail(kind, address, exc)
        assert resolution.ok is False
        return resolution.detail

    @pytest.mark.parametrize("kind", KINDS)
    @pytest.mark.parametrize("typed", MISTYPED)
    def test_the_refusal_blames_the_address_and_not_the_dropdown(
        self, kind: str, typed: str
    ) -> None:
        """**`kind` is a parameter, and that is the round-three defect in one line.**

        This assertion existed and it ran `KIND_RTSP` for all thirteen rows. The code it
        guards *branches on kind* — `candidate_urls` returns the string as typed for
        `RTSP` and rebuilds three URLs for `IPWEBCAM` — so a fixture that pins one kind
        cannot see a rule that is right on one branch and vacuous on the other. It is the
        same defect class as a fixture more discriminating than production: it could not
        fail on the bug it exists to catch.
        """
        detail = self._refusal(kind, typed)

        assert "does not need changing" not in detail, (
            f"{typed!r} is a typo, and this told the operator it was correct (kind={kind})"
        )
        # No kind at all may be offered as the fix for a typo. Asserted over `KIND_WORDS`
        # rather than against the one other kind, so a third kind is covered on the day it
        # is added rather than the day somebody remembers this test.
        for words in KIND_WORDS.values():
            assert f'change "What kind of camera" to "{words}"' not in detail, words

    @pytest.mark.parametrize("typed", MISTYPED)
    def test_the_honest_sentence_survives_for_an_address_with_no_host_in_it(
        self, typed: str
    ) -> None:
        """The kept half of the old assertion, scoped to where it is actually true.

        `Check the address as typed` is `_decode_failure`'s wording for a string no host
        can be got out of. The four rows added in round four *do* name a host — that is
        why they were dialled and why they were mistaken for good addresses — so they
        arrive as `unreachable` and get the reachability sentence instead. Asserting the
        parse-level wording for them would be asserting something false, so this test
        asks for the honest sentence *of whichever class the row falls in* and neither
        row class is allowed to praise the address.
        """
        detail = self._refusal(KIND_RTSP, typed)

        assert "does not need changing" not in detail
        assert "Check the address as typed" in detail or "This server cannot reach" in detail, (
            f"{typed!r} got neither honest sentence: {detail!r}"
        )

    @pytest.mark.parametrize("kind", KINDS)
    @pytest.mark.parametrize("typed", MISTYPED)
    def test_no_kind_is_offered_one_of_these_as_its_own_address(
        self, kind: str, typed: str
    ) -> None:
        """The rule, stated where the mutation that swaps it back has to die.

        `accepts` is True for most of these as a phone, which is exactly why it cannot be
        the question; `well_formed` is False for every one of them, for both kinds.

        Also parametrised on `kind`, and this is the assertion that fails eight times at
        `a53dc84`: `well_formed(KIND_RTSP, ·)` was `accepts(KIND_RTSP, ·)` spelt out at
        length, because `candidate_urls(KIND_RTSP, x) == [x]` makes both of its
        comparisons compare a string to itself. Four rows × {`well_formed` was True under
        RTSP, advice was offered under IPWEBCAM} = eight.
        """
        assert wrong_kind_advice(kind, typed) is None, (
            f"{typed!r} is a typo and this offered advice about the dropdown (kind={kind})"
        )
        assert well_formed(kind, typed) is False, kind

    @pytest.mark.parametrize("typed", MISTYPED[:3])
    def test_the_parse_it_was_trusting_did_not_name_the_operators_host(self, typed: str) -> None:
        """Why "the other kind would dial it" was never evidence of anything.

        Two of these are dialled at a host called `rtsp`; the third throws the path away.
        This is the measurement, in the suite, rather than in a commit message.
        """
        assert accepts(KIND_IPWEBCAM, typed) is True, "lenient — that is the whole problem"
        assert str(parse_endpoint(typed)) in ("rtsp:8080", "10.0.0.5:554")

    @pytest.mark.parametrize("typed", WELL_FORMED_ELSEWHERE)
    def test_an_address_that_really_is_the_other_kinds_still_says_so(self, typed: str) -> None:
        advice = wrong_kind_advice(KIND_RTSP, typed)

        assert advice is not None, f"{typed!r} is a well-formed phone address"
        assert f'change "What kind of camera" to "{KIND_WORDS[KIND_IPWEBCAM]}"' in advice
        assert "does not need changing" in advice

    def test_a_cctv_url_chosen_as_a_phone_is_now_reached_too(self) -> None:
        """A gain from asking the whole question rather than "can it be dialled?".

        `rtsp://10.0.0.5:554/ch1` under the phone option IS dialable as a phone — three
        candidates get built and dialled — so the old rule returned early and the operator
        got "press Start server" about a CCTV camera. `/ch1` is not an endpoint IP Webcam
        serves, so the string is not a phone address, and the sentence now says which
        dropdown to change.
        """
        advice = wrong_kind_advice(KIND_IPWEBCAM, "rtsp://10.0.0.5:554/ch1")

        assert accepts(KIND_IPWEBCAM, "rtsp://10.0.0.5:554/ch1") is True
        assert advice is not None
        assert f'change "What kind of camera" to "{KIND_WORDS[KIND_RTSP]}"' in advice
        # And the sentence does not claim the server could not dial it, because it could.
        assert "this server can dial" not in advice

    #: Malformed `RTSP` addresses whose fault is only their scheme or their port — the
    #: class `well_formed` had no way to reject, because `candidate_urls(KIND_RTSP, x)` is
    #: `[x]` and its other two checks therefore compared a string to itself. Each of these
    #: has a real host, a real path, and is dialled without complaint by `_dial_target`.
    RTSP_MALFORMED_BUT_DIALABLE = (
        "rtp://10.0.0.5:554/ch1",
        "rstp://10.0.0.5:554/ch1",
        "http://10.0.0.5:8080?x=1",
        "rtsp://10.0.0.5:0/ch1",
        "file://x/y",
        "gopher://h:70/1",
        "ftp://10.0.0.5/x",
        "//10.0.0.5:554",
    )

    @pytest.mark.parametrize("typed", RTSP_MALFORMED_BUT_DIALABLE)
    def test_well_formed_can_actually_fail_an_rtsp_address(self, typed: str) -> None:
        """The assertion the round-three rule could not have satisfied, by construction.

        `well_formed(KIND_RTSP, ·)` was `accepts(KIND_RTSP, ·)` written out at length: its
        one candidate is the string as typed, so `_same_authority(a, a)` is True by its
        first line and `p in {p}` is True. Over 22 strings the two functions did not differ
        once. It was documented as passing "trivially and *provably*", and a tautology
        proves nothing but its own emptiness — the cost was four addresses reported to an
        operator as complete, by the very commit that existed to stop that happening.

        So the property under test is not "these particular strings are rejected" but
        **`well_formed` is capable of rejecting an RTSP address at all**: `accepts` is True
        for every row here and `well_formed` must not be. A revert to the tautology fails
        this on all eight rows at once, whatever the rows are.
        """
        assert accepts(KIND_RTSP, typed) is True, "dialable — that is what made it deceptive"
        assert well_formed(KIND_RTSP, typed) is False
        assert wrong_kind_advice(KIND_IPWEBCAM, typed) is None, (
            "and so it is never offered to a phone operator as a CCTV address"
        )

    def test_the_phones_own_url_typed_as_rtsp_now_names_the_dropdown(self) -> None:
        """A gain that fell out of the same check, and the commonest paste there is.

        `http://192.168.1.42:8080/video` is what the IP Webcam app puts on the phone's
        screen. Chosen as `CCTV camera over RTSP` it used to get **no** wrong-kind advice at
        all — `well_formed(KIND_RTSP, ·)` was vacuously True, so the guard at the top of
        `wrong_kind_advice` fired and the operator was sent to check an address that was
        perfect. `http` is not a scheme a CCTV stream is dialled over here, so the sentence
        now names the dropdown.
        """
        for typed in (
            "http://192.168.1.42:8080/video",
            "http://192.168.1.42:8080/videofeed",
            "https://192.168.1.42:8080/video",
        ):
            advice = wrong_kind_advice(KIND_RTSP, typed)

            assert advice is not None, typed
            assert f'change "What kind of camera" to "{KIND_WORDS[KIND_IPWEBCAM]}"' in advice
            assert well_formed(KIND_IPWEBCAM, typed) is True, typed

    def test_a_port_of_zero_is_not_the_port_it_gets_dialled_at(self) -> None:
        """Why `:0` is a typo and not an address, measured rather than asserted.

        `_dial_target` computes `port or _default_port(scheme)` and `0` is falsy, so the
        address the operator typed and the address the server dials are different machines'
        ports. Reporting the typed one as needing no change is reporting a substitution
        nobody asked for.
        """
        attempt = connect_only("rtsp://10.0.0.5:0/ch1", timeout_s=QUICK_CONNECT_S)

        assert ":554" in attempt.detail, (
            f"the substitution, in the module's own words: {attempt.detail!r}"
        )
        assert ":0" not in attempt.detail
        assert well_formed(KIND_RTSP, "rtsp://10.0.0.5:0/ch1") is False

    def test_the_scheme_is_read_off_what_was_typed_and_not_off_urlsplit(self) -> None:
        """The check would have been vacuous on its own target if it used `urlsplit`.

        `urlsplit("rtsp:/10.0.0.5:554/ch1").scheme` is `"rtsp"` — a *correct* scheme, for
        a string whose fault is that its scheme is broken. Reading the scheme the way a URL
        parser reads it would have made a mistyped scheme indistinguishable from a right
        one on exactly the input the round-two fix was about, which is the same shape of
        mistake as reading the authority off the candidates.
        """
        from urllib.parse import urlsplit

        from app.vision.sources import _typed_scheme

        assert urlsplit("rtsp:/10.0.0.5:554/ch1").scheme == "rtsp", "the trap"
        assert _typed_scheme("rtsp:/10.0.0.5:554/ch1") == "", "no `://`, so no scheme typed"
        assert _typed_scheme("RTSP://10.0.0.5:554/ch1") == "rtsp", "and case is not a typo"
        assert well_formed(KIND_RTSP, "RTSP://10.0.0.5:554/ch1") is True

    def test_surrounding_whitespace_is_not_a_typo_either(self) -> None:
        """A pasted address arrives with whitespace on it, and that is not a mistake.

        `_typed_scheme` strips before it splits, and dropping that `.strip()` leaves the
        whole suite green — while one leading space turns the scheme into `" http"`, which
        is in no kind's scheme set, so `well_formed` returns False and the operator is told
        the address they pasted is mistyped. The address in question is the dialog's own
        example: a space in front of `192.168.1.42:8080` is the single likeliest artefact of
        copying it off a phone screen or out of a chat message.

        Both ends and both kinds, because a trailing newline off a paste is as common as a
        leading space, and `_typed_parts` strips too — so the two have to agree.
        """
        from app.vision.sources import _typed_scheme

        assert _typed_scheme(" http://192.168.1.42:8080/video") == "http", (
            "a leading space made the scheme unrecognisable"
        )
        assert _typed_scheme("rtsp://10.0.0.5:554/ch1\n") == "rtsp"
        assert _typed_scheme("  RTSP://10.0.0.5:554/ch1  ") == "rtsp"
        # And the consequence, which is what the operator actually meets.
        for padded in (
            " 192.168.1.42:8080",
            "192.168.1.42:8080 ",
            " http://192.168.1.42:8080/video",
            "\thttp://192.168.1.42:8080/video\n",
        ):
            assert well_formed(KIND_IPWEBCAM, padded) is True, (
                f"{padded!r} is the dialog's own example with whitespace on it, and it is "
                "being called mistyped"
            )
        for padded in (" rtsp://10.0.0.5:554/ch1", "rtsp://10.0.0.5:554/ch1\n"):
            assert well_formed(KIND_RTSP, padded) is True, f"{padded!r} called mistyped"

    def test_the_evidence_survives_the_advice_being_withheld(self) -> None:
        """`attempts` is what an on-call engineer reads, and it is untouched by any of this."""
        resolution = resolve_source(
            KIND_RTSP,
            "rtsp:/10.0.0.5:554/ch1",
            connect_timeout_s=QUICK_CONNECT_S,
            decode=_undecodable(),
        )

        assert [attempt.url for attempt in resolution.attempts] == ["rtsp:/10.0.0.5:554/ch1"]
        assert resolution.attempts[0].failure == UNRESOLVED


class TestEveryCopyOfTheKindListIsPinnedToTheOthers:
    """One list of kinds, written down five times, and every copy tied to `KINDS`.

    The measurement this exists for: a third kind added everywhere a gate looks — `KINDS`,
    `KIND_WORDS`, `candidate_urls`, both tables in `yard.ts`, the `CameraKind` union,
    `EXAMPLE_ADDRESS`, `KIND_HELP` and the `SAMPLE` in this file — and left out of
    `CameraKindName` in `app/schemas/api.py` passed **pytest 0, mypy 0, tsc 0, vitest 0**
    while `POST /api/cameras {"kind": "ONVIF"}` answered

        422 Input should be 'RTSP' or 'IPWEBCAM'

    A dropdown offering an option the API refuses is not a smaller defect than a wrong
    sentence; it is the same one, made of two files that disagree. So the wire schema is
    pinned here too, and so is the TypeScript union every `Record<CameraKind, …>` on the
    screens is checked against — which makes `python3 -m pytest` on its own sufficient to
    catch a kind added in one place and not the rest, rather than three gates that each see
    part of it.

    Regex rather than a parser, for the reason `test_palette_parity.py` gives: the
    alternative is running node inside the backend suite. Each reader asserts it found
    something first, so a shape that stops being recognisable fails loudly instead of
    passing against an empty set.
    """

    FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
    CLIENT = FRONTEND / "api" / "client.ts"
    DIALOGS = FRONTEND / "components" / "SetupDialogs.tsx"

    @staticmethod
    def _record_keys(path: Path, name: str) -> set[str]:
        """The keys of a `NAME: Record<CameraKind, …> = { … }` object literal."""
        text = path.read_text(encoding="utf-8")
        block = re.search(rf"{name}: Record<CameraKind, [^>]+> = \{{(.*?)\n\}}", text, re.S)
        assert block is not None, f"no recognisable {name} in {path.name}"
        return set(re.findall(r"^\s*([A-Z][A-Z0-9_]*):", block.group(1), re.M))

    def test_every_kind_says_which_schemes_its_address_may_be_written_with(self) -> None:
        """`KIND_SCHEMES` is the eighth copy of the kind list, and the newest.

        A kind missing from it is worse than a kind missing from `KIND_WORDS`: `well_formed`
        reads it with `.get(kind, frozenset())`, so an absent kind quietly becomes "no
        address is ever well formed for you" — no advice, no exception, and the honest
        sentence about the address for every address. Silent, and in the direction that
        looks like the code working.
        """
        assert set(KIND_SCHEMES) == set(KINDS), (
            f"KIND_SCHEMES covers {sorted(KIND_SCHEMES)}; the resolver has {sorted(KINDS)}"
        )
        for kind, schemes in KIND_SCHEMES.items():
            assert schemes, f"{kind} has no scheme it can be written with, so nothing fits it"
            assert all(s == s.lower() for s in schemes), f"{kind}: compared lower-cased"

    def test_a_phone_address_written_with_a_scheme_no_phone_serves_is_refused(self) -> None:
        """The IPWEBCAM half of `KIND_SCHEMES`, asked behaviourally rather than structurally.

        `test_every_kind_says_which_schemes...` checks that the entry exists, is non-empty
        and is lower-cased. All three stay true when the set is *widened*: adding `gopher`
        to the IPWEBCAM entry leaves the whole suite green, because nothing anywhere asks
        this kind to refuse a scheme.

        That is the vacuity the scheme gate was added to close, in the mirror image. The
        docstring on `KIND_SCHEMES` names `gopher://192.168.1.42:8080/video` as the exact
        string that used to pass — `IPWEBCAM` rebuilds its candidates through
        `parse_endpoint`, which throws the typed scheme away and yields three clean
        `http`/`rtsp` URLs — so that string is the one asked here.

        The entry admits `""` on purpose (the help text asks for a bare `host:port`), so the
        positive rows are here too: a gate that refuses everything would pass the negative
        row on its own.
        """
        assert well_formed(KIND_IPWEBCAM, "gopher://192.168.1.42:8080/video") is False, (
            "a scheme no phone serves is being called a complete phone address — the same "
            "vacuity the scheme gate exists to close, on the other kind"
        )
        assert accepts(KIND_IPWEBCAM, "gopher://192.168.1.42:8080/video") is True, (
            "and `accepts` still says yes, which is why `well_formed` has to say no"
        )
        for admitted in (
            "192.168.1.42:8080",
            "http://192.168.1.42:8080/video",
            "https://192.168.1.42:8080/video",
        ):
            assert well_formed(KIND_IPWEBCAM, admitted) is True, (
                f"{admitted!r} is a shape the app itself serves and it is being refused"
            )

    def test_the_rtsp_scheme_list_and_the_decoders_allowlist_cannot_drift_apart(self) -> None:
        """The two scheme lists that must agree, pinned to each other across two files.

        `KIND_SCHEMES[RTSP]` decides what `well_formed` calls an RTSP address.
        `ALLOWED_STREAM_SCHEMES` in `app/vision/stream.py` decides what the decoder will
        actually open. They are byte-identical today and neither file mentions the other,
        which is the whole problem: they can drift apart one file at a time and no gate
        notices.

        Measured, on this commit: adding `rtmp` to `ALLOWED_STREAM_SCHEMES` alone leaves the
        entire suite green. `well_formed(RTSP, "rtmp://...")` keeps returning False — the
        advice layer still calls it a mistyped address — while `probe_stream` would happily
        hand `rtmp://...` to the decoder. An address the product refuses to describe and
        agrees to open is precisely this PR's own bug class, walked back in from the file
        next door.

        So the invariant is stated as equality rather than as either direction of
        containment. A scheme the decoder gains has to be a scheme the advice layer admits,
        and a scheme the advice layer admits has to be one the decoder will open; either
        gap is a defect, so neither is allowed.
        """
        assert KIND_SCHEMES[KIND_RTSP] == ALLOWED_STREAM_SCHEMES, (
            "the RTSP scheme lists have drifted: `well_formed` admits "
            f"{sorted(KIND_SCHEMES[KIND_RTSP])} and the decoder opens "
            f"{sorted(ALLOWED_STREAM_SCHEMES)}. Whichever moved, the other has to move "
            "with it — a scheme that is opened but not described, or described but not "
            "opened, is the defect this PR exists to remove."
        )

    def test_a_scheme_neither_list_holds_is_refused_by_both(self) -> None:
        """The equality above with behaviour under it, so it cannot pass vacuously.

        Equality of two empty sets is also equality. This asks the question the equality is
        a proxy for, of a scheme that is a plausible mistake rather than an absurd one:
        `rtmp` is a real streaming scheme, and the one a reader would reach for first when
        widening either list.
        """
        assert "rtmp" not in ALLOWED_STREAM_SCHEMES, "the decoder would open it"
        assert well_formed(KIND_RTSP, "rtmp://10.0.0.5:1935/ch1") is False, (
            "and the advice layer would call it a complete address"
        )

    def test_each_kinds_own_correct_address_is_well_formed_for_it(self) -> None:
        """The other direction, and the one that catches a scheme set trimmed too far.

        `test_every_kind_says_which_schemes…` passes for a set of the wrong schemes. This
        one takes each kind's canonical address — the shape `ops/` documents and the shape
        the dialog's own example shows — and asserts the kind still accepts it. Trimming
        `rtsp` out of the phone's set, or `rtsps` out of the CCTV set, fails here.
        """
        canonical = {
            KIND_RTSP: ("rtsp://10.0.0.5:554/ch1", "rtsps://10.0.0.5:322/ch1"),
            KIND_IPWEBCAM: (
                "192.168.1.42:8080",
                "http://192.168.1.42:8080/video",
                "https://192.168.1.42:8080/video",
                "rtsp://192.168.1.42:8080/h264_ulaw.sdp",
            ),
        }
        assert set(canonical) == set(KINDS), "a kind was added and left out of this table"
        for kind, addresses in canonical.items():
            for address in addresses:
                assert well_formed(kind, address) is True, f"{kind}: {address}"

    def test_the_wire_schema_offers_exactly_the_kinds_the_resolver_has(self) -> None:
        """`CameraKindName` is what turns a kind into a 422, and it is the copy that was
        missed. Both directions: a kind the API takes and the resolver cannot build
        candidates for is a stored row no probe knows what to do with."""
        from app.schemas.api import CameraKindName

        assert set(get_args(CameraKindName)) == set(KINDS), (
            f"app/schemas/api.py accepts {sorted(get_args(CameraKindName))}; the resolver "
            f"has {sorted(KINDS)}. Whichever is longer is a promise the other cannot keep."
        )

    def test_every_request_and_response_body_uses_that_one_literal(self) -> None:
        """So the pin above covers all of them. A second literal spelled out in a body
        schema would be a sixth copy, and this is the gate that would not have caught it."""
        schemas = Path(__file__).resolve().parents[1] / "app" / "schemas" / "api.py"
        text = schemas.read_text(encoding="utf-8")
        declared = re.findall(r"^CameraKindName = Literal\[([^\]]*)\]", text, re.M)
        assert len(declared) == 1, f"expected one CameraKindName, found {declared}"
        others = [
            line
            for line in text.splitlines()
            if re.search(r'Literal\[[^\]]*"(RTSP|IPWEBCAM)"', line)
            and not line.startswith("CameraKindName")
        ]
        assert others == [], f"a second copy of the kind list: {others}"

    def test_the_typescript_union_is_the_same_list(self) -> None:
        """Every `Record<CameraKind, …>` on the screens is checked against this union, so
        pinning it pins the dropdown, the examples and the help text with it."""
        text = self.CLIENT.read_text(encoding="utf-8")
        line = re.search(r"^export type CameraKind = (.+)$", text, re.M)
        assert line is not None, f"no CameraKind union in {self.CLIENT.name}"
        union = set(re.findall(r"'([A-Z][A-Z0-9_]*)'", line.group(1)))
        assert union == set(KINDS), f"{self.CLIENT.name} says {sorted(union)}"

    def test_the_dialog_has_an_example_and_a_help_sentence_for_each_kind(self) -> None:
        """`tsc` catches these through `Record<CameraKind, string>`, and this catches them
        in the same gate as everything else: a dropdown offering a kind with the other
        kind's example is the defect this dialog was rewritten to fix."""
        for name in ("EXAMPLE_ADDRESS", "KIND_HELP"):
            assert self._record_keys(self.DIALOGS, name) == set(KINDS), name

    @staticmethod
    def _record_blocks(path: Path, name: str) -> dict[str, str]:
        """The source text of each entry in a `NAME: Record<CameraKind, …>` literal.

        Text and not evaluated values: `KIND_HELP`'s entries are template literals
        concatenated across lines, and the alternative to reading them as text is running
        node inside the backend suite (`test_palette_parity.py`'s reasoning). What matters
        here is which example each sentence interpolates, and that is visible in the text.
        """
        text = path.read_text(encoding="utf-8")
        block = re.search(rf"{name}: Record<CameraKind, [^>]+> = \{{(.*?)\n\}}", text, re.S)
        assert block is not None, f"no recognisable {name} in {path.name}"
        body = block.group(1)
        starts = [
            (m.start(), m.group(1)) for m in re.finditer(r"^\s*([A-Z][A-Z0-9_]*):", body, re.M)
        ]
        assert starts, f"no entries found in {name}"
        out: dict[str, str] = {}
        for index, (offset, key) in enumerate(starts):
            end = starts[index + 1][0] if index + 1 < len(starts) else len(body)
            out[key] = body[offset:end]
        return out

    def test_each_kinds_example_address_is_a_real_address_for_that_kind(self) -> None:
        """P3 from round three: these were pinned on **keys only**, so the values could rot.

        `EXAMPLE_ADDRESS` is what the form is pre-filled with and what the help sentence
        quotes — it is how an operator decides which option they are looking at. Two keys
        with their values swapped satisfies a key check, `tsc`, and every existing test,
        and puts the RTSP URL in front of somebody who has chosen the phone: the one thing
        that kind refuses.

        Asserted through `well_formed` rather than against a copy of the literal, so this
        is a claim about the address being *right for its kind* and not a second place the
        string is written down. Swapping the two entries fails both directions at once.
        """
        examples = {
            kind: match.group(1)
            for kind, block in self._record_blocks(self.DIALOGS, "EXAMPLE_ADDRESS").items()
            if (match := re.search(r"'([^']+)'", block))
        }
        assert set(examples) == set(KINDS), f"unreadable EXAMPLE_ADDRESS values: {examples}"

        for kind, address in examples.items():
            assert well_formed(kind, address) is True, (
                f"the dialog offers {address!r} as the example for {kind}, and this module "
                f"does not consider it an address for {kind} at all"
            )
            for other in KINDS:
                if other != kind:
                    assert well_formed(other, address) is False, (
                        f"{address!r} is offered as {kind}'s example but is also a valid "
                        f"{other} address, so a swap of the two would not be detectable"
                    )

    def test_each_help_sentence_quotes_its_own_kinds_example(self) -> None:
        """The other half of P3, and the swap the dialog's own comment claims immunity to.

        `SetupDialogs.tsx` says the sentences are built around `EXAMPLE_ADDRESS[kind]`
        "so the example and the advice cannot come apart: swapping these two sentences
        swaps the examples with them and a test sees it". There was no such test. This is
        it: each entry must interpolate its own kind's example and not the other's.
        """
        blocks = self._record_blocks(self.DIALOGS, "KIND_HELP")
        assert set(blocks) == set(KINDS)

        for kind, block in blocks.items():
            assert f"EXAMPLE_ADDRESS.{kind}" in block, (
                f"{kind}'s help sentence does not quote {kind}'s own example"
            )
            for other in KINDS:
                if other != kind:
                    assert f"EXAMPLE_ADDRESS.{other}" not in block, (
                        f"{kind}'s help sentence quotes {other}'s example"
                    )


class TestTheScreenPromisesTheWaitTheProbeSpends:
    """Criterion 6 · FS-106. `Adding…` for 13 s with nothing moving reads as a hang.

    The dialog now states the worst case and counts up to it, which means it holds two
    numbers that belong to `sources.py`. This asserts the two files **agree about the
    numbers**, following `test_palette_parity.py`, and it is deliberately the weaker claim:
    it cannot assert a rendered second. What is rendered — the figure, the bound, and that
    the figure moves — is asserted in `frontend/src/__tests__/cameras.test.tsx`, which
    renders it.

    That is still the drift worth catching. Nobody changes a probe timeout by editing a
    React component; they change it here, and the screen goes on promising the old number.
    """

    DIALOGS = (
        Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "SetupDialogs.tsx"
    )
    #: The candidate counts moved here when the dialog gained a kind selector: they are
    #: per-kind now, and they sit beside that kind's own wording so one screen cannot use
    #: one number and another screen the other.
    YARD = Path(__file__).resolve().parents[2] / "frontend" / "src" / "yard.ts"

    #: A sample address per kind, in the shape that kind accepts. `candidate_urls` builds a
    #: phone's list by parsing host and port, so a bare `host:port` is what it needs there.
    #:
    #: Checked against `KINDS` by `test_every_kind_the_backend_has_is_covered_here` rather
    #: than trusted: a kind missing from this table would otherwise silently drop out of
    #: every loop below, which is the failure this whole class exists to catch, one level up.
    SAMPLE = {KIND_RTSP: "rtsp://cam/1", KIND_IPWEBCAM: "192.168.1.42:8080"}

    def _worded(self) -> dict[str, str]:
        """`KIND_WORDS` from `yard.ts`, as `{kind: label}` — the same regex-not-parser trade."""
        text = self.YARD.read_text(encoding="utf-8")
        block = re.search(r"KIND_WORDS: Record<CameraKind, string> = \{(.*?)\}", text, re.S)
        if block is None:
            return {}
        return dict(re.findall(r"([A-Z][A-Z0-9_]*):\s*'([^']*)'", block.group(1)))

    def _candidates(self) -> dict[str, int]:
        """`KIND_CANDIDATES` from `yard.ts`, as `{kind: count}`.

        Same regex-not-parser trade as `_declared` below, and the same guard: the first
        test fails loudly when the shape stops being recognisable, rather than letting the
        parity assertions pass against an empty dict.
        """
        text = self.YARD.read_text(encoding="utf-8")
        block = re.search(r"KIND_CANDIDATES: Record<CameraKind, number> = \{(.*?)\}", text, re.S)
        if block is None:
            return {}
        return {
            name: int(value)
            for name, value in re.findall(r"([A-Z][A-Z0-9_]*):\s*(\d+)", block.group(1))
        }

    def _declared(self) -> dict[str, float]:
        """Every `export const NAME_S = <number>` in the dialog file.

        A regex rather than a JS parser, for the reason `test_palette_parity.py` gives: the
        alternative is running node inside the backend suite to evaluate two constants. The
        test below fails loudly if the shape changes enough to find nothing, rather than
        letting the parity assertions pass against an empty dict.
        """
        text = self.DIALOGS.read_text(encoding="utf-8")
        pattern = r"^export const ([A-Z][A-Z0-9_]*) = (\d+(?:\.\d+)?)$"
        return {name: float(value) for name, value in re.findall(pattern, text, re.M)}

    def test_the_constants_were_actually_found(self) -> None:
        declared = self._declared()
        assert {"PROBE_CONNECT_TIMEOUT_S", "PROBE_DECODE_TIMEOUT_S"} <= set(declared), (
            f"nothing recognisable in {self.DIALOGS.name}: found {sorted(declared)}"
        )
        candidates = self._candidates()
        # `set(KINDS)`, NOT the two literals this asserted before. With the literals written
        # out, adding a third kind to `sources.py` left this test — and the whole backend
        # suite — passing while the dialog could offer two of the three kinds the API
        # accepts, which is the exact defect this PR fixes and the exact defect its own test
        # could not see. The single source of truth is `KINDS`, so a kind that reaches the
        # backend and not the screen fails here until the screen offers it.
        assert set(candidates) == set(KINDS), (
            f"{self.YARD.name} offers {sorted(candidates)}; the backend accepts "
            f"{sorted(KINDS)}. A kind the API takes and the dialog cannot offer is a "
            "camera nobody can add."
        )

    def test_every_kind_the_backend_has_is_covered_here(self) -> None:
        """The loops below iterate `SAMPLE`, so `SAMPLE` has to be every kind there is.

        Without this, a third kind added to `sources.py` would simply not appear in
        `SAMPLE`, every parity loop would skip it, and the file would go green on two thirds
        of the truth — a test that passes by not looking.
        """
        assert set(self.SAMPLE) == set(KINDS), (
            f"no sample address for {sorted(set(KINDS) - set(self.SAMPLE))}: the parity "
            "assertions below would skip that kind entirely"
        )

    def test_the_words_for_each_kind_are_the_same_on_both_sides(self) -> None:
        """`sources.KIND_WORDS` and `yard.ts`'s must match, exactly and in both directions.

        Not decoration: `wrong_kind_advice` tells an operator to change "What kind of camera"
        to a named option, and the name it uses comes from the backend table. If the screen
        calls it something else, the refusal names an option that is not on the screen —
        which is the same defect as naming an address that was never wrong.
        """
        assert self._worded() == KIND_WORDS, (
            f"{self.YARD.name} says {self._worded()}; sources.py says {KIND_WORDS}"
        )
        assert set(KIND_WORDS) == set(KINDS), "every kind needs words before it can be offered"

    def test_the_screen_and_the_probe_agree_about_both_timeouts(self) -> None:
        declared = self._declared()
        assert declared["PROBE_CONNECT_TIMEOUT_S"] == CONNECT_TIMEOUT_S
        assert declared["PROBE_DECODE_TIMEOUT_S"] == DECODE_TIMEOUT_S

    def test_the_screen_and_the_probe_agree_about_the_number_of_addresses(self) -> None:
        """The bound is `len(candidates) × (connect + decode)`, so the count is half of it.

        Asserted for BOTH kinds, because the dialog now SENDS the kind rather than letting
        every camera take the server's `RTSP` default. A phone has three addresses and
        waits three times as long, so a screen quoting the RTSP figure for one would
        promise a third of the wait it really spends.
        """
        candidates = self._candidates()
        for kind, sample in self.SAMPLE.items():
            assert candidates[kind] == len(candidate_urls(kind, sample)), kind

    def test_the_bound_the_screen_states_is_the_one_the_probe_can_spend(self) -> None:
        declared = self._declared()
        candidates = self._candidates()
        for kind, sample in self.SAMPLE.items():
            promised = candidates[kind] * (
                declared["PROBE_DECODE_TIMEOUT_S"] + declared["PROBE_CONNECT_TIMEOUT_S"]
            )
            spendable = len(candidate_urls(kind, sample)) * (DECODE_TIMEOUT_S + CONNECT_TIMEOUT_S)
            assert promised == spendable, kind
