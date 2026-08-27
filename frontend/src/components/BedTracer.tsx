/**
 * Trace the truck bed on the camera's own picture.
 *
 * **This screen did not exist, and its absence is why a camera in the field has a truck bed
 * that is the whole picture.** `ops/first-camera.md` §5 said so in writing — *"the dashboard
 * has no bed-tracing screen. It is an API call"* — and then gave the operator a block of JSON
 * to POST. What actually happened is what always happens when a required field has no screen
 * behind it: somebody stored the whole picture as the bed to get past the form, and a
 * whole-frame bed silences every explanation the product has for a count of zero (SAC-80).
 *
 * So the point of this component is not convenience. A bed traced by eye on the real picture
 * is the only kind an operator can get right, and what the count is TAKEN AGAINST depends
 * entirely on it.
 *
 * **What it does not mean.** "No bed traced" does NOT mean the camera counts nothing — not
 * any more. Before the provisional counting region existed it did: the shipped detector found
 * sacks on 1,770 of 1,775 frames of the mill footage and the load closed at **0**, because
 * the region could only come from a truck a sack-only model cannot see. That mode was added
 * precisely to end that, so such a camera now produces a total — taken against the WHOLE
 * PICTURE, which nobody measured; a different fault, not a fixed one.
 *
 * (The shipped load note for that state calls the region "a wide strip of the picture", which
 * understates it — `_derive_zones` returns `Box(0, 0, frame_w, frame_h)` and its own comment
 * says "It is the WHOLE frame, not narrowed to the bed band", while the docstring bullet three
 * lines above still says the opposite. Both are pre-existing on `main` and both are deliberate
 * operator-facing wording with reasoning written down beside them, so they are filed as
 * SAC-121 rather than reworded from inside this ticket. The sentences on THIS screen say
 * "the whole picture", which is what the code does.)
 *
 * Every sentence here has to be true of that state, and the first draft of several of them
 * said "counts nothing" instead. And a camera whose detector CAN see a truck is in a third
 * state again — a region derived from a truck it has to find first, so on truckless footage it
 * counts nothing after all. No sentence here may promise a total OR promise a zero.
 *
 * **Two shapes, and they are not interchangeable.**
 *
 * * **The watched part** (`loading_zone`) — everything the camera should pay attention to.
 *   Detections outside it are thrown away before anything else happens.
 * * **The truck bed** (`fixed_bed_zone`) — where a sack has to end up to be counted. Traced
 *   INSIDE the watched part, and generously: the runbook asks for a boundary drawn wider
 *   than feels necessary, because a sack clipped by a tight bed is a sack not counted.
 *
 * The bed is optional, and the two things that happen without it are both worse than having
 * one: the region is derived from a detected vehicle, and the shipped detector has no vehicle
 * class — so in practice it falls back to the provisional strip above. Neither is a measured
 * bed, which is the whole reason tracing one matters.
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

/** Which shape a click adds to. Null means the operator is looking, not drawing — the
 *  default, because a screen that starts armed puts a stray point on the first click. */
export type Drawing = 'watched' | 'bed' | null

export interface Traced {
  watched: Point[]
  bed: Point[]
  band: { y1: number; y2: number }
}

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
  if (!watched && !bed) return null
  return { watched: watched ?? [], bed: bed ?? [], band: band ?? DEFAULT_BAND }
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
  // Starts from what is already stored, so opening the screen on a calibrated camera shows
  // its bed rather than a blank overlay inviting somebody to redraw it from nothing.
  const [traced, setTraced] = useState<Traced>(
    stored ?? { watched: [], bed: [], band: DEFAULT_BAND },
  )
  const [drawing, setDrawing] = useState<Drawing>(null)

  const addPoint = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!drawing) return
    // Read the click against the RENDERED box, not the frame's pixel size: the picture is
    // scaled to fit and the stored value is a fraction, so the two agree at any size.
    const box = event.currentTarget.getBoundingClientRect()
    // A zero-sized box divides to NaN, and `Math.min(1, Math.max(0, NaN))` is NaN — the clamp
    // does not defend against it. NaN would then be stored, serialise to `null` in the request
    // body, and print "The bed covers NaN% of the watched part" with Save still enabled. A
    // collapsed frame has no hit area so this is hard to reach through a real click, which is
    // exactly why it is guarded rather than left to be reached one day.
    if (box.width <= 0 || box.height <= 0) return
    const x = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width))
    const y = Math.min(1, Math.max(0, (event.clientY - box.top) / box.height))
    if (!Number.isFinite(x) || !Number.isFinite(y)) return
    const point: Point = [Number(x.toFixed(4)), Number(y.toFixed(4))]
    setTraced((current) =>
      drawing === 'watched'
        ? { ...current, watched: [...current.watched, point] }
        : { ...current, bed: [...current.bed, point] },
    )
  }

  const undo = () =>
    setTraced((current) =>
      drawing === 'bed'
        ? { ...current, bed: current.bed.slice(0, -1) }
        : { ...current, watched: current.watched.slice(0, -1) },
    )
  const clear = () =>
    setTraced((current) =>
      drawing === 'bed' ? { ...current, bed: [] } : { ...current, watched: [] },
    )

  // Nothing to trace on, so nothing is offered. A camera that is not sending would otherwise
  // get "Click the corners of the truck bed" over a picture that is not there — and a tracing
  // made from memory on a blank box is worse than no tracing, because it is stored and
  // believed. `isConnected` is the same test every other picture on this page uses.
  if (!isConnected(camera)) {
    return (
      <div className="tracer">
        <div className="tracer-frame">
          <NoPicture>
            This camera is not sending a picture, so there is nothing to trace the bed on yet.
          </NoPicture>
        </div>
        <p className="sub">
          Get the picture back first — a bed traced from memory is stored and then believed.
        </p>
      </div>
    )
  }

  const problem = tracingProblem(traced)
  const coverage = bedCoverage(traced)
  // When the coverage is itself the fault, `problem` below already names the percentage AND
  // says what to do about it. Printing the bare figure above that as well puts the same
  // number on the screen twice in adjacent lines, so the standalone line steps aside and
  // the sentence that explains the number is the only one left.
  const coversTooMuch = coverage !== null && coverage >= BED_COVERS_WATCHED_WARN

  return (
    <div className="tracer">
      <div className="tracer-frame">
        {/* `CameraPicture` rather than a bare `<img>`, which is what this was first. That
            component carries the rule every other caller of the picture obeys — re-arm the
            stream on a blip, and never leave a still frame looking live — and a second,
            simpler copy of the picture here would be the one place in the product that
            silently kept the last frame under an invitation to click on it.

            This IS a second concurrent MJPEG connection for the same camera while a camera
            page is open, and there is no way round it: the tracing has to happen on the
            picture, and the card above shows the picture too. Stated rather than hidden. */}
        <CameraPicture
          camera={camera}
          alt={`Live picture from ${camera.name}, to trace the truck bed on`}
        />
        {/* One SVG over the picture in the same 0-100 space the points are stored in, so
            nothing here needs to know the frame's pixel size. `viewBox` does the scaling. */}
        <svg
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          onClick={addPoint}
          className={drawing ? 'tracer-svg drawing' : 'tracer-svg'}
          role="presentation"
        >
          <path d={pathFor(traced.watched)} className="zone-watched" />
          <path d={pathFor(traced.bed)} className="zone-bed" />
          {/* The box round the bed's corners, because THAT is what a sack has to be inside:
              `CameraPipeline._derive_zones` counts against `bounding_box(fixed_bed_zone)` and
              the FSM tests membership against a `Box`. Drawing only the outline showed the
              operator one region while the product counted in another — invisible on a
              tightly-drawn rectangle and wide open on any shape that is not one. It is drawn
              faintly and behind nothing: on an ordinary bed it sits almost exactly on the
              outline, which is itself the useful signal. */}
          {traced.bed.length >= MIN_POINTS &&
            (() => {
              const box = boxOf(traced.bed)
              return (
                <rect
                  className="zone-bed-box"
                  x={box.x1 * 100}
                  y={box.y1 * 100}
                  width={(box.x2 - box.x1) * 100}
                  height={(box.y2 - box.y1) * 100}
                />
              )
            })()}
          {/* The bed band, as two lines across the picture. Drawn after the shapes so a
              band inside a bed stays visible. */}
          <line x1={0} x2={100} y1={traced.band.y1 * 100} y2={traced.band.y1 * 100} className="band-line" />
          <line x1={0} x2={100} y1={traced.band.y2 * 100} y2={traced.band.y2 * 100} className="band-line" />
          {traced.watched.map(([x, y], i) => (
            <circle key={`w${i}`} cx={x * 100} cy={y * 100} r={1.1} className="pt pt-watched" />
          ))}
          {traced.bed.map(([x, y], i) => (
            <circle key={`b${i}`} cx={x * 100} cy={y * 100} r={1.1} className="pt pt-bed" />
          ))}
        </svg>
      </div>

      <div className="row" style={{ marginTop: 'var(--s3)', flexWrap: 'wrap', gap: 'var(--s2)' }}>
        <Btn
          variant={drawing === 'watched' ? 'primary' : 'ghost'}
          onClick={() => setDrawing(drawing === 'watched' ? null : 'watched')}
        >
          {traced.watched.length >= MIN_POINTS ? 'Redraw the watched part' : 'Draw the watched part'}
        </Btn>
        <Btn
          variant={drawing === 'bed' ? 'primary' : 'ghost'}
          onClick={() => setDrawing(drawing === 'bed' ? null : 'bed')}
        >
          {traced.bed.length >= MIN_POINTS ? 'Redraw the truck bed' : 'Draw the truck bed'}
        </Btn>
        {drawing && (
          <>
            <Btn variant="ghost" onClick={undo} disabled={
              (drawing === 'bed' ? traced.bed : traced.watched).length === 0
            }>
              Undo the last corner
            </Btn>
            <Btn variant="ghost" onClick={clear}>
              Start this shape again
            </Btn>
          </>
        )}
      </div>

      {/* What the operator is doing right now, said plainly. A screen where clicking
          sometimes adds a point and sometimes does nothing needs to say which. */}
      <p className="sub">
        {drawing === 'watched'
          ? 'Click the corners of the part of the picture this camera should look at.'
          : drawing === 'bed'
            ? 'Click the corners of the truck bed — where a sack has to end up to be counted. Generously is fine.'
            : 'Pick a shape to draw. The bed decides what the count is taken against; without one it is taken against the whole picture instead.'}
      </p>

      {coverage !== null && !coversTooMuch && (
        <p className="sub">
          The faint box around your corners covers {Math.round(coverage * 100)}% of the
          watched part. That box is where counting happens — not the outline itself — so on a
          bed that is not a rectangle the two are not the same figure.
        </p>
      )}
      {problem && <p className="sub sub--fault">{problem}</p>}
      {error && <p className="sub sub--fault">{error}</p>}

      <div className="row" style={{ marginTop: 'var(--s3)' }}>
        <Btn
          variant="primary"
          onClick={() => onSave(traced)}
          disabled={busy || problem !== null}
        >
          {busy ? 'Saving…' : 'Save this tracing'}
        </Btn>
      </div>
    </div>
  )
}
