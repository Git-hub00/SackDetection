/**
 * The loads that are open right now, kept current.
 *
 * Three sources have to agree, and this is where they are reconciled:
 *
 * 1. **REST** is the authority on the figure. A load's count is decided server-side by one
 *    consolidation function (correction, then the highest per-camera tally, then the
 *    session's own net), and the per-camera breakdown only exists there. The frontend does
 *    not re-derive any of it.
 * 2. **The socket** is what makes it move. A count message carries every total, so the
 *    headline advances the moment a sack lands rather than on the next poll. The overlay is
 *    dropped whenever a fetch returns, so the server's figure always wins in the end and
 *    the two can never diverge for longer than the refetch delay.
 * 3. **A refetch, throttled**, is what brings the per-camera figures and the consolidation
 *    note along behind it. Refetching on literally every sack would be a request every few
 *    seconds per running load; the throttle below is the compromise, and it is the same
 *    three seconds the workers already take to notice a settings change, so nothing here is
 *    slower than the rest of the system already feels.
 *
 * `resyncKey` from the socket forces a full refetch on every (re)connect: what happened
 * while the socket was down cannot be inferred from the messages that did arrive (FS-707).
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type SessionDetail } from '../api/client'
import { useFetch } from './useFetch'
import { useLive, useLiveMessages } from '../ws/LiveContext'

/** No more than one refetch of the open loads in this window. */
export const REFETCH_THROTTLE_MS = 3_000
/** A poll, so a load that ends while the socket is quiet does not linger on screen. */
export const RUNNING_POLL_MS = 15_000

interface LiveTotals {
  loaded: number
  removed: number
  net: number
  human: number
  /** When the count was committed. Compared against the fetched row's `last_count_at` so
   *  the overlay is dropped exactly when the server's own figure has caught up with it,
   *  rather than on a timer that could drop it while it was still the newer of the two. */
  ts: string
}

export interface RunningLoads {
  loads: SessionDetail[]
  error: string | null
  loading: boolean
  reload: () => void
}

export function useRunningLoads(): RunningLoads {
  const { resyncKey } = useLive()
  const [tick, setTick] = useState(0)
  const [totals, setTotals] = useState<Record<number, LiveTotals>>({})
  const throttle = useRef(0)

  const bump = useCallback(() => {
    const now = Date.now()
    if (now - throttle.current < REFETCH_THROTTLE_MS) return
    throttle.current = now
    setTick((n) => n + 1)
  }, [])

  const open = useFetch(
    () => api.sessions({ type: 'LIVE', status: 'ACTIVE,DEPARTING', per_page: 50 }),
    [resyncKey, tick],
  )
  const ids = (open.data?.items ?? []).map((load) => load.id).join(',')
  // The breakdown is only on the detail, so one call each. There is one open load per
  // loading point and a mill has a handful of points, so this is a handful of requests.
  const details = useFetch(
    () => Promise.all((open.data?.items ?? []).map((load) => api.session(load.id))),
    [ids, resyncKey, tick],
  )

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'count') {
          setTotals((was) => ({
            ...was,
            [message.session_id]: {
              loaded: message.loaded,
              removed: message.removed,
              net: message.net,
              human: message.human_count,
              ts: message.ts,
            },
          }))
          bump()
        }
        // A load opening or closing changes which cards exist, so it is not throttled
        // away — the list itself is wrong until it is refetched.
        if (message.t === 'session') setTick((n) => n + 1)
      },
      [bump],
    ),
  )

  useEffect(() => {
    const timer = window.setInterval(() => setTick((n) => n + 1), RUNNING_POLL_MS)
    return () => window.clearInterval(timer)
  }, [])

  const loads = (details.data ?? []).map((load) => {
    const live = totals[load.id]
    if (!live) return load
    // The fetched row already includes this count, so it is the better answer: it also
    // carries the per-camera breakdown, which the message does not.
    if (load.last_count_at && new Date(load.last_count_at) >= new Date(live.ts)) return load
    return {
      ...load,
      loaded_count: live.loaded,
      removed_count: live.removed,
      net_count: live.net,
      human_count: live.human,
      // The load's figure advances with the message ONLY where the server's own resolution
      // had already come down to the session net — no correction, no per-camera tallies. A
      // count message carries no camera, so moving a consolidated figure with it would be a
      // second, quieter version of the consolidation rule.
      final_count: load.final_count === load.net_count ? live.net : load.final_count,
    }
  })

  return {
    loads,
    error: open.error ?? details.error,
    loading: open.loading || details.loading,
    reload: () => setTick((n) => n + 1),
  }
}
