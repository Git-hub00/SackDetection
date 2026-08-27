/**
 * One camera: the picture, what it counts, and the load it is counting.
 *
 * This is the screen somebody watches while a truck is loaded, so the picture takes the
 * width it can get and the figure next to it is large enough to read from across a room.
 *
 * The left column is a stack — picture, then today at this loading point — because the
 * picture on its own would leave 300px of nothing beside a tall panel, and "how is today
 * going here" is what the person standing at this bay asks next.
 */

import { useCallback, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type CameraKind, type CameraProbe } from '../api/client'
import { CameraBanners } from '../components/CameraBanners'
import { CountIntegrity } from '../components/Caveats'
import { CameraPicture, NoPicture, isConnected } from '../components/CameraPicture'
import { CountingPill } from '../components/CountingPill'
import { LoadActionDialogs, finishedWords, useLoadActions } from '../components/LoadActions'
import {
  BedTracer,
  MIN_POINTS,
  tracingState,
  tracingFromCalibration,
  type TracingState,
  type Traced,
} from '../components/BedTracer'
import { RemoveCameraDialog } from '../components/SetupDialogs'
import { TodayHere } from '../components/TodayHere'
import { useToast } from '../components/Toast'
import { Btn, Card, CardBody, CardHead, Empty, KV, Note, Pill } from '../components/ui'
import {
  dayLabel,
  dayIndex,
  dur,
  hhmm,
  loadCount,
  loadMinutes,
  loadRef,
  minutesSince,
  nfmt,
  putOnTakenOff,
  startedBy,
} from '../format'
import { useCameras } from '../hooks/useCameras'
import { useFetch } from '../hooks/useFetch'
import { useNow } from '../hooks/useNow'
import { useRunningLoads } from '../hooks/useLoads'
import { useLive } from '../ws/LiveContext'
import { countingCams, KIND_WORDS, pointName, runningAt } from '../yard'

/**
 * How each tracing state is named, in the two places a camera's calibration is reported.
 *
 * Side by side deliberately. The pill and the list are read in one glance and they are about
 * the same fact, so a wording that drifted between them would have an operator comparing two
 * different claims about one camera and wondering which is true. `covers-everything` gets
 * `alarm` rather than `idle`, because the camera is not merely unconfigured: nothing on any
 * screen has been able to explain what its counts are about.
 *
 * **No state says "counts nothing", and that is deliberate.** Two drafts of these strings did,
 * and both were false: a camera with no bed counts against the whole picture
 * (`CameraPipeline.uses_provisional_region`) and one whose bed is the whole picture has a bed
 * on every frame. Saying "counts nothing" would tell an operator their total is zero when a
 * real number is being produced against something nobody measured — this project's own
 * recurring defect, on the screen built to stop it.
 *
 * **And the tail of each phrase says what is wrong with the COUNT, which is not one thing.**
 * Every entry read "count not against a bed" for two rounds, and TWO of the five were false by
 * it — the third bullet below is the one that turned out to be true and kept its wording, and
 * counting it among the false ones was itself a small instance of what this comment is about:
 *
 * * `watched-unusable` — the bed may be perfectly good and its box is the counting region.
 *   What is broken is that NOTHING about the count can be checked, because the shape the
 *   check divides by is not measurable.
 * * `covers-everything` — that bed IS traced, and its box IS what counting happens inside.
 *   The fault is that the box barely narrows anything down, not that it is absent.
 * * `covers-nothing` — a bed on a LEVEL line has a degenerate box and really does count
 *   nothing; a bed on a TILTED line has an ordinary rectangle for a box (measured: 1536x540
 *   px on a 1920x1080 frame) and counts inside it. "Not against a bed" is the one clause true
 *   of both, and it is kept.
 */
const TRACING_PILL: Record<TracingState, { tone: 'live' | 'idle' | 'alarm'; words: string }> = {
  none: { tone: 'idle', words: 'no bed traced' },
  'watched-unusable': { tone: 'alarm', words: 'watched part unusable' },
  'meets-itself': { tone: 'alarm', words: 'bed meets itself' },
  'covers-nothing': { tone: 'alarm', words: 'bed covers nothing' },
  'covers-everything': { tone: 'alarm', words: 'bed covers everything' },
  traced: { tone: 'live', words: 'bed traced' },
}

const SIBLING_WORDS: Record<TracingState, string> = {
  none: 'no bed traced — count not against a bed',
  'watched-unusable': 'watched part unusable — count cannot be checked',
  'meets-itself': 'bed meets itself — count not against a bed',
  'covers-nothing': 'bed covers nothing — count not against a bed',
  'covers-everything': 'bed covers everything — count barely narrowed down',
  traced: 'traced',
}

export function CameraDetail() {
  const { id } = useParams()
  const cameraId = Number(id)
  const { resyncKey } = useLive()
  const navigate = useNavigate()
  const toast = useToast()
  const now = useNow()

  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useCameras()
  const running = useRunningLoads()
  const [saving, setSaving] = useState(false)
  const [removing, setRemoving] = useState(false)
  /**
   * A failed write from the "This camera" card, shown in that card.
   *
   * Its own state for the same reason `removeError` has one — a failure belongs beside the
   * control that produced it, and one shared sentence cannot be in two places at once.
   *
   * It had no state of its own, and that was a **silent** failure: "Count sacks on this
   * camera" wrote into `error`, whose only renderer is inside the "Start a load" card, which
   * is not mounted while a load is running. This is the card that is always mounted. So the
   * button reported nothing, and the operator was left believing this camera's tally had
   * been switched on or off when it had not — a belief about whether a camera counts.
   */
  const [writeError, setWriteError] = useState<string | null>(null)
  const [tracingError, setTracingError] = useState<string | null>(null)
  //: Its OWN busy flag, for exactly the reason `tracingError` above has its own error string.
  //: Passing the page-wide `saving` made toggling "counts sacks" put the tracer's button into
  //: "Saving…", and saving a tracing disable "Start a load" — two controls reporting each
  //: other's work, which is the confusion the separate error string exists to prevent.
  const [savingTracing, setSavingTracing] = useState(false)
  // The removal box keeps its own failure, so the same sentence cannot appear twice on one
  // screen — once in the box and once behind it.
  const [removeError, setRemoveError] = useState<string | null>(null)
  const [probe, setProbe] = useState<CameraProbe | null>(null)

  const allAreas = areas.data ?? []
  const allCameras = cameras.data ?? []
  const camera = allCameras.find((c) => c.id === cameraId)
  const areaId = camera?.area_id ?? null
  const point = pointName(allAreas, areaId)
  const load = areaId === null ? undefined : runningAt(running.loads, areaId)

  const today = useFetch(
    () => (areaId === null ? Promise.resolve(null) : api.areaToday(areaId)),
    [areaId, resyncKey, load?.id ?? 0, load?.net_count ?? 0],
  )

  const actions = useLoadActions({
    onStarted: () => running.reload(),
    onFinished: (finished) => {
      toast(finishedWords(finished, pointName(allAreas, finished.area_id)))
      running.reload()
      navigate(`/loads/${finished.id}`)
    },
  })

  /**
   * Correct what kind of source this camera is.
   *
   * `CameraPatch.kind` has existed since SAC-65/SAC-68 with **no caller in this app at
   * all**, and the gap is not academic: until the add dialog started sending a kind, the API
   * applied its `RTSP` default to every camera, so every phone added from the browser before
   * this build is stored as a CCTV camera. Those rows exist on the deployed system now. With
   * no control here the only way to correct one is to delete the camera and add it again,
   * which throws away its calibration, its history and its place in the loads it has already
   * counted — to change one enum.
   *
   * Written without re-probing, which is the server's design and the reason this is a select
   * and not part of the address form: `POST /api/cameras/{id}/test` is the call that probes,
   * so a phone that is switched off right now can still have its kind corrected. "Check this
   * camera now" is one button along when they want the probe.
   */
  const changeKind = useCallback(
    async (kind: CameraKind) => {
      if (!camera || kind === camera.kind) return
      setSaving(true)
      setWriteError(null)
      try {
        await api.updateCamera(camera.id, { kind })
        cameras.reload()
        toast(`${camera.name} is now a ${KIND_WORDS[kind]}`)
      } catch (exc: unknown) {
        // Both, for the reason the counts_sacks button below gives: the toast says what did
        // not happen, the note keeps the server's own reason on screen after it has gone.
        setWriteError(exc instanceof Error ? exc.message : String(exc))
        toast(`${camera.name} is still a ${KIND_WORDS[camera.kind]} — that could not be changed`, '!')
      } finally {
        setSaving(false)
      }
    },
    [camera, cameras, toast],
  )

  if (!camera) {
    // Three different situations, and only one of them means the camera is gone. Telling an
    // operator to re-add a camera that exists is how a yard ends up with two rows for one
    // phone; and a page with no way back is a dead end whichever it is.
    const words =
      cameras.error !== null
        ? `The cameras could not be read: ${cameras.error}`
        : cameras.data === null
          ? 'Reading the camera…'
          : 'That camera could not be found.'
    return (
      <div className="page">
        <div className="crumb">
          <button type="button" onClick={() => navigate('/cameras')}>
            ← All cameras
          </button>
        </div>
        <Card>
          <CardBody>
            <Empty>{words}</Empty>
            {cameras.error !== null && (
              <div style={{ display: 'flex', justifyContent: 'center' }}>
                <Btn size="sm" onClick={() => cameras.reload()}>
                  Try again
                </Btn>
              </div>
            )}
          </CardBody>
        </Card>
      </div>
    )
  }

  const connected = isConnected(camera)
  const counters = countingCams(allCameras, camera.area_id)

  // ── What this camera watches (SAC-80) ──────────────────────────────────────────
  //
  // Its OWN error string, deliberately not the page's shared `writeError`. Sharing one put
  // the same refusal on screen twice, and would have shown a failure from a different
  // control — toggling "counts sacks", say — inside the tracing card as though the tracing
  // had failed.
  //
  // Read out of the stored calibration rather than held in state, so the card always shows
  // what the SERVER has. A local copy would let a failed save leave the screen showing a bed
  // that was never stored — which on this feature means an operator believing a camera is
  // calibrated when its count is not being taken against a bed at all.
  const storedTracing = tracingFromCalibration(camera.calibration)
  // The states are enumerated in `TracingState`; this names no number, which is the only
  // version that cannot go stale. It said "three" for three rounds while the type grew to
  // five and then six — and the round that fixed it by pointing at the docstring instead left
  // that docstring saying five, so pointing somewhere is not enough on its own.
  // `tracingState` lives beside the coverage rule it applies, and the sibling list below
  // calls the same function on every camera in the bay — one rule, so the pill and the list
  // cannot disagree about the same camera.
  const bed = tracingState(camera.calibration)

  // SAC-80. The server's own answer, which until now reached a type declaration in
  // `api/client.ts` and no screen at all. Defaulted to TRUE for an area this page cannot
  // find: the sentence it gates is the one that has always been shown, so an area that fails
  // to load keeps the wording it had rather than gaining a fault message about a camera
  // nothing was read from.
  const autoStartPossible =
    allAreas.find((row) => row.id === camera.area_id)?.auto_sessions_possible ?? true

  /** Every camera at this loading point, this one included, in a stable order. */
  const siblings = allCameras
    .filter((row) => row.area_id === camera.area_id)
    .sort((a, b) => a.id - b.id)

  const saveTracing = async (traced: Traced) => {
    setSavingTracing(true)
    setTracingError(null)
    try {
      await api.setCalibration(camera.id, {
        loading_zone: traced.watched,
        bed_band: traced.band,
        // Explicitly null rather than omitted, and NOT because the two are stored differently
        // — `set_calibration` writes `None` either way, so the earlier comment here claimed a
        // distinction that does not exist. It is explicit because this is a full replacement
        // of the calibration: omitting a field a previous version had set reads as "leave it
        // alone", and on this one field that would be the difference between a camera with no
        // bed and a camera whose bed nobody meant to keep.
        fixed_bed_zone: traced.bed.length >= MIN_POINTS ? traced.bed : null,
      })
      cameras.reload()
      toast(
        traced.bed.length >= MIN_POINTS
          ? `Truck bed saved for ${camera.name}`
          : `Watched part saved for ${camera.name} — no bed traced, so its count is not against a bed`,
        traced.bed.length >= MIN_POINTS ? '✓' : '!',
      )
    } catch (err) {
      // The server's own sentence, verbatim. Its refusals name the measurement and say what
      // to do — a rewrite here would be a second, vaguer wording of the same rule.
      setTracingError(err instanceof Error ? err.message : 'The tracing could not be saved.')
    } finally {
      setSavingTracing(false)
    }
  }

  return (
    <div className="page">
      <div className="crumb">
        <button type="button" onClick={() => navigate('/cameras')}>
          ← All cameras
        </button>
        <span>/</span>
        <span>{camera.name}</span>
      </div>

      <div className="page-head">
        <div>
          <h1 className="page-title">{camera.name}</h1>
          <div className="page-sub">
            {point} ·{' '}
            {camera.counts_sacks
              ? 'this camera counts the sacks here'
              : 'a second view of the same place — it does not count'}
          </div>
        </div>
        <div className="page-actions">
          <select
            className="select select--auto"
            aria-label="Which camera"
            value={camera.id}
            onChange={(e) => navigate(`/cameras/${e.target.value}`)}
          >
            {allCameras.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="split">
        <div className="stack">
          <Card>
            <CardBody>
              <div className="camwrap">
                {connected ? (
                  <>
                    <CameraPicture camera={camera} />
                    <span className="cam-tag">
                      <span className="dot" /> Live
                    </span>
                    <span className="cam-count num">
                      {!camera.counts_sacks
                        ? 'second view'
                        : load
                          ? `${nfmt(loadCount(load))} sacks`
                          : 'waiting for a truck'}
                    </span>
                  </>
                ) : (
                  <NoPicture>No picture from this camera</NoPicture>
                )}
              </div>
              {/* Directly under the picture, and rendered whether or not there is one: the
                  sentence that says WHY there is no picture is the whole point, and a camera
                  that is sending can still be sending too slowly to count (SAC-45) or have
                  been knocked out of position (FS-104). "No picture from this camera" on its
                  own is the SAC-81 sentence again — true, and pointing nowhere. */}
              <div className="stack-notes">
                <CameraBanners camera={camera} />
              </div>
              {connected && (
                <div className="legend" style={{ marginTop: 'var(--s3)' }}>
                  <span>
                    <i className="swatch" style={{ background: 'var(--c2)' }} />
                    Sacks
                  </span>
                  <span style={{ marginLeft: 'auto' }}>
                    A green <b>+1</b> marks each sack as it is counted.
                  </span>
                </div>
              )}
            </CardBody>
          </Card>

          <TodayHere
            pointName={point}
            today={today.data ?? null}
            error={today.error}
            loading={today.loading}
            running={Boolean(load)}
          />
        </div>

        <div className="stack">
          {load ? (
            <Card>
              <CardHead
                title={`Loading now · started ${hhmm(load.started_at)}`}
                right={<CountingPill lastCountAt={load.last_count_at} announce />}
              />
              <CardBody>
                <div className="stat">
                  <span className="stat-label">Sacks on the truck</span>
                  <span className="stat-value num" style={{ fontSize: 44 }}>
                    {nfmt(loadCount(load))}
                  </span>
                  {/* FS-305, and one of the two surfaces `Caveats.tsx` named and did not
                      have. This is the screen somebody watches while the truck is loaded,
                      44px of figure and nothing to say it was short by one. Directly under
                      the number, before the KV rows, because a caveat below a table of
                      details is a caveat read after the figure has been used. */}
                  <CountIntegrity load={load} />
                </div>
                <div style={{ marginTop: 'var(--s4)' }}>
                  <KV
                    rows={[
                      ['Load', loadRef(load.id)],
                      ['Loading point', point],
                      ['Started', <span className="num" key="s">{hhmm(load.started_at)}</span>],
                      [
                        'Running for',
                        <span className="num" key="r">{dur(minutesSince(load.started_at, now))}</span>,
                      ],
                      // This truck's pair. On a cross-checked load the session columns are the
                      // sum of both cameras' events, and this card sits directly above the
                      // per-camera breakdown that would contradict them.
                      // Null where no pair reconciles with the count (a load recorded before
                      // per-camera tallies existed): said, not zeroed.
                      [
                        'Put on',
                        <span className="num" key="p">
                          {putOnTakenOff(load).loaded === null
                            ? '—'
                            : nfmt(putOnTakenOff(load).loaded as number)}
                        </span>,
                      ],
                      [
                        'Taken off',
                        <span className="num" key="o">
                          {putOnTakenOff(load).removed === null
                            ? '—'
                            : nfmt(putOnTakenOff(load).removed as number)}
                        </span>,
                      ],
                      ['Started by', startedBy(load.mode)],
                      // Only when true, and stated as a fact about what was watched rather
                      // than as a warning about the figure above it.
                      ...(load.has_unverified_gap
                        ? ([['Footage', 'some is missing']] as [ReactNode, ReactNode][])
                        : []),
                      ...(load.preexisting_sacks
                        ? ([['On arrival', 'already had sacks on it']] as [ReactNode, ReactNode][])
                        : []),
                    ]}
                  />
                </div>
                {load.consolidated && (
                  <div
                    style={{
                      marginTop: 'var(--s4)',
                      borderTop: '1px solid var(--border)',
                      paddingTop: 'var(--s3)',
                    }}
                  >
                    <span className="stat-label">
                      Counted by {load.per_camera.length} cameras on this truck
                    </span>
                    {[...load.per_camera]
                      .sort((a, b) => b.net_count - a.net_count)
                      .map((row) => (
                        <div
                          key={row.camera_id}
                          style={{
                            display: 'flex',
                            gap: 'var(--s2)',
                            marginTop: 4,
                            fontSize: 'var(--sm)',
                          }}
                        >
                          <span className="sub" style={{ flex: 1 }}>
                            {row.camera_name}
                          </span>
                          <b
                            className="num"
                            style={row.is_highest ? { color: 'var(--success)' } : undefined}
                          >
                            {nfmt(row.net_count)}
                          </b>
                        </div>
                      ))}
                    {/* `consolidated.note` and NOT the reconciled sentence, because this
                        load is RUNNING and a running load has no reconciliation: the figure
                        is written only when `finalized_at` is set, and DEPARTING sets
                        `ended_at` alone. A `load.reconciled` branch here would be
                        unreachable — it was, and reverting it broke no test — and an
                        unreachable branch reads as a case that has been handled. The
                        comparison an operator sees on a running load is the tallies and
                        their gap, which is what this sentence is. */}
                    <p className="sub" style={{ margin: 'var(--s2) 0 0' }}>
                      {load.consolidated.note}
                    </p>
                  </div>
                )}
              </CardBody>
              <CardBody className="topline">
                <Btn variant="primary" size="lg" block onClick={() => actions.openFinish(load)}>
                  ■ Finish this load
                </Btn>
                <p className="sub">
                  Saves the count and closes the load. Nothing after this is added to it.
                </p>
              </CardBody>
            </Card>
          ) : (
            <Card>
              <CardHead title="Start a load" />
              <CardBody>
                <p className="sub">Counting begins the moment you press it.</p>
                <div style={{ marginTop: 'var(--s4)' }}>
                  <Btn
                    variant="primary"
                    size="lg"
                    block
                    disabled={!connected}
                    onClick={() => {
                      const area = allAreas.find((a) => a.id === camera.area_id)
                      if (area) actions.openStart(area, camera)
                    }}
                  >
                    ▶ Start a load and count
                  </Btn>
                </div>
                {!connected ? (
                  <Note>This camera is not connected, so a load cannot be started on it.</Note>
                ) : autoStartPossible ? (
                  <p className="sub">
                    Or leave it — a load starts on its own when a truck pulls in, if that is
                    switched on in Settings.
                  </p>
                ) : (
                  /* SAC-80. The server has always answered this question and no screen had
                     ever asked it, so the promise below was printed to every camera —
                     including the ones it is false about. A camera with a bed marked out is
                     pointed INTO the bed: nothing truck-shaped is in its picture to open a
                     load against, so a mill told loads start by themselves would wait for
                     one that cannot come. Said here rather than in Settings because this is
                     the page somebody is on when they decide not to press the button.

                     "MARKED OUT", not "traced". `_auto_sessions_possible` asks only
                     `len(fixed_bed_zone) >= 3`, so the whole-frame placeholder satisfies it
                     — and on that camera this page ALSO says "bed covers everything". Saying
                     "traced" here would have the one page make two claims about one camera,
                     using the word the pill reserves for the healthy state. */
                  <p className="sub sub--fault">
                    A load cannot start on its own at {point}: every camera here has a bed
                    marked out — a bed covering the whole picture counts as one — so each is
                    treated as pointed into the bed and none of them can see a truck pull in.
                    Loads here have to be started by hand.
                  </p>
                )}
              </CardBody>
            </Card>
          )}

          <Card>
            <CardHead
              title="What this camera watches"
              right={
                <Pill tone={TRACING_PILL[bed].tone}>{TRACING_PILL[bed].words}</Pill>
              }
            />
            <CardBody>
              {/* Said before the picture, not after it. On a camera with no bed this is not
                  a tip — it is what the camera's total is currently about, and the operator
                  has to know that before they start clicking.

                  It does NOT say "counts nothing", which is what it said first and which is
                  false: `CameraPipeline.uses_provisional_region` gives a camera with no bed
                  and a sack-only detector the WHOLE FRAME, so it produces a real total.

                  Nor does it promise one, which the second draft did. On a camera whose
                  detector CAN emit `vehicle`, the region comes from a truck it has to find
                  first — and on footage with no truck in it that is a region on no frames and
                  a count of nothing. Both are true of "no bed traced", so the sentence names
                  what the count is taken against and lets the total be either. */}
              {bed === 'none' && (
                <Note>
                  No bed is stored for this camera, so every total it has produced was
                  measured against something else: the entire frame — meaning a sack that
                  never went onto the truck still added one — or, where its detector can
                  recognise a truck, a rectangle around whichever truck it found, which
                  leaves a load with none in shot at nothing. In neither case was any of it
                  measured against a truck bed. Draw one on the picture here and that changes
                  from the next load on.
                </Note>
              )}
              {/* The three cards below and the tracer's own sentences say DIFFERENT things
                  about the same shape. The tracer, right under the picture, says what is wrong
                  with the shape now and what to redraw. These say what it has COST — that this
                  camera's zeros have gone unexplained on every screen, which is the fault
                  SAC-80 is about and which the tracer, describing only the shape in front of
                  it, has no way to say.

                  They also share no four-word run with it, and that has had to be fixed three
                  times: round 1 both said "100% of the watched part"; round 2 both then said
                  "barely narrows anything down"; round 4 both said "the box counting happens
                  inside covers" AND "truck bed crosses itself". Two lines an inch apart saying
                  the same words is a stutter exactly where an operator is working out what to
                  change — so the wordings here are deliberately not the tracer's, and
                  `TestTheCardAndTheTracerDoNotSayTheSameWords` now fails if they drift back. */}
              {bed === 'watched-unusable' && (
                <Note>
                  Nothing counted on this camera can be checked at all. Its watched area is
                  stored as an outline that runs into itself, or as one enclosing no area — so
                  the region the server really tests a sack against is not the one on screen,
                  and where there is no area nothing can be tested into it at all, which makes
                  a total of zero certain rather than measured. Redraw it under the picture
                  before the bed.
                </Note>
              )}
              {bed === 'meets-itself' && (
                <Note>
                  Nothing on this camera has ever been counted against a bed. Its stored
                  outline runs into itself somewhere, and what the camera counts inside is the
                  rectangle enclosing those corners — not the shape anybody drew. The tracer
                  under the picture says what to redraw.
                </Note>
              )}
              {bed === 'covers-nothing' && (
                <Note>
                  This camera's stored bed encloses nothing, so counting falls back to the
                  rectangle enclosing its corners. On a level line that rectangle has no height
                  at all and nothing has ever been counted. On a sloping one it is perfectly
                  real — as wide as the corners are spread and as tall as they climb — and
                  totals were taken inside it. Neither is a bed. The tracer under the picture
                  says what to change.
                </Note>
              )}
              {bed === 'covers-everything' && (
                <Note>
                  This camera's bed is traced over nearly everything it watches, so a sack
                  almost anywhere in shot falls inside it — and a zero on this camera has never
                  been explained on any screen, which is the whole of this fault. The figure,
                  and what to redraw, are under the picture.
                </Note>
              )}
              <BedTracer
                camera={camera}
                stored={storedTracing}
                busy={savingTracing}
                error={tracingError}
                onSave={(traced) => void saveTracing(traced)}
              />
              {/* Every camera at this loading point, and whether it has a bed. Each camera
                  is calibrated separately — they see the same truck from different angles, so
                  one tracing cannot serve two — and a second camera silently left untraced
                  contributes nothing to the cross-check while looking healthy. */}
              {siblings.length > 1 && (
                <>
                  <p className="sub" style={{ marginTop: 'var(--s4)' }}>
                    Cameras at {point}, and whether each has a bed traced. Each one is traced
                    on its own picture.
                  </p>
                  <KV
                    rows={siblings.map((sibling) => {
                      const state = tracingState(sibling.calibration)
                      const words = SIBLING_WORDS[state]
                      return [
                        sibling.id === camera.id ? `${sibling.name} (this one)` : sibling.name,
                        // The camera being looked at is never a link. A link to the page you
                        // are already on reads as "there is somewhere else to go and fix
                        // this", and there is not — the fix is the picture above it.
                        state === 'traced' || sibling.id === camera.id ? (
                          <span
                            key={sibling.id}
                            className={state === 'traced' ? undefined : 'sub sub--fault'}
                          >
                            {words}
                          </span>
                        ) : (
                          <Link
                            key={sibling.id}
                            to={`/cameras/${sibling.id}`}
                            className="sub sub--fault"
                          >
                            {words}
                          </Link>
                        ),
                      ]
                    })}
                  />
                </>
              )}
            </CardBody>
          </Card>

          <Card>
            <CardHead title="This camera" />
            <CardBody>
              <KV
                rows={[
                  ['Loading point', point],
                  ['Counts sacks here', camera.counts_sacks ? 'Yes' : 'No — extra view only'],
                  [
                    'What it is',
                    // A control, not a label. See `changeKind`: a phone added before the
                    // dialog sent a kind is stored as a CCTV camera and there was no way
                    // back except deleting it.
                    <select
                      className="select"
                      aria-label="What kind of camera"
                      key="kind"
                      disabled={saving}
                      value={camera.kind}
                      onChange={(e) => void changeKind(e.target.value as CameraKind)}
                    >
                      {(Object.keys(KIND_WORDS) as CameraKind[]).map((kind) => (
                        <option key={kind} value={kind}>
                          {KIND_WORDS[kind]}
                        </option>
                      ))}
                    </select>,
                  ],
                  [
                    'Address',
                    <span className="sub" style={{ fontWeight: 400 }} key="a">
                      {camera.stream_url}
                    </span>,
                  ],
                ]}
              />
              <div
                style={{ display: 'flex', gap: 'var(--s2)', marginTop: 'var(--s4)', flexWrap: 'wrap' }}
              >
                {/* A toggle, not a radio. Two cameras counting the same truck is the
                    cross-check the mill actually wants; forcing one to win would throw away
                    the second opinion. */}
                <Btn
                  size="sm"
                  disabled={saving}
                  onClick={() => {
                    if (camera.counts_sacks && counters.length <= 1) {
                      toast(
                        'This is the only camera counting here — another one has to count first',
                        '!',
                      )
                      return
                    }
                    setSaving(true)
                    setWriteError(null)
                    api
                      .updateCamera(camera.id, { counts_sacks: !camera.counts_sacks })
                      .then(() => {
                        cameras.reload()
                        toast(
                          camera.counts_sacks
                            ? `${camera.name} no longer counts — it is a second view only`
                            : `${camera.name} now counts the sacks at ${point}`,
                        )
                      })
                      .catch((exc: unknown) => {
                        // Both, and neither on its own is enough. The toast says what did
                        // NOT happen — the operator pressed a button and has to know the
                        // setting did not move — and the note keeps the server's own reason
                        // on screen after the toast has gone.
                        setWriteError(exc instanceof Error ? exc.message : String(exc))
                        toast(
                          camera.counts_sacks
                            ? `${camera.name} is still counting — that could not be changed`
                            : `${camera.name} still does not count — that could not be changed`,
                          '!',
                        )
                      })
                      .finally(() => setSaving(false))
                  }}
                >
                  {camera.counts_sacks
                    ? 'Stop counting on this camera'
                    : 'Count sacks on this camera'}
                </Btn>
                {/* Not in the prototype, and here because a camera that cannot be reached
                    has to be able to say WHICH addresses were tried — "cannot reach the
                    camera" with no detail is what wasted hours on this installation before. */}
                <Btn
                  size="sm"
                  disabled={saving}
                  onClick={() => {
                    setProbe(null)
                    api
                      .testCamera(camera.id)
                      .then(setProbe)
                      .catch((exc: unknown) =>
                        setProbe({
                          ok: false,
                          detail: exc instanceof Error ? exc.message : String(exc),
                        }),
                      )
                  }}
                >
                  Check this camera now
                </Btn>
                <Btn size="sm" variant="ghost" onClick={() => setRemoving(true)}>
                  Remove camera
                </Btn>
              </div>
              {writeError && <Note>{writeError}</Note>}
              {probe && (
                <Note>
                  {probe.ok ? 'The camera answered. ' : 'The camera did not answer. '}
                  {probe.detail}
                  {probe.width && probe.height ? ` (${probe.width}×${probe.height})` : ''}
                </Note>
              )}
            </CardBody>
          </Card>

          <RecentHere
            areaId={camera.area_id}
            pointName={point}
            onOpen={(loadId) => navigate(`/loads/${loadId}`)}
          />
        </div>
      </div>

      {removing && (
        <RemoveCameraDialog
          camera={camera}
          busy={saving}
          error={removeError}
          onClose={() => {
            setRemoving(false)
            setRemoveError(null)
          }}
          onRemove={() => {
            setSaving(true)
            setRemoveError(null)
            api
              .deleteCamera(camera.id)
              .then(() => {
                toast(`${camera.name} removed`)
                navigate('/cameras')
              })
              .catch((exc: unknown) =>
                setRemoveError(exc instanceof Error ? exc.message : String(exc)),
              )
              .finally(() => setSaving(false))
          }}
        />
      )}

      <LoadActionDialogs actions={actions} pointNameOf={(areaKey) => pointName(allAreas, areaKey)} />
    </div>
  )
}

/** The last few loads at this point — the question anybody at a camera asks next. */
function RecentHere({
  areaId,
  pointName: point,
  onOpen,
}: {
  areaId: number
  pointName: string
  onOpen: (id: number) => void
}) {
  const { resyncKey } = useLive()
  const loads = useFetch(
    () => api.sessions({ type: 'LIVE', status: 'COMPLETED', area_id: areaId, per_page: 4 }),
    [areaId, resyncKey],
  )
  const rows = loads.data?.items ?? []
  if (rows.length === 0) return null
  return (
    <Card>
      <CardHead title={`Last loads at ${point}`} />
      <CardBody>
        {rows.map((load) => {
          const minutes = loadMinutes(load)
          return (
            <div
              className="row row--tight"
              key={load.id}
              style={{ cursor: 'pointer' }}
              onClick={() => onOpen(load.id)}
            >
              <div className="row-grow">
                <b>
                  {/* The row stays clickable for a mouse; this is what a keyboard reaches. */}
                  <Link className="linklike" to={`/loads/${load.id}`} onClick={(e) => e.stopPropagation()}>
                    {dayLabel(dayIndex(load.started_at))} {hhmm(load.started_at)}
                  </Link>
                </b>
                <div className="sub">
                  {loadRef(load.id)} · {minutes === null ? 'time not recorded' : dur(minutes)}
                </div>
              </div>
              <b className="num">{nfmt(loadCount(load))}</b>
            </div>
          )
        })}
      </CardBody>
    </Card>
  )
}
