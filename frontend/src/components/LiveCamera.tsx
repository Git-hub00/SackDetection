/**
 * SAC-46: the connected camera's tracking video, large, with what it is counting.
 *
 * Reducing the dashboard to "analyse a video" and "cameras" deleted Live.tsx, which
 * was the only screen where a connected camera's annotated video could be seen. The
 * operator's request had been to see the camera on screen, so removing it left the
 * camera-connection half of the product with no way to check that the thing was
 * working — and the MJPEG endpoint still existed the whole time.
 *
 * Big on purpose. This is the screen somebody watches while a truck is loaded, from
 * across a room, so the picture takes the width it can get and the counters and
 * warnings are readable rather than compact.
 *
 * The banners come from the server, not from re-deriving them here from `status`.
 * Two surfaces deriving the same warning from the same row is how they end up
 * disagreeing, and one of them is always the one the operator is looking at.
 */

import { streamUrl, type Camera } from '../api/client'
import { StatusDot } from './common'

const DEGRADED = ['OFFLINE', 'UNREACHABLE']

/** Orange for an advisory, red for an outage — the same split the burned-in overlay
 *  uses (FS-601). Colouring every warning red makes a dead camera look like a slow
 *  one, which is the distinction an operator needs most. */
function bannerTone(text: string): string {
  const advisory =
    text.includes('Poor Camera View') ||
    text.includes('Below recommended quality') ||
    text.includes('Analysing at') ||
    text.includes('Waiting for the camera')
  return advisory
    ? 'border-warn/40 bg-warn/15 text-warn'
    : 'border-critical/40 bg-critical/15 text-critical'
}

export function LiveCamera({ camera }: { camera: Camera }) {
  const down = DEGRADED.includes(camera.status)
  const rate = camera.analysis_fps

  return (
    <div className="overflow-hidden rounded-lg border border-slate-800 bg-slate-950">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-2">
        <span className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          {camera.name}
          {camera.is_primary && (
            <span className="rounded bg-info/20 px-1.5 py-0.5 text-[10px] font-semibold text-info">
              COUNTING
            </span>
          )}
        </span>
        <span className="flex items-center gap-3 text-xs text-slate-400">
          {/* Stated even when it is fine: a rate shown only when bad is a rate an
              operator cannot sanity-check, and "no number" then means both "good"
              and "not measured". */}
          <span>
            {rate === null
              ? 'rate not measured yet'
              : `analysing ${rate.toFixed(1)} frames/second`}
          </span>
          <StatusDot status={camera.status} />
        </span>
      </div>

      {down ? (
        <div className="flex aspect-video w-full items-center justify-center bg-black">
          {/* SAC-48: the placeholder says which of the two it is, because the operator's
              next action differs. "Waiting" means press start on the phone; anything else
              means go and look at the network. The banner below says it too, but this is
              the space they are already staring at. */}
          <span className="text-sm text-slate-500">
            {camera.banners.some((b) => b.includes('Waiting for the camera'))
              ? 'waiting for the camera to start — press start on the phone'
              : 'no picture — the camera is not sending'}
          </span>
        </div>
      ) : (
        <img
          src={streamUrl(camera.id)}
          alt={`Annotated stream from ${camera.name}`}
          /* `contain` on black, not `cover`: cropping a loading bay to fit a box can
             hide the edge of the bed, which is exactly where the counting decision is
             made. Letterboxing shows the whole frame the count was taken from. */
          className="max-h-[70vh] w-full bg-black object-contain [image-rendering:pixelated]"
        />
      )}

      {camera.banners.length > 0 && (
        <div className="space-y-1 px-3 py-2">
          {camera.banners.map((banner) => (
            <p
              key={banner}
              className={`rounded border px-2 py-1 text-xs font-medium ${bannerTone(banner)}`}
            >
              {banner}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
