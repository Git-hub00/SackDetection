/**
 * Words and arithmetic, in one place.
 *
 * Every screen goes through these. That is the point: the prototype was built on the
 * rule that two figures answering the same question must be the same arithmetic over the
 * same rows, because two numbers that disagree are both doubted. The same applies to
 * wording — a "load" is one truck being filled and a "loading point" is a place at the
 * mill where that happens, and a screen that invented its own words would leave two
 * names for one thing.
 */

import type { CountEvent, PerCameraCount, SessionDetail, SessionSummary } from './api/client'

/** Indian digit grouping, as the prototype. */
export const nfmt = (n: number): string => n.toLocaleString('en-IN')

/** A figure that may not exist. Never `0` for "unknown" — the two are opposite claims
 *  and 0 is the more confident of them. */
export const figure = (value: number | null | undefined, absent: string): string =>
  value === null || value === undefined ? absent : nfmt(value)

export const hhmm = (iso: string | null): string => {
  if (!iso) return '—'
  const d = new Date(iso)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

/** Whole days between that timestamp's local day and today. 0 = today. */
export function dayIndex(iso: string | null, now: Date = new Date()): number {
  if (!iso) return 0
  const then = new Date(iso)
  const a = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const b = new Date(then.getFullYear(), then.getMonth(), then.getDate()).getTime()
  return Math.round((a - b) / 86_400_000)
}

export const dayLabel = (d: number): string =>
  d === 0 ? 'Today' : d === 1 ? 'Yesterday' : `${d} days ago`

/** '19 Aug' — a day the operator can match against a paper register. */
export const dayShort = (d: number, now: Date = new Date()): string => {
  const t = new Date(now)
  t.setDate(t.getDate() - d)
  return t.toLocaleDateString('en-IN', { day: '2-digit', month: 'short' })
}

/** '2026-08-19' (the `week` array's shape) rendered the same way. */
export const isoDayShort = (isoDay: string): string => {
  const [y, m, d] = isoDay.split('-').map(Number)
  if (!y || !m || !d) return isoDay
  return new Date(y, m - 1, d).toLocaleDateString('en-IN', { day: '2-digit', month: 'short' })
}

export const dur = (m: number): string =>
  m >= 60 ? `${Math.floor(m / 60)} hr ${m % 60} min` : `${m} min`

/** Minutes a load has been running. At least 1, so a load that just started does not
 *  read as having taken no time at all. */
export const minutesSince = (iso: string | null, now: number = Date.now()): number =>
  iso ? Math.max(1, Math.round((now - new Date(iso).getTime()) / 60_000)) : 1

export const addMins = (start: string | null, m: number): string => {
  if (!start) return '—'
  const d = new Date(start)
  d.setMinutes(d.getMinutes() + m)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

/** Whole minutes a finished load took, or null while it is open. `duration_s` is the
 *  database's own figure; recomputing it here from the timestamps would give a second
 *  answer to a question that already has one. */
export const loadMinutes = (load: SessionSummary): number | null =>
  load.duration_s === null ? null : Math.max(1, Math.round(load.duration_s / 60))

export const plural = (n: number, one: string, many = `${one}s`): string =>
  `${n} ${n === 1 ? one : many}`

/**
 * The number of sacks on a load. **Everything** goes through this: the table, the day
 * totals, the charts, the count sheet.
 *
 * It is the server's `final_count` — one function there resolves a correction, then the
 * cross-check across the cameras that watched this truck, then the session's own net. The
 * frontend does not re-derive that ranking: two implementations of one rule eventually
 * disagree, and the screen is the one that gets believed.
 *
 * The fallback below is for a response that predates the field, and follows the same order
 * rather than inventing a second one.
 *
 * A correction that reached the load's own page but not the day total would leave two
 * numbers on two screens with no way to tell which to trust, and the whole point of a
 * correction is to end that doubt rather than move it.
 */
export function loadCount(load: SessionSummary | SessionDetail): number {
  if (load.final_count !== undefined && load.final_count !== null) return load.final_count
  if (load.corrected_net !== null) return load.corrected_net
  const consolidated = (load as SessionDetail).consolidated
  return consolidated ? consolidated.count : load.net_count
}

/**
 * What the cameras counted on this load, before any correction.
 *
 * The cross-check where there was one, the session's own net otherwise — and never the raw
 * session net on a load two cameras counted, because both cameras commit their events into it
 * and it is then the sum of what each saw. A truck carrying 40 watched by cameras that saw 40
 * and 37 has a session net of 77, and 77 is not a number about that truck.
 *
 * Distinct from `loadCount`, which includes a correction. This is the figure a correction is
 * made AGAINST, so it must be what the cameras produced rather than what somebody has already
 * changed it to.
 */
/**
 * WHICH RULE produced this load's figure — the client's mirror of the server's
 * `resolve_load_count().source`.
 *
 * Exists because five review rounds of SAC-117 found the same defect nine times: a surface
 * that shows the right NUMBER and then describes it by the wrong RULE. "Using the higher: a
 * camera misses a sack" printed under a reconciled figure neither camera reported; "the
 * higher of two cameras that agree" in the correction dialog over a figure that was 6 when
 * both cameras said 5. The number was fixed each time and the sentence was left.
 *
 * A screen that wants to explain the figure must ask THIS, not infer the rule from whichever
 * field it happens to be reading.
 *
 * **This docstring used to end "so the seventh instance fails a test instead of reaching a
 * mill". Instance 7 reached the mill.** `_consolidate`'s reconciled clause ended ", which is
 * neither camera's own total" about a figure that WAS both cameras' total, and it travelled
 * verbatim into the downloadable archive manifest; instances 8 and 9 were found in the same
 * round. The enumeration that was supposed to stop them rendered two components and had no
 * list of surfaces at all. SAC-119 is the fix: the census
 * (`__tests__/count-surfaces.test.tsx` with `backend/tests/test_count_surfaces.py`) re-derives
 * the surface list from the source tree on every run, so a tenth instance fails on the commit
 * that writes it rather than after it ships.
 */
export type CountRule = 'correction' | 'reconciled' | 'cameras' | 'session'

export function countRule(load: SessionSummary | SessionDetail): CountRule {
  const detail = load as SessionDetail
  if (load.corrected_net !== null && load.corrected_net !== undefined) return 'correction'
  if (detail.reconciled) return 'reconciled'
  if (detail.consolidated) return 'cameras'
  return 'session'
}

export function countedByCameras(load: SessionSummary | SessionDetail): number {
  // SAC-117. The reconciled figure first, because it is what `final_count` is and what the
  // headline shows. Reading the highest tally here while the headline read the
  // reconciliation put two different numbers on one page — 42 in the headline beside 40
  // against "Counted" — and a page that disagrees with itself about a count is worse than a
  // page with the wrong number on it, because neither figure can be trusted afterwards.
  const detail = load as SessionDetail
  if (detail.reconciled) return detail.reconciled.net
  return detail.consolidated ? detail.consolidated.count : load.net_count
}

/**
 * How many sacks went on, and how many came back off — for THIS TRUCK.
 *
 * On a load one camera counted, that is the session's own pair and always has been. On a
 * cross-checked load it is the winning camera's own pair, because the session columns are then
 * the sum of every camera's events: 77 put on for a truck that took 40, which under a headline
 * of 40 asserts that 37 sacks came back off a truck nothing came off.
 *
 * The pair always reconciles with the figure above it: `loaded - removed` is that camera's net,
 * which is the load's count. Where two cameras tie for highest, the first is used — they agree
 * on the net by definition of a tie, so the sentence still adds up, and both are real
 * observations rather than an average of two.
 *
 * The session columns are left exactly as they are; they mean what they mean.
 */
export function putOnTakenOff(load: SessionSummary | SessionDetail): {
  /** Null when no pair can be stated that reconciles with the load's count. */
  loaded: number | null
  removed: number | null
  /** The camera the pair belongs to, or null when it is the session's own. */
  camera: string | null
} {
  // SAC-117. On a reconciled load the pair comes from the reconciliation, not from a
  // camera: `loaded` and `removed` there are DISTINCT sacks on and off, so the sentence
  // "N put on, M taken off" adds up to the count printed above it. Taking the winning
  // camera's own pair instead produced "40 put on, 0 taken off" under a headline of 42,
  // and this function exists precisely to stop a pair that does not reconcile with the
  // figure it sits beside.
  const reconciled = (load as SessionDetail).reconciled
  if (reconciled) return { loaded: reconciled.loaded, removed: reconciled.removed, camera: null }
  const highest = countingCamera(load)
  if (highest && highest.loaded_count !== undefined && highest.removed_count !== undefined)
    return { loaded: highest.loaded_count, removed: highest.removed_count, camera: highest.camera_name }
  // A cross-checked load whose winning camera carries no pair — a payload from before those
  // two fields existed — has NO pair that reconciles with the figure above it. It used to
  // fall back to the session's own columns, which on a cross-checked load are the sum of
  // every camera: exactly the "77 put on for a truck that took 40" this function's docstring
  // was written to prevent, produced by its own guard.
  //
  // So it withholds instead. Nulls rather than a third number, because every caller renders
  // this beside the count and a silent zero would read as "nothing was taken off" — a claim,
  // where absence is the truth.
  if (highest) return { loaded: null, removed: null, camera: highest.camera_name }
  return { loaded: load.loaded_count, removed: load.removed_count, camera: null }
}

/**
 * The one camera whose observations ARE this truck's count, or null when the load has no
 * cross-check and the session's own rows are the answer.
 *
 * Extracted so the pair above, the pace chart and the count sheet cannot pick different
 * winners. Where two cameras tie, the first is used — the same choice `putOnTakenOff`
 * has always made, and by definition of a tie the net is the same either way.
 */
export function countingCamera(load: SessionSummary | SessionDetail): PerCameraCount | null {
  const detail = load as SessionDetail
  if (!detail.consolidated) return null
  return detail.per_camera?.find((row) => row.is_highest) ?? null
}

/**
 * The count events that ARE this truck's count, in the order they were stored.
 *
 * On a load one camera counted, every event — which is what it has always been. On a
 * CROSS-CHECKED load, only the winning camera's, because both cameras commit into the
 * same log: a truck that took 40, watched by cameras that saw 40 and 37, has 77 rows in
 * `events` and 77 is not a number about that truck.
 *
 * This exists because two surfaces enumerate the log rather than reading a total, and both
 * were stating 77 next to a headline of 40 — the pace chart's bars summed to 77 under
 * "40 put on", and the count sheet numbered sacks 1 to 77 under a header saying `put on,40`.
 * A sheet somebody checks against a gate register cannot list 37 sacks that were never
 * carried, and a chart drawn from a different set of rows than the figure beside it is two
 * answers to one question, which is the fault this module exists to prevent.
 *
 * **The winner's rows are an assertion, not a best effort.** They are checked against that
 * camera's own tally — `loaded_count` and `removed_count`, the two figures the sheet prints
 * as `put on` and `taken off` — and enumerated only where the two agree. `[]` otherwise, in
 * either direction, and the caller says the breakdown is unavailable.
 *
 * It used to fall back to EVERY event when the winner had no attributed rows, reasoning that
 * an empty chart "would read as 'nothing was counted', and that is a worse claim". Both
 * halves of that are spent. The fallback re-created the exact fault above: a cross-checked
 * load whose 79 events all carry `camera_id: null` — an upload or a catch-up replay, which
 * commits no per-camera tally (`services/events.py`) — numbered sacks 1 to 79 under a header
 * saying `put on,42`. And `mine.length > 0` could not see partial attribution at all: 20 of
 * the winner's 42 rows carrying its `camera_id` enumerated 20 and dropped 22 sacks out of the
 * sheet with nothing said. Meanwhile the empty state stopped being mute — `paceAbsence` has
 * a sentence for it and the sheet prints one — so silence is no longer what withholding
 * costs.
 *
 * A missing breakdown beside a correct total is a small loss. A breakdown that numbers sacks
 * the truck never carried, in the file whose whole purpose is to be checked against a paper
 * register, is a wrong answer with a stamp of authority on it.
 */
export function countingEvents(load: SessionDetail): CountEvent[] {
  const attributed = attributedToCounter(load)
  return attributed.agrees ? attributed.events : []
}

/**
 * True when this load has a count but no breakdown to enumerate: the winning camera's rows
 * and its own tally disagree, so `countingEvents` withholds them.
 *
 * For the wording, not the arithmetic. A caller has to tell "no per-sack rows were kept"
 * apart from "the rows that were kept cannot be squared with the total", because they are
 * different facts about the load and only one of them is about this camera. Answered through
 * the same resolver `countingEvents` uses, so a sheet cannot decide the question one way and
 * print rows chosen the other.
 */
export function countingEventsWithheld(load: SessionDetail): boolean {
  return !attributedToCounter(load).agrees
}

/**
 * The winning camera's rows, and whether they are all of them.
 *
 * `agrees` is true wherever there is no cross-check: the log IS the truck there, the
 * session's own rows are the answer, and no second camera's events are mixed into them. Only
 * a cross-checked load has a per-camera tally to be checked against, and only there was
 * anything ever wrong.
 */
function attributedToCounter(load: SessionDetail): { events: CountEvent[]; agrees: boolean } {
  const events = load.events ?? []
  const camera = countingCamera(load)
  if (!camera) return { events, agrees: true }
  const mine = events.filter((event) => event.camera_id === camera.camera_id)
  return { events: mine, agrees: matchesTally(camera, mine) }
}

/**
 * Do these rows come to what that camera says it counted?
 *
 * Each side against its own figure rather than one sum against the other: the sheet prints
 * `put on` and `taken off` as two numbers and numbers the sacks of the first, so 43 put on
 * against a tally of 42 on and 2 off has to fail — 44 rows being 44 rows does not make the
 * sheet's own header true.
 */
function matchesTally(camera: PerCameraCount, mine: CountEvent[]): boolean {
  // A payload from before these two fields existed — the shape `putOnTakenOff` guards for.
  // Nothing to check against, and "these are the winning camera's rows" is not a claim this
  // file will make on trust.
  if (camera.loaded_count === undefined || camera.removed_count === undefined) return false
  const rows = (type: CountEvent['type']) => mine.filter((event) => event.type === type).length
  return rows('LOAD') === camera.loaded_count && rows('REMOVE') === camera.removed_count
}

/** How the load came to exist, in the prototype's words. */
export const startedBy = (mode: string): string =>
  mode === 'MANUAL' ? 'Started by hand' : 'Automatic'

/**
 * How a load is written when it is named rather than described: `L-1042`.
 *
 * It is the row's own id with a prefix — nothing is made up and two screens cannot
 * disagree about which load is which. The operator needs something short to say out loud
 * and to find in a downloaded file name, and a bare integer beside other integers is not
 * it.
 */
export const loadRef = (id: number): string => `L-${id}`

/** A load is referred to by where and when. One place decides what "which load" looks
 *  like, so two screens cannot invent two names for the same truck. */
export const loadName = (pointName: string, startedAt: string | null): string =>
  `${pointName} · ${hhmm(startedAt)}`
