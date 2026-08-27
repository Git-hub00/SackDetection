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

#: Below this, a polygon's shoelace area is nothing — an outline whose corners lie on one line,
#: whose "area" is only the last bits of the arithmetic. It is not zero because it is not
#: computed as zero: `[(0.0,0.2), (0.5,0.7), (0.7,0.9)]` gives 2.8e-17, not 0.0, and a `<= 0`
#: guard let that through as a denominator and printed a ratio of 6.5e14. Anything a person can
#: see on a 100x100 canvas is many orders of magnitude above this, so it excludes nothing real.
AREA_THAT_IS_NO_AREA = 1e-9

#: Slack for "this point lies on that segment", applied to the span comparison in
#: `_on_segment`.
#:
#: This comment once said the collinearity test above was EXACT. `_turn` is a difference of two
#: products of floats: for genuinely collinear triples it is exactly 0 on the INTEGER grid
#: (measured: 100%), but on the 4-decimal grid `BedTracer` produces (`toFixed(4)`) a large
#: share land within ~1e-16 of 0 instead of on it. The exact fraction is not quoted because it
#: is sampling-dependent — different ways of drawing "a genuinely collinear 4-dp triple" gave
#: anything from an eighth to over half in review, and no single number is meaningful — but the
#: qualitative fact is stable and is the point: on canvas coordinates, exact-0 is common but far
#: from universal, so `d == 0` cannot be relied on to catch every true collinearity. The claim
#: was false; it survived because the tests use 1-decimal coordinates, where exact-0 is more
#: frequent still.
#:
#: So `d == 0` catches only the exactly-representable collinear cases, and everything a whisker
#: off — including most true collinearities at canvas precision — is judged NOT collinear and
#: falls through to the crossing branch, which needs a genuine sign change. A bare touch a
#: whisker off the line is therefore NOT reported as meeting itself. That is the conservative
#: direction, and it is what a fuzz confirms: over 300k 4-dp polygons against exact-`Fraction`
#: ground truth, zero were wrongly REFUSED. Some ARE wrongly accepted — a couple of hundred in
#: that run — but every one is a bare touch, a vertex landing on a non-adjacent edge, and a bare
#: touch does not cancel the shoelace: its measured area equals its true area, so the coverage
#: figure the caller reads is still right. The escapes that WOULD matter — a genuine crossing,
#: whose lobes cancel the shoelace — are the ones that need corners within ~1e-9 of a line to
#: slip past `d == 0`, and `toFixed(4)` cannot produce those. So the guard misses only the
#: harmless case, which is why zero shapes are wrongly refused and the fuzz finds no crossing
#: among the escapes. `_TOUCHING` is the slack on the span comparison in `_on_segment`, not on
#: the `d == 0` test.
_TOUCHING = 1e-12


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


def polygon_meets_itself(polygon: list[Point]) -> bool:
    """Does this outline meet itself anywhere it should not — cross, touch, or double back to a
    corner it has already used?

    **Why this exists at all: `polygon_area` cannot be trusted on a shape that meets itself.**
    It is `abs(shoelace) / 2`, and the shoelace sum lets the lobes of such a polygon cancel — so
    a real, visible shape can report an area near zero, or half its true area. Every guard and
    every operator-facing percentage in the calibration path divides by or compares against that
    number, and one of them was measured printing **112%** of a watched area, and 2.5e15% at the
    limit. This is why: an area that is not the shape's area, used as a denominator.

    So a shape that meets itself is refused rather than measured, on both the write path and the
    screen. That is also the honest answer for the bed: `_derive_zones` counts against
    `bounding_box(fixed_bed_zone)`, so for such a bed the region the camera counts in is *not the
    shape the operator drew* — a rectangle they never asked for.

    **Three ways to meet itself, found one round at a time, which is why the rule is now the
    broad one rather than a list of cases.**

    1. A proper crossing — the obvious one, and the only one the first version caught.
    2. An outline that returns to a corner it has already used: two lobes pinched at one shared
       point, crossing nothing.
       `[(0.5,0.5),(0.05,0.05),(0.95,0.05),(0.5,0.5),(0.4,0.9),(0.6,0.9)]` reports a shoelace
       area of 0.1625 for a shape covering 0.2425, and the coverage figure computed from it came
       out at **1.246** — refusing an ordinary bed with "covers 100% of the watched area".
    3. An edge that runs into the *middle* of another edge, or lies along it — a T-touch rather
       than a corner-touch. `[(0.0,1.0),(0.6,0.8),(0.9,0.3),(0.4,0.8),(0.8,0.8),(0.3,1.0),
       (0.2,1.0)]` cancels to a shoelace area of 2.8e-17 and drove the ratio to **6.5e14**.

    Because the third was found after two rounds of enumerating cases, the test is no longer a
    list of cases: **any intersection at all between two non-adjacent edges** counts. Adjacent
    edges are exempt — they share a vertex by construction — and so is the closing/opening pair,
    for the same reason. That exemption is what still permits the two things operators really do
    produce: a corner clicked twice in a row (a zero-length edge from a shaky mouse) and three
    corners in a row on one line. Both leave the shoelace correct.

    O(n²) over edge pairs, which is nothing: a hand-traced polygon has a handful of corners and
    this runs once per write.
    """
    polygon = _without_repeated_corners(polygon)
    count = len(polygon)
    if count < 4:
        # A triangle's three edges all touch each other at shared corners and nowhere else, so
        # it cannot meet itself. (It CAN be degenerate — three corners on one line — but that is
        # a zero-area shape, which the callers reject by area, not here.)
        return False
    for first in range(count):
        a1, a2 = polygon[first], polygon[(first + 1) % count]
        for second in range(first + 1, count):
            if second == first + 1 or (first == 0 and second == count - 1):
                continue
            if _segments_meet(a1, a2, polygon[second], polygon[(second + 1) % count]):
                return True
    return False


def _without_repeated_corners(polygon: list[Point]) -> list[Point]:
    """The same outline with consecutive duplicate corners dropped, wrap-around included.

    **A corner clicked twice in a row must survive the check below, and without this it does
    not.** The zero-length edge it leaves sits BETWEEN two edges that genuinely share a point,
    so the adjacency exemption — which skips neighbours by index — no longer recognises them as
    neighbours, and an ordinary square drawn with one double-click is reported as meeting
    itself. Dropping the duplicate first restores the adjacency the shape really has.

    Only CONSECUTIVE repeats go. A corner reused later in the outline is the pinch this whole
    function exists to catch and must reach it intact.
    """
    if not polygon:
        return []
    kept = [polygon[0]]
    for point in polygon[1:]:
        if point != kept[-1]:
            kept.append(point)
    while len(kept) > 1 and kept[-1] == kept[0]:
        kept.pop()
    return kept


def _turn(a: Point, b: Point, c: Point) -> float:
    """Twice the signed area of the triangle abc — positive for a left turn."""
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: Point, b: Point, point: Point) -> bool:
    """Is ``point`` — already known to be collinear with a→b — within the segment's span?"""
    return (
        min(a[0], b[0]) - _TOUCHING <= point[0] <= max(a[0], b[0]) + _TOUCHING
        and min(a[1], b[1]) - _TOUCHING <= point[1] <= max(a[1], b[1]) + _TOUCHING
    )


def _segments_meet(a1: Point, a2: Point, b1: Point, b2: Point) -> bool:
    """Do the two CLOSED segments share any point at all — cross, touch at a point, or overlap?

    **Touching counts**, and that is a deliberate reversal. The first version tested for a
    *proper* crossing only, reasoning that a polygon which merely touches itself was drawn
    clumsily rather than wrongly and its area was still what the shoelace said. That reasoning
    was wrong twice over, and a fuzz across grid-aligned coordinates found the second case: an
    edge ending exactly on the middle of another edge cancels the shoelace just as thoroughly as
    a crossing, and produced a coverage ratio of 6.5e14.

    The clumsy-tracing cases the old reasoning wanted to protect are protected instead by the
    caller, which never asks about ADJACENT edges — so a repeated corner and three collinear
    corners still pass, because those only ever touch adjacent edges.
    """
    d1, d2 = _turn(b1, b2, a1), _turn(b1, b2, a2)
    d3, d4 = _turn(a1, a2, b1), _turn(a1, a2, b2)
    if (
        ((d1 > 0) != (d2 > 0))
        and ((d3 > 0) != (d4 > 0))
        and d1 != 0
        and d2 != 0
        and d3 != 0
        and d4 != 0
    ):
        return True
    # Collinear or endpoint-touching: an endpoint of one lying on the other.
    return (
        (d1 == 0 and _on_segment(b1, b2, a1))
        or (d2 == 0 and _on_segment(b1, b2, a2))
        or (d3 == 0 and _on_segment(a1, a2, b1))
        or (d4 == 0 and _on_segment(a1, a2, b2))
    )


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
