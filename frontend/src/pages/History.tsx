/**
 * History — UX §4.4, FS-706.
 *
 * The filter set is the requirement, so it is spelled out rather than reduced to a
 * search box: date range, vehicle, exact/range final count, status, session type,
 * has-alerts, has-unreviewed-alerts.
 *
 * Two presentation rules the table has to keep:
 *
 * * When a session has been corrected, the AI's net is still shown. A row that
 *   displayed only the corrected figure would make the original unrecoverable at a
 *   glance, and BR-23 exists precisely so the original survives.
 * * `unreviewed > 0` is orange, not a neutral number. An unreviewed alert is work
 *   outstanding, and the History table is where an operator decides what to open.
 */

import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type SessionSummary } from '../api/client'
import { useFetch } from '../hooks/useFetch'
import { useLive } from '../ws/LiveContext'
import {
  Button,
  Empty,
  ErrorNote,
  Panel,
  SessionBadge,
  formatDuration,
  formatTime,
} from '../components/common'

interface Filters {
  from: string
  to: string
  vehicle: string
  net: string
  net_min: string
  net_max: string
  status: string
  type: string
  has_alerts: boolean
  has_unreviewed: boolean
}

const EMPTY: Filters = {
  from: '',
  to: '',
  vehicle: '',
  net: '',
  net_min: '',
  net_max: '',
  status: '',
  type: '',
  has_alerts: false,
  has_unreviewed: false,
}

const PER_PAGE = 25

export function History() {
  const { resyncKey } = useLive()
  const [filters, setFilters] = useState<Filters>(EMPTY)
  const [applied, setApplied] = useState<Filters>(EMPTY)
  const [page, setPage] = useState(1)

  // The keys are the API's own query-parameter names (TDD §6). Naming them
  // anything else here is a filter that silently does nothing.
  const query = {
    date_from: applied.from || undefined,
    date_to: applied.to || undefined,
    vehicle: applied.vehicle || undefined,
    count: applied.net || undefined,
    count_min: applied.net_min || undefined,
    count_max: applied.net_max || undefined,
    status: applied.status || undefined,
    type: applied.type || undefined,
    has_alerts: applied.has_alerts || undefined,
    has_unreviewed_alerts: applied.has_unreviewed || undefined,
    page,
    per_page: PER_PAGE,
  }
  const sessions = useFetch(() => api.sessions(query), [JSON.stringify(query), resyncKey])

  const set = <K extends keyof Filters>(key: K, value: Filters[K]) =>
    setFilters((current) => ({ ...current, [key]: value }))

  const apply = () => {
    setApplied(filters)
    setPage(1)
  }
  const clear = () => {
    setFilters(EMPTY)
    setApplied(EMPTY)
    setPage(1)
  }

  const items = sessions.data?.items ?? []
  const total = sessions.data?.page.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PER_PAGE))

  return (
    <div className="space-y-3">
      <Panel
        title="Filters"
        actions={
          <span className="flex gap-2">
            <Button onClick={clear}>Clear</Button>
            <Button tone="primary" onClick={apply}>
              Apply
            </Button>
          </span>
        }
      >
        <div className="grid gap-3 text-xs sm:grid-cols-3 lg:grid-cols-4">
          <Field label="From">
            <input
              type="datetime-local"
              value={filters.from}
              onChange={(event) => set('from', event.target.value)}
              className={INPUT}
            />
          </Field>
          <Field label="To">
            <input
              type="datetime-local"
              value={filters.to}
              onChange={(event) => set('to', event.target.value)}
              className={INPUT}
            />
          </Field>
          <Field label="Vehicle label">
            <input
              value={filters.vehicle}
              onChange={(event) => set('vehicle', event.target.value)}
              placeholder="Vehicle-2026-08-14-003"
              className={INPUT}
            />
          </Field>
          <Field label="Status">
            <select
              value={filters.status}
              onChange={(event) => set('status', event.target.value)}
              className={INPUT}
            >
              <option value="">Any</option>
              {['ACTIVE', 'DEPARTING', 'COMPLETED', 'PROCESSING', 'FAILED'].map((status) => (
                <option key={status} value={status}>
                  {status}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Type">
            <select
              value={filters.type}
              onChange={(event) => set('type', event.target.value)}
              className={INPUT}
            >
              <option value="">Any</option>
              <option value="LIVE">Live</option>
              <option value="UPLOAD">Uploaded video analysis</option>
            </select>
          </Field>
          <Field label="Final count (exact)">
            <input
              type="number"
              min={0}
              value={filters.net}
              onChange={(event) => set('net', event.target.value)}
              className={INPUT}
            />
          </Field>
          <Field label="Count min">
            <input
              type="number"
              min={0}
              value={filters.net_min}
              onChange={(event) => set('net_min', event.target.value)}
              className={INPUT}
            />
          </Field>
          <Field label="Count max">
            <input
              type="number"
              min={0}
              value={filters.net_max}
              onChange={(event) => set('net_max', event.target.value)}
              className={INPUT}
            />
          </Field>
          <label className="flex items-end gap-2 text-slate-300">
            <input
              type="checkbox"
              checked={filters.has_alerts}
              onChange={(event) => set('has_alerts', event.target.checked)}
            />
            Has alerts
          </label>
          <label className="flex items-end gap-2 text-slate-300">
            <input
              type="checkbox"
              checked={filters.has_unreviewed}
              onChange={(event) => set('has_unreviewed', event.target.checked)}
            />
            Has unreviewed alerts
          </label>
        </div>
      </Panel>

      <ErrorNote error={sessions.error} />

      <Panel title={`Sessions (${total})`}>
        {items.length === 0 ? (
          <Empty>{sessions.loading ? 'Loading…' : 'No sessions match these filters.'}</Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="py-2 pr-3">ID</th>
                  <th className="py-2 pr-3">Type</th>
                  <th className="py-2 pr-3">Vehicle</th>
                  <th className="py-2 pr-3">Started</th>
                  <th className="py-2 pr-3">Duration</th>
                  <th className="py-2 pr-3 text-right">Net</th>
                  <th className="py-2 pr-3 text-right">Alerts</th>
                  <th className="py-2 pr-3">Flags</th>
                  <th className="py-2">Status</th>
                </tr>
              </thead>
              <tbody>
                {items.map((session) => (
                  <Row key={session.id} session={session} />
                ))}
              </tbody>
            </table>
          </div>
        )}

        {pages > 1 && (
          <div className="mt-3 flex items-center gap-3 text-xs text-slate-400">
            <Button disabled={page <= 1} onClick={() => setPage((value) => value - 1)}>
              Previous
            </Button>
            <span>
              Page {page} of {pages}
            </span>
            <Button disabled={page >= pages} onClick={() => setPage((value) => value + 1)}>
              Next
            </Button>
          </div>
        )}
      </Panel>
    </div>
  )
}

function Row({ session }: { session: SessionSummary }) {
  const corrected = session.corrected_net !== null
  return (
    <tr className="border-t border-slate-800 hover:bg-slate-800/40">
      <td className="py-2 pr-3">
        <Link to={`/sessions/${session.id}`} className="text-info underline">
          #{session.id}
        </Link>
      </td>
      <td className="py-2 pr-3">
        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-300">
          {session.type === 'UPLOAD' ? 'upload' : 'live'}
        </span>
      </td>
      <td className="py-2 pr-3 text-slate-200">{session.vehicle_label}</td>
      <td className="py-2 pr-3 text-slate-400">{formatTime(session.started_at)}</td>
      <td className="py-2 pr-3 text-slate-400">
        {formatDuration(session.started_at, session.ended_at)}
      </td>
      <td className="py-2 pr-3 text-right font-semibold tabular-nums text-slate-100">
        {session.net_count}
        {/* The AI's figure stays visible; the correction is shown beside it. */}
        {corrected && (
          <span className="ml-1 font-normal text-info" title="Corrected by an operator">
            → {session.corrected_net}
          </span>
        )}
      </td>
      <td
        className={`py-2 pr-3 text-right tabular-nums ${
          session.unreviewed_alert_count > 0 ? 'font-semibold text-warn' : 'text-slate-400'
        }`}
      >
        {session.alert_count}
        {session.unreviewed_alert_count > 0 && ` (${session.unreviewed_alert_count} new)`}
      </td>
      <td className="py-2 pr-3 text-[11px]">
        {/* An incomplete count must not look identical to a clean one in a list an
            operator scans rather than reads (FS-1103/BR-19). */}
        {session.has_unverified_gap && (
          <span className="block font-semibold text-critical">unverified / missing video</span>
        )}
        {session.preexisting_sacks && (
          <span className="block text-slate-400">pre-existing sacks</span>
        )}
      </td>
      <td className="py-2">
        <SessionBadge status={session.status as SessionSummary['status']} />
      </td>
    </tr>
  )
}

const INPUT =
  'w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100 focus:border-info focus:outline-none'

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-slate-400">{label}</span>
      {children}
    </label>
  )
}
