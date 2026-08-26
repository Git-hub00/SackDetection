"""Alerts — FS-601/602/604, and FS-1305 for why none of them carries a clip.

An alert is a durable record of *one episode* of a condition. That framing is the
whole design, and it resolves two failures that pull in opposite directions:

* **Flooding.** A camera that is offline for four hours must not write one alert
  row per frame. So while a condition is open, repeated reports of it are folded
  into the existing row.
* **Silence.** The second outage of the day must not be swallowed by the first.
  So once a condition has ended, the next report opens a *new* row — the operator
  can see there were two outages, and when each was.

`open_alert` / `close_alert` are therefore keyed on the condition, not on time, and
"is this condition currently open" is a database query rather than worker memory:
a worker restart in the middle of an outage must not reopen an alert that is
already open, nor lose the ability to close it.

**Severity comes from the FS-601 catalogue, not from the caller.** A caller that
passed `severity="orange"` for CAMERA_OFFLINE would render a red condition as a
soft warning, and that is exactly the class of mistake that makes a dashboard
misleading. The catalogue is the single source, and an unknown code is refused.

**No alert carries video or a still (SAC-57, FR-1001 amended).** The product owner
withdrew the anomaly snapshot and the anomaly clip: *"i previous requirement i say
that i need snap shot of the anamoly in the sack and the short clips in anamoly of
the sack so now i dont want that, now just count the sack and store that in the
table instantly."* So the ring buffer, the clip cutter and the still writer are gone
— not disabled behind a flag, removed, because a code path nothing can reach is a
code path nobody maintains and every reader has to rule out.

**The alert ROW stays, and this is deliberate.** It is one line of text, and it is
what stops an uncertain count being read as a certain one — the failure this project
exists to avoid. What changed is that the reviewer now reads a sentence instead of
watching twenty seconds of video. Every uncertainty row therefore carries
``evidence: "not_recorded"`` with the reason, so a null evidence column reads as *a
decision that was taken* rather than *a clip that failed to cut*. Those two are
indistinguishable from a blank field, and only one of them is a fault.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Alert

log = structlog.get_logger("alerts")

WS_ALERTS_CHANNEL = "ws:alerts"

Severity = Literal["red", "orange"]


@dataclass(frozen=True)
class AlertSpec:
    """One row of the FS-601 catalogue."""

    severity: Severity
    banner: str
    #: True when the code describes a CONDITION that lasts until something ends it
    #: (the camera is offline, the view is poor, the disk is full). False when it
    #: describes a MOMENT that has already passed by the time it is written (an
    #: ambiguous crossing, a handover, a failed write).
    #:
    #: The banner strip renders `ended_at IS NULL`, so a moment left open pins a
    #: banner to the top of every screen that nothing can ever clear — and fifty of
    #: them push the one still-happening red condition off the page. Writers that
    #: bypass `open_alert` must consult this rather than deciding for themselves.
    lasting: bool = False


#: The FS-601 catalogue, verbatim. Banner strings are the operator-facing text and
#: are asserted against literals in the tests, because the FSD quotes them.
CATALOGUE: dict[str, AlertSpec] = {
    "UNCERTAIN_CROSSING": AlertSpec("orange", "Attention / Possible Counting Issue"),
    "UNCERTAIN_EXIT": AlertSpec("orange", "Attention / Possible Counting Issue"),
    "UNCERTAIN_ASSIGNMENT": AlertSpec("orange", "Attention / Possible Counting Issue"),
    "UNCERTAIN_HANDOVER": AlertSpec("orange", "Attention / Possible Counting Issue"),
    # Conditions: they persist until something ends them, so they belong on a banner.
    "CAMERA_OFFLINE": AlertSpec(
        "red", "Camera Offline — Sack Count May Be Incomplete", lasting=True
    ),
    "POOR_VIEW": AlertSpec(
        "orange", "Poor Camera View — Counting Accuracy May Be Affected", lasting=True
    ),
    "BELOW_FLOOR": AlertSpec(
        "orange", "Below recommended quality — accuracy not warranted", lasting=True
    ),
    "STORAGE": AlertSpec("red", "Storage nearly full", lasting=True),
    # MISSING_VIDEO is deliberately NOT lasting: the window it names has, by
    # definition, already ended by the time the record is written. It stays in the
    # review queue and marks the session; it does not sit on the banner strip.
    "MISSING_VIDEO": AlertSpec("red", "Unverified / Missing Video"),
    "SYSTEM": AlertSpec("red", "System error — counts may be affected"),
    # SAC-88. The main camera for a bay changed, so a camera that was counting may have
    # stopped. NOT lasting, and for the same reason MISSING_VIDEO is not: it is a moment
    # that has already happened by the time the row is written, so it belongs in the FS-604
    # review queue where somebody reads it once — not on the banner strip, where it would
    # sit unclearable and push the conditions that ARE still happening off the screen.
    "PRIMARY_CHANGED": AlertSpec("orange", "Main counting camera changed"),
}


class Publisher(Protocol):
    def publish(self, channel: str, message: bytes | str) -> object: ...


def spec_for(code: str) -> AlertSpec:
    spec = CATALOGUE.get(code)
    if spec is None:
        # Refused rather than defaulted. A typo'd code defaulting to orange would
        # render a red condition as a soft warning.
        raise ValueError(f"unknown alert code {code!r} — not in the FS-601 catalogue")
    return spec


class AlertService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        publisher: Publisher | None = None,
    ) -> None:
        self._factory = session_factory
        self._publisher = publisher

    # ── Opening and closing ────────────────────────────────────────────────

    def open_alert(
        self,
        code: str,
        *,
        message: str | None = None,
        session_id: int | None = None,
        camera_id: int | None = None,
        at: datetime | None = None,
        extra: dict | None = None,
    ) -> Alert:
        """Open the condition, or return the row already open for it.

        Idempotent per condition episode: calling this every frame of a four-hour
        outage yields one row. The returned row is detached-safe (its fields are
        loaded) so callers can read `id` after the session closes.
        """
        spec = spec_for(code)
        started = at or datetime.now(UTC)
        with self._factory() as db:
            existing = self._find_open(db, code, session_id=session_id, camera_id=camera_id)
            if existing is not None:
                # The condition is the same; what it SAYS may not be. A disk going
                # 91% -> 96% is still one STORAGE episode, but "storage at 90%,
                # recording will stop at 95%" and "storage at 95%, recording and
                # uploads have STOPPED" are different facts — and the second is the
                # only one with a consequence. Folding silently kept the first text
                # for ever, so the level with the actual effect was never announced.
                if message and message != existing.message:
                    existing.message = message
                    if extra:
                        existing.extra = {**(existing.extra or {}), **extra}
                    db.commit()
                    db.refresh(existing)
                    log.info("alert_message_updated", code=code, alert_id=existing.id)
                    # `updated`, not `opened`: the banner strip must refresh its text
                    # without the client treating it as a new incident to badge.
                    self._publish(existing, event="updated")
                db.expunge(existing)
                log.debug("alert_already_open", code=code, alert_id=existing.id)
                return existing
            row = Alert(
                session_id=session_id,
                camera_id=camera_id,
                code=code,
                severity=spec.severity,
                message=message or spec.banner,
                started_at=started,
                extra=extra,
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        log.info(
            "alert_opened",
            code=code,
            severity=spec.severity,
            alert_id=row.id,
            camera_id=camera_id,
            session_id=session_id,
        )
        self._publish(row, event="opened")
        return row

    def close_alert(
        self,
        code: str,
        *,
        session_id: int | None = None,
        camera_id: int | None = None,
        at: datetime | None = None,
    ) -> Alert | None:
        """End the condition. The record persists; only the banner clears (FS-602).

        `reviewed_at` is deliberately untouched: a condition ending is not a person
        having looked at it, and FS-604 says nothing auto-expires from the queue.
        """
        spec_for(code)  # refuse unknown codes here too
        ended = at or datetime.now(UTC)
        with self._factory() as db:
            row = self._find_open(db, code, session_id=session_id, camera_id=camera_id)
            if row is None:
                return None
            # Never earlier than the start: a clock step backwards would otherwise
            # store a negative duration that reads as a data error forever.
            row.ended_at = max(ended, row.started_at)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        log.info("alert_closed", code=code, alert_id=row.id)
        self._publish(row, event="closed")
        return row

    def _find_open(
        self, db: Session, code: str, *, session_id: int | None, camera_id: int | None
    ) -> Alert | None:
        query = select(Alert).where(Alert.code == code, Alert.ended_at.is_(None))
        # `is_(None)` rather than `== None` and an explicit None comparison rather
        # than a truthiness test: camera_id 0 is not a valid id here, but a bug that
        # treated a real id as "unset" would merge two cameras' outages into one row.
        query = (
            query.where(Alert.camera_id.is_(None))
            if camera_id is None
            else query.where(Alert.camera_id == camera_id)
        )
        query = (
            query.where(Alert.session_id.is_(None))
            if session_id is None
            else query.where(Alert.session_id == session_id)
        )
        return db.execute(query.order_by(Alert.started_at.desc())).scalars().first()

    # ── Evidence ───────────────────────────────────────────────────────────

    #: Written into ``alerts.extra`` on every uncertainty. There is no clip and no
    #: still to attach any more (SAC-57), and a NULL ``evidence_asset_id`` on its own
    #: cannot distinguish "no evidence was ever going to be kept" from "the clip
    #: failed to cut". Those two read identically off a blank column and only one of
    #: them is a fault, so the decision is written down on the row a reviewer reads.
    NO_EVIDENCE: dict[str, str] = {  # noqa: RUF012 - a shared constant, not per-instance state
        "evidence": "not_recorded",
        "evidence_reason": "anomaly snapshots and clips withdrawn by the product owner",
    }

    # ── Convenience ────────────────────────────────────────────────────────

    def raise_uncertainty(
        self,
        code: str,
        *,
        session_id: int,
        camera_id: int | None,
        message: str,
        at: datetime | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Alert:
        """A point-in-time uncertainty: opened and closed at once, with no video.

        These have no duration — FS-302's ambiguity is about one crossing — so they
        are closed immediately. Leaving them open would pin a banner to the top of
        every screen for a moment that has already passed.

        `trigger_ts` used to be required here to cut the clip window. It is gone with
        the clip (SAC-57); the moment is already on the row as `started_at`.

        `extra` is MERGED OVER `NO_EVIDENCE`, never substituted for it (SAC-79). The
        upload path has its own reason there is no footage — a replayed file had nothing
        recording it, which is not the same fact as the product owner withdrawing clips —
        and it carries the position in that file. Merging is what makes it impossible for
        a caller with something to add to leave a row with no evidence statement on it at
        all: a blank evidence field cannot tell a decision from a failed write, and that
        was the whole argument for writing the decision down.
        """
        row = self.open_alert(
            code,
            message=message,
            session_id=session_id,
            camera_id=camera_id,
            at=at,
            extra={**self.NO_EVIDENCE, **(extra or {})},
        )
        self.close_alert(code, session_id=session_id, camera_id=camera_id, at=at)
        return row

    def active(self, *, camera_id: int | None = None) -> list[Alert]:
        """Currently open alerts — what the banner strip renders (FS-602)."""
        with self._factory() as db:
            query = select(Alert).where(Alert.ended_at.is_(None))
            if camera_id is not None:
                query = query.where(Alert.camera_id == camera_id)
            rows = db.execute(query.order_by(Alert.started_at.desc())).scalars().all()
            for row in rows:
                db.expunge(row)
            return list(rows)

    def _publish(self, row: Alert, *, event: str) -> None:
        if self._publisher is None:
            return
        message = json.dumps(
            {
                "t": "alert",
                "event": event,
                "id": row.id,
                "code": row.code,
                "severity": row.severity,
                "message": row.message,
                "camera_id": row.camera_id,
                "session_id": row.session_id,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "ended_at": row.ended_at.isoformat() if row.ended_at else None,
            }
        )
        try:
            self._publisher.publish(WS_ALERTS_CHANNEL, message)
        except Exception as exc:  # noqa: BLE001 - the record is durable either way
            log.warning("alert_publish_failed", alert_id=row.id, error=str(exc))
