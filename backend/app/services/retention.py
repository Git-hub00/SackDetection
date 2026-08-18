"""Retention engine and storage guard — FS-904, FS-905, FR-1308, NFR-401.

Two jobs, and the ordering between them is the requirement: **purge expired media
first, then decide whether to stop accepting new media.** FS-905 says so
explicitly, and the reason is that a disk at 96% with 40 GB of expired clips on it
does not need recording stopped — it needs the expired clips deleted. Checking the
threshold first would stop recording on a disk that was about to have plenty of
room.

What is safe to delete is a whitelist, not a blacklist:

* uncertainty and event clips expire on their `retention_until` (90 days default);
* full session videos expire on the retention the operator chose at save time;
* **first/final vehicle images never auto-expire** (FS-904) — they are the evidence
  in a gate dispute, and they are kilobytes;
* **upload media is exempt** (FS-808) — the operator uploaded it deliberately and
  is the only one who should remove it.

The invariant behind all of that: deleting a file must never make a stored count
unexplainable. A count is defended by its event log and its images; those are the
things that outlive everything else.

Counting never stops. FS-905's 95% stop applies to *recording and uploads*, and
the guard returns which of those to refuse — it has no way to stop the counters,
by design.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Alert, MediaAsset

log = structlog.get_logger("retention")

#: Media kinds the daily job may delete when their retention has passed.
EXPIRABLE_KINDS = frozenset({"CLIP", "FULL_VIDEO", "ANNOTATED"})
#: Never auto-expired, whatever `retention_until` says. FS-904 for the images;
#: FS-808 for the uploads. A stray retention date on one of these is treated as a
#: mistake rather than an instruction.
PROTECTED_KINDS = frozenset(
    {
        "IMAGE_FIRST",
        "IMAGE_FINAL",
        "UPLOAD_SRC",
        "UPLOAD_ANNOTATED",
        "REF_FRAME",
        # SAC-59. A session archive lives in the object store, not on this disk, so the
        # sweep could not delete the bytes even if it tried — but it could delete the ROW
        # that says where they are, leaving an orphan in the bucket nothing points at.
        "SESSION_ARCHIVE",
    }
)

Level = str  # "OK" | "WARN" | "ALERT" | "STOP"


@dataclass(frozen=True)
class PurgeReport:
    scanned: int
    deleted: int
    bytes_freed: int
    skipped_protected: int
    missing_on_disk: int
    errors: int


@dataclass(frozen=True)
class GuardVerdict:
    level: Level
    used_pct: float
    free_bytes: int
    #: FS-905: what must be refused at this level. Counting is never in this set.
    stop_recording: bool
    stop_uploads: bool
    message: str


def purge_expired(
    session_factory: sessionmaker[Session],
    *,
    now: datetime | None = None,
    limit: int = 5000,
) -> PurgeReport:
    """Delete media whose retention has passed. Every deletion is logged (FS-904)."""
    moment = now or datetime.now(UTC)
    scanned = deleted = freed = protected = missing = errors = 0

    with session_factory() as db:
        rows = (
            db.execute(
                select(MediaAsset)
                .where(
                    MediaAsset.retention_until.is_not(None),
                    MediaAsset.retention_until <= moment,
                )
                .order_by(MediaAsset.retention_until)
                .limit(limit)
            )
            .scalars()
            .all()
        )
        for asset in rows:
            scanned += 1
            # The query filters `retention_until IS NOT NULL`, but the column is
            # Optional; bound to a local so the log lines below cannot be reached
            # with a None the type checker warned about.
            expiry = asset.retention_until
            if expiry is None:  # pragma: no cover - excluded by the query
                continue
            if asset.kind in PROTECTED_KINDS or asset.kind not in EXPIRABLE_KINDS:
                # A retention date on a protected kind is not an instruction to
                # delete it; it is a bug upstream. Counted and left alone.
                protected += 1
                log.info(
                    "retention_skipped_protected",
                    asset_id=asset.id,
                    kind=asset.kind,
                    retention_until=expiry.isoformat(),
                )
                continue
            path = Path(asset.path)
            size = asset.size_bytes or 0
            try:
                if path.is_file():
                    path.unlink()
                    freed += size
                else:
                    missing += 1
            except OSError as exc:
                # The row stays so the next run retries. Dropping it would leave a
                # file on disk that nothing knows about — unreclaimable space.
                errors += 1
                log.warning("retention_unlink_failed", asset_id=asset.id, error=str(exc))
                continue
            # FS-904 wants deletions logged. Logged with what was deleted and what
            # it was evidence for, so an auditor can see the clip existed and when
            # it lawfully expired.
            log.info(
                "retention_deleted",
                asset_id=asset.id,
                kind=asset.kind,
                path=str(path),
                size_bytes=size,
                session_id=asset.session_id,
                retention_until=expiry.isoformat(),
            )
            _mark_evidence_expired(db, asset)
            db.delete(asset)
            deleted += 1
        db.commit()

    report = PurgeReport(scanned, deleted, freed, protected, missing, errors)
    log.info("retention_run_complete", **report.__dict__)
    return report


def _mark_evidence_expired(db: Session, asset: MediaAsset) -> None:
    """Tell any alert that pointed at this clip that it is gone, and why.

    The FK is `ON DELETE SET NULL`, so the link disappears cleanly — and that is the
    problem. The alert then renders "No evidence clip was saved for this alert", which
    is false: one was saved and it lawfully expired. Meanwhile `extra` still said
    `{"clip": "complete"}`, so the row simultaneously claimed a complete clip and no
    clip at all, and the truth existed only in a log line.

    A reviewer opening a 100-day-old alert needs to know the difference between
    "nothing was ever recorded here" and "the recording expired under the retention
    policy" — the first is a fault to chase, the second is the policy working.
    """
    linked = db.execute(select(Alert).where(Alert.evidence_asset_id == asset.id)).scalars().all()
    for alert in linked:
        alert.extra = {
            **(alert.extra or {}),
            "clip": "expired",
            "clip_expired_at": datetime.now(UTC).isoformat(),
            "clip_retention_until": (
                asset.retention_until.isoformat() if asset.retention_until else None
            ),
        }
        log.info("evidence_expired_on_alert", alert_id=alert.id, asset_id=asset.id)


def storage_verdict(
    root: str | Path,
    *,
    warn_pct: int = 80,
    alert_pct: int = 90,
    stop_pct: int = 95,
) -> GuardVerdict:
    """Classify disk usage into the FS-905 levels."""
    usage = shutil.disk_usage(str(root))
    used_pct = (usage.used / usage.total * 100) if usage.total else 0.0
    if used_pct >= stop_pct:
        return GuardVerdict(
            "STOP",
            used_pct,
            usage.free,
            stop_recording=True,
            stop_uploads=True,
            message=(
                f"Storage {used_pct:.0f}% full — new recording and uploads are stopped. "
                "Counting continues."
            ),
        )
    if used_pct >= alert_pct:
        return GuardVerdict(
            "ALERT",
            used_pct,
            usage.free,
            stop_recording=False,
            stop_uploads=False,
            message=f"Storage {used_pct:.0f}% full — free space urgently.",
        )
    if used_pct >= warn_pct:
        return GuardVerdict(
            "WARN",
            used_pct,
            usage.free,
            stop_recording=False,
            stop_uploads=False,
            message=f"Storage {used_pct:.0f}% used.",
        )
    return GuardVerdict(
        "OK", used_pct, usage.free, stop_recording=False, stop_uploads=False, message="Storage OK."
    )


def run_once(
    session_factory: sessionmaker[Session],
    root: str | Path,
    *,
    warn_pct: int = 80,
    alert_pct: int = 90,
    stop_pct: int = 95,
    now: datetime | None = None,
    alert_service=None,
) -> tuple[PurgeReport, GuardVerdict]:
    """One retention cycle: purge, *then* measure, then raise or clear the alert.

    The order is FS-905's, not a preference. Measuring first would raise a STOP on a
    disk whose expired clips were seconds from being deleted.
    """
    report = purge_expired(session_factory, now=now)
    verdict = storage_verdict(root, warn_pct=warn_pct, alert_pct=alert_pct, stop_pct=stop_pct)

    if alert_service is not None:
        if verdict.level in ("ALERT", "STOP"):
            alert_service.open_alert("STORAGE", message=verdict.message, at=now)
        else:
            # WARN is a badge on the Settings screen, not a banner: FS-905 gives it
            # a meter, and a permanent banner at 81% trains operators to ignore
            # banners.
            alert_service.close_alert("STORAGE", at=now)
    return report, verdict


def unreviewed_count(db: Session) -> int:
    """The FS-604 queue depth. Nothing auto-expires, so this only falls on review."""
    return int(
        db.execute(
            select(func.count()).select_from(Alert).where(Alert.reviewed_at.is_(None))
        ).scalar_one()
    )
