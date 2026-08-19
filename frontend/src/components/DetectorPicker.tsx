/**
 * SAC-61 · FS-1403: which sack detector this camera runs.
 *
 * ## Why this control exists at all
 *
 * The detector the system runs by default has **never been measured** — no precision, no
 * recall, no ground truth; its own evaluation file says so in those words. A second
 * detector, fine-tuned on this site's own camera, *has* been measured: precision 0.6851,
 * recall 0.6760. It sat on disk, unused and unlisted, while the unmeasured one counted.
 *
 * Neither fact appeared anywhere in the product. That is this project's defining failure
 * shape pointed at the model itself: counts were being produced by an unmeasured detector
 * with a measured one beside it, and nothing surfaced that.
 *
 * ## So the numbers are part of the control, not a footnote
 *
 * Every option shows its measured precision and recall, or the words **"never measured"**.
 * A dropdown of filenames would make this a choice between two strings, which is a choice
 * made at random. `null` is rendered as "never measured" and never as `0` — those are
 * opposite claims and `0` is the more confident of the two.
 *
 * ## Three things stated rather than left to be worked out
 *
 * 1. **A model tuned on one camera is close to blind on another.** So this is per camera,
 *    and the default stays the general model. An operator who sets the site model on the
 *    wrong camera gets worse counting, not better, and the hint says so.
 * 2. **The change needs a worker restart**, unlike the category checkboxes which are
 *    re-read on a TTL. The detector is loaded once at worker start, so saying "applies
 *    within N seconds" here would be false.
 * 3. **Clearing it means "follow the default", not "no detector".** The empty option is
 *    labelled with the default's own name, because "use the default" is useless to
 *    somebody who does not know what the default is.
 */

import { useState } from 'react'
import { api, type Camera, type Detector } from '../api/client'

/** The measured figures as a phrase, or the honest absence of them.
 *
 *  One function so the option and the confirmation line cannot describe the same model
 *  differently — the failure that would matter here is a dropdown claiming a model is
 *  measured while the line under it says it is not. */
export function accuracyWords(detector: Detector): string {
  if (!detector.measured) return 'never measured'
  const p = ((detector.precision ?? 0) * 100).toFixed(1)
  const r = ((detector.recall ?? 0) * 100).toFixed(1)
  const provenance =
    detector.label_provenance && detector.label_provenance !== 'none'
      ? `, ${detector.label_provenance} labels`
      : ''
  return `precision ${p}%, recall ${r}%${provenance}`
}

export function DetectorPicker({
  camera,
  detectors,
  onChanged,
}: {
  camera: Camera
  detectors: Detector[]
  onChanged: () => void
}) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Held locally so the select responds at once, then replaced by whatever the server says
  // it stored — a refused path corrects itself on screen rather than staying selected.
  const [pending, setPending] = useState<string | null | undefined>(undefined)

  const current = pending !== undefined ? pending : camera.detect_model
  const fallback = detectors.find((d) => d.is_default)
  const chosen = current ? detectors.find((d) => d.path === current) : fallback

  const save = async (value: string) => {
    setPending(value || null)
    setSaving(true)
    setError(null)
    try {
      // The empty string, not null: the backend reads `""` as "clear to the default" and
      // `null` as "this field is not part of the request".
      const stored = await api.updateCamera(camera.id, { detect_model: value })
      setPending(stored.detect_model)
      onChanged()
    } catch (exc) {
      setPending(undefined)
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setSaving(false)
    }
  }

  if (detectors.length === 0) {
    return (
      <p className="text-xs text-inkFaint">
        No detectors are installed on this machine, so there is nothing to choose between.
      </p>
    )
  }

  return (
    <div className="space-y-2">
      <label
        className="block text-xs font-semibold uppercase tracking-wide text-inkMuted"
        htmlFor={`detector-${camera.id}`}
      >
        Detection model
      </label>
      <select
        id={`detector-${camera.id}`}
        className="w-full rounded border border-lineStrong bg-surface px-2 py-1 text-sm text-ink disabled:opacity-60"
        value={current ?? ''}
        disabled={saving}
        onChange={(event) => void save(event.target.value)}
      >
        <option value="">
          {fallback
            ? `Default — ${fallback.name} (${accuracyWords(fallback)})`
            : 'Default (set in config)'}
        </option>
        {detectors
          .filter((d) => !d.is_default)
          .map((d) => (
            <option key={d.path} value={d.path} disabled={Boolean(d.problem)}>
              {d.name} — {accuracyWords(d)}
              {d.problem ? ' — unusable' : ''}
            </option>
          ))}
      </select>

      {error && (
        <p className="rounded border border-critical/40 bg-critical/15 px-2 py-1 text-xs font-medium text-critical">
          {error}
        </p>
      )}

      {/* The chosen model's own caveat, verbatim. A model with no measured accuracy is the
          case an operator most needs to read about, and it is the case a percentage cannot
          express — so the evaluation's own sentence is shown instead of being summarised
          into a reassuring dash. */}
      {chosen && !chosen.measured && (
        <p className="rounded border border-warn/40 bg-warn/15 px-2 py-1 text-xs font-medium text-warnDeep">
          {chosen.name} has no measured accuracy — counts from it are not
          production-valid (NFR-204).
        </p>
      )}
      {chosen?.measured && !chosen.meets_floor && (
        <p className="rounded border border-warn/40 bg-warn/15 px-2 py-1 text-xs font-medium text-warnDeep">
          {chosen.name} is measured at {accuracyWords(chosen)} — below the 97% required
          for production-valid counts (NFR-204).
        </p>
      )}
      {chosen?.problem && (
        <p className="rounded border border-critical/40 bg-critical/15 px-2 py-1 text-xs font-medium text-critical">
          {chosen.problem}
        </p>
      )}

      <p className="text-xs text-inkFaint">
        Takes effect when this camera's worker next starts, not straight away — the model is
        loaded once. A model fine-tuned on one camera is sharper there and close to blind on
        another, so only set one here if it was trained on this view.
      </p>
    </div>
  )
}
