"""Configuration loading — the single source of tunables (TDD §13).

Every FSD timing/threshold default is a named key in ``config/config.yaml``.
The loader is deliberately strict: a missing section, a missing key, or an
unknown key fails at startup with a specific error. A system that silently
runs on half a config is exactly the kind of hidden uncertainty the BRD
forbids (NFR-701 in spirit).

Connection/environment values (``DATABASE_URL``, ``REDIS_URL``, ``MEDIA_ROOT``,
``TZ``) come from environment variables, never from the YAML (TDD §13).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

# backend/app/core/settings.py → repo root is three levels above ``app``.
# In containers the same relative shape holds: /srv/backend/app + /srv/config.
_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG_PATH = _REPO_ROOT / "config" / "config.yaml"

DEFAULT_DATABASE_URL = "postgresql+psycopg://sackcount:sackcount@localhost:5432/sackcount"
DEFAULT_REDIS_URL = "redis://localhost:6379/0"


class SettingsError(RuntimeError):
    """Raised when configuration is missing, malformed, or contains unknown keys."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PipelineCfg(_Section):
    fps: int = Field(gt=0, le=60)
    conf_display: float = Field(ge=0.0, le=1.0)
    conf_commit: float = Field(ge=0.0, le=1.0)


class FsmCfg(_Section):
    t_confirm_in_s: float = Field(gt=0)
    t_confirm_out_s: float = Field(gt=0)
    track_buffer_s: float = Field(gt=0)
    iou_ambig: float = Field(ge=0.0, le=1.0)
    occl_frac: float = Field(ge=0.0, le=1.0)
    occl_secs: float = Field(gt=0)
    bed_inset: float = Field(ge=0.0, le=0.5)


class SessionsCfg(_Section):
    t_vehicle_absent_s: float = Field(gt=0)
    t_finalize_s: float
    t_reassociate_min: float = Field(gt=0)

    @field_validator("t_finalize_s")
    @classmethod
    def _finalize_within_br15(cls, v: float) -> float:
        # BR-15: departure finalization delay is 10–20 s. The bound lives here
        # so no tuning session can quietly configure the rule away.
        if not (10.0 <= v <= 20.0):
            raise ValueError("t_finalize_s must be within 10–20 s (BR-15)")
        return v


class HealthCfg(_Section):
    offline_after_s: float = Field(gt=0)
    poor_view_after_s: float = Field(gt=0)
    skew_alert_s: float = Field(gt=0)


class QualityFloorCfg(_Section):
    min_width: int = Field(gt=0)
    min_height: int = Field(gt=0)
    min_fps: int = Field(gt=0)


class ClipsCfg(_Section):
    pre_s: float = Field(gt=0)
    post_s: float = Field(gt=0)
    retention_days: int = Field(gt=0)


class UploadsCfg(_Section):
    max_bytes: int = Field(gt=0)
    containers: list[str]
    codecs: list[str]


class StorageCfg(_Section):
    root: str
    warn_pct: int = Field(gt=0, lt=100)
    alert_pct: int = Field(gt=0, lt=100)
    stop_pct: int = Field(gt=0, lt=100)


class StreamOutCfg(_Section):
    mjpeg_fps: int = Field(gt=0, le=30)
    jpeg_quality: int = Field(ge=1, le=100)


class ModelCfg(_Section):
    active: str


class ServerCfg(_Section):
    bind: str
    port: int = Field(gt=0, lt=65536)
    lan_only: bool


class Settings(_Section):
    """Typed view of config.yaml plus environment-provided connections."""

    pipeline: PipelineCfg
    fsm: FsmCfg
    sessions: SessionsCfg
    health: HealthCfg
    quality_floor: QualityFloorCfg
    clips: ClipsCfg
    uploads: UploadsCfg
    storage: StorageCfg
    stream_out: StreamOutCfg
    model: ModelCfg
    server: ServerCfg

    # Environment-sourced (TDD §13 env vars) — filled by load_settings().
    database_url: str = DEFAULT_DATABASE_URL
    redis_url: str = DEFAULT_REDIS_URL
    media_root: str = ""
    tz: str = "UTC"

    mode: Literal["live", "test"] = "live"


def load_settings(path: str | os.PathLike[str] | None = None) -> Settings:
    """Load, validate, and env-override the configuration. Fails loudly."""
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
        settings = Settings.model_validate(raw)
    except ValidationError as exc:
        raise SettingsError(f"config invalid ({cfg_path}):\n{exc}") from exc

    media_root = os.environ.get("MEDIA_ROOT", settings.storage.root)
    return settings.model_copy(
        update={
            "database_url": os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL),
            "redis_url": os.environ.get("REDIS_URL", DEFAULT_REDIS_URL),
            "media_root": media_root,
            "tz": os.environ.get("TZ", "UTC"),
        }
    )
