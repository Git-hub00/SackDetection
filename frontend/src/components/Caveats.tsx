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
 * One file so the words exist once, and **every surface that prints a load's total reads it**
 * — an invariant this header used to assert and the code did not keep. A reviewer downloaded
 * the count sheet for a load whose page read *"5 sacks… Check it against the weighbridge"*
 * and got `final count,118` and nothing else: the one surface with no caveat was the sheet
 * somebody carries to the weighbridge, which already carried the other three facts. The
 * camera screen was unmarked too, and so were the dashboard's live card, the Loads running
 * card, the Finish dialog and the camera grid tile.
 *
 * So the list is written down, and it is the whole list:
 *
 * | Surface | What it shows | Component |
 * |---|---|---|
 * | Loads table | pill on the row | `LoadCaveatPills` (`LoadTable.tsx`) |
 * | A load's own page | full sentence under the figure | `CountIntegrity` (`LoadDetail.tsx`) |
 * | The camera screen | full sentence under the figure | `CountIntegrity` (`CameraDetail.tsx`) |
 * | The dashboard's live card | full sentence under the figure | `CountIntegrity` (`LiveLoadCard.tsx`) |
 * | The Loads running card | full sentence under the figure | `CountIntegrity` (`Loads.tsx`) |
 * | The Finish dialog | full sentence under the figure | `CountIntegrity` (`LoadDialogs.tsx`) |
 * | The camera grid tile | pill beside the count | `ShortCountPill` (`CameraTile.tsx`) |
 *
 * `frontend/src/__tests__/alerts.test.tsx` asserts that table against the components, so a
 * surface added later without a caveat fails a test rather than being found by a reviewer
 * with a CSV.
 *
 * **Nothing that prints a load's total is exempt from THIS caveat**, and the rule is narrower
 * than it sounds. The two coverage facts above are not on every one of these surfaces and are
 * not meant to be — a gap and a pre-loaded truck change how to read a figure, and there are
 * places (a grid tile, a modal) with room for a number and not for three sentences. This one
 * says the figure is WRONG, so the test it has to pass is only "does this surface show a
 * total", and all seven do.
 *
 * The Dashboard's banner strip is deliberately NOT on the list and cannot be: a count-write
 * failure is written CLOSED, so FS-602's `ended_at IS NULL` strip can never carry it. That is
 * precisely why the live card beneath the strip has to.
 */

import type { SessionDetail, SessionNote, SessionSummary } from '../api/client'
import { Pill } from './ui'

/** Some window of the load went unwatched. */
export const GAP_SENTENCE = 'Some footage from this load is missing.'
export const GAP_SHORT = 'some footage missing'

/** The truck was carrying sacks before this load started, so they are not in the count. */
export const PREEXISTING_SENTENCE =
  'This truck already had sacks on it when the load started, so they are not in this count.'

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
 * Re-wording it here would give the mill two versions of one fact.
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
 * `TRUCK_BED_GUESSED` is the fifth, and the only one of them that sits under a count that
 * HAPPENED. With no truck bed marked out and a camera whose detector cannot recognise a truck,
 * the server now counts against the whole picture rather than counting nothing — so the load
 * has a total, and the total was taken against a guess. Without this the same camera says
 * nothing at all, which reads as an ordinary measured count: the failure the four above it
 * exist to end, with the sign reversed.
 *
 * `TRUCK_BED_COVERS_WATCHED_PART` is the sixth, added for SAC-80, and it is the one whose
 * absence was invisible: a truck bed marked out over the whole of the watched part. Every
 * one of the five above it is individually satisfied — a bed IS marked out, so the first
 * cannot fire; the bed and the watched part are one shape, so they cannot disagree and the
 * third cannot fire; a marked-out bed is on every frame, so the second cannot fire; and the
 * fifth is about having no bed at all. So a camera in that state said NOTHING, and a count on
 * it read as an ordinary measured one. It earns its place here because it is the only kind
 * that reports the loss of the diagnosis itself.
 *
 * `WATCHED_PART_UNUSABLE` is the seventh, and it is the SIXTH one's own fix leaving the same
 * hole one shape over. The sixth is measured against the watched part; that measurement
 * answers "unanswerable" when the watched part itself is not a usable shape — it meets itself,
 * or it encloses no area at all — and for one round that answer produced no note at all, from
 * the very change that removed the sixth's silence. It is the worst of the set to lose: the
 * server tests membership with an even-odd ray cast, so on such a shape the region really
 * counted in is not the one drawn, and on a shape with no area nothing can be inside it and a
 * count of zero is certain rather than measured.
 *
 * The EIGHTH is `SACKS_OUTSIDE_WATCHED_PART` (SAC-160), and it is the only member that is
 * not about the region the count was taken against: it says the sacks never reached the
 * counting place, because the watched part discarded them before either counting engine
 * saw them. It reports a possible shortfall rather than a zero, so it may sit under a
 * total that is not nought — which is why it borrows no word from the members that open
 * "No sacks were counted".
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
  'TRUCK_BED_GUESSED',
  'TRUCK_BED_COVERS_WATCHED_PART',
  'WATCHED_PART_UNUSABLE',
  'SACKS_OUTSIDE_WATCHED_PART',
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
 * The sixth fact, and the first about the SHAPE OF THE CALIBRATION rather than the footage —
 * SAC-130.
 *
 * The lists above say what a count does or does not cover. These say the count is wrong
 * because of where the operator drew the counting line, and the fix is on the calibration
 * screen rather than at the camera. Measured on the owner's own footage: eight sacks carried
 * onto a truck, reported figure **-1**, because the loaded side was marked on the ramp
 * instead of the truck bed and because the line runs along the height sacks are carried at.
 *
 * **A third list rather than an addition to `COUNT_NOTE_KINDS`**, for the reason that list's
 * own comment gives: its parity test asserts an exact set against `counting_region`, the
 * module that writes coverage notes, and widening it would break that correspondence to carry
 * an unrelated meaning. It is also a different voice — a coverage note says "this may not be
 * a measurement"; this says "go and change something".
 *
 * Kept as bare strings for the same reason as the lists above:
 * `backend/tests/test_alert_surface.py` reads this declaration out of this file to prove the
 * page renders every kind the server writes. That test is why this list exists at all — the
 * first version of SAC-130 wrote both kinds to `sessions.notes` and added them to no list, so
 * the server said the count was wrong and the page rendered nothing, which is the exact
 * silence the ticket was raised to end.
 */
export const LINE_PLACEMENT_NOTE_KINDS = [
  'LINE_COUNT_WENT_BACKWARDS',
  'LINE_ALONG_PATH',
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
 * ## Why this one is red when the four above it are not — re-argued, SAC-91
 *
 * The rule at the top of this file — "No red, no banner, no exclamation, and nothing about
 * how wrong the number might be" — was written against a **precision figure and a quality
 * badge**: a judgement about how good the counting is. A gap and a pre-loaded truck are
 * facts about what was watched, and they belong in the ordinary voice because the number
 * they sit under is still a measurement of what the cameras saw.
 *
 * This is not that. The cameras saw the sack, the system decided it, and then lost it. The
 * total is not a complete measurement of what was observed — it is smaller than what was
 * observed, by a known mechanism.
 *
 * **That sentence was false when it was first written here, and the fix is what makes it
 * true.** The sentence used to be derived from every count-write alert a load had ever
 * carried, so a retry that SUCCEEDED left the load red for ever over a total that was by
 * then correct — and "it *is* smaller than what was observed" is exactly the claim a
 * recovered retry falsifies. Red rested on an argument the code did not support.
 *
 * It is derived from what is **currently outstanding** now (`count_integrity.is_outstanding`,
 * and `EventCommitter` stamps `resolved_at` when the retry lands), so while this sentence is
 * on screen a decided count really is not in the database. FS-601 rates that `red` and
 * `ux-design.md` §1.3 requires degradation to carry a persistent visual marker, so it gets
 * the severity colour the alert itself has.
 *
 * It is the only caveat that does, and no other may take it: a colour that means "this
 * number is wrong" and is also used for "have a look at this" means neither. That rule was
 * broken in the same commit that wrote it — the FS-604 queue gave every red alert the
 * `short` tone — and `ui.tsx`'s `alarm` is the tone that separates them again.
 *
 * ## The words, and the silence
 *
 * The sentence is the server's, verbatim (`app/services/count_integrity.py`), for the reason
 * every other sentence on this page is: two versions of one fact is worse than one. That
 * includes its number: it counts distinct SACKS, not alert rows, and says "at least" where
 * the stored rows cannot settle how many. A browser re-deriving any of that would be a
 * second answer to the question this file exists to answer once.
 *
 * `null` on every clean load, and that is the load-bearing half. Not "0 counts were lost",
 * not a green tick. A page that marks every load trains the mill to scroll past the mark,
 * and then the one that matters is invisible for the same reason it was before. `null` also
 * on a load whose lost count came back, which is the same principle one step on.
 */
export const SHORT_COUNT_SHORT = 'total may be short'

/**
 * Whether this load is currently saying its total is short. One predicate, so eight
 * surfaces cannot disagree about which loads are marked.
 *
 * `typeof === 'string'` and not `!== null`, and that is not style. `undefined !== null` is
 * true, so the old test walked straight into `undefined.trim()` and **threw** — and because
 * this predicate is now on eight surfaces, one absent field took the Dashboard, Loads, the
 * load's own page and the camera screen to a white screen with 0 bytes of body text. Round
 * one of the review found this line printing an empty pill; the fix for that turned the
 * empty pill into four blank screens.
 *
 * A payload without the field is reachable: this repo ships `sackcount-api:previous`, so a
 * rolling upgrade serves one for as long as the old container is answering. The right
 * behaviour there is the one a load with a whole total gets — no mark — because an API that
 * does not know whether a count was lost has not said that one was.
 */
export const isShort = (load: SessionSummary): boolean =>
  typeof load.count_integrity === 'string' && load.count_integrity.trim() !== ''

/**
 * Full sentence, wherever a load's total is printed.
 *
 * Not "for a load's own page" any more — that is what it said while three of the four
 * surfaces this file names went unmarked. It takes a `SessionSummary`, which is what every
 * one of those surfaces already holds, so wiring a new one is an import and a line.
 */
export function CountIntegrity({ load }: { load: SessionSummary }) {
  if (!isShort(load)) return null
  return <span className="stat-note short-count">{load.count_integrity}</span>
}

/**
 * The pill, on its own — for a surface with room for a mark and not a sentence.
 *
 * Split out of `LoadCaveatPills` rather than reusing it: the camera grid tile deliberately
 * shows no coverage pills (it is a picture with a number on it, not a row of facts), and
 * "this number is wrong" is the one mark it cannot afford to leave off. A tile showing 118
 * for a load that lost a sack must not be scannable as a clean tile.
 */
export function ShortCountPill({ load }: { load: SessionSummary }) {
  if (!isShort(load)) return null
  return <Pill tone="short">{SHORT_COUNT_SHORT}</Pill>
}

export const countNotes = (load: SessionDetail): SessionNote[] =>
  (load.notes ?? []).filter(
    (note) =>
      COUNT_NOTE_KINDS.includes(note.kind) &&
      // Not shown on the load page at the owner's request: the guessed-bed note
      // ("…counted against the whole picture and not against the truck bed…").
      // It is still recorded on the session and still listed in COUNT_NOTE_KINDS, so the
      // backend↔frontend parity check stays exact — it is only not rendered here.
      note.kind !== 'TRUCK_BED_GUESSED' &&
      note.message.trim() !== '',
  )

export const flaggedCountNotes = (load: SessionDetail): SessionNote[] =>
  (load.notes ?? []).filter(
    (note) => FLAGGED_EVENT_NOTE_KINDS.includes(note.kind) && note.message.trim() !== '',
  )

export const linePlacementNotes = (load: SessionDetail): SessionNote[] =>
  (load.notes ?? []).filter(
    (note) => LINE_PLACEMENT_NOTE_KINDS.includes(note.kind) && note.message.trim() !== '',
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
 * Why this count is wrong because of where the line was drawn — SAC-130.
 *
 * Rendered LAST of the three note groups, and deliberately so: the two above qualify the
 * figure, while this one asks the operator to go and change a setting, and an instruction
 * reads better after the facts that justify it than before them.
 *
 * Same `stat-note` furniture and no red, for the reason the two above give: the product owner
 * banned the accuracy badge, not the plain statement of a fact. The server's sentence
 * verbatim — it already names the screen, the action and the consequence, and re-wording it
 * here would give the mill two versions of one instruction.
 */
export function LinePlacementNotes({ load }: { load: SessionDetail }) {
  const notes = linePlacementNotes(load)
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
  if (!hasCaveats(load) && !isShort(load)) return null
  return (
    <>
      {/* First, and the only red one. A row whose total is known to be lower than what was
          counted must not be scannable as a clean row — somebody looking for the load that
          disagrees with the weighbridge is exactly who this pill is for. */}
      {isShort(load) && (
        <>
          {' '}
          <ShortCountPill load={load} />
        </>
      )}
      {load.has_unverified_gap && (
        <>
          {' '}
          <Pill tone="off">{GAP_SHORT}</Pill>
        </>
      )}
      {/* The "arrived with sacks" pill was removed from the loads table at the owner's
          request. A truck arriving already loaded is still recorded (`preexisting_sacks`),
          still explained on the load's own page (`LoadCaveats` → `PREEXISTING_SENTENCE`),
          and still excluded from the count — it is only no longer marked on the table row. */}
    </>
  )
}
