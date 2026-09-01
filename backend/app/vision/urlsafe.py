"""Making a stream URL safe to put in a response body, a log line or a screen.

**One home, because three grew.** SAC-96 found the camera list publishing every camera's
password. Fixing it found a second copy of the redaction in `sources.py`, and the review of
that fix found a *third* in `stream.py` — with both of the bugs the first two had already
been fixed for. `sources.py` imports `stream.py`, so `stream.py` could not import the
helper back; the cycle is why the copy existed. This module imports nothing from the
package, so both can use it.

`sources._without_credentials` builds the same output for the narrower set of addresses
`parse_endpoint` reaches and takes `MARKER` from here, so the marker has one definition even
where the logic does not.

A CCTV camera's RTSP URL legitimately carries `user:pass@`: it is the shape
`ops/find-camera.*` prints and `ops/first-camera.md` tells an operator to paste, so it is
the shape most stored rows hold. R-06 records that this stack has no authentication of its
own and the pilot answers port 80 to the internet, so anything that echoes a stored address
publishes a password to anyone who can reach it.
"""

from __future__ import annotations

from urllib.parse import SplitResult, urlsplit

#: What replaces the credential. A single character so the rest of the address stays
#: readable at a glance, and non-ASCII so it cannot be mistaken for part of a password.
MARKER = "…"


def authority(parsed: SplitResult) -> str:
    """The host and port of a parse, with any userinfo gone, and **without raising**.

    `SplitResult.port` raises `ValueError` for a port that is not a number — and that is
    precisely the address this exists for: `rtsp://admin:s3cretpw@10.0.0.5:abc/ch1`, a port
    typo alongside a real password. Redaction helpers that read `.port` outside their own
    `try` raised on the one input class they exist to make safe, and the unredacted string
    went out through the handler above them instead. A redaction helper that throws on the
    address it is handed is not a redaction helper.

    So the port is taken as the **text** it was written as. That cannot be a credential:
    userinfo ends at the `@` and this reads only what follows it — the bracket case first,
    because a `:` inside `[2001:db8::1]` is not a port separator.
    """
    host = parsed.hostname or ""
    out = f"[{host}]" if ":" in host else host
    after_userinfo = parsed.netloc.rpartition("@")[2]
    tail = after_userinfo.rpartition("]")[2] if "]" in after_userinfo else after_userinfo
    port = tail.rpartition(":")[2] if ":" in tail else ""
    return f"{out}:{port}" if port else out


def _userinfo_urlsplit_cannot_see(url: str) -> str | None:
    """The redaction for a URL whose credential defeats `urlsplit`, or `None`.

    **The hole this closes returned the password verbatim.** `urlsplit` ends the netloc at
    the first `/`, `?` or `#`. A password containing one of those — which RFC 3986 says to
    percent-encode and operators do not always percent-encode — puts the `@` *after* that
    boundary, so the netloc of `rtsp://admin:pa/ss@10.0.0.5:554/ch1` is `admin:pa`, there is
    no `@` in it, `parsed.username` and `parsed.password` are both `None`, and a helper that
    keys on them returns the string untouched. Measured: the full credential reached
    `GET /api/cameras`, a 422 body and a structlog line.

    Userinfo ends at the LAST `@`, so that is where this splits. Two conditions must hold
    before anything is treated as a credential, because the cost of guessing wrong in the
    other direction is mangling an address that never had one:

    * there is an `@` after the scheme separator, and
    * the candidate userinfo contains a `:` — the `user:pass` shape. An RTSP path holding a
      bare `@` and no colon (`rtsp://host/a@b`) is left alone by this.

    **Where it is still wrong, it over-redacts rather than leaks**, and that is deliberate:
    `rtsp://host:554/a@b` has a colon before the `@` and comes back as `…@b`. A visibly
    mangled address costs a reader a question; a leaked password cannot be taken back. The
    marker makes the mangling obvious rather than silent.
    """
    head, sep, tail = url.partition("://")
    if not sep:
        head, tail = "", url
    if "@" not in tail:
        return None
    candidate, _, after = tail.rpartition("@")
    if ":" not in candidate or not after:
        return None
    scheme = f"{head}{sep}" if sep else ""
    return f"{scheme}{MARKER}@{after}"


def redacted(url: str) -> str:
    """A URL safe to put in a response body, a log line or on a screen.

    TWO branches, and the difference matters enough to state here rather than only in the
    helper below.

    Where `urlsplit` can see the userinfo, the address is rebuilt FROM THE PARSE and never
    edited out of the string: a password containing `@` or `:` survives a substring removal,
    which is the shape of redaction bug that leaks the thing it was written to hide.

    Where it cannot — a password holding `/`, `?` or `#` — there is nothing to rebuild from,
    so the fallback DOES split the raw string, at the last `@`. That is the technique the
    paragraph above disclaims, and it is used only where the alternative measured out as
    returning the password in full.

    A URL with no userinfo comes back unchanged in almost every case, including every shape
    this project's own documentation uses. **Not all of them:** an address with an explicit
    port AND an `@` in its path or query — `rtsp://10.0.0.5:554/a@b` — is over-redacted to
    `…@b`, losing the host as well. That is the fallback erring toward safety on an ambiguous
    string, it is measured rather than theoretical, and it is why this is not advertised as
    unconditionally lossless.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        # Unparseable: return nothing rather than the raw string. A caller that cannot be
        # told which address failed is a worse outcome than a leak only in the sense that
        # nobody is harmed by it.
        return "<unreadable address>"
    if parsed.username or parsed.password:
        auth = authority(parsed)
        rest = url.split(f"@{auth}", 1)[-1] if f"@{auth}" in url else ""
        scheme = f"{parsed.scheme}://" if parsed.scheme else ""
        return f"{scheme}{MARKER}@{auth}{rest}"
    return _userinfo_urlsplit_cannot_see(url) or url


def looks_redacted(url: str) -> bool:
    """Whether this address has already had its credential taken out.

    A write path uses this to refuse one. `redacted()`'s output is a *parseable URL* —
    `urlsplit` reads the marker as a username — so an operator who copies the address off
    the camera page, as the troubleshooting guide now tells them it is safe to do, and pastes
    it back into the address box would store `…@host` as the camera's real address. Against a
    camera that does not enforce authentication the probe would even succeed, and the row
    would be saved with a credential nobody can recover.

    **Deliberately narrow, and the gap is named rather than papered over.** This catches the
    marker itself and the one unambiguous transcoding of it — a userinfo that has been
    emptied entirely, `rtsp://@host`. It does NOT catch `...`, `%E2%80%A6` or a literal
    `\u2026`, all of which a plain-text mail client or a ticket renderer can produce from
    U+2026. Widening it to match those would refuse a real password that happens to contain
    three dots, and the failure being prevented is not a leak: the worst case is a row
    storing a junk username, which only survives the probe against a camera with
    authentication switched off, where it also keeps working. Raised as a follow-up rather
    than traded for false refusals.
    """
    if MARKER in url:
        return True
    _, sep, tail = url.partition("://")
    if not sep:
        tail = url
    # `rtsp://@host` — the marker was stripped in transit, leaving an empty credential. No
    # real address has an `@` with nothing before it.
    return "@" in tail and tail.rpartition("@")[0] == ""
