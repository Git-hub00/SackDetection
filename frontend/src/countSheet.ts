/**
 * The count sheet: one load, as a CSV somebody can check against a paper register.
 *
 * Two rules it exists to keep:
 *
 * * **Every row is a real event.** The per-sack lines come from the load's own count events
 *   with the times they actually happened. Nothing is spread evenly across the load's
 *   duration to make the file look complete — a sheet with invented times is a sheet that
 *   would disagree with the video it is supposed to corroborate.
 * * **The header carries the correction.** A sheet printing only the final number would be
 *   a sheet nobody could check against the screen it came from: a corrected 597 and a
 *   counted 597 would be identical on paper.
 * * **And it carries every caveat the screen carries.** This file is the one surface that
 *   LEAVES the building: it is printed, carried to the weighbridge and read hours later by
 *   somebody who cannot go back and check the screen. A caveat the screen shows and the sheet
 *   omits is therefore worse here than anywhere else, and `count_integrity` was omitted —
 *   found by downloading the file, not by reading this comment.
 */

import type { SessionDetail } from './api/client'
import { countNotes, isShort } from './components/Caveats'
import {
  countedByCameras,
  countingEvents,
  countingEventsWithheld,
  dayShort,
  dayIndex,
  hhmm,
  loadCount,
  loadRef,
  putOnTakenOff,
} from './format'

const csvQuote = (value: string): string => `"${value.replace(/"/g, '""')}"`

export function countSheet(load: SessionDetail, pointName: string): string {
  const correction = load.corrections.at(-1)
  const lines = [
    `load,${loadRef(load.id)}`,
    `loading point,${csvQuote(pointName)}`,
    `started,${hhmm(load.started_at)}`,
    `date,${dayShort(dayIndex(load.started_at))}`,
    // What the cameras counted: the winning camera's net on a cross-checked load, not the sum
    // of both. A sheet somebody checks against a gate register cannot print 77 for a truck the
    // screen said took 40.
    `counted,${countedByCameras(load)}`,
    // Withheld rather than printed as the session's own pair, which on a cross-checked load
    // is both cameras added together: the very "77 for a truck that took 40" this header
    // exists to avoid. `null` would render as the word null in a CSV somebody reads beside a
    // gate register, so the absence is spelled out.
    ...(putOnTakenOff(load).loaded === null
      ? ['put on,not recorded', 'taken off,not recorded']
      : [
          `put on,${putOnTakenOff(load).loaded}`,
          `taken off,${putOnTakenOff(load).removed}`,
        ]),
    ...(correction
      ? [
          `corrected to,${correction.corrected_net}`,
          `corrected by,${csvQuote(`${correction.actor} at ${hhmm(correction.created_at)}`)}`,
          `why,${csvQuote(correction.reason ?? '')}`,
        ]
      : []),
    // What the count covers, where that is not the whole load. In the header for the same
    // reason the correction is: a sheet that printed only the figure would be a sheet nobody
    // could check against the load it came from.
    ...(load.has_unverified_gap ? ['footage,some is missing'] : []),
    ...(load.preexisting_sacks ? ['truck on arrival,already had sacks'] : []),
    // Whether the count could be attempted at all. A sheet printing `final count,0` beside
    // a gate register that says 9, with nothing to say the system never had a truck bed to
    // count onto, is the same silence this project exists to refuse — in the one file the
    // mill checks by hand. The server's own sentence, so the sheet and the screen cannot
    // word one fact two ways.
    ...countNotes(load).map((note) => `about this count,${csvQuote(note.message)}`),
    // Whether the figure below is SHORT — FS-305, and the gap a reviewer found by actually
    // downloading this file. `Caveats.tsx` asserted that "the table, the load's page, the
    // camera screen and the downloaded count sheet all say the same thing", and for a load
    // whose page read "5 sacks… Check it against the weighbridge" this file said
    // `final count,118` and nothing else. The one surface with no caveat was the sheet
    // somebody carries TO the weighbridge — the only one of the four that leaves the screen,
    // gets printed, and is read hours later by a person who cannot go back and look.
    //
    // Above `final count` and in the same `about this count` channel as the coverage note,
    // because a caveat under the number is a caveat somebody has already used the number
    // without. The server's sentence verbatim, for the reason every other line here is: the
    // sheet and the screen must not word one fact two ways, and the count of lost sacks is
    // part of the wording.
    ...(isShort(load) ? [`about this count,${csvQuote(load.count_integrity as string)}`] : []),
    `final count,${loadCount(load)}`,
    '',
    'sack_number,time,what',
  ]

  let number = 0
  // The winning camera's events on a cross-checked load, not every camera's — and none at
  // all where that camera's rows cannot be squared with its own tally, see `countingEvents`.
  // The header above says `put on,42`; numbering sacks 1 to 79 below it would hand somebody
  // a sheet that disagrees with its own header and with the gate register it exists to be
  // checked against.
  const rows = countingEvents(load).filter(
    (event) => event.type === 'LOAD' || event.type === 'REMOVE',
  )
  for (const event of rows) {
    if (event.type === 'LOAD') {
      number += 1
      lines.push(`${number},${hhmm(event.ts)},put on`)
    } else {
      lines.push(`-,${hhmm(event.ts)},taken off`)
    }
  }
  // Said rather than left blank: an empty section reads as a broken export, and WHICH of
  // these two happened is a fact about this load worth carrying in the file.
  //
  // They are different facts. The second is not "the rows were lost": they are in the log,
  // there are simply more or fewer of them under the counting camera's name than that camera
  // says it counted, so nothing here can be shown to be this truck's. A numbered list that
  // might be another camera's — in the file whose purpose is to be checked against a paper
  // register — is the one thing this section must not contain, so it contains none.
  if (countingEventsWithheld(load))
    lines.push(
      '-,-,the per-sack rows kept for this load do not match the totals above and are not listed',
    )
  else if (rows.length === 0) lines.push('-,-,no per-sack rows were kept for this load')

  return `${lines.join('\n')}\n`
}

/** Hand a file to the browser. One place, so every download names its file the same way. */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.append(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 5_000)
}
