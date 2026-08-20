/**
 * The camera list, kept fresh — because a camera that has stopped sending has to stop
 * looking live.
 *
 * Every screen used to read the cameras once on mount and again only when the socket
 * reconnected. That left the one state that matters most invisible, because of how a
 * browser treats the MJPEG relay. Measured in Chromium against the live relay:
 *
 * * an `<img>` carrying `multipart/x-mixed-replace` fires `load` for the FIRST frame and
 *   never again, however many frames follow — so there is no per-frame signal a screen
 *   could use as a heartbeat;
 * * and when the relay ends the response — which is exactly what it does five seconds
 *   after the worker stops publishing — **no `error` event follows**, because a frame
 *   was already decoded and that makes the load a success. `CameraPicture`'s `onError`
 *   therefore never runs for the case it was written for.
 *
 * Measured on the real dashboard against a real relay: a camera's worker was killed, the
 * API reported the camera OFFLINE 20 s later (one heartbeat TTL), and the tile still
 * showed the last frame it had decoded, under a green "Live" dot, 65 s after that. A
 * frozen picture of an empty bay is indistinguishable from a quiet one, which is the
 * failure `CameraTile` and `CameraPicture` are both written to prevent.
 *
 * The API's answer was already honest — `list_cameras` overrides a stored `OK` when no
 * camera worker has beaten within `BEAT_TTL_S` (20 s). It only had to be asked again:
 *
 * * **on the `camera` live message**, which every worker already publishes on a status
 *   change and which nothing in this application consumed. This is the fast path, and it
 *   covers both a worker stopping cleanly and a camera that stops sending while its
 *   worker keeps running (the offline detector, `health.offline_after_s`).
 * * **and on a timer**, because a worker that is killed outright publishes nothing at
 *   all and only its missing heartbeat says so. The interval is below that TTL, so the
 *   worst case converges within about one TTL plus one interval rather than never.
 *
 * Both, not either: the message alone cannot cover a process that died without speaking,
 * and a poll alone would leave up to `CAMERA_POLL_MS` of a picture that is not live.
 */

import { useCallback } from 'react'
import { api, type Camera } from '../api/client'
import { useLive, useLiveMessages } from '../ws/LiveContext'
import { useFetch, useInterval, type Fetched } from './useFetch'

/**
 * How often the camera list is re-read when nothing has announced a change.
 *
 * Sized against the worker heartbeat's TTL (`BEAT_TTL_S`, 20 s in
 * `app/core/heartbeat.py`): a worker killed outright is reported down by the API one TTL
 * after its last beat, and this is how long after that the screen finds out. Change it
 * with that constant in view — longer than the TTL and the screen is the slow half.
 */
export const CAMERA_POLL_MS = 10_000

export function useCameras(): Fetched<Camera[]> {
  const { resyncKey } = useLive()
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const { reload } = cameras
  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'camera') reload()
      },
      [reload],
    ),
  )
  useInterval(reload, CAMERA_POLL_MS)
  return cameras
}
