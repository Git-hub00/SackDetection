/**
 * The front page: what the mill loaded today, and what it is loading right now.
 *
 * Order matters here and it is the order somebody standing in the office asks in. A load
 * being counted comes first, as a picture, because that is the question with a clock on it.
 * Then today's four figures, then the week, then which points are busy, then the last few
 * loads.
 *
 * **When nothing is being counted there is no live section at all** — not an empty card,
 * not a placeholder. An empty state where a picture should be is a thing to scroll past.
 *
 * FS-602's banner strip sits above all of it, because a condition that is true right now
 * changes how to read every figure below it. It is above the running loads and not beside
 * them for a reason: a camera that is offline affects a load whether or not that load has a
 * card on this screen, and a storage alert is about the site rather than any truck.
 */

import { useCallback, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { AlertBanners } from '../components/AlertBanners'
import { BarChart } from '../components/BarChart'
import { LiveLoadCard } from '../components/LiveLoadCard'
import { CountingPill } from '../components/CountingPill'
import { LoadTable } from '../components/LoadTable'
import { LoadActionDialogs, finishedWords, useLoadActions } from '../components/LoadActions'
import { Btn, Card, CardBody, CardHead, EmptyBecause, Pill, Stat } from '../components/ui'
import { useToast } from '../components/Toast'
import { isoDayShort, figure, hhmm, loadCount, nfmt, plural } from '../format'
import { useActiveAlerts } from '../hooks/useAlerts'
import { useCameras } from '../hooks/useCameras'
import { useFetch, useInterval } from '../hooks/useFetch'
import { REFETCH_THROTTLE_MS, useRunningLoads } from '../hooks/useLoads'
import { useLive, useLiveMessages } from '../ws/LiveContext'
import { cannotStartHere, countingCams, liveCam, pointName, runningAt } from '../yard'
import { isConnected } from '../components/CameraPicture'

/** How often the day's figures are re-read when nothing is being counted. */
const DAY_POLL_MS = 60_000

export function Dashboard() {
  const { resyncKey } = useLive()
  const navigate = useNavigate()
  const toast = useToast()

  const today = useFetch(() => api.dashboardToday(), [resyncKey])
  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useCameras()
  const recent = useFetch(
    () => api.sessions({ type: 'LIVE', status: 'COMPLETED', per_page: 5 }),
    [resyncKey],
  )
  const running = useRunningLoads()
  const active = useActiveAlerts()

  // The day total includes the load being counted, so it has to move with it. A figure
  // frozen at the value it had when the page was drawn sits inches from a live count that
  // has moved past it — two answers to one question, and no way to tell which is stale.
  const throttle = useRef(0)
  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t !== 'count' && message.t !== 'session') return
        const now = Date.now()
        if (now - throttle.current < REFETCH_THROTTLE_MS) return
        throttle.current = now
        today.reload()
      },
      [today.reload],
    ),
  )
  useInterval(() => {
    today.reload()
    recent.reload()
  }, DAY_POLL_MS)

  const actions = useLoadActions({
    onStarted: (_load, camera) => navigate(`/cameras/${camera.id}`),
    onFinished: (load) => {
      toast(finishedWords(load, pointName(areas.data ?? [], load.area_id)))
      running.reload()
      recent.reload()
      today.reload()
      navigate(`/loads/${load.id}`)
    },
  })

  const allAreas = areas.data ?? []
  const allCameras = cameras.data ?? []
  const day = today.data

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Dashboard</h1>
          <div className="page-sub">
            {new Date().toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long' })}
          </div>
        </div>
        <div className="page-actions">
          <Btn onClick={() => navigate('/cameras')}>Cameras</Btn>
        </div>
      </div>

      {/* Above the figures, not under them. `error` is passed rather than swallowed: an
          empty strip is a claim that nothing is wrong, and that claim must not be made on
          the strength of a request that failed. */}
      <AlertBanners alerts={active.data ?? []} error={active.error} />

      {running.loads.map((load) => (
        <LiveLoadCard
          key={load.id}
          load={load}
          pointName={pointName(allAreas, load.area_id)}
          camera={load.area_id === null ? undefined : liveCam(allCameras, load.area_id)}
          camerasCounting={load.area_id === null ? 0 : countingCams(allCameras, load.area_id).length}
          onOpenCamera={() => {
            const camera = load.area_id === null ? undefined : liveCam(allCameras, load.area_id)
            if (camera) navigate(`/cameras/${camera.id}`)
          }}
          onFinish={() => actions.openFinish(load)}
        />
      ))}

      {day === null ? (
        <Card>
          <CardBody>
            <p className="sub" style={{ margin: 0 }}>
              {today.error
                ? `Today's figures could not be read: ${today.error}`
                : "Reading today's figures…"}
            </p>
          </CardBody>
        </Card>
      ) : (
        <div className="grid g4">
          <Card>
            <CardBody>
              <Stat
                label="Sacks loaded today"
                value={figure(day.sacks_today, 'not counted yet')}
                note={plural(day.loads_finished + day.loads_running, 'load')}
              />
            </CardBody>
          </Card>
          <Card>
            <CardBody>
              <Stat
                label="Trucks loaded"
                value={figure(day.loads_finished, 'none yet')}
                note={day.loads_running ? `${day.loads_running} still going` : 'all finished'}
              />
            </CardBody>
          </Card>
          <Card>
            <CardBody>
              <Stat
                label="People seen"
                value={figure(day.people_today, 'not counted')}
                note="each person once"
              />
            </CardBody>
          </Card>
          <Card>
            <CardBody>
              {/* No loads today means there is no busiest point. Saying "—, 0 loads" would
                  be stating a fact the mill has not produced. */}
              <Stat
                label="Busiest point"
                value={day.busiest_area ? day.busiest_area.name : 'No loads yet'}
                note={
                  day.busiest_area
                    ? `${plural(day.busiest_area.loads, 'load')} today`
                    : 'nothing counted today'
                }
              />
            </CardBody>
          </Card>
        </div>
      )}

      <div className="split">
        <Card>
          <CardHead title="Last 7 days" />
          <CardBody>
            {day === null ? (
              <p className="sub" style={{ margin: 0 }}>
                The week cannot be shown until today's figures have been read.
              </p>
            ) : (
              <>
                <BarChart
                  height={104}
                  bars={day.week.map((entry, i) => ({
                    value: entry.sacks,
                    label: i === day.week.length - 1 ? 'Today' : isoDayShort(entry.day),
                    highlight: i === day.week.length - 1,
                  }))}
                />
                <div
                  className="legend"
                  style={{ marginTop: 'var(--s3)', justifyContent: 'space-between' }}
                >
                  <span>6 days ago</span>
                  <span>
                    Today · <b className="num">{nfmt(day.sacks_today)}</b>
                  </span>
                </div>
                <div
                  style={{ marginTop: 'var(--s4)', display: 'flex', gap: 'var(--s6)', flexWrap: 'wrap' }}
                >
                  <Stat
                    label="Average a day this week"
                    size="lg"
                    value={nfmt(
                      Math.round(day.week.reduce((total, entry) => total + entry.sacks, 0) / 7),
                    )}
                  />
                  <Stat
                    label="Best day"
                    size="lg"
                    value={nfmt(Math.max(...day.week.map((entry) => entry.sacks), 0))}
                  />
                </div>
              </>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHead title="Loading points right now" />
          <CardBody>
            {allAreas.length === 0 ? (
              // Never "you have no loading points" on a failed or in-flight read: that is a
              // statement about the mill, and it invites an operator to recreate what is
              // already there.
              <EmptyBecause
                error={areas.error}
                known={areas.data !== null}
                subject="The loading points"
                empty="No loading points yet. Add one in Settings to attach a camera."
              />
            ) : (
              allAreas.map((area) => {
                const load = runningAt(running.loads, area.id)
                const camera = liveCam(allCameras, area.id)
                const startable = countingCams(allCameras, area.id).find(isConnected)
                // Why a load cannot be started here, in the words that say what to do about
                // it. `cannotStartHere` distinguishes three situations this row used to
                // render as one greyed button and "camera not connected" — see its docstring.
                const blocked = cannotStartHere(allCameras, area.id)
                return (
                  <div className="row" key={area.id}>
                    <div className="row-grow">
                      <b>{area.name}</b>
                      <div className="sub">
                        {load
                          ? `started ${hhmm(load.started_at)} · ${nfmt(loadCount(load))} sacks so far`
                          : (blocked ?? 'waiting for a truck')}
                      </div>
                    </div>
                    {load ? (
                      <CountingPill lastCountAt={load.last_count_at} />
                    ) : camera ? (
                      <Pill tone="idle" dot>
                        Idle
                      </Pill>
                    ) : (
                      <Pill tone="off" dot>
                        Offline
                      </Pill>
                    )}
                    <Btn
                      size="sm"
                      disabled={load ? !camera : !startable}
                      // A disabled button with no explanation is a dead end. The sentence is
                      // already on the row above, and it is on the button too so a hover
                      // over the thing that will not work answers the question there.
                      title={load ? undefined : (blocked ?? undefined)}
                      onClick={() => {
                        if (load && camera) navigate(`/cameras/${camera.id}`)
                        else if (!load && startable) actions.openStart(area, startable)
                      }}
                    >
                      {load ? 'Open' : 'Start a load'}
                    </Btn>
                  </div>
                )
              })
            )}
          </CardBody>
        </Card>
      </div>

      <Card>
        <CardHead
          title="Recent loads"
          right={
            <Btn size="sm" onClick={() => navigate('/loads')}>
              See all loads
            </Btn>
          }
        />
        <LoadTable
          rows={recent.data?.items ?? []}
          areas={allAreas}
          onOpen={(id) => navigate(`/loads/${id}`)}
          error={recent.error}
          known={recent.data !== null}
          empty="No loads have finished yet."
        />
      </Card>

      <LoadActionDialogs actions={actions} pointNameOf={(id) => pointName(allAreas, id)} />
    </div>
  )
}
