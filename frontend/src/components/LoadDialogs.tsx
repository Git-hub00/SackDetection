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
import { watching, type CategoryKey } from '../categories'
import { countedByCameras, dur, hhmm, loadCount, loadRef, minutesSince, nfmt } from '../format'
import { CountIntegrity } from './Caveats'
import { Btn, KV, Modal, Note } from './ui'
import { NOTHING_TICKED, WhatToCount } from './WhatToCount'

export function StartLoadDialog({
  pointName,
  cameraName,
  /** What the camera is set to count. The load starts from that and can differ for this
   *  load only. */
  cameraCategories,
  busy,
  error,
  onClose,
  onStart,
}: {
  pointName: string
  cameraName: string
  cameraCategories: string[] | null
  busy: boolean
  error: string | null
  onClose: () => void
  onStart: (categories: CategoryKey[]) => void
}) {
  const [chosen, setChosen] = useState<CategoryKey[]>(() => watching(cameraCategories))

  return (
    <Modal
      title="Start a load"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Cancel</Btn>
          <Btn variant="primary" disabled={chosen.length === 0 || busy} onClick={() => onStart(chosen)}>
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
      <div style={{ marginTop: 'var(--s3)' }}>
        <span className="field-label">What to count for this load</span>
        <div style={{ marginTop: 'var(--s2)' }}>
          <WhatToCount
            chosen={chosen}
            onToggle={(key, next) =>
              setChosen((was) => (next ? [...was, key] : was.filter((k) => k !== key)))
            }
          />
        </div>
        <p className="sub" style={{ margin: 'var(--s2) 0 0' }}>
          Starts from what this camera is set to. Change it here for this load only.
        </p>
      </div>
      {chosen.length === 0 && <Note>{NOTHING_TICKED}</Note>}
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
              {/* Where two cameras counted, say so here too: the figure being corrected is
                  the higher of them, and an operator checking it against a slip should see
                  which number they are looking at. */}
              {consolidated && (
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
