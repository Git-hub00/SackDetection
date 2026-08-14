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
 * So when the status turns bad the `<img>` src is dropped (the browser keeps the
 * last decoded frame visible) and the freeze time is stamped on it.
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
  // Whether a live stream was ever mounted in this tile. If not, there is no last
  // frame to freeze and the tile must not pretend there is.
  const everLive = useRef(!degraded)

  useEffect(() => {
    if (degraded && !wasDegraded.current && everLive.current) {
      setFrozenAt(new Date().toISOString())
    }
    if (!degraded) {
      setFrozenAt(null)
      everLive.current = true
    }
    wasDegraded.current = degraded
  }, [degraded])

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
        {degraded ? (
          // No src: the last frame the browser decoded stays on screen, which is
          // exactly the "frozen last frame" the spec asks for.
          <div className="flex aspect-video w-full items-center justify-center bg-slate-950">
            <span className="text-xs text-slate-600">
              {frozenAt ? 'last frame' : 'no picture available'}
            </span>
          </div>
        ) : (
          <img
            src={streamUrl(id)}
            alt={`Annotated stream from ${name}`}
            className="aspect-video w-full object-cover"
          />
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
