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

import type { Camera, CameraKind, SessionSummary } from './api/client'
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

/**
 * Why a load cannot be started at this loading point — or `null` when one can be.
 *
 * Three different situations, and the previous screen gave them one sentence and a greyed
 * button: *"camera not connected"*. Add a camera in Settings, tick Sacks on the camera you
 * have, and go and look at a camera that is down are three different jobs for three
 * different people, and a mill cannot pick between them from one sentence — which is the
 * SAC-81 defect in miniature (`docs/failure-messages.md` §2a).
 *
 * Ordered from the emptiest state outwards, so the answer is always the FIRST thing that
 * has to be true: a point with no cameras at all is told to add one rather than told that
 * the camera it does not have is offline.
 *
 * The words are the reason and the fix in one sentence, because a reason with no fix is
 * where this product keeps losing days.
 */
export const cannotStartHere = (cameras: Camera[], areaId: number): string | null => {
  if (camerasAt(cameras, areaId).length === 0)
    return 'No camera is attached to this loading point yet. Add one in Settings.'
  if (countingCams(cameras, areaId).length === 0)
    return 'No camera here is set to count sacks. Open a camera and press “Count sacks on this camera”.'
  if (!countingCams(cameras, areaId).some(isConnected))
    return 'The camera that counts here is not sending. Open it and press “Check this camera now” to see why.'
  return null
}

/** Statuses that mean a load is open and still counting. */
export const OPEN_STATUSES = ['ACTIVE', 'DEPARTING'] as const

export const isOpen = (load: SessionSummary): boolean =>
  load.status === 'ACTIVE' || load.status === 'DEPARTING'

export const runningAt = <T extends SessionSummary>(loads: T[], areaId: number): T | undefined =>
  loads.find((load) => load.area_id === areaId)

/**
 * What each kind of camera is called on screen, and how many addresses it costs to probe.
 *
 * SAC-65/SAC-68 gave the API two camera kinds. `RTSP` is one address that works or does
 * not; `IPWEBCAM` is a phone whose working endpoint is DISCOVERED by trying the IP Webcam
 * app's candidates in turn. Which kind a camera is therefore decides both the words the
 * screen uses and how long adding it can take, so both live here rather than being
 * decided per screen.
 *
 * The candidate counts mirror `candidate_urls` in `backend/app/vision/sources.py`: one for
 * RTSP, and three for a phone (`/video`, `/videofeed`, then the RTSP endpoint). A count
 * that drifts from that list only makes the wait on screen wrong, never the request.
 */
/**
 * Keyed by `CameraKind` and not by `string`, so a kind added to the API and not to this
 * table is a compile error rather than a dropdown quietly one option short. It moved here
 * from `CameraDetail` typed `Record<string, string>`, which is what let the dialog offer
 * fewer kinds than the server accepts without anything failing.
 *
 * The same strings live in `KIND_WORDS` in `backend/app/vision/sources.py`, because a
 * refusal that says "change the kind of camera to X" has to name the option the operator is
 * looking at. `backend/tests/test_camera_sources.py` fails if the two stop matching.
 */
export const KIND_WORDS: Record<CameraKind, string> = {
  RTSP: 'CCTV camera over RTSP',
  IPWEBCAM: 'Phone running the IP Webcam app',
}

export const KIND_CANDIDATES: Record<CameraKind, number> = {
  RTSP: 1,
  IPWEBCAM: 3,
}
