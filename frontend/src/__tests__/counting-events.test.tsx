/**
 * Which rows a load's breakdown is drawn from — the question the pace chart answers by
 * walking the event log instead of reading a total.
 *
 * `countingEvents` was written to stop the count sheet numbering sacks 1 to 79 under a header
 * saying `put on,42`, and the pace chart drawing bars summing to 79 under the same figure. It
 * stopped both, and then handed the fault straight back through its own fallback: where the
 * winning camera had no rows attributed to it, `mine.length > 0 ? mine : events` enumerated
 * every camera's rows all over again. A review found the fault alive in that branch and
 * untested — mutating the fallback away left all 216 tests passing.
 *
 * Two things follow, and this file is both of them.
 *
 * **The fixtures make right and wrong different numbers.** The two-camera fixtures that were
 * here before carried ONE event, so "the winner's rows" and "every camera's rows" were the
 * same single row: the assertions could not tell 42 from 79 and the guard proved nothing. Every
 * load below has a full log, and 40 (the truck), 42 (the winning camera's put-on) and 79 (both
 * cameras added together) are three different numbers on it.
 *
 * **The winner's rows are an assertion, not a best effort.** They are enumerated where they
 * come to what that camera says it counted, and NOTHING is enumerated where they do not — in
 * either direction — with the caller saying the breakdown is unavailable. A missing breakdown
 * beside a correct total is a small loss. A breakdown that numbers sacks the truck never
 * carried, in the file whose whole purpose is to be checked against a paper register, is a
 * wrong answer with a stamp of authority on it.
 */

import { describe, expect, it } from 'vitest'
import type { CountEvent, SessionDetail } from '../api/client'
import { countingEvents, countingEventsWithheld, putOnTakenOff } from '../format'
import { paceAbsence, paceBars } from '../pages/LoadDetail'
import { at, detail, tally } from './harness'

const event = (
  id: number,
  camera_id: number | null,
  ts: string,
  type: 'LOAD' | 'REMOVE' = 'LOAD',
): CountEvent => ({
  id,
  camera_id,
  track_id: id,
  vehicle_label: 'Truck',
  type,
  source: 'PRIMARY',
  ts,
  confidence: 0.9,
  evidence_asset_id: null,
  video_ts: null,
})

/** A run of events of one kind from one camera — a log at a realistic size, which is what
 *  makes the difference between 42 rows and 79 rows visible at all. */
const many = (
  count: number,
  firstId: number,
  camera_id: number | null,
  ts: string,
  type: 'LOAD' | 'REMOVE' = 'LOAD',
): CountEvent[] =>
  Array.from({ length: count }, (_, i) => event(firstId + i, camera_id, ts, type))

/**
 * The reviewer's load, with its event log left to each case.
 *
 * Camera 1 saw 42 on and 2 off — net 40, the highest, so 40 is the load's figure and 42 and 2
 * are what the sheet prints as `put on` and `taken off`. Camera 2 saw 37. The SESSION columns
 * are the sum of both cameras' events (79 on, 2 off, net 77), because both commit into one
 * log. So no two of these numbers coincide: 40 is the truck, 42 is the winning camera's
 * put-on, and 79 is an arithmetic artefact that is not a fact about this truck at all.
 */
const crossChecked = (events: CountEvent[]): SessionDetail =>
  detail({
    loaded_count: 79,
    removed_count: 2,
    net_count: 77,
    per_camera: [
      tally({
        camera_id: 1,
        camera_name: 'Main gate — loading side',
        net_count: 40,
        loaded_count: 42,
        removed_count: 2,
        is_highest: true,
      }),
      tally({
        camera_id: 2,
        camera_name: 'Main gate — wide',
        net_count: 37,
        loaded_count: 37,
        removed_count: 0,
        is_highest: false,
      }),
    ],
    consolidated: { count: 40, gap: 3, agree: false, note: '3 apart.' },
    started_at: at('06:12'),
    ended_at: at('06:37'),
    events,
  })

describe('the rows a cross-checked load’s breakdown is drawn from', () => {
  it('enumerates nothing when no row in the log carries the winning camera, and says so', () => {
    // The reviewer's case, verbatim: the winner tallied 42 on and 2 off, and all 81 rows in
    // the log — 79 of them LOAD — carry `camera_id: null`. That is an upload or a catch-up
    // replay, which counts frames no camera produced and so commits no per-camera tally. Not
    // one row can be shown to be camera 1's, and camera 1 is the camera that counted 42.
    const load = crossChecked([
      ...many(79, 1, null, at('06:20')),
      ...many(2, 100, null, at('06:25'), 'REMOVE'),
    ])

    expect(countingEvents(load)).toEqual([])
    expect(countingEventsWithheld(load)).toBe(true)

    // No bars either, and the page has a sentence for a load with a count and no per-sack
    // detail, which is why withholding costs no silence.
    expect(paceBars(load)).toEqual([])
    expect(paceAbsence(load)).not.toBeNull()
  })

  it('enumerates nothing when only some of the winner’s rows carry it, and says so', () => {
    // 20 of camera 1's 42 put-on rows carry its id; the other 22 carry none. `mine.length > 0`
    // is true here, so the fallback never fired and nothing was ever wrong-looking: the sheet
    // printed 20 numbered sacks under `put on,42` and 22 sacks left the file in silence.
    const load = crossChecked([
      ...many(20, 1, 1, at('06:15')),
      ...many(22, 30, null, at('06:20')),
      ...many(2, 60, 1, at('06:25'), 'REMOVE'),
      ...many(37, 200, 2, at('06:30')),
    ])

    expect(countingEvents(load)).toEqual([])
    expect(countingEventsWithheld(load)).toBe(true)

    expect(paceBars(load)).toEqual([])
  })

  it('enumerates every row when the winner’s rows come to what it counted', () => {
    // The ordinary cross-checked load, and the guard against closing the two cases above by
    // withholding everything: camera 1's 42 on and 2 off are all attributed to it, so they are
    // all listed, and camera 2's 37 are not.
    const load = crossChecked([
      ...many(42, 1, 1, at('06:15')),
      ...many(2, 60, 1, at('06:25'), 'REMOVE'),
      ...many(37, 200, 2, at('06:30')),
    ])

    expect(countingEvents(load)).toHaveLength(44)
    expect(countingEvents(load).every((row) => row.camera_id === 1)).toBe(true)
    expect(countingEventsWithheld(load)).toBe(false)

    // And the chart sums to the figure printed beside it, not to both cameras' 79.
    expect(paceBars(load).reduce((total, n) => total + n, 0)).toBe(42)
    expect(paceAbsence(load)).toBeNull()
  })

  it('enumerates nothing when the winner has more rows than it counted', () => {
    // Disagreement in the other direction, and the reason the two sides are checked against
    // their own figures rather than one sum against the other: 43 on and 1 off is 44 rows for
    // a tally of 44, so a total-against-total test passes it — and the sheet numbers put-on
    // rows, so it would print sack 43 under a header saying 42. Same fault, one row wide.
    const load = crossChecked([
      ...many(43, 1, 1, at('06:15')),
      ...many(1, 60, 1, at('06:25'), 'REMOVE'),
      ...many(37, 200, 2, at('06:30')),
    ])

    expect(countingEvents(load)).toEqual([])
    expect(countingEventsWithheld(load)).toBe(true)
  })
})

/**
 * The ordinary load, unchanged.
 *
 * One camera, no `per_camera`, no cross-check: the log IS the truck, there is no second
 * camera's events mixed into it and no per-camera tally to check against. Nothing above is
 * allowed to reach this case — a check imported from the cross-checked load would withhold a
 * breakdown that was never in doubt.
 */
describe('a load one camera counted', () => {
  it('still walks the whole log, which is this truck’s', () => {
    const load = detail({
      loaded_count: 3,
      removed_count: 1,
      net_count: 2,
      events: [
        event(1, 1, at('06:13')),
        event(2, 1, at('06:14')),
        event(3, 1, at('06:15')),
        event(4, 1, at('06:16'), 'REMOVE'),
      ],
    })

    expect(countingEvents(load)).toHaveLength(4)
    expect(countingEventsWithheld(load)).toBe(false)
  })
})

/**
 * The pair beside the count, on a load whose winning camera has no pair to give.
 *
 * `putOnTakenOff`'s own docstring was written to prevent "77 put on for a truck that took
 * 40 — which under a headline of 40 asserts that 37 sacks came back off a truck nothing
 * came off". Its `undefined` guard then did exactly that: a cross-checked load whose
 * per-camera rows predate `loaded_count`/`removed_count` fell back to the SESSION columns,
 * which on a cross-checked load are every camera added together.
 *
 * It now withholds. The fixtures below keep 79 (both cameras), 42 (the winner's put-on) and
 * 40 (the truck) as three different numbers, so a wrong answer can never coincide with the
 * right one — the mistake that let the original defect through with a green suite.
 */
describe('the put-on / taken-off pair', () => {
  /** The winner's row stripped of the two fields, as a pre-SAC-65 payload arrives. */
  const preFields = (): SessionDetail => {
    const load = crossChecked([event(1, 1, at('06:13'))])
    load.per_camera = load.per_camera.map((row) =>
      row.is_highest
        ? ({
            camera_id: row.camera_id,
            camera_name: row.camera_name,
            net_count: row.net_count,
            is_highest: true,
            last_count_at: null,
          } as unknown as (typeof load.per_camera)[number])
        : row,
    )
    return load
  }

  it('is the winning camera’s own pair when it has one', () => {
    const pair = putOnTakenOff(crossChecked([event(1, 1, at('06:13'))]))
    expect([pair.loaded, pair.removed]).toEqual([42, 2])
    expect(pair.camera).toBe('Main gate — loading side')
    // 42 - 2 = 40, the load's count. The pair reconciles with the figure above it.
    expect((pair.loaded as number) - (pair.removed as number)).toBe(40)
  })

  it('is withheld, not the session’s own, when the winner has no pair', () => {
    const pair = putOnTakenOff(preFields())
    expect([pair.loaded, pair.removed]).toEqual([null, null])
    // The specific wrong answers this replaces, named so a regression cannot look like a
    // different bug: 79 is both cameras, 2 is both cameras' removals.
    expect(pair.loaded).not.toBe(79)
    expect(pair.removed).not.toBe(2)
    // The camera is still named — it is the pair that is unknown, not the winner.
    expect(pair.camera).toBe('Main gate — loading side')
  })

  it('is still the session’s own pair on a load only one camera counted', () => {
    const single = detail({ loaded_count: 5, removed_count: 1, net_count: 4, per_camera: [] })
    const pair = putOnTakenOff(single)
    expect([pair.loaded, pair.removed, pair.camera]).toEqual([5, 1, null])
  })
})
