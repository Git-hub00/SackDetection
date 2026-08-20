"""Which URL to open for a camera — and for a phone, which endpoint actually answers.

Two kinds of camera (`cameras.kind`), and the difference is a URL shape rather than a
code path:

* **`RTSP`** — an ordinary CCTV camera, or the ingest server a phone pushes to. The
  operator types the URL and it is used **exactly as typed**: nothing in this module
  rewrites it, adds a port to it, or probes anything but it. Every camera that exists
  before this build is this kind (`server_default 'RTSP'`), so that path has to be
  unchanged, not merely compatible.
* **`IPWEBCAM`** — an Android phone running the **IP Webcam** app. The operator types
  the phone's *address*, not a URL, and the endpoint that serves video **differs
  between builds of the app**, so it is probed rather than guessed.

Everything this module assumes about IP Webcam is already written down in
`ops/usb-camera.md`, `ops/usb-to-cloud.md` and `ops/phone-over-internet.md`, learned
from a real phone rather than from documentation:

* the app is a **server, not a publisher** — something has to dial it, and until
  **Start server** is pressed at the bottom of its screen nothing is listening at all;
* a **username/password set in the app breaks capture**: the credentials would have to
  be repeated in the stream URL, so the documented setting is to leave both blank;
* its **endpoints differ between versions**, and a hard-coded guess fails as a *blank
  screen* rather than as an error — which is why `ops/usb-relay.sh` probes which one
  answers instead of assuming, and why this does too;
* **MJPEG cannot travel over RTMP**, so the MJPEG endpoints are read directly over HTTP
  and are not routed through an ingest server.

**Why the failure detail is so long.** `ops/usb-to-cloud.md` records "cannot reach the
camera" with no detail as the message that wasted hours. The things that stop a phone
serving video have *different fixes* — press Start server, use the other endpoint, clear
the password in the app — and a message that does not say which one sends somebody to
the wrong screen. So every candidate that was tried is reported with how it failed, and
the fix named first. FS-101 asks for exactly this: probe failure reports "a specific
error (connection refused / auth failed / timeout / unsupported codec)".

The three-way distinction is made **before** a decoder is involved, because a decoder
cannot make it: `cv2.VideoCapture` returns the same "could not open" for a refused
connection, a 401 and an HTML page. So the endpoint is inspected at the protocol level
first (HTTP status and content type, or an RTSP `DESCRIBE`), and only something that
claims to be video is then handed to the decoder to prove it really is (FS-101).

**FS-106 is the id for all of the above** — the two kinds, the fixed candidate order, the
six distinguished failures, and the decision made at the protocol level before a decoder is
involved. The references to FS-101 stay because they are true and narrower: FS-101 enumerates
"stream URL (RTSP) or capture-device ID", which an MJPEG endpoint served by a phone over HTTP
is neither of, and it is the sentence the probe-failure wording was written against. What
FS-106 adds, and what this module is built on, is that the kind is **stored** rather than
inferred from the URL scheme — a phone legitimately sits on an `rtsp://` URL when the app's
RTSP option is on, and a kind read back off the scheme would re-probe it as one fixed URL and
report a phone that had merely been handed a new address as a dead camera.
"""

from __future__ import annotations

import socket
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import SplitResult, urlsplit

import structlog

from app.vision.stream import IPWEBCAM_MJPEG_PATHS, IPWEBCAM_RTSP_PATH

log = structlog.get_logger("camera-sources")

#: The two values of `cameras.kind`. The literals, not an import of the column, because
#: this module is a pure function of (kind, address) and must be testable without a
#: database — but they are the same strings the column stores (contract §1).
KIND_RTSP = "RTSP"
KIND_IPWEBCAM = "IPWEBCAM"
KINDS = (KIND_RTSP, KIND_IPWEBCAM)

#: IP Webcam's own default port. Every screenshot in `ops/` shows `:8080`, and an
#: operator who types only an IP means this.
DEFAULT_IPWEBCAM_PORT = 8080

#: How long to wait for the endpoint to answer at the protocol level. A phone that has
#: gone to sleep answers nothing, and this is the bound that stops it holding anything.
CONNECT_TIMEOUT_S = 3.0
#: How long to wait for the decoder to produce one frame. The same 8 s `probe_stream`
#: already defaults to, deliberately: an `RTSP` camera must come out of this function
#: having been probed exactly as it was before there was a function.
DECODE_TIMEOUT_S = 8.0

# ---------------------------------------------------------------------------
# Why a candidate failed. Four of these come straight from FS-101's list
# (connection refused / auth failed / timeout / unsupported codec); the fifth and
# sixth exist because "the name does not resolve" and "it decodes to nothing" are
# also different jobs for whoever reads the message.
# ---------------------------------------------------------------------------
#
# A `Literal` rather than bare strings, so a misspelled failure name is a type error
# instead of a value that quietly matches nothing and drops the fix out of the message.
Failure = Literal[
    "no_listener", "timed_out", "unresolved", "auth_required", "not_video", "not_decodable"
]

NO_LISTENER: Failure = "no_listener"
TIMED_OUT: Failure = "timed_out"
UNRESOLVED: Failure = "unresolved"
AUTH_REQUIRED: Failure = "auth_required"
NOT_VIDEO: Failure = "not_video"
NOT_DECODABLE: Failure = "not_decodable"

#: The sentence that names the fix, one per failure. These are the words an operator
#: acts on, so they name a screen and a button rather than a diagnosis.
FIXES: dict[Failure, str] = {
    NO_LISTENER: ("Open IP Webcam on the phone and press Start server at the bottom of its screen"),
    TIMED_OUT: (
        "Check the phone is awake, on the same network as this server, "
        "and that its address has not changed"
    ),
    UNRESOLVED: "Check the address — that name could not be looked up",
    AUTH_REQUIRED: (
        "Clear Login and Password in IP Webcam: a password set in the app cannot be "
        "carried on the stream"
    ),
    NOT_VIDEO: (
        "Something is answering on that address but not with video. Check it is IP Webcam, "
        "that Start server is pressed, and read the address printed at the bottom of its screen"
    ),
    NOT_DECODABLE: (
        "That endpoint answered as video but no picture came out of it. Lower the resolution "
        "in IP Webcam's Video preferences and start the server again"
    ),
}

#: Which fix to lead with when the candidates disagree. An endpoint that asked for a
#: password is the most specific thing anyone learned, so it outranks a neighbour that
#: merely refused; "nothing is listening anywhere" is the least specific and comes last.
_FIX_PRECEDENCE: tuple[Failure, ...] = (
    AUTH_REQUIRED,
    NOT_DECODABLE,
    NOT_VIDEO,
    UNRESOLVED,
    NO_LISTENER,
    TIMED_OUT,
)

#: Content types IP Webcam serves a picture with. `multipart/x-mixed-replace` is the
#: MJPEG stream; `image/jpeg` is a single shot, which proves the server is up and the
#: endpoint is right even though it is not a stream.
_VIDEO_CONTENT_PREFIXES = ("multipart/", "image/", "video/")


class AddressError(ValueError):
    """The operator's address cannot be turned into an endpoint, and why."""


@dataclass(frozen=True)
class Endpoint:
    """A host and a port, with the port always decided."""

    host: str
    port: int

    def __str__(self) -> str:
        # Brackets restored for IPv6: urlsplit strips them from `hostname`, and a bare
        # `fe80::1:8080` is not a parseable authority.
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


@dataclass(frozen=True)
class Attempt:
    """One candidate URL and what happened when it was tried."""

    url: str
    ok: bool
    failure: Failure | None = None
    #: One line, in an operator's words: what this endpoint did.
    detail: str = ""
    #: HTTP or RTSP status, when there was one. `None` means nothing answered.
    status: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """The wire shape. `url` is redacted here and NOT on the dataclass.

        `resolution.url` is what gets written to `cameras.stream_url`, and an RTSP camera's
        stored URL has to keep its credentials or it will not open. So the field stays
        whole and only the serialised form is cleaned — storage reads the dataclass, every
        caller that puts this in an HTTP body or a log reads this.

        Missed when `redacted()` was introduced: it was wired into `failure_detail()` and
        the `camera_source_unresolved` log line, and this dict rides into the 422 body from
        `create_camera` alongside the cleaned sentence. Measured on the deployed API — the
        message read `rtsp://…@10.0.0.5:554/ch1` while `attempts[0].url` two keys later
        read `rtsp://cctv:s3cret@10.0.0.5:554/ch1`. The same defect, one field over.
        """
        return {
            "url": redacted(self.url),
            "ok": self.ok,
            "failure": self.failure,
            "detail": self.detail,
            "status": self.status,
        }


@dataclass(frozen=True)
class Resolution:
    """Which URL to store and open, or every reason there is none."""

    ok: bool
    kind: str
    #: The URL that answered, and the one to store in `cameras.stream_url`. `None` on
    #: failure — a camera must never be left pointing at a guess.
    url: str | None
    detail: str
    attempts: tuple[Attempt, ...] = ()
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    below_floor: bool | None = None
    #: The raw probe payload for `cameras.probe`, exactly as `probe_stream` returns it.
    probe: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """The shape `POST /api/cameras/{id}/test` reports (contract §3).

        `attempts` rides along because it is the entire point of the ticket: a caller
        that drops it turns this back into "cannot reach the camera".
        """
        return {
            "ok": self.ok,
            "detail": self.detail,
            # Redacted for the same reason as `Attempt.as_dict`, and it matters more here:
            # `/test` can be called against a camera somebody else configured, so this
            # would hand its password to a caller who never had it.
            "url": redacted(self.url) if self.url else self.url,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "attempts": [attempt.as_dict() for attempt in self.attempts],
        }


def parse_endpoint(address: str, *, default_port: int = DEFAULT_IPWEBCAM_PORT) -> Endpoint:
    """Turn whatever the operator typed into a host and a port.

    All of these are the same phone, because all of them get typed:

    * `192.168.1.42`                      → :8080 assumed
    * `192.168.1.42:8080`
    * `http://192.168.1.42:8080/video`    → the URL they copied out of the app
    * `192.168.1.42:8080/video`           → the URL without its scheme

    A missing port becomes IP Webcam's own 8080 **even when a scheme is present**: this
    field is documented as the phone's address, and `http://192.168.1.42/` on a phone is
    far more likely to be a dropped `:8080` than a real server on port 80.

    Credentials are refused rather than dropped. IP Webcam's documented setting is to
    leave Login and Password blank (`ops/usb-to-cloud.md`), so an address carrying them
    describes a phone that will not stream; silently ignoring them would produce the
    401 further down with no explanation of where it came from.
    """
    text = (address or "").strip()
    if not text:
        raise AddressError("no address was given: type the phone's address, e.g. 192.168.1.42:8080")
    if "://" in text:
        candidate = text
    else:
        # `urlsplit` only finds a host inside a netloc, and a bare `host:port` parses as
        # a path (or, with a leading letter, as a scheme). `//` makes it an authority.
        candidate = f"//{text.split('/', 1)[0]}"
    parsed = urlsplit(candidate)
    try:
        port = parsed.port
    except ValueError as exc:
        raise AddressError(f"{text!r} does not have a usable port: {exc}") from exc
    host = parsed.hostname
    if not host:
        raise AddressError(
            f"{text!r} does not contain a host: type the phone's address, e.g. 192.168.1.42:8080"
        )
    if parsed.username or parsed.password:
        # The address is echoed with the credential replaced, not with it printed back.
        #
        # This message reaches an HTTP response body and structlog. The stack has no
        # authentication of its own (R-06) and the deployment's port 80 answers the whole
        # internet, so echoing what was typed puts an operator's phone password somewhere
        # neither of them chose to put it. They typed it; they do not need it read back.
        #
        # The host and port survive, which is the whole diagnostic value of quoting the
        # address at all — the operator has to be able to tell which address was refused
        # when several are being tried.
        raise AddressError(
            f"{_without_credentials(parsed)!r} carries a username or password. IP Webcam "
            "cannot carry one on the stream — clear Login and Password in the app and type "
            "the address on its own"
        )
    return Endpoint(host=host, port=port or default_port)


def _without_credentials(parsed: SplitResult) -> str:
    """The address as typed, with any userinfo replaced by a fixed marker.

    Reconstructed from the parse rather than edited out of the raw string, so a password
    that happens to contain an `@` or a `:` cannot survive a substring removal — which is
    exactly the shape of redaction bug that leaks the thing it was written to hide.
    """
    host = parsed.hostname or ""
    authority = f"[{host}]" if ":" in host else host
    if parsed.port is not None:
        authority = f"{authority}:{parsed.port}"
    scheme = f"{parsed.scheme}://" if parsed.scheme else ""
    return f"{scheme}\u2026@{authority}"


def redacted(url: str) -> str:
    """A URL safe to put in a response body or a log line.

    RTSP is the case that matters. A CCTV camera's URL *legitimately* carries
    `user:pass@` — `resolve_source` accepts one and deliberately never inspects RTSP first,
    because a server that answers an unauthenticated DESCRIBE with 401 would otherwise get
    a working camera rejected with "clear the password". So the addresses most likely to
    hold a credential are exactly the ones this product is designed to accept, and every
    failure message quoting one back was publishing it: to an HTTP body on a stack with no
    authentication of its own (R-06), and to structlog.

    Rebuilt from the parse, never edited out of the string: a password containing `@` or `:`
    survives a substring removal, which is the shape of redaction bug that leaks the thing
    it was written to hide.

    A URL with no userinfo comes back unchanged, so this is safe to apply everywhere and
    there is no second code path deciding whether to call it.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        # Unparseable: return nothing rather than the raw string. A caller that cannot be
        # told which address failed is a worse outcome than a leak only in the sense that
        # nobody is harmed by it.
        return "<unreadable address>"
    if not (parsed.username or parsed.password):
        return url
    host = parsed.hostname or ""
    authority = f"[{host}]" if ":" in host else host
    if parsed.port is not None:
        authority = f"{authority}:{parsed.port}"
    rest = url.split(f"@{authority}", 1)[-1] if f"@{authority}" in url else ""
    scheme = f"{parsed.scheme}://" if parsed.scheme else ""
    return f"{scheme}\u2026@{authority}{rest}"


def candidate_urls(kind: str, address: str) -> list[str]:
    """Every URL worth trying for this camera, in the order to try them.

    For `RTSP` there is exactly one and it is the address itself — an existing camera
    must not acquire a probe it never had.

    For `IPWEBCAM`, the order is the order of decreasing reliability, which is a fact
    about the app and not a preference: `/video` is the MJPEG stream every build serves,
    `/videofeed` is what older builds call it, and the RTSP endpoint exists only when
    RTSP is switched on in the app's settings.

    The HTTP candidates are plain `http://` whatever the operator typed, because that is
    what the app serves — its HTTPS listener is off by default and nothing in `ops/`
    uses it. A typed `https://` is therefore not carried over; if that ever matters the
    failure names every URL that *was* tried, so it is visible rather than mysterious.
    """
    if kind == KIND_RTSP:
        return [address.strip()]
    if kind != KIND_IPWEBCAM:
        raise AddressError(f"unknown camera kind {kind!r}: expected one of {list(KINDS)}")
    endpoint = parse_endpoint(address)
    urls = [f"http://{endpoint}{path}" for path in IPWEBCAM_MJPEG_PATHS]
    urls.append(f"rtsp://{endpoint}{IPWEBCAM_RTSP_PATH}")
    return urls


# ---------------------------------------------------------------------------
# Protocol-level inspection: the step that tells the three failures apart.
# ---------------------------------------------------------------------------


def inspect_endpoint(url: str, *, timeout_s: float = CONNECT_TIMEOUT_S) -> Attempt:
    """Ask one candidate what it is, without opening a decoder.

    Returns an `Attempt` that is either `ok` — meaning *it answered as video, now prove
    it decodes* — or carries the failure and the fix.
    """
    scheme = urlsplit(url).scheme.lower()
    if scheme in ("http", "https"):
        return _inspect_http(url, timeout_s=timeout_s)
    return _inspect_rtsp(url, timeout_s=timeout_s)


def _socket_failure(url: str, where: str, exc: OSError, timeout_s: float) -> Attempt:
    """Classify a connection that never became a conversation."""
    if isinstance(exc, socket.gaierror):
        return _fail(
            url, UNRESOLVED, f"the address {where!r} could not be looked up ({_reason(exc)})"
        )
    if isinstance(exc, TimeoutError):
        return _fail(url, TIMED_OUT, f"{where} did not answer within {timeout_s:g}s")
    if isinstance(exc, ConnectionRefusedError):
        return _fail(url, NO_LISTENER, f"nothing is listening on {where} (connection refused)")
    return _fail(url, NO_LISTENER, f"{where} could not be reached ({_reason(exc)})")


def _inspect_http(url: str, *, timeout_s: float) -> Attempt:
    """HTTP status and content type, which is where the three cases separate.

    * refused / timed out → nothing is serving (Start server was not pressed)
    * `401` → the app has a password set, and it must be cleared
    * `200` with an HTML or text body, or `404` → the server is up and this is the
      wrong endpoint for this build
    * `200` with a multipart or image body → video, so far as HTTP can tell
    """
    import http.client

    parsed = urlsplit(url)
    host = parsed.hostname or ""
    secure = parsed.scheme.lower() == "https"
    port = parsed.port or (443 if secure else 80)
    where = f"{host}:{port}"
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    factory = http.client.HTTPSConnection if secure else http.client.HTTPConnection
    connection = factory(host, port, timeout=timeout_s)
    try:
        connection.request("GET", path, headers={"User-Agent": "SackCount/camera-probe"})
        response = connection.getresponse()
    except OSError as exc:
        return _socket_failure(url, where, exc, timeout_s)
    except http.client.HTTPException as exc:
        # Something is on the port but it is not speaking HTTP.
        return _fail(
            url, NOT_VIDEO, f"{where} answered, but not as an HTTP server ({_reason(exc)})"
        )
    else:
        status = response.status
        reason = (response.reason or "").strip()
        content_type = (response.headers.get("Content-Type") or "").strip()
        if status in (401, 407):
            return _fail(
                url,
                AUTH_REQUIRED,
                f"{where} asked for a username and password (HTTP {status})",
                status=status,
            )
        if status >= 300 or not content_type:
            return _fail(
                url,
                NOT_VIDEO,
                f"answered HTTP {status} {reason}".rstrip() + ", not video",
                status=status,
            )
        if not content_type.lower().startswith(_VIDEO_CONTENT_PREFIXES):
            return _fail(
                url,
                NOT_VIDEO,
                f"answered HTTP {status} with {content_type!r}, which is not video",
                status=status,
            )
        return Attempt(
            url=url, ok=True, detail=f"answered HTTP {status} with {content_type}", status=status
        )
    finally:
        # Closed without draining: the MJPEG body never ends, and the question this
        # function asks was answered by the headers.
        connection.close()


def _inspect_rtsp(url: str, *, timeout_s: float) -> Attempt:
    """One `DESCRIBE`, for the same three-way split over RTSP.

    `cv2.VideoCapture` cannot make this distinction — every one of these comes back as
    "could not be opened" — and IP Webcam serves RTSP only when it is switched on in
    the app, so "the port answers but not as RTSP" is the *expected* outcome here rather
    than an exotic one. Reporting it as such is what stops an operator hunting a network
    fault for a setting.
    """
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or (322 if parsed.scheme.lower() == "rtsps" else 554)
    where = f"{host}:{port}"
    request = (
        f"DESCRIBE {url} RTSP/1.0\r\n"
        "CSeq: 1\r\n"
        "Accept: application/sdp\r\n"
        "User-Agent: SackCount/camera-probe\r\n"
        "\r\n"
    ).encode()
    try:
        with socket.create_connection((host, port), timeout=timeout_s) as connection:
            connection.settimeout(timeout_s)
            connection.sendall(request)
            first_line = _read_line(connection)
    except OSError as exc:
        return _socket_failure(url, where, exc, timeout_s)
    if not first_line:
        return _fail(url, NOT_VIDEO, f"{where} accepted the connection and then said nothing")
    status, reason = _status_line(first_line)
    if status is None:
        return _fail(url, NOT_VIDEO, f"{where} answered {first_line.strip()!r}, which is not RTSP")
    if status in (401, 407):
        return _fail(
            url,
            AUTH_REQUIRED,
            f"{where} asked for a username and password (RTSP {status})",
            status=status,
        )
    if status >= 300:
        return _fail(
            url,
            NOT_VIDEO,
            f"answered RTSP {status} {reason}".rstrip() + ", so that endpoint is not being served",
            status=status,
        )
    return Attempt(url=url, ok=True, detail=f"answered RTSP {status}", status=status)


def _read_line(connection: socket.socket, *, limit: int = 512) -> str:
    """The first line of a response, and no more of it than that."""
    chunks: list[bytes] = []
    size = 0
    while size < limit:
        chunk = connection.recv(1)
        if not chunk:
            break
        if chunk == b"\n":
            break
        chunks.append(chunk)
        size += 1
    return b"".join(chunks).decode("latin-1").strip()


def _status_line(line: str) -> tuple[int | None, str]:
    parts = line.split(None, 2)
    if len(parts) < 2 or not parts[0].upper().startswith("RTSP/"):
        return None, ""
    try:
        return int(parts[1]), (parts[2] if len(parts) > 2 else "")
    except ValueError:
        return None, ""


def _fail(url: str, failure: Failure, detail: str, *, status: int | None = None) -> Attempt:
    return Attempt(url=url, ok=False, failure=failure, detail=detail, status=status)


def _reason(exc: BaseException) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__


# ---------------------------------------------------------------------------
# Decoding: proving that what answered is really a picture.
# ---------------------------------------------------------------------------


def decode_endpoint(url: str, *, timeout_s: float = DECODE_TIMEOUT_S) -> dict[str, Any]:
    """Open one candidate and read one frame, via the module that owns decoders.

    HTTP MJPEG and RTSP go to different functions because `probe_stream`'s scheme
    allow-list is a security control (threat-model surface 4) and must keep refusing a
    bare `http://` URL. `probe_mjpeg` accepts only IP Webcam's two endpoints.
    """
    from app.vision.stream import probe_mjpeg, probe_stream

    scheme = urlsplit(url).scheme.lower()
    if scheme in ("http", "https"):
        return probe_mjpeg(url, timeout_s=timeout_s)
    return probe_stream(url, timeout_s=timeout_s)


def resolve_source(
    kind: str,
    address: str,
    *,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    decode_timeout_s: float = DECODE_TIMEOUT_S,
    inspect: Any = None,
    decode: Any = None,
) -> Resolution:
    """Find the URL to store and open for this camera (FS-101).

    For `RTSP` this is one probe of the address as typed — the behaviour every existing
    camera already has.

    For `IPWEBCAM` the candidates are tried in order and **the first that yields a frame
    wins**; its URL is what gets stored, so the picture the operator later sees comes
    from the endpoint that was actually proven. Nothing succeeds on the strength of an
    HTTP header alone: a `200 multipart/x-mixed-replace` is a claim, and the frame is the
    evidence.

    **An `RTSP` camera is not inspected first, only decoded** — the one probe it has
    always had. Not a shortcut: a CCTV URL carries its credentials
    (`rtsp://user:pass@host/path`), an unauthenticated `DESCRIBE` to such a camera is
    answered `401`, and a camera that works perfectly would be refused as "clear the
    password". The extra round trip is worth it only where the address cannot carry
    credentials, which for IP Webcam is enforced by `parse_endpoint`.

    Worst case is bounded by `len(candidates) × (connect_timeout_s + decode_timeout_s)`,
    and in the case that matters — a phone asleep or switched off — by the connect
    timeout alone, because no decoder is opened for an endpoint that never answered.
    """
    inspect = inspect or inspect_endpoint
    decode = decode or decode_endpoint
    urls = candidate_urls(kind, address)
    inspect_first = kind == KIND_IPWEBCAM

    attempts: list[Attempt] = []
    for url in urls:
        looked = Attempt(url=url, ok=True)
        if inspect_first:
            looked = inspect(url, timeout_s=connect_timeout_s)
            if not looked.ok:
                attempts.append(looked)
                continue
        probe = decode(url, timeout_s=decode_timeout_s)
        if not probe.get("ok"):
            reason = probe.get("reason") or "no reason given"
            detail = (
                f"{looked.detail}, but no frame could be decoded from it ({reason})"
                if looked.detail
                else reason
            )
            attempts.append(
                Attempt(
                    url=url,
                    ok=False,
                    failure=NOT_DECODABLE,
                    detail=detail,
                    status=looked.status,
                )
            )
            continue
        attempts.append(Attempt(url=url, ok=True, detail=looked.detail, status=looked.status))
        resolution = Resolution(
            ok=True,
            kind=kind,
            url=url,
            detail=_success_detail(url, probe, attempts),
            attempts=tuple(attempts),
            width=probe.get("width"),
            height=probe.get("height"),
            fps=probe.get("fps"),
            below_floor=probe.get("below_floor"),
            probe=probe,
        )
        log.info(
            "camera_source_resolved",
            kind=kind,
            url=url,
            tried=len(attempts),
            of=len(urls),
        )
        return resolution

    resolution = Resolution(
        ok=False,
        kind=kind,
        url=None,
        detail=failure_detail(kind, address, tuple(attempts)),
        attempts=tuple(attempts),
    )
    log.warning(
        "camera_source_unresolved",
        kind=kind,
        tried=[redacted(attempt.url) for attempt in attempts],
        failures=[attempt.failure for attempt in attempts],
    )
    return resolution


def _success_detail(url: str, probe: dict[str, Any], attempts: list[Attempt]) -> str:
    """Name the endpoint that answered, and any that had to be ruled out first."""
    size = ""
    if probe.get("width") and probe.get("height"):
        size = f" ({probe['width']}x{probe['height']})"
    text = f"{url} answered with video{size}."
    rejected = [attempt for attempt in attempts if not attempt.ok]
    if rejected:
        tried = "; ".join(f"{attempt.url} — {attempt.detail}" for attempt in rejected)
        text += f" Ruled out first: {tried}."
    return text


def failure_detail(kind: str, address: str, attempts: tuple[Attempt, ...]) -> str:
    """The fix first, then every candidate and how each one failed.

    A bare "cannot reach the camera" is what `ops/usb-to-cloud.md` records as having
    wasted hours, so this names each address that was tried. The fix leads because it is
    the only part that tells somebody what to do next.

    An `RTSP` camera gets the probe's own reason and no IP Webcam advice: there is one
    address, the operator typed all of it, and "press Start server" would be nonsense
    about a CCTV camera on a pole.
    """
    if not attempts:
        return f"No address could be built for {address!r}."
    if kind != KIND_IPWEBCAM:
        first = attempts[0]
        return f"{redacted(first.url)} could not be opened: {first.detail}."
    failures = {attempt.failure for attempt in attempts}
    leading = next((name for name in _FIX_PRECEDENCE if name in failures), None)
    fix = FIXES[leading].rstrip(".") if leading else ""
    numbered = " ".join(
        f"({index}) {redacted(attempt.url)} — {attempt.detail}."
        for index, attempt in enumerate(attempts, start=1)
    )
    count = len(attempts)
    plural = "address" if count == 1 else "addresses"
    head = f"Nothing answered with video at {_endpoint_of(address)}."
    if fix:
        head += f" {fix}."
    return f"{head} Tried {count} {plural}: {numbered}"


def _endpoint_of(address: str) -> str:
    try:
        return str(parse_endpoint(address))
    except AddressError:  # pragma: no cover - candidate_urls would have raised first
        return address
