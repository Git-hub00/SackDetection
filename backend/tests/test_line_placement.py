"""SAC-130. The line-placement faults, and above all the cases that must stay SILENT.

The order of this file is deliberate. The negative cases come FIRST, because the last
detector this project wrote (SAC-118's camera-lag guard) passed every trial its author
thought of and then raised a false fault on 597 of 600 ordinary loads, and it was withdrawn
for it. A rule that names an operator's calibration wrong has to be measured against normal
traffic before it is measured against the fault.
"""

from __future__ import annotations

import pytest

from app.services.line_placement import (
    CANCELLING_PAIR_S,
    FAULT_ALONG_PATH,
    FAULT_WENT_BACKWARDS,
    MIN_CANCELLING_SHARE,
    MIN_CROSSINGS_TO_JUDGE_DIRECTION,
    Crossing,
    LinePlacementReport,
    along_path_message,
    cancelling_pairs,
    messages,
    report,
    went_backwards_message,
)

#: The event stream MEASURED off the owner's clip through the shipping detector, tracker and
#: LineCrossingCounter on the line that camera is actually calibrated with. Not invented:
#: window 33-48 s of `training/sites/owner-clips/clip1.handcount.json`, whose hand count is
#: 5 carries. Window 0-30 s produced no events at all, so these three are the whole load.
MEASURED_AS_CALIBRATED = (
    Crossing("REMOVE", 1, 36.66),
    Crossing("LOAD", 1, 37.14),
    Crossing("REMOVE", 4, 47.05),
)


class TestTheLoadsThatMustStaySilent:
    """Normal traffic. Every one of these is a correctly-placed line doing its job."""

    def test_a_busy_correct_load_says_nothing(self):
        """Forty sacks carried on, one after another, across a well-placed line."""
        crossings = [Crossing("LOAD", i, 3.0 * i) for i in range(40)]
        assert report(crossings).faults == ()

    def test_a_genuine_load_then_a_genuine_removal_of_the_same_sack_says_nothing(self):
        """A sack put on and then taken back off — a real correction, minutes apart.

        This is the case that separates a cancelling pair from a real reversal, and the only
        thing separating them is TIME. If the window ever grows past a real carry this test
        is what fails.
        """
        crossings = [
            *[Crossing("LOAD", i, 3.0 * i) for i in range(6)],
            Crossing("REMOVE", 3, 120.0),
        ]
        placement = report(crossings)
        assert placement.pairs == ()
        assert placement.faults == ()

    def test_two_different_sacks_crossing_opposite_ways_at_once_says_nothing(self):
        """One going on while a rejected one comes off. Ordinary at a busy line.

        Pairing by TIME alone rather than by track would call this a fault, and it is the
        single most likely thing to happen at a real loading point.
        """
        crossings = [
            *[Crossing("LOAD", i, 3.0 * i) for i in range(6)],
            Crossing("LOAD", 90, 20.0),
            Crossing("REMOVE", 91, 20.2),
        ]
        placement = report(crossings)
        assert placement.pairs == ()
        assert placement.faults == ()

    def test_one_lone_removal_on_a_part_loaded_truck_says_nothing(self):
        """A truck arrives part-loaded and one sack comes off. Net -1, and correct.

        `pipeline` adopts pre-existing cargo, so this load really can be a single REMOVE.
        It is why direction is not judged below MIN_CROSSINGS_TO_JUDGE_DIRECTION.
        """
        placement = report([Crossing("REMOVE", 1, 5.0)], truck_arrived_empty=True)
        assert placement.net == -1
        assert placement.went_backwards is False
        assert placement.faults == ()

    def test_one_spurious_pair_in_a_busy_load_says_nothing(self):
        """A single tracker hiccup among fifty carries is 4% of them, not an explanation.

        This is the SAC-118 lesson made executable: a rule keyed on "at least one pair"
        passes every fault case and then fires on ordinary loads forever.
        """
        crossings = [
            *[Crossing("LOAD", i, 3.0 * i) for i in range(50)],
            Crossing("LOAD", 777, 200.0),
            Crossing("REMOVE", 777, 200.3),
        ]
        placement = report(crossings)
        assert len(placement.pairs) == 1
        assert placement.cancelling_share < MIN_CANCELLING_SHARE
        assert placement.along_path is False

    def test_equal_loads_and_removals_says_nothing_about_direction(self):
        """Three on, three off. Net zero, and nothing here says which side is which."""
        crossings = [
            *[Crossing("LOAD", i, 10.0 * i) for i in range(3)],
            *[Crossing("REMOVE", 10 + i, 100.0 + 10.0 * i) for i in range(3)],
        ]
        assert report(crossings, truck_arrived_empty=True).went_backwards is False

    def test_an_empty_load_says_nothing_and_does_not_divide_by_zero(self):
        placement = report([])
        assert (placement.crossings, placement.net) == (0, 0)
        assert placement.cancelling_share == 0.0
        assert placement.faults == ()
        assert messages(placement) == ()


class TestTheMeasuredFault:
    """The owner's own camera, from the real event stream."""

    def test_the_measured_stream_raises_both_faults(self):
        placement = report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True)
        assert (placement.loads, placement.removes, placement.net) == (1, 2, -1)
        assert placement.faults == (FAULT_WENT_BACKWARDS, FAULT_ALONG_PATH)

    def test_the_measured_stream_reports_the_figure_the_product_would_report(self):
        """-1 against a hand count of 5 for this window, 8 for the clip.

        Pinned because SAC-129 reported "3 of 8 correct, precision 1.000" for this camera by
        matching any crossing to a carry regardless of direction. The product's own figure is
        `loaded_count - removed_count` (a generated column), and it is negative.
        """
        assert report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True).net == -1

    def test_flipping_the_marked_side_clears_the_inversion(self):
        """The same crossings with the sign flipped — what the corrected line would give.

        Measured, not simulated: re-running the clip with `inside` moved from the ramp to
        the truck bed gave LOAD 2 / REMOVE 1 at the same three timestamps.
        """
        flipped = tuple(
            Crossing("LOAD" if c.kind == "REMOVE" else "REMOVE", c.track_id, c.ts)
            for c in MEASURED_AS_CALIBRATED
        )
        placement = report(flipped, truck_arrived_empty=True)
        assert (placement.loads, placement.removes, placement.net) == (2, 1, 1)
        assert FAULT_WENT_BACKWARDS not in placement.faults

    def test_the_along_path_fault_survives_the_flip(self):
        """Because it must. The oscillation is a property of WHERE the line is, not which
        side is marked, and fixing the side alone leaves the load counting short."""
        flipped = tuple(
            Crossing("LOAD" if c.kind == "REMOVE" else "REMOVE", c.track_id, c.ts)
            for c in MEASURED_AS_CALIBRATED
        )
        assert FAULT_ALONG_PATH in report(flipped, truck_arrived_empty=True).faults


class TestThePairing:
    def test_a_pair_just_inside_the_window_is_caught_and_just_outside_is_not(self):
        inside = [Crossing("LOAD", 1, 0.0), Crossing("REMOVE", 1, CANCELLING_PAIR_S)]
        outside = [Crossing("LOAD", 1, 0.0), Crossing("REMOVE", 1, CANCELLING_PAIR_S + 0.01)]
        assert len(cancelling_pairs(inside)) == 1
        assert cancelling_pairs(outside) == []

    def test_each_event_is_used_at_most_once(self):
        """Three reversals give one pair and a spare, not three overlapping pairs.

        Without this the share can exceed 1.0 and the report claims more cancelling
        crossings than the load had.
        """
        crossings = [
            Crossing("LOAD", 1, 0.0),
            Crossing("REMOVE", 1, 0.3),
            Crossing("LOAD", 1, 0.6),
        ]
        placement = report(crossings)
        assert len(placement.pairs) == 1
        assert placement.cancelling_share <= 1.0

    def test_two_same_kind_crossings_in_a_row_are_not_a_pair(self):
        """Two LOADs on one track is a re-count, not a reversal. Different defect."""
        assert cancelling_pairs([Crossing("LOAD", 1, 0.0), Crossing("LOAD", 1, 0.2)]) == []

    def test_a_kind_that_is_neither_LOAD_nor_REMOVE_never_pairs(self):
        """`count_events.type` is free text written straight from the draft (`events.py`), so
        a third kind added later must not pair with a LOAD and be read as a sack reversing.
        A test on `first.kind != second.kind` would have allowed exactly that."""
        assert (
            cancelling_pairs(
                [Crossing("LOAD", 1, 0.0), Crossing("CORRECTION", 1, 0.2)]  # type: ignore[arg-type]
            )
            == []
        )

    def test_unsorted_input_gives_the_same_answer(self):
        """Stored rows arrive in whatever order the query returns them."""
        ordered = report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True)
        shuffled = report(tuple(reversed(MEASURED_AS_CALIBRATED)), truck_arrived_empty=True)
        assert shuffled.faults == ordered.faults
        assert shuffled.cancelling == ordered.cancelling


class TestTheSentences:
    def test_the_inverted_sentence_names_the_screen_the_action_and_the_figure(self):
        said = went_backwards_message(report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True))
        assert "Calibration" in said, "an operator needs to know WHERE to fix it"
        assert "loaded side" in said, "and WHAT to change"
        assert "-1" in said, "and the figure that is wrong, in the mill's own units"
        assert "re-run this load" in said, "the count is not corrected retrospectively"

    def test_the_along_path_sentence_quotes_the_measured_gap_and_the_real_carry(self):
        said = along_path_message(report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True))
        assert "0.48 s" in said, "the pair it actually found, not a generality"
        assert "1.2 s" in said, "beside the shortest real carry, so the gap means something"
        assert "Calibration" in said

    def test_the_sentence_always_reads_sacks_because_removes_is_never_one(self):
        """`went_backwards` needs `removes > loads` AND three crossings, so `removes >= 2`.

        An earlier version branched on the plural and the singular arm was unreachable through
        `messages()`; review found the mutation `plural = "s"` survived green. The branch is
        gone and this pins why it could go."""
        placement = report(
            [Crossing("REMOVE", 1, 0.0), Crossing("REMOVE", 2, 50.0), Crossing("REMOVE", 3, 99.0)],
            truck_arrived_empty=True,
        )
        assert placement.went_backwards is True
        assert "3 sacks were recorded leaving" in went_backwards_message(placement)

    def test_both_sentences_are_returned_when_both_faults_hold(self):
        said = messages(report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True))
        assert len(said) == 2
        assert "ran BACKWARDS" in said[0], "the backwards count first — it is the sign"


class TestTheThresholdsAreLoadBearing:
    """Each of these fails if the constant it names is quietly relaxed to nothing."""

    @pytest.mark.parametrize("crossings", [1, 2])
    def test_direction_is_not_judged_below_the_floor(self, crossings: int):
        stream = [Crossing("REMOVE", i, 10.0 * i) for i in range(crossings)]
        assert report(stream, truck_arrived_empty=True).went_backwards is False

    def test_direction_is_judged_at_the_floor(self):
        stream = [Crossing("REMOVE", i, 10.0 * i) for i in range(MIN_CROSSINGS_TO_JUDGE_DIRECTION)]
        assert report(stream, truck_arrived_empty=True).went_backwards is True

    def test_the_cancelling_share_is_a_share_and_not_a_count(self):
        """One pair among six crossings clears the third; one among sixty does not."""
        small = [Crossing("LOAD", 1, 0.0), Crossing("REMOVE", 1, 0.3)] + [
            Crossing("LOAD", 10 + i, 10.0 + 3.0 * i) for i in range(4)
        ]
        big = [Crossing("LOAD", 1, 0.0), Crossing("REMOVE", 1, 0.3)] + [
            Crossing("LOAD", 10 + i, 10.0 + 3.0 * i) for i in range(58)
        ]
        assert report(small).along_path is True
        assert report(big).along_path is False


class TestCrossingsWithNoMediaTime:
    """DR-104. The stored `ts` column is the wall clock; media time lives in
    `extra.video_ts` and can be absent. An absent clock must not become a clock reading."""

    def test_an_untimed_crossing_still_counts_toward_direction(self):
        """Direction needs no clock, so a row with no media time must not be dropped.

        Dropping them would under-count both sides and could flip `removes > loads` — the
        rule would then be quietest on exactly the loads carrying the least information.
        """
        placement = report(
            [
                Crossing("REMOVE", 1, None),
                Crossing("REMOVE", 2, None),
                Crossing("LOAD", 3, None),
            ],
            truck_arrived_empty=True,
        )
        assert (placement.loads, placement.removes, placement.crossings) == (1, 2, 3)
        assert placement.went_backwards is True

    def test_untimed_crossings_are_never_paired(self):
        """Two opposite crossings on one track with no clock are not evidence of anything.

        If `None` were coerced to 0.0 these would sit 0 s apart and pair every time.
        """
        placement = report([Crossing("LOAD", 1, None), Crossing("REMOVE", 1, None)])
        assert placement.pairs == ()
        assert placement.along_path is False

    def test_the_share_divides_by_EVERY_crossing_not_only_the_timed_ones(self):
        """Review's B4, kept as a test so the denominator cannot quietly narrow again.

        Forty correct carries whose rows carry no media time, plus one spurious timed pair.
        Dividing by the TIMED crossings gives a share of 1.0 and raises the fault — the
        narrow denominator invents a fault on the least-informed loads, which is SAC-118's
        signature exactly. Dividing by every crossing gives 0.048 and says nothing.
        """
        placement = report(
            [
                *[Crossing("LOAD", i, None) for i in range(40)],
                Crossing("LOAD", 900, 5.0),
                Crossing("REMOVE", 900, 5.3),
            ],
            truck_arrived_empty=True,
        )
        assert placement.crossings == 42
        assert placement.cancelling == 2
        assert placement.cancelling_share < MIN_CANCELLING_SHARE
        assert placement.along_path is False, "a fault here is the SAC-118 mistake repeated"


class TestTheCasesREVIEWMeasuredFiringOnACorrectLine:
    """Every one of these raised a fault in the first version. They are the review, executable."""

    def test_a_part_loaded_truck_losing_sacks_is_not_a_fault(self):
        """Three sacks taken back off a truck that arrived part-loaded, two new ones put on.

        Net -1, and CORRECT: over a part-loaded load the net is a delta. The first version
        said "A load cannot put on a negative number of sacks" and told the operator to
        re-mark their line. `sessions.preexisting_sacks` is what separates the two, and the
        product surfaces it to the operator already.
        """
        crossings = [
            *[Crossing("REMOVE", i, 10.0 * i) for i in range(3)],
            *[Crossing("LOAD", 20 + i, 200.0 + 10.0 * i) for i in range(2)],
        ]
        assert report(crossings, truck_arrived_empty=False).faults == ()
        assert report(crossings, truck_arrived_empty=True).went_backwards is True

    def test_a_caller_that_cannot_say_whether_the_truck_was_empty_gets_silence(self):
        """The default, and it is the safe direction.

        A caller with no answer must not have "the truck was empty" assumed for it — that is
        the value that buys the verdict, and buying it with an unknown is SAC-92's mistake.
        """
        crossings = [Crossing("REMOVE", i, 10.0 * i) for i in range(4)]
        assert report(crossings).went_backwards is False

    def test_bare_removals_from_the_counters_own_seeding_rule_are_not_a_fault_alone(self):
        """`line_counter.py:213-219` seeds a track first seen on the IN side and emits NO
        LOAD; crossing out then emits a bare REMOVE. On a CORRECT line at a loading point,
        any sack first seen already over the bed contributes one of these. Two of them
        alongside two real loads must stay silent."""
        crossings = [
            Crossing("REMOVE", 1, 5.0),
            Crossing("REMOVE", 2, 20.0),
            Crossing("LOAD", 3, 40.0),
            Crossing("LOAD", 4, 60.0),
        ]
        assert report(crossings, truck_arrived_empty=True).faults == ()


class TestTheSortIsWhatKeepsAGapPositive:
    """Renamed, because the class it replaced claimed coverage it did not have.

    It was called `TestThePairGapHasALowerBound` and tested a `0 <= gap` clause that
    `cancelling_pairs` can never reach — the function sorts first, so the gap is never
    negative and the clause never decided anything. The clause is gone; the sort is the single
    guarantee, and this is the test that holds it.
    """

    def test_dropping_the_sort_pairs_backwards_and_would_print_a_negative_gap(self):
        """Two crossings handed over out of order still pair on their real gap, not its
        negation. Without the sort `along_path_message` prints "-0.40 s apart"."""
        pairs = cancelling_pairs(
            [Crossing("LOAD", 1, 5.0), Crossing("REMOVE", 1, 4.6)], within_s=1.2
        )
        assert len(pairs) == 1
        first, second = pairs[0]
        assert second.ts > first.ts, "a quoted gap must never be negative"
        assert f"{second.ts - first.ts:.2f}" == "0.40"

    def test_the_quoted_gap_in_the_sentence_is_never_negative(self):
        """The consequence, at the surface an operator reads."""
        placement = report(
            [Crossing("REMOVE", 1, 4.6), Crossing("LOAD", 1, 5.0)], truck_arrived_empty=True
        )
        assert "-0." not in along_path_message(placement)


class TestTheThresholdsArePinnedTightly:
    """Review's N4'. The earlier tests bracketed `MIN_CANCELLING_SHARE` between 0.048 and
    0.333 — a 7x band in which 0.05 survived, and at 0.05 a 40-carry load with one tracker
    hiccup raises the fault, which is the rule the constant's own comment forbids.
    """

    def test_a_share_just_under_a_third_stays_silent(self):
        """2 cancelling of 7 crossings = 0.286. Silent, so the threshold cannot drift down."""
        crossings = [
            Crossing("LOAD", 1, 0.0),
            Crossing("REMOVE", 1, 0.3),
            *[Crossing("LOAD", 10 + i, 10.0 + 3.0 * i) for i in range(5)],
        ]
        placement = report(crossings, truck_arrived_empty=True)
        assert placement.crossings == 7
        assert placement.cancelling_share < MIN_CANCELLING_SHARE
        assert placement.along_path is False

    def test_a_share_at_exactly_a_third_fires(self):
        """2 of 6 = 0.3333. Fires, so the threshold cannot drift up."""
        crossings = [
            Crossing("LOAD", 1, 0.0),
            Crossing("REMOVE", 1, 0.3),
            *[Crossing("LOAD", 10 + i, 10.0 + 3.0 * i) for i in range(4)],
        ]
        placement = report(crossings, truck_arrived_empty=True)
        assert placement.crossings == 6
        assert placement.along_path is True

    def test_the_pair_window_is_pinned_by_literals_not_by_its_own_constant(self):
        """The earlier test passed `CANCELLING_PAIR_S` as its own input, so it pinned nothing —
        1.24 survived. These are literals either side of 1.2."""
        assert len(cancelling_pairs([Crossing("LOAD", 1, 0.0), Crossing("REMOVE", 1, 1.15)])) == 1
        assert cancelling_pairs([Crossing("LOAD", 1, 0.0), Crossing("REMOVE", 1, 1.25)]) == []


class TestTheAbstentionWhenMostCrossingsCarryNoTime:
    """Review's N3'. Ignoring `timed` entirely hid a real fault the opposite way to B4."""

    def test_an_oscillating_line_diluted_by_untimed_rows_ABSTAINS(self):
        """Three tracks whose every timed crossing cancels — share 1.0 on the evidence that
        exists — diluted by 20 untimed rows. The old code judged it on 0.231 and said the line
        was fine; that spends the absent measurements as evidence of no oscillation, which is
        SAC-92's shape with the sign flipped. It must abstain instead.
        """
        osc = []
        for track in range(3):
            osc += [
                Crossing("LOAD", track, 10.0 * track),
                Crossing("REMOVE", track, 10.0 * track + 0.3),
            ]
        placement = report(
            [*osc, *[Crossing("LOAD", 100 + i, None) for i in range(20)]],
            truck_arrived_empty=True,
        )
        assert placement.timed == 6
        assert placement.crossings == 26
        assert placement.judgeable_for_oscillation is False
        assert placement.along_path is False, "abstain, not 'the line is fine'"

    def test_two_cancelling_timed_crossings_among_five_ABSTAIN(self):
        """Review's N2: the threshold was pinned but the GATE's presence in `along_path` was
        not — dropping `judgeable_for_oscillation and` left the suite green.

        This is the stream that separates them: share 0.4 clears MIN_CANCELLING_SHARE, so
        without the gate it FIRES, and `2 * 2 < 5` so with the gate it abstains. Mildly
        round-1-B4's family — a fault on mostly-absent evidence.
        """
        placement = report(
            [
                Crossing("LOAD", 1, 0.0),
                Crossing("REMOVE", 1, 0.3),
                *[Crossing("LOAD", 10 + i, None) for i in range(3)],
            ],
            truck_arrived_empty=True,
        )
        assert placement.crossings == 5
        assert placement.timed == 2
        assert placement.cancelling_share >= MIN_CANCELLING_SHARE, "the share alone would fire"
        assert placement.judgeable_for_oscillation is False
        assert placement.along_path is False, "the gate, not the share, must decide this one"

    def test_the_same_oscillation_with_every_row_timed_does_fire(self):
        """The other half, or the abstention above would be indistinguishable from silence."""
        osc = []
        for track in range(3):
            osc += [
                Crossing("LOAD", track, 10.0 * track),
                Crossing("REMOVE", track, 10.0 * track + 0.3),
            ]
        placement = report(osc, truck_arrived_empty=True)
        assert placement.judgeable_for_oscillation is True
        assert placement.along_path is True

    def test_the_frozen_default_is_pinned_at_the_dataclass_and_not_only_at_report(self):
        """Review's N5': `truck_arrived_empty: bool = False` -> `True` survived green, because
        only `report()`'s keyword default was tested. `LinePlacementReport` is a public type
        constructed directly."""
        from app.services.line_placement import LinePlacementReport

        assert LinePlacementReport(loads=0, removes=3, cancelling=0).went_backwards is False


class TestTheDeclaredFaultKinds:
    def test_faults_can_only_return_kinds_that_are_declared(self):
        """Review's N2': the guard's `FAULT_`-prefix discovery was defeated by a kind under a
        different name. `faults` is now built from `FAULT_KINDS`, so a kind it can return that
        is not declared is impossible by construction rather than by convention."""
        from app.services.line_placement import FAULT_KINDS

        placement = report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True)
        assert placement.faults, "nothing to check"
        assert set(placement.faults) <= set(FAULT_KINDS)

    def test_a_declared_kind_with_no_rule_raises_rather_than_never_firing(self):
        """The other direction: adding a kind to `FAULT_KINDS` and forgetting the rule must be
        loud. A silently-never-firing fault is the defect this ticket is about."""
        import app.services.line_placement as lp

        original = lp.FAULT_KINDS
        try:
            lp.FAULT_KINDS = (*original, "LINE_WENT_SIDEWAYS")
            with pytest.raises(KeyError):
                _ = report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True).faults
        finally:
            lp.FAULT_KINDS = original


class TestTheSentencesAreFitForAScreen:
    """`Caveats.tsx` renders `{note.message}` verbatim in a `<span>` — no markdown pass.

    So anything that looks like markup reaches the mill as literal characters. Review found the
    shipped sentence carrying two backticks around `Analysing at …`, and found that injecting
    jargon into an unasserted part of the sentence survived the whole suite. `counting_region`
    has `test_the_wording_carries_no_jargon` for the same reason; this is its peer, narrowed to
    what applies here (these sentences legitimately say "open Calibration").
    """

    @staticmethod
    def _sentences() -> list[str]:
        backwards = report(MEASURED_AS_CALIBRATED, truck_arrived_empty=True)
        return [went_backwards_message(backwards), along_path_message(backwards)]

    def test_no_sentence_contains_markup(self):
        for said in self._sentences():
            for mark in ("`", "**", "<", "_"):
                assert mark not in said, f"{mark!r} reaches the screen literally: {said!r}"

    @staticmethod
    def _names_an_event_type(said: str) -> bool:
        """Whether a sentence uses `LOAD` or `REMOVE` as the EVENT NAME rather than English.

        The one place the rule lives, because review found the previous arrangement circular:
        the ban and the test that ordinary English survives it each hardcoded their own copy of
        the regex, so loosening the ban back to a substring left both green. Both call this now,
        which means loosening it fails the English test.

        Word-boundary, not substring, and that matters here: this module's voice capitalises for
        emphasis — "ran BACKWARDS", "ALONG the path" — and "Loading point" is the product's own
        operator term, so a substring ban forbids "the LOADED side of the line".
        """
        import re

        return bool(re.search(r"\b(LOAD|REMOVE)\b", said))

    def test_no_sentence_names_a_ticket_a_file_or_an_internal_identifier(self):
        fragments = ("SAC-", "FS-", ".py", "bbox", "track_id", "net_count")
        for said in self._sentences():
            for fragment in fragments:
                assert fragment not in said, f"{fragment!r} is internal vocabulary: {said!r}"
            assert not self._names_an_event_type(said), (
                f"LOAD/REMOVE is an event name, not a word for an operator: {said!r}"
            )

    def test_the_ban_leaves_ordinary_english_alone(self):
        """The half that makes the ban safe to keep, and it shares the helper on purpose.

        Without the shared helper this test restated the regex instead of defending it —
        loosening the real check to a substring left both tests green, because the shipped
        sentences happen to contain neither LOADING nor LOADED. Now the loosening fails here.
        """
        for legitimate in (
            "the LOADED side of the line",
            "the LOADING point",
            "loaded",
            "removed",
            "sacks are being loaded",
        ):
            assert not self._names_an_event_type(legitimate), legitimate

    def test_the_helper_still_catches_the_event_names_themselves(self):
        """And the other direction, or the helper could be gutted to `return False`."""
        for internal in ("a LOAD event", "REMOVE was emitted", "LOAD/REMOVE pairs"):
            assert self._names_an_event_type(internal), internal


class TestAMissingMediaTimeIsRefusedRatherThanImprovised:
    """SAC-133. The pairs all carry times — held up by the order of two functions and nothing else.

    `cancelling_pairs` filters on `ts is not None` before it pairs anything, so every crossing
    in a report built by `report()` has a media time and `along_path_message` can subtract two
    of them. `pairs` is a public field, though, and a report assembled by hand can carry an
    untimed crossing straight into that subtraction. Before this it raised
    `TypeError: unsupported operand type(s) for -: 'NoneType' and 'float'` — an error that
    names neither the field nor the rule it broke.

    The three wrong ways to make a checker happy here are each worse than the bug:
    `assert` disappears under `python -O`, `cast` changes nothing at runtime, and a default of
    `0.0` reports a cancelling pair 0.00 s apart that no ruler ever measured. So it raises,
    and these pin that it does.
    """

    @staticmethod
    def _report_with_an_untimed_pair() -> LinePlacementReport:
        return LinePlacementReport(
            loads=1,
            removes=1,
            cancelling=2,
            pairs=((Crossing("LOAD", 7, None), Crossing("REMOVE", 7, 12.5)),),
            timed=2,
        )

    def test_the_error_names_the_track_and_the_field(self) -> None:
        with pytest.raises(ValueError, match=r"track 7 has no media time") as caught:
            along_path_message(self._report_with_an_untimed_pair())
        assert "LinePlacementReport.pairs" in str(caught.value)

    def test_it_is_not_a_typeerror_about_nonetype(self) -> None:
        """The whole point: a named refusal, not the arithmetic falling over downstream."""
        with pytest.raises(ValueError):
            along_path_message(self._report_with_an_untimed_pair())

    def test_the_gap_is_never_improvised_to_zero(self) -> None:
        """A default would print a real-looking `0.00 s apart` and be believed."""
        try:
            said = along_path_message(self._report_with_an_untimed_pair())
        except ValueError:
            return
        raise AssertionError(f"an untimed pair produced a sentence instead of raising: {said}")

    def test_an_untimed_crossing_still_reaches_a_report_without_raising(self) -> None:
        """It must not become an error on the ORDINARY path — absent times are expected.

        `Crossing.ts` is optional precisely because a stored row may carry no media time, and
        such a crossing still counts toward direction. Turning that into an exception is the
        obvious over-correction, so it is pinned shut here.
        """
        placement = report(
            (
                Crossing("LOAD", 1, None),
                Crossing("LOAD", 2, None),
                Crossing("REMOVE", 3, None),
            ),
            truck_arrived_empty=True,
        )
        assert placement.crossings == 3
        assert placement.pairs == ()
        assert placement.along_path is False
        # And the sentences it does earn still render.
        assert messages(placement) == messages(placement)
