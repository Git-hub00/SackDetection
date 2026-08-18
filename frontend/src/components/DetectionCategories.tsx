/**
 * SAC-41/42 · FS-1206: the checkboxes that decide what a camera looks for.
 *
 * The operator's requirement was emphatic and negative: an unticked category must be
 * ignored *completely* — not detected, not drawn, not counted. So this does not filter a
 * display; it changes what the worker infers. Unticking Sacks stops the ~750 ms mill model
 * running at all, which is why unticking things makes the video faster rather than merely
 * quieter.
 *
 * **Per camera, not per system.** Asked for directly, and right anyway: two cameras can
 * watch different things, and one shared setting would make the second one's choices
 * silently overwrite the first's.
 *
 * Three things this has to be honest about, each as a line of text rather than something
 * the reader is left to work out:
 *
 * 1. **A change is not instant.** The worker re-reads on a TTL (the server sends the
 *    number), so a tick takes a few seconds to reach it. A spinner that stopped the moment
 *    the request returned would imply the camera had already changed behaviour.
 * 2. **An open load outranks this.** Starting a load pins its own selection, so changing a
 *    camera mid-load does not change what that load is counting. Said here, because
 *    otherwise ticking a box and seeing nothing happen looks like a bug.
 * 3. **Unticking Sacks turns off automatic loads.** Start/end rides on the mill model's
 *    vehicle class; no mill model, no automatic session.
 *
 * The list of categories comes from the server. A hard-coded copy would let the backend
 * grow a fifth category this screen could never show — countable and invisible.
 */

import { useCallback, useState } from 'react'
import { api, type Camera } from '../api/client'

/** Operator-facing words, and the swatch that matches the box drawn on the video.
 *
 *  An unknown name falls through to itself rather than vanishing: a category the server
 *  offers and this map has not heard of must still be tickable, or the UI silently becomes
 *  the limit on what the system can do. */
const WORDS: Record<string, { label: string; hint: string; swatch: string }> = {
  sack: { label: 'Sacks', hint: 'counted as they are loaded', swatch: 'bg-ok' },
  human: { label: 'People', hint: 'each person counted once', swatch: 'bg-person' },
  vehicle: { label: 'Vehicles', hint: 'each vehicle counted once', swatch: 'bg-vehicleTint' },
  animal: { label: 'Animals', hint: 'each animal counted once', swatch: 'bg-animalTint' },
}

export function words(name: string) {
  return WORDS[name] ?? { label: name, hint: '', swatch: 'bg-slate-500' }
}

/** The checkbox row itself, reused by the camera panel and by the Start-loading prompt so
 *  the two cannot drift into offering different categories or different words for them. */
export function CategoryChecks({
  available,
  selected,
  disabled = false,
  onToggle,
  idPrefix,
}: {
  available: string[]
  selected: string[]
  disabled?: boolean
  onToggle: (name: string) => void
  /** Distinguishes the inputs when more than one of these is on screen — a camera's row
   *  and the Start prompt can both be open at once, and duplicate ids would make a click
   *  on one toggle the other. */
  idPrefix: string
}) {
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      {available.map((name) => {
        const { label, hint, swatch } = words(name)
        const on = selected.includes(name)
        return (
          <label
            key={name}
            htmlFor={`${idPrefix}-${name}`}
            className={`flex cursor-pointer items-center gap-3 rounded border px-3 py-2 ${
              on ? 'border-slate-600 bg-slate-800/60' : 'border-slate-800 bg-slate-900/40'
            }`}
          >
            <input
              id={`${idPrefix}-${name}`}
              type="checkbox"
              className="h-5 w-5 accent-info"
              checked={on}
              disabled={disabled}
              onChange={() => onToggle(name)}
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
  )
}

export function DetectionCategories({
  camera,
  available,
  applyDelayS,
  loadPinned,
  onChanged,
}: {
  camera: Camera
  available: string[]
  applyDelayS: number
  /** True when an open load pinned its own selection, so this camera's setting is not what
   *  is currently in force. Shown rather than hidden — a tick that appears to do nothing is
   *  worse than a tick with an explanation. */
  loadPinned: boolean
  onChanged: () => void
}) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Held locally so the box responds to the click at once. Replaced by whatever the server
  // says it stored, so an unknown or refused category corrects itself rather than staying
  // ticked on screen only.
  const [pending, setPending] = useState<string[] | null>(null)

  // `null` from the server means "never configured", which the backend resolves to
  // everything — so that is what the boxes show. Rendering it as nothing ticked would
  // claim the camera is counting nothing while it counts everything.
  const selected = pending ?? camera.detect_categories ?? available

  const toggle = useCallback(
    async (name: string) => {
      const next = selected.includes(name)
        ? selected.filter((c) => c !== name)
        : [...selected, name]
      setPending(next)
      setSaving(true)
      setError(null)
      try {
        const stored = await api.updateCamera(camera.id, { detect_categories: next })
        setPending(stored.detect_categories ?? available)
        onChanged()
      } catch (exc) {
        // Reverted, not left optimistic: a checkbox showing a state the server does not
        // have is the screen lying about what the camera is doing.
        setPending(null)
        setError(exc instanceof Error ? exc.message : String(exc))
      } finally {
        setSaving(false)
      }
    },
    [available, camera.id, onChanged, selected],
  )

  return (
    <div className="space-y-2">
      <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
        What this camera detects
      </p>
      <CategoryChecks
        available={available}
        selected={selected}
        disabled={saving}
        onToggle={toggle}
        idPrefix={`cam${camera.id}`}
      />
      {error && (
        <p className="rounded border border-critical/40 bg-critical/15 px-2 py-1 text-xs font-medium text-critical">
          {error}
        </p>
      )}
      {selected.length === 0 && (
        <p className="rounded border border-warn/40 bg-warn/15 px-2 py-1 text-xs font-medium text-warn">
          Nothing selected — this camera is not counting anything.
        </p>
      )}
      {!selected.includes('sack') && selected.length > 0 && (
        <p className="rounded border border-warn/40 bg-warn/15 px-2 py-1 text-xs font-medium text-warn">
          With Sacks unticked, loads will not start and end on their own — use Start
          loading and End loading.
        </p>
      )}
      {loadPinned && (
        <p className="rounded border border-info/40 bg-info/15 px-2 py-1 text-xs font-medium text-info">
          A load is running with its own selection — changes here apply to the next one.
        </p>
      )}
      <p className="text-xs text-slate-500">
        A change reaches this camera within {applyDelayS} seconds. Unticking a category
        makes the video faster, because the AI stops looking for it.
      </p>
    </div>
  )
}
