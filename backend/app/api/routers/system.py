"""Areas, cameras, alerts, health, storage and media — TDD §6.

Two things here are load-bearing rather than plumbing:

* **Media is served by id only.** No path ever comes from the request, so there is
  no traversal to defend against (TDD §16). A stored path outside the media root is
  refused even though only this system writes those rows — the check costs nothing
  and a database someone has edited is exactly when you want it.
* **Health reports the model's validation state.** A dashboard that shows a count
  without knowing whether the model has cleared NFR-204 cannot honestly render the
  bring-up banner, so `bring_up_model` travels with every health poll.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.api.deps import (
    AppSettings,
    DbSession,
    active_model,
    is_bring_up,
    show_bring_up_banner,
)
from app.core.settings import Settings
from app.models import (
    Alert,
    Camera,
    LoadingArea,
    MediaAsset,
    ModelVersion,
    SessionRow,
    SystemState,
)
from app.schemas.api import (
    AlertOut,
    AreaIn,
    AreaModeIn,
    AreaOut,
    CalibrationIn,
    CameraHealthOut,
    CameraIn,
    CameraOut,
    CameraPatch,
    DetectionCategoriesIn,
    DetectionCategoriesOut,
    DetectorOut,
    HealthOut,
    ModelVersionOut,
    RecordingIn,
    StorageOut,
)
from app.services.detection_settings import SELECTION_TTL_S, read_selection, write_selection
from app.services.recovery import WAITING_KEY
from app.services.retention import storage_verdict
from app.vision.categories import ALL_CATEGORIES, narrow, to_payload
from app.vision.geometry import polygon_area
from app.vision.model_catalog import UnknownDetector, available_detectors, resolve_choice

router = APIRouter(prefix="/api", tags=["system"])


def _categories_out(selected: frozenset[str]) -> DetectionCategoriesOut:
    """One builder, so GET and PUT cannot describe the same state differently.

    They had every reason to diverge: PUT knows what it just wrote and GET reads the row
    back, and a PUT that echoed its own input while GET reported the stored value would
    make a rejected category look accepted until the next reload.
    """
    return DetectionCategoriesOut(
        available=list(ALL_CATEGORIES),
        selected=[c for c in ALL_CATEGORIES if c in selected],
        apply_delay_s=SELECTION_TTL_S,
        manual_sessions_required="sack" not in selected,
    )


@router.get("/detection-categories", response_model=DetectionCategoriesOut)
def get_detection_categories(db: Session = DbSession) -> DetectionCategoriesOut:
    """Which of sack / human / vehicle / animal are being detected and counted.

    FS-1205's middle layer: the camera's standing default, read without a session.
    """
    return _categories_out(read_selection(db))


@router.put("/detection-categories", response_model=DetectionCategoriesOut)
def put_detection_categories(
    body: DetectionCategoriesIn, db: Session = DbSession
) -> DetectionCategoriesOut:
    """Set the selection.

    An unknown name is dropped rather than rejected with a 422, and the response says
    what was actually stored — so a client sending a category this build does not have
    sees it missing from `selected` instead of losing the whole request. Storing an empty
    selection is allowed: "detect nothing" is a legitimate instruction, and refusing it
    would be the system overruling the operator.
    """
    stored = write_selection(db, narrow(body.selected))
    return _categories_out(stored)


#: A loading zone smaller than this cannot contain a sack, so a camera calibrated
#: with one counts nothing while reporting healthy. Roughly a 100x100 px region.
MIN_ZONE_AREA_PX = 10_000.0
#: And the bed band must be tall enough to hold one. A band thinner than this makes
#: every interior zone degenerate, which is the same silent zero by another route.
MIN_BAND_PX = 40.0
#: Fewer vertices than this is not a polygon. Shared by the calibration validator and
#: the fixed-bed detection below, so the two cannot disagree about what counts as a
#: drawn bed.
MIN_ZONE_POINTS = 3


# ── Areas ──────────────────────────────────────────────────────────────────


def _uses_fixed_bed(camera: Camera) -> bool:
    zone = ((camera.calibration or {}).get("current") or {}).get("fixed_bed_zone") or []
    return len(zone) >= MIN_ZONE_POINTS


def _auto_sessions_possible(cameras: list[Camera]) -> bool:
    """Can BR-11 auto-start work here?

    Only if some camera can see a vehicle, because that is what a session opens
    against. A camera in fixed-bed mode cannot — it is pointed into the bed. An
    area with no cameras at all is reported as possible: nothing is configured
    yet, and warning about a limitation of a camera that does not exist would be
    noise on every fresh install.
    """
    return not cameras or any(not _uses_fixed_bed(camera) for camera in cameras)


def _area_out(area: LoadingArea, cameras: list[Camera]) -> AreaOut:
    return AreaOut(
        id=area.id,
        name=area.name,
        auto_sessions_possible=_auto_sessions_possible(
            [camera for camera in cameras if camera.area_id == area.id]
        ),
    )


@router.get("/areas", response_model=list[AreaOut])
def list_areas(db: Session = DbSession) -> list[AreaOut]:
    rows = db.execute(select(LoadingArea).order_by(LoadingArea.id)).scalars().all()
    cameras = list(db.execute(select(Camera)).scalars().all())
    return [_area_out(row, cameras) for row in rows]


@router.post("/areas", response_model=AreaOut, status_code=201)
def create_area(body: AreaIn, db: Session = DbSession) -> AreaOut:
    if db.execute(select(LoadingArea).where(LoadingArea.name == body.name)).scalars().first():
        raise HTTPException(status_code=409, detail="an area with that name already exists")
    row = LoadingArea(name=body.name)
    db.add(row)
    db.commit()
    db.refresh(row)
    # A brand-new area has no cameras, so nothing limits auto-start yet.
    return _area_out(row, [])


@router.put("/areas/{area_id}", response_model=AreaOut)
def rename_area(area_id: int, body: AreaIn, db: Session = DbSession) -> AreaOut:
    """FS-701 rename. Sessions reference the area by id, so history is unaffected."""
    area = db.get(LoadingArea, area_id)
    if area is None:
        raise HTTPException(status_code=404, detail="area not found")
    clash = (
        db.execute(
            select(LoadingArea).where(LoadingArea.name == body.name, LoadingArea.id != area_id)
        )
        .scalars()
        .first()
    )
    if clash is not None:
        raise HTTPException(status_code=409, detail="an area with that name already exists")
    area.name = body.name
    db.commit()
    db.refresh(area)
    return _area_out(area, list(db.execute(select(Camera)).scalars().all()))


@router.put("/areas/{area_id}/mode", response_model=AreaOut)
def set_area_mode(area_id: int, body: AreaModeIn, db: Session = DbSession) -> AreaOut:
    """FS-405 per-area AUTO/MANUAL. Stored on the area's open session if any."""
    area = db.get(LoadingArea, area_id)
    if area is None:
        raise HTTPException(status_code=404, detail="area not found")
    open_session = (
        db.execute(
            select(SessionRow).where(
                SessionRow.area_id == area_id,
                SessionRow.status.in_(("ACTIVE", "DEPARTING")),
            )
        )
        .scalars()
        .first()
    )
    if open_session is not None:
        open_session.mode = body.mode
        open_session.notes = [
            *(open_session.notes or []),
            {
                "kind": "MODE_CHANGED",
                "message": f"area mode changed to {body.mode}",
                "at": datetime.now(UTC).isoformat(),
            },
        ]
    db.commit()
    return _area_out(area, list(db.execute(select(Camera)).scalars().all()))


# ── Cameras ────────────────────────────────────────────────────────────────


def _camera_out(row: Camera, settings: Settings, *, waiting: bool = False) -> CameraOut:
    """One camera, with the warnings that belong to it.

    Every endpoint that returns a camera goes through here. Four of them used to build
    the response directly, so `banners` came back empty — the operator's own
    `below_floor` camera reported no warning right after they created it, and the
    Cameras screen filled the same field in from the list endpoint a moment later. A
    field that is populated on one response and empty on another for the same row is
    worse than one that is always absent: it reads as "this camera is fine now".
    """
    camera = CameraOut.model_validate(row)
    camera.banners = _banners_for(camera, settings, waiting=waiting)
    return camera


@router.get("/cameras", response_model=list[CameraOut])
def list_cameras(db: Session = DbSession, settings: Settings = AppSettings) -> list[CameraOut]:
    """The camera list, with `status` corrected for whether a worker is running.

    The Live and Grid screens read *this*, not `/api/health`, so applying the
    no-worker override only there left those two screens showing a green dot and a
    live-looking tile for a camera nobody is decoding — the exact display the
    override exists to prevent.
    """
    rows = db.execute(select(Camera).order_by(Camera.id)).scalars().all()
    workers = _worker_liveness(settings, [row.id for row in rows])
    waiting = _waiting_cameras(db, [row.id for row in rows])
    out = []
    for row in rows:
        camera = CameraOut.model_validate(row)
        if not workers.get(f"camera-worker:{row.id}", False):
            camera.status = "OFFLINE"
            # A camera nobody is decoding has no current rate. Leaving the last one it
            # reported makes a dead worker's stale reading look like a live measurement.
            camera.analysis_fps = None
        # Built from the CORRECTED status, not the stored one: the no-worker override
        # above is exactly the case where the two disagree, and banners derived from
        # the row would say OK for a camera this response reports as OFFLINE.
        camera.banners = _banners_for(camera, settings, waiting=row.id in waiting)
        out.append(camera)
    return out


@router.post("/cameras", response_model=CameraOut, status_code=201)
def create_camera(
    body: CameraIn, db: Session = DbSession, settings: Settings = AppSettings
) -> CameraOut:
    """FS-101: probe before accepting. A camera that cannot be opened is a 422 with
    the reason, not a row that silently never produces frames."""
    from app.vision.stream import probe_stream

    if db.get(LoadingArea, body.area_id) is None:
        raise HTTPException(status_code=422, detail="area_id does not exist")
    probe = probe_stream(body.stream_url)
    if not probe.get("ok"):
        raise HTTPException(
            status_code=422,
            detail={"error": "the stream could not be opened", "probe": probe},
        )
    row = Camera(
        name=body.name,
        area_id=body.area_id,
        stream_url=body.stream_url,
        is_primary=body.is_primary,
        status="OK",
        probe=probe,
        below_floor=bool(probe.get("below_floor")),
    )
    db.add(row)
    if body.is_primary:
        db.flush()
        db.execute(
            update(Camera)
            .where(Camera.area_id == body.area_id, Camera.id != row.id)
            .values(is_primary=False)
        )
    db.commit()
    db.refresh(row)
    return _camera_out(row, settings, waiting=row.id in _waiting_cameras(db, [row.id]))


@router.put("/cameras/{camera_id}", response_model=CameraOut)
def update_camera(
    camera_id: int,
    body: CameraPatch,
    db: Session = DbSession,
    settings: Settings = AppSettings,
) -> CameraOut:
    row = db.get(Camera, camera_id)
    if row is None:
        raise HTTPException(status_code=404, detail="camera not found")
    if body.name is not None:
        row.name = body.name
    if body.stream_url is not None and body.stream_url != row.stream_url:
        # Re-probe on a URL change. The stored probe is what every calibration is
        # scaled against, so a camera repointed at a different stream (or the same
        # one re-encoded at another resolution) would otherwise keep converting the
        # operator's 0-1 zone against a frame size that no longer exists.
        from app.vision.stream import probe_stream

        probe = probe_stream(body.stream_url)
        if not probe.get("ok"):
            raise HTTPException(
                status_code=422,
                detail={"error": "the stream could not be opened", "probe": probe},
            )
        row.stream_url = body.stream_url
        row.probe = probe
        row.below_floor = bool(probe.get("below_floor"))
        old = (row.calibration or {}).get("current") or {}
        if old:
            # The zone is normalised, so it still MEANS the same thing — but the
            # operator should confirm it against the new view rather than be told
            # nothing changed.
            row.calibration = {
                **(row.calibration or {}),
                "recalibration_recommended": "the stream changed; confirm the zone",
            }
    if body.is_primary is not None:
        row.is_primary = body.is_primary
        if body.is_primary:
            # FS-501 is a data invariant: two primaries double-count every sack.
            db.execute(
                update(Camera)
                .where(Camera.area_id == row.area_id, Camera.id != row.id)
                .values(is_primary=False)
            )
    if body.detect_categories is not None:
        # SAC-42. Stored in the same shape `system_state` and `sessions` use, through the
        # same `to_payload`, so one reader handles all three. An unknown name is dropped by
        # `narrow` rather than 422'd, and the response says what was stored — so a client
        # sending a category this build lacks sees it missing instead of losing the request.
        #
        # An OPEN load's own choice still wins over this while it runs (see
        # `resolve_selection`): changing a camera mid-load must not silently change what the
        # load in progress is counting.
        row.detect_categories = to_payload(narrow(body.detect_categories))
    if body.detect_model is not None:
        # SAC-61 · FS-1402. Validated against the CATALOGUE, not against the filesystem, and the
        # difference is the whole point: `Path.is_file()` would accept the COCO context
        # export — a real file, a real ONNX — and leave this camera counting every worker
        # on the bed as a sack. A typo refused here is a message the operator can read; a
        # typo accepted here is a worker that dies on next start behind a dot that says
        # only OFFLINE.
        wanted = body.detect_model.strip()
        if not wanted:
            row.detect_model = None  # Back to `model.active`, whatever it is called.
        else:
            try:
                resolve_choice(settings, wanted)
            except UnknownDetector as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            row.detect_model = wanted
    db.commit()
    db.refresh(row)
    return _camera_out(row, settings, waiting=row.id in _waiting_cameras(db, [row.id]))


@router.delete("/cameras/{camera_id}", status_code=204)
def delete_camera(camera_id: int, db: Session = DbSession) -> Response:
    """SAC-43. There was no way to remove a camera at all.

    A wrong URL, a phone that moved, a camera created to hold a calibration — every
    mistake was permanent, and a camera whose stream can never open leaves a worker
    crash-looping and a red row on the screen for ever.

    Count events are NOT deleted with it. `count_events.camera_id` is `SET NULL`, so
    an analysis that has already been signed off keeps its number; what disappears is
    the camera, not the history of what it counted. Deleting the counts to tidy up a
    row would destroy the only record of a load.
    """
    row = db.get(Camera, camera_id)
    if row is None:
        raise HTTPException(status_code=404, detail="camera not found")
    was_primary, area_id = row.is_primary, row.area_id
    db.delete(row)
    db.flush()
    if was_primary:
        # FS-501: exactly one Primary commits counts for an area. Deleting the
        # Primary without promoting anyone leaves the area counting NOTHING while
        # every remaining camera still shows a green dot — the silent-zero shape
        # this project keeps meeting. Promote the oldest survivor.
        heir = db.execute(
            select(Camera).where(Camera.area_id == area_id).order_by(Camera.id).limit(1)
        ).scalar_one_or_none()
        if heir is not None:
            heir.is_primary = True
    db.commit()
    return Response(status_code=204)


@router.put("/cameras/{camera_id}/calibration", response_model=CameraOut)
def set_calibration(
    camera_id: int,
    body: CalibrationIn,
    db: Session = DbSession,
    settings: Settings = AppSettings,
) -> CameraOut:
    """FS-103. Versioned in JSONB, and validated before it can silence a camera.

    **The wire format is normalised 0–1**, which is what the editor draws and what
    survives an encoder resolution change. It is validated by converting to pixels
    against this camera's probed frame size — the same conversion the worker will
    do — so a zone that would be degenerate in pixels is refused here rather than
    stored and silently zero-counting.
    """
    from app.vision.pipeline import Calibration

    row = db.get(Camera, camera_id)
    if row is None:
        raise HTTPException(status_code=404, detail="camera not found")
    probe = row.probe or {}
    # The floor from FS-102 when the probe did not report a size: any plausible
    # frame is large enough for the degeneracy check to be meaningful.
    width = int(probe.get("width") or 1920)
    height = int(probe.get("height") or 1080)
    try:
        pixels = Calibration.from_normalised(
            [(float(x), float(y)) for x, y in body.loading_zone],
            (body.bed_band.y1, body.bed_band.y2),
            width=width,
            height=height,
            fixed_bed_zone=(
                [(float(x), float(y)) for x, y in body.fixed_bed_zone]
                if body.fixed_bed_zone
                else None
            ),
        )
    except ValueError as exc:
        # A half-drawn polygon or an inverted bed band makes the camera count zero
        # and raise nothing, so it is refused here rather than stored.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    band_px = pixels.bed_band[1] - pixels.bed_band[0]
    if band_px < MIN_BAND_PX:
        # The neighbouring guard to the polygon one, and it was missing: a band of
        # y1=0, y2=0.0005 is 0.54 px on a 1080p frame, passes 0-1 validation, and
        # makes `interior_zone` degenerate for every vehicle — the identical silent
        # zero, through the field nobody checked.
        raise HTTPException(
            status_code=422,
            detail=(
                f"the vehicle-bed band is {band_px:.1f} px tall on a {width}x{height} "
                "frame — too thin to contain a sack, so the camera would count nothing"
            ),
        )
    if body.fixed_bed_zone is not None:
        # Same guard as the loading zone, and for the same reason: a bed drawn too
        # small to hold a sack counts nothing while the camera reports healthy. It
        # is checked separately because in fixed-bed mode this polygon — not the
        # loading zone — is the region the count actually depends on.
        if len(body.fixed_bed_zone) < MIN_ZONE_POINTS:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"the vehicle-bed area needs at least {MIN_ZONE_POINTS} points; a "
                    "half-drawn one would make the camera count nothing"
                ),
            )
        bed_px = polygon_area(pixels.fixed_bed_zone or [])
        if bed_px < MIN_ZONE_AREA_PX:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"the vehicle-bed area covers {bed_px:.0f} px² of a {width}x{height} "
                    "frame — too small to contain a sack, so the camera would count nothing"
                ),
            )
    if pixels.loading_zone and polygon_area(pixels.loading_zone) < MIN_ZONE_AREA_PX:
        raise HTTPException(
            status_code=422,
            detail=(
                f"the loading zone covers {polygon_area(pixels.loading_zone):.0f} px² of a "
                f"{width}x{height} frame — too small to contain a sack, so the camera would "
                "count nothing"
            ),
        )
    history = list((row.calibration or {}).get("history", []))
    current = (row.calibration or {}).get("current")
    if current:
        history.append(current)
    row.calibration = {
        "current": {
            "loading_zone": [list(point) for point in body.loading_zone],
            "bed_band": {"y1": body.bed_band.y1, "y2": body.bed_band.y2},
            "ref_frame": body.ref_frame,
            # Stored even when None, so a reader can tell "this camera uses FS-306"
            # from "this calibration predates the fixed-bed option".
            "fixed_bed_zone": (
                [list(point) for point in body.fixed_bed_zone] if body.fixed_bed_zone else None
            ),
            "saved_at": datetime.now(UTC).isoformat(),
        },
        "history": history[-20:],
    }
    db.commit()
    db.refresh(row)
    return _camera_out(row, settings, waiting=row.id in _waiting_cameras(db, [row.id]))


@router.post("/cameras/{camera_id}/recording", response_model=CameraOut)
def set_recording(
    camera_id: int,
    body: RecordingIn,
    db: Session = DbSession,
    settings: Settings = AppSettings,
) -> CameraOut:
    row = db.get(Camera, camera_id)
    if row is None:
        raise HTTPException(status_code=404, detail="camera not found")
    row.recording_policy = body.policy
    row.recording_retention_days = body.retention_days
    db.commit()
    db.refresh(row)
    return _camera_out(row, settings, waiting=row.id in _waiting_cameras(db, [row.id]))


# ── Alerts ─────────────────────────────────────────────────────────────────


alerts_router = APIRouter(prefix="/api/alerts", tags=["alerts"])


@alerts_router.get("", response_model=list[AlertOut])
def list_alerts(
    db: Session = DbSession,
    unreviewed: bool | None = None,
    active: bool | None = None,
    severity: str | None = None,
    code: str | None = None,
    session_id: int | None = None,
    camera_id: int | None = None,
    limit: int = Query(200, ge=1, le=1000),
) -> list[AlertOut]:
    query = select(Alert)
    if unreviewed:
        query = query.where(Alert.reviewed_at.is_(None))
    if active is not None:
        # "Still happening" and "nobody has looked at it" are different facts, and
        # the banner strip needs the first one. Driving banners off `unreviewed`
        # meant marking an alert reviewed removed the "Camera Offline — Sack Count
        # May Be Incomplete" banner while the camera was still down (FS-602: banners
        # clear on condition END).
        query = query.where(Alert.ended_at.is_(None) if active else Alert.ended_at.is_not(None))
    if severity:
        query = query.where(Alert.severity == severity)
    if code:
        query = query.where(Alert.code == code)
    if session_id is not None:
        query = query.where(Alert.session_id == session_id)
    if camera_id is not None:
        query = query.where(Alert.camera_id == camera_id)
    rows = db.execute(query.order_by(Alert.started_at.desc()).limit(limit)).scalars().all()
    return [AlertOut.model_validate(row) for row in rows]


@alerts_router.post("/{alert_id}/review", response_model=AlertOut)
def review_alert(alert_id: int, db: Session = DbSession) -> AlertOut:
    row = db.get(Alert, alert_id)
    if row is None:
        raise HTTPException(status_code=404, detail="alert not found")
    if row.reviewed_at is None:
        row.reviewed_at = datetime.now(UTC)
        db.commit()
        db.refresh(row)
    return AlertOut.model_validate(row)


# ── Media ──────────────────────────────────────────────────────────────────


media_router = APIRouter(prefix="/api/media", tags=["media"])
DELETABLE_KINDS = {"UPLOAD_SRC", "UPLOAD_ANNOTATED", "FULL_VIDEO", "IMAGE_FIRST", "IMAGE_FINAL"}


#: SAC-59. A session archive lives in the object store, not on this disk. Its `path` is
#: an `s3://...` URI, and `_resolved_path` would otherwise resolve it as a relative
#: filename under the media root and answer 410 "no longer on disk" — which reads as data
#: loss about an object that is present and correct.
OBJECT_STORE_SCHEME = "s3://"


def _resolved_path(asset: MediaAsset, settings: Settings) -> Path:
    if asset.path.startswith(OBJECT_STORE_SCHEME):
        raise HTTPException(
            status_code=409,
            detail=(
                f"{asset.kind} is stored in the object store, not on this disk — "
                f"download it from /api/sessions/{asset.session_id}/archive.zip"
            ),
        )
    root = Path(settings.media_root).resolve()
    path = Path(asset.path)
    resolved = (path if path.is_absolute() else root / path).resolve()
    if not resolved.is_relative_to(root):
        # Only this system writes these rows, but a stored path outside the media
        # root is still refused: the check is free and a tampered row is exactly
        # when it matters.
        raise HTTPException(status_code=409, detail="stored media path is outside the media root")
    if not resolved.is_file():
        raise HTTPException(status_code=410, detail="the media file is no longer on disk")
    return resolved


@media_router.get("/{asset_id}")
def get_media(
    asset_id: int, db: Session = DbSession, settings: Settings = AppSettings
) -> FileResponse:
    """Served by id, never by path. FileResponse handles HTTP Range for MP4 seek."""
    asset = db.get(MediaAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="media not found")
    return FileResponse(_resolved_path(asset, settings))


@media_router.get("/{asset_id}/download")
def download_media(
    asset_id: int, db: Session = DbSession, settings: Settings = AppSettings
) -> FileResponse:
    asset = db.get(MediaAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="media not found")
    path = _resolved_path(asset, settings)
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


@media_router.delete("/{asset_id}", status_code=204)
def delete_media(
    asset_id: int, db: Session = DbSession, settings: Settings = AppSettings
) -> Response:
    """FR-1308: uploads, full videos and images only.

    Evidence clips attached to an alert are NOT deletable here — deleting the proof
    behind an uncertainty flag would leave the flag unanswerable.
    """
    asset = db.get(MediaAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="media not found")
    if asset.kind not in DELETABLE_KINDS:
        raise HTTPException(
            status_code=409,
            detail=f"{asset.kind} is evidence for an alert or session and cannot be deleted here",
        )
    try:
        _resolved_path(asset, settings).unlink(missing_ok=True)
    except HTTPException:
        pass  # already gone from disk; still drop the row
    db.delete(asset)
    db.commit()
    return Response(status_code=204)


# ── System ─────────────────────────────────────────────────────────────────


@router.get("/health", response_model=HealthOut)
def health(db: Session = DbSession, settings: Settings = AppSettings) -> HealthOut:
    camera_rows = list(db.execute(select(Camera).order_by(Camera.id)).scalars())
    health_waiting = _waiting_cameras(db, [row.id for row in camera_rows])
    cameras = [
        CameraHealthOut(
            id=row.id,
            name=row.name,
            status=row.status,  # type: ignore[arg-type]
            below_floor=row.below_floor,
            fps=(row.probe or {}).get("fps"),
            analysis_fps=row.analysis_fps,
            banners=_banners_for(row, settings, waiting=row.id in health_waiting),
        )
        for row in camera_rows
    ]
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001 - health must report, not raise
        db_ok = False
    model = active_model(db)
    workers = _worker_liveness(settings, [row.id for row in cameras])
    # A camera whose worker is not running is not being watched, whatever the row
    # says. Reported here rather than trusted from `Camera.status`, because a stale
    # OK on a stopped worker is exactly the failure this field exists to catch.
    for entry in cameras:
        if not workers.get(f"camera-worker:{entry.id}", False):
            entry.status = "OFFLINE"
            if BANNER_NO_WORKER not in entry.banners:
                entry.banners = [*entry.banners, BANNER_NO_WORKER]
    return HealthOut(
        cameras=cameras,
        db=db_ok,
        redis=_redis_ok(settings),
        workers=workers,
        model_version_name=model.name if model else None,
        bring_up_model=show_bring_up_banner(model, settings),
    )


#: Shown when no process is decoding a camera. Distinct from CAMERA_OFFLINE (the
#: stream is down) because the fix is different: one is a cable, the other a service.
BANNER_NO_WORKER = "No worker is processing this camera — nothing is being counted"


def _worker_liveness(settings: Settings, camera_ids: list[int]) -> dict[str, bool]:
    """Which services have beaten recently. Unknown is reported as down."""
    from app.core.heartbeat import check
    from app.core.redisbus import make_redis

    names: list[tuple[str, int | None]] = [
        ("session-manager", None),
        ("camera-supervisor", None),
        *[("camera-worker", camera_id) for camera_id in camera_ids],
    ]
    try:
        client = make_redis(settings.redis_url)
    except Exception:  # noqa: BLE001 - no Redis means nothing can be confirmed alive
        return {
            f"{service}:{instance}" if instance else service: False for service, instance in names
        }
    out: dict[str, bool] = {}
    for service, instance in names:
        key = f"{service}:{instance}" if instance is not None else service
        out[key] = check(client, service, instance).alive
    return out


@router.get("/detectors", response_model=list[DetectorOut])
def list_detectors(settings: Settings = AppSettings) -> list[DetectorOut]:
    """The sack detectors installed on this box, with what is measured about each.

    SAC-61 · FS-1401. Separate from `/models`, which lists `model_versions` rows — the
    registry records what has been *activated*, this records what is *installable*, and
    for four days the two answers differed in the way that mattered: the registry named
    an unmeasured detector as active while a measured one sat unlisted in `models/`.

    This is what makes the camera field a choice rather than a free-text path. A field an
    operator types a filename into is a field that accepts a typo, and the symptom of that
    typo is a camera worker that will not start.
    """
    return [
        DetectorOut(
            path=c.path,
            name=c.name,
            is_default=c.is_default,
            layout=c.layout,
            input_size=c.input_size,
            classes=c.classes,
            precision=c.precision,
            recall=c.recall,
            map50=c.map50,
            label_provenance=c.label_provenance,
            caveat=c.caveat,
            meets_floor=c.meets_floor,
            measured=c.measured,
            problem=c.problem,
        )
        for c in available_detectors(settings)
    ]


@router.get("/models", response_model=list[ModelVersionOut])
def list_models(db: Session = DbSession) -> list[ModelVersionOut]:
    """The registry, newest first (UX §4.7).

    `validated` is computed here rather than read from a column so that one rule
    decides it everywhere: a model is validated only if its recorded precision and
    recall both clear NFR-204's 0.97 floor. A row whose metrics are missing is not
    validated — the honest answer for a model nobody measured.
    """
    rows = db.execute(select(ModelVersion).order_by(ModelVersion.created_at.desc())).scalars()
    out = []
    for row in rows:
        metrics = row.metrics or {}
        out.append(
            ModelVersionOut(
                id=row.id,
                name=row.name,
                engine_path=row.engine_path,
                is_active=row.is_active,
                created_at=row.created_at,
                precision=metrics.get("precision"),
                recall=metrics.get("recall"),
                dataset=metrics.get("dataset"),
                validated=not is_bring_up(row),
            )
        )
    return out


class _Bannerable(Protocol):
    """What a banner is derived from — an ORM row or a response model.

    Callers pass whichever carries the status this response will actually report. The
    two differ exactly where it matters: `list_cameras` overrides the stored status for
    a camera with no worker, so banners built from the row would contradict the status
    beside them.
    """

    # Read-only members, so a narrower type satisfies them. Declared as mutable
    # attributes they are invariant, and `CameraOut.status` — a Literal of the four
    # statuses — would not match a plain `str`.
    @property
    def status(self) -> str: ...

    @property
    def below_floor(self) -> bool: ...

    @property
    def analysis_fps(self) -> float | None: ...


def _waiting_cameras(db: Session, camera_ids: list[int]) -> set[int]:
    """Which cameras are waiting for a publisher (SAC-48).

    One query for the page rather than one per camera, the same way the alert counts are
    fetched: an operator with several cameras must not pay a round trip each to find out
    which of them are simply not switched on yet.
    """
    if not camera_ids:
        return set()
    keys = {WAITING_KEY.format(camera_id=cid): cid for cid in camera_ids}
    rows = db.execute(select(SystemState).where(SystemState.key.in_(keys))).scalars().all()
    return {
        keys[row.key]
        for row in rows
        if isinstance(row.value, dict) and row.value.get("waiting") is True
    }


def _banners_for(camera: _Bannerable, settings: Settings, *, waiting: bool = False) -> list[str]:
    from app.vision.health import (
        BANNER_BELOW_FLOOR,
        BANNER_OFFLINE,
        BANNER_POOR_VIEW,
        BANNER_WAITING,
        low_rate_banner,
    )

    out: list[str] = []
    if camera.status in ("OFFLINE", "UNREACHABLE"):
        # SAC-48. The waiting sentence REPLACES the offline one rather than joining it.
        # Both at once would be self-contradictory to read — "cannot be reached" beside
        # "press start on the phone" — and the operator would have to guess which applies.
        out.append(BANNER_WAITING if waiting else BANNER_OFFLINE)
    elif camera.status == "POOR_VIEW":
        out.append(BANNER_POOR_VIEW)
    if camera.below_floor:
        out.append(BANNER_BELOW_FLOOR)
    # SAC-45. A camera can be OK, in focus, above the quality floor, and still be
    # analysed too slowly to count a dropping sack. That is a separate fact from every
    # status above, so it is a separate banner rather than a status that would hide one.
    #
    # `settings` is required rather than optional: as a default-None parameter, a caller
    # that forgot it got a response with this warning silently missing, which is the
    # failure mode the warning exists to prevent.
    floor = settings.pipeline.min_analysis_fps
    measured = camera.analysis_fps
    # `is not None` explicitly: a measured 0.0 means "analysing nothing at all", which
    # is the most alarming reading there is and must not be skipped as falsy.
    if floor > 0 and measured is not None and measured < floor:
        out.append(low_rate_banner(measured, floor, settings.fsm.t_confirm_in_s))
    return out


def _redis_ok(settings: Settings) -> bool:
    try:
        import redis

        redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1).ping()
        return True
    except Exception:  # noqa: BLE001 - health must report, not raise
        return False


@router.get("/storage", response_model=StorageOut)
def storage(db: Session = DbSession, settings: Settings = AppSettings) -> StorageOut:
    """FS-903 storage meter.

    The level comes from `retention.storage_verdict`, which is also what the
    retention worker and the upload guard consult. It used to be re-derived here from
    the same three numbers, and two mutations of this copy — never returning STOP, and
    never returning WARN — survived the entire suite: the boundaries agreed by
    coincidence and nothing held them together. One ladder, one place.

    A disk that cannot be measured is reported as a fault, not as a 500. The Settings
    badge is the only place an operator learns the volume is filling; a 500 leaves it
    frozen at its last good value, so a lost media volume surfaces nowhere at all.
    """
    thresholds = settings.storage
    try:
        verdict = storage_verdict(
            settings.media_root,
            warn_pct=thresholds.warn_pct,
            alert_pct=thresholds.alert_pct,
            stop_pct=thresholds.stop_pct,
        )
        usage = shutil.disk_usage(settings.media_root)
        total_bytes = usage.total
    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "the media volume could not be measured",
                "media_root": str(settings.media_root),
                "reason": str(exc),
            },
        ) from exc

    by_kind = {
        str(kind): int(total or 0)
        for kind, total in db.execute(
            select(MediaAsset.kind, func.sum(MediaAsset.size_bytes)).group_by(MediaAsset.kind)
        ).all()
    }
    return StorageOut(
        used_pct=round(verdict.used_pct, 2),
        total_bytes=total_bytes,
        free_bytes=verdict.free_bytes,
        by_kind=by_kind,
        level=verdict.level,  # type: ignore[arg-type]
    )
