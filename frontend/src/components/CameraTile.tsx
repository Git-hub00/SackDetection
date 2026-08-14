/**
 * One camera's annotated stream.
 *
 * The degraded case is the whole point of this component. UX §4.2 requires that an
 * OFFLINE or POOR_VIEW tile show the banner text *over the frozen last frame with
 * its timestamp* — not a black rectangle, and not a live-looking picture. An
 * operator glancing at a wall of tiles has to be able to tell "this is what the
 * camera sees now" from "this is what it saw before it stopped", and the only
 * honest way to do that is to keep the last frame and label it.
 *
 * Freezing it properly needs a copy. Dropping the `<img>`'s src does NOT leave the
 * last frame on screen — the element goes blank — so at the moment the status turns
 * bad the current frame is drawn into a canvas and the canvas is what stays visible,
 * with the freeze time stamped on it. If the copy fails the tile says "no picture
 * available" rather than showing an empty box that looks like a frozen frame.
 *
 * There is a second case that matters just as much: a camera that is *already* down
 * when the page loads. There is no last frame then — the stream was never opened —
 * so the tile says "no picture available" instead of stamping a freeze time on an
 * empty box. Claiming a frozen frame that does not exist would tell an operator the
 * camera was working at a moment when it was not.
 */

import { useEffect, useRef, useState } from 'react'
import { streamUrl, type CameraStatus } from '../api/client'
import { StatusDot, formatTime } from './common'

const DEGRADED: CameraStatus[] = ['OFFLINE', 'UNREACHABLE', 'POOR_VIEW']

/** Draw the live frame into the canvas. Returns false when there is nothing to copy.
 *
 *  Returning false is a real answer: a camera that was already down when the page
 *  loaded never decoded a frame, and stamping a freeze time on an empty box would
 *  assert the camera was working at a moment when it was not.
 */
function captureFrame(
  image: HTMLImageElement | null,
  canvas: HTMLCanvasElement | null,
): boolean {
  if (!image || !canvas || !image.naturalWidth || !image.naturalHeight) return false
  try {
    canvas.width = image.naturalWidth
    canvas.height = image.naturalHeight
    const context = canvas.getContext('2d')
    if (!context) return false
    context.drawImage(image, 0, 0)
    return true
  } catch {
    // A tainted canvas or a jsdom stub: no frame, and the tile says so.
    return false
  }
}

const BANNER: Record<string, string> = {
  OFFLINE: 'Camera offline',
  UNREACHABLE: 'Camera unreachable',
  POOR_VIEW: 'Poor view — counts may be incomplete',
}

export function CameraTile({
  id,
  name,
  status,
  belowFloor,
  onFocus,
  active,
  compact,
}: {
  id: number
  name: string
  status: CameraStatus
  belowFloor?: boolean
  onFocus?: () => void
  active?: boolean
  compact?: boolean
}) {
  const degraded = DEGRADED.includes(status)
  const [frozenAt, setFrozenAt] = useState<string | null>(null)
  const wasDegraded = useRef(degraded)
  const live = useRef<HTMLImageElement | null>(null)
  const frozen = useRef<HTMLCanvasElement | null>(null)

  useEffect(() => {
    if (degraded && !wasDegraded.current) {
      // The stream element stays MOUNTED (hidden) precisely so it is still here to
      // copy from: unmounting it on the same render would have React remove it
      // before this effect runs, and there would be nothing to capture. Same-origin,
      // so the canvas is not tainted.
      const captured = captureFrame(live.current, frozen.current)
      setFrozenAt(captured ? new Date().toISOString() : null)
      // Copy taken — now stop the decode so a dead camera does not hold a request
      // open for the rest of the day.
      if (live.current) live.current.removeAttribute('src')
    }
    if (!degraded) {
      setFrozenAt(null)
      if (live.current) live.current.src = streamUrl(id)
    }
    wasDegraded.current = degraded
  }, [degraded, id])

  return (
    <div
      className={`relative overflow-hidden rounded-lg border bg-black ${
        active ? 'border-info' : 'border-slate-800'
      }`}
    >
      <button
        type="button"
        onClick={onFocus}
        className="block w-full cursor-pointer"
        aria-label={`Camera ${name}`}
      >
        {/* Both are always mounted. The canvas needs somewhere to land the copy, and
            the stream needs to still exist at the moment the copy is taken. */}
        <canvas
          ref={frozen}
          aria-label={frozenAt ? `Last frame from ${name}` : undefined}
          className={`aspect-video w-full object-cover ${degraded && frozenAt ? 'block' : 'hidden'}`}
        />
        <img
          ref={live}
          src={streamUrl(id)}
          alt={`Annotated stream from ${name}`}
          crossOrigin="anonymous"
          className={`aspect-video w-full object-cover ${degraded ? 'hidden' : 'block'}`}
        />
        {degraded && !frozenAt && (
          <div className="flex aspect-video w-full items-center justify-center bg-slate-950">
            <span className="text-xs text-slate-600">no picture available</span>
          </div>
        )}
      </button>

      {degraded && (
        <div className="absolute inset-x-0 top-0 bg-critical/90 px-2 py-1 text-xs font-semibold text-white">
          {BANNER[status] ?? status}
          <span className="ml-2 font-normal">
            {frozenAt ? `frozen ${formatTime(frozenAt)}` : 'no frame received'}
          </span>
        </div>
      )}

      <div className="flex items-center justify-between gap-2 bg-slate-900/90 px-2 py-1">
        <span className={`truncate ${compact ? 'text-xs' : 'text-sm'} text-slate-200`}>{name}</span>
        <span className="flex shrink-0 items-center gap-2">
          {belowFloor && (
            <span className="rounded bg-warn/20 px-1.5 py-0.5 text-[10px] font-semibold text-warn">
              BELOW FLOOR
            </span>
          )}
          <StatusDot status={status} label={compact ? '' : undefined} />
        </span>
      </div>
    </div>
  )
}
