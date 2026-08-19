/**
 * What the cameras on one truck each counted.
 *
 * The load's figure is the HIGHEST of them. A camera undercounts when a sack passes behind
 * a worker or leaves the frame early; a camera does not invent a sack that was never
 * carried. So a disagreement is nearly always one camera having missed something, and the
 * higher figure is the one closer to the truth.
 *
 * The lower one is shown anyway, with the gap named, because a widening gap is how a mill
 * learns a camera needs moving. And when only one camera counted, these render NOTHING —
 * `consolidated` is null and a cross-check panel listing a single camera would imply a
 * comparison that never happened.
 *
 * Neither component decides which camera won: `is_highest` and the note come from the
 * server's one consolidation function, so this screen and the count sheet cannot name
 * different winners.
 */

import type { Consolidated, PerCameraCount } from '../api/client'
import { nfmt } from '../format'
import { Card, CardBody, CardHead, Pill } from './ui'

const byCount = (rows: PerCameraCount[]): PerCameraCount[] =>
  [...rows].sort((a, b) => b.net_count - a.net_count)

/** The compact version, on the live card and beside a running load. */
export function PerCameraPane({
  per_camera,
  consolidated,
}: {
  per_camera: PerCameraCount[]
  consolidated: Consolidated | null
}) {
  if (!consolidated || per_camera.length < 2) return null
  const rows = byCount(per_camera)
  return (
    <div className="twocam">
      <div style={{ opacity: 0.85 }}>Counted by {rows.length} cameras on the same truck</div>
      {rows.map((row) => (
        <div key={row.camera_id} className={`twocam-row${row.is_highest ? ' win' : ''}`}>
          <span style={{ opacity: 0.9 }}>{row.camera_name}</span>
          <span className="n num">{nfmt(row.net_count)}</span>
        </div>
      ))}
      <div className="gapnote">{consolidated.note}</div>
    </div>
  )
}

/** The same facts inside a card, for the load's own page. */
export function PerCameraCard({
  per_camera,
  consolidated,
}: {
  per_camera: PerCameraCount[]
  consolidated: Consolidated | null
}) {
  if (!consolidated || per_camera.length < 2) return null
  const rows = byCount(per_camera)
  const highest = rows.find((row) => row.is_highest)?.net_count ?? rows[0].net_count
  return (
    <Card>
      <CardHead
        title={`Counted by ${rows.length} cameras`}
        right={
          <Pill tone={consolidated.agree ? 'live' : 'idle'}>
            {consolidated.agree ? 'they agree' : `${nfmt(consolidated.gap)} apart`}
          </Pill>
        }
      />
      <CardBody>
        {rows.map((row) => (
          <div className="row row--tight" key={row.camera_id}>
            <div className="row-grow">
              <b>{row.camera_name}</b>
              <div className="sub">
                {row.is_highest
                  ? "the higher count — this is the load's figure"
                  : `lower by ${nfmt(highest - row.net_count)}`}
              </div>
            </div>
            <b
              className="num strong-num"
              style={row.is_highest ? { color: 'var(--success)' } : undefined}
            >
              {nfmt(row.net_count)}
            </b>
          </div>
        ))}
        <p className="sub">{consolidated.note}</p>
      </CardBody>
    </Card>
  )
}
