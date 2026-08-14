/**
 * REST fetching with the two behaviours every screen here needs.
 *
 * 1. **A failed refetch does not blank the screen.** The previous data stays and
 *    the error is shown beside it. Replacing a table with an error page because one
 *    poll timed out loses information the operator already had.
 * 2. **A late response cannot overwrite a newer one.** Each run carries a sequence
 *    number and a stale reply is dropped, so switching filters quickly cannot leave
 *    the table showing the results of a filter that is no longer selected.
 * 3. **Data is dropped when the QUESTION changes, kept when only the answer is
 *    refreshed.** These are not the same thing, and conflating them put one record's
 *    figures under another record's heading: navigating `/sessions/7` → `/sessions/8`
 *    left session 7's net, gaps and corrections on screen under session 8's id until
 *    the fetch returned. Rule 1 is about a *reload* of the same query — showing
 *    slightly old data with a warning beats showing nothing. Rule 3 is about a
 *    *different* query, where the old data is not old, it is about something else.
 */

import { useCallback, useEffect, useRef, useState } from 'react'

export interface Fetched<T> {
  data: T | null
  error: string | null
  loading: boolean
  reload: () => void
}

export function useFetch<T>(load: () => Promise<T>, deps: unknown[]): Fetched<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [nonce, setNonce] = useState(0)
  const latest = useRef(0)
  const loadRef = useRef(load)
  loadRef.current = load
  const previousDeps = useRef<unknown[] | null>(null)

  useEffect(() => {
    const run = ++latest.current
    let alive = true
    // A changed dependency means a different question is being asked, so whatever is
    // on screen is an answer to the previous one. Clearing it makes the screen show
    // its loading state instead of the wrong record's numbers under the right
    // record's heading. A bare `reload()` does not come through here, so a refresh of
    // the same query still keeps its data (rule 1).
    const before = previousDeps.current
    previousDeps.current = deps
    if (before !== null && (before.length !== deps.length || deps.some((d, i) => !Object.is(d, before[i])))) {
      setData(null)
      setError(null)
    }
    setLoading(true)
    loadRef
      .current()
      .then((value) => {
        if (!alive || run !== latest.current) return
        setData(value)
        setError(null)
      })
      .catch((exc: unknown) => {
        if (!alive || run !== latest.current) return
        // `data` is deliberately left alone: stale-with-a-warning beats blank.
        setError(exc instanceof Error ? exc.message : String(exc))
      })
      .finally(() => {
        if (alive && run === latest.current) setLoading(false)
      })
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce])

  const reload = useCallback(() => setNonce((value) => value + 1), [])
  return { data, error, loading, reload }
}

/** Call `fn` every `intervalMs` while mounted. Used where no push exists. */
export function useInterval(fn: () => void, intervalMs: number): void {
  const ref = useRef(fn)
  ref.current = fn
  useEffect(() => {
    const timer = window.setInterval(() => ref.current(), intervalMs)
    return () => window.clearInterval(timer)
  }, [intervalMs])
}
