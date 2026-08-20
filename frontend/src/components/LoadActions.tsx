/**
 * Starting and finishing a load, from wherever the operator happens to be.
 *
 * The dashboard, a camera's own screen and the Loads screen all offer both, and all three
 * must do exactly the same thing to the same rows — including refusing the same way. So the
 * request, the wording and the errors live here once, and the screens supply only where to
 * go afterwards.
 *
 * A failure is shown IN the box that caused it and the box stays open. Closing on an error
 * and dropping a toast would leave the operator looking at a screen that has not changed,
 * with no idea whether the load started.
 */

import { useCallback, useState } from 'react'
import { api, type Area, type Camera, type SessionDetail } from '../api/client'
import type { CategoryKey } from '../categories'
import { loadCount, loadName, nfmt } from '../format'
import { useToast } from './Toast'
import { FinishLoadDialog, StartLoadDialog } from './LoadDialogs'

interface StartTarget {
  area: Area
  camera: Camera
}

export interface LoadActions {
  startTarget: StartTarget | null
  finishTarget: SessionDetail | null
  openStart: (area: Area, camera: Camera) => void
  openFinish: (load: SessionDetail) => void
  close: () => void
  busy: boolean
  error: string | null
  start: (categories: CategoryKey[]) => Promise<void>
  finish: () => Promise<void>
}

export function useLoadActions({
  onStarted,
  onFinished,
}: {
  onStarted?: (load: SessionDetail, camera: Camera) => void
  onFinished?: (load: SessionDetail) => void
}): LoadActions {
  const [startTarget, setStartTarget] = useState<StartTarget | null>(null)
  const [finishTarget, setFinishTarget] = useState<SessionDetail | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const toast = useToast()

  const close = useCallback(() => {
    setStartTarget(null)
    setFinishTarget(null)
    setError(null)
  }, [])

  const openStart = useCallback((area: Area, camera: Camera) => {
    setError(null)
    setStartTarget({ area, camera })
  }, [])

  const openFinish = useCallback((load: SessionDetail) => {
    setError(null)
    setFinishTarget(load)
  }, [])

  const start = useCallback(
    async (categories: CategoryKey[]) => {
      if (!startTarget) return
      setBusy(true)
      setError(null)
      try {
        const load = await api.startLoadAt(startTarget.area.id, categories)
        toast(`Counting started at ${startTarget.area.name}`)
        const camera = startTarget.camera
        setStartTarget(null)
        onStarted?.(load, camera)
      } catch (exc: unknown) {
        setError(exc instanceof Error ? exc.message : String(exc))
      } finally {
        setBusy(false)
      }
    },
    [startTarget, toast, onStarted],
  )

  const finish = useCallback(async () => {
    if (!finishTarget) return
    setBusy(true)
    setError(null)
    try {
      await api.finishLoad(finishTarget.id)
      // Read the load back rather than trusting what the write echoed. Two reasons, and the
      // second is why the response is discarded rather than used as a fallback:
      //
      // 1. A finished load's count is the resolved one — a correction, else the highest
      //    per-camera tally — and that is decided on a READ, from rows this write does not
      //    return.
      // 2. The `/end` response's own `final_count` has been observed as 0 on a load that
      //    counted. Rendering that would put a zero on the screen of a truck that was just
      //    filled, which is the worst number this product could show.
      const saved = await api.session(finishTarget.id)
      setFinishTarget(null)
      onFinished?.(saved)
    } catch (exc: unknown) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }, [finishTarget, onFinished])

  return { startTarget, finishTarget, openStart, openFinish, close, busy, error, start, finish }
}

/** Whichever of the two boxes is open. Rendered by every screen that offers the actions. */
export function LoadActionDialogs({
  actions,
  pointNameOf,
}: {
  actions: LoadActions
  pointNameOf: (areaId: number | null) => string
}) {
  return (
    <>
      {actions.startTarget && (
        <StartLoadDialog
          pointName={actions.startTarget.area.name}
          cameraName={actions.startTarget.camera.name}
          cameraCategories={actions.startTarget.camera.detect_categories}
          busy={actions.busy}
          error={actions.error}
          onClose={actions.close}
          onStart={(categories) => void actions.start(categories)}
        />
      )}
      {actions.finishTarget && (
        <FinishLoadDialog
          load={actions.finishTarget}
          pointName={pointNameOf(actions.finishTarget.area_id)}
          busy={actions.busy}
          error={actions.error}
          onClose={actions.close}
          onFinish={() => void actions.finish()}
        />
      )}
    </>
  )
}

/** The sentence a finished load gets. One place, because the toast and the screen that
 *  follows it have to agree about the figure. */
export const finishedWords = (load: SessionDetail, pointName: string): string =>
  `${loadName(pointName, load.started_at)} finished — ${nfmt(loadCount(load))} sacks saved`
