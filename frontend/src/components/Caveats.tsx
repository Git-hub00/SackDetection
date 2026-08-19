/**
 * What a load's count covers — the two facts that are not visible in the figure itself.
 *
 * These are the same category as the timestamp on a live count, not the category the product
 * owner banned. A footage gap and a truck that arrived already loaded are facts about **what
 * was watched**; a precision figure or a quality badge is a judgement about **how good the
 * counting is**. The first kind belongs on screen, stated plainly. A load with a gap in its
 * footage presenting as an ordinary load is the same failure as a frozen count presenting as
 * live.
 *
 * So: neutral, factual, in the furniture that is already there. No red, no banner, no
 * exclamation, and nothing about how wrong the number might be — a gap says what is missing,
 * and stops.
 *
 * One file so the words exist once. The table, the load's page, the camera screen and the
 * downloaded count sheet all say the same thing about the same load.
 */

import type { SessionSummary } from '../api/client'
import { Pill } from './ui'

/** Some window of the load went unwatched. */
export const GAP_SENTENCE = 'Some footage from this load is missing.'
export const GAP_SHORT = 'some footage missing'

/** The truck was carrying sacks before this load started, so they are not in the count. */
export const PREEXISTING_SENTENCE =
  'This truck already had sacks on it when the load started, so they are not in this count.'
export const PREEXISTING_SHORT = 'arrived with sacks'

export const hasCaveats = (load: SessionSummary): boolean =>
  load.has_unverified_gap || load.preexisting_sacks

/** Full sentences, for a load's own page. */
export function LoadCaveats({ load }: { load: SessionSummary }) {
  if (!hasCaveats(load)) return null
  return (
    <>
      {load.has_unverified_gap && <span className="stat-note">{GAP_SENTENCE}</span>}
      {load.preexisting_sacks && <span className="stat-note">{PREEXISTING_SENTENCE}</span>}
    </>
  )
}

/**
 * The same facts as pills, for a row in a table.
 *
 * A row for a load with a gap must not look identical to a clean one: somebody scanning a
 * day of loads will not open each one to find out, which is the whole reason the flag travels
 * on the list payload.
 */
export function LoadCaveatPills({ load }: { load: SessionSummary }) {
  if (!hasCaveats(load)) return null
  return (
    <>
      {load.has_unverified_gap && (
        <>
          {' '}
          <Pill tone="off">{GAP_SHORT}</Pill>
        </>
      )}
      {load.preexisting_sacks && (
        <>
          {' '}
          <Pill tone="off">{PREEXISTING_SHORT}</Pill>
        </>
      )}
    </>
  )
}
