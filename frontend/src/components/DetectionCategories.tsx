/**
 * SAC-41: the four checkboxes that decide what the AI looks for.
 *
 * The operator's requirement was emphatic and negative: an unticked category must be
 * ignored *completely* — not detected, not drawn, not counted. So this component does not
 * filter a display; it changes what the workers infer. Unticking Sack stops the ~750 ms
 * mill model from running at all, which is why unticking things makes the video faster
 * rather than merely quieter.
 *
 * Three things this screen has to be honest about, and each of them is a line of text
 * rather than something the reader is left to work out:
 *
 * 1. **A change is not instant.** The workers re-read the selection on a TTL (the server
 *    sends the number), so a tick takes a few seconds to reach them. A spinner that
 *    stopped the moment the request returned would imply the camera had already changed
 *    behaviour, and for a second or two it has not.
 *
 * 2. **Unticking Sack turns off automatic loads.** Load start/end rides on the mill
 *    model's vehicle class; no mill model, no automatic session. Discovering that when a
 *    load fails to open would be far worse than reading it here.
 *
 * 3. **Sacks and people are not counted the same way.** Said on the counters themselves
 *    (LiveCount), not here, because that is where the numbers are.
 *
 * The list of categories comes from the server. A hard-coded copy would let the backend
 * grow a fifth category that this screen could never show — countable and invisible.
 *
 * The selection is passed IN rather than fetched here, and that is the fix for a real
 * defect: while this panel held its own copy, ticking People updated the checkbox and left
 * the counters beside it unchanged, because they were reading a second, staler fetch of
 * the same value. Two surfaces deriving one fact independently is how they come to
 * disagree, and the one the operator is looking at is always the wrong one.
 */

import { useCallback, useState } from 'react'
import { api, type DetectionCategories as Categories } from '../api/client'
import { ErrorNote, Panel } from './common'

/** Operator-facing words. The API speaks in internal names; this is the one place they
 *  are translated, and an unknown name falls through to itself rather than vanishing —
 *  a category the server offers and this map has not heard of must still be tickable. */
const WORDS: Record<string, { label: string; hint: string; swatch: string }> = {
  sack: { label: 'Sacks', hint: 'counted as they are loaded', swatch: 'bg-ok' },
  human: { label: 'People', hint: 'each person counted once', swatch: 'bg-person' },
  vehicle: { label: 'Vehicles', hint: 'each vehicle counted once', swatch: 'bg-vehicleTint' },
  animal: { label: 'Animals', hint: 'each animal counted once', swatch: 'bg-animalTint' },
}

function words(name: string) {
  return WORDS[name] ?? { label: name, hint: '', swatch: 'bg-slate-500' }
}

export function DetectionCategories({
  data,
  error: loadError,
  onChanged,
}: {
  data: Categories | null
  error: string | null
  /** Called after a successful save so the owner can refresh everything that depends on
   *  the selection in one go. */
  onChanged: () => void
}) {
  const [saving, setSaving] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Held locally so the box responds to the click immediately. The value shown is
  // replaced by whatever the server says it stored, so an unknown or refused category
  // corrects itself rather than staying ticked on screen only.
  const [pending, setPending] = useState<string[] | null>(null)

  const selected = pending ?? data?.selected ?? []

  const toggle = useCallback(
    async (name: string) => {
      const next = selected.includes(name)
        ? selected.filter((c) => c !== name)
        : [...selected, name]
      setPending(next)
      setSaving(name)
      setError(null)
      try {
        const stored = await api.setDetectionCategories(next)
        setPending(stored.selected)
        onChanged()
      } catch (exc) {
        // Reverted, not left optimistic: a checkbox showing a state the server does not
        // have is the display lying about what the camera is doing.
        setPending(null)
        setError(exc instanceof Error ? exc.message : String(exc))
      } finally {
        setSaving(null)
      }
    },
    [selected, onChanged],
  )

  return (
    <Panel title="What to detect and count">
      <ErrorNote error={loadError} />
      <ErrorNote error={error} />

      <div className="grid gap-2 sm:grid-cols-2">
        {(data?.available ?? []).map((name) => {
          const { label, hint, swatch } = words(name)
          const on = selected.includes(name)
          return (
            <label
              key={name}
              className={`flex cursor-pointer items-center gap-3 rounded border px-3 py-2 ${
                on ? 'border-slate-600 bg-slate-800/60' : 'border-slate-800 bg-slate-900/40'
              }`}
            >
              <input
                type="checkbox"
                className="h-5 w-5 accent-info"
                checked={on}
                disabled={saving !== null}
                onChange={() => toggle(name)}
                aria-label={label}
              />
              <span className={`h-3 w-3 shrink-0 rounded-sm ${swatch}`} aria-hidden />
              <span className="min-w-0">
                <span className="block text-sm font-semibold text-slate-100">{label}</span>
                <span className="block text-xs text-slate-400">{hint}</span>
              </span>
            </label>
          )
        })}
      </div>

      {selected.length === 0 && (
        <p className="mt-3 rounded border border-warn/40 bg-warn/15 px-2 py-1 text-xs font-medium text-warn">
          Nothing is selected — the cameras are not counting anything.
        </p>
      )}

      {data?.manual_sessions_required && selected.length > 0 && (
        <p className="mt-3 rounded border border-warn/40 bg-warn/15 px-2 py-1 text-xs font-medium text-warn">
          With Sacks unticked, loads will not start and end on their own — use Start
          loading and End loading.
        </p>
      )}

      {data && (
        <p className="mt-3 text-xs text-slate-500">
          A change reaches the cameras within {data.apply_delay_s} seconds. Unticking a
          category makes the video faster, because the AI stops looking for it.
        </p>
      )}
    </Panel>
  )
}
