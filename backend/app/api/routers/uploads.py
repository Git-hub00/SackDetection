"""Uploaded video analysis — TDD §6, FR-801/FS-802/FS-803.

The size limit is enforced **while streaming to disk**, not from the declared
Content-Length. A client can claim any length it likes; the only number that
matters is how many bytes actually arrived, and a 2 GiB cap that trusts a header
is a cap that a 40 GB upload walks straight through and fills the media volume.

Validation messages are the exact FS-802 strings. They are what an operator reads
when a file is refused, so they are asserted against literals in the tests rather
than being whatever the code happened to say.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AppSettings, DbSession
from app.core.settings import Settings
from app.models import MediaAsset, SessionRow, Upload
from app.schemas.api import UploadOut

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

TOO_LARGE = "File exceeds the 2 GB limit"
BAD_CONTAINER = "Unsupported file type. Use MP4, MKV, AVI or MOV."
BAD_CODEC = "Unsupported video codec. Use H.264 or HEVC."
NOT_VIDEO = "That file is not a video the system can read."
CHUNK = 1024 * 1024


def _upload_dir(settings: Settings) -> Path:
    path = Path(settings.media_root) / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


@router.post("", response_model=UploadOut, status_code=201)
async def create_upload(
    file: UploadFile, db: Session = DbSession, settings: Settings = AppSettings
) -> UploadOut:
    original = Path(file.filename or "upload").name
    suffix = Path(original).suffix.lower().lstrip(".")
    if suffix not in {c.lower() for c in settings.uploads.containers}:
        raise HTTPException(status_code=422, detail={"error": BAD_CONTAINER})

    target = _upload_dir(settings) / f"{uuid4().hex}.{suffix}"
    written = 0
    try:
        with target.open("wb") as handle:
            while chunk := await file.read(CHUNK):
                written += len(chunk)
                if written > settings.uploads.max_bytes:
                    # Aborted mid-stream and the partial file removed: accepting the
                    # whole body first to measure it is how a disk fills up.
                    handle.close()
                    target.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail={"error": TOO_LARGE})
                handle.write(chunk)
    except HTTPException:
        raise
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"could not store the upload: {exc}") from exc

    probe = _probe_video(target)
    if not probe.get("ok"):
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail={"error": NOT_VIDEO, "probe": probe})
    codec = str(probe.get("codec", "")).lower()
    allowed = {c.lower() for c in settings.uploads.codecs}
    # An unknown codec string is accepted rather than refused: OpenCV cannot always
    # name a codec it can nonetheless decode, and rejecting a readable file the
    # operator can see plays elsewhere is the worse error.
    if codec and codec not in allowed and codec not in {"unknown", ""}:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail={"error": BAD_CODEC, "probe": probe})

    row = Upload(
        filename=original,
        size_bytes=written,
        status="QUEUED",
        progress=0.0,
        total_frames=probe.get("frames"),
    )
    db.add(row)
    db.flush()
    db.add(
        MediaAsset(
            kind="UPLOAD_SRC",
            path=str(target),
            size_bytes=written,
            ts_start=datetime.now(UTC),
            retention_until=None,
        )
    )
    db.commit()
    db.refresh(row)
    return _with_eta(row)


def _probe_video(path: Path) -> dict:
    import cv2

    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            return {"ok": False, "reason": "could not be opened"}
        frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        raw = int(capture.get(cv2.CAP_PROP_FOURCC) or 0)
        fourcc = "".join(chr((raw >> shift) & 0xFF) for shift in (0, 8, 16, 24)).strip()
        ok, _ = capture.read()
        if not ok:
            return {"ok": False, "reason": "no decodable frames"}
        return {
            "ok": True,
            "frames": frames or None,
            "fps": fps or None,
            "width": width,
            "height": height,
            "codec": _codec_name(fourcc),
        }
    finally:
        capture.release()


FOURCC_TO_CODEC = {
    "avc1": "h264",
    "h264": "h264",
    "x264": "h264",
    "hev1": "hevc",
    "hvc1": "hevc",
    "hevc": "hevc",
    "mp4v": "mpeg4",
    "xvid": "mpeg4",
    "divx": "mpeg4",
}


def _codec_name(fourcc: str) -> str:
    return FOURCC_TO_CODEC.get(fourcc.lower(), fourcc.lower() or "unknown")


def _with_eta(row: Upload) -> UploadOut:
    """Progress-based ETA, and None when it would be a guess.

    FS-803 shows this to an operator waiting on a 2 GB file. A fabricated number is
    worse than a blank: it gets believed.
    """
    out = UploadOut.model_validate(row)
    if row.status == "PROCESSING" and row.progress and 0.0 < row.progress < 1.0:
        elapsed = (datetime.now(UTC) - row.created_at.replace(tzinfo=UTC)).total_seconds()
        if elapsed > 1.0:
            out.eta_seconds = max(1, int(elapsed / row.progress - elapsed))
    return out


@router.get("", response_model=list[UploadOut])
def list_uploads(db: Session = DbSession, limit: int = Query(100, ge=1, le=500)) -> list[UploadOut]:
    rows = db.execute(select(Upload).order_by(Upload.created_at.desc()).limit(limit)).scalars()
    return [_with_eta(row) for row in rows]


@router.get("/{upload_id}", response_model=UploadOut)
def get_upload(upload_id: int, db: Session = DbSession) -> UploadOut:
    row = db.get(Upload, upload_id)
    if row is None:
        raise HTTPException(status_code=404, detail="upload not found")
    return _with_eta(row)


@router.post("/{upload_id}/cancel", response_model=UploadOut)
def cancel_upload(upload_id: int, db: Session = DbSession) -> UploadOut:
    row = db.get(Upload, upload_id)
    if row is None:
        raise HTTPException(status_code=404, detail="upload not found")
    if row.status in ("COMPLETED", "FAILED", "CANCELLED"):
        raise HTTPException(status_code=409, detail=f"upload is already {row.status}")
    row.status = "CANCELLED"
    db.commit()
    db.refresh(row)
    return _with_eta(row)


@router.get("/{upload_id}/result")
def upload_result(upload_id: int, db: Session = DbSession) -> dict:
    row = db.get(Upload, upload_id)
    if row is None:
        raise HTTPException(status_code=404, detail="upload not found")
    if row.session_id is None:
        raise HTTPException(status_code=409, detail=f"no result yet; the upload is {row.status}")
    session = db.get(SessionRow, row.session_id)
    return {
        "upload_id": row.id,
        "session_id": row.session_id,
        "status": row.status,
        "net_count": session.net_count if session else None,
    }
