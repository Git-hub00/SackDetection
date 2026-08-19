/**
 * The mill's own settings, fetched once for the whole application.
 *
 * The name is in the top bar of every screen and the retention and auto-start choices are
 * on Settings; fetching it per screen would mean the name could differ between two
 * screens for as long as one of them had a stale copy.
 *
 * When the request fails the name reads "Not named" rather than a plausible-looking
 * default. A screen that invents a mill name is a screen that has invented something
 * else somewhere the operator cannot see.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { api, type SiteSettings } from '../api/client'

interface SiteValue {
  site: SiteSettings | null
  error: string | null
  /** Writes the subset given and keeps what the server stored, not what was sent. */
  save: (patch: Partial<SiteSettings>) => Promise<void>
}

const SiteCtx = createContext<SiteValue | null>(null)

export function SiteProvider({ children }: { children: ReactNode }) {
  const [site, setSite] = useState<SiteSettings | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    api
      .site()
      .then((value) => {
        if (alive) setSite(value)
      })
      .catch((exc: unknown) => {
        if (alive) setError(exc instanceof Error ? exc.message : String(exc))
      })
    return () => {
      alive = false
    }
  }, [])

  const save = useCallback(async (patch: Partial<SiteSettings>) => {
    // The response replaces local state rather than the patch being merged in: the
    // server is what the next screen will read, and a UI that shows what it *sent* is a
    // UI that lies for as long as a write silently did something else.
    const stored = await api.updateSite(patch)
    setSite(stored)
    setError(null)
  }, [])

  const value = useMemo(() => ({ site, error, save }), [site, error, save])
  return <SiteCtx.Provider value={value}>{children}</SiteCtx.Provider>
}

export function useSite(): SiteValue {
  const value = useContext(SiteCtx)
  if (!value) throw new Error('useSite outside SiteProvider')
  return value
}

/** Two letters off the name, so the circle and the name can never disagree. */
export const initialsOf = (name: string | null | undefined): string =>
  (name ?? '')
    .replace(/[^A-Za-z ]/g, ' ')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => word[0].toUpperCase())
    .slice(0, 2)
    .join('') || '—'
