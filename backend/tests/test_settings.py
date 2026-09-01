"""SAC-7 AC2: the settings loader is strict, typed, and env-overridable."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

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


class TestAConfigCodeMismatchNamesBothDirections:
    """SAC-97: `config invalid` sent an operator to edit a file that was correct.

    The pilot's `api` and `session-manager` crash-looped behind a healthy dashboard. The
    only diagnostic was::

        SettingsError: config invalid (/srv/config/config.yaml):
        pipeline.max_sack_bed_width_frac   Extra inputs are not permitted
        fsm.exit_continuity_iou            Extra inputs are not permitted

    The file was not invalid — the image was four days stale and its model predated two
    keys the shipped config carried. But the message named a file and a path, and the
    action it invites would have deleted two keys the current code needs.

    **The first fix for that was wrong the other way, and an independent review caught
    it.** It read `extra_forbidden` as "the config is newer than the code" and told the
    operator to REDEPLOY and DO NOT EDIT. `extra_forbidden` does not mean that. It fires
    the same way for a key REMOVED by an upgrade — the ordinary direction, where the config
    is the stale one and deleting the key is exactly right, and which this very file
    already tests for `clips.store` (SAC-57). That operator was being told, in capitals,
    not to do the one thing that fixes it.

    So what is asserted here is that the message names **every** direction with the action
    each needs, and issues no imperative it cannot justify.
    """

    @staticmethod
    def _message(tmp_path: Path, mutate: Any) -> str:
        data = _repo_config_dict()
        mutate(data)
        with pytest.raises(SettingsError) as caught:
            load_settings(_write(tmp_path, data))
        return str(caught.value)

    @staticmethod
    def _two_unknown_keys(data: dict) -> None:
        """The shipped config as a build that does not know two of its keys sees it — the
        incident's own shape. Keys no release declares, so the condition is reproduced
        without depending on which keys this build happens to have."""
        data["pipeline"]["max_sack_bed_width_frac_v2"] = 0.8
        data["fsm"]["exit_continuity_iou_v2"] = 0.01

    def test_the_keys_are_named_so_they_can_be_looked_up(self, tmp_path: Path) -> None:
        message = self._message(tmp_path, self._two_unknown_keys)
        assert "pipeline.max_sack_bed_width_frac_v2" in message
        assert "fsm.exit_continuity_iou_v2" in message

    def test_it_does_not_open_by_blaming_the_file(self, tmp_path: Path) -> None:
        """The original defect: an operator acts on the first line."""
        message = self._message(tmp_path, self._two_unknown_keys)
        assert not message.startswith("config invalid")
        assert "do not edit the file until you know which" in message.lower()

    def test_BOTH_stale_directions_are_offered_with_their_own_remedy(self, tmp_path: Path) -> None:
        """The second defect. A message that names only "redeploy" is as wrong as one that
        names only "edit the file" — it is just wrong for a different operator."""
        message = self._message(tmp_path, self._two_unknown_keys)
        assert "THE BUILD IS STALE" in message and "Redeploy" in message
        assert "THE CONFIG IS STALE" in message and "Delete it" in message
        # ...and the third possibility, which is neither.
        assert "typo" in message

    def test_a_removed_key_is_not_told_to_redeploy_and_keep_it(self, tmp_path: Path) -> None:
        """The concrete case the review found: SAC-57 removed `clips`, so a config still
        carrying it is the STALE one. The previous wording told this operator `config is
        NEWER THAN THIS CODE`, `DO NOT EDIT THE CONFIG FILE`, `the fix is to REDEPLOY` —
        every clause false, and the imperative the opposite of the fix."""
        message = self._message(tmp_path, lambda d: d.__setitem__("clips", {"store": True}))
        assert "clips" in message
        assert "DO NOT EDIT THE CONFIG FILE" not in message
        assert "config is NEWER THAN THIS CODE" not in message
        # Deleting the key must be present as a remedy, because here it is the right one.
        assert "THE CONFIG IS STALE" in message and "Delete it" in message

    def test_a_genuinely_bad_value_still_blames_the_file(self, tmp_path: Path) -> None:
        """The other half of the distinction, unchanged: a real mistake in the file keeps
        the original wording. Any error that is not an unknown key really is the file."""
        message = self._message(tmp_path, lambda d: d["pipeline"].__setitem__("fps", "nope"))
        assert message.startswith("config invalid")
        assert "STALE" not in message
        assert "Redeploy" not in message

    def test_a_mismatch_AND_a_real_mistake_reports_both(self, tmp_path: Path) -> None:
        """A stale build can coincide with a genuine error, and silence about either
        restarts the whole investigation."""

        def mutate(d: dict) -> None:
            d["pipeline"]["fps"] = "nope"
            d["fsm"]["exit_continuity_iou_v2"] = 0.01

        message = self._message(tmp_path, mutate)
        assert message.startswith("config invalid")
        assert "fsm.exit_continuity_iou_v2" in message
        assert "THE BUILD IS STALE" in message and "THE CONFIG IS STALE" in message

    def test_the_mixed_message_warns_that_a_RENAME_reports_as_two_errors(
        self, tmp_path: Path
    ) -> None:
        """A renamed key raises `missing` for the old name and `extra_forbidden` for the
        new one — both from the same staleness. The earlier wording asserted the remaining
        errors were "genuine problems with the file", which is wrong in exactly the
        scenario SAC-97 describes."""

        def mutate(d: dict) -> None:
            d["fsm"]["renamed_key_v2"] = 0.5
            del d["pipeline"]["fps"]  # a required key gone: reports as `missing`

        message = self._message(tmp_path, mutate)
        assert "rename" in message.lower()

    def test_the_message_reads_correctly_for_ONE_key_and_for_MANY(self) -> None:
        """A defect the first fix shipped and substring assertions could not see.

        The message used to splice a plural noun into singular verbs, so the multi-key case
        rendered as "these keys belongs to a NEWER release", "was REMOVED", "Delete it",
        "the setting it controlled". Multi-key is the shape of the SAC-97 incident ITSELF
        (two keys), so the broken form was the one an operator would actually meet -- and
        every assertion in this class passed, because they check for substrings that sit
        either side of the agreement.

        Phrasing the bullets per key removes the agreement problem instead of hiding it, so
        this asserts the ungrammatical pairs are absent for BOTH counts rather than pinning
        one wording.
        """
        broken = (
            "these keys belongs",
            "these keys was",
            "these keys is",
            "this keys",
            "these key ",
        )
        for mutate in (
            lambda d: d["fsm"].__setitem__("only_one_v2", 0.1),
            self._two_unknown_keys,
        ):
            message = self._message(Path(tempfile.mkdtemp()), mutate)
            for phrase in broken:
                assert phrase not in message, f"ungrammatical: {phrase!r} in\n{message}"
            # And the substance still has to be there for both counts.
            assert "THE BUILD IS STALE" in message
            assert "THE CONFIG IS STALE" in message

    def test_the_shipped_config_still_loads(self) -> None:
        """Guard against a fix that makes every load noisy."""
        assert isinstance(load_settings(REPO_CONFIG), Settings)
