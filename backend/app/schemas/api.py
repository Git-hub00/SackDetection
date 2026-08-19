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

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _selection_list(value: object) -> object:
    """`{"selected": [...]}` in the database, a plain list on the wire (SAC-42).

    The column keeps the dict shape `system_state` uses, so one `parse_selection` reads
    every layer and there is no second storage format to keep in step. The API exposes a
    list because that is what a client wants, and this converts between them ONCE rather
    than at each of the four fields that carry a selection.

    `None` passes through untouched, and that matters: it means "not chosen", which is a
    different thing from `[]` ("count nothing") everywhere this value is read.
    """
    if isinstance(value, dict):
        selected = value.get("selected")
        return selected if isinstance(selected, list) else []
    return value


#: A stored selection, as the wire sees it.
SelectionList = Annotated[list[str] | None, BeforeValidator(_selection_list)]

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
    #: Whether BR-11 auto-start can work in this area at all.
    #:
    #: A session opens when a sack is seen inside a *detected vehicle*, so an area
    #: whose every camera is in FS-103 fixed-bed mode can never open one: those
    #: cameras look INTO a bed and never see a vehicle-shaped object. They count
    #: perfectly well once a session exists — the operator has to start it.
    #:
    #: On the wire so the Settings screen can say so. Without it, tracing a bed
    #: produces a calibrated camera, a green dot, and a permanent zero, which is
    #: the fault fixed-bed mode was added to remove rather than relocate.
    auto_sessions_possible: bool = True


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
    #: SAC-42. Which categories this camera detects. `None` here means "not part of this
    #: request" — every other field on a PATCH means the same thing — so a selection is
    #: cleared back to the default by sending `null` explicitly is NOT possible, and does
    #: not need to be: an operator clears it by ticking everything, which is what "not
    #: chosen" resolves to anyway.
    detect_categories: list[str] | None = None
    #: SAC-61. Which sack detector this camera runs. `""` clears it back to the global
    #: default; `None` means "not part of this request", like every other field here.
    #:
    #: The empty string is a real value rather than a quirk: a model fine-tuned on this
    #: camera can be wrong for it later — a re-mount, a new lens — and an operator needs a
    #: way back to the default without knowing what the default is called.
    detect_model: str | None = None


class BedBand(Model):
    """Vehicle-bed band as a fraction of frame height (0 = top, 1 = bottom)."""

    y1: Annotated[float, Field(ge=0.0, le=1.0)]
    y2: Annotated[float, Field(ge=0.0, le=1.0)]


#: Normalised point. The bound is the contract: the pipeline works in pixels, and a
#: pixel value arriving here would be stored as a calibration ~1900x larger than the
#: frame, which silently rejects every detection.
NormalisedPoint = tuple[
    Annotated[float, Field(ge=0.0, le=1.0)], Annotated[float, Field(ge=0.0, le=1.0)]
]


class CalibrationIn(Model):
    """FS-103 calibration **in normalised 0-1 coordinates**.

    Normalised rather than pixels so a zone drawn once survives an encoder
    resolution change. The conversion to pixels happens in exactly one place
    (`Calibration.from_normalised`), and both ends refuse the other unit.
    """

    loading_zone: list[NormalisedPoint]
    bed_band: BedBand
    ref_frame: bool = True
    #: FS-103/OQ-18 — the truck bed, drawn directly, for cameras where no whole
    #: vehicle is ever in shot.
    #:
    #: FS-306's counting region is `vehicle bbox ∩ bed band`, which assumes the truck
    #: is visible as an object. At an unloading point the camera commonly looks down
    #: *into* the bed and the truck fills the frame — nothing vehicle-shaped exists to
    #: detect, the derived zone is degenerate every frame, and the camera counts zero
    #: with a perfect detector. Drawing the bed is what makes that mounting work, and
    #: FR-101 requires the mill's existing cameras to work.
    #:
    #: Omitted (the default) keeps FS-306, which is better where the whole truck IS
    #: visible because the zone follows a truck that parks differently each time.
    fixed_bed_zone: list[NormalisedPoint] | None = None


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
    #: Frames per second the detector is actually managing on this camera (SAC-45).
    #: None until a worker has measured it — which is not the same as "slow".
    analysis_fps: float | None = None
    #: What the operator should be told about this camera right now, ready to render.
    #: Built server-side so every surface says the same thing about the same camera.
    banners: list[str] = Field(default_factory=list)
    probe: dict | None = None
    calibration: dict | None = None
    recording_policy: str
    recording_retention_days: int | None = None
    #: SAC-42. `None` means this camera has never been configured and is counting
    #: everything — deliberately distinct from `[]`, which is an operator having chosen to
    #: count nothing. The UI has to be able to tell those apart to render the right thing.
    detect_categories: SelectionList = None
    #: SAC-61. This camera's own sack detector, or `None` for the global default.
    #:
    #: Reported so an operator can see WHICH model produced a count on WHICH camera. A
    #: dashboard that showed one model name for an installation running two of them would
    #: attribute a number to the wrong detector, which is the kind of wrong that survives
    #: into a dispute six months later.
    detect_model: str | None = None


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
    #: Seconds from the start of the source video (FS-805, FS-806).
    #:
    #: The pipeline has always computed this and stored it in `extra.video_ts`; it
    #: had no field on the wire, so it never left the database. For an UPLOAD that
    #: made the whole event list unreadable — `ts` is when the *analysis* ran, so a
    #: recording of yesterday's 16:00 load showed timestamps from whenever somebody
    #: happened to press Upload — and it made FS-806's "jump to event" impossible to
    #: build, because there was no time to seek to.
    #:
    #: Null on a live session, where `ts` is the real world and is the right answer.
    video_ts: float | None = None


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
    #: Evidence provenance: `clip` is complete | partial | unavailable | failed, with
    #: `clip_coverage` when partial. Without this on the wire, the migration that
    #: added the column changes nothing an operator can see — and a 40%-covered clip
    #: reaches the reviewer looking complete, which is the BR-19 claim it exists to
    #: prevent.
    extra: dict | None = None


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
    #: Where the bytes are. A filesystem path relative to the media root, or an
    #: `s3://bucket/key` URI for a SAC-59 session archive.
    #:
    #: Exposed because the two are served by different endpoints, and a client that
    #: cannot tell them apart will send an archive to `/api/media/{id}` and get a 409
    #: it has no way to interpret. The scheme is the discriminator.
    path: str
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
    #: SAC-41 per-category totals. These count DISTINCT INDIVIDUALS SEEN, where
    #: `loaded_count` counts loading events — a different question, so they are never
    #: summed with it or with each other. The UI labels them "seen" for that reason.
    human_count: int = 0
    vehicle_count: int = 0
    animal_count: int = 0
    #: SAC-42. What was being counted during THIS load. On the row rather than looked up
    #: from the camera, so a completed load still explains its own zeros after somebody
    #: changes the camera's settings.
    detect_categories: SelectionList = None
    #: Aliased to the DDL's `corrected_count` column. The alias is deliberate: the
    #: API speaks of a net figure (it is compared against `net_count`), the schema
    #: column is named `corrected_count`, and writing to a name the table does not
    #: have is a silent no-op — which is exactly the bug this alias replaced.
    corrected_net: int | None = Field(default=None, validation_alias="corrected_count")
    started_at: datetime | None = None
    ended_at: datetime | None = None
    finalized_at: datetime | None = None
    #: SAC-58. Whole seconds between start and end, derived by the database.
    #:
    #: NULL while the load is open, and the UI must render that as a running clock from
    #: `started_at` rather than as a dash — an open load has an elapsed time even though
    #: it does not yet have a duration.
    duration_s: int | None = None
    #: SAC-58. When the most recent count landed. Written in the same transaction as the
    #: count, so it never disagrees with the totals beside it.
    #:
    #: This is the field that separates "this load is finished" from "this load has gone
    #: quiet", which a total on its own cannot.
    last_count_at: datetime | None = None
    #: Populated by the list endpoint so the History screen can badge a row
    #: without a second request per session (FS-706).
    alert_count: int = 0
    unreviewed_alert_count: int = 0
    #: Whether any window of this session went unwatched (FS-1103/BR-19). A history
    #: row for an incomplete count must not look identical to a clean one, and the
    #: flag has to travel with the LIST payload — an operator scanning a day of loads
    #: will not open each row to find out.
    has_unverified_gap: bool = False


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


class SessionArchiveOut(Model):
    """SAC-59. What was stored, and how big it turned out.

    `raw_bytes` beside `size_bytes` is deliberate: it lets an operator see that a zip of
    video is almost exactly the size of the video, which is the honest answer to "why is
    the compressed archive not smaller". H.264 is already entropy-coded — measured on
    this site's own footage, deflate returns 99.5%-99.9% of the original — so the zip is
    a container that bundles the counts with the footage, not a space saving.
    """

    session_id: int
    key: str
    uri: str
    size_bytes: int
    raw_bytes: int
    #: How many video files went in. Zero is legitimate and is stated in the archive's
    #: own README rather than left as an empty folder.
    videos: int


class SessionStartIn(Model):
    area_id: int
    #: SAC-42. What to count for THIS load, asked when the operator presses Start. Omitted
    #: means "whatever the cameras are already set to" — the honest reading of a client
    #: that did not ask, and what every existing caller of this endpoint means.
    detect_categories: list[str] | None = None


class DetectionCategoriesOut(Model):
    """Which categories are being detected and counted (SAC-41).

    `available` travels with `selected` so the dashboard renders the checkbox list from
    the server's own vocabulary rather than a hard-coded copy of it. A fifth category
    added to the backend would otherwise be countable and invisible.
    """

    available: list[str]
    selected: list[str]
    #: Seconds a change can take to reach the workers. Sent rather than hard-coded in the
    #: UI because it is the backend's TTL, and a screen that claimed "applied instantly"
    #: would be lying by up to this much.
    apply_delay_s: float
    #: True when sacks are NOT selected. Automatic load start/end is driven by the mill
    #: model's vehicle class, and that model does not run when sacks are unselected, so
    #: loads must then be started and ended by hand. Surfaced rather than left for an
    #: operator to discover when a load fails to open.
    manual_sessions_required: bool


class DetectionCategoriesIn(Model):
    selected: list[str]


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
    #: Which camera's calibration this file was analysed with, if the operator said.
    #: On the wire so the Uploads screen can show it: two analyses of the same
    #: footage with different calibrations give different counts, and "which zone
    #: was this counted against?" is the first question when they disagree.
    camera_id: int | None = None
    created_at: datetime
    eta_seconds: int | None = None
    #: When this row last actually moved. On the wire because a dead worker is
    #: otherwise indistinguishable from a slow one: PROCESSING, a 60% bar, and an ETA
    #: that grows on every poll all render exactly like work in progress. With this,
    #: the Uploads screen can say the analysis has stopped responding rather than
    #: leaving an operator watching a bar that will never move again.
    updated_at: datetime | None = None


# ── System ─────────────────────────────────────────────────────────────────


class CameraHealthOut(Model):
    id: int
    name: str
    status: CameraStatusName
    below_floor: bool
    fps: float | None = None
    lag_ms: int | None = None
    analysis_fps: float | None = None
    banners: list[str] = Field(default_factory=list)


class HealthOut(Model):
    cameras: list[CameraHealthOut]
    db: bool
    redis: bool
    #: Per-service liveness from the heartbeat keys. A service that is not running —
    #: or one that is an idle stub — reads False here, so the dashboard cannot show
    #: green for a system that is not counting.
    workers: dict[str, bool] = Field(default_factory=dict)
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


class DetectorOut(Model):
    """One installed sack detector, offered as a choice with its evidence attached.

    SAC-61 · FS-1401. `precision`/`recall` are `None` when nobody measured them, and that
    is the whole reason this response exists rather than a list of filenames: the detector
    this repository ships as the default has never been measured, the one fine-tuned on
    this site's own camera has, and choosing between them on name alone is choosing at
    random. A `None` here must be rendered as "never measured" and never as a zero.
    """

    #: The value to send back as `CameraPatch.detect_model`. Repo-relative, the same
    #: spelling `config.yaml`'s `model.active` uses.
    path: str
    name: str
    #: Whether this is what `model.active` names — i.e. what a camera with no override
    #: is running right now.
    is_default: bool
    layout: str
    input_size: int
    classes: list[str]
    precision: float | None = None
    recall: float | None = None
    map50: float | None = None
    label_provenance: str | None = None
    #: The evaluation's own sentence about what was *not* measured, verbatim.
    caveat: str | None = None
    #: True only when precision and recall are both present and both clear NFR-204's
    #: 0.97 floor. Unmeasured is False, not unknown.
    meets_floor: bool = False
    measured: bool = False
    #: Why this file cannot be chosen, when it cannot. Present in the list rather than
    #: filtered out of it, so an operator whose sidecar has a typo can see the typo.
    problem: str | None = None


class StorageOut(Model):
    used_pct: float
    total_bytes: int
    free_bytes: int
    by_kind: dict[str, int]
    #: Which storage threshold has been crossed, if any (FS-903).
    level: Literal["OK", "WARN", "ALERT", "STOP"]
