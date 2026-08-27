/**
 * How the count built up, ONE GRAPH PER CAMERA, on a load more than one camera watched.
 *
 * The load's single build-up chart is drawn from the winning camera's own rows, which is
 * honest for one camera and hides the thing a second camera exists to show: WHERE the two
 * disagreed. A bar chart of the camera totals said how far apart they finished and nothing
 * about when. This says when.
 *
 * Each camera gets the same chart the single-camera load gets, over the same time span, so
 * the two read against each other bar for bar — a minute where one camera counted four and
 * the other two is a visible step, not a subtraction.
 *
 * **The highlighted bars are the sacks only that camera saw.** A crossing the other camera
 * also recorded within the reconciliation's window is corroborated and drawn normally; one
 * nothing agreed with is highlighted, because that is the part of the figure resting on a
 * single camera's word and the only part worth looking at the video for.
 *
 * **A camera the load's own alerts complain about says so, chart or no chart.** A camera
 * that counted for four minutes and then dropped off produces bars and then a flat tail,
 * which is indistinguishable from a quiet spell on the truck; the alert is what tells them
 * apart, so it is printed beside that camera's chart and not only in place of a missing one.
 *
 * **A camera that produced nothing is named and explained rather than left out.** An absent
 * chart reads as "this camera was not on the load", which is a different claim from "this
 * camera was on the load and went offline in the middle of it" — and the second is the one
 * that means sacks may have gone unseen. The reason comes from the load's OWN alerts, not
 * from the camera's current status: a camera that is offline now says nothing about a load
 * that finished last Tuesday.
 *
 * Rendered only from two cameras up. With one there is no comparison to draw and the load's
 * existing single chart is exactly right, so this component returns nothing and that chart
 * stands unchanged.
 */

import type { Alert, CountEvent, PerCameraCount, SessionDetail } from '../api/client'
import { BarChart } from './BarChart'
import { Card, CardBody, CardHead, Pill } from './ui'

/** Bars per camera chart. The same count the load's own pace chart uses, so the two line
 *  up when somebody compares this screen to the one above it. */
const BARS = 24

/**
 * How close two cameras' timestamps must be to be the same sack.
 *
 * The server's own window (`pipeline.reconcile_window_s`, 0.5 s) — sized on the difference
 * between two cameras stamping ONE crossing, not on the spacing of the sacks. It is
 * repeated here rather than served because this highlight is a reading aid: if the two ever
 * drift apart, the consequence is a bar shaded when it need not have been, and never a
 * different count. The count comes from the server.
 */
const PAIR_WINDOW_MS = 500

export interface CameraBuildUp {
  cameraId: number
  cameraName: string
  /** Null when this camera recorded nothing on this load — see `reason`. */
  bars: { value: number; highlight?: boolean; label?: string }[] | null
  /** Sacks this camera saw that no other camera did. */
  solo: number
  total: number
  /**
   * What this load's own record says went wrong with this camera, in the operator's words.
   *
   * Separate from `reason` because a camera that counted for four minutes and then dropped
   * off HAS a chart — bars, then nothing — and the chart alone cannot say whether the flat
   * tail is a quiet spell on the truck or a camera that stopped watching it. Those are
   * opposite readings of the same picture and only one of them means sacks went unseen.
   */
  fault: string | null
  /** Why there is no chart at all, in the operator's words. Null when there is one. */
  reason: string | null
}

/**
 * Which of this load's LOAD events no OTHER camera corroborated.
 *
 * Returns event ids rather than a count, because the caller needs to know WHICH bar to
 * shade. An event with no camera — an upload, an offline replay — is skipped rather than
 * counted as solo: nothing owns it, so nothing failed to corroborate it.
 */
export function soloEventIds(events: CountEvent[], windowMs = PAIR_WINDOW_MS): Set<number> {
  const loads = events
    .filter((event) => event.type === 'LOAD' && event.camera_id !== null)
    .map((event) => ({ id: event.id, cam: event.camera_id as number, t: new Date(event.ts).getTime() }))
    .sort((a, b) => a.t - b.t)
  const solo = new Set<number>()
  for (let i = 0; i < loads.length; i += 1) {
    const mine = loads[i]
    let paired = false
    // Both directions from `mine`, and stopping as soon as the window is left: the list is
    // sorted, so a scan of the whole array per event would be quadratic on a 400-sack load
    // for no more information.
    for (let j = i - 1; j >= 0 && mine.t - loads[j].t <= windowMs; j -= 1) {
      if (loads[j].cam !== mine.cam) paired = true
    }
    for (let j = i + 1; j < loads.length && loads[j].t - mine.t <= windowMs; j += 1) {
      if (loads[j].cam !== mine.cam) paired = true
    }
    if (!paired) solo.add(mine.id)
  }
  return solo
}

/**
 * The first alert on THIS LOAD against this camera, worded for an operator.
 *
 * The load's own alerts, never the camera's current status: a camera that is offline this
 * morning says nothing about a load that finished last Tuesday, and a page that read the
 * live status would relabel finished history every time a cable was pulled.
 */
export function cameraFault(cameraId: number, alerts: Alert[]): string | null {
  const mine = alerts.filter((alert) => alert.camera_id === cameraId)
  // CAMERA_OFFLINE first: of the things that can be wrong with a camera it is the one that
  // means sacks may have passed unseen, so it outranks a view complaint in the sentence.
  const offline = mine.find((alert) => alert.code === 'CAMERA_OFFLINE')
  if (offline) return 'offline during this load — sacks may have passed unseen'
  const poor = mine.find((alert) => alert.code === 'POOR_VIEW' || alert.code === 'BELOW_FLOOR')
  if (poor) return poor.message || 'its view was not good enough to count from'
  const other = mine[0]
  return other ? other.message || other.code : null
}

/**
 * One `CameraBuildUp` per camera on the load, in the order the cameras are given.
 *
 * Exported and pure so the shading and the "counted nothing" wording can be driven from
 * fixed rows in a test rather than through a rendered screen.
 */
export function buildUps(
  load: SessionDetail,
  cameras: PerCameraCount[],
  bars = BARS,
): CameraBuildUp[] {
  const start = load.started_at ? new Date(load.started_at).getTime() : null
  const events = (load.events ?? []).filter((event) => event.type === 'LOAD')
  const solo = soloEventIds(load.events ?? [])
  // ONE span for every camera, taken across all of them. Per-camera spans would draw two
  // charts whose x-axes meant different things while sitting one above the other, which is
  // the one thing a comparison must not do.
  const times = events.map((event) => new Date(event.ts).getTime())
  const last = times.length ? Math.max(...times) : null
  const end =
    last === null
      ? null
      : Math.max(load.ended_at ? new Date(load.ended_at).getTime() : last, last)

  return cameras.map((camera) => {
    const mine = events.filter((event) => event.camera_id === camera.camera_id)
    const fault = cameraFault(camera.camera_id, load.alerts ?? [])
    if (start === null || end === null || mine.length === 0) {
      return {
        cameraId: camera.camera_id,
        cameraName: camera.camera_name,
        bars: null,
        solo: 0,
        total: camera.net_count,
        fault,
        reason:
          fault ??
          (mine.length === 0
            ? 'counted nothing on this load'
            : 'no per-sack times came with this count, so only the total can be shown'),
      }
    }
    const span = Math.max(end - start, 1)
    const counts = new Array<number>(bars).fill(0)
    const shaded = new Array<boolean>(bars).fill(false)
    for (const event of mine) {
      const offset = new Date(event.ts).getTime() - start
      const index = Math.min(bars - 1, Math.max(0, Math.floor((offset / span) * bars)))
      counts[index] += 1
      if (solo.has(event.id)) shaded[index] = true
    }
    return {
      cameraId: camera.camera_id,
      cameraName: camera.camera_name,
      bars: counts.map((value, i) => ({
        value,
        highlight: shaded[i],
        label: shaded[i] ? 'includes a sack only this camera saw' : undefined,
      })),
      solo: mine.filter((event) => solo.has(event.id)).length,
      total: camera.net_count,
      fault,
      reason: null,
    }
  })
}

export function PerCameraBuildUp({ load }: { load: SessionDetail }) {
  const cameras = load.per_camera ?? []
  // One camera is not a comparison. The load's own build-up chart already says everything
  // there is to say about it, and a second panel repeating it under a different heading
  // would imply a cross-check that did not happen.
  if (cameras.length < 2) return null
  const rows = buildUps(load, [...cameras].sort((a, b) => b.net_count - a.net_count))
  const anySolo = rows.some((row) => row.solo > 0)
  // Were any sacks seen by more than one camera — i.e. is there a "rest" that was corroborated?
  // On a load where a second camera was attached but counted nothing, every counted sack is
  // solo and there is no agreement to speak of; claiming "the part both cameras agree on" then
  // describes an empty set. This says whether that clause has a referent at all.
  const anyAgreed = rows.some((row) => row.bars !== null && row.total - row.solo > 0)
  return (
    <Card>
      <CardHead
        title="How each camera counted"
        right={
          load.consolidated ? (
            <Pill tone={load.consolidated.agree ? 'live' : 'idle'}>
              {load.consolidated.agree ? 'they agree' : `${load.consolidated.gap} apart`}
            </Pill>
          ) : null
        }
      />
      <CardBody>
        {/* The SERVER's sentence, verbatim.
            It belongs here because this is the panel a finished multi-camera load actually
            renders. It used to live on `PerCameraChart`, and replacing that component with
            this one orphaned it — the component is imported by no page, so the reconciled
            breakdown, the dropped-crossing margin and the "taken off by one camera only"
            warning were all reaching nobody. A figure whose explanation is unreachable is a
            figure with no margin, which is the thing this whole feature exists not to be. */}
        {load.reconciled && <p className="sub">{load.reconciled.note}</p>}
        {/* A correction outranks every figure on this panel, so it has to be said HERE and
            not only in the headline. Without it the reconciled sentence reads as the load's
            answer while the answer is a number a person entered — the same defect the
            consolidation note was given a correction clause for, with a new figure in it. */}
        {load.corrected_net !== null && (
          /* "this figure" only where there IS one on this panel — the reconciled sentence
             above. On an unreconciled load the panel shows per-camera charts and no combined
             number, so the phrase had no referent: it came from a component where a combined
             sentence always sat above it. */
          <p className="sub">
            {load.reconciled
              ? 'This load\u2019s count is a correction entered by hand, so neither this figure nor either camera\u2019s is being used.'
              : 'This load\u2019s count is a correction entered by hand, so neither camera\u2019s figure is being used.'}
          </p>
        )}
        {rows.map((row) => (
          <div key={row.cameraId} style={{ marginBottom: 'var(--s5)' }}>
            <div className="row row--tight">
              <div className="row-grow">
                <b>{row.cameraName}</b>
                {/* The fault beside the chart, not only in place of one. A camera that
                    counted and then stopped draws bars followed by a flat tail, and that
                    picture reads as a quiet spell on the truck unless something says
                    otherwise. Suppressed where there is no chart, because the same sentence
                    is already standing in for it below. */}
                {row.bars && row.fault && <div className="sub sub--fault">{row.fault}</div>}
                {row.solo > 0 && (
                  <div className="sub">
                    {row.solo} {row.solo === 1 ? 'sack' : 'sacks'} only this camera saw
                  </div>
                )}
              </div>
              <b className="num strong-num">{row.total}</b>
            </div>
            {row.bars ? (
              <BarChart bars={row.bars} height={84} />
            ) : (
              /* Named and explained, never simply absent: a missing chart reads as "this
                 camera was not on the load", which is not what happened. */
              <div className="empty" style={{ padding: 'var(--s4) 0', textAlign: 'left' }}>
                {row.reason}
              </div>
            )}
          </div>
        ))}
        {anySolo && (
          <p className="sub">
            Highlighted bars are sacks only one camera saw.{' '}
            {anyAgreed
              ? `The rest were seen by more than one, and are the part of this count ${cameras.length === 2 ? 'both cameras' : 'more than one camera'} agree on.`
              : 'On this load that is every counted sack — no crossing was corroborated by another camera.'}
          </p>
        )}
      </CardBody>
    </Card>
  )
}
