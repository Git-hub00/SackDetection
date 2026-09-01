/**
 * One load: the count, where it came from, and how to check it.
 *
 * The headline figure is the consolidated one. Directly under it, when the count was
 * corrected, is what was counted and who changed it — the counted number is never
 * overwritten, on this screen or in the file it downloads.
 *
 * There is no "what happened" timeline. The events belong to the pace chart, which answers a
 * question somebody actually has ("when did it slow down"); a list of everything that
 * happened answers none.
 */

import { useState, type ReactNode } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, mediaUrl, type SessionDetail } from '../api/client'
import { BarChart } from '../components/BarChart'
import {
  CountIntegrity,
  CountNotes,
  FlaggedCountNotes,
  LinePlacementNotes,
  LoadCaveats,
} from '../components/Caveats'
import { CorrectCountDialog } from '../components/LoadDialogs'
import { PerCameraBuildUp } from '../components/PerCameraBuildUp'
import { useToast } from '../components/Toast'
import { Btn, Card, CardBody, CardHead, Empty, KV, Pill } from '../components/ui'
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
import { attachedTallies, countingCams, isOpen, pointName } from '../yard'

/** Which stored files are a watchable clip of this load. An archive in the object store is
 *  not one of them — it is a zip, served by a different endpoint. */
const CLIP_KINDS = ['ANNOTATED', 'CLIP', 'FULL_VIDEO']

/** Twelve bars: enough to see where a load slowed down, few enough to label. */
const PACE_BARS = 12

/**
 * How tall this block is, chart or no chart.
 *
 * Both boxes take it from here — `BarChart` as a prop, the sentence that stands in for the
 * chart as a style — so the two cannot drift. The placeholder used to carry a hand-copied
 * `104px`, numerically equal to `.spark{height:104px}` in `index.css` and tied to it by
 * nothing at all: a change to either one would have gone unnoticed until somebody saw the
 * step between two side-by-side cards.
 *
 * What a test can pin is that both boxes are declared from this number. jsdom does no
 * layout, so neither box can be measured here; that the two columns end level at this
 * height was measured in a browser and is not covered by the suite.
 */
export const PACE_CHART_HEIGHT = 104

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

/**
 * Counting on this load may not be over, so a sentence about it belongs in the present
 * tense.
 *
 * `isOpen` is the yard's one definition of a load still counting, reused rather than
 * restated. PROCESSING is added to it because an upload part-way through analysis is also a
 * count that is not final — its events are still landing — and "the cameras counted
 * nothing" is a verdict where "nothing yet" is a progress report. Nothing but the tense
 * turns on this.
 */
const stillCounting = (load: SessionDetail): boolean =>
  isOpen(load) || load.status === 'PROCESSING'

/**
 * Why there is no pace chart, in the operator's words. `null` when there is one.
 *
 * `paceBars` returning empty had been rendering nothing at all, with this reasoning: "a
 * shape drawn from nothing looks like an answer." That half is right and is kept — no
 * invented bars. But suppressing the block collapsed the left card to 191px while Details
 * beside it stayed 386px, putting a 196px hole between two side-by-side cards. That is the
 * exact fault the product owner rejected once already, in this exact place, and it came
 * back through the fix for a different fault.
 *
 * So the block keeps its height and says what is missing instead — and every sentence has
 * to be true in its own state and in no other. These states call for different responses,
 * which is why there is not one "no data" sentence; and a state answered with another
 * state's sentence is worse than either, because it is a page contradicting itself.
 *
 * `paceBars` comes back empty in exactly two ways: no `started_at`, or no LOAD row out of
 * `countingEvents`. Crossed with what the cameras counted, that is every state reachable
 * here:
 *
 *   1. no start time stored — the load's own record is incomplete, a fault to report. Asked
 *      first, because with no start there is no axis whatever else is true.
 *   2. the cameras counted nothing and may yet count — open, or an upload still being
 *      analysed. Nothing is wrong and nothing has happened yet; the tense is the whole
 *      difference between this state and the next.
 *   3. the cameras counted nothing and it is over. The answer is zero, and there is nothing
 *      to investigate.
 *   4. the cameras counted something and no per-sack times came with it. The figure stands
 *      and only the breakdown is missing — the state that matters most to word carefully,
 *      because a sentence implying the count itself is doubtful sends somebody looking for
 *      a problem that is not there.
 *
 * State 4 is one sentence over several causes on purpose. It is reached when `events` is
 * empty, when the rows that came back are all REMOVE, and when `countingEvents` declines to
 * enumerate a winning camera's rows because they disagree with its own tally — and nothing
 * here can tell those apart. So the sentence states what is true of all of them (no
 * per-sack times are available for this count) and names no cause. It used to name one:
 * "what retention pruning leaves behind". `backend/app/services/retention.py` deletes media
 * assets and never `count_events`, so that cause cannot occur in this build, and a comment
 * justifying a branch with an impossible cause is worse than no comment. "Available" rather
 * than "not kept" for a second reason: a load whose only rows are REMOVE has per-sack times
 * and the count sheet prints them from the same payload, so a card saying they were not kept
 * would contradict a file the mill downloads.
 *
 * The count sheet has a whole line to spend where this has a 104px slot, and it does tell two
 * of those causes apart, through `countingEventsWithheld`. This sentence deliberately does
 * not. It is true of all of them, which is the bar it has to clear; splitting it is a
 * one-line change on the day somebody decides the card should be as specific as the file.
 *
 * `countedByCameras` decides states 2-4 — not `loadCount`, and not the two in conjunction.
 * The question is what the CAMERAS counted, and a correction is not an answer to it:
 *
 *   - counted 40, corrected to 0. `loadCount` is 0, so this function used to answer
 *     "nothing was counted in this load" three lines under "Counted 40 · corrected to 0
 *     by …" on the same card. `corrected_net` is validated `ge=0`, so that correction is
 *     legal and the contradiction was live rather than hypothetical.
 *   - counted 0, corrected to 40. `countedByCameras` is 0 while `loadCount` is 40, so
 *     requiring both to be zero would drop this state into 4 and claim per-sack times were
 *     missing for a count no camera ever made. `countedByCameras` alone, then — and the
 *     sentence says "the cameras", so that it stays true under a headline of 40.
 */
export function paceAbsence(load: SessionDetail): string | null {
  if (paceBars(load).length > 0) return null
  if (!load.started_at) return 'This load has no start time stored, so the build-up cannot be shown.'
  if (countedByCameras(load) === 0)
    return stillCounting(load)
      ? 'The cameras have not counted anything yet, so there is no build-up to show.'
      : 'The cameras counted nothing in this load, so there is no build-up to show.'
  return 'No per-sack times are available for this count, so only the total can be shown.'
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
  // Every camera attached to this load, not only the ones that committed a count: a counting
  // camera at this point that saw nothing is restored at zero rather than dropped, so the load
  // shows the pair an operator set up rather than only the half that scored. Display only — the
  // headline count, the winning camera and the reconciliation are the server's, untouched.
  const attached = attachedTallies(detail, allCameras)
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
  const absence = paceAbsence(detail)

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
                pair.loaded !== null &&
                pair.removed !== null && (
                  <span className="stat-note">
                    {nfmt(pair.loaded)} put on, {nfmt(pair.removed)} taken off again
                  </span>
                )
              )}
              {/* A count that was made and could not be saved — FIRST, above even the
                  coverage note, because it is the only line here that says the figure
                  directly above it is WRONG rather than saying what it does not cover.
                  This is the surface somebody settles a dispute on; a total that is short
                  by one has to say so here or the mill acts on it. */}
              <CountIntegrity load={detail} />
              {/* Whether this count could be attempted at all — next, because it is the
                  one line that can mean the figure above it was never a measurement. A
                  zero here reading exactly like a measured zero is this project's
                  defining failure; the sentence is the server's own words. */}
              <CountNotes load={detail} />
              {/* Which counts INSIDE this one the system flagged as doubtful (SAC-79). A
                  different question from the line above: that one asks whether the figure
                  is a measurement, this one names the parts of it worth checking. On the
                  upload path the flag used to be computed and discarded, so a disputed
                  count came back looking settled. */}
              <FlaggedCountNotes load={detail} />
              {/* SAC-130. Last of the three note groups: the two above qualify the
                  figure, this one asks the operator to change a setting, and an
                  instruction reads better after the facts that justify it. */}
              <LinePlacementNotes load={detail} />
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
              {/* Hidden on a load more than one camera watched. A rate is a count divided
                  by a duration, and on a cross-checked load the count is reconciled across
                  cameras while the duration belongs to the load — so the quotient describes
                  neither camera and is not a pace anybody could observe at the bay. Each
                  camera's own figure is listed below instead, which is the comparison an
                  operator actually wants from two cameras. */}
              {/* Keyed on the cameras that actually COUNTED, not on `attached`. The rate is a
                  property of the load's count: on a load only one camera counted it is that
                  camera's real pace and worth showing, even when a second camera is attached at
                  zero. It is hidden only on a genuinely cross-checked load, where the reconciled
                  count over the load's duration describes neither camera. */}
              {detail.per_camera.length > 1 ? null : (
                <div className="stat">
                  <span className="stat-label">Sacks a minute</span>
                  {/* Needs both figures. Dividing by a duration that was never recorded would
                      print a rate nobody measured. */}
                  <span className="stat-value num" style={{ fontSize: 'var(--lg)' }}>
                    {minutes === null ? 'not known' : (count / minutes).toFixed(1)}
                  </span>
                </div>
              )}
              {/* Every camera attached to the load, by name, beside its own figure — a
                  counting camera that saw nothing shows a plain 0 rather than being left off.
                  Two cameras 3 apart is the fact an operator reads this screen for, and it was
                  only available inside a card further down. */}
              {attached.map((row) => (
                <div className="stat" key={row.camera_id}>
                  <span className="stat-label">{row.camera_name}</span>
                  <span className="stat-value num" style={{ fontSize: 'var(--lg)' }}>
                    {nfmt(row.net_count)}
                  </span>
                </div>
              ))}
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
             *  No bars to draw, no chart: a shape drawn from nothing looks like an answer.
             *  The block still renders, at the same height, saying which state the load is
             *  in — see `paceAbsence`, which enumerates them. Removing it instead reopened
             *  the hole this comment exists to warn about. */}
            <div
              style={{
                marginTop: 'var(--s5)',
                borderTop: '1px solid var(--border)',
                paddingTop: 'var(--s4)',
              }}
            >
              <span className="stat-label">How the count built up</span>
              {absence === null ? (
                /* Height stated rather than left to `.spark`'s CSS, so it comes from the
                   same number the placeholder below uses. */
                <div style={{ marginTop: 'var(--s3)' }}>
                  <BarChart bars={pace.map((value) => ({ value }))} height={PACE_CHART_HEIGHT} />
                </div>
              ) : (
                /* The chart's own height, so the two columns still end level. Centred text
                   rather than a stretched empty frame: an outlined box with nothing in it
                   reads as a chart that failed to load. */
                <div
                  style={{
                    marginTop: 'var(--s3)',
                    height: `${PACE_CHART_HEIGHT}px`,
                    display: 'flex',
                    alignItems: 'center',
                  }}
                >
                  <span className="sub">{absence}</span>
                </div>
              )}
              {/* Outside the branch on purpose. These two times are the load's own start and
                  finish, true whether or not there are per-sack times to plot between them,
                  and keeping the row in both cases is what makes the block one height. With
                  it inside the chart branch the card came out 22.5px short of Details beside
                  it — a smaller version of the same hole, which is how this fault returns.
                  Pinned by "keeps the two times under the block when there is no chart" in
                  `loads.test.tsx`: moving this row back inside the branch fails it. */}
              <div
                className="legend"
                style={{ marginTop: 'var(--s2)', justifyContent: 'space-between' }}
              >
                <span>{hhmm(detail.started_at)}</span>
                <span>{ended}</span>
              </div>
            </div>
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
                // "not recorded" rather than a dash here, matching the How long row directly
                // above, which says exactly that for the same reason.
                [
                  'Sacks put on',
                  pair.loaded === null ? (
                    <span className="sub" key="p">not recorded</span>
                  ) : (
                    <span className="num" key="p">{nfmt(pair.loaded)}</span>
                  ),
                ],
                [
                  'Sacks taken off',
                  pair.removed === null ? (
                    <span className="sub" key="o">not recorded</span>
                  ) : (
                    <span className="num" key="o">{nfmt(pair.removed)}</span>
                  ),
                ],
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
                ['Started by', startedBy(detail.mode)],
                // The cameras that counted this load, where that is recorded; otherwise the
                // camera counting at this point now. Named rather than left off: "which
                // camera was this?" is the first question a disputed figure raises.
                [
                  attached.length > 1 ? 'Cameras' : 'Camera',
                  attached.length
                    ? attached.map((row) => row.camera_name).join(', ')
                    : (countingCams(allCameras, detail.area_id ?? -1)[0]?.name ?? '—'),
                ],
              ]}
            />
          </CardBody>
        </Card>
      </div>

      {/* One build-up graph per camera, in the shape the single-camera load already uses,
          with the sacks only one camera saw highlighted. Fed the ATTACHED cameras, so a
          counting camera that saw nothing is drawn and named ("counted nothing on this load")
          rather than left off. Renders nothing below two cameras — there the load's own chart
          above is exactly right. */}
      <PerCameraBuildUp load={{ ...detail, per_camera: attached }} />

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
