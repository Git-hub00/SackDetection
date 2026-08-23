/**
 * What a load's count covers — the facts that are not visible in the figure itself.
 *
 * These are the same category as the timestamp on a live count, not the category the product
 * owner banned. A footage gap and a truck that arrived already loaded are facts about **what
 * was watched**; a precision figure or a quality badge is a judgement about **how good the
 * counting is**. The first kind belongs on screen, stated plainly. A load with a gap in its
 * footage presenting as an ordinary load is the same failure as a frozen count presenting as
 * live.
 *
 * So: neutral, factual, in the furniture that is already there. No red, no banner, no
 * exclamation, and nothing about how wrong the number might be — a gap says what is missing,
 * and stops.
 *
 * One file so the words exist once. The table, the load's page, the camera screen and the
 * downloaded count sheet all say the same thing about the same load.
 */

import type { SessionDetail, SessionNote, SessionSummary } from '../api/client'
import { Pill } from './ui'

/** Some window of the load went unwatched. */
export const GAP_SENTENCE = 'Some footage from this load is missing.'
export const GAP_SHORT = 'some footage missing'

/** The truck was carrying sacks before this load started, so they are not in the count. */
export const PREEXISTING_SENTENCE =
  'This truck already had sacks on it when the load started, so they are not in this count.'
export const PREEXISTING_SHORT = 'arrived with sacks'

export const hasCaveats = (load: SessionSummary): boolean =>
  load.has_unverified_gap || load.preexisting_sacks

/**
 * The third fact, and the one the figure can be wholly made of: whether this count could
 * be attempted at all.
 *
 * A count of nothing and a count that had nowhere to happen used to reach this screen in
 * identical words — the product owner's own mill video, sacks visible on 99.7% of the
 * frames looked at, reported 0 with a green tick and nothing said. The server decides
 * which of those happened and writes the sentence (`app/services/counting_region.py`);
 * this shows it, VERBATIM, for the same reason the cross-check note is shown verbatim.
 * Re-wording it here would give the mill two versions of one fact — and the count sheet a
 * third.
 *
 * Filtered by kind rather than rendering every note. A load's record also carries its own
 * bookkeeping — which file was analysed, per-track counting notes, who pressed Start — and
 * this page has deliberately never had a "what happened" timeline (see `LoadDetail`). What
 * belongs beside a number is what changes how to read it, which is this and no more. A new
 * kind earns its place here by being that.
 *
 * **Not on the loads table**, unlike the two facts above it, and that is a gap rather than
 * a decision: `notes` is on the DETAIL payload only, so a row in the table cannot know. The
 * two flags beside it travel on the list payload precisely so a day of loads can be scanned
 * without opening each one, and a load whose count was never attemptable deserves the same.
 * Closing it means putting the fact on `SessionSummary`.
 *
 * `TRUCK_BED_NOT_WATCHED` is the third, added for SAC-76: the truck bed was marked out and so
 * was the part of the picture the camera watches, and the two do not meet — so every sack was
 * thrown away before it could be counted onto the bed, and the zero above it was never a
 * measurement. It earns its place here by the test above: without it the figure looks like an
 * answer.
 *
 * `TRUCK_OUTSIDE_WATCHED_PART` is the fourth, added for SAC-78, and it is the only one of them
 * that replaces a sentence rather than a silence. With no truck bed marked out the system has
 * to work out where the bed is from a truck it can see, so a watched part drawn to exclude the
 * truck leaves it with nothing to work from — and the page used to show `NO_TRUCK_BED`, which
 * tells the operator no truck was ever in shot about footage in which one was. It earns its
 * place here because without it that wrong sentence is what the page keeps showing.
 *
 * The list is kept as bare strings, one a line and no comments between them, because
 * `backend/tests/test_unexplained_zero.py` reads this declaration out of this file to prove
 * the page renders every kind the server writes.
 */
export const COUNT_NOTE_KINDS = [
  'NO_TRUCK_BED',
  'TRUCK_SEEN_PART_OF_THE_TIME',
  'TRUCK_BED_NOT_WATCHED',
  'TRUCK_OUTSIDE_WATCHED_PART',
]

/**
 * The fourth fact, and a different kind of fact from the three above it — SAC-79.
 *
 * Those say whether this count could be **attempted**. This says a specific event
 * **within** a count is doubtful: the system counted, and flagged one of the crossings it
 * counted. On the live path that has always written an alert row; on the upload path the
 * flag was computed and thrown away, so a count the system itself judged doubtful reached
 * the operator looking as sound as any other — on the surface people reach for precisely
 * to settle a disputed number.
 *
 * **A separate list, not an addition to the one above**, and the separation is the point.
 * A coverage note can mean the figure was never a measurement; this means the figure has a
 * named event in it worth checking. Collapsing them into one list would render both in one
 * voice and lose the distinction SAC-75 and SAC-76 were about — and it would also quietly
 * widen `COUNT_NOTE_KINDS`, whose parity test asserts an exact set against the module that
 * writes coverage notes.
 *
 * Kept as bare strings for the same reason as the list above:
 * `backend/tests/test_upload_alerts.py` reads this declaration out of this file to prove
 * the page renders every kind the server writes.
 */
export const FLAGGED_EVENT_NOTE_KINDS = [
  'COUNTS_FLAGGED_AS_DOUBTFUL',
]

/**
 * The fifth fact, and the only one that says the number is WRONG rather than saying what it
 * does not cover — FS-305.
 *
 * A sack crossed, the FSM decided it, and the `count_events` insert failed. The count is
 * short by it. Everything that should have said so existed: a red SYSTEM alert row, served
 * by `GET /api/alerts` and carried on `SessionDetail.alerts` — and **nothing in the browser
 * fetched either**, so the sack was counted, the total was low, and the figure an operator
 * acted on looked exactly like a figure that was right. Of every failure in this product
 * that is the one ranked worst, because nobody goes looking for a wrong number that does not
 * announce itself.
 *
 * ## Why this one is red when the four above it are not
 *
 * The rule at the top of this file — "No red, no banner, no exclamation, and nothing about
 * how wrong the number might be" — was written against a **precision figure and a quality
 * badge**: a judgement about how good the counting is. A gap and a pre-loaded truck are
 * facts about what was watched, and they belong in the ordinary voice because the number
 * they sit under is still a measurement of what the cameras saw.
 *
 * This is not that. The cameras saw the sack, the system decided it, and then lost it. The
 * total is not a complete measurement of what was observed — it is smaller than what was
 * observed, by a known mechanism. FS-601 rates that `red` and `ux-design.md` §1.3 requires
 * degradation to carry a persistent visual marker, so it gets the severity colour the alert
 * itself has. It is the only caveat that does, and no other may take it: a colour that means
 * "this number is wrong" and is also used for "have a look at this" means neither.
 *
 * ## The words, and the silence
 *
 * The sentence is the server's, verbatim (`app/services/count_integrity.py`), for the reason
 * every other sentence on this page is: two versions of one fact is worse than one.
 *
 * `null` on every clean load, and that is the load-bearing half. Not "0 counts were lost",
 * not a green tick. A page that marks every load trains the mill to scroll past the mark,
 * and then the one that matters is invisible for the same reason it was before.
 */
export const SHORT_COUNT_SHORT = 'total may be short'

/** Full sentence, for a load's own page. */
export function CountIntegrity({ load }: { load: SessionSummary }) {
  const said = load.count_integrity
  if (said === null || said.trim() === '') return null
  return <span className="stat-note short-count">{said}</span>
}

export const countNotes = (load: SessionDetail): SessionNote[] =>
  (load.notes ?? []).filter(
    (note) => COUNT_NOTE_KINDS.includes(note.kind) && note.message.trim() !== '',
  )

export const flaggedCountNotes = (load: SessionDetail): SessionNote[] =>
  (load.notes ?? []).filter(
    (note) => FLAGGED_EVENT_NOTE_KINDS.includes(note.kind) && note.message.trim() !== '',
  )

/** Full sentences, for a load's own page. */
export function LoadCaveats({ load }: { load: SessionSummary }) {
  if (!hasCaveats(load)) return null
  return (
    <>
      {load.has_unverified_gap && <span className="stat-note">{GAP_SENTENCE}</span>}
      {load.preexisting_sacks && <span className="stat-note">{PREEXISTING_SENTENCE}</span>}
    </>
  )
}

/**
 * Why this count is the number it is, where the system knows.
 *
 * Rendered FIRST, above the other caveats and directly under the figure: it is the one
 * sentence that can mean the number above it was never a measurement. `stat-note` and no
 * red — this is a fact about what was watched, in the same voice as the other two, which
 * is the standard this product holds a caveat to.
 */
export function CountNotes({ load }: { load: SessionDetail }) {
  const notes = countNotes(load)
  if (notes.length === 0) return null
  return (
    <>
      {notes.map((note, index) => (
        <span className="stat-note" key={`${note.kind}-${note.at ?? index}`}>
          {note.message}
        </span>
      ))}
    </>
  )
}

/**
 * Which counts in this load the system flagged as doubtful — SAC-79.
 *
 * Rendered after the coverage note and before the other caveats: it does not change
 * whether the number is a measurement, it says which part of the measurement to look at.
 * Same `stat-note` furniture and no red, because this is a fact about what was watched in
 * the same voice as the rest — and because the product owner banned the accuracy badge,
 * not the plain statement that an event was flagged.
 *
 * The server's sentence, verbatim, including its statement that there is no video behind
 * an upload's flag. Re-wording it here would give the mill two versions of one fact; and
 * dropping the missing-video half would leave a flag that reads exactly like a live one
 * with something to open, which is a second false impression in place of the first.
 */
export function FlaggedCountNotes({ load }: { load: SessionDetail }) {
  const notes = flaggedCountNotes(load)
  if (notes.length === 0) return null
  return (
    <>
      {notes.map((note, index) => (
        <span className="stat-note" key={`${note.kind}-${note.at ?? index}`}>
          {note.message}
        </span>
      ))}
    </>
  )
}

/**
 * The same facts as pills, for a row in a table.
 *
 * A row for a load with a gap must not look identical to a clean one: somebody scanning a
 * day of loads will not open each one to find out, which is the whole reason the flag travels
 * on the list payload.
 */
export function LoadCaveatPills({ load }: { load: SessionSummary }) {
  // The short-count pill is outside `hasCaveats` on purpose: that helper is the two
  // coverage flags, and widening it would put this pill through a predicate whose name
  // says something else. A load can be short with neither flag set.
  if (!hasCaveats(load) && load.count_integrity === null) return null
  return (
    <>
      {/* First, and the only red one. A row whose total is known to be lower than what was
          counted must not be scannable as a clean row — somebody looking for the load that
          disagrees with the weighbridge is exactly who this pill is for. */}
      {load.count_integrity !== null && (
        <>
          {' '}
          <Pill tone="short">{SHORT_COUNT_SHORT}</Pill>
        </>
      )}
      {load.has_unverified_gap && (
        <>
          {' '}
          <Pill tone="off">{GAP_SHORT}</Pill>
        </>
      )}
      {load.preexisting_sacks && (
        <>
          {' '}
          <Pill tone="off">{PREEXISTING_SHORT}</Pill>
        </>
      )}
    </>
  )
}
