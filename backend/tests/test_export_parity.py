"""Tests for the ONNX export parity check (`training/export.py`).

The check guards a production artifact: it is the only thing standing between "the
export silently changed the model" and a detector that runs, returns plausible
boxes, and counts wrongly. It was retuned once — from a fixed 6-pixel centre
tolerance to IoU matching against confident detections — after the fixed tolerance
failed a faithful export at 0.81.

A retuned check has to be shown to still have teeth, which is what these tests are
for. Every case below asserts the check REJECTS a specific way an export can break.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "training"))

from export import MIN_AGREEMENT, MIN_IOU, _agreement, _iou, two_leg_parity  # noqa: E402


def box(cls: int, x1: float, y1: float, x2: float, y2: float) -> tuple:
    return (cls, x1, y1, x2, y2)


SACK = box(0, 100.0, 100.0, 200.0, 200.0)
VEHICLE = box(1, 300.0, 300.0, 600.0, 500.0)


class TestIou:
    def test_identical_boxes(self) -> None:
        assert _iou(SACK, SACK) == pytest.approx(1.0)

    def test_different_classes_never_match(self) -> None:
        """A sack counted as a vehicle is not the same detection."""
        same_place = box(1, *SACK[1:])
        assert _iou(SACK, same_place) == 0.0

    def test_disjoint_boxes(self) -> None:
        assert _iou(SACK, box(0, 900.0, 900.0, 950.0, 950.0)) == 0.0

    def test_touching_edges_do_not_overlap(self) -> None:
        assert _iou(SACK, box(0, 200.0, 100.0, 300.0, 200.0)) == 0.0

    def test_half_overlap(self) -> None:
        shifted = box(0, 150.0, 100.0, 250.0, 200.0)
        # intersection 50x100, union 2*10000 - 5000
        assert _iou(SACK, shifted) == pytest.approx(5000 / 15000)

    def test_a_degenerate_box_does_not_divide_by_zero(self) -> None:
        assert _iou(SACK, box(0, 150.0, 150.0, 150.0, 150.0)) == 0.0


class TestAgreementHasTeeth:
    """Each case is a way an export really breaks. The check must catch all of them."""

    def test_a_faithful_export_agrees(self) -> None:
        reference = [[SACK, VEHICLE]]
        # Sub-pixel differences, which is what two runtimes actually produce.
        candidate = [[box(0, 100.4, 99.6, 200.3, 200.2), box(1, 300.2, 300.1, 599.8, 500.4)]]
        agreement, ious, _ = _agreement(reference, candidate)
        assert agreement == pytest.approx(1.0)
        assert min(ious) > MIN_IOU

    def test_an_export_that_produces_nothing_fails(self) -> None:
        """A lost head, a wrong input layout: no boxes at all."""
        agreement, _, _ = _agreement([[SACK, VEHICLE]], [[]])
        assert agreement == 0.0
        assert agreement < MIN_AGREEMENT

    def test_an_export_that_transposed_its_output_fails(self) -> None:
        """x and y swapped — plausible-looking boxes in the wrong places."""
        transposed = [[box(0, 100.0, 100.0, 200.0, 200.0), box(1, 300.0, 300.0, 500.0, 600.0)]]
        swapped_sack = box(0, 100.0, 100.0, 200.0, 200.0)
        assert swapped_sack in transposed[0]  # the sack happens to be square
        # The vehicle is not, and that is the one that reveals the transpose.
        agreement, _, _ = _agreement([[VEHICLE]], [[box(1, 300.0, 300.0, 500.0, 600.0)]])
        assert agreement < MIN_AGREEMENT

    def test_an_export_that_lost_its_normalisation_fails(self) -> None:
        """Boxes in 0-1 space instead of pixels — the units bug, in the detector."""
        normalised = [[box(0, 0.1, 0.1, 0.2, 0.2), box(1, 0.3, 0.3, 0.6, 0.5)]]
        agreement, _, _ = _agreement([[SACK, VEHICLE]], normalised)
        assert agreement == 0.0

    def test_an_export_that_lost_its_nms_fails_on_the_duplicates_alone(self) -> None:
        """The case a recall-only score could not see, and the worst one to miss.

        A lost NMS emits the same box several times. Nothing is *missing*, so every
        reference box finds a partner and recall is a perfect 1.000 — which is what
        the old check reported. In production that export triples every sack count
        while parity certifies it as faithful.

        The reference here is reproduced completely and correctly. The ONLY defect is
        duplication, so this test fails if the score is not measured in both
        directions. The earlier version of this test hid the problem by also dropping
        the vehicle: it failed on the missing box and never exercised duplication at
        all.
        """
        perfectly_reproduced_plus_duplicates = [[SACK, SACK, SACK, VEHICLE, VEHICLE, VEHICLE]]
        agreement, _, breakdown = _agreement(
            [[SACK, VEHICLE]], perfectly_reproduced_plus_duplicates
        )
        assert breakdown["recall"] == pytest.approx(1.0), "nothing is missing"
        assert breakdown["unmatched_candidates"] == 4, "four boxes were invented"
        assert agreement < MIN_AGREEMENT, "3x every count must not certify as faithful"

    def test_invented_detections_fail_even_with_perfect_recall(self) -> None:
        """The same failure by another route: a numeric regression adding boxes."""
        noise = [box(0, 700.0 + i, 700.0, 780.0 + i, 780.0) for i in range(0, 50, 5)]
        agreement, _, breakdown = _agreement([[SACK, VEHICLE]], [[SACK, VEHICLE, *noise]])
        assert breakdown["recall"] == pytest.approx(1.0)
        assert agreement < MIN_AGREEMENT

    def test_a_class_swap_fails(self) -> None:
        """Sack and vehicle exchanged — every count would be wrong."""
        swapped = [[box(1, *SACK[1:]), box(0, *VEHICLE[1:])]]
        agreement, _, _ = _agreement([[SACK, VEHICLE]], swapped)
        assert agreement == 0.0

    def test_a_shift_large_relative_to_the_box_fails(self) -> None:
        """The property the fixed-pixel tolerance got wrong, in the other direction.

        A 60 px shift on a 100 px sack is a different object and must fail, even
        though the same 60 px on a 600 px vehicle would not.
        """
        agreement, _, _ = _agreement([[SACK]], [[box(0, 160.0, 100.0, 260.0, 200.0)]])
        assert agreement == 0.0

    def test_a_shift_small_relative_to_the_box_passes(self) -> None:
        """And the measured reality: ~4% of a box's size is runtime noise, not a bug."""
        big = box(1, 300.0, 300.0, 600.0, 500.0)
        nudged = box(1, 312.0, 308.0, 612.0, 508.0)  # 12 px on a 300 px box
        agreement, _, _ = _agreement([[big]], [[nudged]])
        assert agreement == pytest.approx(1.0)

    def test_extra_candidate_boxes_lower_the_score(self) -> None:
        """Noise cannot inflate the score, and it is not free either.

        Two extra boxes out of three is a third of what this export reports being
        invented. Scoring that as perfect agreement was the hole.
        """
        agreement, _, breakdown = _agreement(
            [[SACK]], [[SACK, VEHICLE, box(0, 700.0, 700.0, 800.0, 800.0)]]
        )
        assert breakdown["recall"] == pytest.approx(1.0)
        assert agreement == pytest.approx(1 / 3)

    def test_an_empty_reference_scores_zero_rather_than_perfect(self) -> None:
        """ "We compared nothing" must never read as "the export is faithful".

        This test previously asserted 1.0 and called it vacuously perfect. It is not
        vacuous: an empty reference means the check did not run — no images cleared the
        threshold, or the model emitted nothing — and a `parity_ok: true` on that basis
        certifies an export nobody looked at.
        """
        agreement, _, breakdown = _agreement([[]], [[SACK]])
        assert agreement == 0.0
        assert agreement < MIN_AGREEMENT
        assert "nothing was compared" in str(breakdown["reason"])

    def test_mismatched_frame_counts_raise_rather_than_silently_truncate(self) -> None:
        """`strict=True` on the zip: comparing 12 frames against 8 would report a
        pass on the 8 it happened to look at."""
        with pytest.raises(ValueError):
            _agreement([[SACK], [VEHICLE]], [[SACK]])


class TestThresholds:
    def test_the_thresholds_are_the_documented_ones(self) -> None:
        # Pinned so a future "make it pass" edit is a visible change to a test.
        assert MIN_IOU == 0.7
        assert MIN_AGREEMENT == 0.95

    def test_min_iou_is_stricter_than_coco_same_object(self) -> None:
        assert MIN_IOU > 0.5


class TestTwoLegParity:
    """The composite the export gate actually reads.

    `_agreement` above is one direction. The gate runs two, each against the side
    that is *confident*, and takes the worse — so these cases are the ones that
    decide whether an export ships.
    """

    BORDERLINE = box(0, 700.0, 700.0, 780.0, 780.0)

    def test_a_faithful_export_scores_one_despite_borderline_boxes(self) -> None:
        """The bug this shape exists to fix.

        Both runtimes see the same three boxes; one of them sits within float noise
        of the operating threshold, so each runtime is *confident* about only two.
        The old shape compared 2 confident references against 3 at-threshold
        candidates and scored 0.67 — and with 5 of 9 straddling, 0.50 — for an
        export that changed nothing.
        """
        confident = [[SACK, VEHICLE]]
        at_threshold = [[SACK, VEHICLE, self.BORDERLINE]]
        score, _, breakdown = two_leg_parity(
            confident, at_threshold, confident, at_threshold
        )
        assert score == pytest.approx(1.0)
        assert breakdown["recall"] == pytest.approx(1.0)
        assert breakdown["precision"] == pytest.approx(1.0)

    def test_a_dropped_detection_still_fails(self) -> None:
        """The survival leg. An export that loses a box the source was sure of."""
        score, _, _ = two_leg_parity(
            [[SACK, VEHICLE]], [[SACK]], [[SACK]], [[SACK, VEHICLE]]
        )
        assert score < MIN_AGREEMENT

    def test_a_lost_nms_still_fails(self) -> None:
        """The invention leg, and the reason it exists.

        An export emitting each box eight times would triple every sack count.
        Survival alone cannot see it: every reference box still finds a partner.
        """
        duplicated = [[SACK] * 8 + [VEHICLE] * 8]
        score, _, _ = two_leg_parity(
            [[SACK, VEHICLE]], duplicated, duplicated, [[SACK, VEHICLE]]
        )
        assert score < MIN_AGREEMENT

    def test_invented_detections_still_fail(self) -> None:
        noise = [box(0, 10.0 * i, 10.0 * i, 10.0 * i + 30, 10.0 * i + 30) for i in range(1, 20)]
        invented = [[SACK, VEHICLE, *noise]]
        score, _, _ = two_leg_parity(
            [[SACK, VEHICLE]], invented, invented, [[SACK, VEHICLE]]
        )
        assert score < MIN_AGREEMENT

    def test_a_swapped_class_map_still_fails(self) -> None:
        swapped = [[box(1, *SACK[1:]), box(0, *VEHICLE[1:])]]
        score, _, _ = two_leg_parity(
            [[SACK, VEHICLE]], swapped, swapped, [[SACK, VEHICLE]]
        )
        assert score == 0.0

    def test_an_export_that_produced_nothing_still_fails(self) -> None:
        """Not a pass for "we measured nothing"."""
        score, _, _ = two_leg_parity([[SACK, VEHICLE]], [[]], [[]], [[SACK, VEHICLE]])
        assert score == 0.0
