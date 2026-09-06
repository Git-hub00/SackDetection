"""What a load's count IS — the one rule, in one place (SAC-67, FS-506, FS-503).

FS-506 is this module's ranking and its two renderings. FS-505 is the per-camera tally rank 2
reads and `record_camera_count` writes, further down. FS-503 stays cited because the single
figure this resolves to is what makes its rule true across several cameras.

A load has four possible sources for its figure and they are ranked, not merged:

1. **an operator correction** (`sessions.corrected_count`) — a person counted by hand
   and decided; nothing outranks that (FS-1001);
2. **the reconciled count** (`sessions.reconciled_count`, SAC-117/FS-507) — the two
   cameras' events grouped into one cluster per distinct physical sack and counted once
   each (`services/reconcile.py`). Outranks the tally comparison below because it is a
   reconciliation and that is a heuristic: see the note on the highest, which is now the
   fallback for loads this could not be computed for rather than the rule;
3. **the highest per-camera tally** (`session_camera_counts.net_count`) — the
   cross-check, when more than one camera watched the same bed;
4. **the session's own counters** (`sessions.net_count`) — every load taken before
   per-camera tallies existed, and every load watched by a single camera.

Rule 3 is not a legacy nicety, it is the reason this resolves rather than reads. Every
load that finished before this build has NO rows in `session_camera_counts`, and that
absence means "no per-camera evidence" — never "this load counted nothing". A resolution
that read the per-camera table alone would turn a year of history into zeros.

**Why the HIGHEST, and why it is no longer the top rule.** The argument for it was that
a camera undercounts when a sack passes behind a worker but never invents a sack that was
not carried — so the higher of two tallies is closer to the truth. The first half holds;
the second needs precision to be exactly 1.0, which no real detector has. A camera DOES
sometimes count a sack twice, and against that the highest-total rule crowns whichever
camera erred upward. That is true of any counting model, not just the one this was written
against (measured ~0.83 precision); a better model changes how often it bites, not whether
the rule is sound. SAC-117 therefore puts the reconciled count above it: rank
2 counts distinct sacks instead of comparing totals, and needs no assumption about which
direction a camera errs.

The highest remains rank 3, unchanged, as the fallback for every load the reconciliation
could not be computed for — one camera, an upload, or any load that finished before
SAC-117. For those the old argument is still the best available one. Either way the lower
tally is always reported alongside with the gap named, because a gap that widens over days
is how a mill learns a camera needs moving — averaging would destroy exactly that signal,
and an average of a good camera and a half-blocked one is a number no camera saw.

**Why `sessions.net_count` is not simply overwritten with the resolved figure.** It keeps
its documented meaning: the count of LOAD minus REMOVE events on this session, which is
the FS-1101 invariant recovery rebuilds from the event log. With two cameras committing,
that total is the sum of both cameras' events and is *not* the number of sacks on the
truck — which is precisely why the resolution exists and why the per-camera rows are the
thing it reads.

**Two renderings, one rule.** `resolve_load_count` is the rule in Python and
`final_count_sql` is the same rule as a SQL expression, needed because the history filter
must evaluate it across every load in the database without loading them. They are two
renderings of one ranking and `tests/test_load_counts.py` drives the same rows through
both and asserts they agree, for every shape including the fallback and a tie. Nothing
else may re-derive this ordering; call one of these two.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import Camera, CountEvent, SessionCameraCount, SessionRow
from app.services import reconcile as reconcile_mod

#: Sack event type → the `session_camera_counts` column it increments.
#:
#: A deliberate copy of `events.COUNTER_COLUMN` rather than an import of it: `events`
#: imports THIS module to do the per-camera write, so importing it back would be a cycle.
#: `test_load_counts.py` asserts the two mappings agree, so a rename in either place fails
#: a test instead of silently leaving the per-camera tally frozen while the session counter
#: climbs.
SACK_EVENT_COLUMN: dict[str, str] = {"LOAD": "loaded_count", "REMOVE": "removed_count"}

#: The UNIQUE that makes the per-camera write an upsert rather than a race. Named rather
#: than inferred from the column list so the ON CONFLICT targets the constraint the
#: migration actually created (see `tables.SessionCameraCount`).
CAMERA_COUNT_CONSTRAINT = "uq_session_camera_counts_session_camera"


@dataclass(frozen=True)
class CameraTally:
    """One camera's own tally on one load, as stored.

    All three counts are THIS CAMERA's, never a session total. On a load watched by two
    cameras the session columns hold the sum of both cameras' events — 77 for a truck that
    took 40 — so a caller that reached for `sessions.loaded_count` to say "77 put on, 0
    taken off" underneath a headline of 40 would be stating, in the same breath, that 37
    sacks came back off a truck nothing came off. These are the figures that make that
    sentence true.
    """

    camera_id: int
    camera_name: str
    net_count: int
    #: This camera's own +1s and -1s. Defaulted so a caller that only cares about the
    #: comparison (the resolution itself compares `net_count` alone) need not supply them;
    #: every reader that displays them reads all three off the same stored row.
    loaded_count: int = 0
    removed_count: int = 0
    last_count_at: datetime | None = None


@dataclass(frozen=True)
class PerCameraCount:
    """A tally with its place in the comparison decided.

    `loaded_count`/`removed_count`/`net_count` are all this ONE camera's, and the screen
    that shows "put on" and "taken off" beside a cross-checked load's headline must take
    them from the winning row here rather than from the session columns — see `CameraTally`.
    """

    camera_id: int
    camera_name: str
    net_count: int
    loaded_count: int
    removed_count: int
    last_count_at: datetime | None
    #: True for every camera holding the highest tally — plural on purpose. When two
    #: cameras agree they are both the load's figure, and picking one of them to crown
    #: would tell the operator a comparison came out one-sided when it did not.
    is_highest: bool


@dataclass(frozen=True)
class Consolidation:
    """What the cameras on one truck agree and disagree about.

    Only ever built for TWO OR MORE tallies. With one camera there is no cross-check, and
    a panel reporting "1 camera, 0 apart, they agree" would claim a corroboration that
    never happened — which is worse than saying nothing, because it reads as confirmation.
    """

    count: int
    #: Highest minus lowest. Zero when they agree.
    gap: int
    agree: bool
    #: The sentence shown verbatim on every surface. Server-side so the load's page, the
    #: dashboard card and the count sheet cannot word the same disagreement differently.
    note: str


@dataclass(frozen=True)
class LoadCount:
    """A load's count, and which of the four sources produced it."""

    count: int
    #: Which rule won. Carried because "412 from a correction" and "412 because both
    #: cameras said so" are different claims, and a caller that has to re-derive which
    #: one applied would be re-deriving the ranking this module exists to own.
    #:
    #: ``reconciled`` is SAC-117's rank 2 — each distinct sack counted once across the
    #: cameras. ``cameras`` is the older rank 3, the highest single tally. The two are kept
    #: apart precisely because they can differ: one word for both would tell an operator a
    #: number was reconciled when it was in fact the larger of two guesses.
    source: Literal["correction", "reconciled", "cameras", "session"]
    #: Highest first. Empty for every load with no per-camera evidence.
    per_camera: tuple[PerCameraCount, ...]
    consolidated: Consolidation | None


def resolve_load_count(
    *,
    corrected_count: int | None,
    session_net: int,
    tallies: Sequence[CameraTally] = (),
    reconciled_count: int | None = None,
) -> LoadCount:
    """The load's count, by the ranking at the top of this module.

    Pure: three inputs, no database, no ORM row. That is what lets the fallback be
    proved against a session row created the old way — with no per-camera rows at all —
    rather than against one this build wrote and would agree with by construction.

    `tallies` may arrive in any order; the ordering of the result is decided here so no
    caller can present a different winner.

    `reconciled_count` defaults to ``None`` so every existing caller keeps its present
    behaviour exactly — a load with no reconciliation resolves by the same three rules it
    always did. It ranks between the correction and the highest tally, and the per-camera
    rows are still reported alongside it: the reconciliation decides the FIGURE, and the
    tallies remain the evidence and still carry the disagreement an operator reads.
    """
    ranked = sorted(tallies, key=lambda tally: (-tally.net_count, tally.camera_id))
    per_camera: tuple[PerCameraCount, ...] = ()
    consolidated: Consolidation | None = None

    if ranked:
        highest = ranked[0].net_count
        per_camera = tuple(
            PerCameraCount(
                camera_id=tally.camera_id,
                camera_name=tally.camera_name,
                net_count=tally.net_count,
                loaded_count=tally.loaded_count,
                removed_count=tally.removed_count,
                last_count_at=tally.last_count_at,
                is_highest=tally.net_count == highest,
            )
            for tally in ranked
        )
        if len(ranked) >= 2:
            consolidated = _consolidate(
                ranked, corrected=corrected_count, reconciled=reconciled_count
            )

    # The ranking, and the only place it is written down in Python.
    if corrected_count is not None:
        return LoadCount(
            count=int(corrected_count),
            source="correction",
            per_camera=per_camera,
            consolidated=consolidated,
        )
    if reconciled_count is not None:
        return LoadCount(
            count=int(reconciled_count),
            source="reconciled",
            per_camera=per_camera,
            consolidated=consolidated,
        )
    if ranked:
        return LoadCount(
            count=int(ranked[0].net_count),
            source="cameras",
            per_camera=per_camera,
            consolidated=consolidated,
        )
    return LoadCount(count=int(session_net), source="session", per_camera=(), consolidated=None)


def _consolidate(
    ranked: Sequence[CameraTally],
    *,
    corrected: int | None = None,
    reconciled: int | None = None,
) -> Consolidation:
    """The cross-check sentence, for two or more tallies sorted highest first.

    **`corrected` and `reconciled` are both passed in, for one reason.** This `note` is
    documented as shown verbatim on every surface, and its wording asserts WHICH RULE
    produced the load's figure. That claim stops being true the moment a rule above the
    tallies applies — so the sentence has to know about every such rule or it will describe
    somebody else's number.

    Each was learned the hard way and each cost a review round:

    * A **correction** made "Using the higher: a camera misses a sack" appear next to a count
      that came from neither camera.
    * A **reconciliation** made "Both cameras counted 5 — they agree" appear beside a figure of
      6. Both cameras really did count 5 and they really did agree; the load's count is
      simply not either of those numbers, so a sentence asserting agreement reads as
      confirmation of a figure nothing confirmed. That went out in the downloadable archive
      — the artefact this code says "outlives the dashboard" — for two rounds.

    In both cases the camera FACTS are reported unchanged: the gap is still the gap, and a
    widening one is still how a mill learns a camera needs moving. Only the clause about
    which figure the load uses is replaced. Suppressing the note would hide the disagreement,
    which is the thing the mill asked to be able to see.

    A correction outranks a reconciliation (FS-506 rank 1 over rank 2), so it is tested first.
    """
    highest, lowest = ranked[0].net_count, ranked[-1].net_count
    gap = highest - lowest
    # "Both" only when there are exactly two of them. The prototype's wording, kept verbatim
    # for that case because it is the case the mill has, and generalised rather than left to
    # say "both" about three cameras.
    who = "Both cameras" if len(ranked) == 2 else f"All {len(ranked)} cameras"
    # The camera facts, worded exactly as they were before the reconciliation existed. The
    # first attempt at this rewrote them too and broke the pin on the correction sentence —
    # operator text that has been through review is not restructured as a side effect of
    # adding a case to it.
    facts = f"{who} counted {highest:,} — they agree." if gap == 0 else f"{gap:,} apart."
    if corrected is not None:
        note = (
            f"{facts} This load's count is a correction entered by hand."
            if gap == 0
            else f"{facts} This load's count is a correction entered by hand, so "
            "neither camera's figure is being used."
        )
    elif reconciled is not None:
        # The new case. `{gap} apart` and `they agree` are both still true of the CAMERAS,
        # and the clause about which figure the load uses is the only thing replaced — the
        # rule this note asserts has to be the rule that produced the figure.
        #
        # SAC-119 instance 7. The trailing clause used to be unconditional, and two cameras
        # that each counted 5 reconciling to 5 read "…counted once each, which is neither
        # camera's own total" — false in the GOOD case, the one where every sack was seen by
        # both cameras, and it travelled into the downloadable archive manifest. It is now
        # said only where it is true: where the reconciled figure is no tally on this load.
        aside = ""
        if reconciled not in {tally.net_count for tally in ranked}:
            whose = "neither camera's" if len(ranked) == 2 else "no camera's"
            aside = f", which is {whose} own total"
        note = (
            f"{facts} This load's count is {reconciled:,} — the sacks matched across the "
            f"cameras and counted once each{aside}."
        )
    elif gap == 0:
        note = facts
    else:
        note = f"{facts} Using the higher: a camera misses a sack, it does not invent one."
    return Consolidation(count=highest, gap=gap, agree=gap == 0, note=note)


def final_count_sql() -> ColumnElement[int]:
    """The same ranking as a SQL expression over `sessions`.

    Exists for the one caller that cannot resolve in Python: the FS-706 history filter
    evaluates "final count" across every load in the database and returns one page, so
    the figure has to be computable inside the WHERE clause. Everything that has its rows
    in hand calls `resolve_load_count` instead.

    `COALESCE` IS the ranking here — the scalar subquery is NULL exactly when a load has
    no per-camera rows, which is the fallback case, so the four arguments are the four
    sources in order. A load that has per-camera rows and no correction resolves to the
    highest of them, which is the same arithmetic `resolve_load_count` performs and is
    pinned to it by test.

    `reconciled_count` (SAC-117) is a plain nullable column and so needs no subquery: NULL
    on every load that was never reconciled, which makes it fall through to the tally rule
    at exactly the point the Python does. Storing that figure rather than deriving it here
    is what keeps this expression a COALESCE at all — pairwise event matching is not
    something a WHERE clause can do, and a history page that filtered on a different
    number than the load pages it links to would be worse than no filter.
    """
    highest_per_camera = (
        select(func.max(SessionCameraCount.net_count))
        .where(SessionCameraCount.session_id == SessionRow.id)
        .correlate(SessionRow)
        .scalar_subquery()
    )
    return func.coalesce(
        SessionRow.corrected_count,
        SessionRow.reconciled_count,
        highest_per_camera,
        SessionRow.net_count,
    )


def load_tallies(db: Session, session_ids: Iterable[int]) -> dict[int, list[CameraTally]]:
    """Every per-camera tally for these loads, in ONE query, keyed by session id.

    One query for the whole page rather than one per load, the same way the alert counts
    and the unverified-gap flags are fetched: a day total is a sum over dozens of loads
    and a per-load round trip there is the difference between a dashboard that loads and
    one that times out on a year of history.

    A load with no tallies is absent from the result rather than present with an empty
    list, and callers use `.get(id, [])` — the absence is the fallback signal and giving
    it a key would make "no per-camera evidence" indistinguishable from a lookup miss.
    """
    ids = [int(session_id) for session_id in session_ids]
    if not ids:
        return {}
    rows = db.execute(
        select(
            SessionCameraCount.session_id,
            SessionCameraCount.camera_id,
            SessionCameraCount.net_count,
            # Read alongside the net rather than derived from it: `net_count` is the
            # database's own GENERATED subtraction of these two, so taking all three off one
            # row is what keeps the three figures on the screen consistent with each other.
            SessionCameraCount.loaded_count,
            SessionCameraCount.removed_count,
            SessionCameraCount.last_count_at,
            Camera.name,
        )
        # OUTER join: since SAC-124 `session_camera_counts.camera_id` has no foreign key, so a
        # tally OUTLIVES its camera — removing a camera keeps the count it made. A tally that
        # lost its name must still be counted; dropping the row would silently lower a load's
        # figure, which is the one outcome this module exists to prevent. The name falls back
        # to "Camera <id>" below.
        .outerjoin(Camera, Camera.id == SessionCameraCount.camera_id)
        .where(SessionCameraCount.session_id.in_(ids))
    ).all()
    out: dict[int, list[CameraTally]] = {}
    for session_id, camera_id, net_count, loaded, removed, last_count_at, camera_name in rows:
        out.setdefault(int(session_id), []).append(
            CameraTally(
                camera_id=int(camera_id),
                camera_name=camera_name or f"Camera {camera_id}",
                net_count=int(net_count),
                loaded_count=int(loaded),
                removed_count=int(removed),
                last_count_at=last_count_at,
            )
        )
    return out


def resolve_loads(db: Session, rows: Sequence[SessionRow]) -> dict[int, LoadCount]:
    """`resolve_load_count` for a page of loads, with one query for their tallies.

    The convenience every read path uses, so that a screen showing a list of loads and a
    screen showing one load are running the identical resolution over the identical rows.
    """
    tallies = load_tallies(db, [row.id for row in rows])
    return {
        int(row.id): resolve_load_count(
            corrected_count=row.corrected_count,
            session_net=int(row.net_count),
            tallies=tallies.get(int(row.id), []),
            # SAC-117. Read off the row rather than recomputed per read: the figure was
            # settled when the load finalised, and re-clustering a year of events on every
            # history page would be the cost that made this a stored column.
            reconciled_count=row.reconciled_count,
        )
        for row in rows
    }


def record_camera_count(
    db: Session, *, session_id: int, camera_id: int, event_type: str, ts: datetime
) -> bool:
    """Add this camera's +1 to its own tally for this load. Returns whether it applied.

    FS-505's write, and the three clauses of it this function is shaped by: the same
    transaction as the count event and the session counter, an upsert onto the table's own
    UNIQUE rather than a read-then-insert, and nothing written at all for an event that is
    not a sack movement or for a draft with no camera.

    **Called inside the caller's transaction and it commits nothing.** That is the whole
    design: the per-camera tally, the session counter and the `count_events` row land
    together or not at all (see `events.EventCommitter.commit`). A per-camera write in a
    transaction of its own could be rolled back while the session total stood, and a
    cross-check that can lag the total it is checking is two numbers for one thing —
    exactly the fault the prototype was built to expose.

    An UPSERT rather than select-then-insert, targeting the table's own UNIQUE: two
    workers committing the first count for one camera at the same moment would otherwise
    both find no row and both insert, and the constraint would turn one of their counts
    into a failed commit.

    Returns False for an event type that is not a sack movement and for a draft with no
    camera (an upload or a catch-up replay over a file — no camera produced those
    frames), so the caller can tell "nothing to record" from "recorded".
    """
    column = SACK_EVENT_COLUMN.get(event_type)
    if column is None:
        return False
    increment = getattr(SessionCameraCount, column)
    db.execute(
        pg_insert(SessionCameraCount)
        .values(
            session_id=session_id,
            camera_id=camera_id,
            # `net_count` is a GENERATED column and is deliberately never named here;
            # the database derives it, so the per-camera figure the consolidation
            # compares cannot be an application's arithmetic.
            **{column: 1},
            last_count_at=ts,
        )
        .on_conflict_do_update(
            constraint=CAMERA_COUNT_CONSTRAINT,
            # In DO UPDATE the bare column is the EXISTING row's value, so this is
            # "+1 to whatever is stored", evaluated by the database under the row lock
            # rather than read into Python and written back.
            set_={column: increment + 1, "last_count_at": ts},
        )
    )
    return True


def restore_camera_counts_from_events(db: Session, session_id: int) -> None:
    """Rebuild this load's per-camera tallies from its event log (FS-1101).

    Called from `events.restore_counters_from_events`, in that function's transaction and
    for its stated reason: a session row half-derived from the event log and half
    remembered from before a crash is a row nobody can tell which half of. Restoring the
    session counters while leaving the per-camera tallies as they were would do exactly
    that one level down — the load's own total rebuilt from events, the cross-check under
    it still holding whatever survived.

    Delete-then-insert rather than a merge, because the event log is the source of truth
    being restored TO: a surviving tally for a camera whose events are gone is not
    evidence of anything, and reconciling it row by row would leave the outcome depending
    on which rows happened to survive.
    """
    db.execute(delete(SessionCameraCount).where(SessionCameraCount.session_id == session_id))
    rows = db.execute(
        select(
            CountEvent.camera_id,
            func.count().filter(CountEvent.type == "LOAD"),
            func.count().filter(CountEvent.type == "REMOVE"),
            func.max(CountEvent.ts),
        )
        .where(
            CountEvent.session_id == session_id,
            CountEvent.camera_id.is_not(None),
            CountEvent.type.in_(tuple(SACK_EVENT_COLUMN)),
        )
        .group_by(CountEvent.camera_id)
    ).all()
    for camera_id, loaded, removed, last_ts in rows:
        db.add(
            SessionCameraCount(
                session_id=session_id,
                camera_id=int(camera_id),
                loaded_count=int(loaded),
                removed_count=int(removed),
                last_count_at=last_ts,
            )
        )


def reconcile_session(
    db: Session,
    session_id: int,
    *,
    window_s: float = reconcile_mod.DEFAULT_WINDOW_S,
    min_singleton_confidence: float = reconcile_mod.DEFAULT_MIN_SINGLETON_CONFIDENCE,
) -> reconcile_mod.Reconciliation | None:
    """Reconcile one load's cameras into a distinct-sack count, and store it (SAC-117).

    Reads the load's own `count_events` — the durable record recovery rebuilds from, not
    the cached counters — groups them into one cluster per physical sack, and writes
    `sessions.reconciled_count` / `sessions.reconciliation`. Returns what it stored, or
    ``None`` when there was nothing to reconcile.

    **A load with fewer than two cameras leaves both columns untouched, deliberately.**
    Writing 0, or writing the single camera's figure, would both be claims: the first that
    the load reconciled to nothing, the second that a cross-check happened. NULL is the
    honest value and it is what makes the ranking in this module fall through to the
    highest-tally rule for exactly the loads that rule is still right for.

    Idempotent: it derives everything from the event rows, so running it again on an
    unchanged load stores the same figure. That is what lets it be called on finalise and
    also re-run later — after a catch-up replay lands late events, say — without the count
    depending on how many times it ran.
    """
    rows = db.execute(
        select(
            CountEvent.camera_id,
            CountEvent.type,
            CountEvent.ts,
            CountEvent.confidence,
            CountEvent.extra,
        )
        # A NULL camera_id is an upload or offline replay: no camera owns it, so it cannot
        # take part in a cross-camera reconciliation and is excluded rather than bucketed
        # under a synthetic id that would corroborate itself.
        .where(CountEvent.session_id == session_id, CountEvent.camera_id.is_not(None))
        .where(CountEvent.type.in_(tuple(SACK_EVENT_COLUMN)))
    ).all()

    events: list[reconcile_mod.CrossingEvent] = []
    for camera_id, event_type, ts, confidence, extra in rows:
        crossing = (extra or {}).get("crossing") if isinstance(extra, dict) else None
        position: tuple[float, float] | None = None
        if isinstance(crossing, dict):
            x, y = crossing.get("x"), crossing.get("y")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                position = (float(x), float(y))
        events.append(
            reconcile_mod.CrossingEvent(
                camera_id=int(camera_id),
                type=event_type,
                # Epoch seconds off the stored system-clock timestamp (DR-104), which is
                # the one time base every camera shares and therefore the only one two
                # cameras can be compared on.
                ts=ts.timestamp(),
                confidence=float(confidence),
                position=position,
            )
        )

    result = reconcile_mod.reconcile(
        events, window_s=window_s, min_singleton_confidence=min_singleton_confidence
    )
    if result is None:
        return None
    db.execute(
        update(SessionRow)
        .where(SessionRow.id == session_id)
        .values(reconciled_count=result.net, reconciliation=result.as_json())
    )
    db.commit()
    return result
