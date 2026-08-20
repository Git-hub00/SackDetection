/**
 * The mill, in the words the screens use.
 *
 * The database and the API say `area` and `session`; the yard says **loading point** and
 * **load**. This module is where the two vocabularies meet, once, so no screen has to
 * decide for itself — and so a rename in the schema cannot leak onto a screen.
 *
 * A loading point can have more than one camera counting the same truck, and that is
 * deliberate: it is the cross-check. So "the cameras counting here" is a list, never a
 * single camera, and the functions below return lists where the answer is a list.
 */

import type { Camera, SessionSummary } from './api/client'
import { isConnected } from './components/CameraPicture'

export const pointName = (areas: { id: number; name: string }[], id: number | null): string =>
  areas.find((area) => area.id === id)?.name ?? '—'

export const camerasAt = (cameras: Camera[], areaId: number): Camera[] =>
  cameras.filter((camera) => camera.area_id === areaId)

/**
 * The cameras that contribute a sack count at this loading point.
 *
 * Both conditions matter: the camera is marked as counting sacks here AND sacks are among
 * the things it is watching. A camera flagged to count with the Sacks tick removed counts
 * nothing, and showing it as a counting camera would explain a load of zero as a mystery.
 */
export const countingCams = (cameras: Camera[], areaId: number): Camera[] =>
  camerasAt(cameras, areaId).filter(
    (camera) =>
      camera.counts_sacks &&
      (camera.detect_categories === null || camera.detect_categories.includes('sack')),
  )

/** Whose picture stands for this loading point: a counting camera, else any camera. */
export const mainCam = (cameras: Camera[], areaId: number): Camera | undefined =>
  countingCams(cameras, areaId)[0] ??
  camerasAt(cameras, areaId).find((camera) => camera.is_primary) ??
  camerasAt(cameras, areaId)[0]

/** A camera that could be watched right now. */
export const liveCam = (cameras: Camera[], areaId: number): Camera | undefined => {
  const at = camerasAt(cameras, areaId)
  return at.find((camera) => isConnected(camera) && camera.counts_sacks) ?? at.find(isConnected)
}

/** Statuses that mean a load is open and still counting. */
export const OPEN_STATUSES = ['ACTIVE', 'DEPARTING'] as const

export const isOpen = (load: SessionSummary): boolean =>
  load.status === 'ACTIVE' || load.status === 'DEPARTING'

export const runningAt = <T extends SessionSummary>(loads: T[], areaId: number): T | undefined =>
  loads.find((load) => load.area_id === areaId)
