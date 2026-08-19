/**
 * The four ticks: what this camera, or this load, should count.
 *
 * A tick is not a filter on a report — a category that is off is not detected, drawn or
 * counted at all — so the wording is "what to count" rather than "what to show", and the
 * grid refuses to be emptied silently: the caller shows the warning and disables its
 * action, because a load counting nothing is a load that will finish at zero and look like
 * a failure.
 */

import { CATEGORIES, type CategoryKey } from '../categories'

export function WhatToCount({
  chosen,
  onToggle,
  disabled = false,
}: {
  chosen: CategoryKey[]
  onToggle: (key: CategoryKey, next: boolean) => void
  disabled?: boolean
}) {
  return (
    <div className="checks">
      {CATEGORIES.map((category) => {
        const on = chosen.includes(category.key)
        return (
          <label
            className="check"
            key={category.key}
            data-on={on}
            aria-disabled={disabled || undefined}
            title={category.hint}
          >
            <input
              type="checkbox"
              checked={on}
              disabled={disabled}
              onChange={(e) => onToggle(category.key, e.target.checked)}
            />
            <span>{category.label}</span>
          </label>
        )
      })}
    </div>
  )
}

/** The sentence shown when every tick is off. Stated in one place because three screens
 *  say it and they must say the same thing. */
export const NOTHING_TICKED = 'Nothing ticked — a load has to count at least one thing.'
