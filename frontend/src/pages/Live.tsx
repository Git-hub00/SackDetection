/**
 * Live screen — UX §4.1, FS-702.
 *
 * Two columns: the annotated stream on the left, one session card per active
 * vehicle on the right. The counts update from the socket, but three things keep
 * that from becoming a lie:
 *
 * * Every card carries the socket state. If the feed dropped, the card says its
 *   figures are stale rather than quietly holding the last number it saw.
 * * On reconnect the whole screen refetches (FS-707) instead of resuming the
 *   stream of deltas, because there is no way to know what was missed.
 * * A count arriving for a session this screen has never fetched triggers a
 *   refetch rather than being rendered from the delta alone — otherwise a session
 *   that started while the operator was on another tab would appear with a net of
 *   1 and no context.
 *
 * "End Loading" needs a second click. It finalises immediately (FS-405), so a
 * mis-click would close a session that is still being loaded.
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type Camera, type SessionSummary } from '../api/client'
import { useFetch, useInterval } from '../hooks/useFetch'
import { useLive, useLiveMessages } from '../ws/LiveContext'
import { CameraTile } from '../components/CameraTile'
import {
  Button,
  Count,
  Empty,
  ErrorNote,
  Panel,
  SessionBadge,
  StaleBadge,
  StatusDot,
  formatDuration,
  formatTime,
} from '../components/common'

const ACTIVE_STATUSES = 'ACTIVE,DEPARTING'

export function Live() {
  const navigate = useNavigate()
  const { state, resyncKey } = useLive()
  const [selected, setSelected] = useState<number | null>(null)
  const [diagnostics, setDiagnostics] = useState(false)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [confirmEnd, setConfirmEnd] = useState<number | null>(null)
  const [flash, setFlash] = useState<Record<number, string>>({})

  const cameras = useFetch<Camera[]>(() => api.cameras(), [resyncKey])
  const areas = useFetch(() => api.areas(), [resyncKey])
  const sessions = useFetch(
    () => api.sessions({ status: ACTIVE_STATUSES, per_page: 20 }),
    [resyncKey],
  )

  const cameraList = cameras.data ?? []
  const active = useMemo(() => sessions.data?.items ?? [], [sessions.data])

  // Default to the area Primary (UX §4.1); fall back to the first camera so the
  // panel is never empty just because no primary has been assigned yet.
  useEffect(() => {
    if (selected !== null || cameraList.length === 0) return
    setSelected((cameraList.find((camera) => camera.is_primary) ?? cameraList[0]).id)
  }, [cameraList, selected])

  const known = useMemo(() => new Set(active.map((session) => session.id)), [active])
  const reload = sessions.reload

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'count') {
          if (!known.has(message.session_id)) {
            reload() // a session this screen has not seen: fetch it whole
            return
          }
          setFlash((current) => ({
            ...current,
            [message.session_id]: message.event === 'LOAD' ? '+1' : '−1',
          }))
          window.setTimeout(
            () =>
              setFlash((current) => {
                const next = { ...current }
                delete next[message.session_id]
                return next
              }),
            800, // the same 800 ms the burned-in overlay flashes for (UX §2)
          )
          reload()
        }
        if (message.t === 'session' || message.t === 'camera') reload()
        if (message.t === 'camera') cameras.reload()
      },
      [known, reload, cameras.reload],
    ),
  )

  // Live was the ONLY screen without this, and it is the default screen — so the one
  // an operator is most likely to be looking at was the one that could not notice a
  // camera going quiet. A worker that dies publishes no `camera` message, so nothing
  // above fires: the dot stayed green and the count stayed frozen, indefinitely.
  // `/api/cameras` reports OFFLINE when no worker has beaten recently, so a plain
  // re-read is all that is needed — the same belt-and-braces Grid already had.
  useInterval(() => {
    cameras.reload()
    sessions.reload()
  }, 15_000)

  const areaOf = (id: number | null) => areas.data?.find((area) => area.id === id)

  const start = async (areaId: number) => {
    setBusy(true)
    setActionError(null)
    try {
      await api.startSession(areaId)
      reload()
    } catch (exc) {
      setActionError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  const end = async (sessionId: number) => {
    setBusy(true)
    setActionError(null)
    try {
      await api.endSession(sessionId)
      setConfirmEnd(null)
      reload()
    } catch (exc) {
      setActionError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  const setMode = async (areaId: number, mode: 'AUTO' | 'MANUAL') => {
    try {
      await api.setAreaMode(areaId, mode)
      areas.reload()
    } catch (exc) {
      setActionError(exc instanceof Error ? exc.message : String(exc))
    }
  }

  const current = cameraList.find((camera) => camera.id === selected)

  return (
    <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
      <div className="space-y-3">
        <Panel
          title="Live view"
          actions={
            <label className="flex items-center gap-2 text-xs text-slate-400">
              <input
                type="checkbox"
                checked={diagnostics}
                onChange={(event) => setDiagnostics(event.target.checked)}
              />
              Diagnostics
            </label>
          }
        >
          {current ? (
            <CameraTile
              id={current.id}
              name={current.name}
              status={current.status}
              belowFloor={current.below_floor}
            />
          ) : (
            <Empty>No cameras configured. Add one in Settings.</Empty>
          )}

          <div className="mt-3 flex flex-wrap gap-2">
            {cameraList.map((camera) => (
              <button
                key={camera.id}
                type="button"
                onClick={() => setSelected(camera.id)}
                className={`flex items-center gap-2 rounded border px-2 py-1 text-xs ${
                  camera.id === selected
                    ? 'border-info bg-info/15 text-info'
                    : 'border-slate-700 text-slate-300 hover:border-slate-500'
                }`}
              >
                {camera.name}
                {camera.is_primary && <span className="text-[10px] uppercase">primary</span>}
                <StatusDot status={camera.status} label="" />
              </button>
            ))}
          </div>

          {/* FR-902: model internals stay behind this toggle, default off. */}
          {diagnostics && current && (
            <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-1 border-t border-slate-800 pt-3 text-xs text-slate-400">
              <dt>Stream</dt>
              <dd className="truncate text-slate-300">{current.stream_url}</dd>
              <dt>Below quality floor</dt>
              <dd className="text-slate-300">{current.below_floor ? 'yes' : 'no'}</dd>
              <dt>Calibrated</dt>
              <dd className="text-slate-300">{current.calibration ? 'yes' : 'no'}</dd>
              <dt>Probe</dt>
              <dd className="text-slate-300">
                {current.probe ? JSON.stringify(current.probe) : '—'}
              </dd>
            </dl>
          )}
        </Panel>
        <ErrorNote error={cameras.error} />
      </div>

      <div className="space-y-3">
        <ErrorNote error={actionError} />
        <ErrorNote error={sessions.error} />
        {/* Without the area list there are no Start Loading controls. Silently, the
            screen just looks like a site with no bays configured. */}
        <ErrorNote error={areas.error} />

        {active.length === 0 && !sessions.loading && (
          <Panel title="Active sessions">
            <Empty>No vehicle is being loaded right now.</Empty>
            <div className="flex flex-wrap gap-2">
              {(areas.data ?? []).map((area) => (
                <Button key={area.id} tone="primary" disabled={busy} onClick={() => start(area.id)}>
                  Start Loading — {area.name}
                </Button>
              ))}
            </div>
          </Panel>
        )}

        {active.map((session) => (
          <SessionCard
            key={session.id}
            session={session}
            areaName={areaOf(session.area_id)?.name ?? '—'}
            flash={flash[session.id]}
            socketState={state}
            busy={busy}
            confirming={confirmEnd === session.id}
            onConfirmEnd={() => setConfirmEnd(session.id)}
            onCancelEnd={() => setConfirmEnd(null)}
            onEnd={() => end(session.id)}
            onOpen={() => navigate(`/sessions/${session.id}`)}
            onAlerts={() => navigate(`/alerts?session_id=${session.id}`)}
            onMode={(mode) => session.area_id !== null && setMode(session.area_id, mode)}
          />
        ))}
      </div>
    </div>
  )
}

function SessionCard({
  session,
  areaName,
  flash,
  socketState,
  busy,
  confirming,
  onConfirmEnd,
  onCancelEnd,
  onEnd,
  onOpen,
  onAlerts,
  onMode,
}: {
  session: SessionSummary
  areaName: string
  flash?: string
  socketState: ReturnType<typeof useLive>['state']
  busy: boolean
  confirming: boolean
  onConfirmEnd: () => void
  onCancelEnd: () => void
  onEnd: () => void
  onOpen: () => void
  onAlerts: () => void
  onMode: (mode: 'AUTO' | 'MANUAL') => void
}) {
  const lastActivity = session.finalized_at ?? session.ended_at ?? session.started_at

  return (
    <Panel
      title={`${session.vehicle_label} · ${areaName}`}
      actions={
        <span className="flex items-center gap-2">
          <StaleBadge state={socketState} />
          <SessionBadge status={session.status as SessionSummary['status']} />
        </span>
      }
    >
      <div className="flex items-end gap-6">
        <div className="relative">
          <Count label="Net loaded" value={session.net_count} size="large" />
          {flash && (
            <span
              className={`absolute -right-8 top-4 text-2xl font-bold ${
                flash === '+1' ? 'text-ok' : 'text-warn'
              }`}
              role="status"
            >
              {flash}
            </span>
          )}
        </div>
        <Count label="Loaded" value={session.loaded_count} />
        <Count label="Removed" value={session.removed_count} />
        {session.corrected_net !== null && (
          <Count label="Corrected" value={session.corrected_net} />
        )}
      </div>

      <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
        <dt className="text-slate-400">Started</dt>
        <dd className="text-slate-200">{formatTime(session.started_at)}</dd>
        <dt className="text-slate-400">Duration</dt>
        <dd className="text-slate-200">{formatDuration(session.started_at, session.ended_at)}</dd>
        <dt className="text-slate-400">Last activity</dt>
        <dd className="text-slate-200">{formatTime(lastActivity)}</dd>
        <dt className="text-slate-400">Mode</dt>
        <dd className="flex items-center gap-2 text-slate-200">
          {session.mode}
          <button
            type="button"
            className="text-info underline"
            onClick={() => onMode(session.mode === 'AUTO' ? 'MANUAL' : 'AUTO')}
          >
            switch to {session.mode === 'AUTO' ? 'Manual' : 'Auto'}
          </button>
        </dd>
      </dl>

      {/* FS-306: an operator reading a low count needs to know sacks were already
          on the bed when the session opened, or they will read it as a miscount. */}
      {session.preexisting_sacks && (
        <p className="mt-3 rounded border border-warn/40 bg-warn/10 px-2 py-1 text-xs text-warn">
          Pre-existing sacks detected: Yes — the count covers this session only.
        </p>
      )}

      {session.unreviewed_alert_count > 0 && (
        <button
          type="button"
          onClick={onAlerts}
          className="mt-3 block w-full rounded border border-warn/40 bg-warn/10 px-2 py-1 text-left text-xs text-warn"
        >
          {session.unreviewed_alert_count} unreviewed alert
          {session.unreviewed_alert_count === 1 ? '' : 's'} — review
        </button>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Button onClick={onOpen}>Open detail</Button>
        {confirming ? (
          <>
            <Button tone="danger" disabled={busy} onClick={onEnd}>
              Confirm — finalise now
            </Button>
            <Button onClick={onCancelEnd}>Cancel</Button>
          </>
        ) : (
          <Button tone="danger" disabled={busy} onClick={onConfirmEnd}>
            End Loading
          </Button>
        )}
      </div>
    </Panel>
  )
}
