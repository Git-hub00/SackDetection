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

Progress is *frames read from the file ÷ the file's frame count* — both in the same unit,
which they were not: the numerator used to be the frames ANALYSED, and the sampler thins a
25 fps file to the pipeline's 12, so a finished upload of the product owner's own mill
video reported 48% and an ETA about twice the work left. When the container does not report
a frame count the progress stays `None` rather than being invented; FS-803 shows this to
somebody waiting on a 2 GB file, and a fabricated 80% that sits still for ten minutes is
worse than an honest "unknown".

**A finished analysis says whether it could be attempted.** A count of zero and a count
that had nowhere to happen are different answers and used to be reported in identical
words. `app/services/counting_region.py` decides which of the eight states a run ended in
and puts it on `sessions.notes`; `_region_note` below is the wiring.

**And a finished analysis says which of its counts it was not sure about.** The FSM's
uncertainties were computed on this path, carried on `PipelineResult.alerts` and dropped
when the run ended — six per clip on the product owner's own footage, against session
records reading `alert_count: 0`. An upload is what somebody runs to settle a disputed
live count, so this was the one surface where a wrong number came back with nothing
marking it. `app/services/upload_alerts.py` decides what that flag *is* when there is no
ring buffer to cut a clip from; `_flag_uncertainties` below is the wiring.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.models import CountEvent, MediaAsset, SessionRow, Upload
from app.services.annotated_output import AnnotatedWriter
from app.services.model_stamp import active_model_id
from app.services.upload_preview import UploadPreview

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
    """One progress reading, published to the browser and stored on the row.

    **`frames_done` is frames of the FILE, not frames analysed.** `total_frames` is the
    file's own frame count, and the two are divided, so they have to be the same thing.
    The numerator used to be the analysed count — a different quantity, smaller by the
    sampler's thinning — and a finished upload of a 25 fps file therefore reported 48%.
    See `UploadRunner._read_so_far`.
    """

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


@dataclass(frozen=True)
class AnalysisTally:
    """What one finished analysis got through, in the two units that are not the same.

    `analysed` is how many frames the detector actually looked at; `read` is how far
    through the file the decoder got. They differ by the sampler's thinning — 1,775
    against 3,699 on the mill video — and keeping them as one number is what made a
    completed upload report 48%. Returned as a pair so neither can be quietly used where
    the other belongs.
    """

    analysed: int
    read: int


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
        alerts: Any = None,  # noqa: ANN401 - an AlertService, or a double in the tests
    ) -> None:
        self._factory = session_factory
        self._make_pipeline = pipeline_factory
        self._publisher = publisher
        self._live = live_demand
        self._media_root = media_root
        self._progress_every = max(1, progress_every)
        # SAC-79. Built here rather than passed by every caller, because a runner
        # constructed without one would silently go back to discarding the FSM's
        # uncertainties — which is the fault, not a degraded mode of it. Injectable so a
        # test can watch the calls, and given the same publisher so an upload's flag
        # reaches the browser on the same channel a live one does.
        from app.services.alerts import AlertService

        self._alerts = alerts if alerts is not None else AlertService(session_factory, publisher)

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
                row.updated_at = moment
                # The abandoned run left a half-finished UPLOAD session behind. Left
                # alone it sits at PROCESSING with a partial count for ever, and the
                # re-analysis creates a SECOND session for the same file — two rows,
                # both looking like the answer, with nothing to say which. Marking the
                # first FAILED with a note is what makes the pair explainable.
                self._abandon_session(db, row)
                reclaimed.append(row.id)
            db.commit()
        for upload_id in reclaimed:
            log.warning("upload_reclaimed", upload_id=upload_id)
            self._publish(UploadProgress(upload_id, "QUEUED", 0, None))
        return reclaimed

    @staticmethod
    def _abandon_session(db: Session, upload: Upload) -> None:
        """Close out the session a dead worker left mid-analysis.

        Its counts are whatever the worker had reached when it died, which is not the
        answer to anything. FAILED plus a note is honest; PROCESSING for ever next to
        a second COMPLETED session for the same file is not.
        """
        if upload.session_id is None:
            return
        row = db.get(SessionRow, upload.session_id)
        if row is None or row.status in ("COMPLETED", "FAILED"):
            return
        row.status = "FAILED"
        row.ended_at = row.ended_at or datetime.now(UTC)
        row.notes = [
            *(row.notes or []),
            {
                "kind": "UPLOAD_ABANDONED",
                "message": (
                    "the worker analysing this file stopped responding, so this "
                    f"analysis is incomplete and its counts ({row.loaded_count} loaded, "
                    f"{row.removed_count} removed) are partial; the file was re-queued "
                    "and the complete result is in a later session"
                ),
                "at": datetime.now(UTC).isoformat(),
            },
        ]
        # The re-analysis makes its own session, so this row must not keep the claim
        # on the upload — otherwise the Uploads screen deep-links to the failed one.
        upload.session_id = None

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
            # Read inside the session that loaded the row: the pipeline is built
            # outside it, and touching a detached instance there would raise.
            camera_id = upload.camera_id

        source_path = self._source_path(upload_id)
        if source_path is None:
            self._fail(upload_id, "The uploaded file is no longer on disk.")
            return None

        session_id = self._open_session(upload_id, filename)
        try:
            tally = self._analyse(upload_id, session_id, source_path, total_frames, camera_id)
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
        # `read` and not `analysed`: this message carries the same fraction the row does,
        # and the row is 1.0. Publishing the analysed count here republished the 48% the
        # bar had been stuck on, one message after the row said the job was finished.
        self._publish(UploadProgress(upload_id, "COMPLETED", tally.read, total_frames))
        log.info(
            "upload_complete",
            upload_id=upload_id,
            session_id=session_id,
            frames=tally.analysed,
            frames_read=tally.read,
        )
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
                # OQ-19, and it matters more here than for a live session: an upload is
                # usually run to check a disputed live count, so which model produced
                # each of the two numbers is the first thing anyone will ask.
                model_version_id=active_model_id(db),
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
        self,
        upload_id: int,
        session_id: int,
        path: Path,
        total_frames: int | None,
        camera_id: int | None = None,
    ) -> AnalysisTally:
        from app.vision.pipeline import PipelineResult

        pipeline = self._make_pipeline(session_id=session_id, path=path, camera_id=camera_id)
        # retain=None: an offline run genuinely needs the whole sequence for FS-805's
        # event list, and it terminates, so the live worker's memory bound does not
        # apply.
        pipeline.retain = None
        result = PipelineResult(retain=None)

        # FS-806/FS-807: keep the annotated frames instead of discarding them. The
        # overlay is rendered either way; without this the operator gets numbers and
        # no way to see where the system and their tally disagree, which is the whole
        # reason a disputed load gets uploaded.
        annotated = (
            AnnotatedWriter(self._factory, self._media_root, session_id)
            if self._media_root is not None
            else None
        )
        # SAC-33: the same frames, mirrored into Redis so the browser can watch the
        # analysis happen. Without it an upload is a bar reading PROCESSING for
        # several minutes, which is indistinguishable from a stuck worker — and the
        # annotated video only becomes watchable when `finish()` closes the file.
        preview = UploadPreview(upload_id, self._publisher) if self._publisher is not None else None
        hooks = [hook for hook in (annotated, preview) if hook is not None]
        # `hasattr`: a pipeline with no frame hook cannot deliver frames, so there is
        # nothing to tee onto. Previously this block was reached only when a media
        # root was configured, which hid the case; adding the preview made it
        # reachable whenever a publisher exists, and a pipeline without the attribute
        # then failed the whole analysis with an AttributeError.
        if hooks and hasattr(pipeline, "on_frame"):
            existing = pipeline.on_frame

            def tee(observation: Any, image: Any) -> None:  # noqa: ANN401
                for hook in hooks:
                    hook.on_frame(observation, image)
                if existing is not None:
                    existing(observation, image)

            pipeline.on_frame = tee

        done = 0
        try:
            for _frame in pipeline.iter_frames(result):
                done += 1
                if done % self._progress_every == 0:
                    self._checkpoint(upload_id, self._read_so_far(pipeline, done), total_frames)
            # And once more at the end, because a run almost never stops on a checkpoint
            # boundary: without this the bar's last reading is wherever the final whole
            # batch fell, which on a short file is a long way from finished.
            self._checkpoint(upload_id, self._read_so_far(pipeline, done), total_frames)
        finally:
            # In `finally` so a cancelled or failed run still keeps what it rendered:
            # the frames up to the stop are exactly what an operator wants to look at
            # when asking why it stopped.
            if annotated is not None:
                annotated.finish()
            if preview is not None:
                # Drop the live key here, not on success only: a cancelled run must
                # not leave its last frame sitting there looking like work still
                # in progress.
                preview.close()

        added: list[dict[str, Any]] = [
            # FsmNote carries (kind, track_id, ts), not prose. The message is
            # composed here so the session record explains itself to a reader —
            # "GHOST_EXIT" alone tells an operator nothing about why a count is
            # lower than they expected.
            {
                "kind": note.kind,
                "message": (
                    f"{note.kind.replace('_', ' ').lower()} on track "
                    f"{note.track_id} at {note.ts:.1f}s into the video"
                ),
                "at": None,
            }
            for note in result.notes
        ]
        # SAC-79. The FSM's uncertainties, which this path computed and threw away.
        #
        # Read off `result.alerts` rather than through `pipeline.on_uncertainty` — the
        # seam the live path uses — for one reason: the callback is handed `frame.ts`, the
        # WALL CLOCK, because a live consumer indexes a ring buffer by the real world.
        # There is no wall-clock moment in a replay anybody can go and look at, and the
        # position in the FILE is the only locator an upload has. That number is on
        # `FsmAlert.ts` and nowhere in the callback's arguments. `retain=None` above is
        # what makes reading the list safe here: nothing has been trimmed off it.
        flagged = self._flag_uncertainties(session_id, result)
        if flagged is not None:
            added.append(flagged)
        # Whether this count could be attempted at all, and it goes FIRST: it is the
        # sentence that decides whether the number above it means anything, so a reader
        # scanning the record must not have to get past a list of per-track notes to
        # reach it.
        # SAC-130. Whether the counting LINE is where the count needs it — inserted BEFORE
        # the region note below so the region note still ends up first: "could this have
        # been counted at all" is a wider question than "is this the right line".
        for note in reversed(self._line_notes(pipeline, session_id)):
            added.insert(0, note)
        region = self._region_note(pipeline, result, camera_id)
        if region is not None:
            added.insert(0, region)
        if added:
            with self._factory() as db:
                row = db.get(SessionRow, session_id)
                if row is not None:
                    row.notes = [*(row.notes or []), *added]
                    db.commit()
        return AnalysisTally(analysed=done, read=self._read_so_far(pipeline, done))

    def _flag_uncertainties(self, session_id: int, result: Any) -> dict[str, Any] | None:  # noqa: ANN401
        """Write this run's FSM uncertainties down, and return the note that says so.

        SAC-79, and the split is the decision the ticket asked for. The row is the durable
        machine record — same catalogue code as a live flag, same review queue, and it is
        what makes `alert_count` stop reading 0. The note is what a person opening the load
        sees, because the rows are not rendered on that page and a record nobody reads is
        the fault this closes, one layer out.

        **No uncertainty, no row and no note.** An upload the FSM was confident about all
        the way through gains nothing from this: a mark on every completed analysis is a
        mark that means nothing, and then the one that matters is invisible again for a new
        reason.

        A failed row must not fail the analysis — same rule as the live path. The count is
        the answer somebody is waiting for; losing it to a flag write would be a worse
        outcome than the flag that could not be written.
        """
        from app.services.upload_alerts import NO_CLIP_EVIDENCE, alert_message, flagged_note

        events = list(getattr(result, "alerts", None) or [])
        for event in events:
            try:
                self._alerts.raise_uncertainty(
                    event.code,
                    session_id=session_id,
                    # NULL, like every other upload write: no camera produced these
                    # frames, and 0 is a foreign key to a real camera row.
                    camera_id=None,
                    message=alert_message(event),
                    # The reason there is no clip HERE, plus where in the file to look.
                    # Merged over `AlertService.NO_EVIDENCE`, so a row can never come out
                    # of this with no evidence statement on it at all.
                    extra={**NO_CLIP_EVIDENCE, "video_ts": round(float(event.ts), 3)},
                )
            except Exception as exc:  # noqa: BLE001 - a flag failing must not lose the count
                log.error(
                    "upload_uncertainty_alert_failed",
                    session_id=session_id,
                    code=getattr(event, "code", None),
                    error=str(exc),
                )
        return flagged_note(events)

    @staticmethod
    def _read_so_far(pipeline: Any, analysed: int) -> int:  # noqa: ANN401
        """How much of the FILE has been read — the numerator `total_frames` belongs to.

        The two numbers are in different units and only one of them belongs over the
        file's frame count. The sampler analyses at `pipeline.fps`, so on the product
        owner's 25 fps mill video it emitted 1,775 of 3,699 frames: dividing the analysed
        count by the file's gave **48% on a job that had read the file to the end**, and
        `_with_eta` — which derives the estimate from that same fraction — then promised
        about twice the wall-clock actually left. A bar that stops at 48% on a finished
        job is the same fault as a count of zero with no reason beside it, smaller.

        Falls back to the analysed count when the source does not report a decode
        position, which is the pre-existing behaviour and still the best available answer:
        a source that emits every frame it reads makes the two identical.
        """
        source = getattr(pipeline, "source", None)
        read = getattr(source, "frames_decoded", None)
        return int(read) if isinstance(read, int) and read >= analysed else analysed

    def _line_notes(self, pipeline: Any, session_id: int) -> list[dict[str, str]]:  # noqa: ANN401
        """Say whether this camera's counting LINE is where the count needs it (SAC-130).

        Measured on the owner's own clip: eight carries carried on, and the figure this
        camera reports is **-1** — because the loaded side was marked on the ramp instead of
        the truck bed, and because the line sits at the height sacks ride at so carries cross
        it and cross straight back. Neither showed up anywhere. See
        `app/services/line_placement.py` for both measurements and both thresholds.

        **Only for a camera that actually counts on a line.** Read off the calibration the
        analysis RAN WITH, for the same reason `_region_note` reads `bed_traced` there: the
        camera row can be edited mid-analysis, and a note derived from a line drawn after
        this run started would describe a different run. A zone-counted camera returns
        nothing — its LOAD/REMOVE pattern means something else entirely, and a sentence
        naming a line it has no line for would be worse than silence.

        **Media time, from `extra.video_ts`, never the `ts` column.** The column is the
        system clock (DR-104) and an upload analysed faster than real time has its
        wall-clock gaps compressed by that factor, which would make every crossing on
        every upload look instantaneous and fire `LINE_ALONG_PATH` on all of them. A row
        with no media time is passed through with `ts=None` rather than dropped: it still
        counts toward direction, which needs no clock.

        **A failed read returns no note, and that is NOT SAC-92 one layer over.** SAC-92 was
        raised because a failed query was collapsed into an affirmative fact — "nothing is
        open" — which was then acted on. Here the channel's default state is already "no
        note", `counting_region` establishes as doctrine that a clean load must produce
        nothing, and so an unreadable `count_events` degrades to exactly the output a clean
        load produces without asserting anything. Nothing positive is fabricated. Losing the
        count itself to a note that could not be composed would be strictly worse, which is
        the argument `_flag_uncertainties` makes for the same shape.
        """
        from app.services.line_placement import Crossing, messages, report

        calibration = getattr(pipeline, "calibration", None)
        if getattr(calibration, "counting_line", None) is None:
            return []
        try:
            with self._factory() as db:
                session = db.get(SessionRow, session_id)
                # `is False`, not `not …`: a row that cannot be read leaves this None, and
                # None must not become "the truck was empty" — that is the value that buys
                # the direction verdict, and buying it with an unknown is SAC-92's mistake.
                arrived_empty = getattr(session, "preexisting_sacks", None) is False
                rows = db.execute(
                    select(CountEvent.type, CountEvent.track_id, CountEvent.extra).where(
                        CountEvent.session_id == session_id,
                        CountEvent.type.in_(("LOAD", "REMOVE")),
                    )
                ).all()
        except SQLAlchemyError:
            log.warning("line_placement_unreadable", session_id=session_id)
            return []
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
        return [
            # A real ISO timestamp, exactly as `counting_region.note()` writes — the module
            # this one is modelled on — and not the `None` an earlier version used. Every
            # other writer in `services/` puts a timestamp here; `_analyse`'s per-track notes
            # are the lone exception and copying them made these the second. `Caveats.tsx`
            # keys each rendered note on `note.at`, the archive JSON carries it, and the
            # frontend type is `at?: string`, so a null was a payload the type does not
            # describe. The moment is the moment the verdict was composed, which is what
            # `counting_region` means by it too.
            {"kind": fault, "message": said, "at": datetime.now(UTC).isoformat()}
            for fault, said in zip(placement.faults, messages(placement), strict=True)
        ]

    @staticmethod
    def _region_note(pipeline: Any, result: Any, camera_id: int | None) -> dict[str, str] | None:  # noqa: ANN401
        """Say whether there was ever anywhere to count sacks onto (`counting_region`).

        A zero this run could not have avoided must not read like a zero it measured.
        See `app/services/counting_region.py` for the eight states and why silence is
        right for one of them.

        `bed_traced` is read off the calibration the analysis ACTUALLY RAN WITH rather
        than from the camera row a second time. The row can be edited while a long
        analysis is in flight, and a note that named the fix from a bed traced after this
        run started would be describing a different run. `getattr` because the pipeline
        here is a caller-supplied object: the ones that carry no calibration also carry
        no traced bed, which is the same answer.
        """
        from app.services.counting_region import RegionReport
        from app.vision.calibration_store import MIN_ZONE_POINTS

        calibration = getattr(pipeline, "calibration", None)
        return RegionReport(
            frames_analysed=int(getattr(result, "frames_processed", 0) or 0),
            frames_with_region=int(getattr(result, "frames_with_region", 0) or 0),
            frames_with_sacks=int(getattr(result, "frames_with_sacks", 0) or 0),
            # SAC-76. The third counter, wired the same defensive way as its two
            # neighbours: a caller-supplied result object that does not carry it reports
            # nothing thrown away, which is the same answer as a zone that threw nothing
            # away and leaves case 2's silence exactly where it was.
            frames_with_sacks_thrown_away=int(
                getattr(result, "frames_with_sacks_outside_zone", 0) or 0
            ),
            # SAC-78. The fourth counter, wired the same defensive way. A result object
            # that does not carry it reports no truck thrown away, which is the same answer
            # as a watched part that shut none out — so case 1 keeps that run, which is
            # where it was before this ticket.
            frames_with_truck_thrown_away=int(
                getattr(result, "frames_with_vehicle_outside_zone", 0) or 0
            ),
            bed_traced=bool(getattr(calibration, "uses_fixed_bed", False)),
            # SAC-80 round 5. Off the SAME calibration as the line above and for the same
            # reason. False for a caller-supplied stub with no calibration, which is the
            # honest answer — nothing drawn — and leaves that run's note exactly where it was.
            watched_traced=len(getattr(calibration, "loading_zone", None) or []) >= MIN_ZONE_POINTS,
            camera_named=camera_id is not None,
            # Read off the PIPELINE and not the calibration, because the mode is a fact
            # about the pair: no traced bed AND a detector with no `vehicle` class. The
            # pipeline is the only object holding both, and it settles the question once
            # for the whole run so that this can be read once at the end of it.
            # `getattr` for the same reason as its neighbours: a caller-supplied stub that
            # does not answer counts against a region it derived some other way, which is
            # what every such object did before this mode existed.
            region_provisional=bool(getattr(pipeline, "uses_provisional_region", False)),
            # SAC-157. Off the SAME `calibration` local as `bed_traced` above and for the
            # same reason — a line drawn mid-run must not change what is said about the run.
            #
            # It read `getattr(getattr(pipeline, "calibration", None), ...)` while that local
            # was in scope three lines up: a second way of asking one question, which is the
            # shape this file corrects elsewhere. Fixed in round 4, then destroyed by a
            # mutation-test restore from a `.bak` predating the fix, and re-applied in
            # round 5 — which is the argument for committing before mutating, not after.
            counts_on_a_line=bool(getattr(calibration, "counts_on_a_line", False)),
            # SAC-80. Off the CALIBRATION for the same reason `bed_traced` above is: the
            # camera row can be edited while a long analysis is in flight, and a coverage
            # figure taken from a bed retraced after this run started would describe a
            # different run. `getattr` for the same reason as its neighbours — a
            # caller-supplied stub that carries no calibration reports None, which is
            # "unanswerable" and leaves every such run exactly where it was.
            bed_covers_watched=getattr(calibration, "bed_covers_watched_share", None),
        ).note()

    #: The statuses a checkpoint is allowed to move between. Anything else — CANCELLED
    #: above all — is a decision made elsewhere that this worker must not overwrite.
    RUNNING = ("QUEUED", "PROCESSING", "PREEMPTED")

    def _checkpoint(self, upload_id: int, frames_read: int, total_frames: int | None) -> None:
        """Persist progress, honour cancellation, and yield to live work.

        `frames_read`, not `done`: the number here is divided by the FILE's frame count, so
        it has to be in the file's units. It was called `done` and given the count of
        frames ANALYSED, which is a different quantity — see `_read_so_far`. The name is
        the guard rail: the two numbers are both integers a few hundred apart and nothing
        else would catch putting the wrong one here again.

        Cancellation is read from the database rather than a flag in memory: the
        operator clicks Cancel in the API process, not this one.

        The write is **one conditional UPDATE**, and that is the whole point. The
        previous version read the row, then called `self._live.busy()` — a round trip
        that can take milliseconds — then tested the status it had read *before* that
        round trip. A cancel committing inside that window left the in-session
        attribute stale, so the guard passed, PROCESSING was written back over
        CANCELLED, and an upload the API had already answered 200 CANCELLED ran to
        COMPLETED. Putting the status test in the WHERE clause means the database
        decides, at write time, with no window to lose the race in.

        `updated_at` is set explicitly rather than left to the column's `onupdate`,
        which only fires when some *other* attribute changed. On the documented
        unknown-frame-count path `fraction` is None and nothing else moves, so the
        timestamp froze — and `reclaim_stale` then handed a perfectly healthy upload
        to a second worker fifteen minutes in.
        """
        # Outside the transaction on purpose: it is an external read, and holding a
        # row across it is what created the race in the first place.
        yielding = bool(self._live and self._live.busy())
        next_status = "PREEMPTED" if yielding else "PROCESSING"

        with self._factory() as db:
            total = total_frames
            if total is None:
                total = db.execute(
                    select(Upload.total_frames).where(Upload.id == upload_id)
                ).scalar_one_or_none()
            fraction = UploadProgress(upload_id, next_status, frames_read, total).fraction
            values: dict[str, object] = {
                "status": next_status,
                "updated_at": func.now(),
            }
            if fraction is not None:
                values["progress"] = fraction
            # `rowcount` is what makes this a race-free test-and-set: zero rows updated
            # means the WHERE no longer matched, i.e. somebody cancelled.
            claimed: int = db.execute(
                update(Upload)
                .where(Upload.id == upload_id, Upload.status.in_(self.RUNNING))
                .values(**values)
            ).rowcount  # type: ignore[attr-defined]
            db.commit()
            if claimed == 0:
                # Either cancelled or gone. Both end this run; the message says which,
                # because "cancelled" and "the row vanished" call for different
                # follow-up from whoever reads the log.
                status = db.execute(
                    select(Upload.status).where(Upload.id == upload_id)
                ).scalar_one_or_none()
                if status is None:
                    raise CancelledUpload("the upload row disappeared")
                raise CancelledUpload(f"stopped by {status.lower()}")
        # Every checkpoint publishes, and there is no `force` flag any more. The condition
        # was `force or yielding or done % self._progress_every == 0`, and `_analyse` only
        # ever calls this ON that boundary or as the final write — so the gate was always
        # open and the flag never decided anything. Now that the argument is a position in
        # the FILE rather than the analysed count, that modulo would have become an
        # accident of arithmetic deciding whether the browser hears about a checkpoint.
        self._publish(UploadProgress(upload_id, next_status, frames_read, total_frames))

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
