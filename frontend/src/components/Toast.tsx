/**
 * The line that appears bottom-right when something has happened.
 *
 * It exists so an action that changes a stored setting says so. A checkbox that saves
 * silently is indistinguishable from one that failed to save, and the operator's next
 * move — try again, or walk away — depends on knowing which.
 *
 * One at a time, replaced rather than stacked: two overlapping toasts is a queue nobody
 * asked to read.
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

/** Long enough to read a sentence, short enough not to sit over the Finish button. */
export const TOAST_MS = 2800

interface Shown {
  text: string
  icon: string
}

const ToastCtx = createContext<((text: string, icon?: string) => void) | null>(null)

export function ToastProvider({ children }: { children: ReactNode }) {
  const [shown, setShown] = useState<Shown | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const toast = useCallback((text: string, icon = '✓') => {
    setShown({ text, icon })
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setShown(null), TOAST_MS)
  }, [])

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
    },
    [],
  )

  const value = useMemo(() => toast, [toast])
  return (
    <ToastCtx.Provider value={value}>
      {children}
      {/* `role="status"` so the sentence reaches a screen reader too: the toast is
          sometimes the ONLY confirmation that a setting was stored. */}
      <div className={`toast${shown ? ' on' : ''}`} role="status">
        <span>{shown?.icon ?? '✓'}</span>
        <span>{shown?.text ?? ''}</span>
      </div>
    </ToastCtx.Provider>
  )
}

export function useToast(): (text: string, icon?: string) => void {
  const value = useContext(ToastCtx)
  if (!value) throw new Error('useToast outside ToastProvider')
  return value
}
