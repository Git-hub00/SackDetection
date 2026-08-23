/**
 * FS-604. Everything the system has flagged and nobody has looked at.
 *
 * > "A dedicated screen lists all unreviewed alerts (filter: session, camera, type, date).
 * > […] 'Mark reviewed' stamps time and clears it from the queue. […] Nothing auto-expires
 * > from the queue."
 *
 * This is the screen the audit called "left undone": the alert queue had **no consumer at
 * all**. Every SYSTEM write failure, every counting uncertainty, every camera outage period,
 * the clock skew and the storage alert were served by `GET /api/alerts` and read by nothing.
 *
 * ## What "unreviewed" is, and what it is not
 *
 * The queue is `reviewed_at IS NULL` — nobody has looked. It is NOT `active`, and the two
 * must never be swapped: `system.py`'s comment records what happened when the banner strip
 * was driven off this question instead of its own. A condition that ended yesterday and
 * nobody has read is still in this queue, because FS-604 says nothing auto-expires; a camera
 * that is offline right now and somebody has ticked is out of it, and still on the banner
 * strip where it belongs.
 *
 * **The failed count write is only ever here.** It is written closed, because the write
 * failed at an instant rather than being an ongoing condition, so no banner can carry it.
 * This screen and the load's own page are its only two surfaces.
 *
 * ## Filtering in the browser, and saying so
 *
 * The four FS-604 filters are applied over one fetched page, the way the Loads screen does
 * it, and the footer states how many rows that page holds. Nothing auto-expires from this
 * queue, so it grows without bound and the cap is real — an operator must never be able to
 * read "no alerts match" as "there is no such alert". That sentence is the whole reason the
 * footer exists.
 *
 * ## Reviewing is a claim, so a failure to review has to say so
 *
 * `Mark reviewed` writes a timestamp on the server. If that POST fails and the row simply
 * stayed put, the operator would have pressed a button, seen nothing happen, and pressed it
 * again — the failure this product keeps correcting. So the row keeps its own error sentence
 * and the queue is re-read from the server rather than patched locally: a row that looks
 * reviewed on screen and is not reviewed in the database is a worse lie than a button that
 * refuses.
 */

import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  COUNT_WRITE_FAULT,
  COUNT_WRITE_MESSAGE_PREFIX,
  api,
  type Alert,
} from '../api/client'
import { severityWords } from '../components/AlertBanners'
import { Btn, Card, CardBody, CardHead, Chip, EmptyBecause, Pill } from '../components/ui'
import { dayIndex, dayLabel, dayShort, hhmm, loadRef } from '../format'
import { ALERT_LIMIT, alertsChanged, useUnreviewedAlerts } from '../hooks/useAlerts'
import { useCameras } from '../hooks/useCameras'

const DAY_CHIPS: [string, number][] = [
  ['All days', -1],
  ['Today', 0],
  ['Yesterday', 1],
]

/**
 * What the operator can be told about an alert with no load and no camera on it.
 *
 * A storage alert belongs to the site, not to a truck or a lens. Rendering a dash would
 * leave somebody hunting for the camera it came from.
 */
const SITE_WIDE = 'The whole site'

/** Every code present in what came back, so the filter offers what exists and not a
 *  hard-coded catalogue that could drift from the server's. */
const codesIn = (alerts: Alert[]): string[] => [...new Set(alerts.map((a) => a.code))].sort()

/**
 * Whether this row says a decided count could not be stored — FS-305.
 *
 * The same structural marker `count_integrity.is_count_write_failure` keys on, and the same
 * `code === 'SYSTEM'` guard for the same reason: SYSTEM covers three unrelated faults, so
 * the marker alone is not the fault, and an uncertainty carrying it must not be dressed as
 * a lost count.
 *
 * **And the same message-prefix fallback**, which this used to be missing (review Mo2). The
 * rows that fallback exists for — `extra` NULL, written before the marker did — are the
 * pilot's own six, and they are the case where the load's page says *"At least one sack …
 * see Alerts for what failed and when"* and pointed at a queue rendering a generic red
 * SYSTEM row: no mark, no "which sack", no "still not saved". A sentence that names a screen
 * has to be answerable on that screen, or it is the SAC-81 disease with an extra click.
 *
 * The prefix is the SERVER's constant, imported rather than retyped, so a rewording cannot
 * leave the two ends recognising different sets of rows.
 */
const isLostCount = (alert: Alert): boolean =>
  alert.code === 'SYSTEM' &&
  (alert.extra?.fault === COUNT_WRITE_FAULT ||
    alert.message.startsWith(COUNT_WRITE_MESSAGE_PREFIX))

/**
 * WHICH sack this row is about, in words — the consumer `extra.track_id` never had.
 *
 * The event never landed, so this row is the only record that the sack existed: there is
 * nothing in `count_events` to join to. A reviewer working the queue has to be able to say
 * which crossing to go and look at, and until this rendered them the fields were on the
 * wire, undeclared in `client.ts`, and read by nothing.
 *
 * `attempts` is here too, and it is the number this whole ticket is about: it is what the
 * load's sentence used to be counting when it reported one lost sack as five. Named as
 * attempts, where it is true.
 */
function lostCountDetail(alert: Alert): string | null {
  if (!isLostCount(alert)) return null
  const extra = alert.extra ?? {}
  const parts: string[] = []
  if (typeof extra.track_id === 'number') {
    const what =
      extra.event_type === 'REMOVE'
        ? 'a sack coming off'
        : extra.event_type === 'LOAD'
          ? 'a sack going on'
          : 'a sighting'
    parts.push(`${what}, tracked as ${extra.track_id}`)
  }
  if (typeof extra.attempts === 'number' && extra.attempts > 1)
    parts.push(`${extra.attempts} attempts to save it failed`)
  // The half a reviewer most needs and the queue could not previously show: whether the
  // retry got it back. Without this, every recovered write sits here looking like a load
  // that is still short — and the operator has no way to tell which are which.
  parts.push(
    typeof extra.resolved_at === 'string' && extra.resolved_at !== ''
      ? 'a later attempt saved it — this load’s total is no longer short by it'
      : 'it is still not saved — this load’s total is short by it',
  )
  return parts.length === 0 ? null : parts.join(' · ')
}

export function Alerts() {
  const queue = useUnreviewedAlerts()
  const cameras = useCameras()
  const [code, setCode] = useState('')
  const [day, setDay] = useState(-1)
  const [q, setQ] = useState('')
  /** Which row's review failed, and what the server said. Keyed by id so one failure does
   *  not put an error sentence on every row. */
  const [failed, setFailed] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState<number | null>(null)

  const rows = queue.data ?? []
  const cameraName = (id: number | null): string | null => {
    if (id === null) return null
    return cameras.data?.find((camera) => camera.id === id)?.name ?? `Camera ${id}`
  }

  const shown = useMemo(
    () =>
      rows.filter((alert) => {
        if (code !== '' && alert.code !== code) return false
        if (day >= 0 && dayIndex(alert.started_at) !== day) return false
        if (q.trim() === '') return true
        // One box over the three things somebody has when they come here: a load number off
        // a slip, a camera's name, or a word out of the message they were told about.
        const needle = q.trim().toLowerCase()
        const haystack = [
          alert.message,
          alert.banner,
          alert.code,
          alert.session_id === null ? '' : loadRef(alert.session_id),
          cameraName(alert.camera_id) ?? '',
        ]
          .join(' ')
          .toLowerCase()
        return haystack.includes(needle)
      }),
    // `cameras.data` is a dependency because the camera name is searchable: without it a
    // search by camera name would silently match nothing until the next render.
    [rows, code, day, q, cameras.data],
  )

  const review = (alert: Alert) => {
    setBusy(alert.id)
    setFailed((was) => {
      const next = { ...was }
      delete next[alert.id]
      return next
    })
    api
      .reviewAlert(alert.id)
      // Re-read rather than dropping the row locally. The server decides what is in this
      // queue, and a row hidden here while its `reviewed_at` is still NULL would come back
      // on the next poll — which reads as the button having failed silently.
      //
      // `alertsChanged`, not `queue.reload`: the rail's badge is a SECOND reader of this
      // same question, and reloading only this one left the badge saying 3 over a list of
      // 2 — measured in a browser. The server publishes on review as well, which is what
      // corrects every other open dashboard.
      .then(() => alertsChanged())
      .catch((exc: unknown) =>
        setFailed((was) => ({
          ...was,
          [alert.id]: exc instanceof Error ? exc.message : String(exc),
        })),
      )
      .finally(() => setBusy(null))
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Alerts</h1>
          <div className="page-sub">
            Everything the system flagged that nobody has looked at yet. Nothing disappears
            from here on its own.
          </div>
        </div>
        <div className="page-actions">
          <Btn size="sm" variant="ghost" onClick={() => queue.reload()}>
            Refresh
          </Btn>
        </div>
      </div>

      <Card>
        <CardHead
          title="To look at"
          right={
            <div className="chips">
              {DAY_CHIPS.map(([label, value]) => (
                <Chip key={value} pressed={day === value} onClick={() => setDay(value)}>
                  {label}
                </Chip>
              ))}
            </div>
          }
        />
        <CardBody>
          <div className="row">
            <input
              className="input row-grow"
              placeholder="Search a load, a camera or a word from the message"
              aria-label="Search alerts"
              value={q}
              onChange={(event) => setQ(event.target.value)}
            />
            <select
              className="input select--auto"
              aria-label="Type of alert"
              value={code}
              onChange={(event) => setCode(event.target.value)}
            >
              <option value="">Every type</option>
              {codesIn(rows).map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </div>
        </CardBody>
        {shown.length === 0 ? (
          <CardBody className="topline">
            <EmptyBecause
              error={queue.error}
              known={queue.data !== null}
              subject="The alerts"
              empty={
                // Two different facts. "All clear" is `ux-design.md` §4.5's empty state and
                // it is a claim about the mill; it must not be made when a filter is what
                // emptied the list.
                rows.length === 0
                  ? 'No unreviewed alerts — all clear.'
                  : 'No alerts match what you searched for.'
              }
            />
          </CardBody>
        ) : (
          <CardBody className="topline">
            {shown.map((alert) => {
              const severity = severityWords(alert.severity)
              const point = cameraName(alert.camera_id)
              return (
                <div className="row ruled" key={alert.id}>
                  <div className="row-grow">
                    <b>
                      {severity.word} · {alert.banner || alert.code}
                    </b>
                    <div className="sub">{alert.message}</div>
                    <div className="sub">
                      {dayLabel(dayIndex(alert.started_at))}{' '}
                      {dayShort(dayIndex(alert.started_at))} · {hhmm(alert.started_at)}
                      {' · '}
                      {point ?? SITE_WIDE}
                      {alert.session_id !== null && (
                        <>
                          {' · '}
                          <Link className="linklike" to={`/loads/${alert.session_id}`}>
                            {loadRef(alert.session_id)}
                          </Link>
                        </>
                      )}
                      {/* Whether the condition is STILL happening, which is a different
                          fact from whether anybody has read it — and the one an operator
                          needs to know before deciding what to do about it. */}
                      {alert.ended_at === null && ' · still happening'}
                    </div>
                    {lostCountDetail(alert) !== null && (
                      <div className="sub">{lostCountDetail(alert)}</div>
                    )}
                    {failed[alert.id] !== undefined && (
                      <div className="sub">
                        That could not be marked as looked at: {failed[alert.id]}. It is still
                        in this list, which is the truth — nothing was stamped.
                      </div>
                    )}
                  </div>
                  {/* `short` ONLY for a lost count. `ui.tsx` reserves that tone for "the
                      number beside this is WRONG" and says outright that reusing it for
                      "have a look at this" makes it mean neither — and this line was doing
                      exactly that for every red row, in the commit that wrote the rule. A
                      camera outage and a full disk are red conditions, not wrong totals, so
                      they take `alarm`: the same red weight, a different claim. */}
                  <Pill
                    tone={
                      isLostCount(alert)
                        ? 'short'
                        : alert.severity === 'red'
                          ? 'alarm'
                          : 'idle'
                    }
                  >
                    {severity.word}
                  </Pill>
                  <Btn size="sm" disabled={busy === alert.id} onClick={() => review(alert)}>
                    {busy === alert.id ? 'Marking…' : 'Mark reviewed'}
                  </Btn>
                </div>
              )
            })}
            <div className="legend" style={{ marginTop: 'var(--s3)' }}>
              {/* Says what is on screen and what the cap is. "No alerts match" must never be
                  readable as "there is no such alert". */}
              <span>
                Showing {shown.length} of {rows.length} unreviewed
                {rows.length >= ALERT_LIMIT
                  ? ` — the newest ${ALERT_LIMIT}, which is as many as this screen reads at once`
                  : ''}
                .
              </span>
            </div>
          </CardBody>
        )}
      </Card>
    </div>
  )
}
