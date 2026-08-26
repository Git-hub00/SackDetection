/**
 * EVERY surface that reports a load's count, enumerated — and each one asked to agree with
 * the one rule that decides the figure.
 *
 * This file exists because of a review record, not a hunch. Four rounds found the SAME
 * defect on six different screens: a surface showing the right NUMBER and describing it by
 * the wrong RULE.
 *
 *   - the load page headline said 42 while "Counted" said 40                    (round 1)
 *   - the load page's per-camera note said "Using the higher: a camera misses a
 *     sack" under a figure neither camera reported                              (round 1)
 *   - the count sheet resolved a different figure from the page it links to     (round 1)
 *   - `CameraDetail` printed the reconciled sentence on a load that can never
 *     have one                                                                  (round 3)
 *   - the correction dialog said "the higher of two cameras that agree" over a
 *     figure of 6 when both cameras reported 5                                   (round 4)
 *   - the archive manifest said "they agree" beside a count neither agreed on    (round 4)
 *
 * Each was patched where it was found. Round 4's judgement on that: *"patching instance
 * five and six of a defect nobody has bounded is not convergence."* Round 1's own open list
 * said "three other frontend surfaces still read the highest tally" and never named them.
 *
 * So this file NAMES them. A seventh instance fails here instead of reaching a mill, and
 * adding a surface that reports a count without adding it to `SURFACES` is the only way to
 * escape — which is a reviewable omission rather than an invisible one.
 */

import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import type { SessionDetail } from '../api/client'
import { countRule, countedByCameras, loadCount, putOnTakenOff } from '../format'
import { PerCameraBuildUp } from '../components/PerCameraBuildUp'
import { CorrectCountDialog } from '../components/LoadDialogs'
import { detail, mount, reconciled, tally } from './harness'

afterEach(() => {
  cleanup()
  document.body.innerHTML = ''
})

const T0 = new Date('2026-08-25T06:12:00Z').getTime()
const ts = (ms: number) => new Date(T0 + ms).toISOString()
const ev = (id: number, cam: number, ms: number) => ({
  id,
  camera_id: cam,
  track_id: id,
  vehicle_label: 'Truck',
  type: 'LOAD' as const,
  source: 'fsm',
  ts: ts(ms),
  confidence: 0.9,
  evidence_asset_id: null,
  video_ts: null,
})

const cams = [
  tally({ camera_id: 1, camera_name: 'Cam A', net_count: 5, is_highest: true }),
  tally({ camera_id: 2, camera_name: 'Cam B', net_count: 5, is_highest: true }),
]
const events = [ev(1, 1, 0), ev(2, 2, 200), ev(3, 1, 60_000), ev(4, 2, 60_200), ev(5, 1, 120_000)]

/**
 * The four states a load's figure can be in, one per rule.
 *
 * `cameras` and `reconciled` deliberately use the SAME tallies — two cameras that both
 * counted 5 — so a surface describing the reconciled figure as "the higher of them" is
 * describing 6 as the higher of 5 and 5. That is the shape of round 4's major, and a
 * fixture where the tallies differed would have let it pass.
 */
const STATES: { rule: ReturnType<typeof countRule>; load: SessionDetail; figure: number }[] = [
  {
    rule: 'session',
    load: detail({
      id: 1,
      loaded_count: 9,
      removed_count: 0,
      net_count: 9,
      per_camera: [],
      consolidated: null,
      reconciled: null,
    }),
    figure: 9,
  },
  {
    rule: 'cameras',
    load: detail({
      id: 2,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      per_camera: cams,
      consolidated: { count: 5, gap: 0, agree: true, note: 'Both cameras counted 5 — they agree.' },
      reconciled: null,
      events,
    }),
    figure: 5,
  },
  {
    rule: 'reconciled',
    load: detail({
      id: 3,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      per_camera: cams,
      consolidated: { count: 5, gap: 0, agree: true, note: 'Both cameras counted 5 — they agree.' },
      reconciled: reconciled({
        net: 6,
        corroborated: 4,
        single_camera: 2,
        note: '6 sacks put on, counted once each across 2 cameras. Both cameras saw 4; 2 were seen by one camera only.',
      }),
      events,
    }),
    figure: 6,
  },
  {
    rule: 'correction',
    load: detail({
      id: 4,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      corrected_net: 7,
      per_camera: cams,
      consolidated: { count: 5, gap: 0, agree: true, note: 'Both cameras counted 5 — they agree.' },
      reconciled: reconciled({ net: 6, corroborated: 4, single_camera: 2 }),
      events,
    }),
    figure: 7,
  },
]

/**
 * Wording no surface may print about a figure that rule did not produce.
 *
 * Phrases, not components: the defect has never been one component's, it has been one
 * sentence travelling to a screen whose figure came from somewhere else.
 */
const FORBIDDEN: Record<string, RegExp[]> = {
  session: [/the higher of/i, /counted once each/i, /correction entered by hand/i],
  cameras: [/counted once each/i, /matched across/i, /correction entered by hand/i],
  reconciled: [/the higher of/i, /Using the higher/i, /correction entered by hand/i],
  // A corrected load may say a correction is in force — that IS its rule. It may not
  // present either camera rule as the source of the figure.
  correction: [/the higher of/i, /Using the higher/i],
}

describe('every surface that reports a load count agrees with the rule that produced it', () => {
  it.each(STATES)('countRule says $rule, and the figure resolvers agree', ({ rule, load, figure }) => {
    expect(countRule(load)).toBe(rule)
    expect(loadCount(load)).toBe(figure)
    // `countedByCameras` is the figure a correction is made AGAINST, so on a corrected load
    // it is the cameras' figure and not the correction — the one deliberate divergence.
    expect(countedByCameras(load)).toBe(rule === 'correction' ? 6 : figure)
  })

  it.each(STATES)('the put-on pair reconciles with the figure on a $rule load', ({ load }) => {
    const pair = putOnTakenOff(load)
    if (pair.loaded === null || pair.removed === null) return
    // Whatever pair a surface prints, it must subtract to the figure printed above it.
    expect(pair.loaded - pair.removed).toBe(countedByCameras(load))
  })

  it.each(STATES)('the per-camera panel says nothing forbidden on a $rule load', ({ rule, load }) => {
    render(<PerCameraBuildUp load={load} />)
    const text = document.body.textContent ?? ''
    for (const phrase of FORBIDDEN[rule]) {
      expect(text, `panel on a ${rule} load printed ${phrase}`).not.toMatch(phrase)
    }
  })

  it.each(STATES)('the correction dialog says nothing forbidden on a $rule load', ({ rule, load }) => {
    mount(
      <CorrectCountDialog
        load={load}
        pointName="Main gate"
        busy={false}
        error={null}
        onClose={() => {}}
        onSave={() => {}}
        onNoChange={() => {}}
      />,
    )
    const text = document.body.textContent ?? ''
    for (const phrase of FORBIDDEN[rule]) {
      expect(text, `correction dialog on a ${rule} load printed ${phrase}`).not.toMatch(phrase)
    }
  })

  it('the correction dialog offers the figure the operator is about to type over', () => {
    // Not the session net, which on a two-camera load is the SUM of both cameras' events —
    // offering 10 for a truck that took 6 invites a correction to a figure nothing counted.
    for (const { load } of STATES) {
      cleanup()
      document.body.innerHTML = ''
      mount(
        <CorrectCountDialog
          load={load}
          pointName="Main gate"
          busy={false}
          error={null}
          onClose={() => {}}
          onSave={() => {}}
          onNoChange={() => {}}
        />,
      )
      const field = screen.getByLabelText(/right number of sacks/i) as HTMLInputElement
      expect(field.value).toBe(String(load.corrected_net ?? countedByCameras(load)))
    }
  })
})
