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
 *
 * The message path is THROTTLED, because `camera` is not only a status change. Every worker
 * also publishes one whenever its measured analysis rate moves by 0.25 fps
 * (`LiveReporter._write_rate`), per camera, for as long as it is running — and this hook is
 * mounted on the dashboard, the camera list and every camera's own screen. Re-reading the
 * whole list on each of those is a request every few seconds per camera, which is the same
 * arithmetic `useLoads` states about refetching on every sack.
 *
 * The throttle keeps its TRAILING edge, which `useLoads` does not need: a count message
 * carries the new figure, so that screen is already right while it waits for the refetch,
 * whereas a camera's status is only trustworthy from `list_cameras` (it is the API, not the
 * worker, that applies the heartbeat TTL). A message merely dropped inside the window would
 * therefore leave the picture stale until the poll — up to `CAMERA_POLL_MS`, the exact delay
 * the fast path exists to remove. One deferred re-read at the end of the window instead: at
 * most one request per window, and no status change held longer than one window.
 */

import { useCallback, useEffect, useRef } from 'react'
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
 *
 * Both ends of that sizing are asserted in `cameras.test.tsx`. The TTL it is compared
 * against is a literal in that test, not a reading of `heartbeat.py`; the test says why, and
 * what that leaves uncovered.
 */
export const CAMERA_POLL_MS = 10_000

/**
 * No more than one message-driven re-read of the camera list in this window.
 *
 * The same three seconds as `useLoads`' `REFETCH_THROTTLE_MS`, for the same reason it gives:
 * it is what the workers already take to notice a settings change, so nothing here is slower
 * than the rest of the system already feels.
 */
export const CAMERA_REFETCH_THROTTLE_MS = 3_000

export function useCameras(): Fetched<Camera[]> {
  const { resyncKey } = useLive()
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const { reload } = cameras

  /** When the last message-driven re-read went out. */
  const sent = useRef(0)
  /** The one re-read owed to messages that arrived while the window was open. */
  const deferred = useRef(0)

  const bump = useCallback(() => {
    const wait = CAMERA_REFETCH_THROTTLE_MS - (Date.now() - sent.current)
    if (wait <= 0) {
      // The leading edge: the first message after a quiet window is served at once, so a
      // status change on an idle camera is as fast as it was before the throttle.
      sent.current = Date.now()
      reload()
      return
    }
    // Inside the window. One re-read is owed however many more messages arrive, and it is
    // scheduled rather than dropped — see the note at the top of the file.
    if (deferred.current !== 0) return
    deferred.current = window.setTimeout(() => {
      deferred.current = 0
      sent.current = Date.now()
      reload()
    }, wait)
  }, [reload])

  // A screen that is navigated away from mid-window must not re-read after it is gone.
  useEffect(
    () => () => {
      if (deferred.current !== 0) window.clearTimeout(deferred.current)
    },
    [],
  )

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'camera') bump()
      },
      [bump],
    ),
  )
  // Deliberately NOT through the throttle: the poll is the mechanism that covers a worker
  // which published nothing at all, so it must not be suppressed by a burst of messages
  // from the cameras that are still talking.
  useInterval(reload, CAMERA_POLL_MS)
  return cameras
}
