/**
 * The camera's picture: an MJPEG stream in an `<img>`.
 *
 * `<img src>` carries multipart/x-mixed-replace natively, so there is no player to
 * maintain and no canvas loop competing with the browser's own decoder.
 *
 * Two things it must not do:
 *
 * * **It must not show a still frame that looks live.** A frozen picture of an empty bay
 *   is indistinguishable from a quiet one.
 *
 *   **`onError` is not what achieves that, and used to be described here as if it were.**
 *   Measured in Chromium against the live relay: an `<img>` carrying
 *   `multipart/x-mixed-replace` fires `load` once, for the first frame, and when the
 *   relay ends the response — five seconds after the worker stops publishing — no
 *   `error` follows, because a frame was already decoded and that makes the load a
 *   success. So the handler below never runs for a camera that stops sending, and the
 *   tile kept its last frame under a green "Live" dot indefinitely. What actually takes
 *   the picture down is the CAMERA'S STATUS going stale-free: `useCameras` re-reads it on
 *   the worker's own `camera` message and on a timer sized against the heartbeat TTL, and
 *   every caller here renders `NoPicture` instead once `isConnected` is false.
 *
 *   `onError` is kept because it still fires for a request that fails outright — a 404
 *   for a deleted camera, a refused connection, a proxy error — and that is worth
 *   reporting in words too. It is a second line, not the mechanism.
 * * **It must not give up for good after a blip.** A camera that reconnects gets its
 *   picture back without a page reload, so the src is re-armed on a timer while the
 *   camera is otherwise reported as connected.
 */

import { useEffect, useState, type ReactNode } from 'react'
import { liveStreamUrl, type Camera, type CameraStatus } from '../api/client'

const REACHABLE: CameraStatus[] = ['OK', 'POOR_VIEW']

/** Whether this camera is sending at all. `POOR_VIEW` still sends a picture — it is a
 *  view worth improving, not a camera that is down. */
export const isConnected = (camera: Camera | undefined): boolean =>
  camera !== undefined && REACHABLE.includes(camera.status)

/** How long before a dropped stream is tried again. */
export const RETRY_MS = 10_000

export function CameraPicture({ camera, alt }: { camera: Camera; alt?: string }) {
  const [attempt, setAttempt] = useState(0)
  const [dropped, setDropped] = useState(false)

  useEffect(() => {
    if (!dropped) return
    const timer = window.setTimeout(() => {
      setDropped(false)
      setAttempt((n) => n + 1)
    }, RETRY_MS)
    return () => window.clearTimeout(timer)
  }, [dropped])

  if (dropped) return <NoPicture>The camera stopped sending — trying again</NoPicture>

  return (
    <img
      // The attempt number is part of the URL so a retry is a new request rather than a
      // cached response the browser answers instantly with the same dead stream.
      src={attempt === 0 ? liveStreamUrl(camera.id) : `${liveStreamUrl(camera.id)}?try=${attempt}`}
      alt={alt ?? `Live picture from ${camera.name}`}
      onError={() => setDropped(true)}
    />
  )
}

/** The words in place of a picture. Never an empty black box: "no picture" and "nothing
 *  is happening" look the same, and only one of them needs somebody to go and look. */
export function NoPicture({ children }: { children: ReactNode }) {
  return <span className="none">{children}</span>
}
