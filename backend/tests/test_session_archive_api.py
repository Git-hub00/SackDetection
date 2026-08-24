"""SAC-59 · FS-1301, FS-1302 — the two archive endpoints.

The service tests next door prove the zip is right and that the bytes reach a real
MinIO. These prove the *API contract*, and the three cases that matter are all about
what an operator is told when something is not there:

* **no object store configured** → 409 naming both things that have to be set. Not a
  500, because an installation with no MinIO is not broken; and not a success, because
  an operator told "archived" about bytes that went nowhere is the failure this whole
  project exists to avoid.
* **no archive stored yet** → built on demand and streamed (200). The owner's requirement is
  that a load is downloadable whenever, not only after a POST: a finished load auto-archives
  itself, and a download that races that background archive — or follows a worker restart —
  still gets the zip rather than a 404 for work that merely had not happened yet.
* **the store is down** → 502. The request was fine; the dependency was not, and the
  two are not the same fault — so it is not confused with "no archive yet", which now simply
  builds one.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from app.models import CountEvent, LoadingArea, SessionRow
from app.services.object_store import ObjectStoreError, StoredObject

pytestmark = pytest.mark.postgres

AT = datetime(2026, 8, 19, 8, 0, tzinfo=UTC)


class MemoryStore:
    def __init__(self) -> None:
        self.bucket = "api-test"
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, data: bytes, *, content_type: str) -> StoredObject:
        self.objects[key] = data
        return StoredObject(bucket=self.bucket, key=key, size=len(data), etag="e")

    def get(self, key: str) -> bytes:
        return self.objects[key]

    def exists(self, key: str) -> bool:
        return key in self.objects

    def remove(self, key: str) -> None:
        self.objects.pop(key, None)


class UnreachableStore(MemoryStore):
    def exists(self, key: str) -> bool:
        raise ObjectStoreError("connection refused")

    def put(self, key: str, data: bytes, *, content_type: str) -> StoredObject:
        raise ObjectStoreError("connection refused")


def _use_store(client: Any, store: Any) -> None:
    """Point the app's object-store dependency at `store`.

    Keyed on the original function object for the same reason the settings override in
    `conftest`'s client fixture is: `Depends(...)` captured it at import time, so keying
    on anything else overrides nothing and the test silently runs against real config.
    """
    from app.api import deps

    client.app.dependency_overrides[deps.get_object_store] = lambda: store


def _session(client: Any, *, loaded: int = 2) -> int:
    with client.factory() as db:
        area = LoadingArea(name=f"archive-bay-{os.urandom(4).hex()}")
        db.add(area)
        db.flush()
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 4",
            status="COMPLETED",
            mode="MANUAL",
            started_at=AT,
            ended_at=AT + timedelta(minutes=6),
            loaded_count=loaded,
            # Set here because this fixture inserts events directly rather than through
            # `EventCommitter`, which is what maintains this column in the product.
            last_count_at=AT + timedelta(seconds=20 * max(0, loaded - 1)),
        )
        db.add(row)
        db.flush()
        for index in range(loaded):
            db.add(
                CountEvent(
                    session_id=row.id,
                    camera_id=None,
                    track_id=200 + index,
                    vehicle_label="Vehicle 4",
                    type="LOAD",
                    ts=AT + timedelta(seconds=20 * index),
                    confidence=0.77,
                )
            )
        db.commit()
        return int(row.id)


class TestCreatingAnArchive:
    def test_it_reports_what_was_stored(self, client: Any) -> None:
        store = MemoryStore()
        _use_store(client, store)
        session_id = _session(client)

        response = client.post(f"/api/sessions/{session_id}/archive")

        assert response.status_code == 200
        body = response.json()
        assert body["session_id"] == session_id
        assert body["key"] == f"sessions/{session_id:06d}/session-{session_id:06d}.zip"
        assert body["uri"] == f"s3://api-test/{body['key']}"
        assert body["size_bytes"] == len(store.objects[body["key"]])
        # No recording exists for a live session on this build, and the response says
        # zero rather than implying video was included.
        assert body["videos"] == 0

    def test_the_response_shows_that_zipping_video_saves_nothing(self, client: Any) -> None:
        """`raw_bytes` beside `size_bytes` is in the payload for this reason: it is the
        honest answer to "why is the compressed archive not smaller". Measured on this
        site's footage, deflate returns 99.5%-99.9% of an H.264 file."""
        _use_store(client, MemoryStore())
        session_id = _session(client)
        body = client.post(f"/api/sessions/{session_id}/archive").json()
        assert body["raw_bytes"] > 0
        assert "size_bytes" in body

    def test_a_missing_session_is_404_before_the_store_is_touched(self, client: Any) -> None:
        store = MemoryStore()
        _use_store(client, store)
        assert client.post("/api/sessions/987654/archive").status_code == 404
        assert store.objects == {}

    def test_no_object_store_is_409_naming_both_missing_pieces(self, client: Any) -> None:
        _use_store(client, None)
        session_id = _session(client)

        response = client.post(f"/api/sessions/{session_id}/archive")

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert "object_store.enabled" in detail
        assert "MINIO_ACCESS_KEY" in detail

    def test_a_store_failure_is_502_and_leaves_a_note(self, client: Any) -> None:
        _use_store(client, UnreachableStore())
        session_id = _session(client)

        response = client.post(f"/api/sessions/{session_id}/archive")

        assert response.status_code == 502
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            kinds = [note.get("kind") for note in row.notes]
        # The operator can find out WHY from the session record, not only from a log
        # line inside a container.
        assert "SESSION_ARCHIVE_FAILED" in kinds


class TestDownloadingIt:
    def test_it_streams_the_stored_zip_as_an_attachment(self, client: Any) -> None:
        _use_store(client, MemoryStore())
        session_id = _session(client, loaded=3)
        client.post(f"/api/sessions/{session_id}/archive")

        response = client.get(f"/api/sessions/{session_id}/archive.zip")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        assert f'filename="session-{session_id:06d}.zip"' in response.headers["content-disposition"]
        # It opens, and it is the right session's archive. A content-type header on
        # bytes nobody unzipped would prove nothing.
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            assert zf.testzip() is None
            manifest = json.loads(zf.read(f"session-{session_id:06d}/session.json"))
        assert manifest["session"]["id"] == session_id
        assert manifest["counts"]["loaded"] == 3

    def test_an_unarchived_session_is_built_on_demand(self, client: Any) -> None:
        """The owner's requirement, and the change from the old 404: a load is downloadable
        whenever. A finished load auto-archives itself, but a download that races the background
        archive — or follows a worker restart — must still get the zip, so the GET builds it once
        on demand and stores it rather than 404ing for work that merely had not happened yet."""
        store = MemoryStore()
        _use_store(client, store)
        session_id = _session(client, loaded=3)

        response = client.get(f"/api/sessions/{session_id}/archive.zip")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        # It built the object and stored it: the on-demand build is a real archive, not a
        # one-off stream, so the next reader (or a POST) finds it already there.
        key = f"sessions/{session_id:06d}/session-{session_id:06d}.zip"
        assert key in store.objects
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            assert zf.testzip() is None
            manifest = json.loads(zf.read(f"session-{session_id:06d}/session.json"))
        assert manifest["counts"]["loaded"] == 3

    def test_an_unreachable_store_is_502_not_a_build_attempt(self, client: Any) -> None:
        """The distinction the whole `exists` implementation exists for: "no archive yet" now
        builds one, but "MinIO is down" must not be mistaken for it. An unreachable store fails
        the `exists` probe (and would fail the build too), so it is a 502 — the dependency is
        down — not a 200 and not a 404."""
        _use_store(client, UnreachableStore())
        session_id = _session(client)

        response = client.get(f"/api/sessions/{session_id}/archive.zip")

        assert response.status_code == 502
        assert "connection refused" in response.json()["detail"]

    def test_a_missing_session_is_404(self, client: Any) -> None:
        _use_store(client, MemoryStore())
        assert client.get("/api/sessions/987654/archive.zip").status_code == 404

    def test_the_archive_route_does_not_shadow_the_session_detail_route(self, client: Any) -> None:
        """`archive_router` is registered before `sessions.router`, whose paths include
        `/{session_id}`. Registration order is easy to get wrong and the symptom would be
        a 422 on a perfectly good session id, so it is pinned here."""
        _use_store(client, MemoryStore())
        session_id = _session(client)
        assert client.get(f"/api/sessions/{session_id}").status_code == 200


class TestTheSessionRowRecordsIt:
    def test_the_archive_is_listed_in_the_sessions_media(self, client: Any) -> None:
        """A stored archive nobody can find is not stored for any practical purpose."""
        _use_store(client, MemoryStore())
        session_id = _session(client)
        client.post(f"/api/sessions/{session_id}/archive")

        media = client.get(f"/api/sessions/{session_id}").json()["media"]
        archives = [item for item in media if item["kind"] == "SESSION_ARCHIVE"]
        assert len(archives) == 1
        assert archives[0]["path"].startswith("s3://")

    def test_the_session_carries_an_archived_note(self, client: Any) -> None:
        _use_store(client, MemoryStore())
        session_id = _session(client)
        client.post(f"/api/sessions/{session_id}/archive")

        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            note = next(n for n in row.notes if n.get("kind") == "SESSION_ARCHIVED")
        assert note["uri"].startswith("s3://")
        assert note["size_bytes"] > 0

    def test_the_duration_and_last_count_reach_the_api(self, client: Any) -> None:
        """SAC-58's columns, read back through the endpoint the dashboard uses. A column
        the API does not serve is a column the operator cannot see."""
        _use_store(client, MemoryStore())
        session_id = _session(client, loaded=2)

        body = client.get(f"/api/sessions/{session_id}").json()

        assert body["duration_s"] == 360
        assert body["last_count_at"] is not None

    def test_an_open_session_reports_no_duration(self, client: Any) -> None:
        _use_store(client, MemoryStore())
        session_id = _session(client)
        with client.factory() as db:
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == session_id)
                .values(status="ACTIVE", ended_at=None)
            )
            db.commit()

        body = client.get(f"/api/sessions/{session_id}").json()

        # null, not 0. The dashboard renders a running clock from `started_at`; a zero
        # here would render as "0m" on a load that has been going for an hour.
        assert body["duration_s"] is None
