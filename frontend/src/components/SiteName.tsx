/**
 * Top right: the mill's name with the clock under it, and the initials circle.
 *
 * One button, because the whole thing opens the same box. The clock is there because this
 * screen is often the only one on in the room and "is this still running" is answered by a
 * time that moves.
 */

import { useEffect, useState } from 'react'
import { initialsOf, useSite } from '../site/SiteProvider'
import { Btn, Modal, Note } from './ui'
import { useToast } from './Toast'

/** Every 20 s. The clock shows hours and minutes, so a shorter tick would be work
 *  nobody can see. */
const CLOCK_TICK_MS = 20_000

const timeNow = () =>
  new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: true })

export function SiteName() {
  const { site, save } = useSite()
  const [clock, setClock] = useState(timeNow)
  const [editing, setEditing] = useState(false)

  useEffect(() => {
    const timer = window.setInterval(() => setClock(timeNow()), CLOCK_TICK_MS)
    return () => window.clearInterval(timer)
  }, [])

  const name = site?.site_name?.trim() ? site.site_name : 'Not named'

  return (
    <>
      <button
        type="button"
        className="who"
        title="Click to change the name"
        onClick={(e) => {
          e.stopPropagation()
          setEditing(true)
        }}
      >
        <span className="who-txt">
          <span className="who-name">{name}</span>
          <span className="clock num">{clock}</span>
        </span>
        <span className="avatar">{initialsOf(site?.site_name)}</span>
      </button>
      {editing && <NameEditor onClose={() => setEditing(false)} onSave={save} current={site?.site_name ?? ''} />}
    </>
  )
}

function NameEditor({
  current,
  onClose,
  onSave,
}: {
  current: string
  onClose: () => void
  onSave: (patch: { site_name: string }) => Promise<void>
}) {
  const [value, setValue] = useState(current)
  const [error, setError] = useState<string | null>(null)
  const toast = useToast()

  const save = async () => {
    const trimmed = value.trim()
    // An empty name is refused rather than saved: the circle would have nothing to take
    // its letters from, and a correction is signed with this name.
    if (!trimmed) return
    try {
      await onSave({ site_name: trimmed })
      toast(`Name is now ${trimmed}`)
      onClose()
    } catch (exc: unknown) {
      setError(exc instanceof Error ? exc.message : String(exc))
    }
  }

  return (
    <Modal
      title="Name"
      onClose={onClose}
      footer={
        <>
          <Btn onClick={onClose}>Cancel</Btn>
          <Btn variant="primary" onClick={save}>
            Save
          </Btn>
        </>
      }
    >
      <div className="field">
        <label className="field-label" htmlFor="nmIn">
          Name
        </label>
        <input
          className="input"
          id="nmIn"
          value={value}
          autoFocus
          placeholder="e.g. Sri Lakshmi Rice Mill"
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void save()
          }}
        />
      </div>
      <p className="sub" style={{ marginTop: 'var(--s3)' }}>
        Shown at the top right, and against any count you correct.
      </p>
      {error && <Note>{error}</Note>}
    </Modal>
  )
}
