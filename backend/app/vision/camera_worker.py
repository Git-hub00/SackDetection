"""One camera's worker process — the live counting path.

Builds the same `CameraPipeline` the upload worker builds, points it at an RTSP
stream instead of a file, and does the three things a live worker must do that an
offline run does not:

1. **Publish an observation per frame** so the session manager can decide whether a
   truck is being loaded (FS-402). Without this the lifecycle never starts.
2. **Persist `last_frame_ts`** so a restart can work out how long this camera was
   blind (FS-1101). Without it, recovery reports a clean restart after a power cut
   and the count silently omits whatever moved.
3. **Write `Camera.status`** so the dashboard's dot and banners reflect reality.
   Nothing else writes it, so without this every camera reads OK forever — including
   one that has been unplugged since Tuesday.
4. **Capture the FS-901 vehicle stills.** Only the live path sees the truck arrive
   and leave, so this is the only place FR-1303's first/final images can be taken.
5. **Measure each load's own counting coverage and say when a zero could not have
   been anything else** (SAC-75, `LoadCoverage`). One pipeline serves every load this
   worker ever sees, so the pipeline's `frames_with_region` / `frames_with_sacks` are
   worker-LIFETIME figures; a load's own share has to be windowed between the frame
   its session attaches on and the frame it detaches on, which only this module knows.

Only the **primary** camera commits counts (FS-501). A secondary runs the identical
pipeline into a `ShadowSink`, so it is warm and correct for failover but cannot
double-count.
"""

from __future__ import annotations

import json
import signal
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from app.core.db import make_engine, make_session_factory
from app.core.heartbeat import BEAT_INTERVAL_S, beat, publish_loaded_model
from app.core.logging import configure_logging
from app.core.redisbus import frames_key, live_lag_key, make_redis, observations_channel
from app.core.settings import Settings, load_settings
from app.models import Camera, MediaAsset, SystemState
from app.services.alerts import AlertService
from app.services.events import CommitSink, EventCommitter
from app.services.recovery import LAST_FRAME_KEY, WAITING_KEY
from app.services.session_manager import ASSIGNMENT_CHANNEL, OBSERVATION_CHANNEL
from app.services.vehicle_images import VehicleImageCapture
from app.vision.health import low_rate_banner

log = structlog.get_logger("camera-worker")

SERVICE = "camera-worker"
#: No session assigned yet. Sessions are BIGSERIAL from 1, so 0 is never valid.
NO_SESSION = 0
#: The one `TrackedObject.zones` key that is not a vehicle (see `_with_zones`).
LOADING_ZONE_KEY = "loading"
#: How often the durable last-frame marker is written. One second bounds the gap a
#: crash can hide to one second, at one small write per camera per second.
LAST_FRAME_INTERVAL_S = 1.0


def build_pipeline(settings: Settings, factory, camera: Camera, session_id: int):  # noqa: ANN201
    """Assemble the live pipeline for one camera."""
    from app.services.events import EventDraft  # noqa: F401 - re-exported for typing
    from app.vision.counting_fsm import FsmParams
    from app.vision.health import CameraHealth
    from app.vision.overlay import OverlayStyle
    from app.vision.pipeline import CameraPipeline, ShadowSink, counting_engine_for
    from app.vision.stream import RtspSource, Sampler
    from app.vision.tracker import SackTracker, TrackerBundle, VehicleTracker, params_from_config

    sampler = Sampler(
        settings.pipeline.fps,
        shed_fps=settings.pipeline.shed_fps,
        max_backlog_s=settings.pipeline.max_backlog_s,
    )
    params = params_from_config(settings.tracker, settings.pipeline, settings.fsm)
    probe = camera.probe or {}
    width = int(probe.get("width") or 1920)
    height = int(probe.get("height") or 1080)
    # Resolved once and reused for the tracker's stamp: the version recorded on every
    # observation must be the model that actually produced it, not the config string
    # `auto`, which is what a session's `model_version_id` used to end up meaning.
    # SAC-61: this camera's own detector when it has one. A model fine-tuned on one
    # camera is sharper there and close to blind elsewhere, so the choice belongs on the
    # camera rather than on the installation.
    detector = _detector(settings, factory, model=camera.detect_model)
    # Built here so the engine choice and the pipeline see one calibration object: a
    # drawn counting line selects line-crossing counting, everything else the zone FSM.
    calibration = _calibration(camera, width, height)
    return CameraPipeline(
        camera_id=camera.id,
        session_id=session_id,
        vehicle_label="Vehicle 1",
        source=RtspSource(
            camera.stream_url,
            sampler=sampler,
            # Passed explicitly because they were not before: pipeline.reconnect_* and
            # idle_poll_s were config keys an operator could retune with no effect on
            # the live worker, which used the module defaults instead.
            reconnect_start_s=settings.pipeline.reconnect_start_s,
            reconnect_max_s=settings.pipeline.reconnect_max_s,
            idle_poll_s=settings.pipeline.idle_poll_s,
            # SAC-48. `on_waiting` is assigned by `run()` once this pipeline has been
            # built, not here: the source is constructed as an argument to the pipeline,
            # and this function is not given the reporter that consumes the callback.
            # Wiring it here as a lambda over a name defined later would capture a
            # reporter that does not exist yet on the first transition.
        ),
        detector=detector,
        tracker=TrackerBundle(
            model_version_name=detector.model_version_name,
            sacks=SackTracker(params),
            vehicles=VehicleTracker(
                params, t_vehicle_absent_s=settings.sessions.t_vehicle_absent_s
            ),
        ),
        fsm=counting_engine_for(
            calibration, FsmParams.from_config(settings.fsm, settings.pipeline)
        ),
        calibration=calibration,
        # Which cameras are allowed to commit counts, gated on having a session to
        # commit them to.
        #
        # `is_primary` alone was the rule while FS-501 held — one Primary per loading
        # area, only the Primary commits. SAC-67 changes that: several cameras may watch
        # one truck and each keeps its own tally, because a camera undercounts when a
        # sack passes behind a worker and the disagreement is how a miss becomes visible.
        #
        # This line is the whole feature. Everything downstream was already built — the
        # `session_camera_counts` table, the MAX resolution, the API's `per_camera` and
        # `consolidated`, the screen that names the gap — and with `is_primary` alone a
        # `counts_sacks` secondary was handed a `ShadowSink`, so it produced no row.
        # The cross-check would have been visibly present and silently empty: the load
        # would report one camera's figure, `consolidated` would stay null, and no screen
        # anywhere would have said the second camera was being ignored. That is this
        # project's defining failure shape aimed at its newest feature.
        #
        # `or` rather than replacing `is_primary`: a Primary that nobody has ticked
        # `counts_sacks` on must keep counting exactly as it does today, or upgrading
        # this build would stop every existing installation from counting at all.
        sink=SessionGatedSink(EventCommitter(factory, make_redis(settings.redis_url)))
        if camera.is_primary or camera.counts_sacks
        else ShadowSink(),
        health=CameraHealth(),
        # SAC-52. The live view carries boxes and zones but NOT the burned-in total or
        # the banner chips: the dashboard prints both directly beside the video, the
        # figures at a size readable across a room. Two copies of one number in one
        # glance is clutter, and the pixel copy is the illegible one.
        #
        # Only the live path. An evidence clip or an annotated upload is looked at away
        # from any dashboard, so it must still carry its own numbers (FR-1307).
        # The running total and the banners are the dashboard's job now, but the "+1"
        # stays on the video: it is the only thing that says WHICH sack was counted and
        # WHEN, and no figure beside the picture can say that (SAC-55). `flash_ms` is
        # raised because at ~1.8 fps a 0.8 s flash can fall entirely between two
        # analysed frames and never be drawn at all.
        overlay_style=OverlayStyle(
            show_counters=False, show_banners=False, show_flashes=True, flash_ms=2500
        ),
        source_tag="LIVE",
        sampler=sampler,
    )


def _calibration(camera: Camera, width: int, height: int):  # noqa: ANN202
    """The stored 0–1 calibration, in pixels for this camera's frame size.

    An uncalibrated camera monitors the whole frame with a wide bed band. That is
    less accurate than a drawn zone, but it counts — and the Settings screen says
    "not calibrated" so the operator knows to fix it.

    Shared with the upload worker (FS-804): the same footage must be counted the
    same way whether it arrives live or as a file.
    """
    from app.vision.calibration_store import calibration_from_stored

    return calibration_from_stored(camera.calibration, width, height)


def _durable_counters(factory, session_id: int) -> tuple[int, int]:  # noqa: ANN001
    """(loaded, removed) as stored, so the overlay does not restart from zero."""
    from sqlalchemy import select

    from app.models import SessionRow

    try:
        with factory() as db:
            row = db.execute(
                select(SessionRow.loaded_count, SessionRow.removed_count).where(
                    SessionRow.id == session_id
                )
            ).one_or_none()
    except Exception as exc:  # noqa: BLE001 - a display detail must not stop counting
        log.warning("opening_counters_read_failed", session_id=session_id, error=str(exc))
        return (0, 0)
    return (int(row.loaded_count), int(row.removed_count)) if row else (0, 0)


def _seed_track_ids(pipeline, factory, session_id: int, camera_id: int) -> None:  # noqa: ANN001
    """Raise this load's track-id floor, and never let doing so stop a camera (SAC-95).

    The read below is already defensive, and that was not enough: the CALL was not. A
    `pipeline.tracker.seed_next_id(...)` written inline is a three-link attribute chain on
    the session-adoption path and on every assignment change, and an object without a
    `tracker` — a stub, a future pipeline that composes differently — turned a count
    refinement into "This camera has stopped counting until that is fixed". Guarding the
    query while leaving the call bare protected the cheap half.

    So the whole operation is one function with one guard. A camera that cannot raise its
    id floor still counts; the worst case is the pre-SAC-95 collision, which is a lost
    count and not a dead camera.
    """
    try:
        pipeline.tracker.seed_next_id(_max_stored_track_id(factory, session_id, camera_id))
    except Exception as exc:  # noqa: BLE001 - see the docstring: never stop a camera
        log.warning(
            "track_id_seed_failed", session_id=session_id, camera_id=camera_id, error=str(exc)
        )


def _seed_overlay_counters(pipeline, factory, session_id: int) -> None:  # noqa: ANN001
    """Start the burned-in NET/IN/OUT figures from this load's durable counts.

    `run()` does this for the load adopted at START-UP, for a reason it states: without it
    a worker joining a load mid-life draws NET 0 over the video, and that video is the
    evidence an operator shows at the gate. SAC-92's `reconcile` recovery joins a load
    mid-life by definition, so it needs the same seeding.

    Guarded exactly as `_seed_track_ids` above is, and for the same reason spelled out
    there: this is a two-link attribute chain on the session-adoption path, and a pipeline
    that composes differently must degrade to "the overlay starts at zero" rather than to
    "this camera has stopped counting". The count itself never passes through here.
    """
    try:
        pipeline.seed_counters(*_durable_counters(factory, session_id))
    except Exception as exc:  # noqa: BLE001 - see the docstring: never stop a camera
        log.warning("overlay_counter_seed_failed", session_id=session_id, error=str(exc))


def _max_stored_track_id(factory, session_id: int, camera_id: int) -> int:  # noqa: ANN001
    """The highest track id this camera already stored on this load (SAC-95).

    Scoped to (session, camera) because that is the scope of the dedup constraint the
    collision happens in — `uq_count_events_dedup` is unique on
    (session_id, camera_id, track_id, type), so ids only need to be unique within a load
    on a camera, and a floor taken across every camera would inflate ids for no reason.

    Defensive in the same way `_durable_counters` is: a failed read returns 0, which means
    the tracker keeps its own counter and the worst case is the pre-SAC-95 behaviour. A
    read that raises must never stop a camera from counting.
    """
    from sqlalchemy import func, select

    from app.models import CountEvent

    try:
        with factory() as db:
            highest = db.execute(
                select(func.max(CountEvent.track_id)).where(
                    CountEvent.session_id == session_id,
                    CountEvent.camera_id == camera_id,
                )
            ).scalar()
    except Exception as exc:  # noqa: BLE001 - a seed failure must not stop counting
        log.warning("max_track_id_read_failed", session_id=session_id, error=str(exc))
        return 0
    return int(highest or 0)


def _adopt_preexisting(pipeline, factory, observation, session_id: int) -> None:  # noqa: ANN001
    """FS-404 at the moment a session opens: sacks already on the bed count for zero.

    Nothing did this, so `register_ghost` had no production caller and the behaviour
    was absent from the running system. A truck arriving with sacks already aboard had
    each of them counted as a fresh load the first time it moved — an over-count with
    a clean-looking session record, since the `preexisting_sacks` badge that warns an
    operator to check was also never set.
    """
    inside = {
        sack.track_id: key
        for sack in observation.sacks
        for key, is_inside in sack.zones.items()
        if is_inside and key != LOADING_ZONE_KEY
    }
    if not inside:
        return
    adopted = pipeline.fsm.adopt_preexisting(inside, observation.video_ts)
    if not adopted:
        return
    log.info("preexisting_sacks_adopted", session_id=session_id, tracks=adopted)
    try:
        from app.models import SessionRow

        with factory() as db:
            row = db.get(SessionRow, session_id)
            if row is not None and not row.preexisting_sacks:
                # FS-306/FS-404: the badge is the operator's cue that the net is
                # "loaded during this session", not "sacks on the truck".
                row.preexisting_sacks = True
                db.commit()
    except Exception as exc:  # noqa: BLE001 - the ghosts are registered either way
        log.warning("preexisting_flag_failed", session_id=session_id, error=str(exc))


def _live_camera_count(factory) -> int:  # noqa: ANN001
    """How many cameras are configured on this host, for SAC-87's thread split.

    Every configured camera gets its own worker process (`camera_supervisor`), so the
    row count IS the number of processes that will contend for the CPU. Counted rather
    than configured because an operator adding a second camera should not also have to
    know to retune a thread pool.

    Read ONCE, when this worker builds its detector — which is only enough because the
    count is part of the supervisor's worker signature, so adding or removing a camera
    restarts every worker and each one re-reads it. Without that this number would stay
    whatever it was the moment this process started, and the second camera on a host would
    be narrowed while the first still held the whole machine.

    Defensive like the other startup reads: a failure returns 1, which resolves to the
    unpinned behaviour this shipped with. A detector that cannot be built because a count
    query failed would be a camera that never counts, over a performance detail.
    """
    from sqlalchemy import func, select

    from app.models import Camera

    try:
        with factory() as db:
            return max(1, int(db.execute(select(func.count()).select_from(Camera)).scalar() or 1))
    except Exception as exc:  # noqa: BLE001 - a tuning read must not stop a camera
        log.warning("camera_count_read_failed", error=str(exc))
        return 1


def _detector(settings: Settings, factory=None, *, model: str | None = None):  # noqa: ANN001, ANN202
    """The active detector, with `model.active: auto` actually resolved.

    Passing the config string straight through meant the shipped default tried to
    open a file named `auto`: a worker that started, went green and never counted.

    `build_counting_detector`, not `build_detector` directly: how to decode a model
    (input size, objectness column, class map) travels in a sidecar beside the
    weights, and both workers build the detector through the same one place — so an
    upload and its own live camera cannot decode the same file differently or see a
    different set of classes in it.

    `model` is this camera's own detector (SAC-61) or None for the global default.
    """
    from app.vision.model_meta import build_counting_detector

    return build_counting_detector(
        settings,
        factory,
        model=model,
        # SAC-87. One process per camera contends for one CPU, and ONNX Runtime sizes its
        # pool from the core count — so without this each of N workers asks for the whole
        # machine. Measured on 4 vCPU with two cameras: 4.46 fps aggregate unpinned
        # against 6.70 pinned. `factory` is None in tests that build a bare detector, and
        # 1 there is the unpinned default.
        camera_count=_live_camera_count(factory) if factory is not None else 1,
    )


class SessionGatedSink(CommitSink):
    """Commits only while a session is actually assigned to this camera's area.

    The worker starts before the session manager has told it anything, and
    `count_events.session_id` is a foreign key — so a placeholder id would make every
    commit fail with a ForeignKeyViolation, exactly as `camera_id = 0` did. Declining
    is the correct answer: no session means no load is in progress, and FS-404's
    ghost registration covers sacks already inside when one opens.

    Answers ``shadow`` rather than ``failed``: nothing durable happened and nothing
    should be retried, which is precisely what that status means. ``failed`` would
    grow the retry queue with events that can never land.
    """

    def __init__(self, inner) -> None:  # noqa: ANN001
        self._inner = inner
        self.session_id: int = NO_SESSION
        self._warned = False

    @property
    def commits_events(self) -> bool:
        """Whether this sink is committing *now*.

        A pinned class attribute was wrong in both directions: the pipeline reads
        this to decide whether the burned-in "count not durable" banner applies, so
        a constant False on a committing primary camera suppressed the one on-video
        warning that a displayed count is not stored.
        """
        return self.session_id != NO_SESSION

    def commit(self, draft):  # noqa: ANN001, ANN201
        from dataclasses import replace as _replace

        from app.services.events import CommitResult

        if self.session_id == NO_SESSION:
            if not self._warned:
                self._warned = True
                # Once, loudly: a camera counting into nowhere is worth a log line,
                # but not one per frame.
                log.warning(
                    "commit_declined_no_session",
                    camera_id=draft.camera_id,
                    reason="no session assigned to this area yet",
                )
            return CommitResult(status="shadow")
        self._warned = False
        # The draft is built by the pipeline from its own session_id, which the
        # assignment listener keeps in step; re-stamping here means a stale pipeline
        # field can never outvote the assignment.
        return self._inner.commit(_replace(draft, session_id=self.session_id))


@dataclass(frozen=True)
class RegionCounters:
    """The frame counts a coverage note rests on, read at one instant.

    Read off `PipelineResult`, never recomputed. The pipeline decides what each of them
    means — "a non-degenerate zone for the FSM to test a sack against", "a sack the
    loading-zone filter threw away" — and a second opinion here would be a measurement
    that could disagree with the one the count itself was taken from.

    One field per counter `RegionReport` requires, and adding a counter there means adding
    one here. `RegionReport` takes no defaults, deliberately, so a measurement this class
    forgets to window is a `TypeError` naming the field rather than a load quietly reported
    against the wrong span.
    """

    frames_analysed: int = 0
    frames_with_region: int = 0
    frames_with_sacks: int = 0
    #: SAC-76's measurement, windowed the same way as the rest. Frames on which a sack was
    #: in the picture and the loading-zone filter discarded it before the bed could be
    #: tested against it. Needed live for the same reason it is needed on an upload — both
    #: shapes come from the same `camera.calibration`, which the live worker reads — and it
    #: has to be per-load for the same reason as the others: measured over a worker's
    #: lifetime, one badly drawn week would push every later load over the "the two shapes
    #: disagree" threshold.
    frames_with_sacks_thrown_away: int = 0
    #: SAC-78's measurement, windowed the same way and needed live for the same reason: the
    #: watched part comes out of `camera.calibration`, so a shape drawn to exclude the truck
    #: is a camera misconfiguration that shows up on the next real load. Per-load for the
    #: reason all of these are: over a worker's lifetime, one truck parked outside the
    #: watched part for a morning would push every later load over the share and have them
    #: all told a truck they never saw was shut out.
    frames_with_truck_thrown_away: int = 0

    @classmethod
    def read(cls, result) -> RegionCounters:  # noqa: ANN001
        """The counters as they stand now, defensively: a stub result reads as zeros."""
        return cls(
            frames_analysed=int(getattr(result, "frames_processed", 0) or 0),
            frames_with_region=int(getattr(result, "frames_with_region", 0) or 0),
            frames_with_sacks=int(getattr(result, "frames_with_sacks", 0) or 0),
            frames_with_sacks_thrown_away=int(
                getattr(result, "frames_with_sacks_outside_zone", 0) or 0
            ),
            frames_with_truck_thrown_away=int(
                getattr(result, "frames_with_vehicle_outside_zone", 0) or 0
            ),
        )

    def since(self, opened: RegionCounters) -> RegionCounters:
        """This reading minus the one taken when the load opened — the load's own span.

        Subtraction rather than zeroing the pipeline's fields, and the difference matters:
        these counters are also what `stopped_on_error`, the health card and any future
        worker-lifetime report read, so resetting them in place would make a load's note
        correct by making every other reader of them wrong. The counters only ever
        increase, so a difference between two readings is exactly the frames between them.

        `max(0, ...)` guards the one case that would produce a lie rather than an error: a
        counter that somehow went backwards would otherwise yield a negative numerator and
        a note reading "-4 of the 96 frames looked at".
        """
        return RegionCounters(
            frames_analysed=max(0, self.frames_analysed - opened.frames_analysed),
            frames_with_region=max(0, self.frames_with_region - opened.frames_with_region),
            frames_with_sacks=max(0, self.frames_with_sacks - opened.frames_with_sacks),
            frames_with_sacks_thrown_away=max(
                0, self.frames_with_sacks_thrown_away - opened.frames_with_sacks_thrown_away
            ),
            frames_with_truck_thrown_away=max(
                0, self.frames_with_truck_thrown_away - opened.frames_with_truck_thrown_away
            ),
        )


class LoadCoverage:
    """Whether each live load could be counted at all, measured over that load (SAC-75).

    ## What this is for

    `80d68cd` made an uploaded video explain its zero. The live path had no equivalent, so
    a load opened on a bed-mounted camera whose bed has never been traced closed at **0**
    with a green dot and nothing said — and that is the state a mill meets first, because
    the upload path is the diagnostic tool and the live path is the product. On the product
    owner's own footage the detector put sacks on 1,770 of 1,775 frames and the count was
    still zero: with no hand-traced bed FS-306 derives the counting region from a *detected
    vehicle*, and the shipped detector has no `vehicle` class at all.

    ## Why it needed its own machinery rather than the upload path's

    The upload path builds one `CameraPipeline` and one `PipelineResult` per file, so
    `frames_with_region` and `frames_with_sacks` are that file's own measurements. A live
    worker builds **one** of each for its whole lifetime and swaps `session_id` in and out
    as loads open and close, so the same fields are worker-lifetime figures — a worker up
    since Tuesday has seen a hundred trucks in them. Reporting them against one load would
    state a proportion measured over a different span: a number that looks like evidence
    and is not, which is the failure this project keeps finding. So the reading is windowed
    between the frame the session attached on and the frame it detached on, and the note
    carries only that.

    ## Where the judgement lives

    Not here. `follow` measures and `_write` persists; which state a load ended in, and the
    sentence for it, come from `counting_region.LiveLoadReport` — the same case analysis,
    inherited whole, that the upload path uses. In particular a **genuine** zero (a region
    that was there throughout, nothing crossing it and nothing thrown away on the way in)
    gets no note here for the same reason it gets none there: a warning printed on every
    zero is worth exactly what no warning is worth.

    Every counter that analysis needs therefore has to be windowed here, and a new one
    arriving there is a `TypeError` naming it rather than a load reported over the wrong
    span — which is how SAC-76's `frames_with_sacks_outside_zone` came to be measured per
    load on this path as well as per file on the other, and SAC-78's
    `frames_with_vehicle_outside_zone` after it.
    """

    #: Session ids already reported on, newest last. Bounded because a worker runs for
    #: months: one entry per load and nothing to evict it would be a list that only grows.
    #: FS-403 lets a completed session REOPEN inside half an hour, which the worker sees as
    #: an attach to an id it has already closed — so without this a re-associated load
    #: would collect a second note, measured over the second half of itself, sitting under
    #: the first and disagreeing with it about the same truck.
    RECENT_LOADS = 64

    def __init__(  # noqa: ANN001
        self, factory, *, camera_id: int, calibration, provisional_region: bool = False
    ) -> None:
        self._factory = factory
        self._camera_id = camera_id
        #: Read ONCE, from the calibration this pipeline is actually counting with, rather
        #: than from the camera row at write time. An operator who traces the bed while a
        #: truck is being loaded has not changed the run that is finishing, and a note that
        #: named the fix from a bed traced after the load began would describe a different
        #: load. Same rule, and the same reason, as `uploads._region_note`.
        self._bed_traced = bool(getattr(calibration, "uses_fixed_bed", False))
        #: SAC-80. Read once, from the same calibration and for the same reason as the line
        #: above. None means the question is unanswerable, and it has FOUR causes — no bed, no
        #: watched part, a watched part that meets itself, and one whose corners enclose no
        #: area. Three of those are faults; the field below is what tells them from the one
        #: that is not.
        self._bed_covers_watched = getattr(calibration, "bed_covers_watched_share", None)
        #: SAC-80 round 5. Whether a watched part was drawn at all, off the same calibration.
        #: Without it a camera watching the whole frame on purpose — a perfectly ordinary
        #: state — would be handed a note about a shape nobody drew.
        from app.vision.calibration_store import MIN_ZONE_POINTS

        self._watched_traced = (
            len(getattr(calibration, "loading_zone", None) or []) >= MIN_ZONE_POINTS
        )
        #: Whether this worker counts against the provisional region — the whole frame —
        #: because no bed is traced and its detector has no `vehicle` class
        #: (`CameraPipeline.uses_provisional_region`). Read once for the same reason as the
        #: line above, and passed in rather than derived here because it needs the detector
        #: as well as the calibration, and this class is given facts rather than objects.
        #:
        #: Defaulted to False, unlike the counters, and the difference is which way the
        #: default fails: a caller that omits it gets a load reported the way every load on
        #: this path was reported before the provisional mode existed, and the one caller
        #: there is passes it. A required argument here would be a `TypeError` in a live
        #: worker's constructor — the note is the thing that may fail, never the counting.
        self._provisional_region = bool(provisional_region)
        #: SAC-134. Whether this camera counts on a LINE at all, read once off the same
        #: calibration and for the same reason as `_bed_traced` above: the camera row can be
        #: edited mid-load, and a note derived from a line drawn after this load started
        #: would describe a different load. A zone-counted camera gets no line note — its
        #: LOAD/REMOVE pattern means something else entirely, and a sentence naming a line it
        #: has no line for would be worse than silence. Same rule as `uploads._line_notes`.
        #: SAC-157 round 5, and this is a RESTATEMENT of `Calibration.counts_on_a_line` on
        #: purpose. Round 4's review called it a drift risk with a "one-line fix: read
        #: `calibration.counts_on_a_line`" and "not reachable today". **Both halves were
        #: wrong, and the fix broke NINE tests, all in `test_line_placement_live.py`.**
        #:
        #: `LoadCoverage` takes a calibration-LIKE object: `test_line_placement_live.py`
        #: passes a local `_Calibration(counting_line=...)` stub with no such property, so
        #: reading it returns the `False` default and every line note silently stops firing.
        #: The restatement is what makes this constructor duck-typed, which is the same
        #: reason `uploads._region_note` reaches for its fields with `getattr`.
        #:
        #: The drift risk is real but small, and the answer to it is to PIN THE EQUALITY
        #: rather than remove one of the two homes —
        #: `test_line_placement_wiring.py::TestTheTwoLineTestsAgree` does that on the real
        #: `Calibration`, including the degenerate line the two could disagree about. Read
        #: once for the same reason as `_bed_traced` above: the camera row can be edited
        #: mid-load, and a note derived from a line drawn after this load started would
        #: describe a different load.
        self._counts_on_a_line = getattr(calibration, "counting_line", None) is not None
        self._session_id = NO_SESSION
        self._opened_at = RegionCounters()
        self._reported: deque[int] = deque(maxlen=self.RECENT_LOADS)
        #: Its own deque, NOT `_reported`. `_write` adds the id to that one before it
        #: composes, so sharing it would mean the coverage note always suppressed the line
        #: note for the same load. Bounded for the reason `_reported` is.
        self._line_reported: deque[int] = deque(maxlen=self.RECENT_LOADS)

    def follow(self, session_id: int, result) -> None:  # noqa: ANN001
        """Re-base the counters on an assignment change, reporting the load that closed.

        Called with every assignment the worker learns, and returns immediately when
        nothing moved: the session manager republishes on any change to an area, so this
        is reached with the same id repeatedly and re-basing then would silently shorten
        the load's span to the gap between two identical messages.

        Both ends in one method on purpose. A load closing IS another load's chance to
        open — the worker can be moved straight from session A to session B between two
        frames — so an `attach` and a `detach` a caller had to remember to pair would have
        exactly one ordering that works and no way to notice the other.
        """
        if session_id == self._session_id:
            return
        closing, self._session_id = self._session_id, session_id
        if closing != NO_SESSION:
            self._write(closing, RegionCounters.read(result).since(self._opened_at))
            # SAC-134. After `_write`, not instead of it: they answer different questions
            # (was there anywhere to count / is the line where the count needs it) and a
            # load can need both sentences. Each is guarded on its own, so one failing
            # database read cannot cost the other its note.
            self._write_line_note(closing)
        # Re-based whichever way the transition went, including to NO_SESSION: the frames
        # between one truck leaving and the next arriving belong to neither load, so they
        # must not be sitting in the baseline when the next one opens.
        self._opened_at = RegionCounters.read(result)

    def _write(self, session_id: int, span: RegionCounters) -> None:
        """Append this load's coverage note, if it has one to make.

        Guarded whole. This runs inside `CameraPipeline.on_frame`, where a raise is
        absorbed by the pipeline as a callback failure — but the frame callback also
        publishes the live view and offers the FS-901 stills after this, and a database
        that is briefly unreachable must cost a note rather than the picture on the wall.
        """
        if session_id in self._reported:
            return
        self._reported.append(session_id)
        from app.services.counting_region import LiveLoadReport

        note = LiveLoadReport(
            frames_analysed=span.frames_analysed,
            frames_with_region=span.frames_with_region,
            frames_with_sacks=span.frames_with_sacks,
            frames_with_sacks_thrown_away=span.frames_with_sacks_thrown_away,
            frames_with_truck_thrown_away=span.frames_with_truck_thrown_away,
            bed_traced=self._bed_traced,
            watched_traced=self._watched_traced,
            # A live load is always attributable to the camera that counted it, which is
            # this one. The "no camera was named" state belongs to uploads alone.
            camera_named=True,
            region_provisional=self._provisional_region,
            # SAC-157. Already read once at construction for the line note, and reused here
            # rather than re-read, so one load cannot get two answers about its own mode.
            counts_on_a_line=self._counts_on_a_line,
            bed_covers_watched=self._bed_covers_watched,
        ).note()
        if note is None:
            # Case 2: a region that was there throughout, nothing crossed it, and nothing
            # thrown away on the way in. A real answer to a real question, and it gets no
            # sentence.
            return
        try:
            from app.services.session_store import SqlSessionStore
            from app.services.sessions import SessionNote

            SqlSessionStore(self._factory).append_note(
                session_id,
                # Through the store rather than a read-modify-write of `sessions.notes`:
                # its append is a single `||` in SQL, so this note and one written by the
                # session manager finalising the same load at the same moment concatenate
                # instead of one erasing the other.
                SessionNote(kind=note["kind"], message=note["message"], ts=time.time()),
            )
        except Exception as exc:  # noqa: BLE001 - a lost note must not stop counting
            log.error(
                "coverage_note_failed",
                camera_id=self._camera_id,
                session_id=session_id,
                error=str(exc),
            )
            return
        log.info(
            "coverage_note_written",
            camera_id=self._camera_id,
            session_id=session_id,
            kind=note["kind"],
            frames_analysed=span.frames_analysed,
            frames_with_region=span.frames_with_region,
            frames_with_sacks=span.frames_with_sacks,
            frames_with_sacks_thrown_away=span.frames_with_sacks_thrown_away,
            frames_with_truck_thrown_away=span.frames_with_truck_thrown_away,
        )

    def _write_line_note(self, session_id: int) -> None:
        """Say whether this camera's counting LINE is where the count needs it (SAC-134).

        `line_placement` shipped wired to the upload path only, and said so in its own
        "Three limits": *"THE LIVE PATH GETS NOTHING."* This closes that. The gap it left
        is the one SAC-75 was raised for and `LiveLoadReport` warns about in the same
        words — *"`80d68cd` gave an uploaded video a sentence explaining its zero and left
        the live path silent, and the live path is the one a mill meets first"* — on a
        fault worse than a zero, because the figure has the wrong SIGN. Measured on the
        product owner's own footage: eight carries onto the truck, reported as **-1**.

        **Reads this camera's rows only.** The one real difference from
        `uploads._line_notes`, and it is load-bearing rather than tidiness. An upload
        writes `camera_id = NULL` and has no per-camera rows to separate; a live load can
        have two cameras attached, each with its OWN line drawn in its own place. Pooling
        them would judge one camera's placement using crossings that another camera's line
        produced, and report the verdict against both. So the filter is `camera_id` and
        not just `session_id`, which also means an upload's rows can never reach here.

        **Media time from `extra.video_ts`, exactly as the upload path reads it.** For a
        live stream that value is elapsed time since the stream started
        (`vision/stream.py`), so it is a real clock for `cancelling_pairs` rather than the
        system clock DR-104 warns about. A row with no media time is passed through with
        `ts=None` rather than dropped: it still counts toward direction, which needs no
        clock.

        **Guarded whole, and for the same reason `_write` is.** This runs inside
        `CameraPipeline.on_frame`, where the frame callback goes on to publish the live
        view and offer the FS-901 stills. A database that is briefly unreachable must cost
        a sentence, never the picture on the wall or the count.

        Neither fault this can raise changes a count. `line_placement` states that
        outright, and the note is appended through the store like every other note here.
        """
        if not self._counts_on_a_line or session_id in self._line_reported:
            return
        self._line_reported.append(session_id)
        try:
            from sqlalchemy import select

            from app.models import CountEvent, SessionRow
            from app.services.line_placement import Crossing, messages, report

            with self._factory() as db:
                session = db.get(SessionRow, session_id)
                # `is False`, not `not …`: a row that cannot be read leaves this None, and
                # None must not become "the truck was empty" — that is the value that buys
                # the direction verdict, and buying it with an unknown is SAC-92's mistake.
                arrived_empty = getattr(session, "preexisting_sacks", None) is False
                rows = db.execute(
                    select(CountEvent.type, CountEvent.track_id, CountEvent.extra).where(
                        CountEvent.session_id == session_id,
                        CountEvent.camera_id == self._camera_id,
                        CountEvent.type.in_(("LOAD", "REMOVE")),
                    )
                ).all()
                # How many cameras committed to THIS load, which decides whether this
                # camera's arithmetic is the load's figure or only one input to it. See
                # `_scoped` below for why the sentence cannot be written without it.
                committing = db.execute(
                    select(CountEvent.camera_id)
                    .where(
                        CountEvent.session_id == session_id,
                        CountEvent.camera_id.is_not(None),
                    )
                    .distinct()
                ).all()
            crossings = []
            for kind, track_id, extra in rows:
                media_ts = (extra or {}).get("video_ts")
                crossings.append(
                    Crossing(
                        kind=kind,
                        track_id=int(track_id),
                        ts=float(media_ts) if isinstance(media_ts, int | float) else None,
                    )
                )
            placement = report(crossings, truck_arrived_empty=arrived_empty)
            if not placement.faults:
                # A line doing its job produces nothing, for the reason `counting_region`
                # gives for a clean load: a warning printed on every load is worth what no
                # warning is worth.
                return
            from app.services.session_store import SqlSessionStore
            from app.services.sessions import SessionNote

            store = SqlSessionStore(self._factory)
            shared = len(committing) > 1
            for fault, said in zip(placement.faults, messages(placement), strict=True):
                # Through the store rather than a read-modify-write of `sessions.notes`:
                # its append is a single `||` in SQL, so this and a note written by the
                # session manager finalising the same load concatenate instead of one
                # erasing the other.
                store.append_note(
                    session_id,
                    SessionNote(
                        kind=fault,
                        message=self._scoped(said, shared=shared),
                        ts=time.time(),
                    ),
                )
        except Exception as exc:  # noqa: BLE001 - a lost note must not stop counting
            log.error(
                "line_placement_note_failed",
                camera_id=self._camera_id,
                session_id=session_id,
                error=str(exc),
            )
            return
        log.info(
            "line_placement_note_written",
            camera_id=self._camera_id,
            session_id=session_id,
            faults=list(placement.faults),
            crossings=len(crossings),
            cameras_committing=len(committing),
        )

    def _scoped(self, said: str, *, shared: bool) -> str:
        """Name whose crossings this verdict is about, because on THIS path it is not the load's.

        `line_placement`'s sentences were written for the upload path, where a load has
        exactly one row-set (`camera_id = NULL`) so "this load's count" and "this camera's
        crossings" are the same thing. `went_backwards_message` says *"the figure reads
        {net:+d} … that figure is wrong"* on that basis.

        **They are NOT the same thing on a live load.** SAC-67 has every camera that is
        `is_primary` or `counts_sacks` commit for the same load, and `counts_sacks` is an
        operator toggle on the camera screen. So a bay with a good primary camera and a
        second camera whose line is inverted produces a load whose own figure is the
        primary's — measured, 8 — beside this camera's arithmetic of -1. Writing the
        unscoped sentence there tells an operator their correct figure is wrong, and says
        it about the cross-check camera whose disagreement is the whole point of SAC-67.
        Review caught exactly that, on a two-camera load built from the shipped default.

        So the fix is to scope the sentence rather than to suppress the fault: suppressing
        would lose the warning in the configuration where a misplaced line is MOST likely,
        which is the bay with more than one camera in it. The shared message text is left
        untouched — the upload path's premise is still true there.
        """
        who = f"Camera {self._camera_id}: "
        if not shared:
            return who + said
        return (
            who
            + said
            + " NOTE: more than one camera counted this load, so the figures above are THIS "
            "camera's own crossings and not necessarily the load's total — the load's total "
            "is resolved across its cameras. Compare the per-camera build-up on this page "
            "before acting on the number."
        )


class AssignmentListener:
    """Follows `session:assign` so the worker commits against the right session.

    Polled from the frame loop rather than run on its own thread: the pipeline is
    single-threaded by design, and a session id changing underneath a commit is the
    kind of race that produces a count on the wrong session.
    """

    #: How often `reconcile` may re-read the database, in seconds. SAC-92: this bounds
    #: how long a worker can keep counting into nowhere after a missed assignment, so it
    #: is the difference between losing seconds and losing a whole load. Not a config key
    #: because it tunes a safety net's cadence, not anything about the plant; it is a
    #: constructor argument so a test can drive it without waiting.
    RECONCILE_EVERY_S = 5.0

    def __init__(
        self,
        client,  # noqa: ANN001
        area_id: int | None,
        reconcile_every_s: float | None = None,
    ) -> None:
        self._area_id = area_id
        self._pubsub = None
        #: The id this listener last handed out, from `current` or `poll` or `reconcile`.
        #: `reconcile` compares against it, so it must be kept current by all three.
        self._last: int | None = None
        self._reconcile_every_s = (
            self.RECONCILE_EVERY_S if reconcile_every_s is None else reconcile_every_s
        )
        self._next_reconcile = 0.0
        if area_id is None:
            return
        try:
            self._pubsub = client.pubsub(ignore_subscribe_messages=True)
            self._pubsub.subscribe(ASSIGNMENT_CHANNEL)
        except Exception as exc:  # noqa: BLE001 - no assignments means no commits
            log.error("assignment_subscribe_failed", area_id=area_id, error=str(exc))
            self._pubsub = None

    def current(self, factory) -> int:  # noqa: ANN001
        """The session open for this area right now, read from the database.

        Pub/sub has no replay and the manager only publishes on *change*, so a worker
        restarted mid-load would otherwise wait for the next transition — silently
        counting nothing for the rest of that truck while its FSM advanced, spending
        those tracks forever. Supervisor restarts are routine, so this is the normal
        case rather than an edge one.
        """
        session_id = self._read_open_session(factory)
        if session_id is None:
            # Unknown means decline, which is safe HERE: this runs before the first frame
            # and the caller adopts whatever comes back, so NO_SESSION means "commit
            # nothing until told otherwise". `reconcile` must NOT collapse the two, and
            # that is why the raw read below is separate — see its docstring.
            session_id = NO_SESSION
        # Set unconditionally, INCLUDING on a failed read. `_last` means "what this
        # listener last handed out and the worker therefore holds", not "what the database
        # last said". Returning before this assignment left `_last` at None after a failed
        # start-up read, and `reconcile` then swallowed the first real session it saw.
        self._last = session_id
        return session_id

    def _read_open_session(self, factory) -> int | None:  # noqa: ANN001
        """The open session for this area, or **None if the row could not be read**.

        The distinction is the whole point, and collapsing it caused a silent wrong count.
        `NO_SESSION` is a FACT — the manager has no load open here. A failed query is the
        ABSENCE of a fact. `current` may treat them alike because it runs once, before the
        first frame, with nothing yet to lose. `reconcile` may not: it feeds the worker's
        session-boundary handling, and a transient database error reported as `NO_SESSION`
        is executed as "the load closed" — writing a coverage note, cutting the final
        stills, finishing the video, archiving a load that is still running, and dropping
        every subsequent commit to `shadow` for the rest of that truck. Which is SAC-92's
        own symptom, re-created by this fix and reachable from one Postgres blip.
        """
        if self._area_id is None:
            return NO_SESSION
        from sqlalchemy import select

        from app.models import SessionRow

        try:
            with factory() as db:
                found = db.execute(
                    select(SessionRow.id)
                    .where(
                        SessionRow.area_id == self._area_id,
                        SessionRow.type == "LIVE",
                        SessionRow.status.in_(("ACTIVE", "DEPARTING")),
                    )
                    .order_by(SessionRow.started_at.desc())
                    .limit(1)
                ).scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001 - the caller decides what no answer means
            log.error("assignment_read_failed", area_id=self._area_id, error=str(exc))
            return None
        return int(found) if found else NO_SESSION

    def poll(self) -> int | None:
        """The newest session id for this area, or None if nothing changed."""
        if self._pubsub is None:
            return None
        newest: int | None = None
        try:
            while True:
                message = self._pubsub.get_message(timeout=0)
                if not message:
                    break
                if message.get("type") != "message":
                    continue
                payload = json.loads(message["data"])
                if int(payload.get("area_id", -1)) != self._area_id:
                    continue
                # None (no open session) is meaningful and must reach the sink, so it
                # is mapped to NO_SESSION rather than ignored.
                newest = int(payload.get("session_id") or NO_SESSION)
        except Exception as exc:  # noqa: BLE001 - a bad frame must not stop counting
            log.warning("assignment_poll_failed", error=str(exc))
        if newest is not None:
            self._last = newest
        return newest

    def reconcile(self, factory, now: float) -> int | None:  # noqa: ANN001
        """The open session read from the DATABASE, if it disagrees with pub/sub. Else None.

        **SAC-92: without this, one missed message cost a whole load.** `session:assign` is
        the only thing that tells a running worker which load to commit against, it is
        Redis pub/sub, and pub/sub has no replay. A load that OPENED while Redis was
        unreachable never reached the worker, so `SessionGatedSink.session_id` stayed at
        `NO_SESSION` and every commit for that entire load returned `shadow` — computed by
        the FSM and thrown away. Nothing surfaced it: `shadow` is the status a non-primary
        camera returns when declining *by design*, so it raises no alert, and the
        "count not durable" overlay is suppressed while commits are disabled. The load read
        ACTIVE on the dashboard at `0 sacks so far`, which is also what a truck that has
        genuinely not been loaded yet reads.

        `current()` already knew how to read the durable row, but it was called once, at
        start-up. So restarting the worker process was the only recovery.

        The database row is the truth and pub/sub is only the fast path. This re-reads that
        truth on a timer and reports a disagreement through the same return contract as
        `poll`, so the caller's transition handling is unchanged.

        Rate-limited to `RECONCILE_EVERY_S`, because it is called from the frame loop and a
        query per analysed frame would put the database on the counting path.
        """
        if self._area_id is None:
            return None
        if now < self._next_reconcile:
            return None
        self._next_reconcile = now + self._reconcile_every_s
        session_id = self._read_open_session(factory)
        if session_id is None:
            # The read FAILED. That is no information, not a change, and reporting it as
            # `NO_SESSION` would close a running load on the worker and strand it there --
            # `_last` would still hold the real id, so the next healthy read would agree
            # with itself and never correct anything. `_last` is deliberately left alone.
            log.warning(
                "assignment_reconcile_unreadable",
                area_id=self._area_id,
                holding=self._last,
                detail="database unreadable; keeping the session the worker already holds",
            )
            return None
        # A missing baseline means the start-up read failed, and the worker adopted
        # NO_SESSION in that case -- so NO_SESSION, not None, is what it is holding. Using
        # None here made the first correct discovery return nothing while still moving the
        # baseline, so a worker that booted with the database down never found its load.
        previous = self._last if self._last is not None else NO_SESSION
        self._last = session_id
        if session_id == previous:
            return None
        log.warning(
            "assignment_reconciled_from_database",
            area_id=self._area_id,
            was=previous,
            now=session_id,
            detail=(
                "a session:assign message never arrived - commits since the change went "
                "to the wrong session or were declined"
            ),
        )
        return session_id


#: FS-601 message text per counting-uncertainty code. Written out rather than
#: generated from the code so an operator reads a sentence, not an enum.
UNCERTAINTY_MESSAGES = {
    "UNCERTAIN_CROSSING": "A sack crossing could not be judged with confidence",
    # UNCERTAIN_EXIT was missing, and the gap was invisible because the fallback below is
    # a sentence: every removal the engine doubted reached the operator described as a
    # doubtful CROSSING. A -1 and a +1 are opposite events and an operator sent to the
    # wrong one looks for a sack that was never counted.
    "UNCERTAIN_EXIT": "A sack leaving the bed could not be judged with confidence",
    "UNCERTAIN_ASSIGNMENT": "A sack could not be assigned to one vehicle with confidence",
    "UNCERTAIN_HANDOVER": "Counting moved to another camera; track identities do not carry across",
    "OCCLUSION": "The loading area was blocked for long enough to lose sight of a sack",
    "LOW_CONFIDENCE": "Detection confidence stayed below the counting threshold",
    "TIE_BREAK": "Two sacks overlapped too closely to separate",
}


class LiveReporter:
    """The side effects a live worker owns, kept out of the pipeline itself."""

    def __init__(self, settings: Settings, factory, camera: Camera, health=None) -> None:  # noqa: ANN001
        self._factory = factory
        self._redis = make_redis(settings.redis_url)
        self._camera_id = camera.id
        self._area_id = camera.area_id
        self._quality = settings.stream_out.jpeg_quality
        self._last_beat = 0.0
        self._status = camera.status
        #: Rolling window of analysed-frame timestamps behind `observe_rate`. 30 frames
        #: is ~15 s at the rate that prompted this and ~2.5 s at the configured one, so
        #: it is responsive when the news is bad and stable when it is not.
        self._frame_times: deque[float] = deque(maxlen=30)
        self._reported_fps: float | None = None
        self._min_fps = settings.pipeline.min_analysis_fps
        self._dwell_s = settings.fsm.t_confirm_in_s
        #: The pipeline's CameraHealth, so the low-rate warning is burned into the
        #: video the operator is actually watching rather than only sent to a card.
        self._health = health
        #: SAC-112. When the smooth live view is active it OWNS the browser's frame key and
        #: writes it at mjpeg_fps; `on_frame` then stops publishing the analysed frame so the
        #: two do not fight over one key. Flipped by `take_over_frame_publishing`.
        self._suppress_frame_publish = False

    def watch(self, health) -> None:  # noqa: ANN001
        """Attach the pipeline's CameraHealth, once there is a pipeline to take it from.

        Separate from the constructor so `run()` can build the reporter BEFORE the
        pipeline: the shutdown path needs something that can write OFFLINE before the
        model load, not after it, and the health object does not exist until afterwards.
        Nothing reads it until the first frame, so attaching it here is the same as
        passing it in.
        """
        self._health = health

    def report_loaded_model(self, detector) -> None:  # noqa: ANN001
        """Publish the counting model this worker ACTUALLY loaded (SAC-103).

        Written once at startup, right after the detector is built, to the same Redis
        the heartbeat uses — so `/api/health` reports which counting model this worker loaded
        and whether it is a degraded fallback, which the DB's configured model cannot.
        `publish_loaded_model`
        swallows its own failures, so a Redis hiccup here never stops the count.
        """
        publish_loaded_model(self._redis, detector.model_version_name, detector.fallback_active)

    def on_frame(self, observation, frame_image) -> None:  # noqa: ANN001
        """Publish the annotated frame, the observation, and the heartbeat.

        A delivered frame is also the evidence that clears a transient bad status.
        Without this there is no path from POOR_VIEW/OFFLINE back to OK, so one bad
        moment marks the camera degraded for the rest of the process's life.
        """
        if self._status != "OK":
            self.set_status("OK")
        self.observe_rate(observation.ts)
        if not self._suppress_frame_publish:
            # SAC-112: when the smooth live view is active it publishes the frame key at
            # mjpeg_fps from raw frames instead, so leaving this on would have the two
            # writers of one key fight and undo the smoothing. Everything else here — the
            # observation, the heartbeat, the rate/banner — still runs unchanged.
            self._publish_frame(frame_image)
        self._publish_observation(observation)
        now = time.time()
        if now - self._last_beat >= BEAT_INTERVAL_S:
            self._last_beat = now
            beat(self._redis, SERVICE, self._camera_id)
            self._safe(lambda: self._redis.set(live_lag_key(self._camera_id), str(now), ex=30))

    def _publish_frame(self, image) -> None:  # noqa: ANN001
        import cv2

        ok, buffer = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), self._quality])
        if not ok:
            return
        self._safe(lambda: self._redis.set(frames_key(self._camera_id), buffer.tobytes(), ex=10))

    def take_over_frame_publishing(self):  # noqa: ANN201
        """SAC-112. Hand the browser's frame key to the smooth live view.

        Stops `on_frame` from publishing the analysed frame (the live view now writes the key
        at mjpeg_fps from raw frames), and returns the publish function it should use — so the
        JPEG encoding and the key name and TTL stay defined in exactly one place.
        """
        self._suppress_frame_publish = True
        return self._publish_frame

    def _publish_observation(self, observation) -> None:  # noqa: ANN001
        if self._area_id is None:
            return
        vehicles = [
            {"track_id": vehicle.track_id, "bbox": list(vehicle.bbox)}
            for vehicle in observation.vehicles
        ]
        # `TrackedObject.zones` — NOT `flags`. An earlier version read a `flags`
        # attribute that does not exist, so `load_activity` was always False, no
        # session ever opened, no assignment was ever published, and the gate declined
        # every commit: cameras decoded, dots were green, `count_events` stayed empty.
        # Every key except "loading" is a vehicle_key (see `_with_zones`).
        inside = {
            sack.track_id: key
            for sack in observation.sacks
            for key, is_inside in sack.zones.items()
            if is_inside and key != LOADING_ZONE_KEY
        }
        payload = json.dumps(
            {
                "camera_id": self._camera_id,
                "ts": observation.ts,
                "healthy": self._status == "OK",
                "vehicles": vehicles,
                # BR-11: a sack actually inside a vehicle is what starts a session.
                # Parking alone must not, which is why this is zone membership rather
                # than "a vehicle is present".
                "load_activity": bool(inside),
                "sacks_inside": {str(track): key for track, key in inside.items()},
            }
        )
        self._safe(
            lambda: self._redis.publish(OBSERVATION_CHANNEL.format(area_id=self._area_id), payload)
        )
        self._safe(lambda: self._redis.publish(observations_channel(self._area_id), payload))

    def persist_last_frame_ts(self, camera_id: int, ts: float) -> None:
        """FS-1101's durable marker. Without it recovery cannot size a gap."""
        from sqlalchemy.dialects.postgresql import insert

        key = LAST_FRAME_KEY.format(camera_id=camera_id)
        try:
            with self._factory() as db:
                statement = insert(SystemState).values(key=key, value={"ts": ts})
                db.execute(
                    statement.on_conflict_do_update(
                        index_elements=[SystemState.key], set_={"value": {"ts": ts}}
                    )
                )
                db.commit()
        except Exception as exc:  # noqa: BLE001 - a marker write must not stop counting
            log.warning("last_frame_ts_write_failed", camera_id=camera_id, error=str(exc))

    #: Worker-level alert codes that describe the CAMERA's state, and the status each
    #: implies. Anything else — SYSTEM in particular — says nothing about the view.
    STATUS_FROM_ALERT = {"CAMERA_OFFLINE": "OFFLINE", "POOR_VIEW": "POOR_VIEW"}

    def on_alert(self, code: str, message: str, ts: float) -> None:
        """Map a worker alert to a camera status, and only when it means one.

        An earlier version mapped *everything* that was not CAMERA_OFFLINE to
        POOR_VIEW with no path back. A declined commit raises SYSTEM, so the first
        frame before a session opened pinned a healthy camera to POOR_VIEW
        permanently: a false banner, the live tile replaced by a frozen-frame box,
        `healthy: False` in every observation, and — because the coordinator stops
        believing an unhealthy camera's reports — sessions that never finalise.
        """
        status = self.STATUS_FROM_ALERT.get(code)
        if status is None:
            log.warning("worker_alert", code=code, message=message, camera_id=self._camera_id)
            return
        self.set_status(status)

    def clear_status(self) -> None:
        """Back to OK once frames are flowing again — the path that did not exist."""
        self.set_status("OK")

    def observe_rate(self, ts: float) -> None:
        """Measure how fast this camera is actually being ANALYSED (SAC-45).

        Not the rate the camera sends — the rate this machine manages to run the
        detector at, which on the CPU-only deployment VM was about 2 fps against a
        15 fps phone. That is three looks per 1.5 s dwell window, the tracker loses a
        dropping sack between frames, and the count drifts down. The only trace was a
        ``shedding: true`` log line inside the worker, so an operator was shown a
        confident total with no indication of the rate it came from.

        Measured over a window of recent frames rather than frame-to-frame: one slow
        frame is normal, and a rate that swings per frame is a number nobody can act on.
        """
        self._frame_times.append(ts)
        if len(self._frame_times) < 2:
            return
        span = self._frame_times[-1] - self._frame_times[0]
        if span <= 0:
            return
        fps = (len(self._frame_times) - 1) / span
        # The burned-in banner is refreshed every frame, not only when the database is
        # written: the overlay is rebuilt per frame, so a message updated on the
        # throttled path would flicker off between writes.
        if self._health is not None:
            self._health.low_rate_message = (
                low_rate_banner(fps, self._min_fps, self._dwell_s)
                if self._min_fps > 0 and fps < self._min_fps
                else ""
            )
        # Written only on a material change: this is a database write and a websocket
        # publish, and the difference between 2.10 and 2.13 fps is not news.
        if self._reported_fps is not None and abs(fps - self._reported_fps) < 0.25:
            return
        self._reported_fps = fps
        self._write_rate(fps)

    def _write_rate(self, fps: float) -> None:
        try:
            with self._factory() as db:
                row = db.get(Camera, self._camera_id)
                if row is not None:
                    row.analysis_fps = fps
                    db.commit()
            self._safe(
                lambda: self._redis.publish(
                    "ws:cameras",
                    json.dumps(
                        {
                            "t": "camera",
                            "camera_id": self._camera_id,
                            "status": self._status,
                            "analysis_fps": round(fps, 2),
                        }
                    ),
                )
            )
        except Exception as exc:  # noqa: BLE001 - reporting a rate must not stop counting
            log.warning("camera_rate_write_failed", camera_id=self._camera_id, error=str(exc))

    def set_waiting(self, waiting: bool) -> None:
        """Record that this camera's server answers but nothing is publishing (SAC-48).

        Written to `system_state` rather than to a new `cameras` column: it needs no
        migration, it is the table the worker already writes its last-frame stamp to, and
        the value is transient operational state rather than a property of the camera.

        The status is left at OFFLINE, which is true — nothing is being counted. What
        changes is the SENTENCE the operator reads: `UNREACHABLE` is a claim about the
        network and would send somebody to check a switch that is fine.
        """
        from sqlalchemy.dialects.postgresql import insert

        try:
            with self._factory() as db:
                key = WAITING_KEY.format(camera_id=self._camera_id)
                statement = insert(SystemState).values(key=key, value={"waiting": waiting})
                db.execute(
                    statement.on_conflict_do_update(
                        index_elements=[SystemState.key], set_={"value": {"waiting": waiting}}
                    )
                )
                db.commit()
            self._safe(
                lambda: self._redis.publish(
                    "ws:cameras",
                    json.dumps(
                        {
                            "t": "camera",
                            "camera_id": self._camera_id,
                            "status": self._status,
                            "waiting": waiting,
                        }
                    ),
                )
            )
            log.info("camera_waiting_changed", camera_id=self._camera_id, waiting=waiting)
        except Exception as exc:  # noqa: BLE001 - reporting must not stop the worker
            log.warning("camera_waiting_write_failed", camera_id=self._camera_id, error=str(exc))

    def set_fault(self, sentence: str) -> None:
        """Record WHY this worker stopped, so the screen can say something useful.

        The whole of `docs/failure-messages.md` §1.1 is this method's absence. Everything
        that stops a camera worker ended with `Camera.status = OFFLINE`, and the dashboard
        renders that as *"Camera Offline — Sack Count May Be Incomplete"* — a sentence about a
        camera, for a fault that is usually not about the camera at all. Measured, by running
        the real `run()` in a child process with no detector weights: the row went to
        `OFFLINE`, the log line was `camera_worker_stopped` (the same line a deliberate stop
        writes), and `NoModelAvailable` — a paragraph naming the three places it looked and
        what to do — reached stderr and nothing else. The operator is then sent to the cable.

        Written to `system_state` for the same three reasons `set_waiting` is: no migration,
        it is the table this worker already writes its last-frame stamp to, and the value is
        transient operational state rather than a property of the camera.

        The status is left wherever the caller put it. `OFFLINE` is true — nothing is being
        counted — and this does not contradict it. What changes is the SENTENCE, exactly as
        SAC-48 did for a phone nobody had pressed start on.
        """
        from datetime import UTC, datetime

        from sqlalchemy.dialects.postgresql import insert

        from app.services.recovery import WORKER_FAULT_KEY

        said = sentence.strip()
        if not said:
            # A blank fault would render as an empty banner, which reads as a message that
            # failed to load. No sentence, no row.
            return
        value = {"fault": said, "at": datetime.now(UTC).isoformat()}
        try:
            with self._factory() as db:
                key = WORKER_FAULT_KEY.format(camera_id=self._camera_id)
                statement = insert(SystemState).values(key=key, value=value)
                db.execute(
                    statement.on_conflict_do_update(
                        index_elements=[SystemState.key], set_={"value": value}
                    )
                )
                db.commit()
            self._safe(
                lambda: self._redis.publish(
                    "ws:cameras",
                    json.dumps(
                        {
                            "t": "camera",
                            "camera_id": self._camera_id,
                            "status": self._status,
                            "fault": said,
                        }
                    ),
                )
            )
            log.error("camera_worker_fault", camera_id=self._camera_id, fault=said)
        except Exception as exc:  # noqa: BLE001 - reporting a fault must not mask it
            # The log line is the fallback and it is deliberately `error`: if this write is
            # the thing that failed, the fault sentence must still be somewhere.
            log.error(
                "camera_fault_write_failed",
                camera_id=self._camera_id,
                fault=said,
                error=str(exc),
            )

    def clear_fault(self) -> None:
        """Forget a recorded fault, because this worker has got past the point of it.

        Called once startup has completed. Without it a missing model file fixed an hour ago
        would still be on the screen of a camera that is counting perfectly — which is the
        same class of error as the fault it reports, pointing the operator at a problem that
        is no longer there.
        """
        from sqlalchemy import delete

        from app.services.recovery import WORKER_FAULT_KEY

        try:
            with self._factory() as db:
                db.execute(
                    delete(SystemState).where(
                        SystemState.key == WORKER_FAULT_KEY.format(camera_id=self._camera_id)
                    )
                )
                db.commit()
        except Exception as exc:  # noqa: BLE001 - clearing a note must not stop counting
            log.warning("camera_fault_clear_failed", camera_id=self._camera_id, error=str(exc))

    def set_status(self, status: str) -> None:
        """Write `Camera.status`, which nothing else writes.

        Without this the dashboard shows a green dot for a camera that has been
        unplugged since Tuesday — the archetype of a system that looks healthy while
        counting nothing.
        """
        if status == self._status:
            return
        self._status = status
        try:
            with self._factory() as db:
                row = db.get(Camera, self._camera_id)
                if row is not None:
                    row.status = status
                    db.commit()
            self._safe(
                lambda: self._redis.publish(
                    "ws:cameras",
                    json.dumps({"t": "camera", "camera_id": self._camera_id, "status": status}),
                )
            )
            log.info("camera_status_changed", camera_id=self._camera_id, status=status)
        except Exception as exc:  # noqa: BLE001
            log.warning("camera_status_write_failed", camera_id=self._camera_id, error=str(exc))

    @staticmethod
    def _safe(call) -> None:  # noqa: ANN001
        try:
            call()
        except Exception as exc:  # noqa: BLE001 - publishing is best-effort
            log.debug("publish_failed", error=str(exc))


class LiveView:
    """SAC-112. A smooth live view whose picture is decoupled from the slow analysis.

    The worker used to write the browser's frame key (``frames:{id}``) once per ANALYSED
    frame. On a CPU-only host analysis can run at ~0.1 fps, so the picture froze between analyses
    and a browser refresh jumped to a much later frame. This publishes at ``mjpeg_fps`` from
    the RAW frames the SAC-44 drainer already decodes at camera rate, redrawing the MOST
    RECENT analysis's overlay (boxes, zones, the +1 flash) onto each one — so the boxes trail
    the video by an analysis instead of the video trailing the boxes.

    **Display-only, and deliberately so.** It reads the latest raw frame and the latest
    overlay ingredients and writes JPEGs; it never touches the detector, the tracker, the FSM
    or a counter, so a bug here can only ever produce a wrong-LOOKING live view, never a wrong
    count. Every step is best-effort — a failure is logged and dropped, never raised. (`render`
    draws onto a copy of the frame, so composing the overlay cannot mutate the shared raw frame
    the analyser is about to read.)

    Three threads meet here: the drainer feeds ``submit_raw`` at camera rate, the pipeline feeds
    ``update_overlay`` at the analysis rate, and this object's own tick thread publishes at
    ``mjpeg_fps``. The two one-slot buffers are guarded by a lock; the render and JPEG encode run
    in the tick thread OUTSIDE the lock, so neither producer is ever blocked on them.
    """

    def __init__(
        self,
        *,
        publish,  # noqa: ANN001 - (image) -> None; writes the frame key
        overlay_style,  # noqa: ANN001
        mjpeg_fps: int,
        clock=None,  # noqa: ANN001 - () -> float monotonic seconds; injectable for tests
        spawn=None,  # noqa: ANN001 - (target) -> thread-like; injectable for tests
    ) -> None:
        import threading

        self._publish = publish
        self._style = overlay_style
        self._interval = 1.0 / max(1, mjpeg_fps)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._raw = None
        self._overlay = None
        self._stop = threading.Event()
        self._thread = None
        if spawn is None:

            def spawn(target):  # noqa: ANN001, ANN202
                thread = threading.Thread(target=target, name="live-view", daemon=True)
                thread.start()
                return thread

        self._spawn = spawn

    def submit_raw(self, image) -> None:  # noqa: ANN001
        """Newest raw camera frame — called from the drainer thread at camera rate."""
        with self._lock:
            self._raw = image

    def update_overlay(self, overlay_input) -> None:  # noqa: ANN001
        """Newest overlay ingredients — called from the pipeline at the analysis rate."""
        with self._lock:
            self._overlay = overlay_input

    def start(self) -> None:
        self._thread = self._spawn(self._run)

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        join = getattr(thread, "join", None)
        if callable(join):
            join(timeout=2.0)

    def _run(self) -> None:
        # Fixed cadence, and `wait` rather than `sleep` so a stop is noticed at once. A slow
        # publish just makes the next tick a little late; it never queues a backlog.
        while not self._stop.is_set():
            self.publish_tick()
            self._stop.wait(self._interval)

    def publish_tick(self) -> bool:
        """Compose and publish one frame; return whether anything was published.

        Split out from ``_run`` so a test can drive exactly one tick with no thread and no real
        clock. Best-effort: any failure is logged and swallowed.
        """
        with self._lock:
            raw = self._raw
            overlay = self._overlay
        if raw is None:
            return False  # nothing decoded yet — the relay's own idle TTL covers this
        try:
            if overlay is not None:
                from dataclasses import replace

                from app.vision.overlay import render

                image = render(replace(overlay, frame=raw, ts=self._clock()), self._style)
            else:
                # Frames are arriving but no analysis has landed yet: show the raw picture
                # rather than hold a black screen until the first (slow) detection returns.
                image = raw
            self._publish(image)
            return True
        except Exception as exc:  # noqa: BLE001 - the live view is best-effort, never fatal
            log.warning("live_view_publish_failed", error=str(exc))
            return False


#: `media_assets.kind` for a live full-session recording. ANNOTATED and NOT FULL_VIDEO,
#: and the choice is forced rather than free: the only frame the pipeline ever hands this
#: path is the one it has already drawn the overlay onto — `CameraPipeline` renders the
#: boxes, zones and +1 flash and then calls `on_frame(observation, annotated)`, so the raw
#: frame never leaves the pipeline. A file of those frames labelled FULL_VIDEO would claim a
#: rawness it does not have. ANNOTATED is the honest kind, and it is the right one for the
#: two readers that matter: it is in `session_archive.VIDEO_KINDS`, so the SAC-59 archive
#: includes it, and in `retention.EXPIRABLE_KINDS`, so FS-904 can expire it on its retention.
RECORDING_KIND = "ANNOTATED"

#: FS-902 default retention when a camera's policy is On but no explicit window was set.
#: 90 days is FS-904's fixed clip-retention window and `SiteSettings.clip_retention_days`'s
#: own default; a recording kept forever by accident is the opposite of what an Off-by-default
#: privacy policy intends, so the absence of a per-camera number falls back to the site's, not
#: to "never expire".
DEFAULT_RECORDING_RETENTION_DAYS = 90

#: Session-note kind for a load whose recording was switched on but produced no file. The
#: same rule the archive README and the FS-901 stills keep: a missing video is STATED, so a
#: reader can tell "recording failed" from "recording was off" from "the archive is broken".
NOTE_NO_SESSION_RECORDING = "NO_SESSION_RECORDING"


class SessionRecorder:
    """FS-902 full-session recording — the recorder the release notes said did not exist.

    ## The gap this closes

    `docs/release-notes.md` carries FS-902 in its "deliberately not built" table: *"Turning
    the recording policy On produces no file. The policy, retention and download all exist;
    the recorder does not."* SAC-59 then built the archive on top of that hole — a live load
    could be zipped and stored, and the zip came back with the manifest, the events and a
    README reading THIS ARCHIVE CONTAINS NO VIDEO, because nothing on the live path had ever
    written one. The upload path has had its `AnnotatedWriter` since FS-806; the live path,
    which is the product rather than the diagnostic tool, had nothing — so a mill counting
    locally got a videoless zip while an uploaded file archived with its footage. That
    asymmetry is this class.

    ## Why it is shaped like `VehicleImageCapture` and not like `AnnotatedWriter`

    One instance per camera worker, driven by `FrameHandler` across the worker's whole life:
    `session_opened` when a load attaches, `on_frame` per frame, `session_closed` when it
    detaches. That is `VehicleImageCapture`'s lifecycle exactly, and for its reason — one
    `CameraPipeline` serves every load a worker ever sees, swapping `session_id` in and out,
    so a per-session artefact has to be opened and closed on the assignment transition. The
    upload path constructs one `AnnotatedWriter` per file because a file *is* one session;
    the live path cannot.

    The mp4 mechanics, though, are `AnnotatedWriter`'s and are deliberately identical to it:
    the writer opens lazily on the first frame because the frame size is not known until then,
    `mp4v` because it is in every OpenCV build, and a failure becomes a note on the session
    rather than a row pointing at a file that will not play. This is a sibling of that class —
    the two keep the same kind of footage for the two ways it reaches this system — not a
    fork of the pipeline.

    ## Never at the cost of the count

    Every method swallows its own failures. A disk that fills or a codec that will not open
    costs the recording and a session note that says so; it does not raise into the frame
    callback, because `on_frame` runs inside `CameraPipeline`'s loop and a lost video must
    never be the thing that stops a camera counting. That is the rule `AnnotatedWriter`, the
    FS-901 stills and `LoadCoverage` all keep, and it is why this is gated on the recording
    policy at construction rather than deciding per frame: a worker whose camera is Off builds
    no recorder at all and pays nothing.
    """

    def __init__(
        self,
        factory,  # noqa: ANN001
        media_root: Path | str,
        camera_id: int | None,
        *,
        fps: float = 12.0,
        retention_days: int | None = None,
    ) -> None:
        self._factory = factory
        self._root = Path(media_root)
        self._camera_id = camera_id
        #: Playback fps stamped into the container. The live path is analysed far below this
        #: (SAC-45), but the writer needs a nominal rate and `AnnotatedWriter` uses the same
        #: config value for the same reason; a truer per-frame timeline is not worth a second
        #: mechanism when the file exists to be watched beside a dashboard, not broadcast.
        self._fps = max(1.0, float(fps))
        self._retention_days = (
            int(retention_days) if retention_days else DEFAULT_RECORDING_RETENTION_DAYS
        )
        self._session_id: int | None = None
        #: The open `cv2.VideoWriter`, or None between loads. Typed `Any` like
        #: `AnnotatedWriter`'s: cv2's writer has no usable stub, and pinning it to `object`
        #: only buys a cast at every `.write`.
        self._writer: Any = None
        self._path: Path | None = None
        self._frames = 0
        self._failed: str | None = None

    # ── Lifecycle ──────────────────────────────────────────────────────────

    def session_opened(self, session_id: int, ts: float | None = None) -> None:
        """Start recording a new load, discarding anything half-open from the last one.

        The file itself opens lazily on the first frame — the frame size is not known until
        then, and guessing it produces a video the player renders squashed. A writer left
        open by a missing `session_closed` (there should be none, but the frame callback is
        not a place to assume) is released without registering, so it cannot leak a handle.
        """
        self._release_writer()
        self._session_id = int(session_id)
        self._writer = None
        self._path = None
        self._frames = 0
        self._failed = None

    def on_frame(self, observation: object, image: object) -> None:  # noqa: ANN001
        """Write one annotated frame. Never raises — a lost video must not lose the count."""
        if self._session_id is None or self._failed is not None or image is None:
            return
        try:
            import cv2

            if self._writer is None:
                height, width = int(image.shape[0]), int(image.shape[1])  # type: ignore[attr-defined]
                directory = self._root / "sessions" / str(self._session_id)
                directory.mkdir(parents=True, exist_ok=True)
                self._path = directory / "session.mp4"
                # `cv2.VideoWriter.fourcc`, not the module-level alias: the alias is absent
                # from the typed stubs and from some builds. Same note as `AnnotatedWriter`.
                fourcc = cv2.VideoWriter.fourcc(*"mp4v")
                self._writer = cv2.VideoWriter(str(self._path), fourcc, self._fps, (width, height))
                if not self._writer.isOpened():
                    self._fail("the video writer could not be opened for this frame size")
                    return
            self._writer.write(image)
            self._frames += 1
        except Exception as exc:  # noqa: BLE001 - evidence is never worth the count
            self._fail(str(exc))

    def session_closed(self, ended_ts: float | None = None) -> int | None:
        """Close the load's file and register it, or note why there is none. Returns the id.

        Called on the assignment transition and again from the worker's shutdown `finally`,
        so a load cut short by the process stopping still keeps what it recorded — the load
        that ends because the worker died is exactly the one somebody will want the video of.
        Idempotent on a session with nothing open: a second call after the file is registered
        returns None rather than writing a duplicate.
        """
        session_id = self._session_id
        if session_id is None:
            return None
        self._session_id = None

        writer, self._writer = self._writer, None
        if writer is not None:
            try:
                writer.release()
            except Exception as exc:  # noqa: BLE001
                self._fail(f"the video could not be closed cleanly: {exc}")

        if self._failed is not None or self._path is None or self._frames == 0:
            # Only note when recording was actually attempted for this load. A load that
            # opened and closed without a single frame reaching the writer is not worth a
            # note beyond the ones the coverage path already writes; a load that FAILED is.
            if self._failed is not None:
                self._note_unavailable(session_id, self._failed)
            return None
        if not self._path.is_file() or self._path.stat().st_size == 0:
            # The empty-file shape a missing codec leaves behind. A row pointing at it would
            # give the archive a video member that will not open.
            self._note_unavailable(session_id, "the session recording came out empty")
            return None
        return self._register(session_id)

    # ── Writing ────────────────────────────────────────────────────────────

    def _register(self, session_id: int) -> int | None:
        from datetime import UTC, datetime, timedelta

        assert self._path is not None
        now = datetime.now(UTC)
        try:
            with self._factory() as db:
                asset = MediaAsset(
                    kind=RECORDING_KIND,
                    path=str(self._path),
                    size_bytes=self._path.stat().st_size,
                    camera_id=self._camera_id,
                    session_id=session_id,
                    ts_start=now,
                    ts_end=now,
                    # FS-902/FS-904: a live recording expires on its retention, unlike an
                    # upload (which is exempt). NULL would mean "keep forever", which an
                    # Off-by-default privacy policy must not do by accident.
                    retention_until=now + timedelta(days=self._retention_days),
                    meta={
                        "frames": self._frames,
                        "fps": self._fps,
                        "codec": "mp4v",
                        "source": "LIVE",
                    },
                )
                db.add(asset)
                db.commit()
                db.refresh(asset)
                asset_id = int(asset.id)
        except Exception as exc:  # noqa: BLE001 - a lost row must not stop the worker
            log.warning("session_recording_row_failed", session_id=session_id, error=str(exc))
            return None
        log.info(
            "session_recording_written",
            session_id=session_id,
            camera_id=self._camera_id,
            asset_id=asset_id,
            frames=self._frames,
        )
        return asset_id

    def _release_writer(self) -> None:
        writer, self._writer = self._writer, None
        if writer is None:
            return
        try:
            writer.release()
        except Exception as exc:  # noqa: BLE001 - releasing a stray handle is best-effort
            log.debug("session_recording_release_failed", error=str(exc))

    def _fail(self, reason: str) -> None:
        if self._failed is None:
            self._failed = reason
            log.warning("session_recording_failed", camera_id=self._camera_id, reason=reason)

    def _note_unavailable(self, session_id: int, reason: str) -> None:
        """Say why a load that was being recorded has no video, rather than leaving it bare.

        Through `SqlSessionStore.append_note`, not a read-modify-write of `sessions.notes`:
        its append is a single SQL `||`, so this note and one the session manager writes
        while finalising the same load concatenate instead of one erasing the other — the
        same reason `LoadCoverage` writes through the store.
        """
        from datetime import UTC, datetime

        try:
            from app.services.session_store import SqlSessionStore
            from app.services.sessions import SessionNote

            SqlSessionStore(self._factory).append_note(
                session_id,
                SessionNote(
                    kind=NOTE_NO_SESSION_RECORDING,
                    message=(
                        "recording was on for this camera but no session video was produced: "
                        f"{reason}. The counts and the event list are unaffected."
                    ),
                    ts=datetime.now(UTC).timestamp(),
                ),
            )
        except Exception as exc:  # noqa: BLE001 - a lost note must not stop the worker
            log.warning("session_recording_note_failed", session_id=session_id, error=str(exc))


class SessionArchiver:
    """Builds a finished load's SAC-59 zip and stores it in MinIO, off the counting path.

    ## The gap this closes

    SAC-59 built the archive — `session_archive.archive_session` zips a load's video, its
    manifest and its event log and puts the bytes in MinIO — but nothing on the live path
    ever CALLED it except an operator POSTing `/api/sessions/{id}/archive`. The owner wants
    the VM's behaviour: a load finishes and its downloadable copy is simply *there*, without
    anyone pressing a button. This class is the automatic caller.

    ## Where it fires, and why that moment is race-free

    Not here — `FrameHandler.__call__` drives it, on the one frame where an assignment
    transition tells this worker a load has closed. The cross-process ordering is what makes
    that moment the correct one:

    1. the session manager finalises the load and **commits** it COMPLETED (`sessions._finalize`
       through the store), THEN
    2. publishes the assignment change on `session:assign`, THEN
    3. this worker polls that change and calls `SessionRecorder.session_closed()`, which writes
       `session.mp4` and registers its `MediaAsset` **synchronously** before returning.

    So by the time `FrameHandler` asks this class to archive the load, the row is COMPLETED and
    durable, and the video is on disk and registered. The zip `archive_session` builds therefore
    carries the final count and the whole recording — never a half-written file or a mid-load
    total. A load that closes because the truck left is archived within a frame of the video
    being finished.

    ## Never at the cost of the count

    The zip-and-upload is I/O-bound — it reads the video off disk, deflates the text members and
    PUTs several megabytes to MinIO — and the frame callback it is triggered from is the live
    counting loop. So the heavy work runs on a **daemon thread**, and `archive` returns the
    instant that thread is started; the counting loop never waits on a disk read or a network
    round-trip. The thread takes a fresh `Session` from the factory and uses the thread-safe
    object store, so it shares no mutable state with the pipeline. Every failure inside it is
    swallowed to a log line, exactly as the recorder and the FS-901 stills are: a MinIO outage
    delays a download, it never stalls or stops a camera. The object-store contract's own rule —
    *counting never waits on it* — is kept because nothing on the frame path blocks here.

    `store` may be `None`: an installation with no MinIO configured keeps counting and recording
    to local disk and simply has no automatic archive. That is not an error — the download
    endpoint answers the same "not configured" the POST does — so it is a silent no-op, not a
    warning per finished load.
    """

    def __init__(
        self,
        factory,  # noqa: ANN001
        store,  # noqa: ANN001 - ObjectStore | None; duck-typed so a fake store needs no import
        media_root: Path | str,
        *,
        compress_level: int = 6,
        compress_video: bool = False,
    ) -> None:
        self._factory = factory
        self._store = store
        self._media_root = media_root
        self._compress_level = compress_level
        self._compress_video = compress_video

    def archive(self, session_id: int) -> threading.Thread | None:
        """Kick off the archive of one finished load, returning at once.

        Returns the daemon thread it started (so a test can join it) or None when there is no
        object store to write to. Never raises: a failure to even start the thread must not be
        the thing that stops a camera counting.
        """
        if self._store is None:
            # No MinIO configured. Counting and local recording are unaffected; the download
            # endpoint's lazy fallback answers the same "not configured". No row, no warning.
            return None
        try:
            thread = threading.Thread(
                target=self._run,
                args=(int(session_id),),
                name=f"session-archive-{session_id}",
                # Daemon so a worker stopping never waits on an in-flight upload — a killed
                # archive is rebuilt on demand by the download endpoint, so the count and the
                # shutdown both come first.
                daemon=True,
            )
            thread.start()
        except Exception as exc:  # noqa: BLE001 - starting the archive must not stop counting
            log.warning("session_auto_archive_not_started", session_id=session_id, error=str(exc))
            return None
        return thread

    def _run(self, session_id: int) -> None:
        """The heavy step, on its own thread: build the zip and store it. Guarded whole."""
        from app.services.session_archive import archive_session

        try:
            with self._factory() as db:
                result = archive_session(
                    db,
                    session_id,
                    store=self._store,
                    media_root=self._media_root,
                    compress_level=self._compress_level,
                    compress_video=self._compress_video,
                )
            log.info(
                "session_auto_archived",
                session_id=session_id,
                key=result.key,
                size=result.size,
                videos=result.videos,
            )
        except Exception as exc:  # noqa: BLE001 - a lost archive must not stop the worker
            # Includes ArchiveError (MinIO down / a store that refused the put): the load's
            # counts are safe in PostgreSQL, `archive_session` has already noted the failure on
            # the row, and the download endpoint will try again on demand.
            log.warning("session_auto_archive_failed", session_id=session_id, error=str(exc))


def build_recorder(settings: Settings, factory, camera: Camera) -> SessionRecorder:  # noqa: ANN001
    """The full-session recorder for one camera — always built (owner override of BRD OQ-14).

    FS-902 shipped `recording_policy` (OFF | ON | ASK) and the recorder was gated on it: OFF, the
    default, built no recorder and produced no file. This deployment records EVERY loading
    session start-to-end "like the VM", so the owner has explicitly overridden OQ-14's Off default
    for this build — the policy column stays in the schema and the API still writes it, but the
    live worker no longer consults it when deciding whether to record. A camera whose policy reads
    OFF now still records.

    `recording_retention_days` is still honoured: it flows into the recorder, whose own fallback
    turns a NULL into the site's `DEFAULT_RECORDING_RETENTION_DAYS`, so a recording never becomes
    a keep-forever file by accident.

    A function rather than a line in `run()` for the SAC-75 reason the rest of the wiring is one:
    `run()` is a process entry point under `# pragma: no cover`, so a gate hidden inside it is a
    gate no in-process test can hold. Here, `test_session_recording.py` pins that a policy-OFF
    camera records.
    """
    return SessionRecorder(
        factory,
        settings.media_root,
        camera.id,
        fps=settings.pipeline.fps,
        retention_days=camera.recording_retention_days,
    )


def build_archiver(settings: Settings, factory) -> SessionArchiver:  # noqa: ANN001
    """The auto-archiver for this worker, with the object store resolved once (guarded).

    `build_object_store` raises when object storage is switched on but its credentials are unset;
    caught here and turned into a store of None, because a misconfigured archive must degrade to
    "no automatic archive" rather than crash a camera that is counting perfectly. The download
    endpoint reports the same misconfiguration to an operator who asks for a zip.
    """
    from app.services.object_store import ObjectStoreError, build_object_store

    try:
        store = build_object_store(settings)
    except ObjectStoreError as exc:
        log.warning("session_archive_store_unavailable", error=str(exc))
        store = None
    return SessionArchiver(
        factory,
        store,
        settings.media_root,
        compress_level=settings.object_store.compress_level,
        compress_video=settings.object_store.compress_video,
    )


class FrameHandler:
    """`CameraPipeline.on_frame` for a live worker: follow the assignment, then report.

    A class rather than the closure it replaces, and the reason is the whole of SAC-75's
    fifth acceptance criterion. Everything that happens at a session boundary happened
    inside a closure defined in `run()` — which is a process entry point carrying
    `# pragma: no cover`, so no in-process test could reach it. Three mechanisms lived in
    there untested: FS-404's adoption of sacks already on the bed, FS-901's first/final
    stills, and now the per-load coverage measurement. This project has already shipped
    one fix that could be **deleted from `run()` with the whole suite still green**
    (`5f0d204`: the SIGTERM handler). A writer wired up where nothing can see it is the
    same defect, so the wiring moved to somewhere a test can hold it.

    Order inside a transition is deliberate and is not alphabetical:

    1. the session id reaches the pipeline and the sink, because a commit arriving on the
       next frame must land on the right load;
    2. the coverage counters are re-based, because that must survive a failure in either
       of the steps below — a lost still must not cost the *next* load its measurement;
    3. FS-404 ghosts, before the new load's first count can be decided;
    4. the FS-901 stills, last of the four because they are cut from frames that are in
       memory now and will not be a moment later, and because they write files.
    """

    def __init__(  # noqa: PLR0913 - each argument is a distinct collaborator
        self,
        *,
        pipeline,  # noqa: ANN001
        gate,  # noqa: ANN001
        factory,  # noqa: ANN001
        camera_id: int,
        assignments,  # noqa: ANN001
        result,  # noqa: ANN001
        opening: int = NO_SESSION,
        reporter=None,  # noqa: ANN001
        images=None,  # noqa: ANN001
        recorder=None,  # noqa: ANN001
        archiver=None,  # noqa: ANN001
    ) -> None:
        self._pipeline = pipeline
        self._gate = gate
        self._factory = factory
        self._camera_id = camera_id
        self._assignments = assignments
        #: FS-902 full-session recorder. Always built now (owner override of BRD OQ-14, see
        #: `build_recorder`), so None only in tests. Driven on the SAME assignment transition as
        #: `images` below: a load opening starts a file and a load closing finishes it, because
        #: one pipeline serves every load and the recording has to be windowed to one of them.
        self._recorder = recorder
        #: SAC-59 auto-archiver, or None in tests. Triggered on the assignment transition that
        #: CLOSES a load — after the recorder has finished the video — so the finished load's zip
        #: is built and stored in MinIO with no operator action. It threads its own heavy work,
        #: so this stays off the counting path.
        self._archiver = archiver
        #: The live worker's own `PipelineResult` — the object the pipeline counts into.
        #: Held so `LoadCoverage` can read the counters mid-run: `CameraPipeline.run()`
        #: creates the result internally and only returns it at end of stream, which for a
        #: live camera is when the process is stopping. `run()` therefore drives
        #: `iter_frames` with this one instead.
        self._result = result
        self._reporter = reporter
        self._images = images
        #: Built here and not handed in, so that there is no wiring between the frame
        #: callback and the coverage writer for anybody to remove. A `LoadCoverage` passed
        #: as an argument is a `LoadCoverage` that a later edit can stop passing, and this
        #: project has already shipped a fix that could be disconnected from `run()` with
        #: the whole suite still green.
        self.coverage = LoadCoverage(
            factory,
            camera_id=camera_id,
            calibration=pipeline.calibration,
            # The pipeline and not the calibration, because "is this region a guess" needs
            # the detector's class map as well as the drawn shapes, and the pipeline is the
            # one object holding both. Read once here for the same reason `bed_traced` is:
            # neither input can change while the worker runs.
            provisional_region=bool(getattr(pipeline, "uses_provisional_region", False)),
        )
        #: The session already open for this area when the worker started, if any. Its
        #: baseline has to be taken before the first frame: `run()` adopts it directly
        #: rather than through an assignment, so the transition below never happens for it.
        #: The note it eventually gets then covers the frames THIS worker watched, which is
        #: the only span it can honestly report — the frames before the restart were
        #: counted by a process that is gone.
        self.coverage.follow(opening, result)

    def __call__(self, observation, image) -> None:  # noqa: ANN001
        assigned = self._assignments.poll()
        if assigned is None:
            # SAC-92. Pub/sub is the fast path; the database row is the truth. A missed
            # `session:assign` used to be permanent, and cost every count of that load.
            # Only consulted when pub/sub had nothing to say, so a live message always
            # wins over a periodic re-read and the query stays off the hot path.
            # MONOTONIC, not wall clock: a backward NTP step on a mill VM would push
            # `_next_reconcile` minutes into the future and switch the safety net off
            # for exactly as long as the step.
            assigned = self._assignments.reconcile(self._factory, time.monotonic())
        if assigned is not None:
            previous = self._pipeline.session_id
            self._pipeline.session_id = assigned
            if self._gate is not None:
                self._gate.session_id = assigned
            # SAC-75. The load that just closed gets its coverage note here, from the
            # frames counted since it opened. This is the only moment the worker knows a
            # load has ended: the lifecycle is decided in another process, and a load is
            # finalised there and then published to this one as an assignment change.
            self.coverage.follow(assigned, self._result)
            if assigned != NO_SESSION and assigned != previous:
                _adopt_preexisting(self._pipeline, self._factory, observation, assigned)
                # SAC-95, the second seeding point. The block in `run` seeds the load this
                # worker adopted at STARTUP; this one seeds every load it is handed after.
                # A worker that has been up through two loads still numbers from wherever
                # its counter reached, and the load it is now given may already carry
                # events written by a different process — a worker that crashed and was
                # replaced on this camera, or a catch-up replay. Seeding only at startup
                # would leave exactly that case colliding.
                _seed_track_ids(self._pipeline, self._factory, assigned, self._camera_id)
                # SAC-92 review follow-up. `run()` seeds the OVERLAY counters for the load
                # adopted at start-up, for a stated reason: without it a worker that joined
                # a load mid-life drew NET 0 over the video, "and that video is the evidence
                # an operator shows at the gate". A load recovered by `reconcile` is joined
                # mid-life by definition, so it needs the same seeding — and until this line
                # it did not get it, because the only other way to be handed a load
                # mid-flight was an assignment for a load that had just opened at zero.
                _seed_overlay_counters(self._pipeline, self._factory, assigned)
            if self._images is not None and assigned != previous:
                # The transition IS the trigger. A session that closes writes its
                # stills now, because the frames they are cut from are in memory and
                # will not be a moment later.
                if previous != NO_SESSION:
                    self._images.session_closed(observation.ts)
                if assigned != NO_SESSION:
                    self._images.session_opened(assigned, observation.ts)
            # FS-902. The recording is windowed to the load exactly as the stills are: the
            # closing load's file is finished before the opening load's is started, because
            # the worker can be moved straight from one truck to the next between two frames.
            if self._recorder is not None and assigned != previous:
                if previous != NO_SESSION:
                    self._recorder.session_closed(observation.ts)
                if assigned != NO_SESSION:
                    self._recorder.session_opened(assigned, observation.ts)
            # SAC-59 auto-archive. The load that just closed is finalised (the manager commits
            # COMPLETED before it publishes the assignment this frame polled) and its video is
            # written and registered (the `session_closed` above returns synchronously), so THIS
            # is the race-free moment to build and store its zip. `archive` threads the heavy
            # zip+upload and returns at once, so the counting loop never waits on MinIO. After
            # the recorder block on purpose: the archive must see the video the close just wrote.
            if self._archiver is not None and assigned != previous and previous != NO_SESSION:
                self._archiver.archive(previous)
            log.info("session_assigned", camera_id=self._camera_id, session_id=assigned)
        if self._images is not None:
            self._images.offer(observation.ts, image, observation.vehicles)
        # After `offer`: the recorder keeps every frame of the open load, where the stills
        # keep only the best few, so it must see the same frame the reporter is about to
        # publish. Guarded internally on whether a load is open, so a frame between trucks
        # is a cheap no-op here rather than a branch to remember.
        if self._recorder is not None:
            self._recorder.on_frame(observation, image)
        if self._reporter is not None:
            self._reporter.on_frame(observation, image)


#: What to add to a fault sentence that is already written for an operator.
#:
#: `NoModelAvailable` and `SettingsError` are prose: they name where they looked, what to run
#: and why they refused. Nothing needs adding to them except the one fact they cannot know —
#: that this camera has therefore stopped counting.
_STOPPED_COUNTING = "This camera has stopped counting until that is fixed."


def fault_sentence(exc: BaseException) -> str:
    """One sentence for the screen, from whatever stopped this worker.

    Three tiers, and the tiers are the point rather than tidiness:

    * **A fault whose own message is already written for an operator** is passed through with
      only "this camera has stopped counting" added. `NoModelAvailable` names the three places
      it looked and tells somebody to train or register a model; `SettingsError` names the
      config file and the key. Re-wording either would lose the part that can be acted on,
      which is the mistake this whole audit is about.
    * **A fault this module can recognise but whose message is machinery** gets a sentence of
      its own. A database error says `connection to server at "db" (172.18.0.2), port 5432
      failed`, which is true and is not what a mill reads; what they need is that the counting
      system's database is not answering and that nobody has to touch the camera.
    * **Anything else** names the fault type and the exact log line to search for. That is
      thin, and it is honest: an unrecognised fault has no sentence, and inventing one would
      be guessing at the fix. It still beats "Camera Offline", because it says the fault is
      not the camera and gives an on-call engineer the one string that finds the traceback.
    """
    from app.core.settings import SettingsError
    from app.vision.model_resolve import NoModelAvailable

    if isinstance(exc, NoModelAvailable | SettingsError):
        return f"{exc} {_STOPPED_COUNTING}"
    # Imported here rather than at module scope for the reason everything in
    # `build_pipeline` is: the supervisor imports this module to read `SERVICE` alone.
    from sqlalchemy.exc import SQLAlchemyError

    if isinstance(exc, SQLAlchemyError):
        return (
            "This camera is not being watched because the counting system's database is not "
            "answering. Nothing is wrong with the camera. The system needs restarting, or its "
            f"database does. ({type(exc).__name__}) {_STOPPED_COUNTING}"
        )
    return (
        "This camera stopped because of a fault in the counting system, not in the camera: "
        f"{type(exc).__name__}: {exc}. Search the system log for camera_worker_fault for the "
        f"full detail. {_STOPPED_COUNTING}"
    )


def _stop_on_sigterm() -> None:  # pragma: no cover - signal wiring, see run()
    """Make SIGTERM run this process's shutdown path instead of skipping it.

    Python's default action for SIGTERM is to end the process where it stands, so the
    `try/except/finally` in `run()` — the only place that writes `Camera.status = OFFLINE`
    and writes the FS-901 stills on the way out — never ran under it. Measured before the
    fix: SIGTERM to a live worker left the row on OK with no `camera_worker_stopped` line,
    and the dashboard kept the green dot until the heartbeat's own TTL expired
    (`BEAT_TTL_S`, 20 s).

    **Which stops actually deliver SIGTERM to this process**, because the first version of
    this docstring claimed more than is true. A worker is normally a `multiprocessing`
    child of `camera_supervisor`, and the supervisor is PID 1 in its own container
    (`docker-compose.yml`: `command: python -m app.vision.camera_supervisor`, no `init`),
    so `docker stop` and `compose down` signal the SUPERVISOR and not this process.
    Measured: a daemonic child whose parent is SIGTERMed receives nothing, is reparented
    to init, and runs on until the container teardown SIGKILLs it. What does arrive here
    is the supervisor's own `Process.terminate()` when a camera is removed — a SIGTERM,
    and the one stop the supervisor does not follow with an OFFLINE write of its own — and
    any SIGTERM sent to a worker started as its own process through the `__main__` block
    below.

    `KeyboardInterrupt` rather than a new exception type, and deliberately not an
    `Exception` subclass: the pipeline and its sinks catch `Exception` broadly so one bad
    frame cannot kill a camera, and a shutdown that those handlers can swallow is not a
    shutdown.

    **When it is raised.** A handler runs when the main thread next executes bytecode,
    which the first version of this comment called prompt "at a frame a second". It is,
    except inside a C call that has released the GIL — and one of those is exactly the
    case where somebody stops a worker. Measured on this host:

    * `time.sleep`, and the lock waits behind `_Drainer.take` and `_Drainer.stop`:
      0.3-2 ms. PEP 475 makes them interruptible, so the frame loop itself is prompt.
    * `open_capture` at `READ_TIMEOUT_S` against an address that drops packets — the
      worker's own reconnect path, on the main thread: **9.74 s**, which is the whole of
      Docker's default 10 s grace. One ONNX inference is the same effect at a scale that
      does not matter (275-470 ms on the deployment VM, see `config.yaml`).

    `cv2.VideoCapture.read()` on a dead stream is not one of those windows: it runs on
    `_Drainer`'s thread, where signals are never delivered, and that thread is a daemon so
    it cannot hold the process open either. What it can still do is delay the shutdown
    *after* the exception is raised — `_read_until_failure` joins the drainer for up to
    `_Drainer._join_timeout_s` (15 s, in practice the 10 s read timeout) as the exception
    unwinds. So stopping a worker whose camera is already dead can take longer than the
    grace it is given, and bounding that means bounding the open and the read, which is
    `stream.py`'s to fix rather than this module's.
    """

    def raise_stop(signum: int, _frame: object) -> None:
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, raise_stop)


def run(camera_id: int) -> None:  # pragma: no cover - the loop is a process entry point
    """Run one camera until the process is stopped.

    **Startup is inside the `try`, and the reporter is built before the pipeline**, because
    a stop arrives during startup as readily as during the frame loop. `build_pipeline`
    loads two ONNX models (~187 MB together) and opens a capture, so it is where a worker
    spends much of its first seconds — and a SIGTERM there used to raise
    `KeyboardInterrupt` straight out of this function past no `finally` at all: the row
    left on OK, no `camera_worker_stopped`, and a traceback the unfixed version did not
    even produce. Reproduced and then fixed in `tests/test_camera_worker_process.py`,
    which signals a real worker in each phase and asserts on the row and the log line.
    That file is the only thing that can test any of this: the body below is
    `# pragma: no cover` precisely because it is a process entry point, so the two
    in-process tests of the handler pass whether or not this function installs it.
    """
    configure_logging(f"{SERVICE}-{camera_id}")
    _stop_on_sigterm()
    #: What the shutdown path has to work with, filled in as startup produces it. A stop
    #: before the reporter exists can only log — there is no database connection yet —
    #: which is why the reporter is built as early as it can be rather than last.
    reporter: LiveReporter | None = None
    #: SAC-112. The smooth live view, if enabled. Named here so the `finally` can stop its
    #: publish thread on any exit path, exactly as `reporter`/`images` are.
    live_view: LiveView | None = None
    images: VehicleImageCapture | None = None
    #: FS-902 recorder, built below for EVERY camera now (owner override of BRD OQ-14 — record
    #: always, see `build_recorder`). In the shutdown-state block for the same reason `images`
    #: is: the `finally` must be able to close a load's file even when the worker is stopping
    #: mid-load — that is precisely the session whose video somebody will want.
    recorder: SessionRecorder | None = None
    try:
        settings = load_settings()
        factory = make_session_factory(make_engine(settings.database_url))
        with factory() as db:
            camera = db.get(Camera, camera_id)
            if camera is None:
                log.error("camera_missing", camera_id=camera_id)
                return
            db.expunge(camera)

        # Built here rather than after the pipeline so the OFFLINE write exists BEFORE the
        # longest phase of startup instead of after it. Its one dependency on the pipeline
        # — the CameraHealth the low-rate warning is written to — is attached below, once
        # there is a pipeline to take it from.
        reporter = LiveReporter(settings, factory, camera)
        # SAC-57: no media root, no clip knobs. An uncertainty is a sentence on a row
        # now, not twenty seconds of video, so AlertService has nothing to configure.
        alerts = AlertService(factory, make_redis(settings.redis_url))
        pipeline = build_pipeline(settings, factory, camera, session_id=NO_SESSION)
        # The low-rate warning has to reach the burned-in overlay, not only the camera
        # card, and the health it is written to belongs to the pipeline.
        reporter.watch(pipeline.health)
        # SAC-103: report which counting model actually loaded in THIS process, so the
        # operator sees the running model (and whether it is a degraded fallback) on
        # /api/health. Right after the detector is built (inside build_pipeline) and
        # guarded — never blocks the count.
        #
        # A camera running a per-camera SAC-61 override is deliberately NOT the deployment
        # default (the general model stays the default so a camera-tuned model runs only
        # where it was tuned), so it must not overwrite the single global model:loaded key
        # that /api/health reads as "the loaded counting model" — otherwise one overridden
        # camera would make health report the override instead of the deployment default.
        # The default workers publish it; an override worker stays silent and leaves the key to
        # them (health falls back to the configured name if only overrides exist).
        if not (camera.detect_model or "").strip():
            reporter.report_loaded_model(pipeline.detector)
        gate = pipeline.sink if isinstance(pipeline.sink, SessionGatedSink) else None
        assignments = AssignmentListener(make_redis(settings.redis_url), camera.area_id)
        # FS-901 stills are taken by the PRIMARY only. A secondary would write a second
        # pair of "first sighting" images for the same truck, and Session detail shows the
        # first match of each kind — so which camera's view an operator saw would depend
        # on insertion order.
        images = (
            VehicleImageCapture(factory, settings.media_root, camera.id)
            if camera.is_primary
            else None
        )
        # FS-902 full-session recording, now for EVERY camera. This deployment records every
        # loading session start-to-end "like the VM", so the owner has explicitly overridden
        # BRD OQ-14's Off default: `build_recorder` no longer consults `recording_policy` (the
        # column stays, and the API still writes it — the live worker just stops gating on it),
        # while `recording_retention_days` is still honoured. Not restricted to the primary the
        # way the stills are: a secondary records its own view, and two cameras each keeping
        # their own footage is exactly the multi-camera evidence the archive lists file by file —
        # the duplicate-still problem that makes the stills primary-only does not arise for whole
        # distinct videos.
        recorder = build_recorder(settings, factory, camera)
        # SAC-59 auto-archive. When a load finishes, its zip is built and stored in MinIO with no
        # operator action — the VM behaviour the owner asked for. The archiver resolves the object
        # store once (guarded: a misconfigured store degrades to "no automatic archive", never a
        # crash) and hands the heavy zip+upload to a daemon thread, so counting never waits on it.
        archiver = build_archiver(settings, factory)
        # Adopt whatever is already open BEFORE the first frame, so a restart mid-load
        # keeps counting instead of waiting for the next transition.
        opening = assignments.current(factory)
        pipeline.session_id = opening
        if gate is not None:
            gate.session_id = opening
        if images is not None and opening != NO_SESSION:
            # A restart mid-load has already missed the arrival window, so the first
            # sighting is genuinely gone. Opening the capture anyway is still right: the
            # final image is the one that shows the loaded truck, and that is still ahead.
            images.session_opened(opening, time.time())
        if recorder is not None and opening != NO_SESSION:
            # A restart mid-load records only the frames THIS worker sees — the ones before
            # the restart were written by a process that is gone. That is the honest span, the
            # same one `LoadCoverage` reports over.
            recorder.session_opened(opening, time.time())
        if opening != NO_SESSION:
            # Seed the burned-in NET from the durable counters. `opening_counters` exists
            # for exactly this and was unset, so a worker restarted mid-load drew NET 0
            # over the video until it happened to commit something — and that video is
            # the evidence an operator shows at the gate.
            # `seed_counters`, not `opening_counters = ...`: the field is read once in
            # __post_init__, so assigning it here changed nothing and the overlay kept
            # drawing NET 0. See CameraPipeline.seed_counters.
            pipeline.seed_counters(*_durable_counters(factory, opening))
            # SAC-95. A restarted worker's tracker starts numbering at 1 again, and
            # `count_events` is unique on (session, camera, track_id, type) — so without
            # this the first sack after a restart is suppressed as a duplicate of the first
            # sack before it, and the rest of the load with it. Measured: eight physical
            # sacks, four stored. Seeded past what is already durable for this load.
            _seed_track_ids(pipeline, factory, opening, camera_id)
            log.info(
                "adopted_open_session",
                camera_id=camera_id,
                session_id=opening,
                opening_counters=pipeline.opening_counters,
            )

        def on_uncertainty(code: str, track_id: int, detail: str, wall_ts: float) -> None:
            """Put an FS-601 counting uncertainty into the review queue (FS-604).

            This is the consumer that did not exist. The FSM decided these, the pipeline
            collected them into `result.alerts`, and nothing read the list — so six of the
            ten catalogue codes had no producer, the live path never wrote an alert row,
            and BRD metric M3 (flagged-error coverage) was zero by construction. A count
            the system itself judged doubtful reached the operator looking as sound as any
            other.

            Declined when no session is open: an uncertainty about a crossing that belongs
            to no load has nothing to attach to, and `alerts.session_id` is a foreign key.
            """
            session = pipeline.session_id
            if session == NO_SESSION:
                return
            message = UNCERTAINTY_MESSAGES.get(
                code, "The system was not confident about a crossing"
            )
            if detail:
                message = f"{message} — {detail}"
            try:
                alerts.raise_uncertainty(
                    code,
                    session_id=session,
                    camera_id=camera_id,
                    message=f"{message} (track {track_id})",
                )
            except Exception as exc:  # noqa: BLE001 - a flag failing must not stop counting
                log.error("uncertainty_alert_failed", code=code, session_id=session, error=str(exc))

        # SAC-75. This worker's own result, and the reason it exists rather than being
        # left to `pipeline.run()`: the region counters are ON the result, and a live
        # camera's `run()` only hands it back at end of stream — which is the moment the
        # process is stopping, long after every load it was meant to report on has closed.
        # Imported in-function for the reason everything in `build_pipeline` is:
        # `app.vision.pipeline` pulls in numpy, cv2 and the detector stack, and the
        # supervisor imports this module to read `SERVICE` alone.
        from app.vision.pipeline import PipelineResult

        result = PipelineResult(retain=pipeline.retain)
        pipeline.on_frame = FrameHandler(
            pipeline=pipeline,
            gate=gate,
            factory=factory,
            camera_id=camera_id,
            assignments=assignments,
            result=result,
            opening=opening,
            reporter=reporter,
            images=images,
            recorder=recorder,
            archiver=archiver,
        )
        pipeline.persist_last_frame_ts = reporter.persist_last_frame_ts
        pipeline.last_frame_ts_interval_s = LAST_FRAME_INTERVAL_S
        pipeline.on_alert = reporter.on_alert
        # Only the primary raises counting uncertainties. A secondary runs the same FSM
        # for failover warmth (FS-501), so leaving this wired on both would file two
        # alerts per ambiguous crossing and double the review queue.
        if camera.is_primary:
            pipeline.on_uncertainty = on_uncertainty

        # SAC-48. Now that the source exists, let it tell the reporter when it is waiting
        # for a publisher. This is the only path by which that state can reach the screen:
        # it is true exactly when no frames are arriving, so nothing driven by `on_frame`
        # can see it.
        source = pipeline.source
        if hasattr(source, "on_waiting"):
            source.on_waiting = reporter.set_waiting

        # SAC-112. Smooth live view. Publishes the browser's frame at mjpeg_fps from the raw
        # frames the drainer decodes at camera rate, redrawing the latest analysis's overlay
        # onto each, so the picture moves at camera rate while analysis runs slowly underneath.
        # Display-only — it never touches counting. Gated by config (an off switch that needs
        # no code change) and only wired when the source exposes the camera-rate raw-frame hook:
        # the live RtspSource does, a FileSource does not. Uploads are doubly safe — they run on
        # a separate worker that never reaches this wiring at all, and their output is a
        # downloaded file rather than this live relay.
        if settings.stream_out.smooth_live and hasattr(source, "on_raw_frame"):
            live_view = LiveView(
                publish=reporter.take_over_frame_publishing(),
                overlay_style=pipeline.overlay_style,
                mjpeg_fps=settings.stream_out.mjpeg_fps,
            )
            pipeline.on_overlay = live_view.update_overlay
            source.on_raw_frame = live_view.submit_raw
            live_view.start()

        log.info("camera_worker_started", camera_id=camera_id, primary=camera.is_primary)
        # Startup is over, so whatever stopped the last attempt is no longer the truth.
        # Cleared HERE rather than at the top of `run()`: clearing on entry would blank the
        # sentence a moment before the same fault reproduced it, and a camera that fails to
        # start in a restart loop would flicker between a real diagnosis and none.
        reporter.clear_fault()
        reporter.set_status("OK")
        # `iter_frames(result)`, not `run()`, so the counters the coverage notes are taken
        # from are on an object this function holds. Identical otherwise: `run()` is this
        # loop over a result it makes itself, and `uploads.py` drives it the same way.
        for _ in pipeline.iter_frames(result):
            pass
    except KeyboardInterrupt:
        # SIGTERM, or Ctrl-C in a terminal. Not a fault: it is somebody stopping this
        # camera, and the `finally` below is the whole point of catching it here. Caught
        # rather than left to propagate so the process also exits 0 — the supervisor logs
        # `camera_worker_died` with an exit code, and an ordinary stop is not a death.
        log.info("camera_worker_stopping", camera_id=camera_id)
    except Exception as exc:  # noqa: BLE001 - the fault has to reach a screen, then re-raise
        # **A crash must say why, in a sentence, somewhere an operator will look.** This
        # handler did not exist, and the consequence is `docs/failure-messages.md` §1.1: the
        # `finally` below wrote OFFLINE, the log wrote `camera_worker_stopped` — the same line
        # a deliberate stop writes — and the exception went to stderr as a traceback. So a
        # missing detector file, a database that is not answering and a cable pulled out of a
        # camera were one sentence on the dashboard, and it was the sentence about the cable.
        #
        # Re-raised, deliberately. The supervisor's restart-with-backoff is driven by the
        # child's exit code, and swallowing this would turn a permanent fault into a worker
        # that exits 0 forever while the supervisor treats each exit as a clean stop. The
        # process still dies; it now says why first.
        log.error(
            "camera_worker_failed",
            camera_id=camera_id,
            error=str(exc),
            error_type=type(exc).__name__,
            exc_info=True,
        )
        if reporter is not None:
            reporter.set_fault(fault_sentence(exc))
        else:
            # Nothing is reachable to write to: the failure happened before a reporter
            # existed, which means `load_settings` or the database connection was the thing
            # that failed. The log line above is the whole of what can be said, and saying so
            # here stops a reader assuming the screen got it.
            log.error(
                "camera_worker_fault_unreportable",
                camera_id=camera_id,
                fault=fault_sentence(exc),
            )
        raise
    finally:
        # SAC-112. Stop the live view's publish thread first, and best-effort: it is a
        # daemon so the process can exit without it, but a clean stop matters when failover
        # reuses this function to demote a worker rather than kill the process. Its own
        # errors must not cost the shutdown steps below.
        if live_view is not None:
            try:
                live_view.stop()
            except Exception as exc:  # noqa: BLE001 - a display thread is not a lost shutdown
                log.warning("live_view_stop_failed", camera_id=camera_id, error=str(exc))
        # A worker stopping mid-session still holds the best frames it saw. Writing
        # them is better than discarding them: a session that ends because the process
        # died is exactly the one somebody will want a picture of.
        #
        # Guarded, which it was not: this step writes files and rows of its own, and a
        # failure in it must not cost the status write below — the one part of a shutdown
        # anybody can see.
        if images is not None:
            try:
                images.session_closed()
            except Exception as exc:  # noqa: BLE001 - a lost still is not a lost shutdown
                log.warning("final_images_failed", camera_id=camera_id, error=str(exc))
        if recorder is not None:
            # Finish the file for a load cut short by the stop, for the same reason the
            # stills are written here: the load that ends because the worker died is the one
            # whose footage is most likely to be asked for. Guarded the same way.
            try:
                recorder.session_closed()
            except Exception as exc:  # noqa: BLE001 - a lost video is not a lost shutdown
                log.warning("final_recording_failed", camera_id=camera_id, error=str(exc))
        if reporter is not None:
            # The worker is stopping, so the camera is no longer being watched. Saying so
            # is the whole point: a stale OK is what this module exists to prevent.
            reporter.set_status("OFFLINE")
            # And it is no longer WAITING either — a stopped worker is not about to receive a
            # frame, so leaving the flag set would put "press start on the phone" on screen for
            # a camera nothing is reading.
            reporter.set_waiting(False)
        log.warning("camera_worker_stopped", camera_id=camera_id)


if __name__ == "__main__":  # pragma: no cover
    import sys

    run(int(sys.argv[1]))
