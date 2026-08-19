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


class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    area_id: Mapped[int] = mapped_column(ForeignKey("loading_areas.id"), nullable=False)
    stream_url: Mapped[str] = mapped_column(Text, nullable=False)
    is_primary: Mapped[bool] = mapped_column(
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
    # SAC-42. Which categories THIS camera detects. NULL means "not chosen" and falls
    # through to counting everything — distinct from an explicit empty list, which means
    # "count nothing" and is a decision somebody made.
    detect_categories: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # SAC-61 · FS-1402. Which SACK DETECTOR this camera runs. NULL = global `model.active`.
    #
    # A detector fine-tuned on one camera is sharper there and close to blind elsewhere,
    # so "which model" is a per-camera fact and not an installation-wide one. Measured by
    # `tools/compare_detectors.py` on this site's own 148 s clip, 50 frames sampled: the
    # general default put **82% of its detections on the static background stack** and 76%
    # of them reappeared in the same place three seconds later, while the model fine-tuned
    # on that camera put **0%** there — and ran in ~54 ms against ~296 ms.
    #
    # NULL rather than a copied-in default, for the same reason `detect_categories` is
    # nullable: NULL follows the global setting when somebody changes it, a copied value
    # freezes this camera against a decision that has moved on.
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
    # SAC-41. One counter per operator-selectable category. NOT rolled into `net_count`
    # or into any total: a person is not a unit of cargo, and a single "objects counted"
    # figure would be a number nobody could act on.
    #
    # These count DISTINCT INDIVIDUALS SEEN, where loaded_count counts loading events.
    # The difference is not cosmetic — a sack is counted when it settles on the bed,
    # while a person is counted the first time they are tracked — so the two are labelled
    # differently everywhere they are shown.
    human_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    vehicle_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    animal_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # SAC-42. What was chosen for THIS load, captured when it started.
    #
    # Not derived from the camera at read time. A completed load's counts have to be
    # readable a month later, and "why does this load show no people?" is only answerable
    # if what was being counted at the time travels on the row — a camera's current
    # setting is not evidence about a load that finished before somebody changed it.
    detect_categories: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Latest correction for display; the original AI counts above never change (BR-23).
    corrected_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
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
    camera_id: Mapped[int | None] = mapped_column(ForeignKey("cameras.id"), nullable=True)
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
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), nullable=True)
    camera_id: Mapped[int | None] = mapped_column(ForeignKey("cameras.id"), nullable=True)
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
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id"), nullable=False)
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
