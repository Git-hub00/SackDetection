"""Event commit — FS-305, FS-304, FR-1202.

Committing an event is ONE database transaction: the ``count_events`` insert
and the ``sessions`` counter update land together or not at all. Only after
the transaction commits is the live push published — the dashboard can never
show a number that is not durably stored.

Duplicate suppression (FS-304) is the table's UNIQUE constraint, so it holds
across process restarts and catch-up replays, not just within one worker's
memory.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast

import structlog
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models import Alert, CountEvent, SessionRow
from app.services import count_integrity
from app.services.count_integrity import COUNT_WRITE_FAULT
from app.services.counts import (
    final_count_sql,
    record_camera_count,
    restore_camera_counts_from_events,
)

log = structlog.get_logger("events")

#: LOAD/REMOVE are the sack loading events, and the only event types this system commits.
#: The table's UNIQUE (session, camera, track, type) is the FS-304 dedup that makes each
#: crossing count once. BR-26 states the scope that constraint gives, and its consequences.
EventType = Literal["LOAD", "REMOVE"]

#: Event type → the `sessions` column it increments. A dict rather than a chain of
#: conditionals because `commit` must reject a type it has no column for: the invariant
#: this file exists to protect is that the counters equal the event log, and an event
#: stored without an increment breaks it just as badly as an increment without an event.
COUNTER_COLUMN: dict[str, str] = {
    "LOAD": "loaded_count",
    "REMOVE": "removed_count",
}
EventSource = Literal["LIVE", "CATCHUP", "UPLOAD"]


class Publisher(Protocol):
    """Anything with redis-like publish (real redis, fakeredis, or a spy)."""

    def publish(self, channel: str, message: bytes | str) -> object: ...


@dataclass(frozen=True)
class EventDraft:
    session_id: int
    camera_id: int | None
    track_id: int
    vehicle_label: str
    type: EventType
    ts: datetime
    confidence: float
    source: EventSource = "LIVE"
    evidence_asset_id: int | None = None
    extra: dict | None = None
    #: Which TRUCK the counting engine attributed this sack to — `FsmEvent.vehicle_key`.
    #:
    #: A first-class field rather than a key inside `extra`, and that is the whole of round
    #: three's blocker. ``vehicle_label`` above is allocated once per session and stamped on
    #: every draft the session produces, so it discriminates nothing; ``vehicle_key`` is what
    #: the FSM actually keys a decided LOAD on. It used to reach the database only inside
    #: ``extra`` and never reached the alert path at all, so the count-write identity was
    #: built out of a per-session constant and collapsed every sack in a session into one.
    #:
    #: ``None`` for a draft with no truck behind it — an offline replay, a hand-built draft.
    #: Such a draft cannot be told apart from another crossing of its track by truck, only
    #: by `ts`.
    vehicle_key: str | None = None


@dataclass(frozen=True)
class CommitResult:
    #: ``shadow`` is a non-primary camera declining to commit by design (FS-501).
    #: It is deliberately distinct from ``duplicate``, which asserts the event is
    #: already durably stored — a claim a shadow sink cannot make.
    #:
    #: ``refused`` is the target session not being open (SAC-50). Distinct from
    #: ``failed`` because failed events are retried, and a finalised session never
    #: reopens — retrying would grow the queue with events that can never land.
    #: Distinct from ``shadow`` because shadow is by design and this is a fault
    #: somebody has to see.
    status: Literal["committed", "duplicate", "failed", "shadow", "refused"]
    event_id: int | None = None
    loaded: int | None = None
    removed: int | None = None
    net: int | None = None


#: The statuses of an **open live load** (FS-402). Used to find whether a loading point
#: already has a load in progress — see `sessions._open_load` and `dashboard`.
OPEN_SESSION_STATUSES = ("ACTIVE", "DEPARTING")

#: The session statuses a count may be committed to (SAC-50, corrected in SAC-62).
#:
#: A finalised session is a closed record: an operator has read it, a truck has left, and
#: a number appearing in it afterwards changes a figure somebody already acted on. That is
#: what SAC-50 closed, and it is still closed.
#:
#: **`PROCESSING` is here because an UPLOAD session lives in it** (`uploads.py::_open_session`,
#: FS-803). SAC-50 reused `OPEN_SESSION_STATUSES` for this guard, and that set describes
#: open *live* loads — so every count from every uploaded video was refused, for a month,
#: while the upload still reported COMPLETED with a total of zero. Module M8 counted nothing
#: and said nothing, which is the exact failure this project exists to refuse, introduced by
#: a fix for a neighbouring one.
#:
#: The two sets are deliberately separate rather than one widened set. "Is this session
#: accepting counts?" and "does this loading point already have an open live load?" are
#: different questions, and answering the second with this set would treat an upload in
#: progress as an open live load. Conflating them is what caused the fault; naming them
#: apart is the fix.
#:
#: `MONITORING` is deliberately absent: a sack seen before a load exists has no load to be
#: counted into, and inventing one would be worse than not counting it.
COUNTABLE_SESSION_STATUSES = ("ACTIVE", "DEPARTING", "PROCESSING")

WS_EVENTS_CHANNEL = "ws:events"

DEDUP_CONSTRAINT = "uq_count_events_dedup"

#: Appended to a count-write alert's message once the retry for that sack lands — SAC-91.
#: Appended rather than substituted so the row still reads as the failure it records, and so
#: `count_integrity.COUNT_WRITE_MESSAGE_PREFIX` still recognises the legacy shape. A reviewer
#: working the FS-604 queue needs to be able to tell the episodes that recovered from the
#: ones that did not; the load's own page distinguishes them already, and the queue must not
#: be the surface that cannot.
RETRY_RECOVERED_SUFFIX = " — retried and stored, this load's total is no longer short by it"


class CommitSink:
    """Where committed events go.

    Declared here rather than in the pipeline because it is the counterpart of
    `EventDraft`/`CommitResult`, which live here — and because `EventCommitter`
    must be able to *be* one. It was previously declared in `app.vision.pipeline`,
    so the real committer only satisfied the interface by duck typing, and nothing
    would have caught a signature drift between them.

    ``commits_events`` tells the pipeline whether a "not stored" answer is news, and
    whether the burned-in "count not durable" banner applies. Without it a shadow
    camera's deliberate suppression (FS-501) would be indistinguishable from a real
    FS-304 duplicate.

    It is a **property** rather than a plain attribute so a sink whose behaviour
    changes at run time (one gated on having an assigned session, say) can answer for
    *now* instead of pinning one value forever.
    """

    _commits_events: bool = True

    @property
    def commits_events(self) -> bool:
        return self._commits_events

    def commit(self, draft: EventDraft) -> CommitResult:  # pragma: no cover - interface
        raise NotImplementedError


def _is_dedup_violation(exc: IntegrityError) -> bool:
    """True only for a UNIQUE violation on the FS-304 dedup constraint."""
    orig = exc.orig
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    if constraint is not None:
        return constraint == DEDUP_CONSTRAINT
    # Fallback for drivers without diag: match the constraint name in the text.
    return DEDUP_CONSTRAINT in str(orig)


class EventCommitter(CommitSink):
    #: This sink does persist events, so a "duplicate" answer from it is a real
    #: FS-304 suppression and a caller may act on it (see CommitSink above).
    _commits_events = True

    def __init__(self, session_factory: sessionmaker[Session], publisher: Publisher) -> None:
        self._factory = session_factory
        self._publisher = publisher

    def commit(self, draft: EventDraft) -> CommitResult:
        """Atomically persist one count event and update session counters.

        Returns ``duplicate`` (idempotent no-op) when the (session, camera,
        track, type) quadruple was already committed — the FS-304 guarantee.
        ``duplicate`` is not by itself a statement that THIS sack is stored: where the
        stored row belongs to a different vehicle the count was dropped, and this writes
        the alert saying so rather than clearing one (review B1).
        On any other failure the count is unchanged, a SYSTEM alert row is
        written (best effort, separate transaction), and ``failed`` returns;
        the caller must not advance its own state past the failure.
        """
        # Runtime guard, not just typing: CATCHUP/UPLOAD parsers feed this
        # choke point with untrusted data, and an unknown type would silently
        # break the counters == event-log invariant (FS-1101).
        if draft.type not in COUNTER_COLUMN:
            error = ValueError(
                f"invalid event type {draft.type!r} — countable types are "
                f"{', '.join(sorted(COUNTER_COLUMN))}"
            )
            log.error("event_type_invalid", type=str(draft.type), session_id=draft.session_id)
            self._raise_system_alert(draft, error)
            return CommitResult(status="failed")

        session = self._factory()
        try:
            column = getattr(SessionRow, COUNTER_COLUMN[draft.type])
            # SAC-50. Scoped to an OPEN session, and the row count is checked.
            #
            # Observed on the deployed VM: session 3 was finalised at 06:35, then took
            # three LOAD events at 09:32, 09:36 and 09:37 — hours later — while the
            # ACTIVE session showed zero. A worker holds its session id in memory from
            # the assignment channel, and the FS-405 End/Start Loading endpoints changed
            # the row without telling it, so it kept committing to the closed one. The
            # operator's sacks went into a finished record and the screen said 0.
            #
            # The guard belongs HERE rather than only in the caller: whatever any worker
            # believes, a finalised session is a closed record, and this is the one
            # choke point every count passes through — live, upload and catch-up alike.
            outcome = cast(
                "CursorResult[Any]",
                session.execute(
                    update(SessionRow)
                    .where(
                        SessionRow.id == draft.session_id,
                        SessionRow.status.in_(COUNTABLE_SESSION_STATUSES),
                    )
                    # SAC-58 / FS-1304. `last_count_at` moves in the SAME statement as the
                    # counter. Two statements would be two chances for one of them to
                    # be rolled back on its own, and a "last counted at" that disagrees
                    # with the count beside it is worse than not having one: it would
                    # say a load had gone quiet while its total was still climbing.
                    #
                    # `draft.ts` and not now(): the question is when the sack crossed,
                    # not when the row was written. Those differ by the retry queue's
                    # depth, and on a catch-up replay they differ by hours.
                    .values({column: column + 1, "last_count_at": draft.ts})
                ),
            )
            if outcome.rowcount != 1:
                # Rolled back so the event row goes too: an event stored without its
                # counter increment breaks the counters == event-log invariant
                # (FS-1101), which is a worse fault than the one being prevented.
                session.rollback()
                log.error(
                    "commit_refused_session_not_open",
                    session_id=draft.session_id,
                    camera_id=draft.camera_id,
                    type=str(draft.type),
                    reason="the session is finalised or missing",
                )
                # Raised as an alert, not just logged: a count that could not be
                # recorded is exactly the thing an operator must be told about, and a
                # log line inside a worker container is not telling anybody.
                self._raise_system_alert(draft, RuntimeError("session is not open"))
                return CommitResult(status="refused")
            # SAC-67 / FS-503. This camera's OWN tally, in the SAME transaction and the
            # same statement sequence as the session counter above.
            #
            # Deliberately here and not in a follow-up write: the per-camera figures are
            # what a load's single count is consolidated from, so a tally that can be
            # rolled back while the session total stands — or that lands a moment later —
            # is two numbers for one thing, with the cross-check contradicting the total
            # it exists to check. That is the fault the prototype was built to expose.
            #
            # Skipped when `camera_id` is None: an upload or a catch-up replay runs over a
            # file and no camera produced those frames, so there is no camera to attribute
            # a tally to. Such a load has no per-camera evidence and the resolution falls
            # back to these session counters, which is correct rather than a gap.
            if draft.camera_id is not None:
                record_camera_count(
                    session,
                    session_id=draft.session_id,
                    camera_id=draft.camera_id,
                    event_type=draft.type,
                    # `draft.ts`, matching the session-level `last_count_at` above rather
                    # than improving on it: the two answer the same question at two
                    # scopes, and a per-camera "last counted at" computed by a different
                    # rule than the session's would disagree with it on a catch-up replay.
                    ts=draft.ts,
                )
            # Added only once the session is known to exist and be open. Inserting
            # first meant a missing session tripped the foreign key before this guard
            # ran and came back `failed` — which puts it on the retry queue, for a
            # session that will never exist. Same fault, so the same honest answer.
            session.add(
                CountEvent(
                    session_id=draft.session_id,
                    camera_id=draft.camera_id,
                    track_id=draft.track_id,
                    vehicle_label=draft.vehicle_label,
                    type=draft.type,
                    source=draft.source,
                    ts=draft.ts,
                    confidence=draft.confidence,
                    evidence_asset_id=draft.evidence_asset_id,
                    extra=draft.extra,
                )
            )
            session.flush()
            session.commit()
            # Captured before close(): the committed path must not depend on
            # the factory's expire_on_commit configuration.
            event_id = next(
                (obj.id for obj in session.identity_map.values() if isinstance(obj, CountEvent)),
                None,
            )
        except IntegrityError as exc:
            session.rollback()
            if not _is_dedup_violation(exc):
                # FK/NOT NULL violations are real failures, not duplicates —
                # misclassifying them would silently drop count events.
                log.error("event_commit_failed", error=str(exc), session_id=draft.session_id)
                self._raise_system_alert(draft, exc)
                return CommitResult(status="failed")
            log.info(
                "event_duplicate_suppressed",
                session_id=draft.session_id,
                camera_id=draft.camera_id,
                track_id=draft.track_id,
                type=draft.type,
            )
            # SAC-91, corrected by review B1. `duplicate` says a row exists for the
            # table's ``(session, camera, track, type)``. It does NOT say that THIS
            # crossing was stored, and the difference is a dropped sack:
            #
            # * Same sack — the ordinary recovery. The first attempt landed while the
            #   caller saw a failure, or another retry got there. The count is durable and
            #   the load must stop saying it is short. This is the answer
            #   `_drain_retry_queue` gets most often on a recovered draft, so leaving it
            #   out would leave the flag standing on exactly the loads that recovered.
            # * Different sack — one sack moved between two trucks. The FSM's key is
            #   ``(track, vehicle_key, type)`` and the table's is not, so the engine decides a
            #   new event and the constraint refuses it. `SackPipeline` says of this exact
            #   answer that it "drops a real count. Never treated as benign." Clearing the
            #   flag on it took a load that was short by two and made all eight surfaces
            #   read clean — row 2j, rebuilt by the fix for row 2j.
            #
            # So the stored row is asked which sack it is, and only its own sack's loss is
            # resolved. A drop RAISES instead, which is also what closes 2l: until now that
            # row was the pipeline's alert alone, which no load sentence claims.
            if self._durable_row_is_this_sack(draft):
                self._resolve_system_alert(draft)
            else:
                self._raise_system_alert(
                    draft,
                    RuntimeError(
                        "suppressed as a duplicate of another sack on the same track "
                        f"(vehicle {draft.vehicle_key}, crossing "
                        f"{count_integrity.crossing_stamp(draft.ts)}) — this count was "
                        "not stored"
                    ),
                )
            return CommitResult(status="duplicate")
        except Exception as exc:
            session.rollback()
            log.error("event_commit_failed", error=str(exc), session_id=draft.session_id)
            self._raise_system_alert(draft, exc)
            return CommitResult(status="failed")
        finally:
            session.close()

        # SAC-91. Before the publish, so a dashboard woken by the count message re-reads a
        # load whose flag is already cleared rather than one that still claims to be short.
        self._resolve_system_alert(draft)
        counters = self._read_counters(draft.session_id)
        self._publish(draft, counters)
        return CommitResult(
            status="committed",
            event_id=event_id,
            loaded=counters["loaded"],
            removed=counters["removed"],
            net=counters["net"],
        )

    def _read_counters(self, session_id: int) -> dict[str, int]:
        """The load's counters on the row, read back after the increment.

        The websocket message below is what the dashboard's live figures advance on, so a
        counter that is right in the database and stale on screen is the failure this
        project is least willing to ship — hence the read-back rather than trusting the
        pipeline's own running tally.

        SAC-67 adds `count`: **the load's resolved figure**, which is what a screen should
        print. It is not the same number as `net` once two cameras count into one load —
        `net` is then the sum of both cameras' events, and publishing only that would put
        816 on the live card of a truck carrying 412 while the load's own page said 412.
        Both travel: `net` because it is the existing wire name every client already reads
        and it is still the truthful count of this session's events, `count` because it is
        the figure the resolution produces and the only one a person should be shown.
        """
        with self._factory() as session:
            row = session.execute(
                select(
                    SessionRow.loaded_count,
                    SessionRow.removed_count,
                    SessionRow.net_count,
                    # SAC-67. The resolved count comes back in the SAME statement, as the
                    # SQL rendering of the ranking — the one `final_count_sql` owns and that
                    # `test_load_counts.py` pins against the Python function shape by shape.
                    #
                    # It was a second query here (`load_tallies` + resolve in Python), on the
                    # hottest path in the system, for a table this transaction had just
                    # written: measured at ~1 ms of avoidable publish-side round trip, and it
                    # made `test_nfr101_commit_to_publish_is_well_inside_the_latency_budget`
                    # flaky. A flaky acceptance test on the count-to-screen budget is its own
                    # fault regardless of how much headroom the budget has.
                    final_count_sql().label("count"),
                ).where(SessionRow.id == session_id)
            ).one()
            # `loaded`/`removed`/`net` are the existing wire names and renaming them would
            # break every client mid-upgrade, so they keep their unsuffixed spelling.
            return {
                "loaded": row.loaded_count,
                "removed": row.removed_count,
                "net": row.net_count,
                "count": row.count,
            }

    def _publish(self, draft: EventDraft, counters: dict[str, int]) -> None:
        message = json.dumps(
            {
                "t": "count",
                "session_id": draft.session_id,
                "vehicle": draft.vehicle_label,
                **counters,
                "event": draft.type,
                "ts": draft.ts.isoformat(),
            }
        )
        try:
            self._publisher.publish(WS_EVENTS_CHANNEL, message)
        except Exception as exc:
            # The count is durable; only the live push failed. Log — the
            # dashboard resyncs on reconnect (FS-707).
            log.warning("event_publish_failed", error=str(exc), session_id=draft.session_id)

    def _outstanding_alert_query(self, draft: EventDraft) -> Any:
        """The still-unresolved count-write alert for THIS sack, if one was already written.

        Keyed on session, camera, event type, track **and vehicle** — what the counting
        engine calls one event. Reporting one lost sack as several is the SAC-91 defect, and
        folding on the table's FS-304 quadruple alone closed it in one direction and opened
        it in the other (review B1): ``(session, camera, track, type)`` is what the database
        calls one event, and the FSM's key is ``(track, vehicle_key, type)``. Those differ for
        one sack moved between two trucks, which `SackPipeline` documents as reachable and
        as *dropping a real count* — so on the table's key alone, one sack's write landing
        cleared another sack's loss, and two sacks lost on one track coalesced into one row
        and were reported as one.

        The vehicle is therefore part of the key at BOTH ends. A row from a build that did
        not record it is not matched here and so is never cleared by a later commit: an
        unattributable row is exactly the row a guess about would drop a sack from the
        total, and `count_integrity`'s floor form exists to state it honestly instead.

        ``resolved_at IS NULL`` is part of the key, not a filter over the answer. A sack
        that failed, was recovered by a retry, and then failed again on a later crossing is
        a second episode and deserves its own row — the same rule `alerts.open_alert`
        follows for a condition that ends and recurs.

        `camera_id` is compared with `is_(None)` when it is None for the reason
        `AlertService._find_open` gives: an upload or catch-up replay has no camera, and a
        truthiness test would fold two cameras' losses into one row.
        """
        query = select(Alert).where(
            Alert.session_id == draft.session_id,
            Alert.code == "SYSTEM",
            Alert.extra["fault"].astext == COUNT_WRITE_FAULT,
            Alert.extra[count_integrity.EVENT_TYPE].astext == str(draft.type),
            Alert.extra[count_integrity.TRACK_ID].astext == str(draft.track_id),
            # The truck the FSM attributed it to, and WHICH CROSSING. Both, because neither
            # alone names one sack: `vehicle_label` is a per-session constant (round three's
            # blocker) and `(camera, type, track, vehicle_key)` still folds two genuine
            # crossings of a reissued track id into one row. `crossing_ts` is the draft's own
            # instant, and every re-attempt of one crossing re-commits the same draft object,
            # so a retry still lands on the row it already wrote.
            Alert.extra[count_integrity.VEHICLE_KEY].astext.is_not_distinct_from(draft.vehicle_key),
            Alert.extra[count_integrity.CROSSING_TS].astext
            == count_integrity.crossing_stamp(draft.ts),
            Alert.extra[count_integrity.RESOLVED_AT].astext.is_(None),
        )
        if draft.camera_id is None:
            return query.where(Alert.camera_id.is_(None))
        return query.where(Alert.camera_id == draft.camera_id)

    def _durable_row_is_this_sack(self, draft: EventDraft) -> bool:
        """Is the `count_events` row that refused this insert THIS sack's — review B1.

        The only question a `duplicate` answer leaves open, and the one that decides whether
        the load's total is whole. The constraint fired on ``(session, camera, track, type)``;
        the engine decided an event on ``(track, vehicle_key, type)``, at a particular
        crossing. So the stored row is read and BOTH are compared — which truck the sack was
        attributed to, and which crossing it was. Equal on both means this crossing is
        durable; different on either means the durable row is a different sack and this
        decided count was dropped.

        It used to compare ``vehicle_label``, which is allocated once per session and stamped
        on every draft — so it compared two copies of one string and could not return False
        for any two drafts a session can produce. That is round three's blocker: the answer
        was always "already stored", so a dropped count cleared instead of raising, exactly
        as it did before any of this existed.

        SIX comparisons decide this: session, camera, track and type narrow `count_events`,
        then ``vehicle_key`` and the crossing are compared on the row that comes back. The
        first four merely *select* the row — FS-304's quadruple already makes it unique — but
        the query has no ``ORDER BY`` and takes ``.first()``, so a lost narrowing does not
        return nothing, it returns the WRONG row, and a wrong row that happens to share this
        truck and this instant answers "already stored" for a sack that was dropped. So all
        six are pinned one mutation each, in
        `test_alert_surface.py::TestEveryComparisonInTheDurableCheckSelectsTheRightRow` and
        the two classes beside it, rather than argued to be redundant.

        **A read that cannot answer returns False**, which raises the alert rather than
        clearing one. The direction is deliberate: a load wrongly marked short sends somebody
        to a weighbridge, and a load wrongly marked whole is a wrong number with nothing on
        screen to say so — the failure this whole area exists to end. Where the record cannot
        settle it, say so rather than guess in the direction that hides a lost sack.
        """
        try:
            with self._factory() as session:
                query = select(
                    CountEvent.extra[count_integrity.VEHICLE_KEY].astext,
                    CountEvent.ts,
                ).where(
                    CountEvent.session_id == draft.session_id,
                    CountEvent.track_id == draft.track_id,
                    CountEvent.type == draft.type,
                )
                # `is_(None)` rather than a truthiness test, for the reason the dedup
                # constraint uses NULLS NOT DISTINCT: an upload or catch-up draft carries no
                # camera, and `== None` would match nothing at all.
                if draft.camera_id is None:
                    query = query.where(CountEvent.camera_id.is_(None))
                else:
                    query = query.where(CountEvent.camera_id == draft.camera_id)
                stored = session.execute(query).first()
        except Exception as exc:  # noqa: BLE001 - unreadable means unproven, see above
            log.warning("duplicate_owner_unreadable", session_id=draft.session_id, error=str(exc))
            return False
        if stored is None:
            # The constraint fired and no row is there to own it. Whatever happened, this
            # count's durability is not established, so it is not asserted.
            log.warning(
                "duplicate_without_a_stored_row",
                session_id=draft.session_id,
                track_id=draft.track_id,
                type=str(draft.type),
            )
            return False
        stored_key, stored_ts = stored
        # Both halves, and an unrecorded one is UNPROVEN rather than a match. A stored row
        # written before `vehicle_key` reached `count_events.extra` cannot be shown to be this
        # crossing, and the safe direction here is the documented one: say the count may be
        # missing rather than assert a durability the record does not establish.
        if stored_key != draft.vehicle_key:
            return False
        # `stored_ts` is not checked for None: `count_events.ts` is NOT NULL in the model, in
        # the DDL and in every migration, so a row that exists has an instant. A guard here
        # could never be the reason a count was called unproven, and one that can never fire
        # reads as though this comparison had a third case that needed handling.
        return count_integrity.crossing_stamp(stored_ts) == count_integrity.crossing_stamp(draft.ts)

    def _raise_system_alert(self, draft: EventDraft, exc: Exception) -> None:
        """One row per lost sack, updated on every re-attempt — SAC-91.

        `SackPipeline._drain_retry_queue` re-attempts every queued draft once per frame, and
        this is called from every failure. Inserting a row each time meant one lost sack
        wrote one row per frame until the queue drained, and `count_integrity` — which
        counted rows — told the operator *"5 sacks counted on this load could not be
        saved"* for a single sack. Six rows in 69 seconds were measured on one pilot
        session. The retry is FSD §13 and is correct; this reporting was not.

        So a repeat failure of the same draft UPDATES the row already standing for it. The
        message is refreshed because the newest exception is the useful one (a connection
        refused that becomes a disk-full is news), and ``attempts`` records how many times
        it has been tried — the number that was previously being read as a sack count.

        ``started_at`` is deliberately NOT moved: it is the moment the sack was lost, and a
        row whose timestamp crept forward with each retry would make the queue unreadable
        about when the load actually went short.

        `reviewed_at` is left exactly as it is, for the reason `close_alert` gives: somebody
        having looked at this episode is not undone by the machine trying again.
        """
        message = f"Event write failed — count unchanged: {exc}"
        try:
            with self._factory() as session:
                existing = (
                    session.execute(
                        self._outstanding_alert_query(draft).order_by(Alert.started_at.asc())
                    )
                    .scalars()
                    .first()
                )
                if existing is not None:
                    # Reassigned rather than mutated in place: `extra` is a plain JSONB
                    # column, so SQLAlchemy sees no change to a dict that was edited
                    # through its own reference and the UPDATE is never emitted. That
                    # failure is silent — the commit succeeds and nothing is written.
                    extra = dict(existing.extra or {})
                    attempts = extra.get(count_integrity.ATTEMPTS)
                    extra[count_integrity.ATTEMPTS] = (
                        attempts + 1
                        if isinstance(attempts, int) and not isinstance(attempts, bool)
                        else 2
                    )
                    extra["last_attempt_at"] = draft.ts.isoformat()
                    existing.extra = extra
                    existing.message = message
                    session.commit()
                    log.info(
                        "count_write_alert_coalesced",
                        session_id=draft.session_id,
                        alert_id=existing.id,
                        track_id=draft.track_id,
                        attempts=extra[count_integrity.ATTEMPTS],
                    )
                    return
                session.add(
                    Alert(
                        session_id=draft.session_id,
                        camera_id=draft.camera_id,
                        code="SYSTEM",
                        severity="red",
                        message=message,
                        started_at=draft.ts,
                        # Closed as written: the write failed at this instant and is
                        # not an ongoing condition. Left open, every transient blip
                        # added a red banner that nothing could ever clear, and a run
                        # of them buried the conditions that were still true.
                        #
                        # This is also why a banner strip cannot be the surface for
                        # this fault: FS-602 renders `ended_at IS NULL`, so this row
                        # is invisible there by design. It reaches a person through
                        # the load's own page (`count_integrity`) and the FS-604
                        # review queue, which is what `unreviewed` is for.
                        ended_at=draft.ts,
                        # The structural marker `count_integrity` keys on, so the
                        # load's sentence does not depend on parsing the message
                        # above. `event_type` and `track_id` name WHICH count went
                        # missing — this row is the only record of it, because the
                        # event never landed and there is nothing in `count_events`
                        # to join to — and they are also the identity this fault is
                        # coalesced and counted on, so a lost sack is reported once
                        # however many times it is retried.
                        extra={
                            "fault": COUNT_WRITE_FAULT,
                            count_integrity.EVENT_TYPE: str(draft.type),
                            count_integrity.TRACK_ID: draft.track_id,
                            # Which TRUCK and which CROSSING — the two parts of the identity
                            # the table's own key does not have. Without `vehicle_key` two
                            # crossings of one track on two trucks are one sack here and one
                            # sack to `count_integrity`; without `crossing_ts` two crossings
                            # on ONE truck still are. `vehicle_label` is written beside them
                            # for a reader of the FS-604 queue and is not part of any key —
                            # it is one string per session and discriminates nothing.
                            count_integrity.VEHICLE_KEY: draft.vehicle_key,
                            count_integrity.CROSSING_TS: count_integrity.crossing_stamp(draft.ts),
                            count_integrity.VEHICLE: draft.vehicle_label,
                            count_integrity.ATTEMPTS: 1,
                            "last_attempt_at": draft.ts.isoformat(),
                        },
                    )
                )
                session.commit()
        except Exception:
            # DB fully down: the failure is already in the structured log;
            # recovery (FS-1101) reconciles from durable events on restart.
            log.error("system_alert_write_failed", session_id=draft.session_id)

    def _resolve_system_alert(self, draft: EventDraft) -> None:
        """The count for this sack is durable now — stop the load claiming it is short.

        SAC-91's second half. A retry that succeeded left the alert standing, so the load's
        page went on saying its total was low over a total that was by then correct: the
        same class of untruth as the silence this whole area exists to close, and it also
        destroyed the argument `Caveats.tsx` used to justify showing this one caveat in red
        — that the total "*is* smaller than what was observed, by a known mechanism". Once
        the retry lands, it is not.

        Called on `committed`, and on a `duplicate` whose stored row is proved to be this
        same sack (`_durable_row_is_this_sack`) — the first attempt landed while this caller
        saw a failure, or another retry got there. It is NOT called for a duplicate whose
        stored row belongs to a different sack: that answer is a dropped count, not
        durability, and treating it as durability is review B1.

        The ROW is kept and stamped rather than deleted or closed. FS-604 says nothing
        auto-expires from the queue, and "a write failed and the retry recovered it" is an
        episode worth a reviewer's eyes; what it is not is a reason to send somebody to the
        weighbridge. `ended_at` is untouched because it already equals `started_at` — the
        failure was always a moment, and this is not the moment ending.

        Best effort, and silent about its own failure beyond a log line, for the same reason
        `_raise_system_alert` is: the count is durably stored either way, and a commit must
        not fail because the bookkeeping behind it did.
        """
        try:
            with self._factory() as session:
                rows = list(session.execute(self._outstanding_alert_query(draft)).scalars().all())
                if not rows:
                    return
                stamp = datetime.now(UTC).isoformat()
                for row in rows:
                    _stamp_resolved(row, stamp)
                session.commit()
                log.info(
                    "count_write_alert_resolved",
                    session_id=draft.session_id,
                    track_id=draft.track_id,
                    rows=len(rows),
                )
        except Exception as exc:  # noqa: BLE001 - the count is durable; this is bookkeeping
            log.warning("system_alert_resolve_failed", session_id=draft.session_id, error=str(exc))


def _stamp_resolved(row: Alert, stamp: str) -> None:
    """Write "this sack's count is durable" onto one count-write row.

    The one shape both writers produce — `EventCommitter._resolve_system_alert` on the
    commit that lands, and `reconcile_count_write_alerts` on restart (SAC-94) — so a reader
    of the FS-604 queue sees one kind of recovered row however the recovery was noticed.

    ``extra`` is reassigned rather than edited in place, for the reason `_raise_system_alert`
    gives: a JSONB dict mutated through its own reference is not seen as changed and the
    UPDATE is silently never emitted. The suffix is appended, so the row still reads as the
    failure it records and the `COUNT_WRITE_MESSAGE_PREFIX` fallback still recognises it.

    Appending it only once is a guard and not a reachable path: `_outstanding_alert_query`
    carries ``resolved_at IS NULL`` in its key and the sweep skips anything
    `count_integrity.is_outstanding` rejects, so neither writer selects a row it has already
    stamped. The guard is kept, and pinned by a test that calls this function twice, because
    two writers now share it and a reader of the FS-604 queue must see one recovery per row
    however many of them noticed it.
    """
    extra = dict(row.extra or {})
    extra[count_integrity.RESOLVED_AT] = stamp
    row.extra = extra
    if RETRY_RECOVERED_SUFFIX not in row.message:
        row.message = f"{row.message}{RETRY_RECOVERED_SUFFIX}"


#: The SQL twin of `count_integrity.is_count_write_failure`. Used by the loads page to keep
#: its alert read proportional to the loads on it (review Mi3), and by the restart sweep
#: below to find the rows it may stamp.
#:
#: It must select a superset of nothing and a subset of nothing — it must select exactly what
#: the Python predicate accepts, because a row it drops is a load that stops saying its total
#: is short. `test_alert_surface.py::TestTheSqlNarrowingAndThePythonGuardAgree` pins that over
#: a matrix of rows, so this is one rule expressed twice rather than two rules, which is the
#: distinction the removed `code == "SYSTEM"` copy in `api/routers/sessions.py` failed.
COUNT_WRITE_CLAUSE = and_(
    Alert.code == "SYSTEM",
    or_(
        Alert.extra["fault"].astext == COUNT_WRITE_FAULT,
        Alert.message.startswith(count_integrity.COUNT_WRITE_MESSAGE_PREFIX),
    ),
)


def durable_sacks(
    db: Session, grouped: dict[int, list[Alert]]
) -> dict[int, set[count_integrity.SackKey]]:
    """Which of the sacks these alerts claim to have lost are actually in `count_events`.

    The read-time half of review M3, and the reason the load's sentence is about the count
    rather than about whether one best-effort UPDATE ran. Since SAC-94 it is also the
    restart sweep's question — `reconcile_count_write_alerts` writes its answer back onto
    the rows — so both ends reconcile on one join rather than two.

    Keyed on the counting engine's identity — camera, event type, track, the truck the FSM
    attributed the sack to (``extra["vehicle_key"]``) and which crossing it was (the event's
    own ``ts``) — which is what `sack_key` returns and what `_raise_system_alert` writes onto
    the row. It is deliberately NOT the table's FS-304 quadruple: two crossings of one track
    are two sacks, one of them can be stored while the other is dropped, and matching on the
    quadruple would reconcile the lost one against the stored one's row. That is review B1 in
    the other direction.

    It is also deliberately not ``vehicle_label``, which is what round three found: that
    column holds one string per session, so a key built on it reconciles any lost sack against
    any stored one in the same load.

    A stored event with no ``vehicle_key`` in its ``extra`` yields ``None`` in that position,
    which matches only an alert row that also lacks one. Nothing is reconciled on a guess.

    Rows with no identity on them are not looked up and are never reconciled: nothing can be
    asked about them, and clearing them on a guess is how a lost sack stops being mentioned.
    """
    wanted = {
        session_id: count_integrity.outstanding_sack_keys(alerts)
        for session_id, alerts in grouped.items()
    }
    ids = [session_id for session_id, keys in wanted.items() if keys]
    if not ids:
        return {}
    rows = db.execute(
        select(
            CountEvent.session_id,
            CountEvent.camera_id,
            CountEvent.type,
            CountEvent.track_id,
            CountEvent.extra[count_integrity.VEHICLE_KEY].astext,
            CountEvent.ts,
        ).where(
            CountEvent.session_id.in_(ids),
            # The tracks named by the outstanding rows, and no others. A load's whole event
            # log is exactly the unbounded read Mi3 closed on the alert side.
            CountEvent.track_id.in_(sorted({key[2] for keys in wanted.values() for key in keys})),
        )
    ).all()
    durable: dict[int, set[count_integrity.SackKey]] = {}
    for session_id, camera_id, event_type, track_id, vehicle_key, event_ts in rows:
        durable.setdefault(int(session_id), set()).add(
            (
                camera_id,
                str(event_type),
                int(track_id),
                vehicle_key,
                # Unconditional: unlike ``extra["vehicle_key"]`` above, `count_events.ts` is
                # NOT NULL in the model, the DDL and every migration, so there is no
                # unrecorded-crossing case for a stored event to fall into.
                count_integrity.crossing_stamp(event_ts),
            )
        )
    return {
        session_id: durable.get(session_id, set()) & keys for session_id, keys in wanted.items()
    }


def reconcile_count_write_alerts(db: Session) -> int:
    """Stamp every outstanding count-write row whose sack IS in `count_events` — SAC-94.

    The write-side half of review M3. `_resolve_system_alert` is a best-effort second
    transaction after the count commits, and there are two reachable ways for it not to run:
    the worker dies between the two transactions, or the resolve UPDATE is refused by the
    same flapping database that refused the original count insert. Either way the count is
    durable and the row goes on saying it is not. The load's page stopped trusting the row
    (`api/routers/sessions._count_integrity` asks `count_events` per request), but the FS-604
    unreviewed set is served straight off the row — `GET /api/alerts?unreviewed=true` returns
    `AlertOut`, whose ``extra`` and ``message`` are the stored columns — so it went on serving
    a stored sack as a lost one. One load, two answers, from two endpoints of one API.

    So on restart the answer the read path derives per request is written back onto the row,
    from the same event log FS-1101 rebuilds the counters from and by the same join
    (`durable_sacks`). What is stamped is EXACTLY what the read path would have reconciled:
    an outstanding row (`count_integrity.is_outstanding`) whose full identity
    (`count_integrity.sack_key`) is present in `count_events`. A row that cannot name its sack
    is never stamped — the ``extra IS NULL`` rows SAC-94 puts out of scope keep producing the
    floor sentence — and a row whose sack is a different truck's or a different crossing's is
    not stamped either, which is review B1 held at this end too.

    The selection is `COUNT_WRITE_CLAUSE` alone; whether a row is still outstanding is decided
    in Python by the predicate the sentence uses, so this sweep and the load's page cannot
    disagree about which rows are open. That is one read of `alerts` narrowed by that clause,
    once per start, over every session: the queue is not scoped to open loads, so neither is
    this.

    ``resolved_at`` is the sweep's own moment. It says "known durable as of", not when the
    retry landed — the record does not hold that, and inventing it is the kind of claim this
    area exists to stop.

    Nothing is committed here, and nothing is logged here either. The caller owns the
    transaction, so every stamp this sweep decided lands or none does, and a read that fails
    raises before any row is touched: a failed query is the absence of a fact, never a stamp
    (SAC-92's lesson). What is returned is therefore what this sweep DECIDED to stamp, which
    only the caller's commit turns into what it stamped — so the caller reports it and logs
    it after that commit, in the order `_resolve_system_alert` already writes in at the other
    end of this pair.
    """
    rows = db.execute(select(Alert).where(COUNT_WRITE_CLAUSE)).scalars().all()
    grouped: dict[int, list[Alert]] = {}
    for row in rows:
        if row.session_id is not None:
            grouped.setdefault(int(row.session_id), []).append(row)
    stored = durable_sacks(db, grouped)
    stamp = datetime.now(UTC).isoformat()
    stamped = 0
    for session_id, alerts in grouped.items():
        durable = stored.get(session_id)
        if not durable:
            continue
        for row in alerts:
            if not count_integrity.is_outstanding(row):
                continue
            key = count_integrity.sack_key(row)
            if key is None or key not in durable:
                continue
            _stamp_resolved(row, stamp)
            stamped += 1
    return stamped


def recompute_all_counters(session: Session, session_id: int) -> dict[str, int]:
    """Every counter derived purely from the event log (FS-1101 source of truth).

    Keyed by column name and driven off `COUNTER_COLUMN`, so a counter added there is
    reconciled on restart without a second edit here — the loaded/removed pair is the
    whole of it today. Recovery rebuilds each counter from its own events rather than
    trusting whatever survived the crash, so a restored row cannot be half-derived and
    half-remembered.
    """
    events = session.execute(
        select(CountEvent.type).where(CountEvent.session_id == session_id)
    ).scalars()
    totals = {column: 0 for column in COUNTER_COLUMN.values()}
    for event_type in events:
        column = COUNTER_COLUMN.get(event_type)
        if column is not None:
            totals[column] += 1
    return totals


def recompute_counters(session: Session, session_id: int) -> tuple[int, int]:
    """Loaded/removed only — the pair FS-1101's sack reconciliation is written against."""
    totals = recompute_all_counters(session, session_id)
    return totals["loaded_count"], totals["removed_count"]


def restore_counters_from_events(session: Session, session_id: int) -> tuple[int, int]:
    """Overwrite stored counters with event-derived truth; returns the loaded/removed pair.

    `last_count_at` is rebuilt in the same statement, for the reason the docstring above
    gives: a row half-derived from the event log and half remembered from before the crash
    is a row nobody can tell which half of. A restored session whose totals came from its
    events but whose "last counted at" survived the crash would name a moment its own event
    log does not contain.
    """
    totals = recompute_all_counters(session, session_id)
    last_ts = session.execute(
        select(func.max(CountEvent.ts)).where(CountEvent.session_id == session_id)
    ).scalar_one_or_none()
    session.execute(
        update(SessionRow)
        .where(SessionRow.id == session_id)
        .values(**totals, last_count_at=last_ts)
    )
    # SAC-67. The per-camera tallies are rebuilt from the same event log, in the same
    # transaction, for the reason this docstring already gives one level up: restoring the
    # session's totals from events while leaving the cross-check under them as it was
    # would produce exactly the half-derived, half-remembered row it warns about.
    restore_camera_counts_from_events(session, session_id)
    return totals["loaded_count"], totals["removed_count"]
