"""SAC-83: the clone-size table in `docs/LOCAL-SETUP.md`, recomputed from git on every run.

WHY THIS FILE EXISTS

A fresh clone of this repository is about 1.1 GB, and the largest single item in it is not
the four shipped detectors — it is `training/dataset/synth/`, 8,801 generated files that no
runtime path reads. `docs/LOCAL-SETUP.md` now says so, in a table, with the commands each
figure came from, and records the decision to keep the dataset tracked anyway.

That table is exactly the kind of claim this repository has repeatedly found to be wrong:
a size quoted from a `du` of somebody's working checkout, which drifts with every fetch and
cannot be reproduced by the next person. Two figures for this very paragraph were already
found wrong once and are corrected in `docs/github-completeness.md` — it had said "3,200-odd"
JPEGs and "1.3 GB with history", neither of which was measured.

So the working-tree half of the table is **recomputed here** from `git ls-tree -r -l HEAD`,
which reads the object database rather than the filesystem and therefore gives the same
answer in a sparse checkout, on a branch, and on a machine that has never run the training
code. If the dataset is removed, moved, or grows, this fails and the document has to be
edited in the same commit.

WHAT IS DELIBERATELY *NOT* RECOMPUTED

The `.git` row — 483 MiB, the pack a clone downloads. Measuring it means running
`git pack-objects` over the whole history, which took just over two minutes on the machine
this was written on. That is not a per-run cost worth paying, so the document states the
command beside the figure and this file asserts only that the command is still recorded
next to it. The figure is attributable rather than continuously verified, and saying which
of the two it is, is the point.

TOLERANCES, AND WHY THEY ARE NOT ALL THE SAME

`training/dataset/synth/` and `models/` are frozen sets, so their file counts are asserted
**exactly**. The whole-tree row moves whenever anybody commits anything, and the document's
row is dated to `53d2fef` while this test reads `HEAD`, so those counts get a small margin.
Sizes are all held to 1 MiB, which is tight enough that one committed binary trips it.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DOC = REPO / "docs" / "LOCAL-SETUP.md"

MIB = 2**20

#: The prefixes the document breaks the working tree down by, in the order it lists them.
SYNTH = "training/dataset/synth/"
MODELS = "models/"


def _doc_text() -> str:
    """The document, or a skip. `backend/` ships on its own in the deployment bundle and
    must not acquire `docs/` as a new load-bearing dependency — the same rule
    `test_documented_claims.py` states and follows."""
    if not DOC.exists():
        pytest.skip(f"{DOC} is absent; this is a backend-only tree")
    return DOC.read_text(encoding="utf-8")


def _tree_sizes() -> dict[str, tuple[int, int]]:
    """{group: (bytes, file count)} for HEAD's tree, read from git rather than from disk.

    `git ls-tree` walks the commit's tree, so `training/` being excluded from a sparse
    checkout — as it is in every worktree this was developed in — changes nothing.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not on PATH")
    proc = subprocess.run(
        ["git", "ls-tree", "-r", "-l", "HEAD"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if proc.returncode != 0:
        pytest.skip(f"not a git checkout: {proc.stderr.strip()}")

    totals: dict[str, list[int]] = {SYNTH: [0, 0], MODELS: [0, 0], "other": [0, 0], "all": [0, 0]}
    for line in proc.stdout.splitlines():
        meta, _, path = line.partition("\t")
        fields = meta.split()
        # mode, type, sha, size. Non-blobs (submodules) carry "-" as the size.
        if len(fields) != 4 or fields[1] != "blob":
            continue
        size = int(fields[3])
        group = SYNTH if path.startswith(SYNTH) else MODELS if path.startswith(MODELS) else "other"
        totals[group][0] += size
        totals[group][1] += 1
        totals["all"][0] += size
        totals["all"][1] += 1
    assert totals["all"][1] > 100, "git ls-tree returned almost nothing; the parse is wrong"
    return {k: (v[0], v[1]) for k, v in totals.items()}


def _row(label: str) -> tuple[int, int | None]:
    """(MiB, file count) as the document's table states them for one row."""
    text = _doc_text()
    match = re.search(
        rf"^\|\s*{re.escape(label)}\s*\|\s*\*\*([\d,]+) MiB\*\*[^|]*\|\s*([\d,]*|—)\s*\|",
        text,
        re.MULTILINE,
    )
    assert match, f"docs/LOCAL-SETUP.md has no clone-size row for {label!r}"
    count = match.group(2).replace(",", "")
    return int(match.group(1).replace(",", "")), int(count) if count.isdigit() else None


class TestTheCloneSizeTableIsStillTrue:
    def test_the_generated_dataset_is_the_largest_thing_in_the_working_tree(self) -> None:
        """The document's headline claim, and the one a reader acts on: the biggest item in
        a clone is the synthetic training set, not the shipped detectors. Recomputed, not
        quoted — this is the sentence that sends somebody to §`What the 1.1 GB is`."""
        sizes = _tree_sizes()
        assert sizes[SYNTH][0] > sizes[MODELS][0] > sizes["other"][0], sizes
        assert "**the generated training images are the largest single item in the clone**" in (
            _doc_text()
        )

    @pytest.mark.parametrize(
        ("label", "group", "exact_count"),
        [
            ("— of which `training/dataset/synth/`", SYNTH, True),
            ("— of which `models/`", MODELS, True),
            ("the working tree it checks out", "all", False),
            (
                "— everything else: all the code, tests, docs, ops scripts, fixtures and config",
                "other",
                False,
            ),
        ],
    )
    def test_each_row_matches_what_git_says(
        self, label: str, group: str, exact_count: bool
    ) -> None:
        stated_mib, stated_files = _row(label)
        actual_bytes, actual_files = _tree_sizes()[group]
        actual_mib = actual_bytes / MIB
        assert abs(actual_mib - stated_mib) <= 1.0, (
            f"docs/LOCAL-SETUP.md says {label} is {stated_mib} MiB; git says "
            f"{actual_mib:.1f} MiB. Re-measure the table in the commit that moved it."
        )
        if stated_files is None:
            return
        if exact_count:
            assert actual_files == stated_files, (
                f"docs/LOCAL-SETUP.md says {label} holds {stated_files} files; git says "
                f"{actual_files}. That set is meant to be frozen."
            )
        else:
            # Dated to 53d2fef in the document and read at HEAD here, so ordinary commits
            # move it by a handful. Twenty-five is a change worth re-measuring for.
            assert abs(actual_files - stated_files) <= 25, (
                f"docs/LOCAL-SETUP.md says {label} holds {stated_files} files; git says "
                f"{actual_files}."
            )

    def test_the_percentages_add_up_to_what_the_document_prints(self) -> None:
        """A share is easier to get wrong than a size, because it has to be recomputed when
        anything else changes. Two of these are the reason the row order is what it is."""
        sizes = _tree_sizes()
        total = sizes["all"][0]
        for label, group in (
            ("— of which `training/dataset/synth/`", SYNTH),
            ("— of which `models/`", MODELS),
        ):
            match = re.search(
                rf"^\|\s*{re.escape(label)}\s*\|[^|]*?—\s*([\d.]+)%", _doc_text(), re.MULTILINE
            )
            assert match, f"no percentage stated for {label!r}"
            stated = float(match.group(1))
            actual = 100 * sizes[group][0] / total
            assert abs(actual - stated) <= 0.5, (
                f"docs/LOCAL-SETUP.md says {label} is {stated}% of the tree; git says {actual:.1f}%"
            )

    def test_the_prose_share_is_the_tree_share_and_says_so(self) -> None:
        """The rounded share the paragraph under the table quotes, and the noun on it.

        That sentence used to read "99% of the download is those two directories". The
        percentage was right and the noun was not: 62.5 + 36.3 are shares of the WORKING
        TREE, which is the second row, while "the download" is the first row and a
        different denominator — the one distinction the whole section exists to draw. So
        the noun is asserted here as well as the number.
        """
        sizes = _tree_sizes()
        share = 100 * (sizes[SYNTH][0] + sizes[MODELS][0]) / sizes["all"][0]
        match = re.search(
            r"largest single item in the clone\*\*[^.]*?and (\d+)% of the \*(.+?)\*",
            _doc_text(),
            re.DOTALL,
        )
        assert match, "docs/LOCAL-SETUP.md no longer states a rounded share under the table"
        stated, noun = int(match.group(1)), match.group(2)
        assert noun == "working tree", (
            f"the paragraph calls {stated}% a share of {noun!r}; 62.5% + 36.3% are shares "
            "of the working tree, not of the pack a clone downloads"
        )
        assert stated == round(share), (
            f"docs/LOCAL-SETUP.md says {stated}% of the working tree; git says {share:.2f}%"
        )

    def test_the_unrecomputed_figure_keeps_the_command_that_produced_it(self) -> None:
        """The `.git` row is attributed rather than verified — see this module's docstring.
        An attributed figure with no method beside it is just a number somebody remembers,
        so the method staying next to it is what the row's honesty rests on."""
        text = _doc_text()
        assert "| the history it downloads (`.git`) | **483 MiB** (506.3 MB) |" in text
        assert "git pack-objects --revs --stdout --delta-base-offset" in text
        assert "Measured on `53d2fef`, 6 September 2026" in text
        # And the document has to say which of the two each row is. The literal pinned
        # above FREEZES the `.git` figure rather than checking it: if the pack grows to
        # 600 MiB that assertion still holds 483 and the suite stays green. A document that
        # tells the reader "the figures above cannot go quietly stale" full stop is
        # therefore claiming this file does something for that row that it does not.
        # Matched in pieces that do not span a line wrap, for the reason the decision test
        # below gives: a literal across the wrap fails on a reflow rather than on a rewrite.
        for piece in ("**The other two rows are", "not recomputed and this is the difference.**"):
            assert piece in text, (
                "docs/LOCAL-SETUP.md claims more coverage for this test than it has: the "
                f"recomputation covers the four working-tree rows only ({piece!r} missing)"
            )

    def test_the_decision_to_keep_the_dataset_is_recorded_with_its_reasoning(self) -> None:
        """AC4 asks for a decision recorded either way. A decision with no reasoning is a
        preference, and the next person re-opens it; these are the two facts that settle it.
        """
        text = _doc_text()
        assert "**`training/dataset/synth/` also stays, tracked, and this is the record" in text
        assert "would not make a clone smaller to download" in text
        # Matched in two pieces: the sentence is wrapped in the source, and a single
        # literal spanning the wrap would fail on a reflow rather than on a rewrite.
        assert "needs the owner's explicit say-so" in text
        assert "given, so it was not done." in text

    def test_the_shallow_clone_shortcut_is_measured_and_not_recommended_blind(self) -> None:
        """`--depth 1` is the reflex answer to a big clone and here it saves 3.5%, because
        the pack is this tree's blobs rather than history. The measurement is what stops
        that advice being given.

        The document used to say those blobs were the JPEGs. Measured by packing the
        complement of each extension and differencing, the pack is 63.9% JPEG and 34.9%
        ONNX, so "JPEGs" named two thirds of it and dropped the other third."""
        text = _doc_text()
        assert "**A shallow clone is not the answer either" in text
        assert "History beyond the current tree is 17.6 MiB — 3.5%." in text
        assert "it is this tree's blobs — and not only its JPEGs" in text, (
            "the shallow-clone paragraph is back to calling the pack this tree's JPEGs; "
            "it is 63.9% JPEG and 34.9% ONNX"
        )
