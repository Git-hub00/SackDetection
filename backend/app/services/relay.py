"""SAC-82: the camera that cannot be pulled, and the sentence for the operator who has one.

`POST /api/cameras` stores an address and a worker **opens** it. That is a pull, and it
works only when this server can route to the camera. The stack the pilot runs on is in
Azure and the camera is on the mill's own cable, so the addresses an operator has in front
of them — `192.168.1.70`, `10.0.0.5` — name a host on *the asking machine's* network and
name nothing at all from here. Measured from inside the deployed api container against the
owner's own camera, quoted in the ticket:

    elapsed 8.0s   ok=False   failure=not_decodable

Two separate things live in this module because they are two halves of one decision.

1. **`private_block`** — the address is in `10/8`, `172.16/12`, `192.168/16` or
   `169.254/16`, which is knowable from the string alone. It is asked only of an address
   whose probe has already FAILED, and that ordering was decided in review against the
   ticket's own wording: whether one of these can answer depends on where this process is
   standing, not on the string. On the Azure stack it cannot; on the local stack
   `docs/LOCAL-SETUP.md` §9a documents first, it is the ordinary case and pulling it
   works. So the probe decides whether the camera is reachable and this decides what to
   SAY when it was not — SAC-81 names the failure, and this narrows one of its findings to
   the operator whose answer is the push route.

2. **The push route** — an ingest path per camera, the RTMP URL that publishes into it,
   and the internal address the worker reads back. `ops/mediamtx.yml` runs this on the VM
   already and `ops/push-camera.*` automates the relay end; what has never existed is
   anything in the product that *offers* it. The pilot's own camera row uses this route and
   was written by hand.

**One path per camera is a counting rule, not tidiness.** Two publishers on one path is a
wrong count with nothing surfacing it: MediaMTX accepts the second stream, the worker reads
whichever frames arrive, and both cameras go on reporting healthy. `ops/make-ingest-config.sh`
refuses a repeated path in `.env`; `next_ingest_path` is the same rule one layer up.

**And this function is only half of that rule.** It answers "which path is free" from a set
it is handed, so it is only as good as the moment that set was read. Two overlapping
requests read it before either had inserted and both were handed `phone/live` — measured on
`POST /api/cameras/relay` with two threads released together by a barrier and no injected
delay, **11 of 12 rounds collided**, both 201, both rows storing the same URL. The other
half is the advisory lock the route takes across the read and the insert
(`system._INGEST_PATH_LOCK_KEY`), and only with both is it true that a second relayed camera
cannot be *created* onto the first one's path.

Nothing here dials anything. Every function is a decision about strings, which is why the
whole module is testable without a network. It does NOT mean the refusal it powers is free:
`_resolve_or_422` asks `private_address_advice` only after a probe has already failed, so
the operator behind NAT waits the same eight seconds as anyone else and what this buys them
is the right sentence rather than a shorter wait.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

#: Where the worker reads a relayed stream back from. The compose service name and the
#: RTSP port that is deliberately NOT published (docker-compose.yml): readback is
#: container-to-container, so the only listener reachable from outside is the
#: authenticated ingest one.
RELAY_HOST = "mediamtx"
RELAY_RTSP_PORT = 8554
#: The one public listener in the stack — RTMP in, under `--profile ingest`.
RTMP_PORT = 1935
#: What the pilot VM publishes to today. `ops/make-ingest-config.sh` renders this path when
#: `MTX_INGEST_PATHS` is unset, so it is the path a first relayed camera must be given:
#: any other name would need the generator re-run before the camera could work at all.
DEFAULT_INGEST_PATH = "phone/live"

#: The four blocks the ticket names. Every one of them means "on the network of whoever is
#: asking" — which is a statement about the ASKER and not about this server, and that is
#: why nothing here refuses anything on its own. On the deployed Azure stack the asker is
#: somewhere else and the address names nothing reachable; on a stack running on the mill
#: LAN the asker is this machine and `192.168.x.x` is precisely the camera. `_resolve_or_422`
#: consults this only after a probe has already failed, so the two deployments part on the
#: probe rather than on the string.
#:
#: Loopback (`127/8`) is absent for a different reason and not the same one: `127.0.0.1`
#: names THIS machine from THIS machine, so it is not "the network of whoever is asking"
#: at all and a block-of-the-asker's-LAN sentence would be simply wrong about it. A
#: loopback address that does not answer is nothing to do with NAT and the push route is
#: not its fix.
_UNREACHABLE_BLOCKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("169.254.0.0/16"),
)

#: How each block is described to an operator, who has never heard of RFC 1918 and does not
#: need to. Keyed by the block so the sentence cannot drift from the range it explains.
_BLOCK_WORDS: dict[str, str] = {
    "10.0.0.0/8": "a private address (10.x.x.x)",
    "172.16.0.0/12": "a private address (172.16-31.x.x)",
    "192.168.0.0/16": "a private address (192.168.x.x)",
    "169.254.0.0/16": "a self-assigned address (169.254.x.x), which means no DHCP answered",
}


def address_host(address: str) -> str:
    """The host out of an address of either shape, or `""` when there is not one.

    Both shapes, because both kinds of camera are typed here: an `RTSP` camera is a whole
    URL and an IP Webcam phone is the bare `host:port` its app displays. A string with no
    `://` is read as an authority, which is what `parse_endpoint` does with it too.

    `""` for anything this cannot parse — including `rtsp:/10.0.0.5:554/ch1`, the dropped-
    slash typo, whose host `urlsplit` reads as nothing. That address is malformed and
    `sources.wrong_kind_advice` already has a sentence for it; answering a typo with advice
    about private networks would send the operator to the wrong field, which is the defect
    that function exists for.
    """
    text = address.strip()
    if "://" not in text:
        # `//` makes urlsplit read the whole thing as an authority. Without it
        # `192.168.1.42:8080` parses as scheme `192.168.1.42`, path `8080`.
        text = "//" + text
    try:
        return urlsplit(text).hostname or ""
    except ValueError:
        # Malformed IPv6 brackets. Not our case to name.
        return ""


def private_block(address: str) -> str | None:
    """The block this address sits in, or `None` if it could be reachable from here.

    `None` for every hostname, because a name resolves to whatever DNS says and this
    module does not dial. Only a literal address answers the question from the string
    alone, and answering only what can be answered is the point: a wrong "this cannot
    work" would refuse a camera that does.
    """
    host = address_host(address)
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    # `::ffff:192.168.1.70` IS `192.168.1.70` — the same host, written the other way, and
    # `urlsplit` hands back the bracketed form with the brackets stripped so it arrives
    # here as an `IPv6Address`. Review found `rtsp://[::ffff:192.168.1.70]:554/ch1` reading
    # as `None` while the identical camera written `rtsp://192.168.1.70:554/ch1` read as
    # `192.168.0.0/16`: one operator behind NAT was offered the push route and the other
    # was not, over notation. Unwrapping is the whole fix.
    #
    # Native IPv6 private ranges — `fc00::/7` unique-local, `fe80::/10` link-local — are
    # NOT covered, deliberately: the ticket names four IPv4 blocks, no camera in this
    # product has ever been added over IPv6, and a wrong entry here costs an operator the
    # relay hint rather than costing them the camera (the probe still decides). If an IPv6
    # camera ever arrives, this is the function to widen and `_BLOCK_WORDS` the dictionary
    # to widen with it.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return next((str(block) for block in _UNREACHABLE_BLOCKS if ip in block), None)


def private_address_advice(address: str) -> str | None:
    """What to tell the operator whose LAN address just failed to answer, or `None`.

    Read this next to `_resolve_or_422`, which is the only caller: the address has ALREADY
    been probed and the probe has ALREADY failed by the time this is asked. So the sentence
    is not "nothing is gained by trying" — something was tried, and this is what its
    failure most likely means. An earlier draft of this function said the trying was
    pointless and was used to refuse before the probe; that refused every camera on a stack
    running on the mill's own LAN, where these addresses work, and it was replaced in
    review.

    The sentence names three things and no more: what that address means, why a server
    somewhere else cannot reach it however correct it is, and the route that does work. It
    does not mention `mediamtx`, a container or a port — the operator's next action is to
    pick the other option in the dialog, and everything after that is generated for them.
    The quoted words are the RELAY option's own label in `SetupDialogs.tsx`, so what they
    are told to choose is what is on the screen in front of them.

    The address itself is NOT echoed. A CCTV URL routinely carries `user:pass@`
    (SAC-96), and this string reaches an HTTP 422 body on a stack with no login of its own.
    The host is already on screen in the field the operator just typed it into.
    """
    block = private_block(address)
    if block is None:
        return None
    return (
        f"That is {_BLOCK_WORDS[block]}. It names a device on the network of whoever is "
        "asking, and nothing answered there. If this server is not on the camera's own "
        "network it never could — the camera can be perfectly fine and the packets still "
        'have nowhere to go. Choose "this camera cannot be reached from the internet" '
        "instead and send the camera's video to this server; you will be given the address "
        "to send it to."
    )


def relay_stream_url(path: str) -> str:
    """The address the camera worker opens for a relayed camera.

    Internal, and the same shape as the pilot's hand-written row
    (`rtsp://mediamtx:8554/phone/live`), so a relayed camera is an ordinary `RTSP` row and
    every screen, probe and worker path already handles it. No new camera kind: what
    differs is which way the video travels, not what the source is.
    """
    return f"rtsp://{RELAY_HOST}:{RELAY_RTSP_PORT}/{path}"


def ingest_path_of(stream_url: str) -> str | None:
    """The ingest path a stored row publishes on, or `None` for a pulled camera.

    Read off the stored URL rather than a column, so the pilot's hand-made row counts as
    taking `phone/live` without anything having to be backfilled.
    """
    parsed = urlsplit(stream_url.strip())
    if parsed.scheme.lower() != "rtsp" or parsed.hostname != RELAY_HOST:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port not in (None, RELAY_RTSP_PORT):
        return None
    return parsed.path.strip("/") or None


def next_ingest_path(taken: Iterable[str | None]) -> str:
    """A path no other camera is publishing on.

    `phone/live` first — that is what the generator renders from an `.env` with no
    `MTX_INGEST_PATHS`, so the first relayed camera works with the config already on the
    VM. After that `cam2/live`, `cam3/live`, … which is exactly the shape
    `.env.example` documents for the second camera onwards, and the number is the slot
    rather than the device: `.env.example` says to name a path after its slot because
    renaming one drops whatever is publishing to it.

    The search skips gaps rather than counting rows, so deleting camera 2 and adding
    another cannot hand the new one a path a surviving camera still holds.
    """
    used = {path for path in taken if path}
    if DEFAULT_INGEST_PATH not in used:
        return DEFAULT_INGEST_PATH
    index = 2
    while f"cam{index}/live" in used:
        index += 1
    return f"cam{index}/live"


@dataclass(frozen=True)
class RelayTarget:
    """Everything the operator needs to start pushing, and nothing they have to look up."""

    #: `app/stream`, both segments — MediaMTX builds the path from the whole RTMP URL.
    path: str
    #: Where the camera (or `ops/push-camera.*`) publishes to. Carries no credential.
    publish_url: str
    #: What this server reads back. Stored on the camera row.
    stream_url: str
    #: The `.env` keys holding this path's publish user and password. Names, never values:
    #: the password is a secret and this string reaches a browser.
    publish_user_setting: str
    publish_pass_setting: str
    #: What has to be run before this path exists in the ingest server's config.
    config_command: str


def publish_target(path: str, *, host: str) -> RelayTarget:
    """The publish target for one ingest path, addressed at `host`.

    `host` is the address the browser reached this API on. That is the honest answer to
    "where do I send it": the operator is talking to this server right now, so the name
    that got them here is the name that gets video here. Anything else would be this
    module guessing at a deployment's public DNS.

    The credentials are named, not carried. `MTX_PUBLISH_USER`/`MTX_PUBLISH_PASS` for the
    first path and the `_N` suffixed pair for the Nth, which is the positional rule
    `ops/make-ingest-config.sh` reads and `.env.example` documents.
    """
    if path == DEFAULT_INGEST_PATH:
        user_setting, pass_setting = "MTX_PUBLISH_USER", "MTX_PUBLISH_PASS"
    else:
        # `cam2/live` is entry 2 in MTX_INGEST_PATHS and therefore takes the _2 pair. The
        # slot number is in the name for exactly this reason.
        slot = path.split("/", 1)[0].removeprefix("cam") or "2"
        user_setting, pass_setting = f"MTX_PUBLISH_USER_{slot}", f"MTX_PUBLISH_PASS_{slot}"
    return RelayTarget(
        path=path,
        publish_url=f"rtmp://{host}:{RTMP_PORT}/{path}",
        stream_url=relay_stream_url(path),
        publish_user_setting=user_setting,
        publish_pass_setting=pass_setting,
        config_command=(
            "./ops/make-ingest-config.sh"
            if path == DEFAULT_INGEST_PATH
            else f"add {path} to MTX_INGEST_PATHS in .env, set {user_setting} and "
            f"{pass_setting}, then run ./ops/make-ingest-config.sh"
        ),
    )
