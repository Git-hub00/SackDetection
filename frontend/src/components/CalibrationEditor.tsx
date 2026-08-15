/**
 * Loading-zone polygon and vehicle-bed band editor — UX §4.7, FS-103.
 *
 * Calibration is drawn on a still frame from the camera itself, in normalised
 * coordinates (0–1), so a saved zone survives a resolution change on the encoder.
 *
 * The rule this component exists to enforce: **a calibration that would make the
 * camera count nothing cannot be saved.** A polygon of two points, a zero-height
 * band, an inverted band — each of those produces a pipeline that runs, reports
 * healthy and never counts a sack. The server validates too (it is the only
 * guarantee), but refusing here means the operator finds out while they are still
 * looking at the frame rather than after a shift of zeros.
 */

import { useRef, useState } from 'react'
import { streamUrl } from '../api/client'
import { Button, ErrorNote } from './common'

export type Point = [number, number]

const MIN_POINTS = 3
const MIN_BAND = 0.02

export function CalibrationEditor({
  cameraId,
  initialZone,
  initialBand,
  onSave,
  onCancel,
}: {
  cameraId: number
  initialZone?: Point[]
  initialBand?: { y1: number; y2: number }
  onSave: (zone: Point[], band: { y1: number; y2: number }) => Promise<void>
  onCancel: () => void
}) {
  const [zone, setZone] = useState<Point[]>(initialZone ?? [])
  const [band, setBand] = useState(initialBand ?? { y1: 0.55, y2: 0.75 })
  const [drag, setDrag] = useState<'y1' | 'y2' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const frame = useRef<HTMLDivElement>(null)

  const relative = (event: { clientX: number; clientY: number }): Point | null => {
    const box = frame.current?.getBoundingClientRect()
    if (!box || box.width === 0 || box.height === 0) return null
    return [
      Math.min(1, Math.max(0, (event.clientX - box.left) / box.width)),
      Math.min(1, Math.max(0, (event.clientY - box.top) / box.height)),
    ]
  }

  const addPoint = (event: React.MouseEvent) => {
    if (drag) return
    const point = relative(event)
    if (point) setZone((current) => [...current, point])
  }

  const move = (event: React.MouseEvent) => {
    if (!drag) return
    const point = relative(event)
    if (!point) return
    setBand((current) => ({ ...current, [drag]: point[1] }))
  }

  const problem = (): string | null => {
    if (zone.length < MIN_POINTS)
      return `The loading zone needs at least ${MIN_POINTS} points — click the frame to add them.`
    const [low, high] = band.y1 <= band.y2 ? [band.y1, band.y2] : [band.y2, band.y1]
    if (high - low < MIN_BAND)
      return 'The vehicle-bed band is too thin to be usable. Drag the two lines further apart.'
    return null
  }

  const save = async () => {
    const found = problem()
    if (found) {
      setError(found)
      return
    }
    setBusy(true)
    setError(null)
    try {
      // Normalised so the band is always y1 < y2 whichever way it was dragged.
      const [y1, y2] = band.y1 <= band.y2 ? [band.y1, band.y2] : [band.y2, band.y1]
      await onSave(zone, { y1, y2 })
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  const path = zone.map(([x, y]) => `${x * 100},${y * 100}`).join(' ')

  return (
    <div className="space-y-2">
      <p className="text-xs text-slate-400">
        Click the frame to trace the loading zone. Drag the two orange lines to the top and bottom
        of the vehicle bed.
      </p>

      <div
        ref={frame}
        role="presentation"
        onClick={addPoint}
        onMouseMove={move}
        onMouseUp={() => setDrag(null)}
        onMouseLeave={() => setDrag(null)}
        className="relative select-none overflow-hidden rounded border border-slate-700 bg-black"
      >
        {/* `h-auto`, not `aspect-video object-cover`.
         *
         * The clicks below are measured against this container's box, so the visible
         * picture and the coordinate space have to be the same rectangle. Forcing 16:9
         * and cropping with `object-cover` broke that on any camera that is not 16:9 —
         * and FS-102 deliberately keeps sub-1080p cameras running, so 4:3 is a real
         * case. The operator drew on a cropped view, the 0-1 point described the
         * CONTAINER, and the backend converted it against the true frame size: a zone
         * shifted and squashed relative to what was drawn. `preserveAspectRatio="none"`
         * on the overlay then stretched the outline to match the crop, so it looked
         * correct while being wrong.
         *
         * Letting the image size itself means the container hugs it exactly at every
         * aspect ratio: no crop, no letterbox, and one rectangle for both. */}
        <img
          src={streamUrl(cameraId)}
          alt="Calibration frame"
          className="block h-auto w-full opacity-90"
        />

        <svg
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          className="pointer-events-none absolute inset-0 h-full w-full"
        >
          {zone.length >= 2 && (
            <polygon
              points={path}
              fill="rgba(37,99,235,0.20)"
              stroke="#2563eb"
              strokeWidth={0.4}
              vectorEffect="non-scaling-stroke"
            />
          )}
          {zone.map(([x, y], index) => (
            <circle key={`${x}-${y}-${index}`} cx={x * 100} cy={y * 100} r={0.9} fill="#2563eb" />
          ))}
        </svg>

        {(['y1', 'y2'] as const).map((key) => (
          <div
            key={key}
            role="slider"
            aria-label={key === 'y1' ? 'Vehicle bed top' : 'Vehicle bed bottom'}
            aria-valuenow={Math.round(band[key] * 100)}
            aria-valuemin={0}
            aria-valuemax={100}
            tabIndex={0}
            onMouseDown={(event) => {
              event.stopPropagation()
              setDrag(key)
            }}
            onKeyDown={(event) => {
              // Keyboard-operable: dragging with a mouse cannot be the only way to
              // configure a camera (UX §6 accessibility).
              const step = event.shiftKey ? 0.05 : 0.01
              if (event.key === 'ArrowUp')
                setBand((current) => ({ ...current, [key]: Math.max(0, current[key] - step) }))
              if (event.key === 'ArrowDown')
                setBand((current) => ({ ...current, [key]: Math.min(1, current[key] + step) }))
            }}
            style={{ top: `${band[key] * 100}%` }}
            className="absolute inset-x-0 h-1 cursor-row-resize bg-warn"
          >
            <span className="absolute right-1 -top-4 rounded bg-warn px-1 text-[10px] text-white">
              {key === 'y1' ? 'bed top' : 'bed bottom'}
            </span>
          </div>
        ))}
      </div>

      <ErrorNote error={error} />

      <div className="flex flex-wrap items-center gap-2">
        <Button tone="primary" disabled={busy} onClick={save}>
          Save calibration
        </Button>
        <Button onClick={() => setZone([])} disabled={zone.length === 0}>
          Clear zone
        </Button>
        <Button onClick={() => setZone((current) => current.slice(0, -1))} disabled={zone.length === 0}>
          Undo point
        </Button>
        <Button onClick={onCancel}>Cancel</Button>
        <span className="text-xs text-slate-500">
          {zone.length} point{zone.length === 1 ? '' : 's'} · bed {(band.y1 * 100).toFixed(0)}% →{' '}
          {(band.y2 * 100).toFixed(0)}%
        </span>
      </div>
    </div>
  )
}
