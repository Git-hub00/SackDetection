"""SAC-9 AC13: FS-306 geometry — zone membership and interior-zone derivation."""

from __future__ import annotations

import pytest

from app.vision.geometry import (
    Box,
    bottom_center,
    center,
    interior_zone,
    iou,
    overlap_area,
    point_in_polygon,
    polygon_area,
)

SQUARE = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
# Concave "C" shape: notch cut into the right side.
CONCAVE = [
    (0.0, 0.0),
    (10.0, 0.0),
    (10.0, 3.0),
    (4.0, 3.0),
    (4.0, 7.0),
    (10.0, 7.0),
    (10.0, 10.0),
    (0.0, 10.0),
]


class TestPointInPolygon:
    def test_inside(self) -> None:
        assert point_in_polygon((5, 5), SQUARE)

    def test_outside(self) -> None:
        assert not point_in_polygon((15, 5), SQUARE)
        assert not point_in_polygon((5, -1), SQUARE)

    def test_on_edge_counts_as_inside(self) -> None:
        assert point_in_polygon((10, 5), SQUARE)
        assert point_in_polygon((0, 0), SQUARE)  # vertex

    def test_concave_notch_is_outside(self) -> None:
        assert point_in_polygon((2, 5), CONCAVE)  # in the C's spine
        assert not point_in_polygon((7, 5), CONCAVE)  # inside the notch

    def test_degenerate_polygon_contains_nothing(self) -> None:
        assert not point_in_polygon((5, 5), [])
        assert not point_in_polygon((5, 5), [(0, 0), (10, 10)])


class TestBBoxHelpers:
    def test_center_and_bottom_center(self) -> None:
        assert center((0, 0, 10, 20)) == (5, 10)
        assert bottom_center((0, 0, 10, 20)) == (5, 20)

    def test_iou_disjoint_is_zero(self) -> None:
        assert iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0

    def test_iou_identical_is_one(self) -> None:
        assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == pytest.approx(1.0)

    def test_iou_partial(self) -> None:
        # 5x10 overlap over union 150 → 1/3
        assert iou((0, 0, 10, 10), (5, 0, 15, 10)) == pytest.approx(50 / 150)

    def test_iou_zero_area_boxes(self) -> None:
        assert iou((0, 0, 0, 0), (0, 0, 0, 0)) == 0.0

    def test_overlap_area(self) -> None:
        assert overlap_area((0, 0, 10, 10), Box(5, 5, 20, 20)) == 25.0
        assert overlap_area((0, 0, 10, 10), Box(50, 50, 60, 60)) == 0.0


class TestInteriorZone:
    def test_normal_derivation(self) -> None:
        # Vehicle 100..300 x, 50..250 y; band 100..200; inset 5%.
        zone = interior_zone((100, 50, 300, 250), (100, 200), 0.05)
        assert zone.x1 == pytest.approx(110)  # 100 + 200*0.05
        assert zone.x2 == pytest.approx(290)
        assert zone.y1 == pytest.approx(105)  # 100 + 100*0.05
        assert zone.y2 == pytest.approx(195)
        assert not zone.is_degenerate()

    def test_band_order_is_normalized(self) -> None:
        a = interior_zone((100, 50, 300, 250), (200, 100), 0.0)
        b = interior_zone((100, 50, 300, 250), (100, 200), 0.0)
        assert a == b

    def test_vehicle_not_reaching_band_is_degenerate(self) -> None:
        zone = interior_zone((100, 300, 300, 400), (100, 200), 0.05)
        assert zone.is_degenerate()
        assert not zone.contains((150, 150))

    def test_zero_inset_keeps_band_intersection(self) -> None:
        zone = interior_zone((100, 50, 300, 250), (100, 200), 0.0)
        assert (zone.x1, zone.y1, zone.x2, zone.y2) == (100, 100, 300, 200)

    def test_box_contains_and_area(self) -> None:
        box = Box(0, 0, 10, 10)
        assert box.contains((0, 0)) and box.contains((10, 10)) and box.contains((5, 5))
        assert not box.contains((10.1, 5))
        assert box.area == 100.0
        assert Box(5, 5, 5, 9).is_degenerate()
        assert Box(5, 5, 9, 5).is_degenerate()
        assert Box(5, 5, 4, 9).area == 0.0


class TestPolygonArea:
    """`polygon_area` gates the calibration API (FS-103).

    It is the check that refuses a zone too small to contain a sack, so a wrong
    answer here re-opens the silent-zero-count failure it exists to prevent: a
    camera that accepts its calibration, reports healthy, and counts nothing.
    """

    def test_a_square_measures_its_side_squared(self) -> None:
        assert polygon_area([(0, 0), (10, 0), (10, 10), (0, 10)]) == pytest.approx(100.0)

    def test_a_triangle_measures_half_the_bounding_box(self) -> None:
        assert polygon_area([(0, 0), (10, 0), (0, 10)]) == pytest.approx(50.0)

    def test_winding_direction_does_not_change_the_area(self) -> None:
        """The editor's points arrive in whichever order the operator clicked.

        Without the absolute value a clockwise polygon measures NEGATIVE, sails
        under any minimum-area check, and the camera is calibrated blind.
        """
        clockwise = [(0, 0), (0, 10), (10, 10), (10, 0)]
        anticlockwise = list(reversed(clockwise))
        assert polygon_area(clockwise) == pytest.approx(polygon_area(anticlockwise))
        assert polygon_area(clockwise) > 0

    def test_fewer_than_three_points_has_no_area(self) -> None:
        # A half-drawn polygon must measure zero so the caller refuses it, rather
        # than raising from an index the loop never reaches.
        assert polygon_area([]) == 0.0
        assert polygon_area([(1, 1)]) == 0.0
        assert polygon_area([(0, 0), (10, 10)]) == 0.0

    def test_a_collinear_polygon_has_no_area(self) -> None:
        """Three points on a line pass the vertex count and enclose nothing."""
        assert polygon_area([(0, 0), (5, 5), (10, 10)]) == pytest.approx(0.0)

    def test_a_concave_polygon_is_measured_correctly(self) -> None:
        """An L-shaped bay is a normal thing to draw, and the shoelace formula
        handles it — a bounding-box approximation would not."""
        l_shape = [(0, 0), (10, 0), (10, 4), (4, 4), (4, 10), (0, 10)]
        assert polygon_area(l_shape) == pytest.approx(10 * 4 + 4 * 6)

    def test_the_normalised_editor_output_scales_to_a_usable_zone(self) -> None:
        """The units contract, end to end: what the editor draws must be big enough.

        0.8 x 0.7 of a 1080p frame is ~1.16 Mpx — comfortably past the API's
        10 000 px² floor, which is what makes a normal calibration acceptable.
        """
        drawn = [(0.1, 0.2), (0.9, 0.2), (0.9, 0.9), (0.1, 0.9)]
        pixels = [(x * 1920, y * 1080) for x, y in drawn]
        assert polygon_area(pixels) == pytest.approx(0.8 * 1920 * 0.7 * 1080)
