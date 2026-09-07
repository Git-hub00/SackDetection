/**
 * Every camera, as a grid of boxes. Each one opens.
 *
 * This is the screen somebody uses on the day the mill is set up and then rarely again, so
 * it says what to do — click a camera, choose what to count, start a load — rather than
 * assuming the reader already knows.
 */

import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { CameraTile } from '../components/CameraTile'
import {
  AddCameraDialog,
  type CameraDraft,
} from '../components/SetupDialogs'
import { useToast } from '../components/Toast'
import { Btn, Card, CardBody, EmptyBecause } from '../components/ui'
import { useCameras } from '../hooks/useCameras'
import { useFetch } from '../hooks/useFetch'
import { useRunningLoads } from '../hooks/useLoads'
import { useLive } from '../ws/LiveContext'
import { camerasAt, pointName, runningAt } from '../yard'

export function Cameras() {
  const { resyncKey } = useLive()
  const navigate = useNavigate()
  const toast = useToast()
  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useCameras()
  const running = useRunningLoads()
  const [adding, setAdding] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const allAreas = areas.data ?? []
  const allCameras = cameras.data ?? []

  const create = async (draft: CameraDraft) => {
    if (draft.area_id === null) return
    setBusy(true)
    setError(null)
    // The first camera at a point counts by default; a second one does not until somebody
    // says so. Two cameras counting is a deliberate cross-check, not an accident of
    // installation order. Read once, so both routes below decide it the same way.
    const first = camerasAt(allCameras, draft.area_id).length === 0
    try {
      const created = await api.createCamera({
        name: draft.name.trim() || 'New camera',
        area_id: draft.area_id,
        stream_url: draft.address.trim(),
        // SAC-65/SAC-68. Sent explicitly. Omitting it made the server apply its `RTSP`
        // default to every camera, which silently put an IP Webcam phone through the
        // single-fixed-URL probe and refused it.
        kind: draft.kind,
        // The first camera at a point counts by default; a second one does not until
        // somebody says so. Two cameras counting is a deliberate cross-check, not an
        // accident of installation order.
        is_primary: first,
        counts_sacks: first,
      })
      setAdding(false)
      toast(`${created.name} added`)
      cameras.reload()
      navigate(`/cameras/${created.id}`)
    } catch (exc: unknown) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Cameras</h1>
        </div>
        <div className="page-actions">
          <Btn variant="primary" onClick={() => setAdding(true)}>
            + Add a camera
          </Btn>
        </div>
      </div>

      {allCameras.length === 0 ? (
        <Card>
          <CardBody>
            <EmptyBecause
              error={cameras.error}
              known={cameras.data !== null}
              subject="The cameras"
              empty="No cameras yet. Add one and it will appear here."
            />
          </CardBody>
        </Card>
      ) : (
        <div className="grid g2">
          {allCameras.map((camera) => (
            <CameraTile
              key={camera.id}
              camera={camera}
              pointName={pointName(allAreas, camera.area_id)}
              load={runningAt(running.loads, camera.area_id)}
              onOpen={() => navigate(`/cameras/${camera.id}`)}
            />
          ))}
        </div>
      )}

      {adding && (
        <AddCameraDialog
          areas={allAreas}
          busy={busy}
          error={error}
          onClose={() => {
            setAdding(false)
            setError(null)
          }}
          onCreate={(draft) => void create(draft)}
          onCreatePoint={async (name, note) => {
            const created = await api.createArea(name, note)
            toast(`${created.name} added`)
            areas.reload()
            return created
          }}
        />
      )}
    </div>
  )
}
