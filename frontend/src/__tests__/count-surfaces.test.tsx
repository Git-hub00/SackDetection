/**
 * THE CENSUS (SAC-119).
 *
 * Every surface that reports a load's count, or says a sentence about WHICH RULE produced
 * it, enumerated in one list — and every one of them asked to agree with the rule that
 * actually produced the figure it is standing beside.
 *
 * This file exists because of a review record, not a hunch. Five rounds of SAC-117 found
 * the SAME defect on nine different surfaces: the right NUMBER described by the wrong RULE.
 *
 *   1. the load page headline said 42 while "Counted" said 40                    (round 1)
 *   2. the per-camera note said "Using the higher" under a figure neither camera
 *      reported                                                                  (round 1)
 *   3. the count sheet resolved a different figure from the page it links to      (round 1)
 *   4. `CameraDetail` printed the reconciled sentence on a load that can never
 *      have one                                                                   (round 3)
 *   5. the correction dialog said "the higher of two cameras that agree" over a
 *      figure of 6 when both cameras reported 5                                    (round 4)
 *   6. the archive manifest said "they agree" beside a count neither agreed on     (round 4)
 *   7. `counts._consolidate` said "…which is neither camera's own total" about a
 *      figure that WAS both cameras' total — written by the fix for 5 and 6        (round 5)
 *   8. `Settings.tsx` said "the higher figure is the load", with no load in hand   (round 5)
 *   9. the `LoadTable` tooltip printed the session net — both cameras' events
 *      summed — as "Counted N", because the LIST payload carries no per-camera
 *      evidence for `countedByCameras` to read                                     (round 5)
 *
 * **Why the previous version of this file did not bound the family.** Its own header said
 * *"adding a surface that reports a count without adding it to `SURFACES` is the only way
 * to escape"* — and there was no `SURFACES`. `grep -rn SURFACES` returned that sentence and
 * nothing else in the repository. It rendered two components out of the nineteen surfaces
 * below; four of the six instances it was written for had no surface in it at all. Its
 * state matrix was four rules over PER-LOAD surfaces, so it could not reach a surface that
 * explains the rule with no load in hand — which is exactly what instance 8 is. And its
 * kill power was two literal regexes, `/the higher of/i` and `/Using the higher/i`;
 * instance 8's wording was *"the higher figure is the load"*, the same claim, no match.
 *
 * So this version does four things the last one did not:
 *
 * * `SURFACES` is a real list. Every count-reporting or rule-explaining surface in
 *   `frontend/src` is in it, each either rendered here or naming the file that covers it,
 *   and `no surface exists outside the census` SCANS THE SOURCE TREE for the vocabulary and
 *   fails on any file carrying it that is not named — so escaping the census is a test
 *   failure rather than an omission nobody sees.
 * * The vocabulary is the assertion. `CLAIMS` lists, per rule, the phrases that CLAIM that
 *   rule; `forbiddenFor` DERIVES the forbidden set as every other rule's claims. The old
 *   hand-written lists were asymmetric — `FORBIDDEN.correction` omitted `/counted once
 *   each/i` and `/matched across/i` that its two siblings carried, so a corrected load
 *   printing the reconciled caption would have passed. A derived set cannot drift apart.
 * * Two axes the matrix was missing: a `SessionSummary` (list-payload) state, which is
 *   instance 9's whole shape; and, within `reconciled`, whether the figure COINCIDES with a
 *   camera tally — instance 7 is visible only in the coinciding case.
 * * The backend half is `backend/tests/test_count_surfaces.py`, which holds the same
 *   vocabulary and asserts the two copies are identical. A phrase added on one side and not
 *   the other fails there.
 */

import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { SessionDetail, SessionSummary } from '../api/client'
import {
  countRule,
  countedByCameras,
  loadCount,
  nfmt,
  putOnTakenOff,
  type CountRule,
} from '../format'
import { finishedWords } from '../components/LoadActions'
import { CountIntegrity, LoadCaveatPills, LoadCaveats } from '../components/Caveats'
import { LiveLoadCard } from '../components/LiveLoadCard'
import { LoadTable } from '../components/LoadTable'
import { PerCameraPane } from '../components/PerCamera'
import { PerCameraBuildUp } from '../components/PerCameraBuildUp'
import { CorrectCountDialog } from '../components/LoadDialogs'
import { Settings } from '../pages/Settings'
import { area, camera, detail, fakeApi, load, mount, reconciled, tally } from './harness'

afterEach(() => {
  cleanup()
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

// ── the vocabulary ─────────────────────────────────────────────────────────

/**
 * Per rule, the phrases that CLAIM that rule produced the figure.
 *
 * Kept as phrases rather than per-component assertions because the defect has never been
 * one component's: it has been one sentence travelling to a screen whose figure came from
 * somewhere else. Two of these were added by SAC-119 — `the higher figure is the load` for
 * instance 8, whose wording the old two regexes missed, and `neither camera's own total`
 * for instance 7, which claims the figure is no camera's tally.
 *
 * Mirrored exactly in `backend/tests/test_count_surfaces.py::CLAIMS`, which asserts the two
 * copies are identical.
 */
export const CLAIMS: Record<CountRule, string[]> = {
  correction: ['correction entered by hand', 'corrected by hand'],
  reconciled: ['counted once each', 'matched across', "neither camera's own total"],
  cameras: ['the higher of', 'using the higher', 'the higher figure is the load'],
  session: ["the session's own counters"],
}

const RULES = Object.keys(CLAIMS) as CountRule[]

/**
 * Every module under `frontend/src` with its source, tests excluded — they are the checkers,
 * not the surfaces.
 *
 * Read through Vite's own `import.meta.glob` rather than through `node:fs`. The frontend
 * `tsc --noEmit` gate runs without `@types/node`, so a test importing `readdirSync` or
 * touching `process` fails the typecheck while passing vitest — green here and red in CI,
 * which is the one way a census could stop being run at all.
 */
const MODULES: Record<string, string> = Object.fromEntries(
  Object.entries(
    import.meta.glob('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }) as
      Record<string, string>,
  )
    // Vite normalises a key that resolves back into this directory to `./name`, so the
    // `../` prefix is what tells a sibling test apart from a module under `src/`.
    .filter(([path]) => path.startsWith('../'))
    .map(([path, text]) => [path.slice(3), text] as const)
    .filter(([rel]) => !rel.startsWith('__tests__/') && !rel.endsWith('.d.ts')),
)

const MODULE_PATHS = Object.keys(MODULES).sort()

/** This directory's own test files, for the pointers `SURFACES` carries. */
const TEST_FILES = Object.keys(
  import.meta.glob('./*.test.{ts,tsx}', { query: '?raw', import: 'default', eager: true }),
).map((path) => path.replace(/^\.\//, ''))

/**
 * Touching any of these makes a module a count-reporting surface: the four resolvers in
 * `format.ts` that answer "what is this load's figure", the rule oracle itself, and the raw
 * payload fields a surface would have to read to bypass them.
 *
 * The vocabulary alone was not a bound. `Dashboard`, `Loads`, `CameraTile` and
 * `LiveLoadCard` all print a load's count and none of them says a sentence about the rule —
 * a scan for phrases finds none of them, and four of the nine instances lived on surfaces
 * exactly like that.
 *
 * **`sacks_today` and `avg_per_load` are here because the per-load tokens were not a bound
 * either.** Every other token on this list is read off ONE load. `components/TodayHere.tsx`
 * reads none of them: it renders `Sacks today`, `Average a truck`, "240 more than an ordinary
 * day here" and the week bars off an `AreaToday`, and it says no sentence about the rule — so
 * it matched neither half of the derivation and sat outside the census while being the
 * per-loading-point twin of `pages/Dashboard.tsx`, which is censused for exactly those
 * figures. A total of resolved counts is a count surface; that is the argument
 * `backend/app/api/routers/dashboard.py` is censused on, and these two tokens are what make
 * the frontend derivation reach the same shape.
 *
 * Measured rather than reasoned. A throwaway module rendering `today.sacks_today` and
 * `today.avg_per_load` and saying nothing about the rule — `TodayHere` in miniature — passed
 * this file 69/69 against the eleven-token list, and fails it naming itself against this one.
 */
const RESOLVERS = [
  'loadCount',
  'countedByCameras',
  'countRule',
  'putOnTakenOff',
  'countingCamera',
  'countingEvents',
  'final_count',
  'net_count',
  'corrected_net',
  'consolidated',
  'reconciled',
  'sacks_today',
  'avg_per_load',
]

/**
 * Every phrase no surface may print about a figure some OTHER rule produced.
 *
 * Derived, never hand-written. The previous version wrote four lists by hand and one of them
 * was missing two phrases its siblings had; a derived set is symmetric by construction.
 */
const forbiddenFor = (rule: CountRule): string[] =>
  RULES.filter((other) => other !== rule).flatMap((other) => CLAIMS[other])

const expectNothingForbidden = (rule: CountRule, where: string, text: string) => {
  for (const phrase of forbiddenFor(rule))
    expect(text.toLowerCase(), `${where} on a ${rule} load printed "${phrase}"`).not.toContain(
      phrase.toLowerCase(),
    )
}

// ── the states ─────────────────────────────────────────────────────────────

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
const AGREE = { count: 5, gap: 0, agree: true, note: 'Both cameras counted 5 — they agree.' }

interface State {
  name: string
  rule: CountRule
  load: SessionDetail
  figure: number
}

/**
 * The states a load's figure can be in — one per rule, plus the axes the old matrix could
 * not reach: a correction to ZERO, a reconciliation that COINCIDES with the tallies, and a
 * correction on a load that was never reconciled.
 *
 * `cameras`, `reconciled` and `reconciled, coinciding` deliberately share the SAME tallies —
 * two cameras that both counted 5 — so a surface calling the reconciled figure "the higher
 * of them" is calling 6 the higher of 5 and 5. A fixture where the tallies differed would
 * have let round 4's major pass.
 */
const STATES: State[] = [
  {
    name: 'session',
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
    name: 'cameras',
    rule: 'cameras',
    load: detail({
      id: 2,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      per_camera: cams,
      consolidated: AGREE,
      reconciled: null,
      events,
    }),
    figure: 5,
  },
  {
    name: 'reconciled',
    rule: 'reconciled',
    load: detail({
      id: 3,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      per_camera: cams,
      consolidated: AGREE,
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
    // SAC-119's new axis, and instance 7's only visible state. Two cameras that each counted
    // 5, reconciling to 5 — every sack seen by both, nothing seen by one alone. The GOOD
    // case, and the one where "which is neither camera's own total" is false.
    name: 'reconciled coinciding with both tallies',
    rule: 'reconciled',
    load: detail({
      id: 5,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      per_camera: cams,
      consolidated: AGREE,
      reconciled: reconciled({
        net: 5,
        corroborated: 5,
        single_camera: 0,
        note: '5 sacks put on, counted once each across 2 cameras. Both cameras saw 5.',
      }),
      events,
    }),
    figure: 5,
  },
  {
    name: 'correction',
    rule: 'correction',
    load: detail({
      id: 4,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      corrected_net: 7,
      per_camera: cams,
      consolidated: AGREE,
      reconciled: reconciled({ net: 6, corroborated: 4, single_camera: 2 }),
      events,
    }),
    figure: 7,
  },
  {
    // A correction TO ZERO. `countRule` reads `corrected_net !== null`, and a truthy check
    // there — `if (load.corrected_net)` — would call this load `reconciled` and let a screen
    // explain a figure a person set to 0 by hand as a reconciliation across two cameras.
    // Nothing pinned that.
    name: 'correction to zero',
    rule: 'correction',
    load: detail({
      id: 6,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      corrected_net: 0,
      per_camera: cams,
      consolidated: AGREE,
      reconciled: reconciled({ net: 6, corroborated: 4, single_camera: 2 }),
      events,
    }),
    figure: 0,
  },
  {
    // SAC-119 round 2, and the ticket's third named unpinned behaviour. A correction on a
    // cross-checked load that was never RECONCILED: two cameras, `corrected_net` set,
    // `reconciled` null. Three production paths reach it, each read off the server rather
    // than supposed: a load finalised before SAC-117, because `_reconcile_cameras` runs only
    // at finalisation and nothing back-fills; a load reopened by re-association, which NULLs
    // both reconciliation columns and leaves the per-camera tallies standing
    // (`session_store.py:158-159`); and a reconciliation that raised, which is logged and
    // swallowed so the load finalises with the columns still NULL (`:194-195`). Both
    // correction states above carry a reconciliation, so the false arm of the ternary at
    // `PerCameraBuildUp.tsx:221-223` — the "dangling *this figure*" fix, which exists for
    // exactly this state — was rendered by nothing in the suite, and collapsing that ternary
    // to its reconciled arm passed all 470 tests.
    name: 'correction, unreconciled',
    rule: 'correction',
    load: detail({
      id: 8,
      net_count: 10,
      started_at: ts(0),
      ended_at: ts(180_000),
      corrected_net: 7,
      per_camera: cams,
      consolidated: AGREE,
      reconciled: null,
      events,
    }),
    figure: 7,
  },
]

/**
 * The LIST payload — instance 9's axis, and one no per-load fixture above can stand in for.
 *
 * A `SessionSummary` carries no `per_camera`, no `consolidated` and no `reconciled`, so a
 * surface that asks `countedByCameras` for "what the cameras counted" gets `net_count` — on
 * a two-camera load the SUM of both cameras' events. 77 for a truck that took 40. Every
 * figure a list surface prints has to be `final_count` or nothing.
 */
const LIST_ROW: SessionSummary = load({
  id: 7,
  loaded_count: 77,
  removed_count: 0,
  net_count: 77,
  corrected_net: 40,
})

// ── the census ─────────────────────────────────────────────────────────────

interface Surface {
  /** The module path under `frontend/src`, as the scan below sees it. */
  file: string
  /** What it reports. */
  what: string
  /** Checked by this file — rendered here, or exercised by every fixture here in the case
   *  of the two modules that resolve rather than render — or the test file that covers it. */
  rendered: 'here' | string
}

/**
 * EVERY surface in `frontend/src` that renders, formats or explains a load's count.
 *
 * Assembled by reading each file, not from memory. `no surface exists outside the census`
 * below re-derives the set from the source tree on every run and fails if the two disagree,
 * which is what makes this list a bound rather than a note.
 */
export const SURFACES: Surface[] = [
  {
    file: 'format.ts',
    what: 'the figure resolvers and `countRule` itself — every state below goes through it',
    rendered: 'here',
  },
  {
    file: 'components/LoadTable.tsx',
    what: 'the count column and the corrected pill',
    rendered: 'here',
  },
  {
    file: 'components/LiveLoadCard.tsx',
    what: "a running load's figure on the dashboard",
    rendered: 'here',
  },
  {
    file: 'components/PerCamera.tsx',
    what: "the cross-check pane and the server's gap sentence",
    rendered: 'here',
  },
  {
    file: 'components/PerCameraBuildUp.tsx',
    what: 'per-camera build-up and the correction sentence',
    rendered: 'here',
  },
  { file: 'components/LoadDialogs.tsx', what: 'the correction dialog', rendered: 'here' },
  {
    file: 'components/LoadActions.tsx',
    what: '`finishedWords`, the toast a finished load gets',
    rendered: 'here',
  },
  {
    file: 'components/Caveats.tsx',
    what: 'the pills and sentences that qualify a count',
    rendered: 'here',
  },
  {
    file: 'pages/Settings.tsx',
    what: 'the cross-check panel — explains the rule with NO load in hand',
    rendered: 'here',
  },
  {
    file: 'api/client.ts',
    what: 'the payload types, and what `final_count` is documented to be, for every fixture here',
    rendered: 'here',
  },
  {
    file: 'components/CameraTile.tsx',
    what: "the running load's figure on a camera tile",
    rendered: 'cameras.test.tsx',
  },
  {
    file: 'hooks/useLoads.ts',
    what: 'the live socket patch — it rewrites `final_count` and `net_count` on a row',
    rendered: 'loads.test.tsx',
  },
  {
    // `attachedTallies` has one caller in `frontend/src`: `pages/LoadDetail.tsx`, which
    // imports it at `:46`, calls it at `:237` and hands the padded rows to `PerCameraBuildUp`
    // at `:526`, so that a camera which counted nothing shows on a load's per-camera panel as
    // a zero rather than as an absence. `dashboard.test.tsx` never touches it — this pointer
    // said it did for a round, unchecked. It is exercised directly in `format.test.ts:29`.
    file: 'yard.ts',
    what: "the silent-camera placeholder tally a load's per-camera panel is padded with",
    rendered: 'format.test.ts',
  },
  {
    // SAC-119 round 2. The per-loading-point twin of `pages/Dashboard.tsx`, rendered by
    // `pages/CameraDetail.tsx:372`. It renders `Sacks today` (`:57`, `:59`), `Average a
    // truck` (`:72`, `:74`), `versusUsual` (`:101`) and the week bars (`:105-113`) — four
    // count surfaces — and it escaped the derivation entirely: none of the eleven per-load
    // tokens, no claim phrase. `sacks_today`/`avg_per_load` in `RESOLVERS` now reach it.
    file: 'components/TodayHere.tsx',
    what: "today's totals, the average a truck takes and the week bars, at ONE loading point",
    rendered: 'cameras.test.tsx',
  },
  {
    // The weaker case, included rather than argued away. `BarChart` resolves nothing and
    // explains nothing — it prints whatever figures it is handed — but `:50` writes each one
    // into the DOM as text and `:48` writes `N sacks` into the tooltip, and the figures it
    // is handed are a load's: the per-camera build-up bars (`PerCameraBuildUp.tsx:241`), the
    // pace chart (`pages/LoadDetail.tsx:417`), and the week bars on both `TodayHere.tsx:105`
    // and `pages/Dashboard.tsx:184`. A surface that FORMATS a load's count is in the census
    // by this file's own header. It holds no token and no phrase, so the derivation cannot
    // reach it — it is here by reading, and a census that only ever grew by derivation would
    // never have it. `dashboard.test.tsx` renders it directly three times (`:626`, `:636`,
    // `:647`), which is why the pointer is there and not `here`.
    file: 'components/BarChart.tsx',
    what: 'every count drawn as a bar, and the `N sacks` tooltip beside it',
    rendered: 'dashboard.test.tsx',
  },
  {
    file: 'pages/LoadDetail.tsx',
    what: "a load's own page: headline, count sheet, pace chart",
    rendered: 'loads.test.tsx',
  },
  {
    file: 'pages/Loads.tsx',
    what: 'the history table and its day totals',
    rendered: 'loads.test.tsx',
  },
  {
    file: 'pages/Dashboard.tsx',
    what: "today's totals and the last five loads",
    rendered: 'dashboard.test.tsx',
  },
  {
    file: 'pages/CameraDetail.tsx',
    what: "one camera's loads and their figures",
    rendered: 'cameras.test.tsx',
  },
]

describe('the census is a list, and nothing counts outside it', () => {
  it('names a surface for every instance the review rounds found', () => {
    const files = SURFACES.map((s) => s.file)
    for (const file of [
      'pages/LoadDetail.tsx', // instances 1 and 3
      'components/PerCamera.tsx', // instance 2
      'pages/CameraDetail.tsx', // instance 4
      'components/LoadDialogs.tsx', // instance 5
      'components/PerCameraBuildUp.tsx', // instance 7's frontend neighbour
      'pages/Settings.tsx', // instance 8
      'components/LoadTable.tsx', // instance 9
    ])
      expect(files).toContain(file)
  })

  it('no surface exists outside the census', () => {
    // THE BOUND, and the thing the previous version claimed and did not have. A module under
    // `frontend/src` is a surface when it does either of the two things this family goes
    // wrong at: it RESOLVES a load's figure (it touches a resolver in `format.ts` or one of
    // the raw count fields), or it EXPLAINS one (it carries a phrase from the vocabulary).
    // Both sets are re-derived from the source tree on every run, so a tenth instance fails
    // HERE, on the commit that writes it, rather than on a mill.
    const speaking = MODULE_PATHS.filter((rel) => {
      const text = MODULES[rel]
      const lower = text.toLowerCase()
      return (
        RESOLVERS.some((token) => text.includes(token)) ||
        RULES.flatMap((rule) => CLAIMS[rule]).some((phrase) => lower.includes(phrase.toLowerCase()))
      )
    })
    // Non-empty, because a scan that silently matched nothing would pass this for the wrong
    // reason — which is the exact failure mode of the enumeration this replaces.
    expect(MODULE_PATHS.length).toBeGreaterThan(20)
    expect(speaking.length).toBeGreaterThan(10)
    const censused = SURFACES.map((surface) => surface.file)
    for (const rel of speaking)
      expect(censused, `${rel} reports or explains a count and is not in SURFACES`).toContain(rel)
  })

  it('every censused surface is a file that exists', () => {
    // The other direction: SURFACES cannot be padded with names to satisfy the scan above.
    for (const surface of SURFACES)
      expect(MODULE_PATHS, `SURFACES names ${surface.file}, which is not a module`).toContain(
        surface.file,
      )
  })

  it('every surface not rendered here names a test file that exists', () => {
    for (const surface of SURFACES.filter((s) => s.rendered !== 'here'))
      expect(TEST_FILES, `${surface.file} points at a test file that is not there`).toContain(
        surface.rendered,
      )
  })

  it('the four rules each have a vocabulary, and no phrase belongs to two rules', () => {
    const all = RULES.flatMap((rule) => CLAIMS[rule])
    expect(RULES).toEqual(['correction', 'reconciled', 'cameras', 'session'])
    for (const rule of RULES) expect(CLAIMS[rule].length).toBeGreaterThan(0)
    expect(new Set(all).size).toBe(all.length)
  })
})

// ── the arithmetic ─────────────────────────────────────────────────────────

describe('the figure every surface shows is the figure the rule produced', () => {
  it.each(STATES)('countRule says $rule on a $name load, and the resolvers agree', (state) => {
    expect(countRule(state.load)).toBe(state.rule)
    expect(loadCount(state.load)).toBe(state.figure)
    // `countedByCameras` is the figure a correction is made AGAINST, so on a corrected load
    // it is the cameras' figure and not the correction — the one deliberate divergence.
    //
    // Written out of the fixture's own raw fields rather than out of the function under
    // test, and in the server's rank order: the reconciliation where there is one, else the
    // cross-check, else the session's own net. This read `?? 0`, which assumed every
    // correction state carries a reconciliation — true of the two that existed, false of
    // `correction, unreconciled`, and a 0 there would have been asserted as correct.
    expect(countedByCameras(state.load)).toBe(
      state.rule === 'correction'
        ? (state.load.reconciled?.net ?? state.load.consolidated?.count ?? state.load.net_count)
        : state.figure,
    )
  })

  it.each(STATES)('the put-on pair reconciles with the figure on a $name load', ({ load }) => {
    const pair = putOnTakenOff(load)
    if (pair.loaded === null || pair.removed === null) return
    expect(pair.loaded - pair.removed).toBe(countedByCameras(load))
  })

  it('a correction to zero is a correction, not the rule underneath it', () => {
    // The mutation this pins: `countRule` reading `if (load.corrected_net)` instead of
    // `!== null`. 0 is falsy, so the load would resolve as `reconciled` and every surface
    // would explain a hand-entered 0 as a reconciliation across two cameras.
    const zero = STATES.find((state) => state.name === 'correction to zero')
    expect(zero?.load.corrected_net).toBe(0)
    expect(countRule(zero!.load)).toBe('correction')
    expect(loadCount(zero!.load)).toBe(0)
  })
})

// ── the surfaces, rendered ─────────────────────────────────────────────────

describe('no surface describes a rule that did not produce its figure', () => {
  it.each(STATES)('the per-camera build-up, on a $name load', ({ rule, name, load }) => {
    render(<PerCameraBuildUp load={load} />)
    expectNothingForbidden(rule, `PerCameraBuildUp (${name})`, document.body.textContent ?? '')
  })

  it.each(STATES)('the cross-check pane, on a $name load', ({ rule, name, load }) => {
    render(<PerCameraPane per_camera={load.per_camera} consolidated={load.consolidated} />)
    expectNothingForbidden(rule, `PerCameraPane (${name})`, document.body.textContent ?? '')
  })

  it.each(STATES)('the correction dialog, on a $name load', ({ rule, name, load }) => {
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
    expectNothingForbidden(rule, `CorrectCountDialog (${name})`, document.body.textContent ?? '')
  })

  it.each(STATES)('the loads table, on a $name load', ({ rule, name, load }) => {
    mount(<LoadTable rows={[load]} areas={[area()]} onOpen={() => {}} />)
    expectNothingForbidden(rule, `LoadTable (${name})`, renderedTextWithTitles())
  })

  it.each(STATES)('the live load card, on a $name load', ({ rule, name, load }) => {
    mount(
      <LiveLoadCard
        load={load}
        pointName="Main gate"
        camera={camera()}
        camerasCounting={load.per_camera.length}
        onOpenCamera={() => {}}
        onFinish={() => {}}
      />,
    )
    expectNothingForbidden(rule, `LiveLoadCard (${name})`, renderedTextWithTitles())
  })

  it.each(STATES)('the caveat pills and sentences, on a $name load', ({ rule, name, load }) => {
    render(
      <>
        <LoadCaveats load={load} />
        <LoadCaveatPills load={load} />
        <CountIntegrity load={load} />
      </>,
    )
    expectNothingForbidden(rule, `Caveats (${name})`, renderedTextWithTitles())
  })

  it.each(STATES)('the finished-load toast, on a $name load', ({ rule, name, load, figure }) => {
    const words = finishedWords(load, 'Main gate')
    expectNothingForbidden(rule, `finishedWords (${name})`, words)
    expect(words).toContain(`${nfmt(figure)} sacks saved`)
  })
})

/** Rendered text plus every `title` attribute — a tooltip is a surface too, and instance 9
 *  lived in one, invisible to `textContent`. */
function renderedTextWithTitles(): string {
  const titles = [...document.querySelectorAll('[title]')].map((el) => el.getAttribute('title'))
  return `${document.body.textContent ?? ''} ${titles.join(' ')}`
}

// ── the axes the old matrix could not reach ────────────────────────────────

describe('a surface with no load in hand', () => {
  it('the Settings cross-check panel does not claim the superseded rule', async () => {
    // Instance 8. This panel explains the cross-check for a LOADING POINT, so no fixture in
    // `STATES` can reach it — and it said "the higher figure is the load", which is what the
    // reconciliation replaced. With no load in hand it may describe the standing rule and
    // nothing else, so both superseded-rule and correction vocabularies are forbidden.
    fakeApi({
      '/api/areas': [area({ id: 1, name: 'Bay 1' })],
      '/api/cameras': [
        camera({ id: 1, name: 'Cam A', area_id: 1, counts_sacks: true }),
        camera({ id: 2, name: 'Cam B', area_id: 1, counts_sacks: true, is_primary: false }),
      ],
    })
    mount(<Settings />)
    await screen.findByText('Where the count is cross-checked')
    const text = (document.body.textContent ?? '').toLowerCase()
    expect(text).toContain('each sack is matched across them and counted once')
    for (const phrase of [...CLAIMS.cameras, ...CLAIMS.correction])
      expect(text, `Settings printed "${phrase}"`).not.toContain(phrase.toLowerCase())
  })
})

describe('a correction on a load that was never reconciled', () => {
  // The ticket's third named unpinned behaviour: *"the 'dangling **this figure**' fix is
  // untested"*. `PerCameraBuildUp` prints one of two correction sentences (`:221-223`), and
  // the shorter one exists because on an UNRECONCILED load the panel draws per-camera charts
  // and no combined number — "neither this figure nor either camera's" would then point at
  // nothing on the panel. Both correction states in `STATES` carried a reconciliation until
  // the state above was added, so the false arm was rendered by no test in the suite:
  // collapsing the ternary to its reconciled arm passed all 470 of them.
  //
  // The forbidden-phrase check cannot catch this on its own. "so neither this figure nor
  // either camera's is being used" claims no OTHER rule — it is the correction's own
  // sentence, with a referent that is not there — so the wording has to be asserted.
  const buildUpText = (name: string): string => {
    const state = STATES.find((candidate) => candidate.name === name)
    expect(state, `STATES has no ${name} load`).toBeTruthy()
    render(<PerCameraBuildUp load={state!.load} />)
    return document.body.textContent ?? ''
  }

  it('names the cameras and points at no figure', () => {
    const text = buildUpText('correction, unreconciled')
    expect(text).toContain(
      'This load\u2019s count is a correction entered by hand, ' +
        'so neither camera\u2019s figure is being used.',
    )
    expect(text, 'the panel said "this figure" with no figure on it').not.toContain('this figure')
    expectNothingForbidden('correction', 'PerCameraBuildUp (correction, unreconciled)', text)
  })

  it('and a reconciled correction still gets the sentence that does point at one', () => {
    // The other direction, so "delete the branch" is not a way to pass the test above.
    expect(buildUpText('correction')).toContain(
      'This load\u2019s count is a correction entered by hand, ' +
        'so neither this figure nor either camera\u2019s is being used.',
    )
  })
})

describe('a surface with only the list payload in hand', () => {
  it('the loads table prints no figure the list payload cannot support', () => {
    // Instance 9. `net_count` on a two-camera load is the SUM of both cameras' events, and
    // the corrected pill's tooltip printed it as "Counted 77". A `SessionSummary` carries no
    // per-camera evidence, so the only figure a list surface may print is `final_count`.
    expect(LIST_ROW.net_count).toBe(77)
    expect(LIST_ROW.final_count).toBe(40)
    mount(<LoadTable rows={[LIST_ROW]} areas={[area()]} onOpen={() => {}} />)
    const text = renderedTextWithTitles()
    expect(text).toContain('40')
    expect(text, 'the loads table printed the session net as a count').not.toContain('77')
    expectNothingForbidden('correction', 'LoadTable (list payload)', text)
  })

  it('the corrected pill still says a correction is in force', () => {
    mount(<LoadTable rows={[LIST_ROW]} areas={[area()]} onOpen={() => {}} />)
    expect(screen.getByText('corrected')).toBeTruthy()
  })
})

describe('the correction dialog offers the figure the operator is about to type over', () => {
  it.each(STATES)('on a $name load', ({ load }) => {
    // Not the session net, which on a two-camera load is the SUM of both cameras' events —
    // offering 10 for a truck that took 6 invites a correction to a figure nothing counted.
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
  })
})
