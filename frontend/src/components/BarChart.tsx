/**
 * A row of bars, each with its own figure written above it.
 *
 * Printed, not hovered. A wall display and a phone both have no pointer, and a chart you
 * have to interrogate is a chart nobody reads — so the number is in the DOM as text next
 * to the bar it belongs to, always, and the `title` is an extra rather than the only way
 * to learn what a bar says.
 *
 * The bar height is capped at 88% of the box so the number has room and the tallest bar
 * is not clipped by the top of the card.
 */

export interface Bar {
  value: number
  /** What day (or slice) this is. Goes into the tooltip; the figure is already visible. */
  label?: string
  /** The bar that is "now" — today, or the load being counted. */
  highlight?: boolean
}

import { nfmt } from '../format'

export function BarChart({
  bars,
  height,
  few = false,
}: {
  bars: Bar[]
  /** The prototype sets this per chart: 104px on the front page, 74px in a point's
   *  card, 210px for the full-width pace chart. */
  height?: number
  /** Few bars in a wide card: bound the CHART, not the bar, or the row ends in a
   *  ragged gap. */
  few?: boolean
}) {
  // Scaled against the tallest bar, and never against 0 — a day when nothing was loaded
  // is a flat row of minimum-height bars reading "0", not a division by zero.
  const top = Math.max(...bars.map((b) => b.value), 1)
  return (
    <div
      className={`spark${few ? ' spark--few' : ''}`}
      style={height ? { height: `${height}px` } : undefined}
    >
      {bars.map((bar, i) => (
        <div
          key={i}
          className={`bar${bar.highlight ? ' hi' : ''}`}
          title={bar.label ? `${bar.label}: ${nfmt(bar.value)} sacks` : undefined}
        >
          <span className="bar-n num">{nfmt(bar.value)}</span>
          <i style={{ height: `${Math.max(5, Math.round((bar.value / top) * 88))}%` }} />
        </div>
      ))}
    </div>
  )
}
