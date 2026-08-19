/**
 * Settings — UX §4.7, FS-701.
 *
 * Four blocks: cameras (with the calibration editor), areas, storage, and system
 * health including the model registry.
 *
 * The judgement calls worth stating:
 *
 * * **Probe errors are shown verbatim.** "Add camera" fails with whatever the
 *   server learned from the stream ("401 Unauthorized", "connection refused"). A
 *   generic "could not add camera" turns a 30-second password fix into a support
 *   call (UX journey 4).
 * * **The model registry shows precision and recall per row, and marks which rows
 *   are validated.** A settings page that lists model names without their measured
 *   accuracy invites someone to activate a model nobody evaluated.
 * * **Recalibration is recommended, not silently required.** When a camera is in
 *   POOR_VIEW the calibration block says so, because a moved camera whose zone is
 *   now pointing at a wall counts nothing and looks configured.
 */

import { useState } from 'react'
import { api, type Area, type Camera, type Detector } from '../api/client'
import { useFetch } from '../hooks/useFetch'
import { useLive } from '../ws/LiveContext'
import { CalibrationEditor, type Point } from '../components/CalibrationEditor'
import { DetectionCategories } from '../components/DetectionCategories'
import { DetectorPicker } from '../components/DetectorPicker'
import { LiveCamera } from '../components/LiveCamera'
import { LiveCount } from '../components/LiveCount'
import {
  Button,
  Empty,
  ErrorNote,
  Panel,
  StatusDot,
  formatBytes,
  formatTime,
} from '../components/common'

/**
 * SAC-41: the two screens the product owner asked to be left with.
 *
 * Cameras and loading areas only — no storage, no system panel, no model registry.
 * Composed from the SAME components the full Settings screen uses rather than
 * copies of them, because a duplicated camera form is a second place for the
 * probe-before-save contract to drift out of step, and that form is the one
 * surface an operator uses to attach a phone or a CCTV stream.
 *
 * A loading area is not optional furniture: a camera cannot be created without
 * one (`area_id` is required and validated server-side), so removing Areas from
 * this screen would leave an operator unable to add their first camera at all.
 */
export function CamerasOnly() {
  const { resyncKey } = useLive()
  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  // The server's category vocabulary and the workers' apply delay. NOT a selection any
  // more (SAC-42) — that lives on each camera and on the open load.
  const vocabulary = useFetch(() => api.detectionCategories(), [resyncKey])
  // SAC-61. The detectors installed on the box, so the picker offers a choice with its
  // measured accuracy attached rather than a text box that accepts a typo.
  const detectors = useFetch(() => api.detectors(), [resyncKey])
  const open = useFetch(() => api.sessions({ status: 'ACTIVE,DEPARTING', per_page: 1 }), [
    resyncKey,
  ])
  const list = cameras.data ?? []
  // The counting camera first: its numbers are the ones that reach the record, so it
  // is the one somebody watching a load needs on screen.
  const watching = [...list].sort(
    (left, right) => Number(right.is_primary) - Number(left.is_primary),
  )

  const reloadAll = () => {
    areas.reload()
    cameras.reload()
    open.reload()
  }

  const available = vocabulary.data?.available ?? []
  const load = open.data?.items?.[0]
  // What is actually in force, resolved the same way the backend resolves it: the open
  // load's pinned choice, then the counting camera's setting, then everything.
  //
  // Duplicated precedence is a real risk here, and the mitigation is that this decides
  // only what the screen SHOWS while `resolve_selection` decides what is counted. If they
  // ever disagree the screen is wrong and the counts are right, which is the safe way round
  // — but it is worth knowing which is which.
  const inForce =
    load?.detect_categories ?? watching[0]?.detect_categories ?? (available.length ? available : null)

  // The counting camera's area is the one a load belongs to. Falls back to the first
  // area so the Start button works on a fresh install where no camera is primary yet.
  const areaId = watching[0]?.area_id ?? areas.data?.[0]?.id ?? null

  return (
    <div className="space-y-3">
      {/* The picture, then the count it produced, then the setup. Asked for in this
          order by the operator, and it is the right one: you look at the video to see
          whether the camera is aimed properly, and at the number to see the answer. */}
      {watching.map((camera) => (
        <LiveCamera key={camera.id} camera={camera} />
      ))}
      {list.length > 0 && (
        <LiveCount areaId={areaId} selected={inForce} available={available} />
      )}
      {/* Each camera's own checkboxes, directly under the counters rather than buried in
          the setup below. The boxes and the figures they govern have to be readable
          together — a tile missing from above is explained by a box unticked here, and
          putting them on separate screens would make that connection something the
          operator has to remember. */}
      {watching.map((camera) => (
        <Panel key={`cats-${camera.id}`} title={`Detection — ${camera.name}`}>
          <DetectionCategories
            camera={camera}
            available={available}
            applyDelayS={vocabulary.data?.apply_delay_s ?? 3}
            loadPinned={Boolean(load?.detect_categories)}
            onChanged={reloadAll}
          />
        </Panel>
      ))}
      <Cameras
        cameras={list}
        areas={areas.data ?? []}
        detectors={detectors.data ?? []}
        error={cameras.error}
        onChanged={reloadAll}
      />
      {/* Only while there are none. A camera cannot be created without an area, so this
          panel has to exist to bootstrap a fresh install — but once one exists it is
          furniture on a screen whose job is to show a camera and a count. */}
      {(areas.data ?? []).length === 0 && (
        <Areas areas={areas.data ?? []} error={areas.error} onChanged={reloadAll} />
      )}
    </div>
  )
}

export function Settings() {
  const { resyncKey } = useLive()
  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const health = useFetch(() => api.health(), [resyncKey])
  const storage = useFetch(() => api.storage(), [resyncKey])
  const models = useFetch(() => api.models(), [resyncKey])
  const detectors = useFetch(() => api.detectors(), [resyncKey])

  const reloadAll = () => {
    areas.reload()
    cameras.reload()
    health.reload()
    storage.reload()
    models.reload()
    detectors.reload()
  }

  return (
    <div className="space-y-3">
      <Cameras
        cameras={cameras.data ?? []}
        areas={areas.data ?? []}
        detectors={detectors.data ?? []}
        error={cameras.error}
        onChanged={reloadAll}
      />
      <Areas areas={areas.data ?? []} error={areas.error} onChanged={reloadAll} />
      <Storage storage={storage.data} error={storage.error} />
      <SystemHealth
        health={health.data}
        error={health.error}
        models={models.data ?? []}
        modelsError={models.error}
      />
    </div>
  )
}

/**
 * FS-902's per-camera recording policy and retention, as ONE control.
 *
 * They were two independent handlers, each sending the *other* field from the
 * last-fetched camera. So: type 7 into retention, blur, saved. Change the policy
 * before the refetch lands, and it sends the stale 30 alongside — retention silently
 * reverts to 30 while the box still shows 7, because the input was uncontrolled.
 * The operator's setting was gone and the screen said it was there.
 *
 * Holding both in local state, keyed on the camera, makes every save carry what is
 * actually on screen. The retention floor is also enforced here rather than left to
 * the `min` attribute, which the browser does not apply to a value read in JS: 0 went
 * to the server and came back as a bare "422 Unprocessable Entity".
 */
function RecordingControls({
  camera,
  onError,
  onSaved,
}: {
  camera: Camera
  onError: (message: string | null) => void
  onSaved: () => void
}) {
  const [policy, setPolicy] = useState(camera.recording_policy)
  const [days, setDays] = useState(
    camera.recording_retention_days === null ? '' : String(camera.recording_retention_days),
  )

  const save = async (nextPolicy: string, nextDays: string) => {
    const parsed = nextDays === '' ? null : Number(nextDays)
    if (parsed !== null && (!Number.isFinite(parsed) || parsed < 1)) {
      onError('Retention must be at least 1 day, or blank to keep recordings until deleted.')
      return
    }
    onError(null)
    try {
      await api.setRecording(camera.id, nextPolicy, parsed)
      onSaved()
    } catch (exc) {
      onError(exc instanceof Error ? exc.message : String(exc))
    }
  }

  return (
    <>
      <label className="flex items-center gap-2">
        <span className="text-inkMuted">Recording</span>
        <select
          value={policy}
          onChange={(event) => {
            setPolicy(event.target.value)
            void save(event.target.value, days)
          }}
          className={INPUT}
        >
          <option value="OFF">Off</option>
          <option value="ON">On</option>
          <option value="ASK">Ask</option>
        </select>
      </label>
      <label className="flex items-center gap-2">
        <span className="text-inkMuted">Retention days</span>
        <input
          type="number"
          min={1}
          value={days}
          onChange={(event) => setDays(event.target.value)}
          onBlur={() => void save(policy, days)}
          className={`${INPUT} w-20`}
        />
      </label>
    </>
  )
}


// ── Cameras ────────────────────────────────────────────────────────────────

function Cameras({
  cameras,
  areas,
  detectors,
  error,
  onChanged,
}: {
  cameras: Camera[]
  areas: { id: number; name: string }[]
  /** SAC-61. Installed detectors, passed in rather than fetched here so both screens
   *  that render this panel show the same list from the same request. */
  detectors: Detector[]
  error: string | null
  onChanged: () => void
}) {
  const [adding, setAdding] = useState(false)
  const [calibrating, setCalibrating] = useState<number | null>(null)
  const [confirmRemove, setConfirmRemove] = useState<number | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [form, setForm] = useState({ name: '', area_id: '', stream_url: '', is_primary: false })
  const [busy, setBusy] = useState(false)

  const add = async () => {
    setBusy(true)
    setActionError(null)
    try {
      await api.createCamera({
        name: form.name,
        area_id: Number(form.area_id),
        stream_url: form.stream_url,
        is_primary: form.is_primary,
      })
      setForm({ name: '', area_id: '', stream_url: '', is_primary: false })
      setAdding(false)
      onChanged()
    } catch (exc) {
      // Verbatim: the probe's own reason is what the operator needs to act on.
      setActionError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  const act = async (run: () => Promise<unknown>) => {
    setActionError(null)
    try {
      await run()
      onChanged()
    } catch (exc) {
      setActionError(exc instanceof Error ? exc.message : String(exc))
    }
  }

  return (
    <Panel
      title={`Cameras (${cameras.length})`}
      actions={
        <Button tone="primary" onClick={() => setAdding((current) => !current)}>
          {adding ? 'Close' : 'Add camera'}
        </Button>
      }
    >
      <ErrorNote error={error} />
      <ErrorNote error={actionError} />

      {adding && (
        <div className="mb-4 grid gap-2 rounded border border-line p-3 text-xs sm:grid-cols-2">
          <label className="block">
            <span className="mb-1 block text-inkMuted">Name</span>
            <input
              value={form.name}
              onChange={(event) => setForm({ ...form, name: event.target.value })}
              className={INPUT}
              placeholder="Bay 1 — north"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-inkMuted">Loading area</span>
            <select
              value={form.area_id}
              onChange={(event) => setForm({ ...form, area_id: event.target.value })}
              className={INPUT}
            >
              <option value="">Select…</option>
              {areas.map((area) => (
                <option key={area.id} value={area.id}>
                  {area.name}
                </option>
              ))}
            </select>
          </label>
          <label className="block sm:col-span-2">
            <span className="mb-1 block text-inkMuted">RTSP URL</span>
            <input
              value={form.stream_url}
              onChange={(event) => setForm({ ...form, stream_url: event.target.value })}
              className={INPUT}
              placeholder="rtsp://user:password@10.0.0.20:554/Streaming/Channels/101"
            />
          </label>
          <label className="flex items-center gap-2 text-inkMuted">
            <input
              type="checkbox"
              checked={form.is_primary}
              onChange={(event) => setForm({ ...form, is_primary: event.target.checked })}
            />
            Primary for this area (the camera whose counts are committed)
          </label>
          <div className="sm:col-span-2">
            <Button
              tone="primary"
              disabled={busy || !form.name || !form.area_id || !form.stream_url}
              onClick={add}
            >
              Probe and add
            </Button>
          </div>
        </div>
      )}

      {cameras.length === 0 ? (
        <Empty>No cameras yet. Add one to start counting.</Empty>
      ) : (
        <ul className="space-y-3">
          {cameras.map((camera) => (
            <li key={camera.id} className="rounded border border-line p-3">
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">{camera.name}</span>
                <StatusDot status={camera.status} />
                {camera.is_primary ? (
                  <span className="rounded bg-info/20 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-info">
                    primary
                  </span>
                ) : (
                  <button
                    type="button"
                    className="text-xs text-info underline"
                    onClick={() => act(() => api.updateCamera(camera.id, { is_primary: true }))}
                  >
                    make primary
                  </button>
                )}
                {camera.below_floor && (
                  <span className="rounded bg-warn/20 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-warn">
                    below quality floor
                  </span>
                )}
                <span className="ml-auto flex gap-2">
                  <Button
                    onClick={() => setCalibrating(calibrating === camera.id ? null : camera.id)}
                  >
                    {calibrating === camera.id ? 'Close' : 'Set counting area'}
                  </Button>
                  {/* SAC-43. There was no way to remove a camera. A wrong URL, a phone
                      that moved, a camera made to hold a calibration — every mistake
                      was permanent, and one whose stream can never open leaves a worker
                      crash-looping behind a red row for ever.
                      Two clicks, because deleting a camera is not undoable and the
                      button sits beside one that only opens an editor. */}
                  {confirmRemove === camera.id ? (
                    <>
                      <Button
                        tone="danger"
                        onClick={async () => {
                          await api.deleteCamera(camera.id)
                          setConfirmRemove(null)
                          onChanged()
                        }}
                      >
                        Remove — confirm
                      </Button>
                      <Button onClick={() => setConfirmRemove(null)}>Keep</Button>
                    </>
                  ) : (
                    <Button onClick={() => setConfirmRemove(camera.id)}>Remove</Button>
                  )}
                </span>
              </div>

              {/* The address and the probe numbers are diagnostics, not operator
                  information — they were the first thing on the card and they are the
                  last thing anybody watching a load cares about. Folded away rather
                  than deleted: they are exactly what somebody needs the moment a
                  camera will not open, and a detail nobody can find is a support call.
                  A plain <details> so it survives without any state of its own. */}
              <details className="mt-1 text-xs">
                <summary className="cursor-pointer text-inkFaint hover:text-inkMuted">
                  Technical details
                </summary>
                <p className="mt-1 break-all text-inkFaint">{camera.stream_url}</p>
                {camera.probe && (
                  <dl className="mt-1 flex flex-wrap gap-x-4 text-[11px] text-inkFaint">
                    {Object.entries(camera.probe)
                      .filter(([key]) => key !== 'ok')
                      .map(([key, value]) => (
                        <span key={key}>
                          {key}: <span className="text-inkMuted">{String(value)}</span>
                        </span>
                      ))}
                  </dl>
                )}
                <span className="mt-1 flex flex-wrap items-center gap-3">
                  <RecordingControls camera={camera} onError={setActionError} onSaved={onChanged} />
                </span>
              </details>

              <div className="mt-2 flex flex-wrap items-center gap-3 text-xs">
                {/* Not "counts nothing yet" — that was false and reassuring in the
                    wrong direction. An uncalibrated camera has an empty loading zone,
                    and `Calibration.contains()` answers True for one, so the camera
                    counts the WHOLE FRAME with FS-103's filter switched off: a forklift
                    crossing the yard behind the truck is inside the zone. Doing nothing
                    would be safe; counting everything is not, and an operator who reads
                    "counts nothing yet" has no reason to hurry. */}
                <span className={camera.calibration ? 'text-inkFaint' : 'text-warn'}>
                  {camera.calibration
                    ? 'calibrated'
                    : 'not calibrated — counting the whole frame, not the loading zone'}
                </span>
              </div>

              {/* SAC-61 · FS-1403. Which model this camera counts with, and what that
                  model has been measured at. On the card rather than folded into
                  Technical details: the default detector has no measured accuracy at
                  all, and that is the first thing an operator should be able to see
                  about their own counts. */}
              <div className="mt-3 border-t border-line pt-3">
                <DetectorPicker camera={camera} detectors={detectors} onChanged={onChanged} />
              </div>

              {/* A moved camera looks configured and counts nothing, so the
                  recommendation is attached to the state that reveals it. */}
              {camera.status === 'POOR_VIEW' && (
                <p className="mt-2 rounded border border-warn/40 bg-warn/10 px-2 py-1 text-xs text-warn">
                  Recalibration recommended — this camera's view has changed since it was
                  calibrated.
                </p>
              )}

              {calibrating === camera.id && (
                <div className="mt-3 border-t border-line pt-3">
                  <CalibrationEditor
                    cameraId={camera.id}
                    initialZone={
                      ((camera.calibration as { current?: { loading_zone?: Point[] } } | null)
                        ?.current?.loading_zone ?? undefined) as Point[] | undefined
                    }
                    initialBand={
                      (camera.calibration as { current?: { bed_band?: { y1: number; y2: number } } } | null)
                        ?.current?.bed_band
                    }
                    initialBed={
                      ((camera.calibration as { current?: { fixed_bed_zone?: Point[] | null } } | null)
                        ?.current?.fixed_bed_zone ?? null) as Point[] | null
                    }
                    onCancel={() => setCalibrating(null)}
                    onSave={async (zone, band, bed) => {
                      await api.setCalibration(camera.id, {
                        loading_zone: zone,
                        bed_band: band,
                        // Always sent, null included: omitting it on a camera that HAS a
                        // fixed bed would leave the old outline in place while the operator
                        // watched it disappear from the frame they just saved.
                        fixed_bed_zone: bed,
                      })
                      setCalibrating(null)
                      onChanged()
                    }}
                  />
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  )
}

// ── Areas ──────────────────────────────────────────────────────────────────

function Areas({
  areas,
  error,
  onChanged,
}: {
  areas: Area[]
  error: string | null
  onChanged: () => void
}) {
  const [name, setName] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  const [draft, setDraft] = useState('')
  const [actionError, setActionError] = useState<string | null>(null)

  const act = async (run: () => Promise<unknown>) => {
    setActionError(null)
    try {
      await run()
      onChanged()
    } catch (exc) {
      setActionError(exc instanceof Error ? exc.message : String(exc))
    }
  }

  return (
    <Panel title={`Loading areas (${areas.length})`}>
      <ErrorNote error={error} />
      <ErrorNote error={actionError} />
      <ul className="space-y-2 text-sm">
        {areas.map((area) => (
          <li key={area.id} className="flex flex-wrap items-center gap-3">
            {/* Said here because this is where somebody presses Auto. A bed-mounted
                camera counts perfectly well and can never START a session — it
                never sees a whole vehicle — so an area made entirely of them sits
                in Auto, green, counting nothing, which is exactly the failure
                fixed-bed mode was added to remove rather than move. */}
            {!area.auto_sessions_possible && (
              <p className="w-full rounded border border-warn/40 bg-warn/10 px-2 py-1 text-xs text-warn">
                Every camera here is calibrated to a fixed bed, so none of them sees a whole
                vehicle. Automatic start cannot work — use Start loading and End loading, or add
                a camera with a view of the vehicle.
              </p>
            )}
            {editing === area.id ? (
              <>
                <input
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  className={`${INPUT} max-w-xs`}
                />
                <Button
                  tone="primary"
                  disabled={!draft.trim()}
                  onClick={() =>
                    act(async () => {
                      await api.renameArea(area.id, draft.trim())
                      setEditing(null)
                    })
                  }
                >
                  Save
                </Button>
                <Button onClick={() => setEditing(null)}>Cancel</Button>
              </>
            ) : (
              <>
                <span className="text-ink">{area.name}</span>
                <button
                  type="button"
                  className="text-xs text-info underline"
                  onClick={() => {
                    setEditing(area.id)
                    setDraft(area.name)
                  }}
                >
                  rename
                </button>
                <span className="ml-auto flex gap-1">
                  {(['AUTO', 'MANUAL'] as const).map((mode) => (
                    <Button key={mode} onClick={() => act(() => api.setAreaMode(area.id, mode))}>
                      {mode === 'AUTO' ? 'Auto' : 'Manual'}
                    </Button>
                  ))}
                </span>
              </>
            )}
          </li>
        ))}
      </ul>

      <div className="mt-3 flex gap-2 border-t border-line pt-3">
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder="New area name"
          className={`${INPUT} max-w-xs text-sm`}
        />
        <Button
          tone="primary"
          disabled={!name.trim()}
          onClick={() =>
            act(async () => {
              await api.createArea(name.trim())
              setName('')
            })
          }
        >
          Add area
        </Button>
      </div>
    </Panel>
  )
}

// ── Storage ────────────────────────────────────────────────────────────────

const LEVEL_TEXT: Record<string, string> = {
  OK: 'Normal.',
  WARN: 'Above 80% — the oldest clips will be purged sooner than their retention.',
  ALERT: 'Above 90% — purging is aggressive; check retention settings.',
  STOP: 'Above 95% — new recording is stopped to protect counting.',
}

function Storage({
  storage,
  error,
}: {
  storage: import('../api/client').Storage | null
  error: string | null
}) {
  return (
    <Panel title="Storage">
      <ErrorNote error={error} />
      {!storage ? (
        <Empty>Loading…</Empty>
      ) : (
        <>
          <div className="relative h-4 overflow-hidden rounded bg-surfaceSunken">
            <div
              className={`h-full ${
                storage.level === 'STOP' || storage.level === 'ALERT'
                  ? 'bg-critical'
                  : storage.level === 'WARN'
                    ? 'bg-warn'
                    : 'bg-ok'
              }`}
              style={{ width: `${Math.min(100, storage.used_pct)}%` }}
            />
            {/* FS-903's thresholds drawn where they actually are, so a bar at 88%
                reads as "past the first mark" rather than "mostly fine". */}
            {[80, 90, 95].map((mark) => (
              <span
                key={mark}
                title={`${mark}%`}
                style={{ left: `${mark}%` }}
                className="absolute top-0 h-full w-px bg-surfaceMuted"
              />
            ))}
          </div>
          <div className="mt-1 flex flex-wrap gap-x-4 text-xs text-inkMuted">
            <span className="tabular-nums">{storage.used_pct.toFixed(1)}% used</span>
            <span>{formatBytes(storage.free_bytes)} free</span>
            <span>{formatBytes(storage.total_bytes)} total</span>
            <span
              className={
                storage.level === 'OK' ? 'text-inkMuted' : 'font-semibold text-warn'
              }
            >
              {storage.level}: {LEVEL_TEXT[storage.level]}
            </span>
          </div>
          <ul className="mt-3 grid gap-1 text-xs sm:grid-cols-2 lg:grid-cols-3">
            {Object.entries(storage.by_kind).map(([kind, bytes]) => (
              <li key={kind} className="flex justify-between border-b border-line/70 py-0.5">
                <span className="text-inkMuted">{kind}</span>
                <span className="tabular-nums text-ink">{formatBytes(bytes)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </Panel>
  )
}

// ── System ─────────────────────────────────────────────────────────────────

function SystemHealth({
  health,
  error,
  models,
  modelsError,
}: {
  health: import('../api/client').Health | null
  error: string | null
  models: import('../api/client').ModelVersion[]
  modelsError: string | null
}) {
  return (
    <Panel title="System">
      <ErrorNote error={error} />
      <ErrorNote error={modelsError} />
      {!health ? (
        <Empty>Loading…</Empty>
      ) : (
        <>
          <div className="flex flex-wrap gap-4 text-xs">
            <Chip label="Database" ok={health.db} />
            <Chip label="Redis" ok={health.redis} />
            {/* A stopped worker means nothing is being counted. Shown next to the
                database and Redis chips rather than buried, because a green camera
                dot on a system with no workers is the most misleading thing this
                dashboard could display. */}
            {Object.entries(health.workers ?? {})
              .filter(([name]) => !name.startsWith('camera-worker:'))
              .map(([name, ok]) => (
                <Chip key={name} label={name} ok={ok} />
              ))}
            <span className="text-inkMuted">
              Active model:{' '}
              <span className="text-ink">{health.model_version_name ?? 'none'}</span>
              {health.bring_up_model && (
                <span className="ml-2 rounded bg-warn/20 px-1.5 py-0.5 font-semibold text-warn">
                  bring-up
                </span>
              )}
            </span>
          </div>

          <table className="mt-3 w-full text-left text-xs">
            <thead className="uppercase tracking-wide text-inkFaint">
              <tr>
                <th className="py-1 pr-3">Camera</th>
                <th className="py-1 pr-3">Status</th>
                <th className="py-1 pr-3 text-right">fps</th>
                <th className="py-1 pr-3 text-right">lag</th>
                <th className="py-1">Notices</th>
              </tr>
            </thead>
            <tbody>
              {health.cameras.map((camera) => (
                <tr key={camera.id} className="border-t border-line">
                  <td className="py-1 pr-3 text-ink">{camera.name}</td>
                  <td className="py-1 pr-3">
                    <StatusDot status={camera.status} />
                  </td>
                  <td className="py-1 pr-3 text-right tabular-nums text-inkMuted">
                    {camera.fps?.toFixed(1) ?? '—'}
                  </td>
                  <td className="py-1 pr-3 text-right tabular-nums text-inkMuted">
                    {camera.lag_ms ?? '—'}
                  </td>
                  <td className="py-1 text-warn">{camera.banners.join('; ') || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      <h3 className="mt-4 text-xs font-semibold uppercase tracking-wide text-inkMuted">
        Model versions
      </h3>
      {models.length === 0 ? (
        // A failed request and an empty registry are different facts with different
        // fixes, and "No model registered. The system cannot count" is an alarming
        // claim to make on the strength of one dropped response.
        <Empty>
          {modelsError
            ? 'The model registry could not be read, so it is not known which model is active.'
            : 'No model registered. The system cannot count until one is activated.'}
        </Empty>
      ) : (
        <table className="mt-1 w-full text-left text-xs">
          <thead className="uppercase tracking-wide text-inkFaint">
            <tr>
              <th className="py-1 pr-3">Name</th>
              <th className="py-1 pr-3">Registered</th>
              <th className="py-1 pr-3 text-right">Precision</th>
              <th className="py-1 pr-3 text-right">Recall</th>
              <th className="py-1 pr-3">Dataset</th>
              <th className="py-1">State</th>
            </tr>
          </thead>
          <tbody>
            {models.map((model) => (
              <tr key={model.id} className="border-t border-line">
                <td className="py-1 pr-3 text-ink">{model.name}</td>
                <td className="py-1 pr-3 text-inkMuted">{formatTime(model.created_at)}</td>
                <td className="py-1 pr-3 text-right tabular-nums text-inkMuted">
                  {model.precision !== null ? model.precision.toFixed(3) : '—'}
                </td>
                <td className="py-1 pr-3 text-right tabular-nums text-inkMuted">
                  {model.recall !== null ? model.recall.toFixed(3) : '—'}
                </td>
                <td className="py-1 pr-3 text-inkMuted">{model.dataset ?? '—'}</td>
                <td className="py-1">
                  {model.is_active && (
                    <span className="mr-1 rounded bg-info/20 px-1.5 py-0.5 font-semibold text-info">
                      active
                    </span>
                  )}
                  {model.validated ? (
                    <span className="rounded bg-ok/20 px-1.5 py-0.5 font-semibold text-ok">
                      validated
                    </span>
                  ) : (
                    <span className="rounded bg-warn/20 px-1.5 py-0.5 font-semibold text-warn">
                      not validated
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Panel>
  )
}

function Chip({ label, ok }: { label: string; ok: boolean }) {
  return (
    <span className="flex items-center gap-1.5">
      <span className={`inline-block h-2.5 w-2.5 rounded-full ${ok ? 'bg-ok' : 'bg-critical'}`} />
      <span className="text-inkMuted">
        {label} {ok ? 'up' : 'down'}
      </span>
    </span>
  )
}

const INPUT =
  'rounded border border-lineStrong bg-surfaceMuted px-2 py-1 text-ink focus:border-info focus:outline-none'
