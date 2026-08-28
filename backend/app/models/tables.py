"""TDD §5 schema, table for table. Naming and constraints follow the DDL;
the UNIQUE on count_events IS the FS-304 duplicate-suppression rule — a
platform constraint, not application politeness.

Status/type/kind columns are TEXT (not native enums) exactly as the DDL
specifies; the legal values are documented per column and enforced by the
services that write them.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class LoadingArea(Base):
    __tablename__ = "loading_areas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    # SAC-65. The yard's own words for this loading point — "Front weighbridge side",
    # "behind the old shed". Free text on purpose: it is read by people and parsed by
    # nothing, so it can carry the sort of detail a name field would have to reject.
    #
    # Nullable, and writers keep NULL distinct from '': "nobody has written a note" is
    # not "the note is empty". The screen leaves the line out entirely for the first and
    # would have to render a blank one for the second, and a blank line under a name
    # reads as a note that was lost rather than one that was never written.
    #
    # `name` keeps its job unchanged — it is the unique identifier the loads reference
    # and every screen shows — so the note can be rewritten as often as the yard likes
    # without touching what a load's history points at.
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    area_id: Mapped[int] = mapped_column(ForeignKey("loading_areas.id"), nullable=False)
    stream_url: Mapped[str] = mapped_column(Text, nullable=False)
    # SAC-65. Which KIND of source this is, and therefore what shape `stream_url` has:
    # RTSP | IPWEBCAM.
    #
    # RTSP is CCTV — `rtsp://user:pass@host:554/path`, one URL that works or does not.
    # IPWEBCAM is an Android phone running the IP Webcam app, which serves several
    # endpoints on one port and has moved them between versions (`/video`, `/videofeed`,
    # `/h264_ulaw.sdp`), so for that kind the working URL is DISCOVERED by trying the
    # candidates and the winner is what lands in `stream_url`.
    #
    # Stored rather than derived from the URL scheme, even though the scheme usually
    # gives it away: an IP Webcam phone can legitimately end up on an `rtsp://` URL,
    # because the app serves one when that option is switched on. A camera whose kind
    # was inferred from `rtsp://` would then be re-probed as CCTV — a single fixed URL —
    # and a phone that had simply been handed a new DHCP lease would read as a dead
    # camera instead of one at a new address. Which candidate list to retry with is the
    # thing the column is for, and the address changing is the routine event on this
    # kind of source and the rare one on the other.
    #
    # NOT NULL with a default rather than nullable: every camera in the table today is
    # CCTV, so there is a right answer for the backfill, and a NULL would invent a third
    # kind that every reader would have to decide what to do about.
    kind: Mapped[str] = mapped_column(
        Text, nullable=False, default="RTSP", server_default=text("'RTSP'")
    )
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # SAC-65. Whether THIS camera's own sack tally counts towards the load it is watching.
    #
    # Several cameras in one area may have it set, and that is the whole point rather than
    # a mistake to guard against: two cameras over the same bed produce two independent
    # tallies (`session_camera_counts`), and the gap between them is the cross-check the
    # mill asked for. The rule that turns several tallies into the one figure a load shows
    # lives in one function in the services layer — not in a default or a view here,
    # because it has a third input (an operator correction) this table cannot see.
    #
    # Deliberately NOT `is_primary`, which is left exactly as it was. Primary answers a
    # different question — which camera's picture is this area's main view, and only one
    # camera per area can be it (FS-501). Overloading it would mean a site could not start
    # cross-checking a count without also moving the picture on the dashboard, and could
    # not choose which picture to show without changing which cameras count. The two
    # decisions are made by different people for different reasons.
    counts_sacks: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # OK | OFFLINE | POOR_VIEW | UNREACHABLE  (FS-101/FS-104)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="UNREACHABLE", server_default=text("'UNREACHABLE'")
    )
    below_floor: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )  # FS-102
    # Frames per second this camera is actually being ANALYSED at, which on CPU-only
    # hardware is far below the frames per second it sends (SAC-45). Nullable because
    # "not measured yet" and "measured as slow" must not read alike.
    analysis_fps: Mapped[float | None] = mapped_column(REAL, nullable=True)
    # SAC-61 · FS-1402. Which SACK DETECTOR this camera runs. NULL = global `model.active`.
    #
    # A detector fine-tuned on one camera is sharper there and close to blind elsewhere,
    # so "which model" is a per-camera fact and not an installation-wide one. Measured by
    # `tools/compare_detectors.py` on this site's own 148 s clip, 50 frames sampled: the
    # general default put **82% of its detections on the static background stack** and 76%
    # of them reappeared in the same place three seconds later, while the model fine-tuned
    # on that camera put **0%** there — and ran in ~54 ms against ~296 ms.
    #
    # NULL rather than a copied-in default: NULL follows the global setting when somebody
    # changes it, a copied value freezes this camera against a decision that has moved on.
    detect_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    probe: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    calibration: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # FS-103, versioned
    # OFF | ON | ASK  (FS-902)
    recording_policy: Mapped[str] = mapped_column(
        Text, nullable=False, default="OFF", server_default=text("'OFF'")
    )
    recording_retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    nvr: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # catch-up source cfg (§11)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ModelVersion(Base):
    __tablename__ = "model_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    engine_path: Mapped[str] = mapped_column(Text, nullable=False)
    metrics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SessionRow(Base):
    """A loading session (LIVE) or an upload analysis (UPLOAD).

    Named SessionRow to avoid colliding with sqlalchemy.orm.Session.
    """

    __tablename__ = "sessions"
    __table_args__ = (
        # DESC per the DDL (newest-first history listing is the hot path).
        Index("ix_sessions_started_at_desc", text("started_at DESC"), postgresql_using="btree"),
        Index("ix_sessions_status", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(Text, nullable=False)  # LIVE | UPLOAD
    area_id: Mapped[int | None] = mapped_column(
        ForeignKey("loading_areas.id"), nullable=True
    )  # NULL for UPLOAD
    vehicle_label: Mapped[str] = mapped_column(Text, nullable=False)  # 'Vehicle 1' (FS-401)
    # ACTIVE | DEPARTING | COMPLETED | PROCESSING | FAILED
    status: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(
        Text, nullable=False, default="AUTO", server_default=text("'AUTO'")
    )  # AUTO | MANUAL
    preexisting_sacks: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    loaded_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    removed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    net_count: Mapped[int] = mapped_column(
        Integer, Computed("loaded_count - removed_count", persisted=True)
    )
    # Latest correction for display; the original AI counts above never change (BR-23).
    corrected_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # SAC-117 / FS-507. Distinct sacks, when two or more cameras watched this bed: their
    # `count_events` grouped into one cluster per physical sack and counted once each
    # (`services/reconcile.py`). `net_count` above stays the sum of every camera's events
    # — the FS-1101 invariant recovery rebuilds from — which with two cameras is not the
    # number of sacks on the truck. This is that number.
    #
    # **NULL means not reconciled, and that is a distinct claim from zero.** Every load
    # taken before SAC-117, every load one camera watched (no cross-check exists), and
    # every upload leaves it NULL, and both renderings of the ranking in `services.counts`
    # fall through to the highest-tally rule on NULL. Defaulting it to 0 would restate
    # every single-camera load in the database as a load that reconciled to nothing.
    reconciled_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The breakdown behind `reconciled_count` — `reconcile.Reconciliation.as_json()`.
    #: Persisted rather than recomputed so the load page, the dashboard card and the count
    #: sheet quote one reconciliation, not three re-derivations of it.
    reconciliation: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    model_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_versions.id"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # SAC-58 / FS-1304. How long the load ran, in whole seconds, DERIVED by the database
    # rather than written by the application.
    #
    # A generated column cannot drift from the two timestamps it is computed from, and
    # an application-set duration can: the finalize path is reached from four places
    # (manual end, automatic finalize, restart recovery, upload completion) and one of
    # them forgetting the write would leave a row whose duration disagreed with its own
    # start and end. Nobody would notice, because a wrong duration looks exactly like a
    # right one.
    #
    # NULL while the load is open, and that is correct rather than a gap: the duration
    # of something still happening is not a fact, it is a stopwatch reading. The live
    # elapsed time is computed in the UI from `started_at`, where it is obviously a
    # moving number.
    duration_s: Mapped[int | None] = mapped_column(
        Integer,
        Computed("floor(extract(epoch from (ended_at - started_at)))::int", persisted=True),
    )
    # SAC-58. When the most recent count landed on this session. Written in the SAME
    # transaction as the count itself (see services/events.py), so it cannot be stale
    # with respect to the counters beside it.
    #
    # The question it answers is one an operator asks constantly and could not
    # previously get without scanning the event log: *is this load still counting, or
    # has it gone quiet?* A count total on its own cannot distinguish a finished load
    # from a camera that stopped seeing sacks ten minutes ago.
    last_count_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    upload_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # returned-vehicle, failover, restart notes (FS-403/502, FS-1101)
    notes: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )


class SessionCameraCount(Base):
    """SAC-65 · FS-505 — one camera's own tally within one load, and FS-503's one figure.

    FS-505 is this table: one tally per (load, camera), a net figure the database derives, and
    the time this camera last counted. FS-503 stays cited because it is what the table exists
    to keep true once more than one camera commits — one count per load whichever camera you
    are looking at. The **ranking** that produces that single figure is deliberately not
    here — it is one function in `services/counts.py`, which is the id for it, and the reason
    it cannot live in this table is given three paragraphs down. Its id is deliberately not
    cited here either: the traceability matrix greps whole files, so naming it in this
    docstring would report this table as implementing a rule it explicitly does not.

    Two cameras watching the same vehicle bed do not agree, and until now there was
    nowhere to say so: `sessions.loaded_count`/`net_count` hold ONE number per load, so
    whichever camera's events reached them was the entire record and a second camera's
    view of the same load was unrepresentable. This table holds each contributing
    camera's tally separately, which is what lets a load still show a single figure —
    FS-503's rule that a load has one count whichever camera you are looking at — while
    the disagreement underneath it stays readable.

    The disagreement is the feature, not noise to be averaged away. A camera undercounts
    when a sack passes behind a worker or leaves the frame early; a camera does not invent
    a sack nobody carried. So a difference between two tallies is nearly always a miss by
    the lower one, the consolidation takes the HIGHEST, and the lower figure is reported
    beside it with the gap named — a gap that widens over days is how a mill learns a
    camera needs moving. That rule lives in one function in the services layer rather
    than in a view or a generated column here, because it has a third input this table
    knows nothing about: an operator correction outranks every camera.

    `sessions.loaded_count`, `removed_count` and `net_count` keep their present meaning
    and are still written. Every load that finished before this table existed has no rows
    here at all, and that absence is a state the consolidation must read as "no per-camera
    evidence" and fall back on the session row — never as a load that counted nothing.
    """

    __tablename__ = "session_camera_counts"
    __table_args__ = (
        # One tally row per camera per load. This is the constraint that makes the
        # consolidation arithmetic meaningful: with two rows for one camera, MAX over the
        # rows could return a stale duplicate and a per-camera breakdown would list the
        # same camera twice with different numbers, which is unreadable on a screen and
        # unresolvable afterwards. Writers therefore UPSERT on this key rather than
        # insert-if-absent, and the database is what guarantees it rather than their care.
        UniqueConstraint("session_id", "camera_id", name="uq_session_camera_counts_session_camera"),
        # The hot read is "every camera's tally for THIS load" — the load-detail screen and
        # the consolidation both start there. Note that the UNIQUE above already indexes
        # (session_id, camera_id) and can serve a session_id lookup by prefix; this index
        # is the narrower one for that read and is declared explicitly because the read is
        # on the path of every load view rather than something a future reader should have
        # to infer from a constraint's implementation.
        Index("ix_session_camera_counts_session_id", "session_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # ON DELETE CASCADE, unlike every other session reference in this schema, which is
    # deliberate: these rows are not evidence, they are a per-camera projection of counts
    # whose durable record is `count_events`. A deleted load must not leave tallies behind
    # that no load owns — they would keep showing up in any per-camera aggregate — and
    # there is nothing here worth preserving a load's deletion for. `count_events` and
    # `corrections` keep their restricting foreign keys precisely because they ARE the
    # evidence a disputed count is re-derived from.
    session_id: Mapped[int] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    # SAC-124: a plain integer, no foreign key. The owner chose that ANY camera can be
    # removed, and removing one must not delete its count history — so a tally OUTLIVES its
    # camera. The id is KEPT, never nulled: `load_tallies` reads it through an OUTER JOIN and
    # names an absent camera "Camera <id>", so "which camera counted these 47?" is still
    # answered — by number once the name is gone. (Was RESTRICT, which forbade that removal.)
    camera_id: Mapped[int] = mapped_column(Integer, nullable=False)
    # This camera's own +1s and -1s, on the same meanings FS-301 gives the session
    # counters. NOT NULL DEFAULT 0 rather than nullable: a camera that is counting and has
    # seen nothing has counted zero, and a blank in that position would read as a number
    # that went missing.
    loaded_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    removed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # GENERATED STORED, exactly as `sessions.net_count` is, and for the same reason: this
    # is the figure the consolidation compares across cameras, and a subtraction the
    # application performs is a subtraction one of several writers can get wrong while
    # every screen goes on displaying it with total confidence. The database cannot
    # disagree with the two columns it derives from.
    net_count: Mapped[int] = mapped_column(
        Integer, Computed("loaded_count - removed_count", persisted=True)
    )
    # FS-1304's `last_count_at` rule, one scope down: the event's OWN timestamp, not the
    # moment of the write, so a catch-up replay does not date hours-old counts to now.
    #
    # At session scope the question it answers is "is this load still counting?"; at
    # camera scope it answers the sharper one the cross-check needs — WHICH camera has
    # gone quiet. A load whose two cameras disagree by 30 is a different problem depending
    # on whether the low one stopped counting an hour ago or is still counting and simply
    # seeing less.
    #
    # NULL until this camera's first count lands, and that is not the same as a zero
    # tally: a camera can be attached to a load and contribute nothing.
    last_count_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CountEvent(Base):
    """DR-103's event data model — the row a session count is reconstructed from.

    Every field DR-103 names is here and NOT NULL where it can be: timestamp, camera,
    track, vehicle, type, confidence, evidence link. That completeness is the whole
    point — the counters on `sessions` are a cache, and if a single one of these
    columns were optional there would be sessions whose count could not be re-derived
    from its own event log, which is the one thing a disputed count needs.
    """

    __tablename__ = "count_events"
    __table_args__ = (
        # FS-304 duplicate suppression — including across catch-up replays.
        # NULLS NOT DISTINCT: camera_id is NULL for upload/offline events and
        # plain SQL UNIQUE would treat every NULL row as distinct, silently
        # disabling dedup exactly where replays happen.
        UniqueConstraint(
            "session_id",
            "camera_id",
            "track_id",
            "type",
            name="uq_count_events_dedup",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_count_events_session_ts", "session_id", "ts"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id"), nullable=False)
    # SAC-124: no foreign key — the audit trail a disputed count is re-derived from OUTLIVES
    # the camera it names, so a camera can be removed without deleting its events. The id is
    # kept, never nulled: nulling would collide the FS-304 dedup UNIQUE and lose which camera
    # saw it.
    camera_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    track_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    vehicle_label: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)  # LOAD | REMOVE
    source: Mapped[str] = mapped_column(
        Text, nullable=False, default="LIVE", server_default=text("'LIVE'")
    )  # LIVE|CATCHUP|UPLOAD
    # System-clock time base (DR-104); uploads carry video-relative time in extra.video_ts.
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confidence: Mapped[float] = mapped_column(REAL, nullable=False)  # DDL says REAL
    evidence_asset_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    extra: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        # The review queue (FS-604) is exactly this partial index.
        Index("ix_alerts_unreviewed", "reviewed_at", postgresql_where=text("reviewed_at IS NULL")),
        # The per-LOAD reads, which had no index at all and were sequential scans of a table
        # that never shrinks — FS-604 says nothing auto-expires from it. One of them is on
        # the per-sack commit path (`EventCommitter._resolve_system_alert` runs on every
        # counted sack, and `_raise_system_alert` runs when the database is already the thing
        # struggling), and it measured +32 ms per sack at 200k rows on a machine whose floor
        # is 4.0 fps with one camera. The other is the loads page's own read.
        #
        # `code` is in the key because both readers narrow on it, and it is real columns
        # rather than a partial index on `extra->>'fault'` on purpose: an index whose
        # predicate restates the fault marker stops applying, silently, the day that string
        # is spelled differently anywhere else.
        Index("ix_alerts_session_code", "session_id", "code"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), nullable=True)
    # SAC-124: no foreign key, so a removed camera keeps the alerts raised about it on the
    # loads they belong to.
    camera_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    code: Mapped[str] = mapped_column(Text, nullable=False)  # FS-601 catalogue
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence_asset_id: Mapped[int | None] = mapped_column(
        # ON DELETE SET NULL: a clip expiring under FS-904 must not delete the alert
        # that the clip was evidence for.
        ForeignKey("media_assets.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Evidence provenance: whether the clip is complete, partial (with the measured
    #: coverage), unavailable or failed. BR-19 forbids implying coverage that was
    #: never recorded, so the caveat lives on the row a reviewer reads.
    extra: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        Index(
            "ix_media_assets_retention",
            "retention_until",
            postgresql_where=text("retention_until IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # IMAGE_FIRST|IMAGE_FINAL|CLIP|FULL_VIDEO|ANNOTATED|UPLOAD_SRC|UPLOAD_ANNOTATED|REF_FRAME
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), nullable=True)
    camera_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ts_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ts_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # NULL = keep until manual delete (FR-1308)
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    #: Why this asset is the one that was kept. For FS-901's vehicle stills that is the
    #: score and its components; a still chosen by an algorithm nobody can interrogate
    #: is hard to defend when the picture is the thing under dispute.
    meta: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class Correction(Base):
    __tablename__ = "corrections"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id"), nullable=False)
    original_net: Mapped[int] = mapped_column(Integer, nullable=False)
    corrected_net: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor: Mapped[str] = mapped_column(
        Text, nullable=False, default="Operator", server_default=text("'Operator'")
    )  # BR-24
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # QUEUED | PROCESSING | COMPLETED | FAILED | CANCELLED
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="QUEUED", server_default=text("'QUEUED'")
    )
    progress: Mapped[float] = mapped_column(
        REAL, nullable=False, default=0.0, server_default=text("0")
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_frames: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), nullable=True)
    #: The stored UPLOAD_SRC file. Without this link the worker had to guess which
    #: file an upload row referred to, and two uploads of the same size would have
    #: had a count attributed to footage it did not come from.
    source_asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("media_assets.id", ondelete="SET NULL"), nullable=True
    )
    #: Which camera shot this footage, when the operator says. Supplies the
    #: calibration the analysis runs with (FS-804): without it the upload path
    #: monitors the whole frame and derives its counting region from a detected
    #: vehicle, which a bed-mounted camera never provides — so that camera's own
    #: recording counted zero while the camera itself counted correctly.
    camera_id: Mapped[int | None] = mapped_column(
        ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    #: Touched on every write, database-side. This is what distinguishes an upload
    #: being analysed slowly from one whose worker died — both read PROCESSING, and
    #: the second kind wedges the concurrency limit until it is reclaimed.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class Gap(Base):
    """FS-1101/FS-1103 — downtime windows per camera."""

    __tablename__ = "gaps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # SAC-124: no foreign key — a removed camera keeps the blind windows recorded against it.
    camera_id: Mapped[int] = mapped_column(Integer, nullable=False)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="PENDING", server_default=text("'PENDING'")
    )  # PENDING | RECOVERED | UNVERIFIED


class SystemState(Base):
    """keys: last_frame_ts:<camera_id>, restart_marker, vehicle_label_counter:<date>."""

    __tablename__ = "system_state"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SiteSettings(Base):
    """SAC-65 · FS-710 — this installation's own settings, in exactly one row.

    FS-710 names the three settings — the site's own name, whether loads may start by
    themselves, and the clip retention window — and puts the one-row rule in the database
    rather than in the care of whoever writes it. `CHECK (id = 1)` below is that rule; the
    argument for why it has to be a constraint and not a convention follows.

    One row is enforced by the database, not by the code that writes it. A settings table
    that CAN hold two rows eventually does — an UPDATE that lost its WHERE, a restored
    backup merged into a live table, two operators saving at once through a route written
    later — and the second row is invisible: every reader takes the first one it finds,
    they are not all ordered the same way, and the site name then depends on which screen
    you are looking at. `CHECK (id = 1)` turns that into a failed write at the moment
    somebody makes the mistake instead of a contradiction discovered weeks afterwards.

    Deliberately NOT `system_state`, even though that table would hold these values. Its
    keys (`last_frame_ts:<camera_id>`, `restart_marker`) are recovery bookkeeping: written
    on the startup path by a subsystem that treats them as scratch, and meaningless to
    anybody outside it. What a person typed on the Settings screen has to survive
    everything that path does, and must not be reachable by a key collision from it.
    These are also typed columns with real defaults and constraints, which a JSONB
    key/value bag cannot be — `clip_retention_days` there would be a JSON value of
    whatever type the last writer used.

    The row is created by the migration, so readers can rely on it existing rather than
    each inventing defaults for an empty table; those defaults live here, once.
    """

    __tablename__ = "site_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_site_settings_single_row"),)

    # Pinned to 1 by the CHECK above, and deliberately not a serial. A sequence on a table
    # that can hold one row only ever hands out values the CHECK refuses, and an INSERT
    # that has to name `id = 1` says plainly that it is writing THE row and not a row.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # The name shown top-right on every screen. A default rather than NULL or '': the
    # heading is always rendered, so an unset name would have to be turned into something
    # by whichever screen drew it, and two screens would not choose the same something.
    site_name: Mapped[str] = mapped_column(
        Text, nullable=False, default="Sack Count", server_default=text("'Sack Count'")
    )
    # Whether a load may start BY ITSELF when a vehicle and sack activity appear — FS-405's
    # Automatic / Manual selector in stored form.
    #
    # FS-405 specifies that selector per loading area; this is the site-wide switch, which
    # is what the Settings screen offers and what a single-yard installation actually
    # needs. No per-area override is stored today, so this is the only place the choice
    # lives. `sessions.mode` is not that choice and is not replaced by it: it records how
    # a particular load DID start, which stays true about that load however the setting is
    # changed afterwards.
    auto_start_loads: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # How many days a saved clip is kept — the site-wide number the Settings screen shows.
    #
    # What consumes it: nothing yet. FS-904's daily job deletes by each asset's own
    # `media_assets.retention_until`, stamped when the asset is written, so this column is
    # the default that stamping should read; how it composes with a camera's own
    # `recording_retention_days` is a decision for whoever wires it up, and it is
    # deliberately not pre-empted with a rule here that no code follows.
    #
    #: FS-904 fixes clip retention at 90 days. This column makes it settable, and the
    #: DEFAULT therefore has to be 90 rather than the 30 the Settings mock happened to
    #: show: a site that never opens Settings must get what the specification promised,
    #: not a third of it. 30 is still selectable — the mock was displaying a configured
    #: value, not asserting a default.
    #:
    #: The asymmetry is the reason this is not a coin-flip. Keeping video too long costs
    #: disk, which is recoverable; sweeping it too early destroys the only evidence
    #: behind a disputed count, which is not. When a default decides between those two,
    #: it defaults to the one that can be undone.
    clip_retention_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=90, server_default=text("90")
    )
    # When somebody last changed a setting. `now()` on insert and on update, evaluated by
    # the database rather than by the API container, whose clock is a different clock —
    # the same mechanism `uploads.updated_at` uses, and comparable with it for that reason.
    #
    # `onupdate` is NOT a trigger, and the difference is worth knowing before it bites: it
    # is SQLAlchemy that writes `now()` into the UPDATE, so a statement issued outside
    # SQLAlchemy — a psql fix-up, a migration's `op.execute` — leaves the old timestamp
    # standing. Any such write should set this column itself. A stale `updated_at` is
    # invisible, because it reads exactly like a setting nobody has touched.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
