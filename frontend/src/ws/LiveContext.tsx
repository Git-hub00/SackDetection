/**
 * One live socket for the whole application.
 *
 * Every screen needs the same two things from it — push updates and an honest
 * signal about whether those updates are still arriving — and opening a socket per
 * screen would mean six reconnect storms instead of one, plus six chances for a
 * screen to keep rendering a count from a feed that closed.
 *
 * The contract for consumers:
 *
 * * `state` is what the feed is actually doing, which is NOT the same as what the
 *   socket object says. A screen that shows a live count while `state !== 'open'` must say so
 *   next to the figure — `CountingPill` is what does that, and it is the only consumer that
 *   needs to: it stops labelling the count as current and states when the last one arrived.
 *
 *   The distinction is the whole reason the watchdog below exists, and the watchdog is
 *   FS-709's mechanism: the keep-alive is what makes silence a measurable fact rather than
 *   an inference. What this provider owes that id is the `silent` state and nothing more —
 *   the wording, and the refusal to judge the count, belong to `CountingPill`.
 *
 *   `readyState` was the only staleness signal, and an open socket that has stopped
 *   delivering looks identical to a healthy one: when the message bus restarted, thirteen
 *   counts were published, none arrived, and every dashboard went on rendering its last
 *   number as current with no badge. The server now pings every 10 s whether or not
 *   anything is happening, so silence is a measurable fault rather than an ambiguity — and
 *   this provider reports `silent` once the pings stop.
 * * `resyncKey` increments on every (re)connect. Refetch from REST when it
 *   changes; do not assume the messages that arrived while the socket was down can
 *   be inferred (FS-707).
 * * `bringUp` comes from the server on every connect and every count message, so a
 *   reconnect cannot lose the bring-up banner.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { connectLive, type ConnectionState, type LiveMessage } from '../api/client'

type Listener = (message: LiveMessage) => void

interface LiveValue {
  state: ConnectionState
  /** Increments on each connect. Use it as an effect dependency to refetch. */
  resyncKey: number
  /** What the server said to refetch on this connect (FS-707). */
  resyncHints: string[]
  bringUp: boolean
  modelVersion: string | null
  subscribe: (listener: Listener) => () => void
}

const LiveCtx = createContext<LiveValue | null>(null)

/**
 * How long the feed may say nothing before it is treated as stale.
 *
 * The server pings every 10 s (`live.py`'s `PUMP_POLL_S`), so 35 s tolerates two
 * missed pings and a slow network before crying wolf. Change the two together: a
 * window shorter than the ping interval would flap on every quiet moment, and one
 * much longer is a count presented as current for that many seconds after the feed
 * has actually died.
 */
export const SILENCE_TIMEOUT_MS = 35_000

export function LiveProvider({
  children,
  connect = connectLive,
}: {
  children: ReactNode
  /** Injected in tests; production always uses the real socket. */
  connect?: typeof connectLive
}) {
  const [socketState, setSocketState] = useState<ConnectionState>('connecting')
  const [silent, setSilent] = useState(false)
  const [resyncKey, setResyncKey] = useState(0)
  const [resyncHints, setResyncHints] = useState<string[]>([])
  const [bringUp, setBringUp] = useState(true) // cautious until the server says otherwise
  const [modelVersion, setModelVersion] = useState<string | null>(null)
  const listeners = useRef(new Set<Listener>())
  const watchdog = useRef<ReturnType<typeof setTimeout> | null>(null)

  const subscribe = useCallback((listener: Listener) => {
    listeners.current.add(listener)
    return () => {
      listeners.current.delete(listener)
    }
  }, [])

  useEffect(() => {
    // Re-armed by ANY message, including a ping. If it ever fires, the socket is
    // open and nothing is coming through it, which reads to a user exactly like a
    // working feed — so it is reported as staleness rather than left to look live.
    const arm = () => {
      if (watchdog.current) clearTimeout(watchdog.current)
      setSilent(false)
      watchdog.current = setTimeout(() => setSilent(true), SILENCE_TIMEOUT_MS)
    }

    const stop = connect({
      onState: (next) => {
        setSocketState(next)
        if (next === 'open') arm()
      },
      onResync: () => setResyncKey((key) => key + 1),
      onMessage: (message) => {
        arm()
        if (message.t === 'hello') {
          setBringUp(message.bring_up_model)
          setModelVersion(message.model_version_name)
          setResyncHints(message.resync)
        }
        if (message.t === 'ping') return
        for (const listener of listeners.current) listener(message)
      },
    })
    return () => {
      if (watchdog.current) clearTimeout(watchdog.current)
      stop()
    }
  }, [connect])

  // A silent socket is reported as `silent`, never `open`. Every consumer already
  // renders "not open" honestly via StaleBadge, so this reaches all seven screens at
  // once rather than each one having to learn about the case separately.
  const state: ConnectionState = socketState === 'open' && silent ? 'silent' : socketState

  const value = useMemo(
    () => ({ state, resyncKey, resyncHints, bringUp, modelVersion, subscribe }),
    [state, resyncKey, resyncHints, bringUp, modelVersion, subscribe],
  )
  return <LiveCtx.Provider value={value}>{children}</LiveCtx.Provider>
}

export function useLive(): LiveValue {
  const value = useContext(LiveCtx)
  if (!value) throw new Error('useLive outside LiveProvider')
  return value
}

/** Subscribe to live messages without re-subscribing on every render. */
export function useLiveMessages(handler: Listener): void {
  const { subscribe } = useLive()
  const ref = useRef(handler)
  ref.current = handler
  useEffect(() => subscribe((message) => ref.current(message)), [subscribe])
}
