"""What a load's count IS — the one rule, in one place (SAC-67, FS-506, FS-503).

FS-506 is this module's ranking and its two renderings. FS-505 is the per-camera tally rank 2
reads and `record_camera_count` writes, further down. FS-503 stays cited because the single
figure this resolves to is what makes its rule true across several cameras.

A load has three possible sources for its figure and they are ranked, not merged:

1. **an operator correction** (`sessions.corrected_count`) — a person counted by hand
   and decided; nothing outranks that (FS-1001);
2. **the highest per-camera tally** (`session_camera_counts.net_count`) — the
   cross-check, when more than one camera watched the same bed;
3. **the session's own counters** (`sessions.net_count`) — every load taken before
   per-camera tallies existed, and every load watched by a single camera.

Rule 3 is not a legacy nicety, it is the reason this resolves rather than reads. Every
load that finished before this build has NO rows in `session_camera_counts`, and that
absence means "no per-camera evidence" — never "this load counted nothing". A resolution
that read the per-camera table alone would turn a year of history into zeros.

**Why the HIGHEST and not an average or the primary's.** A camera undercounts when a
sack passes behind a worker or leaves the frame early; a camera does not invent a sack
that was never carried. So a disagreement between two tallies is nearly always a miss by
the lower one, and the higher figure is closer to the truth. The lower one is always
reported alongside with the gap named, because a gap that widens over days is how a mill
learns a camera needs moving — averaging would destroy exactly that signal, and an
average of a good camera and a half-blocked one is a number no camera saw.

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

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import Camera, CountEvent, SessionCameraCount, SessionRow

#: Sack event type → the `session_camera_counts` column it increments.
#:
#: A deliberate copy of the two sack entries in `events.COUNTER_COLUMN` rather than an
#: import of it: `events` imports THIS module to do the per-camera write, so importing it
#: back would be a cycle. `test_load_counts.py` asserts the two mappings agree on both
#: keys, so a rename in either place fails a test instead of silently leaving the
#: per-camera tally frozen while the session counter climbs.
#:
#: HUMAN/VEHICLE/ANIMAL are absent on purpose. They are one-per-individual presence
#: events (SAC-41), not sack movements, and a per-camera row created by one of them would
#: be a camera that "counted" with a tally of zero — which would then make a
#: single-counting-camera load look like a two-camera cross-check and put a fabricated
#: agreement on the screen.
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
    """A load's count, and which of the three sources produced it."""

    count: int
    #: Which rule won. Carried because "412 from a correction" and "412 because both
    #: cameras said so" are different claims, and a caller that has to re-derive which
    #: one applied would be re-deriving the ranking this module exists to own.
    source: Literal["correction", "cameras", "session"]
    #: Highest first. Empty for every load with no per-camera evidence.
    per_camera: tuple[PerCameraCount, ...]
    consolidated: Consolidation | None


def resolve_load_count(
    *,
    corrected_count: int | None,
    session_net: int,
    tallies: Sequence[CameraTally] = (),
) -> LoadCount:
    """The load's count, by the ranking at the top of this module.

    Pure: three inputs, no database, no ORM row. That is what lets the fallback be
    proved against a session row created the old way — with no per-camera rows at all —
    rather than against one this build wrote and would agree with by construction.

    `tallies` may arrive in any order; the ordering of the result is decided here so no
    caller can present a different winner.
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
            consolidated = _consolidate(ranked, corrected=corrected_count)

    # The ranking, and the only place it is written down in Python.
    if corrected_count is not None:
        return LoadCount(
            count=int(corrected_count),
            source="correction",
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


def _consolidate(ranked: Sequence[CameraTally], *, corrected: int | None = None) -> Consolidation:
    """The cross-check sentence, for two or more tallies sorted highest first.

    `corrected` is passed in because the sentence has to know whether the figure it is
    explaining is the one the load actually reports. `note` is documented as shown
    verbatim on every surface, and the disagreement wording says the load "uses the
    higher" camera figure — which stops being true the moment an operator corrects the
    load: a compliant screen then printed "Using the higher: a camera misses a sack" next
    to a count that came from neither camera.

    So when a correction is in force the camera facts are reported unchanged — the gap is
    still the gap, and a widening one is still how a mill learns a camera needs moving —
    and only the clause about which figure the load uses is replaced. Suppressing the whole
    note instead would have hidden the disagreement, which is the thing the mill asked to
    be able to see.
    """
    highest, lowest = ranked[0].net_count, ranked[-1].net_count
    gap = highest - lowest
    if gap == 0:
        # "Both" only when there are exactly two of them. The prototype's wording, kept
        # verbatim for that case because it is the case the mill has, and generalised
        # rather than left to say "both" about three cameras.
        who = "Both cameras" if len(ranked) == 2 else f"All {len(ranked)} cameras"
        note = f"{who} counted {highest:,} — they agree."
        if corrected is not None:
            note = f"{note} This load's count is a correction entered by hand."
    elif corrected is not None:
        note = (
            f"{gap:,} apart. This load's count is a correction entered by hand, so "
            "neither camera's figure is being used."
        )
    else:
        note = f"{gap:,} apart. Using the higher: a camera misses a sack, it does not invent one."
    return Consolidation(count=highest, gap=gap, agree=gap == 0, note=note)


def final_count_sql() -> ColumnElement[int]:
    """The same ranking as a SQL expression over `sessions`.

    Exists for the one caller that cannot resolve in Python: the FS-706 history filter
    evaluates "final count" across every load in the database and returns one page, so
    the figure has to be computable inside the WHERE clause. Everything that has its rows
    in hand calls `resolve_load_count` instead.

    `COALESCE` IS the ranking here — the scalar subquery is NULL exactly when a load has
    no per-camera rows, which is the fallback case, so the three arguments are the three
    sources in order. A load that has per-camera rows and no correction resolves to the
    highest of them, which is the same arithmetic `resolve_load_count` performs and is
    pinned to it by test.
    """
    highest_per_camera = (
        select(func.max(SessionCameraCount.net_count))
        .where(SessionCameraCount.session_id == SessionRow.id)
        .correlate(SessionRow)
        .scalar_subquery()
    )
    return func.coalesce(SessionRow.corrected_count, highest_per_camera, SessionRow.net_count)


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
        # OUTER join: `session_camera_counts.camera_id` is RESTRICT so a tally cannot
        # outlive its camera today, but a tally that lost its name must still be counted.
        # Dropping the row would silently lower a load's figure, which is the one
        # outcome this module exists to prevent.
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
