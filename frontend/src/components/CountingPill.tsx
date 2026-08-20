/**
 * FS-709 — the pill on a load that is open: whether the count on screen is current, and if
 * not, when it was last true.
 *
 * This is the one place on a card that makes a claim about time, so it is the place that
 * stops making it. FS-709 is a timestamp and not a warning, which is why there is no tone
 * here for alarm.
 *
 * This is a timestamp, not a warning. "142 sacks, now" and "142 sacks, as of four minutes
 * ago" are two different facts, and a count that has stopped arriving while still labelled
 * `Counting now` is the screen stating the first one when the second is true. Nothing here
 * judges how good the number is — no colour for alarm, no exclamation, no banner — and the
 * number itself never leaves the screen: it is the last count that really happened.
 *
 * The signal comes from `LiveContext`, which already distinguishes an open socket that has
 * stopped delivering (`silent`) from one that has closed. The server pings every 10 s whether
 * or not anything is happening, so silence there is a measurable fact rather than a guess —
 * and no second mechanism is invented here.
 *
 * `last_count_at` is written in the same transaction as the count, so the age shown is the
 * age of the figure beside it. When nothing has been counted yet there is no age to state,
 * and it says that instead of implying one.
 */

import { dur, minutesSince } from '../format'
import { useNow } from '../hooks/useNow'
import { useLive } from '../ws/LiveContext'
import { Pill } from './ui'

export function CountingPill({
  lastCountAt,
  /** What the pill says while counts are arriving. The prototype uses "Counting now" on the
   *  live card and "Counting" in the tighter rows; the quiet wording is the same everywhere. */
  label = 'Counting',
  /**
   * Announce the change to a screen reader.
   *
   * On for the one prominent pill per screen — the live card, and a camera's open-load card.
   * A sighted user learns the feed has gone quiet from the dot stopping; without this, the
   * product's only honesty signal is the one thing assistive technology never hears. Off for
   * the compact pills in lists and tiles, which repeat the same fact and would say it three
   * times over.
   */
  announce = false,
}: {
  lastCountAt: string | null
  label?: string
  announce?: boolean
}) {
  const { state } = useLive()
  const now = useNow(30_000)

  if (state === 'open')
    return (
      <Pill tone="live" beat announce={announce}>
        {label}
      </Pill>
    )

  // Neutral, and the dot stops moving: the count is not being contradicted, it has simply
  // stopped being current.
  return (
    <Pill tone="off" dot announce={announce}>
      {lastCountAt ? `Last count ${dur(minutesSince(lastCountAt, now))} ago` : 'No count yet'}
    </Pill>
  )
}
