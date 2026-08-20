import { useEffect, useState } from 'react'

/**
 * A clock that re-renders whatever is showing an elapsed time.
 *
 * "Running for 11 min" frozen at the value it had when the page was drawn is worse than
 * no figure at all — it is a stopped clock that looks like a running one, sitting next to
 * a count that is moving.
 */
export function useNow(everyMs = 30_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), everyMs)
    return () => window.clearInterval(timer)
  }, [everyMs])
  return now
}
