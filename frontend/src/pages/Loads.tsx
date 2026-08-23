/**
 * Every load, newest first, with the ones being counted right now on top.
 *
 * The search box takes a load number, a loading point or a time, because those are the three
 * things somebody has when they come here: a number off a slip, "the one at the rear yard",
 * or "the truck that came in around eight".
 *
 * Filtering happens in the browser over one page of loads rather than by round-tripping each
 * keystroke. That is a deliberate limit — it filters what is loaded, and the footer says how
 * many that is, so nobody can mistake "no matches on this page" for "no such load".
 */

import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type SessionSummary } from '../api/client'
import { CountIntegrity } from '../components/Caveats'
import { CountingPill } from '../components/CountingPill'
import { LoadTable } from '../components/LoadTable'
import { LoadActionDialogs, finishedWords, useLoadActions } from '../components/LoadActions'
import { useToast } from '../components/Toast'
import { Btn, Card, CardBody, CardHead, Chip } from '../components/ui'
import { dayIndex, dur, hhmm, loadCount, loadRef, minutesSince, nfmt } from '../format'
import { useFetch } from '../hooks/useFetch'
import { useRunningLoads } from '../hooks/useLoads'
import { useNow } from '../hooks/useNow'
import { useLive } from '../ws/LiveContext'
import { liveCam, pointName } from '../yard'

/** One page, and the footer says how many that is. */
const PER_PAGE = 200

const DAY_CHIPS: [string, number][] = [
  ['All days', -1],
  ['Today', 0],
  ['Yesterday', 1],
]

export function Loads() {
  const { resyncKey } = useLive()
  const navigate = useNavigate()
  const toast = useToast()
  const now = useNow()

  const areas = useFetch(() => api.areas(), [resyncKey])
  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const finished = useFetch(
    () =>
      api.sessions({
        type: 'LIVE',
        status: 'COMPLETED,PROCESSING,FAILED',
        per_page: PER_PAGE,
      }),
    [resyncKey],
  )
  const running = useRunningLoads()

  const [q, setQ] = useState('')
  const [day, setDay] = useState(-1)
  const [area, setArea] = useState(0)

  const allAreas = areas.data ?? []
  const allCameras = cameras.data ?? []

  const actions = useLoadActions({
    onFinished: (load) => {
      toast(finishedWords(load, pointName(allAreas, load.area_id)))
      running.reload()
      finished.reload()
      navigate(`/loads/${load.id}`)
    },
  })

  const matches = (load: SessionSummary): boolean => {
    const needle = q.trim().toLowerCase()
    if (
      needle &&
      !(
        loadRef(load.id).toLowerCase().includes(needle) ||
        pointName(allAreas, load.area_id).toLowerCase().includes(needle) ||
        hhmm(load.started_at).includes(needle)
      )
    )
      return false
    if (area && load.area_id !== area) return false
    if (day >= 0 && dayIndex(load.started_at) !== day) return false
    return true
  }

  const rows = (finished.data?.items ?? []).filter(matches)
  const total = rows.reduce((sum, load) => sum + loadCount(load), 0)

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Loads</h1>
          <div className="page-sub">Every load, newest first</div>
        </div>
      </div>

      {running.loads.map((load) => {
        const camera = load.area_id === null ? undefined : liveCam(allCameras, load.area_id)
        return (
          <Card key={load.id}>
            <CardHead
              title={`Being loaded now — ${pointName(allAreas, load.area_id)}`}
              right={<CountingPill lastCountAt={load.last_count_at} />}
            />
            <CardBody>
              <div
                style={{ display: 'flex', alignItems: 'center', gap: 'var(--s5)', flexWrap: 'wrap' }}
              >
                <div className="stat">
                  <span className="stat-label">{loadRef(load.id)}</span>
                  <span className="stat-value num">{nfmt(loadCount(load))}</span>
                  <span className="stat-note">
                    sacks so far · started {hhmm(load.started_at)} · running{' '}
                    {dur(minutesSince(load.started_at, now))}
                  </span>
                  {/* The running card prints a total, so it carries the caveat — the rule
                      `Caveats.tsx` states and four surfaces including this one did not keep.
                      The table below it marks short rows already; a card above the table
                      showing the same load clean would contradict it on one screen. */}
                  <CountIntegrity load={load} />
                </div>
                <div style={{ marginLeft: 'auto', display: 'flex', gap: 'var(--s2)' }}>
                  <Btn disabled={!camera} onClick={() => camera && navigate(`/cameras/${camera.id}`)}>
                    Open camera
                  </Btn>
                  <Btn variant="primary" onClick={() => actions.openFinish(load)}>
                    Finish
                  </Btn>
                </div>
              </div>
            </CardBody>
          </Card>
        )
      })}

      <Card>
        <div className="card-head">
          <div className="search">
            <span className="mag">⌕</span>
            <input
              className="input"
              type="search"
              aria-label="Search loads"
              placeholder="Search a load number or a loading point"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <div className="right">
            <div className="chips">
              {DAY_CHIPS.map(([label, value]) => (
                <Chip key={label} pressed={day === value} onClick={() => setDay(value)}>
                  {label}
                </Chip>
              ))}
            </div>
            <select
              className="select"
              style={{ width: 'auto', minWidth: 150 }}
              aria-label="Which loading point"
              value={area || ''}
              onChange={(e) => setArea(Number(e.target.value) || 0)}
            >
              <option value="">All loading points</option>
              {allAreas.map((point) => (
                <option key={point.id} value={point.id}>
                  {point.name}
                </option>
              ))}
            </select>
          </div>
        </div>
        {/* Above the table, not under the summary: a reader who has taken in "0 loads shown"
            has already drawn the wrong conclusion by the time they reach the reason.
            
            Only when there are rows to keep. A failed refresh over a list already read leaves
            the rows on screen with this line explaining that they may be behind — stale with a
            warning beats blank. When there is nothing to show, the table's own empty state
            carries the same sentence, and printing it twice would just be noise. */}
        {finished.error && rows.length > 0 && (
          <CardBody>
            <p className="sub" style={{ margin: 0 }}>
              The loads could not be read: {finished.error}
            </p>
          </CardBody>
        )}
        <LoadTable
          rows={rows}
          areas={allAreas}
          onOpen={(id) => navigate(`/loads/${id}`)}
          error={finished.error}
          known={finished.data !== null}
        />
        {/* Both figures are counts of what was read. With nothing read they are not zero, they
            are unknown, and "0 loads shown · 0 sacks in total" is a confident wrong ledger. */}
        {finished.data !== null && (
          <CardBody>
            <div
              style={{
                display: 'flex',
                gap: 'var(--s5)',
                flexWrap: 'wrap',
                fontSize: 'var(--sm)',
                color: 'var(--text-muted)',
              }}
            >
              <span>
                <b className="num">{rows.length}</b> loads shown
              </span>
              <span>
                <b className="num">{nfmt(total)}</b> sacks in total
              </span>
              {rows.length > 0 && (
                <span style={{ marginLeft: 'auto' }}>Click any row to see the full details.</span>
              )}
            </div>
          </CardBody>
        )}
      </Card>

      <LoadActionDialogs actions={actions} pointNameOf={(id) => pointName(allAreas, id)} />
    </div>
  )
}
