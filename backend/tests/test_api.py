"""API contract tests — TDD §6.

The assertions that matter most here are not "does it return 200". They are:

* a correction NEVER changes the AI's own counts (BR-23) — the whole audit trail
  rests on that;
* an oversized upload is refused by bytes actually received, not by a header a
  client controls;
* a malformed calibration is refused rather than stored, because a stored one turns
  the camera into a silent zero-counter;
* health reports the model's validation state, since that is what the dashboard's
  bring-up banner is driven by;
* media is reachable by id only, and evidence for an alert cannot be deleted.
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.models import (
    Alert,
    Camera,
    Correction,
    CountEvent,
    LoadingArea,
    MediaAsset,
    SessionRow,
    Upload,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def client(engine: sa.engine.Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from app.api import deps
    from app.api.main import create_app
    from app.core.db import make_session_factory

    media = tmp_path / "media"
    media.mkdir()
    # Settings is frozen on purpose (a config that can be mutated at runtime is a
    # config nobody can reason about), so the test builds a modified copy.
    base = deps.load_settings()
    # `autoregister` off: the API now registers the shipped detector at startup when
    # nothing is active (SAC-34), which would make "no active model" untestable —
    # constructing the app would itself create one. Tests that want the registration
    # behaviour exercise `ensure_registered` directly, in test_model_bootstrap.py.
    settings = base.model_copy(
        update={
            "media_root": str(media),
            "model": base.model.model_copy(update={"autoregister": False}),
        }
    )
    factory = make_session_factory(engine)
    # The engine is module-scoped, and `model_versions` is the one table whose rows
    # change what OTHER endpoints answer: an active model switches `bring_up_model`
    # everywhere. Sessions and cameras are namespaced per test by unique names, but
    # the active model is global by definition, so it is cleared per test rather
    # than leaking a validated model into a test that expects none.
    with factory() as db:
        db.execute(sa.text("DELETE FROM model_versions"))
        db.commit()
    deps.get_settings.cache_clear()
    deps._session_factory.cache_clear()  # noqa: SLF001
    # The override must be keyed on the ORIGINAL function object: `Depends(...)` in
    # the routers captured it at import time, so keying on a monkeypatched
    # replacement silently overrides nothing and the tests run against real config.
    original_get_settings = deps.get_settings
    monkeypatch.setattr(deps, "_session_factory", lambda: factory)
    monkeypatch.setattr(deps, "get_settings", lambda: settings)
    app = create_app()
    app.dependency_overrides[original_get_settings] = lambda: settings
    with TestClient(app) as test_client:
        test_client.factory = factory  # type: ignore[attr-defined]
        test_client.media = media  # type: ignore[attr-defined]
        yield test_client


@pytest.fixture()
def area_id(client: Any) -> int:
    """An area, created through the API so the row is exactly what the app makes."""
    return int(client.post("/api/areas", json={"name": f"Bay {uuid4().hex[:6]}"}).json()["id"])


@pytest.fixture()
def camera_id(client: Any, area_id: int) -> int:
    """A camera row, inserted directly.

    Not through POST /api/cameras: that endpoint probes the stream before writing, and
    these tests are about the category columns rather than about ffmpeg.
    """
    with client.factory() as db:
        camera = Camera(
            name=f"Cam {uuid4().hex[:6]}",
            area_id=area_id,
            stream_url="file://fixture",
            is_primary=True,
            status="OK",
        )
        db.add(camera)
        db.commit()
        return int(camera.id)


def make_session(factory: Any, *, loaded: int = 10, removed: int = 1) -> tuple[int, int, int]:
    with factory() as db:
        area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"Cam {uuid4().hex[:6]}",
            area_id=area.id,
            stream_url="rtsp://fixture/1",
            is_primary=True,
            status="OK",
        )
        db.add(camera)
        db.flush()
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 3",
            status="COMPLETED",
            loaded_count=loaded,
            removed_count=removed,
            started_at=datetime(2026, 8, 14, 9, 0, tzinfo=UTC),
            finalized_at=datetime(2026, 8, 14, 9, 30, tzinfo=UTC),
            notes=[{"kind": "BLIND_WINDOW", "message": "unwatched for 12 s", "at": "2026-08-14"}],
        )
        db.add(row)
        db.flush()
        db.add(
            CountEvent(
                session_id=row.id,
                camera_id=camera.id,
                track_id=7,
                vehicle_label="Vehicle 3",
                type="LOAD",
                ts=datetime(2026, 8, 14, 9, 5, tzinfo=UTC),
                confidence=0.91,
            )
        )
        db.add(
            Alert(
                session_id=row.id,
                camera_id=camera.id,
                code="UNCERTAIN_CROSSING",
                severity="orange",
                message="ambiguous crossing",
                started_at=datetime(2026, 8, 14, 9, 6, tzinfo=UTC),
            )
        )
        db.commit()
        return area.id, camera.id, row.id


class TestEventVideoTimestamps:
    """FS-805/FS-806 — an uploaded event's position in its own footage.

    The pipeline has always written `extra.video_ts`. It had no field on the wire, so
    it never left the database, and `ts` — the wall-clock moment the *worker*
    processed the frame — was the only time the UI could show. On a recording of
    yesterday's 16:00 load that is whenever somebody pressed Upload: useless for
    finding the moment, and it made FS-806's "jump to event" impossible to build
    because there was no time to seek to.
    """

    def _event(self, factory: Any, session_id: int, camera_id: int, extra: Any) -> None:
        with factory() as db:
            db.add(
                CountEvent(
                    session_id=session_id,
                    camera_id=camera_id,
                    track_id=42,
                    vehicle_label="Vehicle 1",
                    type="LOAD",
                    ts=datetime(2026, 8, 14, 9, 7, tzinfo=UTC),
                    confidence=0.9,
                    extra=extra,
                )
            )
            db.commit()

    def _events(self, client: Any, session_id: int) -> list[dict]:
        return client.get(f"/api/sessions/{session_id}").json()["events"]

    def test_the_stored_video_position_reaches_the_client(self, client: Any) -> None:
        _, camera_id, session_id = make_session(client.factory)
        self._event(client.factory, session_id, camera_id, {"video_ts": 34.5})
        mine = next(e for e in self._events(client, session_id) if e["track_id"] == 42)
        assert mine["video_ts"] == pytest.approx(34.5)

    def test_a_live_event_reports_no_video_position(self, client: Any) -> None:
        """`ts` is the real world there, and inventing a video offset for a stream
        with no beginning would be a number pointing at nothing."""
        _, camera_id, session_id = make_session(client.factory)
        self._event(client.factory, session_id, camera_id, None)
        mine = next(e for e in self._events(client, session_id) if e["track_id"] == 42)
        assert mine["video_ts"] is None

    def test_the_rest_of_extra_stays_internal(self, client: Any) -> None:
        """`extra` is a free-form pipeline bag, not an API contract. Publishing it
        wholesale would put every key the pipeline ever adds on the wire."""
        _, camera_id, session_id = make_session(client.factory)
        self._event(client.factory, session_id, camera_id, {"video_ts": 8.0, "vehicle_key": "bed"})
        mine = next(e for e in self._events(client, session_id) if e["track_id"] == 42)
        assert mine["video_ts"] == pytest.approx(8.0)
        assert "extra" not in mine
        assert "vehicle_key" not in mine

    @pytest.mark.parametrize("bad", [{"video_ts": "soon"}, {"video_ts": None}, {"video_ts": True}])
    def test_a_nonsense_value_does_not_break_the_session_page(self, client: Any, bad: dict) -> None:
        """`extra` is JSONB — a hand-edited row can hold anything, and one bad event
        must not 500 the page an operator opens to check a disputed count.

        `True` is in the list because `isinstance(True, int)` is True in Python, and a
        boolean rendered as a 1-second offset would be a plausible-looking lie."""
        _, camera_id, session_id = make_session(client.factory)
        self._event(client.factory, session_id, camera_id, bad)
        response = client.get(f"/api/sessions/{session_id}")
        assert response.status_code == 200
        mine = next(e for e in response.json()["events"] if e["track_id"] == 42)
        assert mine["video_ts"] is None


class TestSessions:
    def test_history_returns_the_session_with_its_alert_badge(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)
        body = client.get("/api/sessions").json()
        row = next(item for item in body["items"] if item["id"] == session_id)
        assert row["net_count"] == 9
        assert row["alert_count"] == 1
        assert row["unreviewed_alert_count"] == 1
        assert body["page"]["total"] >= 1

    def test_every_documented_filter_is_accepted(self, client: Any) -> None:
        area_id, _, _ = make_session(client.factory)
        response = client.get(
            "/api/sessions",
            params={
                "type": "LIVE",
                "status": "COMPLETED",
                "area_id": area_id,
                "vehicle": "Vehicle",
                "date_from": "2026-01-01T00:00:00Z",
                "date_to": "2027-01-01T00:00:00Z",
                "count_min": 0,
                "count_max": 1000,
                "has_alerts": True,
                "page": 1,
            },
        )
        assert response.status_code == 200
        assert response.json()["items"], "the seeded session must match its own filters"

    def test_has_alerts_false_excludes_a_flagged_session(self, client: Any) -> None:
        _, _, flagged = make_session(client.factory)
        ids = [
            row["id"]
            for row in client.get("/api/sessions", params={"has_alerts": False}).json()["items"]
        ]
        assert flagged not in ids

    def test_a_comma_separated_status_matches_either_value(self, client: Any) -> None:
        """The Live screen asks for ACTIVE,DEPARTING in one request.

        An equality test against that string matches nothing, and an empty page on
        the Live screen reads as "no vehicle is being loaded" — the exact wrong
        conclusion while a truck is under the chute.
        """
        _, _, completed = make_session(client.factory)
        with client.factory() as db:
            db.get(SessionRow, completed).status = "DEPARTING"
            db.commit()
        ids = [
            row["id"]
            for row in client.get("/api/sessions", params={"status": "ACTIVE,DEPARTING"}).json()[
                "items"
            ]
        ]
        assert completed in ids

    def test_exact_count_filter_matches_the_corrected_figure(self, client: Any) -> None:
        """FS-706 "exact" searches the number an operator would quote.

        Once a session is corrected, the corrected net is the figure on the docket.
        Matching only `net_count` would answer "no sessions" for a count the
        operator is holding in their hand.
        """
        _, _, session_id = make_session(client.factory, loaded=10, removed=1)  # net 9
        assert (
            client.post(
                f"/api/sessions/{session_id}/corrections", json={"corrected_net": 12}
            ).status_code
            == 201
        )

        by_corrected = client.get("/api/sessions", params={"count": 12}).json()["items"]
        assert session_id in [row["id"] for row in by_corrected]
        by_original = client.get("/api/sessions", params={"count": 9}).json()["items"]
        assert session_id not in [row["id"] for row in by_original]

    def test_exact_count_filter_uses_net_when_uncorrected(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory, loaded=10, removed=1)
        ids = [
            row["id"] for row in client.get("/api/sessions", params={"count": 9}).json()["items"]
        ]
        assert session_id in ids

    def test_the_range_filter_measures_the_same_figure_as_the_exact_one(self, client: Any) -> None:
        """FS-706's "exact or range" is one filter, so it must mean one number.

        The earlier version compared `count` against the corrected figure and
        `count_min`/`count_max` against the raw net. A corrected session then
        appeared under "count = 12" and vanished under "12 to 12" — two answers to
        the same question from adjacent boxes in one filter bar, with nothing to
        tell the operator which one to believe.
        """
        _, _, session_id = make_session(client.factory, loaded=10, removed=1)  # net 9
        assert (
            client.post(
                f"/api/sessions/{session_id}/corrections", json={"corrected_net": 12}
            ).status_code
            == 201
        )

        def ids(**params: int) -> list[int]:
            return [row["id"] for row in client.get("/api/sessions", params=params).json()["items"]]

        # The band around the corrected figure finds it; the band around the AI's
        # own net does not — exactly as the exact filter behaves.
        assert session_id in ids(count_min=12, count_max=12)
        assert session_id in ids(count_min=10)
        assert session_id not in ids(count_min=9, count_max=9)
        assert session_id not in ids(count_max=11)

    def test_the_history_list_flags_a_session_with_an_unverified_gap(self, client: Any) -> None:
        """FS-1103/BR-19 on the LIST payload, not just the detail one.

        An operator scanning a day of loads will not open each row to find out which
        counts are incomplete. With the flag only on the detail response, a session
        that went unwatched for part of its load rendered identically to a clean
        one, and "9" read as verified when nothing had verified it.
        """
        from app.models import Gap

        _, camera_id, session_id = make_session(client.factory)
        _, _, clean_id = make_session(client.factory)
        with client.factory() as db:
            db.add(
                Gap(
                    camera_id=camera_id,
                    session_id=session_id,
                    started_at=datetime(2026, 8, 14, 9, 10, tzinfo=UTC),
                    ended_at=datetime(2026, 8, 14, 9, 12, tzinfo=UTC),
                    status="UNVERIFIED",
                )
            )
            db.commit()

        rows = {row["id"]: row for row in client.get("/api/sessions").json()["items"]}
        assert rows[session_id]["has_unverified_gap"] is True
        assert rows[clean_id]["has_unverified_gap"] is False

    def test_a_recovered_gap_does_not_flag_the_row(self, client: Any) -> None:
        """A gap the NVR catch-up filled in is not an unverified window.

        Flagging it would train operators to ignore the flag, which costs more than
        never having shown it.
        """
        from app.models import Gap

        _, camera_id, session_id = make_session(client.factory)
        with client.factory() as db:
            db.add(
                Gap(
                    camera_id=camera_id,
                    session_id=session_id,
                    started_at=datetime(2026, 8, 14, 9, 10, tzinfo=UTC),
                    ended_at=datetime(2026, 8, 14, 9, 12, tzinfo=UTC),
                    status="RECOVERED",
                )
            )
            db.commit()

        row = next(
            item for item in client.get("/api/sessions").json()["items"] if item["id"] == session_id
        )
        assert row["has_unverified_gap"] is False

    def test_has_unreviewed_alerts_filter_tracks_the_review_stamp(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)  # seeded with one unreviewed alert

        def matches(flag: bool) -> list[int]:
            body = client.get("/api/sessions", params={"has_unreviewed_alerts": flag}).json()
            return [row["id"] for row in body["items"]]

        assert session_id in matches(True)
        assert session_id not in matches(False)

        alert_id = client.get("/api/alerts", params={"session_id": session_id}).json()[0]["id"]
        assert client.post(f"/api/alerts/{alert_id}/review").status_code == 200

        # Reviewed, so it leaves the "needs attention" set but keeps has_alerts.
        assert session_id not in matches(True)
        assert session_id in matches(False)
        assert session_id in [
            row["id"]
            for row in client.get("/api/sessions", params={"has_alerts": True}).json()["items"]
        ]

    def test_detail_carries_the_full_fs705_payload(self, client: Any) -> None:
        _, camera_id, session_id = make_session(client.factory)
        body = client.get(f"/api/sessions/{session_id}").json()
        assert body["loaded_count"] == 10 and body["removed_count"] == 1
        assert [event["type"] for event in body["events"]] == ["LOAD"]
        assert body["events"][0]["camera_id"] == camera_id
        assert [alert["code"] for alert in body["alerts"]] == ["UNCERTAIN_CROSSING"]
        assert body["notes"][0]["kind"] == "BLIND_WINDOW", "the caveat travels with the count"
        assert body["bring_up_model"] is True, "no validated model exists yet"

    def test_a_missing_session_is_404(self, client: Any) -> None:
        assert client.get("/api/sessions/99999999").status_code == 404


class TestCorrections:
    def test_a_correction_never_changes_the_ai_counts(self, client: Any) -> None:
        """BR-23. The audit trail is the product; this is the assertion that guards it."""
        _, _, session_id = make_session(client.factory, loaded=10, removed=1)
        response = client.post(
            f"/api/sessions/{session_id}/corrections",
            json={"corrected_net": 12, "reason": "two sacks hidden behind the cab"},
        )
        assert response.status_code == 201
        assert response.json()["original_net"] == 9
        assert response.json()["corrected_net"] == 12
        assert response.json()["actor"] == "Operator"

        detail = client.get(f"/api/sessions/{session_id}").json()
        assert detail["loaded_count"] == 10, "the AI's own count is untouched"
        assert detail["removed_count"] == 1
        assert detail["net_count"] == 9, "and so is the derived net"
        assert detail["corrected_net"] == 12, "the override sits alongside it"
        assert len(detail["corrections"]) == 1

        # Asserted against the COLUMN, not only the response: the first version of
        # this endpoint assigned an attribute the table does not have, so the API
        # answered 201 and nothing was stored.
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.corrected_count == 12
            assert (row.loaded_count, row.removed_count, row.net_count) == (10, 1, 9)

    def test_corrections_accumulate_rather_than_replace(self, client: Any) -> None:
        """Each row says what the load went FROM and TO, so the chain reconstructs.

        `original_net` was `sessions.net_count` for every correction, so a second one
        recorded 9 → 13 on a load that was showing 11 at the time — and the screen renders
        the pair as an arrow, so it stated a transition that never happened and lost the
        fact that 11 had ever been in force. SAC-67 routes it through the resolution, which
        is the figure the operator was actually looking at.

        The AI's own counts are still untouched, which is the invariant that matters and is
        asserted directly in `test_a_correction_never_changes_the_ai_counts`.
        """
        _, _, session_id = make_session(client.factory)
        client.post(f"/api/sessions/{session_id}/corrections", json={"corrected_net": 11})
        client.post(f"/api/sessions/{session_id}/corrections", json={"corrected_net": 13})
        detail = client.get(f"/api/sessions/{session_id}").json()
        assert [c["corrected_net"] for c in detail["corrections"]] == [11, 13]
        assert [c["original_net"] for c in detail["corrections"]] == [9, 11]
        assert detail["net_count"] == 9, "the AI's own net never moved"
        with client.factory() as db:
            assert db.query(Correction).filter_by(session_id=session_id).count() == 2

    def test_a_negative_correction_is_rejected(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)
        assert (
            client.post(
                f"/api/sessions/{session_id}/corrections", json={"corrected_net": -1}
            ).status_code
            == 422
        )


class TestManualSessionControl:
    def test_start_then_end(self, client: Any) -> None:
        area_id, _, _ = make_session(client.factory)
        started = client.post("/api/sessions/start", json={"area_id": area_id})
        assert started.status_code == 201
        session_id = started.json()["id"]
        assert started.json()["mode"] == "MANUAL"
        assert started.json()["vehicle_label"] == "Vehicle —"
        ended = client.post(f"/api/sessions/{session_id}/end")
        assert ended.status_code == 200 and ended.json()["status"] == "COMPLETED"
        assert client.post(f"/api/sessions/{session_id}/end").status_code == 409

    def test_a_second_start_in_one_area_is_refused(self, client: Any) -> None:
        """FS-503 — two open sessions would split one truck's load in half."""
        area_id, _, _ = make_session(client.factory)
        assert client.post("/api/sessions/start", json={"area_id": area_id}).status_code == 201
        second = client.post("/api/sessions/start", json={"area_id": area_id})
        assert second.status_code == 409
        assert "already has an open session" in second.json()["detail"]


class TestCameras:
    def test_a_camera_that_cannot_be_probed_is_refused(self, client: Any) -> None:
        """FS-101 — better a 422 with the reason than a row that never yields frames."""
        area = client.post("/api/areas", json={"name": f"Bay {uuid4().hex[:6]}"}).json()
        response = client.post(
            "/api/cameras",
            json={
                "name": "dead",
                "area_id": area["id"],
                "stream_url": "rtsp://127.0.0.1:1/nonexistent",
                "is_primary": True,
            },
        )
        assert response.status_code == 422
        assert "probe" in response.json()["detail"]

    def test_an_unsupported_scheme_is_refused(self, client: Any) -> None:
        area = client.post("/api/areas", json={"name": f"Bay {uuid4().hex[:6]}"}).json()
        response = client.post(
            "/api/cameras",
            json={"name": "odd", "area_id": area["id"], "stream_url": "http://example/feed"},
        )
        assert response.status_code == 422

    def test_a_half_drawn_calibration_polygon_is_refused(self, client: Any) -> None:
        """Storing it would filter out every detection forever, silently."""
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": [[0.0, 0.0], [0.1, 0.1]], "bed_band": {"y1": 0.4, "y2": 0.8}},
        )
        assert response.status_code == 422
        assert "at least 3" in response.json()["detail"]

    def test_the_camera_list_reports_offline_when_no_worker_is_running(self, client: Any) -> None:
        """Live and Grid read /api/cameras, not /api/health.

        Applying the no-worker override only to health left those two screens showing
        a green dot and a live-looking tile for a camera nobody is decoding.
        """
        _, camera_id, _ = make_session(client.factory)
        with client.factory() as db:
            db.get(Camera, camera_id).status = "OK"
            db.commit()

        entry = next(row for row in client.get("/api/cameras").json() if row["id"] == camera_id)
        assert entry["status"] == "OFFLINE"

    def test_a_pixel_valued_calibration_is_refused(self, client: Any) -> None:
        """The wire format is normalised 0-1; pixels here are a unit error.

        Stored as pixels, the zone would be ~1900x larger than the frame and reject
        every detection. The camera would count nothing with a green status dot,
        which is exactly what happened before the units were made explicit.
        """
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[10, 60], [315, 60], [315, 235], [10, 235]],
                "bed_band": {"y1": 100, "y2": 190},
            },
        )
        assert response.status_code == 422

    def test_a_bed_traced_over_the_whole_watched_area_is_refused(self, client: Any) -> None:
        """SAC-80. The pilot camera's actual stored state: a `fixed_bed_zone` byte-identical
        to its `loading_zone`, the whole picture, put there to get past a form.

        Worse than no bed, because every check that would explain a zero reads the SHAPE and
        each is individually satisfied — `NO_TRUCK_BED` cannot fire because a bed IS traced,
        `TRUCK_BED_NOT_WATCHED` cannot fire because the two are one shape. The zero becomes
        silent, which is the failure the four-state diagnosis exists to remove.
        """
        _, camera_id, _ = make_session(client.factory)
        whole = [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]]
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": whole,
                "bed_band": {"y1": 0.3, "y2": 0.9},
                "fixed_bed_zone": whole,
            },
        )
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert "100% of the watched area" in detail
        assert "barely narrows anything down" in detail
        # It must say what to do, not only that it refused.
        assert "Trace the bed around the truck bed itself" in detail
        # And it must not overclaim. The refusal fires from 95%, where a twentieth of the
        # watched area IS outside the bed, so "nothing can be told apart from anything" — the
        # first wording — is false at the boundary it is newest at.
        assert "nothing can be told apart" not in detail

    def test_a_bed_a_hair_inside_the_watched_area_is_refused_too(self, client: Any) -> None:
        """Equality is not the test — a bed one percent inside distinguishes nothing either,
        and a check comparing coordinates rather than area would wave it through."""
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]],
                "bed_band": {"y1": 0.3, "y2": 0.9},
                "fixed_bed_zone": [[0.03, 0.03], [0.97, 0.03], [0.97, 0.97], [0.03, 0.97]],
            },
        )
        assert response.status_code == 422

    def test_the_runbook_s_OWN_example_bed_is_accepted(self, client: Any) -> None:
        """The acceptance criterion most likely to be broken by an over-eager fix, and the one
        that caught my first threshold.

        These are the exact polygons `ops/first-camera.md` §5 tells operators to copy. They
        come out at **0.876** of the watched area, because §5 says to trace *"more generously
        than feels necessary"*. A first attempt set the bar at 0.9, which left 0.024 of margin
        above the documentation's own example — a guard that would have refused the beds its
        own justification cited.

        0.876, not the 0.856 this docstring said for six rounds: the figure became the bed's
        BOX against the watched part rather than a plain ratio, and this file was not one of the
        places the correction reached. It matters more here than most, because these two
        sentences are the stated reason the shipped threshold is 0.95 rather than 0.9 — a
        threshold justified by a number the code had stopped producing. A mutation lowering the
        threshold to catch a generous bed must fail here.
        """
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.05, 0.30], [0.95, 0.30], [0.95, 0.97], [0.05, 0.97]],
                "bed_band": {"y1": 0.40, "y2": 0.90},
                "fixed_bed_zone": [[0.08, 0.35], [0.92, 0.35], [0.94, 0.95], [0.06, 0.95]],
            },
        )
        assert response.status_code == 200, response.text
        stored = response.json()
        assert stored["calibration"]["current"]["fixed_bed_zone"] is not None

    def test_the_runbook_s_OWN_example_LINE_is_accepted_and_switches_the_camera(
        self, client: Any
    ) -> None:
        """SAC-149 round 4. `ops/first-camera.md` §5 now shows TWO bodies, and the test above
        only ever posted one of them.

        The gap was not cosmetic. For one commit §5 showed a single merged body — the bed
        example with `counting_line` added — introduced as "for a bed, now the only thing".
        A stored line makes the camera count crossings instead of running the zone FSM, so
        that body set a `fixed_bed_zone` and then made it inert: the camera reports a bed,
        and nothing counts against it. Review caught it by posting the body to a real
        endpoint; nothing in the suite did, because the only test claiming to cover §5's
        example was not sending §5's example any more.

        So this asserts the half the other test cannot: the line body is accepted, and
        `counts_on_a_line` really does flip. §5 is now two mutually exclusive bodies and
        both are covered.
        """
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.05, 0.30], [0.95, 0.30], [0.95, 0.97], [0.05, 0.97]],
                "bed_band": {"y1": 0.40, "y2": 0.90},
                "counting_line": {"a": [0.20, 0.55], "b": [0.80, 0.55], "inside": [0.50, 0.85]},
            },
        )
        assert response.status_code == 200, response.text
        current = response.json()["calibration"]["current"]
        assert current["counting_line"] == {
            "a": [0.20, 0.55],
            "b": [0.80, 0.55],
            "inside": [0.50, 0.85],
        }, "the runbook's line example did not round-trip"
        # The bed field is absent from that body, so a camera set up from it counts on the
        # line and has no bed to be confused about. This is the assertion that makes the
        # two-body split in §5 load-bearing rather than a formatting choice.
        assert current["fixed_bed_zone"] is None, (
            "§5's line body must not leave a bed behind — a stored bed on a line-counted "
            "camera is reported and never counted against"
        )

    def test_every_calibration_body_ops_first_camera_md_PRINTS_is_accepted(
        self, client: Any
    ) -> None:
        """Reads §5's fenced bodies out of the runbook and posts them. No hand-copied JSON.

        The two tests above hand-copy §5's bodies, and that is precisely how round 4's defect
        survived: §5's example gained a `counting_line` field, the test kept posting the old
        three-field body, and the test that claimed to cover "the runbook's own example" was
        not covering the runbook's own example any more. The assertion was true when written
        and quietly stopped being true, which is this repository's signature failure.

        So this one takes the document as the input. Whatever §5 prints in a
        `PUT /api/cameras/<id>/calibration` fence is what gets posted. Change the runbook and
        this test changes with it; print a body the API refuses and it fails naming the body.
        """
        doc = (Path(__file__).resolve().parents[2] / "ops" / "first-camera.md").read_text("utf-8")
        bodies = [
            json.loads(block[block.index("{") :])
            for block in re.findall(r"```\n(PUT /api/cameras/<id>/calibration\n.*?)```", doc, re.S)
        ]
        assert len(bodies) >= 2, (
            f"§5 of ops/first-camera.md should print at least the bed body and the line body; "
            f"found {len(bodies)}. If the section was restructured, this test has to follow."
        )

        for body in bodies:
            _, camera_id, _ = make_session(client.factory)
            response = client.put(f"/api/cameras/{camera_id}/calibration", json=body)
            assert response.status_code == 200, (
                f"a body ops/first-camera.md §5 tells an operator to paste was refused "
                f"({response.status_code}): {body} -> {response.text}"
            )
            current = response.json()["calibration"]["current"]
            # Each body must produce ONE coherent mode. A body that sets both a line and a bed
            # is the round-4 defect: the camera counts crossings and reports a bed that plays
            # no part in any count.
            assert not (current["counting_line"] and current["fixed_bed_zone"]), (
                "§5 prints a body that sets BOTH a counting line and a fixed bed. A stored "
                "line makes the camera count crossings, so the bed is stored and inert — the "
                f"defect the two-body split exists to prevent: {body}"
            )

    def test_a_generously_traced_bed_five_percent_inside_is_accepted(self, client: Any) -> None:
        """0.879 of the watched area — larger than the runbook's example and still a real bed
        with a real boundary. The fixture uses DIFFERENT numbers on the two sides deliberately:
        a fixture where both were the whole frame could not tell the cases apart, which is how
        several tests in this project passed while their subject was broken."""
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]],
                "bed_band": {"y1": 0.3, "y2": 0.9},
                "fixed_bed_zone": [[0.05, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]],
            },
        )
        assert response.status_code == 200, response.text

    def test_a_camera_with_no_fixed_bed_is_untouched_by_the_guard(self, client: Any) -> None:
        """Bed-band mode, the ordinary configuration for a camera that is not bed-pointed.
        `None` is a different state with its own sentence (`NO_TRUCK_BED`) and must not be
        treated as a bed of area zero."""
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]],
                "bed_band": {"y1": 0.3, "y2": 0.9},
            },
        )
        assert response.status_code == 200, response.text

    def test_a_bed_band_too_thin_to_hold_a_sack_is_refused(self, client: Any) -> None:
        """The neighbour of the zone-area guard, and it was missing.

        y1=0, y2=0.0005 is 0.54 px on a 1080p frame. It passes 0-1 validation and
        makes `interior_zone` degenerate for every vehicle — the identical silent
        zero, through the one field nobody checked.
        """
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]],
                "bed_band": {"y1": 0.0, "y2": 0.0005},
            },
        )
        assert response.status_code == 422
        assert "count nothing" in response.json()["detail"]

    def test_a_normal_bed_band_is_accepted(self, client: Any) -> None:
        _, camera_id, _ = make_session(client.factory)
        assert (
            client.put(
                f"/api/cameras/{camera_id}/calibration",
                json={
                    "loading_zone": [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]],
                    "bed_band": {"y1": 0.30, "y2": 0.80},
                },
            ).status_code
            == 200
        )

    def test_a_zone_too_small_to_hold_a_sack_is_refused(self, client: Any) -> None:
        """Valid 0-1 values can still describe a zone of a few pixels."""
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.10, 0.10], [0.11, 0.10], [0.11, 0.11], [0.10, 0.11]],
                "bed_band": {"y1": 0.4, "y2": 0.8},
            },
        )
        assert response.status_code == 422
        assert "count nothing" in response.json()["detail"]

    def test_an_inverted_bed_band_is_refused(self, client: Any) -> None:
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0, 0], [10, 0], [10, 10], [0, 10]],
                "bed_band": {"y1": 200, "y2": 100},
            },
        )
        assert response.status_code == 422

    def test_a_valid_calibration_is_versioned(self, client: Any) -> None:
        _, camera_id, _ = make_session(client.factory)
        # Exactly what the editor sends: normalised 0-1.
        zone = [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]]
        first = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": zone, "bed_band": {"y1": 0.20, "y2": 0.80}},
        )
        assert first.status_code == 200
        second = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": zone, "bed_band": {"y1": 0.25, "y2": 0.85}},
        )
        calibration = second.json()["calibration"]
        assert calibration["current"]["bed_band"]["y1"] == 0.25
        assert len(calibration["history"]) == 1, "the previous version is kept (FS-103)"

    def test_a_stored_calibration_converts_to_a_usable_pixel_zone(self, client: Any) -> None:
        """The end-to-end unit contract: what the editor draws must contain a sack.

        This is the assertion whose absence let the editor save a calibration that
        made the camera blind while the API returned 200.
        """
        from app.vision.pipeline import Calibration

        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]],
                "bed_band": {"y1": 0.3, "y2": 0.8},
            },
        )
        assert response.status_code == 200
        stored = response.json()["calibration"]["current"]

        pixels = Calibration.from_normalised(
            [(x, y) for x, y in stored["loading_zone"]],
            (stored["bed_band"]["y1"], stored["bed_band"]["y2"]),
            width=1920,
            height=1080,
        )
        # A sack in the middle of a 1080p frame is inside the drawn zone.
        assert pixels.contains((900.0, 600.0, 1000.0, 700.0)) is True
        # And the interior zone of a truck spanning the bed is not degenerate.
        from app.vision.geometry import interior_zone

        zone = interior_zone((600.0, 400.0, 1500.0, 900.0), pixels.bed_band, pixels.bed_inset)
        assert not zone.is_degenerate()

    def test_repointing_a_camera_reprobes_and_asks_for_reconfirmation(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A URL change re-probes, because the stored probe is the calibration's ruler.

        Every normalised zone is converted against `probe.width/height`. Repointing a
        camera at a different stream — or the same one re-encoded at another
        resolution — while keeping the old probe converts the operator's 0-1 zone
        against a frame size that no longer exists. The zone lands somewhere else in
        the picture and the camera counts the wrong region with a green dot.
        """
        from app.vision import stream

        _, camera_id, _ = make_session(client.factory)
        assert (
            client.put(
                f"/api/cameras/{camera_id}/calibration",
                json={
                    "loading_zone": [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]],
                    "bed_band": {"y1": 0.3, "y2": 0.8},
                },
            ).status_code
            == 200
        )

        monkeypatch.setattr(
            stream,
            "probe_stream",
            lambda url, **kwargs: {"ok": True, "width": 3840, "height": 2160, "fps": 25.0},
        )
        body = client.put(
            f"/api/cameras/{camera_id}", json={"stream_url": "rtsp://fixture/relocated"}
        )
        assert body.status_code == 200
        camera = body.json()
        assert camera["probe"]["width"] == 3840, "the stored ruler follows the new stream"
        assert camera["calibration"]["recalibration_recommended"]
        # The zone itself is normalised, so it survives — it is the confirmation that
        # is being asked for, not a redraw from scratch.
        assert camera["calibration"]["current"]["bed_band"]["y1"] == 0.3

    def test_a_repointed_camera_that_cannot_be_opened_keeps_its_old_stream(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Refusing the write is the point: a stored dead URL is a silent zero-counter."""
        from app.vision import stream

        _, camera_id, _ = make_session(client.factory)
        monkeypatch.setattr(
            stream, "probe_stream", lambda url, **kwargs: {"ok": False, "error": "timeout"}
        )
        assert (
            client.put(
                f"/api/cameras/{camera_id}", json={"stream_url": "rtsp://gone/1"}
            ).status_code
            == 422
        )
        with client.factory() as db:
            assert db.get(Camera, camera_id).stream_url == "rtsp://fixture/1"

    def test_renaming_a_camera_does_not_reprobe(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A rename must not be able to fail because the stream is momentarily down."""
        from app.vision import stream

        _, camera_id, _ = make_session(client.factory)

        def refuse(url: str, **kwargs: Any) -> dict:
            raise AssertionError("a rename must not touch the stream")

        monkeypatch.setattr(stream, "probe_stream", refuse)
        assert client.put(f"/api/cameras/{camera_id}", json={"name": "Chute 2"}).status_code == 200

    def test_promoting_a_camera_demotes_its_siblings(self, client: Any) -> None:
        """FS-501 is a data invariant: two primaries double-count every sack."""
        area_id, first, _ = make_session(client.factory)
        with client.factory() as db:
            second = Camera(
                name="second",
                area_id=area_id,
                stream_url="rtsp://fixture/2",
                is_primary=False,
                status="OK",
            )
            db.add(second)
            db.commit()
            second_id = second.id
        assert client.put(f"/api/cameras/{second_id}", json={"is_primary": True}).status_code == 200
        primaries = [
            c["id"]
            for c in client.get("/api/cameras").json()
            if c["is_primary"] and c["area_id"] == area_id
        ]
        assert primaries == [second_id]

    def test_demoting_the_main_camera_says_so_instead_of_only_doing_it(self, client: Any) -> None:
        """SAC-88. The demotion used to be a bare UPDATE — no alert, no note, no log.

        A demoted camera stops taking FS-901 arrival stills, stops raising counting
        uncertainties, and (unless `counts_sacks` is ticked) stops counting at all, because
        the worker picks a real commit sink or a shadow one off this flag. Doing that
        silently is the shape this project exists to refuse.
        """
        area_id, first, _ = make_session(client.factory)
        with client.factory() as db:
            second = Camera(
                name="the new one",
                area_id=area_id,
                stream_url="rtsp://fixture/2",
                is_primary=False,
                status="OK",
            )
            db.add(second)
            db.commit()
            second_id = second.id
            first_name = db.get(Camera, first).name
        assert client.put(f"/api/cameras/{second_id}", json={"is_primary": True}).status_code == 200
        with client.factory() as db:
            # Scoped to THIS camera: the class shares a database, so a global count would
            # be measuring the other tests in the file rather than this demotion.
            raised = (
                db.execute(
                    sa.select(Alert)
                    .where(Alert.code == "PRIMARY_CHANGED", Alert.camera_id == first)
                    .order_by(Alert.id)
                )
                .scalars()
                .all()
            )
            assert len(raised) == 1, "one demotion, one row"
            row = raised[0]
            # Against the DEMOTED camera, because that is the one whose behaviour changed.
            assert row.camera_id == first
            # Both names, so an operator does not have to work out which camera took over.
            assert first_name in row.message
            assert "the new one" in row.message
            # And the CONSEQUENCE, not just the fact: this camera stops counting.
            assert "stop counting sacks" in row.message
            assert row.extra["lost_counting"] is True
            # A moment, not a condition: it is over by the time it is written, so it goes
            # to the review queue rather than pinning a banner nobody can clear.
            assert row.ended_at is not None

    def test_the_first_camera_in_an_empty_bay_announces_nothing(self, client: Any) -> None:
        """Commissioning a site adds several cameras. Only an ACTUAL demotion is an event:
        a bay that had no main camera lost nothing, and a row per camera added would fill
        the review queue on the one day somebody is reading it."""
        area = client.post("/api/areas", json={"name": "empty bay"})
        area_id = area.json()["id"]
        with client.factory() as db:
            only = Camera(
                name="the only one",
                area_id=area_id,
                stream_url="rtsp://fixture/solo",
                is_primary=False,
                status="OK",
            )
            db.add(only)
            db.commit()
            only_id = only.id
        assert client.put(f"/api/cameras/{only_id}", json={"is_primary": True}).status_code == 200
        with client.factory() as db:
            rows = (
                db.execute(
                    sa.select(Alert).where(
                        Alert.code == "PRIMARY_CHANGED", Alert.camera_id == only_id
                    )
                )
                .scalars()
                .all()
            )
            assert rows == []

    def test_a_camera_that_keeps_counting_is_told_what_it_actually_lost(self, client: Any) -> None:
        """The sentence is built from `counts_sacks`, not fixed. A demoted camera with
        "counts sacks" ticked keeps counting and only loses the arrival photos — telling
        that operator it had stopped counting would be a false alarm, and telling the other
        one it had not would be the silent zero."""
        area_id, first, _ = make_session(client.factory)
        with client.factory() as db:
            db.get(Camera, first).counts_sacks = True
            second = Camera(
                name="replacement",
                area_id=area_id,
                stream_url="rtsp://fixture/3",
                is_primary=False,
                status="OK",
            )
            db.add(second)
            db.commit()
            second_id = second.id
        assert client.put(f"/api/cameras/{second_id}", json={"is_primary": True}).status_code == 200
        with client.factory() as db:
            row = (
                db.execute(
                    sa.select(Alert).where(
                        Alert.code == "PRIMARY_CHANGED", Alert.camera_id == first
                    )
                )
                .scalars()
                .one()
            )
            assert "keeps counting sacks" in row.message
            assert "stop taking arrival photos" in row.message
            assert row.extra["lost_counting"] is False


class TestAlerts:
    def test_the_active_filter_is_independent_of_review_state(self, client: Any) -> None:
        """The banner strip asks "is this still happening"; the queue asks "has
        anyone looked". Answering the first with the second meant marking an alert
        reviewed deleted the "Camera Offline — Sack Count May Be Incomplete" banner
        while the camera was still down (FS-602: banners clear on condition END).
        """
        _, camera_id, session_id = make_session(client.factory)
        with client.factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="CAMERA_OFFLINE",
                    severity="red",
                    message="Camera Offline — Sack Count May Be Incomplete",
                    started_at=datetime(2026, 8, 14, 9, 10, tzinfo=UTC),
                )
            )
            db.commit()

        def codes(**params: Any) -> list[str]:
            return [row["code"] for row in client.get("/api/alerts", params=params).json()]

        assert "CAMERA_OFFLINE" in codes(active=True)
        offline = next(
            row
            for row in client.get("/api/alerts", params={"code": "CAMERA_OFFLINE"}).json()
            if row["session_id"] == session_id
        )
        assert client.post(f"/api/alerts/{offline['id']}/review").status_code == 200

        # Reviewed, but the camera is STILL offline: the banner must stay.
        assert "CAMERA_OFFLINE" in codes(active=True)
        # And it correctly leaves the review queue.
        assert offline["id"] not in [
            row["id"] for row in client.get("/api/alerts", params={"unreviewed": True}).json()
        ]

    def test_active_false_returns_only_ended_conditions(self, client: Any) -> None:
        _, camera_id, session_id = make_session(client.factory)
        with client.factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="POOR_VIEW",
                    severity="orange",
                    message="ended",
                    started_at=datetime(2026, 8, 14, 9, 10, tzinfo=UTC),
                    ended_at=datetime(2026, 8, 14, 9, 20, tzinfo=UTC),
                )
            )
            db.commit()
        ended = client.get("/api/alerts", params={"active": False, "session_id": session_id}).json()
        assert [row["code"] for row in ended] == ["POOR_VIEW"]
        assert all(row["ended_at"] is not None for row in ended)

    def test_alert_evidence_provenance_is_on_the_wire(self, client: Any) -> None:
        """A 40%-covered clip must not reach a reviewer looking complete (BR-19).

        The migration stores this; without it in the response schema it changes
        nothing anybody can see.
        """
        _, camera_id, session_id = make_session(client.factory)
        with client.factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="UNCERTAIN_CROSSING",
                    severity="orange",
                    message="ambiguous",
                    started_at=datetime(2026, 8, 14, 9, 30, tzinfo=UTC),
                    extra={"clip": "partial", "clip_coverage": 0.42},
                )
            )
            db.commit()
        row = next(
            item
            for item in client.get("/api/alerts", params={"session_id": session_id}).json()
            if item["code"] == "UNCERTAIN_CROSSING"
        )
        assert row["extra"]["clip"] == "partial"
        assert row["extra"]["clip_coverage"] == pytest.approx(0.42)

    def test_unreviewed_filter_and_review(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)
        unreviewed = client.get("/api/alerts", params={"unreviewed": True}).json()
        alert_id = next(a["id"] for a in unreviewed if a["session_id"] == session_id)
        assert client.post(f"/api/alerts/{alert_id}/review").json()["reviewed_at"] is not None
        still = [a["id"] for a in client.get("/api/alerts", params={"unreviewed": True}).json()]
        assert alert_id not in still

    def test_reviewing_twice_is_idempotent(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)
        alert_id = client.get("/api/alerts", params={"session_id": session_id}).json()[0]["id"]
        first = client.post(f"/api/alerts/{alert_id}/review").json()["reviewed_at"]
        second = client.post(f"/api/alerts/{alert_id}/review").json()["reviewed_at"]
        assert first == second, "the original review time is not overwritten"


class TestMedia:
    def _asset(self, client: Any, kind: str, session_id: int) -> int:
        path = client.media / f"{kind.lower()}-{uuid4().hex[:6]}.bin"
        path.write_bytes(b"payload")
        with client.factory() as db:
            asset = MediaAsset(kind=kind, path=str(path), size_bytes=7, session_id=session_id)
            db.add(asset)
            db.commit()
            return asset.id

    def test_media_is_served_by_id(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)
        asset_id = self._asset(client, "UPLOAD_SRC", session_id)
        response = client.get(f"/api/media/{asset_id}")
        assert response.status_code == 200 and response.content == b"payload"

    def test_a_path_outside_the_media_root_is_refused(self, client: Any) -> None:
        """Only this system writes these rows; the check is for the day one is edited."""
        _, _, session_id = make_session(client.factory)
        with client.factory() as db:
            asset = MediaAsset(
                kind="UPLOAD_SRC", path="/etc/passwd", size_bytes=1, session_id=session_id
            )
            db.add(asset)
            db.commit()
            asset_id = asset.id
        assert client.get(f"/api/media/{asset_id}").status_code == 409

    def test_evidence_for_an_alert_cannot_be_deleted(self, client: Any) -> None:
        """Deleting the proof behind an uncertainty flag leaves the flag unanswerable."""
        _, _, session_id = make_session(client.factory)
        asset_id = self._asset(client, "CLIP", session_id)
        response = client.delete(f"/api/media/{asset_id}")
        assert response.status_code == 409
        assert "cannot be deleted" in response.json()["detail"]

    def test_an_upload_source_can_be_deleted(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)
        asset_id = self._asset(client, "UPLOAD_SRC", session_id)
        assert client.delete(f"/api/media/{asset_id}").status_code == 204
        assert client.get(f"/api/media/{asset_id}").status_code == 404

    def test_a_missing_file_is_410_not_500(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)
        asset_id = self._asset(client, "UPLOAD_SRC", session_id)
        with client.factory() as db:
            Path(db.get(MediaAsset, asset_id).path).unlink()
        assert client.get(f"/api/media/{asset_id}").status_code == 410


class TestBringUpRule:
    """`is_bring_up` decides whether the banner that qualifies every count is shown.

    It is tested directly, not only through the API, because the ordering inside it
    is the safety property: a recorded verdict must beat good-looking numbers. The
    training pipeline deliberately refuses to certify a model trained on synthetic
    scenes, and that refusal is worthless if 0.99 precision can override it.
    """

    @staticmethod
    def _model(metrics: dict | None) -> Any:
        from app.models import ModelVersion

        return ModelVersion(name="m", engine_path="/m.onnx", metrics=metrics)

    def test_no_model_is_bring_up(self) -> None:
        from app.api.deps import is_bring_up

        assert is_bring_up(None) is True

    def test_missing_metrics_is_bring_up(self) -> None:
        from app.api.deps import is_bring_up

        assert is_bring_up(self._model(None)) is True
        assert is_bring_up(self._model({})) is True

    def test_a_bring_up_verdict_beats_excellent_numbers(self) -> None:
        from app.api.deps import is_bring_up

        assert (
            is_bring_up(self._model({"precision": 0.999, "recall": 0.995, "verdict": "BRING_UP"}))
            is True
        )

    def test_a_fail_verdict_beats_excellent_numbers(self) -> None:
        from app.api.deps import is_bring_up

        assert (
            is_bring_up(self._model({"precision": 0.99, "recall": 0.99, "verdict": "FAIL"})) is True
        )

    def test_an_unrecognised_verdict_stays_cautious(self) -> None:
        from app.api.deps import is_bring_up

        assert (
            is_bring_up(self._model({"precision": 0.99, "recall": 0.99, "verdict": "??"})) is True
        )

    def test_a_pass_verdict_clears_the_banner(self) -> None:
        from app.api.deps import is_bring_up

        assert is_bring_up(self._model({"verdict": "PASS"})) is False
        assert is_bring_up(self._model({"verdict": "pass"})) is False

    def test_a_synthetic_dataset_cannot_pass_on_numbers_alone(self) -> None:
        from app.api.deps import is_bring_up

        by_name = self._model({"precision": 0.99, "recall": 0.99, "dataset": "synth-v3"})
        by_flag = self._model({"precision": 0.99, "recall": 0.99, "dataset_is_synthetic": True})
        assert is_bring_up(by_name) is True
        assert is_bring_up(by_flag) is True

    def test_real_numbers_at_the_floor_clear_the_banner(self) -> None:
        from app.api.deps import ACCURACY_FLOOR, is_bring_up

        assert (
            is_bring_up(
                self._model(
                    {"precision": ACCURACY_FLOOR, "recall": ACCURACY_FLOOR, "dataset": "mill-a"}
                )
            )
            is False
        )

    def test_one_metric_below_the_floor_keeps_the_banner(self) -> None:
        from app.api.deps import is_bring_up

        assert is_bring_up(self._model({"precision": 0.98, "recall": 0.9699})) is True
        assert is_bring_up(self._model({"precision": 0.9699, "recall": 0.98})) is True

    def test_a_non_numeric_metric_is_bring_up(self) -> None:
        from app.api.deps import is_bring_up

        assert is_bring_up(self._model({"precision": "high", "recall": "high"})) is True


class TestModelRegistry:
    """UX §4.7: the table an operator reads before trusting or activating a model."""

    def _register(self, client: Any, name: str, metrics: dict | None, active: bool) -> int:
        from app.models import ModelVersion

        with client.factory() as db:
            row = ModelVersion(
                name=name, engine_path=f"/models/{name}.onnx", metrics=metrics, is_active=active
            )
            db.add(row)
            db.commit()
            return row.id

    def test_a_model_without_metrics_is_reported_unvalidated(self, client: Any) -> None:
        """The cautious default. An unmeasured model must not read as a good one."""
        self._register(client, "no-metrics", None, False)
        row = next(m for m in client.get("/api/models").json() if m["name"] == "no-metrics")
        assert row["validated"] is False
        assert row["precision"] is None and row["recall"] is None

    def test_a_synthetic_bring_up_model_is_reported_unvalidated(self, client: Any) -> None:
        """Good numbers on synthetic data are still not NFR-204 evidence."""
        self._register(
            client,
            "synthetic-bringup",
            {"precision": 0.99, "recall": 0.98, "verdict": "BRING_UP", "dataset": "synthetic"},
            True,
        )
        row = next(m for m in client.get("/api/models").json() if m["name"] == "synthetic-bringup")
        assert row["validated"] is False
        assert row["is_active"] is True
        assert row["dataset"] == "synthetic"

    def test_a_passing_model_is_reported_validated(self, client: Any) -> None:
        self._register(
            client,
            "field-validated",
            {"precision": 0.981, "recall": 0.974, "verdict": "PASS", "dataset": "mill-a-week-1"},
            False,
        )
        row = next(m for m in client.get("/api/models").json() if m["name"] == "field-validated")
        assert row["validated"] is True
        assert row["precision"] == pytest.approx(0.981)

    def test_the_table_agrees_with_the_health_banner(self, client: Any) -> None:
        """One rule decides both, so the table and the banner cannot contradict."""
        self._register(client, "active-bringup", {"precision": 0.5, "recall": 0.4}, True)
        active = next(m for m in client.get("/api/models").json() if m["is_active"])
        assert client.get("/api/health").json()["bring_up_model"] is not active["validated"]


class TestAreas:
    def test_an_area_can_be_renamed_without_touching_history(self, client: Any) -> None:
        area_id, _, session_id = make_session(client.factory)
        before = client.get(f"/api/sessions/{session_id}").json()

        response = client.put(f"/api/areas/{area_id}", json={"name": "Bay 1 — renamed"})
        assert response.status_code == 200
        assert response.json()["name"] == "Bay 1 — renamed"

        after = client.get(f"/api/sessions/{session_id}").json()
        assert after["area_id"] == before["area_id"]
        assert (after["net_count"], after["loaded_count"]) == (
            before["net_count"],
            before["loaded_count"],
        )

    def test_renaming_onto_an_existing_name_is_refused(self, client: Any) -> None:
        first = client.post("/api/areas", json={"name": f"A {uuid4().hex[:6]}"}).json()
        second = client.post("/api/areas", json={"name": f"B {uuid4().hex[:6]}"}).json()
        assert (
            client.put(f"/api/areas/{second['id']}", json={"name": first["name"]}).status_code
            == 409
        )

    def test_renaming_an_area_to_its_own_name_succeeds(self, client: Any) -> None:
        """The uniqueness check must exclude the row being renamed."""
        area = client.post("/api/areas", json={"name": f"Same {uuid4().hex[:6]}"}).json()
        assert (
            client.put(f"/api/areas/{area['id']}", json={"name": area["name"]}).status_code == 200
        )

    def test_renaming_a_missing_area_is_a_404(self, client: Any) -> None:
        assert client.put("/api/areas/999999", json={"name": "ghost"}).status_code == 404


class TestUploads:
    def test_an_unsupported_container_gets_the_exact_fs802_message(self, client: Any) -> None:
        from app.api.routers.uploads import BAD_FORMAT

        response = client.post(
            "/api/uploads", files={"file": ("clip.wmv", b"x" * 32, "video/x-ms-wmv")}
        )
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == BAD_FORMAT
        # Transcribed from FS-802, em dash included: the FSD says "exact messages",
        # and a paraphrase here is a requirement quietly not met.
        assert BAD_FORMAT == "Unsupported format — allowed: MP4, MKV, AVI, MOV (H.264/H.265)"

    def test_an_oversized_file_is_refused_by_bytes_received(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cap that trusts Content-Length is a cap a 40 GB upload walks through."""
        from app.api import deps
        from app.api.routers.uploads import TOO_LARGE

        settings = deps.get_settings()
        small = settings.model_copy(
            update={"uploads": settings.uploads.model_copy(update={"max_bytes": 1024})}
        )
        for key in list(client.app.dependency_overrides):
            client.app.dependency_overrides[key] = lambda: small
        response = client.post(
            "/api/uploads", files={"file": ("big.mp4", b"y" * 4096, "video/mp4")}
        )
        assert response.status_code == 413
        assert response.json()["detail"]["error"] == TOO_LARGE
        assert TOO_LARGE == "File exceeds the 2 GB limit"
        assert not list(client.media.glob("uploads/*")), "the partial file is removed"

    def test_a_non_video_with_a_video_extension_is_refused(self, client: Any) -> None:
        from app.api.routers.uploads import CORRUPT

        response = client.post(
            "/api/uploads", files={"file": ("fake.mp4", b"not a video at all", "video/mp4")}
        )
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == CORRUPT
        assert CORRUPT == "File is corrupt or unreadable"

    def test_concurrent_uploads_are_capped_before_a_byte_is_written(
        self, client: Any, tmp_path: Path
    ) -> None:
        """Threat model surface 2: the byte cap alone does not stop disk exhaustion.

        A client can send 2 GiB files as fast as the network allows; the storage guard
        only intervenes at 95%, by which point recording is already degraded. The
        refusal happens before the body is streamed so it costs no disk at all.
        """
        from app.api import deps
        from app.api.routers.uploads import TOO_MANY_ACTIVE

        settings = deps.get_settings()
        tight = settings.model_copy(
            update={"uploads": settings.uploads.model_copy(update={"max_concurrent": 1})}
        )
        for key in list(client.app.dependency_overrides):
            client.app.dependency_overrides[key] = lambda: tight

        with client.factory() as db:
            db.add(Upload(filename="busy.mp4", size_bytes=1, status="PROCESSING", progress=0.5))
            db.commit()

        before = list(client.media.glob("uploads/*"))
        response = client.post(
            "/api/uploads", files={"file": ("next.mp4", b"z" * 4096, "video/mp4")}
        )
        assert response.status_code == 429
        assert response.json()["detail"]["error"] == TOO_MANY_ACTIVE
        assert list(client.media.glob("uploads/*")) == before, "no disk was used"

    def test_the_hourly_upload_limit_is_enforced(self, client: Any) -> None:
        from app.api import deps
        from app.api.routers.uploads import TOO_MANY_RECENT

        settings = deps.get_settings()
        tight = settings.model_copy(
            update={
                "uploads": settings.uploads.model_copy(
                    update={"max_per_hour": 1, "max_concurrent": 99}
                )
            }
        )
        for key in list(client.app.dependency_overrides):
            client.app.dependency_overrides[key] = lambda: tight

        with client.factory() as db:
            db.add(Upload(filename="earlier.mp4", size_bytes=1, status="COMPLETED", progress=1.0))
            db.commit()

        response = client.post("/api/uploads", files={"file": ("next.mp4", b"z" * 32, "video/mp4")})
        assert response.status_code == 429
        assert response.json()["detail"]["error"] == TOO_MANY_RECENT

    @pytest.mark.parametrize(
        ("probe", "fragment"),
        [
            ({"ok": True, "width": 16384, "height": 16384, "fps": 25, "frames": 100}, "resolution"),
            ({"ok": True, "width": 1920, "height": 1080, "fps": 1000, "frames": 100}, "frame rate"),
            (
                {"ok": True, "width": 1920, "height": 1080, "fps": 25, "frames": 25 * 3600 * 40},
                "duration",
            ),
        ],
    )
    def test_a_decompression_bomb_is_refused_by_its_own_measurements(
        self, probe: dict, fragment: str
    ) -> None:
        """A file inside the 2 GiB cap can still occupy the worker for a day."""
        from app.api.deps import get_settings
        from app.api.routers.uploads import _exceeds_bounds

        message = _exceeds_bounds(probe, get_settings())
        assert message is not None
        assert fragment in message

    def test_a_normal_video_is_within_every_bound(self) -> None:
        from app.api.deps import get_settings
        from app.api.routers.uploads import _exceeds_bounds

        normal = {"ok": True, "width": 1920, "height": 1080, "fps": 25, "frames": 25 * 600}
        assert _exceeds_bounds(normal, get_settings()) is None

    def test_missing_probe_values_are_not_treated_as_breaches(self) -> None:
        """OpenCV reports 0 fps for plenty of files it decodes correctly.

        Refusing those would reject readable footage an operator can see plays
        elsewhere, which is the worse error.
        """
        from app.api.deps import get_settings
        from app.api.routers.uploads import _exceeds_bounds

        assert _exceeds_bounds({"ok": True}, get_settings()) is None
        assert (
            _exceeds_bounds(
                {"ok": True, "width": 1920, "height": 1080, "fps": 0, "frames": 0},
                get_settings(),
            )
            is None
        )

    def test_the_two_unreadable_messages_are_distinct(self) -> None:
        """FS-802 lists them separately, so they must not collapse into one string.

        "No video stream found" and "File is corrupt or unreadable" send an operator
        to different places — a bad export versus damaged bytes — and the probe
        chooses between them on whether the container opened with real dimensions.
        """
        from app.api.routers.uploads import CORRUPT, NO_VIDEO_STREAM

        assert NO_VIDEO_STREAM == "No video stream found"
        assert CORRUPT != NO_VIDEO_STREAM

    def test_an_mpeg4_file_is_refused_by_codec(self, client: Any, tmp_path: Path) -> None:
        """FS-802 allows H.264/HEVC only; OpenCV's mp4v writer produces MPEG-4."""
        import cv2
        import numpy as np

        from app.api.routers.uploads import BAD_FORMAT

        path = tmp_path / "mpeg4.mp4"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 12, (64, 48))
        for index in range(24):
            writer.write(np.full((48, 64, 3), index * 8 % 255, np.uint8))
        writer.release()
        response = client.post(
            "/api/uploads", files={"file": ("mpeg4.mp4", path.read_bytes(), "video/mp4")}
        )
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == BAD_FORMAT

    def test_a_real_h264_video_is_accepted_and_listed(self, client: Any, tmp_path: Path) -> None:
        import subprocess

        path = tmp_path / "real.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=128x96:rate=12:duration=2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(path),
            ],
            check=True,
        )
        response = client.post(
            "/api/uploads", files={"file": ("real.mp4", path.read_bytes(), "video/mp4")}
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["status"] == "QUEUED" and body["progress"] == 0.0
        assert body["eta_seconds"] is None, "no ETA is invented before processing starts"
        assert any(item["id"] == body["id"] for item in client.get("/api/uploads").json())
        assert client.get(f"/api/uploads/{body['id']}/result").status_code == 409
        assert client.post(f"/api/uploads/{body['id']}/cancel").json()["status"] == "CANCELLED"
        assert client.post(f"/api/uploads/{body['id']}/cancel").status_code == 409


class TestSystem:
    def test_health_reports_the_model_validation_state(self, client: Any) -> None:
        """The dashboard's bring-up banner is driven by exactly this field."""
        self._clear_loaded_model()
        body = client.get("/api/health").json()
        assert body["db"] is True
        assert body["bring_up_model"] is True
        assert body["model_version_name"] is None

    # ── SAC-103: the model /api/health reports is the one the WORKER loaded ──────────
    #
    # These exercise the real worker→API channel end to end: the worker helper writes the
    # loaded-model key into the same Redis it beats on, and the health endpoint reads it.
    # The key is global and persistent, so each case clears it first and the class cleans
    # up after — otherwise a leftover key would make the validation-state test above lie.

    @staticmethod
    def _redis() -> Any:
        from app.core.redisbus import make_redis

        return make_redis(os.environ["REDIS_URL"])

    def _clear_loaded_model(self) -> None:
        from app.core.heartbeat import LOADED_MODEL_KEY

        self._redis().delete(LOADED_MODEL_KEY)

    def test_health_reports_the_model_the_worker_loaded(self, client: Any) -> None:
        """The normal case: the counting model built successfully, so health names it,
        fallback False. `sack-detector-cuval-v1` is the trained model the workers run."""
        from app.core.heartbeat import publish_loaded_model

        self._clear_loaded_model()
        try:
            publish_loaded_model(self._redis(), "sack-detector-cuval-v1", False)
            body = client.get("/api/health").json()
            assert body["model_version_name"] == "sack-detector-cuval-v1"
            assert body["model_fallback_active"] is False
        finally:
            self._clear_loaded_model()

    def test_health_surfaces_a_degraded_fallback_a_worker_reported(self, client: Any) -> None:
        """If a worker ever reports a DEGRADED fallback (`model_fallback_active=True`), health
        surfaces it — the one bit an operator can read nowhere else. With a single counting
        model nothing publishes True today, but the endpoint must faithfully echo the channel."""
        from app.core.heartbeat import publish_loaded_model

        self._clear_loaded_model()
        try:
            publish_loaded_model(self._redis(), "sack-detector-cuval-v1", True)
            body = client.get("/api/health").json()
            assert body["model_version_name"] == "sack-detector-cuval-v1"
            assert body["model_fallback_active"] is True
        finally:
            self._clear_loaded_model()

    def test_health_answers_cleanly_when_no_worker_has_reported(self, client: Any) -> None:
        """A fresh stack with no worker running must still return, not crash.

        Nothing published, no active model configured (the fixture clears the registry):
        health falls back to the configured name (None here) and reports fallback False.
        """
        self._clear_loaded_model()
        response = client.get("/api/health")
        assert response.status_code == 200
        body = response.json()
        assert body["model_version_name"] is None
        assert body["model_fallback_active"] is False

    def test_a_camera_with_no_worker_is_reported_offline_not_ok(self, client: Any) -> None:
        """The archetype this field exists for: green dots while nothing is counting.

        `Camera.status` is written by the worker. If no worker is running, the row
        keeps whatever it last said — "OK" from the registration probe — and the
        dashboard shows a healthy camera that nobody is decoding. Health reports the
        heartbeat, and no heartbeat means OFFLINE.
        """
        _, camera_id, _ = make_session(client.factory)
        body = client.get("/api/health").json()
        entry = next(row for row in body["cameras"] if row["id"] == camera_id)

        # No worker has beaten in this test environment, so:
        assert entry["status"] == "OFFLINE"
        assert any("nothing is being counted" in banner for banner in entry["banners"])
        assert body["workers"][f"camera-worker:{camera_id}"] is False
        assert body["workers"]["session-manager"] is False

    def test_worker_liveness_is_reported_per_service(self, client: Any) -> None:
        body = client.get("/api/health").json()
        # Every service the operator needs to know about is named, so a missing one
        # cannot be an absence nobody notices.
        assert "session-manager" in body["workers"]
        assert "camera-supervisor" in body["workers"]

    def test_health_lists_cameras_with_their_banners(self, client: Any) -> None:
        _, camera_id, _ = make_session(client.factory)
        with client.factory() as db:
            camera = db.get(Camera, camera_id)
            camera.status = "OFFLINE"
            camera.below_floor = True
            db.commit()
        entry = next(c for c in client.get("/api/health").json()["cameras"] if c["id"] == camera_id)
        assert entry["status"] == "OFFLINE"
        assert "Camera Offline — Sack Count May Be Incomplete" in entry["banners"]
        assert "Below recommended quality — accuracy not warranted" in entry["banners"]

    def test_storage_reports_a_threshold_level(self, client: Any) -> None:
        body = client.get("/api/storage").json()
        assert body["level"] in ("OK", "WARN", "ALERT", "STOP")
        assert body["total_bytes"] > 0

    def test_areas_can_be_created_and_a_duplicate_is_refused(self, client: Any) -> None:
        name = f"Bay {uuid4().hex[:6]}"
        assert client.post("/api/areas", json={"name": name}).status_code == 201
        assert client.post("/api/areas", json={"name": name}).status_code == 409

    def test_area_mode_switches_the_open_session(self, client: Any) -> None:
        area_id, _, _ = make_session(client.factory)
        client.post("/api/sessions/start", json={"area_id": area_id})
        assert client.put(f"/api/areas/{area_id}/mode", json={"mode": "MANUAL"}).status_code == 200
        open_session = next(
            row
            for row in client.get("/api/sessions", params={"status": "ACTIVE"}).json()["items"]
            if row["area_id"] == area_id
        )
        assert open_session["mode"] == "MANUAL"

    def test_the_openapi_document_covers_every_documented_endpoint(self, client: Any) -> None:
        paths = set(client.get("/api/openapi.json").json()["paths"])
        for expected in (
            "/api/areas",
            "/api/cameras",
            "/api/cameras/{camera_id}/calibration",
            "/api/sessions",
            "/api/sessions/start",
            "/api/sessions/{session_id}",
            "/api/sessions/{session_id}/corrections",
            "/api/alerts",
            "/api/alerts/{alert_id}/review",
            "/api/uploads",
            "/api/media/{asset_id}",
            "/api/health",
            "/api/storage",
            "/stream/{camera_id}.mjpeg",
        ):
            assert expected in paths, f"{expected} is missing from the API"


class TestCorrectionTiming:
    def test_a_correction_on_a_still_loading_session_is_refused(self, client: Any) -> None:
        """FS-1001 applies a correction to a COMPLETED session, and it is not red tape.

        `corrected_count` is what every "final count" reader uses — the History
        filter, the row display, the docket. Setting it while sacks are still going on
        freezes the quoted figure at a number the load has already passed: the AI's net
        climbs to 120 and the session reports 92 for ever, both correct as of different
        moments with nothing on screen to say so.
        """
        _, _, session_id = make_session(client.factory)
        with client.factory() as db:
            db.get(SessionRow, session_id).status = "ACTIVE"
            db.commit()

        response = client.post(f"/api/sessions/{session_id}/corrections", json={"corrected_net": 5})
        assert response.status_code == 409
        assert "still moving" in response.json()["detail"]

        with client.factory() as db:
            assert db.get(SessionRow, session_id).corrected_count is None

    def test_a_correction_on_a_finished_session_is_accepted(self, client: Any) -> None:
        _, _, session_id = make_session(client.factory)  # seeded COMPLETED
        assert (
            client.post(
                f"/api/sessions/{session_id}/corrections", json={"corrected_net": 5}
            ).status_code
            == 201
        )


class TestStorageEndpoint:
    def test_an_unmeasurable_volume_is_a_503_not_a_500(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The badge is the only place an operator learns the disk is filling.

        A 500 leaves it frozen at its last good value, so a lost media volume — the
        thing that stops recording and uploads entirely — surfaces nowhere at all.
        """
        import shutil as shutil_module

        def gone(_path: Any) -> Any:
            raise OSError("no such device")

        monkeypatch.setattr(shutil_module, "disk_usage", gone)
        response = client.get("/api/storage")
        assert response.status_code == 503
        assert "could not be measured" in response.json()["detail"]["error"]

    def test_the_level_comes_from_the_shared_ladder(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One implementation of FS-905, not two that agree by coincidence.

        Two mutations of the endpoint's own copy — never returning STOP, never
        returning WARN — survived the whole suite, because nothing pinned the
        boundaries here to the ones the retention worker and the upload guard use.
        """
        import shutil as shutil_module

        monkeypatch.setattr(
            shutil_module,
            "disk_usage",
            lambda _p: type("U", (), {"total": 1000, "used": 960, "free": 40})(),
        )
        assert client.get("/api/storage").json()["level"] == "STOP"

        monkeypatch.setattr(
            shutil_module,
            "disk_usage",
            lambda _p: type("U", (), {"total": 1000, "used": 850, "free": 150})(),
        )
        assert client.get("/api/storage").json()["level"] == "WARN"


class TestFixedBedCalibration:
    """FS-103c/FS-308 — drawing the bed, for cameras that never see a whole truck.

    Tested through the API because the storage round-trip is where this can silently
    revert: a `fixed_bed_zone` accepted and then dropped puts the camera back on
    FS-306, which on a bed-mounted camera counts zero with a perfect detector.
    """

    ZONE = [[0.05, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]]
    BED = [[0.12, 0.32], [0.93, 0.26], [0.97, 0.95], [0.06, 0.97]]

    def test_a_drawn_bed_is_stored_and_survives_the_round_trip(self, client: Any) -> None:
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": self.ZONE,
                "bed_band": {"y1": 0.30, "y2": 0.90},
                "fixed_bed_zone": self.BED,
            },
        )
        assert response.status_code == 200
        stored = response.json()["calibration"]["current"]
        assert stored["fixed_bed_zone"] == self.BED

        # And the worker's own reader turns it back into a usable pixel zone.
        from app.vision.pipeline import Calibration

        pixels = Calibration.from_normalised(
            [(x, y) for x, y in stored["loading_zone"]],
            (stored["bed_band"]["y1"], stored["bed_band"]["y2"]),
            width=352,
            height=288,
            fixed_bed_zone=[(x, y) for x, y in stored["fixed_bed_zone"]],
        )
        assert pixels.uses_fixed_bed is True

    def test_omitting_it_keeps_fs306(self, client: Any) -> None:
        """The default must not change for cameras that see whole trucks."""
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": self.ZONE, "bed_band": {"y1": 0.30, "y2": 0.90}},
        )
        assert response.status_code == 200
        assert response.json()["calibration"]["current"]["fixed_bed_zone"] is None

    def test_a_half_drawn_bed_is_refused(self, client: Any) -> None:
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": self.ZONE,
                "bed_band": {"y1": 0.30, "y2": 0.90},
                "fixed_bed_zone": [[0.1, 0.1], [0.2, 0.2]],
            },
        )
        assert response.status_code == 422
        assert "at least 3 points" in response.json()["detail"]

    def test_a_bed_too_small_to_hold_a_sack_is_refused(self, client: Any) -> None:
        """The same silent-zero guard the loading zone has, on the region that counts."""
        _, camera_id, _ = make_session(client.factory)
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": self.ZONE,
                "bed_band": {"y1": 0.30, "y2": 0.90},
                "fixed_bed_zone": [[0.10, 0.10], [0.11, 0.10], [0.11, 0.11], [0.10, 0.11]],
            },
        )
        assert response.status_code == 422
        assert "count nothing" in response.json()["detail"]

    # ── What fixed-bed mode does NOT fix ───────────────────────────────────
    #
    # It supplies the counting region. It does not supply a vehicle, and BR-11
    # opens a session when a sack is seen inside a *detected vehicle*. An area
    # made only of bed-mounted cameras therefore counts correctly and can never
    # auto-start — every count has nowhere to go. Left unsaid that is the same
    # silent zero one layer up, so the area says so and the Settings screen
    # renders it next to the Auto button.

    def _area_of(self, client: Any, area_id: int) -> dict:
        return next(a for a in client.get("/api/areas").json() if a["id"] == area_id)

    def test_an_area_of_bed_cameras_reports_that_auto_start_cannot_work(self, client: Any) -> None:
        area_id, camera_id, _ = make_session(client.factory)
        assert self._area_of(client, area_id)["auto_sessions_possible"] is True

        client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": self.ZONE,
                "bed_band": {"y1": 0.30, "y2": 0.90},
                "fixed_bed_zone": self.BED,
            },
        )
        assert self._area_of(client, area_id)["auto_sessions_possible"] is False

    def test_one_camera_that_sees_the_vehicle_is_enough(self, client: Any) -> None:
        """The limit is the area's, not the camera's: a second camera watching the
        bay opens the session and the bed camera keeps counting into it."""
        from app.models import Camera

        area_id, camera_id, _ = make_session(client.factory)
        client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": self.ZONE,
                "bed_band": {"y1": 0.30, "y2": 0.90},
                "fixed_bed_zone": self.BED,
            },
        )
        assert self._area_of(client, area_id)["auto_sessions_possible"] is False

        with client.factory() as db:
            db.add(
                Camera(
                    area_id=area_id,
                    name="bay-wide",
                    stream_url="rtsp://example/wide",
                    is_primary=False,
                )
            )
            db.commit()
        assert self._area_of(client, area_id)["auto_sessions_possible"] is True

    def test_a_fresh_area_is_not_warned_about_cameras_it_does_not_have(self, client: Any) -> None:
        """Otherwise every new install opens on a warning about a limitation that
        does not apply yet, and warnings that are always on get ignored."""
        created = client.post("/api/areas", json={"name": f"fresh-{uuid4().hex[:8]}"})
        assert created.status_code == 201
        assert created.json()["auto_sessions_possible"] is True


class TestRemovingACamera:
    """SAC-43: there was no way to delete a camera.

    Reported from the deployed VM, where a camera created to hold a calibration
    pointed at `file:///…mp4`. `RtspSource` refuses a non-RTSP scheme, so its worker
    died on every restart: a row that was permanently OFFLINE, permanently red, and
    permanently un-removable.
    """

    @staticmethod
    def _allow_probe(monkeypatch) -> None:  # noqa: ANN001
        """The create endpoint opens the stream before it saves (FS-101). No RTSP
        server exists here, so the probe is faked exactly as every other camera test
        in this file fakes it."""
        from app.vision import stream

        monkeypatch.setattr(
            stream,
            "probe_stream",
            lambda url, **kwargs: {"ok": True, "width": 1920, "height": 1080, "fps": 25.0},
        )

    def test_a_camera_can_be_deleted(self, client, monkeypatch) -> None:  # noqa: ANN001
        self._allow_probe(monkeypatch)
        area = client.post("/api/areas", json={"name": "Bay D"}).json()
        made = client.post(
            "/api/cameras",
            json={
                "name": "Wrong URL",
                "area_id": area["id"],
                "stream_url": "rtsp://probe-ok/stream",
                "is_primary": True,
            },
        )
        assert made.status_code == 201, made.text
        camera_id = made.json()["id"]
        assert client.delete(f"/api/cameras/{camera_id}").status_code == 204
        assert all(c["id"] != camera_id for c in client.get("/api/cameras").json())

    def test_deleting_a_camera_that_is_gone_is_a_404(self, client) -> None:  # noqa: ANN001
        assert client.delete("/api/cameras/999999").status_code == 404

    def test_deleting_the_primary_promotes_a_survivor(self, client, monkeypatch) -> None:  # noqa: ANN001
        self._allow_probe(monkeypatch)
        """FS-501. An area with no Primary commits NO counts, while every remaining
        camera still shows a green dot — the silent zero this project keeps meeting.
        """
        area = client.post("/api/areas", json={"name": "Bay E"}).json()
        first = client.post(
            "/api/cameras",
            json={
                "name": "Cam one",
                "area_id": area["id"],
                "stream_url": "rtsp://probe-ok/one",
                "is_primary": True,
            },
        ).json()
        second = client.post(
            "/api/cameras",
            json={
                "name": "Cam two",
                "area_id": area["id"],
                "stream_url": "rtsp://probe-ok/two",
                "is_primary": False,
            },
        ).json()
        assert client.delete(f"/api/cameras/{first['id']}").status_code == 204
        survivor = next(c for c in client.get("/api/cameras").json() if c["id"] == second["id"])
        assert survivor["is_primary"] is True, "the area would count nothing"

    def test_removing_a_camera_that_has_counted_keeps_its_history(self, client) -> None:  # noqa: ANN001
        """SAC-124. A camera that HAS counted is removable, and its count records survive.

        It used to be refused with a 409 (and a watching camera with only a quality alert
        was refused the same way). Now the camera row goes and everything it produced stays:
        the per-camera tally that answers "which camera counted these", the audit events a
        correction is argued against, and the alerts raised about it. Read back, the tally
        falls to "Camera <id>" — the number standing in for the name that is gone.
        """
        from app.models import SessionCameraCount

        _area_id, camera_id, session_id = make_session(client.factory)
        # A per-camera tally, so the finished load attributes part of its count to this camera.
        with client.factory() as db:
            db.add(
                SessionCameraCount(
                    session_id=session_id, camera_id=camera_id, loaded_count=6, removed_count=0
                )
            )
            db.commit()

        # Deletes cleanly, though it has a tally, an event and an alert against it.
        assert client.delete(f"/api/cameras/{camera_id}").status_code == 204
        assert all(c["id"] != camera_id for c in client.get("/api/cameras").json())

        # The count records survive, still carrying this camera_id.
        with client.factory() as db:
            assert (
                db.execute(
                    sa.select(SessionCameraCount.net_count).where(
                        SessionCameraCount.camera_id == camera_id
                    )
                ).scalar_one()
                == 6
            )
            assert (
                db.execute(
                    sa.select(sa.func.count())
                    .select_from(CountEvent)
                    .where(CountEvent.camera_id == camera_id)
                ).scalar_one()
                == 1
            )

        # And the load still says which camera counted its sacks — by number now the name
        # is gone. This is the OUTER-JOIN fallback the whole change rests on.
        detail = client.get(f"/api/sessions/{session_id}").json()
        tally = next(row for row in detail["per_camera"] if row["camera_id"] == camera_id)
        assert tally["camera_name"] == f"Camera {camera_id}"
        assert tally["net_count"] == 6


class TestTheCameraReportsItsAnalysisRate:
    """SAC-45: the rate a camera is actually analysed at, and the warning it earns.

    Here rather than in test_analysis_rate.py because the `client` fixture lives here,
    and these two are specifically about what the HTTP response says.
    """

    @staticmethod
    def _camera(client: Any, monkeypatch: Any, name: str, fps: float | None) -> int:
        """Create through the API, then set the measured rate the way a worker does.

        Only a running worker writes `analysis_fps`, and there is no worker in a test,
        so the value is written straight to the row — the alternative would be an
        endpoint that lets a client claim a rate it has not measured.
        """
        from app.vision import stream

        monkeypatch.setattr(
            stream,
            "probe_stream",
            lambda url, **kwargs: {"ok": True, "width": 1920, "height": 1080, "fps": 25.0},
        )
        area = client.post("/api/areas", json={"name": f"rate-{name}"}).json()
        made = client.post(
            "/api/cameras",
            json={
                "name": name,
                "area_id": area["id"],
                "stream_url": f"rtsp://phone/{name}",
                "is_primary": True,
            },
        )
        assert made.status_code == 201, made.text
        camera_id = int(made.json()["id"])
        from app.api import deps
        from app.models import Camera

        with deps._session_factory()() as db:  # noqa: SLF001
            row = db.get(Camera, camera_id)
            assert row is not None
            row.status = "OK"
            row.analysis_fps = fps
            db.commit()
        return camera_id

    def test_the_rate_is_withheld_when_no_worker_is_running(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """The stored number is whatever the worker last managed before it died.
        Reported as current, it says a camera nobody is decoding is being analysed —
        and it would carry a "counts may be low" warning about a camera counting
        nothing at all, which points the operator at the wrong problem.
        """
        camera_id = self._camera(client, monkeypatch, "stale", 11.5)
        entry = next(row for row in client.get("/api/cameras").json() if row["id"] == camera_id)
        assert entry["status"] == "OFFLINE"
        assert entry["analysis_fps"] is None
        assert not any("Analysing at" in banner for banner in entry["banners"])
        assert any("Camera Offline" in banner for banner in entry["banners"])

    def test_health_reports_the_stored_rate_and_its_warning(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """`/api/health` reports the row as stored — it is the diagnostic surface, and
        the last measured rate is exactly what somebody investigating wants to see."""
        camera_id = self._camera(client, monkeypatch, "slow", 2.0)
        entry = next(
            row for row in client.get("/api/health").json()["cameras"] if row["id"] == camera_id
        )
        assert entry["analysis_fps"] == pytest.approx(2.0)
        low = [banner for banner in entry["banners"] if "Analysing at" in banner]
        assert low, entry["banners"]
        assert "2.0 fps" in low[0]
        # One look, not three: the message multiplies the rate by the FSM's confirm
        # window, and SAC-55 shortened that window to 0.5 s. The number moving with the
        # config is the point — a hard-coded "3 looks" would keep reassuring an operator
        # after the thing it describes had changed.
        assert "1 look" in low[0]

    def test_a_healthy_rate_earns_no_warning(self, client: Any, monkeypatch: Any) -> None:
        camera_id = self._camera(client, monkeypatch, "fast", 12.0)
        entry = next(
            row for row in client.get("/api/health").json()["cameras"] if row["id"] == camera_id
        )
        assert not any("Analysing at" in banner for banner in entry["banners"])

    def test_an_unmeasured_rate_is_not_reported_as_slow(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """None means "no worker has measured this yet". Treating it as 0 would put the
        loudest warning in the product on every camera between creation and first frame.
        """
        camera_id = self._camera(client, monkeypatch, "fresh", None)
        entry = next(
            row for row in client.get("/api/health").json()["cameras"] if row["id"] == camera_id
        )
        assert entry["analysis_fps"] is None
        assert not any("Analysing at" in banner for banner in entry["banners"])

    def test_every_camera_response_carries_its_warnings(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """A field populated on one response and empty on another for the same row is
        worse than one that is always absent: it reads as "this camera is fine now".

        Four endpoints built the response directly and returned `banners: []`, so a
        camera created below the quality floor reported no warning on the response that
        confirmed its creation, and the same field arrived populated a moment later from
        the list endpoint.
        """
        from app.vision import stream

        monkeypatch.setattr(
            stream,
            "probe_stream",
            # Below the 1920x1080 floor, so this camera has something to warn about.
            lambda url, **kwargs: {
                "ok": True,
                "width": 1280,
                "height": 720,
                "fps": 15.0,
                "below_floor": True,
            },
        )
        area = client.post("/api/areas", json={"name": "rate-banners"}).json()
        made = client.post(
            "/api/cameras",
            json={
                "name": "phone",
                "area_id": area["id"],
                "stream_url": "rtsp://phone/banners",
                "is_primary": True,
            },
        )
        assert made.status_code == 201, made.text
        camera_id = made.json()["id"]

        def below_floor_warning(body: dict) -> list[str]:
            return [line for line in body["banners"] if "Below recommended quality" in line]

        assert below_floor_warning(made.json()), made.json()["banners"]
        # And on every other response that returns this camera.
        assert below_floor_warning(
            client.put(f"/api/cameras/{camera_id}", json={"name": "phone 2"}).json()
        )
        assert below_floor_warning(
            client.post(f"/api/cameras/{camera_id}/recording", json={"policy": "OFF"}).json()
        )
        listed = next(row for row in client.get("/api/cameras").json() if row["id"] == camera_id)
        assert below_floor_warning(listed)

    # ── SAC-87: the shared cause, on every camera ──────────────────────────────

    @staticmethod
    def _set_every_rate(rates: dict[int, float | None], default: float | None) -> int:
        """Write every camera's measured rate the way a worker does; return the camera count.

        `default` is for the rows the other tests in this module left behind — the engine is
        module-scoped, so they are still here and still count towards the host's total,
        exactly as they would on a real host.
        """
        from app.api import deps
        from app.models import Camera

        with deps._session_factory()() as db:  # noqa: SLF001
            rows = db.query(Camera).all()
            for row in rows:
                row.analysis_fps = rates.get(int(row.id), default)
            db.commit()
            return len(rows)

    @staticmethod
    def _floor() -> float:
        from app.core.settings import load_settings

        return load_settings().pipeline.min_analysis_fps

    def test_several_slow_cameras_name_their_shared_cause_on_every_one(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """SAC-87. Two cameras at the rates f54c440 measured after the thread split — 3.43 and
        3.27 fps, both under the floor — each carry their own `Analysing at` sentence and then
        ONE further sentence, identical on every camera of the host, naming what they share.
        `/api/health` is the surface that reports stored rates, and the one the guide's §1.2
        sends an operator to.
        """
        from app.vision.health import host_capacity_banner

        first = self._camera(client, monkeypatch, "shared-a", 3.43)
        second = self._camera(client, monkeypatch, "shared-b", 3.27)
        cameras = self._set_every_rate({first: 3.43, second: 3.27}, default=None)
        expected = host_capacity_banner([3.43, 3.27], cameras, self._floor())
        assert expected is not None
        body = client.get("/api/health").json()["cameras"]
        assert len(body) == cameras
        for entry in body:
            assert entry["banners"][-1] == expected, (entry["id"], entry["banners"])
        # The two slow cameras still say so for themselves, first: the symptom, then the cause.
        for camera_id in (first, second):
            entry = next(row for row in body if row["id"] == camera_id)
            assert any("Analysing at" in banner for banner in entry["banners"][:-1])

    def test_the_camera_list_sums_only_the_rates_it_reports(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """`GET /api/cameras` blanks a dead worker's rate, so with no worker beating it has no
        measured total and names no shared cause — the total it would name is one its own rows
        do not show. With every worker reported alive it reports the stored rates and the
        sentence built from exactly those.
        """
        from app.api.routers import system
        from app.vision.health import host_capacity_banner

        first = self._camera(client, monkeypatch, "listed-a", 3.43)
        second = self._camera(client, monkeypatch, "listed-b", 3.27)
        cameras = self._set_every_rate({first: 3.43, second: 3.27}, default=None)
        prefix = f"{cameras} cameras share this host"
        listed = client.get("/api/cameras").json()
        assert len(listed) == cameras
        assert all(row["analysis_fps"] is None for row in listed)
        assert not any(banner.startswith(prefix) for row in listed for banner in row["banners"])
        monkeypatch.setattr(
            system,
            "_worker_liveness",
            lambda _s, ids: dict.fromkeys([f"camera-worker:{cid}" for cid in ids], True),
        )
        listed = client.get("/api/cameras").json()
        expected = host_capacity_banner([3.43, 3.27], cameras, self._floor())
        assert expected is not None and expected.startswith(prefix)
        assert all(row["banners"][-1] == expected for row in listed), listed

    def test_which_responses_add_up_to_the_total_they_name(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """Which of the six endpoints carrying the host sentence report every row it sums.

        The sentence names a total, and only two of the six report every rate that total is
        made of. `GET /api/cameras` and `GET /api/health` return the whole fleet, so their
        total is checkable against the response it arrives on — checked here by adding the
        rates that response reports and reading the total back out of the sentence.

        The four that go through `_one_camera_out` — `POST /api/cameras`,
        `PUT /api/cameras/{id}`, `PUT /api/cameras/{id}/calibration` and
        `POST /api/cameras/{id}/recording` — return ONE row and deliberately name the WHOLE
        HOST's total, which that one row does not add up to. That is what the ticket asked
        for, so it is pinned rather than treated as a defect: the sentence is about the host,
        and the row it arrives on is one camera of it. The check that it really is the host's
        total is that it comes back byte-identical to the sentence `/api/health` puts on every
        camera of the same host.
        """
        import re

        from app.api.routers import system

        def named_total(sentence: str) -> str:
            found = re.search(r"analysed at about ([0-9.]+) fps", sentence)
            assert found is not None, sentence
            return found.group(1)

        first = self._camera(client, monkeypatch, "adds-a", 0.93)
        second = self._camera(client, monkeypatch, "adds-b", 1.00)
        # Above the floor, so it earns no `Analysing at` sentence of its own and still
        # carries the host's: the sentence goes on every camera of the host, not on the
        # slow ones only.
        third = self._camera(client, monkeypatch, "adds-c", 9.00)
        cameras = self._set_every_rate({first: 0.93, second: 1.00, third: 9.00}, default=0.93)
        prefix = f"{cameras} cameras share this host"

        def host_sentence(banners: list[str]) -> str:
            assert banners and banners[-1].startswith(prefix), banners
            return banners[-1]

        # The two that report every row they sum. Every worker is reported alive so that
        # `/api/cameras` keeps its rates; blanked, it names no total at all, which is
        # `test_the_camera_list_sums_only_the_rates_it_reports`.
        monkeypatch.setattr(
            system,
            "_worker_liveness",
            lambda _s, ids: dict.fromkeys([f"camera-worker:{cid}" for cid in ids], True),
        )
        for body in (
            client.get("/api/cameras").json(),
            client.get("/api/health").json()["cameras"],
        ):
            assert len(body) == cameras
            rates = [row["analysis_fps"] for row in body]
            assert all(rate is not None for rate in rates), rates
            for row in body:
                assert named_total(host_sentence(row["banners"])) == f"{sum(rates):.1f}", row
            fast = next(row for row in body if row["id"] == third)
            assert fast["analysis_fps"] == pytest.approx(9.00)
            assert not any("Analysing at" in banner for banner in fast["banners"])
            assert host_sentence(fast["banners"])

        # The four that do not. Same sentence, one row, and the row is not the total.
        fleet = client.get("/api/health").json()["cameras"]
        whole_host = host_sentence(fleet[0]["banners"])
        assert all(host_sentence(row["banners"]) == whole_host for row in fleet)
        zone = [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]]
        for one_row in (
            client.put(f"/api/cameras/{first}", json={"name": "adds-a"}).json(),
            client.put(
                f"/api/cameras/{first}/calibration",
                json={"loading_zone": zone, "bed_band": {"y1": 0.20, "y2": 0.80}},
            ).json(),
            client.post(f"/api/cameras/{first}/recording", json={"policy": "OFF"}).json(),
        ):
            assert one_row["id"] == first
            assert one_row["analysis_fps"] == pytest.approx(0.93)
            assert host_sentence(one_row["banners"]) == whole_host
            # The body reports this one camera's 0.93; the sentence on it names the host's.
            assert named_total(whole_host) != f"{one_row['analysis_fps']:.1f}"

        # `POST /api/cameras` is the fourth, and the one the ticket asked for: the host has
        # just grown, the new row's own rate is unmeasured, and the 201 still names the total.
        area = client.post("/api/areas", json={"name": "adds-up"}).json()
        made = client.post(
            "/api/cameras",
            json={
                "name": "adds-d",
                "area_id": area["id"],
                "stream_url": "rtsp://phone/adds-d",
                "is_primary": True,
            },
        )
        assert made.status_code == 201, made.text
        grown = client.get("/api/health").json()["cameras"]
        assert len(grown) == cameras + 1
        assert made.json()["analysis_fps"] is None
        assert made.json()["banners"][-1].startswith(f"{cameras + 1} cameras share this host")
        assert all(row["banners"][-1] == made.json()["banners"][-1] for row in grown), grown

    def test_adding_a_camera_says_so_on_the_response_that_confirms_it(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """The ticket's ask: say it at the moment of adding, not after a shift of zeros.

        One camera measured at 4.7 fps — the ticket's own one-camera figure — and a second is
        created. The second's rate is still `None`, and the 201 that confirms it already
        carries the host sentence, built from 4.7 against what the fleet now needs.
        """
        from app.vision.health import host_capacity_banner

        only = self._camera(client, monkeypatch, "only", 4.7)
        before = self._set_every_rate({only: 4.7}, default=None)
        area = client.post("/api/areas", json={"name": "rate-second"}).json()
        made = client.post(
            "/api/cameras",
            json={
                "name": "second",
                "area_id": area["id"],
                "stream_url": "rtsp://phone/second",
                "is_primary": True,
            },
        )
        assert made.status_code == 201, made.text
        expected = host_capacity_banner([4.7], before + 1, self._floor())
        assert expected is not None
        assert made.json()["analysis_fps"] is None
        assert made.json()["banners"][-1] == expected, made.json()["banners"]

    def test_a_host_with_rate_to_spare_names_no_shared_cause(
        self, client: Any, monkeypatch: Any
    ) -> None:
        self._camera(client, monkeypatch, "spare-a", 12.0)
        self._camera(client, monkeypatch, "spare-b", 12.0)
        cameras = self._set_every_rate({}, default=12.0)  # every camera at the configured rate
        assert cameras >= 2
        prefix = f"{cameras} cameras share this host"
        for surface in (
            client.get("/api/health").json()["cameras"],
            client.get("/api/cameras").json(),
        ):
            assert not any(
                banner.startswith(prefix) for row in surface for banner in row["banners"]
            ), surface

    def test_the_host_sentence_moves_no_count(self, client: Any, monkeypatch: Any) -> None:
        """SAC-87 is a sack-counting ticket, and this change alters no count.

        A finished load's figures are read; every camera on the host is then put under the
        floor, so the host sentence is on every one of them; the load is read again. Every
        `*_count` field is identical. The sentence is a statement about a count and an input
        to none — `test_the_sentence_is_about_a_count_and_is_an_input_to_none` in
        test_analysis_rate.py pins that structurally; this pins it on the wire.
        """
        from app.vision.health import host_capacity_banner

        def counts(body: dict) -> dict:
            return {key: value for key, value in body.items() if key.endswith("_count")}

        _, _, session_id = make_session(client.factory, loaded=10, removed=1)
        before = counts(client.get(f"/api/sessions/{session_id}").json())
        assert before["net_count"] == 9, before
        self._camera(client, monkeypatch, "neutral-a", 0.93)
        self._camera(client, monkeypatch, "neutral-b", 1.00)
        cameras = self._set_every_rate({}, default=0.93)
        expected = host_capacity_banner([0.93] * cameras, cameras, self._floor())
        assert expected is not None
        fleet = client.get("/api/health").json()["cameras"]
        assert len(fleet) == cameras >= 3
        assert all(entry["banners"][-1] == expected for entry in fleet), fleet
        assert counts(client.get(f"/api/sessions/{session_id}").json()) == before


class TestEndingALoadTellsTheWorkers:
    """SAC-50, the other half of it.

    Refusing a closed session is correct but not sufficient: the operator pressed
    Start Loading and expects the next sack counted, not refused. A camera worker
    learns its session id from `session:assign` and holds it in memory, and these two
    endpoints used to change the row and tell nobody — so after ending one load and
    starting the next, the worker kept committing to the session just closed. On the
    deployed VM that put three counts into a session finalised hours earlier while the
    open one showed zero.
    """

    @staticmethod
    def _assignments(client: Any, monkeypatch: Any, *, end: bool) -> list[dict]:
        import json as _json

        from app.core import redisbus
        from app.services.session_manager import ASSIGNMENT_CHANNEL

        sent: list[tuple[str, str]] = []

        class Spy:
            @staticmethod
            def publish(channel: str, payload: str) -> None:
                sent.append((channel, payload))

        # Patched on the module it is imported FROM: the endpoint imports `make_redis`
        # inside the function, so patching the router's namespace would miss it.
        monkeypatch.setattr(redisbus, "make_redis", lambda _url: Spy())

        area = client.post("/api/areas", json={"name": f"sac50-end-{end}"}).json()
        started = client.post("/api/sessions/start", json={"area_id": area["id"]})
        assert started.status_code == 201, started.text
        if end:
            ended = client.post(f"/api/sessions/{started.json()['id']}/end")
            assert ended.status_code == 200, ended.text
        return [_json.loads(payload) for channel, payload in sent if channel == ASSIGNMENT_CHANNEL]

    def test_starting_a_load_announces_the_new_session(self, client: Any, monkeypatch: Any) -> None:
        published = self._assignments(client, monkeypatch, end=False)
        assert published, "Start Loading published no assignment"
        assert published[-1]["session_id"] > 0, published[-1]

    def test_ending_a_load_announces_that_there_is_none(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """0 means "no session"; the workers already read it that way."""
        published = self._assignments(client, monkeypatch, end=True)
        assert len(published) >= 2, published
        assert published[-1]["session_id"] == 0, published[-1]

    def test_a_broken_redis_does_not_break_the_button(self, client: Any, monkeypatch: Any) -> None:
        """Best effort on purpose: the committer refuses a closed session regardless,
        so a publish failure costs promptness, not correctness — and an operator must
        not get a 500 from End Loading because Redis blinked."""
        from app.core import redisbus

        def explode(_url: str) -> Any:
            raise RuntimeError("redis is down")

        monkeypatch.setattr(redisbus, "make_redis", explode)
        area = client.post("/api/areas", json={"name": "sac50-redis-down"}).json()
        started = client.post("/api/sessions/start", json={"area_id": area["id"]})
        assert started.status_code == 201, started.text
        ended = client.post(f"/api/sessions/{started.json()['id']}/end")
        assert ended.status_code == 200, ended.text
