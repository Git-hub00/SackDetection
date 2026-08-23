/**
 * A load being counted, on the dashboard.
 *
 * The camera's own picture is the card's BACKGROUND and the figures sit on a blurred pane
 * over it, so the number and the sacks it came from are in one glance. White text straight
 * onto moving video is unreadable exactly when it matters, which is why the pane is there
 * rather than the numbers being laid on the frame.
 *
 * There is one of these per running load and NOTHING when nothing is being counted — the
 * dashboard renders no empty state where a picture should be, because an empty state there
 * is just a thing to scroll past.
 */

import type { Camera, SessionDetail } from '../api/client'
import { dur, hhmm, loadCount, minutesSince, nfmt, putOnTakenOff } from '../format'
import { useNow } from '../hooks/useNow'
import { CameraPicture, NoPicture, isConnected } from './CameraPicture'
import { CountIntegrity } from './Caveats'
import { CountingPill } from './CountingPill'
import { PerCameraPane } from './PerCamera'
import { Btn } from './ui'

export function LiveLoadCard({
  load,
  pointName,
  camera,
  camerasCounting,
  onOpenCamera,
  onFinish,
}: {
  load: SessionDetail
  pointName: string
  /** Whose picture is behind the figures. Undefined when this point has no camera that
   *  can be watched, in which case the words say so instead of a black box. */
  camera: Camera | undefined
  camerasCounting: number
  onOpenCamera: () => void
  onFinish: () => void
}) {
  const now = useNow()
  const pair = putOnTakenOff(load)

  return (
    <div className="live">
      {camera && isConnected(camera) ? (
        <CameraPicture camera={camera} alt={`Live picture from ${camera.name}`} />
      ) : (
        <NoPicture>No picture — the count is still being kept</NoPicture>
      )}
      <div className="live-body">
        <div className="pane">
          <div className="live-top">
            {/* Whether this figure is current. On the pane over the picture, in the pill the
                prototype already puts here — not as a badge added beside it. */}
            <CountingPill lastCountAt={load.last_count_at} label="Counting now" announce />
            <span className="live-label">
              {pointName} · started {hhmm(load.started_at)}
            </span>
          </div>
          <div>
            {/* The load's figure, exactly as the server consolidated it. */}
            <span className="live-count num">{nfmt(loadCount(load))}</span>
            <span className="live-unit">sacks on the truck</span>
            {/* FS-305, and the Dashboard's only surface for it. The banner strip above this
                card renders `ended_at IS NULL` and a failed count write is written CLOSED,
                so the strip can never carry this fault — which left the ONE screen where
                the live count is actually read with nothing to say the figure was short.
                Here, under the 50px number it is about. */}
            <CountIntegrity load={load} />
          </div>
          <div className="live-meta">
            <div>
              {/* An open load has no stored duration — it has an elapsed time, and a
                  stored 0 would read as a load that took no time at all. */}
              <b className="num">{dur(minutesSince(load.started_at, now))}</b>
              <span>Running for</span>
            </div>
            <div>
              {/* This truck's pair, not the sum of every camera's events — the same rule as the
                  load's own page, so the two never disagree about one truck. */}
              {/* An em dash, not a zero, when no pair reconciles with the count — the same
                  character the finish time uses when it is not known. A zero here would say
                  nothing was taken off, which is a claim; this slot has room for neither a
                  sentence nor a lie. */}
              <b className="num">{pair.loaded === null ? '—' : nfmt(pair.loaded)}</b>
              <span>Put on</span>
            </div>
            <div>
              <b className="num">{pair.removed === null ? '—' : nfmt(pair.removed)}</b>
              <span>Taken off</span>
            </div>
            <div>
              <b>{camerasCounting}</b>
              <span>Cameras counting</span>
            </div>
          </div>
          <PerCameraPane per_camera={load.per_camera} consolidated={load.consolidated} />
          <div className="live-actions">
            <Btn onClick={onOpenCamera}>Open camera</Btn>
            <Btn variant="primary" onClick={onFinish}>
              Finish this load
            </Btn>
          </div>
        </div>
      </div>
    </div>
  )
}
