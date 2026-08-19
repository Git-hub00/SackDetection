/**
 * Settings: the loading points, and how the mill wants this to behave.
 *
 * Packed into two columns so a short card never leaves a tall empty gap beside it.
 *
 * "What each camera counts" is the same setting as the ticks on a camera's own screen, seen
 * whole. It is here because "is anything switched off somewhere I have forgotten about" is
 * not a question anybody can answer four screens at a time — and editing here edits the
 * camera, so there is still only one stored value.
 *
 * "Where the count is cross-checked" answers the question the two-camera count raises:
 * where am I getting a second opinion, and where am I trusting one camera on its own. It
 * cannot be read off the camera list, which is sorted by camera rather than by place.
 */

import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, ApiError, type Area } from '../api/client'
import { AddPointDialog } from '../components/SetupDialogs'
import { useToast } from '../components/Toast'
import { Btn, Card, CardBody, CardHead, EmptyBecause, Note, Pill, Toggle } from '../components/ui'
import { CATEGORIES, watching } from '../categories'
import { plural } from '../format'
import { useFetch } from '../hooks/useFetch'
import { useSite } from '../site/SiteProvider'
import { useLive } from '../ws/LiveContext'
import { camerasAt, countingCams, pointName } from '../yard'

/** The choices offered for how long a load's video is kept. Counts are kept for good. */
const KEEP_DAYS = [7, 14, 30, 60, 90]

export function Settings() {
  const { resyncKey } = useLive()
  const navigate = useNavigate()
  const toast = useToast()
  const { site, error: siteError, save } = useSite()
  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const [adding, setAdding] = useState(false)
  const [busy, setBusy] = useState(false)
  /**
   * A refusal, in two parts: what became of the thing, and the server's own sentence about
   * why. They are separate because the second is quoted rather than composed — the API's
   * refusals name what is in the way ("still has 1 camera on it (Dock cam)"), and that is the
   * whole value of the refusal. Folding it into a sentence of our own would paraphrase the
   * only part the operator can act on.
   */
  const [failure, setFailure] = useState<{ said: string; detail: string } | null>(null)

  const allAreas = areas.data ?? []
  const allCameras = cameras.data ?? []

  /**
   * Write one setting and say what happened.
   *
   * `failed` is the sentence for when it does not work, given by the caller rather than
   * built from a verb here: "Main gate could not be saved" is the wrong sentence for a
   * removal, and a message that does not match what was attempted reads as a different
   * fault than the one that happened.
   */
  const write = async (failed: string, run: () => Promise<unknown>, said: string) => {
    setBusy(true)
    setFailure(null)
    try {
      await run()
      toast(said)
    } catch (exc: unknown) {
      setFailure({ said: failed, detail: exc instanceof Error ? exc.message : String(exc) })
      toast(failed, '!')
    } finally {
      setBusy(false)
    }
  }

  /**
   * Removing a loading point, which the server may refuse.
   *
   * It has its own handler rather than going through `write` because it has three outcomes,
   * not two. A 409 means something still points at the point — a camera, or the loads
   * recorded against it — and deleting either would trade a blocked button for silent history
   * loss, so the point stays and the server's sentence is shown as sent. A 404 means it is
   * already gone, which is not a failure: re-reading the list is the honest response to being
   * told the thing you wanted removed is not there.
   */
  const removePoint = async (point: Area) => {
    setBusy(true)
    setFailure(null)
    try {
      await api.deleteArea(point.id)
      toast(`${point.name} removed`)
      areas.reload()
    } catch (exc: unknown) {
      if (exc instanceof ApiError && exc.status === 404) {
        toast(`${point.name} was already removed`)
        areas.reload()
        return
      }
      setFailure({
        said: `${point.name} was kept`,
        detail: exc instanceof Error ? exc.message : String(exc),
      })
      toast(`${point.name} could not be removed`, '!')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Settings</h1>
          <div className="page-sub">Loading points, and how the mill wants this to behave</div>
        </div>
      </div>

      {failure && (
        <Note>
          <b>{failure.said}</b>
          <br />
          {failure.detail}
        </Note>
      )}

      <div className="packed">
        <Card>
          <CardHead
            title="Loading points"
            right={
              <Btn size="sm" onClick={() => setAdding(true)}>
                + Add
              </Btn>
            }
          />
          <CardBody>
            {allAreas.length === 0 ? (
              <EmptyBecause
                error={areas.error}
                known={areas.data !== null}
                subject="The loading points"
                empty="No loading points yet. Add one to attach a camera."
              />
            ) : (
              allAreas.map((area) => {
                const at = camerasAt(allCameras, area.id)
                return (
                  <div className="row" key={area.id}>
                    <div className="row-grow">
                      <b>{area.name}</b>
                      {area.note && <div className="sub">{area.note}</div>}
                      <div className="sub">
                        {at.length ? at.map((camera) => camera.name).join(', ') : 'no camera yet'}
                      </div>
                    </div>
                    <Pill tone="off">{plural(at.length, 'camera')}</Pill>
                    <Btn
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void removePoint(area)}
                    >
                      Remove
                    </Btn>
                  </div>
                )
              })
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHead title="How loads start" />
          <CardBody>
            {site === null ? (
              <p className="sub" style={{ margin: 0 }}>
                {siteError ? `This setting could not be read: ${siteError}` : 'Reading…'}
              </p>
            ) : (
              <Toggle
                checked={site.auto_start_loads}
                onChange={(next) =>
                  void write(
                    'How loads start could not be saved',
                    () => save({ auto_start_loads: next }),
                    next ? 'Loads will start on their own' : 'You will start each load by hand',
                  )
                }
              >
                <b>Start a load on its own</b>
                <div className="sub">
                  When a truck pulls in, counting begins without anybody pressing anything. You
                  can always start one by hand from a camera.
                </div>
              </Toggle>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHead title="What each camera counts" />
          <CardBody>
            {allCameras.length === 0 ? (
              <EmptyBecause
                error={cameras.error}
                known={cameras.data !== null}
                subject="The cameras"
                empty="No cameras yet."
              />
            ) : (
              allCameras.map((camera) => {
                const chosen = watching(camera.detect_categories)
                return (
                  <div key={camera.id} style={{ padding: '9px 0' }} className="ruled">
                    <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--s3)' }}>
                      <div style={{ flex: 1 }}>
                        <b>{camera.name}</b>
                        <div className="sub">
                          {pointName(allAreas, camera.area_id)}
                          {camera.counts_sacks ? ' · counts the sacks here' : ' · second view'}
                        </div>
                      </div>
                      <Btn size="sm" variant="ghost" onClick={() => navigate(`/cameras/${camera.id}`)}>
                        Open
                      </Btn>
                    </div>
                    <div
                      style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}
                    >
                      {CATEGORIES.map((category) => {
                        const on = chosen.includes(category.key)
                        return (
                          <button
                            type="button"
                            key={category.key}
                            className={`pill ${on ? 'pill--live' : 'pill--off'}`}
                            style={{
                              cursor: 'pointer',
                              border: `1px solid ${on ? 'var(--success)' : 'var(--border)'}`,
                            }}
                            title={
                              on
                                ? `Counted — click to stop counting ${category.label.toLowerCase()} here`
                                : `Not counted — click to start counting ${category.label.toLowerCase()} here`
                            }
                            disabled={busy}
                            onClick={() =>
                              void write(
                                `${category.label} could not be changed on ${camera.name}`,
                                async () => {
                                  await api.updateCamera(camera.id, {
                                    detect_categories: on
                                      ? chosen.filter((k) => k !== category.key)
                                      : [...chosen, category.key],
                                  })
                                  cameras.reload()
                                },
                                `${category.label} ${on ? 'will not be counted' : 'will be counted'} on ${camera.name}`,
                              )
                            }
                          >
                            {category.label}
                          </button>
                        )
                      })}
                      {chosen.length === 0 && (
                        <span className="sub">
                          nothing ticked — no load can start on this camera
                        </span>
                      )}
                    </div>
                  </div>
                )
              })
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHead title="How long to keep recordings" />
          <CardBody>
            {site === null ? (
              <p className="sub" style={{ margin: 0 }}>
                {siteError ? `This setting could not be read: ${siteError}` : 'Reading…'}
              </p>
            ) : (
              <div className="field">
                <label className="field-label" htmlFor="kd">
                  Keep each load&apos;s video for
                </label>
                <select
                  className="select"
                  id="kd"
                  value={site.clip_retention_days}
                  onChange={(e) =>
                    void write(
                      'How long recordings are kept could not be saved',
                      () => save({ clip_retention_days: Number(e.target.value) }),
                      `Recordings kept for ${e.target.value} days`,
                    )
                  }
                >
                  {/* A stored value the mill set through some other route still has to be
                      selectable, or opening this screen would silently offer to change it. */}
                  {[...new Set([...KEEP_DAYS, site.clip_retention_days])]
                    .sort((a, b) => a - b)
                    .map((days) => (
                      <option key={days} value={days}>
                        {days} days
                      </option>
                    ))}
                </select>
              </div>
            )}
            <p className="sub">Counts are kept for good — this is only about the video.</p>
          </CardBody>
        </Card>

        <Card>
          <CardHead title="Where the count is cross-checked" />
          <CardBody>
            {allAreas.length === 0 ? (
              <EmptyBecause
                error={areas.error}
                known={areas.data !== null}
                subject="The loading points"
                empty="No loading points yet."
              />
            ) : (
              allAreas.map((area) => {
                const counters = countingCams(allCameras, area.id)
                const state =
                  counters.length >= 2
                    ? (['live', plural(counters.length, 'camera')] as const)
                    : counters.length === 1
                      ? (['idle', 'one camera'] as const)
                      : (['off', 'nothing counting'] as const)
                return (
                  <div className="row" key={area.id}>
                    <div className="row-grow">
                      <b>{area.name}</b>
                      <div className="sub">
                        {counters.length
                          ? counters.map((camera) => camera.name).join(' · ')
                          : 'no camera here is counting sacks'}
                      </div>
                      <div className="sub">
                        {counters.length >= 2
                          ? 'Both count the same truck; the higher figure is the load, the gap is shown.'
                          : counters.length === 1
                            ? 'A missed sack here would go unnoticed. A second camera would catch it.'
                            : 'A load started here would count nothing.'}
                      </div>
                    </div>
                    <Pill tone={state[0]}>{state[1]}</Pill>
                  </div>
                )
              })
            )}
          </CardBody>
        </Card>
      </div>

      {adding && (
        <AddPointDialog
          busy={busy}
          error={failure ? `${failure.said}: ${failure.detail}` : null}
          onClose={() => setAdding(false)}
          onCreate={(name, note) =>
            void write(
              `${name || 'The loading point'} could not be added`,
              async () => {
                const created = await api.createArea(name, note)
                areas.reload()
                setAdding(false)
                return created
              },
              `${name} added`,
            )
          }
        />
      )}
    </div>
  )
}
