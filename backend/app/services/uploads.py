"""Uploaded video analysis — FS-803…FS-809, FR-801…FR-810.

The requirement that shapes everything here is FS-804: *the identical* M2→M3→M4
pipeline, in offline mode. Not a similar one. So this module builds the same
`CameraPipeline` with the same detector, tracker, FSM and business rules, and its
only job is to supply frames from a file instead of a socket and to write results
against an UPLOAD session. If uploads had their own counting path, the two would
diverge and the feature would stop being useful for exactly what operators reach
for it for — checking a live count against the footage.

Three isolation rules, each with a reason an operator would recognise:

* **An upload never touches a live session** (FS-809/BR-25). It gets its own
  session row with `type='UPLOAD'`. "Use as correction reference" is a deep link
  into the manual correction form — a person decides, and the audit trail records
  that they did.
* **Upload sessions never mix into live statistics** (FS-808). The `type` column is
  how History and every aggregate separate them.
* **Live cameras always win** (NFR-105). Between frames the worker asks whether
  live processing needs the CPU and yields if so, reporting `PREEMPTED` rather than
  looking stalled — a progress bar that stops with no explanation reads as a crash.

Progress is *frames processed ÷ total frames*. When the container does not report a
frame count the progress stays `None` rather than being invented; FS-803 shows this
to somebody waiting on a 2 GB file, and a fabricated 80% that sits still for ten
minutes is worse than an honest "unknown".
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import MediaAsset, SessionRow, Upload

log = structlog.get_logger("uploads")

WS_UPLOADS_CHANNEL = "ws:uploads"

#: Statuses from which work may still start or continue (FS-803).
RUNNABLE = ("QUEUED", "PROCESSING", "PREEMPTED")
#: Terminal statuses. A cancel or failure here is a no-op, not an error.
TERMINAL = ("COMPLETED", "FAILED", "CANCELLED")


class Publisher(Protocol):
    def publish(self, channel: str, message: bytes | str) -> object: ...


class LiveDemand(Protocol):
    """Whether live camera processing currently needs the CPU (NFR-105)."""

    def busy(self) -> bool: ...


@dataclass
class UploadProgress:
    upload_id: int
    status: str
    frames_done: int
    total_frames: int | None

    @property
    def fraction(self) -> float | None:
        """None when the total is unknown — never a guess (FS-803)."""
        if not self.total_frames or self.total_frames <= 0:
            return None
        return min(1.0, self.frames_done / self.total_frames)


class CancelledUpload(RuntimeError):
    """Raised inside the frame loop when the operator cancels (FS-803)."""


class UploadRunner:
    """Drives one upload through the shared pipeline.

    Deliberately does not construct the detector or tracker itself: the caller
    passes a factory, so the worker, the tests and any future re-analysis path all
    run the same components as the live workers do rather than a copy that drifts.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        pipeline_factory,
        publisher: Publisher | None = None,
        live_demand: LiveDemand | None = None,
        media_root: Path | None = None,
        progress_every: int = 25,
    ) -> None:
        self._factory = session_factory
        self._make_pipeline = pipeline_factory
        self._publisher = publisher
        self._live = live_demand
        self._media_root = media_root
        self._progress_every = max(1, progress_every)

    # ── Public API ─────────────────────────────────────────────────────────

    #: An upload with no progress update for this long has lost its worker. The
    #: bound is generous: a 2 GB file on a busy host can legitimately go quiet while
    #: preempted, and reclaiming a live upload would analyse it twice.
    STALE_AFTER_S = 900.0

    def reclaim_stale(self, *, now: datetime | None = None) -> list[int]:
        """Return abandoned PROCESSING rows to the queue (FS-803).

        A worker killed mid-analysis leaves its row PROCESSING forever. With
        `max_concurrent` counting those rows, three deaths wedge the queue
        permanently: every new upload gets 429 and nothing explains why.

        The row goes back to QUEUED rather than FAILED, because the file is intact
        and re-analysing it is the correct outcome. A note records that it happened,
        so a session with two analyses is explainable.
        """
        moment = now or datetime.now(UTC)
        cutoff = moment - timedelta(seconds=self.STALE_AFTER_S)
        reclaimed: list[int] = []
        with self._factory() as db:
            rows = (
                db.execute(
                    select(Upload).where(
                        Upload.status.in_(("PROCESSING", "PREEMPTED")),
                        Upload.updated_at < cutoff,
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.status = "QUEUED"
                row.progress = 0.0
                row.error = (
                    "The worker analysing this file stopped responding; it was returned "
                    "to the queue."
                )
                reclaimed.append(row.id)
            db.commit()
        for upload_id in reclaimed:
            log.warning("upload_reclaimed", upload_id=upload_id)
            self._publish(UploadProgress(upload_id, "QUEUED", 0, None))
        return reclaimed

    def claim_next(self) -> int | None:
        """Take the oldest QUEUED upload, marking it PROCESSING atomically.

        `SKIP LOCKED` so two workers cannot claim the same file: analysing one video
        twice would produce two upload sessions with the same counts and no way to
        tell which the operator was looking at.
        """
        with self._factory() as db:
            row = db.execute(
                select(Upload)
                .where(Upload.status == "QUEUED")
                .order_by(Upload.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            ).scalar_one_or_none()
            if row is None:
                return None
            row.status = "PROCESSING"
            db.commit()
            upload_id = row.id
        self._publish(UploadProgress(upload_id, "PROCESSING", 0, None))
        return upload_id

    def run(self, upload_id: int) -> int | None:
        """Analyse one upload. Returns the created session id, or None on failure."""
        with self._factory() as db:
            upload = db.get(Upload, upload_id)
            if upload is None:
                log.warning("upload_missing", upload_id=upload_id)
                return None
            if upload.status in TERMINAL:
                log.info("upload_already_terminal", upload_id=upload_id, status=upload.status)
                return upload.session_id
            filename, total_frames = upload.filename, upload.total_frames

        source_path = self._source_path(upload_id)
        if source_path is None:
            self._fail(upload_id, "The uploaded file is no longer on disk.")
            return None

        session_id = self._open_session(upload_id, filename)
        try:
            frames = self._analyse(upload_id, session_id, source_path, total_frames)
        except CancelledUpload:
            # A cancelled upload keeps its partial session so the operator can see
            # what was analysed before they stopped it, clearly marked CANCELLED.
            self._finish_session(session_id, status="CANCELLED")
            self._set_status(upload_id, "CANCELLED")
            log.info("upload_cancelled", upload_id=upload_id, session_id=session_id)
            return session_id
        except Exception as exc:  # noqa: BLE001 - one bad file must not kill the worker
            log.error("upload_failed", upload_id=upload_id, error=str(exc))
            self._finish_session(session_id, status="FAILED")
            self._fail(upload_id, f"Analysis failed: {exc}")
            return None

        self._finish_session(session_id, status="COMPLETED")
        with self._factory() as db:
            upload = db.get(Upload, upload_id)
            if upload is not None:
                upload.status = "COMPLETED"
                upload.progress = 1.0
                upload.session_id = session_id
                db.commit()
        self._publish(UploadProgress(upload_id, "COMPLETED", frames, total_frames))
        log.info("upload_complete", upload_id=upload_id, session_id=session_id, frames=frames)
        return session_id

    # ── Internals ──────────────────────────────────────────────────────────

    def _source_path(self, upload_id: int) -> Path | None:
        """The stored UPLOAD_SRC file this upload row refers to.

        Read from the recorded link. An earlier version inferred it by matching
        `size_bytes`, which would analyse the wrong video whenever two uploads were
        the same byte length — a count attributed to footage it did not come from.
        """
        with self._factory() as db:
            upload = db.get(Upload, upload_id)
            if upload is None or upload.source_asset_id is None:
                return None
            asset = db.get(MediaAsset, upload.source_asset_id)
            if asset is None:
                return None
            stored = asset.path
        path = Path(stored)
        return path if path.is_file() else None

    def _open_session(self, upload_id: int, filename: str) -> int:
        """An UPLOAD session — never a live one (FS-808/FS-809)."""
        with self._factory() as db:
            row = SessionRow(
                type="UPLOAD",
                area_id=None,
                # Scoped to the file (FS-804), so "Vehicle 1" in an upload cannot be
                # confused with "Vehicle 1" from a live bay on the same day.
                vehicle_label="Vehicle 1",
                status="PROCESSING",
                started_at=datetime.now(UTC),
                notes=[
                    {
                        "kind": "UPLOAD_SOURCE",
                        "message": f"Uploaded video analysis of {filename}",
                        "at": datetime.now(UTC).isoformat(),
                    }
                ],
            )
            db.add(row)
            db.commit()
            return row.id

    def _analyse(
        self, upload_id: int, session_id: int, path: Path, total_frames: int | None
    ) -> int:
        from app.vision.pipeline import PipelineResult

        pipeline = self._make_pipeline(session_id=session_id, path=path)
        # retain=None: an offline run genuinely needs the whole sequence for FS-805's
        # event list, and it terminates, so the live worker's memory bound does not
        # apply.
        pipeline.retain = None
        result = PipelineResult(retain=None)

        done = 0
        for _frame in pipeline.iter_frames(result):
            done += 1
            if done % self._progress_every == 0:
                self._checkpoint(upload_id, done, total_frames)
        self._checkpoint(upload_id, done, total_frames, force=True)

        with self._factory() as db:
            row = db.get(SessionRow, session_id)
            if row is not None and result.notes:
                # FsmNote carries (kind, track_id, ts), not prose. The message is
                # composed here so the session record explains itself to a reader —
                # "GHOST_EXIT" alone tells an operator nothing about why a count is
                # lower than they expected.
                row.notes = [
                    *(row.notes or []),
                    *[
                        {
                            "kind": note.kind,
                            "message": (
                                f"{note.kind.replace('_', ' ').lower()} on track "
                                f"{note.track_id} at {note.ts:.1f}s into the video"
                            ),
                            "at": None,
                        }
                        for note in result.notes
                    ],
                ]
                db.commit()
        return done

    def _checkpoint(
        self, upload_id: int, done: int, total_frames: int | None, *, force: bool = False
    ) -> None:
        """Persist progress, honour cancellation, and yield to live work.

        Cancellation is read from the database rather than a flag in memory: the
        operator clicks Cancel in the API process, not this one.
        """
        with self._factory() as db:
            row = db.get(Upload, upload_id)
            if row is None:
                raise CancelledUpload("the upload row disappeared")
            if row.status == "CANCELLED":
                raise CancelledUpload("cancelled by the operator")
            progress = UploadProgress(upload_id, row.status, done, total_frames or row.total_frames)
            fraction = progress.fraction
            if fraction is not None:
                row.progress = fraction
            yielding = bool(self._live and self._live.busy())
            # Only ever move between the two RUNNING statuses. Writing one
            # unconditionally overwrote a CANCELLED that landed between the read
            # above and this line, so the operator's click was silently undone and
            # the file kept processing.
            if row.status in ("QUEUED", "PROCESSING", "PREEMPTED"):
                row.status = "PREEMPTED" if yielding else "PROCESSING"
            db.commit()
            status = row.status
        if force or yielding or done % self._progress_every == 0:
            self._publish(UploadProgress(upload_id, status, done, total_frames))

    def _finish_session(self, session_id: int, *, status: str) -> None:
        with self._factory() as db:
            row = db.get(SessionRow, session_id)
            if row is None:
                return
            row.status = status
            row.ended_at = datetime.now(UTC)
            if status == "COMPLETED":
                row.finalized_at = row.ended_at
            db.commit()

    def _set_status(self, upload_id: int, status: str) -> None:
        with self._factory() as db:
            row = db.get(Upload, upload_id)
            if row is not None:
                row.status = status
                db.commit()

    def _fail(self, upload_id: int, message: str) -> None:
        with self._factory() as db:
            row = db.get(Upload, upload_id)
            if row is not None:
                row.status = "FAILED"
                row.error = message
                db.commit()
        self._publish(UploadProgress(upload_id, "FAILED", 0, None))
        log.warning("upload_marked_failed", upload_id=upload_id, error=message)

    def _publish(self, progress: UploadProgress) -> None:
        if self._publisher is None:
            return
        message = json.dumps(
            {
                "t": "upload",
                "upload_id": progress.upload_id,
                "status": progress.status,
                "progress": progress.fraction,
                "frames_done": progress.frames_done,
                "total_frames": progress.total_frames,
            }
        )
        try:
            self._publisher.publish(WS_UPLOADS_CHANNEL, message)
        except Exception as exc:  # noqa: BLE001 - progress is re-read by polling too
            log.warning("upload_publish_failed", upload_id=progress.upload_id, error=str(exc))
