/**
 * Adding a camera, adding a loading point, removing a camera.
 *
 * The camera form can detour through the loading-point form and come back with everything
 * still typed. A form that loses what was typed is a form people stop trusting with more
 * than one field — and "this camera is at a point I have not created yet" is the ordinary
 * case on the day a mill sets this up, not an edge case.
 */

import { useState } from 'react'
import type { Area, Camera } from '../api/client'
import { watching, type CategoryKey } from '../categories'
import { useNow } from '../hooks/useNow'
import { Btn, Field, Modal, Note } from './ui'
import { NOTHING_TICKED, WhatToCount } from './WhatToCount'

export interface CameraDraft {
  name: string
  area_id: number | null
  address: string
  categories: CategoryKey[]
}

/**
 * SAC-81. What adding a camera costs before it can answer, so the screen can say so.
 *
 * Adding a camera is not a save, it is a probe: the server opens the stream and reads a
 * frame out of it, and when that fails it dials the address once more to work out why.
 * Measured on the deployed code, that took 13.4 s — and `Adding…` for thirteen seconds
 * with nothing moving is indistinguishable from a hang. The mill owner read it as one and
 * gave up: *"it just say adding and didnt add and didnt show any warning message"*.
 *
 * These two numbers are `DECODE_TIMEOUT_S` and `CONNECT_TIMEOUT_S` in
 * `backend/app/vision/sources.py`, and `backend/tests/test_camera_sources.py` fails if the
 * two files stop agreeing. That is the realistic drift: nobody changes a probe timeout by
 * editing a React component, they change it on the server, and this would go on promising
 * a wait that nobody waits.
 */
export const PROBE_DECODE_TIMEOUT_S = 8
export const PROBE_CONNECT_TIMEOUT_S = 3
/**
 * How many addresses one camera costs. This dialog sends no `kind`, so the server takes
 * its `RTSP` default and there is exactly one address to try. An IP Webcam phone has three
 * and would wait three times as long — which is why the bound is a function of the count
 * rather than a single hard-coded number.
 */
export const RTSP_CANDIDATES = 1

/** The worst case the operator waits: one probe per candidate, both stages of each. */
export function probeBudgetS(candidates: number): number {
  return candidates * (PROBE_DECODE_TIMEOUT_S + PROBE_CONNECT_TIMEOUT_S)
}

/**
 * The seconds ticking by while the server probes, and the worst case they are counting up
 * to.
 *
 * A live figure rather than a spinner, because the question this answers is "has it
 * stopped?" and only a number that moves answers it. The worst case is stated beside it so
 * a wait that is merely long is not read as a wait that is over.
 */
function WhileProbing({ address }: { address: string }) {
  // Captured on mount. The component mounts when the request starts and unmounts when it
  // finishes, so this is the moment the operator pressed the button.
  const [startedAt] = useState(() => Date.now())
  const elapsed = Math.max(0, Math.floor((useNow(1000) - startedAt) / 1000))
  return (
    <Note>
      Trying {/* As typed, and already on screen in the field above — this is the same
                 value two lines up, not a second place it is published. */}
      <b>{address.trim() || 'that address'}</b> — {elapsed}s so far. Opening a camera takes
      up to about {probeBudgetS(RTSP_CANDIDATES)}s: {PROBE_DECODE_TIMEOUT_S}s to read a
      picture out of it, then {PROBE_CONNECT_TIMEOUT_S}s more to work out why if none came.
      It has not stopped.
    </Note>
  )
}

export function AddCameraDialog({
  areas,
  busy,
  error,
  onClose,
  onCreate,
  onCreatePoint,
}: {
  areas: Area[]
  busy: boolean
  error: string | null
  onClose: () => void
  onCreate: (draft: CameraDraft) => void
  /** Creates the point and returns it, so the half-filled form can select it. */
  onCreatePoint: (name: string, note: string) => Promise<Area>
}) {
  const [draft, setDraft] = useState<CameraDraft>({
    name: '',
    area_id: areas[0]?.id ?? null,
    address: 'rtsp://192.168.1.70/stream1',
    categories: watching(null),
  })
  const [addingPoint, setAddingPoint] = useState(false)

  if (addingPoint)
    return (
      <AddPointDialog
        busy={busy}
        error={error}
        onClose={() => setAddingPoint(false)}
        onCreate={async (name, note) => {
          const created = await onCreatePoint(name, note)
          // Back to the camera form with everything still typed and the new point chosen.
          setDraft((was) => ({ ...was, area_id: created.id }))
          setAddingPoint(false)
        }}
      />
    )

  return (
    <Modal
      title="Add a camera"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Cancel</Btn>
          <Btn
            variant="primary"
            disabled={draft.categories.length === 0 || draft.area_id === null || busy}
            onClick={() => onCreate(draft)}
          >
            {busy ? 'Adding…' : 'Add camera'}
          </Btn>
        </>
      }
    >
      <Field label="Give it a name" htmlFor="cName">
        <input
          className="input"
          id="cName"
          placeholder="e.g. Godown 3 dock"
          value={draft.name}
          onChange={(e) => setDraft({ ...draft, name: e.target.value })}
        />
      </Field>
      <Field label="Which loading point" htmlFor="cPoint" className="mt3">
        <select
          className="select"
          id="cPoint"
          value={draft.area_id ?? '__add'}
          onChange={(e) => {
            if (e.target.value === '__add') setAddingPoint(true)
            else setDraft({ ...draft, area_id: Number(e.target.value) })
          }}
        >
          <option value="__add">＋ Add a loading point…</option>
          {areas.length > 0 && <option disabled>──────────</option>}
          {areas.map((area) => (
            <option key={area.id} value={area.id}>
              {area.name}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Camera address" htmlFor="cAddr" className="mt3">
        <input
          className="input"
          id="cAddr"
          value={draft.address}
          onChange={(e) => setDraft({ ...draft, address: e.target.value })}
        />
      </Field>
      {/* The one place the two kinds of camera differ is this field, so this is where the
          difference is explained — not in a setting the operator has to understand first. */}
      <p className="sub">
        An RTSP address from a CCTV camera, or a phone's address and port for the IP Webcam
        app. The addresses that app uses are tried in turn and the one that answers is kept.
      </p>
      <div style={{ marginTop: 'var(--s3)' }}>
        <span className="field-label">What should it count?</span>
        <div style={{ marginTop: 'var(--s2)' }}>
          <WhatToCount
            chosen={draft.categories}
            onToggle={(key, next) =>
              setDraft((was) => ({
                ...was,
                categories: next ? [...was.categories, key] : was.categories.filter((k) => k !== key),
              }))
            }
          />
        </div>
      </div>
      {draft.categories.length === 0 && <Note>{NOTHING_TICKED}</Note>}
      {/* Mounted only while the request is out, so its clock starts when the button was
          pressed and stops existing when the answer arrives. */}
      {busy && <WhileProbing address={draft.address} />}
      {error && <Note>{error}</Note>}
    </Modal>
  )
}

export function AddPointDialog({
  busy,
  error,
  onClose,
  onCreate,
}: {
  busy: boolean
  error: string | null
  onClose: () => void
  onCreate: (name: string, note: string) => void
}) {
  const [name, setName] = useState('')
  const [note, setNote] = useState('')

  return (
    <Modal
      title="Add a loading point"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Cancel</Btn>
          <Btn variant="primary" disabled={busy} onClick={() => onCreate(name.trim() || 'New point', note.trim())}>
            {busy ? 'Adding…' : 'Add loading point'}
          </Btn>
        </>
      }
    >
      <Field label="Name it the way the yard calls it" htmlFor="pName">
        <input
          className="input"
          id="pName"
          autoFocus
          placeholder="e.g. Godown 3 dock"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </Field>
      <Field label="A short note (optional)" htmlFor="pNote" className="mt3">
        <input
          className="input"
          id="pNote"
          placeholder="e.g. next to the boiler"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      </Field>
      {error && <Note>{error}</Note>}
    </Modal>
  )
}

export function RemoveCameraDialog({
  camera,
  busy,
  error,
  onClose,
  onRemove,
}: {
  camera: Camera
  busy: boolean
  error: string | null
  onClose: () => void
  onRemove: () => void
}) {
  return (
    <Modal
      title="Remove camera"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Keep it</Btn>
          <Btn variant="primary" disabled={busy} onClick={onRemove}>
            {busy ? 'Removing…' : 'Remove'}
          </Btn>
        </>
      }
    >
      <p style={{ margin: 0 }}>
        Remove <b>{camera.name}</b>?
      </p>
      <p className="sub" style={{ margin: 'var(--s2) 0 0' }}>
        Loads it has already counted are kept. Only the camera goes.
      </p>
      {error && <Note>{error}</Note>}
    </Modal>
  )
}
