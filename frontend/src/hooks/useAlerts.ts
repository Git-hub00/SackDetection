/**
 * The alert queue, on screen — the consumer that did not exist.
 *
 * `GET /api/alerts` has served every SYSTEM write failure, every counting uncertainty, every
 * camera outage period, the clock skew and the storage alert since it was written.
 * `grep -rln "api/alerts" src/` found the client function and **no caller**: the endpoint
 * existed end to end on the wire and nothing in the application asked it a question. So the
 * server computed a specific, operator-facing sentence for each of them and it reached
 * nobody.
 *
 * ## Two questions, and they must not be answered with each other
 *
 * `system.py` carries the comment this hook is built around, and it was earned:
 *
 * > "Still happening" and "nobody has looked at it" are different facts, and the banner strip
 * > needs the first one. Driving banners off `unreviewed` meant marking an alert reviewed
 * > removed the "Camera Offline — Sack Count May Be Incomplete" banner while the camera was
 * > still down (FS-602: banners clear on condition END).
 *
 * So there are two hooks, not one with a flag:
 *
 * * `useActiveAlerts` asks `active=true` (`ended_at IS NULL`) — the FS-602 banner strip.
 *   Marking one reviewed changes nothing here, which is the whole point.
 * * `useUnreviewedAlerts` asks `unreviewed=true` (`reviewed_at IS NULL`) — the FS-604 review
 *   queue. Nothing auto-expires from it; only "Mark reviewed" empties it.
 *
 * The two sets overlap and neither contains the other. A camera that is still offline and
 * nobody has looked at is in both. A camera that came back yesterday and nobody has looked at
 * is only in the queue. And a **failed count write is only ever in the queue**: it is written
 * closed (`ended_at = started_at`) because the write failed at an instant rather than being an
 * ongoing condition, so it is invisible to the banner strip by design. That is why the load's
 * own page carries `count_integrity` — a banner alone would not have surfaced the fault this
 * work exists to close.
 *
 * ## Kept current the way the rest of the product is
 *
 * `resyncKey` forces a full refetch on every (re)connect: FS-707 says a client must not
 * assume it saw what happened while the socket was down. An `alert` push refetches rather
 * than patching a local list — the server decides what is active, and a client that
 * maintained its own copy would eventually hold a banner the server had closed.
 */

import { useCallback, useEffect } from 'react'
import { api, type Alert } from '../api/client'
import { useFetch, useInterval, type Fetched } from './useFetch'
import { useLive, useLiveMessages } from '../ws/LiveContext'

/**
 * How many rows either question comes back with at most.
 *
 * Nothing auto-expires from the FS-604 queue, so it grows without bound and this cap is
 * real rather than theoretical. It is stated on the screen — `Alerts.tsx` prints how many
 * it is showing — for the same reason the Loads table states its page size: "no matches
 * here" and "no such alert" must not be confusable.
 */
export const ALERT_LIMIT = 500

/** A poll, so a condition that ends while the socket is quiet does not sit on screen. */
export const ALERT_POLL_MS = 30_000

/**
 * Every mounted alert query, so a change made in THIS tab reaches all of them at once.
 *
 * Measured in a browser before this existed: ticking a row on the Alerts screen took the
 * list from three rows to two and left the rail badge reading 3. Two answers to one
 * question, inches apart, with nothing to say which was current — the fault this product
 * keeps correcting, rebuilt by a fix for a neighbouring one.
 *
 * The server publishes on review too, so every OTHER open dashboard is corrected by the
 * socket. This is for the tab that made the change: it already knows, and it must not
 * contradict itself for up to `ALERT_POLL_MS` while the news goes round the houses — least
 * of all when the socket is down, which is a state this application is explicit about.
 *
 * A module-level set rather than a context provider. There is nothing to configure and no
 * value to read, so a provider would be a wrapper that exists to be wrapped; and a hook
 * that works wherever it is called cannot be forgotten on a new screen.
 */
const listeners = new Set<() => void>()

/** Re-read every mounted alert query now. Called after a write this client made. */
export const alertsChanged = (): void => {
  for (const listener of [...listeners]) listener()
}

function useAlertQuery(filters: Record<string, unknown>, key: string): Fetched<Alert[]> {
  const { resyncKey } = useLive()
  const query = useFetch(
    () => api.alerts({ ...filters, limit: ALERT_LIMIT }),
    // `key` and not `filters`: an object literal is a new identity every render, and
    // `useFetch` drops its data when a dependency changes — so passing the object would
    // blank the strip on every render and refetch forever.
    [key, resyncKey],
  )
  useLiveMessages(
    useCallback(
      (message) => {
        // Every alert event, not only `opened`. A `closed` push is what clears a banner,
        // and an `updated` one is a condition whose text changed under the same row — a
        // disk going from "recording will stop at 95%" to "recording has STOPPED". A strip
        // that only listened for `opened` would keep announcing the harmless half.
        if (message.t === 'alert') query.reload()
      },
      [query.reload],
    ),
  )
  useEffect(() => {
    const listener = () => query.reload()
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  }, [query.reload])
  useInterval(query.reload, ALERT_POLL_MS)
  return query
}

/** Conditions that are still happening — the FS-602 banner strip. */
export function useActiveAlerts(): Fetched<Alert[]> {
  return useAlertQuery({ active: true }, 'active')
}

/** Everything nobody has looked at — the FS-604 review queue. */
export function useUnreviewedAlerts(): Fetched<Alert[]> {
  return useAlertQuery({ unreviewed: true }, 'unreviewed')
}
