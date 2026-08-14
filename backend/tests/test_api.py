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

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.models import Alert, Camera, Correction, CountEvent, LoadingArea, MediaAsset, SessionRow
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
    settings = deps.load_settings().model_copy(update={"media_root": str(media)})
    factory = make_session_factory(engine)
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
        _, _, session_id = make_session(client.factory)
        client.post(f"/api/sessions/{session_id}/corrections", json={"corrected_net": 11})
        client.post(f"/api/sessions/{session_id}/corrections", json={"corrected_net": 13})
        detail = client.get(f"/api/sessions/{session_id}").json()
        assert [c["corrected_net"] for c in detail["corrections"]] == [11, 13]
        assert [c["original_net"] for c in detail["corrections"]] == [9, 9]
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
            json={"loading_zone": [[0, 0], [10, 10]], "bed_band": {"y1": 100, "y2": 200}},
        )
        assert response.status_code == 422
        assert "at least 3" in response.json()["detail"]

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
        zone = [[0, 0], [100, 0], [100, 100], [0, 100]]
        first = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": zone, "bed_band": {"y1": 20, "y2": 80}},
        )
        assert first.status_code == 200
        second = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": zone, "bed_band": {"y1": 25, "y2": 85}},
        )
        calibration = second.json()["calibration"]
        assert calibration["current"]["bed_band"]["y1"] == 25
        assert len(calibration["history"]) == 1, "the previous version is kept (FS-103)"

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


class TestAlerts:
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


class TestUploads:
    def test_an_unsupported_container_gets_the_exact_fs802_message(self, client: Any) -> None:
        from app.api.routers.uploads import BAD_CONTAINER

        response = client.post(
            "/api/uploads", files={"file": ("clip.wmv", b"x" * 32, "video/x-ms-wmv")}
        )
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == BAD_CONTAINER
        assert BAD_CONTAINER == "Unsupported file type. Use MP4, MKV, AVI or MOV."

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
        from app.api.routers.uploads import NOT_VIDEO

        response = client.post(
            "/api/uploads", files={"file": ("fake.mp4", b"not a video at all", "video/mp4")}
        )
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == NOT_VIDEO

    def test_an_mpeg4_file_is_refused_by_codec(self, client: Any, tmp_path: Path) -> None:
        """FS-802 allows H.264/HEVC only; OpenCV's mp4v writer produces MPEG-4."""
        import cv2
        import numpy as np

        from app.api.routers.uploads import BAD_CODEC

        path = tmp_path / "mpeg4.mp4"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 12, (64, 48))
        for index in range(24):
            writer.write(np.full((48, 64, 3), index * 8 % 255, np.uint8))
        writer.release()
        response = client.post(
            "/api/uploads", files={"file": ("mpeg4.mp4", path.read_bytes(), "video/mp4")}
        )
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == BAD_CODEC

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
        body = client.get("/api/health").json()
        assert body["db"] is True
        assert body["bring_up_model"] is True
        assert body["model_version_name"] is None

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
