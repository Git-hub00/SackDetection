"""Turning a stored camera calibration into a pipeline `Calibration` (FS-103, FS-308).

One function, used by both the live camera worker and the upload worker. FS-804
requires an uploaded file to be analysed by the *identical* pipeline the live
cameras use, and the counting region is part of that pipeline: a camera whose bed
is traced by hand counts one way and the same camera's recording counted another
way is exactly the disagreement an operator uploads a file to settle.

The stored shape is normalised 0–1 (`camera.calibration["current"]`); a
`Calibration` is in pixels. Everything here is that conversion and its defaults.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from app.vision.geometry import (
    AREA_THAT_IS_NO_AREA,
    Box,
    bounding_box,
    polygon_area,
    polygon_meets_itself,
)

if TYPE_CHECKING:  # pragma: no cover - import cycle at runtime, types only
    from app.vision.pipeline import Calibration

#: Used when no zone was drawn: monitor the whole frame, with a band wide enough to
#: cover any bed. Less accurate than a drawn zone and it still counts, which is the
#: right trade — the Settings screen says "not calibrated" so the operator can fix
#: it, whereas a narrow guessed band would report a confident zero.
DEFAULT_BED_BAND = (0.35, 0.95)


#: Fewer points than this is not a polygon. Matched to the API's `MIN_ZONE_POINTS`, which
#: refuses one, so the two cannot disagree about what counts as a traced shape.
MIN_ZONE_POINTS = 3


#: How much of the WATCHED area a traced bed may cover before it stops distinguishing
#: anything (SAC-80).
#:
#: **The defect this exists for is a filled-in field, not an empty one.** The pilot camera
#: holds `fixed_bed_zone = [[0.02,0.02],[0.98,0.02],[0.98,0.98],[0.02,0.98]]` and a
#: `loading_zone` that is byte-identical — somebody stored the whole picture to get past the
#: form. That is worse than leaving the bed blank, because every downstream check reads the
#: SHAPE and each one is individually satisfied:
#:
#:   * `NO_TRUCK_BED` cannot fire — a bed *is* traced.
#:   * `TRUCK_BED_NOT_WATCHED` cannot fire — the bed and the watched part are one shape, so
#:     they cannot disagree.
#:   * `TRUCK_SEEN_PART_OF_THE_TIME` cannot fire — a fixed bed exists on every frame.
#:   * and any zone of three or more points marks the camera bed-pointed, so the loading
#:     point reports `auto_sessions_possible: false` with no reason given.
#:
#: So a zero on that camera is a SILENT zero — the exact failure the four-state diagnosis was
#: built to remove, absent precisely because a field was filled in.
#:
#: **0.95, and the number is the whole difficulty.** `ops/first-camera.md` §5 tells operators
#: to trace the bed GENEROUSLY — *"more generously than feels necessary"* — so a real bed can
#: legitimately be most of the watched area, and a threshold that feels safe fires on the beds
#: the runbook asks for. This project has already shipped one guard calibrated against a single
#: hand-picked example, which then declined ~38% of ordinary loads (SAC-118); the way not to
#: repeat that is to set the bar against the documentation operators actually follow.
#:
#: Measured, with the function below, using the runbook's own worked example verbatim. Rows
#: 1-2 and 4-5 use the pilot camera's stored watched area, `W = [(.02,.02), (.98,.02),
#: (.98,.98), (.02,.98)]`; "inset by d" means `W` pulled in by d of the FRAME on every side:
#:
#:     bed == W — the placeholder on the pilot camera                1.000
#:     W inset by 0.01  [(.03,.03), (.97,.03), (.97,.97), (.03,.97)] 0.959
#:     `ops/first-camera.md` §5's OWN example, copied exactly        0.876
#:     W inset by 0.05  [(.07,.07), (.93,.07), (.93,.93), (.07,.93)] 0.803
#:     a tight bed round the truck [(.3,.4), (.6,.4), (.6,.7), (.3,.7)]  0.098
#:     a rectangle bed over a trapezoid watched part                 1.000
#:     a bed sitting in an L-shaped watched part's notch             0.000
#:
#: **Every row names the polygon that produces it, and that is a correction rather than a
#: courtesy.** An earlier version of this table gave 0.079 for the tight bed and named no
#: shape, and 0.079 is not reproducible from any tight bed; two other rows said "1% inside"
#: and "5% inside", which reproduce only if read as an inset in frame units and not as a
#: share of the area — 1% of the area would be an inset of 0.005. A table of thresholds whose
#: rows cannot be recomputed is the same defect as a screen whose number cannot be: a true
#: figure under a rule that does not produce it. The last two rows are the shapes that caught
#: earlier versions of the measurement and are kept as the reason it is what it is.
#:
#: The trapezoid is a placeholder that a bounding-box containment test waved through, and the
#: L-shape is two shapes with no pixels in common that the same test reported at **122%**.
#: `TestWhatTheCoverageFigureActuallyMeasures` holds both as fixtures.
#:
#: A first attempt used 0.9. That left **0.024** of margin above §5's own example — an operator
#: tracing slightly more generously than the polygons the documentation hands out would have
#: been refused by a guard whose own justification cites them. 0.95 leaves 0.074, three times
#: as much, and still catches the placeholder, the 1%-inset case and the trapezoid.
#:
BED_COVERS_WATCHED_AREA_RATIO = 0.95

#: SAC-143. The watched area of a camera with NO watched part drawn, in normalised
#: coordinates. `Calibration.contains` is `if not self.loading_zone: return True` —
#: *"uncalibrated camera monitors the whole frame"* (`app/vision/pipeline.py`) — so an empty
#: `loading_zone` is not an absent watched part, it is the unit square, and it is the region
#: every sack on such a camera is tested against.
#:
#: **Normalised only.** It is the unit square, so handing it to a function alongside PIXEL
#: shapes would measure a bed against one square pixel. Both call sites — `set_calibration`
#: and `Calibration.bed_covers_watched_share`'s drawn branch — are the two that carry
#: normalised fractions; that function's pixel fallback is left alone for exactly this reason.
WHOLE_FRAME_WATCHED: tuple[tuple[float, float], ...] = (
    (0.0, 0.0),
    (1.0, 0.0),
    (1.0, 1.0),
    (0.0, 1.0),
)


def watched_area_or_whole_frame(
    watched: Sequence[tuple[float, float]] | None,
) -> Sequence[tuple[float, float]]:
    """The region a camera really watches, given the polygon that was drawn (SAC-143).

    An empty `loading_zone` is legal on `CalibrationIn` — no `min_length` — and it means
    *watch the whole frame*. `bed_covers_the_watched_area` answers `None` for it, being fewer
    than `MIN_ZONE_POINTS` points, and `None` short-circuits both the write guard's
    `covers is not None and covers >= …` and `RegionReport.the_bed_covers_the_watched_part`.
    So a bed traced over the whole picture was accepted with a **200** and then counted in
    silence, which is the state SAC-80's guard exists to stop, one shape over.

    **Measured this session, through the real endpoint on a migrated Postgres**, before this
    function existed: `PUT /api/cameras/1/calibration` with `loading_zone: []` and
    `fixed_bed_zone: [[0.02,0.02],[0.98,0.02],[0.98,0.98],[0.02,0.98]]` — the pilot VM's exact
    rectangle — answered `200`, stored that rectangle verbatim, and left the loading point at
    `auto_sessions_possible: false`.

    **It substitutes a shape; it does not move the threshold**, and that is the whole of the
    safety argument. `BED_COVERS_WATCHED_AREA_RATIO` is 0.95 before and after, so every bed
    measured against a DRAWN watched part answers exactly what it answered before — which is
    what keeps `ops/first-camera.md` §5's own generously-traced example at 0.876 and accepted.
    Measured against the whole frame with the same 0.95, using `bed_covers_the_watched_area`:

        the whole frame drawn as a bed, [[0,0],[1,0],[1,1],[0,1]]     1.000  refused
        1% inset  [[.01,.01],[.99,.01],[.99,.99],[.01,.99]]           0.960  refused
        the pilot VM's rectangle, 2% inset                            0.922  ACCEPTED
        the runbook §5 example bed, on a whole-frame camera           0.528  accepted
        a generous 5% inset [[.05,.05],[.95,.05],[.95,.95],[.05,.95]] 0.810  accepted
        `A_BED`, a real traced bed                                    0.210  accepted
        a tight bed round the truck [[.3,.4],[.6,.4],[.6,.7],[.3,.7]] 0.090  accepted

    **The third row is a residual and is written down rather than rounded off.** The pilot
    VM's own rectangle covers 0.922 of the frame, below 0.95, so this change does not refuse
    it. Catching it needs a threshold at or under 0.922, and the generous bed two rows down
    sits at 0.810 — 0.11 of margin, against the 0.074 the shipped 0.95 leaves above §5's
    drawn-watched example. Whether that is enough margin is a measurement nobody has taken
    against real whole-frame cameras, and moving a counting-adjacent threshold on an untaken
    measurement is how SAC-118 came to decline ~38% of ordinary loads.
    `test_the_pilot_rectangle_on_a_whole_frame_camera_is_still_accepted` holds that row with
    its number, so the residual fails a test rather than being remembered.
    """
    if watched and len(watched) >= MIN_ZONE_POINTS:
        return watched
    return WHOLE_FRAME_WATCHED


def bed_covers_the_watched_area(
    bed: Sequence[tuple[float, float]] | None, watched: Sequence[tuple[float, float]] | None
) -> float | None:
    """What share of the watched area the bed's counting box covers, or ``None`` if unanswerable.

    ``None`` rather than 0.0 for "no bed" or "no watched area": a camera with no bed is
    `NO_TRUCK_BED`, which is a different state with its own sentence, and returning a number
    here would let a caller treat an absent bed as a small one.

    **It measures the INTERSECTION, and against the bed's bounding BOX.** Both halves of that
    were arrived at by getting it wrong twice, and both are the difference between a sentence
    that is true and one that is merely plausible:

    * *Intersection, not a ratio of two areas.* A plain ``area(bed) / area(watched)`` says
      nothing about where the shapes are. A bed on the left of the picture and a watched part
      on the right — equal areas, no shared pixels — measured 1.0, so the endpoint refused the
      write claiming the bed *"covers 100% of the watched area"* about a bed that is entirely
      elsewhere. A bounding-box containment precondition was tried next and leaked both ways:
      it started ACCEPTING a trapezoid watched part with a rectangle bed over 98% of it, and it
      still answered **122%** for an L-shaped watched part with the bed in the notch and no
      shared pixels at all. Clipping answers both and needs no precondition and no float slack.
    * *And it is still not enough on its own.* Three further rounds each found the SAME
      arithmetic through a different shape, because `polygon_area` is ``abs(shoelace) / 2`` and
      a watched part that MEETS ITSELF lets its own lobes cancel, shrinking the denominator
      while the clipped numerator stays put:

          a proper crossing                                    **112%**, and 2.5e15% at the limit
          two lobes pinched at one shared corner               **124.6%**
          an edge ending on the middle of another edge       **6.5e16%**

      Those are PERCENTAGES — what the endpoint printed, `covers * 100` — not the ratios.
      The ratios are 1.12, 1.246 and 6.5e14, and the two units were mixed inside this very
      table for a round: the small rows were percentages and the big one was its own ratio
      with a `%` appended, which is a hundred-fold error sitting in the explanation of a
      hundred-fold error. Ratios anywhere below, percentages only here.

      The last of those also needed the denominator's *floor* raised: three corners on one line
      — `[(0.0,0.2), (0.5,0.7), (0.7,0.9)]` — give a shoelace area of 2.8e-17, which is not
      `<= 0` and made a perfectly good denominator.

      *"A share of an area cannot exceed 1" was asserted in four consecutive versions of this
      file and was false in all four.* It is not asserted a fifth time. What is claimed here is
      only what a test checks: a watched part that meets itself anywhere — crossing, touching,
      or reusing a corner — is refused rather than measured; an outline with no area is refused;
      and `test_the_ratio_underneath_the_clamp_stays_within_the_bound` asserts the ratio BEFORE
      the clamp, over a fuzz that reproduces all three shapes above. Even then the bound holds
      only to within float rounding — one pair in 4,286 measures 1.0000000000000004 — which is
      why the final `min` is still there.
    * *The bed's BOX, not its polygon.* `CameraPipeline._derive_zones` counts against
      `bounding_box(fixed_bed_zone)` — the FSM tests membership against a `Box`. So the box is
      the bed as far as counting is concerned, and measuring the polygon would describe a
      region the product does not use. It is also what makes this honest about a bed whose
      corners enclose no area: a self-intersecting "bowtie" has zero polygon area and a box
      covering most of the frame, and the camera counts against that box.

    **There are THREE call sites, and the unit contract holds at two of them.** This sentence
    said "both callers pass normalised polygons" for a round, which was a count as well as a
    claim, and both halves were wrong:

        `set_calibration`, from the request body                       normalised
        `bed_covers_watched_share`, via `drawn_*`                      normalised
        `bed_covers_watched_share`, via `loading_zone` / `fixed_bed_zone`   PIXELS

    The third is the one the sentence is least true about, and it is the reason the
    sites are spelled out rather than counted. A `Calibration` assembled by hand carries only
    the pixel fields, so the fallback hands PIXELS to a function documented as taking
    fractions — and by the paragraph below, pixels can give a DIFFERENT answer for the same
    shape. It is not a defect an operator can reach: every `Calibration` the product builds is
    built by `from_normalised`, which always assigns `drawn_loading_zone` a list — either via
    `calibration_from_stored` (the pipeline path) or by `set_calibration` calling it directly
    (the write path). Both fill the drawn fields, so `if self.drawn_loading_zone is not None`
    is always true in production and the fallback is reached only by a hand-built
    `Calibration`, which in practice means a test
    double. It is written down because a reader who counts the call sites and finds two would
    conclude the unit contract holds everywhere, and it does not.

    This paragraph used to say the pipeline passed PIXELS, and that a ratio of two areas being
    scale-free meant both gave the same answer for the same shapes. The ratio is scale-free. The
    two guards above the division are not: one compares an absolute area against a constant and
    the other is float arithmetic on the coordinates it is handed. One stored shape answered
    0.230 normalised, `None` at 1920x1080 and 0.230 again at 1280x720 — so the screen showed a
    green pill while the load carried "not a shape that can be measured", and whether it did
    depended on the camera's frame size. `Calibration.drawn_loading_zone` records it in full.

    The sentence survived the commit that disproved it, one round, sitting on the very function
    it was wrong about — so a reader who trusted it would have handed this pixels again.
    """
    if not bed or len(bed) < MIN_ZONE_POINTS:
        return None
    if not watched or len(watched) < MIN_ZONE_POINTS:
        return None
    watched_area = polygon_area(list(watched))
    if watched_area <= AREA_THAT_IS_NO_AREA:
        # Not `<= 0`. That version shipped for one round and let through an outline whose three
        # corners lie on one line: `[(0.0,0.2), (0.5,0.7), (0.7,0.9)]` has a shoelace area of
        # 2.8e-17 rather than 0.0, and dividing by it printed a coverage ratio of 6.5e14.
        return None
    if polygon_meets_itself(list(watched)):
        # The WATCHED part only, and the asymmetry is the point. It is the denominator, and
        # `polygon_area` is not its area when it meets itself — so there is no honest number
        # to return and `None` ("unanswerable") is the answer.
        #
        # The BED is a different case and was wrongly refused here for one round. It enters
        # this function only through `bounding_box`, which is min/max over the corners and
        # cannot care whether the outline crosses: a bowtie and the rectangle round it give
        # the identical box, which is also the identical region the pipeline counts in. So a
        # crossed bed has a perfectly measurable coverage — and refusing to measure it meant
        # `RegionReport.bed_covers_watched` came back None, case 7 could never fire, and a
        # camera whose bed meets itself produced loads with **no note at all**. That is the
        # silent count this whole ticket exists to remove, reintroduced by its own fix.
        #
        # Refusing such a bed on the WRITE path is still right and still happens
        # (`set_calibration`): counting inside a box nobody drew is a fault worth stopping.
        # Refusing to EXPLAIN one already stored is not.
        return None
    inside = _clip_to_box(list(watched), bounding_box(list(bed)))
    # Clamped, and the clamp is the LAST line rather than the only one.
    #
    # **Four versions of this file asserted that the ratio cannot exceed 1, and all four were
    # false** — 122%, 112%, 124.6% and 6.5e16% each reached an operator through a sentence
    # claiming a bed covered "100% of the watched area". The claim is not made a fifth time.
    #
    # What is measured instead: over 4,286 answerable polygon pairs on grid-aligned
    # coordinates — nine grids, three seeds — exactly ONE came out above 1, by two ulps
    # (1.0000000000000004). That pair is a watched part lying wholly inside the bed's box,
    # where the numerator and the denominator are the same area reached along two different
    # paths. **That is what this clamp absorbs: float rounding, and nothing else.** The shapes
    # that produced the four percentages above are absorbed by the two guards, not here.
    #
    # `test_the_ratio_underneath_the_clamp_stays_within_the_bound` asserts the ratio BEFORE
    # this line, with a ten-ulp tolerance chosen to separate exactly those two cases — so a
    # guard weakened later fails a test rather than being silently rounded off to "100%".
    return min(1.0, polygon_area(inside) / watched_area)


def _clip_to_box(polygon: list[tuple[float, float]], box: Box) -> list[tuple[float, float]]:
    """The part of `polygon` inside the axis-aligned `box` — Sutherland–Hodgman.

    Correct for a NON-convex subject because the window is convex: where the result would be
    two separate pieces, the algorithm joins them along the window's edge and traverses that
    join in both directions, so the shoelace contributions cancel and the area is right. That
    is the property this needs — nothing here draws the clipped shape.
    """
    output = list(polygon)
    for axis, value, keep_greater in (
        (0, box.x1, True),
        (0, box.x2, False),
        (1, box.y1, True),
        (1, box.y2, False),
    ):
        if not output:
            return []
        current, output = output, []
        previous = current[-1]
        for point in current:
            point_in = point[axis] >= value if keep_greater else point[axis] <= value
            previous_in = previous[axis] >= value if keep_greater else previous[axis] <= value
            if point_in:
                if not previous_in:
                    output.append(_crossing(previous, point, axis, value))
                output.append(point)
            elif previous_in:
                output.append(_crossing(previous, point, axis, value))
            previous = point
    return output


def _crossing(
    start: tuple[float, float], end: tuple[float, float], axis: int, value: float
) -> tuple[float, float]:
    """Where the segment `start`→`end` crosses the line `axis = value`."""
    span = end[axis] - start[axis]
    along = 0.0 if span == 0 else (value - start[axis]) / span
    other = 1 - axis
    crossed = start[other] + (end[other] - start[other]) * along
    return (value, crossed) if axis == 0 else (crossed, value)


def calibration_from_stored(stored: dict[str, Any] | None, width: int, height: int) -> Calibration:
    """`camera.calibration` (or None) as a pixel-space `Calibration` for this frame."""
    from app.vision.pipeline import Calibration

    current = (stored or {}).get("current") or {}
    zone = [(float(x), float(y)) for x, y in current.get("loading_zone", [])]
    band = current.get("bed_band") or {}
    bed = current.get("fixed_bed_zone")
    # None on any calibration predating the line option; a dict switches the camera to
    # line-crossing counting. Passed straight through — from_normalised scales it.
    line = current.get("counting_line")
    return Calibration.from_normalised(
        zone,
        (
            float(band.get("y1", DEFAULT_BED_BAND[0])),
            float(band.get("y2", DEFAULT_BED_BAND[1])),
        ),
        width=width,
        height=height,
        # FS-103/OQ-18: when the operator drew the bed, counting happens against it
        # rather than against a detected vehicle. Dropping it here would silently
        # revert to FS-306 — and on a bed-mounted camera FS-306 counts zero, which
        # is exactly the fault this mode exists to fix.
        fixed_bed_zone=[(float(x), float(y)) for x, y in bed] if bed else None,
        counting_line=line,
    )
