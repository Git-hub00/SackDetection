/**
 * Draw the counting line on the camera's own picture.
 *
 * ~~"Trace the truck bed on the camera's own picture"~~ — **RETIRED 2026-09-06 (SAC-147).**
 * That was this file's one-line summary, and it named a screen this component has not
 * rendered since SAC-125 (`d69feb5`) put the counting line where bed tracing used to be.
 * Measured in the component body below: `traced` is built in exactly one place, as
 * `{ watched: WHOLE_FRAME, bed: [], band: stored?.band ?? DEFAULT_BAND, line }` — the band
 * reads from `stored` since SAC-156, because hard-coding the default here silently reset a
 * custom one on every save — and `line` is the only one
 * of the four an operator's clicks can reach — `addPoint` appends to `pts`, the line's two
 * ends, and to nothing else. The four buttons are *Draw the counting line* / *Redraw the
 * counting line*, *Flip the in/out direction*, *Undo the last point* and *Save the counting
 * line*; there is no watched-part control and no bed control here. The file keeps its name,
 * and the bed geometry below keeps its reason to exist, because stored calibrations and the
 * wire format still carry both zones — see **Two shapes** below.
 *
 * **This screen did not exist, and its absence is why a camera in the field has a truck bed
 * that is the whole picture.** `ops/first-camera.md` §5 said so in writing — *"the dashboard
 * has no bed-tracing screen. It is an API call"* — and then gave the operator a block of JSON
 * to POST. What actually happened is what always happens when a required field has no screen
 * behind it: somebody stored the whole picture as the bed to get past the form, and a
 * whole-frame bed silences every explanation the product has for a count of zero (SAC-80).
 *
 * ~~"So the point of this component is not convenience. A bed traced by eye on the real
 * picture is the only kind an operator can get right, and what the count is TAKEN AGAINST
 * depends entirely on it."~~ — **RETIRED 2026-09-06 (SAC-147).** True of the screen SAC-80
 * built, and of no screen since SAC-125: this component traces nothing by eye except the
 * counting line, and what the count is taken against on a camera it has calibrated is that
 * line — three stored points switch the camera to counting crossings, and `bed: []` goes
 * out with every save. The paragraph above is left standing as history, because the bed
 * that is the whole picture is still in the field.
 *
 * **What it does not mean.** "No bed traced" does NOT mean the camera counts nothing — not
 * any more. Before the provisional counting region existed it did: the shipped detector found
 * sacks on 1,770 of 1,775 frames of the mill footage and the load closed at **0**, because
 * the region could only come from a truck a sack-only model cannot see. That mode was added
 * precisely to end that, so such a camera now produces a total — taken against the WHOLE
 * PICTURE, which nobody measured; a different fault, not a fixed one.
 *
 * (Until SAC-121 the shipped load note for that state called the region "a wide strip of the
 * picture", which understated it — `_derive_zones` returns `Box(0, 0, frame_w, frame_h)` and
 * its own comment says "It is the WHOLE frame, not narrowed to the bed band", while the
 * docstring bullet above it said the opposite. Both were wording left over from the first
 * version of the mode, which WAS the frame narrowed to the bed band: PR #31, `36253ae`,
 * widened by PR #32, `5a6332b`, the same day. Both now say the whole picture.)
 *
 * **What this comment used to claim, and no longer can.** ~~"the sentences on THIS screen say
 * *the whole picture* instead"~~ — **RETIRED 2026-09-06 (SAC-142).** SAC-80 shipped
 * `Pick a shape to draw. The bed decides what the count is taken against; without one it is
 * taken against the whole picture instead.` here, and SAC-125 (`d69feb5`) removed it along
 * with the other explanatory sentences on this screen; the claim had therefore already gone
 * false before SAC-121 reached it, and nothing replaced the sentence.
 *
 * **What this screen says today**, measured 2026-09-06 — every string it can render, and
 * there are no others: the picture's alt text *"Live picture from <name>, to draw the counting
 * line on"*; with no picture, *"This camera is not sending a picture, so there is nothing to
 * draw the line on yet."*; four buttons, *"Draw the counting line"* / *"Redraw the counting
 * line"*, *"Flip the in/out direction"*, *"Undo the last point"* and *"Save the counting
 * line"* / *"Saving…"*; and one sentence under them, whichever of *"Click one end of the
 * line, where sacks cross into the truck."*, *"Click the other end of the line."*, *"Draw a
 * line at the point sacks are carried in. Every crossing of it is one sack."* or *"The arrow
 * points the way into the truck: a sack crossing toward it is counted, the other way is a
 * removal. Use Flip if the arrow points the wrong way."* applies; and a fault paragraph
 * (`{problem}` / `{error}` at the foot of the form), which this screen DOES reach. It is
 * called with `bed: []` and `watched: WHOLE_FRAME`, so every bed and watched-part branch of
 * `tracingProblem` falls through, but two line branches fire from ordinary use: *"Finish the
 * counting line — click its other end, then the truck side."* after one click, and *"The
 * counting line has both ends in the same place — draw it with two clearly separate ends."*
 * after two clicks in one spot. Both are pinned as reachable by `bed-tracer.test.tsx`. Not
 * one of the strings above contains
 * the words "the whole picture", and not one of them says what a count with no bed is taken
 * against. The two remaining occurrences in this file are not on this screen: `WHOLE_FRAME`'s
 * comment, which is prose, and `tracingProblem`'s bed-too-wide warning, which is a shipped
 * string but is unreachable from here — this screen calls `tracingProblem` with `bed: []`, and
 * `bedCoverage` returns `null` below `MIN_POINTS` corners, so the branch that would print it
 * cannot be taken. The load note is not a substitute either:
 * `Caveats.tsx` filters `TRUCK_BED_GUESSED` out of `countNotes`, and the other two lists
 * that read `sessions.notes` (`flaggedCountNotes`, `linePlacementNotes`) match on kinds that
 * do not include it, so the sentence reaches no screen at all — it is carried in the API
 * payload and quoted in `docs/TROUBLESHOOTING.md` §5(f). Recorded rather than fixed: putting
 * a sentence back onto a screen the owner had sentences taken off is a decision for its own
 * ticket, not for a rewording change.
 *
 * Every sentence here has to be true of that state, and the first draft of several of them
 * said "counts nothing" instead. And a camera whose detector CAN see a truck is in a third
 * state again — a region derived from a truck it has to find first, so on truckless footage it
 * counts nothing after all. No sentence here may promise a total OR promise a zero.
 *
 * **Two shapes in the wire format, and this screen traces neither.**
 *
 * ~~"Two shapes, and they are not interchangeable. ... **The truck bed** (`fixed_bed_zone`)
 * — where a sack has to end up to be counted. Traced INSIDE the watched part, and
 * generously: the runbook asks for a boundary drawn wider than feels necessary ... Neither is
 * a measured bed, which is the whole reason tracing one matters."~~
 * — **RETIRED 2026-09-06 (SAC-147).** As a description of what an operator does on this
 * screen it is false, and has been so since SAC-125: "traced INSIDE the watched part" names
 * no click this component accepts, and "the whole reason tracing one matters" names no
 * control it renders. The runbook it appealed to says as much itself — `ops/first-camera.md`
 * §5 was rewritten for the counting line on 7 September (SAC-149) and records that the
 * bed-tracing screen it USED to describe is the one SAC-125 replaced.
 *
 * What is still true is the wire format, and what this screen puts into it:
 *
 * * **The watched part** (`loading_zone`) — everything the camera should pay attention to;
 *   detections outside it are thrown away before anything else happens. This screen sends
 *   `WHOLE_FRAME` for it on every save, never a box anybody drew.
 * * **The truck bed** (`fixed_bed_zone`) — where a sack has to end up to be counted. This
 *   screen sends `bed: []`, which `CameraDetail.tsx` writes out as `fixed_bed_zone: null`
 *   (`traced.bed.length >= MIN_POINTS ? traced.bed : null`), so saving a counting line CLEARS
 *   a stored bed rather than narrowing it.
 *
 * The bed is still optional to the PIPELINE and still worth having there: without one the
 * region is derived from a detected vehicle, the shipped detector has no vehicle class, and
 * so in practice it falls back to the provisional whole-picture region above, which nobody
 * measured. That is a reason a bed matters to counting. It is not something this screen can
 * give you.
 *
 * So the bed geometry below is neither dead nor reached from here. Measured by grep over
 * `frontend/src/`: the only two files importing from this module are `CameraDetail.tsx`,
 * which takes `BedTracer`, `MIN_POINTS`, `LINE_POINTS`, `tracingFromCalibration` and `Traced`
 * — nothing else — and `bed-tracer.test.tsx`, which takes the rest. `tracingProblem` is
 * called in production only by this component, with `bed: []` and `watched: WHOLE_FRAME`, so
 * every bed and watched-part branch of it falls through exactly as the enumeration above
 * says; `bedCoverage` is reached only through `tracingProblem` and `tracingState`, and
 * `tracingState` has no caller outside `bed-tracer.test.tsx` (`docs/TROUBLESHOOTING.md` §7
 * says the same).
 *
 * **Normalised 0-1, never pixels.** The wire format is fractions of the frame, so a bed
 * traced once survives the camera changing resolution. Pixel coordinates through this
 * endpoint were a real defect: a zone ~1900× the frame that rejected every detection while
 * the camera showed a green dot.
 */

import { useState } from 'react'
import { type Camera } from '../api/client'
import { CameraPicture, NoPicture, isConnected } from './CameraPicture'
import { Btn } from './ui'

/** A point in the frame, as fractions. `[0,0]` top-left, `[1,1]` bottom-right. */
export type Point = [number, number]

/* ~~`export type Drawing = 'watched' | 'bed' | 'line' | null` — "Which shape a click adds
   to. Null means the operator is looking, not drawing."~~ — **REMOVED 2026-09-06 (SAC-147).**
   `grep -rn "Drawing\b" frontend/src/` returned that one declaration line and nothing else:
   no import, no annotation, no test, in production or in tests. (The same grep now returns
   this note, which is the only thing left carrying the word.) It typed a three-shape drawing
   mode this screen stopped having when SAC-125 replaced bed tracing with the counting line,
   and two of its three members named shapes that cannot be drawn here at all any more. What
   is left of the state it described is the boolean `armed` in the component body. */

export interface Traced {
  watched: Point[]
  bed: Point[]
  band: { y1: number; y2: number }
  //: An optional counting LINE: two ends then a point on the truck side, so a click order
  //: cannot silently flip the count direction. Its three clicks are [a, b, inside]. Absent or
  //: empty keeps the camera on bed counting; complete (three points) switches it to counting a
  //: sack as it crosses the line. Optional so calibrations and tests that predate it still fit.
  line?: Point[]
}

/** The three clicks that make a counting line: both ends, then the truck side. */
export const LINE_POINTS = 3

/** Fewer than this is not a polygon, and the API refuses it. Matched to the server's
 *  `MIN_ZONE_POINTS` so the screen can say so before a request is made. */
export const MIN_POINTS = 3

/**
 * Below this, a polygon's shoelace area is nothing. The server's `AREA_THAT_IS_NO_AREA`.
 *
 * Not `<= 0`, and two shapes are why. A bowtie, `[(.1,.1), (.9,.9), (.9,.1), (.1,.9)]`, and
 * three corners on one line, `[(0,.2), (.5,.7), (.7,.9)]`, BOTH measure 2.8e-17 rather than
 * zero — so an exact test misses the very shapes it is for, and the second was a perfectly
 * good denominator that drove a coverage figure to 6.5e14. In fractions of the frame a real
 * bed is at least a thousandth; a billionth is far below anything clickable and far above
 * float noise.
 */
export const AREA_THAT_IS_NO_AREA = 1e-9

/**
 * Twice the signed area of a polygon — the shoelace sum, unnormalised.
 *
 * Exported for the coverage check below rather than kept private, because the same
 * arithmetic decides whether the SERVER will refuse the shape, and a screen that computes
 * it differently would let an operator submit something it had told them was fine.
 */
export function polygonArea(points: Point[]): number {
  if (points.length < MIN_POINTS) return 0
  let sum = 0
  for (let i = 0; i < points.length; i += 1) {
    const [x1, y1] = points[i]
    const [x2, y2] = points[(i + 1) % points.length]
    sum += x1 * y2 - x2 * y1
  }
  return Math.abs(sum) / 2
}

/**
 * What share of the watched part the bed covers, or null when unanswerable.
 *
 * **The server's own SAC-80 guard, computed here so the operator learns before they save.**
 * The threshold is the server's `BED_COVERS_WATCHED_AREA_RATIO`; it is repeated rather than
 * served because this is a warning, and the consequence of the two drifting is a screen that
 * nags a shape the API accepts — never a shape the API refuses being saved silently. The
 * refusal is the server's and stays the server's.
 */
export const BED_COVERS_WATCHED_WARN = 0.95

/** Twice the signed area of the triangle abc — positive for a left turn. */
const turn = (a: Point, b: Point, c: Point): number =>
  (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

/**
 * Slack for "this point lies on that segment", applied to the span comparison in `onSegment`.
 * The server's `_TOUCHING`, and it is on the span test, NOT on `d === 0`.
 *
 * `turn` is a difference of two products of floats. It is exactly 0 for collinear triples on
 * the integer grid, but on the 4-decimal grid this component produces — see `toFixed(4)` in
 * `pointFor` — a large share land within ~1e-16 of 0 instead. The fraction is sampling-
 * dependent (review measured anything from an eighth to over half) so no number is quoted; the
 * stable fact is that exact-0 is common but not universal at canvas precision. So `d === 0`
 * catches only the exactly-representable collinear cases; anything a whisker off reads as not
 * collinear and needs a real sign change to count as a crossing. The effect is to refuse fewer
 * shapes rather than more — a bare touch a whisker off the line is not flagged — matching the
 * server, whose comment on `_TOUCHING` carries the same caveat.
 */
const TOUCHING = 1e-12

/** Is `p` — already known collinear with a→b — within that segment's span? */
const onSegment = (a: Point, b: Point, p: Point): boolean =>
  Math.min(a[0], b[0]) - TOUCHING <= p[0] &&
  p[0] <= Math.max(a[0], b[0]) + TOUCHING &&
  Math.min(a[1], b[1]) - TOUCHING <= p[1] &&
  p[1] <= Math.max(a[1], b[1]) + TOUCHING

/**
 * Do the two CLOSED segments share any point at all — cross, touch, or lie along each other?
 * The server's `_segments_meet`.
 *
 * Touching counts. An earlier version tested for a PROPER crossing only, on the reasoning that
 * a shape merely touching itself was drawn clumsily rather than wrongly; an edge that ends on
 * the middle of another edge cancels the shoelace exactly as a crossing does, and drove the
 * coverage figure to 6.5e14. Genuinely clumsy tracings are protected by the caller instead,
 * which never compares ADJACENT edges.
 */
function segmentsMeet(a1: Point, a2: Point, b1: Point, b2: Point): boolean {
  const d1 = turn(b1, b2, a1)
  const d2 = turn(b1, b2, a2)
  const d3 = turn(a1, a2, b1)
  const d4 = turn(a1, a2, b2)
  if (d1 > 0 !== d2 > 0 && d3 > 0 !== d4 > 0 && d1 !== 0 && d2 !== 0 && d3 !== 0 && d4 !== 0)
    return true
  return (
    (d1 === 0 && onSegment(b1, b2, a1)) ||
    (d2 === 0 && onSegment(b1, b2, a2)) ||
    (d3 === 0 && onSegment(a1, a2, b1)) ||
    (d4 === 0 && onSegment(a1, a2, b2))
  )
}

/**
 * Does this outline meet itself — cross, touch, or double back to a corner it already used?
 * The server's `polygon_meets_itself`, and a backend test compares the two implementations
 * shape by shape.
 *
 * Not a nicety: `polygonArea` is `|shoelace| / 2`, and such an outline lets its own lobes
 * cancel — so its reported area is not its area, and every percentage computed from it is
 * wrong. Four versions of the coverage figure each claimed a share of an area cannot exceed 1,
 * and each was measured printing over 100% out of a watched part that met itself: 112% from a
 * crossing, 124.6% from two lobes pinched at a shared corner, 6.5e16% from an edge ending on
 * the middle of another one.
 *
 * The rule is therefore the broad one rather than a list of the cases found so far: ANY
 * intersection between two NON-ADJACENT edges. Adjacent edges share a vertex by construction
 * and are skipped, which is what still allows a corner clicked twice in a row and three corners
 * in a row on one line — the two things a shaky hand really produces, both of which leave the
 * shoelace correct.
 */
export function polygonMeetsItself(points: Point[]): boolean {
  // Consecutive duplicates go first, wrap-around included — the server's
  // `_without_repeated_corners`. A corner clicked twice in a row leaves a zero-length edge
  // BETWEEN two edges that genuinely share a point, so the adjacency exemption below stops
  // recognising them as neighbours and an ordinary square drawn with one double-click is
  // reported as meeting itself. A corner reused LATER in the outline is the pinch this
  // function is for and survives untouched.
  const kept: Point[] = []
  for (const point of points)
    if (kept.length === 0 || point[0] !== kept[kept.length - 1][0] || point[1] !== kept[kept.length - 1][1])
      kept.push(point)
  while (kept.length > 1 && kept[kept.length - 1][0] === kept[0][0] && kept[kept.length - 1][1] === kept[0][1])
    kept.pop()
  points = kept
  const count = points.length
  if (count < 4) return false
  for (let first = 0; first < count; first += 1) {
    const a1 = points[first]
    const a2 = points[(first + 1) % count]
    for (let second = first + 1; second < count; second += 1) {
      if (second === first + 1 || (first === 0 && second === count - 1)) continue
      if (segmentsMeet(a1, a2, points[second], points[(second + 1) % count])) return true
    }
  }
  return false
}

/** The axis-aligned box round a shape — what the counting region actually IS (FS-308). */
export function boxOf(points: Point[]): { x1: number; y1: number; x2: number; y2: number } {
  return {
    x1: Math.min(...points.map(([x]) => x)),
    y1: Math.min(...points.map(([, y]) => y)),
    x2: Math.max(...points.map(([x]) => x)),
    y2: Math.max(...points.map(([, y]) => y)),
  }
}

/** The part of `polygon` inside `box` — Sutherland–Hodgman, mirroring `_clip_to_box`. */
function clipToBox(polygon: Point[], box: ReturnType<typeof boxOf>): Point[] {
  const crossing = (a: Point, b: Point, axis: 0 | 1, value: number): Point => {
    const span = b[axis] - a[axis]
    const along = span === 0 ? 0 : (value - a[axis]) / span
    const other = axis === 0 ? 1 : 0
    const crossed = a[other] + (b[other] - a[other]) * along
    return axis === 0 ? [value, crossed] : [crossed, value]
  }
  const edges: [0 | 1, number, boolean][] = [
    [0, box.x1, true],
    [0, box.x2, false],
    [1, box.y1, true],
    [1, box.y2, false],
  ]
  let output = [...polygon]
  for (const [axis, value, keepGreater] of edges) {
    if (output.length === 0) return []
    const current = output
    output = []
    let previous = current[current.length - 1]
    for (const point of current) {
      const pointIn = keepGreater ? point[axis] >= value : point[axis] <= value
      const previousIn = keepGreater ? previous[axis] >= value : previous[axis] <= value
      if (pointIn) {
        if (!previousIn) output.push(crossing(previous, point, axis, value))
        output.push(point)
      } else if (previousIn) {
        output.push(crossing(previous, point, axis, value))
      }
      previous = point
    }
  }
  return output
}

/**
 * What share of the watched part the bed's COUNTING BOX covers, or null when unanswerable.
 *
 * The server's `bed_covers_the_watched_area`, computed the same way so the screen and the API
 * cannot disagree about one camera. Two things it is not, each learned by getting it wrong:
 * it is not a plain ratio of two areas (which said 100% about a bed on the other side of the
 * picture), and it is not measured on the bed's outline but on the BOX around it — because
 * `CameraPipeline._derive_zones` counts against `bounding_box(fixed_bed_zone)`, so the box is
 * the bed as far as counting goes.
 */
export function bedCoverage(traced: Traced): number | null {
  if (traced.bed.length < MIN_POINTS || traced.watched.length < MIN_POINTS) return null
  const watched = polygonArea(traced.watched)
  // `AREA_THAT_IS_NO_AREA`, not `<= 0`: three corners on one line give a shoelace area of
  // 2.8e-17, which is a perfectly good denominator and printed a ratio of 6.5e14.
  if (watched <= AREA_THAT_IS_NO_AREA) return null
  // The WATCHED part only. It is the denominator, and `polygonArea` is not its area when it
  // meets itself. The BED is different: it reaches the sum only through `boxOf`, which is
  // min/max over the corners and does not care what the outline does between them — a bowtie
  // and the rectangle round it give the same box, which is the same region the pipeline counts
  // in. So such a bed HAS a measurable coverage. Refusing to measure it for one round meant a
  // camera with such a bed produced loads with no explanation at all, which is the silent
  // count this whole screen exists to remove. It is still refused on SAVE — see
  // `tracingProblem` — because counting inside a box nobody drew is worth stopping.
  if (polygonMeetsItself(traced.watched)) return null
  // Clamped as a last line, not as the guard. The two refusals above are what keep the figure
  // honest — the clamp absorbs float rounding only, measured at two ulps on one pair in 4,286.
  // See `calibration_store.py`, where a test asserts the ratio BEFORE the clamp, so a guard
  // weakened later fails rather than being rounded off to a confident "100%".
  return Math.min(1, polygonArea(clipToBox(traced.watched, boxOf(traced.bed))) / watched)
}

/**
 * What a camera's STORED calibration says about its two shapes. **Six states, not two.**
 *
 * The count is stated here and nowhere else, because `CameraDetail.tsx` was made to point at
 * this docstring rather than carry its own copy — and that fix landed in the same commit that
 * left this line saying five. A number delegated to a second place that is itself wrong is
 * the same defect with an extra hop.
 *
 * A pill or a list keyed on "are there at least three points" calls the pilot camera
 * calibrated: a bed traced over the whole watched area has four points and is exactly the
 * state SAC-80 is about. Saying "bed traced" there is the defect this project keeps
 * producing — a surface reporting a true fact under the wrong rule — and it would send an
 * operator looking anywhere but at the one field that is wrong. The same applies at the other
 * end: a bed of four points enclosing no area at all.
 *
 * **`covers-nothing` means the bed encloses no area — NOT that its counting box is flat.**
 * The distinction is the whole of round 5's first blocker: a box is flat only when the
 * corners are collinear AND level, so a bed drawn on a tilted line has an ordinary rectangle
 * for a box and was reported "bed traced", in green, on a shape the server answers with
 * "0 px²". The area does not care about the angle. (An outline enclosing no area BECAUSE it
 * meets itself never reaches that test — `meets-itself` is checked first and is the more
 * specific fault, since for such a bed the counting box is real and a sack can be inside it.)
 *
 * Every state but `none` and `traced` can only arrive from a calibration stored BEFORE the
 * server guards existed, or written straight to the API. The screen refuses to save any of
 * them and the server refuses to accept any of them, so they are reports on history rather
 * than states the product can newly enter.
 */
export type TracingState =
  | 'none'
  | 'watched-unusable'
  | 'meets-itself'
  | 'covers-nothing'
  | 'covers-everything'
  | 'traced'

export function tracingState(calibration: unknown): TracingState {
  const traced = tracingFromCalibration(calibration)
  // NO BED first, because that is what the server decides first too. Tested after the watched
  // part — as it was for one round — a camera with no bed AND an unusable watched part loses
  // the "no bed is stored… every total was measured against the entire frame" note, which is
  // this whole change's headline message, while `RegionReport` gives that same camera case 1
  // or `TRUCK_BED_GUESSED`. Two surfaces naming different faults about one camera is the
  // thing the pill and the sibling list exist to prevent.
  if (traced === null || traced.bed.length < MIN_POINTS) return 'none'
  // The WATCHED part next, before anything is measured about the bed. It was missing, and
  // its absence was the same defect as every other state here: a camera whose watched part
  // meets itself showed the green "bed traced" pill in the card head while the tracer an inch
  // below said "The watched part meets itself — … there is no one region it marks out." Two
  // claims about one camera, side by side, which is exactly what `TRACING_PILL`'s own comment
  // says the pill and the list exist to prevent.
  //
  // It comes first because it makes every measurement below it meaningless: the coverage
  // figure divides by this shape's area, and `bedCoverage` answers null for it — so
  // `covers-everything` cannot fire, and `traced` would be reported about a camera whose count
  // is taken inside an even-odd region nobody drew. `WATCHED_PART_UNUSABLE` is the server's
  // matching note.
  if (
    traced !== null &&
    traced.watched.length >= MIN_POINTS &&
    (polygonMeetsItself(traced.watched) || polygonArea(traced.watched) <= AREA_THAT_IS_NO_AREA)
  )
    return 'watched-unusable'
  // An outline that meets itself is tested FIRST, because it is the state whose measurement
  // cannot be trusted: `polygonArea` lets its lobes cancel, so every test below it would be
  // reading a number that is not the shape's area. It is also the state where the region the
  // camera counts in is not the shape on the screen.
  if (polygonMeetsItself(traced.bed)) return 'meets-itself'
  // `covers-nothing` is the other end of the same failure. It is keyed on the BED'S OWN AREA,
  // and getting that key wrong is a defect this line has now carried twice:
  //
  // * Keyed on the outline's area with no `meets-itself` test in front of it, it called a
  //   bowtie "covers nothing" — but a bowtie's shoelace area is zero while its BOX covers most
  //   of the picture, and the camera counts inside that box, so the sentence was false about a
  //   camera producing real numbers.
  // * Keyed on the counting BOX being flat, it only ever caught beds drawn on a HORIZONTAL or
  //   VERTICAL line. Tilt the line and the box is a perfectly good rectangle:
  //   `[[0.1,0.35],[0.5,0.6],[0.9,0.85]]` got the green "bed traced" pill and an enabled Save,
  //   on a shape the server answers with "the vehicle-bed area covers 0 px²". Same drawing,
  //   different verdict depending on whether the operator's hand was level.
  //
  // The area test is right now because `meets-itself` is tested ABOVE it: everything reaching
  // this line is a simple polygon, and a simple polygon of zero area has all its corners on one
  // line, whichever way that line runs. It also subsumes the flat box — all corners sharing a y
  // gives a shoelace of exactly zero — so there is one key here rather than two.
  if (polygonArea(traced.bed) <= AREA_THAT_IS_NO_AREA) return 'covers-nothing'
  const covers = bedCoverage(traced)
  if (covers !== null && covers >= BED_COVERS_WATCHED_WARN) return 'covers-everything'
  return 'traced'
}

/**
 * The stored `cameras.calibration` as a `Traced`, or null when nothing is stored.
 *
 * Here rather than on the page because two callers need it and they must not disagree: the
 * page unpacks it for the tracer, and the same unpack decides what every camera in the bay
 * is reported as in the list underneath. A second, slightly different unpack is how one of
 * those two ends up describing a camera the other calls fine.
 *
 * The band's fallback is the tracer's own starting band. It is a default being OFFERED for a
 * calibration that predates the field, not a claim about what is stored — nothing reads the
 * band out of this to report it.
 */
export function tracingFromCalibration(calibration: unknown): Traced | null {
  const current = ((calibration ?? {}) as Record<string, unknown>).current as
    | Record<string, unknown>
    | undefined
  const bed = (current?.fixed_bed_zone ?? null) as Point[] | null
  const watched = (current?.loading_zone ?? null) as Point[] | null
  const band = (current?.bed_band ?? null) as { y1: number; y2: number } | null
  // Stored as {a, b, inside}; unpacked to the [a, b, inside] click order the tracer draws in.
  // Absent on any calibration saved before the line option, which reads back as no line.
  const storedLine = (current?.counting_line ?? null) as
    | { a: Point; b: Point; inside: Point }
    | null
  const line = storedLine ? [storedLine.a, storedLine.b, storedLine.inside] : []
  if (!watched && !bed && line.length === 0) return null
  return { watched: watched ?? [], bed: bed ?? [], band: band ?? DEFAULT_BAND, line }
}

/**
 * Where the two band lines start on a camera that has never had one set.
 *
 * **The server's own `calibration_store.DEFAULT_BED_BAND`, and it has to be.** This screen has
 * no control for the band — the two lines are drawn, not dragged — so whatever is here is
 * silently SAVED for a camera that had no band before. It was 0.40–0.90 while the server's
 * documented default for an uncalibrated camera is 0.35–0.95, which meant tracing a watched
 * part on a fresh camera quietly narrowed its counting strip with nothing on any screen or in
 * the runbook saying so. Pinned to the server's value by
 * `test_per_camera_calibration.TestTheScreenAndTheServerAgreeOnTheThreshold`.
 */
export const DEFAULT_BAND = { y1: 0.35, y2: 0.95 }

/**
 * What is wrong with this tracing, in the operator's words — or null when nothing is.
 *
 * Exported and pure so the wording can be driven from fixed shapes in a test rather than
 * through a rendered screen and a mouse.
 */
export function tracingProblem(traced: Traced): string | null {
  if (traced.watched.length > 0 && traced.watched.length < MIN_POINTS)
    return `The watched part needs at least ${MIN_POINTS} corners — it has ${traced.watched.length}.`
  if (traced.bed.length > 0 && traced.bed.length < MIN_POINTS)
    return `The truck bed needs at least ${MIN_POINTS} corners — it has ${traced.bed.length}.`
  if (traced.watched.length < MIN_POINTS)
    return 'Trace the watched part first — the part of the picture this camera should look at.'
  // A shape with enough corners can still enclose nothing: the edges cross, or the corners lie
  // on one line. The server refuses both (its px² guards), and without this the screen offered
  // Save on a bed the pill in the card head was simultaneously calling "covers nothing".
  for (const [name, shape] of [
    ['watched part', traced.watched],
    ['truck bed', traced.bed],
  ] as [string, Point[]][]) {
    if (shape.length >= MIN_POINTS && polygonMeetsItself(shape))
      return (
        // Three causes, not two — see the server's matching refusal. The guard catches any
        // meeting between non-adjacent edges, including an edge running into the middle of
        // another one, which "crosses" and "reuses a corner" both fail to describe.
        `The ${name} meets itself — somewhere its outline crosses, touches or doubles ` +
        'back onto another part of itself, so there is no one region it marks out. ' +
        'Retrace it going round the shape once, without doubling back.'
      )
  }
  if (polygonArea(traced.watched) <= AREA_THAT_IS_NO_AREA)
    return (
      // No "or the shape crosses itself" any more. That clause became UNREACHABLE the moment
      // `polygonMeetsItself` moved above this line: every zero-area crossing is caught there
      // and answered with its own sentence. A message naming a cause that cannot be the cause
      // that fired is this project's own defect in its plainest form.
      // "encloses no area", not "all of them lie on one line" — the same correction the BED
      // branch below got, twelve lines away, in the commit that left this one alone. The floor
      // is an AREA: `[[0.1,0.5],[0.9,0.5],[0.5,0.5+2e-9]]` measures 8.0e-10 and reaches here
      // with a cross product of 1.6e-9, so its corners demonstrably do not lie on one line.
      'The watched part has corners but encloses no area at all — they sit on a line, or so ' +
      'close to one that nothing fits between them. Retrace it around what this camera ' +
      'should look at.'
    )
  // The bed's OWN area, not its box — see `tracingState`. The box version only caught a bed drawn
  // on a level line; tilted, the box is an ordinary rectangle and Save stayed enabled on a
  // shape the server refuses with "the vehicle-bed area covers 0 px²".
  if (traced.bed.length >= MIN_POINTS && polygonArea(traced.bed) <= AREA_THAT_IS_NO_AREA)
    return (
      // Two wordings have been wrong here, in opposite directions, and the second was this
      // commit's own. "The box around them is flat and no sack can be inside it" is false on
      // a TILTED line — measured at 1536x540 px on a 1920x1080 frame, an ordinary rectangle.
      // "There is no bed here for a sack to be in" is false for the same reason: a sack can
      // be in that rectangle, and that is the WORSE fault, because the count is then taken
      // inside a shape nobody drew. What is true of every shape reaching this line is that
      // the outline marks out no area and the rectangle is what counting would use.
      //
      // "sit on a line, or so close to one that nothing fits between them" rather than "lie
      // on one line": the floor is an area, so a sliver 1e-11 of the frame high with corners
      // that are NOT collinear reaches here too, and an absolute claim about collinearity
      // would be false about it.
      'The truck bed marks out no area — its corners sit on a line, or so close to one that ' +
      'nothing fits between them. Counting would happen inside the rectangle drawn round ' +
      'them, which is not a bed. Retrace it around the truck bed.'
    )
  if (traced.band.y2 <= traced.band.y1)
    // "under", not "below": this component renders on the camera page, whose own test
    // forbids the word "below" anywhere in its text — a guard against quality language like
    // "below floor". The sentence only appears on an inverted band, so the trip-wire would
    // have lain dormant if a stored band ever arrives the wrong way round.
    return 'The bed band is upside down: the lower line has to sit under the upper one.'
  // The counting line is optional, but a HALF-drawn one is not savable: two ends and a marked
  // side, or nothing. An incomplete line would post a malformed calibration, so Save waits.
  const line = traced.line ?? []
  if (line.length > 0 && line.length < LINE_POINTS)
    return line.length === 1
      ? 'Finish the counting line — click its other end, then the truck side.'
      : 'Finish the counting line — click the truck side of the line.'
  if (line.length >= LINE_POINTS && line[0][0] === line[1][0] && line[0][1] === line[1][1])
    // Mirrors the server's degenerate-line refusal: two ends in one place have no side to
    // cross. Kept to exact coincidence so the screen refuses only what the server refuses.
    return 'The counting line has both ends in the same place — draw it with two clearly separate ends.'
  const covers = bedCoverage(traced)
  if (covers !== null && covers >= BED_COVERS_WATCHED_WARN)
    return (
      // "barely narrows anything down", not "nothing can be told apart from anything". At a
      // measured 95% a twentieth of the watched part IS outside the bed, so the absolute claim
      // is false at the very boundary the message fires on — the nearly-true label this screen
      // exists to stop. Every clause below is true at 95% and at 100%.
      `The box counting happens inside covers ${Math.round(covers * 100)}% of the watched ` +
      'part, so it barely narrows anything down: a sack seen almost anywhere this camera ' +
      'watches is inside that box, and there is next to nothing between it and the watched ' +
      'part to explain a count of zero. Trace the bed around the truck bed itself — ' +
      'generously is fine, the whole picture is not. A bed that is not a rectangle has a ' +
      'bigger box than outline, and it is the box that counts.'
    )
  return null
}

/** The `d` of an SVG path through the points, closed. Empty for too few to draw. */
export function pathFor(points: Point[]): string {
  if (points.length === 0) return ''
  const move = points.map(([x, y], i) => `${i === 0 ? 'M' : 'L'} ${x * 100} ${y * 100}`).join(' ')
  return points.length >= MIN_POINTS ? `${move} Z` : move
}

/**
 * The watched part is no longer traced by hand: a line-counting camera watches the WHOLE
 * picture, and asking an operator to draw a box they can only get wrong is a step this
 * screen dropped. Saved on every write so the pipeline still gets a loading zone, and it is
 * the whole frame — every detection reaches the tracker, the counting line does the rest.
 */
export const WHOLE_FRAME: Point[] = [
  [0, 0],
  [1, 0],
  [1, 1],
  [0, 1],
]

//: How far off the line the stored "in" point sits. Only its SIDE matters to the server, so
//: this need only be far enough off the line to have an unambiguous sign.
const IN_OFFSET = 0.08

/** The point stored as the line's "in" side, from its two ends and which way is the truck.
 *  `inSide` +1 is the left-hand normal of a→b; the server reads only this point's side. */
export function insidePointFor(a: Point, b: Point, inSide: 1 | -1): Point {
  const mx = (a[0] + b[0]) / 2
  const my = (a[1] + b[1]) / 2
  const len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1
  const nx = (-(b[1] - a[1]) / len) * inSide
  const ny = ((b[0] - a[0]) / len) * inSide
  const clamp = (v: number) => Math.min(0.999, Math.max(0.001, v))
  return [Number(clamp(mx + nx * IN_OFFSET).toFixed(4)), Number(clamp(my + ny * IN_OFFSET).toFixed(4))]
}

/** Which side a stored `inside` point is on, so a saved line reopens with its arrow the
 *  right way round. The sign of (b−a) × (inside−a); +1 is the left-hand normal side. */
export function inSideOf(a: Point, b: Point, inside: Point): 1 | -1 {
  const cross = (b[0] - a[0]) * (inside[1] - a[1]) - (b[1] - a[1]) * (inside[0] - a[0])
  return cross >= 0 ? 1 : -1
}

/** The arrow that shows which way across the line is "into the truck" (counted as loaded).
 *  Returned in the 0-100 SVG space: a shaft from the line's midpoint out to the in-side, and
 *  two short barbs forming the head. This is the whole answer to "which side is in". */
function inArrow(a: Point, b: Point, inSide: 1 | -1) {
  const mx = (a[0] + b[0]) / 2
  const my = (a[1] + b[1]) / 2
  const len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1
  const nx = (-(b[1] - a[1]) / len) * inSide // unit normal toward the in-side
  const ny = ((b[0] - a[0]) / len) * inSide
  const ux = (b[0] - a[0]) / len // unit along the line
  const uy = (b[1] - a[1]) / len
  const L = 0.16 // shaft length, as a fraction of the frame
  const H = 0.05 // barb length
  const tip: Point = [mx + nx * L, my + ny * L]
  const b1: Point = [tip[0] - nx * H + ux * H, tip[1] - ny * H + uy * H]
  const b2: Point = [tip[0] - nx * H - ux * H, tip[1] - ny * H - uy * H]
  const p = (q: Point) => `${q[0] * 100} ${q[1] * 100}`
  return { mid: [mx * 100, my * 100] as const, tip, barbs: `${p(b1)} ${p(tip)} ${p(b2)}` }
}

export function BedTracer({
  camera,
  stored,
  busy = false,
  error = null,
  onSave,
}: {
  camera: Camera
  stored: Traced | null
  busy?: boolean
  error?: string | null
  onSave: (traced: Traced) => void
}) {
  // The line's two ends, and which way is "into the truck". Reopened from what is stored so a
  // calibrated camera shows its own line rather than a blank picture inviting a redraw.
  const storedLine = stored?.line ?? []
  const [pts, setPts] = useState<Point[]>(
    storedLine.length >= LINE_POINTS ? [storedLine[0], storedLine[1]] : [],
  )
  const [inSide, setInSide] = useState<1 | -1>(
    storedLine.length >= LINE_POINTS
      ? inSideOf(storedLine[0], storedLine[1], storedLine[2])
      : 1,
  )
  const [armed, setArmed] = useState(false)

  const complete = pts.length === 2
  // The full tracing sent to the server: the whole frame as the watched part (never asked),
  // no bed, and the counting line as its two ends plus the synthesised in-side point.
  const line: Point[] = complete
    ? [pts[0], pts[1], insidePointFor(pts[0], pts[1], inSide)]
    : [...pts]
  // SAC-156. The STORED band, not the default. This screen has no band control and the write
  // is a full replacement, so hard-coding DEFAULT_BAND here meant that pressing *Save the
  // counting line* on a camera whose band had been set by `PUT .../calibration` silently
  // reset it to 0.35–0.95 — no warning, nothing on screen showing it moved, and no way back
  // except repeating the PUT. `stored` is already normalised by `tracingFromCalibration`,
  // which applies DEFAULT_BAND when the field is absent, so the fallback here is only for a
  // camera with no calibration at all.
  const traced: Traced = {
    watched: WHOLE_FRAME,
    bed: [],
    band: stored?.band ?? DEFAULT_BAND,
    line,
  }

  const addPoint = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!armed || pts.length >= 2) return
    // Read the click against the RENDERED box, not the frame's pixel size: the picture is
    // scaled to fit and the stored value is a fraction, so the two agree at any size.
    const box = event.currentTarget.getBoundingClientRect()
    // A zero-sized box divides to NaN, and the clamp does not defend against it — NaN would be
    // stored and serialise to null. A collapsed frame has no hit area, so this is guarded
    // rather than left to be reached one day.
    if (box.width <= 0 || box.height <= 0) return
    const x = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width))
    const y = Math.min(1, Math.max(0, (event.clientY - box.top) / box.height))
    if (!Number.isFinite(x) || !Number.isFinite(y)) return
    const point: Point = [Number(x.toFixed(4)), Number(y.toFixed(4))]
    setPts((current) => {
      if (current.length >= 2) return current
      const next = [...current, point]
      if (next.length === 2) setArmed(false) // both ends down — stop adding
      return next
    })
  }

  const undo = () => setPts((current) => current.slice(0, -1))
  const startArmed = () => {
    setPts([])
    setArmed(true)
  }

  // Nothing to draw on, so nothing is offered. A line drawn from memory on a blank box is
  // worse than no line, because it is stored and then believed. `isConnected` is the same
  // test every other picture on this page uses.
  if (!isConnected(camera)) {
    return (
      <div className="tracer">
        <div className="tracer-frame">
          <NoPicture>
            This camera is not sending a picture, so there is nothing to draw the line on yet.
          </NoPicture>
        </div>
      </div>
    )
  }

  const problem = tracingProblem(traced)
  const arrow = complete ? inArrow(pts[0], pts[1], inSide) : null

  return (
    <div className="tracer">
      <div className="tracer-frame">
        {/* `CameraPicture` rather than a bare `<img>`: it re-arms the stream on a blip and
            never leaves a still frame looking live. This is a second concurrent MJPEG
            connection while the page is open, and there is no way round it — the line has to
            be drawn on the picture. Stated rather than hidden. */}
        <CameraPicture
          camera={camera}
          alt={`Live picture from ${camera.name}, to draw the counting line on`}
        />
        {/* One SVG over the picture in the same 0-100 space the points are stored in, so
            nothing here needs to know the frame's pixel size. `viewBox` does the scaling. */}
        <svg
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          onClick={addPoint}
          className={armed ? 'tracer-svg drawing' : 'tracer-svg'}
          role="presentation"
        >
          {complete && (
            <line
              x1={pts[0][0] * 100}
              y1={pts[0][1] * 100}
              x2={pts[1][0] * 100}
              y2={pts[1][1] * 100}
              className="count-line"
            />
          )}
          {/* The in-arrow: the whole answer to "which side is in". Its head points into the
              truck; a sack crossing that way is counted. `Flip` swaps it. */}
          {arrow && (
            <>
              <line
                x1={arrow.mid[0]}
                y1={arrow.mid[1]}
                x2={arrow.tip[0] * 100}
                y2={arrow.tip[1] * 100}
                className="count-arrow"
              />
              <polyline points={arrow.barbs} className="count-arrow" fill="none" />
            </>
          )}
          {pts.map(([x, y], i) => (
            <circle key={`l${i}`} cx={x * 100} cy={y * 100} r={1.3} className="pt pt-line" />
          ))}
        </svg>
      </div>

      <div className="row" style={{ marginTop: 'var(--s3)', flexWrap: 'wrap', gap: 'var(--s2)' }}>
        <Btn variant={armed ? 'primary' : 'ghost'} onClick={armed ? () => setArmed(false) : startArmed}>
          {complete && !armed ? 'Redraw the counting line' : 'Draw the counting line'}
        </Btn>
        <Btn variant="ghost" onClick={() => setInSide((s) => (s === 1 ? -1 : 1))} disabled={!complete}>
          Flip the in/out direction
        </Btn>
        {armed && (
          <Btn variant="ghost" onClick={undo} disabled={pts.length === 0}>
            Undo the last point
          </Btn>
        )}
      </div>

      {/* What the operator is doing right now, said plainly. */}
      <p className="sub">
        {armed
          ? pts.length === 0
            ? 'Click one end of the line, where sacks cross into the truck.'
            : 'Click the other end of the line.'
          : complete
            ? 'The arrow points the way into the truck: a sack crossing toward it is counted, the other way is a removal. Use Flip if the arrow points the wrong way.'
            : 'Draw a line at the point sacks are carried in. Every crossing of it is one sack.'}
      </p>

      {problem && <p className="sub sub--fault">{problem}</p>}
      {error && <p className="sub sub--fault">{error}</p>}

      <div className="row" style={{ marginTop: 'var(--s3)' }}>
        <Btn
          variant="primary"
          onClick={() => onSave(traced)}
          disabled={busy || problem !== null || !complete}
        >
          {busy ? 'Saving…' : 'Save the counting line'}
        </Btn>
      </div>
    </div>
  )
}
