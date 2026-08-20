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
import { Btn, Field, Modal, Note } from './ui'
import { NOTHING_TICKED, WhatToCount } from './WhatToCount'

export interface CameraDraft {
  name: string
  area_id: number | null
  address: string
  categories: CategoryKey[]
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
