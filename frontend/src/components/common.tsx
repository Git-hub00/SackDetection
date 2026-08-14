/**
 * Shared presentation pieces — UX §2 grammar, in one place.
 *
 * The point of centralising these is that a count and its caveats must always be
 * rendered together. `BannerStrip`, `BringUpBanner` and `StaleBadge` are the three
 * things that stop a figure on this dashboard from being read as more certain than
 * it is, so they live next to the count components rather than in whichever screen
 * remembered to add them.
 */

import type { ReactNode } from 'react'
import type { CameraStatus, ConnectionState, SessionStatus } from '../api/client'

export const BRING_UP_TEXT = 'Bring-up model — counts not production-valid'

const STATUS_COLOUR: Record<CameraStatus, string> = {
  OK: 'bg-ok',
  POOR_VIEW: 'bg-warn',
  OFFLINE: 'bg-critical',
  UNREACHABLE: 'bg-critical',
}

const SESSION_COLOUR: Record<SessionStatus, string> = {
  ACTIVE: 'bg-ok/20 text-ok border-ok/40',
  DEPARTING: 'bg-warn/20 text-warn border-warn/40',
  COMPLETED: 'bg-info/20 text-info border-info/40',
  PROCESSING: 'bg-warn/20 text-warn border-warn/40',
  FAILED: 'bg-critical/20 text-critical border-critical/40',
}

export function StatusDot({ status, label }: { status: CameraStatus; label?: string }) {
  return (
    <span className="inline-flex items-center gap-1.5" title={status}>
      <span
        className={`inline-block h-2.5 w-2.5 rounded-full ${STATUS_COLOUR[status]}`}
        aria-hidden="true"
      />
      {/* The status is in text too, not colour alone: WCAG AA, and a colour-blind
          operator must be able to read the same fact (UX accessibility note). */}
      <span className="text-xs text-slate-300">{label ?? status}</span>
    </span>
  )
}

export function SessionBadge({ status }: { status: SessionStatus }) {
  return (
    <span className={`rounded border px-2 py-0.5 text-xs font-medium ${SESSION_COLOUR[status]}`}>
      {status}
    </span>
  )
}

/** The red/orange strip at the top of every screen (FS-602). */
export function BannerStrip({ banners }: { banners: { text: string; severity: 'red' | 'orange' }[] }) {
  if (banners.length === 0) return null
  return (
    <div className="space-y-1" role="alert">
      {banners.map((banner) => (
        <div
          key={banner.text}
          className={`rounded px-3 py-2 text-sm font-medium ${
            banner.severity === 'red' ? 'bg-critical text-white' : 'bg-warn text-white'
          }`}
        >
          {banner.text}
        </div>
      ))}
    </div>
  )
}

/** Shown whenever no model has cleared NFR-204. Never dismissible. */
export function BringUpBanner({ active }: { active: boolean }) {
  if (!active) return null
  return (
    <div className="rounded border border-warn/50 bg-warn/15 px-3 py-2 text-sm text-warn" role="alert">
      {BRING_UP_TEXT}
    </div>
  )
}

/** The live socket's own state. A screen that has lost its feed must look like it. */
/** One sentence per state, because "stale" alone does not say what to do next. */
const STALE_TEXT: Record<Exclude<ConnectionState, 'open'>, string> = {
  connecting: 'Reconnecting — figures may be stale',
  closed: 'Disconnected — figures are stale',
  // The feed is connected and delivering nothing. Said plainly, because it looks
  // exactly like a working feed on a quiet minute and it is not one.
  silent: 'No updates received — figures are stale',
}

export function StaleBadge({ state }: { state: ConnectionState }) {
  if (state === 'open') return null
  return (
    <span
      className="rounded bg-critical px-2 py-0.5 text-xs font-semibold text-white"
      role="status"
    >
      {STALE_TEXT[state]}
    </span>
  )
}

export function Count({
  label,
  value,
  size = 'normal',
}: {
  label: string
  value: number | string
  size?: 'normal' | 'large'
}) {
  return (
    <div>
      <div className="text-xs uppercase tracking-wide text-slate-400">{label}</div>
      {/* Net is rendered largest by UX principle 1 — the number an operator reads
          first is the one they are accountable for. */}
      <div className={size === 'large' ? 'text-5xl font-bold' : 'text-xl font-semibold'}>
        {value}
      </div>
    </div>
  )
}

export function Panel({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="rounded-lg border border-slate-800 bg-slate-900/60">
      <header className="flex items-center justify-between border-b border-slate-800 px-4 py-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-300">{title}</h2>
        {actions}
      </header>
      <div className="p-4">{children}</div>
    </section>
  )
}

export function Button({
  children,
  onClick,
  tone = 'default',
  disabled,
}: {
  children: ReactNode
  onClick?: () => void
  tone?: 'default' | 'primary' | 'danger'
  disabled?: boolean
}) {
  const tones = {
    default: 'bg-slate-800 hover:bg-slate-700 text-slate-100',
    primary: 'bg-ok hover:bg-ok/80 text-white',
    danger: 'bg-critical hover:bg-critical/80 text-white',
  }
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`rounded px-3 py-1.5 text-sm font-medium disabled:opacity-40 ${tones[tone]}`}
    >
      {children}
    </button>
  )
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null
  return (
    <div className="rounded border border-critical/50 bg-critical/15 px-3 py-2 text-sm text-critical" role="alert">
      {error}
    </div>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-6 text-center text-sm text-slate-500">{children}</p>
}

export function formatTime(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString()
}

export function formatDuration(from: string | null, to: string | null): string {
  if (!from) return '—'
  const start = new Date(from).getTime()
  const end = to ? new Date(to).getTime() : Date.now()
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return '—'
  const seconds = Math.floor((end - start) / 1000)
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m ${seconds % 60}s`
}

export function formatBytes(bytes: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`
}
