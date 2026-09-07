/**
 * Tracing the truck bed — the screen this product shipped without.
 *
 * `ops/first-camera.md` §5 said it in writing: *"the dashboard has no bed-tracing screen. It
 * is an API call."* The consequence is SAC-80 — a camera in the field holding the whole frame
 * as its bed, because a required field with no screen behind it gets filled in with whatever
 * gets past the form. So these tests are about the two things that make the screen worth
 * having: the shapes it produces are ones the server will accept, and it says what is wrong
 * before a save rather than after a refusal.
 */

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  BedTracer,
  BED_COVERS_WATCHED_WARN,
  DEFAULT_BAND,
  MIN_POINTS,
  AREA_THAT_IS_NO_AREA,
  WHOLE_FRAME,
  bedCoverage,
  boxOf,
  insidePointFor,
  tracingState,
  polygonMeetsItself,
  pathFor,
  polygonArea,
  tracingFromCalibration,
  tracingProblem,
  type Point,
  type Traced,
} from '../components/BedTracer'
import { camera } from './harness'

afterEach(() => {
  cleanup()
  document.body.innerHTML = ''
})

const square = (a: number, b: number): Point[] => [
  [a, a],
  [b, a],
  [b, b],
  [a, b],
]
const traced = (over: Partial<Traced> = {}): Traced => ({
  watched: square(0.05, 0.95),
  bed: square(0.15, 0.85),
  band: { y1: 0.4, y2: 0.9 },
  ...over,
})

describe('the arithmetic the server will also do', () => {
  it('measures a square', () => {
    // 0.9 x 0.9. Computed the same way the server does, because a screen that measured
    // differently would tell an operator a shape is fine and then have it refused.
    expect(polygonArea(square(0.05, 0.95))).toBeCloseTo(0.81, 6)
  })

  it('calls anything under three corners no area at all', () => {
    expect(polygonArea([[0.1, 0.1]])).toBe(0)
    expect(
      polygonArea([
        [0.1, 0.1],
        [0.9, 0.9],
      ]),
    ).toBe(0)
  })

  it('reports the bed as a share of the WATCHED part, not of the frame', () => {
    // The distinction the guard rests on: a bed that is 95% of a narrow watched area is
    // still doing its job, and one that is 100% of it is not, whatever its absolute size.
    expect(bedCoverage(traced())).toBeCloseTo(0.49 / 0.81, 4)
  })

  it('gives the runbook example a share the guard accepts', () => {
    // `ops/first-camera.md` §5's OWN polygons. They come out at 0.876 — the number that
    // caught a first threshold of 0.9 during the backend work, because §5 tells operators
    // to trace "more generously than feels necessary". (0.856 for six rounds, and the
    // assertions below were loose enough — `> 0.8`, `< 0.95` — never to notice. Pinned now.)
    const runbook = traced({
      watched: [
        [0.05, 0.3],
        [0.95, 0.3],
        [0.95, 0.97],
        [0.05, 0.97],
      ],
      bed: [
        [0.08, 0.35],
        [0.92, 0.35],
        [0.94, 0.95],
        [0.06, 0.95],
      ],
    })
    const covers = bedCoverage(runbook)!
    // Pinned, not bracketed. `> 0.8 && < 0.95` is true of 0.856 and of 0.876 alike, so it
    // could not tell the operator's real figure from a retired one — and a backend test
    // carried the retired one for six rounds as the justification for the shipped threshold.
    expect(covers).toBeCloseTo(0.876, 3)
    expect(covers).toBeLessThan(BED_COVERS_WATCHED_WARN)
    expect(tracingProblem(runbook)).toBeNull()
  })

  it('answers ZERO for two shapes that share no pixels, not 100%', () => {
    // A ratio of two areas says nothing about WHERE they are. These two have equal areas and
    // no shared pixels, and a plain ratio answered 1.0 — so the screen said "the bed covers
    // 100% of the watched part" about a bed that is entirely elsewhere, and the server refused
    // the write with the same false description. Measuring the INTERSECTION answers 0, which
    // is both true and useful: it is a real number the sentence can be built on, and it leaves
    // the shape to the state that really describes it (`TRUCK_BED_NOT_WATCHED`, measured at
    // run time by counting discarded sacks rather than by comparing geometry).
    const left: Point[] = [
      [0, 0],
      [0.5, 0],
      [0.5, 1],
      [0, 1],
    ]
    const right: Point[] = [
      [0.5, 0],
      [1, 0],
      [1, 1],
      [0.5, 1],
    ]
    expect(polygonArea(left)).toBeCloseTo(polygonArea(right), 9)
    expect(bedCoverage(traced({ watched: left, bed: right }))).toBe(0)
    expect(tracingProblem(traced({ watched: left, bed: right }))).toBeNull()
  })

  it('answers zero for an L-shaped watched part with the bed in the notch', () => {
    // The case a bounding-box containment precondition got wrong in the other direction: it
    // answered **122%** here, a figure a share of an area cannot take, about two shapes with
    // no pixels in common.
    const lShape: Point[] = [
      [0, 0],
      [0.4, 0],
      [0.4, 0.6],
      [1, 0.6],
      [1, 1],
      [0, 1],
    ]
    const notch: Point[] = [
      [0.5, 0.05],
      [0.95, 0.05],
      [0.95, 0.5],
      [0.5, 0.5],
    ]
    expect(bedCoverage(traced({ watched: lShape, bed: notch }))).toBe(0)
  })

  it('calls a bed drawn LARGER than the watched part a full cover, and never over 100%', () => {
    // The placeholder in a different shape: detections outside the watched part are discarded
    // before the bed is tested, so a bed that engulfs it covers all of it. Measuring the
    // INTERSECTION is what gets this right, where a raw ratio printed 104% and a containment
    // clause printed 122%. It is not what keeps the answer inside [0, 1] — saying that was a
    // claim three later rounds each disproved with a shape whose `polygonArea` was not its
    // area. `polygonMeetsItself` is what holds the bound; see `calibration_store.py`.
    const covers = bedCoverage(traced({ watched: square(0.02, 0.98), bed: square(0, 1) }))
    expect(covers).toBe(1)
    expect(tracingProblem(traced({ watched: square(0.02, 0.98), bed: square(0, 1) }))).toContain(
      '100% of the watched part',
    )
  })

  it('cannot answer the coverage question without both shapes', () => {
    // Null rather than 0: a camera with no bed is a different state with its own sentence,
    // and a zero here would let a caller treat an absent bed as a tiny one.
    expect(bedCoverage(traced({ bed: [] }))).toBeNull()
    expect(bedCoverage(traced({ watched: [] }))).toBeNull()
  })
})

describe('what it says is wrong, before anything is saved', () => {
  it('is silent on a good tracing', () => {
    expect(tracingProblem(traced())).toBeNull()
  })

  it('names the whole-frame bed — the defect the screen exists to stop', () => {
    const problem = tracingProblem(traced({ watched: square(0.02, 0.98), bed: square(0.02, 0.98) }))
    expect(problem).toContain('100% of the watched part')
    expect(problem).toContain('barely narrows anything down')
    expect(problem).toContain('to explain a count of zero')
    // It has to say what to DO, not only that it refuses.
    expect(problem).toContain('Trace the bed around the truck bed itself')
    // And it must NOT make the absolute claim it used to. At the 95% boundary this message
    // also fires on, a twentieth of the watched part is outside the bed, so "nothing can be
    // told apart from anything" is false exactly where the sentence is newest.
    expect(problem).not.toContain('nothing can be told apart')
  })

  it('is true of a bed at the threshold, not only of a whole-frame one', () => {
    // The wording is checked at 95% deliberately, because that is where an absolute claim
    // becomes false and where a message is least likely to be re-read.
    // A strip 95% of the frame's width, inside a watched part that is the whole frame:
    // area 0.95 against area 1.0, so the ratio is 0.95 exactly — the inclusive boundary the
    // server also refuses on.
    const problem = tracingProblem(
      traced({
        watched: square(0.0, 1.0),
        bed: [
          [0, 0],
          [0.95, 0],
          [0.95, 1],
          [0, 1],
        ],
      }),
    )!
    expect(problem).toContain('95% of the watched part')
    expect(problem).toContain('almost anywhere')
    expect(problem).not.toContain('the same shape')
  })

  it('counts a half-drawn shape by its own corners', () => {
    expect(tracingProblem(traced({ bed: [[0.2, 0.2]] }))).toContain(
      `at least ${MIN_POINTS} corners — it has 1`,
    )
    expect(tracingProblem(traced({ watched: [[0.2, 0.2]], bed: [] }))).toContain('it has 1')
  })

  it('asks for the watched part first, since the bed is measured against it', () => {
    expect(tracingProblem(traced({ watched: [], bed: [] }))).toContain('Trace the watched part first')
  })

  it('refuses a bed on a line — level OR tilted — and refuses a self-meeting one too', () => {
    // Round 2 refused the bowtie, round 3 accepted it, and round 3 was wrong: the server
    // refuses it as well (0 px²), so accepting it here left the screen showing a green "bed
    // traced" pill and an enabled Save on a shape the API declines.
    //
    // Round 5 found the SAME hole still open for the same reason, one tilt over. The test was
    // keyed on the counting BOX being flat, and a box is flat only when the corners are
    // collinear AND axis-aligned. `slanted` below is a bed on a line at 32°: its box is an
    // ordinary rectangle, so it got the green pill and an enabled Save, while the server
    // answers "the vehicle-bed area covers 0 px²". Same drawing, different verdict depending
    // on whether the operator's hand was level — which is why `tracingState` is now keyed on
    // the bed's own area, and why this fixture has both.
    const flat: Point[] = [
      [0.1, 0.5],
      [0.5, 0.5],
      [0.9, 0.5],
    ]
    const slanted: Point[] = [
      [0.1, 0.35],
      [0.5, 0.6],
      [0.9, 0.85],
    ]
    const bowtie: Point[] = [
      [0.1, 0.1],
      [0.9, 0.9],
      [0.9, 0.1],
      [0.1, 0.9],
    ]
    for (const [name, bed] of [['level', flat], ['tilted', slanted]] as [string, Point[]][]) {
      // "marks out no area", not "is a line": the floor is an AREA, so a sliver whose corners
      // are not quite collinear reaches this branch too, and the sentence has to be true of
      // that shape as well. The clause below is what the two shapes here really share.
      expect(tracingProblem(traced({ bed })), name).toContain('marks out no area')
      expect(tracingProblem(traced({ bed })), name).toContain(
        'Counting would happen inside the rectangle drawn round them, which is not a bed',
      )
      expect(
        tracingState({
          current: { loading_zone: square(0.05, 0.95), bed_band: { y1: 0.3, y2: 0.9 }, fixed_bed_zone: bed },
        }),
        name,
      ).toBe('covers-nothing')
    }
    // And the box of the tilted one really is a normal rectangle — so the old key could not
    // have caught it, and this is not merely a second example of the same case.
    expect(boxOf(slanted).x2 - boxOf(slanted).x1).toBeCloseTo(0.8, 6)
    expect(boxOf(slanted).y2 - boxOf(slanted).y1).toBeCloseTo(0.5, 6)
    expect(tracingProblem(traced({ bed: bowtie }))).toContain('The truck bed meets itself')
    expect(tracingProblem(traced({ watched: bowtie }))).toContain(
      'The watched part meets itself',
    )
  })

  it('catches an upside-down band, and does not use the forbidden word', () => {
    const problem = tracingProblem(traced({ band: { y1: 0.9, y2: 0.4 } }))!
    expect(problem).toContain('upside down')
    // The camera page's own test forbids "below" anywhere in its text — a guard against
    // quality language. This sentence renders there.
    expect(problem.toLowerCase()).not.toContain('below')
  })
})

describe('what a STORED calibration says about a camera', () => {
  const stored = (bed: Point[] | null, watched: Point[] | null = square(0.05, 0.95)) => ({
    current: {
      loading_zone: watched,
      bed_band: { y1: 0.3, y2: 0.9 },
      fixed_bed_zone: bed,
      ref_frame: null,
      saved_at: '2026-08-26T18:00:00Z',
    },
    history: [],
  })

  it('reads nothing at all as no tracing rather than an empty one', () => {
    // Null, not `{watched: [], bed: [], band: ...}`. The tracer opens on its own default
    // band for a camera that has never been calibrated, and a caller handed an empty
    // `Traced` could not tell that state from a calibration that stored empty shapes.
    expect(tracingFromCalibration(null)).toBeNull()
    expect(tracingFromCalibration({})).toBeNull()
    expect(tracingFromCalibration({ current: {} })).toBeNull()
  })

  it('offers the tracer default for a calibration stored before the band existed', () => {
    const traced = tracingFromCalibration({
      current: { loading_zone: square(0.05, 0.95), fixed_bed_zone: null },
    })!
    expect(traced.band).toEqual(DEFAULT_BAND)
    expect(traced.bed).toEqual([])
  })

  it('calls a whole-frame bed by its own name, not "traced"', () => {
    // The defect. Four points, so every "is the field filled in" test says yes — and the
    // camera is the one SAC-80 is about. Three states because two cannot say this.
    expect(tracingState(stored(square(0.02, 0.98), square(0.02, 0.98)))).toBe('covers-everything')
    expect(tracingState(stored(square(0.15, 0.85)))).toBe('traced')
    expect(tracingState(stored(null))).toBe('none')
    expect(tracingState(null)).toBe('none')
  })

  it('gives a flat bed and a self-crossing one two different states, and neither is "traced"', () => {
    // Three states over three shapes that all enclose no area by the shoelace, and the
    // distinctions are the ones an operator can act on:
    //
    //   * three collinear corners → the counting BOX is flat, so nothing can be inside it;
    //   * a self-crossing bowtie → the box is an ordinary rectangle, so the camera counts a
    //     real number, but inside a shape nobody drew. Round 2 called this "covers nothing",
    //     which was false about a camera producing a total; round 3 called it "traced", which
    //     was false in the other direction — `polygonArea` is not the area of a crossed shape,
    //     so every percentage printed about it was wrong, and one reached 112% through the
    //     real API. It has its own state and its own refusal now.
    const bowtie: Point[] = [
      [0.1, 0.1],
      [0.9, 0.9],
      [0.9, 0.1],
      [0.1, 0.9],
    ]
    const collinear: Point[] = [
      [0.1, 0.5],
      [0.5, 0.5],
      [0.9, 0.5],
    ]
    expect(polygonArea(bowtie)).toBeCloseTo(0, 9)
    expect(polygonArea(collinear)).toBeCloseTo(0, 9)

    expect(tracingState(stored(collinear))).toBe('covers-nothing')
    expect(tracingState(stored(bowtie))).toBe('meets-itself')
    // A figure IS offered for it, and must be. The bed reaches the sum only through `boxOf`,
    // which cannot care whether the outline crosses — so a crossed bed has a real coverage,
    // and refusing to measure it for one round meant such a camera's loads carried no
    // explanation at all. It is refused on SAVE, not left unexplained.
    expect(bedCoverage(traced({ bed: bowtie }))).toBeCloseTo(0.79, 2)
  })

  it('answers no figure at all when the WATCHED part meets itself', () => {
    // The shape that broke the invariant three times over. `polygonArea` is |shoelace| / 2,
    // so a crossed watched part's lobes cancel: the denominator shrinks while the clipped
    // numerator does not, and the ratio climbs past 1 without bound. Measured through the
    // real endpoint at **112%**, and 2.5e15 at the limit.
    const crossed: Point[] = [
      [0.27, 0.45],
      [0.84, 0.15],
      [0.52, 0.06],
      [0.86, 0.74],
      [0.34, 0.88],
    ]
    expect(polygonMeetsItself(crossed)).toBe(true)
    // And the shape that touches without crossing: two lobes pinched at one shared corner.
    // It cancels just as thoroughly — raw ratio 1.246, which printed "covers 100%" and
    // refused an ordinary bed — and it took a fourth review round to find.
    expect(
      polygonMeetsItself([
        [0.5, 0.5],
        [0.05, 0.05],
        [0.95, 0.05],
        [0.5, 0.5],
        [0.4, 0.9],
        [0.6, 0.9],
      ]),
    ).toBe(true)
    // And the third shape, found a round after the second: an edge that ends on the MIDDLE of
    // another edge. It crosses nothing and repeats no corner, so both earlier versions of the
    // rule waved it through; its shoelace area cancels to 2.8e-17 and the ratio came out at
    // 6.5e14. This is why the rule is now "any meeting between non-adjacent edges" rather than
    // a list of the cases found so far.
    const tTouch: Point[] = [
      [0.0, 1.0],
      [0.6, 0.8],
      [0.9, 0.3],
      [0.4, 0.8],
      [0.8, 0.8],
      [0.3, 1.0],
      [0.2, 1.0],
    ]
    expect(polygonMeetsItself(tTouch)).toBe(true)
    expect(bedCoverage(traced({ watched: tTouch, bed: square(0.25, 0.88) }))).toBeNull()
    expect(bedCoverage(traced({ watched: crossed, bed: square(0.25, 0.88) }))).toBeNull()
    expect(tracingProblem(traced({ watched: crossed, bed: square(0.25, 0.88) }))).toContain(
      'The watched part meets itself',
    )
  })

  it('refuses a WATCHED part on a line, level or tilted, before Save is offered', () => {
    // NOTE 1 from round 5: two of the screen's three uses of `AREA_THAT_IS_NO_AREA` had no
    // test at all — reverting either to `<= 0` left all 410 frontend tests green. This is the
    // one in `tracingProblem`'s watched-part branch, and with it reverted Save is enabled on
    // a watched part the server answers with "the loading zone covers 0 px²".
    //
    // Tilted as well as level, for the same reason as the bed: `polygonArea` does not care
    // about the angle and a box-based key would not have caught the tilted one.
    for (const [name, watched] of [
      ['level', [[0.1, 0.5], [0.5, 0.5], [0.9, 0.5]]],
      ['tilted', [[0.1, 0.35], [0.5, 0.6], [0.9, 0.85]]],
    ] as [string, Point[]][]) {
      // The level one's shoelace is EXACTLY 0 — every y is the same, so the terms cancel in
      // pairs — and the tilted one's is 2.8e-17. That difference is the entire reason the
      // floor is `AREA_THAT_IS_NO_AREA` and not `<= 0`: a `<= 0` test catches the level line
      // and waves the tilted one straight through.
      expect(polygonArea(watched), name).toBeCloseTo(0, 12)
      expect(polygonArea(watched) > 0, name).toBe(name === 'tilted')
      expect(tracingProblem(traced({ watched })), name).toContain('encloses no area')
      expect(
        tracingState({
          current: { loading_zone: watched, bed_band: { y1: 0.3, y2: 0.9 }, fixed_bed_zone: square(0.15, 0.85) },
        }),
        name,
      ).toBe('watched-unusable')
    }
  })

  it('answers no figure for a watched part with no area, tilted as well as level', () => {
    // `bedCoverage`'s own floor — the LAST of the five uses of `AREA_THAT_IS_NO_AREA` on this
    // screen to get a test. Round 5 fixed two of them and reported "two of three"; there are
    // five, and reverting this one to `<= 0` left all 412 tests green while the ratio it
    // guards divided by 2.8e-17 and came out at 6.5e14.
    //
    // Both angles again, and for the sharper reason here: the level line's shoelace is
    // EXACTLY 0, so `<= 0` catches it and the guard looks tested. Only the tilted one
    // distinguishes the two thresholds.
    const bed = square(0.15, 0.85)
    const level: Point[] = [[0.1, 0.5], [0.5, 0.5], [0.9, 0.5]]
    const tilted: Point[] = [[0.1, 0.35], [0.5, 0.6], [0.9, 0.85]]
    expect(polygonArea(level)).toBe(0)
    expect(polygonArea(tilted)).toBeGreaterThan(0)
    expect(polygonArea(tilted)).toBeLessThan(AREA_THAT_IS_NO_AREA)
    expect(bedCoverage(traced({ watched: level, bed }))).toBeNull()
    expect(bedCoverage(traced({ watched: tilted, bed }))).toBeNull()
  })

  it('still accepts the two clumsy tracings a shaky hand really produces', () => {
    // The other side of the broadened rule. Widening "crosses" to "meets" risks refusing
    // ordinary work, and a screen that refuses what the server accepts stops an operator
    // saving a perfectly good bed. Both pass because ADJACENT edges are exempt, and the
    // consecutive-duplicate collapse is what keeps the first one adjacent.
    const square4: Point[] = [
      [0.3, 0.4],
      [0.6, 0.4],
      [0.6, 0.7],
      [0.3, 0.7],
    ]
    const doubleClicked: Point[] = [
      [0.3, 0.4],
      [0.6, 0.4],
      [0.6, 0.4],
      [0.6, 0.7],
      [0.3, 0.7],
    ]
    const collinearMiddle: Point[] = [
      [0.3, 0.4],
      [0.45, 0.4],
      [0.6, 0.4],
      [0.6, 0.7],
      [0.3, 0.7],
    ]
    for (const shape of [doubleClicked, collinearMiddle, [...square4, [0.3, 0.4] as Point]]) {
      expect(polygonMeetsItself(shape)).toBe(false)
      expect(polygonArea(shape)).toBeCloseTo(polygonArea(square4), 12)
      // Null, not merely "does not mention meeting": the point is that Save stays offered.
      expect(tracingProblem(traced({ bed: shape }))).toBeNull()
    }
  })

  it('does not call an ordinary clumsy outline self-meeting', () => {
    // A repeated corner and three corners on one line are shapes somebody drew slightly
    // clumsily; their shoelace area is still their area. Refusing them would refuse ordinary
    // tracings, so only a PROPER crossing counts.
    expect(
      polygonMeetsItself([
        [0.1, 0.1],
        [0.9, 0.1],
        [0.9, 0.1],
        [0.9, 0.9],
        [0.1, 0.9],
      ]),
    ).toBe(false)
    expect(polygonMeetsItself([[0.1, 0.5], [0.5, 0.5], [0.9, 0.5]])).toBe(false)
    // A five-pointed star is not self-crossing as a polygon outline: its edges meet only at
    // its own corners.
    expect(
      polygonMeetsItself([
        [0.5, 0.0],
        [0.65, 0.4],
        [1.0, 0.4],
        [0.7, 0.6],
        [0.8, 1.0],
        [0.5, 0.75],
        [0.2, 1.0],
        [0.3, 0.6],
        [0.0, 0.4],
        [0.35, 0.4],
      ]),
    ).toBe(false)
  })

  it('calls a half-drawn bed no bed, because that is what it counts as', () => {
    expect(tracingState(stored([[0.2, 0.2], [0.6, 0.2]]))).toBe('none')
  })

  it('agrees with the screen: what it calls covers-everything is what will not save', () => {
    // One rule with two readers — the pill on the card and the Save button in the tracer.
    // Pinned together, because a pill saying "bed traced" over a tracing the same screen
    // refuses to save is the shape of defect this whole card exists to remove.
    const whole = stored(square(0.02, 0.98), square(0.02, 0.98))
    expect(tracingState(whole)).toBe('covers-everything')
    expect(tracingProblem(tracingFromCalibration(whole)!)).toContain('100% of the watched part')

    const good = stored(square(0.15, 0.85))
    expect(tracingState(good)).toBe('traced')
    expect(tracingProblem(tracingFromCalibration(good)!)).toBeNull()
  })
})

describe('the path drawn over the picture', () => {
  it('closes a polygon and leaves a part-drawn line open', () => {
    expect(pathFor(square(0, 1)).endsWith('Z')).toBe(true)
    expect(
      pathFor([
        [0, 0],
        [1, 1],
      ]).endsWith('Z'),
    ).toBe(false)
  })

  it('draws in the 0-100 space the overlay uses', () => {
    // Not pixels. The overlay's viewBox does the scaling, so nothing in this component has
    // to know the frame's real size — which is what makes a tracing survive a resolution
    // change on the camera.
    expect(pathFor([[0.5, 0.25]])).toBe('M 50 25')
  })

  it('says nothing at all for no points', () => {
    expect(pathFor([])).toBe('')
  })
})

describe('the screen itself', () => {
  const cam = camera({ id: 1, name: 'Main gate' })

  it('shows the camera picture to trace on', () => {
    render(<BedTracer camera={cam} stored={null} onSave={() => {}} />)
    expect(screen.getByRole('img')).toHaveAttribute('src', '/api/live/stream/1.mjpeg')
  })

  it('starts disarmed, so the first click cannot drop a stray corner', async () => {
    const { container } = render(<BedTracer camera={cam} stored={null} onSave={() => {}} />)
    const svg = container.querySelector('.tracer-svg')!
    expect(svg.classList.contains('drawing')).toBe(false)
    await userEvent.click(svg)
    expect(container.querySelectorAll('circle')).toHaveLength(0)
  })

  it('turns a click into the fraction of the picture it landed on', async () => {
    // The one piece of arithmetic that decides what gets STORED. jsdom reports a zero-sized
    // box, so the real conversion is only exercised by stubbing the rectangle the way a
    // browser would report it — then a click becomes a `pt-line` dot at that fraction.
    const { container } = render(<BedTracer camera={cam} stored={null} onSave={() => {}} />)
    const svg = container.querySelector('.tracer-svg') as SVGSVGElement
    svg.getBoundingClientRect = () =>
      ({ left: 100, top: 50, width: 800, height: 400 }) as DOMRect

    await userEvent.click(screen.getByRole('button', { name: /Draw the counting line/ }))
    // 200px across an 800px-wide frame starting at x=100, and 100px down a 400px-tall frame
    // starting at y=50: a quarter of the way across and a quarter of the way down.
    fireEvent.click(svg, { clientX: 100 + 200, clientY: 50 + 100 })
    const dot = container.querySelector('circle.pt-line') as SVGCircleElement
    // Drawn in the 0-100 space, so a stored 0.25 is cx=25.
    expect(Number(dot.getAttribute('cx'))).toBeCloseTo(25, 4)
    expect(Number(dot.getAttribute('cy'))).toBeCloseTo(25, 4)
  })

  it('drops a click on a frame with no size rather than storing NaN', async () => {
    // A zero-sized box divides to NaN, and the clamp does not defend against it: NaN would be
    // stored and serialise to `null` in the request body. jsdom's default rectangle IS
    // zero-sized, so this is the state the suite runs in.
    //
    // **The tool has to be ARMED for this to test anything**: unarmed, `addPoint` returns at
    // its `if (!armed …) return` and never reaches the guard under test. With the click armed,
    // the zero-sized-box guard is what stops the point.
    const { container } = render(<BedTracer camera={cam} stored={null} onSave={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: /Draw the counting line/ }))
    const svg = container.querySelector('.tracer-svg') as SVGSVGElement
    expect(svg.classList.contains('drawing')).toBe(true)

    fireEvent.click(svg, { clientX: 0, clientY: 0 })
    expect(container.querySelectorAll('circle')).toHaveLength(0)
    // And nothing anywhere prints NaN.
    expect(container.textContent).not.toContain('NaN')
  })

  it('opens on a stored line rather than a blank overlay', () => {
    const { container } = render(
      <BedTracer
        camera={cam}
        stored={traced({ line: [[0.4, 0.1], [0.6, 0.9], [0.95, 0.5]] })}
        onSave={() => {}}
      />,
    )
    // The two ends of the stored line, and the tripwire drawn between them.
    expect(container.querySelectorAll('circle.pt-line')).toHaveLength(2)
    expect(container.querySelector('line.count-line')).not.toBeNull()
  })

  it('saves the STORED band, not the default — a custom band survives a line save', () => {
    // SAC-156. The write is a full replacement and this screen has no band control, so
    // building the payload with DEFAULT_BAND meant a camera whose band had been set to
    // anything else by `PUT .../calibration` lost it the moment anyone pressed Save — with
    // nothing on screen to show it had moved. `traced()` uses 0.4/0.9 precisely because it
    // is NOT the 0.35/0.95 default, so this fails if the default is hard-coded again.
    // The `?? DEFAULT_BAND` fallback is deliberately NOT tested here. It is reachable only
    // with `stored === null`, which means the operator has to DRAW a line — and jsdom's
    // default bounding rectangle is zero-sized, so `addPoint`'s zero-box guard refuses every
    // click (the neighbouring 'refuses a click when the box has no size' test exists for
    // that). A test that mounted it anyway would assert nothing. `tracingFromCalibration`
    // already applies DEFAULT_BAND whenever the stored field is absent, and line 311 pins
    // that, so the fallback here only covers a camera with no calibration row at all.
    const onSave = vi.fn()
    render(
      <BedTracer
        camera={cam}
        stored={traced({ line: [[0.4, 0.1], [0.6, 0.9], [0.95, 0.5]] })}
        onSave={onSave}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: /Save the counting line/ }))
    expect(onSave).toHaveBeenCalledTimes(1)
    expect(onSave.mock.calls[0][0].band).toEqual({ y1: 0.4, y2: 0.9 })
  })

  it('will not save until the line is complete', () => {
    const onSave = vi.fn()
    render(<BedTracer camera={cam} stored={traced({ line: [] })} onSave={onSave} />)
    // Nothing drawn yet, so there is no line to save.
    expect(screen.getByRole('button', { name: /Save the counting line/ })).toBeDisabled()
    expect(onSave).not.toHaveBeenCalled()
  })

  it('says nothing to draw on when the camera is not sending', () => {
    // A line drawn from memory on a blank box is worse than no line: it is stored and then
    // believed. So a camera that is not sending gets the words, not a still frame to click on.
    render(
      <BedTracer camera={camera({ id: 1, status: 'UNREACHABLE' })} stored={null} onSave={() => {}} />,
    )
    expect(
      screen.getByText(
        /This camera is not sending a picture, so there is nothing to draw the line on yet/,
      ),
    ).toBeInTheDocument()
    // No picture, so nothing to arm or save.
    expect(screen.queryByRole('button', { name: /Draw the counting line/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Save the counting line/ })).not.toBeInTheDocument()
  })

  it('says what to do, and changes it as the line is drawn', async () => {
    const { container } = render(
      <BedTracer camera={cam} stored={traced({ line: [] })} onSave={() => {}} />,
    )
    const svg = container.querySelector('.tracer-svg') as SVGSVGElement
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 100 }) as DOMRect
    expect(screen.getByText(/Draw a line at the point sacks are carried in/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Draw the counting line/ }))
    expect(screen.getByText(/Click one end of the line/)).toBeInTheDocument()
    fireEvent.click(svg, { clientX: 50, clientY: 0 })
    expect(screen.getByText(/Click the other end of the line/)).toBeInTheDocument()
  })

  it('shows the server’s own refusal verbatim rather than a second wording of it', () => {
    render(
      <BedTracer
        camera={cam}
        stored={traced({ line: [] })}
        // The server's own 422 wording — a stand-in sentence cannot prove a refusal is passed
        // through untouched. Kept verbatim and matched by a backend test
        // (`TestTheScreenQuotesTheServerRatherThanAParaphrase`) against what `set_calibration`
        // raises for a degenerate counting line.
        error={
          "the counting line's two ends are in the same place, or the side marked as the truck is on the line itself — draw a line with two distinct ends and mark a side clearly to one side of it"
        }
        onSave={() => {}}
      />,
    )
    expect(screen.getByText(/two distinct ends/)).toBeInTheDocument()
  })
})

describe('the counting line', () => {
  const cam = camera({ id: 1, name: 'Main gate' })

  it('unpacks a stored counting line into its three clicks', () => {
    const t = tracingFromCalibration({
      current: {
        loading_zone: square(0.05, 0.95),
        bed_band: { y1: 0.35, y2: 0.95 },
        counting_line: { a: [0.5, 0], b: [0.5, 1], inside: [0.9, 0.5] },
      },
    })
    expect(t?.line).toEqual([
      [0.5, 0],
      [0.5, 1],
      [0.9, 0.5],
    ])
  })

  it('is optional: a calibration without one reads back as no line', () => {
    const t = tracingFromCalibration({
      current: { loading_zone: square(0.05, 0.95), bed_band: { y1: 0.35, y2: 0.95 } },
    })
    expect(t?.line ?? []).toEqual([])
  })

  it('will not save a half-drawn line', () => {
    expect(tracingProblem(traced({ line: [[0.5, 0.1]] }))).toMatch(/Finish the counting line/)
    expect(
      tracingProblem(
        traced({
          line: [
            [0.5, 0.1],
            [0.5, 0.9],
          ],
        }),
      ),
    ).toMatch(/truck side/)
  })

  it('refuses a line whose two ends are the same place, as the server does', () => {
    expect(
      tracingProblem(
        traced({
          line: [
            [0.5, 0.5],
            [0.5, 0.5],
            [0.9, 0.5],
          ],
        }),
      ),
    ).toMatch(/both ends in the same place/)
  })

  it('accepts a complete line', () => {
    expect(
      tracingProblem(
        traced({
          line: [
            [0.5, 0.1],
            [0.5, 0.9],
            [0.9, 0.5],
          ],
        }),
      ),
    ).toBeNull()
  })

  it('draws a stored line as a tripwire with an in-direction arrow', () => {
    const { container } = render(
      <BedTracer
        camera={cam}
        stored={traced({
          line: [
            [0.4, 0.1],
            [0.6, 0.9],
            [0.95, 0.5],
          ],
        })}
        onSave={() => {}}
      />,
    )
    const wire = container.querySelector('line.count-line') as SVGLineElement
    expect(wire).not.toBeNull()
    expect(Number(wire.getAttribute('x1'))).toBeCloseTo(40, 4)
    expect(Number(wire.getAttribute('x2'))).toBeCloseTo(60, 4)
    // The truck side is now shown as an arrow, not a third dot: two endpoint dots and the
    // in-direction arrow between them.
    expect(container.querySelector('.count-arrow')).not.toBeNull()
    expect(container.querySelectorAll('circle.pt-line')).toHaveLength(2)
  })

  it('draws the line by hand and saves it as {a, b, inside} over the whole frame', async () => {
    const onSave = vi.fn()
    const { container } = render(
      <BedTracer camera={cam} stored={traced({ line: [] })} onSave={onSave} />,
    )
    const svg = container.querySelector('.tracer-svg') as SVGSVGElement
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 100 }) as DOMRect
    await userEvent.click(screen.getByRole('button', { name: /Draw the counting line/ }))
    fireEvent.click(svg, { clientX: 50, clientY: 0 }) // one end
    fireEvent.click(svg, { clientX: 50, clientY: 100 }) // the other end — the tool disarms itself
    await userEvent.click(screen.getByRole('button', { name: /Save the counting line/ }))
    expect(onSave).toHaveBeenCalledTimes(1)
    const saved = onSave.mock.calls[0][0] as Traced
    // The two ends clicked, then the in-side point the component synthesises for them (default
    // side +1) — never a third click.
    expect(saved.line).toEqual([
      [0.5, 0],
      [0.5, 1],
      insidePointFor([0.5, 0], [0.5, 1], 1),
    ])
    // The watched part is never drawn now — it is the whole frame on every save.
    expect(saved.watched).toEqual(WHOLE_FRAME)
  })

  it('flips which side of the line counts as into the truck', async () => {
    const onSave = vi.fn()
    render(
      <BedTracer
        camera={cam}
        stored={traced({ line: [[0.5, 0], [0.5, 1], insidePointFor([0.5, 0], [0.5, 1], 1)] })}
        onSave={onSave}
      />,
    )
    // The line reopens on its stored (+1) side; one Flip stores the opposite side.
    await userEvent.click(screen.getByRole('button', { name: /Flip the in\/out direction/ }))
    await userEvent.click(screen.getByRole('button', { name: /Save the counting line/ }))
    const saved = onSave.mock.calls[0][0] as Traced
    expect(saved.line).toEqual([
      [0.5, 0],
      [0.5, 1],
      insidePointFor([0.5, 0], [0.5, 1], -1),
    ])
  })

  it('stops taking clicks once both ends are down', async () => {
    const { container } = render(
      <BedTracer camera={cam} stored={traced({ line: [] })} onSave={() => {}} />,
    )
    const svg = container.querySelector('.tracer-svg') as SVGSVGElement
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 100 }) as DOMRect
    await userEvent.click(screen.getByRole('button', { name: /Draw the counting line/ }))
    fireEvent.click(svg, { clientX: 50, clientY: 0 })
    fireEvent.click(svg, { clientX: 50, clientY: 100 })
    fireEvent.click(svg, { clientX: 10, clientY: 50 }) // a third click — both ends are down, ignored
    expect(container.querySelectorAll('circle.pt-line')).toHaveLength(2)
    expect(svg.classList.contains('drawing')).toBe(false)
  })
})
