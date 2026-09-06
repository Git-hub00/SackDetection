/**
 * One camera in the grid: its picture, its name, and what it is doing.
 *
 * Four states, and they are four different things for the operator to do next — offline
 * (go and look at the network), watching but not counting (nothing to do, it is a second
 * view), counting (a truck is being loaded), waiting for a truck (nothing to do). The
 * badge names which one; the picture is not the badge, because a quiet bay and a dead
 * camera look identical in a still frame.
 *
 * **And the badge is not the whole answer either.** `Offline` is one word for several
 * faults that send somebody to different places: a cable, a phone nobody pressed start on,
 * a service that is not running, a detector file that is missing. The server already works
 * out which and writes the sentence (`_banners_for`, FS-104). ~~this tile renders it, because
 * for a while nothing did and every one of those read as `Offline`~~ — **RETIRED 2026-09-06
 * (SAC-145).** It was true once: this tile imported `CameraBanners` from `68058ac`
 * (2026-08-22) until `2dfea65` (2026-08-31), when the owner asked for the health sentences
 * off the grid. It has not imported it since, and nothing in this file renders
 * `camera.banners`.
 * Measured: `grep -n CameraBanners frontend/src/**` returns one render site in all of
 * `frontend/src/`, `pages/CameraDetail.tsx:356`. So the badge is still not the whole answer —
 * but the rest of the answer is on the camera's own page, not here. See
 * `docs/failure-messages.md` §1.2 and `docs/TROUBLESHOOTING.md` §1.2.
 */

import type { Camera, SessionSummary } from '../api/client'
import { loadCount, nfmt } from '../format'
import { ShortCountPill } from './Caveats'
import { CameraPicture, NoPicture, isConnected } from './CameraPicture'
import { CountingPill } from './CountingPill'
import { Pill } from './ui'

export function CameraTile({
  camera,
  pointName,
  load,
  onOpen,
}: {
  camera: Camera
  pointName: string
  /** The load running at this camera's loading point, if there is one. */
  load: SessionSummary | undefined
  onOpen: () => void
}) {
  const connected = isConnected(camera)
  const counting = camera.counts_sacks

  return (
    <button type="button" className="cam-tile" onClick={onOpen}>
      <div className="shot">
        {connected ? (
          <CameraPicture camera={camera} />
        ) : (
          <NoPicture>No picture</NoPicture>
        )}
        {connected && load && counting && (
          <span className="cam-count num">{nfmt(loadCount(load))}</span>
        )}
        {connected && (
          <span className="cam-tag">
            <span className="dot" /> Live
          </span>
        )}
      </div>
      <div className="foot">
        <div className="nm">
          {camera.name}
          {!connected ? (
            <Pill tone="off" dot>
              Offline
            </Pill>
          ) : !counting ? (
            <Pill tone="done" dot>
              Watching
            </Pill>
          ) : load ? (
            <>
              {/* A tile showing 118 for a load that lost a sack must not be scannable as a
                  clean tile — the mark, not the sentence, because this is a picture with a
                  number on it and there is no room for a sentence. The coverage pills stay
                  off the tile on purpose; "this number is wrong" is the one that cannot. */}
              <ShortCountPill load={load} />
              <CountingPill lastCountAt={load.last_count_at} />
            </>
          ) : (
            <Pill tone="idle" dot>
              Waiting for a truck
            </Pill>
          )}
        </div>
        <div className="meta">{pointName}</div>
        <div className="open-hint">Open camera →</div>
      </div>
    </button>
  )
}
