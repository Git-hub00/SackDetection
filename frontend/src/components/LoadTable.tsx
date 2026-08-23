/**
 * Every load, as a table. Used on the front page (the last five) and on the Loads screen.
 *
 * One component for both, because the columns are the answer to "which load was that" and
 * two versions of that answer would eventually differ — the front page showing a corrected
 * figure the history did not, or the other way round.
 */

import { Link } from 'react-router-dom'
import type { Area, SessionSummary } from '../api/client'
import {
  countedByCameras,
  dayIndex,
  dayLabel,
  dur,
  hhmm,
  loadCount,
  loadMinutes,
  loadRef,
  nfmt,
} from '../format'
import { pointName } from '../yard'
import { LoadCaveatPills } from './Caveats'
import { EmptyBecause, Pill, type Tone } from './ui'

/** What a finished load's row says about how it ended. Every load in this table is
 *  finished; the ones that ended some other way say which, rather than all claiming to
 *  have finished normally. */
function endedAs(load: SessionSummary): { tone: Tone; words: string } {
  if (load.status === 'FAILED') return { tone: 'off', words: 'Counting failed' }
  if (load.status === 'PROCESSING') return { tone: 'idle', words: 'Still working' }
  return { tone: 'done', words: 'Finished' }
}

export function LoadTable({
  rows,
  areas,
  onOpen,
  error = null,
  known = true,
  empty = 'No loads match what you searched for.',
}: {
  rows: SessionSummary[]
  areas: Area[]
  onOpen: (id: number) => void
  /** Why the table is empty, when it is. A failed read must not render as a mill that has
   *  loaded nothing — that is a confident, wrong ledger. */
  error?: string | null
  known?: boolean
  empty?: string
}) {
  if (rows.length === 0)
    return (
      <div className="table-scroll">
        <EmptyBecause error={error} known={known} subject="The loads" empty={empty} />
      </div>
    )

  return (
    <div className="table-scroll">
      <table className="tbl">
        <thead>
          <tr>
            <th>Load</th>
            <th>Loading point</th>
            <th>When</th>
            <th>How long</th>
            <th className="r">Sacks</th>
            {/* No People column. Removed at the product owner's request: on real data it was
                0 in every row, so it spent a column of a table people read at a distance
                saying nothing. The figure itself is not deleted — `human_count` is still
                counted, still stored, and still shown on the load's own screen, where a
                reader has come looking for detail rather than scanning. */}
            <th />
          </tr>
        </thead>
        <tbody>
          {rows.map((load) => {
            const minutes = loadMinutes(load)
            const ended = endedAs(load)
            return (
              <tr key={load.id} onClick={() => onOpen(load.id)}>
                <td>
                  {/* A real link, not a span in a clickable row: the row's `onClick` is a
                      convenience for a mouse, and without this a keyboard could tab the whole
                      screen without ever reaching a load. `stopPropagation` so the row does not
                      also fire and navigate twice. */}
                  <Link
                    className="linklike"
                    to={`/loads/${load.id}`}
                    onClick={(e) => e.stopPropagation()}
                  >
                    {loadRef(load.id)}
                  </Link>
                </td>
                <td>{pointName(areas, load.area_id)}</td>
                <td>
                  {dayLabel(dayIndex(load.started_at))} <span className="sub">{hhmm(load.started_at)}</span>
                </td>
                {/* A missing duration says so. Rendering 0 min would claim the load took
                    no time, which is a stronger statement than "not recorded". */}
                <td className="num">{minutes === null ? <span className="sub">not recorded</span> : dur(minutes)}</td>
                <td className="r num strong-num">
                  {nfmt(loadCount(load))}
                  {load.corrected_net !== null && (
                    <>
                      {' '}
                      <span className="pill pill--done" title={`Counted ${nfmt(countedByCameras(load))}, corrected`}>
                        corrected
                      </span>
                    </>
                  )}
                  {/* A row whose count does not cover the whole load must not look identical
                      to one that does. */}
                  <LoadCaveatPills load={load} />
                </td>
                <td className="r">
                  {/* FS-604: "Session records and history rows display their unreviewed-alert
                      count until zero." Until zero, and not "always": a 0 beside every clean
                      row is a column of noughts that trains the eye to stop reading the
                      column, and then the row with a 3 in it looks like all the rest.

                      The number links nowhere on purpose — the row itself opens the load,
                      and a second target inside a clickable row is two answers to one
                      click. */}
                  {load.unreviewed_alert_count > 0 && (
                    <>
                      <span className="pill pill--idle" title="Flagged, and nobody has looked yet">
                        {load.unreviewed_alert_count} to look at
                      </span>{' '}
                    </>
                  )}
                  <Pill tone={ended.tone}>{ended.words}</Pill>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
