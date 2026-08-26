"""SAC-59 · FS-1301, FS-1302, FS-1303 — the session archive, against a real MinIO.

The fake-store tests in this file cover the zip's *contents*; the ones marked
`minio` run against a **real MinIO server**, because the whole reason this feature
exists is that the bytes end up somewhere other than this box's disk, and an in-memory
double cannot demonstrate that. A store test that only ever talks to a dict is testing
the dict.

Set `MINIO_TEST_ENDPOINT` (plus `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`) and the real
tests run; leave it unset and they skip loudly rather than silently passing.

What is deliberately asserted, and why each one is here:

* the zip **opens** and every member is readable — `testzip()`, not a byte count. A
  truncated archive has a plausible size.
* `events.csv` contains the same events the counters were built from. The counts are a
  cache of the event log (DR-103), and an archive that carried the cache without the log
  would be undisputable in the wrong direction.
* a session with **no video** produces an archive whose README says so. The failure being
  ruled out is an operator opening a zip, finding no video, and not knowing whether the
  recording never happened or the archive is broken.
* the row that points at the object is written **after** the object exists.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import CountEvent, LoadingArea, MediaAsset, SessionRow
from app.services.object_store import ObjectStoreError, StoredObject
from app.services.session_archive import (
    ARCHIVE_KIND,
    NOTE_ARCHIVE_FAILED,
    NOTE_ARCHIVED,
    ArchiveError,
    archive_key,
    archive_session,
    build_session_zip,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

AT = datetime(2026, 8, 19, 7, 0, tzinfo=UTC)
MINIO_ENDPOINT = os.environ.get("MINIO_TEST_ENDPOINT", "").strip()
MINIO_KEY = os.environ.get("MINIO_ACCESS_KEY", "").strip()
MINIO_SECRET = os.environ.get("MINIO_SECRET_KEY", "").strip()
# All three, not just the endpoint. Guarding on the endpoint alone let a half-configured
# run reach the fixture and die on `KeyError: 'MINIO_ACCESS_KEY'` — four tracebacks whose
# text is a missing dictionary key, about a person who set one variable out of three. The
# skip reason names what is missing instead, which is the same rule this module applies to
# the store it tests: never report a failure in terms the reader has to decode.
needs_minio = pytest.mark.skipif(
    not (MINIO_ENDPOINT and MINIO_KEY and MINIO_SECRET),
    reason=(
        "set MINIO_TEST_ENDPOINT, MINIO_ACCESS_KEY and MINIO_SECRET_KEY to run the "
        "archive tests against a real MinIO"
    ),
)


# ── Doubles ────────────────────────────────────────────────────────────────


class MemoryStore:
    """Enough of `ObjectStore` to exercise the zip's contents.

    Explicitly NOT the only thing this feature is tested against — see the `minio`
    tests below. It exists so the content assertions do not need a server, not so the
    store can go untested.
    """

    def __init__(self) -> None:
        self.bucket = "test-bucket"
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, data: bytes, *, content_type: str) -> StoredObject:
        self.objects[key] = data
        return StoredObject(bucket=self.bucket, key=key, size=len(data), etag="etag")

    def get(self, key: str) -> bytes:
        return self.objects[key]

    def exists(self, key: str) -> bool:
        return key in self.objects

    def remove(self, key: str) -> None:
        self.objects.pop(key, None)


class BrokenStore(MemoryStore):
    def put(self, key: str, data: bytes, *, content_type: str) -> StoredObject:
        raise ObjectStoreError("the bucket is on fire")


# ── Fixtures ───────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


@pytest.fixture()
def session_with_counts(factory: Any) -> int:
    """A finished load with three counts and one removal, and no video."""
    with factory() as db:
        area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 7",
            status="COMPLETED",
            mode="MANUAL",
            started_at=AT,
            ended_at=AT + timedelta(minutes=9),
            loaded_count=3,
            removed_count=1,
        )
        db.add(row)
        db.flush()
        for index, kind in enumerate(("LOAD", "LOAD", "LOAD", "REMOVE")):
            db.add(
                CountEvent(
                    session_id=row.id,
                    camera_id=None,
                    track_id=100 + index,
                    vehicle_label="Vehicle 7",
                    type=kind,
                    ts=AT + timedelta(seconds=30 * index),
                    confidence=0.8 + index / 100,
                )
            )
        db.commit()
        return int(row.id)


def _members(payload: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        assert zf.testzip() is None, "the archive is corrupt"
        return {name: zf.read(name) for name in zf.namelist()}


# ── The zip itself ─────────────────────────────────────────────────────────


class TestWhatIsInTheZip:
    def test_the_archive_opens_and_carries_the_three_text_members(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        with factory() as db:
            payload, videos, _ = build_session_zip(db, session_with_counts, media_root=tmp_path)
        members = _members(payload)
        prefix = f"session-{session_with_counts:06d}"
        assert videos == 0
        assert set(members) == {
            f"{prefix}/session.json",
            f"{prefix}/events.csv",
            f"{prefix}/README.txt",
        }

    def test_the_manifest_carries_the_counts_and_the_timings(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        with factory() as db:
            payload, _, _ = build_session_zip(db, session_with_counts, media_root=tmp_path)
        manifest = json.loads(_members(payload)[f"session-{session_with_counts:06d}/session.json"])

        # SAC-67 added `count`, `count_from`, `corrected`, `per_camera` and `consolidated`.
        # The exact-equality assertion is kept as an exact one — that is what makes it a pin
        # on the payload rather than a spot check — so the new fields are stated here. This
        # session's events carry no camera, so there is no per-camera evidence and the
        # count falls back to the session's own net: `count` equals `net`, `count_from` is
        # "session", and the two collection fields are empty rather than absent.
        assert manifest["counts"] == {
            "count": 2,
            "count_from": "session",
            "loaded": 3,
            "removed": 1,
            "net": 2,
            "corrected": None,
            # SAC-117 · FS-507. `None` on a load with no reconciliation — which is every
            # single-camera load, every upload, and every load before this ticket. The
            # manifest reported `count_from: "reconciled"` for two review rounds while
            # carrying nothing that said what was reconciled, so the evidence now travels
            # with the figure. This pin is exact on purpose: it is what makes a silent
            # change to the artefact that outlives the dashboard fail a test.
            "reconciled": None,
            "events_in_log": 4,
            "per_camera": [],
            "consolidated": None,
        }
        assert manifest["session"]["duration_s"] == 540
        assert manifest["session"]["started_at"].startswith("2026-08-19T07:00")
        assert manifest["session"]["vehicle_label"] == "Vehicle 7"

    def test_the_manifest_carries_the_caveats_not_only_the_number(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        """An archive outlives the dashboard. A number in it with none of the reasons it
        might be wrong is the failure this project refuses, in a file."""
        with factory() as db:
            payload, _, _ = build_session_zip(db, session_with_counts, media_root=tmp_path)
        caveats = json.loads(_members(payload)[f"session-{session_with_counts:06d}/session.json"])[
            "caveats"
        ]

        assert caveats["counts_are_derived_from"] == "events.csv"
        assert caveats["sack_counts_are_loading_events"] is True

    def test_the_event_log_matches_the_counters(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        """DR-103: the count must be reconstructable from the log shipped beside it. An
        archive carrying the cache without the log would be unfalsifiable."""
        with factory() as db:
            payload, _, _ = build_session_zip(db, session_with_counts, media_root=tmp_path)
        csv_text = _members(payload)[f"session-{session_with_counts:06d}/events.csv"].decode()
        lines = csv_text.strip().splitlines()

        assert lines[0] == "ts,type,track_id,camera_id,vehicle_label,confidence,source"
        types = [line.split(",")[1] for line in lines[1:]]
        assert types.count("LOAD") == 3
        assert types.count("REMOVE") == 1

    def test_a_session_with_no_video_says_so_in_words(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        """The whole point of the README. An empty `video/` folder and a broken archive
        are indistinguishable to a reader; a sentence is not."""
        with factory() as db:
            payload, _, _ = build_session_zip(db, session_with_counts, media_root=tmp_path)
        readme = _members(payload)[f"session-{session_with_counts:06d}/README.txt"].decode()
        assert "THIS ARCHIVE CONTAINS NO VIDEO" in readme

    def test_a_video_is_included_byte_for_byte(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        """Byte equality, not just presence. A stored (undeflated) member that came back
        different would mean the archive could not settle the dispute it exists for."""
        video = tmp_path / "sessions" / "annotated.mp4"
        video.parent.mkdir(parents=True, exist_ok=True)
        content = bytes(range(256)) * 400
        video.write_bytes(content)
        with factory() as db:
            db.add(
                MediaAsset(
                    kind="ANNOTATED",
                    path=str(video),
                    size_bytes=len(content),
                    session_id=session_with_counts,
                )
            )
            db.commit()
            payload, videos, raw = build_session_zip(db, session_with_counts, media_root=tmp_path)

        members = _members(payload)
        assert videos == 1
        assert raw >= len(content)
        assert members[f"session-{session_with_counts:06d}/video/annotated.mp4"] == content
        readme = members[f"session-{session_with_counts:06d}/README.txt"].decode()
        assert "contains 1 video file" in readme

    def test_a_row_whose_file_is_gone_is_reported_absent_not_omitted(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        """A reader comparing the manifest against `video/` must not conclude the
        archive was truncated when the file had simply been deleted off the volume."""
        with factory() as db:
            db.add(
                MediaAsset(
                    kind="ANNOTATED",
                    path=str(tmp_path / "vanished.mp4"),
                    size_bytes=999,
                    session_id=session_with_counts,
                )
            )
            db.commit()
            payload, videos, _ = build_session_zip(db, session_with_counts, media_root=tmp_path)

        manifest = json.loads(_members(payload)[f"session-{session_with_counts:06d}/session.json"])
        assert videos == 0
        assert manifest["video"] == [
            {"kind": "ANNOTATED", "file": "vanished.mp4", "size_bytes": 999, "present": False}
        ]

    def test_a_missing_session_is_refused(self, factory: Any, tmp_path: Any) -> None:
        with factory() as db, pytest.raises(ArchiveError, match="does not exist"):
            build_session_zip(db, 999_999, media_root=tmp_path)


# ── Storing it ─────────────────────────────────────────────────────────────


class TestStoring:
    def test_the_row_points_at_the_stored_object(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        store = MemoryStore()
        with factory() as db:
            result = archive_session(db, session_with_counts, store=store, media_root=tmp_path)

        assert result.key == archive_key(session_with_counts)
        assert result.uri == f"s3://test-bucket/{result.key}"
        with factory() as db:
            asset = (
                db.execute(
                    sa.select(MediaAsset).where(
                        MediaAsset.session_id == session_with_counts,
                        MediaAsset.kind == ARCHIVE_KIND,
                    )
                )
                .scalars()
                .one()
            )
            assert asset.path == result.uri
            assert asset.size_bytes == len(store.objects[result.key])
            # Never auto-expired: the bytes are in a bucket this sweep cannot reach, so
            # deleting the row would orphan them.
            assert asset.retention_until is None

    def test_re_archiving_replaces_rather_than_accumulates(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        """Two rows for one session would leave "which archive is current" unanswerable."""
        store = MemoryStore()
        with factory() as db:
            archive_session(db, session_with_counts, store=store, media_root=tmp_path)
            archive_session(db, session_with_counts, store=store, media_root=tmp_path)
        with factory() as db:
            count = db.execute(
                sa.select(sa.func.count())
                .select_from(MediaAsset)
                .where(
                    MediaAsset.session_id == session_with_counts,
                    MediaAsset.kind == ARCHIVE_KIND,
                )
            ).scalar_one()
        assert count == 1
        assert len(store.objects) == 1

    def test_a_store_failure_writes_a_note_and_no_row(
        self, factory: Any, session_with_counts: int, tmp_path: Any
    ) -> None:
        """The order the code goes to some trouble for: object first, row second. A row
        written before a failed upload gives the dashboard a download button for bytes
        that do not exist."""
        with factory() as db, pytest.raises(ArchiveError, match="could not store"):
            archive_session(db, session_with_counts, store=BrokenStore(), media_root=tmp_path)

        with factory() as db:
            rows = (
                db.execute(
                    sa.select(MediaAsset).where(
                        MediaAsset.session_id == session_with_counts,
                        MediaAsset.kind == ARCHIVE_KIND,
                    )
                )
                .scalars()
                .all()
            )
            session = db.get(SessionRow, session_with_counts)
            assert session is not None
            kinds = [note.get("kind") for note in session.notes]

        assert rows == []
        assert NOTE_ARCHIVE_FAILED in kinds
        assert NOTE_ARCHIVED not in kinds


# ── Against a real MinIO ───────────────────────────────────────────────────


@needs_minio
class TestAgainstRealMinio:
    """The tests that make the feature's claim.

    Everything above proves the zip is right. Only these prove the bytes leave this
    machine, land in a bucket, and come back identical — which is the entire reason the
    object store exists.
    """

    @pytest.fixture()
    def store(self) -> Any:
        from app.services.object_store import MinioObjectStore

        return MinioObjectStore(
            endpoint=MINIO_ENDPOINT,
            access_key=MINIO_KEY,
            secret_key=MINIO_SECRET,
            bucket=f"sackcount-test-{uuid4().hex[:12]}",
            secure=False,
        )

    def test_a_round_trip_returns_the_same_bytes(self, store: Any) -> None:
        payload = bytes(range(256)) * 1024
        stored = store.put("round/trip.bin", payload, content_type="application/zip")
        assert stored.size == len(payload)
        assert store.get("round/trip.bin") == payload

    def test_exists_is_false_for_a_missing_key_and_true_after_a_put(self, store: Any) -> None:
        """The distinction the download endpoint depends on: "not archived yet" is a
        404 that invites the operator to make one, and it must not be produced by a
        MinIO that is merely unreachable."""
        assert store.exists("nothing/here.zip") is False
        store.put("nothing/here.zip", b"x", content_type="application/zip")
        assert store.exists("nothing/here.zip") is True

    def test_remove_deletes_it(self, store: Any) -> None:
        store.put("gone.zip", b"bytes", content_type="application/zip")
        store.remove("gone.zip")
        assert store.exists("gone.zip") is False

    def test_a_session_archive_survives_the_round_trip_and_still_opens(
        self, factory: Any, session_with_counts: int, tmp_path: Any, store: Any
    ) -> None:
        """End to end, through a real server: build, upload, download, open, read the
        counts back out. This is the test the feature is for."""
        video = tmp_path / "annotated.mp4"
        video.write_bytes(bytes(range(256)) * 2048)
        with factory() as db:
            db.add(
                MediaAsset(
                    kind="ANNOTATED",
                    path=str(video),
                    size_bytes=video.stat().st_size,
                    session_id=session_with_counts,
                )
            )
            db.commit()
            result = archive_session(db, session_with_counts, store=store, media_root=tmp_path)

        fetched = store.get(result.key)
        members = _members(fetched)
        prefix = f"session-{session_with_counts:06d}"
        manifest = json.loads(members[f"{prefix}/session.json"])

        assert len(fetched) == result.size
        assert members[f"{prefix}/video/annotated.mp4"] == video.read_bytes()
        assert manifest["counts"]["net"] == 2
        assert result.videos == 1

    def test_an_unreachable_store_raises_rather_than_reporting_success(self) -> None:
        """No silent-failure mode exists, and this is where that is held. A store that
        swallowed a write would have the dashboard say "archived" about nothing."""
        from app.services.object_store import MinioObjectStore

        dead = MinioObjectStore(
            endpoint="127.0.0.1:1",
            access_key="x",
            secret_key="y" * 8,
            bucket="unreachable",
            secure=False,
        )
        with pytest.raises(ObjectStoreError):
            dead.put("k", b"v", content_type="application/zip")
