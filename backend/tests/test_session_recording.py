"""FS-902 full-session recording — the live path's recorder, and the archive that needs it.

Why this file exists at all is the whole point of it. SAC-59 built a session archive that
puts a load's video in MinIO and serves it as a zip; the archive faithfully includes every
`VIDEO_KINDS` asset a session has. But on the LIVE path nothing ever wrote one — FS-902's
recorder was in the release notes' "deliberately not built" table — so a mill counting
locally finished a load, asked for the archive, and got a zip whose README read THIS ARCHIVE
CONTAINS NO VIDEO. The upload path had `AnnotatedWriter`; the live path had a hole. On the VM
the archives that "worked" were UPLOAD sessions, whose footage the upload worker does write.

So the assertions here are, in order of what they defend:

* **A live load records a playable file** — `SessionRecorder` opens an mp4, writes the
  annotated frames the pipeline hands it, and registers an `ANNOTATED` `media_assets` row.
* **That file lands in the archive** — the recorded asset is exactly what `build_session_zip`
  was already able to include, so record-then-archive yields a zip with the video in it. This
  is the fail-before/pass-after for the reported bug: before the recorder, a live session had
  no video asset and the same archive came back with `videos == 0`.
* **`FrameHandler` actually drives the recorder** — the recorder is wired into the real live
  frame callback, opening on a load and closing on the next, not left connected to nothing
  (the SAC-75 lesson: a writer nothing calls is the same defect as no writer).
* **A recording that fails is a note, never a dead asset** — the same rule the FS-901 stills
  and `AnnotatedWriter` keep: a missing video is stated, not left to be inferred.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import MediaAsset, SessionRow
from app.services import retention
from app.services.session_archive import VIDEO_KINDS, build_session_zip
from app.vision.camera_worker import (
    DEFAULT_RECORDING_RETENTION_DAYS,
    NO_SESSION,
    NOTE_NO_SESSION_RECORDING,
    RECORDING_KIND,
    FrameHandler,
    SessionRecorder,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


def a_session(factory: Any) -> int:
    """A LIVE session row, the FK a recording's `media_assets.session_id` needs."""
    with factory() as db:
        row = SessionRow(type="LIVE", vehicle_label="Vehicle 1", status="ACTIVE")
        db.add(row)
        db.commit()
        return int(row.id)


def frame(seed: int = 0, *, width: int = 64, height: int = 48) -> Any:
    """A real BGR frame. Noisy rather than flat so an encoder has something to write."""
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (height, width, 3), dtype=np.uint8)


def assets(factory: Any, session_id: int, kind: str | None = None) -> list[MediaAsset]:
    with factory() as db:
        query = sa.select(MediaAsset).where(MediaAsset.session_id == session_id)
        if kind is not None:
            query = query.where(MediaAsset.kind == kind)
        return list(db.execute(query.order_by(MediaAsset.id)).scalars())


def notes(factory: Any, session_id: int) -> list[dict]:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        return list(row.notes or [])


# ── The recorder itself ──────────────────────────────────────────────────────


class TestSessionRecorder:
    def test_a_recorded_session_produces_a_playable_video_asset(
        self, factory: Any, tmp_path: Path
    ) -> None:
        session_id = a_session(factory)
        recorder = SessionRecorder(factory, tmp_path, camera_id=4, fps=12.0)

        recorder.session_opened(session_id, ts=1_770_000_000.0)
        for i in range(10):
            recorder.on_frame(SimpleNamespace(ts=1_770_000_000.0 + i), frame(i))
        asset_id = recorder.session_closed(ended_ts=1_770_000_010.0)

        assert asset_id is not None
        [asset] = assets(factory, session_id)
        # ANNOTATED, because that is the only frame the pipeline hands the live path, and
        # ANNOTATED is in VIDEO_KINDS so the archive picks it up.
        assert asset.kind == RECORDING_KIND == "ANNOTATED"
        assert asset.camera_id == 4
        assert asset.size_bytes > 0
        path = Path(asset.path)
        assert path.is_file()
        # Under MEDIA_ROOT/sessions/<id>/, the volume convention every writer here follows.
        assert path == tmp_path / "sessions" / str(session_id) / "session.mp4"
        assert asset.meta["frames"] == 10
        assert asset.meta["source"] == "LIVE"

    def test_the_recording_expires_on_its_retention(self, factory: Any, tmp_path: Path) -> None:
        """FS-902/FS-904: unlike an upload, a live recording is not kept forever. With no
        per-camera window it falls back to the site's 90-day default, never to NULL."""
        session_id = a_session(factory)
        recorder = SessionRecorder(factory, tmp_path, camera_id=1, retention_days=None)
        recorder.session_opened(session_id)
        recorder.on_frame(None, frame(0))
        recorder.session_closed()

        [asset] = assets(factory, session_id)
        assert asset.retention_until is not None
        expected = datetime.now(UTC) + timedelta(days=DEFAULT_RECORDING_RETENTION_DAYS)
        assert abs((asset.retention_until - expected).total_seconds()) < 3600

    def test_an_explicit_retention_window_is_honoured(self, factory: Any, tmp_path: Path) -> None:
        session_id = a_session(factory)
        recorder = SessionRecorder(factory, tmp_path, camera_id=1, retention_days=7)
        recorder.session_opened(session_id)
        recorder.on_frame(None, frame(0))
        recorder.session_closed()

        [asset] = assets(factory, session_id)
        assert asset.retention_until is not None
        expected = datetime.now(UTC) + timedelta(days=7)
        assert abs((asset.retention_until - expected).total_seconds()) < 3600

    def test_a_session_with_no_frames_writes_no_asset_and_does_not_crash(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """A load that opened and closed with nothing reaching the writer has no video and
        no fake row to offer a download of — and closing it is not an error."""
        session_id = a_session(factory)
        recorder = SessionRecorder(factory, tmp_path, camera_id=1)
        recorder.session_opened(session_id)

        assert recorder.session_closed() is None
        assert assets(factory, session_id) == []

    def test_a_failed_recording_is_a_note_not_a_dead_asset(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """A row pointing at a file that will not play gives Session detail a download
        button that fails when clicked — worse than not offering one. So on failure: a note
        saying why, and no asset."""
        session_id = a_session(factory)
        # A file where the sessions/ directory would go, so mkdir underneath it fails — the
        # same way `AnnotatedWriter`'s failure test provokes an unwritable path.
        wall = tmp_path / "wall"
        wall.write_text("a file, so mkdir underneath it fails")
        recorder = SessionRecorder(factory, wall, camera_id=1)
        recorder.session_opened(session_id)
        recorder.on_frame(None, frame(0))

        assert recorder.session_closed() is None
        assert assets(factory, session_id) == []
        kinds = [note.get("kind") for note in notes(factory, session_id)]
        assert NOTE_NO_SESSION_RECORDING in kinds

    def test_the_recording_kind_is_archivable_and_expirable(self) -> None:
        """The kind choice is load-bearing in two other modules, and a rename that dropped
        it from either would silently break the archive or leave the file un-expirable. Pin
        it here so that break is a failed assertion rather than a quiet regression."""
        assert RECORDING_KIND in VIDEO_KINDS, "the archive would not include the recording"
        assert RECORDING_KIND in retention.EXPIRABLE_KINDS, "FS-904 could never expire it"


# ── Record, then archive — the reported bug end to end ───────────────────────


class TestTheArchiveIncludesALiveRecording:
    def test_a_recorded_live_session_archives_with_its_video(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The whole failure, closed: finish a live load, and the archive contains its video.

        Before FS-902's recorder existed this was impossible — a live session had no
        `VIDEO_KINDS` asset, so `build_session_zip` returned `videos == 0` and a README that
        said the archive held no video. That is still the correct behaviour for a camera with
        recording Off (see `test_an_unrecorded_session_still_archives_with_no_video`); the
        change is that a recorded one now has a file to include.
        """
        session_id = a_session(factory)
        recorder = SessionRecorder(factory, tmp_path, camera_id=4)
        recorder.session_opened(session_id, ts=1_770_000_000.0)
        for i in range(8):
            recorder.on_frame(None, frame(i))
        recorder.session_closed()

        recorded = Path(assets(factory, session_id, RECORDING_KIND)[0].path).read_bytes()
        with factory() as db:
            payload, videos, _ = build_session_zip(db, session_id, media_root=tmp_path)

        assert videos == 1
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            assert zf.testzip() is None
            member = f"session-{session_id:06d}/video/session.mp4"
            assert member in zf.namelist()
            assert zf.read(member) == recorded
            readme = zf.read(f"session-{session_id:06d}/README.txt").decode()
        assert "contains 1 video file" in readme

    def test_an_unrecorded_session_still_archives_with_no_video(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The other side of the same coin, kept honest: a load on a camera with recording
        Off has no video, and the archive says so rather than looking broken."""
        session_id = a_session(factory)
        with factory() as db:
            payload, videos, _ = build_session_zip(db, session_id, media_root=tmp_path)
        assert videos == 0
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            readme = zf.read(f"session-{session_id:06d}/README.txt").decode()
        assert "THIS ARCHIVE CONTAINS NO VIDEO" in readme


# ── The live wiring — FrameHandler must actually drive the recorder ──────────


class _FakeAssignments:
    """Scripted `AssignmentListener.poll()`: each value is one frame's answer, None = no
    change. The worker's own listener returns None on frames where the session is unchanged."""

    def __init__(self, script: list[int | None]) -> None:
        self._script = list(script)

    def poll(self) -> int | None:
        return self._script.pop(0) if self._script else None


class _NoCoverage:
    """`LoadCoverage`'s seam, stubbed. Coverage notes have their own suite
    (`test_live_zero_note.py`); this test is about whether the RECORDER is called, so its
    collaborator is silenced rather than exercised against the database a second time."""

    def follow(self, *_: Any, **__: Any) -> None:
        return None


def _fake_pipeline() -> SimpleNamespace:
    # FrameHandler reads `session_id` (and writes it), `calibration` and
    # `uses_provisional_region`; nothing else on the transition path this test drives.
    return SimpleNamespace(
        session_id=NO_SESSION, calibration=object(), uses_provisional_region=False
    )


def _obs(ts: float) -> SimpleNamespace:
    # Empty sacks so `_adopt_preexisting` returns before it needs the pipeline's FSM.
    return SimpleNamespace(ts=ts, sacks=[], vehicles=[])


class TestFrameHandlerDrivesTheRecorder:
    def test_a_load_opening_then_closing_records_and_archives_its_video(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """End to end through the REAL frame callback: an assignment opens a load, frames are
        recorded, the next assignment closes it — and the archive then has the video.

        This is the guarantee the class docstring's third bullet is about. `SessionRecorder`
        working in isolation proves nothing if `FrameHandler` never calls it; a fix wired
        where the frame loop cannot reach it is the exact defect SAC-75 was about.
        """
        session_id = a_session(factory)
        recorder = SessionRecorder(factory, tmp_path, camera_id=4)
        pipeline = _fake_pipeline()
        handler = FrameHandler(
            pipeline=pipeline,
            gate=None,
            factory=factory,
            camera_id=4,
            assignments=_FakeAssignments([session_id, None, None, NO_SESSION]),
            result=object(),
            recorder=recorder,
        )
        # Coverage has its own tests; silence it so this one is about the recorder alone.
        handler.coverage = _NoCoverage()  # type: ignore[assignment]

        handler(_obs(0.0), frame(0))  # assignment arrives → load opens, first frame recorded
        handler(_obs(1.0), frame(1))  # no change → frame recorded
        handler(_obs(2.0), frame(2))  # no change → frame recorded
        handler(_obs(3.0), frame(3))  # assignment → NO_SESSION → load closes, file finished

        recording = assets(factory, session_id, RECORDING_KIND)
        assert len(recording) == 1, "the load opening and closing must leave exactly one video"
        assert recording[0].meta["frames"] == 3, "the frames before the close, and only those"

        with factory() as db:
            _, videos, _ = build_session_zip(db, session_id, media_root=tmp_path)
        assert videos == 1

    def test_no_recorder_is_a_silent_no_op(self, factory: Any, tmp_path: Path) -> None:
        """A camera with recording Off builds no recorder (run() gates on the policy), and
        the frame callback must carry frames exactly as before — no writes, no crash."""
        session_id = a_session(factory)
        handler = FrameHandler(
            pipeline=_fake_pipeline(),
            gate=None,
            factory=factory,
            camera_id=4,
            assignments=_FakeAssignments([session_id, None, NO_SESSION]),
            result=object(),
            recorder=None,
        )
        handler.coverage = _NoCoverage()  # type: ignore[assignment]

        for i, sid in enumerate((session_id, None, NO_SESSION)):  # noqa: B007
            handler(_obs(float(i)), frame(i))

        assert assets(factory, session_id) == []
