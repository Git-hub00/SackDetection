"""SAC-82: a camera behind NAT can be added, and an address that cannot work says so at once.

Two behaviours, and each of them is defined by a DIFFERENCE rather than by a single case
asserted twice — which is the shape the ticket asks for by name:

* the SAME private address is created when the probe answers and refused with the push
  route when it does not. Same endpoint, same request shape, one address, two probes, two
  outcomes. A rule that refuses a private address from the string alone — which is what
  the ticket asked for, and what broke the local-stack install documented in
  `docs/LOCAL-SETUP.md` §9a — fails the first half; a rule that never says anything about
  the push route fails the second.
* a **first** relayed camera is given `phone/live` — the path the ingest config on the
  pilot VM already renders — and a **second** is given `cam2/live`. Two publishers on one
  path is a wrong count that nothing in this stack reports, so "it allocated a path" is not
  the property worth testing; "it allocated a path nobody else holds" is.

**What is dialled is counted, not asserted.** `_allow_probe` and `_probe_fails` both
return the list of URLs the decoder was asked for, and the tests read it. That is what
makes "a private address is dialled exactly as a public one is" checkable — the security
question this deviation raises — and what would catch a build that quietly went back to
judging an address from its string. `POST /api/cameras/relay` keeps the stronger fake:
`resolve_source` itself raises, because that route must not dial at all.
"""

from __future__ import annotations

import threading
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.models import Camera
from app.services.relay import (
    DEFAULT_INGEST_PATH,
    RELAY_HOST,
    RTMP_PORT,
    ingest_path_of,
    next_ingest_path,
    private_block,
    relay_stream_url,
)
from app.vision.health import BANNER_OFFLINE, BANNER_WAITING

pytestmark = pytest.mark.postgres


@pytest.fixture()
def factory(client: Any) -> Any:
    return client.factory


@pytest.fixture(autouse=True)
def _no_cameras_yet(client: Any) -> None:
    """Start every test with an empty `cameras` table.

    The `client` fixture migrates once per module and rows survive between tests, and the
    property under test here is GLOBAL: which ingest paths are already held. Without this
    the second test in the file would be allocated `cam2/live` because the first test's
    camera still holds `phone/live`, and the file would pass or fail on its own ordering.
    """
    with client.factory() as db:
        db.execute(sa.text("DELETE FROM cameras"))
        db.commit()


def _area(client: Any) -> dict[str, Any]:
    response = client.post("/api/areas", json={"name": f"Bay {uuid4().hex[:8]}"})
    assert response.status_code == 201, response.text
    return response.json()


def _camera_count(factory: Any) -> int:
    with factory() as db:
        return int(db.execute(sa.select(sa.func.count()).select_from(Camera)).scalar() or 0)


def _allow_probe(monkeypatch: Any) -> list[str]:
    """Let the probe succeed — the same fake every other camera test here uses.

    Both decoders, because a phone's first candidate is `http://…/video` and only its
    third is RTSP; stubbing one of them would make the IP Webcam half of the local-stack
    test pass through a path no phone takes. Returns the URLs dialled, for the same reason
    `_probe_fails` does.
    """
    from app.vision import sources, stream

    dialled: list[str] = []

    def _ok(url: str, **_k: Any) -> dict[str, Any]:
        dialled.append(url)
        return {"ok": True, "width": 1920, "height": 1080, "fps": 25.0}

    monkeypatch.setattr(stream, "probe_stream", _ok)
    monkeypatch.setattr(stream, "probe_mjpeg", _ok)
    # An IP Webcam candidate is INSPECTED before it is decoded, and that inspection is a
    # real HTTP request. Left alone, the phone half of the local-stack test would dial
    # 192.168.1.42 from the test host and fail on a header rather than on a frame.
    monkeypatch.setattr(
        sources, "inspect_endpoint", lambda url, **_k: sources.Attempt(url=url, ok=True)
    )
    return dialled


def _forbid_probe(monkeypatch: Any) -> None:
    """Make any probe a test failure — for the routes that must never dial at all.

    `POST /api/cameras/relay` is the whole of that now: nothing has published to a brand
    new ingest path, so opening it would fail and would fail with `not_decodable`, the
    sentence that sent the owner looking at a camera that was fine. The PULL route no
    longer qualifies — see `_probe_fails`.
    """
    from app.api.routers import system

    def _explode(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the address was probed; this route must not dial at all")

    monkeypatch.setattr(system, "resolve_source", _explode, raising=False)
    from app.vision import sources

    monkeypatch.setattr(sources, "resolve_source", _explode)


def _probe_fails(monkeypatch: Any) -> list[str]:
    """Make every probe fail as *nothing answered*, and return the list of URLs dialled.

    The two lowest levels are replaced and `resolve_source` itself is NOT: the decoder
    (`stream.probe_stream`, and `probe_mjpeg` for a phone's HTTP endpoints) and the
    classifier `sources.connect_only`. So the real candidate order, the real
    decode-then-classify sequence and the real sentences all run, and no packet leaves the
    test host — a stubbed `resolve_source` would decide the outcome this file is about.

    The returned list is what makes "the probe still happens" checkable rather than
    asserted. A build that went back to refusing a private address from the string alone
    would leave it empty, and `test_a_private_address_is_dialled_exactly_as_a_public_one_is`
    is what reads it.
    """
    from app.vision import sources, stream

    dialled: list[str] = []

    def _decode(url: str, **_k: Any) -> dict[str, Any]:
        dialled.append(url)
        return {"ok": False, "failure": sources.UNREACHABLE, "detail": "nothing answered"}

    def _classify(url: str, **_k: Any) -> Any:
        return sources.Attempt(
            url=url, ok=False, failure=sources.UNREACHABLE, detail="nothing answered"
        )

    monkeypatch.setattr(stream, "probe_stream", _decode)
    monkeypatch.setattr(stream, "probe_mjpeg", _decode)
    monkeypatch.setattr(sources, "connect_only", _classify)

    # See `_allow_probe`: a phone candidate is inspected before it is decoded, and that
    # inspection is a real request. Failing it here rather than letting it dial keeps the
    # candidate order and the sentence real while the network stays untouched.
    def _inspect(url: str, **_k: Any) -> Any:
        dialled.append(url)
        return _classify(url)

    monkeypatch.setattr(sources, "inspect_endpoint", _inspect)
    return dialled


# ── Which addresses are on the asker's own network ─────────────────────────


class TestWhichAddressesAreOnTheAskersOwnNetwork:
    @pytest.mark.parametrize(
        ("address", "block"),
        [
            # The four the ticket names, in both shapes an operator types: a full RTSP URL
            # for a CCTV camera and the bare host:port the IP Webcam app displays.
            ("rtsp://192.168.1.70:554/stream1", "192.168.0.0/16"),
            ("192.168.1.42:8080", "192.168.0.0/16"),
            ("rtsp://cctv:s3cret@10.0.0.5:554/ch1", "10.0.0.0/8"),
            ("rtsp://172.16.4.9/live", "172.16.0.0/12"),
            ("rtsp://172.31.255.254/live", "172.16.0.0/12"),
            ("169.254.10.4:8080", "169.254.0.0/16"),
            # And the ones that are NOT in a private block, which is the half that stops
            # this being a rule that refuses everything. 172.32 is one address past the
            # /12 and must be treated as public; TEST-NET-1 is what this suite's own
            # fixtures use; a hostname resolves to whatever DNS says and cannot be judged
            # from the string; and loopback IS reachable from here.
            ("rtsp://172.32.0.1/live", None),
            ("rtsp://172.15.255.255/live", None),
            ("rtsp://192.0.2.1/1", None),
            ("rtsp://camera.example.com:554/ch1", None),
            ("rtsp://mediamtx:8554/phone/live", None),
            ("127.0.0.1:8081", None),
            ("rtsp://8.8.8.8/live", None),
            # A dropped slash is a TYPO, not a private address: `urlsplit` reads no host
            # out of it at all, and `sources.wrong_kind_advice` owns that sentence. Naming
            # the network here would send the operator to the one field that is right.
            ("rtsp:/10.0.0.5:554/ch1", None),
            ("", None),
            # An IPv4-mapped literal is the SAME host written the other way, and review
            # found it reading as `None` while the plain form read as `192.168.0.0/16`:
            # one operator behind NAT was offered the push route and the other was not,
            # over notation.
            ("rtsp://[::ffff:192.168.1.70]:554/ch1", "192.168.0.0/16"),
            ("rtsp://[::ffff:10.0.0.5]:554/ch1", "10.0.0.0/8"),
            ("rtsp://[::ffff:8.8.8.8]:554/ch1", None),
            # Native IPv6 private ranges are OUT OF SCOPE and this pins that as a decision
            # rather than an oversight: the ticket names four IPv4 blocks, no camera in
            # this product has been added over IPv6, and the cost of a `None` here is the
            # relay hint and never the camera — the probe still decides.
            ("rtsp://[fd00::1]:554/ch1", None),
            ("rtsp://[fe80::1]:554/ch1", None),
        ],
    )
    def test_only_the_four_unroutable_blocks_are_named(
        self, address: str, block: str | None
    ) -> None:
        assert private_block(address) == block


def _post_relay_at_the_gate(
    client: Any,
    area_id: int,
    index: int,
    gate: threading.Barrier,
    answers: list[Any],
    keep: threading.Lock,
) -> None:
    """One thread of the race below: wait at the barrier, POST, record the answer.

    Written out here rather than as a closure inside the round loop, because a closure
    would capture that loop's `gate`, `answers` and `keep` by reference (ruff B023) — and
    that is a live hazard in this test and not a style rule: a thread still running when a
    round ends would append into the NEXT round's list and read the next round's barrier,
    turning a collision into a pass. Passing them in binds each thread to its own round.
    """
    gate.wait(timeout=30)
    answer = client.post("/api/cameras/relay", json={"name": f"Cam {index}", "area_id": area_id})
    with keep:
        answers.append(answer)


# ── The refusal, and the probe that must not happen ────────────────────────


class TestAPrivateAddressIsJudgedByTheProbeAndNotByTheString:
    """**The refusal is conditional on the probe having failed, and the ticket said it
    should not be.** That deviation was taken in review, and this class is where it is
    pinned in both directions.

    The ticket asked for a private address to be refused BEFORE `resolve_source`, because
    from the deployed Azure stack `192.168.x.x` names nothing reachable. Unconditionally is
    the trouble: `docs/LOCAL-SETUP.md` §9a documents a stack running on the mill's own LAN
    as the primary supported setup, and every camera on it has one of these addresses and
    is opened by pulling. An unconditional refusal broke that install — measured on this
    branch before the change, `rtsp://192.168.1.70:554/Streaming/Channels/101` and the
    phone `192.168.1.42:8080` were both 422 with a probe that would have succeeded — and it
    made `docs/LOCAL-SETUP.md`'s own sentence ("on a local stack the refusal … should not
    appear") false on the day it merged.

    So the probe decides whether the camera is reachable and the string decides only what
    to SAY when it was not. The pair below is the whole property: the SAME private address,
    one probe that answers and one that does not, 201 and 422. A build that refuses from
    the string alone fails the first; a build that dropped the sentence fails the second.
    """

    @pytest.mark.parametrize(
        ("kind", "address"),
        [
            # The two addresses in `docs/LOCAL-SETUP.md` §9a and `ops/first-camera.md` — a
            # CCTV camera on a mill LAN and an IP Webcam phone on the same LAN. Both were
            # refused 422 by the version of this branch that refused before the probe.
            ("RTSP", "rtsp://192.168.1.70:554/Streaming/Channels/101"),
            ("IPWEBCAM", "192.168.1.42:8080"),
            # 10/8 too, which is what a larger site's own range looks like.
            ("RTSP", "rtsp://10.0.0.5:554/ch1"),
        ],
    )
    def test_a_private_address_this_server_can_open_is_created_exactly_as_before(
        self, client: Any, factory: Any, monkeypatch: Any, kind: str, address: str
    ) -> None:
        """The local-stack deployment, which is the half the ticket's wording lost."""
        dialled = _allow_probe(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={"name": "Mill gate", "area_id": area["id"], "kind": kind, "stream_url": address},
        )
        assert response.status_code == 201, response.text
        # It was dialled — the camera was created because the probe answered, not because
        # some allow-list let the address through.
        assert dialled, "nothing was probed; the address was judged from the string"
        with factory() as db:
            row = db.get(Camera, response.json()["id"])
            # Not rewritten to an ingest path behind the operator's back. A phone stores
            # the candidate that answered, which is why this is `in` rather than `==`.
            assert address.split("/")[-1] in row.stream_url or row.stream_url == address
            assert ingest_path_of(row.stream_url) is None

    def test_the_same_address_is_offered_the_push_route_when_nothing_answers(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """The other half of the pair: the NAT case, which is what the ticket is for."""
        dialled = _probe_fails(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "Mill gate",
                "area_id": area["id"],
                "stream_url": "rtsp://192.168.1.70:554/Streaming/Channels/101",
            },
        )
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        # `relay: True` is the flag a client keys on to offer the push route.
        assert detail["relay"] is True
        assert "192.168" in detail["detail"]
        assert "cannot be reached from the internet" in detail["detail"]
        # NOT the generic headline, and not `sources`' near-identical
        # "cannot reach that address at all" either — `ops/first-camera.md` quotes that one
        # as a different finding with a different fix.
        assert detail["error"] == "that address is on a private network and did not answer"
        assert "at all" not in detail["error"]
        # The attempts are real, because the dial was real. `[]` here would be a false
        # record of an address nobody tried, which is what this body used to carry.
        assert detail["attempts"], detail
        assert dialled == ["rtsp://192.168.1.70:554/Streaming/Channels/101"]
        # No row, and no half-created camera left behind by a refusal after the insert.
        assert _camera_count(factory) == 0

    def test_a_private_address_is_dialled_exactly_as_a_public_one_is(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """**Nothing new is dialled, and nothing that used to be dialled is skipped.**

        This is the security statement of the change, made checkable rather than asserted
        in a commit message. Moving the refusal after the probe means a private address is
        now opened where it previously was not — so the question a reviewer must be able to
        answer is whether that is a NEW dial. It is not: it is the dial `POST /api/cameras`
        has performed for every address since before this branch existed, and both halves
        of this test go through it the same number of times with the same URL.
        """
        area = _area(client)
        for address in ("rtsp://192.168.1.70:554/ch1", "rtsp://192.0.2.1:554/ch1"):
            dialled = _probe_fails(monkeypatch)
            response = client.post(
                "/api/cameras",
                json={"name": "Gate", "area_id": area["id"], "stream_url": address},
            )
            assert response.status_code == 422, response.text
            assert dialled == [address], (address, dialled)

    def test_the_refusal_does_not_echo_the_camera_password(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """SAC-96's rule, on a body this ticket adds. A CCTV URL routinely carries
        `user:pass@`, and this response reaches a browser on a stack with no login."""
        _probe_fails(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "Mill gate",
                "area_id": area["id"],
                "stream_url": "rtsp://cctv:s3cretpw@10.0.0.5:554/ch1",
            },
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["relay"] is True
        # The WHOLE body, not one field of it: `attempts[].url` is a second surface and
        # carrying real attempts here is new, so the credential has a new way out.
        assert "s3cretpw" not in response.text

    def test_the_refusal_names_which_camera_it_refused(self, client: Any, monkeypatch: Any) -> None:
        """An operator with four cameras has to see WHICH one was refused, so host, port
        and path survive the redaction — the same rule the rest of this route follows."""
        _probe_fails(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "Mill gate",
                "area_id": area["id"],
                "stream_url": "rtsp://cctv:s3cretpw@10.0.0.5:554/ch1",
            },
        )
        assert response.status_code == 422, response.text
        assert "10.0.0.5:554/ch1" in response.json()["detail"]["detail"]

    @pytest.mark.parametrize(
        ("kind", "address", "expected"),
        [
            # A broken PORT on a private host: the fault is the port, and a sentence about
            # the network would hide the one thing the operator has to change.
            ("RTSP", "rtsp://admin:s3cretpw@10.0.0.5:abc/ch1", "port"),
            # The same address chosen as a phone: the address is fine and the DROPDOWN is
            # wrong, which is the case `sources.wrong_kind_advice` exists for. Telling this
            # operator to re-plan their network would send them to the wrong field.
            ("IPWEBCAM", "rtsp://cctv:s3cret@10.0.0.5:554/ch1", "What kind of camera"),
        ],
    )
    def test_a_private_host_does_not_displace_the_sentence_about_a_broken_address(
        self, client: Any, kind: str, address: str, expected: str
    ) -> None:
        """The `well_formed` gate, pinned. "This server cannot reach it" is a claim about a
        WORKING address; an address that is not one yet has a nearer fault to report first.

        Nothing is stubbed. Both of these are refused without a packet leaving — the port
        is unusable and the phone URL carries a credential a phone cannot send — so the
        point here is WHICH sentence comes back, and a fake probe that answered "fine"
        would replace the very refusal under test.
        """
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={"name": "Gate", "area_id": area["id"], "kind": kind, "stream_url": address},
        )
        assert response.status_code == 422, response.text
        assert expected in response.text
        assert "relay" not in response.text

    def test_a_routable_address_that_does_not_answer_keeps_the_generic_sentence(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """The relay hint is for the operator it is true for, and nobody else.

        A public address that times out is a camera that is off, a firewall, or a typo —
        pushing the stream is not its fix, and offering it would be advice to go and
        reconfigure a camera that is simply unplugged.
        """
        _probe_fails(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={"name": "Weighbridge", "area_id": area["id"], "stream_url": "rtsp://192.0.2.1/1"},
        )
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert detail["error"] == "the stream could not be opened"
        assert "relay" not in response.text

    def test_a_routable_address_is_still_probed_and_still_created(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """The pull path is unchanged for a camera that genuinely is routable — the
        ticket's acceptance criterion 5. A mutation that routed every camera through the
        relay, or that rewrote a stored address, fails HERE."""
        _allow_probe(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "Weighbridge",
                "area_id": area["id"],
                "stream_url": "rtsp://192.0.2.1/1",
            },
        )
        assert response.status_code == 201, response.text
        with factory() as db:
            row = db.get(Camera, response.json()["id"])
            # Stored EXACTLY as typed: not rewritten to an ingest path behind the
            # operator's back, which is the mutation criterion 5 asks to be immune to.
            assert row.stream_url == "rtsp://192.0.2.1/1"
            assert ingest_path_of(row.stream_url) is None


# ── The push route, offered ────────────────────────────────────────────────


class TestARelayedCameraIsAFirstClassChoice:
    def test_it_is_created_without_an_address_and_answers_with_where_to_publish(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        _forbid_probe(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras/relay",
            json={"name": "Mill gate", "area_id": area["id"], "counts_sacks": True},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        relay = body["relay"]
        # The first camera takes the path the config already on the pilot VM renders, so
        # nothing has to be regenerated before it can publish.
        assert relay["path"] == DEFAULT_INGEST_PATH
        assert relay["ready"] is True
        # Addressed at the host the browser reached this API on, on the RTMP port.
        assert relay["publish_url"] == f"rtmp://testserver:{RTMP_PORT}/{DEFAULT_INGEST_PATH}"
        # The credentials are NAMED, never carried.
        assert relay["publish_user_setting"] == "MTX_PUBLISH_USER"
        assert relay["publish_pass_setting"] == "MTX_PUBLISH_PASS"
        with factory() as db:
            row = db.get(Camera, body["camera"]["id"])
            assert row.stream_url == relay_stream_url(DEFAULT_INGEST_PATH)
            assert row.kind == "RTSP"
            assert row.counts_sacks is True

    def test_a_second_relayed_camera_never_lands_on_the_first_ones_path(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """The counting rule. Two publishers on one path is a wrong count with nothing
        surfacing it: MediaMTX accepts the second stream, the worker reads whichever
        frames arrive, and both cameras go on reporting healthy."""
        _forbid_probe(monkeypatch)
        area = _area(client)
        made = [
            client.post("/api/cameras/relay", json={"name": f"Cam {index}", "area_id": area["id"]})
            for index in range(3)
        ]
        assert [response.status_code for response in made] == [201, 201, 201]
        paths = [response.json()["relay"]["path"] for response in made]
        assert paths == [DEFAULT_INGEST_PATH, "cam2/live", "cam3/live"]
        assert len(set(paths)) == 3
        # A later path needs the generator re-run before the ingest server knows it, and
        # the answer says so rather than letting the operator find out from a refused
        # publish with no explanation.
        assert [response.json()["relay"]["ready"] for response in made] == [True, False, False]
        assert "MTX_INGEST_PATHS" in made[1].json()["relay"]["config_command"]
        with factory() as db:
            stored = db.execute(sa.select(Camera.stream_url).order_by(Camera.id)).scalars().all()
        assert len({ingest_path_of(url) for url in stored}) == 3

    def test_two_relayed_cameras_added_at_the_same_instant_get_different_paths(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """The same counting rule as the test above, asked of two SIMULTANEOUS operators.

        The test above adds three cameras one after another, and passes on a route that
        allocates the path with a plain `SELECT`. Two requests that overlap do not: under
        `READ COMMITTED` both transactions read the same set of taken paths, neither sees
        the other's uncommitted row, and both are handed `phone/live`. Measured on this
        route before `pg_advisory_xact_lock` was added, two threads released together by a
        barrier with no injected delay: **11 of 12 rounds collided**, both requests 201,
        both rows storing `rtsp://mediamtx:8554/phone/live`.

        That is not a tidiness defect. Two publishers on one ingest path is a wrong sack
        count with nothing in the stack reporting it — MediaMTX accepts the second stream,
        the worker reads whichever frames arrive, and both cameras go on looking healthy —
        which is the exact failure this route's docstring and `relay.py`'s module docstring
        both claim cannot happen.

        Two operators pressing Add at once is not exotic on this product: the pilot's
        cameras were added by two people on a call, and nothing serialises them.
        """
        _forbid_probe(monkeypatch)
        area = _area(client)
        rounds = 12
        collided: list[tuple[int, list[str], list[str | None]]] = []
        for attempt in range(rounds):
            with factory() as db:
                db.execute(sa.text("DELETE FROM cameras"))
                db.commit()
            # A barrier and NOT a sleep: the window is the gap between the two SELECTs, and
            # an injected delay would be the test manufacturing a race rather than finding
            # one. Both threads are released at the same instant and race as they fall.
            gate = threading.Barrier(2)
            answers: list[Any] = []
            keep = threading.Lock()
            threads = [
                threading.Thread(
                    target=_post_relay_at_the_gate,
                    args=(client, area["id"], index, gate, answers, keep),
                )
                for index in range(2)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
            assert not any(thread.is_alive() for thread in threads), "a request never returned"
            assert sorted(answer.status_code for answer in answers) == [201, 201], [
                answer.text for answer in answers
            ]
            paths = [answer.json()["relay"]["path"] for answer in answers]
            with factory() as db:
                stored = [
                    ingest_path_of(url)
                    for url in db.execute(sa.select(Camera.stream_url)).scalars().all()
                ]
            # Both halves: what the two operators were TOLD to publish to, and what the two
            # rows actually hold. A fix that deduplicated only the answer would leave two
            # rows on one path, and a fix that deduplicated only the rows would send one
            # operator to a path their camera does not own.
            if len(set(paths)) != 2 or len(set(stored)) != 2:
                collided.append((attempt, paths, sorted(stored, key=str)))
        assert not collided, f"{len(collided)} of {rounds} rounds collided: {collided[:3]}"

    def test_the_hand_written_pilot_row_already_holds_its_path(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """The pilot's camera 2 was created by hand with `rtsp://mediamtx:8554/phone/live`
        and no column recording that. Its path is read off the stored URL, so the first
        camera added through this endpoint on that VM must not be handed `phone/live`."""
        _allow_probe(monkeypatch)
        area = _area(client)
        by_hand = client.post(
            "/api/cameras",
            json={
                "name": "Phone",
                "area_id": area["id"],
                "stream_url": relay_stream_url(DEFAULT_INGEST_PATH),
            },
        )
        assert by_hand.status_code == 201, by_hand.text
        _forbid_probe(monkeypatch)
        added = client.post("/api/cameras/relay", json={"name": "Yard", "area_id": area["id"]})
        assert added.status_code == 201, added.text
        assert added.json()["relay"]["path"] == "cam2/live"

    def test_it_reads_as_waiting_for_its_first_publish_and_not_as_broken(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """SAC-48's distinction, applied to the push route (acceptance criterion 4).

        "Nothing has published to this path yet" and "the relay stopped" have different
        fixes, so they must not share a sentence. Read from `GET /api/cameras`, which is
        what the Cameras screen actually fetches — a banner correct only on the creating
        response is a banner the operator never sees.
        """
        _forbid_probe(monkeypatch)
        area = _area(client)
        made = client.post("/api/cameras/relay", json={"name": "Mill gate", "area_id": area["id"]})
        assert made.status_code == 201, made.text
        assert BANNER_WAITING in made.json()["camera"]["banners"]
        assert BANNER_OFFLINE not in made.json()["camera"]["banners"]
        listed = next(
            row
            for row in client.get("/api/cameras").json()
            if row["id"] == made.json()["camera"]["id"]
        )
        assert BANNER_WAITING in listed["banners"]
        assert BANNER_OFFLINE not in listed["banners"]

    def test_an_unknown_loading_point_is_refused_the_same_way_the_pull_route_refuses_it(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        _forbid_probe(monkeypatch)
        response = client.post("/api/cameras/relay", json={"name": "Nowhere", "area_id": 987654})
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "area_id does not exist"
        assert _camera_count(factory) == 0

    def test_making_it_primary_demotes_the_camera_that_was(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """One primary per bay, whichever route added the camera. Two primaries commit and
        every sack doubles, which is why `create_camera` and this share one helper."""
        _allow_probe(monkeypatch)
        area = _area(client)
        first = client.post(
            "/api/cameras",
            json={
                "name": "Pulled",
                "area_id": area["id"],
                "stream_url": "rtsp://192.0.2.1/1",
                "is_primary": True,
            },
        )
        assert first.status_code == 201, first.text
        _forbid_probe(monkeypatch)
        second = client.post(
            "/api/cameras/relay",
            json={"name": "Pushed", "area_id": area["id"], "is_primary": True},
        )
        assert second.status_code == 201, second.text
        with factory() as db:
            rows = (
                db.execute(
                    sa.select(Camera).where(Camera.area_id == area["id"]).order_by(Camera.id)
                )
                .scalars()
                .all()
            )
        assert [row.name for row in rows] == ["Pulled", "Pushed"]
        assert [row.is_primary for row in rows] == [False, True]


# ── The path allocator on its own ──────────────────────────────────────────


class TestPathAllocation:
    def test_the_first_path_is_the_one_the_shipped_config_already_renders(self) -> None:
        # `ops/make-ingest-config.sh` renders `phone/live` when MTX_INGEST_PATHS is unset,
        # so any other first path would need the generator re-run before it could work.
        assert next_ingest_path([]) == DEFAULT_INGEST_PATH

    def test_a_gap_is_skipped_rather_than_counted(self) -> None:
        # Deleting camera 2 and adding another must not hand the new one `cam3/live` if
        # cam3 is still publishing — the allocator asks what is HELD, not how many rows.
        assert next_ingest_path([DEFAULT_INGEST_PATH, "cam3/live"]) == "cam2/live"
        assert next_ingest_path([DEFAULT_INGEST_PATH, "cam2/live", "cam3/live"]) == "cam4/live"

    def test_pulled_cameras_hold_no_path_at_all(self) -> None:
        assert next_ingest_path([None, None]) == DEFAULT_INGEST_PATH

    @pytest.mark.parametrize(
        ("url", "path"),
        [
            (f"rtsp://{RELAY_HOST}:8554/phone/live", "phone/live"),
            (f"rtsp://{RELAY_HOST}/phone/live", "phone/live"),
            (f"rtsp://{RELAY_HOST}:8554/cam2/live", "cam2/live"),
            # Not the relay: a real camera that happens to be RTSP, and the relay host on
            # a port this stack does not read back from.
            ("rtsp://192.0.2.1/1", None),
            (f"rtsp://{RELAY_HOST}:1935/phone/live", None),
            (f"http://{RELAY_HOST}:8554/phone/live", None),
        ],
    )
    def test_which_stored_urls_hold_an_ingest_path(self, url: str, path: str | None) -> None:
        assert ingest_path_of(url) == path
