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

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AppSettings, DbSession
from app.core.settings import Settings
from app.models import Camera, MediaAsset, SessionRow, Upload
from app.schemas.api import UploadOut

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

#: Its own boundary token rather than importing live.py's: the two relays are
#: independent and a shared constant would make one importable only via the other.
PREVIEW_BOUNDARY = "sackcountupload"
#: Longer than the live tile's 5 s. An upload can sit QUEUED behind another file, and
#: a preview that closed after five seconds would report a waiting upload as dead.
PREVIEW_IDLE_TIMEOUT_S = 20.0

# The FSD quotes these strings and says "failures return exact messages", so they
# are transcribed from FS-801/FS-802 verbatim — including the em dash — rather than
# paraphrased. `BAD_FORMAT` covers both an unaccepted container and an unaccepted
# codec because FS-802 lists one message for the pair.
TOO_LARGE = "File exceeds the 2 GB limit"
BAD_FORMAT = "Unsupported format — allowed: MP4, MKV, AVI, MOV (H.264/H.265)"
CORRUPT = "File is corrupt or unreadable"
NO_VIDEO_STREAM = "No video stream found"
#: Not an FS-802 validation message — these are capacity refusals, so they say what
#: to do rather than what is wrong with the file.
TOO_MANY_ACTIVE = "Too many uploads are already being processed. Wait for one to finish."
TOO_MANY_RECENT = "Upload limit reached for this hour. Try again later."
DISK_FULL = "Storage is full — uploads are stopped until space is freed. Counting continues."
#: Refused rather than ignored. Silently dropping an unknown camera would analyse
#: the file with default whole-frame settings while the operator believed it ran
#: with the calibration they picked — a wrong count that looks deliberate.
NO_SUCH_CAMERA = "That camera does not exist. Pick one from the list, or leave it unset."
CHUNK = 1024 * 1024


def _upload_dir(settings: Settings) -> Path:
    path = Path(settings.media_root) / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _enforce_storage(settings: Settings) -> None:
    """FS-905: refuse uploads at the STOP threshold.

    The guard already computed this verdict and nothing read it, so a 95%-full disk
    kept accepting 2 GB files — the one thing FS-905 says must stop while counting
    continues.

    It measures **`media_root`, where the file will actually be written**, not
    `storage.root`. Those are separate settings and may be separate volumes: checking
    the wrong one passes happily while the volume the upload lands on is full.

    An unreadable root refuses rather than allows. That direction is deliberate: if
    the path cannot be measured, the upload has nowhere to go anyway, and the message
    says the root is unreadable rather than blaming a full disk.
    """
    from app.services.retention import storage_verdict

    root = Path(settings.media_root)
    try:
        verdict = storage_verdict(
            root,
            warn_pct=settings.storage.warn_pct,
            alert_pct=settings.storage.alert_pct,
            stop_pct=settings.storage.stop_pct,
        )
    except OSError as exc:
        raise HTTPException(
            status_code=507,
            detail={"error": f"the media directory {root} cannot be read: {exc}"},
        ) from exc
    if verdict.stop_uploads:
        raise HTTPException(status_code=507, detail={"error": DISK_FULL, "level": verdict.level})


def _enforce_rate(db: Session, settings: Settings) -> None:
    """Refuse before a byte is written (threat model surface 2).

    Both bounds exist because the byte cap alone does not stop disk exhaustion: a
    client can send 2 GiB files as fast as the network allows, and the storage guard
    would only intervene at 95% — after recording had already been degraded.

    Refused with 429 and a message that says what to do, checked *before* the body
    is streamed so a rejected upload costs no disk at all.
    """
    active = db.execute(
        select(func.count())
        .select_from(Upload)
        .where(Upload.status.in_(("QUEUED", "PROCESSING", "PREEMPTED")))
    ).scalar_one()
    if active >= settings.uploads.max_concurrent:
        raise HTTPException(status_code=429, detail={"error": TOO_MANY_ACTIVE})

    since = datetime.now(UTC) - timedelta(hours=1)
    recent = db.execute(
        select(func.count()).select_from(Upload).where(Upload.created_at >= since)
    ).scalar_one()
    if recent >= settings.uploads.max_per_hour:
        raise HTTPException(status_code=429, detail={"error": TOO_MANY_RECENT})


@router.post("", response_model=UploadOut, status_code=201)
async def create_upload(
    file: UploadFile,
    camera_id: int | None = Form(default=None),
    db: Session = DbSession,
    settings: Settings = AppSettings,
) -> UploadOut:
    _enforce_storage(settings)
    _enforce_rate(db, settings)
    # Checked before a byte is written: refusing a 2 GB transfer after it lands
    # because of a field we could have validated first wastes the operator's time
    # and the disk.
    if camera_id is not None and db.get(Camera, camera_id) is None:
        raise HTTPException(status_code=422, detail={"error": NO_SUCH_CAMERA})
    original = Path(file.filename or "upload").name
    suffix = Path(original).suffix.lower().lstrip(".")
    if suffix not in {c.lower() for c in settings.uploads.containers}:
        raise HTTPException(status_code=422, detail={"error": BAD_FORMAT})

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
        raise HTTPException(
            status_code=422,
            detail={"error": probe.get("error", CORRUPT), "probe": probe},
        )
    bomb = _exceeds_bounds(probe, settings)
    if bomb is not None:
        # A file can sit inside the 2 GiB cap and still occupy the worker for a day:
        # 16k x 16k frames, 1000 fps metadata, a 40-hour recording. Refused with the
        # measurement, so an operator can see which bound it broke.
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail={"error": bomb, "probe": probe})
    codec = str(probe.get("codec", "")).lower()
    allowed = {c.lower() for c in settings.uploads.codecs}
    # An unknown codec string is accepted rather than refused: OpenCV cannot always
    # name a codec it can nonetheless decode, and rejecting a readable file the
    # operator can see plays elsewhere is the worse error.
    if codec and codec not in allowed and codec not in {"unknown", ""}:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail={"error": BAD_FORMAT, "probe": probe})

    row = Upload(
        filename=original,
        size_bytes=written,
        status="QUEUED",
        progress=0.0,
        total_frames=probe.get("frames"),
        camera_id=camera_id,
    )
    db.add(row)
    asset = MediaAsset(
        kind="UPLOAD_SRC",
        path=str(target),
        size_bytes=written,
        ts_start=datetime.now(UTC),
        # NULL retention: FS-808 exempts upload media, which persists until the
        # operator deletes it.
        retention_until=None,
    )
    db.add(asset)
    db.flush()
    # The link, not an inference. The worker must know exactly which file this row
    # refers to; matching on size would analyse the wrong video whenever two
    # uploads happened to be the same length.
    row.source_asset_id = asset.id
    db.commit()
    db.refresh(row)
    return _with_eta(row)


def _probe_video(path: Path) -> dict:
    """Inspect the stored file and name the failure the way FS-802 names it.

    The two failure messages are not interchangeable. "No video stream found" tells
    an operator the file is fine but contains no picture (an audio-only recording,
    a container the NVR exported without its video track); "File is corrupt or
    unreadable" tells them the bytes are damaged. Collapsing both into one message
    sends them looking in the wrong place, so the distinction is drawn here: a file
    that opens with zero dimensions has no video stream, and anything that will not
    open or will not decode is unreadable.
    """
    import cv2

    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            return {"ok": False, "reason": "could not be opened", "error": CORRUPT}
        frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if width <= 0 or height <= 0:
            return {"ok": False, "reason": "no video stream", "error": NO_VIDEO_STREAM}
        raw = int(capture.get(cv2.CAP_PROP_FOURCC) or 0)
        fourcc = "".join(chr((raw >> shift) & 0xFF) for shift in (0, 8, 16, 24)).strip()
        ok, _ = capture.read()
        if not ok:
            return {"ok": False, "reason": "no decodable frames", "error": CORRUPT}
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


def _exceeds_bounds(probe: dict, settings: Settings) -> str | None:
    """Name the bound a probed file breaks, or None if it is within all of them.

    Zero and missing values are *not* treated as breaches: OpenCV reports 0 fps for
    plenty of files it decodes correctly, and refusing those would reject readable
    footage. Only a value that is present and out of range is refused.
    """
    limits = settings.uploads
    width, height = int(probe.get("width") or 0), int(probe.get("height") or 0)
    if width > limits.max_width or height > limits.max_height:
        return (
            f"Video resolution {width}x{height} exceeds the "
            f"{limits.max_width}x{limits.max_height} limit."
        )
    fps = float(probe.get("fps") or 0.0)
    if fps > limits.max_fps:
        return f"Video frame rate {fps:.0f} fps exceeds the {limits.max_fps} fps limit."
    frames = int(probe.get("frames") or 0)
    if fps > 0 and frames > 0:
        duration = frames / fps
        if duration > limits.max_duration_s:
            return (
                f"Video duration {duration / 3600:.1f} h exceeds the "
                f"{limits.max_duration_s / 3600:.0f} h limit."
            )
    return None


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


@router.get("/{upload_id}/preview.mjpeg")
async def upload_preview(upload_id: int, db: Session = DbSession) -> StreamingResponse:
    """The analysis as it happens — annotated frames of an in-progress upload.

    The same relay as the live camera tiles (`/api/live/stream/{id}.mjpeg`), pointed
    at `uframes:{upload_id}` instead of `frames:{camera_id}`. Reusing the transport
    is deliberate: one MJPEG implementation to be right about, and the browser needs
    no player, no websocket and no polling loop — just an `<img src>`.

    It ends by itself. The worker's key carries a TTL, so when the analysis finishes
    or the worker dies the frames stop arriving and the response closes, which is
    what lets the page swap the preview for the finished video rather than leaving a
    frozen still that still looks live.
    """
    import asyncio

    from app.api.deps import get_settings
    from app.core.redisbus import upload_frames_key

    row = db.get(Upload, upload_id)
    if row is None:
        raise HTTPException(status_code=404, detail="upload not found")

    settings = get_settings()
    interval = 1.0 / max(1, settings.stream_out.mjpeg_fps)
    key = upload_frames_key(upload_id)

    async def frames():  # noqa: ANN202
        import redis.asyncio as aioredis

        client = aioredis.Redis.from_url(settings.redis_url)
        last: bytes | None = None
        idle_since: float | None = None
        try:
            while True:
                newest = await client.get(key)
                now = asyncio.get_running_loop().time()
                if isinstance(newest, bytes) and newest != last:
                    last, idle_since = newest, None
                    yield (
                        b"--" + PREVIEW_BOUNDARY.encode() + b"\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: "
                        + str(len(newest)).encode()
                        + b"\r\n\r\n"
                        + newest
                        + b"\r\n"
                    )
                else:
                    # A QUEUED upload has not started, so give it longer than a
                    # running one before giving up: closing immediately would make
                    # a queued file look like a failed one.
                    idle_since = now if idle_since is None else idle_since
                    if now - idle_since >= PREVIEW_IDLE_TIMEOUT_S:
                        return
                await asyncio.sleep(interval)
        except asyncio.CancelledError:  # pragma: no cover - the viewer navigated away
            raise
        finally:
            await client.aclose()

    return StreamingResponse(
        frames(), media_type=f"multipart/x-mixed-replace; boundary={PREVIEW_BOUNDARY}"
    )
