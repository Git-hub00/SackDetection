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


#: `ops/preflight-ingest.sh` exits 3 for "a precondition failed, nothing was changed" and
#: 4 for "you called this wrongly". Named so the tests below assert on the CODE rather
#: than on wording that will be reworded: classifying a security gate by grepping its
#: output is how a gate starts passing for the wrong reason.
PREFLIGHT_REFUSED = 3
PREFLIGHT_MISUSED = 4


@dataclass(frozen=True)
class Preflight:
    """One run of `ops/preflight-ingest.sh` against a throwaway tree."""

    returncode: int
    output: str
    root: Path

    @property
    def refused(self) -> bool:
        return self.returncode == PREFLIGHT_REFUSED


def preflight(
    tmp_path: Path,
    *args: str,
    config: str | None = None,
    config_kind: str = "file",
    env: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> Preflight:
    """Run the SHIPPED preflight against a tree assembled to be in one exact state.

    A throwaway tree, for the same reason `render` uses one: the script reads
    `ops/mediamtx.yml` beside itself, and on a developer's machine that file is the one
    their own stack is running.

    `config_kind` is the point of this helper. The states that matter are not all
    "contents of a file" — the defect this script exists for produces a DIRECTORY at that
    path, and a test that could only write file contents could not express the case it
    most needs to cover.

      absent     the path does not exist — a fresh checkout
      file       a regular file holding `config`
      directory  what Docker leaves behind when it fabricates a missing bind mount
      empty      a zero-byte file, i.e. an interrupted render

    `extra_env` adds variables to the otherwise minimal environment. The script reads
    INGEST_ALLOW_ANONYMOUS, which is the operator's acknowledgement that a
    `make-ingest-config --open` render is deliberate; `ops/deploy.sh` runs the preflight
    with no arguments, so an environment variable is the only channel that reaches it.
    """
    root = tmp_path / "tree"
    ops = root / "ops"
    ops.mkdir(parents=True)
    shutil.copy(OPS / "preflight-ingest.sh", ops / "preflight-ingest.sh")
    shutil.copy(OPS / "mediamtx.template.yml", ops / "mediamtx.template.yml")

    target = ops / "mediamtx.yml"
    if config_kind == "file":
        assert config is not None, "config_kind='file' needs contents"
        target.write_text(config, encoding="utf-8")
    elif config_kind == "directory":
        target.mkdir()
    elif config_kind == "empty":
        target.write_bytes(b"")
    elif config_kind != "absent":
        raise AssertionError(f"unknown config_kind {config_kind!r}")

    if env is not None:
        (root / ".env").write_text(env, encoding="utf-8")

    run_env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "NO_COLOR": "1"}
    run_env.update(extra_env or {})
    done = subprocess.run(  # noqa: S603
        ["bash", str(ops / "preflight-ingest.sh"), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=run_env,
    )
    return Preflight(done.returncode, done.stdout + done.stderr, root)


#: `ops/check-ingest.ps1 -ConfigOnly` uses the SAME exit codes as
#: `ops/preflight-ingest.sh`, deliberately: the two scripts are the Windows and the
#: macOS/Linux answer to one question, and a reader comparing them should not have to
#: learn two numbering schemes. 0 = publishing needs a password on every declared path,
#: 3 = refused.
CHECK_INGEST_REFUSED = PREFLIGHT_REFUSED


@dataclass(frozen=True)
class PsCheck:
    """One run of `ops/check-ingest.ps1 -ConfigOnly` against a throwaway config."""

    returncode: int
    output: str

    @property
    def refused(self) -> bool:
        return self.returncode == CHECK_INGEST_REFUSED


def require_pwsh() -> str:
    """PowerShell is a HARD requirement of the tests that execute `check-ingest.ps1`.

    They FAIL rather than skip, and the reason is the same one that makes the merged
    compose sweep fail rather than skip: they are the ONLY coverage of that script's
    publish verdict. Every other test on it is a string search, and a string search is
    what let the script print "[ OK ] publishing requires a password" for a config
    MEASURED as accepting an anonymous publish — the F1 breach, on the only path a Windows
    operator has. A search cannot catch that, because the string it would look for is
    exactly the string the script prints.

    The project already runs `pwsh` as a review gate (the AST parse of `ops/*.ps1`), so
    this is a tool the change is checked with rather than a new dependency invented here.
    Install: `apt install powershell` / `brew install powershell`, or see
    https://learn.microsoft.com/powershell/scripting/install/installing-powershell.

    This is a deliberate trade against the suite's convention for optional BINARIES —
    `test_live_stream_lag.py` skips without `mediamtx`/`ffmpeg`. Those tests measure
    behaviour under load. This one decides whether a security verdict is true, and the
    script's own rule, inherited from `ops/preflight-ingest.sh`, is that a check which
    cannot run must not report success.
    """
    found = shutil.which("pwsh")
    assert found is not None, (
        "`pwsh` is not on PATH, so the tests that EXECUTE ops/check-ingest.ps1 cannot "
        "run. They fail rather than skip: they are the only coverage of that script's "
        "publish verdict — every other test on it is a string search, and a string search "
        "is what allowed it to print '[ OK ] publishing requires a password' for a config "
        "measured as accepting an anonymous publish. Install PowerShell 7 (apt install "
        "powershell / brew install powershell); the project already runs pwsh as a review "
        "gate over ops/*.ps1"
    )
    return found


def check_ingest(
    tmp_path: Path,
    *args: str,
    config: str | None = None,
    config_kind: str = "file",
) -> PsCheck:
    r"""Run the SHIPPED `ops/check-ingest.ps1 -ConfigOnly` against one exact config state.

    THE SHIPPED FILE, not a copy of its logic and not a search of its text. `-ConfigOnly`
    exists so the one security-relevant section can be executed without the twenty-nine
    Windows-only cmdlets and the thirty-second sleep around it; the function it calls is
    the same function a real `.\ops\check-ingest.ps1` run calls.

    `config_kind` matches `preflight()` above, for the same reason: the states that matter
    are not all "contents of a file", and the directory case is the one an affected
    operator is actually in.
    """
    pwsh = require_pwsh()
    tmp_path.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "mediamtx.yml"
    if config_kind == "file":
        assert config is not None, "config_kind='file' needs contents"
        target.write_text(config, encoding="utf-8")
    elif config_kind == "directory":
        target.mkdir(parents=True)
    elif config_kind == "empty":
        target.write_bytes(b"")
    elif config_kind != "absent":
        raise AssertionError(f"unknown config_kind {config_kind!r}")

    done = subprocess.run(  # noqa: S603
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(OPS / "check-ingest.ps1"),
            "-ConfigOnly",
            "-ConfigPath",
            str(target),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "NO_COLOR": "1", "HOME": str(tmp_path)},
    )
    return PsCheck(done.returncode, done.stdout + done.stderr)
