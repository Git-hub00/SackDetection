"""SAC-7 AC2: the settings loader is strict, typed, and env-overridable."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.core.settings import DEFAULT_CONFIG_PATH, Settings, SettingsError, load_settings

REPO_CONFIG = DEFAULT_CONFIG_PATH


def _write(tmp_path: Path, data: dict) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def _repo_config_dict() -> dict:
    return yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))


def test_repo_config_loads_with_tdd_defaults() -> None:
    s = load_settings(REPO_CONFIG)
    assert isinstance(s, Settings)
    # Spot-check every section against TDD §13 defaults.
    assert s.pipeline.fps == 12
    assert s.pipeline.conf_display == pytest.approx(0.40)
    assert s.pipeline.conf_commit == pytest.approx(0.65)
    # 0.5, not the TDD's 1.5 (SAC-55). The dwell is denominated in FRAMES from the
    # measured rate, and on the CPU-only deployment that rate is ~1.8 fps — where 1.5 s
    # is three frames and a sack thrown onto a pile is distinguishable for one or two.
    # Detected, tracked, never counted. The trade is stated in config.yaml beside the
    # value; raise it back on hardware that can analyse at the configured 12 fps.
    assert s.fsm.t_confirm_in_s == pytest.approx(0.5)
    assert s.fsm.track_buffer_s == pytest.approx(2.5)
    assert s.fsm.iou_ambig == pytest.approx(0.6)
    assert s.fsm.bed_inset == pytest.approx(0.05)
    assert s.sessions.t_finalize_s == pytest.approx(15.0)
    assert s.sessions.t_reassociate_min == pytest.approx(30.0)
    assert s.health.offline_after_s == pytest.approx(10.0)
    assert s.health.poor_view_after_s == pytest.approx(15.0)
    assert s.health.skew_alert_s == pytest.approx(2.0)
    assert (s.quality_floor.min_width, s.quality_floor.min_height) == (1920, 1080)
    assert s.quality_floor.min_fps == 15
    assert s.uploads.max_bytes == 2_147_483_648
    assert s.uploads.containers == ["mp4", "mkv", "avi", "mov"]
    assert s.uploads.codecs == ["h264", "hevc"]
    assert (s.storage.warn_pct, s.storage.alert_pct, s.storage.stop_pct) == (80, 90, 95)
    assert s.stream_out.mjpeg_fps == 10
    assert s.stream_out.jpeg_quality == 70
    # Not a literal: the shipped default is a deliberate choice that may change, and
    # pinning the string would make every future change a test edit rather than a
    # check. What must stay true is that whatever it names actually resolves to a
    # model on disk — a config pointing at nothing is a stack that starts, goes green
    # and counts zero.
    from app.vision.model_resolve import resolve_model_path

    resolved = resolve_model_path(s.model.active, None)
    assert resolved.is_file()
    assert resolved.suffix == ".onnx"
    assert s.model.banner is True  # bring-up warning on until somebody turns it off
    assert s.server.port == 8080
    assert s.server.lan_only is True


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@host:5/db")
    monkeypatch.setenv("REDIS_URL", "redis://elsewhere:6379/3")
    monkeypatch.setenv("MEDIA_ROOT", "/mnt/big")
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    s = load_settings(REPO_CONFIG)
    assert s.database_url == "postgresql+psycopg://u:p@host:5/db"
    assert s.redis_url == "redis://elsewhere:6379/3"
    assert s.media_root == "/mnt/big"
    assert s.tz == "Asia/Kolkata"


def test_missing_database_url_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SettingsError, match="DATABASE_URL"):
        load_settings(REPO_CONFIG)


def test_empty_env_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    # docker compose substitutes "" for vars missing from .env; that must fail
    # loudly at load, not crash-loop later with a parse error far from the cause.
    monkeypatch.setenv("DATABASE_URL", "   ")
    with pytest.raises(SettingsError, match="DATABASE_URL"):
        load_settings(REPO_CONFIG)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@host:5/db")
    monkeypatch.setenv("REDIS_URL", "")
    with pytest.raises(SettingsError, match="REDIS_URL"):
        load_settings(REPO_CONFIG)


def test_yaml_may_not_carry_env_only_keys(tmp_path: Path) -> None:
    # database_url/redis_url/media_root/tz come from env, never YAML; a YAML
    # that tries must be rejected, not silently ignored.
    for key in ("database_url", "redis_url", "media_root", "tz"):
        data = _repo_config_dict()
        data[key] = "sneaky"
        with pytest.raises(SettingsError, match=key):
            load_settings(_write(tmp_path, data))


def test_yaml_mode_key_rejected(tmp_path: Path) -> None:
    # No undocumented behavior toggles: 'mode' is not a TDD §13 key.
    data = _repo_config_dict()
    data["mode"] = "test"
    with pytest.raises(SettingsError, match="mode"):
        load_settings(_write(tmp_path, data))


def test_media_root_defaults_to_storage_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEDIA_ROOT", raising=False)
    s = load_settings(REPO_CONFIG)
    assert s.media_root == s.storage.root == "/data"


def test_config_env_var_selects_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = _repo_config_dict()
    data["pipeline"]["fps"] = 8
    p = _write(tmp_path, data)
    monkeypatch.setenv("SACKCOUNT_CONFIG", str(p))
    assert load_settings().pipeline.fps == 8


def test_missing_file_fails() -> None:
    with pytest.raises(SettingsError, match="not found"):
        load_settings("/nonexistent/config.yaml")


def test_missing_section_fails(tmp_path: Path) -> None:
    data = _repo_config_dict()
    del data["fsm"]
    with pytest.raises(SettingsError, match="fsm"):
        load_settings(_write(tmp_path, data))


def test_missing_key_fails(tmp_path: Path) -> None:
    data = _repo_config_dict()
    del data["uploads"]["max_bytes"]
    with pytest.raises(SettingsError, match="max_bytes"):
        load_settings(_write(tmp_path, data))


def test_the_keys_that_change_the_count_have_no_default(tmp_path: Path) -> None:
    """A rule that removes a count may not arrive by default on an upgrade.

    Three keys decide what the counting engine will and will not book:
    `pipeline.max_sack_bed_width_frac` declines a +1, and `fsm.ghost_footprint_iou` and
    `fsm.exit_continuity_iou` decide which counts get flagged. All three are declared
    without a default, so a deployment whose `config.yaml` predates one of them fails to
    start rather than silently acquiring it.

    This is pinned because the version of this feature that was reviewed had exactly the
    opposite arrangement: the two keys that only flagged were mandatory, and the one that
    REMOVED counts carried `default=0.35` and was read through `getattr(..., 0.0)` — so
    it switched itself on for every existing site, and both its on and its off value
    passed the whole suite. `test_missing_key_fails` above does not cover these: it
    proves the loader rejects one missing key, not that these particular keys are among
    the ones it would reject.
    """
    for section, key in (
        ("pipeline", "max_sack_bed_width_frac"),
        ("fsm", "ghost_footprint_iou"),
        ("fsm", "exit_continuity_iou"),
    ):
        data = _repo_config_dict()
        del data[section][key]
        with pytest.raises(SettingsError, match=key):
            load_settings(_write(tmp_path, data))


def test_unknown_root_key_fails(tmp_path: Path) -> None:
    data = _repo_config_dict()
    data["surprise"] = {"x": 1}
    with pytest.raises(SettingsError, match="surprise"):
        load_settings(_write(tmp_path, data))


def test_unknown_nested_key_fails(tmp_path: Path) -> None:
    data = _repo_config_dict()
    data["pipeline"]["mystery"] = 1
    with pytest.raises(SettingsError, match="mystery"):
        load_settings(_write(tmp_path, data))


def test_malformed_yaml_fails(tmp_path: Path) -> None:
    p = tmp_path / "config.yaml"
    p.write_text("pipeline: [unclosed", encoding="utf-8")
    with pytest.raises(SettingsError, match="YAML"):
        load_settings(p)


def test_finalize_bounds_enforced_br15(tmp_path: Path) -> None:
    for bad in (5, 25):
        data = _repo_config_dict()
        data["sessions"]["t_finalize_s"] = bad
        with pytest.raises(SettingsError, match="BR-15"):
            load_settings(_write(tmp_path, data))
    # Bounds are inclusive.
    for ok in (10, 20):
        data = _repo_config_dict()
        data["sessions"]["t_finalize_s"] = ok
        assert load_settings(_write(tmp_path, data)).sessions.t_finalize_s == ok


def test_settings_are_frozen() -> None:
    s = load_settings(REPO_CONFIG)
    with pytest.raises(ValidationError):
        s.pipeline.fps = 99  # type: ignore[misc]


def test_the_clip_and_ring_sections_are_refused_not_ignored(tmp_path: Path) -> None:
    """SAC-57 removed the evidence clip and its ring buffer.

    The loader is closed, so a config still carrying `clips:` and `ring:` fails loudly
    instead of being read and ignored. That matters on an upgrade: a deployment whose
    config still sets `clips.store: true` would otherwise start, log nothing, and leave
    an operator believing evidence clips were being kept.
    """
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["clips"] = {"pre_s": 10, "post_s": 10, "retention_days": 90, "store": True}
    raw["ring"] = {"window_s": 60, "segment_len_s": 5}
    path = tmp_path / "stale-clips.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(SettingsError, match="clips"):
        load_settings(path)


def test_health_quality_thresholds_are_required_keys(tmp_path: Path) -> None:
    """FS-104's limits must be retunable without a code change (FSD reading rules)."""
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    del raw["health"]["scene_change_max"]
    path = tmp_path / "no-shift.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(SettingsError, match="scene_change_max"):
        load_settings(path)
