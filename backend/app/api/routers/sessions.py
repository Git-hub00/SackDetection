"""Sessions, corrections and history — TDD §6, FS-705/FS-706, BR-23/BR-24.

The one rule this router enforces above all others: **an operator correction never
overwrites the AI's count.** `loaded_count`/`removed_count` stay exactly as the
engine committed them, the correction is appended to its own table, and
`corrected_net` is a separate display field. A month later, "what did the system
see" and "what did the operator decide" must both still be answerable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import (
    AppSettings,
    DbSession,
    MaybeObjectStore,
    active_model,
    show_bring_up_banner,
)
from app.core.settings import Settings
from app.models import (
    Alert,
    Correction,
    CountEvent,
    Gap,
    LoadingArea,
    MediaAsset,
    ModelVersion,
    SessionRow,
)
from app.schemas.api import (
    AlertOut,
    ConsolidatedOut,
    CorrectionIn,
    CorrectionOut,
    CountEventOut,
    GapOut,
    LoadStartIn,
    MediaOut,
    Page,
    PerCameraOut,
    ReconciledOut,
    SessionArchiveOut,
    SessionDetail,
    SessionPage,
    SessionStartIn,
    SessionSummary,
)
from app.services import count_integrity
from app.services.counts import (
    SACK_EVENT_COLUMN,
    LoadCount,
    final_count_sql,
    reconcile_session,
    resolve_loads,
)

# The OPEN-LIVE-LOAD set, and deliberately not `COUNTABLE_SESSION_STATUSES` beside it:
# the question here is "is a load already in progress at this loading point", which
# `PROCESSING` (an upload analysis, FS-803) is not an answer to. Conflating the two sets
# is what caused SAC-62; see the comments on both in `services/events.py`.
from app.services.events import OPEN_SESSION_STATUSES
from app.services.object_store import ObjectStore, ObjectStoreError
from app.services.recovery import NOT_VERIFIED
from app.services.session_archive import ArchiveError, archive_key, archive_session

log = structlog.get_logger("sessions-api")


def _reconcile_factory():  # noqa: ANN202 - sessionmaker generic is noisy here
    """A session factory for work that must not share the request's transaction.

    Deliberately the SAME factory `get_db` uses (`deps._session_factory`, cached), so this
    runs against whatever database the request is running against — including a test that
    points the app at a temporary one. A factory built here from `load_settings()` would
    read the deployed URL and quietly reconcile the wrong database under test.
    """
    from app.api.deps import _session_factory

    return _session_factory()


router = APIRouter(prefix="/api/sessions", tags=["sessions"])

MAX_PER_PAGE = 200


def _csv(value: str) -> list[str]:
    """Split a comma-separated filter, dropping blanks so "A," is not a NULL match."""
    return [part.strip() for part in value.split(",") if part.strip()]


@router.get("", response_model=SessionPage)
def list_sessions(
    db: Session = DbSession,
    type: str | None = None,  # noqa: A002 - the FSD calls this field "type"
    status: str | None = None,
    area_id: int | None = None,
    vehicle: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    count: int | None = None,
    count_min: int | None = None,
    count_max: int | None = None,
    has_alerts: bool | None = None,
    has_unreviewed_alerts: bool | None = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=MAX_PER_PAGE),
) -> SessionPage:
    """FS-706 history with every documented filter.

    `status` and `type` accept a comma-separated list. The Live screen asks for
    "ACTIVE,DEPARTING" in one request, and an equality test against that string
    matches nothing — a filter that silently returns an empty page is worse than no
    filter at all, because the screen looks like "no vehicles are loading".
    """
    query = select(SessionRow)
    if type:
        query = query.where(SessionRow.type.in_(_csv(type)))
    if status:
        query = query.where(SessionRow.status.in_(_csv(status)))
    if area_id is not None:
        query = query.where(SessionRow.area_id == area_id)
    if vehicle:
        query = query.where(SessionRow.vehicle_label.ilike(f"%{vehicle}%"))
    if date_from is not None:
        query = query.where(SessionRow.started_at >= date_from)
    if date_to is not None:
        query = query.where(SessionRow.started_at <= date_to)
    # FS-706's "final count (exact or range)". All three compare the SAME figure —
    # the one an operator would quote, i.e. the correction when one exists and the
    # AI's net otherwise. An earlier version matched the corrected figure for `count`
    # and the raw net for the range, so "final count" meant two different things in
    # one filter bar and a corrected session appeared under one and not the other.
    #
    # SAC-67 extends that same argument by one rank: the figure is now
    # `final_count_sql()`, which puts the highest per-camera tally between the correction
    # and the session's own net. Filtering on the session net alone would mean a
    # two-camera load could not be found by the number printed on its own page — it would
    # be found by the SUM of both cameras' events instead, which is a figure no screen
    # shows and no operator would type.
    final_count = final_count_sql()
    if count is not None:
        query = query.where(final_count == count)
    if count_min is not None:
        query = query.where(final_count >= count_min)
    if count_max is not None:
        query = query.where(final_count <= count_max)
    if has_alerts is not None:
        exists = select(Alert.id).where(Alert.session_id == SessionRow.id).exists()
        query = query.where(exists if has_alerts else ~exists)
    if has_unreviewed_alerts is not None:
        pending = (
            select(Alert.id)
            .where(Alert.session_id == SessionRow.id, Alert.reviewed_at.is_(None))
            .exists()
        )
        query = query.where(pending if has_unreviewed_alerts else ~pending)

    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = (
        db.execute(
            query.order_by(SessionRow.started_at.desc().nullslast(), SessionRow.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        .scalars()
        .all()
    )
    ids = [row.id for row in rows]
    counts = _alert_counts(db, ids)
    integrity = _count_integrity(db, ids)
    unverified = _unverified_sessions(db, ids)
    # SAC-67. One query for the page's per-camera tallies, then the resolution in Python —
    # the SAME function the detail endpoint calls, so a row in the table and the page it
    # opens cannot report different counts for one load.
    resolved = resolve_loads(db, list(rows))
    items = []
    for row in rows:
        summary = SessionSummary.model_validate(_CountedLoad(row, resolved[int(row.id)].count))
        summary.alert_count, summary.unreviewed_alert_count = counts.get(row.id, (0, 0))
        summary.count_integrity = integrity.get(row.id)
        summary.has_unverified_gap = row.id in unverified
        items.append(summary)
    return SessionPage(items=items, page=Page(total=int(total), page=page, per_page=per_page))


def _unverified_sessions(db: Session, session_ids: list[int]) -> set[int]:
    """Which of these sessions have an unwatched window (FS-1103/BR-19).

    One query for the page, like the alert counts: an operator scanning a day of
    loads must be able to see which counts are incomplete without opening each row,
    and a per-row query would make the History screen unusable on a year of data.
    """
    if not session_ids:
        return set()
    # `NOT_VERIFIED`, not `== "UNVERIFIED"`. A gap starts life PENDING, and only the
    # opt-in catch-up worker ever promotes it — so an equality test here meant that on
    # the shipped stack no history row was EVER flagged, while Session detail showed
    # the same gap as an interruption. See recovery.NOT_VERIFIED.
    return {
        int(session_id)
        for session_id in db.execute(
            select(Gap.session_id)
            .where(Gap.session_id.in_(session_ids), Gap.status.in_(NOT_VERIFIED))
            .distinct()
        ).scalars()
        if session_id
    }


def _alert_counts(db: Session, session_ids: list[int]) -> dict[int, tuple[int, int]]:
    """Total and unreviewed alert counts per session, in one query.

    One query rather than one per row: the History screen shows 50 sessions, and
    an N+1 there is the difference between a page that loads and a page that
    times out on a table with a year of loads in it.
    """
    if not session_ids:
        return {}
    rows = db.execute(
        select(
            Alert.session_id,
            func.count(Alert.id),
            func.count(Alert.id).filter(Alert.reviewed_at.is_(None)),
        )
        .where(Alert.session_id.in_(session_ids))
        .group_by(Alert.session_id)
    ).all()
    return {int(sid): (int(total), int(unreviewed)) for sid, total, unreviewed in rows if sid}


#: The SQL twin of `count_integrity.is_count_write_failure`, used only to keep the page's
#: alert read proportional to the loads on it (review Mi3).
#:
#: It must select a superset of nothing and a subset of nothing — it must select exactly what
#: the Python predicate accepts, because a row it drops is a load that stops saying its total
#: is short. `test_alert_surface.py::TestTheSqlNarrowingAndThePythonGuardAgree` pins that over
#: a matrix of rows, so this is one rule expressed twice rather than two rules, which is the
#: distinction the removed `code == "SYSTEM"` copy failed.
_COUNT_WRITE_CLAUSE = and_(
    Alert.code == "SYSTEM",
    or_(
        Alert.extra["fault"].astext == count_integrity.COUNT_WRITE_FAULT,
        Alert.message.startswith(count_integrity.COUNT_WRITE_MESSAGE_PREFIX),
    ),
)


def _count_integrity(db: Session, session_ids: list[int]) -> dict[int, str]:
    """The count-integrity sentence per session, for the sessions that have one.

    FS-305. A count that was decided and could not be written leaves the load's total
    lower than what the cameras counted, and until this existed no screen said so — the
    row was written, `GET /api/alerts` served it, and nothing read it.

    One query for the whole page, like `_alert_counts` above and for the same reason: the
    History screen shows a page of loads and a per-row query there is the difference
    between a page that loads and one that times out on a year of them.

    **There used to be a second `where Alert.code == "SYSTEM"` here, and it is gone.**

    The docstring that shipped with it said the code check in Python "is what the tests pin"
    and that this `where` was therefore free. Both halves were false: a mutation dropping
    the Python check survived the suite twice, and a mutation dropping this `where` survived
    it as well. Two guards for one rule, neither of them pinned, each one's justification
    resting on the other being tested — which is how a rule ends up enforced nowhere.

    So there is one guard now, in `count_integrity.is_count_write_failure`, and
    `test_alert_surface.py` pins it: an alert carrying the count-write marker under another
    code must not put "check the weighbridge" on a load. That is where the guard belongs,
    because that predicate is also called over rows this query never selected — from the
    detail serialiser, and from anything that later reads a load's alerts.

    What the one guard buys: a load's uncertainties never reach this sentence. Those say an
    event inside the count is doubtful; this says the count is missing one. Collapsing them
    would put "check the weighbridge" on every ambiguous crossing, and a mark on every load
    is worth exactly what no mark is worth.

    **The query is bounded again, and this time by one rule with a parity test** (review Mi3).

    The version that shipped selected EVERY alert row for up to `per_page` loads, justified
    by "a load carries a handful". A load with dozens of `UNCERTAIN_CROSSING` rows is the
    assumption breaking, and nothing auto-expires from that table — `useAlerts.ts` already
    calls its own 500-row cap "real rather than theoretical".

    What is NOT done here is what was removed: a second copy of the `code == "SYSTEM"`
    correctness rule, justified by a Python check that no test pinned. `_COUNT_WRITE_CLAUSE`
    below is the same predicate as `count_integrity.is_count_write_failure`, expressed in
    SQL, and `test_alert_surface.py` asserts the two select the same rows over a matrix that
    includes every way they could disagree. One rule, two expressions, and a test that fails
    when they drift — which is the only form of duplication this file will carry, because a
    narrowing that silently drops a genuine count-write row costs the load its sentence, and
    that is the failure the whole area exists to end.

    A `LIMIT` is deliberately not the bound. It would drop rows by arrival order, which on
    this table means dropping a lost sack quietly.
    """
    if not session_ids:
        return {}
    rows = (
        db.execute(select(Alert).where(Alert.session_id.in_(session_ids), _COUNT_WRITE_CLAUSE))
        .scalars()
        .all()
    )
    grouped: dict[int, list[Alert]] = {}
    for row in rows:
        if row.session_id is not None:
            grouped.setdefault(int(row.session_id), []).append(row)
    # Review M3. Ask `count_events` whether the sacks these rows claim to have lost are in
    # fact stored, instead of trusting `extra["resolved_at"]` — a stored *description* of
    # durability, written by a best-effort second transaction that can simply not run.
    #
    # Bounded, and bounded by the thing that makes it rare: it runs only over the loads that
    # have an outstanding count-write row, which on a healthy mill is none of them, and it
    # asks for the specific identities those rows name rather than for a load's events.
    stored = _durable_sacks(db, grouped)
    found = {}
    for session_id, alerts in grouped.items():
        said = count_integrity.sentence(alerts, stored=stored.get(session_id))
        if said is not None:
            found[session_id] = said
    return found


def _durable_sacks(
    db: Session, grouped: dict[int, list[Alert]]
) -> dict[int, set[count_integrity.SackKey]]:
    """Which of the sacks these alerts claim to have lost are actually in `count_events`.

    The read-time half of review M3, and the reason the sentence is now about the count
    rather than about whether one best-effort UPDATE ran.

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


def _event_out(event: CountEvent) -> CountEventOut:
    """One event, with its position in the source video lifted out of `extra`.

    `extra` is a free-form JSONB bag written by the pipeline; it is not part of the
    API contract and must not be handed to a client wholesale, because that publishes
    every internal key the pipeline ever adds. `video_ts` is the one value in it the
    UI is specified to need (FS-805's event list, FS-806's jump-to-event), so it gets
    a named, typed field and the rest stays internal.
    """
    out = CountEventOut.model_validate(event)
    raw = (event.extra or {}).get("video_ts")
    # Defensive: `extra` is JSONB, so a hand-edited row can put anything here, and a
    # bad value must not 500 the whole session page.
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        out.video_ts = float(raw)
    return out


@dataclass(frozen=True)
class _CountedLoad:
    """A session row paired with its resolved count, for one-step validation.

    `SessionSummary.final_count` is required, and a session row has no such column — so
    every payload has to carry the resolved figure INTO validation rather than assign it
    afterwards. Doing it afterwards is what shipped the bug: two of the three handlers
    validated the bare row and never came back for the count, and `/end` reported 0 sacks
    for a load that had counted 12.

    A wrapper rather than a dict of fields, because a hand-written field list is one more
    place a column has to be added twice — and the one that gets forgotten is the new one.
    Everything except `final_count` is delegated, so a field added to the schema keeps
    reading straight off the row.
    """

    row: SessionRow
    final_count: int

    def __getattr__(self, name: str) -> Any:
        # Reached only for names this class does not define, which is every schema field
        # except `final_count`. An attribute the row does not have raises AttributeError,
        # which pydantic reads as "absent" and fills from the schema default — the
        # behaviour `alert_count` and friends already relied on.
        return getattr(self.row, name)


def _summary(db: Session, row: SessionRow) -> SessionSummary:
    """One load's summary, with its count resolved. The only way a handler builds one."""
    return SessionSummary.model_validate(_CountedLoad(row, _resolve_one(db, row).count))


def _session_detail(db: Session, row: SessionRow) -> SessionDetail:
    """The FS-705 payload for one load.

    A function rather than the body of `get_session` because two routes now return it:
    the load's own page, and `POST /api/areas/{id}/loads`, which answers with the load it
    just opened. Building it twice would let the two drift, and the one that drifted would
    be the freshly created load — the payload nobody looks at twice.
    """
    session_id = int(row.id)
    # SAC-67 · FS-503. The load's count, and the cross-check under it, from the one
    # resolution function. `final_count` is what a screen shows; `per_camera` and
    # `consolidated` are what it shows underneath so a disagreement is readable rather
    # than averaged away. Resolved BEFORE validation because the field is required.
    resolved = _resolve_one(db, row)
    detail = SessionDetail.model_validate(_CountedLoad(row, resolved.count))
    detail.per_camera = [
        PerCameraOut(
            camera_id=tally.camera_id,
            camera_name=tally.camera_name,
            net_count=tally.net_count,
            # This camera's own put-on and taken-off. The load page needs them to say
            # "N put on, M taken off" without reaching for the session columns, which on a
            # cross-checked load are the sum of every counting camera's events.
            loaded_count=tally.loaded_count,
            removed_count=tally.removed_count,
            is_highest=tally.is_highest,
            last_count_at=tally.last_count_at,
        )
        for tally in resolved.per_camera
    ]
    detail.consolidated = (
        ConsolidatedOut(
            count=resolved.consolidated.count,
            gap=resolved.consolidated.gap,
            agree=resolved.consolidated.agree,
            note=resolved.consolidated.note,
        )
        if resolved.consolidated is not None
        else None
    )
    # SAC-117 · FS-507. The reconciled breakdown, straight off the stored document the
    # reconciliation wrote. Served beside `per_camera` because with a reconciliation in
    # force those rows are the EVIDENCE for the figure rather than the source of it, and a
    # screen showing them without it would still be explaining the old rule.
    #
    # **Narrowed to the declared fields, not validated whole.** `ReconciledOut` inherits
    # `extra="forbid"`, and this is a JSONB column written by builds of different ages: a
    # document carrying a key this build no longer declares raised an UNCAUGHT
    # `ValidationError` and took the whole load page down with a 500. That happened for real
    # — two fields were tried and withdrawn during SAC-117's review, and every database that
    # had run the intermediate build then served 500 on any reconciled load. The events list
    # twenty lines below already defends against exactly this, for exactly this reason.
    #
    # Dropping unknown keys rather than allowing them: a key this build cannot name is a
    # key it cannot render, so carrying it into the response would put a field on the wire
    # that nothing reads and the client's type does not declare.
    reconciliation = row.reconciliation if isinstance(row.reconciliation, dict) else None
    detail.reconciled = (
        ReconciledOut.model_validate(
            {k: v for k, v in reconciliation.items() if k in ReconciledOut.model_fields}
        )
        if reconciliation is not None
        else None
    )
    total, unreviewed = _alert_counts(db, [session_id]).get(session_id, (0, 0))
    detail.alert_count, detail.unreviewed_alert_count = total, unreviewed
    # Through the same function the list endpoint calls, not a second derivation here. A
    # row in the loads table and the page it opens saying different things about whether
    # one load's total is short is the fault SAC-67 spent a ticket on for the count
    # itself; there is no reason to rebuild it for this.
    detail.count_integrity = _count_integrity(db, [session_id]).get(session_id)
    # LOAD and REMOVE only, and the filter is load-bearing rather than tidy.
    #
    # `count_events` only ever holds LOAD/REMOVE rows now, but an older database may still
    # carry orphan HUMAN/VEHICLE/ANIMAL rows from before the category feature was removed.
    # `CountEventOut.type` is `Literal["LOAD", "REMOVE"]`, so `model_validate` would raise
    # on one of those rows and answer the whole load page 500 — the filter keeps this list
    # to the sack events (FS-805, FS-806's jump-to-event) so a legacy row cannot break it.
    detail.events = [
        _event_out(event)
        for event in db.execute(
            select(CountEvent)
            .where(
                CountEvent.session_id == session_id,
                CountEvent.type.in_(tuple(SACK_EVENT_COLUMN)),
            )
            .order_by(CountEvent.ts)
        ).scalars()
    ]
    detail.corrections = [
        CorrectionOut.model_validate(correction)
        for correction in db.execute(
            select(Correction)
            .where(Correction.session_id == session_id)
            .order_by(Correction.created_at)
        ).scalars()
    ]
    detail.alerts = [
        AlertOut.model_validate(alert)
        for alert in db.execute(
            select(Alert).where(Alert.session_id == session_id).order_by(Alert.started_at)
        ).scalars()
    ]
    detail.gaps = [
        GapOut.model_validate(gap)
        for gap in db.execute(
            select(Gap).where(Gap.session_id == session_id).order_by(Gap.started_at)
        ).scalars()
    ]
    detail.media = [
        MediaOut.model_validate(asset)
        for asset in db.execute(
            select(MediaAsset).where(MediaAsset.session_id == session_id).order_by(MediaAsset.id)
        ).scalars()
    ]
    model = db.get(ModelVersion, row.model_version_id) if row.model_version_id else active_model(db)
    detail.model_version_name = model.name if model else None
    detail.bring_up_model = show_bring_up_banner(model)
    return detail


def _resolve_one(db: Session, row: SessionRow) -> LoadCount:
    """This load's resolved count. Through `resolve_loads` so one load and a page of
    loads run the identical code — a single-row special case is how the two paths would
    come to disagree."""
    return resolve_loads(db, [row])[int(row.id)]


@router.get("/{session_id}", response_model=SessionDetail)
def get_session(session_id: int, db: Session = DbSession) -> SessionDetail:
    row = db.get(SessionRow, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="session not found")
    return _session_detail(db, row)


@router.post("/{session_id}/corrections", response_model=CorrectionOut, status_code=201)
def add_correction(session_id: int, body: CorrectionIn, db: Session = DbSession) -> CorrectionOut:
    """FS-1001 correction flow (FR-1401/FR-1402, BR-23/BR-24).

    Append a correction; the AI's own counts are never touched. Corrections stack
    chronologically rather than replacing one another, so the whole sequence of what
    was decided and when survives — that is FR-1402's audit trail, and it is the
    reason `corrections` is a table and not a column.
    """
    row = db.get(SessionRow, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="session not found")
    if row.status not in ("COMPLETED", "FAILED"):
        # FS-1001 says a correction applies to a COMPLETED session, and the reason is
        # not procedural. `corrected_count` is what every "final count" reader uses —
        # the History filter, the row display, the docket. Setting it while sacks are
        # still going on freezes the quoted figure at a number the load has already
        # passed: the AI's net climbs to 120 and the session reports 92 for ever, with
        # both numbers correct as of different moments and nothing saying so.
        raise HTTPException(
            status_code=409,
            detail=(
                f"session {session_id} is {row.status}; a correction can only be applied "
                "once loading has finished, because it fixes the final count and this "
                "count is still moving"
            ),
        )
    # The figure the operator is overriding, which is the figure they were SHOWN — so it
    # goes through the resolution like every other reader. It was `row.net_count`, which on
    # a load watched by two cameras is the sum of both cameras' events: correcting a load
    # displaying 40 recorded an "original" of 77, a number no screen had ever printed, into
    # the one row whose whole purpose is to say what was changed and from what.
    original = _resolve_one(db, row).count
    correction = Correction(
        session_id=session_id,
        original_net=original,
        corrected_net=body.corrected_net,
        reason=body.reason,
        evidence_ref=body.evidence_ref,
        actor="Operator",
    )
    db.add(correction)
    # Only the display field moves. loaded_count and removed_count are the record
    # of what the system saw and stay put, so the two numbers can be compared.
    # The column is `corrected_count` (TDD §5 DDL); assigning `corrected_net` here
    # created a stray Python attribute that was never written to the database.
    row.corrected_count = body.corrected_net
    db.commit()
    db.refresh(correction)
    return CorrectionOut.model_validate(correction)


def _announce_assignment(settings: Settings, area_id: int | None, session_id: int) -> None:
    """Tell the camera workers which session to commit to (SAC-50).

    The FS-405 Start/End Loading buttons changed the session row and told nobody. A
    worker learns its session id from `session:assign` and holds it in memory, so after
    an operator ended one load and started the next, it kept committing to the session
    they had just closed — observed on the deployed VM as three counts landing in a
    session finalised hours earlier while the open one showed zero.

    `session_id` of 0 means "no session"; the workers already read it that way.

    Best effort on purpose. The committer refuses a closed session regardless (see
    EventCommitter), so a failure here costs promptness, not correctness — and an
    operator pressing End Loading must not get a 500 because Redis blinked.
    """
    from app.core.redisbus import make_redis
    from app.services.session_manager import ASSIGNMENT_CHANNEL

    if area_id is None:
        return
    try:
        make_redis(settings.redis_url).publish(
            ASSIGNMENT_CHANNEL,
            json.dumps(
                {
                    "t": "assign",
                    "area_id": area_id,
                    "session_id": session_id,
                    "vehicle_label": "",
                    "status": "MANUAL",
                    "primary_camera_id": None,
                }
            ),
        )
    except Exception as exc:  # noqa: BLE001 - never fail the operator's button on this
        log.warning("assignment_announce_failed", area_id=area_id, error=str(exc))


@router.post("/{session_id}/end", response_model=SessionSummary)
def end_session(
    session_id: int, db: Session = DbSession, settings: Settings = AppSettings
) -> SessionSummary:
    """FS-405 End Loading — immediate finalization.

    **This is contract §3's "finish", and no `/finish` route exists.** §3 asks for one
    with "alias semantics of the existing /end" and says not to add a second route if
    `/end` already does exactly this. It does, in full: it refuses a load that is already
    COMPLETED or FAILED with a 409, stamps `status`, `ended_at` and `finalized_at` in one
    transaction — which is what makes the database derive `duration_s` — appends the
    MANUAL_END note, and tells the workers to stop committing to this session (SAC-50).
    The Finish button on the prototype does precisely that and nothing else.

    An alias would be a second URL for one state transition, and the next change to
    finalisation would have to be made in both. That is the shape of SAC-62.
    """
    row = db.get(SessionRow, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="session not found")
    if row.status in ("COMPLETED", "FAILED"):
        raise HTTPException(status_code=409, detail=f"session is already {row.status}")
    now = datetime.now(UTC)
    row.status = "COMPLETED"
    row.ended_at = row.ended_at or now
    row.finalized_at = now
    row.notes = [
        *(row.notes or []),
        {"kind": "MANUAL_END", "message": "ended from the dashboard", "at": now.isoformat()},
    ]
    db.commit()
    # SAC-117. The other path to this state — auto-departure through
    # `SqlSessionStore.set_status` — reconciles the cameras here, and this one did not. A
    # load an operator ended with the Finish button therefore reported the highest camera's
    # tally FOREVER while the identical load left to depart on its own reported the
    # reconciled figure. Two paths to one state with different answers is the shape this
    # route's own docstring warns about.
    #
    # Swallowed for the same reason it is swallowed there: the status is already committed
    # and the reconciled figure is a ranked source with a documented NULL fallback, so a
    # failure here leaves a load that still reports a number rather than a truck stuck
    # open over a count refinement.
    #
    # **On its OWN session, not the request's.** Swallowing an exception does not undo the
    # transaction it aborted: a DB error inside `reconcile_session` leaves the caller's
    # transaction in a failed state, and the `db.refresh(row)` below then raises
    # `InFailedSqlTransaction` — a 500 out of the Finish button, after the load has already
    # been committed as COMPLETED. The operator would see a failure, press Finish again and
    # get "409 session is already COMPLETED", with no way forward from the screen. Guarding
    # the call and leaving it on the request's own session is not a guard at all; it just
    # moves where the request dies. `SqlSessionStore._reconcile_cameras` opens its own
    # session for exactly this reason and this copy of the call has to as well.
    try:
        with _reconcile_factory()() as own:
            reconcile_session(
                own,
                int(row.id),
                window_s=settings.pipeline.reconcile_window_s,
                min_singleton_confidence=settings.pipeline.conf_commit,
            )
    except Exception:  # noqa: BLE001 - never fail the finish over a refinement
        log.warning("reconcile_failed", session_id=int(row.id), exc_info=True)
    # After the reconciliation, and on this request's session: the columns were written by
    # another connection, so the row in this identity map is stale by exactly the figure
    # the response is supposed to carry.
    db.refresh(row)
    # Announced AFTER the commit: a worker told to stop before the row is durable could
    # be told to resume by the next assignment and land counts in a session this call
    # is about to close.
    _announce_assignment(settings, row.area_id, 0)
    return _summary(db, row)


start_router = APIRouter(prefix="/api/sessions", tags=["sessions"])
# SAC-66 · contract §3. `POST /api/areas/{id}/loads` is the same action addressed by
# loading point instead of by body, so it lives here beside the function it shares rather
# than in `system.py` with the other `/api/areas` routes. Two routers, one implementation:
# `_open_load` below is the only code that opens a load, because two paths to one state is
# how this project got SAC-62.
area_loads_router = APIRouter(prefix="/api/areas", tags=["sessions"])


def _open_load(db: Session, settings: Settings, *, area_id: int) -> SessionRow:
    """Open a load BY HAND at this loading point, and return the stored row.

    The whole of FS-405 Start Loading: the one-open-load-per-area refusal, the
    MANUAL_START note, and the SAC-50 assignment announcement. Called by
    `POST /api/sessions/start` and by `POST /api/areas/{id}/loads`, which differ only in
    where the area comes from and what they answer with.
    """
    existing = (
        db.execute(
            select(SessionRow).where(
                SessionRow.area_id == area_id,
                SessionRow.type == "LIVE",
                SessionRow.status.in_(OPEN_SESSION_STATUSES),
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"area already has an open session ({existing.id}, {existing.status})",
        )
    now = datetime.now(UTC)
    notes = [
        {"kind": "MANUAL_START", "message": "started from the dashboard", "at": now.isoformat()}
    ]
    row = SessionRow(
        type="LIVE",
        area_id=area_id,
        vehicle_label="Vehicle —",
        status="ACTIVE",
        mode="MANUAL",
        started_at=now,
        notes=notes,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    _announce_assignment(settings, row.area_id, int(row.id))
    return row


@start_router.post("/start", response_model=SessionSummary, status_code=201)
def start_session(
    body: SessionStartIn, db: Session = DbSession, settings: Settings = AppSettings
) -> SessionSummary:
    """FS-405 Start Loading.

    Refuses when the area already has an open session: FS-503 allows exactly one,
    and a second would split one truck's load across two records.
    """
    row = _open_load(db, settings, area_id=body.area_id)
    return _summary(db, row)


@area_loads_router.post("/{area_id}/loads", response_model=SessionDetail, status_code=201)
def start_load_at_area(
    area_id: int,
    body: LoadStartIn | None = None,
    db: Session = DbSession,
    settings: Settings = AppSettings,
) -> SessionDetail:
    """SAC-66 · FS-406 · contract §3. Start a load by hand at this loading point.

    FS-406's first clause is the one this function is arranged to satisfy rather than merely
    to pass: the identical state transition through the identical code. `_open_load` is what
    both this route and `POST /api/sessions/start` call, so they are two ways of addressing
    one action and not two implementations of it — two paths to one state is how this project
    produced SAC-62. The two refusals are FS-406's: the 409 that names the load already open
    here, and the 404 below.

    The same state transition as `POST /api/sessions/start` — literally the same function
    — addressed the way the screens address a loading point. 409 when a load is already
    open here.

    Answers with the full `SessionDetail` rather than a summary because the caller is a
    screen that is about to show the load it just started, including the per-camera
    breakdown; a summary would send it straight back for the detail it was always going to
    need. The body is optional so `POST` with no body at all is a valid Start.
    """
    if db.get(LoadingArea, area_id) is None:
        # 404 rather than the 409 an open load gets: the loading point does not exist, and
        # answering "a load is already open here" about a place that is not there would
        # send somebody looking for a truck.
        raise HTTPException(status_code=404, detail="area not found")
    row = _open_load(db, settings, area_id=area_id)
    return _session_detail(db, row)


# ── Session archive (SAC-59 · FS-1301, FS-1302) ────────────────────────────
#
# Two endpoints. `POST` builds the zip and puts it in the object store; `GET` streams the
# stored object back, building it ONCE on demand if it is not there yet.
#
# The normal producer is neither of these: a load finishing auto-archives itself from the
# camera worker (`camera_worker.SessionArchiver`), so by the time anyone downloads, the zip is
# usually already stored and the GET is a pure stream. The GET's on-demand build is the fallback
# for the two cases where it is not — a download that races the background archive that just
# started, and a load whose worker died before its archive thread finished — so the operator
# always gets the zip rather than a 404 for work that merely had not happened yet. It is
# idempotent by key, so a build racing the auto-archive overwrites its own identical object
# rather than duplicating it. `POST` stays because it still lets an operator force a fresh
# archive after a correction, and answers with what was stored.

archive_router = APIRouter(prefix="/api/sessions", tags=["sessions"])


def _store_or_409(store: ObjectStore | None) -> ObjectStore:
    """The store, or a 409 explaining that there is not one.

    409 rather than 500: an installation with no MinIO is not broken, it just cannot
    offer archives, and the message says which. Never a silent success — an operator
    told "archived" about bytes that went nowhere is the failure this whole project is
    built to avoid.
    """
    if store is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "object storage is not configured — set object_store.enabled in "
                "config.yaml and MINIO_ACCESS_KEY / MINIO_SECRET_KEY in the environment"
            ),
        )
    return store


def _session_or_404(db: Session, session_id: int) -> SessionRow:
    row = db.get(SessionRow, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="session not found")
    return row


@archive_router.post("/{session_id}/archive", response_model=SessionArchiveOut)
def create_session_archive(
    session_id: int,
    db: Session = DbSession,
    settings: Settings = AppSettings,
    store: ObjectStore | None = MaybeObjectStore,
) -> SessionArchiveOut:
    """Build this session's zip and store it in MinIO.

    Idempotent by key: re-archiving overwrites the session's own object rather than
    adding another. That matters after a correction — the archive should be able to be
    refreshed, and two archives for one session would leave "which is current" with no
    answer.

    Allowed on an open session deliberately. A load that has been running for six hours
    is exactly when somebody wants a copy of it, and the manifest records the status, so
    a reader can see it was taken mid-load.
    """
    _session_or_404(db, session_id)
    store = _store_or_409(store)
    try:
        result = archive_session(
            db,
            session_id,
            store=store,
            media_root=settings.media_root,
            compress_level=settings.object_store.compress_level,
            compress_video=settings.object_store.compress_video,
        )
    except ArchiveError as exc:
        # 502: the request was fine and the dependency was not. The session already
        # carries a note saying so, written by `archive_session` before it raised.
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return SessionArchiveOut(
        session_id=session_id,
        key=result.key,
        uri=result.uri,
        size_bytes=result.size,
        videos=result.videos,
        raw_bytes=result.raw_bytes,
    )


@archive_router.get("/{session_id}/archive.zip")
def download_session_archive(
    session_id: int,
    db: Session = DbSession,
    settings: Settings = AppSettings,
    store: ObjectStore | None = MaybeObjectStore,
) -> Response:
    """Stream the session's zip, building it on demand if it is not stored yet.

    A finished load auto-archives itself (`camera_worker.SessionArchiver`), so the object is
    normally already in MinIO and this is a pure stream. When it is NOT — a download racing the
    background archive, or a load whose worker restarted before its archive thread ran — this
    builds it here rather than answering 404 for work that simply had not happened yet. That is
    the owner's requirement: the zip is downloadable whenever, not only after someone POSTs.

    A genuine store fault is still surfaced, not hidden: `exists` and the on-demand build both
    raise `ObjectStoreError` on an unreachable MinIO, which becomes a 502 — "the store is down",
    a different answer from "no archive yet". The build is idempotent by key, so racing the
    auto-archive overwrites an identical object rather than duplicating it.
    """
    _session_or_404(db, session_id)
    store = _store_or_409(store)
    key = archive_key(session_id)
    try:
        if not store.exists(key):
            # Lazy fallback: build-and-store now. Reuses `archive_session` — the same builder the
            # POST and the auto-archiver call — so there is one zip format and one store path, not
            # a second one that could drift. It writes the object before the row, so a failed put
            # leaves no download pointing at nothing.
            archive_session(
                db,
                session_id,
                store=store,
                media_root=settings.media_root,
                compress_level=settings.object_store.compress_level,
                compress_video=settings.object_store.compress_video,
            )
        payload = store.get(key)
    except ArchiveError as exc:
        # The build was attempted and the dependency failed. 502: the request was fine, MinIO
        # was not — and `archive_session` has already noted the failure on the session row.
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ObjectStoreError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    name = f"session-{session_id:06d}.zip"
    return Response(
        content=payload,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Content-Length": str(len(payload)),
        },
    )
