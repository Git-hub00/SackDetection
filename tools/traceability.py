#!/usr/bin/env python3
"""Traceability audit — every requirement to the code and tests that serve it.

The flow requires this before every gate. It is mechanical on purpose: it reads
the requirement ids out of the three controlled documents and reports, for each
one, whether any source file and any test file references it. A reference is a
*claim*, not proof — but a requirement with no reference anywhere is a definite
gap, and that is the question a gate needs answered.

Usage:
    python3 tools/traceability.py              # summary + gaps
    python3 tools/traceability.py --full       # every requirement, one per line
    python3 tools/traceability.py --markdown   # the matrix as Markdown on stdout
    python3 tools/traceability.py --write      # overwrite docs/traceability.md
    python3 tools/traceability.py --check      # exit 1 if any IMPLEMENTED id is untested

Reading the matrix and rewriting it are separate requests
--------------------------------------------------------

``--markdown`` used to write ``docs/traceability.md`` as a side effect of asking for a
report, which is not what its name says and not what a reader of the command line would
expect. It now prints to stdout and writes nothing; ``--write`` is the flag that touches
the controlled document, so the rewrite appears at the call site of whoever wanted it.

The audit also **refuses to run at all** when one of the trees it scans is absent, naming
what is missing. A partial checkout does not produce a shorter matrix, it produces a wrong
one: measured on 7 September 2026 with ``training/`` absent, ``DR-101`` silently lost three
files, ``NFR-204`` four, and ``FS-306`` and ``FS-1002`` one each — a matrix that reads as
coverage having been withdrawn. Answering a question this tool cannot answer is worse than
declining it.

Two layers of evidence, kept apart on purpose
---------------------------------------------

The BRD states business rules (BR) and functional requirements (FR). The FSD
*decomposes* those into implementable behaviours (FS) and cites its sources
inline: ``**FS-301 · Track state machine (FR-401…FR-404, BR-01…BR-06).**`` The
code, in turn, annotates itself against the FS ids it implements — which is the
right level for a docstring, because FS-301 is a behaviour a module can have and
FR-401 is a sentence in a requirements document.

So a direct id scan answers "does anything mention FR-401" with *no*, while the
truth is that FR-401 is implemented and tested through FS-301. Reporting that as
a GAP is not conservative, it is wrong in the more dangerous direction: 51 false
gaps in one family teach a gate reader to skim past the column, and then the real
gap in the list goes unread too. This tool therefore follows the FSD's own
decomposition and distinguishes:

* ``COVERED`` / ``UNTESTED`` — the requirement id itself appears in code/tests.
* ``COVERED-VIA`` / ``UNTESTED-VIA`` — no direct mention, but an FS behaviour the
  FSD says implements it is covered. The report names which FS, so the chain is
  auditable rather than asserted.
* ``TEST-ONLY`` — a test asserts it but no module names it. For a performance or
  reliability budget that is the *correct* shape: NFR-101's latency ceiling lives
  in the acceptance harness, not in a docstring on the module it constrains.
  Calling that a gap would be the same false alarm in a different family.
* ``GAP`` — nothing references it and no FS claims to implement it. This is now a
  signal worth acting on.

Open questions (OQ) are not requirements and are not scored like them. They are
decisions, and the place a decision is recorded is ``program.yaml``'s
``assumptions_adopted`` (approved by the human at Gate 0). They are reported as
``ANSWERED`` or ``OPEN`` against that file, because "no code mentions OQ-11" says
nothing at all about whether OQ-11 was settled.

Deliberate limitations, so nobody mistakes this for a coverage guarantee:

* It cannot tell a correct implementation from a mention in a comment. A "code"
  hit means some module names the requirement, nothing more.
* Requirements for parts of the product not yet built show as gaps. That is the
  point: the report is the build's own to-do list, and a gate reads it to see
  what is genuinely missing versus merely unstarted.
* An id referenced only in a docstring counts as a code hit. That is honest —
  the docstring is where this codebase records which rule a module serves — but
  it means the report tracks *stated* intent, and only the tests column tracks
  demonstrated behaviour.
* A ``-VIA`` status is one link weaker than a direct one: it trusts the FSD's
  citation. It is never upgraded to a direct status, so the two can always be
  told apart.
"""

from __future__ import annotations

import argparse
import contextlib
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs"
BRD = REPO / "programs" / "sack-detection" / "brd.md"
#: Where a Gate-0-approved working assumption for an open question is recorded.
PROGRAM = REPO / "programs" / "sack-detection" / "program.yaml"
CODE_ROOTS = [REPO / "backend" / "app", REPO / "frontend" / "src", REPO / "training"]
TEST_ROOTS = [REPO / "backend" / "tests", REPO / "frontend" / "src"]
TEST_NAME_HINTS = ("test_", ".test.", ".spec.")

#: Every document and tree the audit reads requirement ids out of. All of them are
#: required: each one either DEFINES ids or supplies the code/test references that decide
#: a status, so a report computed without one is not narrower than the real matrix — it is
#: wrong about the rows that tree covered.
REQUIRED_DOCUMENTS = (BRD, DOCS / "fsd.md", DOCS / "tdd.md", PROGRAM)
REQUIRED_TREES = (*CODE_ROOTS, *TEST_ROOTS)

REFUSAL = """\
traceability: refusing to run. These inputs are absent from this checkout:

{absent}

Every one of them is scanned for requirement ids, so a matrix built without them
would drop the rows they cover and still look like a finished report. Measured on
7 September 2026 in a sparse worktree with `training/` absent: DR-101 lost
training/evaluate.py, training/site_dataset.py and training/synth/scene.py;
NFR-204 lost those three plus training/synth/generate.py; FS-306 and FS-1002 each
lost training/site_dataset.py.

Run it in a full checkout, or read the committed docs/traceability.md instead."""


def missing_inputs() -> list[str]:
    """Repository-relative names of the required inputs this checkout does not have."""
    absent = {document for document in REQUIRED_DOCUMENTS if not document.is_file()}
    absent |= {tree for tree in REQUIRED_TREES if not tree.is_dir()}
    return sorted(str(path.relative_to(REPO)) for path in absent)


#: Requirement id families, in the order a reader expects them.
FAMILIES = ("BR", "FR", "NFR", "FS", "DR", "OQ", "M")

ID_PATTERN = re.compile(r"\b(BR|FR|NFR|FS|DR|OQ)-(\d{2,4})\b")
#: The BRD's acceptance metrics are M1…M5, which would otherwise collide with
#: milestone names like "M2 detection"; only the "M<digit>" form inside the
#: metrics table counts.
METRIC_PATTERN = re.compile(r"\bM([1-5])\b")


#: An FSD heading and the requirements it cites, e.g.
#: ``**FS-301 · Track state machine (FR-401…FR-404, BR-01…BR-06).**``
FS_HEADING = re.compile(r"^\*\*(FS-\d{2,4})\s*·[^(\n]*\(([^)]*)\)", re.MULTILINE)
#: The three forms the controlled documents use to *define* an id, as opposed to
#: citing it in prose. The distinction matters: an id that is only ever cited is a
#: dangling cross-reference, and this repository's BRD has one.
#:
#: 1. ``**FR-102 · Additional dedicated cameras · Should · Q13.**`` — FR/NFR/FS/DR
#: 2. ``1. **BR-01** Sack confirmed entering …``                    — BR (rule list)
#: 3. ``| OQ-01 | Exact CCTV inventory | … |``                      — OQ (table)
DEFINITION = re.compile(
    r"""
      \*\*(?P<heading>(?:BR|FR|NFR|FS|DR|OQ)-\d{2,4})\s*(?:·|\*\*)
    | ^\|\s*(?P<row>(?:BR|FR|NFR|FS|DR|OQ)-\d{2,4})\s*\|
    """,
    re.MULTILINE | re.VERBOSE,
)


def definitions_in(text: str) -> set[str]:
    return {match.group("heading") or match.group("row") for match in DEFINITION.finditer(text)}


#: ``FR-401…FR-404`` and ``BR-01...BR-06`` both mean "everything between".
RANGE = re.compile(r"\b(BR|FR|NFR|FS|DR|OQ)-(\d{2,4})\s*(?:…|\.\.\.)\s*(?:\1-)?(\d{2,4})\b")

#: A region of a controlled document that talks ABOUT requirement ids rather than
#: with them: errata, deprecation notes, "renamed X to Y" records.
#:
#: Without it a document cannot describe its own history. An errata saying "FR-105
#: used to cite FR-1102, which was never defined" makes the audit report FR-1102 as
#: a dangling id — the very defect the errata records as fixed — and bolding it for
#: emphasis makes the audit report it as *defined*. Either way the note that closes
#: a finding re-opens it. Marking the region says "these ids are historical", which
#: is exactly what an errata means, and keeps it out of both counts.
IGNORED_REGION = re.compile(
    r"<!--\s*traceability:ignore-start\s*-->.*?<!--\s*traceability:ignore-end\s*-->",
    re.DOTALL,
)


def controlled(text: str) -> str:
    """A document's live cross-references, with historical regions removed."""
    return IGNORED_REGION.sub("", text)


@dataclass
class Requirement:
    rid: str
    sources: set[str] = field(default_factory=set)  # documents that define it
    code: set[str] = field(default_factory=set)
    tests: set[str] = field(default_factory=set)
    #: FS ids the FSD says implement this requirement, and their own status. Only
    #: consulted when nothing references this id directly.
    via_covered: set[str] = field(default_factory=set)
    via_untested: set[str] = field(default_factory=set)

    #: For OQ ids only: the working assumption recorded in program.yaml.
    decided_in: set[str] = field(default_factory=set)
    #: Documents that DEFINE this id with a heading, as opposed to merely citing it
    #: in another requirement's prose. An id nothing defines is a dangling
    #: cross-reference — usually a typo, and it silently invents a requirement.
    defined_in: set[str] = field(default_factory=set)

    @property
    def dangling(self) -> bool:
        return not self.defined_in and bool(self.sources)

    @property
    def status(self) -> str:
        if family_of(self.rid) == "OQ":
            # An open question is a decision, not a behaviour. Scoring it by code
            # references says nothing about whether it was settled.
            return "ANSWERED" if self.decided_in else "OPEN"
        if self.code and self.tests:
            return "COVERED"
        if self.code:
            return "UNTESTED"
        if self.via_covered:
            return "COVERED-VIA"
        if self.via_untested:
            return "UNTESTED-VIA"
        if self.tests:
            # Asserted by a test, named by no module. Correct for a budget or a
            # constraint; suspicious for a behaviour. Either way, not a gap.
            return "TEST-ONLY"
        return "GAP"

    @property
    def evidence(self) -> str:
        """Where the coverage claim comes from, for the report's Code column."""
        if self.code:
            return ", ".join(sorted(self.code))
        via = sorted(self.via_covered or self.via_untested)
        return f"via {', '.join(via)}" if via else "—"


def expand_ranges(text: str) -> set[str]:
    """`FR-401…FR-404` -> the four ids, keeping the digit width of the first."""
    out: set[str] = set()
    for family, start, end in RANGE.findall(text):
        first, last = int(start), int(end)
        if last < first or last - first > 200:  # a malformed range, not a run
            continue
        width = len(start)
        out.update(f"{family}-{value:0{width}d}" for value in range(first, last + 1))
    return out


def fsd_decomposition() -> dict[str, set[str]]:
    """FS id -> the BR/FR/NFR ids the FSD says it implements.

    This is the link that makes an FR traceable at all: the code annotates FS ids,
    because those are behaviours a module can have. Without this mapping the audit
    reports every FR as missing.
    """
    document = DOCS / "fsd.md"
    if not document.is_file():
        return {}
    mapping: dict[str, set[str]] = {}
    text = controlled(document.read_text(encoding="utf-8"))
    for fs_id, citation in FS_HEADING.findall(text):
        cited = ids_in(citation) | expand_ranges(citation)
        cited.discard(fs_id)
        if cited:
            mapping.setdefault(fs_id, set()).update(cited)
    return mapping


def apply_decomposition(requirements: dict[str, Requirement], mapping: dict[str, set[str]]) -> None:
    """Propagate FS coverage to the requirements the FSD says each FS implements."""
    for fs_id, cited in mapping.items():
        fs = requirements.get(fs_id)
        if fs is None:
            continue
        # Read the FS's OWN status before anything is propagated, so coverage can
        # never travel two hops (FR -> FS -> another FR) and inflate itself.
        fs_status = "COVERED" if (fs.code and fs.tests) else "UNTESTED" if fs.code else "GAP"
        if fs_status == "GAP":
            continue
        for rid in cited:
            requirement = requirements.get(rid)
            if requirement is None:
                continue
            if fs_status == "COVERED":
                requirement.via_covered.add(fs_id)
            else:
                requirement.via_untested.add(fs_id)


def iter_files(roots: list[Path], suffixes: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix in suffixes and "__pycache__" not in path.parts:
                out.append(path)
    return out


def ids_in(text: str) -> set[str]:
    found = {f"{family}-{number}" for family, number in ID_PATTERN.findall(text)}
    return found


def collect() -> dict[str, Requirement]:
    """Requirement ids as DEFINED by the controlled documents."""
    requirements: dict[str, Requirement] = {}
    documents = [BRD, DOCS / "fsd.md", DOCS / "tdd.md"]
    for document in documents:
        if not document.is_file():
            continue
        text = controlled(document.read_text(encoding="utf-8"))
        for rid in ids_in(text):
            requirements.setdefault(rid, Requirement(rid)).sources.add(document.name)
        for rid in definitions_in(text):
            requirements.setdefault(rid, Requirement(rid)).defined_in.add(document.name)
    return requirements


def scan_decisions(requirements: dict[str, Requirement]) -> None:
    """Which open questions have a recorded working assumption (Gate 0).

    An OQ is settled by a decision, not by code. `program.yaml` is where this program
    records the assumption it proceeds on, and it is the only source scanned: the BRD
    and TDD merely *restate* the question, so counting a mention there as an answer
    would mark all twenty settled and defeat the point of asking.
    """
    if not PROGRAM.is_file():
        return
    for rid in ids_in(PROGRAM.read_text(encoding="utf-8")):
        if family_of(rid) == "OQ" and rid in requirements:
            requirements[rid].decided_in.add(PROGRAM.name)


def scan_references(requirements: dict[str, Requirement]) -> None:
    code_files = iter_files(CODE_ROOTS, (".py", ".ts", ".tsx"))
    test_files = iter_files(TEST_ROOTS, (".py", ".ts", ".tsx"))
    tests = {p for p in test_files if any(hint in p.name for hint in TEST_NAME_HINTS)}
    for path in {*code_files, *test_files}:
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = str(path.relative_to(REPO))
        for rid in ids_in(text):
            requirement = requirements.get(rid)
            if requirement is None:
                # Referenced in code but not defined in any document — either a
                # typo or an invented requirement. Both matter, so record it.
                requirement = requirements.setdefault(rid, Requirement(rid))
                requirement.sources.add("(not in any document)")
            if path in tests:
                requirement.tests.add(relative)
            else:
                requirement.code.add(relative)


def family_of(rid: str) -> str:
    return rid.split("-", 1)[0]


def sort_key(rid: str) -> tuple[int, int]:
    family = family_of(rid)
    order = FAMILIES.index(family) if family in FAMILIES else len(FAMILIES)
    number = int(rid.split("-", 1)[1])
    return (order, number)


def summarise(requirements: dict[str, Requirement]) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for requirement in requirements.values():
        counts[family_of(requirement.rid)][requirement.status] += 1
        counts[family_of(requirement.rid)]["TOTAL"] += 1
    return counts


def render_markdown(requirements: dict[str, Requirement]) -> str:
    counts = summarise(requirements)
    lines = [
        "# Traceability matrix",
        "",
        "Generated by `python3 tools/traceability.py --write`. Re-run before every gate.",
        "",
        "**A reference is a claim, not proof.** `COVERED` means some module names the",
        "requirement and some test names it too; it does not mean the behaviour is correct.",
        "Only the review record and the test bodies establish that. `GAP` is the reliable",
        "signal: nothing in the codebase mentions the requirement and no FSD behaviour",
        "claims to implement it.",
        "",
        "A `-VIA` status means the requirement is served through the FSD's own",
        "decomposition — the code annotates `FS-301`, and the FSD says FS-301 implements",
        "`FR-401`. That is one link weaker than a direct reference, so it is reported",
        "separately and never merged into the direct count. The `Code` column names the",
        "FS providing the chain.",
        "",
        "## Summary by family",
        "",
        (
            "| Family | Total | Covered | Covered via FS | Untested | Untested via FS "
            "| Test-only | Gap |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for family in [*FAMILIES, *sorted(f for f in counts if f not in FAMILIES)]:
        row = counts.get(family)
        if not row or family == "OQ":
            continue
        label = family if family in FAMILIES else f"{family} (unrecognised)"
        lines.append(
            f"| {label} | {row['TOTAL']} | {row.get('COVERED', 0)} | "
            f"{row.get('COVERED-VIA', 0)} | {row.get('UNTESTED', 0)} | "
            f"{row.get('UNTESTED-VIA', 0)} | {row.get('TEST-ONLY', 0)} | "
            f"{row.get('GAP', 0)} |"
        )

    oq = counts.get("OQ")
    if oq:
        lines += [
            "",
            "## Open questions (OQ) — decisions, not behaviours",
            "",
            f"{oq.get('ANSWERED', 0)} of {oq['TOTAL']} have a working assumption recorded in",
            "`programs/sack-detection/program.yaml`, approved by the human at Gate 0. The rest",
            "are still open, and each one is a question the mill has to answer — not a defect.",
            "",
            "| Question | State | Recorded in |",
            "|---|---|---|",
        ]
        for requirement in sorted(
            (r for r in requirements.values() if family_of(r.rid) == "OQ"),
            key=lambda r: sort_key(r.rid),
        ):
            where = ", ".join(sorted(requirement.decided_in)) or "—"
            lines.append(f"| {requirement.rid} | {requirement.status} | {where} |")

    untested = sorted(
        (r for r in requirements.values() if r.status in ("UNTESTED", "UNTESTED-VIA")),
        key=lambda r: sort_key(r.rid),
    )
    if untested:
        lines += [
            "",
            "## Implemented but not named by any test",
            "",
            "These are the ones a gate should ask about: something claims to serve the",
            "requirement, but no test says so.",
            "",
            "| Requirement | Named in |",
            "|---|---|",
        ]
        for requirement in untested:
            lines.append(f"| {requirement.rid} | {requirement.evidence} |")

    dangling = sorted(
        (r for r in requirements.values() if r.dangling), key=lambda r: sort_key(r.rid)
    )
    if dangling:
        lines += [
            "",
            "## Dangling ids — cited in prose, defined by no heading",
            "",
            "These are almost always a mistyped cross-reference, and they are worse than",
            "harmless: the id looks like a requirement, gets counted as one, and then shows",
            "as an unmet gap for ever. Fix the citation in the document rather than writing",
            "code to satisfy a requirement nobody wrote.",
            "",
            "| Id | Cited in |",
            "|---|---|",
        ]
        for requirement in dangling:
            lines.append(f"| {requirement.rid} | {', '.join(sorted(requirement.sources))} |")

    gaps = sorted(
        (r for r in requirements.values() if r.status == "GAP" and not r.dangling),
        key=lambda r: sort_key(r.rid),
    )
    if gaps:
        lines += [
            "",
            "## Gaps — nothing implements these, directly or through an FS",
            "",
            "This is the list a gate acts on. Each is either genuinely unbuilt (and must",
            "appear in the deferred-scope section of the release notes) or an id the FSD",
            "never decomposed, which is a documentation gap rather than a code one.",
            "",
            "| Requirement | Defined in |",
            "|---|---|",
        ]
        for requirement in gaps:
            sources = ", ".join(sorted(requirement.defined_in)) or "—"
            lines.append(f"| {requirement.rid} | {sources} |")

    test_only = sorted(
        (r for r in requirements.values() if r.status == "TEST-ONLY"),
        key=lambda r: sort_key(r.rid),
    )
    if test_only:
        lines += [
            "",
            "## Asserted by a test, named by no module",
            "",
            "For a performance, reliability or security budget this is the right shape —",
            "NFR-101's latency ceiling belongs in the acceptance harness, not in a docstring",
            "on the module it constrains. For anything describing *behaviour* it is worth a",
            "second look: a test naming a rule no module claims may be testing its own fake.",
            "",
            "| Requirement | Asserted by |",
            "|---|---|",
        ]
        for requirement in test_only:
            lines.append(f"| {requirement.rid} | {', '.join(sorted(requirement.tests))} |")

    invented = sorted(
        (r for r in requirements.values() if "(not in any document)" in r.sources),
        key=lambda r: sort_key(r.rid),
    )
    if invented:
        lines += [
            "",
            "## Referenced in code but not defined in any document",
            "",
            "A typo in a requirement id, or a rule the code invented. Either way it is not",
            "traceable to the BRD, FSD or TDD.",
            "",
            "| Id | Referenced by |",
            "|---|---|",
        ]
        for requirement in invented:
            where = sorted(requirement.code | requirement.tests)
            lines.append(f"| {requirement.rid} | {', '.join(where)} |")

    lines += [
        "",
        "## Every requirement",
        "",
        "| Requirement | Status | Code | Tests |",
        "|---|---|---|---|",
    ]
    for requirement in sorted(requirements.values(), key=lambda r: sort_key(r.rid)):
        tests = ", ".join(sorted(requirement.tests)) or "—"
        lines.append(
            f"| {requirement.rid} | {requirement.status} | {requirement.evidence} | {tests} |"
        )
    lines.append("")
    return "\n".join(lines)


def print_summary(requirements: dict[str, Requirement], args: argparse.Namespace) -> int:
    """The human-readable audit, on stdout. Returns the exit code ``--check`` implies."""
    counts = summarise(requirements)
    total = sum(row["TOTAL"] for row in counts.values())
    covered = sum(row.get("COVERED", 0) for row in counts.values())
    covered_via = sum(row.get("COVERED-VIA", 0) for row in counts.values())
    untested = sum(row.get("UNTESTED", 0) for row in counts.values())
    untested_via = sum(row.get("UNTESTED-VIA", 0) for row in counts.values())
    test_only = sum(row.get("TEST-ONLY", 0) for row in counts.values())
    gaps = sum(row.get("GAP", 0) for row in counts.values())
    oq = counts.get("OQ", {})

    print(f"{total} requirement ids across {len(counts)} families")
    print(f"  covered  (code + test)     : {covered}")
    print(f"  covered  (via an FSD FS)   : {covered_via}")
    print(f"  untested (code only)       : {untested}")
    print(f"  untested (via an FSD FS)   : {untested_via}")
    print(f"  test-only (no module)      : {test_only}")
    print(f"  gap      (nothing at all)  : {gaps}")
    if oq:
        print(
            f"  open questions             : {oq.get('ANSWERED', 0)} answered, "
            f"{oq.get('OPEN', 0)} open (decisions, not code)"
        )
    print()
    for family in [*FAMILIES, *sorted(f for f in counts if f not in FAMILIES)]:
        row = counts.get(family)
        if not row:
            continue
        print(
            f"  {family:<4} total {row['TOTAL']:>4}  covered {row.get('COVERED', 0):>4}"
            f" (+{row.get('COVERED-VIA', 0):>3} via)  untested {row.get('UNTESTED', 0):>4}"
            f" (+{row.get('UNTESTED-VIA', 0):>3} via)  gap {row.get('GAP', 0):>4}"
        )

    if untested or untested_via:
        print("\nImplemented but named by no test:")
        for requirement in sorted(
            (r for r in requirements.values() if r.status in ("UNTESTED", "UNTESTED-VIA")),
            key=lambda r: sort_key(r.rid),
        ):
            print(f"  {requirement.rid:<10} {requirement.evidence}")

    dangling = [r for r in requirements.values() if r.dangling]
    if dangling:
        print("\nDangling ids — cited in prose, defined by no heading (likely a typo):")
        for requirement in sorted(dangling, key=lambda r: sort_key(r.rid)):
            print(f"  {requirement.rid:<10} cited in {', '.join(sorted(requirement.sources))}")

    real_gaps = [r for r in requirements.values() if r.status == "GAP" and not r.dangling]
    if real_gaps:
        print("\nGaps — nothing implements these, directly or through an FS:")
        for requirement in sorted(real_gaps, key=lambda r: sort_key(r.rid)):
            print(f"  {requirement.rid:<10} defined in {', '.join(sorted(requirement.defined_in))}")

    invented = [r for r in requirements.values() if "(not in any document)" in r.sources]
    if invented:
        print("\nReferenced in code but defined in no document (typo or invented rule):")
        for requirement in sorted(invented, key=lambda r: sort_key(r.rid)):
            where = sorted(requirement.code | requirement.tests)
            print(f"  {requirement.rid:<10} {', '.join(where)}")

    if args.full:
        print("\nEvery requirement:")
        for requirement in sorted(requirements.values(), key=lambda r: sort_key(r.rid)):
            print(
                f"  {requirement.rid:<10} {requirement.status:<9} {len(requirement.code)} code, "
                f"{len(requirement.tests)} test"
            )

    if args.check and untested:
        print(f"\nFAIL: {untested} implemented requirement(s) have no test reference")
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="list every requirement")
    parser.add_argument(
        "--markdown",
        action="store_true",
        help="render the matrix as Markdown on stdout; writes nothing",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help=f"overwrite {(DOCS / 'traceability.md').relative_to(REPO)} with the matrix",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if an implemented requirement has no test",
    )
    args = parser.parse_args()

    absent = missing_inputs()
    if absent:
        print(REFUSAL.format(absent="\n".join(f"  {name}" for name in absent)), file=sys.stderr)
        return 2

    requirements = collect()
    if not requirements:
        print(
            "no requirement documents found — is this the repository root?",
            file=sys.stderr,
        )
        return 2
    scan_references(requirements)
    scan_decisions(requirements)
    apply_decomposition(requirements, fsd_decomposition())

    document = render_markdown(requirements) if (args.markdown or args.write) else ""

    # With --markdown, stdout belongs to the document: `--markdown > file` is then
    # exactly the side effect the flag used to perform behind the caller's back, and
    # the summary — a human aside, not the payload — goes to stderr where a redirect
    # cannot swallow it.
    aside = sys.stderr if args.markdown else sys.stdout
    with contextlib.redirect_stdout(aside):
        code = print_summary(requirements, args)

        if args.write:
            out = DOCS / "traceability.md"
            out.write_text(document, encoding="utf-8")
            print(f"\nwrote {out.relative_to(REPO)}")

    if args.markdown:
        sys.stdout.write(document)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
