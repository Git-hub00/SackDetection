/**
 * What the cameras on one truck each counted.
 *
 * **Once a load is reconciled (SAC-117) no single camera's count is the load's figure.**
 * The figure is the number of DISTINCT sacks: the cameras' crossings grouped so a sack
 * both saw counts once. So when `reconciled` is present these rows are the EVIDENCE and
 * the reconciliation is the answer, and the per-row "this one is the figure" claim is
 * dropped — leaving it would tell an operator the larger of two guesses had been chosen
 * when it had not.
 *
 * Until then — a load still running, an upload, anything counted before SAC-117 — the
 * figure IS the highest of them, on the older argument: a camera undercounts when a sack
 * passes behind a worker, and the higher figure is the closer one. That wording stays for
 * exactly those loads and is shown only for them.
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

/*
 * `PerCameraChart` used to live here — a bar chart of the reconciled figure beside each
 * camera's total, plus the server's reconciled sentence underneath it.
 *
 * Deleted, not kept: the owner asked for per-camera build-up graphs in its place
 * ("dont show graph like that"), `LoadDetail` renders `PerCameraBuildUp` instead, and no
 * page has imported this component since. It kept passing its own tests the whole time,
 * which is how a component reaches production reachable by nothing at all — and it took
 * the reconciled note with it, so the breakdown behind every multi-camera figure was
 * unreachable.
 *
 * **SAC-119: the last sentence of that paragraph used to read "That sentence now renders in
 * `PerCameraBuildUp`, where the page can see it." It does not.** `grep -rn '\.note'` over
 * `frontend/src` finds `consolidated.note` here (`:51`) and in `CameraDetail` (`:487`), and
 * `reconciled.note` nowhere at all.
 *
 * **Neither sentence reaches `/loads/<id>`, and the rule is not explained there at all.** That
 * page renders `PerCameraBuildUp` (`pages/LoadDetail.tsx:526`), which has no `.note` render;
 * this pane's only caller in the app is `LiveLoadCard` (`:97`). So a load's page shows the
 * per-camera tallies and the `they agree` / `N apart` pill and no sentence naming the rule
 * that produced the figure above them — the reconciliation's own breakdown ("N sacks put on,
 * counted once each across 2 cameras. Both cameras saw M; K were seen by one camera only.")
 * and the server's consolidation sentence alike. Two missing surfaces rather than a wrong one.
 */
