/**
 * Alert review — UX §4.5, FS-604.
 *
 * The queue defaults to unreviewed, and **nothing auto-expires**. An alert leaves
 * this queue only when a person marks it reviewed; a system that quietly aged
 * alerts out would let the one uncertainty that mattered disappear unexamined.
 *
 * The evidence clip opens inline, in place, because an alert without its clip is
 * a rumour (UX principle 4) and a queue that makes an operator open a new tab per
 * row is a queue that gets skimmed instead of worked.
 */

import { useCallback, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, mediaUrl, type Alert as AlertRow } from '../api/client'
import { useFetch } from '../hooks/useFetch'
import { useLive, useLiveMessages } from '../ws/LiveContext'
import { Button, Empty, ErrorNote, Panel, formatTime } from '../components/common'

export function Alerts() {
  const [params, setParams] = useSearchParams()
  const { resyncKey } = useLive()
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<number | null>(null)
  const [busy, setBusy] = useState<number | null>(null)

  const unreviewed = params.get('unreviewed') !== 'false'
  const sessionId = params.get('session_id') ?? ''
  const cameraId = params.get('camera_id') ?? ''
  const code = params.get('code') ?? ''
  const severity = params.get('severity') ?? ''

  const filters = {
    unreviewed: unreviewed || undefined,
    session_id: sessionId || undefined,
    camera_id: cameraId || undefined,
    code: code || undefined,
    severity: severity || undefined,
  }
  const alerts = useFetch(() => api.alerts(filters), [JSON.stringify(filters), resyncKey])
  const cameras = useFetch(() => api.cameras(), [resyncKey])

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'alert') alerts.reload()
      },
      [alerts.reload],
    ),
  )

  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }

  const review = async (id: number) => {
    setBusy(id)
    setError(null)
    try {
      await api.reviewAlert(id)
      alerts.reload()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(null)
    }
  }

  const rows = alerts.data ?? []
  const cameraName = (id: number | null) =>
    cameras.data?.find((camera) => camera.id === id)?.name ?? (id === null ? '—' : `camera ${id}`)

  return (
    <div className="space-y-3">
      <Panel title="Alert queue">
        <div className="grid gap-3 text-xs sm:grid-cols-2 lg:grid-cols-5">
          <label className="flex items-end gap-2 text-slate-300">
            <input
              type="checkbox"
              checked={unreviewed}
              onChange={(event) => set('unreviewed', event.target.checked ? '' : 'false')}
            />
            Unreviewed only
          </label>
          <label className="block">
            <span className="mb-1 block text-slate-400">Session</span>
            <input
              value={sessionId}
              onChange={(event) => set('session_id', event.target.value)}
              className={INPUT}
              inputMode="numeric"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-slate-400">Camera</span>
            <select
              value={cameraId}
              onChange={(event) => set('camera_id', event.target.value)}
              className={INPUT}
            >
              <option value="">Any</option>
              {(cameras.data ?? []).map((camera) => (
                <option key={camera.id} value={camera.id}>
                  {camera.name}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="mb-1 block text-slate-400">Type</span>
            <input
              value={code}
              onChange={(event) => set('code', event.target.value)}
              placeholder="UNCERTAIN_CROSSING"
              className={INPUT}
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-slate-400">Severity</span>
            <select
              value={severity}
              onChange={(event) => set('severity', event.target.value)}
              className={INPUT}
            >
              <option value="">Any</option>
              <option value="red">Red</option>
              <option value="orange">Orange</option>
            </select>
          </label>
        </div>
      </Panel>

      <ErrorNote error={error} />
      <ErrorNote error={alerts.error} />

      <Panel title={`${rows.length} alert${rows.length === 1 ? '' : 's'}`}>
        {rows.length === 0 ? (
          <Empty>
            {alerts.loading ? 'Loading…' : 'No unreviewed alerts — all clear.'}
          </Empty>
        ) : (
          <ul className="space-y-2">
            {rows.map((alert) => (
              <Row
                key={alert.id}
                alert={alert}
                cameraName={cameraName(alert.camera_id)}
                expanded={open === alert.id}
                busy={busy === alert.id}
                onToggle={() => setOpen(open === alert.id ? null : alert.id)}
                onReview={() => review(alert.id)}
              />
            ))}
          </ul>
        )}
      </Panel>
    </div>
  )
}

function Row({
  alert,
  cameraName,
  expanded,
  busy,
  onToggle,
  onReview,
}: {
  alert: AlertRow
  cameraName: string
  expanded: boolean
  busy: boolean
  onToggle: () => void
  onReview: () => void
}) {
  const red = alert.severity === 'red'
  return (
    <li
      className={`rounded border ${
        red ? 'border-critical/40 bg-critical/10' : 'border-warn/40 bg-warn/10'
      }`}
    >
      <div className="flex flex-wrap items-center gap-3 px-3 py-2">
        <span className={`font-semibold ${red ? 'text-critical' : 'text-warn'}`}>{alert.code}</span>
        <span className="text-sm text-slate-300">{alert.message}</span>
        <span className="text-xs text-slate-500">{cameraName}</span>
        {alert.session_id !== null && (
          <Link to={`/sessions/${alert.session_id}`} className="text-xs text-info underline">
            session #{alert.session_id}
          </Link>
        )}
        <span className="text-xs text-slate-500">{formatTime(alert.started_at)}</span>
        <span className="ml-auto flex items-center gap-2">
          {alert.reviewed_at ? (
            <span className="text-xs text-slate-400">reviewed {formatTime(alert.reviewed_at)}</span>
          ) : (
            <Button disabled={busy} onClick={onReview}>
              Mark reviewed
            </Button>
          )}
          <Button onClick={onToggle}>{expanded ? 'Hide evidence' : 'Evidence'}</Button>
        </span>
      </div>

      {expanded && (
        <div className="border-t border-slate-800 px-3 py-3">
          {alert.evidence_asset_id === null ? (
            // Said out loud rather than shown as an empty player: "no clip" is a
            // fact the reviewer needs, and a blank box reads as a loading failure.
            //
            // And "never recorded" is not the same as "expired". One is a fault to
            // chase, the other is the retention policy working as designed, and the
            // reviewer's next action differs. The link is nulled when the file is
            // purged, so without this the two were indistinguishable.
            alert.extra?.clip === 'expired' ? (
              <p className="text-xs text-slate-400">
                The evidence clip for this alert has passed its retention period and been
                deleted. Check the session's full video for the period around{' '}
                {formatTime(alert.started_at)}.
              </p>
            ) : (
              <p className="text-xs text-slate-400">
                No evidence clip was saved for this alert. Check the session's full video for the
                period around {formatTime(alert.started_at)}.
              </p>
            )
          ) : (
            <>
              {/* The caveat belongs HERE above all — this is the screen where a
                  reviewer watches the clip and decides whether the count was wrong.
                  A 40%-covered clip that plays without comment leads them to
                  conclude the sack never crossed, when the frames that show it were
                  never recorded (BR-19). */}
              {alert.extra?.clip === 'partial' && (
                <p
                  className="mb-2 rounded border border-warn/50 bg-warn/15 px-2 py-1 text-xs font-medium text-warn"
                  role="alert"
                >
                  Partial evidence — only {Math.round((alert.extra.clip_coverage ?? 0) * 100)}% of
                  this window was recorded. What is missing is not shown below.
                </p>
              )}
              <video
                src={mediaUrl(alert.evidence_asset_id)}
                controls
                className="max-h-80 w-full rounded bg-black"
              />
            </>
          )}
          <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-4">
            <dt className="text-slate-500">Started</dt>
            <dd className="text-slate-300">{formatTime(alert.started_at)}</dd>
            <dt className="text-slate-500">Ended</dt>
            <dd className="text-slate-300">
              {alert.ended_at ? formatTime(alert.ended_at) : 'still active'}
            </dd>
          </dl>
        </div>
      )}
    </li>
  )
}

const INPUT =
  'w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100 focus:border-info focus:outline-none'
