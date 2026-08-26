/**
 * The three boxes that change a count: start a load, finish one, correct one.
 *
 * Each says what it is about to do to a stored figure before it does it. Starting and
 * finishing are the two moments where a number begins and stops being written, and a
 * correction is the only way one is ever changed after the fact — so none of them happen
 * on a single click without the load being named back to the operator.
 */

import { useState, type ReactNode } from 'react'
import type { SessionDetail, SessionSummary } from '../api/client'
import {
  countedByCameras,
  countRule,
  dur,
  hhmm,
  loadCount,
  loadRef,
  minutesSince,
  nfmt,
} from '../format'
import { CountIntegrity } from './Caveats'
import { Btn, KV, Modal, Note } from './ui'

export function StartLoadDialog({
  pointName,
  cameraName,
  busy,
  error,
  onClose,
  onStart,
}: {
  pointName: string
  cameraName: string
  busy: boolean
  error: string | null
  onClose: () => void
  onStart: () => void
}) {
  return (
    <Modal
      title="Start a load"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Cancel</Btn>
          <Btn variant="primary" disabled={busy} onClick={onStart}>
            {busy ? 'Starting…' : 'Start counting'}
          </Btn>
        </>
      }
    >
      <Note>
        Loading point: <b>{pointName}</b> · counting camera: <b>{cameraName}</b>
        <br />
        The load will be filed under this loading point and the time it starts.
      </Note>
      {error && <Note>{error}</Note>}
    </Modal>
  )
}

export function FinishLoadDialog({
  load,
  pointName,
  busy,
  error,
  onClose,
  onFinish,
}: {
  load: SessionDetail
  pointName: string
  busy: boolean
  error: string | null
  onClose: () => void
  onFinish: () => void
}) {
  return (
    <Modal
      title="Finish this load"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Keep counting</Btn>
          <Btn variant="primary" disabled={busy} onClick={onFinish}>
            {busy ? 'Saving…' : 'Finish and save'}
          </Btn>
        </>
      }
    >
      <div className="stat">
        <span className="stat-label">
          {pointName} · started {hhmm(load.started_at)}
        </span>
        <span className="stat-value num">{nfmt(loadCount(load))}</span>
        <span className="stat-note">sacks · running {dur(minutesSince(load.started_at))}</span>
        {/* The last moment before the number becomes the load's record. Asking "save the
            count?" over a total known to be short, with nothing saying so, is the worst
            placement of this silence in the product: everywhere else the operator can still
            go and look, and here they are being asked to commit. */}
        <CountIntegrity load={load} />
      </div>
      <p style={{ margin: 'var(--s3) 0 0' }}>Finish this load and save the count?</p>
      {error && <Note>{error}</Note>}
    </Modal>
  )
}

/** The five reasons a count gets changed, in the order they actually happen. */
export const CORRECTION_REASONS = [
  'A sack was missed at the start',
  'One sack was counted twice',
  'Sacks were loaded while the camera was blocked',
  'Checked against the gate register',
  'Other — see the note',
]

/**
 * Correcting a count.
 *
 * The counted number is never overwritten — it is kept beside the new one on every screen
 * and in the downloaded sheet. A silent edit would make the count unfalsifiable: nobody
 * downstream could tell a corrected 597 from a counted 597, and the first person to notice
 * a discrepancy would have nothing to check.
 */
export function CorrectCountDialog({
  load,
  pointName,
  busy,
  error,
  onClose,
  onSave,
  onNoChange,
}: {
  load: SessionSummary
  pointName: string
  busy: boolean
  error: string | null
  onClose: () => void
  onSave: (corrected: number, reason: string) => void
  onNoChange: () => void
}) {
  // What the cameras counted, which on a cross-checked load is the higher camera's tally and
  // NOT the session net — the operator is about to type a number over this one, and offering
  // them the sum of two cameras' events would invite a correction to a figure no camera saw.
  const counted = countedByCameras(load)
  const [value, setValue] = useState(String(load.corrected_net ?? counted))
  const [reason, setReason] = useState(CORRECTION_REASONS[0])
  const [note, setNote] = useState('')
  const consolidated = (load as SessionDetail).consolidated ?? null
  const reconciled = (load as SessionDetail).reconciled ?? null
  // The rule, not a guess from whichever field is populated — see `countRule`.
  const rule = countRule(load)

  const submit = () => {
    const to = Number(value)
    if (!Number.isInteger(to) || to < 0) return
    // Nothing to record. Writing a "correction" that changes nothing would put a corrected
    // badge on a load that was right all along. A correction that already exists is left
    // alone rather than deleted: a correction is a record, not an edit, and there is no
    // route that unsays one.
    if (to === counted && load.corrected_net === null) {
      onNoChange()
      return
    }
    onSave(to, note.trim() ? `${reason} — ${note.trim()}` : reason)
  }

  return (
    <Modal
      title="Correct this count"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Cancel</Btn>
          <Btn variant="primary" disabled={busy} onClick={submit}>
            {busy ? 'Saving…' : 'Save the correction'}
          </Btn>
        </>
      }
    >
      <KV
        rows={[
          ['Load', `${loadRef(load.id)} · ${pointName} · ${hhmm(load.started_at)}`],
          [
            'What was counted',
            <span key="counted">
              <span className="num strong-num">{nfmt(counted)}</span>
              {/* Where more than one camera counted, say WHICH RULE produced the figure the
                  operator is about to type over — an operator checking it against a slip has
                  to know what number they are looking at.

                  Asked of `countRule`, not inferred from `consolidated`. This line used to
                  say "the higher of two cameras that agree" unconditionally, and once the
                  load's figure became the reconciled one it was describing a count neither
                  camera reported — 6 printed as "the higher" of two cameras that both said
                  5, on the one screen where a disputed count gets changed. */}
              {rule === 'reconciled' && reconciled && (
                <div className="sub">
                  {nfmt(reconciled.corroborated + reconciled.single_camera)} sacks matched
                  across {reconciled.camera_count} cameras, counted once each
                </div>
              )}
              {rule === 'cameras' && consolidated && (
                <div className="sub">
                  the higher of {consolidated.agree ? 'two cameras that agree' : `${nfmt(consolidated.count)} and ${nfmt(consolidated.count - consolidated.gap)}`}
                </div>
              )}
            </span>,
          ],
          ...(load.corrected_net !== null
            ? ([
                [
                  'Corrected to now',
                  <span className="num" key="now">
                    {nfmt(load.corrected_net)}
                  </span>,
                ],
              ] as [ReactNode, ReactNode][])
            : []),
        ]}
      />
      <div className="field" style={{ marginTop: 'var(--s4)' }}>
        <label className="field-label" htmlFor="cNum">
          The right number of sacks
        </label>
        <input
          className="input num"
          id="cNum"
          type="number"
          min="0"
          max="99999"
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
      </div>
      <div className="field" style={{ marginTop: 'var(--s3)' }}>
        <label className="field-label" htmlFor="cWhy">
          Why it is being changed
        </label>
        <select className="select" id="cWhy" value={reason} onChange={(e) => setReason(e.target.value)}>
          {CORRECTION_REASONS.map((r) => (
            <option key={r}>{r}</option>
          ))}
        </select>
      </div>
      <div className="field" style={{ marginTop: 'var(--s3)' }}>
        <label className="field-label" htmlFor="cNote">
          A note (optional)
        </label>
        <input
          className="input"
          id="cNote"
          placeholder="e.g. counted by hand with the driver"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      </div>
      <p className="sub" style={{ marginTop: 'var(--s3)' }}>
        The counted number stays on the load beside the corrected one, with your name against
        the change.
      </p>
      {error && <Note>{error}</Note>}
    </Modal>
  )
}
