/**
 * Adding a camera, adding a loading point, removing a camera.
 *
 * The camera form can detour through the loading-point form and come back with everything
 * still typed. A form that loses what was typed is a form people stop trusting with more
 * than one field — and "this camera is at a point I have not created yet" is the ordinary
 * case on the day a mill sets this up, not an edge case.
 */

import { useState } from 'react'
import type { Area, Camera, CameraKind, RelayTarget } from '../api/client'
import { useNow } from '../hooks/useNow'
import { KIND_CANDIDATES, KIND_WORDS } from '../yard'
import { Btn, Field, Modal, Note } from './ui'

export interface CameraDraft {
  name: string
  area_id: number | null
  address: string
  /**
   * SAC-65/SAC-68. Which kind of source this is, and therefore what the server does with
   * `address`: take it as typed, or try the IP Webcam app's endpoints and keep the one
   * that answers.
   *
   * This dialog used to send no kind at all, so every camera took the server's `RTSP`
   * default — and a phone typed the way the help text below asks for it
   * (`192.168.1.42:8080`) was refused with "that address has no host in it to dial",
   * because a bare host:port is not an RTSP URL. The backend had supported phones since
   * SAC-68; the only thing missing was a way to say so from here, so the whole IPWEBCAM
   * path was unreachable from the browser while the screen advertised it.
   */
  kind: CameraKind
  /**
   * SAC-82. WHICH WAY THE VIDEO TRAVELS, which is a different question from what the
   * source is (`kind`) and had no answer on this screen at all.
   *
   * `PULL` is what this form has always done: store an address and let a worker open it.
   * That needs a route from the server to the camera, and for the deployment this product
   * was built for there is not one — the stack is in Azure and the camera is on the mill's
   * cable, so `192.168.x.x` names a host on the operator's network and nothing from here.
   * Measured against the owner's own camera: eight seconds, then a failure about the video
   * of a camera that was serving a perfect picture.
   *
   * `RELAY` is the route that does work and has been running on the pilot VM the whole
   * time. It was reachable only by writing a row into the database by hand, which is what
   * the pilot's own camera is. A first-class choice here is the whole ticket.
   */
  transport: CameraTransport
}

export type CameraTransport = 'PULL' | 'RELAY'

/**
 * The choice in the operator's words, not ours.
 *
 * Neither option names a protocol, a container or a port. The question a person setting up
 * a mill can actually answer is whether this server can reach the camera, and the ticket
 * asks for it in those words: *"this camera cannot be reached from the internet; send its
 * video to the server instead"*.
 */
export const TRANSPORT_WORDS: Record<CameraTransport, string> = {
  PULL: 'This server opens the camera (it has an address reachable from here)',
  RELAY: 'This camera cannot be reached from the internet — send its video to the server',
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
 * How many addresses one camera costs lives in `KIND_CANDIDATES` in `yard.ts`, per kind,
 * beside that kind's own wording — an `RTSP` camera has one address to try and an IP Webcam
 * phone has three, so the chosen kind decides the wait this screen states.
 *
 * There is deliberately no `RTSP_CANDIDATES` constant here any more. While the dialog sent
 * no kind there was only ever one answer and a single number was honest; now that the kind
 * is a field, a per-screen copy of the RTSP figure is exactly how a phone would come to be
 * shown a third of the wait it really spends.
 */

/**
 * The address the form starts with, per kind — an example, not a default that works.
 *
 * Two shapes because the two kinds genuinely differ: RTSP needs the whole URL, a phone
 * needs only host and port. Showing the RTSP example while `IPWEBCAM` is chosen would be
 * showing the operator the one thing that kind refuses.
 */
export const EXAMPLE_ADDRESS: Record<CameraKind, string> = {
  RTSP: 'rtsp://192.168.1.70/stream1',
  IPWEBCAM: '192.168.1.42:8080',
}

/**
 * What to type in the address field, one sentence per kind, each quoting its own example.
 *
 * A table rather than a ternary in the markup, and each sentence built around
 * `EXAMPLE_ADDRESS[kind]` rather than repeating the address as prose, so the example and the
 * advice cannot come apart: swapping these two sentences swaps the examples with them and a
 * test sees it. The bug this dialog exists to fix was one kind being described by the other
 * kind's wording, so that swap is the mutation worth being immune to.
 *
 * **RTSP is deliberately wider than "a CCTV camera".** `backend/app/vision/sources.py` calls
 * this kind "an ordinary CCTV camera, **or the ingest server a phone pushes to**", and it is
 * the server's own advice for the pilot's most likely failure: the counting stack is in
 * Azure, the camera is on the mill's cable, and no address on that cable is reachable from
 * here however correct it is — so the stream gets pushed to an ingest server and THAT URL is
 * what goes in this field (`ops/first-camera.md §0b`). A help sentence that says only "the
 * CCTV camera" tells the operator meeting that failure that this field is not for them.
 */
export const KIND_HELP: Record<CameraKind, string> = {
  RTSP:
    `The RTSP address in full — e.g. ${EXAMPLE_ADDRESS.RTSP}. Either the CCTV camera ` +
    'itself, or the ingest server the stream is pushed to when this server cannot reach ' +
    'the camera directly.',
  IPWEBCAM:
    `The phone's address and port, as the IP Webcam app shows them at the bottom of its ` +
    `screen — e.g. ${EXAMPLE_ADDRESS.IPWEBCAM}. The addresses that app uses are tried in ` +
    'turn and the one that answers is kept.',
}

/** The worst case the operator waits: one probe per candidate, both stages of each. */
export function probeBudgetS(candidates: number): number {
  return candidates * (PROBE_DECODE_TIMEOUT_S + PROBE_CONNECT_TIMEOUT_S)
}

/**
 * The wait, and the phases that make it up — **derived from the count, never typed out.**
 *
 * The sentence this replaces said, for a phone: *"up to about 33s: 8s to read a picture out
 * of it, then 3s more to work out why if none came"*. Two things wrong with it, and the
 * second is the one that matters:
 *
 * 1. **8 + 3 ≠ 33.** The total moved with the kind and the breakdown did not, so the
 *    numbers on screen did not add up — which is how an operator decides the screen is
 *    guessing and stops reading it.
 * 2. **Those phases are the RTSP flow.** For a phone the classify pass never runs at all:
 *    `resolve_source` inspects each candidate BEFORE decoding it (an IP Webcam endpoint that
 *    answered 401 must not be handed to a decoder), so a phone's wait is *per address* —
 *    answer, then give up a picture — three times over. Describing it as one decode followed
 *    by one why-did-it-fail check was a description of a different code path.
 *
 * So the shape of the sentence follows the candidate count, and every number in it comes out
 * of the same two constants the total does. A test parses the seconds back out and checks
 * they reconcile with `probeBudgetS`, because a breakdown that does not add up to the total
 * is the defect and only arithmetic catches it.
 */
export function probeWords(candidates: number): string {
  const budget = probeBudgetS(candidates)
  if (candidates === 1) {
    // One address, and the second phase happens only after the first has failed — the
    // decode, then the dial that works out why nothing came back (`connect_only`).
    return (
      `up to about ${budget}s: ${PROBE_DECODE_TIMEOUT_S}s to read a picture out of it, ` +
      `then ${PROBE_CONNECT_TIMEOUT_S}s more to work out why if none came`
    )
  }
  return (
    `up to about ${budget}s: ${candidates} addresses are tried one after another, and each ` +
    `can take ${PROBE_CONNECT_TIMEOUT_S}s to answer and ${PROBE_DECODE_TIMEOUT_S}s more ` +
    `to give up a picture`
  )
}

/**
 * The seconds ticking by while the server probes, and the worst case they are counting up
 * to.
 *
 * A live figure rather than a spinner, because the question this answers is "has it
 * stopped?" and only a number that moves answers it. The worst case is stated beside it so
 * a wait that is merely long is not read as a wait that is over.
 */
function WhileProbing({ address, kind }: { address: string; kind: CameraKind }) {
  // Captured on mount. The component mounts when the request starts and unmounts when it
  // finishes, so this is the moment the operator pressed the button.
  const [startedAt] = useState(() => Date.now())
  const elapsed = Math.max(0, Math.floor((useNow(1000) - startedAt) / 1000))
  return (
    <Note>
      Trying {/* As typed, and already on screen in the field above — this is the same
                 value two lines up, not a second place it is published. */}
      <b>{address.trim() || 'that address'}</b> — {elapsed}s so far. Opening this camera takes{' '}
      {probeWords(KIND_CANDIDATES[kind])}. It has not stopped.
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
    address: EXAMPLE_ADDRESS.RTSP,
    // CCTV is what nearly every camera at a mill is, and it is what the prefilled address
    // above is an example of, so it stays the default.
    kind: 'RTSP',
    // PULL stays the default: it is what every existing camera is, and changing the
    // default would change what pressing Add does for an installation where pulling works.
    transport: 'PULL',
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
            disabled={draft.area_id === null || busy}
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
          value={draft.area_id ?? '__none'}
          onChange={(e) => {
            if (e.target.value === '__add') setAddingPoint(true)
            else if (e.target.value !== '__none') setDraft({ ...draft, area_id: Number(e.target.value) })
          }}
        >
          {/* On a mill with no loading points yet, area_id is null and this disabled
              placeholder is what the box shows. Without it the select's value would be
              "__add" and the add option would be the one already selected — and a native
              <select> fires no change event when the option already showing is picked again,
              so the single control that adds the FIRST point would do nothing when clicked.
              The placeholder keeps "＋ Add a loading point…" a real change from what is shown,
              which is the click that has to work on the day a mill sets this up. */}
          {draft.area_id === null && (
            <option value="__none" disabled>
              Choose a loading point…
            </option>
          )}
          <option value="__add">＋ Add a loading point…</option>
          {areas.length > 0 && <option disabled>──────────</option>}
          {areas.map((area) => (
            <option key={area.id} value={area.id}>
              {area.name}
            </option>
          ))}
        </select>
      </Field>
      <Field label="How the video gets here" htmlFor="cTransport" className="mt3">
        <select
          className="select"
          id="cTransport"
          value={draft.transport}
          onChange={(e) =>
            setDraft({ ...draft, transport: e.target.value as CameraTransport })
          }
        >
          {(Object.keys(TRANSPORT_WORDS) as CameraTransport[]).map((transport) => (
            <option key={transport} value={transport}>
              {TRANSPORT_WORDS[transport]}
            </option>
          ))}
        </select>
      </Field>
      {draft.transport === 'RELAY' ? (
        /* No address field, deliberately. The operator has no address that works from
           here — that is what they just said — and asking for one is how the pilot's
           camera came to be a row written by hand. The address is generated on Add and
           shown with the target to publish to. */
        <p className="sub mt3">
          There is nothing to type. Press <b>Add camera</b> and you will be given the
          address to send this camera's video to, and where to read the password from.
        </p>
      ) : (
      <>
      <Field label="What kind of camera" htmlFor="cKind" className="mt3">
        <select
          className="select"
          id="cKind"
          value={draft.kind}
          onChange={(e) => {
            const kind = e.target.value as CameraKind
            setDraft((was) => ({
              ...was,
              kind,
              // Swap the example only while the address is still an untouched example of
              // the OTHER kind. A phone's address typed into an RTSP form and then
              // corrected here must survive the correction — that round trip is the whole
              // reason this field exists.
              address: was.address === EXAMPLE_ADDRESS[was.kind] ? EXAMPLE_ADDRESS[kind] : was.address,
            }))
          }}
        >
          {(Object.keys(KIND_CANDIDATES) as CameraKind[]).map((kind) => (
            <option key={kind} value={kind}>
              {KIND_WORDS[kind]}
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
          difference is explained — not in a setting the operator has to understand first.
          Which sentence applies is decided by the field above rather than left for the
          operator to work out, because the two are not interchangeable: a bare host:port
          is not an RTSP URL, and typing one under the wrong kind is refused. */}
      <p className="sub">{KIND_HELP[draft.kind]}</p>
      </>
      )}
      {/* Mounted only while the request is out, so its clock starts when the button was
          pressed and stops existing when the answer arrives. A relayed camera is not
          probed at all — nothing has published to it yet by definition — so there is no
          wait to describe and this must not claim one. */}
      {busy && draft.transport === 'PULL' && (
        <WhileProbing address={draft.address} kind={draft.kind} />
      )}
      {error && <Note>{error}</Note>}
    </Modal>
  )
}

/**
 * SAC-82. Where to send a relayed camera's video, shown once the camera exists.
 *
 * The ticket's second criterion, and the word "generates" in it is the point: the operator
 * is given a path and an address, not told to invent one. Nothing here names `mediamtx`, a
 * container or a compose service — those are how it is implemented, and an operator who has
 * to learn them has been handed the same undocumented internals the pilot was.
 *
 * **The password is not here and cannot be.** What is shown is the NAME of the `.env` key
 * that holds it. This screen has no login in front of it (R-06) and a secret on it is a
 * secret in every screenshot of it, which is the rule SAC-96 established for the camera
 * address and which applies to a publish credential for the same reason.
 */
export function PublishTargetDialog({
  cameraName,
  target,
  onClose,
}: {
  cameraName: string
  target: RelayTarget
  onClose: () => void
}) {
  return (
    <Modal
      title={`Send ${cameraName}'s video here`}
      onClose={onClose}
      footer={<Btn variant="primary" onClick={onClose}>Done</Btn>}
    >
      <Field label="Publish this camera to" htmlFor="rTarget">
        <input className="input" id="rTarget" readOnly value={target.publish_url} />
      </Field>
      <p className="sub">
        Set the camera (or the relay script on a machine that can see it) to publish to that
        address. Nothing is counted until something does — until then this camera shows{' '}
        <b>waiting for the camera to start</b> rather than offline.
      </p>
      <p className="sub mt3">
        The username and password for it are <b>{target.publish_user_setting}</b> and{' '}
        <b>{target.publish_pass_setting}</b> in this installation's <b>.env</b> file. They
        are not shown here on purpose.
      </p>
      {!target.ready && (
        /* A path the ingest server has not been told about is refused as unconfigured, and
           the only symptom is at the camera end. Saying so here is the difference between
           a setup that works and one that fails with nothing explaining it. */
        <Note>
          One step first: {target.config_command}. Until that is done this address is
          refused, and the camera will report a publishing failure with no other clue.
        </Note>
      )}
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
      {error && <Note>{error}</Note>}
    </Modal>
  )
}
