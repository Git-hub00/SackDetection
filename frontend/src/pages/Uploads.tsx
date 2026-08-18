/**
 * Uploads — UX §4.6, FS-801/802/803.
 *
 * The client-side 2 GB refusal uses **the same string the server uses** (FS-801
 * requires both checks and one message). It is imported from a single constant
 * rather than typed twice, because two copies of a user-facing string drift and
 * then an operator sees a different reason depending on which check fired.
 *
 * Progress polls rather than trusting push alone. Upload progress is the one place
 * a missed message is visible as a bar that stops moving, and an operator watching
 * a 1.8 GB file needs the bar to be true, so a slow timer backs the socket up.
 */

import { useCallback, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Upload } from '../api/client'
import { useFetch, useInterval } from '../hooks/useFetch'
import { useLive, useLiveMessages } from '../ws/LiveContext'
import { Button, ErrorNote, Panel, formatBytes, formatTime } from '../components/common'

/** FS-801: the exact string, shared with the server's own refusal. */
export const TOO_LARGE = 'File exceeds the 2 GB limit'
const MAX_BYTES = 2 * 1024 * 1024 * 1024

const ACTIVE = new Set(['QUEUED', 'PROCESSING', 'PREEMPTED'])

/**
 * How long an upload may sit without a progress write before the screen says so.
 *
 * The server reclaims at 15 minutes (`UploadRunner.STALE_AFTER_S`). This is
 * deliberately shorter: the operator watching the bar should learn before the
 * janitor does, and 3 minutes is far longer than any legitimate checkpoint gap even
 * while preempted.
 */
const STALL_WARN_S = 180

export function Uploads() {
  const { resyncKey } = useLive()
  const uploads = useFetch(() => api.uploads(), [resyncKey])
  const storage = useFetch(() => api.storage(), [resyncKey])
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  // Which camera shot this footage. Its calibration is what the analysis counts
  // against (FS-804), so on a camera whose bed was traced by hand this is the
  // difference between the right number and a confident zero.
  const [cameraId, setCameraId] = useState<number | null>(null)
  const [rejected, setRejected] = useState<{ name: string; reason: string }[]>([])
  const [error, setError] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'upload') uploads.reload()
      },
      [uploads.reload],
    ),
  )

  const rows = uploads.data ?? []
  const anyActive = rows.some((row) => ACTIVE.has(row.status))
  // Only poll while something is moving: a dashboard left open overnight should
  // not keep waking the API for a queue that finished at 18:05.
  useInterval(() => {
    if (anyActive) uploads.reload()
  }, 3000)

  const send = async (files: FileList | File[]) => {
    const list = Array.from(files)
    const bad: { name: string; reason: string }[] = []
    setError(null)
    for (const file of list) {
      if (file.size > MAX_BYTES) {
        bad.push({ name: file.name, reason: TOO_LARGE })
        continue
      }
      try {
        // Each file is queued independently (FS-801): one refusal must not stop
        // the rest of a multi-file drop from being accepted.
        await api.uploadFile(file, cameraId)
      } catch (exc) {
        bad.push({ name: file.name, reason: exc instanceof Error ? exc.message : String(exc) })
      }
    }
    setRejected(bad)
    uploads.reload()
    storage.reload()
  }

  return (
    <div className="space-y-3">
      <Panel
        title="Upload video for analysis"
        actions={
          storage.data && (
            <span className="text-xs text-slate-400">
              uploads using {formatBytes(storage.data.by_kind.UPLOAD_SRC ?? 0)} · disk{' '}
              {storage.data.used_pct.toFixed(0)}% used
            </span>
          )
        }
      >
        <div
          onDragOver={(event) => {
            event.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault()
            setDragging(false)
            void send(event.dataTransfer.files)
          }}
          className={`rounded border-2 border-dashed px-4 py-8 text-center ${
            dragging ? 'border-info bg-info/10' : 'border-slate-700'
          }`}
        >
          <p className="text-sm text-slate-300">Drop MP4, MKV, AVI or MOV files here</p>
          <p className="mt-1 text-xs text-slate-500">
            H.264 or H.265 video, up to 2 GB per file. Files queue independently.
          </p>

          <label className="mt-3 flex flex-wrap items-center justify-center gap-2 text-xs text-slate-400">
            <span>Footage from</span>
            <select
              aria-label="Camera this footage came from"
              value={cameraId ?? ''}
              onChange={(event) => setCameraId(event.target.value ? Number(event.target.value) : null)}
              className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-200"
            >
              <option value="">no particular camera</option>
              {(cameras.data ?? []).map((camera) => (
                <option key={camera.id} value={camera.id}>
                  {camera.name}
                  {camera.calibration ? '' : ' (not calibrated)'}
                </option>
              ))}
            </select>
          </label>
          {/* Said plainly, because the consequence is invisible otherwise: the
              counting region comes from the calibration, and analysing a
              bed-mounted camera's footage without it counts nothing at all. */}
          <p className="mt-1 text-xs text-slate-500">
            {cameraId === null
              ? 'Counted against the whole frame. Pick the camera to use its calibrated zone instead.'
              : "Counted against that camera's calibrated loading zone and bed, exactly as the live view does."}
          </p>

          <div className="mt-3">
            <Button tone="primary" onClick={() => input.current?.click()}>
              Choose files
            </Button>
            <input
              ref={input}
              type="file"
              multiple
              accept=".mp4,.mkv,.avi,.mov"
              className="hidden"
              onChange={(event) => {
                if (event.target.files) void send(event.target.files)
                event.target.value = '' // so the same file can be re-picked
              }}
            />
          </div>
        </div>

        {rejected.length > 0 && (
          <ul className="mt-3 space-y-1" role="alert">
            {rejected.map((item) => (
              <li
                key={item.name}
                className="rounded border border-critical/50 bg-critical/15 px-3 py-1.5 text-xs text-critical"
              >
                <strong>{item.name}</strong> — <span>{item.reason}</span>
              </li>
            ))}
          </ul>
        )}
        <ErrorNote error={error} />
      </Panel>

      <ErrorNote error={uploads.error} />
      <ErrorNote error={storage.error} />

      {/* No "Queue (N)" box. A standing list of everything ever uploaded is not what
          this screen is for — what matters is the video being analysed now and where
          its result is. Shown without a panel title or a count, and only when there is
          something to show; the empty state was a titled box saying nothing.

          Progress is NOT hidden when it is empty-but-processing: an analysis with no
          visible progress reads as a hang, which is the one thing this list has to
          prevent. */}
      {rows.length > 0 && (
        <ul className="space-y-2">
          {rows.map((row) => (
            <Card
              key={row.id}
              row={row}
              onCancel={async () => {
                try {
                  await api.cancelUpload(row.id)
                  uploads.reload()
                } catch (exc) {
                  setError(exc instanceof Error ? exc.message : String(exc))
                }
              }}
            />
          ))}
        </ul>
      )}
    </div>
  )
}

const STATUS_STYLE: Record<string, string> = {
  QUEUED: 'text-slate-300',
  PROCESSING: 'text-info',
  PREEMPTED: 'text-warn',
  COMPLETED: 'text-ok',
  FAILED: 'text-critical',
  CANCELLED: 'text-slate-500',
}

function Card({ row, onCancel }: { row: Upload; onCancel: () => void }) {
  const pct = Math.round((row.progress ?? 0) * 100)
  const cancellable = row.status === 'QUEUED' || row.status === 'PROCESSING' || row.status === 'PREEMPTED'
  const elapsed = Math.max(0, Math.round((Date.now() - Date.parse(row.created_at)) / 1000))
  // Seconds since the row last moved. `updated_at` is written on every checkpoint,
  // so a frozen value means the worker is not checkpointing — i.e. it is gone.
  const stalledFor =
    row.updated_at && cancellable
      ? Math.max(0, Math.round((Date.now() - Date.parse(row.updated_at)) / 1000))
      : 0
  const stalled = stalledFor >= STALL_WARN_S

  return (
    <li className="rounded border border-slate-800 bg-slate-950/60 px-3 py-2">
      <div className="flex flex-wrap items-center gap-3">
        <span className="truncate font-medium text-slate-100">{row.filename}</span>
        <span className="text-xs text-slate-400">{formatBytes(row.size_bytes)}</span>
        <span className={`text-xs font-semibold ${STATUS_STYLE[row.status] ?? 'text-slate-300'}`}>
          {/* NFR-105: live cameras preempt uploads. Saying so stops "stuck at 40%"
              being read as a crash. */}
          {row.status === 'PREEMPTED' ? 'Processing (yielding to live)' : row.status}
        </span>
        <span className="ml-auto flex items-center gap-2">
          {row.session_id !== null && (
            <Link to={`/sessions/${row.session_id}`} className="text-xs text-info underline">
              open results
            </Link>
          )}
          {cancellable && <Button onClick={onCancel}>Cancel</Button>}
        </span>
      </div>

      <div className="mt-2 h-1.5 overflow-hidden rounded bg-slate-800">
        <div
          className={`h-full ${
            row.status === 'FAILED' ? 'bg-critical' : stalled ? 'bg-warn' : 'bg-info'
          }`}
          style={{ width: `${pct}%` }}
        />
      </div>

      {/* A dead worker renders exactly like a slow one — PROCESSING, a part-full bar,
          and an ETA that grows on every poll — so the only honest signal is how long
          the row has actually sat still. The server reclaims it after 15 minutes; this
          says so at 3, because someone watching a bar deserves to know sooner than the
          janitor does. */}
      {stalled && (
        <p className="mt-1 text-[11px] text-warn">
          No progress for {Math.round(stalledFor / 60)} min — the worker analysing this file
          may have stopped. It is returned to the queue automatically.
        </p>
      )}

      <div className="mt-1 flex flex-wrap gap-x-4 text-[11px] text-slate-500">
        <span className="tabular-nums">{pct}%</span>
        {row.total_frames !== null && <span>{row.total_frames} frames</span>}
        <span>elapsed {elapsed}s</span>
        {/* A blank ETA rather than a guess: FS-803 shows this to someone waiting. */}
        <span>ETA {row.eta_seconds !== null && !stalled ? `${row.eta_seconds}s` : '—'}</span>
        <span>queued {formatTime(row.created_at)}</span>
      </div>

      {/* SAC-33: watch it being counted. The annotated frames exist from the first
          frame analysed, but the MP4 is only playable once the writer closes it, so
          until now a long analysis was a bar reading PROCESSING and nothing else —
          which reads as a stuck worker, and was reported as one. An <img> on the
          MJPEG relay needs no player and no polling. */}
      {(row.status === 'PROCESSING' || row.status === 'PREEMPTED') && (
        <div className="mt-2">
          {/* SAC-42: was max-w-md — a 448 px thumbnail of the one thing the
              operator is actually watching. Tracking boxes on a 352x288 source were
              a few pixels across at that size. Full width, and pixelated rather than
              smoothed: a box edge blurred by interpolation is harder to judge than a
              blocky one. */}
          <img
            src={`/api/uploads/${row.id}/preview.mjpeg`}
            alt={`Live analysis of ${row.filename}`}
            className="w-full rounded border border-slate-800 bg-black [image-rendering:pixelated]"
          />
          <p className="mt-1 text-[11px] text-slate-500">
            Live view of the analysis — boxes and the running count are drawn on the frames the
            count is made from. The full annotated video is saved with the results.
          </p>
        </div>
      )}

      {row.error && (
        <p className="mt-2 rounded border border-critical/40 bg-critical/10 px-2 py-1 text-xs text-critical">
          {row.error}
        </p>
      )}
    </li>
  )
}
