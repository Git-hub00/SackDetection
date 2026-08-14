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
    python3 tools/traceability.py --markdown   # write docs/traceability.md
    python3 tools/traceability.py --check      # exit 1 if any IMPLEMENTED id is untested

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
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs"
BRD = REPO / "programs" / "sack-detection" / "brd.md"
CODE_ROOTS = [REPO / "backend" / "app", REPO / "frontend" / "src", REPO / "training"]
TEST_ROOTS = [REPO / "backend" / "tests", REPO / "frontend" / "src"]
TEST_NAME_HINTS = ("test_", ".test.", ".spec.")

#: Requirement id families, in the order a reader expects them.
FAMILIES = ("BR", "FR", "NFR", "FS", "DR", "OQ", "M")

ID_PATTERN = re.compile(r"\b(BR|FR|NFR|FS|DR|OQ)-(\d{2,4})\b")
#: The BRD's acceptance metrics are M1…M5, which would otherwise collide with
#: milestone names like "M2 detection"; only the "M<digit>" form inside the
#: metrics table counts.
METRIC_PATTERN = re.compile(r"\bM([1-5])\b")


@dataclass
class Requirement:
    rid: str
    sources: set[str] = field(default_factory=set)  # documents that define it
    code: set[str] = field(default_factory=set)
    tests: set[str] = field(default_factory=set)

    @property
    def status(self) -> str:
        if self.code and self.tests:
            return "COVERED"
        if self.code:
            return "UNTESTED"
        return "GAP"


def iter_files(roots: list[Path], suffixes: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if (
                path.is_file()
                and path.suffix in suffixes
                and "__pycache__" not in path.parts
            ):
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
        text = document.read_text(encoding="utf-8")
        for rid in ids_in(text):
            requirements.setdefault(rid, Requirement(rid)).sources.add(document.name)
    return requirements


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
        "Generated by `python3 tools/traceability.py --markdown`. Re-run before every gate.",
        "",
        "**A reference is a claim, not proof.** `COVERED` means some module names the",
        "requirement and some test names it too; it does not mean the behaviour is correct.",
        "Only the review record and the test bodies establish that. `GAP` is the reliable",
        "signal: nothing in the codebase mentions the requirement at all.",
        "",
        "## Summary by family",
        "",
        "| Family | Total | Covered | Untested | Gap |",
        "|---|---|---|---|---|",
    ]
    for family in FAMILIES:
        row = counts.get(family)
        if not row:
            continue
        lines.append(
            f"| {family} | {row['TOTAL']} | {row.get('COVERED', 0)} | "
            f"{row.get('UNTESTED', 0)} | {row.get('GAP', 0)} |"
        )
    unknown = [f for f in counts if f not in FAMILIES]
    for family in sorted(unknown):
        row = counts[family]
        lines.append(
            f"| {family} (unrecognised) | {row['TOTAL']} | {row.get('COVERED', 0)} | "
            f"{row.get('UNTESTED', 0)} | {row.get('GAP', 0)} |"
        )

    untested = sorted(
        (r for r in requirements.values() if r.status == "UNTESTED"),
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
            lines.append(
                f"| {requirement.rid} | {', '.join(sorted(requirement.code))} |"
            )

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
        code = ", ".join(sorted(requirement.code)) or "—"
        tests = ", ".join(sorted(requirement.tests)) or "—"
        lines.append(f"| {requirement.rid} | {requirement.status} | {code} | {tests} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="list every requirement")
    parser.add_argument(
        "--markdown", action="store_true", help="write docs/traceability.md"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if an implemented requirement has no test",
    )
    args = parser.parse_args()

    requirements = collect()
    if not requirements:
        print(
            "no requirement documents found — is this the repository root?",
            file=sys.stderr,
        )
        return 2
    scan_references(requirements)

    counts = summarise(requirements)
    total = sum(row["TOTAL"] for row in counts.values())
    covered = sum(row.get("COVERED", 0) for row in counts.values())
    untested = sum(row.get("UNTESTED", 0) for row in counts.values())
    gaps = sum(row.get("GAP", 0) for row in counts.values())

    print(f"{total} requirement ids across {len(counts)} families")
    print(f"  covered  (code + test) : {covered}")
    print(f"  untested (code only)   : {untested}")
    print(f"  gap      (no reference): {gaps}")
    print()
    for family in [*FAMILIES, *sorted(f for f in counts if f not in FAMILIES)]:
        row = counts.get(family)
        if not row:
            continue
        print(
            f"  {family:<4} total {row['TOTAL']:>4}  covered {row.get('COVERED', 0):>4}  "
            f"untested {row.get('UNTESTED', 0):>4}  gap {row.get('GAP', 0):>4}"
        )

    if untested:
        print("\nImplemented but named by no test:")
        for requirement in sorted(
            (r for r in requirements.values() if r.status == "UNTESTED"),
            key=lambda r: sort_key(r.rid),
        ):
            print(f"  {requirement.rid:<10} {', '.join(sorted(requirement.code))}")

    invented = [
        r for r in requirements.values() if "(not in any document)" in r.sources
    ]
    if invented:
        print(
            "\nReferenced in code but defined in no document (typo or invented rule):"
        )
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

    if args.markdown:
        out = DOCS / "traceability.md"
        out.write_text(render_markdown(requirements), encoding="utf-8")
        print(f"\nwrote {out.relative_to(REPO)}")

    if args.check and untested:
        print(f"\nFAIL: {untested} implemented requirement(s) have no test reference")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
