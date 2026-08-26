"""PostgreSQL implementation of :class:`app.services.sessions.SessionStore`.

Every method is one statement in one transaction, and the two that could lose
data under concurrency say so explicitly:

* **Label allocation (FS-401)** is a single ``INSERT … ON CONFLICT DO UPDATE …
  RETURNING`` so two areas allocating in the same millisecond cannot both get
  "Vehicle 4". A read-then-write would hand the same label to both.
* **Note appending** uses the ``||`` jsonb operator inside the ``UPDATE``, so
  concurrent notes concatenate instead of one overwriting the other. Reading the
  array into Python and writing it back would silently drop notes — including
  the "count may be incomplete" note that makes a bad count visible.

``set_primary_camera`` clears the flag from every other camera in the area in the
same transaction, because FS-501's guarantee ("exactly one Primary commits") is a
data invariant, not a convention: two primaries double-count every sack.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime

import structlog
from sqlalchemy import Text, cast, literal, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, sessionmaker

from app.core.timebase import utc_from_ts
from app.models import Alert, Camera, Gap, SessionRow
from app.services import counts
from app.services import reconcile as reconcile_mod
from app.services.alerts import CATALOGUE
from app.services.model_stamp import active_model_id
from app.services.sessions import (
    ACTIVE,
    DEPARTING,
    BlindWindow,
    OpenSessionSpec,
    SessionAlert,
    SessionNote,
)

log = structlog.get_logger("session-store")

VEHICLE_LABEL_COUNTER_PREFIX = "vehicle_label_counter:"

_ALLOCATE_LABEL_SQL = text(
    """
    INSERT INTO system_state (key, value, updated_at)
    VALUES (:key, jsonb_build_object('n', 1), now())
    ON CONFLICT (key) DO UPDATE
       SET value = jsonb_set(
               COALESCE(system_state.value, '{}'::jsonb),
               '{n}',
               to_jsonb(COALESCE((system_state.value->>'n')::int, 0) + 1)
           ),
           updated_at = now()
    RETURNING (value->>'n')::int AS n
    """
)


@dataclass(frozen=True)
class AreaBootstrap:
    """What a coordinator needs from the database to start up."""

    area_id: int
    camera_ids: tuple[int, ...]
    primary_camera_id: int | None
    open_session_id: int | None
    open_session_status: str | None
    open_session_label: str | None


class SqlSessionStore:
    """Implements the ``SessionStore`` protocol against the TDD §5 schema."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        reconcile_window_s: float = reconcile_mod.DEFAULT_WINDOW_S,
        reconcile_min_confidence: float = reconcile_mod.DEFAULT_MIN_SINGLETON_CONFIDENCE,
    ) -> None:
        self._factory = session_factory
        # SAC-117. Defaulted from the reconcile module rather than required, so every
        # existing construction site — and every test that builds a store with one
        # argument — keeps working unchanged. The worker passes the configured values
        # (`pipeline.reconcile_window_s`, `pipeline.conf_commit`).
        self._reconcile_window_s = reconcile_window_s
        self._reconcile_min_confidence = reconcile_min_confidence

    # ---------------------------------------------------------------- FS-401

    def allocate_vehicle_label(self, local_day: date) -> str:
        """Next ``Vehicle N`` for ``local_day``, allocated atomically.

        The counter is keyed by the **plant-local** calendar day the caller
        passes in, which is what makes labels reset daily (FS-401) without a
        scheduled job — and without resetting mid-shift the way a UTC day would
        in a UTC+05:30 plant.
        """
        key = f"{VEHICLE_LABEL_COUNTER_PREFIX}{local_day.isoformat()}"
        with self._factory() as session:
            number = session.execute(_ALLOCATE_LABEL_SQL, {"key": key}).scalar_one()
            session.commit()
        return f"Vehicle {int(number)}"

    # ---------------------------------------------------------------- FS-402

    def open_session(self, spec: OpenSessionSpec) -> int:
        with self._factory() as session:
            row = SessionRow(
                type="LIVE",
                area_id=spec.area_id,
                vehicle_label=spec.vehicle_label,
                status=ACTIVE,
                mode=spec.mode,
                preexisting_sacks=spec.preexisting_sacks,
                started_at=spec.started_at,
                # OQ-19: stamp the model that is counting, now. Left NULL, the detail
                # endpoint falls back to whatever is active when the page is opened —
                # so a session counted by a bring-up model loses its banner the moment
                # a validated model is activated, and names that model as its producer.
                model_version_id=active_model_id(session),
                notes=[],
            )
            session.add(row)
            session.commit()
            session_id = row.id
        log.info("session_row_created", session_id=session_id, area_id=spec.area_id)
        return int(session_id)

    def set_status(
        self,
        session_id: int,
        status: str,
        *,
        ended_at: datetime | None = None,
        finalized_at: datetime | None = None,
        clear_end: bool = False,
    ) -> None:
        values: dict[str, object] = {"status": status}
        if clear_end:
            # Re-association reopens a session (FS-403): stale end timestamps
            # would make a live session render as finished in History.
            values["ended_at"] = None
            values["finalized_at"] = None
            # SAC-117. The reconciled figure is cleared with them, and for the same reason:
            # it was computed when the event log had stopped growing, and a reopened load's
            # log starts growing again. Left in place it OUTRANKS the per-camera tallies, so
            # a load that reopened at 3 and went on to have both cameras count 7 kept
            # reporting 3 — on the live card, in the loads list and through the history
            # filter — for the whole of its second life. NULL puts it back on the rule that
            # is right for a load still running, and finalising it again recomputes.
            values["reconciled_count"] = None
            values["reconciliation"] = None
        else:
            if ended_at is not None:
                values["ended_at"] = ended_at
            if finalized_at is not None:
                values["finalized_at"] = finalized_at
        with self._factory() as session:
            session.execute(update(SessionRow).where(SessionRow.id == session_id).values(**values))
            session.commit()
        if values.get("finalized_at") is not None:
            self._reconcile_cameras(session_id)

    def _reconcile_cameras(self, session_id: int) -> None:
        """Store the load's distinct-sack count now that no more events can arrive (SAC-117).

        Finalisation is the moment the event log for a load stops growing, so it is the
        moment the reconciliation is complete rather than provisional. `reconcile_session`
        is idempotent and derives everything from `count_events`, so a later catch-up
        replay that lands events can simply re-run it.

        **A failure here must not un-finalise the load.** The status write above is already
        committed, and the reconciled figure is a ranked source with a documented NULL
        fallback: if this raises, `resolve_load_count` and `final_count_sql` both fall
        through to the highest-tally rule and the load still reports a number. So the error
        is logged and swallowed rather than propagated into the caller's finalise path,
        where it would leave a truck's load stuck open over a count refinement.
        """
        try:
            with self._factory() as session:
                counts.reconcile_session(
                    session,
                    session_id,
                    window_s=self._reconcile_window_s,
                    min_singleton_confidence=self._reconcile_min_confidence,
                )
        except Exception:  # noqa: BLE001 — see the docstring: never break finalisation
            log.warning("reconcile_failed", session_id=session_id, exc_info=True)

    def append_note(self, session_id: int, note: SessionNote) -> None:
        # literal(..., Text) then CAST: binding the string with a JSONB type
        # would let SQLAlchemy's JSON serializer wrap it, storing one JSON
        # *string* per note instead of an object, so every reader of
        # sessions.notes would get unusable text.
        payload = cast(literal(json.dumps([note.as_json()]), Text), JSONB)
        with self._factory() as session:
            session.execute(
                update(SessionRow)
                .where(SessionRow.id == session_id)
                # Concatenate in SQL: a read-modify-write would drop a
                # concurrent note, and notes are how an unreliable count
                # explains itself (FS-1002).
                .values(notes=SessionRow.notes.op("||")(payload))
            )
            session.commit()

    # ---------------------------------------------------------------- FS-601

    def raise_alert(self, alert: SessionAlert, session_id: int | None) -> None:
        """Write one FS-601 alert row.

        `ended_at` is set from the catalogue, not left to the caller. The codes that
        arrive here — handover, tie-break, assignment ambiguity — describe a moment
        that has already passed by the time the row is written, and the banner strip
        renders `ended_at IS NULL`. Leaving them open pinned an unclearable banner per
        occurrence; fifty of them pushed the one condition that WAS still happening
        off the top of the screen, which is the opposite of what the strip is for.
        """
        at = utc_from_ts(alert.ts)
        spec = CATALOGUE.get(alert.code)
        with self._factory() as session:
            session.add(
                Alert(
                    session_id=session_id,
                    camera_id=alert.camera_id,
                    code=alert.code,
                    severity=alert.severity,
                    message=alert.message,
                    started_at=at,
                    # An unknown code is treated as a moment: a stray banner nobody can
                    # clear is worse than a record that is merely in the review queue.
                    ended_at=None if (spec and spec.lasting) else at,
                )
            )
            session.commit()

    # ---------------------------------------------------------------- FS-501

    def set_primary_camera(self, area_id: int, camera_id: int) -> None:
        with self._factory() as session:
            # Demote first, then promote, in ONE transaction: an interleaved
            # reader must never see two primaries for an area, because both
            # would commit and every sack would be counted twice (FS-501).
            session.execute(
                update(Camera)
                .where(Camera.area_id == area_id, Camera.id != camera_id)
                .values(is_primary=False)
            )
            session.execute(
                update(Camera)
                .where(Camera.id == camera_id, Camera.area_id == area_id)
                .values(is_primary=True)
            )
            session.commit()

    # --------------------------------------------------------- FS-502 → BR-19

    def record_gap(self, camera_id: int, window: BlindWindow, session_id: int | None) -> None:
        """A window with no healthy camera is a gap per camera (FS-1103).

        Stored PENDING: whether it becomes RECOVERED (catch-up succeeded) or
        UNVERIFIED is FS-1102's decision, not this coordinator's.
        """
        with self._factory() as session:
            session.add(
                Gap(
                    camera_id=camera_id,
                    session_id=session_id,
                    started_at=utc_from_ts(window.started_at),
                    ended_at=utc_from_ts(window.ended_at),
                    status="PENDING",
                )
            )
            session.commit()

    # ------------------------------------------------------------- bootstrap

    def load_area(self, area_id: int) -> AreaBootstrap:
        """Cameras, configured Primary, and any session still open (FS-1101)."""
        with self._factory() as session:
            cameras = session.execute(
                select(Camera.id, Camera.is_primary)
                .where(Camera.area_id == area_id)
                .order_by(Camera.id)
            ).all()
            open_row = session.execute(
                select(SessionRow.id, SessionRow.status, SessionRow.vehicle_label)
                .where(
                    SessionRow.area_id == area_id,
                    SessionRow.type == "LIVE",
                    SessionRow.status.in_((ACTIVE, DEPARTING)),
                )
                .order_by(SessionRow.started_at.desc())
                .limit(1)
            ).first()
        primaries = [row.id for row in cameras if row.is_primary]
        if len(primaries) > 1:
            # Not repaired silently: whichever camera we picked, the other one
            # has been committing too, so the existing counts are suspect.
            log.error("multiple_primary_cameras", area_id=area_id, camera_ids=primaries)
        return AreaBootstrap(
            area_id=area_id,
            camera_ids=tuple(row.id for row in cameras),
            primary_camera_id=primaries[0] if primaries else None,
            open_session_id=open_row.id if open_row is not None else None,
            open_session_status=open_row.status if open_row is not None else None,
            open_session_label=open_row.vehicle_label if open_row is not None else None,
        )
