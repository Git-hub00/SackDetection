"""Alerts and evidence clips — FS-601/602/603/604.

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

**Evidence is best-effort but never silently absent.** FS-603 wants 10 s before to
10 s after the trigger, so the clip can only be cut once that later footage exists.
The alert row is written immediately (the banner must appear now), and the clip is
attached when it can be. If the cut fails, or covers only part of the window, the
alert says so rather than appearing to be fully evidenced.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Alert, MediaAsset

log = structlog.get_logger("alerts")

WS_ALERTS_CHANNEL = "ws:alerts"

Severity = Literal["red", "orange"]


@dataclass(frozen=True)
class AlertSpec:
    """One row of the FS-601 catalogue."""

    severity: Severity
    banner: str
    #: Whether this code carries a video clip. Codes that do not (BELOW_FLOOR is a
    #: badge, CAMERA_OFFLINE has no footage by definition) must not be reported as
    #: "clip missing" — there was never going to be one.
    clip: bool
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
    "UNCERTAIN_CROSSING": AlertSpec("orange", "Attention / Possible Counting Issue", True),
    "UNCERTAIN_EXIT": AlertSpec("orange", "Attention / Possible Counting Issue", True),
    "UNCERTAIN_ASSIGNMENT": AlertSpec("orange", "Attention / Possible Counting Issue", True),
    "UNCERTAIN_HANDOVER": AlertSpec("orange", "Attention / Possible Counting Issue", True),
    # Conditions: they persist until something ends them, so they belong on a banner.
    "CAMERA_OFFLINE": AlertSpec(
        "red", "Camera Offline — Sack Count May Be Incomplete", False, lasting=True
    ),
    "POOR_VIEW": AlertSpec(
        "orange", "Poor Camera View — Counting Accuracy May Be Affected", False, lasting=True
    ),
    "BELOW_FLOOR": AlertSpec(
        "orange", "Below recommended quality — accuracy not warranted", False, lasting=True
    ),
    "STORAGE": AlertSpec("red", "Storage nearly full", False, lasting=True),
    # MISSING_VIDEO is deliberately NOT lasting: the window it names has, by
    # definition, already ended by the time the record is written. It stays in the
    # review queue and marks the session; it does not sit on the banner strip.
    "MISSING_VIDEO": AlertSpec("red", "Unverified / Missing Video", False),
    "SYSTEM": AlertSpec("red", "System error — counts may be affected", False),
}


class Publisher(Protocol):
    def publish(self, channel: str, message: bytes | str) -> object: ...


class ClipSource(Protocol):
    """Whatever can produce an evidence clip for a moment in time.

    The camera worker owns the ring buffer, so the alert service asks for a clip
    rather than reaching into it. Returning ``None`` means "no footage available",
    which is a legitimate answer the caller must record rather than retry forever.
    """

    def clip_for(
        self, camera_id: int, trigger_ts: float, *, pre_s: float, post_s: float
    ) -> tuple[Path, float] | None: ...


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
        *,
        clip_source: ClipSource | None = None,
        media_root: Path | None = None,
        clip_pre_s: float = 10.0,
        clip_post_s: float = 10.0,
        clip_retention_days: int = 90,
    ) -> None:
        self._factory = session_factory
        self._publisher = publisher
        self._clips = clip_source
        self._media_root = media_root
        self._pre_s = clip_pre_s
        self._post_s = clip_post_s
        self._retention_days = clip_retention_days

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

    def attach_evidence(self, alert_id: int, trigger_ts: float) -> MediaAsset | None:
        """Cut the FS-603 window and link it to the alert.

        Returns None — and records why on the alert — when no clip could be made.
        A clip-bearing alert with no clip is a rumour (UX principle 4), so the
        absence is written down rather than left to be inferred from a null column.
        """
        if self._clips is None or self._media_root is None:
            return None
        with self._factory() as db:
            alert = db.get(Alert, alert_id)
            if alert is None:
                log.warning("alert_missing_for_evidence", alert_id=alert_id)
                return None
            code, camera_id, session_id = alert.code, alert.camera_id, alert.session_id
        spec = spec_for(code)
        if not spec.clip or camera_id is None:
            return None

        try:
            cut = self._clips.clip_for(
                camera_id, trigger_ts, pre_s=self._pre_s, post_s=self._post_s
            )
        except Exception as exc:  # noqa: BLE001 - evidence failure must not lose the alert
            log.warning("clip_cut_failed", alert_id=alert_id, error=str(exc))
            self._note_evidence(alert_id, {"clip": "failed", "reason": str(exc)})
            return None
        if cut is None:
            log.info("clip_unavailable", alert_id=alert_id, camera_id=camera_id)
            self._note_evidence(alert_id, {"clip": "unavailable"})
            return None

        path, coverage = cut
        with self._factory() as db:
            asset = MediaAsset(
                kind="CLIP",
                path=str(path),
                size_bytes=path.stat().st_size if path.is_file() else 0,
                camera_id=camera_id,
                session_id=session_id,
                ts_start=datetime.fromtimestamp(trigger_ts - self._pre_s, UTC),
                ts_end=datetime.fromtimestamp(trigger_ts + self._post_s, UTC),
                retention_until=datetime.now(UTC) + timedelta(days=self._retention_days),
            )
            db.add(asset)
            db.flush()
            alert = db.get(Alert, alert_id)
            if alert is not None:
                alert.evidence_asset_id = asset.id
                extra = dict(alert.extra or {})
                # Partial coverage is stated on the alert. A 40%-covered clip that
                # looks complete is worse than no clip: the reviewer concludes the
                # sack never crossed, when the frames that show it are missing.
                extra["clip"] = "partial" if coverage < 0.999 else "complete"
                extra["clip_coverage"] = round(coverage, 3)
                alert.extra = extra
            db.commit()
            db.refresh(asset)
            db.expunge(asset)
        log.info("evidence_attached", alert_id=alert_id, asset_id=asset.id, coverage=coverage)
        return asset

    def _note_evidence(self, alert_id: int, note: dict) -> None:
        with self._factory() as db:
            alert = db.get(Alert, alert_id)
            if alert is None:
                return
            alert.extra = {**(alert.extra or {}), **note}
            db.commit()

    # ── Convenience ────────────────────────────────────────────────────────

    def raise_uncertainty(
        self,
        code: str,
        *,
        session_id: int,
        camera_id: int | None,
        message: str,
        trigger_ts: float,
        at: datetime | None = None,
    ) -> Alert:
        """A point-in-time uncertainty alert: opened and closed at once, with a clip.

        These have no duration — FS-302's ambiguity is about one crossing — so they
        are closed immediately. Leaving them open would pin a banner to the top of
        every screen for a moment that has already passed.
        """
        row = self.open_alert(
            code, message=message, session_id=session_id, camera_id=camera_id, at=at
        )
        self.close_alert(code, session_id=session_id, camera_id=camera_id, at=at)
        self.attach_evidence(row.id, trigger_ts)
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
