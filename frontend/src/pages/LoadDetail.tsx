/**
 * One load: the count, where it came from, and how to check it.
 *
 * The headline figure is the consolidated one. Directly under it, when the count was
 * corrected, is what was counted and who changed it — the counted number is never
 * overwritten, on this screen or in the file it downloads.
 *
 * There is no "what happened" timeline. The events belong to the count sheet and the pace
 * chart, both of which answer a question somebody actually has ("does this add up", "when
 * did it slow down"); a list of everything that happened answers none.
 */

import { useState, type ReactNode } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, mediaUrl, type SessionDetail } from '../api/client'
import { BarChart } from '../components/BarChart'
import { LoadCaveats } from '../components/Caveats'
import { CorrectCountDialog } from '../components/LoadDialogs'
import { PerCameraCard } from '../components/PerCamera'
import { useToast } from '../components/Toast'
import { Btn, Card, CardBody, CardHead, Empty, KV, Pill } from '../components/ui'
import { countSheet, saveBlob } from '../countSheet'
import {
  addMins,
  countedByCameras,
  countingEvents,
  dayIndex,
  dayLabel,
  dayShort,
  dur,
  hhmm,
  loadCount,
  loadMinutes,
  loadRef,
  nfmt,
  putOnTakenOff,
  startedBy,
} from '../format'
import { useFetch } from '../hooks/useFetch'
import { useLive } from '../ws/LiveContext'
import { countingCams, pointName } from '../yard'

/** Which stored files are a watchable clip of this load. An archive in the object store is
 *  not one of them — it is a zip, served by a different endpoint. */
const CLIP_KINDS = ['ANNOTATED', 'CLIP', 'FULL_VIDEO']

/** Twelve bars: enough to see where a load slowed down, few enough to label. */
const PACE_BARS = 12

/**
 * How the count built up, from the load's own count events.
 *
 * Real timestamps, bucketed. The bars are sacks that were put on, so they add up to the
 * "put on" figure stated elsewhere on this page — not to the final count, which is that
 * figure minus what came back off and after any correction. A chart whose bars were
 * scaled to match the headline would be a chart drawn to agree rather than measured.
 *
 * `countingEvents` and not `load.events`, so that invariant holds on a CROSS-CHECKED load
 * too. Both cameras commit into one log, so a truck that took 40 watched by cameras that
 * saw 40 and 37 has 77 LOAD rows — and this chart drew bars summing to 77 directly beneath
 * "40 put on". Measured, still: they are the winning camera's own observations at their own
 * timestamps, which is the same set of rows the figure beside them is the total of.
 */
export function paceBars(load: SessionDetail): number[] {
  const start = load.started_at ? new Date(load.started_at).getTime() : null
  const loads = countingEvents(load).filter((event) => event.type === 'LOAD')
  if (start === null || loads.length === 0) return []
  const last = new Date(loads[loads.length - 1].ts).getTime()
  // The span has to cover every event, so the last event's own time is a floor on it. A
  // stored `ended_at` that is earlier than the final count — a load closed by a restart, or
  // a clock that stepped — would otherwise drop the whole load into the last bar and draw a
  // pace nobody worked at.
  const end = Math.max(load.ended_at ? new Date(load.ended_at).getTime() : last, last)
  const span = Math.max(end - start, 1)
  const slices = new Array<number>(PACE_BARS).fill(0)
  for (const event of loads) {
    const offset = new Date(event.ts).getTime() - start
    const index = Math.min(PACE_BARS - 1, Math.max(0, Math.floor((offset / span) * PACE_BARS)))
    slices[index] += 1
  }
  return slices
}

export function LoadDetail() {
  const { id } = useParams()
  const loadId = Number(id)
  const { resyncKey } = useLive()
  const navigate = useNavigate()
  const toast = useToast()

  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const load = useFetch(() => api.session(loadId), [loadId, resyncKey])
  const [correcting, setCorrecting] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const allAreas = areas.data ?? []
  const allCameras = cameras.data ?? []
  const detail = load.data

  if (!detail)
    return (
      // The same three situations as a camera that will not load, and the same rule: a page
      // with no way back is a dead end whichever of them it is.
      <div className="page">
        <div className="crumb">
          <button type="button" onClick={() => navigate('/loads')}>
            ← All loads
          </button>
        </div>
        <Card>
          <CardBody>
            <Empty>
              {load.error ? `That load could not be read: ${load.error}` : 'Reading the load…'}
            </Empty>
            {load.error !== null && (
              <div style={{ display: 'flex', justifyContent: 'center' }}>
                <Btn size="sm" onClick={() => load.reload()}>
                  Try again
                </Btn>
              </div>
            )}
          </CardBody>
        </Card>
      </div>
    )

  const point = pointName(allAreas, detail.area_id)
  const minutes = loadMinutes(detail)
  const ended = detail.ended_at
    ? hhmm(detail.ended_at)
    : minutes === null
      ? '—'
      : addMins(detail.started_at, minutes)
  const count = loadCount(detail)
  const pair = putOnTakenOff(detail)
  const correction = detail.corrections.at(-1)
  const clip = detail.media.find(
    (asset) => CLIP_KINDS.includes(asset.kind) && !asset.path.startsWith('s3://'),
  )
  const pace = paceBars(detail)

  return (
    <div className="page">
      <div className="crumb">
        <button type="button" onClick={() => navigate('/loads')}>
          ← All loads
        </button>
        <span>/</span>
        <span>{loadRef(detail.id)}</span>
      </div>

      <div className="page-head">
        <div>
          <h1 className="page-title">
            {point} · {hhmm(detail.started_at)}
          </h1>
          <div className="page-sub">
            {loadRef(detail.id)} · {dayLabel(dayIndex(detail.started_at))}{' '}
            {dayShort(dayIndex(detail.started_at))} · {hhmm(detail.started_at)} to {ended}
          </div>
        </div>
        <div className="page-actions">
          <Pill tone="done">Finished</Pill>
          {clip ? (
            <a className="btn btn--sm" href={mediaUrl(clip.id)} download>
              ⤓ Download clip
            </a>
          ) : (
            <Btn size="sm" disabled title="No video was kept for this load">
              ⤓ Download clip
            </Btn>
          )}
          <Btn
            size="sm"
            variant="ghost"
            onClick={() => {
              saveBlob(
                new Blob([countSheet(detail, point)], { type: 'text/csv' }),
                `${loadRef(detail.id)}-count-sheet.csv`,
              )
              toast('Count sheet saved')
            }}
          >
            Count sheet
          </Btn>
          <Btn size="sm" variant="ghost" onClick={() => setCorrecting(true)}>
            {detail.corrected_net !== null ? 'Change the correction' : 'Correct this count'}
          </Btn>
        </div>
      </div>

      <div className="split">
        <Card>
          <CardBody roomy>
            <div className="stat">
              <span className="stat-label">Sacks loaded on this truck</span>
              <span className="stat-value num" style={{ fontSize: 54, lineHeight: 1 }}>
                {nfmt(count)}
              </span>
              {detail.corrected_net !== null ? (
                <span className="stat-note">
                  Counted <b className="num">{nfmt(countedByCameras(detail))}</b> · corrected to{' '}
                  <b className="num">{nfmt(detail.corrected_net)}</b>
                  {correction ? ` by ${correction.actor} at ${hhmm(correction.created_at)}` : ''}
                  {correction?.reason ? (
                    <>
                      <br />
                      {correction.reason}
                    </>
                  ) : null}
                </span>
              ) : (
                // This truck's own pair, which on a cross-checked load is the winning camera's
                // rather than the sum of every camera's events. It reconciles with the figure
                // above it: put on minus taken off is that camera's net, and that net is the
                // load's count.
                <span className="stat-note">
                  {nfmt(pair.loaded)} put on, {nfmt(pair.removed)} taken off again
                </span>
              )}
              {/* What this count covers, where that is not the whole load. */}
              <LoadCaveats load={detail} />
            </div>
            <div className="grid g3" style={{ marginTop: 'var(--s5)' }}>
              <div className="stat">
                <span className="stat-label">How long it took</span>
                <span className="stat-value num" style={{ fontSize: 'var(--lg)' }}>
                  {minutes === null ? 'not recorded' : dur(minutes)}
                </span>
              </div>
              <div className="stat">
                <span className="stat-label">Sacks a minute</span>
                {/* Needs both figures. Dividing by a duration that was never recorded would
                    print a rate nobody measured. */}
                <span className="stat-value num" style={{ fontSize: 'var(--lg)' }}>
                  {minutes === null ? 'not known' : (count / minutes).toFixed(1)}
                </span>
              </div>
              <div className="stat">
                <span className="stat-label">Started</span>
                <span className="stat-value" style={{ fontSize: 'var(--lg)' }}>
                  {startedBy(detail.mode)}
                </span>
              </div>
            </div>
            {/* Inside this card, under the figures, ruled off from them.
             *
             *  It was a full-width card below the split for one version, which left a large
             *  blank region in the MIDDLE of the page: this card became short while the
             *  Details card beside it stayed tall. Here the two columns end within a pixel
             *  of each other. A page that ends above the fold is not a gap; dead space
             *  between two side-by-side cards is.
             *
             *  No events, no chart: a shape drawn from nothing looks like an answer. */}
            {pace.length > 0 && (
              <div
                style={{
                  marginTop: 'var(--s5)',
                  borderTop: '1px solid var(--border)',
                  paddingTop: 'var(--s4)',
                }}
              >
                <span className="stat-label">How the count built up</span>
                <div style={{ marginTop: 'var(--s3)' }}>
                  <BarChart bars={pace.map((value) => ({ value }))} />
                </div>
                <div
                  className="legend"
                  style={{ marginTop: 'var(--s2)', justifyContent: 'space-between' }}
                >
                  <span>{hhmm(detail.started_at)}</span>
                  <span>{ended}</span>
                </div>
              </div>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHead title="Details" />
          <CardBody>
            <KV
              rows={[
                ['Load', loadRef(detail.id)],
                ['Loading point', point],
                ['Date', dayShort(dayIndex(detail.started_at))],
                ['Started at', <span className="num" key="s">{hhmm(detail.started_at)}</span>],
                ['Finished at', <span className="num" key="e">{ended}</span>],
                [
                  'How long',
                  <span className="num" key="d">{minutes === null ? 'not recorded' : dur(minutes)}</span>,
                ],
                ['Sacks put on', <span className="num" key="p">{nfmt(pair.loaded)}</span>],
                ['Sacks taken off', <span className="num" key="o">{nfmt(pair.removed)}</span>],
                // What the cameras counted, before any correction. On a cross-checked load this
                // is the winning camera's net, so this row and "Final count" below no longer
                // read as though 37 sacks came off a truck nothing came off.
                ['Counted', <span className="num" key="c">{nfmt(countedByCameras(detail))}</span>],
                ...(detail.corrected_net !== null
                  ? [
                      [
                        'Corrected to',
                        <span className="num strong-num" key="ct">{nfmt(detail.corrected_net)}</span>,
                      ] as [ReactNode, ReactNode],
                      [
                        'Corrected by',
                        correction ? `${correction.actor}, ${hhmm(correction.created_at)}` : '—',
                      ] as [ReactNode, ReactNode],
                      ['Why', correction?.reason ?? '—'] as [ReactNode, ReactNode],
                    ]
                  : []),
                [
                  'Final count',
                  <span className="num strong-num" key="f">{nfmt(count)}</span>,
                ],
                ['People seen', <span className="num" key="h">{nfmt(detail.human_count)}</span>],
                ['Started by', startedBy(detail.mode)],
                // The cameras that counted this load, where that is recorded; otherwise the
                // camera counting at this point now. Named rather than left off: "which
                // camera was this?" is the first question a disputed figure raises.
                [
                  detail.per_camera.length > 1 ? 'Cameras' : 'Camera',
                  detail.per_camera.length
                    ? detail.per_camera.map((row) => row.camera_name).join(', ')
                    : (countingCams(allCameras, detail.area_id ?? -1)[0]?.name ?? '—'),
                ],
              ]}
            />
          </CardBody>
        </Card>
      </div>

      <PerCameraCard per_camera={detail.per_camera} consolidated={detail.consolidated} />

      {correcting && (
        <CorrectCountDialog
          load={detail}
          pointName={point}
          busy={busy}
          error={error}
          onClose={() => {
            setCorrecting(false)
            setError(null)
          }}
          onNoChange={() => {
            setCorrecting(false)
            toast('Left as counted — nothing changed')
          }}
          onSave={(corrected, reason) => {
            setBusy(true)
            setError(null)
            api
              .addCorrection(detail.id, { corrected_net: corrected, reason })
              .then(() => {
                setCorrecting(false)
                load.reload()
                toast(
                  `${point} · ${hhmm(detail.started_at)} corrected: ${nfmt(countedByCameras(detail))} → ${nfmt(corrected)}`,
                  '✎',
                )
              })
              .catch((exc: unknown) => setError(exc instanceof Error ? exc.message : String(exc)))
              .finally(() => setBusy(false))
          }}
        />
      )}
    </div>
  )
}
