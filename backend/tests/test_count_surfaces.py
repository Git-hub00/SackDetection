"""THE CENSUS, server side (SAC-119).

The frontend half is `frontend/src/__tests__/count-surfaces.test.tsx`. This is the other
half of the same instrument, and the two are held identical here.

**What the family is.** A surface showing the right count NUMBER while describing it by the
wrong RULE. Five review rounds of SAC-117 found nine instances of it across the product, six
of which were patched one at a time. Round 4's judgement on that: *"patching instance five
and six of a defect nobody has bounded is not convergence."*

**Why one side of it was never enough.** Round 5 wrote an enumeration test on the frontend
only. Instance 7 — `_consolidate`'s reconciled clause ending *"which is neither camera's own
total"* about a figure that WAS both cameras' total — is written in Python, travels into the
downloadable archive manifest, and no frontend test could see it. Instance 6 before it was
the manifest too. So the vocabulary lives on both sides and this module asserts the two
copies are the same list: a phrase added to one and not the other fails here, in the commit
that adds it.

The three things this file pins:

1. `CLAIMS` is byte-identical to the frontend's `CLAIMS`.
2. Every note `services.counts` builds says only what its own rule licenses — including the
   state instance 7 lived in, where the reconciled figure COINCIDES with the camera tallies.
3. Every backend module that resolves or explains a load's count is in `SURFACES`, derived
   from the source tree rather than remembered.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.services.counts import CameraTally, resolve_load_count

REPO = Path(__file__).resolve().parents[2]
BACKEND_APP = REPO / "backend" / "app"
FRONTEND_CENSUS = REPO / "frontend" / "src" / "__tests__" / "count-surfaces.test.tsx"

#: Per rule, the phrases that CLAIM that rule produced the load's figure.
#:
#: Mirrored in the frontend census; `test_the_two_halves_hold_the_same_vocabulary` reads that
#: file and asserts they are equal, so neither copy can drift.
#:
#: `session` read *"the load's own counters"* for a round and matched nothing in either tree:
#: rank 4 is worded *"the session's own counters"* wherever the product says it
#: (`services/counts.py:18`, `services/reconcile.py:4`). One of the four vocabularies was
#: inert — it could not fire on either half — which is the same failure as a hand-written
#: forbidden list with a phrase missing, arrived at from the other side.
CLAIMS: dict[str, list[str]] = {
    "correction": ["correction entered by hand", "corrected by hand"],
    "reconciled": ["counted once each", "matched across", "neither camera's own total"],
    "cameras": ["the higher of", "using the higher", "the higher figure is the load"],
    "session": ["the session's own counters"],
}

#: Touching any of these makes a module a count-reporting surface. The resolver and its two
#: renderings, the type that carries the answer, and the raw columns a caller would have to
#: read to bypass them.
RESOLVERS = (
    "resolve_load_count",
    "final_count_sql",
    "LoadCount",
    "Consolidation",
    "reconciled_count",
    "corrected_count",
)

#: Every module under `backend/app` that resolves or explains a load's count.
#:
#: `test_no_backend_surface_exists_outside_the_census` re-derives this from the source on
#: every run, so a new one is a test failure rather than an omission nobody sees.
SURFACES: dict[str, str] = {
    "services/counts.py": "the ranking itself, and the two sentences it builds",
    "services/reconcile.py": "rank 2 — distinct sacks across the cameras, and its sentence",
    "services/session_archive.py": "the archive manifest and events.csv",
    "services/session_store.py": "the rows the resolver reads",
    "services/events.py": "the per-camera tally write",
    "services/line_placement.py": "the placement note that quotes a load's tallies",
    "schemas/api.py": "every payload that carries a count, and what it documents them to be",
    "api/routers/sessions.py": "the load list, the load detail and the correction endpoint",
    "api/routers/dashboard.py": "today's totals and the week bars",
    "models/tables.py": "the columns themselves",
}


def _forbidden_for(rule: str) -> list[str]:
    """Every phrase a surface may not print about a figure some OTHER rule produced.

    Derived, never hand-written. The frontend's previous version wrote four lists by hand and
    one of them was missing two phrases its siblings carried — `FORBIDDEN["correction"]` had
    neither `counted once each` nor `matched across`, so a corrected load printing the
    reconciled caption would have passed. A derived set cannot come apart like that.
    """
    return [phrase for other, phrases in CLAIMS.items() if other != rule for phrase in phrases]


def _assert_nothing_forbidden(rule: str, where: str, text: str) -> None:
    lowered = text.lower()
    for phrase in _forbidden_for(rule):
        assert phrase.lower() not in lowered, (
            f"{where} on a {rule} load said {phrase!r}\n  in: {text}"
        )


def _tallies(*nets: int) -> list[CameraTally]:
    return [
        CameraTally(camera_id=i + 1, camera_name=f"Cam {i + 1}", net_count=net, loaded_count=net)
        for i, net in enumerate(nets)
    ]


class TestTheVocabularyIsOneList:
    def test_the_two_halves_hold_the_same_vocabulary(self) -> None:
        """The frontend's `CLAIMS` and this module's are the same list.

        Read out of the TSX rather than trusted: the whole reason instance 7 outlived the
        frontend enumeration is that the enumeration could not see Python, and two lists
        maintained by hand in two languages come apart on the first hurried commit.
        """
        source = FRONTEND_CENSUS.read_text(encoding="utf-8")
        block = re.search(
            r"export const CLAIMS: Record<CountRule, string\[\]> = \{(.*?)\n\}",
            source,
            re.DOTALL,
        )
        assert block is not None, "the frontend census no longer exports CLAIMS"
        theirs: dict[str, list[str]] = {}
        for rule, body in re.findall(r"(\w+): \[(.*?)\],", block.group(1)):
            theirs[rule] = [a or b for a, b in re.findall(r"'([^']*)'|\"([^\"]*)\"", body)]
        assert theirs == CLAIMS

    def test_no_phrase_belongs_to_two_rules(self) -> None:
        every = [phrase for phrases in CLAIMS.values() for phrase in phrases]
        assert len(set(every)) == len(every)
        assert set(CLAIMS) == {"correction", "reconciled", "cameras", "session"}


class TestEverySentenceAgreesWithItsOwnRule:
    """`resolve_load_count` builds the sentence AND decides the rule. They must agree."""

    @pytest.mark.parametrize(
        ("name", "session_net", "nets", "reconciled", "corrected", "rule", "count"),
        [
            ("one camera, no cross-check", 9, (), None, None, "session", 9),
            ("two cameras, highest wins", 10, (5, 5), None, None, "cameras", 5),
            ("reconciled below both tallies", 10, (5, 5), 4, None, "reconciled", 4),
            ("reconciled above both tallies", 10, (5, 5), 6, None, "reconciled", 6),
            # SAC-119 instance 7's own state: the reconciled figure IS both cameras' total.
            ("reconciled coinciding with both tallies", 10, (5, 5), 5, None, "reconciled", 5),
            ("corrected over a reconciliation", 10, (5, 5), 6, 7, "correction", 7),
            # A correction TO ZERO. `resolve_load_count` tests `is not None`; a truthy test
            # there would rank the reconciliation over a figure a person set by hand.
            ("corrected to zero", 10, (5, 5), 6, 0, "correction", 0),
            ("two cameras that disagree", 30, (17, 5), None, None, "cameras", 17),
            ("three cameras, reconciled", 15, (5, 5, 5), 7, None, "reconciled", 7),
        ],
    )
    def test_the_note_claims_only_its_own_rule(
        self,
        name: str,
        session_net: int,
        nets: tuple[int, ...],
        reconciled: int | None,
        corrected: int | None,
        rule: str,
        count: int,
    ) -> None:
        resolved = resolve_load_count(
            corrected_count=corrected,
            session_net=session_net,
            tallies=_tallies(*nets),
            reconciled_count=reconciled,
        )
        assert resolved.source == rule, name
        assert resolved.count == count, name
        if resolved.consolidated is not None:
            _assert_nothing_forbidden(
                rule, f"the consolidation note ({name})", resolved.consolidated.note
            )

    def test_a_reconciled_figure_that_is_a_camera_total_is_not_called_neither_cameras(
        self,
    ) -> None:
        """SAC-119 instance 7, in the state that made it false.

        Two cameras that each counted 5, reconciling to 5 — every sack seen by both, nothing
        seen by one alone. The clause read *"…counted once each, which is neither camera's own
        total"*, and both cameras' total IS 5. False in the GOOD case, and it travelled into
        the downloadable archive manifest, which this product's own docstring calls the
        artefact that outlives the dashboard.
        """
        coinciding = resolve_load_count(
            corrected_count=None, session_net=10, tallies=_tallies(5, 5), reconciled_count=5
        )
        assert coinciding.consolidated is not None
        assert "neither camera's own total" not in coinciding.consolidated.note
        assert coinciding.consolidated.note == (
            "Both cameras counted 5 — they agree. This load's count is 5 — "
            "the sacks matched across the cameras and counted once each."
        )

    def test_a_reconciled_figure_that_is_no_camera_total_still_says_so(self) -> None:
        """The other direction, so the fix cannot be "delete the clause" without notice.

        Where the reconciled figure really is neither camera's, an operator comparing it
        against two tallies that both differ from it needs to be told that is expected.
        """
        apart = resolve_load_count(
            corrected_count=None, session_net=10, tallies=_tallies(5, 5), reconciled_count=6
        )
        assert apart.consolidated is not None
        assert apart.consolidated.note == (
            "Both cameras counted 5 — they agree. This load's count is 6 — "
            "the sacks matched across the cameras and counted once each, "
            "which is neither camera's own total."
        )

    def test_three_cameras_do_not_get_the_two_camera_wording(self) -> None:
        three = resolve_load_count(
            corrected_count=None, session_net=15, tallies=_tallies(5, 5, 5), reconciled_count=7
        )
        assert three.consolidated is not None
        assert "which is no camera's own total" in three.consolidated.note
        assert "neither camera" not in three.consolidated.note


class TestTheArchiveManifestCarriesTheSameSentence:
    def test_the_manifest_note_is_the_resolvers_note_and_says_nothing_forbidden(self) -> None:
        """Instance 6 and instance 7 both reached the mill through this file.

        The manifest is built from the same `LoadCount` the API serves, so the sentence in the
        zip is the sentence on the screen. Asserted on the built bytes rather than on the
        source, because "it passes `resolved.consolidated.note` through" is the claim that was
        true for two rounds while the sentence itself was wrong.
        """
        from app.models import SessionRow
        from app.services.session_archive import _manifest

        resolved = resolve_load_count(
            corrected_count=None, session_net=10, tallies=_tallies(5, 5), reconciled_count=5
        )
        row = SessionRow(
            id=1,
            type="LIVE",
            status="COMPLETED",
            mode="AUTO",
            area_id=1,
            vehicle_label="Truck",
            loaded_count=10,
            removed_count=0,
            net_count=10,
            notes=[],
            reconciliation=None,
        )
        payload = json.loads(_manifest(row, [], [], set(), resolved))
        assert payload["counts"]["count"] == 5
        assert payload["counts"]["count_from"] == "reconciled"
        note = payload["counts"]["consolidated"]["note"]
        assert note == resolved.consolidated.note if resolved.consolidated else False
        _assert_nothing_forbidden("reconciled", "the archive manifest", note)
        assert "neither camera's own total" not in note


class TestNothingCountsOutsideTheCensus:
    def test_no_backend_surface_exists_outside_the_census(self) -> None:
        """The bound, re-derived from the tree rather than remembered."""
        modules = sorted(
            path.relative_to(BACKEND_APP).as_posix()
            for path in BACKEND_APP.rglob("*.py")
            if "__pycache__" not in path.parts
        )
        assert len(modules) > 20, "the scan found almost nothing — it is looking in the wrong place"
        vocabulary = [phrase for phrases in CLAIMS.values() for phrase in phrases]
        speaking = [
            rel
            for rel in modules
            if (text := (BACKEND_APP / rel).read_text(encoding="utf-8"))
            and (
                any(token in text for token in RESOLVERS)
                or any(phrase.lower() in text.lower() for phrase in vocabulary)
            )
        ]
        assert len(speaking) > 5
        for rel in speaking:
            assert rel in SURFACES, f"{rel} resolves or explains a count and is not in SURFACES"

    def test_every_censused_surface_is_a_module_that_exists(self) -> None:
        for rel in SURFACES:
            assert (BACKEND_APP / rel).is_file(), f"SURFACES names {rel}, which is not a module"

    def test_the_frontend_census_exists_and_names_its_own_surfaces(self) -> None:
        """The other half is real, and this is the pointer to it.

        The previous frontend enumeration promised a `SURFACES` list it never had; the check
        that it does is cheap and this is where a reader of the backend half finds it.
        """
        source = FRONTEND_CENSUS.read_text(encoding="utf-8")
        assert "export const SURFACES: Surface[] = [" in source
        for named in ("pages/Settings.tsx", "components/LoadTable.tsx", "format.ts"):
            assert f"file: '{named}'" in source
