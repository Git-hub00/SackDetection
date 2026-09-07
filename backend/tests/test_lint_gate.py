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

SAC-141: the repository's own tools, checked the same way
---------------------------------------------------------

The second half of this file guards `tools/traceability.py`, for the same reason: nothing
outside a hand-written warning was watching it. `--markdown` **wrote** `docs/traceability.md`
as a side effect of being asked for a report, and in this sparse worktree — `training/`
absent, as the paragraph above says — the rewrite was a silent corruption. Measured on
7 September 2026 by running the pre-fix script in two `git archive HEAD` copies of this
tree, one with `training/` and one without, and diffing the two documents it produced:

    -| DR-101 | UNTESTED | backend/tests/fixtures/scenarios.py, training/evaluate.py,
    -                      training/site_dataset.py, training/synth/scene.py | — |
    +| DR-101 | UNTESTED | backend/tests/fixtures/scenarios.py | — |

with `NFR-204` losing four training files and `FS-306` and `FS-1002` one each. Four rows
withdrawing coverage because of the shape of the checkout, in a document a gate reads as
coverage. The tool now prints to stdout under `--markdown`, writes only under `--write`,
and refuses to run at all when an input tree is absent.
"""

from __future__ import annotations

import shutil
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


TRACEABILITY = REPO_ROOT / "tools" / "traceability.py"
MATRIX = REPO_ROOT / "docs" / "traceability.md"

#: Every input `tools/traceability.py` reads requirement ids out of. Directories first,
#: then the four controlled documents; the tool refuses unless all of them are present.
TRACEABILITY_TREES = ("backend/app", "backend/tests", "frontend/src", "training")
TRACEABILITY_DOCUMENTS = (
    "docs/fsd.md",
    "docs/tdd.md",
    "programs/sack-detection/brd.md",
    "programs/sack-detection/program.yaml",
)


def _traceability(*args: str, script: Path) -> subprocess.CompletedProcess[str]:
    """The audit script, on the interpreter running the suite — see `_ruff` for why.

    `script` is the copy to run, not a working directory: the tool derives the repository
    root from `__file__`, so which tree it audits is decided by where the file sits and
    `cwd` has no effect at all. Passing the original while pointing `cwd` at a stub tree
    silently audits this worktree instead — measured, it is how the first draft of the
    test below passed for the wrong reason.
    """
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, str(script), *args],
        cwd=script.parent,
        capture_output=True,
        text=True,
        check=False,
    )


def _stub_tree(root: Path) -> Path:
    """The minimum shape the audit requires: every input present, all of them empty.

    Empty on purpose. The guard under test asks only whether each input EXISTS, so an
    empty tree isolates it from anything the real documents contain, and the run gets far
    enough to fail on `no requirement documents found` instead — which is what
    distinguishes "the guard let it through" from "the guard fired".
    """
    tools = root / "tools"
    tools.mkdir()
    shutil.copy(TRACEABILITY, tools / TRACEABILITY.name)
    for relative in TRACEABILITY_TREES:
        (root / relative).mkdir(parents=True, exist_ok=True)
    for relative in TRACEABILITY_DOCUMENTS:
        document = root / relative
        document.parent.mkdir(parents=True, exist_ok=True)
        document.write_text("", encoding="utf-8")
    (root / "docs").mkdir(exist_ok=True)
    return tools / TRACEABILITY.name


def test_the_audit_does_not_rewrite_the_matrix_when_asked_for_a_report() -> None:
    """`--markdown` against the REAL `docs/traceability.md`, which must not move.

    This is the whole of SAC-141 in one assertion, and it is run against the committed
    document rather than a copy because a copy is exactly what the pre-fix script would
    not have been pointed at. Safe now, and only now: before the fix this call rewrote the
    file from whatever the checkout happened to contain.

    Passes in both shapes of checkout, and asserts the right thing in each: a sparse tree
    refuses (exit 2), a full tree renders to stdout (exit 0). Either way the bytes on disk
    are unchanged, which is the property the ticket is about.
    """
    if not MATRIX.is_file():
        return
    before = MATRIX.read_bytes()
    done = _traceability("--markdown", script=TRACEABILITY)
    after = MATRIX.read_bytes()
    assert after == before, (
        "`tools/traceability.py --markdown` rewrote docs/traceability.md. That side effect "
        "is SAC-141: in a sparse worktree it drops the training/ references from DR-101, "
        "NFR-204, FS-306 and FS-1002 and the shorter matrix reads as withdrawn coverage. "
        "Rendering belongs on stdout; --write is the flag that may touch the document."
    )
    if done.returncode == 0:
        assert done.stdout.startswith("# Traceability matrix"), (
            "--markdown exited 0 without putting the document on stdout; it now has to "
            f"produce the report somewhere. stdout began: {done.stdout[:120]!r}"
        )
    else:
        assert done.returncode == 2 and "refusing to run" in done.stderr, (
            f"unexpected exit {done.returncode} from --markdown:\n{done.stderr}"
        )


def test_the_audit_refuses_when_a_tree_it_scans_is_absent(tmp_path: Path) -> None:
    """A partial checkout gets a refusal naming the gap, not a shorter matrix.

    Both halves are asserted, because only the pair is a guard: with `training/` present
    the run gets past the check (and stops later, on the empty stub documents), and with
    it removed the check fires and names it. Without the first half a guard that refused
    unconditionally would pass.
    """
    complete = tmp_path / "complete"
    complete.mkdir()
    allowed = _traceability("--write", script=_stub_tree(complete))
    assert "refusing to run" not in allowed.stderr, (
        "the audit refused a tree that has every input it needs, so the test below proves "
        f"nothing:\n{allowed.stderr}"
    )

    partial = tmp_path / "partial"
    partial.mkdir()
    copy = _stub_tree(partial)
    shutil.rmtree(partial / "training")
    refused = _traceability("--write", script=copy)
    assert refused.returncode == 2, (
        f"the audit ran in a tree with no training/ and exited {refused.returncode}; a "
        "matrix computed from a subset of the trees it scans is wrong, not shorter"
    )
    assert "training" in refused.stderr, (
        f"the refusal does not name what is absent, which is the whole of it:\n{refused.stderr}"
    )
    assert not (partial / "docs" / "traceability.md").exists(), (
        "the audit refused and wrote the matrix anyway"
    )
