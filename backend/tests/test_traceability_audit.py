"""SAC-141 — the audit must not rewrite the document it reports on.

``python3 tools/traceability.py --markdown`` reads like a report generator and used to
write ``docs/traceability.md`` as a side effect. The damaging part was what it wrote from an
incomplete checkout: in a sparse worktree with ``training/`` excluded — the configuration
eleven ticket agents were running in — it did not fail, warn or refuse. It silently rewrote
**four** rows to drop the training files: ``DR-101`` lost three files, ``NFR-204`` four, and
``FS-306`` and ``FS-1002`` one each, because from its point of view those files genuinely were
not there. A gate artefact quietly losing four requirement rows, edited by somebody who
thought they were running a report.

SAC-141 says two, and so did the first version of this docstring. ``d11802c``'s commit message
had already flagged that understatement — *"the agent contract's hand-written warning names
only two of those four"* — so writing two here reintroduced the defect the previous commit
recorded. The authority is ``REFUSAL`` in ``tools/traceability.py``, which names all four and
is the text the tool actually prints.

The ticket asked for three things. Two were built and had nothing asserting them:

1. the write made explicit — ``--markdown`` to stdout, ``--write`` to the file;
2. a refusal from an incomplete checkout, naming what is absent;
3. **a test.** This is (3).

The refusal is the one that actually prevents the corruption, since a person may
legitimately want to write the file — so it is tested by running the tool, not by reading
it. Both tests below drive the real ``tools/traceability.py`` as a subprocess: the whole
audit takes about 0.3 s in a full checkout, and the refusal path exits before it scans
anything, so there is no reason to settle for a structural check of the source.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL = REPO_ROOT / "tools" / "traceability.py"
MATRIX = REPO_ROOT / "docs" / "traceability.md"


def _run(*args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(TOOL), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


class TestAskingForTheMatrixDoesNotRewriteIt:
    """``--markdown`` prints; only ``--write`` touches the controlled document."""

    def test_markdown_prints_the_matrix_and_leaves_the_file_untouched(self) -> None:
        before = MATRIX.read_bytes()

        result = _run("--markdown")

        assert result.returncode == 0, result.stderr
        assert MATRIX.read_bytes() == before, (
            "tools/traceability.py --markdown rewrote docs/traceability.md. That is SAC-141: "
            "a gate artefact edited as the side effect of a report. --write is the flag that "
            "may touch it."
        )
        # The matrix goes to stdout, so `--markdown > file` is the explicit form of the side
        # effect the flag used to perform behind the caller's back.
        assert "| Requirement |" in result.stdout, (
            f"--markdown printed no matrix to stdout. stdout began: {result.stdout[:200]!r}"
        )

    def test_the_summary_aside_stays_out_of_the_document_on_stdout(self) -> None:
        """A human aside on stdout would corrupt `--markdown > docs/traceability.md`.

        The point of moving the write to `--write` was that the redirect becomes the
        supported way to regenerate the file. That only holds while stdout is the document
        and nothing else, which is why the summary goes to stderr under `--markdown`.
        """
        result = _run("--markdown")

        assert result.stdout.lstrip().startswith(("#", "|")), (
            "stdout under --markdown must be the document and nothing else; it began "
            f"{result.stdout[:120]!r}"
        )


class TestAPartialCheckoutIsRefusedRatherThanReported:
    """The half of SAC-141 that prevents the corruption rather than relocating it."""

    def test_an_absent_scanned_tree_refuses_exit_2_and_names_what_is_missing(
        self, tmp_path: Path
    ) -> None:
        """Reproduces the sparse worktree that caused the ticket, then asserts the refusal.

        A copy of the repository skeleton is built with ``training/`` absent — the tree the
        agent worktrees exclude, at 346 MB tracked — and a pre-existing matrix is placed in
        it so that a silent rewrite would be visible as a changed file rather than as a
        missing one. That is the shape of the original defect: the tool ran, exited 0, and
        left a shorter matrix behind.
        """
        for relative in ("docs", "programs", "backend", "frontend", "tools"):
            source = REPO_ROOT / relative
            if source.is_dir():
                shutil.copytree(
                    source,
                    tmp_path / relative,
                    symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "node_modules", "*.pyc"),
                )
        sentinel = b"# not the matrix\n"
        (tmp_path / "docs" / "traceability.md").write_bytes(sentinel)
        assert not (tmp_path / "training").exists(), "the fixture must not have training/"

        result = subprocess.run(  # noqa: S603
            [sys.executable, str(tmp_path / "tools" / "traceability.py"), "--markdown"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 2, (
            "an incomplete checkout must be refused, not reported on. "
            f"exit={result.returncode}, stderr={result.stderr[:400]!r}"
        )
        assert "refusing to run" in result.stderr
        # Read the ABSENT-INPUTS block, not the whole message. `training` appears in the
        # refusal's narrative body for every absence, so `"training" in stderr` — which is
        # what this asserted first — passes even when the missing input is something else
        # entirely. Round 2's review proved it by deleting `backend/tests` with `training/`
        # present: the refusal named `backend/tests` and the assertion still passed.
        header, _, body = result.stderr.partition("absent from this checkout:")
        assert body, f"the refusal changed shape; stderr={result.stderr[:400]!r}"
        named = [
            line.strip() for line in body.split("Every one of them")[0].splitlines() if line.strip()
        ]
        assert named == ["training"], (
            "the refusal must name exactly the input this fixture removed, or it is not "
            f"telling the reader where to look. It named {named}"
        )
        assert (tmp_path / "docs" / "traceability.md").read_bytes() == sentinel, (
            "the refusal path wrote to the matrix anyway"
        )

    def test_write_is_refused_from_a_partial_checkout_too(self, tmp_path: Path) -> None:
        """`--write` is the flag allowed to touch the file, which is not permission to lie.

        Tested separately because the refusal guards the two flags for different reasons:
        `--markdown` must not write at all, and `--write` must not write a matrix built
        from inputs it could not read. A guard placed after the flag check would pass the
        test above and still corrupt the document here.
        """
        for relative in ("docs", "programs", "backend", "frontend", "tools"):
            source = REPO_ROOT / relative
            if source.is_dir():
                shutil.copytree(
                    source,
                    tmp_path / relative,
                    symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "node_modules", "*.pyc"),
                )
        sentinel = b"# not the matrix\n"
        (tmp_path / "docs" / "traceability.md").write_bytes(sentinel)

        result = subprocess.run(  # noqa: S603
            [sys.executable, str(tmp_path / "tools" / "traceability.py"), "--write"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 2, f"exit={result.returncode}"
        assert (tmp_path / "docs" / "traceability.md").read_bytes() == sentinel, (
            "--write overwrote the matrix from a checkout the tool could not fully read. "
            "This is the SAC-141 corruption with the flag the ticket made explicit."
        )
