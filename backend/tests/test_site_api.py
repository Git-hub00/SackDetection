"""SAC-66 — the new endpoints, each held to the row it left behind.

The rule this file follows without exception: **a write is checked by reading the database,
not by reading the response**. Every one of these endpoints returns the thing it just
wrote, so a handler that built its answer from the request body instead of from the stored
row would satisfy any assertion made against the payload alone — and the operator would
see their setting "saved" until the next reload. So each write test reads the row back with
raw SQL or through a second request, and several of them check what the write left ALONE,
which a response echoing its input can never reveal.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.models import Camera, CountEvent, LoadingArea, SessionCameraCount, SessionRow
from app.vision.stream import IPWEBCAM_MJPEG_PATHS

pytestmark = pytest.mark.postgres


@pytest.fixture()
def factory(client: Any) -> Any:
    return client.factory


def _stored_site(factory: Any) -> dict[str, Any]:
    """The `site_settings` row, read with raw SQL rather than through the ORM or the API."""
    with factory() as db:
        row = db.execute(
            sa.text(
                "SELECT site_name, auto_start_loads, clip_retention_days, updated_at"
                " FROM site_settings WHERE id = 1"
            )
        ).one()
    return {
        "site_name": row[0],
        "auto_start_loads": row[1],
        "clip_retention_days": row[2],
        "updated_at": row[3],
    }


def _area(client: Any, note: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"name": f"Bay {uuid4().hex[:8]}"}
    if note is not None:
        body["note"] = note
    response = client.post("/api/areas", json=body)
    assert response.status_code == 201, response.text
    return response.json()


# ── GET/PUT /api/site ──────────────────────────────────────────────────────


class TestSiteSettings:
    """FS-710 — the site's settings: the one row, what a partial write leaves alone, and the
    503 that names the migration when the row is gone rather than inventing defaults.
    """

    def test_the_defaults_are_the_databases_own(self, client: Any, factory: Any) -> None:
        """The row is created by the migration, so the defaults live in one place. FS-904's
        window defaults to 90 and not the 30 the Settings mock showed: a site that never
        opens Settings must get what the specification promised, not a third of it."""
        stored = _stored_site(factory)
        assert stored["clip_retention_days"] == 90
        payload = client.get("/api/site").json()
        assert payload == {
            "site_name": stored["site_name"],
            "auto_start_loads": stored["auto_start_loads"],
            "clip_retention_days": stored["clip_retention_days"],
        }

    def test_a_written_name_is_in_the_row_and_not_only_in_the_reply(
        self, client: Any, factory: Any
    ) -> None:
        client.put("/api/site", json={"site_name": "Sri Lakshmi Rice Mill"})
        assert _stored_site(factory)["site_name"] == "Sri Lakshmi Rice Mill"
        # And a fresh request sees it, which the reply to the write cannot prove.
        assert client.get("/api/site").json()["site_name"] == "Sri Lakshmi Rice Mill"

    def test_writing_one_setting_leaves_the_others_exactly_where_they_were(
        self, client: Any, factory: Any
    ) -> None:
        """The case a response echoing its own input cannot catch.

        The Settings screen saves the site name from one control and the retention window
        from another. A PUT that treated the fields it was not sent as "set to the default"
        would delete footage nobody asked to delete, and the reply would look perfect.
        """
        client.put("/api/site", json={"clip_retention_days": 30, "auto_start_loads": False})
        client.put("/api/site", json={"site_name": "Only the name"})

        stored = _stored_site(factory)
        assert stored["site_name"] == "Only the name"
        assert stored["clip_retention_days"] == 30, "the retention window was not sent"
        assert stored["auto_start_loads"] is False, "and neither was the auto-start switch"

    def test_a_retention_window_of_zero_is_refused_and_changes_nothing(
        self, client: Any, factory: Any
    ) -> None:
        """0 would delete every clip the moment it was written, and the retention worker
        acts on this number without a second opinion."""
        before = _stored_site(factory)
        assert client.put("/api/site", json={"clip_retention_days": 0}).status_code == 422
        assert _stored_site(factory)["clip_retention_days"] == before["clip_retention_days"]

    def test_an_empty_put_changes_nothing_and_is_not_an_error(
        self, client: Any, factory: Any
    ) -> None:
        client.put("/api/site", json={"site_name": "Before"})
        before = _stored_site(factory)
        assert client.put("/api/site", json={}).status_code == 200
        assert _stored_site(factory) == before, "including updated_at — nothing was written"

    def test_the_row_going_missing_is_a_503_that_names_the_fix(
        self, client: Any, factory: Any
    ) -> None:
        """Never invented defaults. A site whose row went missing would otherwise show a
        retention window nobody had chosen and start sweeping clips by it."""
        with factory() as db:
            db.execute(sa.text("DELETE FROM site_settings WHERE id = 1"))
            db.commit()
        try:
            response = client.get("/api/site")
            assert response.status_code == 503
            assert "alembic upgrade head" in response.json()["detail"]
            assert client.put("/api/site", json={"site_name": "x"}).status_code == 503
        finally:
            with factory() as db:
                db.execute(sa.text("INSERT INTO site_settings (id) VALUES (1)"))
                db.commit()


# ── POST /api/areas/{id}/loads ─────────────────────────────────────────────


class TestStartingALoadByHand:
    """FS-406 — starting a load by hand at a loading point, and its three refusals.

    `test_this_route_and_sessions_start_open_the_same_kind_of_load` is the one holding
    FS-406's load-bearing clause: that this route and `POST /api/sessions/start` open the
    same kind of load, because they are one implementation addressed two ways. It asserts on
    the two stored rows and not on the two payloads, which have different shapes by design —
    a pair of routes that agreed only in their responses is exactly the fault SAC-62 was.
    """

    def test_it_opens_a_load_at_this_point_and_the_row_says_so(
        self, client: Any, factory: Any
    ) -> None:
        area = _area(client)
        response = client.post(f"/api/areas/{area['id']}/loads", json={})
        assert response.status_code == 201, response.text
        load_id = response.json()["id"]

        with factory() as db:
            row = db.get(SessionRow, load_id)
            assert row is not None
            assert (row.type, row.area_id, row.status, row.mode) == (
                "LIVE",
                area["id"],
                "ACTIVE",
                "MANUAL",
            )
            assert row.started_at is not None
            assert [note["kind"] for note in row.notes] == ["MANUAL_START"]

    def test_it_answers_with_the_full_load_including_its_empty_cross_check(
        self, client: Any
    ) -> None:
        """Contract §3 returns SessionDetail. A brand-new load has counted nothing, so its
        cross-check is `null` rather than an agreement between no cameras."""
        area = _area(client)
        payload = client.post(f"/api/areas/{area['id']}/loads", json={}).json()
        assert payload["per_camera"] == []
        assert payload["consolidated"] is None
        assert payload["final_count"] == 0
        assert payload["events"] == []

    def test_a_second_load_at_the_same_point_is_a_409(self, client: Any, factory: Any) -> None:
        """FS-503 allows exactly one open load per point; a second would split one truck's
        load across two records."""
        area = _area(client)
        first = client.post(f"/api/areas/{area['id']}/loads", json={}).json()
        second = client.post(f"/api/areas/{area['id']}/loads", json={})
        assert second.status_code == 409
        assert "already has an open session" in second.json()["detail"]
        with factory() as db:
            open_here = (
                db.execute(
                    select(SessionRow.id).where(
                        SessionRow.area_id == area["id"],
                        SessionRow.status.in_(("ACTIVE", "DEPARTING")),
                    )
                )
                .scalars()
                .all()
            )
        assert [int(one) for one in open_here] == [first["id"]], "no second row was written"

    def test_a_point_that_does_not_exist_is_a_404(self, client: Any) -> None:
        assert client.post("/api/areas/999999/loads", json={}).status_code == 404

    def test_this_route_and_sessions_start_open_the_same_kind_of_load(
        self, client: Any, factory: Any
    ) -> None:
        """One function behind two routes (contract §3). Compared on the stored rows rather
        than on the two payloads, which have different shapes by design."""
        by_path = client.post(f"/api/areas/{_area(client)['id']}/loads", json={}).json()["id"]
        by_body = client.post("/api/sessions/start", json={"area_id": _area(client)["id"]}).json()[
            "id"
        ]
        with factory() as db:
            rows = [db.get(SessionRow, by_path), db.get(SessionRow, by_body)]
        shapes = {
            (row.type, row.status, row.mode, tuple(note["kind"] for note in row.notes))
            for row in rows
            if row is not None
        }
        assert len(shapes) == 1, f"two paths produced two kinds of load: {shapes}"

    def test_finishing_a_load_uses_the_existing_end_route(self, client: Any, factory: Any) -> None:
        """Contract §3 asks for `/finish` only if `/end` does not already do exactly this.
        It does, so there is no `/finish`: one URL for one state transition.
        """
        assert (
            "/api/sessions/{session_id}/finish"
            not in client.get("/api/openapi.json").json()["paths"]
        )
        area = _area(client)
        load_id = client.post(f"/api/areas/{area['id']}/loads", json={}).json()["id"]
        assert client.post(f"/api/sessions/{load_id}/finish").status_code == 404

        assert client.post(f"/api/sessions/{load_id}/end").status_code == 200
        with factory() as db:
            row = db.get(SessionRow, load_id)
            assert row is not None
            assert row.status == "COMPLETED"
            assert row.ended_at is not None and row.finalized_at is not None
            assert row.duration_s is not None, "the database derived the duration"
            assert "MANUAL_END" in [note["kind"] for note in row.notes]
        # And a load can now be started again at that point, which is what the operator
        # does next.
        assert client.post(f"/api/areas/{area['id']}/loads", json={}).status_code == 201


# ── The loading point's note ───────────────────────────────────────────────


class TestTheLoadingPointsNote:
    def test_a_note_written_when_the_point_is_created_is_stored(
        self, client: Any, factory: Any
    ) -> None:
        area = _area(client, note="Front weighbridge side")
        with factory() as db:
            assert db.get(LoadingArea, area["id"]).note == "Front weighbridge side"
        assert area["note"] == "Front weighbridge side"

    def test_a_point_with_no_note_reports_null_and_not_an_empty_string(
        self, client: Any, factory: Any
    ) -> None:
        """ "Nobody has written a note" is not "the note is empty": the screen leaves the
        line out for the first and would have to render a blank one for the second, which
        reads as a note that was lost."""
        area = _area(client)
        with factory() as db:
            assert db.get(LoadingArea, area["id"]).note is None
        assert area["note"] is None

    def test_renaming_a_point_does_not_delete_its_note(self, client: Any, factory: Any) -> None:
        """The frontend's rename sends `{name}` only. Treating the absent field as null
        would silently empty the note, and the response would report the row it had just
        emptied — so this is checked on the stored row."""
        area = _area(client, note="Behind the old shed")
        renamed = client.put(f"/api/areas/{area['id']}", json={"name": "Second gate"})
        assert renamed.status_code == 200, renamed.text
        with factory() as db:
            row = db.get(LoadingArea, area["id"])
            assert (row.name, row.note) == ("Second gate", "Behind the old shed")
        assert renamed.json()["note"] == "Behind the old shed"

    def test_a_note_can_be_rewritten_and_cleared_deliberately(
        self, client: Any, factory: Any
    ) -> None:
        area = _area(client, note="First words")
        client.put(f"/api/areas/{area['id']}", json={"name": area["name"], "note": "Second words"})
        with factory() as db:
            assert db.get(LoadingArea, area["id"]).note == "Second words"
        client.put(f"/api/areas/{area['id']}", json={"name": area["name"], "note": None})
        with factory() as db:
            assert db.get(LoadingArea, area["id"]).note is None


# ── What a camera is, and what it counts ───────────────────────────────────


def _allow_probe(monkeypatch: Any, **probe: Any) -> None:
    """Let the RTSP probe succeed. No RTSP server exists here, and the endpoints under
    test are about the columns rather than about ffmpeg — the same fake every other camera
    test in this suite uses, patched on the module the resolver imports from."""
    from app.vision import stream

    answer = {"ok": True, "width": 1920, "height": 1080, "fps": 25.0, **probe}
    monkeypatch.setattr(stream, "probe_stream", lambda url, **kwargs: dict(answer))


class TestWhichCamerasCount:
    def test_a_camera_created_as_a_counting_camera_is_stored_as_one(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        _allow_probe(monkeypatch)
        area = _area(client)
        made = client.post(
            "/api/cameras",
            json={
                "name": "Over the bed",
                "area_id": area["id"],
                "stream_url": "rtsp://probe-ok/one",
                "counts_sacks": True,
            },
        )
        assert made.status_code == 201, made.text
        with factory() as db:
            row = db.get(Camera, made.json()["id"])
            assert (row.kind, row.counts_sacks) == ("RTSP", True)
        assert made.json()["kind"] == "RTSP"
        assert made.json()["counts_sacks"] is True

    def test_several_cameras_at_one_point_may_all_count(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """SAC-65. Two tallies over one bed ARE the cross-check. A rule that narrowed this
        to one counting camera would delete the feature by validation — and note that
        `is_primary`, which really is one-per-area, is untouched by it."""
        _allow_probe(monkeypatch)
        area = _area(client)
        made = [
            client.post(
                "/api/cameras",
                json={
                    "name": f"Cam {index}",
                    "area_id": area["id"],
                    "stream_url": f"rtsp://probe-ok/{index}",
                    "counts_sacks": True,
                    "is_primary": index == 0,
                },
            ).json()
            for index in range(2)
        ]
        with factory() as db:
            rows = db.execute(select(Camera).where(Camera.area_id == area["id"])).scalars().all()
        assert [row.counts_sacks for row in rows] == [True, True]
        assert sum(1 for row in rows if row.is_primary) == 1, (
            "exactly one Primary per area, unchanged by counting"
        )
        assert {row["id"] for row in made} == {row.id for row in rows}

    def test_the_counting_flag_can_be_turned_on_and_off_afterwards(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        _allow_probe(monkeypatch)
        area = _area(client)
        camera_id = client.post(
            "/api/cameras",
            json={"name": "Side view", "area_id": area["id"], "stream_url": "rtsp://probe-ok/x"},
        ).json()["id"]

        client.put(f"/api/cameras/{camera_id}", json={"counts_sacks": True})
        with factory() as db:
            assert db.get(Camera, camera_id).counts_sacks is True
        client.put(f"/api/cameras/{camera_id}", json={"counts_sacks": False})
        with factory() as db:
            assert db.get(Camera, camera_id).counts_sacks is False

    def test_a_name_change_does_not_disturb_the_counting_flag(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """Every field on this PATCH means "not part of this request" when omitted, and a
        camera silently stopping counting because somebody renamed it would show up only as
        a load with one tally where it used to have two."""
        _allow_probe(monkeypatch)
        area = _area(client)
        camera_id = client.post(
            "/api/cameras",
            json={
                "name": "Before",
                "area_id": area["id"],
                "stream_url": "rtsp://probe-ok/y",
                "counts_sacks": True,
            },
        ).json()["id"]
        client.put(f"/api/cameras/{camera_id}", json={"name": "After"})
        with factory() as db:
            row = db.get(Camera, camera_id)
            assert (row.name, row.counts_sacks) == ("After", True)

    def test_an_unknown_kind_is_refused(self, client: Any, monkeypatch: Any) -> None:
        _allow_probe(monkeypatch)
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "Nonsense",
                "area_id": area["id"],
                "stream_url": "rtsp://probe-ok/z",
                "kind": "CARRIER-PIGEON",
            },
        )
        assert response.status_code == 422


# ── POST /api/cameras/{id}/test ────────────────────────────────────────────


class TestProbingACameraNow:
    """SAC-68 · FS-106's resolver, driven through the endpoint.

    The probe itself belongs to `app/vision/sources.py` and is tested there; what is under
    test here is that the endpoint uses it, reports its words intact, and **stores what it
    learned** — the last of which is the only part a response payload cannot show.
    """

    @staticmethod
    def _phone(client: Any, factory: Any, area_id: int) -> int:
        """An IPWEBCAM camera row, written directly.

        Not through POST /api/cameras: that probes before it saves, and this class is about
        what a later probe does to an existing row.
        """
        with factory() as db:
            camera = Camera(
                name="Phone on the pillar",
                area_id=area_id,
                stream_url="192.168.1.42:8080",
                kind="IPWEBCAM",
                status="UNREACHABLE",
                counts_sacks=True,
                probe={"width": 1280, "height": 720, "ok": True, "note": "the ruler"},
            )
            db.add(camera)
            db.commit()
            return int(camera.id)

    def test_the_endpoint_stores_the_candidate_that_answered(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """The whole point of SAC-68: the app's endpoints differ between builds, so the URL
        that answered is what gets stored and later opened — not the address that was typed
        or the first guess in the list."""
        from app.vision import sources, stream

        first, second = IPWEBCAM_MJPEG_PATHS
        monkeypatch.setattr(
            sources,
            "inspect_endpoint",
            lambda url, **kwargs: sources.Attempt(url=url, ok=True, detail=f"{url} answered"),
        )

        def only_the_second(url: str, **kwargs: Any) -> dict[str, Any]:
            if url.endswith(second):
                return {"ok": True, "width": 1920, "height": 1080, "fps": None}
            return {"ok": False, "reason": "opened but produced no decodable frame"}

        monkeypatch.setattr(stream, "probe_mjpeg", only_the_second)

        area = _area(client)
        camera_id = self._phone(client, factory, area["id"])
        response = client.post(f"/api/cameras/{camera_id}/test")
        assert response.status_code == 200, response.text
        payload = response.json()

        with factory() as db:
            row = db.get(Camera, camera_id)
            assert row.stream_url == f"http://192.168.1.42:8080{second}", (
                "the endpoint that answered is what the worker will open"
            )
            assert row.status == "OK"
            assert row.probe["width"] == 1920, "the new ruler was stored"
        assert payload["ok"] is True
        assert payload["url"] == f"http://192.168.1.42:8080{second}"
        # Every candidate that was tried, including the one ruled out first.
        assert [attempt["url"] for attempt in payload["attempts"]] == [
            f"http://192.168.1.42:8080{first}",
            f"http://192.168.1.42:8080{second}",
        ]
        assert payload["fps"] is None, (
            "an MJPEG stream has no readable frame rate; 25.0 would be an invented figure"
        )

    def test_a_camera_that_cannot_be_reached_says_which_candidates_were_tried(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """`ops/usb-to-cloud.md` records "cannot reach the camera" with no detail as the
        message that wasted hours. A failed probe is a 200 with `ok: false`, because the
        request was correct and this is a finding about the camera."""
        from app.vision import sources

        monkeypatch.setattr(
            sources,
            "inspect_endpoint",
            lambda url, **kwargs: sources.Attempt(
                url=url,
                ok=False,
                failure=sources.NO_LISTENER,
                detail=f"nothing is listening on {url}",
            ),
        )
        area = _area(client)
        camera_id = self._phone(client, factory, area["id"])
        before = None
        with factory() as db:
            before = dict(db.get(Camera, camera_id).probe)

        payload = client.post(f"/api/cameras/{camera_id}/test").json()
        assert payload["ok"] is False
        assert payload["url"] is None, "a camera must never be left pointing at a guess"
        assert len(payload["attempts"]) == 3, "two MJPEG endpoints and the RTSP one"
        assert payload["detail"], "the sentence that names the fix"

        with factory() as db:
            row = db.get(Camera, camera_id)
            assert row.status == "UNREACHABLE"
            assert row.probe == before, (
                "the stored frame size every calibration is scaled against was not "
                "overwritten with a failure"
            )
            assert row.stream_url == "192.168.1.42:8080", "and the address was left alone"

    def test_an_rtsp_camera_is_probed_exactly_as_it_always_was(
        self, client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """Every camera that exists before this build is RTSP, so that path must be
        unchanged: one probe of the URL as typed, and nothing rewrites it."""
        seen: list[str] = []
        from app.vision import stream

        def watch(url: str, **kwargs: Any) -> dict[str, Any]:
            seen.append(url)
            return {"ok": True, "width": 1920, "height": 1080, "fps": 25.0}

        monkeypatch.setattr(stream, "probe_stream", watch)
        area = _area(client)
        with factory() as db:
            camera = Camera(
                name="CCTV",
                area_id=area["id"],
                stream_url="rtsp://user:pass@cam.example:554/Streaming/101",
                kind="RTSP",
                status="UNREACHABLE",
            )
            db.add(camera)
            db.commit()
            camera_id = int(camera.id)

        payload = client.post(f"/api/cameras/{camera_id}/test").json()
        assert seen == ["rtsp://user:pass@cam.example:554/Streaming/101"], (
            "the URL as typed, once, with its credentials intact"
        )
        assert payload["ok"] is True
        with factory() as db:
            row = db.get(Camera, camera_id)
            assert row.stream_url == "rtsp://user:pass@cam.example:554/Streaming/101"
            assert row.status == "OK"

    def test_probing_a_camera_that_does_not_exist_is_a_404(self, client: Any) -> None:
        assert client.post("/api/cameras/999999/test").status_code == 404


# ── The field that was wrong, named by every route that refuses ────────────


class TestTheKindThatWasWrongIsNamedByEveryRouteAndNotOnlyByTheHelper:
    """FS-106, through the routes. Three routes refuse a camera; all three must say it.

    **Driven through the HTTP endpoints on purpose, and that is the finding these tests
    exist for.** The advice itself is `wrong_kind_advice`, and it was covered by calling
    that function — so deleting the call from `_resolve_or_422` left the whole suite green
    at 1,953 passed, and `POST /api/cameras/{id}/test` shipped without the consult at all:
    it answered a CCTV URL stored under the phone option with *"clear Login and Password in
    the app and type the address on its own"*, advice about an address whose only fault was
    the dropdown beside it. A test that calls the helper proves the helper works; only a
    test that goes through the route proves the route asks it.

    The address below is the one that reaches this branch: `parse_endpoint` refuses
    credentials because IP Webcam cannot carry them on the stream, which is true of a phone
    and useless to an operator who has typed a CCTV URL under the wrong option.
    """

    CCTV_URL = "rtsp://cctv:s3cret@10.0.0.5:554/ch1"

    @staticmethod
    def _kind_advice() -> str:
        """The sentence the module produces, so these assert the routes' words are ITS."""
        from app.vision.sources import KIND_IPWEBCAM, wrong_kind_advice

        advice = wrong_kind_advice(
            KIND_IPWEBCAM,
            TestTheKindThatWasWrongIsNamedByEveryRouteAndNotOnlyByTheHelper.CCTV_URL,
        )
        assert advice is not None, "the module itself no longer gives this advice"
        return advice

    def test_create_names_the_dropdown_and_not_the_password(self, client: Any) -> None:
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "CCTV under the phone option",
                "area_id": area["id"],
                "stream_url": self.CCTV_URL,
                "kind": "IPWEBCAM",
            },
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == self._kind_advice()
        assert "clear Login and Password" not in response.text
        assert "s3cret" not in response.text, "a refusal must never echo a credential"

    def test_update_names_the_dropdown_and_not_the_password(
        self, client: Any, monkeypatch: Any
    ) -> None:
        _allow_probe(monkeypatch)
        area = _area(client)
        camera_id = client.post(
            "/api/cameras",
            json={"name": "Was CCTV", "area_id": area["id"], "stream_url": "rtsp://probe-ok/1"},
        ).json()["id"]

        response = client.put(
            f"/api/cameras/{camera_id}",
            json={"stream_url": self.CCTV_URL, "kind": "IPWEBCAM"},
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == self._kind_advice()
        assert "clear Login and Password" not in response.text

    def test_check_this_camera_now_names_the_dropdown_and_not_the_password(
        self, client: Any, factory: Any
    ) -> None:
        """The route the browser can actually reach: the kind selector on the camera page
        writes `kind` without re-probing, so a row like this one exists and **Check this
        camera now** is the next thing anybody presses."""
        area = _area(client)
        with factory() as db:
            camera = Camera(
                name="Phone that is really a CCTV camera",
                area_id=area["id"],
                stream_url=self.CCTV_URL,
                kind="IPWEBCAM",
                status="OK",
            )
            db.add(camera)
            db.commit()
            camera_id = int(camera.id)

        response = client.post(f"/api/cameras/{camera_id}/test")

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["ok"] is False
        assert payload["detail"] == self._kind_advice()
        assert "clear Login and Password" not in payload["detail"]
        assert "s3cret" not in response.text, "a refusal must never echo a credential"
        with factory() as db:
            assert db.get(Camera, camera_id).status == "UNREACHABLE"

    def test_a_mistyped_address_is_still_the_addresss_fault_through_the_route(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """The other half, and the defect the previous round introduced: a typo must not be
        answered "the address itself does not need changing".

        `rtsp:/…` — one slash short — is dialable as a phone at host `rtsp`, port 8080, so
        the version of this check that asked only "would the other kind take it?" told an
        operator who dropped a slash that their address was right and their dropdown wrong.
        """
        from app.vision import stream

        monkeypatch.setattr(
            stream,
            "probe_stream",
            lambda url, **kwargs: {"ok": False, "reason": "the stream could not be opened"},
        )
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "One slash short",
                "area_id": area["id"],
                "stream_url": "rtsp:/10.0.0.5:554/ch1",
                "kind": "RTSP",
            },
        )

        assert response.status_code == 422, response.text
        detail = response.json()["detail"]["detail"]
        assert "does not need changing" not in detail
        assert "Phone running the IP Webcam app" not in detail
        assert "Check the address as typed" in detail


# ── Deleting a camera that has counted ─────────────────────────────────────


def test_a_camera_that_has_counted_is_still_removable_and_keeps_its_history(
    client: Any, factory: Any, monkeypatch: Any
) -> None:
    """SAC-124. A camera that HAS counted is removable, and removing it keeps its history.

    This used to be refused with a 409 (before that, a 500 foreign-key violation). The owner
    chose that any camera is removable and its count history stays: the camera row goes, but
    its `count_events` (the evidence a disputed count is re-derived from) and its
    `session_camera_counts` tally survive, keeping their `camera_id`. The camera_id is kept,
    not nulled, so the FS-304 dedup UNIQUE cannot collide. The load's count is untouched.
    """
    _allow_probe(monkeypatch)
    area = _area(client)
    camera_id = client.post(
        "/api/cameras",
        json={
            "name": "Wrong pillar",
            "area_id": area["id"],
            "stream_url": "rtsp://probe-ok/gone",
            "counts_sacks": True,
            "is_primary": True,
        },
    ).json()["id"]
    load_id = client.post(f"/api/areas/{area['id']}/loads", json={}).json()["id"]

    from datetime import UTC, datetime

    from app.services.events import EventCommitter, EventDraft

    class _Publisher:
        def publish(self, channel: str, message: bytes | str) -> object:
            return 1

    committer = EventCommitter(factory, _Publisher())
    for track in range(3):
        committer.commit(
            EventDraft(
                session_id=load_id,
                camera_id=camera_id,
                track_id=track,
                vehicle_label="Vehicle 1",
                type="LOAD",
                ts=datetime.now(UTC),
                confidence=0.9,
            )
        )
    with factory() as db:
        assert (
            db.execute(
                select(sa.func.count(SessionCameraCount.id)).where(
                    SessionCameraCount.camera_id == camera_id
                )
            ).scalar_one()
            == 1
        ), "the camera really did leave a tally"

    assert client.delete(f"/api/cameras/{camera_id}").status_code == 204

    with factory() as db:
        assert db.get(Camera, camera_id) is None, "the camera is gone"
        # The count records survive, still carrying this camera_id.
        assert (
            db.execute(
                select(sa.func.count())
                .select_from(CountEvent)
                .where(CountEvent.camera_id == camera_id)
            ).scalar_one()
            == 3
        ), "the audit events survive"
        assert (
            db.execute(
                select(SessionCameraCount.net_count).where(
                    SessionCameraCount.camera_id == camera_id
                )
            ).scalar_one()
            == 3
        ), "the per-camera tally survives"
        assert int(db.get(SessionRow, load_id).net_count) == 3
    # The load still reports its count, and still says which camera counted it — by number now.
    detail = client.get(f"/api/sessions/{load_id}").json()
    assert detail["final_count"] == 3
    tally = next(row for row in detail["per_camera"] if row["camera_id"] == camera_id)
    assert tally["camera_name"] == f"Camera {camera_id}"


def test_a_camera_with_a_tally_but_no_events_is_removable_and_keeps_the_tally(
    client: Any, factory: Any, monkeypatch: Any
) -> None:
    """SAC-43's cases — a wrong URL, a phone that moved — stay removable, and SAC-124 keeps
    whatever they counted.

    The tally here is written directly with no matching count events. Before SAC-124 the
    endpoint DELETED the tally along with the camera; now it survives, keeping its camera_id,
    and the load still reports the figure it drove — read back as "Camera <id>" once the name
    is gone.
    """
    _allow_probe(monkeypatch)
    area = _area(client)
    camera_id = client.post(
        "/api/cameras",
        json={
            "name": "Never worked",
            "area_id": area["id"],
            "stream_url": "rtsp://probe-ok/never",
            "counts_sacks": True,
            "is_primary": True,
        },
    ).json()["id"]
    load_id = client.post(f"/api/areas/{area['id']}/loads", json={}).json()["id"]
    with factory() as db:
        db.add(
            SessionCameraCount(
                session_id=load_id, camera_id=camera_id, loaded_count=4, removed_count=0
            )
        )
        db.commit()

    assert client.delete(f"/api/cameras/{camera_id}").status_code == 204
    with factory() as db:
        assert db.get(Camera, camera_id) is None
        assert (
            db.execute(
                select(sa.func.count(SessionCameraCount.id)).where(
                    SessionCameraCount.session_id == load_id
                )
            ).scalar_one()
            == 1
        ), "the tally survives the camera"
    # The load still reports the tally's figure, now attributed to "Camera <id>".
    detail = client.get(f"/api/sessions/{load_id}").json()
    assert detail["final_count"] == 4
    assert detail["per_camera"][0]["camera_name"] == f"Camera {camera_id}"


# ── SAC-68 AC5: the timeouts the endpoints actually use ────────────────────


#: The worst case an operator waits for is one probe per candidate, and there are three.
#: These ceilings are literals rather than the module's own constants: asserting
#: `CONNECT_TIMEOUT_S == CONNECT_TIMEOUT_S` is what let a mutation to 600 s leave the whole
#: camera suite green, because every existing hang test passes an explicit timeout and so
#: proves the mechanism while never touching the shipped default. `create_camera`,
#: `update_camera` and `POST /api/cameras/{id}/test` all use the default.
MAX_CONNECT_TIMEOUT_S = 5.0
MAX_DECODE_TIMEOUT_S = 10.0
MAX_IPWEBCAM_CANDIDATES = 3


def test_the_shipped_probe_timeouts_are_bounded() -> None:
    """The defaults, not a mechanism driven by an argument no endpoint passes."""
    from app.vision import sources

    assert 0 < sources.CONNECT_TIMEOUT_S <= MAX_CONNECT_TIMEOUT_S
    assert 0 < sources.DECODE_TIMEOUT_S <= MAX_DECODE_TIMEOUT_S
    assert len(sources.candidate_urls(sources.KIND_IPWEBCAM, "10.0.0.1")) == (
        MAX_IPWEBCAM_CANDIDATES
    ), "the worst-case wait is one probe per candidate, so the count is part of the bound"


def test_a_sleeping_phone_is_given_up_on_while_the_operator_is_still_watching(
    client: Any, factory: Any
) -> None:
    """A phone asleep or switched off accepts nothing and answers nothing.

    Driven through `POST /api/cameras/{id}/test` with **no timeout argument**, against a
    real socket that completes the handshake and then never speaks — which is what a
    sleeping phone looks like and what no existing test covers, because they all pass an
    explicit timeout and never exercise the value that ships.

    The bound is derived from the literal ceilings above, so a default raised past them
    fails `test_the_shipped_probe_timeouts_are_bounded` first — a cheap decisive assertion
    ahead of an expensive behavioural one, rather than a test that would sit for half an
    hour proving the same thing.
    """
    import socket
    import time

    from app.vision import sources

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    # A backlog and no `accept()`: the kernel completes the handshake, so the probe gets a
    # connected socket and then waits for bytes that never come. A closed port would test
    # connection-refused instead, which is the fast case and already covered.
    listener.listen(MAX_IPWEBCAM_CANDIDATES + 2)
    port = listener.getsockname()[1]
    try:
        area = _area(client)
        with factory() as db:
            camera = Camera(
                name="Phone asleep",
                area_id=area["id"],
                stream_url=f"127.0.0.1:{port}",
                kind="IPWEBCAM",
                status="OK",
            )
            db.add(camera)
            db.commit()
            camera_id = int(camera.id)

        started = time.monotonic()
        payload = client.post(f"/api/cameras/{camera_id}/test").json()
        elapsed = time.monotonic() - started
    finally:
        listener.close()

    assert payload["ok"] is False
    assert payload["url"] is None
    assert len(payload["attempts"]) == MAX_IPWEBCAM_CANDIDATES
    assert all(attempt["ok"] is False for attempt in payload["attempts"])
    assert payload["attempts"][0]["failure"] == sources.TIMED_OUT, (
        "a socket that accepts and says nothing is a timeout, not a refusal"
    )
    # Both directions. The upper bound is the operator's patience; the lower one proves the
    # default was really applied rather than a zero that would fail instantly and look like
    # a bounded wait.
    assert elapsed <= MAX_IPWEBCAM_CANDIDATES * MAX_CONNECT_TIMEOUT_S + 5.0
    assert elapsed >= sources.CONNECT_TIMEOUT_S

    with factory() as db:
        assert db.get(Camera, camera_id).status == "UNREACHABLE"


class TestNoCredentialReachesAnHttpResponse:
    """The 422 body, not just the sentence inside it.

    `redacted()` was introduced for the message and the log line and missed the one place
    a machine reads: `Attempt.as_dict()["url"]`, which `create_camera` serialises into
    `detail.attempts`. Measured on the deployed API — the sentence read
    `rtsp://…@10.0.0.5:554/ch1` while `attempts[0].url` two keys later read
    `rtsp://cctv:s3cret@10.0.0.5:554/ch1`.

    So these assert on the **whole serialised body**, not on any field of it. A test that
    picks a field to check is a test that can miss the field nobody thought of — which is
    exactly what happened, and the previous test class checked `failure_detail()` and
    `redacted()` in isolation while the endpoint leaked.

    RTSP is the case that matters: a CCTV URL legitimately carries `user:pass@`, so these
    are the addresses the product is built to accept.
    """

    def test_an_rtsp_credential_never_reaches_the_response_body(self, client: Any) -> None:
        area_id = client.post("/api/areas", json={"name": f"C {uuid4().hex[:6]}"}).json()["id"]
        response = client.post(
            "/api/cameras",
            json={
                "name": "Gate CCTV",
                "area_id": area_id,
                "kind": "RTSP",
                "stream_url": "rtsp://cctv:s3cret@10.0.0.5:554/ch1",
            },
        )
        assert response.status_code == 422
        body = response.text
        assert "s3cret" not in body, "the password reached the response body"
        assert "cctv" not in body, "the account name reached the response body"
        # The host, port and path must survive, or the operator cannot tell which of
        # several cameras was refused.
        assert "10.0.0.5:554/ch1" in body

    @pytest.mark.parametrize("kind", ["RTSP", "IPWEBCAM"])
    def test_a_port_typo_beside_a_password_does_not_publish_the_password(
        self, client: Any, kind: str
    ) -> None:
        """SAC-96's fifth surface, through the route that shows it.

        Measured on the API before this fix, `POST /api/cameras` with
        `rtsp://admin:s3cretpw@10.0.0.5:abc/ch1` answered 422 with that string verbatim,
        password included. The path is `unusable_address_detail`'s `str(exc)` fallback:
        `wrong_kind_advice` returns `None` for an unusable port, because an unusable port is
        unusable for *every* kind, so no wrong-kind sentence is available to displace it.

        Both kinds, because the fallback is reached from both and the chokepoint is shared.

        Asserted on the absence of `s3cretpw` — the secret itself — and deliberately not on
        the presence of any marker. "Contains an ellipsis" is satisfied by a body that
        contains the ellipsis *and* the password; only the secret's absence is the property
        anybody cares about.
        """
        area_id = client.post("/api/areas", json={"name": f"C {uuid4().hex[:6]}"}).json()["id"]
        response = client.post(
            "/api/cameras",
            json={
                "name": "Bad port",
                "area_id": area_id,
                "kind": kind,
                "stream_url": "rtsp://admin:s3cretpw@10.0.0.5:abc/ch1",
            },
        )

        assert response.status_code == 422
        body = response.text
        assert "s3cretpw" not in body, f"the password reached the response body: {body}"
        assert "admin" not in body, "the account name reached the response body"
        # And it is still a usable refusal: which address, and what is wrong with it.
        assert "10.0.0.5" in body
        assert "port" in body

    def test_the_chokepoint_redacts_a_credential_it_is_handed_by_any_future_raise(
        self,
    ) -> None:
        """The layer the route test above cannot kill on its own, tested where it lives.

        Mutating `unusable_address_detail`'s fallback back to a bare `str(exc)` **survived
        the whole suite**: `parse_endpoint` no longer echoes the address, so with that fix
        in place there is no input left that reaches the fallback dirty. Two layers, one
        test between them — which means the outer layer was decoration, and a reviewer
        would have been right to say so.

        `AddressError` is raised in more than one place in `sources.py`, and nothing stops
        the next one being written without a `redacted()`. So the chokepoint's own contract
        is asserted directly, with an exception carrying a raw credential: whatever it is
        handed, what it returns does not contain the password. Removing either layer now
        fails a test.
        """
        from app.api.routers.system import unusable_address_detail
        from app.vision.sources import AddressError

        leaky = AddressError(
            "'rtsp://admin:s3cretpw@10.0.0.5:abc/ch1' does not have a usable port: nope"
        )

        detail = unusable_address_detail(
            "IPWEBCAM", "rtsp://admin:s3cretpw@10.0.0.5:abc/ch1", leaky
        )

        assert "s3cretpw" not in detail, f"the chokepoint passed a credential through: {detail}"
        assert "admin" not in detail

    def test_the_same_holds_for_an_ip_webcam_probe(self, client: Any) -> None:
        area_id = client.post("/api/areas", json={"name": f"C {uuid4().hex[:6]}"}).json()["id"]
        response = client.post(
            "/api/cameras",
            json={
                "name": "Phone",
                "area_id": area_id,
                "kind": "IPWEBCAM",
                "stream_url": "http://admin:hunter2@192.0.2.77:8080",
            },
        )
        assert response.status_code == 422
        body = response.text
        assert "hunter2" not in body
        assert "192.0.2.77:8080" in body

    def test_a_credential_free_address_is_reported_in_full(self, client: Any) -> None:
        """The redaction must be a no-op where there is nothing to hide.

        Without this, "no credential in the body" could be satisfied by dropping the
        address altogether, which would take the diagnosis with it.
        """
        area_id = client.post("/api/areas", json={"name": f"C {uuid4().hex[:6]}"}).json()["id"]
        response = client.post(
            "/api/cameras",
            json={
                "name": "Gate CCTV",
                "area_id": area_id,
                "kind": "RTSP",
                "stream_url": "rtsp://10.0.0.5:554/ch1",
            },
        )
        assert response.status_code == 422
        assert "rtsp://10.0.0.5:554/ch1" in response.text


class TestTheDiagnosisReachesTheResponseBody:
    """SAC-81 · FS-106. The classification is worth nothing if the route drops it.

    `create_camera` answers a refused camera with a headline in `detail.error` — "the stream
    could not be opened", true of every failure — and the sentence that says *which* failure
    it was in `detail.detail`. This asserts the second one is really there and really says
    which, because the whole ticket is the difference between the two.

    The decoder is stubbed and the classifier is not: what is under test is the seam between
    the route, the resolver and a real socket, and the socket is the half that was being
    thrown away. `192.0.2.99` is RFC 5737 documentation space, so nothing routes it — which
    is the mill owner's own case, a correct address with no route to it from this server.
    """

    def test_an_unreachable_camera_is_told_it_is_unreachable_and_where_to_read_about_it(
        self, client: Any, monkeypatch: Any
    ) -> None:
        from app.vision import sources

        # Fails the way the deployed decoder failed, and instantly: the 8 s it really spends
        # proves nothing this test is about and the classifier's own 3 s is the part that is
        # new. Patched on the module, which is where `resolve_source` looks it up.
        monkeypatch.setattr(
            sources,
            "decode_endpoint",
            lambda url, **_: {"ok": False, "reason": "the stream could not be opened"},
        )
        area_id = client.post("/api/areas", json={"name": f"C {uuid4().hex[:6]}"}).json()["id"]
        response = client.post(
            "/api/cameras",
            json={
                "name": "Gate CCTV",
                "area_id": area_id,
                "kind": "RTSP",
                "stream_url": "rtsp://admin:s3cret@192.0.2.99:554/ch1",
            },
        )

        assert response.status_code == 422
        detail = response.json()["detail"]
        # The headline stays — clients read that key — and the sentence beside it is the one
        # that is worth reading.
        assert detail["error"] == "the stream could not be opened"
        assert "cannot reach that address" in detail["detail"]
        assert sources.PUSH_ROUTE_DOC in detail["detail"]
        assert detail["attempts"][0]["failure"] == sources.UNREACHABLE
        # Still nothing about the password, on the whole body rather than one field of it.
        assert "s3cret" not in response.text
        assert "192.0.2.99:554" in detail["detail"]

    def test_a_camera_row_is_not_created_for_an_unreachable_address(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """The diagnosis is a better refusal, not a weaker one: a camera that cannot be
        opened must still not become a row that silently never produces frames."""
        from app.vision import sources

        monkeypatch.setattr(
            sources,
            "decode_endpoint",
            lambda url, **_: {"ok": False, "reason": "the stream could not be opened"},
        )
        area_id = client.post("/api/areas", json={"name": f"C {uuid4().hex[:6]}"}).json()["id"]
        before = len(client.get("/api/cameras").json())
        client.post(
            "/api/cameras",
            json={
                "name": "Gate CCTV",
                "area_id": area_id,
                "kind": "RTSP",
                "stream_url": "rtsp://192.0.2.99:554/ch1",
            },
        )
        assert len(client.get("/api/cameras").json()) == before


class TestNoCameraPasswordReachesAResponse:
    """SAC-96. A CCTV camera's RTSP URL legitimately carries `user:pass@`, and the camera
    endpoints were handing it back verbatim.

    That is the shape `ops/find-camera.*` prints and `ops/first-camera.md` tells an operator
    to paste, so it is the shape most rows hold. R-06 records that this stack has no
    authentication of its own, and the pilot answers port 80 to the internet — so every
    camera's password was readable by anyone who reached the dashboard, without logging in,
    because there is no logging in.

    **These assert on the PAYLOAD, not that a helper was called.** The ticket names the
    reason: this project's recurring defect is a check that inspects a description of the
    thing instead of the thing. A test that asserts `redacted()` is invoked passes just as
    happily when its result is thrown away.

    The row is inserted directly rather than through `POST /api/cameras`, because that route
    probes the address and a documentation-range host cannot answer. What is under test is
    the response, not the creation.
    """

    URL = "rtsp://admin:s3cretpw@192.0.2.50:554/video/live?channel=1"
    PASSWORD = "s3cretpw"

    def _camera(self, factory: Any, area_id: int, url: str | None = None) -> int:
        with factory() as db:
            row = Camera(
                name="Gate CCTV",
                area_id=area_id,
                stream_url=url if url is not None else self.URL,
                kind="RTSP",
                is_primary=True,
                counts_sacks=True,
                status="OK",
                below_floor=False,
                recording_policy="ALWAYS",
                recording_retention_days=7,
            )
            db.add(row)
            db.commit()
            return int(row.id)

    def test_the_camera_list_does_not_publish_the_password(self, client: Any, factory: Any) -> None:
        area = _area(client)
        self._camera(factory, area["id"])
        response = client.get("/api/cameras")
        assert response.status_code == 200, response.text
        assert self.PASSWORD not in response.text, "the password reached the response body"
        assert "admin" not in response.text, "the account name reached the response body"

    def _from_list(self, client: Any, camera_id: int) -> dict[str, Any]:
        """The list is the only read route for a camera — there is no GET /api/cameras/{id},
        which is why every assertion here goes through the list the browser actually calls."""
        rows = client.get("/api/cameras").json()
        return next(row for row in rows if row["id"] == camera_id)

    def test_the_host_port_and_path_survive_so_an_operator_can_tell_which_camera(
        self, client: Any, factory: Any
    ) -> None:
        """Redacting the whole field would be safer and useless. An operator diagnosing one
        of four cameras has to see WHICH address this row holds; taking that away pushes
        them to the database to answer a question the page used to answer."""
        area = _area(client)
        camera_id = self._camera(factory, area["id"])
        body = self._from_list(client, camera_id)
        assert "192.0.2.50:554/video/live" in body["stream_url"], body["stream_url"]

    def test_a_url_with_no_credential_is_returned_unchanged(
        self, client: Any, factory: Any
    ) -> None:
        """Most phone rows have no userinfo. If redaction mangled those, the field would be
        wrong on every camera that was never at risk."""
        plain = "rtsp://192.0.2.51:554/ch1"
        area = _area(client)
        camera_id = self._camera(factory, area["id"], url=plain)
        assert self._from_list(client, camera_id)["stream_url"] == plain

    @pytest.mark.parametrize(
        "password",
        [
            "Mill@North",  # a RAW `@`: userinfo ends at the LAST one, so a substring
            #                removal keyed on the first leaves half the password printed
            "pa/ss",  # `/`, `?` and `#` END THE NETLOC, so `urlsplit` reports NO
            "pa?ss",  # userinfo at all and a helper keying on `parsed.password`
            "pa#ss",  # returns the string untouched. This was a live leak, measured
            #           out of GET /api/cameras, a 422 body and a structlog line.
            "s3:cret",  # a `:` inside the password
            "päss",  # non-ASCII
        ],
    )
    def test_no_shape_of_password_survives(self, client: Any, factory: Any, password: str) -> None:
        """The shapes that defeat a naive redaction, each one measured rather than reasoned.

        The `/`, `?` and `#` rows are a REGRESSION TEST FOR A LEAK THAT SHIPPED on this
        branch and was caught by review. RFC 3986 says to percent-encode those in a
        password; operators do not always, and this product accepts what they type. An
        earlier version of this test used `Mill%40North` — a percent-encoded `@`, which is
        an ordinary character to `urlsplit` and therefore proves nothing.
        """
        area = _area(client)
        camera_id = self._camera(
            factory, area["id"], url=f"rtsp://admin:{password}@192.0.2.52:554/ch1"
        )
        url = self._from_list(client, camera_id)["stream_url"]
        assert password not in url, f"{password!r} survived redaction: {url!r}"
        assert "admin" not in url, url
        assert "192.0.2.52:554/ch1" in url, url

    def test_a_redacted_address_is_refused_on_the_way_back_in(self, client: Any) -> None:
        """The loop SAC-96's own fix opened, closed.

        The page now shows `rtsp://…@host:554/ch1` and the guide says that is safe to paste
        into a ticket. That string is a PARSEABLE URL — the marker reads as a username — so
        pasting it into the address box would store an address with no password in it, and
        against a camera not enforcing authentication the probe would succeed and the row
        would be saved. Refused with a sentence that says why.
        """
        area = _area(client)
        response = client.post(
            "/api/cameras",
            json={
                "name": "Pasted back",
                "area_id": area["id"],
                "kind": "RTSP",
                "stream_url": "rtsp://\u2026@192.0.2.53:554/ch1",
            },
        )
        assert response.status_code == 422, response.text
        assert "password taken out" in response.text, response.text

    def test_the_stored_row_keeps_the_credential_because_the_worker_opens_it(
        self, client: Any, factory: Any
    ) -> None:
        """The fix must not reach the database. A worker opens `row.stream_url`, so a
        redaction that persisted would stop every camera from streaming — which is the way
        this change could break the product rather than protect it."""
        area = _area(client)
        camera_id = self._camera(factory, area["id"])
        client.get("/api/cameras")
        with factory() as db:
            row = db.get(Camera, camera_id)
            assert row is not None
            assert row.stream_url == self.URL

    def test_only_the_one_funnel_builds_a_camera_response(self) -> None:
        """The invariant that keeps this fixed, rather than fixed once.

        `_camera_row_out` — NOT `_camera_out`, which an earlier version of this docstring
        said and which is a different function — is where the credential comes out. Four
        endpoints once built the response directly and shipped an empty `banners` as a
        result; the same bypass now leaks a password, so it is worth a rule rather than a
        comment. This is a SOURCE-TEXT rule and not a payload test, and it is listed as
        such: deleting the redaction line leaves it green, which is what the six payload
        cases above are for.
        """
        source = (
            Path(__file__).resolve().parents[1] / "app" / "api" / "routers" / "system.py"
        ).read_text(encoding="utf-8")
        # Three spellings, because review defeated the first version with two of them:
        # `CameraOut(**row)` and `CameraOut.model_construct(...)` both build one without
        # going anywhere near `model_validate`.
        # `\b` so `PerCameraOut(` does not count as a `CameraOut(` — it lives in
        # sessions.py today, but a false failure here would be blamed on the wrong thing.
        forms = (
            r"\bCameraOut\.model_validate",
            r"\bCameraOut\.model_construct",
            r"\bCameraOut\(",
        )
        sites = [
            (lineno, form)
            for lineno, line in enumerate(source.splitlines(), 1)
            for form in forms
            if re.search(form, line) and not line.strip().startswith("#")
        ]
        assert len(sites) == 1, (
            f"a CameraOut is built at {sites}; it must be built only inside "
            "`_camera_row_out`, which is where SAC-96's redaction is applied. A second "
            "construction site returns a camera with the password in it."
        )
        assert sites[0][1] == r"\bCameraOut\.model_validate", sites
