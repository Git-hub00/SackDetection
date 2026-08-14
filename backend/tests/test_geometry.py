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
