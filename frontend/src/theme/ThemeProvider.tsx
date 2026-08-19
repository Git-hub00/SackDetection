/**
 * Which theme is in force, and where that fact lives.
 *
 * Two independent choices, because they answer two different questions: light or dark
 * is about the room, the palette is about taste. Keeping them separate is what makes
 * eight colours work in both grounds instead of sixteen half-finished themes.
 *
 * The choice is applied by setting `data-theme` and `data-skin` on the ROOT element and
 * nothing else. No component reads a colour from JavaScript, so a screen cannot end up
 * painted from a stale copy of the palette: the cascade does the work, and a theme
 * change is one attribute write.
 *
 * It is remembered in `localStorage`. A mill office PC gets used by whoever is on shift
 * and re-picking the theme every morning is the kind of small insult that makes software
 * feel like it is not yours.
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
import { DEFAULT_MODE, DEFAULT_SKIN, type Mode, type SkinId, THEMES } from './themes'

export const THEME_STORAGE_KEY = 'sackcount.theme'

interface ThemeValue {
  mode: Mode
  skin: SkinId
  setMode: (mode: Mode) => void
  setSkin: (skin: SkinId) => void
}

const ThemeCtx = createContext<ThemeValue | null>(null)

const isSkin = (value: unknown): value is SkinId =>
  typeof value === 'string' && THEMES.some((theme) => theme.id === value)

function readStored(): { mode: Mode; skin: SkinId } {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    if (!raw) return { mode: DEFAULT_MODE, skin: DEFAULT_SKIN }
    const parsed = JSON.parse(raw) as { mode?: unknown; skin?: unknown }
    return {
      mode: parsed.mode === 'dark' ? 'dark' : 'light',
      // An unknown skin falls back rather than being written to the attribute: a
      // `data-skin` no stylesheet matches leaves the page on the bare :root tokens,
      // which looks like a broken theme rather than a missing one.
      skin: isSkin(parsed.skin) ? parsed.skin : DEFAULT_SKIN,
    }
  } catch {
    // A blocked or corrupt localStorage must not stop the application loading.
    return { mode: DEFAULT_MODE, skin: DEFAULT_SKIN }
  }
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [{ mode, skin }, set] = useState(readStored)

  useEffect(() => {
    const root = document.documentElement
    root.dataset.theme = mode
    root.dataset.skin = skin
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify({ mode, skin }))
    } catch {
      /* remembering the choice is a courtesy, not a requirement */
    }
  }, [mode, skin])

  const setMode = useCallback((next: Mode) => set((was) => ({ ...was, mode: next })), [])
  const setSkin = useCallback((next: SkinId) => set((was) => ({ ...was, skin: next })), [])

  const value = useMemo(() => ({ mode, skin, setMode, setSkin }), [mode, skin, setMode, setSkin])
  return <ThemeCtx.Provider value={value}>{children}</ThemeCtx.Provider>
}

export function useTheme(): ThemeValue {
  const value = useContext(ThemeCtx)
  if (!value) throw new Error('useTheme outside ThemeProvider')
  return value
}
