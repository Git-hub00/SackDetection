"""The repository ROOT is lint-clean, and something other than a person checks it.

SAC-144. `.github/workflows/ci.yml` lints `backend/` only, so `ruff` run from the
repository root had never been part of any gate. Measured from this worktree on
6 Sep 2026, before `ruff.toml` was added at the root:

    cd <repo root> && python3 -m ruff check .          -> Found 13 errors  (4 files)
    cd <repo root> && python3 -m ruff format --check . -> 9 files would be reformatted

That figure is a property of the CHECKOUT, not of the repository: this worktree is a
sparse checkout with `training/` absent. Quote it with the tree it was measured in or
not at all.

This file is the check that keeps the root at zero. It is a test rather than a CI step
because a CI step is a change to `ci.yml`, and a test runs everywhere the suite runs —
including on a developer's machine before the push, which is where the 13 errors should
have been caught in the first place.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ruff(*args: str) -> subprocess.CompletedProcess[str]:
    """Ruff, from the repository ROOT, on the interpreter running the suite.

    `sys.executable -m ruff` and not a bare `ruff`: `backend/pyproject.toml` explains at
    length that a bare binary on PATH may be a different install on a different
    interpreter, and a gate that two installs answer differently is not a gate.

    `--no-cache` so the answer is computed from the tree rather than read back from
    `.ruff_cache`, which a previous run with a previous configuration may have filled.
    """
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "ruff", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_ruff_check_is_clean_from_the_repository_root() -> None:
    done = _ruff("check", ".", "--no-cache", "--output-format=concise")
    assert done.returncode == 0, (
        "`python3 -m ruff check .` from the repository root is not clean. CI lints "
        f"backend/ only, so this test is the only thing that looks:\n{done.stdout}{done.stderr}"
    )


def test_ruff_format_is_clean_from_the_repository_root() -> None:
    """The formatter too, and for a reason the check gate does not cover.

    Without a root configuration the formatter used ruff's default line length of 88
    while `backend/` used 100, so the same tree had two answers about its own width.
    """
    done = _ruff("format", "--check", ".")
    assert done.returncode == 0, (
        "`python3 -m ruff format --check .` from the repository root is not clean:\n"
        f"{done.stdout}{done.stderr}"
    )


def test_the_root_says_the_same_thing_as_the_backend() -> None:
    """One tree, one standard — asserted, not asserted-in-a-comment.

    The root configuration exists to stop files outside `backend/` being judged against
    ruff's built-in default, which is both stricter than this project's standard and
    unpinned across ruff releases. That only holds while the two selections agree; if a
    later commit widens one of them, this fails and names which.
    """
    root = tomllib.loads((REPO_ROOT / "ruff.toml").read_text(encoding="utf-8"))
    backend = tomllib.loads((REPO_ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    theirs = backend["tool"]["ruff"]
    assert root["lint"]["select"] == theirs["lint"]["select"], (
        f"root selects {root['lint']['select']}, backend selects {theirs['lint']['select']} — "
        "one tree with two standards is what SAC-144 was"
    )
    assert root["line-length"] == theirs["line-length"]
    assert root["target-version"] == theirs["target-version"]
