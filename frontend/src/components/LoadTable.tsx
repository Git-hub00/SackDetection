/**
 * Every load, as a table. Used on the front page (the last five) and on the Loads screen.
 *
 * One component for both, because the columns are the answer to "which load was that" and
 * two versions of that answer would eventually differ — the front page showing a corrected
 * figure the history did not, or the other way round.
 */

import type { Area, SessionSummary } from '../api/client'
import { dayIndex, dayLabel, dur, hhmm, loadCount, loadMinutes, loadRef, nfmt } from '../format'
import { pointName } from '../yard'
import { Empty, Pill, type Tone } from './ui'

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
}: {
  rows: SessionSummary[]
  areas: Area[]
  onOpen: (id: number) => void
}) {
  if (rows.length === 0)
    return (
      <div className="table-scroll">
        <Empty>No loads match what you searched for.</Empty>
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
            <th className="r">People</th>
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
                  <span className="linklike">{loadRef(load.id)}</span>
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
                      <span className="pill pill--done" title={`Counted ${nfmt(load.net_count)}, corrected`}>
                        corrected
                      </span>
                    </>
                  )}
                </td>
                <td className="r num">{nfmt(load.human_count)}</td>
                <td className="r">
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
