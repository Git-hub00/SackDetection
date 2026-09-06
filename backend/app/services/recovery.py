"""Restart recovery, gaps and NVR catch-up — FS-1101, FS-1102, FS-1103.

The governing rule is BR-19: **the system never assumes zero movement in a gap.**
Everything here follows from that. A window nobody watched is recorded as
unverified and shown as unverified, and the count for that session is presented as
possibly incomplete — for as long as the record exists. Silently resuming with the
counters intact would produce a number that looks as trustworthy as any other and
is quietly missing however many sacks moved while the process was dead.

Recovery on start-up, in order:

1. Reload every non-COMPLETED session.
2. **Recompute counters from the event log** (FS-1101). The events are the source
   of truth; the counter columns are a cache. If a crash landed between the insert
   and the counter update, the cache is the thing that is wrong, so it is rebuilt
   rather than trusted.
3. Work out per-camera downtime from `last_frame_ts:<camera_id>` and open a gap for
   each window.
4. Record a restart marker with the downtime start and the recovery time.
5. **Reconcile the count-write alert rows against the same event log** (SAC-94). A sack
   whose write failed, was retried and landed can be left with its alert row still
   saying it is lost — the stamp that clears it is a best-effort second transaction that
   a dying worker or a flapping database can skip — and `GET /api/alerts`, which is the
   FS-604 unreviewed set, serves that row's ``message`` and ``extra`` as stored. The rows
   whose sack is in `count_events` are stamped here, in a transaction of their own after
   the counters are committed, so bookkeeping can never be the reason a counter rebuild
   did not happen. See `events.reconcile_count_write_alerts`.

Then, per gap: ask the NVR for the footage. Got it → process through the standard
pipeline tagged `source=catchup`, commit only events *inside the window*, and mark
the gap RECOVERED. No footage → mark it UNVERIFIED, raise MISSING_VIDEO, and leave
the red mark on the session.

The "only inside the window" clamp is load-bearing. An NVR asked for 10 minutes
routinely returns 12, and the FS-304 dedup constraint does not help here: those
extra frames produce genuinely new track ids, so without the clamp catch-up would
double-count every sack in the overlap.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Camera, Gap, SessionRow, SystemState
from app.services.events import (
    EventDraft,
    reconcile_count_write_alerts,
    restore_counters_from_events,
)

log = structlog.get_logger("recovery")

LAST_FRAME_KEY = "last_frame_ts:{camera_id}"
#: SAC-48. Whether this camera's stream server answers while nothing publishes to it.
#: Beside LAST_FRAME_KEY because it is the same kind of thing — transient per-camera
#: operational state the worker writes and the API reads — and one place for these keys
#: means a reader can find them all.
WAITING_KEY = "waiting_for_publisher:{camera_id}"
#: Why this camera's worker stopped, when it stopped because something was wrong.
#:
#: The third key of the same kind, and it exists because everything that stops a worker used
#: to reach the operator as one sentence: "Camera Offline — Sack Count May Be Incomplete". A
#: missing detector file, a database the worker cannot reach, a detector that dies mid-run and
#: a cable pulled out of a camera all produced that, and only one of them is about the camera.
#: The operator was sent to the cable every time. See `docs/failure-messages.md` §1.1.
#:
#: The value is `{"fault": <sentence>, "at": <iso8601>}`, or absent — never a blank sentence,
#: because an empty banner is a message that failed to load.
WORKER_FAULT_KEY = "worker_fault:{camera_id}"
RESTART_MARKER_KEY = "restart_marker"

#: Downtime shorter than this is not a gap. A worker restart during a deploy takes
#: a second or two, and flagging every one as "Unverified / Missing Video" would
#: train operators to ignore the mark that matters.
MIN_GAP_S = 5.0
#: A gap longer than this is almost certainly a system that was off overnight
#: rather than a crash mid-load. Still recorded — just not chased through the NVR,
#: which would ask for hours of footage and stall the queue.
MAX_CATCHUP_S = 4 * 60 * 60

#: `gaps.status` vocabulary. RECOVERED is the ONLY value that means "somebody has
#: since watched this window".
GAP_PENDING = "PENDING"
GAP_RECOVERED = "RECOVERED"
GAP_UNVERIFIED = "UNVERIFIED"

#: Every status that is not RECOVERED, and therefore carries the red mark.
#:
#: This set exists because splitting "nobody has watched it" across two values broke
#: the feature outright. `recover_on_start` wrote PENDING; only `catch_up_gap` ever
#: wrote UNVERIFIED; and `catch_up_gap` lives in the `catchup` compose profile, which
#: is opt-in and off in the shipped stack. Every reader asked `status == "UNVERIFIED"`,
#: so on a default install *no* gap ever satisfied it: no red flag in History, no
#: MISSING_VIDEO in the FS-604 review queue, and `gap_total_seconds` returning 0.0 —
#: while Session detail displayed the very same gap as an interruption. BR-19 says
#: never assume zero movement in a gap, and "we have not looked yet" is not a
#: verification, so PENDING belongs here with UNVERIFIED.
NOT_VERIFIED = (GAP_PENDING, GAP_UNVERIFIED)


@dataclass
class RecoveryReport:
    sessions_reloaded: int = 0
    counters_corrected: int = 0
    gaps_opened: int = 0
    downtime_start: datetime | None = None
    recovered_at: datetime | None = None
    #: (camera_id, seconds) per gap, for the log line an operator reads later.
    gap_windows: list[tuple[int, float]] = field(default_factory=list)
    #: SAC-94. Count-write alert rows stamped resolved because their sack is in the event
    #: log — and COMMITTED: assigned only once the sweep's own transaction has committed, so
    #: it can never count a stamp that rolled back. Zero on a healthy start; zero also when
    #: the sweep failed, whether the read was refused or the commit of its stamps was, which
    #: is logged (`count_write_alerts_unreconciled`) and is not a claim that nothing needed
    #: stamping.
    alerts_reconciled: int = 0


@dataclass
class CatchupReport:
    gap_id: int
    status: str  # RECOVERED | UNVERIFIED
    events_committed: int = 0
    events_outside_window: int = 0
    reason: str | None = None


class FootageSource(Protocol):
    """An NVR or archive that can produce footage for a window (TDD §11).

    Returning None means "no footage for that window", which is a normal answer —
    an NVR with a shorter retention than the outage, or no NVR configured at all.
    It must lead to UNVERIFIED, never to a silent resume.
    """

    def fetch(self, camera_id: int, start: datetime, end: datetime) -> str | None: ...


class CatchupAnalyser(Protocol):
    """Runs the standard pipeline over recovered footage.

    Returns drafts rather than committing, so this module can enforce the window
    clamp in one place instead of trusting each analyser to do it.
    """

    def analyse(
        self, camera_id: int, session_id: int, path: str, start: datetime, end: datetime
    ) -> list[EventDraft]: ...


# ── Start-up recovery ──────────────────────────────────────────────────────


def recover_on_start(
    session_factory: sessionmaker[Session],
    *,
    now: datetime | None = None,
    min_gap_s: float = MIN_GAP_S,
    catchup_available: bool = False,
    alert_service=None,  # noqa: ANN001
) -> RecoveryReport:
    """FS-1101. Rebuild counters from events and open a gap per camera downtime.

    `catchup_available` decides the status a new gap is born with, and it defaults to
    False because that is the shipped truth: no NVR adapter exists in this build and
    the catch-up worker sits behind an opt-in compose profile. A gap nothing will ever
    look at must be UNVERIFIED and must raise MISSING_VIDEO *now* — leaving it PENDING
    in the hope of a worker that is not running is how the whole FS-1103 chain came to
    be dead on a default install. Pass True only when something will actually process
    the queue; then the gap starts PENDING and `catch_up_gap` resolves it.
    """
    moment = now or datetime.now(UTC)
    report = RecoveryReport(recovered_at=moment)

    with session_factory() as db:
        open_sessions = (
            db.execute(select(SessionRow).where(SessionRow.status.not_in(("COMPLETED", "FAILED"))))
            .scalars()
            .all()
        )
        report.sessions_reloaded = len(open_sessions)

        for row in open_sessions:
            before = (row.loaded_count, row.removed_count)
            loaded, removed = restore_counters_from_events(db, row.id)
            if (loaded, removed) != before:
                # The counter columns are a cache of the event log. A crash between
                # the insert and the update leaves the cache wrong, and trusting it
                # would carry a wrong number forward forever.
                report.counters_corrected += 1
                log.warning(
                    "counters_rebuilt_from_events",
                    session_id=row.id,
                    stored=before,
                    from_events=(loaded, removed),
                )

        earliest: datetime | None = None
        #: (gap_id, camera_id, session_id, start, end) for gaps nothing will recover.
        #: Collected here and marked after the commit, so the alert service sees rows
        #: that exist.
        unrecoverable: list[tuple[int, int, int | None, datetime, datetime]] = []
        for camera in db.execute(select(Camera)).scalars().all():
            last_seen = _last_frame_ts(db, camera.id)
            if last_seen is None:
                continue
            downtime = (moment - last_seen).total_seconds()
            if downtime < min_gap_s:
                continue
            session_id = _open_session_for_area(db, camera.area_id)
            gap = Gap(
                camera_id=camera.id,
                session_id=session_id,
                started_at=last_seen,
                ended_at=moment,
                status=GAP_PENDING if catchup_available else GAP_UNVERIFIED,
            )
            db.add(gap)
            db.flush()
            report.gaps_opened += 1
            report.gap_windows.append((camera.id, downtime))
            if not catchup_available:
                # Nothing is going to fetch this footage, so the verdict is already
                # known and FS-1103's mark, note and queue entry are owed immediately.
                unrecoverable.append((gap.id, camera.id, session_id, last_seen, moment))
            earliest = last_seen if earliest is None else min(earliest, last_seen)
            log.warning(
                "gap_opened",
                camera_id=camera.id,
                session_id=session_id,
                status=gap.status,
                downtime_s=round(downtime, 1),
            )

        report.downtime_start = earliest
        _write_marker(db, report)
        db.commit()

    # SAC-94. The alert rows are re-derived from the same event log the counters were, in
    # a transaction of their own: all of the sweep's stamps land or none do, and a failure
    # here cannot undo the counter rebuild above, which is what the operator's total rests
    # on. A sweep that fails stamps nothing — the absence of an answer is not an answer
    # (SAC-92) — and is logged rather than raised, because a service must not fail to
    # start over bookkeeping about rows the load's own page already reads correctly.
    #
    # The order below is the whole of that last sentence's honesty. The failure this ticket
    # is premised on is a database that takes the count insert and refuses the alert UPDATE
    # moments later, so the refused COMMIT is as reachable here as the refused read — and
    # `reconcile_count_write_alerts` returns what it DECIDED to stamp, which only this commit
    # makes true. Reporting or logging that number before the commit would have the startup
    # line claim rows reconciled that had just rolled back. So: commit, then report, then
    # log — the order `EventCommitter._resolve_system_alert` writes in at the other end.
    try:
        with session_factory() as db:
            stamped = reconcile_count_write_alerts(db)
            db.commit()
            report.alerts_reconciled = stamped
            if stamped:
                log.info("count_write_alerts_reconciled", rows=stamped)
    except Exception as exc:  # noqa: BLE001 - see above; the count is durable either way
        log.warning("count_write_alerts_unreconciled", error=str(exc))

    # After the commit, so the note and the alert attach to rows that exist.
    for gap_id, camera_id, session_id, start, end in unrecoverable:
        _mark_unverified(
            session_factory,
            gap_id,
            camera_id,
            session_id,
            start,
            end,
            alert_service,
            reason="no recorded-footage source is configured for this camera",
        )

    log.info(
        "recovery_complete",
        sessions=report.sessions_reloaded,
        counters_corrected=report.counters_corrected,
        gaps=report.gaps_opened,
        unverified=len(unrecoverable),
        alerts_reconciled=report.alerts_reconciled,
    )
    return report


def _last_frame_ts(db: Session, camera_id: int) -> datetime | None:
    row = db.get(SystemState, LAST_FRAME_KEY.format(camera_id=camera_id))
    if row is None or not isinstance(row.value, dict):
        return None
    raw = row.value.get("ts")
    if raw is None:
        return None
    try:
        # Stored as an epoch float by the pipeline's persist_last_frame_ts hook.
        return datetime.fromtimestamp(float(raw), UTC)
    except (TypeError, ValueError, OSError):
        log.warning("last_frame_ts_unreadable", camera_id=camera_id, value=raw)
        return None


def _open_session_for_area(db: Session, area_id: int | None) -> int | None:
    if area_id is None:
        return None
    row = (
        db.execute(
            select(SessionRow).where(
                SessionRow.area_id == area_id,
                SessionRow.status.in_(("ACTIVE", "DEPARTING")),
            )
        )
        .scalars()
        .first()
    )
    return row.id if row else None


def _write_marker(db: Session, report: RecoveryReport) -> None:
    payload = {
        "downtime_start": report.downtime_start.isoformat() if report.downtime_start else None,
        "recovered_at": report.recovered_at.isoformat() if report.recovered_at else None,
        "sessions_reloaded": report.sessions_reloaded,
        "counters_corrected": report.counters_corrected,
        "gaps_opened": report.gaps_opened,
    }
    row = db.get(SystemState, RESTART_MARKER_KEY)
    if row is None:
        db.add(SystemState(key=RESTART_MARKER_KEY, value=payload))
    else:
        row.value = payload


# ── Catch-up ───────────────────────────────────────────────────────────────


def catch_up_gap(
    session_factory: sessionmaker[Session],
    gap_id: int,
    *,
    footage: FootageSource | None,
    analyser: CatchupAnalyser | None,
    sink,
    alert_service=None,
    max_catchup_s: float = MAX_CATCHUP_S,
) -> CatchupReport:
    """FS-1102 on success, FS-1103 on any failure. Never a silent resume."""
    with session_factory() as db:
        gap = db.get(Gap, gap_id)
        if gap is None:
            return CatchupReport(gap_id, "UNVERIFIED", reason="the gap record disappeared")
        if gap.status != "PENDING":
            return CatchupReport(gap_id, gap.status, reason="already resolved")
        camera_id, session_id = gap.camera_id, gap.session_id
        start, end = gap.started_at, gap.ended_at

    window_s = (end - start).total_seconds()
    if footage is None or analyser is None:
        return _mark_unverified(
            session_factory,
            gap_id,
            camera_id,
            session_id,
            start,
            end,
            alert_service,
            "no NVR source is configured for this camera",
        )
    if window_s > max_catchup_s:
        return _mark_unverified(
            session_factory,
            gap_id,
            camera_id,
            session_id,
            start,
            end,
            alert_service,
            f"the gap is {window_s / 3600:.1f} h — longer than catch-up will fetch",
        )

    try:
        path = footage.fetch(camera_id, start, end)
    except Exception as exc:  # noqa: BLE001 - any NVR failure is an unverified gap
        return _mark_unverified(
            session_factory,
            gap_id,
            camera_id,
            session_id,
            start,
            end,
            alert_service,
            f"the NVR request failed: {exc}",
        )
    if path is None:
        return _mark_unverified(
            session_factory,
            gap_id,
            camera_id,
            session_id,
            start,
            end,
            alert_service,
            "the NVR has no footage covering this window",
        )
    if session_id is None:
        # Footage exists but there is no open session to append to. Recorded rather
        # than dropped: something moved during the window and nothing counted it.
        return _mark_unverified(
            session_factory,
            gap_id,
            camera_id,
            session_id,
            start,
            end,
            alert_service,
            "no session was open for this camera's area during the gap",
        )

    try:
        drafts = analyser.analyse(camera_id, session_id, path, start, end)
    except Exception as exc:  # noqa: BLE001
        return _mark_unverified(
            session_factory,
            gap_id,
            camera_id,
            session_id,
            start,
            end,
            alert_service,
            f"analysis of the recovered footage failed: {exc}",
        )

    committed = outside = 0
    for draft in drafts:
        if not _inside(draft.ts, start, end):
            # An NVR asked for 10 minutes routinely returns 12. Those frames produce
            # NEW track ids, so FS-304's dedup constraint does not catch them and
            # every sack in the overlap would be counted twice.
            outside += 1
            continue
        result = sink.commit(draft)
        if result.status == "committed":
            committed += 1

    with session_factory() as db:
        gap = db.get(Gap, gap_id)
        if gap is not None:
            gap.status = "RECOVERED"
        _append_note(
            db,
            session_id,
            "CATCHUP_RECOVERED",
            f"Recovered {committed} events from footage covering "
            f"{start.isoformat()} to {end.isoformat()}.",
        )
        db.commit()
    if alert_service is not None:
        alert_service.close_alert("MISSING_VIDEO", session_id=session_id, camera_id=camera_id)
    log.info(
        "catchup_recovered",
        gap_id=gap_id,
        camera_id=camera_id,
        events=committed,
        outside_window=outside,
    )
    return CatchupReport(gap_id, "RECOVERED", committed, outside)


def _inside(ts: datetime, start: datetime, end: datetime) -> bool:
    moment = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    return start <= moment <= end


def _mark_unverified(
    session_factory: sessionmaker[Session],
    gap_id: int,
    camera_id: int,
    session_id: int | None,
    start: datetime,
    end: datetime,
    alert_service,
    reason: str,
) -> CatchupReport:
    """FS-1103. The gap is stored, marked, alerted and queued for review."""
    with session_factory() as db:
        gap = db.get(Gap, gap_id)
        if gap is not None:
            gap.status = "UNVERIFIED"
        if session_id is not None:
            _append_note(
                db,
                session_id,
                "MISSING_VIDEO",
                # Exact times, per FS-1103, and the plain statement BR-19 requires.
                f"Unverified / Missing Video from {start.isoformat()} to {end.isoformat()} "
                f"({(end - start).total_seconds():.0f} s) — {reason}. "
                "Sacks moved in this window may not be counted.",
            )
        db.commit()
    if alert_service is not None:
        # Close any MISSING_VIDEO still open for this session/camera FIRST. Without
        # this, `open_alert` folds the second unwatched window into the first row —
        # no new alert, no push, no queue entry, and the surviving message still
        # names the first window's times. FS-1103 requires *each* gap to enter the
        # review queue, and a session interrupted three times must not show one.
        alert_service.close_alert(
            "MISSING_VIDEO", session_id=session_id, camera_id=camera_id, at=start
        )
        alert_service.open_alert(
            "MISSING_VIDEO",
            message=(
                f"Unverified / Missing Video — {start.strftime('%H:%M:%S')} to "
                f"{end.strftime('%H:%M:%S')}: {reason}"
            ),
            session_id=session_id,
            camera_id=camera_id,
            # `start`, not `end`. Opening at `end` and closing at `end` stamped
            # started_at == ended_at, so a 40-second blind window was recorded as an
            # instant — and the review queue's "check the footage around this time"
            # pointed at the moment the camera came BACK, past everything that was
            # missed. The alert's own window must be the gap's window.
            at=start,
        )
        # Closed immediately, because the window it describes has ALREADY ended. The
        # banner strip now shows conditions with `ended_at IS NULL`, so leaving this
        # open pinned a red "Unverified / Missing Video" to every screen forever from
        # the first restart — a banner nothing could clear. The record persists and
        # stays in the review queue (`reviewed_at` is untouched), which is where a
        # past gap belongs; the session's own red band is what marks the count.
        alert_service.close_alert(
            "MISSING_VIDEO", session_id=session_id, camera_id=camera_id, at=end
        )
    log.warning("gap_unverified", gap_id=gap_id, camera_id=camera_id, reason=reason)
    return CatchupReport(gap_id, "UNVERIFIED", reason=reason)


def _append_note(db: Session, session_id: int, kind: str, message: str) -> None:
    row = db.get(SessionRow, session_id)
    if row is None:
        return
    row.notes = [
        *(row.notes or []),
        {"kind": kind, "message": message, "at": datetime.now(UTC).isoformat()},
    ]


def pending_gaps(session_factory: sessionmaker[Session]) -> list[int]:
    with session_factory() as db:
        return [
            int(gap_id)
            for gap_id in db.execute(
                select(Gap.id).where(Gap.status == "PENDING").order_by(Gap.started_at)
            ).scalars()
        ]


def session_is_unverified(db: Session, session_id: int) -> bool:
    """Whether the red mark belongs on this session (FS-1103).

    Any unverified gap is enough, forever. A later successful catch-up of a
    *different* window does not make an earlier unwatched one verified.
    """
    return (
        db.execute(
            select(Gap.id)
            .where(Gap.session_id == session_id, Gap.status.in_(NOT_VERIFIED))
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def gap_total_seconds(db: Session, session_id: int) -> float:
    """Unverified seconds for a session, merging overlaps.

    Two cameras down over the same minute is one unwatched minute, not two. Summing
    per-camera durations would overstate the exposure — and the figure is quoted to
    an operator deciding whether to trust a count.
    """
    windows = [
        (gap.started_at, gap.ended_at)
        for gap in db.execute(
            select(Gap).where(Gap.session_id == session_id, Gap.status.in_(NOT_VERIFIED))
        ).scalars()
    ]
    if not windows:
        return 0.0
    windows.sort()
    total = timedelta()
    current_start, current_end = windows[0]
    for start, end in windows[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    total += current_end - current_start
    return total.total_seconds()
