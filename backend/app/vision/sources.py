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

**For an `RTSP` camera the same distinction is made afterwards instead, and only once the
decoder has failed** (SAC-81). A CCTV URL carries its credentials, so it is never sent an
unauthenticated `DESCRIBE` — that would refuse a working camera with "clear the password".
But a bare TCP handshake carries no credentials and cannot be answered `401`, and it was
being thrown away: the owner's first real camera reported *"the stream could not be
opened"* for an address the server has no route to, which reads exactly like a mistyped
password and sent them looking in the wrong place. `connect_only` now says which it was,
*after* the decode, so a camera that works is never subjected to the check and cannot be
refused by it. The order is the safety property; a test pins it, not this paragraph.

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

import errno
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

#: What each kind is CALLED on the screen that adds a camera — the exact strings in
#: `KIND_WORDS` in `frontend/src/yard.ts`, pinned to them by a test.
#:
#: Duplicated across the stack on purpose. A refusal that says "change the kind of camera"
#: has to name the option the operator is looking at, and "IPWEBCAM" is not on the screen
#: anywhere: the dropdown says *Phone running the IP Webcam app*. Telling somebody to pick a
#: value they cannot find is the same class of defect as telling them to check an address
#: that was never wrong.
KIND_WORDS: dict[str, str] = {
    KIND_RTSP: "CCTV camera over RTSP",
    KIND_IPWEBCAM: "Phone running the IP Webcam app",
}

#: The URL schemes each kind's address may be **written with** — `""` meaning none typed.
#:
#: This exists because `well_formed` had no way to fail an `RTSP` address. Its two other
#: halves are read off `candidate_urls`, and `candidate_urls(KIND_RTSP, x) == [x]`, so both
#: comparisons compared a string to itself: `well_formed(KIND_RTSP, ·)` was provably
#: identical to `accepts(KIND_RTSP, ·)` — measured over 22 strings, not one differed. The
#: docstring called that "trivially and *provably*" correct, and that phrasing was the hole:
#: a tautology is not a proof of anything except its own emptiness.
#:
#: The scheme is the one thing about an `RTSP` address that a URL parser cannot normalise
#: into agreement with itself, and it is load-bearing precisely for `RTSP`, because
#: `inspect_endpoint` files **everything that is not http/https** under RTSP. So
#: `rtp://10.0.0.5:554/ch1` — `rtsp` with a letter dropped, the likeliest typo of the scheme
#: there is — was dialled as RTSP, came back as a normal unreachable host, and was reported
#: as a complete address. It is not one; nothing speaks `rtp` here.
#:
#: Read off the **typed** scheme for both kinds, not off the candidates, and that asymmetry
#: is the point. `IPWEBCAM` rebuilds its candidates from `parse_endpoint`, discarding the
#: typed scheme, so a check on the candidates' schemes is vacuous there in exactly the way
#: the authority check was vacuous for `RTSP` — `gopher://192.168.1.42:8080/video` would
#: rebuild to three `http`/`rtsp` URLs and pass. One rule, asked of what the operator wrote.
#:
#: `IPWEBCAM` admits `""` because the dialog's help text asks for a bare `host:port`, and
#: `http`/`https`/`rtsp` because those are the three the app itself serves and the operator
#: pastes. `RTSP` admits no empty scheme: a bare `host:port` has no host as far as
#: `_dial_target` is concerned, so `accepts` already refuses it and this adds nothing there.
KIND_SCHEMES: dict[str, frozenset[str]] = {
    KIND_RTSP: frozenset({"rtsp", "rtsps"}),
    KIND_IPWEBCAM: frozenset({"", "http", "https", "rtsp"}),
}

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
# also different jobs for whoever reads the message. The seventh, `unreachable`,
# exists because "nothing came back at all" is a different job again from "something
# refused you", and it is the one a pilot install actually meets (FS-106).
# ---------------------------------------------------------------------------
#
# A `Literal` rather than bare strings, so a misspelled failure name is a type error
# instead of a value that quietly matches nothing and drops the fix out of the message.
Failure = Literal[
    "no_listener",
    "timed_out",
    "unresolved",
    "auth_required",
    "not_video",
    "not_decodable",
    "unreachable",
]

NO_LISTENER: Failure = "no_listener"
TIMED_OUT: Failure = "timed_out"
UNRESOLVED: Failure = "unresolved"
AUTH_REQUIRED: Failure = "auth_required"
NOT_VIDEO: Failure = "not_video"
NOT_DECODABLE: Failure = "not_decodable"
#: Nothing answered. Not a refusal — a refusal is `no_listener` and it *proves the host is
#: there*. This is an ICMP unreachable, or silence until the timeout expires, and those two
#: are deliberately one class because they have one fix: the address cannot be reached from
#: where this server is standing, so the stream has to be pushed to it instead (FS-106).
UNREACHABLE: Failure = "unreachable"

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
    UNREACHABLE: (
        "Nothing at that address answered this server at all. Check the phone is on the same "
        "network as this server — a phone on a different network cannot be dialled from here"
    ),
}

#: Where the push route is written out. Named once so the sentence an operator reads and
#: the runbook cannot drift apart, and so the reference is greppable from either end.
PUSH_ROUTE_DOC = "ops/first-camera.md §0b"

#: The fix for an `RTSP` camera, one per failure the connect-only check can reach.
#:
#: Separate from `FIXES` and not merely a translation of it. "Press Start server at the
#: bottom of its screen" is nonsense about a CCTV camera on a pole, and the failure that
#: matters most here has no counterpart on a phone at all: the counting stack runs on a VM
#: in Azure and the camera is on the mill's own cable, so the address is *correct* and
#: simply not reachable from where the server stands. That is the pilot's most likely
#: failure and until now it was worded identically to a mistyped password (FS-106).
RTSP_FIXES: dict[Failure, str] = {
    UNREACHABLE: (
        "This server cannot reach that address at all — no reply came back from it. A camera "
        "on the mill's own network is not reachable from the counting server, however correct "
        "its address is: the stream has to be pushed to the server instead. "
        f"See {PUSH_ROUTE_DOC}"
    ),
    NO_LISTENER: (
        "A refusal means that host IS reachable and nothing is serving on that port. Check "
        "the camera's RTSP port, and that RTSP is switched on in the camera"
    ),
    UNRESOLVED: (
        "Check the address as typed — this server could not turn it into a host and port to "
        "dial. If it is a name rather than an IP address, this server may have no way to "
        "look that name up"
    ),
    NOT_DECODABLE: (
        "Something IS listening there, so the address and the port are right and what came "
        "back is not a stream this can read. Check the username and password in the URL, and "
        "the stream path after the host"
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
    UNREACHABLE,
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
        # SAC-96. `redacted(text)` and NOT `text!r`: an RTSP URL legitimately carries
        # `user:pass@`, and a *port* typo is the one address fault that can coexist with a
        # correct password — `rtsp://admin:s3cretpw@10.0.0.5:abc/ch1` was echoed whole into
        # an HTTP 422 body and into structlog, on a stack with no authentication of its own
        # (R-06). This is the message that reaches an operator through
        # `unusable_address_detail`, because `wrong_kind_advice` returns `None` for an
        # unusable port (it is unusable for every kind), so the fallback is what shows.
        raise AddressError(f"{redacted(text)!r} does not have a usable port: {exc}") from exc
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


def _authority(parsed: SplitResult) -> str:
    """The host and port of a parse, with any userinfo gone, and **without raising**.

    `SplitResult.port` raises `ValueError` for a port that is not a number — and that is
    precisely the address SAC-96 turns on: `rtsp://admin:s3cretpw@10.0.0.5:abc/ch1`, a port
    typo alongside a real password. Both redaction helpers read `.port` outside their own
    `try`, so **both raised on the one input class they exist to make safe**, and the
    unredacted string went out through the handler above them instead. A redaction helper
    that throws on the address it is handed is not a redaction helper.

    So the port is taken as the **text** it was written as. That cannot be a credential:
    userinfo ends at the `@` and this reads only what follows it — the bracket case first,
    because a `:` inside `[2001:db8::1]` is not a port separator.
    """
    host = parsed.hostname or ""
    authority = f"[{host}]" if ":" in host else host
    after_userinfo = parsed.netloc.rpartition("@")[2]
    tail = after_userinfo.rpartition("]")[2] if "]" in after_userinfo else after_userinfo
    port = tail.rpartition(":")[2] if ":" in tail else ""
    return f"{authority}:{port}" if port else authority


def _without_credentials(parsed: SplitResult) -> str:
    """The address as typed, with any userinfo replaced by a fixed marker.

    Reconstructed from the parse rather than edited out of the raw string, so a password
    that happens to contain an `@` or a `:` cannot survive a substring removal — which is
    exactly the shape of redaction bug that leaks the thing it was written to hide.
    """
    scheme = f"{parsed.scheme}://" if parsed.scheme else ""
    return f"{scheme}\u2026@{_authority(parsed)}"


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
    # `_authority` and not a `.port` read of its own: `.port` raises for a port that is not
    # a number, and that raise escaped this function — past its own `except ValueError`,
    # which only wraps `urlsplit` — on `rtsp://admin:s3cretpw@10.0.0.5:abc/ch1`. The caller
    # then reported the address unredacted. See `_authority` (SAC-96).
    authority = _authority(parsed)
    rest = url.split(f"@{authority}", 1)[-1] if f"@{authority}" in url else ""
    scheme = f"{parsed.scheme}://" if parsed.scheme else ""
    return f"{scheme}\u2026@{authority}{rest}"


def without_credentials(text: str, url: str) -> str:
    """Text that may quote a URL, with the credential taken back out of it.

    `redacted()` takes a URL; this takes a *sentence with a URL somewhere in it*, which is
    what a decoder hands back. FFmpeg quotes the address it was given into some of its
    errors, so the reason string is not trusted to be clean just because ours are.

    The substitution is safe where a hand-rolled one is not, because the needle is the
    **whole URL exactly as it was passed to the decoder** — not a guess at where the
    password ends — and the replacement is `redacted()`'s, rebuilt from the parse.

    Then the result is checked against the credential itself, and the reason is dropped
    entirely if any of it survived. That is the check on the thing rather than on a
    description of it: it asks whether the password is in the output, not whether the code
    that should have removed it was called. It can over-trigger — a one-character password
    that happens to appear in a timing figure costs the reason its wording — and that is
    the right direction to be wrong in, because the classification and the fix survive and
    they are what the operator acts on.
    """
    cleaned = text.replace(url, redacted(url)) if url and url in text else text
    try:
        parsed = urlsplit(url) if url else None
    except ValueError:
        # The address cannot be read, so nothing can be established about which part of it
        # was a credential. Withheld rather than guessed at.
        return "the decoder's own words are withheld here: that address could not be read"
    secrets = [part for part in (parsed.username, parsed.password) if part] if parsed else []
    if any(secret in cleaned for secret in secrets):
        return "the decoder's own words are withheld here: they quoted the camera's credentials"
    return cleaned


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


def accepts(kind: str, address: str) -> bool:
    """Whether `address` is a **dialable** address for `kind` — one this server can dial.

    Not "does it look plausible": every candidate this kind would build has to come out
    with a host and a port to dial. That is the same question `connect_only` asks, asked
    without dialling anything, so a `True` here and a refusal later cannot disagree about
    the shape of the address.

    Dialable is a weaker claim than *well formed*, and the difference is a defect this
    module shipped: `parse_endpoint` is deliberately lenient, so `rtsp:/10.0.0.5:554/ch1`
    — one slash short of a scheme — is dialable as a phone at host `rtsp`, port 8080.
    Nothing about that address is right, so nothing may be said about it on the strength of
    this function alone. `well_formed` is the question to ask before *advising* anybody.

    An unknown kind is `False` rather than an exception, because the only caller is working
    out what to *suggest* and a suggestion is not worth a 500.
    """
    try:
        urls = candidate_urls(kind, address)
    except AddressError:
        return False
    return bool(urls) and all(_dial_target(url)[2] is None for url in urls)


def _typed_parts(address: str) -> tuple[str, str]:
    """The authority and the path the operator actually wrote, split where they wrote it.

    Deliberately **not** `urlsplit`: the strings this exists to tell apart are exactly the
    ones a URL parser normalises away. `rtsp:/10.0.0.5:554/ch1` has to come back as the
    authority `rtsp:` and the path `/10.0.0.5:554/ch1`, because that is what
    `parse_endpoint` really reads it as — a host called `rtsp` — and not as anything
    containing `10.0.0.5`.
    """
    text = address.strip()
    body = text.split("://", 1)[1] if "://" in text else text
    authority, slash, rest = body.partition("/")
    return authority, f"{slash}{rest}"


def _typed_scheme(address: str) -> str:
    """The scheme the operator actually wrote, or `""` if they wrote none.

    Deliberately **not** `urlsplit(...).scheme`, for the same reason as `_typed_parts`:
    `urlsplit` reports a scheme for strings that do not have one. `rtsp:/10.0.0.5:554/ch1`
    comes back from it as scheme `rtsp` — which would make a mistyped scheme indistinguish-
    able from a correct one on the exact input this check exists to catch. Only a literal
    `://` separates a scheme from an authority, so only a literal `://` is read as one.
    """
    text = address.strip()
    return text.split("://", 1)[0].lower() if "://" in text else ""


def _dials_the_port_it_names(url: str) -> bool:
    """Whether the port this URL will be dialled at is the port it says.

    `_dial_target` computes `port or _default_port(scheme)`, and `0` is falsy — so a typed
    `:0` is silently read as "no port given" and replaced. Measured: `rtsp://10.0.0.5:0/ch1`
    dials `10.0.0.5:554`. Nothing listens on port 0 by definition (to `bind` it means "pick
    one for me"), so an operator who typed it has typed a mistake, and a substitution they
    did not ask for must not be reported back to them as an address that needs no changing.

    **This guard cannot fire for `IPWEBCAM`, structurally — and that is not a defect.**
    `well_formed` asks it of the *candidates*, and `IPWEBCAM` builds its candidates through
    `parse_endpoint`, which computes `port or default_port` and so has already substituted
    `8080` before any candidate exists. Measured: `192.168.1.42:0` yields three candidates
    all naming `:8080`, and every one of them satisfies this function. What refuses that
    address is the **authority** check one step further down — typed `192.168.1.42:0`
    against dialled `192.168.1.42:8080`, which `_same_authority` rejects because the
    substitution changed a port the operator actually wrote. So the shape is caught, by a
    different gate than a reader of this docstring would expect. Written down because the
    warning about exactly this shape sits a screen above, and a reader who finds it here is
    entitled to know which of the two guards is the one doing the work.
    """
    try:
        return urlsplit(url).port != 0
    except ValueError:
        # No readable port at all. `accepts` refuses these already; this is not the
        # function that gets to decide, so it declines rather than guessing.
        return False


def _same_authority(typed: str, dialled: str) -> bool:
    """Whether `dialled` is the authority `typed` names, with at most a port filled in.

    A defaulted port is allowed because it is documented and intended: an operator who
    types only an IP means IP Webcam's own 8080 (`parse_endpoint`). Anything else — a
    different host, or a host taken from a fragment of a mistyped scheme — is the parser
    reading a machine the operator did not name, and no advice may be built on it.
    """
    if typed == dialled:
        return True
    host, colon, port = dialled.rpartition(":")
    return bool(colon and port) and typed == host


def well_formed(kind: str, address: str) -> bool:
    """Whether `address` is an address for `kind` **as typed** — the question advice needs.

    `accepts` asks whether a host and port can be got out of the string. That is the wrong
    question to build a sentence on, because `parse_endpoint` gets a host and port out of
    strings that are simply mistyped: it reads `//{text before the first slash}`, so a
    scheme one character short leaves a bare word in front and that word becomes the host.
    Measured on this module before this check existed, every one of these was "a complete
    address for a phone", and the first two do not contain the operator's host at all:

        rtsp:/10.0.0.5:554/ch1   -> host 'rtsp',     port 8080
        rtsp//10.0.0.5:554/ch1   -> host 'rtsp',     port 8080
        10.0.0.5:554/ch1         -> host '10.0.0.5', port 554, '/ch1' discarded

    So `well_formed` asks the whole question:

    * the authority every candidate dials must be the authority the operator **wrote**,
      with nothing but a defaulted port added (`_same_authority`); and
    * a path they wrote must be one this kind actually dials — for a phone the app's own
      endpoints, which is why `192.168.1.42:8080/video` is well formed and
      `10.0.0.5:554/ch1` is not; and
    * the **scheme** they wrote must be one this kind is dialled over (`KIND_SCHEMES`),
      and the port a candidate names must be the port it is dialled at.

    Those first two halves are read off `candidate_urls`. **The third cannot be, and the
    reason is the defect this function shipped with.** `candidate_urls(KIND_RTSP, x)` is
    `[x]`, so for `RTSP` both of the first two comparisons compare a string to itself:
    `_same_authority(a, a)` is True by its first line and `p in {p}` is True. The whole
    rule collapsed to `accepts`, its own first line — measured over 22 strings, `well_formed`
    and `accepts` did not differ on one of them under `RTSP`. An earlier version of this
    docstring described that as passing "trivially and *provably*"; it was neither. A
    tautology proves nothing but its own emptiness, and the cost was four addresses —
    `rtp://…`, `rstp://…`, `http://…?x=1`, `rtsp://…:0/…` — reported to an operator as
    complete addresses needing no change, on a commit whose purpose was deleting that
    sentence.

    So the scheme is asked of what the operator **wrote**, for both kinds. Reading it off
    the candidates would be vacuous for `IPWEBCAM` in the mirror-image way: that kind
    rebuilds its candidates through `parse_endpoint` and throws the typed scheme away, so
    `gopher://192.168.1.42:8080/video` would rebuild into three `http`/`rtsp` URLs and pass.
    One rule, asked once, of the string in front of the operator.

    **Not all four gates are live on both paths, and a reader should not assume they are.**
    Measured over a spread of correct and mistyped addresses, which gate rejects what:

        gate                RTSP    IPWEBCAM
        scheme              yes     yes
        port-0              yes     never (see `_dials_the_port_it_names`)
        authority           never   yes
        path                never   yes

    The two `never`s are structural, not accidents of the sample. `candidate_urls(RTSP, x)`
    is `[x]`, so for `RTSP` the authority and path checks compare the typed string against
    itself — `_same_authority(a, a)` is True by its first line and `p in {p}` is True. That
    is the same tautology this function shipped with, still present in those two clauses;
    what changed is that it is no longer the *whole* rule, because the scheme and port-0
    gates read the typed string instead of the candidates and so are non-vacuous for `RTSP`.
    And `IPWEBCAM` cannot reach the port-0 gate for the reason that function documents.

    So `KIND_SCHEMES` is the only gate firing for both kinds, which is why it carries the
    weight it does and why both halves of it are pinned behaviourally in the tests. Keeping
    the two vacuous clauses is deliberate: they cost nothing, they are correct, and they
    become live the day a kind is added whose `candidate_urls` rewrites what it was given.
    """
    if not accepts(kind, address):
        return False
    if _typed_scheme(address) not in KIND_SCHEMES.get(kind, frozenset()):
        return False
    try:
        candidates = candidate_urls(kind, address)
    except AddressError:  # pragma: no cover - `accepts` was True, so this parsed already
        return False
    if not all(_dials_the_port_it_names(url) for url in candidates):
        return False
    typed_authority, typed_path = _typed_parts(address)
    dialled = [_typed_parts(url) for url in candidates]
    if not all(_same_authority(typed_authority, authority) for authority, _ in dialled):
        return False
    return typed_path in ("", "/") or typed_path in {path for _, path in dialled}


def kind_that_fits(address: str, *, other_than: str) -> str | None:
    """The kind this string is a well-formed address for, if it fits another one.

    `well_formed` and not `accepts`: a kind that can merely squeeze an endpoint out of a
    typo must not be offered as the fix for it. Driven off `KINDS`, so a kind added to this
    module is considered here the day it is added rather than the day somebody remembers
    this function exists.
    """
    return next(
        (kind for kind in KINDS if kind != other_than and well_formed(kind, address)),
        None,
    )


def wrong_kind_advice(kind: str, address: str) -> str | None:
    """The refusal to give when the address is fine and the KIND is what is wrong.

    The defect this exists for, measured on the deployed API: `POST /api/cameras` with
    `{"stream_url": "127.0.0.1:8081", "kind": "RTSP"}` answered

        127.0.0.1:8081 could not be opened: that address has no host in it to dial …
        Check the address as typed — this server could not turn it into a host and port
        to dial.

    Every clause of that is about the address, and the address parses perfectly well — as
    the other kind of camera, the one the *same dialog's help text* tells operators to
    type that way. So the operator was sent to re-read the one thing that was right, and
    the field that was actually wrong was never mentioned. A refusal must never blame the
    address when the address is valid for a kind this system supports.

    `None` when the string is not a well-formed address for another kind either — then the
    address really is the problem and whatever the caller was going to say is the honest
    thing to say.

    **The rule is `well_formed`, not `accepts`, and the difference is the whole of the
    second defect this function has had.** Asking only "would the other kind dial it?"
    turned every mistyped scheme into a claim that the address was fine: a dropped slash
    leaves a bare word in front, `parse_endpoint` reads that word as the host, and

        rtsp:/10.0.0.5:554/ch1 is not an address this server can dial as "CCTV camera over
        RTSP", but it is a complete address for "Phone running the IP Webcam app" … the
        address itself does not need changing.

    is a wrong answer stated as a fact — the address is a typo, it names no host called
    `10.0.0.5` to anything, and the operator was sent to change the one field that was
    right. A string that is malformed is reported as malformed whatever kind is selected;
    only a well-formed address for another kind buys this sentence.

    The wording stays deliberately conditional ("if that is what this camera is"). A bare
    `host:port` is *also* what an RTSP URL with its `rtsp://` dropped looks like, and this
    cannot tell those apart; what it can do is name the kind whose address shape this
    genuinely is and stop claiming the address is wrong. Every candidate and its own
    failure still rides in `attempts`, so nothing is hidden — only the advice changes.

    **A residual this deliberately does not fix, and it is a class rather than a case.**
    A bare single-label word typed as `RTSP` gets the phone sentence:

        rtsp     -> 'rtsp' is not an address for "CCTV camera over RTSP", but it is a
        http        complete address for "Phone running the IP Webcam app" …
        rtsps       the address itself does not need changing.
        https
        myphone

    Every one of those is a well-formed phone address and the sentence is true of every one
    of them, `myphone` included — `KIND_HELP` invites a bare host, and a single-label
    hostname is a real thing on a mill LAN. An operator who typed `rtsp` and stopped
    probably meant a URL, but *this function cannot know that*: telling `rtsp` apart from
    `myphone` needs a scheme-word blacklist — a list of single-label words that are schemes
    and therefore assumed not to be hostnames — which is
    a guess about intent, and refusing to guess about intent is the whole of what the two
    rounds above bought. A blacklist would also break the operator whose camera really is
    called `http`.

    So it stays, stated rather than discovered: pinned by `KNOWN_RESIDUAL` in
    `test_camera_sources.py`, which asserts this *current* behaviour so that a future change
    to it is a deliberate decision with a test to update rather than an accident. It is
    listed here and not only there because this docstring is where a maintainer meets the
    function, and the previous round left the residual undocumented while describing it as
    disclosed — a grep for it found only the mechanism of the defect being *fixed*.
    """
    # The kind that was tried gets asked FIRST, and a well-formed address for it ends this.
    # `rtsp://cam/1` is also dialable as an IP Webcam address (host `cam`, port 8080
    # assumed), so a version of this that only asked "would another kind take it?" would
    # answer an unreachable CCTV camera with "that is a phone address" — replacing the
    # push-route advice, which is the pilot's most likely failure, with a sentence that is
    # simply untrue.
    if well_formed(kind, address):
        return None
    other = kind_that_fits(address, other_than=kind)
    if other is None or kind not in KIND_WORDS:
        return None
    tried, suggested = KIND_WORDS[kind], KIND_WORDS[other]
    # "is not an address for" and NOT "is not an address this server can dial as", which is
    # what this said while the rule was `accepts`. Under `well_formed` the sentence is also
    # reached by an address the chosen kind CAN dial and should not — `rtsp://10.0.0.5:554/ch1`
    # chosen as a phone is dialled three times before it fails — so "cannot dial" would have
    # become a second false clause the moment the first one was fixed.
    return (
        f'{redacted(address.strip())} is not an address for "{tried}", '
        f'but it is a complete address for "{suggested}". If that is what this camera is, '
        f'change "What kind of camera" to "{suggested}" and add it again — the address '
        "itself does not need changing."
    )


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


# ---------------------------------------------------------------------------
# The connect-only check: what a decoder's "could not be opened" was hiding.
# ---------------------------------------------------------------------------


def connect_only(url: str, *, timeout_s: float = CONNECT_TIMEOUT_S) -> Attempt:
    """Open a TCP connection to the address, send nothing, and close it (FS-106).

    **Not a shortened `_inspect_rtsp`.** That function sends a `DESCRIBE`, and an
    unauthenticated `DESCRIBE` to a CCTV camera is answered `401` — which is exactly why
    `resolve_source` refuses to inspect an `RTSP` camera and why it must go on refusing.
    This sends **no bytes at all**. A TCP handshake carries no credentials, so it cannot be
    answered `401`, cannot produce an `auth_required` verdict, and cannot refuse a camera
    that works.

    What it can tell apart is the whole of the ticket, and it comes from the handshake
    alone:

    * the name does not resolve                     → `unresolved`
    * an ICMP unreachable, or silence to the timeout → `unreachable`; nothing came back,
      and for the pilot that means the camera is on a network this server cannot reach
    * a refusal                                     → `no_listener`; the host IS there, so
      the address is right and the port is not
    * accepted                                      → `ok`; something is listening, and the
      caller's decode failure is therefore about credentials, path or codec

    Measured against the two things the owner actually hit, which had been arriving as one
    sentence: an unroutable address answered `No route to host`, and a private LAN address
    from inside Azure was blackholed into the decode timeout. Both are `unreachable` here,
    which is right — they have the same fix — and neither is `not_decodable` any more.
    """
    parsed, port, problem = _dial_target(url)
    if problem is not None:
        return _fail(url, UNRESOLVED, problem)
    host = parsed.hostname or ""
    where = f"{Endpoint(host=host, port=port)}"
    try:
        # No `sendall`, no `recv`. Closed the instant it is up: the question was whether
        # anything is there, and the answer arrived with the handshake.
        with socket.create_connection((host, port), timeout=timeout_s):
            pass
    except OSError as exc:
        return _connect_failure(url, where, exc, timeout_s)
    return Attempt(url=url, ok=True, detail=f"{where} accepted a connection")


#: The errnos that mean "nothing came back". `EHOSTUNREACH` is the measured one — the
#: `No route to host` in the owner's ffmpeg log — and the network-level siblings mean the
#: same thing to an operator, so they are not split into classes nobody can act on
#: differently.
_UNREACHABLE_ERRNOS = frozenset(
    getattr(errno, name)
    for name in ("EHOSTUNREACH", "ENETUNREACH", "ENETDOWN", "ETIMEDOUT", "EHOSTDOWN")
    if hasattr(errno, name)
)


def _connect_failure(url: str, where: str, exc: OSError, timeout_s: float) -> Attempt:
    """Classify a TCP handshake that did not complete.

    Deliberately NOT `_socket_failure`. That one classifies a *conversation* — its
    `TimeoutError` means "it accepted the connection and then said nothing", which is a
    phone asleep mid-stream. Here nothing was ever sent, so a timeout means the SYN itself
    went unanswered: the address is unreachable, not slow. One function serving both would
    have to guess which of those it was looking at.
    """
    if isinstance(exc, socket.gaierror):
        return _fail(
            url, UNRESOLVED, f"the name in {where} could not be looked up ({_reason(exc)})"
        )
    if isinstance(exc, ConnectionRefusedError):
        return _fail(url, NO_LISTENER, f"{where} refused the connection")
    if isinstance(exc, TimeoutError):
        return _fail(url, UNREACHABLE, f"nothing at {where} answered within {timeout_s:g}s")
    if exc.errno in _UNREACHABLE_ERRNOS:
        return _fail(url, UNREACHABLE, f"nothing at {where} answered ({_reason(exc)})")
    # Something else went wrong at the socket layer — a permission, an address family. Read
    # as "no answer" because that is what the caller observed, with the OS's own words kept
    # so it is not silently filed as the common case.
    return _fail(url, UNREACHABLE, f"{where} could not be dialled ({_reason(exc)})")


def _dial_target(url: str) -> tuple[SplitResult, int, str | None]:
    """The host and port to dial, or the sentence saying why there is none.

    An `RTSP` address is used exactly as typed and nothing has parsed it before this point
    — `candidate_urls` hands it straight through and the decoder takes the whole string —
    so this is the first code to look inside it, and a malformed one must come back as a
    finding rather than as a `ValueError` out of a probe. `socket.create_connection` with an
    empty host dials **localhost**, which would report a machine-local RTSP server as the
    operator's camera, so a missing host is refused here rather than dialled.
    """
    parsed = urlsplit(url)
    try:
        port = parsed.port
    except ValueError as exc:
        return parsed, 0, f"that address has no usable port in it ({_reason(exc)})"
    if not parsed.hostname:
        return parsed, 0, "that address has no host in it to dial"
    return parsed, port or _default_port(parsed.scheme), None


def _default_port(scheme: str) -> int:
    """The port a scheme means when the address does not say one."""
    return {"https": 443, "http": 80, "rtsps": 322}.get(scheme.lower(), 554)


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
    classify: Any = None,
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

    **It is classified afterwards, and only once the decoder has already failed** (SAC-81,
    FS-106). That reasoning above rules out sending a `DESCRIBE`; it never ruled out the
    TCP handshake, which carries no credentials and cannot be answered `401`. So a decode
    failure on an `RTSP` camera is followed by `connect_only` — no bytes sent — and its
    verdict is what the operator is told: nothing answered / the port refused / something
    is listening and would not give up a picture. Three fixes that until now shared one
    sentence, and the first of them is the pilot's most likely failure.

    **The order is the safety property, not an implementation detail.** A camera that
    decodes never reaches the check, so the check cannot refuse a working camera and the
    paragraph above stays true in full. Moving it ahead of the decode would restore the
    exact fault this design was built to avoid, one round trip earlier, which is why the
    order is pinned by a test rather than by this comment.

    Worst case is bounded by `len(candidates) × (connect_timeout_s + decode_timeout_s)`,
    and in the case that matters — a phone asleep or switched off — by the connect
    timeout alone, because no decoder is opened for an endpoint that never answered. The
    classification does not widen that bound: it costs at most `connect_timeout_s` on a
    candidate whose `decode_timeout_s` has already been spent.
    """
    inspect = inspect or inspect_endpoint
    decode = decode or decode_endpoint
    classify = classify or connect_only
    urls = candidate_urls(kind, address)
    inspect_first = kind == KIND_IPWEBCAM
    # An IP Webcam candidate was inspected before the decoder ran and already carries its
    # verdict, so classifying it again would be a second round trip for an answer already
    # in hand — and would overwrite a more specific finding with a less specific one.
    # `RTSP` is the kind that arrives here knowing nothing about the address at all.
    classify_after_decode = kind == KIND_RTSP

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
            attempts.append(
                _decode_failure(
                    url,
                    probe,
                    looked,
                    # Passed only where it is wanted, and read AFTER `decode` has returned.
                    # Both halves matter: an argument evaluated before the decode would
                    # dial the camera first however this reads.
                    classify=classify if classify_after_decode else None,
                    connect_timeout_s=connect_timeout_s,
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


def _decode_failure(
    url: str,
    probe: dict[str, Any],
    looked: Attempt,
    *,
    classify: Any,
    connect_timeout_s: float,
) -> Attempt:
    """One candidate the decoder could not read, and — for `RTSP` — why (FS-106).

    `classify` is `None` for an IP Webcam candidate, which was inspected before the decoder
    ran and already carries a protocol-level verdict. It is `connect_only` for an `RTSP`
    camera, which arrives here with nothing but "could not be opened", and it is called
    **here**: after `decode` has returned false, never before it.
    """
    reason = without_credentials(str(probe.get("reason") or "no reason given"), url)
    if classify is None:
        detail = (
            f"{looked.detail}, but no frame could be decoded from it ({reason})"
            if looked.detail
            else reason
        )
        return Attempt(
            url=url, ok=False, failure=NOT_DECODABLE, detail=detail, status=looked.status
        )
    verdict = classify(url, timeout_s=connect_timeout_s)
    if verdict.ok:
        # Something is listening and would not give up a picture. The address is right and
        # what is on it is not, which is a different job from either failure below.
        return Attempt(
            url=url,
            ok=False,
            failure=NOT_DECODABLE,
            detail=f"{verdict.detail}, but no frame could be decoded from it ({reason})",
            status=looked.status,
        )
    return Attempt(
        url=url,
        ok=False,
        failure=verdict.failure,
        detail=f"{verdict.detail} (the decoder said: {reason})",
        status=verdict.status,
    )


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
    about a CCTV camera on a pole. It does get a fix of its own (SAC-81, FS-106), from
    `RTSP_FIXES` and keyed on what `connect_only` established after the decode failed —
    which is the difference between "check the password" and "this server cannot reach
    that network at all, push the stream to it instead".

    **Every one of those fixes is advice about the address, so none of them may be given
    when the address is not what is wrong.** `wrong_kind_advice` is consulted first and
    names the kind this exact string is a *well-formed* address for; only if it is not one
    for any other kind does the address get blamed. See that function for the measurement,
    and for why "would another kind dial it?" is not the same question.
    """
    if not attempts:
        return f"No address could be built for {address!r}."
    # Before any of the per-failure advice, because all of it is advice about the ADDRESS
    # and this is the case where the address is not what is wrong. `wrong_kind_advice`
    # returns `None` unless another kind takes this exact string as a well-formed address,
    # so a genuinely broken address — a mistyped scheme included — still gets the sentences
    # below (FS-106).
    misdirected = wrong_kind_advice(kind, address)
    if misdirected is not None:
        return misdirected
    if kind != KIND_IPWEBCAM:
        first = attempts[0]
        text = f"{redacted(first.url)} could not be opened: {first.detail}."
        # `.get`, because `failure` is also set by paths this table does not cover — a
        # candidate that was never classified keeps the sentence it always had rather than
        # acquiring advice nobody established.
        fix = RTSP_FIXES.get(first.failure) if first.failure else None
        if fix:
            text += f" {fix.rstrip('.')}."
        return text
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
