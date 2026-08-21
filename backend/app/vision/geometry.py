"""Zone geometry (FS-306, TDD §7 step 5).

Pure functions over pixel coordinates. Conventions:
- A bbox is (x1, y1, x2, y2) with x1 < x2, y1 < y2, origin top-left.
- Loading-zone membership uses the bbox BOTTOM-CENTER (where the object
  meets the ground plane); vehicle-interior membership uses the CENTER.
- The interior zone of a vehicle = vehicle bbox ∩ the camera's calibrated
  bed band (horizontal y-range), inset by ``bed_inset`` of the bbox size.
"""

from __future__ import annotations

from dataclasses import dataclass

Point = tuple[float, float]
BBox = tuple[float, float, float, float]


@dataclass(frozen=True)
class Box:
    x1: float
    y1: float
    x2: float
    y2: float

    def contains(self, point: Point) -> bool:
        x, y = point
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)

    def is_degenerate(self) -> bool:
        return self.x2 <= self.x1 or self.y2 <= self.y1


def center(bbox: BBox) -> Point:
    x1, y1, x2, y2 = bbox
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


def bottom_center(bbox: BBox) -> Point:
    x1, _, x2, y2 = bbox
    return ((x1 + x2) / 2.0, y2)


def iou(a: BBox, b: BBox) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    # inter > 0 here, and both boxes obey x1<x2/y1<y2, so union > 0 always.
    return inter / (area_a + area_b - inter)


def overlap_area(a: BBox, b: Box) -> float:
    """Intersection area between a bbox and a Box (FS-307 tie-break metric)."""
    ax1, ay1, ax2, ay2 = a
    ix1, iy1 = max(ax1, b.x1), max(ay1, b.y1)
    ix2, iy2 = min(ax2, b.x2), min(ay2, b.y2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    return (ix2 - ix1) * (iy2 - iy1)


def point_in_polygon(point: Point, polygon: list[Point]) -> bool:
    """Ray-casting test; points exactly on an edge count as inside.

    A polygon with fewer than 3 vertices contains nothing.
    """
    if len(polygon) < 3:
        return False
    x, y = point
    inside = False
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        # On-edge check (inclusive): collinear and within the segment span.
        cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if (
            abs(cross) < 1e-9
            and min(x1, x2) - 1e-9 <= x <= max(x1, x2) + 1e-9
            and min(y1, y2) - 1e-9 <= y <= max(y1, y2) + 1e-9
        ):
            return True
        if (y1 > y) != (y2 > y):
            x_cross = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_cross:
                inside = not inside
    return inside


def interior_zone(vehicle_bbox: BBox, bed_band: tuple[float, float], bed_inset: float) -> Box:
    """FS-306: interior zone = vehicle bbox ∩ bed band, inset by ``bed_inset``.

    The inset shrinks the zone by ``bed_inset`` × bbox width horizontally and
    ``bed_inset`` × band height vertically, so edge-resting sacks (BR-04)
    don't register as inside. The result may be degenerate when the vehicle
    doesn't reach the band — callers must check ``is_degenerate()``.
    """
    x1, y1, x2, y2 = vehicle_bbox
    band_y1, band_y2 = min(bed_band), max(bed_band)
    zx1, zx2 = x1, x2
    zy1, zy2 = max(y1, band_y1), min(y2, band_y2)
    dx = (x2 - x1) * bed_inset
    dy = max(0.0, zy2 - zy1) * bed_inset
    return Box(zx1 + dx, zy1 + dy, zx2 - dx, zy2 - dy)


def width_fraction(bbox: BBox, zone: Box) -> float:
    """How much of ``zone``'s width this box spans. 0.0 when the zone is unusable.

    One sack is a bounded fraction of a truck bed, and a bed the operator traced is the
    one thing about the truck somebody measured. A box that spans most of it is the load,
    or the tarpaulin over it, or the bed itself.

    A ratio rather than a pixel bound, because pixels are a property of the encoder and
    this is a property of the truck. Measured across the owner's two cameras, whose
    frames are 352x288 and 478x268 and whose sacks occupy very different pixel areas:

        clip 1, the nine boxes that counted       0.23 - 0.36 of the bed width
        clip 2, the boxes that counted correctly  0.47 - 0.65
        clip 2, the standing pile                 0.85 - 1.00
        clip 2, widest tracked box in the bed     1.043

    Each of those is the fraction on the frame the count was COMMITTED on, except the
    last, which is a maximum over every frame. The two are different populations and
    `FsmParams.max_sack_bed_width_frac` says why conflating them would misstate the
    margin.

    **The geometric argument does not survive these numbers, and the numbers win.** A
    50 kg woven sack is about 0.9 m against a bed 2.2-2.4 m wide, which says "under 40%"
    — and clip 2's real carries measure 0.47-0.65, because that camera sits close to the
    tailgate and a sack nearer the lens is wider in the picture than the same sack on the
    far side of the bed. So this is not a physical constant expressed as a ratio; it is a
    per-installation number with a measured spread, which is why the bound that uses it
    is config and why `FsmParams.max_sack_bed_width_frac` records how close the shipped
    value sits to losing a real count.

    Returns a fraction, not a verdict: the threshold is a config value and belongs to
    the caller, and a pure ratio is what a test can pin exactly.
    """
    width = zone.x2 - zone.x1
    if width <= 0.0:
        # A degenerate zone means "no measurement of the bed this frame", and a rule
        # that answered anyway would silently throw every detection away.
        return 0.0
    return max(0.0, bbox[2] - bbox[0]) / width


def polygon_area(polygon: list[Point]) -> float:
    """Shoelace area in px². Used to refuse a calibration too small to hold a sack."""
    if len(polygon) < 3:
        return 0.0
    total = 0.0
    for index, (x1, y1) in enumerate(polygon):
        x2, y2 = polygon[(index + 1) % len(polygon)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def bounding_box(polygon: list[Point]) -> Box:
    """The axis-aligned box enclosing a drawn polygon (FS-308).

    Used for the FS-103 fixed bed zone. The FSM tests membership against a `Box`, and
    widening it to polygons would change the module the 100% branch-coverage gate
    protects — for no accuracy gain here, because detections are already filtered
    against the loading-zone *polygon* (`Calibration.contains`) before they reach the
    tracker. Anything outside the drawn area is gone by this point, so the enclosing
    box and the polygon agree on everything that survives.

    A polygon with fewer than 3 points yields a degenerate box, which the FSM reads
    as "zone unobservable this frame" rather than as an empty bed.
    """
    if len(polygon) < 3:
        return Box(0.0, 0.0, 0.0, 0.0)
    xs = [x for x, _ in polygon]
    ys = [y for _, y in polygon]
    return Box(min(xs), min(ys), max(xs), max(ys))
