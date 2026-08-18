/**
 * Session detail — UX §4.3, FS-705.
 *
 * This is the screen an operator opens when a count is disputed at the gate, so it
 * is built around one obligation: **everything that could make the number wrong is
 * on this page, next to the number.**
 *
 * * The AI's net is always shown. A correction appears *beside* it, never instead of
 *   it (BR-23), together with who changed it, when, and why.
 * * Notes, alerts and gaps are rendered before the timeline, not tucked under a
 *   tab. A session that was unwatched for 40 seconds shows a red band saying so —
 *   the count is still displayed, but it is displayed as incomplete.
 * * Every event row links to its own evidence. An uncertainty flag with no way to
 *   reach the clip is an accusation nobody can check.
 */

import { useCallback, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  api,
  mediaUrl,
  sessionArchiveUrl,
  type Alert as AlertRow,
  type CountEvent,
  type Gap,
  type MediaAsset,
  type SessionDetail as Detail,
  type SessionNote,
} from '../api/client'
import { useFetch } from '../hooks/useFetch'
import { useLive } from '../ws/LiveContext'
import {
  BringUpBanner,
  Button,
  Count,
  Empty,
  ErrorNote,
  Panel,
  SessionBadge,
  formatBytes,
  formatDuration,
  formatSeconds,
  formatTime,
} from '../components/common'

export function SessionDetail() {
  const { id } = useParams()
  const sessionId = Number(id)
  const { resyncKey } = useLive()
  const session = useFetch<Detail>(() => api.session(sessionId), [sessionId, resyncKey])

  if (Number.isNaN(sessionId)) return <ErrorNote error={`"${id}" is not a session id`} />
  if (session.error && !session.data) return <ErrorNote error={session.error} />
  if (!session.data) return <Empty>Loading session…</Empty>

  const row = session.data
  return (
    <div className="space-y-3">
      <ErrorNote error={session.error} />
      <BringUpBanner active={row.bring_up_model} />
      <Header row={row} />
      <Counts row={row} onCorrected={session.reload} />
      <Coverage notes={row.notes as SessionNote[]} gaps={row.gaps} />
      <Alerts alerts={row.alerts} />
      <Archive row={row} onArchived={session.reload} />
      <SessionMedia
        events={row.events}
        alerts={row.alerts}
        startedAt={row.started_at}
        media={row.media}
      />
      <Corrections row={row} />
    </div>
  )
}

function Header({ row }: { row: Detail }) {
  return (
    <Panel
      title={`Session #${row.id}`}
      actions={<SessionBadge status={row.status as Detail['status']} />}
    >
      <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
        <Item label="Vehicle">{row.vehicle_label}</Item>
        <Item label="Type">{row.type === 'UPLOAD' ? 'Uploaded video analysis' : 'Live'}</Item>
        <Item label="Started">{formatTime(row.started_at)}</Item>
        <Item label="Ended">{formatTime(row.ended_at)}</Item>
        {/* SAC-58. The STORED duration when there is one, and a running clock while
            the load is open. `duration_s` is null until the load ends, and rendering
            that as "0m" on a load that has been going an hour would be worse than
            rendering nothing. The two cases say which they are. */}
        <Item label={row.duration_s === null ? 'Running for' : 'Duration'}>
          {row.duration_s === null
            ? formatDuration(row.started_at, null)
            : formatSeconds(row.duration_s)}
        </Item>
        {/* Answers the question a total cannot: is this load still counting, or has it
            gone quiet? */}
        <Item label="Last count">{formatTime(row.last_count_at)}</Item>
        <Item label="Finalised">{formatTime(row.finalized_at)}</Item>
        <Item label="Mode">{row.mode}</Item>
        {/* Which model produced the count. A dispute six months later is
            unanswerable without it. */}
        <Item label="Model version">{row.model_version_name ?? '— (none registered)'}</Item>
        <Item label="Pre-existing sacks">{row.preexisting_sacks ? 'Yes' : 'No'}</Item>
      </dl>
    </Panel>
  )
}

/** SAC-59. Store this session in the object store, and download it as a zip.
 *
 *  Two controls, because they are two different things and collapsing them would hide a
 *  failure: **Store** is the call that can go wrong and says why (no store configured, or
 *  the store is unreachable), and **Download** is a plain link to bytes that are already
 *  there. A single button that archived-then-downloaded would report a broken MinIO as a
 *  failed download, which sends an operator to look at their browser.
 *
 *  The download link only appears once an archive exists. Offering it before would give
 *  the operator a button that 404s, which is the same class of fault as a count that was
 *  never stored: the screen promising something the record does not contain.
 */
function Archive({ row, onArchived }: { row: Detail; onArchived: () => void }) {
  const stored = row.media.find((asset) => asset.kind === 'SESSION_ARCHIVE')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)

  const store = async () => {
    setBusy(true)
    setError(null)
    setNote(null)
    try {
      const result = await api.archiveSession(row.id)
      setNote(
        `Stored ${formatBytes(result.size_bytes)} — ` +
          (result.videos === 0
            ? 'counts and event log only, no video was recorded for this session'
            : `${result.videos} video file(s), counts and event log`),
      )
      onArchived()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel
      title="Archive"
      actions={
        <Button onClick={store} disabled={busy} tone="accent">
          {busy ? 'Storing…' : stored ? 'Re-store' : 'Store in object storage'}
        </Button>
      }
    >
      <ErrorNote error={error} />
      <p className="text-sm text-inkMuted">
        A zip holding this session&apos;s video, its counts, and the full event log the
        counts were derived from.
      </p>
      {stored ? (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <a
            className="rounded bg-surfaceSunken px-3 py-1.5 text-sm font-medium text-ink hover:bg-lineStrong"
            href={sessionArchiveUrl(row.id)}
          >
            Download zip ({formatBytes(stored.size_bytes)})
          </a>
          <span className="text-xs text-inkFaint">{stored.path}</span>
        </div>
      ) : (
        <p className="mt-3 text-xs text-inkFaint">
          Not stored yet. Storing is a deliberate step, so an operator can see whether the
          object store is actually working rather than finding out months later.
        </p>
      )}
      {note && <p className="mt-2 text-xs text-inkMuted">{note}</p>}
    </Panel>
  )
}

function Counts({ row, onCorrected }: { row: Detail; onCorrected: () => void }) {
  const [open, setOpen] = useState(false)
  const [value, setValue] = useState(String(row.corrected_net ?? row.net_count))
  const [reason, setReason] = useState('')
  const [evidence, setEvidence] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    const corrected = Number(value)
    if (!Number.isInteger(corrected) || corrected < 0) {
      setError('The corrected net must be a whole number of sacks, zero or more.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await api.addCorrection(row.id, {
        corrected_net: corrected,
        reason: reason || undefined,
        evidence_ref: evidence || undefined,
      })
      setOpen(false)
      setReason('')
      setEvidence('')
      onCorrected()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel
      title="Counts"
      actions={<Button onClick={() => setOpen((current) => !current)}>Correct Count</Button>}
    >
      <div className="flex flex-wrap items-end gap-8">
        <Count label="AI net" value={row.net_count} size="large" />
        <Count label="Loaded" value={row.loaded_count} />
        <Count label="Removed" value={row.removed_count} />
        {row.corrected_net !== null && (
          <div className="rounded border border-info/40 bg-info/10 px-3 py-2">
            <Count label="Corrected net" value={row.corrected_net} />
            <p className="mt-1 text-[11px] text-inkMuted">
              The AI figure above is unchanged and kept for audit.
            </p>
          </div>
        )}
      </div>

      {open && (
        <div className="mt-4 space-y-2 border-t border-line pt-4">
          <ErrorNote error={error} />
          <label className="block text-xs">
            <span className="mb-1 block text-inkMuted">Corrected net (required)</span>
            <input
              type="number"
              min={0}
              value={value}
              onChange={(event) => setValue(event.target.value)}
              className={INPUT}
            />
          </label>
          <label className="block text-xs">
            <span className="mb-1 block text-inkMuted">Reason (optional)</span>
            <input
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              placeholder="Two sacks were double-counted at 09:14"
              className={INPUT}
            />
          </label>
          <label className="block text-xs">
            <span className="mb-1 block text-inkMuted">Evidence reference (optional)</span>
            <input
              value={evidence}
              onChange={(event) => setEvidence(event.target.value)}
              placeholder="Upload session #41, 00:12:30"
              className={INPUT}
            />
          </label>
          <div className="flex gap-2 pt-1">
            <Button tone="primary" disabled={busy} onClick={submit}>
              Save correction
            </Button>
            <Button onClick={() => setOpen(false)}>Cancel</Button>
          </div>
        </div>
      )}
    </Panel>
  )
}

/** FS-404/FS-405: the periods nobody watched, stated plainly. */
function Coverage({ notes, gaps }: { notes: SessionNote[]; gaps: Gap[] }) {
  if (notes.length === 0 && gaps.length === 0) return null
  return (
    <Panel title="Coverage & caveats">
      {gaps.length > 0 && (
        <div
          className="mb-3 rounded border border-critical/50 bg-critical/15 px-3 py-2 text-sm text-critical"
          role="alert"
        >
          <strong>Unverified / Missing Video</strong> — {gaps.length} interruption
          {gaps.length === 1 ? '' : 's'} during this session. Sacks moved in these windows may not
          be counted.
          <ul className="mt-1 space-y-0.5 text-xs">
            {gaps.map((gap) => (
              <li key={gap.id}>
                camera {gap.camera_id}: {formatTime(gap.started_at)} → {formatTime(gap.ended_at)} (
                {gap.status})
              </li>
            ))}
          </ul>
        </div>
      )}
      {notes.length > 0 && (
        <ul className="space-y-1 text-xs">
          {notes.map((note, index) => (
            <li key={`${note.kind}-${index}`} className="flex gap-2">
              <span className="shrink-0 rounded bg-warn/20 px-1.5 py-0.5 font-semibold text-warn">
                {note.kind}
              </span>
              <span className="text-inkMuted">{note.message}</span>
              {note.at && <span className="text-inkFaint">{formatTime(note.at)}</span>}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  )
}

function Alerts({ alerts }: { alerts: AlertRow[] }) {
  if (alerts.length === 0) return null
  return (
    <Panel title={`Alerts (${alerts.length})`}>
      <ul className="space-y-2 text-sm">
        {alerts.map((alert) => (
          <li
            key={alert.id}
            className={`rounded border px-3 py-2 ${
              alert.severity === 'red'
                ? 'border-critical/40 bg-critical/10'
                : 'border-warn/40 bg-warn/10'
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium text-ink">{alert.code}</span>
              <span className="text-xs text-inkMuted">
                {alert.reviewed_at ? `reviewed ${formatTime(alert.reviewed_at)}` : 'unreviewed'}
              </span>
            </div>
            <p className="text-xs text-inkMuted">{alert.message}</p>
            <div className="mt-1 flex gap-3 text-xs">
              <span className="text-inkFaint">{formatTime(alert.started_at)}</span>
              {alert.evidence_asset_id !== null && (
                <a
                  href={mediaUrl(alert.evidence_asset_id)}
                  target="_blank"
                  rel="noreferrer"
                  className="text-info underline"
                >
                  evidence clip
                </a>
              )}
              <ClipCaveat alert={alert} />
              <Link to={`/alerts?session_id=${alert.session_id ?? ''}`} className="text-info underline">
                open in Alerts
              </Link>
            </div>
          </li>
        ))}
      </ul>
    </Panel>
  )
}

type TimelineRow =
  | { at: string; kind: 'event'; event: CountEvent }
  | { at: string; kind: 'alert'; alert: AlertRow }

/** mm:ss from a number of seconds; the form an operator reads off a player. */
function clockOf(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds))
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}

/**
 * The time column of one timeline row (FS-805, FS-806).
 *
 * For an uploaded session `at` is when the *analysis* ran — a recording of
 * yesterday's 16:00 load is stamped with whenever somebody pressed Upload, which
 * tells a viewer nothing. `video_ts` is the position in the footage, so when it is
 * present it is both the label AND the thing to seek to. "Jump to event" is this:
 * the row is the control, because a separate button per row is a second thing to
 * find and the time is what somebody is already looking at.
 */
function TimeCell({
  row,
  offset,
  onSeek,
}: {
  row: TimelineRow
  offset: string
  onSeek?: (videoSeconds: number) => void
}) {
  const videoTs = row.kind === 'event' ? row.event.video_ts : null
  if (videoTs === null || videoTs === undefined || !onSeek) {
    return (
      <span className="w-16 shrink-0 tabular-nums text-xs text-inkFaint">{offset}</span>
    )
  }
  return (
    <button
      type="button"
      onClick={() => onSeek(videoTs)}
      title="Jump to this moment in the annotated video"
      className="w-16 shrink-0 rounded tabular-nums text-left text-xs text-info underline hover:text-info/80"
    >
      {clockOf(videoTs)}
    </button>
  )
}

/**
 * Timeline and player together, because one drives the other.
 *
 * They were separate panels, which meant the annotated video FS-806 asks for was on
 * the page and there was no way to get from "the count went up here" to that moment
 * in it — an operator scrubbing a 40-minute recording by hand for the third
 * disputed sack is not the feature that was specified.
 */
function SessionMedia({
  events,
  alerts,
  startedAt,
  media,
}: {
  events: CountEvent[]
  alerts: AlertRow[]
  startedAt: string | null
  media: MediaAsset[]
}) {
  const player = useRef<HTMLVideoElement>(null)
  const annotated = media.find((asset) => asset.kind === 'UPLOAD_ANNOTATED')
  const seek = useCallback((videoSeconds: number) => {
    const element = player.current
    if (!element) return
    element.currentTime = videoSeconds
    // Scrolled into view because the player may be below the fold on a long
    // timeline, and a seek nobody can see reads as a dead control.
    element.scrollIntoView({ behavior: 'smooth', block: 'center' })
    void element.play().catch(() => {
      /* autoplay may be refused; the seek still happened */
    })
  }, [])

  return (
    <>
      <Timeline
        events={events}
        alerts={alerts}
        startedAt={startedAt}
        onSeek={annotated ? seek : undefined}
      />
      <Images media={media} />
      <Videos media={media} playerRef={player} />
    </>
  )
}

function Timeline({
  events,
  alerts,
  startedAt,
  onSeek,
}: {
  events: CountEvent[]
  alerts: AlertRow[]
  startedAt: string | null
  /** Present only when an annotated video is on the page to seek (FS-806). */
  onSeek?: (videoSeconds: number) => void
}) {
  const rows = useMemo<TimelineRow[]>(() => {
    const merged: TimelineRow[] = [
      ...events.map((event) => ({ at: event.ts, kind: 'event' as const, event })),
      ...alerts.map((alert) => ({ at: alert.started_at, kind: 'alert' as const, alert })),
    ]
    return merged.sort((left, right) => left.at.localeCompare(right.at))
  }, [events, alerts])

  const offset = (at: string) => {
    if (!startedAt) return ''
    const seconds = Math.max(0, Math.round((Date.parse(at) - Date.parse(startedAt)) / 1000))
    if (!Number.isFinite(seconds)) return ''
    const minutes = Math.floor(seconds / 60)
    return `+${minutes}:${String(seconds % 60).padStart(2, '0')}`
  }

  return (
    <Panel title={`Timeline (${rows.length})`}>
      {rows.length === 0 ? (
        <Empty>No events were recorded for this session.</Empty>
      ) : (
        <ol className="space-y-1 text-sm">
          {rows.map((row) => (
            <li
              key={row.kind === 'event' ? `e${row.event.id}` : `a${row.alert.id}`}
              className="flex flex-wrap items-center gap-3 border-b border-line/70 py-1 last:border-0"
            >
              <TimeCell row={row} offset={offset(row.at)} onSeek={onSeek} />
              {row.kind === 'event' ? (
                <>
                  <span
                    className={`w-8 shrink-0 text-center font-bold ${
                      row.event.type === 'LOAD' ? 'text-ok' : 'text-warn'
                    }`}
                  >
                    {row.event.type === 'LOAD' ? '+1' : '−1'}
                  </span>
                  <span className="text-inkMuted">{row.event.vehicle_label}</span>
                  <span className="text-xs text-inkFaint">
                    {row.event.source.toLowerCase()} · conf{' '}
                    {row.event.confidence.toFixed(2)}
                  </span>
                  {row.event.evidence_asset_id !== null && (
                    <a
                      href={mediaUrl(row.event.evidence_asset_id)}
                      target="_blank"
                      rel="noreferrer"
                      className="text-xs text-info underline"
                    >
                      clip
                    </a>
                  )}
                </>
              ) : (
                <>
                  <span
                    className={`w-8 shrink-0 text-center font-bold ${
                      row.alert.severity === 'red' ? 'text-critical' : 'text-warn'
                    }`}
                  >
                    !
                  </span>
                  <span className="text-inkMuted">{row.alert.code}</span>
                  <span className="text-xs text-inkFaint">{row.alert.message}</span>
                  {row.alert.evidence_asset_id !== null && (
                    <a
                      href={mediaUrl(row.alert.evidence_asset_id)}
                      target="_blank"
                      rel="noreferrer"
                      className="text-xs text-info underline"
                    >
                      clip
                    </a>
                  )}
                </>
              )}
              <span className="ml-auto text-xs text-inkFaint">{formatTime(row.at)}</span>
            </li>
          ))}
        </ol>
      )}
    </Panel>
  )
}

function Images({ media }: { media: MediaAsset[] }) {
  const first = media.find((asset) => asset.kind === 'IMAGE_FIRST')
  const final = media.find((asset) => asset.kind === 'IMAGE_FINAL')
  if (!first && !final) return null
  return (
    <Panel title="Vehicle images">
      <div className="grid gap-3 sm:grid-cols-2">
        {[
          { label: 'First sighting', asset: first },
          { label: 'Final state', asset: final },
        ].map(({ label, asset }) => (
          <figure key={label} className="space-y-1">
            <figcaption className="text-xs text-inkMuted">{label}</figcaption>
            {asset ? (
              <a href={mediaUrl(asset.id)} target="_blank" rel="noreferrer">
                <img
                  src={mediaUrl(asset.id)}
                  alt={label}
                  className="w-full rounded border border-line"
                />
              </a>
            ) : (
              <p className="rounded border border-line px-3 py-6 text-center text-xs text-inkFaint">
                not captured
              </p>
            )}
          </figure>
        ))}
      </div>
    </Panel>
  )
}

function Videos({
  media,
  playerRef,
}: {
  media: MediaAsset[]
  playerRef?: React.RefObject<HTMLVideoElement>
}) {
  const videos = media.filter((asset) =>
    ['FULL_VIDEO', 'CLIP', 'UPLOAD_SRC', 'UPLOAD_ANNOTATED'].includes(asset.kind),
  )
  // FS-806 asks for playback, not just a download link. This is the artefact an
  // operator opens when the system's count and their tally disagree: the boxes and
  // the running total are drawn on the frames the count was made from, so watching
  // it is how the disagreement gets located rather than argued about.
  const annotated = media.find((asset) => asset.kind === 'UPLOAD_ANNOTATED')
  if (videos.length === 0) return null
  return (
    <Panel title="Saved video">
      {annotated && (
        <figure className="mb-3">
          <video
            ref={playerRef}
            src={mediaUrl(annotated.id)}
            controls
            preload="metadata"
            /* SAC-42: this is the screen the operator watches to check a count, so
               it gets the height. `max-h-[75vh]` stops a tall clip pushing the
               timeline off-screen; `bg-black` keeps letterboxing from reading as a
               broken player; pixelated scaling preserves the box edges on a
               low-resolution CCTV source. */
            className="max-h-[75vh] w-full rounded border border-line bg-black [image-rendering:pixelated]"
          />
          <figcaption className="mt-1 text-xs text-inkFaint">
            Annotated analysis — the boxes and running count this session was produced from.
            Click a time in the timeline above to jump to that moment.
          </figcaption>
        </figure>
      )}
      <ul className="space-y-2 text-sm">
        {videos.map((asset) => (
          <li key={asset.id} className="flex flex-wrap items-center gap-3">
            <span className="rounded bg-surfaceSunken px-1.5 py-0.5 text-[10px] uppercase text-inkMuted">
              {asset.kind}
            </span>
            <span className="text-inkMuted">{formatBytes(asset.size_bytes)}</span>
            <span className="text-xs text-inkFaint">
              {formatTime(asset.ts_start)} → {formatTime(asset.ts_end)}
            </span>
            {asset.retention_until && (
              <span className="text-xs text-inkFaint">
                kept until {formatTime(asset.retention_until)}
              </span>
            )}
            <a
              href={`${mediaUrl(asset.id)}/download`}
              className="ml-auto text-xs text-info underline"
            >
              download
            </a>
          </li>
        ))}
      </ul>
    </Panel>
  )
}

function Corrections({ row }: { row: Detail }) {
  if (row.corrections.length === 0) return null
  return (
    <Panel title={`Correction history (${row.corrections.length})`}>
      <table className="w-full text-left text-sm">
        <thead className="text-xs uppercase tracking-wide text-inkFaint">
          <tr>
            <th className="py-1 pr-3">When</th>
            <th className="py-1 pr-3">Actor</th>
            <th className="py-1 pr-3">Old → New</th>
            <th className="py-1">Reason</th>
          </tr>
        </thead>
        <tbody>
          {row.corrections.map((correction) => (
            <tr key={correction.id} className="border-t border-line">
              <td className="py-1 pr-3 text-inkMuted">{formatTime(correction.created_at)}</td>
              <td className="py-1 pr-3 text-inkMuted">{correction.actor}</td>
              <td className="py-1 pr-3 tabular-nums text-ink">
                {correction.original_net} → {correction.corrected_net}
              </td>
              <td className="py-1 text-inkMuted">
                {correction.reason ?? <span className="text-inkFaint">no reason given</span>}
                {correction.evidence_ref && (
                  <span className="block text-xs text-inkFaint">{correction.evidence_ref}</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  )
}

/** BR-19: a clip that covers only part of its window must say so.
 *
 *  A reviewer who watches a 40%-covered clip and sees no sack cross concludes the
 *  count was wrong — when in fact the frames showing it were never recorded. The
 *  alert row carries that provenance; without rendering it, the migration that
 *  stores it changes nothing anybody can see.
 */
function ClipCaveat({ alert }: { alert: AlertRow }) {
  const clip = alert.extra?.clip
  if (!clip || clip === 'complete') return null
  const coverage = alert.extra?.clip_coverage
  const text =
    clip === 'partial'
      ? `Partial evidence — only ${Math.round((coverage ?? 0) * 100)}% of the window was recorded`
      : clip === 'unavailable'
        ? 'No footage was available for this window'
        : `Clip could not be produced${alert.extra?.reason ? `: ${alert.extra.reason}` : ''}`
  return <span className="font-medium text-warn">{text}</span>
}

function Item({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-inkFaint">{label}</dt>
      <dd className="text-ink">{children}</dd>
    </div>
  )
}

const INPUT =
  'w-full rounded border border-lineStrong bg-surfaceMuted px-2 py-1 text-sm text-ink focus:border-info focus:outline-none'
