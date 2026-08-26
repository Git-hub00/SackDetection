"""One session, as one zip — SAC-59 · FS-1302, FS-1303.

The operator asked for two things that turn out to be the same thing: session video in
MinIO, and a download that arrives as a zip. So the archive is built once, stored once,
and served from the store — rather than zipped afresh on every download, which would
spend the same CPU repeatedly to produce identical bytes.

## What is in it, and why it is not only the video

    session-000042/
      session.json      the row: counts, timings, vehicle, status
      events.csv        every count event, in order — the record the counts derive from
      README.txt        what the reader is holding, in plain words
      video/…           whatever video the session has

A zip containing one mp4 and nothing else would be a worse download than the mp4. The
video shows what happened; `events.csv` is what the system *concluded*, and a dispute is
settled by putting those two side by side. DR-103 already requires the count to be
reconstructable from the event log, so shipping the log with the footage costs a few
kilobytes and makes the archive self-contained.

`session.json` carries the caveats too — the bring-up flag and whether any window went
unverified. An archive that presented a number without the reasons it might be wrong would
be the same failure this project exists to avoid, moved into a file that outlives the
dashboard.

## Compression, measured rather than assumed

Deflate on H.264 is a no-op that costs CPU. Measured on this site's own footage — eight
files of 4.7-6.2 MB from the media volume:

    video       99.46% - 99.87% of original, 116-232 ms per file
    events.csv  8.3% (12x)

So the video member is **stored** and the text members are **deflated**, both by
default. `object_store.compress_video` turns the first off if a site would rather pay.
This is written down because "we zip it to save space" is the natural assumption and it
is false for the largest thing in the zip.

## What happens when there is no video

This deployment records every live load start-to-end (`camera_worker.build_recorder`, the
owner's override of BRD OQ-14's Off default), so a finished live load normally HAS a
`VIDEO_KINDS` asset. The no-video path still exists, and matters, for the cases where there is
genuinely none: a recording that FAILED (a codec that would not open, a disk that filled — the
recorder writes a note and no asset), and an upload analysed before FS-806 wrote its annotated
copy. An archive for such a session contains the manifest, the events and a README that **says
so in as many words**, rather than quietly being a zip with no video in it. A reader who opens
it must not have to work out whether the video is missing because none was recorded or because
the archive is broken.

(Until recently this said live recording produced *no* file at all — the recorder did not
exist and the release notes carried FS-902 in their "deliberately not built" table. The
recorder now exists and runs for every load; the no-video path above is what remains for a
recording that failed and for pre-FS-806 uploads, stated in the README rather than inferred.)
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CountEvent, MediaAsset, SessionRow
from app.services.counts import LoadCount, load_tallies, resolve_load_count
from app.services.object_store import ObjectStore, ObjectStoreError, StoredObject

log = structlog.get_logger("session_archive")

#: `media_assets.kind` for the archive itself. Distinct from the members inside it so a
#: retention sweep or a delete can reason about the zip without touching its sources.
ARCHIVE_KIND = "SESSION_ARCHIVE"

#: Which media kinds count as "the session's video". `CLIP` is deliberately absent —
#: SAC-57 withdrew evidence clips, and an installation that still has old ones on disk
#: must not have them silently reappear inside a download.
VIDEO_KINDS: tuple[str, ...] = ("FULL_VIDEO", "ANNOTATED", "UPLOAD_ANNOTATED", "UPLOAD_SRC")

NOTE_ARCHIVED = "SESSION_ARCHIVED"
NOTE_ARCHIVE_FAILED = "SESSION_ARCHIVE_FAILED"

README = """Sack Detection — session archive
================================

session.json   the session record: counts, start, end, duration, and the caveats.
               `counts.count` is THE load's figure — the one the screen showed —
               and `counts.count_from` says which rule produced it: a hand
               correction, the highest of several cameras, or the session's own
               total. `counts.per_camera` lists what each camera counted.
events.csv     every count event, oldest first — the LOAD and REMOVE rows the
               counts derive from. Filter on the `type` column.
               `counts.net` is the LOAD rows minus the REMOVE rows and can be
               recomputed from them. On a load watched by two cameras the
               LOAD-minus-REMOVE total is both cameras' events and is therefore
               higher than the load's count, which is deliberate —
               `counts.per_camera` is where that is broken down.
video/         the session's video, if any was recorded.

The counts and the video come from the same frames: a box drawn in the wrong place
on the video was in the wrong place when the count was taken. That is what makes the
two readable against each other.

{video_note}
"""

VIDEO_NOTE_PRESENT = "This archive contains {count} video file(s)."
VIDEO_NOTE_ABSENT = (
    "THIS ARCHIVE CONTAINS NO VIDEO. No video file was recorded for this session, so\n"
    "there is none to include. This is stated rather than left to be inferred from an\n"
    "empty folder: a missing video and a broken archive look identical otherwise."
)


class ArchiveError(RuntimeError):
    """The archive could not be built or stored. Never raised for "no video"."""


@dataclass(frozen=True)
class ArchiveResult:
    key: str
    uri: str
    size: int
    #: Number of video files included. Zero is a legitimate outcome, not a failure.
    videos: int
    #: Bytes that went in, before zipping. With the video stored rather than deflated
    #: this is close to `size`, and the pair is reported so nobody has to assume.
    raw_bytes: int


def archive_key(session_id: int) -> str:
    """Stable, zero-padded, one per session.

    Zero-padded so a bucket listing sorts the way a human expects, and derived purely
    from the id so re-archiving a session overwrites its own object instead of littering
    the bucket with near-duplicates.
    """
    return f"sessions/{session_id:06d}/session-{session_id:06d}.zip"


def build_session_zip(
    db: Session,
    session_id: int,
    *,
    media_root: Path | str,
    compress_level: int = 6,
    compress_video: bool = False,
) -> tuple[bytes, int, int]:
    """Return `(zip bytes, video count, raw byte total)`.

    Pure: it reads the database and the filesystem and returns bytes. Nothing is
    uploaded and no row is written, so the caller decides what a failure means.
    """
    row = db.get(SessionRow, session_id)
    if row is None:
        raise ArchiveError(f"session {session_id} does not exist")

    events = list(
        db.execute(
            select(CountEvent).where(CountEvent.session_id == session_id).order_by(CountEvent.ts)
        ).scalars()
    )
    assets = list(
        db.execute(
            select(MediaAsset)
            .where(MediaAsset.session_id == session_id, MediaAsset.kind.in_(VIDEO_KINDS))
            .order_by(MediaAsset.id)
        ).scalars()
    )

    # SAC-67. The load's count as every screen resolves it, through the one function.
    # The manifest reported `sessions.net_count` alone, which on a load watched by two
    # cameras is the SUM of both cameras' events — so the downloadable evidence behind a
    # disputed count disagreed with the page it was downloaded from, and disagreed in the
    # direction that inflates. An archive that contradicts the screen is worse than no
    # archive: it is the artefact somebody takes into the argument.
    resolved = resolve_load_count(
        corrected_count=row.corrected_count,
        session_net=int(row.net_count),
        tallies=load_tallies(db, [session_id]).get(session_id, []),
        # SAC-117. The archive IS the evidence behind a disputed count, and this call
        # omitting the reconciled figure recreated exactly the fault the comment above
        # describes: a downloadable artefact reporting the highest camera's tally while
        # the page it was downloaded from reported the reconciled one. Every caller of
        # this function must pass the same four inputs or the ranking is not one rule.
        reconciled_count=row.reconciled_count,
    )

    root = Path(media_root)
    prefix = f"session-{session_id:06d}"
    events_csv = _events_csv(events)

    raw = 0
    videos = 0
    included: set[int] = set()
    buffer = io.BytesIO()
    # ZIP_DEFLATED as the archive default so the text members compress; the video member
    # overrides `compress_type` per entry below.
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=compress_level) as zf:
        for asset in assets:
            path = _resolve(root, asset.path)
            if path is None:
                # Recorded in the manifest as missing rather than skipped in silence: a
                # row pointing at a file that is gone is a fact the reader needs.
                continue
            data = path.read_bytes()
            raw += len(data)
            videos += 1
            included.add(int(asset.id))
            zf.writestr(
                f"{prefix}/video/{path.name}",
                data,
                compress_type=zipfile.ZIP_DEFLATED if compress_video else zipfile.ZIP_STORED,
            )

        # Built after the loop: it reports which files actually made it in.
        manifest = _manifest(row, events, assets, included, resolved)
        note = VIDEO_NOTE_PRESENT.format(count=videos) if videos else VIDEO_NOTE_ABSENT
        for name, payload in (
            (f"{prefix}/session.json", manifest),
            (f"{prefix}/events.csv", events_csv),
            (f"{prefix}/README.txt", README.format(video_note=note).encode("utf-8")),
        ):
            raw += len(payload)
            zf.writestr(name, payload, compress_type=zipfile.ZIP_DEFLATED)

    return buffer.getvalue(), videos, raw


def archive_session(
    db: Session,
    session_id: int,
    *,
    store: ObjectStore,
    media_root: Path | str,
    compress_level: int = 6,
    compress_video: bool = False,
) -> ArchiveResult:
    """Build the zip, put it in the object store, and register it on the session.

    Order matters and is deliberate: the object is written **before** the row that
    points at it. A row written first would, on an upload failure, leave the dashboard
    offering a download of something that does not exist — which is the failure shape
    this project refuses, in its most literal form.
    """
    payload, videos, raw = build_session_zip(
        db,
        session_id,
        media_root=media_root,
        compress_level=compress_level,
        compress_video=compress_video,
    )
    key = archive_key(session_id)

    try:
        stored: StoredObject = store.put(key, payload, content_type="application/zip")
    except ObjectStoreError as exc:
        _note(db, session_id, NOTE_ARCHIVE_FAILED, {"key": key, "reason": str(exc)})
        db.commit()
        raise ArchiveError(f"could not store the archive for session {session_id}: {exc}") from exc

    _register(db, session_id, stored, videos=videos, raw_bytes=raw)
    _note(
        db,
        session_id,
        NOTE_ARCHIVED,
        {"uri": stored.uri, "size_bytes": stored.size, "videos": videos},
    )
    db.commit()
    log.info(
        "session_archived",
        session_id=session_id,
        key=key,
        size=stored.size,
        videos=videos,
        raw_bytes=raw,
    )
    return ArchiveResult(key=key, uri=stored.uri, size=stored.size, videos=videos, raw_bytes=raw)


# ── Internals ──────────────────────────────────────────────────────────────


def _resolve(root: Path, stored_path: str) -> Path | None:
    """Resolve a media path under the root, or None if it is absent or escapes it.

    The containment check is the same one the media download route makes and for the
    same reason: only this system writes these rows, but a path outside the media root
    is refused anyway, and an archive is precisely where a tampered row would be able to
    exfiltrate a file.
    """
    candidate = Path(stored_path)
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    try:
        if not resolved.is_relative_to(root.resolve()):
            log.warning("archive_path_outside_root", path=str(resolved))
            return None
    except OSError:  # pragma: no cover - unresolvable path
        return None
    return resolved if resolved.is_file() else None


def _manifest(
    row: SessionRow,
    events: list[CountEvent],
    assets: list[MediaAsset],
    included: set[int],
    resolved: LoadCount,
) -> bytes:
    def when(value: datetime | None) -> str | None:
        return value.isoformat() if value is not None else None

    payload = {
        "archive_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "session": {
            "id": row.id,
            "type": row.type,
            "status": row.status,
            "mode": row.mode,
            "area_id": row.area_id,
            "vehicle_label": row.vehicle_label,
            "started_at": when(row.started_at),
            "ended_at": when(row.ended_at),
            "finalized_at": when(row.finalized_at),
            "duration_s": row.duration_s,
            "last_count_at": when(row.last_count_at),
        },
        "counts": {
            # SAC-67 · FS-503. `count` FIRST because it is the load's figure — what the
            # screen showed and what a dispute is about. `net` stays beside it, and on a
            # two-camera load the two differ: `net` is this session's own LOAD-minus-REMOVE
            # events across every camera that committed, which is the number `events.csv`
            # adds up to and therefore has to remain readable against it.
            "count": resolved.count,
            # Which of the three rules produced `count`, so a reader does not have to infer
            # it from whether the other fields happen to agree.
            "count_from": resolved.source,
            "loaded": row.loaded_count,
            "removed": row.removed_count,
            "net": row.net_count,
            "corrected": row.corrected_count,
            # SAC-117 · FS-507. The reconciliation, whole, when there is one — the figure and
            # the breakdown behind it. Absent from this manifest for two review rounds while
            # `count` above it already reported the reconciled figure: a reader could see
            # `count_from: "reconciled"` and find nothing in the file that said what was
            # reconciled, how many sacks more than one camera saw, or how many crossings were
            # not counted. This artefact outlives the dashboard, so the evidence for its
            # headline has to travel with it.
            "reconciled": row.reconciliation if isinstance(row.reconciliation, dict) else None,
            "events_in_log": len(events),
            # Each contributing camera's own tally, and what they agree and disagree about.
            # Empty and null respectively for a load with no per-camera evidence, which is
            # every load taken before per-camera counting existed — an absence, not a zero.
            "per_camera": [
                {
                    "camera_id": tally.camera_id,
                    "camera_name": tally.camera_name,
                    # This camera's own three figures. `loaded`/`removed` are here for the
                    # same reason they are on the API: the manifest's own `counts.loaded`
                    # is the session total, and on a cross-checked load a reader comparing
                    # the two without these would conclude sacks came off a truck nothing
                    # came off.
                    "loaded": tally.loaded_count,
                    "removed": tally.removed_count,
                    "net": tally.net_count,
                    "is_highest": tally.is_highest,
                    "last_count_at": when(tally.last_count_at),
                }
                for tally in resolved.per_camera
            ],
            "consolidated": (
                {
                    "count": resolved.consolidated.count,
                    "gap": resolved.consolidated.gap,
                    "agree": resolved.consolidated.agree,
                    "note": resolved.consolidated.note,
                }
                if resolved.consolidated is not None
                else None
            ),
        },
        # The caveats travel with the numbers. An archive that outlives the dashboard
        # must not present a count more confidently than the dashboard did.
        "caveats": {
            "preexisting_sacks": row.preexisting_sacks,
            "notes": row.notes,
            "counts_are_derived_from": "events.csv",
            "sack_counts_are_loading_events": True,
        },
        # `present` distinguishes "in this zip" from "the database has a row for it".
        # A file that has been deleted off the media volume is listed as absent rather
        # than listed as though it were inside, because a reader comparing this list
        # against video/ would otherwise conclude the archive was truncated.
        "video": [
            {
                "kind": asset.kind,
                "file": Path(asset.path).name,
                "size_bytes": asset.size_bytes,
                "present": asset.id in included,
            }
            for asset in assets
        ],
    }
    return json.dumps(payload, indent=2, default=str).encode("utf-8")


def _events_csv(events: list[CountEvent]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(
        ["ts", "type", "track_id", "camera_id", "vehicle_label", "confidence", "source"]
    )
    for event in events:
        writer.writerow(
            [
                event.ts.isoformat() if event.ts else "",
                event.type,
                event.track_id,
                event.camera_id if event.camera_id is not None else "",
                event.vehicle_label,
                f"{event.confidence:.4f}",
                event.source,
            ]
        )
    return out.getvalue().encode("utf-8")


def _register(
    db: Session, session_id: int, stored: StoredObject, *, videos: int, raw_bytes: int
) -> None:
    """One archive row per session, updated in place on a re-archive.

    Updated rather than appended because the key is stable: two rows pointing at the same
    object would make "which archive is current" a question with no answer.
    """
    existing = (
        db.execute(
            select(MediaAsset).where(
                MediaAsset.session_id == session_id, MediaAsset.kind == ARCHIVE_KIND
            )
        )
        .scalars()
        .first()
    )
    meta = {
        "bucket": stored.bucket,
        "key": stored.key,
        "etag": stored.etag,
        "videos": videos,
        "raw_bytes": raw_bytes,
    }
    if existing is not None:
        existing.path = stored.uri
        existing.size_bytes = stored.size
        existing.meta = meta
        return
    db.add(
        MediaAsset(
            kind=ARCHIVE_KIND,
            path=stored.uri,
            size_bytes=stored.size,
            session_id=session_id,
            # NULL: the archive is what an operator keeps. FR-1308 leaves deliberate
            # keeps to a person, and the retention sweep skips what it cannot expire.
            retention_until=None,
            meta=meta,
        )
    )


def _note(db: Session, session_id: int, kind: str, detail: dict) -> None:
    row = db.get(SessionRow, session_id)
    if row is None:
        return
    note = {"kind": kind, "at": datetime.now(UTC).isoformat(), **detail}
    row.notes = [*(row.notes or []), note]
