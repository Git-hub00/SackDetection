"""Render ops/mediamtx.yml the way an operator does, so tests can assert on the file
MediaMTX actually reads.

Every defect the ingest config has shipped got past a test that *inspected* the
template and never rendered it: the first one wrote settings MediaMTX 1.x had removed,
and the test passed because it searched the file for a string. The template is not the
artifact — the rendered file is, it is the only thing between a public port and
strangers, and since SAC-82 it is also the file whose SHAPE changes with the number of
cameras. So these helpers run the real generator into a throwaway tree and hand back
both the process result and the parsed YAML.

Kept beside `dbutil.py` rather than inside a test module because two files assert on
this render (`test_ingest_paths.py` and `test_compose.py`), and two copies of a render
helper are two helpers that drift.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
OPS = REPO_ROOT / "ops"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

#: The bytes `ops/make-ingest-config.sh` produced for a single-camera .env *before*
#: MTX_INGEST_PATHS existed, captured from that script. The pilot VM is publishing to
#: `phone/live` right now, so the one-path render has to stay exactly this.
SINGLE_CAMERA_GOLDEN = FIXTURES / "mediamtx_single_camera.yml"

#: The path the pilot VM publishes to, and the generator's default when
#: MTX_INGEST_PATHS is unset.
LIVE_PATH = "phone/live"

#: A password that satisfies every rule the generator enforces: no `: # & = ?`, no
#: whitespace, no placeholder string, twelve characters or more.
GOOD_PASS = "aVeryLongRandomPass"
SECOND_PASS = "anotherLongRandomPass"
THIRD_PASS = "aThirdLongRandomPass"


def env_text(**pairs: str) -> str:
    """`.env` content, keys in the order given — so a test reads like the file it writes."""
    return "".join(f"{key}={value}\n" for key, value in pairs.items())


def live_env(**extra: str) -> str:
    """The .env the pilot VM has today: the two unsuffixed keys and nothing else."""
    return env_text(MTX_PUBLISH_USER="phone", MTX_PUBLISH_PASS=GOOD_PASS, **extra)


@dataclass(frozen=True)
class Render:
    """One run of the generator: what it exited with, what it said, what it wrote."""

    returncode: int
    output: str
    path: Path

    @property
    def wrote_a_file(self) -> bool:
        return self.path.is_file()

    @property
    def text(self) -> str:
        return self.path.read_text(encoding="utf-8")

    @property
    def config(self) -> dict[str, Any]:
        parsed = yaml.safe_load(self.text)
        assert isinstance(parsed, dict), parsed
        return parsed

    @property
    def declared(self) -> list[str]:
        """The paths MediaMTX will accept a stream on, in file order."""
        return list(self.config["paths"])

    @property
    def users(self) -> list[dict[str, Any]]:
        return list(self.config["authInternalUsers"])

    def entries_allowing(self, action: str) -> list[dict[str, Any]]:
        return [
            user
            for user in self.users
            if any(perm["action"] == action for perm in user["permissions"])
        ]

    def paths_allowed(self, user: dict[str, Any], action: str) -> set[str]:
        return {perm["path"] for perm in user["permissions"] if perm["action"] == action}


def render(tmp_path: Path, env: str, *args: str, template: str | None = None) -> Render:
    """Run `ops/make-ingest-config.sh` against a throwaway copy of `ops/`.

    A copy because the script writes `ops/mediamtx.yml` beside itself, and a test must
    not touch the working tree's rendered config — on a developer's machine that file is
    the one their own stack is running.

    `template` replaces the template text, for asserting that the generator refuses a
    shape it cannot fill rather than writing a file anyway.
    """
    ops = tmp_path / "ops"
    ops.mkdir(parents=True)
    shutil.copy(OPS / "make-ingest-config.sh", ops / "make-ingest-config.sh")
    if template is None:
        shutil.copy(OPS / "mediamtx.template.yml", ops / "mediamtx.template.yml")
    else:
        (ops / "mediamtx.template.yml").write_text(template, encoding="utf-8")
    (tmp_path / ".env").write_text(env, encoding="utf-8")
    done = subprocess.run(  # noqa: S603
        ["bash", str(ops / "make-ingest-config.sh"), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return Render(done.returncode, done.stdout + done.stderr, ops / "mediamtx.yml")


def template_text() -> str:
    return (OPS / "mediamtx.template.yml").read_text(encoding="utf-8")


def render_ok(tmp_path: Path, env: str, *args: str) -> Render:
    """`render`, refusing to hand back a failed run — so a test that meant to assert on
    a rendered config cannot quietly assert on the absence of one instead."""
    result = render(tmp_path, env, *args)
    assert result.returncode == 0, result.output
    assert result.wrote_a_file, result.output
    return result


def default_render(tmp_path: Path) -> Render:
    """What the pilot VM's .env renders: `phone/live` from the two unsuffixed keys."""
    return render_ok(tmp_path, live_env())
