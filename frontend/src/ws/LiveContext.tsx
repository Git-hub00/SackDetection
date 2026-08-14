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
 * * `state` is the socket's own state. Render it. A screen that shows a number
 *   while `state !== 'open'` must show `StaleBadge` next to it.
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

export function LiveProvider({
  children,
  connect = connectLive,
}: {
  children: ReactNode
  /** Injected in tests; production always uses the real socket. */
  connect?: typeof connectLive
}) {
  const [state, setState] = useState<ConnectionState>('connecting')
  const [resyncKey, setResyncKey] = useState(0)
  const [resyncHints, setResyncHints] = useState<string[]>([])
  const [bringUp, setBringUp] = useState(true) // cautious until the server says otherwise
  const [modelVersion, setModelVersion] = useState<string | null>(null)
  const listeners = useRef(new Set<Listener>())

  const subscribe = useCallback((listener: Listener) => {
    listeners.current.add(listener)
    return () => {
      listeners.current.delete(listener)
    }
  }, [])

  useEffect(() => {
    const stop = connect({
      onState: setState,
      onResync: () => setResyncKey((key) => key + 1),
      onMessage: (message) => {
        if (message.t === 'hello') {
          setBringUp(message.bring_up_model)
          setModelVersion(message.model_version_name)
          setResyncHints(message.resync)
        }
        if (message.t === 'ping') return
        for (const listener of listeners.current) listener(message)
      },
    })
    return stop
  }, [connect])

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
