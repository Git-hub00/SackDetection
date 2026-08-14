/**
 * Multi-camera grid — UX §4.2, FS-704.
 *
 * A wall of tiles is the screen most likely to be left open on a spare monitor all
 * day, which makes it the screen where a silently dead feed does the most damage.
 * Two things guard against that: `CameraTile` labels a frozen frame with the time
 * it froze, and this page refetches camera health on every socket reconnect and on
 * a slow timer, so a tile cannot keep claiming OK after the API stopped saying so.
 */

import { useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { useFetch, useInterval } from '../hooks/useFetch'
import { useLive, useLiveMessages } from '../ws/LiveContext'
import { CameraTile } from '../components/CameraTile'
import { Empty, ErrorNote, Panel, StaleBadge } from '../components/common'

export function Grid() {
  const navigate = useNavigate()
  const { state, resyncKey } = useLive()
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const health = useFetch(() => api.health(), [resyncKey])

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'camera') {
          cameras.reload()
          health.reload()
        }
      },
      [cameras.reload, health.reload],
    ),
  )

  // A camera that stops publishing may not generate a status message at all, so
  // health is also re-read on a timer. Belt and braces on purpose.
  useInterval(() => {
    cameras.reload()
    health.reload()
  }, 15_000)

  const list = cameras.data ?? []
  const healthById = new Map((health.data?.cameras ?? []).map((camera) => [camera.id, camera]))

  return (
    <div className="space-y-3">
      <ErrorNote error={cameras.error} />
      {/* `health` carries the per-camera banners — including "No worker is processing
          this camera — nothing is being counted". Discarding its error made every one
          of those disappear with no trace, which is the same tile a healthy camera
          renders. A banner that can vanish on a failed request is not a warning. */}
      <ErrorNote error={health.error} />
      <Panel
        title={`All cameras (${list.length})`}
        actions={<StaleBadge state={state} />}
      >
        {list.length === 0 ? (
          <Empty>No cameras configured. Add one in Settings.</Empty>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {list.map((camera) => {
              const live = healthById.get(camera.id)
              return (
                <div key={camera.id} className="space-y-1">
                  <CameraTile
                    id={camera.id}
                    name={camera.name}
                    status={live?.status ?? camera.status}
                    belowFloor={live?.below_floor ?? camera.below_floor}
                    onFocus={() => navigate(`/live?camera=${camera.id}`)}
                    compact
                  />
                  <div className="flex flex-wrap gap-x-3 text-[11px] text-slate-500">
                    <span>{live?.fps != null ? `${live.fps.toFixed(1)} fps` : 'fps —'}</span>
                    <span>{live?.lag_ms != null ? `${live.lag_ms} ms lag` : 'lag —'}</span>
                    {camera.is_primary && <span className="text-info">primary</span>}
                  </div>
                  {(live?.banners ?? []).map((banner) => (
                    <p key={banner} className="text-[11px] text-warn">
                      {banner}
                    </p>
                  ))}
                </div>
              )
            })}
          </div>
        )}
      </Panel>
    </div>
  )
}
