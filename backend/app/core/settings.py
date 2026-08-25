"""Configuration loading — the single source of tunables (TDD §13).

Every FSD timing/threshold default is a named key in ``config/config.yaml``.
The loader is deliberately strict: a missing section, a missing key, or an
unknown key fails at startup with a specific error. A system that silently
runs on half a config is exactly the kind of hidden uncertainty the BRD
forbids (NFR-701 in spirit).

Connection/environment values (``DATABASE_URL``, ``REDIS_URL``, ``MEDIA_ROOT``,
``TZ``) come from environment variables, never from the YAML (TDD §13). The
YAML is validated against a schema containing ONLY the §13 sections, so a
YAML file that tries to carry ``database_url`` (or any other non-§13 key) is
rejected loudly instead of being silently ignored. ``DATABASE_URL`` and
``REDIS_URL`` are required and non-empty — there are no silent fallback
credentials.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

# backend/app/core/settings.py → repo root is three levels above ``app``.
# In containers the same relative shape holds: /srv/backend/app + /srv/config.
_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG_PATH = _REPO_ROOT / "config" / "config.yaml"


class SettingsError(RuntimeError):
    """Raised when configuration is missing, malformed, or contains unknown keys."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PipelineCfg(_Section):
    fps: int = Field(gt=0, le=60)
    conf_display: float = Field(ge=0.0, le=1.0)
    conf_commit: float = Field(ge=0.0, le=1.0)
    shed_fps: int = Field(gt=0, le=60)
    max_backlog_s: float = Field(gt=0)
    recover_backlog_s: float = Field(gt=0)
    sustained_shed_s: float = Field(gt=0)
    reconnect_start_s: float = Field(gt=0)
    reconnect_max_s: float = Field(gt=0)
    idle_poll_s: float = Field(gt=0)
    min_analysis_fps: float = Field(ge=0)
    #: SAC-77. Widest a single sack box may be, as a fraction of the width of a bed the
    #: operator TRACED (FS-103), before a +1 on it is DECLINED at commit time. 0 disables
    #: the rule; it never applies without a traced bed — `VehicleZone.bed_traced` is what
    #: enforces that, and `FsmParams.max_sack_bed_width_frac` carries the measurement and
    #: the sweep behind the shipped value.
    #:
    #: Declined at commit time, not filtered before tracking: the box stays in the
    #: tracker and the same track can be declined on one frame and counted on a later
    #: one. Clip 2 does exactly that — track 15 is declined at 116.0 s and counted at
    #: 117.1 s. An earlier draft of this rule did throw the box away ahead of tracking,
    #: and the comment describing that outlived it by a commit.
    #:
    #: No default, deliberately, like `min_analysis_fps` above: this key changes the
    #: number a mill acts on, and an existing deployment whose config predates it must
    #: fail to start rather than silently acquire a rule that removes counts.
    max_sack_bed_width_frac: float = Field(ge=0.0, le=4.0)


class FsmCfg(_Section):
    t_confirm_in_s: float = Field(gt=0)
    t_confirm_out_s: float = Field(gt=0)
    track_buffer_s: float = Field(gt=0)
    iou_ambig: float = Field(ge=0.0, le=1.0)
    occl_frac: float = Field(ge=0.0, le=1.0)
    occl_secs: float = Field(gt=0)
    bed_inset: float = Field(ge=0.0, le=0.5)
    max_dwell_credit_frames: float = Field(gt=0)
    iou_ambig_exit_margin: float = Field(ge=0.0, le=1.0)
    alert_cooldown_s: float = Field(ge=0.0)
    lost_retention_s: float = Field(gt=0)
    #: 0 disables the re-detected-ghost check; see FsmParams.ghost_footprint_iou.
    ghost_footprint_iou: float = Field(ge=0, le=1)
    #: 0 disables the exit-continuity check; see FsmParams.exit_continuity_iou for the
    #: measurement behind the default and the count it was wrong about. No default here
    #: either — a key that changes which counts are flagged is a key an operator has to
    #: have written down, and a missing one stops the process instead of guessing.
    exit_continuity_iou: float = Field(ge=0, le=1)
    #: The moving-only rule: a sack never seen clear of a vehicle zone must travel at least
    #: this fraction of its own width before it is counted; 0 disables it. See
    #: FsmParams.min_load_travel_frac for the rule and its scope. No default — like the two
    #: above, this key changes the count a mill acts on (it suppresses at-rest sacks), so an
    #: operator has to have written it down; a config that predates the rule stops rather
    #: than silently acquiring it.
    min_load_travel_frac: float = Field(ge=0, le=4)
    #: How much a box must overlap its own previous frame for that frame to count as travel
    #: toward `min_load_travel_frac`; 0 disables the gate. See FsmParams.min_travel_continuity_iou
    #: — it stops a single tracker identity jump (IoU 0 with the last frame) from arming the
    #: moving-only rule and letting an at-rest sack count. No default, for the same reason as
    #: its companion above.
    min_travel_continuity_iou: float = Field(ge=0, le=1)


class TrackerCfg(_Section):
    min_iou: float = Field(ge=0.0, le=1.0)
    max_center_distance_px: float = Field(gt=0)
    max_jump_box_multiple: float = Field(gt=0)


class SessionsCfg(_Section):
    t_vehicle_absent_s: float = Field(gt=0)
    # SAC-104: seconds of continuous vehicle presence required before an auto
    # session opens (BR-11 relaxed). Time-based so it is robust to variable FPS.
    t_vehicle_confirm_s: float = Field(gt=0)
    t_finalize_s: float
    t_reassociate_min: float = Field(gt=0)
    t_primary_unhealthy_s: float = Field(gt=0)
    failover_cooldown_s: float = Field(ge=0)
    reassoc_size_tolerance: float = Field(gt=0, le=1.0)
    reassoc_match_min: float = Field(ge=0.0, le=1.0)
    reassoc_ambiguous_min: float = Field(ge=0.0, le=1.0)

    @field_validator("t_finalize_s")
    @classmethod
    def _finalize_within_br15(cls, v: float) -> float:
        # BR-15: departure finalization delay is 10–20 s. The bound lives here
        # so no tuning session can quietly configure the rule away.
        if not (10.0 <= v <= 20.0):
            raise ValueError("t_finalize_s must be within 10–20 s (BR-15)")
        return v

    @model_validator(mode="after")
    def _match_above_ambiguous(self) -> SessionsCfg:
        # Inverted thresholds would make every marginal re-association a
        # confident merge — two vehicles' loads in one record, and no alert.
        if self.reassoc_match_min < self.reassoc_ambiguous_min:
            raise ValueError("reassoc_match_min must be >= reassoc_ambiguous_min")
        return self


class HealthCfg(_Section):
    offline_after_s: float = Field(gt=0)
    poor_view_after_s: float = Field(gt=0)
    skew_alert_s: float = Field(gt=0)
    brightness_min: float = Field(ge=0, le=255)
    blur_min: float = Field(gt=0)
    dark_max: float = Field(gt=0.0, le=1.0)
    scene_change_max: float = Field(gt=0.0, le=1.0)
    scene_grid_cols: int = Field(ge=8, le=256)
    scene_grid_rows: int = Field(ge=8, le=256)
    scene_cell_tolerance: float = Field(gt=0.0, le=5.0)


class QualityFloorCfg(_Section):
    min_width: int = Field(gt=0)
    min_height: int = Field(gt=0)
    min_fps: int = Field(gt=0)


class UploadsCfg(_Section):
    max_bytes: int = Field(gt=0)
    containers: list[str]
    codecs: list[str]
    #: Decompression-bomb bounds. A file can be inside the byte cap and still be a
    #: denial of service on the worker (threat model surface 2).
    max_width: int = Field(gt=0)
    max_height: int = Field(gt=0)
    max_fps: int = Field(gt=0)
    max_duration_s: int = Field(gt=0)
    #: Rate bounds, so one client cannot fill the media volume as fast as the
    #: network allows.
    max_concurrent: int = Field(gt=0)
    max_per_hour: int = Field(gt=0)


class StorageCfg(_Section):
    root: str
    warn_pct: int = Field(gt=0, lt=100)
    alert_pct: int = Field(gt=0, lt=100)
    stop_pct: int = Field(gt=0, lt=100)


class StreamOutCfg(_Section):
    mjpeg_fps: int = Field(gt=0, le=30)
    jpeg_quality: int = Field(ge=1, le=100)
    #: SAC-112. Publish the live view at ``mjpeg_fps`` from RAW camera frames with the
    #: most recent analysis's boxes drawn on, instead of writing the browser's frame only
    #: when a (slow) analysis finishes. On a CPU-only host V2 analyses at ~0.1 fps, so the
    #: old path left the picture frozen between analyses and made a browser refresh jump to
    #: a much later frame; this decouples the DISPLAY rate from the analysis rate. It is
    #: display-only — it never touches the detector, the FSM or the counters, so the count
    #: is identical either way. Set false to restore the exact pre-SAC-112 behaviour
    #: (publish only the analysed frame, at the analysis rate).
    smooth_live: bool = True


class ModelV2Cfg(_Section):
    """The V2 primary detector — Ultralytics YOLOE open-vocabulary seg (FS-201).

    V2 is simply the primary; there is deliberately NO operator-facing "run V1 or V2"
    switch. `model.active` above stays the V1 ONNX and is used only as the automatic
    startup fallback when this detector cannot be built (`build_counting_detector`). So
    these keys tune the primary, they do not select it.

    SAC-114: `enabled` is a DEPLOY-config toggle (never a UI/operator switch). Set it false in
    config.yaml to run V1 as the primary counting model, exactly as before V2 existed.
    """

    #: SAC-114. False makes `build_counting_detector` SKIP V2 and run V1 as the primary counting
    #: model — a deliberate deploy choice, so the resulting V1 is NOT flagged as a fallback
    #: (`model_fallback_active: false`). Default true keeps V2 primary. Config only, never a UI
    #: switch: the owner disables V2 here, not an operator in the dashboard.
    enabled: bool = True
    #: The YOLOE segmentation weights. Relative paths resolve from the repo root. SAC-113:
    #: the lighter 26m is the primary; 26x stays on disk as a one-line-config revert.
    weights: str = "models/yoloe-26m-seg.pt"
    #: MobileCLIP text encoder for the open-vocabulary prompts. It is linked into the
    #: ultralytics lookup path at build time so `set_classes` never reaches the network.
    text_encoder: str = "models/mobileclip2_b.ts"
    #: Natural-language prompts, several aliases per physical object. Each must normalize
    #: to `sack` or `vehicle` (PROMPT_TO_CLASS in detect.py) or the build fails loudly.
    prompts: list[str] = Field(
        default_factory=lambda: [
            "sack",
            "grain sack",
            "rice sack",
            "truck",
            "lorry",
            "car",
            "vehicle",
        ]
    )
    #: The single number that separates "one object reported under several aliases"
    #: (collapsed to one) from "two objects touching" (kept as two). See
    #: `dedup_same_object`.
    dedup_iou: float = Field(default=0.6, ge=0.0, le=1.0)
    imgsz: int = Field(default=640, gt=0)


class ModelCfg(_Section):
    active: str
    #: Show the "counts not production-valid" banner while no model has cleared
    #: NFR-204. Default true, and it should stay true until a model has been
    #: measured against a human's count.
    #:
    #: This exists as a setting rather than a hidden flag because switching it off
    #: is a decision somebody makes and owns: the counts do not become validated,
    #: the warning about them just stops being shown. `GET /api/system/settings`
    #: still reports the real `bring_up_model` state and the model's recorded
    #: verdict, so nothing is hidden from an operator who looks — only from the
    #: banner. Turning this off does not alter a single stored number.
    banner: bool = True
    #: Register the resolved detector in `model_versions` at API start when nothing
    #: is active yet, so the dashboard names the model the workers are running.
    #:
    #: An operator who manages the registry by hand (`register.py --activate`) can
    #: turn this off; it never overwrites an existing active row either way. Tests
    #: that assert behaviour with an EMPTY registry set it false, because otherwise
    #: starting the app is itself a write and there is no such thing as an empty
    #: registry to test against.
    autoregister: bool = True
    #: FS-201. The V2 primary detector (YOLOE). Present with defaults even when the config
    #: file omits the section, so an existing deployment picks up V2 without a config edit;
    #: V1 (`active`) remains the automatic fallback. NOT a model selector.
    v2: ModelV2Cfg = Field(default_factory=ModelV2Cfg)


class ObjectStoreCfg(_Section):
    """SAC-59. MinIO (or any S3-compatible store) for session archives.

    Credentials are NOT here. They come from the environment, because this file is
    committed and bind-mounted; a key written here is a key in git history. `enabled` is
    a deployment decision and belongs in config, the keys do not.
    """

    enabled: bool = False
    endpoint: str = "minio:9000"
    bucket: str = "sackcount-sessions"
    secure: bool = False
    region: str = ""
    #: Deflate level applied inside the zip, 0-9.
    #:
    #: **Measured on this site's own footage, because the intuition is wrong.** Eight
    #: files from the media volume, 4.7-6.2 MB each: the video deflates to
    #: **99.46%-99.87%** of its original size at 116-232 ms per file, while the event CSV
    #: beside it compresses **12x**. H.264 is already entropy-coded — there is nothing
    #: for deflate to find.
    #:
    #: So the default compresses the text members and stores the video, and
    #: `compress_video` is off. Raise either if a site would rather spend the CPU.
    compress_level: int = Field(default=6, ge=0, le=9)
    #: Deflate the video member too. On the figures above that is minutes of CPU across
    #: a day of sessions to save a fraction of a percent. It corrupts nothing, it costs.
    compress_video: bool = False


class ServerCfg(_Section):
    bind: str
    port: int = Field(gt=0, lt=65536)
    lan_only: bool


class FileConfig(_Section):
    """The complete, closed schema of config.yaml — exactly the TDD §13 sections.

    Environment-sourced values are deliberately NOT part of this model, so a
    YAML file carrying ``database_url``/``redis_url``/``media_root``/``tz`` (or
    anything else) is an unknown-key error, never a silent no-op.
    """

    pipeline: PipelineCfg
    fsm: FsmCfg
    tracker: TrackerCfg
    sessions: SessionsCfg
    health: HealthCfg
    quality_floor: QualityFloorCfg
    uploads: UploadsCfg
    storage: StorageCfg
    stream_out: StreamOutCfg
    model: ModelCfg
    object_store: ObjectStoreCfg
    server: ServerCfg


class Settings(_Section):
    """Runtime view: validated file config + required environment connections."""

    pipeline: PipelineCfg
    fsm: FsmCfg
    tracker: TrackerCfg
    sessions: SessionsCfg
    health: HealthCfg
    quality_floor: QualityFloorCfg
    uploads: UploadsCfg
    storage: StorageCfg
    stream_out: StreamOutCfg
    model: ModelCfg
    object_store: ObjectStoreCfg
    server: ServerCfg

    database_url: str
    redis_url: str
    media_root: str
    tz: str
    #: SAC-59. Empty when object storage is off. `build_object_store` refuses a store
    #: that is enabled with these unset rather than starting and failing on first use.
    minio_access_key: str = ""
    minio_secret_key: str = ""


def _env(name: str) -> str | None:
    """Read an env var treating empty/whitespace as unset (compose substitutes
    '' for anything missing from .env — that must fail loudly, not parse)."""
    value = os.environ.get(name, "").strip()
    return value or None


def _required_env(name: str) -> str:
    value = _env(name)
    if value is None:
        raise SettingsError(
            f"{name} must be set in the environment (see .env.example); "
            "it is never read from config.yaml and has no default"
        )
    return value


def load_settings(path: str | os.PathLike[str] | None = None) -> Settings:
    """Load, validate, and env-resolve the configuration. Fails loudly."""
    if path is None:
        path = os.environ.get("SACKCOUNT_CONFIG") or DEFAULT_CONFIG_PATH
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise SettingsError(f"config file not found: {cfg_path}")
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SettingsError(f"config is not valid YAML: {cfg_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise SettingsError(f"config root must be a mapping: {cfg_path}")

    try:
        file_cfg = FileConfig.model_validate(raw)
    except ValidationError as exc:
        raise SettingsError(f"config invalid ({cfg_path}):\n{exc}") from exc

    return Settings(
        **{name: getattr(file_cfg, name) for name in FileConfig.model_fields},
        database_url=_required_env("DATABASE_URL"),
        redis_url=_required_env("REDIS_URL"),
        media_root=_env("MEDIA_ROOT") or file_cfg.storage.root,
        tz=_env("TZ") or "UTC",
        minio_access_key=_env("MINIO_ACCESS_KEY") or "",
        minio_secret_key=_env("MINIO_SECRET_KEY") or "",
    )
