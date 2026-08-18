/**
 * Shared presentation pieces — UX §2 grammar, in one place. FS-1306.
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

// SAC-60. The tint is the video's hue; the TEXT is the deep sibling of it.
//
// On the dark theme `text-ok` on `bg-ok/20` was legible. Inverted, it is 3.3:1 — small
// coloured text on a pale wash of the same colour, which is the least readable thing a
// badge can be. The deep variants clear AA on exactly this background.
const SESSION_COLOUR: Record<SessionStatus, string> = {
  ACTIVE: 'bg-ok/15 text-okDeep border-ok/40',
  DEPARTING: 'bg-warn/15 text-warnDeep border-warn/40',
  COMPLETED: 'bg-info/15 text-infoDeep border-info/40',
  PROCESSING: 'bg-warn/15 text-warnDeep border-warn/40',
  FAILED: 'bg-critical/15 text-critical border-critical/40',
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
      <span className="text-xs text-inkMuted">{label ?? status}</span>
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
    <div
      className="rounded border border-warn/50 bg-warn/15 px-3 py-2 text-sm font-medium text-warnDeep"
      role="alert"
    >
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
      <div className="text-xs uppercase tracking-wide text-inkMuted">{label}</div>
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
    <section className="rounded-lg border border-line bg-surface">
      <header className="flex items-center justify-between border-b border-line px-4 py-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-inkMuted">{title}</h2>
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
  tone?: 'default' | 'primary' | 'accent' | 'danger'
  disabled?: boolean
}) {
  // `okDeep` and not `ok` for the fill: white on `ok` is 3.3:1, which fails AA for
  // 14px semibold button text. Same hue, readable label.
  const tones = {
    default: 'bg-surfaceSunken hover:bg-lineStrong text-ink border border-line',
    primary: 'bg-okDeep hover:bg-okDeep/90 text-white',
    accent: 'bg-accent hover:bg-accent/90 text-white',
    danger: 'bg-critical hover:bg-critical/90 text-white',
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
  return <p className="py-6 text-center text-sm text-inkFaint">{children}</p>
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

/** SAC-58. A stored `duration_s`, rendered.
 *
 *  Separate from `formatDuration` on purpose: that one takes two timestamps and falls
 *  back to "now" for an open interval, which is right for a running clock and wrong for a
 *  finished figure. Passing a stored duration through it would have meant converting a
 *  number back into a fake pair of dates. */
export function formatSeconds(total: number | null): string {
  if (total === null || !Number.isFinite(total) || total < 0) return '—'
  const seconds = Math.floor(total)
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
