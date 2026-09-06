/**
 * What the server says about this camera right now, on the screen.
 *
 * FS-104. The API builds one `banners` list per camera — offline, waiting for a publisher,
 * poor view, below the quality floor, no worker running, analysing too slowly to follow a
 * sack, and (SAC-87) the cameras of one host together analysed too slowly for their number
 * — and `CameraOut.banners` has carried it since it was written, with the comment
 * "built server-side so every surface says the same thing about the same camera".
 *
 * **Nothing rendered it.** `grep banners src/` found the type declaration and no consumer,
 * so five separate diagnoses reached the browser and stopped there. What the operator got
 * instead was `Offline` and `No picture`, for all of:
 *
 * * a phone whose stream server answers and which nobody has pressed start on — SAC-48
 *   exists to stop that reading as a network fault, and the sentence it wrote was invisible;
 * * a camera nothing is decoding, which is a service to restart and not a cable to chase;
 * * a camera that is online, sharp and being analysed at 2 fps, which **counts low and says
 *   nothing** — the SAC-45 sentence went into the burned-in video and nowhere a person
 *   looking at the dashboard would see it;
 * * a camera that has been knocked, which invalidates the calibrated bed and which the tile
 *   renders with a green "Live" dot because `POOR_VIEW` still sends a picture.
 *
 * The sentences are the server's and are shown **verbatim**, for the same reason the
 * counting-region notes are (`Caveats.tsx`): the words are the value, and re-wording them
 * here would give the mill two versions of one fact.
 *
 * `stat-note` and no red. These are facts about what is being watched, in the same voice as
 * the rest of the product's caveats — the standard `Caveats.tsx` sets.
 */

import type { Camera, CameraHealth } from '../api/client'

/**
 * Either shape that carries banners: the camera list's row, or `/api/health`'s.
 *
 * Both are rendered by this one component so no two surfaces can drift into saying different
 * things about one camera. ~~so the camera grid and any health panel cannot drift~~ —
 * **RETIRED 2026-09-06 (SAC-145):** the camera grid is not one of those surfaces. `CameraTile`
 * does not mount this component; measured 2026-09-06, `pages/CameraDetail.tsx:356` is the only
 * render site in `frontend/src/`.
 */
export type Bannered = Pick<Camera, 'banners'> | Pick<CameraHealth, 'banners'>

export function CameraBanners({ camera }: { camera: Bannered }) {
  // Blank strings filtered rather than trusted away: a banner list is built by joining
  // server-side conditions, and an empty entry would render as a blank line that looks
  // like a message that failed to load.
  const said = (camera.banners ?? []).filter((line) => line.trim() !== '')
  if (said.length === 0) return null
  return (
    <>
      {said.map((line) => (
        <span className="stat-note" key={line}>
          {line}
        </span>
      ))}
    </>
  )
}
