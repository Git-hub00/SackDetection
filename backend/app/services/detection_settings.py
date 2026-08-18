"""SAC-41: reading and writing which categories are being counted.

Stored in `system_state`, a JSONB key-value table that already exists, rather than in a
new table or in `config.yaml`. Config is the wrong home: it is baked into a read-only
mount and changing it needs a container recreate, and this is a checkbox an operator
ticks mid-shift.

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
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.models import SystemState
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
    """The stored selection, or the default when nothing has been stored yet."""
    row = db.get(SystemState, SELECTION_KEY)
    if row is None or row.value is None:
        return DEFAULT_SELECTION
    return parse_selection(row.value)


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
    """A worker's view of the selection, refreshed from the database on a TTL.

    Deliberately does NOT raise or fall back to the default when the database is
    unreachable: it keeps the last value it successfully read. A transient database blip
    turning every camera's selection back to "count everything" would start counting
    categories the operator had switched off, which is the failure this whole ticket is
    about — and it would do it at the worst moment, while something else was already
    wrong.
    """

    def __init__(
        self,
        factory: sessionmaker[Session],
        *,
        ttl_s: float = SELECTION_TTL_S,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._factory = factory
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
                fresh = read_selection(db)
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
                was=None if self._selection is None else sorted(self._selection),
                now=sorted(fresh),
            )
        self._selection = fresh
        self._read_at = now
        return fresh
