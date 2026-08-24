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
 * out which and writes the sentence (`_banners_for`, FS-104); this tile renders it, because
 * for a while nothing did and every one of those read as `Offline`. See
 * `docs/failure-messages.md` §1.2.
 */

import type { Camera, SessionSummary } from '../api/client'
import { watchingWords } from '../categories'
import { loadCount, nfmt } from '../format'
import { ShortCountPill } from './Caveats'
import { CameraBanners } from './CameraBanners'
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
        <div className="meta">
          {pointName} ·{' '}
          {counting
            ? 'this camera counts the sacks here'
            : 'a second view of the same place — it does not count'}
        </div>
        <div className="meta">
          {counting ? 'Counts' : 'Looks for'}: {watchingWords(camera.detect_categories)}
        </div>
        <CameraBanners camera={camera} />
        <div className="open-hint">Open camera →</div>
      </div>
    </button>
  )
}
