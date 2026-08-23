/**
 * FS-602. The conditions that are true right now, stacked at the top of the live view.
 *
 * > "Active alerts render as stacked colored banners on the live view and a count badge in
 * > navigation; banners clear automatically when the condition ends but the alert record
 * > persists."
 *
 * **Newest on top**, as `ux-design.md` §3 has it, so a condition that has just started is
 * the first thing read.
 *
 * ## Clearing on condition END, not on being read
 *
 * The strip renders `GET /api/alerts?active=true`, which is `ended_at IS NULL`. It is
 * deliberately NOT `unreviewed`, and `system.py` records what happened when it was:
 * marking an alert reviewed removed the "Camera Offline — Sack Count May Be Incomplete"
 * banner while the camera was still down. A banner is a statement about now; reviewing is a
 * person saying they have seen it. Only the condition ending may take a banner away.
 *
 * ## Severity, and what it can honestly say
 *
 * The FS-601 vocabulary is two words, `red` and `orange`, and the colour is taken from
 * `ux-design.md` §2's `status-critical` / `status-warn`. **It cannot express "your total is
 * wrong."** `CAMERA_OFFLINE` and a failed count write are both `red`, and they are not the
 * same claim: one says sacks may have gone unseen, the other says a sack WAS seen and the
 * total is short by it. Nothing here treats red as one meaning — the severity picks the
 * colour and the word beside it, and the server's own `banner` and `message` carry which
 * fault it is.
 *
 * Never colour alone (`ux-design.md` §7): each banner carries its severity in words and a
 * mark, so a monochrome screen or a red-green blindness loses nothing.
 *
 * ## The words are the server's
 *
 * `banner` is the FS-601 catalogue heading, built server-side; `message` is this row's own
 * detail. Both are rendered verbatim, for the reason `CameraBanners.tsx` and `Caveats.tsx`
 * give: re-wording them here would give the mill two versions of one fact.
 */

import type { Alert } from '../api/client'

/**
 * How the two severities read, in words and as a mark.
 *
 * A map rather than a conditional so an unknown severity is visible as unknown instead of
 * silently falling into one of the two. A server that grows a third value must not have it
 * rendered as a soft warning here — that is the mistake `AlertService` refuses on the way
 * in, and it would be a shame to reintroduce it on the way out.
 */
const SEVERITY: Record<string, { word: string; mark: string }> = {
  red: { word: 'Serious', mark: '!' },
  orange: { word: 'Warning', mark: '?' },
}

const UNKNOWN_SEVERITY = { word: 'Unrated', mark: '·' }

export const severityWords = (severity: string): { word: string; mark: string } =>
  SEVERITY[severity] ?? UNKNOWN_SEVERITY

/**
 * Newest first.
 *
 * A copy, not a sort in place: the array belongs to the fetch hook's state, and sorting it
 * where it lies mutates what React is holding.
 */
export const newestFirst = (alerts: Alert[]): Alert[] =>
  [...alerts].sort((a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime())

export function AlertBanners({
  alerts,
  error = null,
}: {
  alerts: Alert[]
  /**
   * Why the strip is empty, when it could not be read.
   *
   * An empty strip is a claim that nothing is wrong, and that claim must not be made on a
   * request that failed. This is the `EmptyBecause` rule applied to a surface that has no
   * empty state of its own: silence is the normal, good case, so the only way a failed read
   * can be distinguished from a healthy mill is by saying so.
   */
  error?: string | null
}) {
  if (error)
    return (
      <div className="banner banner--unknown" role="status">
        <span className="banner-mark" aria-hidden="true">
          ·
        </span>
        <span className="banner-text">
          <b>Alerts could not be read: {error}</b>
          <span className="banner-detail">
            Anything the system has flagged is not being shown here until this request
            succeeds. Counting itself is not affected.
          </span>
        </span>
      </div>
    )
  if (alerts.length === 0) return null
  return (
    // `role="status"` and a polite live region: a banner appearing is the only notification
    // there is, and an operator who is not looking at the top of the page gets it read out.
    // Not `alert`/assertive — that interrupts mid-sentence, and these persist on screen for
    // as long as they are true.
    <div className="banners" role="status" aria-live="polite">
      {newestFirst(alerts).map((alert) => {
        const severity = severityWords(alert.severity)
        return (
          <div
            className={`banner banner--${alert.severity in SEVERITY ? alert.severity : 'unknown'}`}
            key={alert.id}
          >
            <span className="banner-mark" aria-hidden="true">
              {severity.mark}
            </span>
            <span className="banner-text">
              <b>
                {severity.word} · {alert.banner || alert.code}
              </b>
              {/* The row's own detail, when it says more than the catalogue heading. A
                  message identical to the heading would be the same sentence twice, which
                  reads as a rendering fault. */}
              {alert.message && alert.message !== alert.banner && (
                <span className="banner-detail">{alert.message}</span>
              )}
            </span>
          </div>
        )
      })}
    </div>
  )
}
