"""SAC-41/42 · FS-1205: reading and writing which categories are being counted.

The selection is per camera and per session, never installation-wide.

## Three layers, and NULL is not the same as empty

    open session's choice  →  the camera's standing default  →  all four

The operator asked for the selection per camera, and to be asked again when a load
starts. Both are stored, and the pair is deliberate: the camera's column is a standing
preference, and the session's is *what was actually being counted for that load*. Reading
the camera's setting to explain a finished load would be wrong the moment anybody changed
it — "why does load #6 show no people?" is a question about August, not about today.

At every layer, **NULL means "nobody has said" and an empty list means "count nothing"**.
Those must not collapse into each other: the first should follow the layer below and
change when that changes, the second is a decision and must be obeyed. A default of "all
four" written into the column would destroy the distinction on first save.

Stored in JSONB columns, in the same shape `system_state` uses, so one `parse_selection`
reads all of them and there is no second format to keep in step. Config is the wrong home
for any of it: it is baked into a read-only mount and changing it needs a container
recreate, and these are checkboxes an operator ticks mid-shift.

## The database is the authority, on a three-second TTL. No announcement channel.

The obvious design is to publish a message when the selection changes and have each
worker apply it. This project has already been bitten by exactly that: a worker learned
of session changes only from pub/sub, an announcement published while its camera was
offline was lost forever, and the worker sat on a stale value drawing boxes that were
silently never committed. Nothing surfaced it, because from the inside a stale value and
a correct one are indistinguishable.

Re-reading a single row every few seconds has no equivalent failure mode. There is no
message to miss, so a worker that was down, restarted, or paused converges on its own
within the TTL. The cost is one indexed primary-key SELECT per worker per three seconds,
which is not measurable beside a 750 ms inference.

The TTL is the honest cost: a checkbox can take up to three seconds to take effect. That
is stated in the UI rather than hidden behind a spinner that implies it was instant.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.models import Camera, SessionRow, SystemState
from app.services.events import OPEN_SESSION_STATUSES
from app.vision.categories import (
    DEFAULT_SELECTION,
    SELECTION_KEY,
    Category,
    parse_selection,
    to_payload,
)

log = structlog.get_logger("detection-settings")

#: How stale a worker's copy of the selection may be. Three seconds because it is the
#: same figure the idle stream poll uses (SAC-47) — an operator waiting on a camera
#: already experiences that as the system's reaction time, so a checkbox that responds
#: in the same window will not read as broken.
SELECTION_TTL_S = 3.0


def read_selection(db: Session) -> frozenset[Category]:
    """The system-wide fallback, used to seed a camera that has never been configured.

    Retained rather than removed when SAC-42 moved the operator-facing selection onto each
    camera: a fresh install with no camera rows still needs an answer, and a single
    documented fallback is better than four scattered defaults.
    """
    row = db.get(SystemState, SELECTION_KEY)
    if row is None or row.value is None:
        return DEFAULT_SELECTION
    return parse_selection(row.value)


def resolve_selection(db: Session, camera_id: int, area_id: int | None) -> frozenset[Category]:
    """What this camera should be detecting right now: session, then camera, then all.

    One function, called by the worker, so the precedence exists once. Two places
    implementing "session overrides camera" is two chances to order it differently, and the
    symptom would be a camera quietly counting something the operator excluded when they
    started the load.
    """
    if area_id is not None:
        chosen = db.execute(
            select(SessionRow.detect_categories)
            .where(
                SessionRow.area_id == area_id,
                SessionRow.status.in_(OPEN_SESSION_STATUSES),
            )
            # Newest first: FS-403 allows a returned vehicle to open a second session
            # before the first finalises, and the current load is the later one.
            .order_by(SessionRow.started_at.desc().nullslast(), SessionRow.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        # `is not None`, not truthiness: `{"selected": []}` is an operator asking for
        # nothing and must not fall through to the camera's list.
        if chosen is not None:
            return parse_selection(chosen)

    camera = db.execute(
        select(Camera.detect_categories).where(Camera.id == camera_id)
    ).scalar_one_or_none()
    if camera is not None:
        return parse_selection(camera)
    return read_selection(db)


def write_selection(db: Session, selection: frozenset[Category]) -> frozenset[Category]:
    """Upsert the selection. Returns what was stored, which is what should be echoed."""
    payload = to_payload(selection)
    db.execute(
        insert(SystemState)
        .values(key=SELECTION_KEY, value=payload)
        .on_conflict_do_update(index_elements=[SystemState.key], set_={"value": payload})
    )
    db.commit()
    log.info("detection_categories_saved", selected=payload["selected"])
    return parse_selection(payload)


class SelectionWatcher:
    """One camera's view of its selection, refreshed from the database on a TTL.

    Per camera (SAC-42), because the selection is. A single shared watcher would apply one
    camera's choices to every other one, and the failure would be invisible on a
    single-camera install and silent on a multi-camera one.

    Deliberately does NOT raise or fall back to the default when the database is
    unreachable: it keeps the last value it successfully read. A transient database blip
    turning a camera's selection back to "count everything" would start counting
    categories the operator had switched off, which is the failure this whole ticket is
    about — and it would do it at the worst moment, while something else was already
    wrong.
    """

    def __init__(
        self,
        factory: sessionmaker[Session],
        *,
        camera_id: int,
        area_id: int | None,
        ttl_s: float = SELECTION_TTL_S,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._factory = factory
        self._camera_id = camera_id
        self._area_id = area_id
        self._ttl_s = ttl_s
        self._monotonic = monotonic
        self._selection: frozenset[Category] | None = None
        self._read_at = 0.0
        #: Counted so a persistently unreadable selection is visible in the logs rather
        #: than only in its effects.
        self.read_failures = 0

    @property
    def current(self) -> frozenset[Category]:
        """The selection, re-reading if the TTL has expired."""
        now = self._monotonic()
        if self._selection is not None and (now - self._read_at) < self._ttl_s:
            return self._selection
        try:
            with self._factory() as db:
                fresh = resolve_selection(db, self._camera_id, self._area_id)
        except Exception as exc:  # noqa: BLE001 - see the class docstring
            self.read_failures += 1
            log.warning("detection_categories_read_failed", error=str(exc))
            # First read failed and there is nothing to keep: the default is the only
            # answer available, and it is the permissive one — which is right here,
            # because starting up counting nothing would look exactly like a broken
            # install.
            if self._selection is None:
                self._selection = DEFAULT_SELECTION
                self._read_at = now
            return self._selection
        if fresh != self._selection:
            log.info(
                "detection_categories_applied",
                camera_id=self._camera_id,
                was=None if self._selection is None else sorted(self._selection),
                now=sorted(fresh),
            )
        self._selection = fresh
        self._read_at = now
        return fresh
