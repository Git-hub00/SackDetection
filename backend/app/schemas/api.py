"""Request/response models mirroring TDD §6.

Every response model is explicit rather than "whatever the ORM row had". Two
reasons that matter here: the API is the only thing the dashboard can see, so a
field silently disappearing is a screen silently going blank; and a count is a
number someone may dispute months later, so what the API says a session contains
has to be pinned by a schema and a test rather than by an ORM default.

Where a count could be misread, the field name says which count it is:
``loaded_count``/``removed_count`` are the AI's own tallies and never change,
``net_count`` is derived by the database, and ``corrected_net`` is an operator's
override that sits alongside them instead of replacing them (BR-23).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["red", "orange"]
SessionStatus = Literal["ACTIVE", "DEPARTING", "COMPLETED", "PROCESSING", "FAILED"]
CameraStatusName = Literal["OK", "OFFLINE", "POOR_VIEW", "UNREACHABLE"]


class Model(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


# ── Areas & cameras ────────────────────────────────────────────────────────


class AreaIn(Model):
    name: Annotated[str, Field(min_length=1, max_length=120)]


class AreaOut(Model):
    id: int
    name: str


class AreaModeIn(Model):
    mode: Literal["AUTO", "MANUAL"]


class CameraIn(Model):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    area_id: int
    stream_url: Annotated[str, Field(min_length=1, max_length=2000)]
    is_primary: bool = False


class CameraPatch(Model):
    name: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    stream_url: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    is_primary: bool | None = None


class BedBand(Model):
    y1: float
    y2: float


class CalibrationIn(Model):
    loading_zone: list[tuple[float, float]]
    bed_band: BedBand
    ref_frame: bool = True


class RecordingIn(Model):
    policy: Literal["OFF", "ON", "ASK"]
    retention_days: Annotated[int, Field(ge=1, le=3650)] | None = None


class CameraOut(Model):
    id: int
    name: str
    area_id: int
    stream_url: str
    is_primary: bool
    status: CameraStatusName
    below_floor: bool
    probe: dict | None = None
    calibration: dict | None = None
    recording_policy: str
    recording_retention_days: int | None = None


# ── Sessions ───────────────────────────────────────────────────────────────


class CountEventOut(Model):
    id: int
    camera_id: int | None = None
    track_id: int
    vehicle_label: str
    type: Literal["LOAD", "REMOVE"]
    source: str
    ts: datetime
    confidence: float
    evidence_asset_id: int | None = None


class CorrectionOut(Model):
    id: int
    original_net: int
    corrected_net: int
    reason: str | None = None
    evidence_ref: str | None = None
    actor: str
    created_at: datetime


class CorrectionIn(Model):
    corrected_net: Annotated[int, Field(ge=0, le=100_000)]
    reason: Annotated[str, Field(max_length=2000)] | None = None
    evidence_ref: Annotated[str, Field(max_length=500)] | None = None


class AlertOut(Model):
    id: int
    session_id: int | None = None
    camera_id: int | None = None
    code: str
    severity: str
    message: str
    started_at: datetime
    ended_at: datetime | None = None
    evidence_asset_id: int | None = None
    reviewed_at: datetime | None = None


class GapOut(Model):
    id: int
    camera_id: int
    started_at: datetime
    ended_at: datetime
    status: str


class MediaOut(Model):
    id: int
    kind: str
    size_bytes: int
    camera_id: int | None = None
    ts_start: datetime | None = None
    ts_end: datetime | None = None
    retention_until: datetime | None = None


class SessionSummary(Model):
    id: int
    type: str
    area_id: int | None = None
    vehicle_label: str
    status: str
    mode: str
    preexisting_sacks: bool
    loaded_count: int
    removed_count: int
    net_count: int
    #: Aliased to the DDL's `corrected_count` column. The alias is deliberate: the
    #: API speaks of a net figure (it is compared against `net_count`), the schema
    #: column is named `corrected_count`, and writing to a name the table does not
    #: have is a silent no-op — which is exactly the bug this alias replaced.
    corrected_net: int | None = Field(default=None, validation_alias="corrected_count")
    started_at: datetime | None = None
    ended_at: datetime | None = None
    finalized_at: datetime | None = None
    #: Populated by the list endpoint so the History screen can badge a row
    #: without a second request per session (FS-706).
    alert_count: int = 0
    unreviewed_alert_count: int = 0


class SessionDetail(SessionSummary):
    """The FS-705 payload. `notes` is what tells a reader why a count is odd."""

    notes: list[dict] = Field(default_factory=list)
    events: list[CountEventOut] = Field(default_factory=list)
    corrections: list[CorrectionOut] = Field(default_factory=list)
    alerts: list[AlertOut] = Field(default_factory=list)
    gaps: list[GapOut] = Field(default_factory=list)
    media: list[MediaOut] = Field(default_factory=list)
    model_version_name: str | None = None
    #: True while no model has cleared NFR-204 — the UI keeps its banner up.
    bring_up_model: bool = False


class SessionStartIn(Model):
    area_id: int


class Page(Model):
    total: int
    page: int
    per_page: int


class SessionPage(Model):
    items: list[SessionSummary]
    page: Page


# ── Uploads ────────────────────────────────────────────────────────────────


class UploadOut(Model):
    id: int
    filename: str
    size_bytes: int
    status: str
    progress: float
    error: str | None = None
    total_frames: int | None = None
    session_id: int | None = None
    created_at: datetime
    eta_seconds: int | None = None


# ── System ─────────────────────────────────────────────────────────────────


class CameraHealthOut(Model):
    id: int
    name: str
    status: CameraStatusName
    below_floor: bool
    fps: float | None = None
    lag_ms: int | None = None
    banners: list[str] = Field(default_factory=list)


class HealthOut(Model):
    cameras: list[CameraHealthOut]
    db: bool
    redis: bool
    gpu: dict | None = None
    #: The active model and whether it has been validated. A dashboard that shows a
    #: count without this cannot honestly render the bring-up banner.
    model_version_name: str | None = None
    bring_up_model: bool = True


class ModelVersionOut(Model):
    """A row of the registry table on the Settings screen (UX §4.7)."""

    id: int
    name: str
    engine_path: str
    is_active: bool
    created_at: datetime
    precision: float | None = None
    recall: float | None = None
    dataset: str | None = None
    #: Whether this model cleared NFR-204. Computed from the metrics by the same
    #: rule the bring-up banner uses, so the table and the banner cannot disagree.
    validated: bool = False


class StorageOut(Model):
    used_pct: float
    total_bytes: int
    free_bytes: int
    by_kind: dict[str, int]
    #: Which storage threshold has been crossed, if any (FS-903).
    level: Literal["OK", "WARN", "ALERT", "STOP"]
