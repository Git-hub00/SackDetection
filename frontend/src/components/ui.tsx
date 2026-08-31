/**
 * The prototype's furniture, as components.
 *
 * Every one of these renders the class names the approved stylesheet already styles —
 * `.card`, `.btn`, `.pill`, `.stat` — and adds no styling of its own. That is the whole
 * design: the look lives in `index.css`, copied verbatim from the prototype, and these
 * exist so a screen cannot spell `card-head` slightly differently and drift a hairline.
 */

import { useEffect, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

export function Card({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div className={`card ${className}`.trim()}>{children}</div>
}

export function CardHead({ title, right }: { title: ReactNode; right?: ReactNode }) {
  return (
    <div className="card-head">
      <h3 className="card-title">{title}</h3>
      {right !== undefined && <div className="right">{right}</div>}
    </div>
  )
}

export function CardBody({
  children,
  roomy = false,
  className = '',
}: {
  children: ReactNode
  roomy?: boolean
  className?: string
}) {
  return <div className={`card-body${roomy ? ' roomy' : ''} ${className}`.trim()}>{children}</div>
}

/**
 * A label, a figure and a line under it.
 *
 * `value` is a node rather than a number on purpose: a figure that is not known has to be
 * able to render words in the same slot, and forcing it through a number type is how a
 * screen ends up showing 0 for "nobody has measured this".
 */
export function Stat({
  label,
  value,
  note,
  size,
  id,
}: {
  label: ReactNode
  value: ReactNode
  note?: ReactNode
  /** The prototype sizes some figures down inline; same values, named here. */
  size?: 'lg' | 'md'
  id?: string
}) {
  const style = size === 'lg' ? { fontSize: 'var(--lg)' } : size === 'md' ? { fontSize: '30px' } : undefined
  return (
    <div className="stat">
      <span className="stat-label">{label}</span>
      <span className="stat-value num" style={style} id={id}>
        {value}
      </span>
      {note !== undefined && <span className="stat-note">{note}</span>}
    </div>
  )
}

/**
 * `short` is the only tone that says the number beside it is WRONG.
 *
 * The other four describe a state — counting, finished, idle, offline. This one is for a
 * load whose total is known to be lower than what the cameras counted (FS-305), and it
 * carries the FS-601 `red` severity because a row that is short must not be scannable as a
 * clean one. It is deliberately not reused for anything else: a tone that means "wrong
 * number" and is also used for "needs a look" means neither.
 *
 * **`alarm` exists because that rule was broken by the change that wrote it.** The FS-604
 * queue rendered `severity === 'red' ? 'short' : 'idle'`, so a camera outage and a storage
 * warning both arrived wearing the tone reserved for "your total is wrong" — the exact
 * collapse the paragraph above forbids, in the same commit. `alarm` is the tone for a red
 * FS-601 condition that is not a lost count: same weight on the page, because red is red,
 * and a different word so the two are distinguishable in the source and in a test.
 *
 * Both are red to look at. The distinction they keep is about MEANING, and it is kept where
 * it can be checked: `Alerts.tsx` picks `short` only for a row whose `extra.fault` says a
 * count was lost, which is the same fact `count_integrity` derives the load's sentence from.
 */
export type Tone = 'live' | 'done' | 'off' | 'idle' | 'short' | 'alarm'

export function Pill({
  tone,
  beat = false,
  dot = false,
  announce = false,
  children,
}: {
  tone: Tone
  beat?: boolean
  dot?: boolean
  /**
   * Read this pill out when its words change.
   *
   * For a pill that carries a fact nobody is looking for — whether the count on screen is
   * still current — a change is the only notification there is, and a sighted user gets it
   * from the dot stopping. Off by default: a screen with five of these announcing the same
   * change five times is its own fault.
   *
   * `aria-live` without `role="status"`, which would be the same thing to a screen reader and
   * a second element with that role to everything else. The toast is the page's `status`
   * region; a pill quietly restating a fact is not a notification competing with it.
   */
  announce?: boolean
  children: ReactNode
}) {
  return (
    <span
      className={`pill pill--${tone}`}
      aria-live={announce ? 'polite' : undefined}
    >
      {(dot || beat) && <span className={`dot${beat ? ' dot--beat' : ''}`} />}
      {children}
    </span>
  )
}

type BtnProps = {
  children: ReactNode
  onClick?: () => void
  variant?: 'primary' | 'ghost' | 'stop' | 'danger'
  size?: 'sm' | 'lg'
  block?: boolean
  disabled?: boolean
  title?: string
  className?: string
}

export function Btn({
  children,
  onClick,
  variant,
  size,
  block = false,
  disabled = false,
  title,
  className = '',
}: BtnProps) {
  const classes = [
    'btn',
    variant ? `btn--${variant}` : '',
    size ? `btn--${size}` : '',
    block ? 'btn--block' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ')
  return (
    <button type="button" className={classes} onClick={onClick} disabled={disabled} title={title}>
      {children}
    </button>
  )
}

export function Chip({
  pressed,
  onClick,
  children,
}: {
  pressed: boolean
  onClick: () => void
  children: ReactNode
}) {
  return (
    <button type="button" className="chip" aria-pressed={pressed} onClick={onClick}>
      {children}
    </button>
  )
}

export function Toggle({
  checked,
  onChange,
  children,
}: {
  checked: boolean
  onChange: (next: boolean) => void
  children: ReactNode
}) {
  return (
    <label className="switch">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="track">
        <span className="knob" />
      </span>
      <span>{children}</span>
    </label>
  )
}

export function Field({
  label,
  htmlFor,
  children,
  className = '',
}: {
  label: ReactNode
  htmlFor?: string
  children: ReactNode
  className?: string
}) {
  return (
    <div className={`field ${className}`.trim()}>
      <label className="field-label" htmlFor={htmlFor}>
        {label}
      </label>
      {children}
    </div>
  )
}

export function Note({ children }: { children: ReactNode }) {
  return (
    <div className="note">
      <span>{children}</span>
    </div>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>
}

/**
 * Why a list has nothing in it — and the three answers are not interchangeable.
 *
 * "No loading points yet. Add one to attach a camera." is a statement about the mill. Rendered
 * when the request failed, it tells an operator their configuration is gone and invites them to
 * recreate it, which produces duplicates the moment the API recovers. Rendered while the first
 * request is still in flight, it is a guess that happens to be wrong for a second.
 *
 * So the empty sentence is only ever shown when the emptiness is a fact that was actually read.
 * Otherwise the server's own words are quoted, or the screen says it is still reading.
 *
 * `known` is "an answer has arrived at least once" — `useFetch`'s `data !== null`. It is not
 * `!loading`: a poll in flight over a list already read must not flip the screen back to
 * "Reading…" every few seconds.
 */
export function EmptyBecause({
  error,
  known,
  subject,
  empty,
}: {
  error: string | null
  known: boolean
  /** The thing being read, capitalised: "The loading points". Used in both sentences. */
  subject: string
  /** What to say when the list really is empty. */
  empty: ReactNode
}) {
  if (error) return <Empty>{`${subject} could not be read: ${error}`}</Empty>
  if (!known)
    return <Empty>{`Reading ${subject.charAt(0).toLowerCase()}${subject.slice(1)}…`}</Empty>
  return <Empty>{empty}</Empty>
}

export function Crumb({
  backLabel,
  onBack,
  here,
}: {
  backLabel: string
  onBack: () => void
  here: string
}) {
  return (
    <div className="crumb">
      <button type="button" onClick={onBack}>
        {backLabel}
      </button>
      <span>/</span>
      <span>{here}</span>
    </div>
  )
}

/** A definition list of facts about one thing. */
export function KV({ rows }: { rows: [ReactNode, ReactNode][] }) {
  return (
    <dl className="kv">
      {rows.map(([term, value], i) => (
        <div key={i} style={{ display: 'contents' }}>
          <dt>{term}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

/**
 * The one modal. Escape and a click on the backdrop close it, as the prototype: a box
 * that can only be dismissed by finding its Cancel button is a box people feel trapped in.
 */
export function Modal({
  title,
  children,
  footer,
  onClose,
}: {
  title: string
  children: ReactNode
  footer: ReactNode
  onClose: () => void
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  /* Rendered into <body>, not where it is written. The "glass" skin puts a
     `backdrop-filter` on `.topbar` and `.card`, and a backdrop-filter makes its element the
     containing block for `position:fixed` descendants AND a new stacking context — so a
     modal opened from the top bar was being sized to the top bar instead of the viewport,
     and page cards painted over it. A portal takes it out of that context entirely. */
  return createPortal(
    <div
      className="modal-back on"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <h3 className="card-title">{title}</h3>
        </div>
        <div className="modal-body">{children}</div>
        <div className="modal-foot">{footer}</div>
      </div>
    </div>,
    document.body,
  )
}
