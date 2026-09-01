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
    #: SAC-117. The cross-camera reconciliation's time window, in seconds. The confidence
    #: a single-camera crossing must clear to be kept is NOT a second key: it is
    #: `conf_commit` above, because a crossing that would have counted had one camera been
    #: alone is not made less real by a second camera missing it, and a separate stricter
    #: number would mean a site loses counts by adding a camera.
    reconcile_window_s: float = Field(gt=0)
    #: SAC-87. Threads per camera detector; 0 derives it from cores ÷ active cameras.
    #: `ge=0` rather than `gt=0` because 0 is a real setting here — "let the library
    #: choose" is the right answer on a one-camera host, where pinning costs throughput.
    inference_threads_per_camera: int = Field(ge=0, le=64)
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
    #: when a (slow) analysis finishes. On a CPU-only host analysis can run at ~0.1 fps, so the
    #: old path left the picture frozen between analyses and made a browser refresh jump to
    #: a much later frame; this decouples the DISPLAY rate from the analysis rate. It is
    #: display-only — it never touches the detector, the FSM or the counters, so the count
    #: is identical either way. Set false to restore the exact pre-SAC-112 behaviour
    #: (publish only the analysed frame, at the analysis rate).
    smooth_live: bool = True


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


#: Pydantic's error type for a key the model does not declare. It is the ONE validation
#: failure that points at the code rather than at the file, so it gets its own branch
#: below.
_UNKNOWN_KEY = "extra_forbidden"


def _unknown_keys(exc: ValidationError) -> list[str]:
    """The dotted paths of keys the model does not know about."""
    return [
        ".".join(str(part) for part in err["loc"])
        for err in exc.errors()
        if err.get("type") == _UNKNOWN_KEY
    ]


def _validation_message(cfg_path: Path, exc: ValidationError) -> str:
    """The text an operator acts on — which must not name the wrong thing to change.

    **SAC-97: the old message sent operators to edit a file that was correct.** The pilot
    ran a four-day-stale image whose settings model predated two keys the shipped config
    carried, and every service crash-looped with `config invalid
    (/srv/config/config.yaml)` and two `extra_forbidden` errors. The config was not
    invalid. But the message named a file and a path, so the next step it invites is
    editing that file — and deleting those keys to satisfy the old image would then break
    the current code.

    **And the first fix for that was wrong in the opposite direction, which an independent
    review caught.** It read `extra_forbidden` as meaning "the config is newer than the
    code" and told the operator, in capitals, to redeploy and not to edit the file.
    `extra_forbidden` does not mean that. It fires identically for at least four
    conditions, and they need opposite actions:

    * a key from a NEWER release, read by a stale build — redeploy, do not edit;
    * a key from an OLDER release that has since been REMOVED — the config is the stale
      one and deleting the key is exactly right. This is the ordinary direction after an
      upgrade, and this repository already has a test for a case of it
      (`test_settings.py`: SAC-57 removed `clips`, and a config still setting `clips.store`
      must not start silently);
    * a typo, or a real key indented under the wrong section;
    * a renamed key, which raises `missing` for the old name AND `extra_forbidden` for the
      new one — both from the same staleness, so calling the `missing` half "a genuine
      problem with the file" is also wrong.

    Nothing available at this point distinguishes them: the loader can see that the config
    and the model disagree, and cannot see which is older. So this states the observation,
    names the possibilities with the action each one needs, and gives the one comparison
    that settles it — rather than issuing an imperative it cannot justify. A message that
    confidently says the wrong thing is the defect SAC-97 is about, in whichever direction
    it points.

    Any error that is NOT an unknown key really is the file's problem, and for those the
    original wording was right and is kept.
    """
    unknown = _unknown_keys(exc)
    if not unknown:
        return f"config invalid ({cfg_path}):\n{exc}"

    listed = ", ".join(unknown)
    one = len(unknown) == 1
    # Phrased PER KEY, not with a plural noun spliced into singular verbs. The first
    # attempt substituted "these keys" into "... belongs to a NEWER release" and "Delete
    # it", which rendered as "these keys belongs" and "Delete it" for the multi-key case --
    # and multi-key is exactly the shape of the SAC-97 incident itself (two keys). A
    # per-key subject reads correctly for one key and for many, so there is no agreement to
    # get wrong.
    mismatch = (
        f"The config and this build DISAGREE about {'this key' if one else 'these keys'}. "
        "Which one to change depends on which is older, and this message cannot tell -- so "
        "do not edit the file until you know which. For each key listed above:\n"
        "  * if it belongs to a NEWER release than this build -> THE BUILD IS STALE. "
        "Redeploy. Deleting it from the file would silence this and then break the code "
        "that expects it.\n"
        "  * if it belonged to an OLDER release and was REMOVED -> THE CONFIG IS STALE. "
        "Delete it, and check whether the setting it controlled still applies.\n"
        "  * if it is in no release at all -> a typo, or a real key under the wrong "
        "section. Fix the file.\n"
        "To tell them apart, compare the list above against the config that ships with the "
        "build you intend to run."
    )
    if len(unknown) == len(exc.errors()):
        return (
            f"config has {'a key' if one else 'keys'} this build does not know "
            f"({cfg_path}).\n"
            f"Unknown to this build: {listed}\n"
            f"\n{mismatch}\n"
            f"\n{exc}"
        )
    return (
        f"config invalid ({cfg_path}):\n{exc}\n"
        f"\nNOTE: {len(unknown)} of the errors above "
        f"{'is a key' if one else 'are keys'} this build does not know ({listed}).\n"
        f"{mismatch}\n"
        "Treat the remaining errors separately — but note that a RENAMED key reports as "
        "both a missing old name and an unknown new one, so if any name above looks like a "
        "rename of another error's key, both halves are the same mismatch and not a "
        "mistake in the file."
    )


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
        raise SettingsError(_validation_message(cfg_path, exc)) from exc

    return Settings(
        **{name: getattr(file_cfg, name) for name in FileConfig.model_fields},
        database_url=_required_env("DATABASE_URL"),
        redis_url=_required_env("REDIS_URL"),
        media_root=_env("MEDIA_ROOT") or file_cfg.storage.root,
        tz=_env("TZ") or "UTC",
        minio_access_key=_env("MINIO_ACCESS_KEY") or "",
        minio_secret_key=_env("MINIO_SECRET_KEY") or "",
    )
