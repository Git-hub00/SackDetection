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

import json
import shutil
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import structlog
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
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
    CameraProbeOut,
    DetectorOut,
    HealthOut,
    ModelVersionOut,
    RecordingIn,
    RelayCameraIn,
    RelayCameraOut,
    RelayTargetOut,
    StorageOut,
)
from app.services.alerts import CATALOGUE
from app.services.events import OPEN_SESSION_STATUSES
from app.services.recovery import WAITING_KEY, WORKER_FAULT_KEY
from app.services.relay import (
    DEFAULT_INGEST_PATH,
    ingest_path_of,
    next_ingest_path,
    private_address_advice,
    publish_target,
)
from app.services.retention import storage_verdict
from app.vision.calibration_store import (
    BED_COVERS_WATCHED_AREA_RATIO,
    bed_covers_the_watched_area,
    watched_area_or_whole_frame,
)
from app.vision.geometry import polygon_area, polygon_meets_itself
from app.vision.model_catalog import UnknownDetector, available_detectors, resolve_choice
from app.vision.sources import Resolution, redacted

log = structlog.get_logger("system-api")

router = APIRouter(prefix="/api", tags=["system"])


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
        # SAC-65. Passed through exactly as stored, NULL included: "nobody has written a
        # note" is not "the note is empty", and the screen renders the two differently.
        note=area.note,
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
    row = LoadingArea(name=body.name, note=body.note)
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
    if "note" in body.model_fields_set:
        # Only when the request actually carried the field. `AreaIn.note` defaults to None,
        # so writing it unconditionally would mean renaming a loading point silently
        # deleted the note somebody had written about it — and the response would look
        # entirely correct, because it would report the row it had just emptied.
        area.note = body.note
    db.commit()
    db.refresh(area)
    return _area_out(area, list(db.execute(select(Camera)).scalars().all()))


@router.delete("/areas/{area_id}", status_code=204)
def delete_area(area_id: int, db: Session = DbSession) -> Response:
    """Remove a loading point — FS-701.

    The Settings screen has offered a Remove button on every loading point since the
    approved design, and there was no route behind it: the button answered 405 and the
    screen reported "could not be removed: Method Not Allowed", which is honest about the
    failure and useless about the cause.

    **Refused with a 409 while anything still points at it**, and the message names what.
    Two things can:

    * a **camera** assigned to it. `cameras.area_id` is `NOT NULL` with no `ON DELETE`, so
      the database would refuse anyway — but as a 500 with a constraint name in it. The
      operator's actual next step is to move or remove the camera first, and only a 409 can
      say so.
    * a **load** recorded at it. `sessions.area_id` is likewise unqualified, and this is the
      case worth refusing on purpose rather than by accident: a loading point's name is how
      every finished load at it is identified on screen and in a downloaded count sheet.
      Deleting the point would leave those loads pointing at a row that no longer exists,
      so a month-old dispute could no longer be told where it happened.

    Cascading either of those would trade a blocked button for silent history loss, which
    is the worse failure and the harder one to notice. So an established loading point is
    permanent by design, and the 409 says which of the two is holding it — a mistyped point
    created five minutes ago has neither and deletes cleanly, which is the case the button
    exists for.
    """
    area = db.get(LoadingArea, area_id)
    if area is None:
        raise HTTPException(status_code=404, detail="loading point not found")

    cameras = list(db.execute(select(Camera).where(Camera.area_id == area_id)).scalars().all())
    if cameras:
        names = ", ".join(c.name for c in cameras)
        raise HTTPException(
            status_code=409,
            detail=(
                f"{area.name} still has {len(cameras)} camera"
                f"{'' if len(cameras) == 1 else 's'} on it ({names}). "
                "Move or remove them first."
            ),
        )

    loads = db.execute(
        select(func.count()).select_from(SessionRow).where(SessionRow.area_id == area_id)
    ).scalar_one()
    if loads:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{area.name} has {loads} load{'' if loads == 1 else 's'} recorded against "
                "it. Deleting it would leave those loads with nowhere to say they happened, "
                "so it is kept."
            ),
        )

    db.delete(area)
    db.commit()
    return Response(status_code=204)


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


def _camera_row_out(row: Camera) -> CameraOut:
    """`CameraOut` from a row, with the credential already taken out of it.

    SAC-96. THE ONE PLACE a `CameraOut` is built, and the reason it exists rather than the
    redaction living in `_camera_out`: `_camera_out`'s docstring says "every endpoint that
    returns a camera goes through here", and that was not true — `list_cameras` builds its
    own, because it has to override `status` BEFORE banners are derived from it. So a
    redaction applied in `_camera_out` alone left `GET /api/cameras` — the endpoint the
    ticket names — still publishing every camera's password. Found by the invariant test,
    not by reading.

    A CCTV camera's RTSP URL legitimately carries `user:pass@`: that is the shape
    `ops/find-camera.*` prints and `ops/first-camera.md` tells an operator to paste, so it is
    the shape most rows hold. R-06 records that this stack has no authentication of its own,
    and the pilot answers port 80 to the internet, so this response was every camera's
    password readable without logging in, because there is no logging in.

    `redacted()` rebuilds from the parse rather than editing the string, so a password
    containing `@` or `:` cannot survive it, and a URL with no userinfo comes back unchanged
    — most phone rows — so there is no second path deciding whether to apply it. The host,
    port and path stay readable: an operator diagnosing one of four cameras has to see WHICH
    address this row holds, and dropping the field would push them to the database to answer
    a question the page used to answer.

    The STORED row is untouched. A worker opens `row.stream_url`, and every write path takes
    the URL from the request body, never from a response, so nothing round-trips the redacted
    form back into the database. Verified before the change: the browser reads this field
    only to display it.
    """
    camera = CameraOut.model_validate(row)
    camera.stream_url = redacted(row.stream_url)
    return camera


def _camera_out(
    row: Camera,
    settings: Settings,
    *,
    waiting: bool = False,
    fault: str | None = None,
    host: str | None = None,
) -> CameraOut:
    """One camera, with the warnings that belong to it.

    One of the three places `_banners_for` is called, and NOT the only one — see below. Four
    endpoints used to build the response directly, so `banners` came back empty — the operator's own
    `below_floor` camera reported no warning right after they created it, and the
    Cameras screen filled the same field in from the list endpoint a moment later. A
    field that is populated on one response and empty on another for the same row is
    worse than one that is always absent: it reads as "this camera is fine now".

    **This docstring has now been wrong twice, and the second time was while correcting the
    first.** It said "every endpoint that returns a camera goes through here", full stop.
    That was false: `list_cameras` builds its own, because it has to correct `status` before
    banners are derived from it. The claim mattered — SAC-96's redaction was placed here on
    the strength of it, and therefore did not cover `GET /api/cameras`, the endpoint the
    ticket names. The correction said "every endpoint that returns a camera WITH BANNERS",
    and review measured that too: `_banners_for` has three call sites — here, `list_cameras`
    and `health` — so a camera comes back from `GET /api/cameras` with banners populated
    without passing through this function.

    What every camera response really shares is `_camera_row_out`, which is where the
    credential comes out, and a test pins that there is exactly one construction site. This
    function adds banners for the single-row callers; it is not a funnel and no future change
    should be reasoned about as though it were.
    """
    camera = _camera_row_out(row)
    camera.banners = _banners_for(camera, settings, waiting=waiting, fault=fault, host=host)
    return camera


def _one_camera_out(row: Camera, settings: Settings, db: Session) -> CameraOut:
    """`_camera_out` for a single row, with both of its `system_state` notes read.

    A funnel of its own because there are now two of those notes and four callers. Each of
    those callers reading them separately is how one endpoint ends up reporting a fault and
    the next one does not — the exact drift the docstring above records for `banners`.

    SAC-87. The host sentence needs every camera's rate, not this row's, so it is read here:
    every row's `analysis_fps` AS STORED, which is the rule this response already reports its
    own row's rate by (`_camera_row_out` copies the column). `create_camera` returns through
    here, so a camera whose arrival puts the host short is told so on the 201 that confirms
    it — its own rate is still unmeasured and the others' already add up short.
    """
    stored = list(db.execute(select(Camera.analysis_fps)).scalars())
    return _camera_out(
        row,
        settings,
        waiting=row.id in _waiting_cameras(db, [row.id]),
        fault=_camera_faults(db, [row.id]).get(row.id),
        host=_host_capacity_sentence(stored, len(stored), settings),
    )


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
    faults = _camera_faults(db, [row.id for row in rows])
    out = []
    for row in rows:
        camera = _camera_row_out(row)
        if not workers.get(f"camera-worker:{row.id}", False):
            camera.status = "OFFLINE"
            # A camera nobody is decoding has no current rate. Leaving the last one it
            # reported makes a dead worker's stale reading look like a live measurement.
            camera.analysis_fps = None
        out.append(camera)
    # SAC-87. One sentence for the host, from the rates THIS response reports — taken after
    # the override above, so a dead worker's stale reading is not summed into a total presented
    # as current. It goes on every camera, so it is built once all of them are known.
    host = _host_capacity_sentence([camera.analysis_fps for camera in out], len(out), settings)
    for row, camera in zip(rows, out, strict=True):
        # Built from the CORRECTED status, not the stored one: the no-worker override
        # above is exactly the case where the two disagree, and banners derived from
        # the row would say OK for a camera this response reports as OFFLINE.
        camera.banners = _banners_for(
            camera,
            settings,
            waiting=row.id in waiting,
            fault=faults.get(row.id),
            # This is the response the Live and Grid screens read, and until now the
            # no-worker sentence was only ever built by `/api/health` — which nothing in the
            # dashboard fetches. So the one banner that distinguishes "a service is not
            # running" from "a cable is out" existed and reached no screen.
            no_worker=not workers.get(f"camera-worker:{row.id}", False),
            host=host,
        )
    return out


def _announce_demotions(
    db: Session,
    *,
    area_id: int,
    promoted: Camera,
    demoted_ids: Sequence[int],
) -> None:
    """Say that a bay's main camera changed, instead of only doing it (SAC-88).

    The three places that set `is_primary` wrote the demotion as a bare UPDATE: no alert,
    no note, no log line, nothing on any screen. A demoted camera stops taking FS-901
    arrival stills, stops raising counting uncertainties, and — unless "counts sacks" is
    ticked on it — stops counting altogether, because the worker chooses a real commit sink
    or a shadow one from this flag. So a routine-looking edit could take a camera off the
    count silently, which is this project's defining failure shape.

    Worse, `is_primary` is part of the supervisor's worker signature, so flipping it
    RESTARTS the other camera's worker within the rescan interval — and a restart mid-load
    is SAC-95. The two tickets are one incident; this makes the trigger visible.

    Raised once per ACTUAL demotion, not once per camera added. Adding the first camera to
    a bay demotes nothing and says nothing, so commissioning a site does not fill the
    review queue — the row appears only when a camera that WAS the main one stopped being
    it. An operator learns of the change from the review queue: the camera payload does not
    carry the demoted ids, and this used to return them for a caller that never existed.
    """
    if not demoted_ids:
        return
    now = datetime.now(UTC)
    rows = db.execute(select(Camera).where(Camera.id.in_(list(demoted_ids)))).scalars().all()
    open_session_id = db.execute(
        select(SessionRow.id)
        .where(SessionRow.area_id == area_id, SessionRow.status.in_(OPEN_SESSION_STATUSES))
        .order_by(SessionRow.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    spec = CATALOGUE["PRIMARY_CHANGED"]
    for demoted in rows:
        # The consequence, not just the fact. "No longer the main camera" is jargon; what
        # an operator needs to know is whether this camera has stopped counting, and that
        # depends on `counts_sacks`, so the sentence is built from it rather than fixed.
        loses_counting = not bool(demoted.counts_sacks)
        consequence = (
            "It will stop counting sacks and stop taking arrival photos."
            if loses_counting
            else "It keeps counting sacks, but will stop taking arrival photos."
        )
        db.add(
            Alert(
                session_id=open_session_id,
                camera_id=demoted.id,
                code="PRIMARY_CHANGED",
                severity=spec.severity,
                message=(
                    f"{demoted.name} is no longer the main camera for this bay — "
                    f"{promoted.name} is. {consequence}"
                ),
                started_at=now,
                # A moment, so it closes as it opens: the change has already happened.
                ended_at=now,
                extra={
                    "demoted_camera_id": int(demoted.id),
                    "promoted_camera_id": int(promoted.id),
                    "lost_counting": loses_counting,
                },
            )
        )
        log.info(
            "primary_camera_changed",
            area_id=area_id,
            demoted_camera_id=int(demoted.id),
            promoted_camera_id=int(promoted.id),
            lost_counting=loses_counting,
            session_id=open_session_id,
        )


@router.post("/cameras", response_model=CameraOut, status_code=201)
def create_camera(
    body: CameraIn, db: Session = DbSession, settings: Settings = AppSettings
) -> CameraOut:
    """FS-101: probe before accepting. A camera that cannot be opened is a 422 with
    the reason, not a row that silently never produces frames.

    SAC-68. The probe goes through `sources.resolve_source`, which is also what
    `POST /api/cameras/{id}/test` calls — one resolver, so a camera cannot be accepted by
    one rule and later reported unreachable by another. For an `RTSP` camera that resolver
    is exactly the single `probe_stream` of the address as typed that this endpoint has
    always done. For an `IPWEBCAM` phone it tries the app's candidate endpoints in order
    and **stores the URL that answered**, because those endpoints differ between builds of
    the app and a hard-coded guess fails as a blank screen rather than as an error.
    """
    if db.get(LoadingArea, body.area_id) is None:
        raise HTTPException(status_code=422, detail="area_id does not exist")
    # `_resolve_or_422`, not a second copy of it. This route had its own inline
    # resolve-and-422 — byte-identical in behaviour to the helper written to stop exactly
    # that — and the copy is how the two would come to refuse the same camera in different
    # words. The helper carries the same 422 body (`error`, `detail`, `attempts`, `probe`,
    # all four of which clients read) and the same reasoning for it.
    resolution = _resolve_or_422(body.kind, body.stream_url)
    probe = resolution.probe
    row = Camera(
        name=body.name,
        area_id=body.area_id,
        # The URL that ANSWERED, which for a phone is not the address that was typed. This
        # is the whole point of resolving: the picture the operator sees later comes from
        # the endpoint that was actually proven, not from the first guess in a list.
        stream_url=resolution.url or body.stream_url,
        kind=body.kind,
        counts_sacks=body.counts_sacks,
        is_primary=body.is_primary,
        status="OK",
        probe=probe,
        below_floor=bool(probe.get("below_floor")),
    )
    db.add(row)
    if body.is_primary:
        _promote_over_siblings(db, area_id=body.area_id, promoted=row)
    db.commit()
    db.refresh(row)
    return _one_camera_out(row, settings, db)


def _promote_over_siblings(db: Session, *, area_id: int, promoted: Camera) -> None:
    """Make `promoted` the only primary in its area, announcing whoever it displaced.

    Lifted out of `create_camera` when `add_relayed_camera` needed the same thing, rather
    than copied into it. Two copies of a rule whose failure mode is *two primaries commit
    and every sack doubles* is not a rule, and a second camera added by the other route is
    exactly where the copies would first disagree.

    RETURNING, so the demotion is knowable rather than merely done (SAC-88). Still one
    statement inside the same transaction: an interleaved reader must never see two
    primaries for a bay, because both would commit and double every sack.
    """
    db.flush()
    _announce_demotions(
        db,
        area_id=area_id,
        promoted=promoted,
        demoted_ids=list(
            db.execute(
                update(Camera)
                .where(Camera.area_id == area_id, Camera.id != promoted.id)
                .where(Camera.is_primary.is_(True))
                .values(is_primary=False)
                .returning(Camera.id)
            ).scalars()
        ),
    )


#: The advisory-lock key that serialises ingest-path allocation. Arbitrary and constant —
#: what matters is that every allocator takes the same one. Postgres advisory locks share a
#: single 64-bit space per database, so this number is written down here rather than
#: computed, and anything else in this codebase that needs one must not reuse it.
_INGEST_PATH_LOCK_KEY = 8282


@router.post("/cameras/relay", response_model=RelayCameraOut, status_code=201)
def add_relayed_camera(
    body: RelayCameraIn,
    request: Request,
    db: Session = DbSession,
    settings: Settings = AppSettings,
) -> RelayCameraOut:
    """SAC-82: add a camera this server cannot reach, and tell the operator where to send it.

    `POST /api/cameras` is a PULL: it stores an address and a worker opens it, which needs a
    route from here to the camera. A mill camera is on the mill's LAN and this stack is in
    Azure, so for the deployment this product was built for that route does not exist —
    `192.168.x.x` means "on the network of whoever is asking". The push route has been
    running on the pilot VM the whole time (`ops/mediamtx.yml`, RTMP on 1935,
    `ops/push-camera.*` to drive it) and nothing in the product offered it: the pilot's own
    relayed camera row was written by hand, straight into the database.

    Three things separate this from `create_camera`, and each is the absence of something:

    * **No address is asked for.** The operator does not have one that works from here; the
      path is allocated and the internal readback URL is derived from it.
    * **No probe.** Nothing has published yet by definition, so opening the stream now would
      fail — and would fail with `not_decodable`, the sentence that sent the owner looking
      at a camera that was fine. A relayed camera is created UNPUBLISHED, on purpose.
    * **It is marked as waiting, immediately.** Otherwise the first thing the operator sees
      after adding it is `Camera Offline — Sack Count May Be Incomplete`, which is SAC-48's
      exact complaint: "nothing has published to this path yet" and "the relay stopped" have
      different fixes and must not share a sentence. The worker maintains this flag from
      then on; this write is what covers the interval before any worker exists.

    **One path per camera, enforced here and not only in `.env`.** Two publishers on one
    path is a wrong count that nothing in the stack reports: MediaMTX accepts the second
    stream, the worker reads whichever frames arrive, and both cameras look healthy.
    `ops/make-ingest-config.sh` refuses a repeated path in the config; this refuses one in
    the database, by never allocating a path another row already holds — including the
    pilot's hand-written `phone/live`, which is read off its stored URL rather than a
    column so that nothing had to be backfilled for it to count. That holds for two
    SIMULTANEOUS adds only because of the advisory lock immediately below; the allocation
    is a read followed by an insert, and without serialising it both readers see the same
    free path. Measured, and the numbers are in that comment.
    """
    if db.get(LoadingArea, body.area_id) is None:
        raise HTTPException(status_code=422, detail="area_id does not exist")
    # **The allocation is serialised, and without this the rule above is not enforced.**
    # `next_ingest_path` reads which paths are taken and the row claiming one is written
    # after; under READ COMMITTED two overlapping requests both read the set as it was
    # before either inserted, neither sees the other's uncommitted row, and both are handed
    # `phone/live`. Measured on this route with the lock removed — two threads released
    # together by a barrier, no injected delay, the table emptied between rounds — **11 of
    # 12 rounds collided**, both requests 201, both rows storing the same URL. That is the
    # two-publishers-on-one-path wrong count this route exists to prevent, arrived at
    # through this route.
    #
    # A transaction-scoped advisory lock rather than a unique index on `stream_url`: the
    # column is not unique on main and making it so is a migration that would refuse rows
    # this ticket has no business refusing (two pulled cameras may legitimately share an
    # address — a second view of one bay). `pg_advisory_xact_lock` releases at COMMIT or
    # ROLLBACK with nothing to unwind, and it is held across the read and the insert, which
    # is the whole window. The key is arbitrary and constant: one allocator, one lock.
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _INGEST_PATH_LOCK_KEY})
    taken = [ingest_path_of(url) for url in db.execute(select(Camera.stream_url)).scalars().all()]
    target = publish_target(
        next_ingest_path(taken),
        # The address the browser reached this API on. The operator is talking to this
        # server right now, so the name that got them here is the name that gets video
        # here — and it is the only answer this code can give without guessing at a
        # deployment's public DNS. `request.url.hostname` and not the Host header raw:
        # the port is this stack's HTTP port and the RTMP one is 1935.
        host=request.url.hostname or "",
    )
    row = Camera(
        name=body.name,
        area_id=body.area_id,
        stream_url=target.stream_url,
        # An ordinary RTSP row. What differs about a relayed camera is which way the video
        # travels, not what the source is, so no new kind: every screen, worker and probe
        # path already handles this row exactly as it handles the pilot's.
        kind="RTSP",
        counts_sacks=body.counts_sacks,
        is_primary=body.is_primary,
        # OFFLINE and not UNREACHABLE, which is the same distinction the worker draws
        # (`camera_worker._report_waiting`): nothing is being counted, and that is true —
        # but UNREACHABLE is a claim about the network that would send somebody to check a
        # switch that is fine.
        status="OFFLINE",
        probe={},
        below_floor=False,
    )
    db.add(row)
    db.flush()
    db.execute(
        insert(SystemState)
        .values(key=WAITING_KEY.format(camera_id=row.id), value={"waiting": True})
        .on_conflict_do_update(index_elements=[SystemState.key], set_={"value": {"waiting": True}})
    )
    if body.is_primary:
        _promote_over_siblings(db, area_id=body.area_id, promoted=row)
    db.commit()
    db.refresh(row)
    log.info(
        "relayed_camera_added",
        camera_id=int(row.id),
        area_id=body.area_id,
        ingest_path=target.path,
    )
    return RelayCameraOut(
        camera=_one_camera_out(row, settings, db),
        relay=RelayTargetOut(
            path=target.path,
            publish_url=target.publish_url,
            publish_user_setting=target.publish_user_setting,
            publish_pass_setting=target.publish_pass_setting,
            config_command=target.config_command,
            # The first path is the one an untouched `.env` already renders, so it needs
            # no regeneration and no restart. Any later one does, and saying so is the
            # difference between a camera that works when the operator presses publish and
            # one that is refused as an unconfigured path with nothing explaining why.
            ready=target.path == DEFAULT_INGEST_PATH,
        ),
    )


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
        #
        # SAC-68. Through the resolver, and against the kind this request leaves the camera
        # with — `body.kind` if it is changing it, the stored kind otherwise. Probing a new
        # address against the OLD kind would refuse a phone the operator is in the middle of
        # converting a CCTV row into, and `probe_stream` refuses `http://` by design, so an
        # IP Webcam address could not be saved here at all.
        resolution = _resolve_or_422(body.kind or row.kind, body.stream_url)
        # The URL that answered, not the address that was typed: for a phone those differ,
        # and storing the typed one would leave the worker opening an endpoint nothing has
        # ever proved answers.
        row.stream_url = resolution.url or body.stream_url
        row.probe = resolution.probe
        row.below_floor = bool(resolution.below_floor)
        old = (row.calibration or {}).get("current") or {}
        if old:
            # The zone is normalised, so it still MEANS the same thing — but the
            # operator should confirm it against the new view rather than be told
            # nothing changed.
            row.calibration = {
                **(row.calibration or {}),
                "recalibration_recommended": "the stream changed; confirm the zone",
            }
    if body.counts_sacks is not None:
        # SAC-65. Several cameras in one area may have this, and no check narrows it to one:
        # two tallies over one bed ARE the cross-check (`session_camera_counts`), and the
        # gap between them is the signal a mill acts on. Enforcing one counting camera here
        # would delete the feature by validation.
        row.counts_sacks = body.counts_sacks
    if body.kind is not None:
        # Stored without re-probing. `POST /api/cameras/{id}/test` is the call that probes,
        # and separating them is deliberate: correcting a mis-typed kind on a phone that is
        # currently switched off must not be refused because the phone did not answer.
        row.kind = body.kind
    if body.is_primary is not None:
        row.is_primary = body.is_primary
        if body.is_primary:
            # FS-501 is a data invariant: two primaries double-count every sack.
            # `.is_(True)` narrows the UPDATE to rows it actually changes, so RETURNING
            # names the cameras that really lost the flag rather than every sibling.
            demoted_here = list(
                db.execute(
                    update(Camera)
                    .where(Camera.area_id == row.area_id, Camera.id != row.id)
                    .where(Camera.is_primary.is_(True))
                    .values(is_primary=False)
                    .returning(Camera.id)
                ).scalars()
            )
            _announce_demotions(db, area_id=row.area_id, promoted=row, demoted_ids=demoted_here)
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
    return _one_camera_out(row, settings, db)


@router.delete("/cameras/{camera_id}", status_code=204)
def delete_camera(camera_id: int, db: Session = DbSession) -> Response:
    """SAC-124. Any camera can be removed, and removing it keeps its count history.

    A camera used to be un-removable the moment it had counted, raised an alert, or recorded
    a blind window: the RESTRICT foreign keys from `count_events`, `session_camera_counts`,
    `alerts` and `gaps` made the delete a 409. That held a *watching* camera that had counted
    NOTHING un-removable too, because one quality alert against it was enough.

    The owner's decision: a camera is always removable, and removing it never deletes a count
    record. Migration `f8c1a4b7e2d9` dropped those four foreign keys, so a row keeps its
    `camera_id` and outlives the camera. `services.counts.load_tallies` reads a tally through
    an OUTER JOIN and names an absent camera "Camera <id>", so a finished load still says which
    camera counted its sacks — by number once the name is gone. `count_events` keeps the audit
    trail a correction is argued against (FS-1001); the id is kept, not nulled, so the FS-304
    dedup UNIQUE cannot collide.

    The one thing that cascades is the Primary: deleting the Primary of an area promotes the
    oldest remaining camera, so the area does not silently stop counting (FS-501).
    """
    row = db.get(Camera, camera_id)
    if row is None:
        raise HTTPException(status_code=404, detail="camera not found")
    was_primary, area_id = row.is_primary, row.area_id
    # The camera row goes; its count_events, session_camera_counts, alerts and gaps stay, each
    # keeping the camera_id it was written with — their foreign keys were dropped in
    # f8c1a4b7e2d9 precisely so the history can outlive the camera.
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
            # SAC-88, the third site. Not a demotion — the previous main camera is being
            # deleted, so there is no row left to name — but it IS a bay's main camera
            # changing, and which camera inherited it is not something an operator can
            # infer from having pressed delete. Recorded against the heir, whose behaviour
            # is what actually changes: it starts taking arrival stills and, if "counts
            # sacks" was not ticked on it, starts counting.
            now = datetime.now(UTC)
            spec = CATALOGUE["PRIMARY_CHANGED"]
            db.add(
                Alert(
                    session_id=None,
                    camera_id=heir.id,
                    code="PRIMARY_CHANGED",
                    severity=spec.severity,
                    message=(
                        f"{heir.name} is now the main camera for this bay, because the "
                        f"previous main camera was removed. It will count sacks and take "
                        f"arrival photos."
                    ),
                    started_at=now,
                    ended_at=now,
                    extra={"promoted_camera_id": int(heir.id), "reason": "primary_deleted"},
                )
            )
            log.info("primary_camera_inherited", area_id=area_id, promoted_camera_id=int(heir.id))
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
    # Built once and reused for validation and storage so the two cannot disagree on
    # what was drawn. None when no line was drawn, keeping the camera on bed counting.
    line_dict = (
        {
            "a": list(body.counting_line.a),
            "b": list(body.counting_line.b),
            "inside": list(body.counting_line.inside),
        }
        if body.counting_line
        else None
    )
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
            counting_line=line_dict,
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
    # Before ANY area is measured, because `polygon_area` is `abs(shoelace) / 2` and a shape
    # that crosses itself lets its own lobes cancel — so every guard below it, and every
    # percentage printed to an operator, is computed from a number that is not the shape's
    # area. That is not hypothetical: three successive versions of the coverage measurement
    # each claimed "a share of an area cannot exceed 1" and each was measured printing over
    # 100% out of a crossed watched part (112%, and 2.5e15% at the limit).
    #
    # It is also the honest refusal for a crossed BED on its own account: `_derive_zones`
    # counts against `bounding_box(fixed_bed_zone)`, so the region such a camera counts in is
    # a rectangle nobody drew rather than the shape on the screen.
    for name, shape in (
        ("watched area", list(body.loading_zone)),
        ("vehicle-bed area", list(body.fixed_bed_zone or [])),
    ):
        if len(shape) >= MIN_ZONE_POINTS and polygon_meets_itself(
            [(float(x), float(y)) for x, y in shape]
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    # Three causes, not two. The guard catches ANY meeting between two
                    # non-adjacent edges, and an earlier wording named only crossings and
                    # reused corners — leaving an operator whose edge merely ran into the
                    # middle of another edge reading a reason that did not describe their
                    # shape. "Touches" covers all three without listing them.
                    f"the {name} meets itself — somewhere its outline crosses, touches or "
                    "doubles back onto another part of itself, so there is no one region it "
                    "marks out. Retrace it as a simple outline, going round the shape once "
                    "without doubling back."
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
        # SAC-80. Refused on WRITE, while the operator is still looking at the form, rather
        # than left to be discovered as a silent zero weeks later. Refusing rather than
        # warning: a warning on this form is exactly what got ignored last time — the runbook
        # already tells operators not to do this in prose and the pilot camera does it anyway.
        # A 422 costs a legitimate wide bed one retrace with a real boundary; accepting it
        # costs a count of zero with no explanation, and the second is the failure this whole
        # project is audited against.
        #
        # SAC-143. `watched_area_or_whole_frame`, not `body.loading_zone` — the region the
        # camera WATCHES rather than the polygon that was drawn. An empty `loading_zone` is
        # legal and means watch the whole frame, and passing it straight in made this
        # measurement `None`, which short-circuits the `covers is not None` below. Measured
        # through this endpoint before the change: `loading_zone: []` with the pilot VM's
        # rectangle as the bed answered 200 and stored it verbatim.
        covers = bed_covers_the_watched_area(
            [(float(x), float(y)) for x, y in body.fixed_bed_zone],
            watched_area_or_whole_frame([(float(x), float(y)) for x, y in body.loading_zone]),
        )
        if covers is not None and covers >= BED_COVERS_WATCHED_AREA_RATIO:
            raise HTTPException(
                status_code=422,
                detail=(
                    # "barely narrows anything down", not "nothing can be told apart from
                    # anything". This fires from 95%, where a twentieth of the watched area IS
                    # outside the bed — so the absolute claim is false at the boundary the
                    # message is newest at, which is the nearly-true label this project keeps
                    # shipping. Every clause here is true at 95% and at 100%.
                    # "the box round the vehicle-bed area", not "the vehicle-bed area".
                    # Counting happens inside `bounding_box(fixed_bed_zone)`, so the box is
                    # what this figure measures — and for a bed that is not a rectangle the two
                    # differ a lot: a diamond covering half the watched area has a box covering
                    # all of it, and this printed "the vehicle-bed area covers 100%" about it.
                    # Naming the box is also the only way the number and the picture agree,
                    # since the screen now draws the box.
                    f"the box round the vehicle-bed area covers {covers * 100:.0f}% of the "
                    "watched area, so it barely narrows anything down: a sack seen almost "
                    "anywhere this camera watches is inside that box, and there is next to "
                    "nothing between it and the watched area to explain a count of zero. Trace "
                    "the bed around the truck bed itself — generously is fine, the whole "
                    "picture is not. A bed that is not a rectangle has a bigger box than "
                    "outline, and it is the box that counts."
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
            # None keeps the camera on bed-zone counting; a dict switches it to line
            # crossing. Stored even when None, mirroring fixed_bed_zone, so a reader can
            # tell "chose bed counting" from "predates the counting-line option".
            "counting_line": line_dict,
            "saved_at": datetime.now(UTC).isoformat(),
        },
        "history": history[-20:],
    }
    db.commit()
    db.refresh(row)
    return _one_camera_out(row, settings, db)


def unusable_address_detail(kind: str, address: str, exc: Exception) -> str:
    """What to tell an operator whose address cannot be turned into an endpoint at all.

    **The one place that decision is made, for all three routes that make it.** `create`
    and `update` come here through `_resolve_or_422` and `POST /cameras/{id}/test` calls it
    directly, because the three used to answer the same camera three different ways: create
    and update named the field that was wrong, and `/test` still said *"clear Login and
    Password in the app and type the address on its own"* about a CCTV URL whose only fault
    was the dropdown beside it. Reachable from the browser, too — the kind selector on the
    camera page writes `kind` without re-probing, so a camera can be stored as a phone with
    an RTSP URL and a probe of it is the next thing anybody does. (Until 2026-08-31 that
    probe had a `Check this camera now` button in front of it; the button was removed at the
    owner's request and the endpoint below is unchanged.)

    `wrong_kind_advice` first, for the same reason `failure_detail` consults it first:
    `str(exc)` is a sentence about the address, and the address is not what is wrong when
    this exact string is a well-formed address for the *other* kind. A full
    `rtsp://user:pass@cam/1` chosen as a phone is refused for carrying a password, which is
    true of a phone and useless as advice — the operator picked the wrong option in one
    dropdown (FS-106).

    Not private, and tested through each route rather than here: the mutation that deletes
    the consult from one caller survived a full suite once already, because the only test in
    that direction called the helper instead of the route.

    **The `str(exc)` fallback is redacted, and that is SAC-96's fifth surface.** An
    `AddressError` quotes the address it refused, and this function is the only thing
    between that string and an HTTP 422 body on a stack with no authentication of its own
    (R-06). The path that reaches it with a credential still attached is a port typo —
    `rtsp://admin:s3cretpw@10.0.0.5:abc/ch1` — because `wrong_kind_advice` returns `None`
    for an unusable port (it is unusable for every kind), so the fallback is what shows.
    Measured before the fix: that exact body, HTTP 422, password included.

    Redacted here as well as at the raise, deliberately. `parse_endpoint` no longer echoes
    the address raw, but this is the chokepoint every route reaches and `AddressError` is
    raised in more than one place; a redaction that lives only at each raise site is one
    new raise away from leaking again. `without_credentials` also *checks its own output*
    for the credential and withholds the sentence if any of it survived — the check on the
    thing, not on whether the code that should have removed it was called.
    """
    from app.vision.sources import without_credentials, wrong_kind_advice

    return wrong_kind_advice(kind, address) or without_credentials(str(exc), address)


def _resolve_or_422(kind: str, address: str) -> Resolution:
    """Resolve a camera source, or raise the 422 that names what was tried.

    One helper for create, update and test, so all three refuse a camera for the same
    reasons and say so in the same words. Three copies of this would drift, and the one
    that drifted would be the one an operator meets while a phone is switched off.
    """
    from app.vision.sources import AddressError, resolve_source, well_formed
    from app.vision.urlsafe import MARKER, looks_redacted

    # SAC-96, and the loop this closes was opened by SAC-96's own fix. The camera page now
    # shows the address with the credential replaced by a marker, and the troubleshooting
    # guide tells the operator that is safe to read out and paste into a ticket. But
    # `redacted()`'s output is a PARSEABLE URL — `urlsplit` reads the marker as a username —
    # so an operator who pastes it back into the address box would store `…@host` as the
    # camera's real address, and against a camera that does not enforce authentication the
    # probe would SUCCEED and the row would be saved with a credential nobody can recover.
    # Caught by review before it shipped. Refusing it is one comparison.
    if looks_redacted(address):
        raise HTTPException(
            status_code=422,
            detail={
                "error": "that address has had its password taken out",
                "detail": (
                    f"The address contains {MARKER!r}, which is what this product shows in "
                    "place of a camera's password. It is safe to read and to paste into a "
                    "ticket, but it is not the camera's address — pasting it back would "
                    "store an address with no password in it. Type the real address, "
                    f"password included. If the password itself contains {MARKER!r}, "
                    "percent-encode that character so it cannot be mistaken for the marker."
                ),
                "attempts": [],
            },
        )

    try:
        resolution = resolve_source(kind, address)
    except AddressError as exc:
        # Raised rather than silently dropped for credentials on an IP Webcam address:
        # the app cannot carry a password on the stream, so dropping them would produce a
        # 401 further down with nothing to connect it to. Which sentence to give is
        # `unusable_address_detail`'s decision, shared with `/test`.
        raise HTTPException(
            status_code=422, detail=unusable_address_detail(kind, address, exc)
        ) from exc
    if not resolution.ok:
        # SAC-82. AFTER the probe, and conditional on it having failed — which is a
        # deliberate departure from the ticket's own wording, taken in review and recorded
        # here because the code is where it will next be questioned.
        #
        # The ticket asked for this refusal BEFORE `resolve_source`, on the reasoning that
        # an address in 10/8, 172.16/12, 192.168/16 or 169.254/16 names a host on the
        # network of whoever is asking and so cannot answer from a data centre. That is
        # true of the deployed Azure stack and false of the deployment this product
        # documents FIRST: `docs/LOCAL-SETUP.md` §9a is a stack running on the mill's own
        # LAN, where `192.168.x.x` is exactly what the operator has and pulling it works.
        # An unconditional refusal cannot tell those apart, because the difference is not
        # in the string — it is in where this process is standing. Shipped unconditionally
        # it refused every camera on the primary supported setup, and made
        # `docs/LOCAL-SETUP.md` ("on a local stack the refusal … should not appear") false
        # on the day it merged.
        #
        # So the probe decides. A private address this server CAN open is created exactly
        # as it always was; a private address that did not answer gets this sentence and
        # `relay: True` instead of the generic one, because for that operator the push
        # route is the answer and nothing else on this screen was going to say so. Nothing
        # is dialled here that was not dialled before this branch existed — the address had
        # already been probed by the line above — so the eight seconds are NOT saved for a
        # private address any more. What is bought is the right sentence, not the wait.
        #
        # SAC-81 classifies what a probe found; this narrows one of its findings using
        # something the string knows. A hostname that resolves to a LAN address is still
        # invisible here and still lands on SAC-81's generic sentence.
        #
        # **`well_formed`, and that gate is not decoration.** "This server cannot reach it"
        # is a claim about a working address, so it must not displace a sentence about an
        # address that is not one yet. Live, and a test before this line existed:
        # `rtsp://admin:pw@10.0.0.5:abc/ch1` fails the probe with an unusable port — the
        # fault is the port, and naming the network would hide the one thing to change.
        unreachable = private_address_advice(address) if well_formed(kind, address) else None
        if unreachable is not None:
            raise HTTPException(
                status_code=422,
                detail={
                    # Deliberately NOT "this server cannot reach that address at all",
                    # which is `sources.RTSP_FIXES[UNREACHABLE]`'s sentence and is quoted
                    # as such by `ops/first-camera.md` and `docs/LOCAL-SETUP.md`. Two
                    # near-identical headlines for two different findings is how a doc that
                    # names one of them stops being checkable.
                    "error": "that address is on a private network and did not answer",
                    # The address is named, REDACTED. An operator with four cameras has to
                    # see which one was refused (that is what
                    # `TestNoCredentialReachesAnHttpResponse` pins), and an RTSP URL
                    # routinely carries `user:pass@` on a stack with no login of its own —
                    # so host, port and path survive and the credential does not, exactly
                    # as every other refusal on this route does it.
                    "detail": f"{redacted(address.strip())} — {unreachable}",
                    # The real attempts, because there were real attempts. This body used
                    # to carry `[]` on the reasoning that nothing had been dialled; now
                    # something has, and an empty list would be a false record of it.
                    "attempts": [attempt.as_dict() for attempt in resolution.attempts],
                    "probe": resolution.probe,
                    # The route that does work. `relay` is the flag a client keys on to
                    # offer it; the sentence above is what a human reads.
                    "relay": True,
                },
            )
        raise HTTPException(
            status_code=422,
            detail={
                "error": "the stream could not be opened",
                "detail": resolution.detail,
                "attempts": [attempt.as_dict() for attempt in resolution.attempts],
                "probe": resolution.probe,
            },
        )
    return resolution


@router.post("/cameras/{camera_id}/test", response_model=CameraProbeOut)
def test_camera(
    camera_id: int, db: Session = DbSession, settings: Settings = AppSettings
) -> CameraProbeOut:
    """SAC-66/SAC-68 · FS-106 · contract §3. Probe this camera NOW and say what answered.

    FS-106's storing half. `vision/sources.py` decides which candidate answers; this is where
    what it learned is written down, and the three paragraphs below are that id's three
    clauses about persistence — store the URL that was proven, leave the frame size alone on
    failure, and report a failed probe as a finding rather than as a failed request.

    **What was learned is stored**, not just reported. For an IP Webcam phone the address
    changes routinely — a new DHCP lease, an app update that moved the endpoint — so the
    candidate that answered becomes `stream_url` and the worker opens what was proven
    rather than what was typed months ago. Reporting without storing would make the operator
    press Test, read "it works", and watch the tile stay blank.

    On failure the row's `probe` is deliberately **left alone**. It carries the frame size
    every calibration is scaled against (`set_calibration` reads it), so overwriting it with
    a failure blob would silently invalidate the operator's zone — a camera that is merely
    switched off would come back needing recalibration. `status` does move to UNREACHABLE,
    because that is what was just learned about it.

    A failed probe is a 200 with `ok: false`, not a 4xx. The request was correct and the
    answer is a finding about the camera: the screen shows the sentence and the candidates
    that were tried, which a client's error handler would reduce to a status code.
    """
    from app.vision.sources import AddressError, resolve_source

    row = db.get(Camera, camera_id)
    if row is None:
        raise HTTPException(status_code=404, detail="camera not found")
    try:
        resolution = resolve_source(row.kind, row.stream_url)
    except AddressError as exc:
        # The stored address cannot be turned into an endpoint at all. Reported as a failed
        # probe rather than a 422, because that is what it is from the operator's side —
        # they pressed Test on a camera and this is what is wrong with it.
        #
        # The SENTENCE is `unusable_address_detail`'s, the same one create and update use.
        # This branch said `str(exc)` — advice about the address — for a camera whose
        # address was right and whose kind was not, which is the defect the other two
        # routes were fixed for and this one was left with.
        row.status = "UNREACHABLE"
        db.commit()
        return CameraProbeOut(
            ok=False, detail=unusable_address_detail(row.kind, row.stream_url, exc)
        )
    if resolution.ok:
        row.stream_url = resolution.url or row.stream_url
        row.probe = resolution.probe
        row.below_floor = bool(resolution.below_floor)
        # FS-102. An IP Webcam stream has no readable frame rate — FFmpeg's MJPEG demuxer
        # has no timestamps, so `CAP_PROP_FPS` there is a fabricated 25.0 — and a rate that
        # cannot be established is treated as below the quality floor. That is stored and it
        # is correct; it must not become an accuracy claim on a screen, which is why it
        # travels as `below_floor` and not as a number.
        row.status = "OK"
    else:
        row.status = "UNREACHABLE"
    db.commit()
    log.info(
        "camera_probed",
        camera_id=camera_id,
        kind=row.kind,
        ok=resolution.ok,
        tried=[redacted(attempt.url) for attempt in resolution.attempts],
    )
    # `as_dict()` is the resolver's own shape and already carries the contract's fields
    # plus `url` and `attempts`. Built there rather than here so the words an operator
    # reads are the words the prober wrote — `fps` included, which is `None` and never a
    # coerced 25 when the rate is not measurable.
    return CameraProbeOut.model_validate(resolution.as_dict())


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
    return _one_camera_out(row, settings, db)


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
def review_alert(
    alert_id: int, db: Session = DbSession, settings: Settings = AppSettings
) -> AlertOut:
    row = db.get(Alert, alert_id)
    if row is None:
        raise HTTPException(status_code=404, detail="alert not found")
    if row.reviewed_at is None:
        row.reviewed_at = datetime.now(UTC)
        db.commit()
        db.refresh(row)
        _announce_review(settings, row)
    return AlertOut.model_validate(row)


def _announce_review(settings: Settings, row: Alert) -> None:
    """Tell every open dashboard that this row has left the FS-604 queue.

    `open_alert` and `close_alert` publish; this did not, so the queue's own count went
    stale on every screen the moment somebody ticked a row. Measured in a browser: the
    rail badge read 3 while the list under it showed 2 — two answers to one question with
    nothing to say which was current, which is the fault this product keeps correcting.

    `event: "reviewed"` rather than reusing `closed`. They are different facts, and the
    banner strip must not treat this as a condition ending: a camera somebody has ticked is
    still offline, and that confusion is the exact one `list_alerts` carries a comment
    about.

    Best effort, like `_announce_assignment`: the stamp is durable either way, every client
    polls, and an operator ticking an alert must not get a 500 because Redis blinked.
    """
    from app.core.redisbus import make_redis
    from app.services.alerts import WS_ALERTS_CHANNEL

    try:
        make_redis(settings.redis_url).publish(
            WS_ALERTS_CHANNEL,
            json.dumps(
                {
                    "t": "alert",
                    "event": "reviewed",
                    "id": int(row.id),
                    "code": row.code,
                    "severity": row.severity,
                    "message": row.message,
                    "camera_id": row.camera_id,
                    "session_id": row.session_id,
                    "started_at": row.started_at.isoformat() if row.started_at else None,
                    "ended_at": row.ended_at.isoformat() if row.ended_at else None,
                }
            ),
        )
    except Exception as exc:  # noqa: BLE001 - the stamp is durable; this is promptness
        log.warning("alert_review_publish_failed", alert_id=int(row.id), error=str(exc))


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
    health_faults = _camera_faults(db, [row.id for row in camera_rows])
    # Read BEFORE the responses are built rather than patched into them afterwards. A camera
    # whose worker is not running is not being watched, whatever the row says, so that fact
    # has to be an input to the banners and not an addition to them — otherwise the sentence
    # is chosen from a status the response then contradicts, which is the drift the note on
    # `_camera_out` records.
    workers = _worker_liveness(settings, [row.id for row in camera_rows])
    cameras: list[CameraHealthOut] = []
    for row in camera_rows:
        no_worker = not workers.get(f"camera-worker:{row.id}", False)
        entry = CameraHealthOut(
            id=row.id,
            name=row.name,
            status="OFFLINE" if no_worker else row.status,  # type: ignore[arg-type]
            below_floor=row.below_floor,
            fps=(row.probe or {}).get("fps"),
            # The row as stored, unlike `list_cameras`, which blanks it for a camera with no
            # worker. The asymmetry is deliberate and is not an oversight to tidy up: this is
            # the diagnostic surface and the last rate a dead worker managed is exactly what
            # somebody investigating wants — `test_health_reports_the_stored_rate_and_its_warning`
            # pins it. `/api/cameras` is the operator surface and withholds it there, because
            # a stale reading presented as current is a measurement nobody took.
            analysis_fps=row.analysis_fps,
        )
        cameras.append(entry)
    # SAC-87. The host sentence, from the stored rates this response reports (above), on
    # every camera — built once the whole fleet is known.
    host = _host_capacity_sentence(
        [entry.analysis_fps for entry in cameras], len(cameras), settings
    )
    for row, entry in zip(camera_rows, cameras, strict=True):
        # Built from `entry`, not from `row`, and that is the point of `_Bannerable`: the
        # no-worker override above is exactly where the two statuses disagree, and banners
        # derived from the row would say nothing at all for a camera stored as `OK` whose
        # worker is not running — which is the case this override exists for.
        entry.banners = _banners_for(
            entry,
            settings,
            waiting=row.id in health_waiting,
            fault=health_faults.get(row.id),
            no_worker=not workers.get(f"camera-worker:{row.id}", False),
            host=host,
        )
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001 - health must report, not raise
        db_ok = False
    model = active_model(db)
    # SAC-103. The model the WORKER actually loaded, which is the honest answer to "what
    # is counting" — the registry records what was configured, but which model actually
    # loaded (and whether it is a degraded fallback) is decided inside the worker process and
    # never written back. When no worker has reported
    # (a fresh stack, or Redis down) fall back to the configured name so this still answers.
    loaded = _loaded_model(settings)
    # Annotated because the else branch is the one that can be None — no worker has
    # reported AND no model is configured — and inferring the type from the first
    # assignment alone would make that the branch the checker rejects. `HealthOut`
    # declares the field optional for exactly this case.
    loaded_name: str | None
    fallback_active: bool
    if loaded is not None:
        loaded_name, fallback_active = loaded
    else:
        loaded_name, fallback_active = (model.name if model else None), False
    return HealthOut(
        cameras=cameras,
        db=db_ok,
        redis=_redis_ok(settings),
        workers=workers,
        model_version_name=loaded_name,
        model_fallback_active=fallback_active,
        bring_up_model=show_bring_up_banner(model, settings),
    )


def _loaded_model(settings: Settings) -> tuple[str, bool] | None:
    """The counting model a worker reported loading (SAC-103), or None if none has.

    Guarded like `_worker_liveness`: an unreachable Redis is "no report", never a crash,
    so `/api/health` degrades to the configured name instead of failing the whole probe.
    """
    from app.core.heartbeat import loaded_model
    from app.core.redisbus import make_redis

    try:
        client = make_redis(settings.redis_url)
    except Exception:  # noqa: BLE001 - no Redis means no worker report
        return None
    return loaded_model(client)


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


def _camera_faults(db: Session, camera_ids: list[int]) -> dict[int, str]:
    """Why each camera's worker stopped, for the cameras whose worker said so.

    The other half of `docs/failure-messages.md` §1.1: the worker records a sentence
    (`LiveReporter.set_fault`), and this is what carries it to the response. Absent for a
    camera that is running, or one that stopped without being able to say why.

    One query for the page, exactly like `_waiting_cameras` above and for the same reason.

    A blank or non-string sentence is dropped rather than passed on: an empty banner renders
    as a message that failed to load, which is a new way of saying nothing.
    """
    if not camera_ids:
        return {}
    keys = {WORKER_FAULT_KEY.format(camera_id=cid): cid for cid in camera_ids}
    rows = db.execute(select(SystemState).where(SystemState.key.in_(keys))).scalars().all()
    out: dict[int, str] = {}
    for row in rows:
        if not isinstance(row.value, dict):
            continue
        said = row.value.get("fault")
        if isinstance(said, str) and said.strip():
            out[keys[row.key]] = said.strip()
    return out


def _host_capacity_sentence(
    rates: Sequence[float | None], cameras: int, settings: Settings
) -> str | None:
    """SAC-87: the one sentence about the host, from the rates the calling response values.

    `rates` is every camera's `analysis_fps` VALUED BY THE RULE THE CALLING RESPONSE USES FOR
    ITS OWN ROWS, `None` included, and `cameras` is how many cameras the host has — the row
    count, which is also the divisor the workers split their threads by
    (`camera_worker._live_camera_count`). Three call sites, two rules, and this takes each
    caller's own: `list_cameras` blanks a dead worker's rate and so sums only live
    measurements; `health` and `_one_camera_out` report the row as stored and so sum stored
    rates. No third rule is introduced here.

    WHICH RESPONSES ADD UP TO THE TOTAL THEY NAME — two of the six, and that is deliberate.
    `list_cameras` and `health` return the whole fleet, so the total in the sentence is the
    sum of the rates in the response it arrives on and is checkable against it. The four that
    go through `_one_camera_out` — `POST /api/cameras`, `PUT /api/cameras/{camera_id}`,
    `PUT /api/cameras/{camera_id}/calibration`, `POST /api/cameras/{camera_id}/recording` —
    return ONE row and name the WHOLE HOST's total, which that one row does not add up to:
    measured on the wire, a three-camera host at 0.93 / 1.00 / 9.00 answers `PUT` with
    `analysis_fps` 0.93 and a sentence naming about 10.9 fps. That is what the ticket asked
    for rather than an oversight — the sentence is about the host, and the row it arrives on
    is one camera of it — and `test_which_responses_add_up_to_the_total_they_name` in
    test_api.py pins both halves, including that the single row's sentence comes back
    byte-identical to the one `/api/health` puts on every camera of the same host.
    """
    from app.vision.health import host_capacity_banner

    return host_capacity_banner(
        [rate for rate in rates if rate is not None],
        cameras,
        settings.pipeline.min_analysis_fps,
    )


def _banners_for(
    camera: _Bannerable,
    settings: Settings,
    *,
    waiting: bool = False,
    fault: str | None = None,
    no_worker: bool = False,
    host: str | None = None,
) -> list[str]:
    from app.vision.health import (
        BANNER_BELOW_FLOOR,
        BANNER_OFFLINE,
        BANNER_POOR_VIEW,
        BANNER_WAITING,
        low_rate_banner,
    )

    out: list[str] = []
    if camera.status in ("OFFLINE", "UNREACHABLE"):
        # Four sentences for one status, and which of them appear is decided here, because
        # SAC-48's argument applies to some pairs of them and not to others: two sentences
        # that send somebody to different places are self-contradictory to read together, and
        # two that explain each other are not.
        #
        # A recorded FAULT REPLACES the offline sentence, on SAC-48's precedent and for its
        # reason. The worker got far enough to say what was actually wrong with it, and
        # "Camera Offline" is then a false claim about a camera that may be sitting there
        # perfectly reachable: a missing detector file, a database that is not answering and
        # a stopped service are none of them the camera. Underneath "Camera Offline" the
        # sentence would sit below the one that sends the operator to the cable, which is
        # what cost the day this whole audit came out of.
        if fault:
            out.append(fault)
        else:
            out.append(BANNER_WAITING if waiting else BANNER_OFFLINE)
            # NO WORKER JOINS it rather than replacing it, and the difference from the fault
            # above is not arbitrary. These two sentences do not contradict each other: the
            # first is the mandated statement that the count may be incomplete, the second
            # says which of the two things went wrong — one is a cable and the other is a
            # service to start. And FS-104's wording is what the alert catalogue pins, so it
            # is only ever displaced by a sentence that makes it untrue, which this is not.
            if no_worker and BANNER_NO_WORKER not in out:
                out.append(BANNER_NO_WORKER)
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
    # SAC-87. The shared cause, when there is one: one sentence for the whole host, on EVERY
    # camera of that host — a camera above the floor has no rate sentence of its own and still
    # carries it — and appended last, so where there is a rate sentence this reads after it:
    # the symptom, then what it has in common with the other cameras. Built by the caller
    # (`_host_capacity_sentence`) from every camera's rate, which is why it is passed in
    # rather than derived from this one camera; on the single-row callers the sentence
    # therefore names a total this response does not itself report.
    if host:
        out.append(host)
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
