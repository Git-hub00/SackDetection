/**
 * SAC-52 / SAC-43 · FS-1206: the running counts, on the screen, in numbers you can read
 * across a room — four of them, one per category, all one size.
 *
 * The count existed only burned into the video pixels. That is right for evidence — a
 * saved clip has to carry its own numbers — but it is wrong as the only place: the
 * figure an operator is watching for was rendered at video resolution inside a moving
 * picture, and there was no way to see LOADED and REMOVED separately at all.
 *
 * The number shown is the DURABLE one. It is seeded from the open session's stored
 * counters and then advanced only by `count` messages, which the server publishes after
 * the database commit (FS-305). Nothing here increments optimistically: a count that
 * appeared on screen and was never stored is the failure this whole system exists to
 * avoid, and it would survive until the next page load.
 *
 * Start and End Loading live here too, because a fixed-bed camera cannot see a whole
 * truck and so cannot open a session by itself — somebody has to say when a load
 * begins, and the button was on a screen that no longer exists.
 */

import { useCallback, useState } from 'react'
import { api, type SessionSummary } from '../api/client'
import { useFetch } from '../hooks/useFetch'
import { useLive, useLiveMessages } from '../ws/LiveContext'
import { Button, ErrorNote } from './common'
import { CategoryChecks, words } from './DetectionCategories'

/** One figure. Every category gets the same size, asked for directly by the operator.
 *
 *  Sacks were larger at first, on the UX principle that the number somebody is accountable
 *  for should dominate. With four independently-selectable categories that stops being
 *  true: whoever ticked only People is watching People, and a screen that decided in
 *  advance which figure matters is wrong for every selection except one. Colour still
 *  distinguishes them, and it matches the box drawn on the video. */
function Figure({
  label,
  value,
  tone,
  frame,
}: {
  label: string
  value: number
  tone: string
  frame: string
}) {
  return (
    <div className={`rounded-lg border px-4 py-5 text-center ${frame}`}>
      <p className="text-sm font-semibold uppercase tracking-wider text-inkMuted">{label}</p>
      <p className={`mt-1 font-bold tabular-nums leading-none text-5xl sm:text-6xl ${tone}`}>
        {value}
      </p>
    </div>
  )
}

/** Only the categories being counted get a figure.
 *
 *  A tile reading 0 for a category the AI is not looking at is a lie of the most ordinary
 *  kind: 0 means "none were there", and the truth is "nobody asked". An absent tile
 *  cannot be misread that way, and the checkbox panel directly above says which ones are
 *  off — so the reason for the absence is on the same screen. */
type FigureKey = 'sack' | 'human' | 'vehicle' | 'animal'

/** All four, in one table and one size.
 *
 *  "loaded" for sacks and "seen" for the rest, and the wording is load-bearing: a sack
 *  total counts loading events, a people total counts different individuals who appeared.
 *  Calling both "count" would invite adding them up. */
// SAC-60. `frame` keeps the video's hue; `tone` is its readable sibling.
//
// The tile border and wash are the same colours `overlay.py` draws the boxes in, so the
// figure and its boxes stay visibly the same category. The NUMBER uses the deep variant,
// because on white `animalTint` is 2.94:1 — it fails even the large-text bar, at the one
// place on this screen an operator reads from across a room.
const FIGURES: { key: FigureKey; label: string; tone: string; frame: string }[] = [
  { key: 'sack', label: 'Sacks loaded', tone: 'text-okDeep', frame: 'border-ok/40 bg-ok/10' },
  {
    key: 'human',
    label: 'People seen',
    tone: 'text-personDeep',
    frame: 'border-person/40 bg-person/10',
  },
  {
    key: 'vehicle',
    label: 'Vehicles seen',
    tone: 'text-vehicleDeep',
    frame: 'border-vehicleTint/40 bg-vehicleTint/10',
  },
  {
    key: 'animal',
    label: 'Animals seen',
    tone: 'text-animalDeep',
    frame: 'border-animalTint/40 bg-animalTint/10',
  },
]

/** Every figure key, for the "selection not known yet" fallback below. */
const ALL_KEYS: string[] = FIGURES.map((f) => f.key)

export function LiveCount({
  areaId,
  selected,
  available,
}: {
  areaId: number | null
  /** What is in force right now — the open load's pinned choice, or the counting camera's
   *  setting. Owned by the page so this and the checkbox panel cannot hold two different
   *  answers. `null` means "not known yet". */
  selected: string[] | null
  /** The server's category vocabulary, for the Start-loading prompt. */
  available: string[]
}) {
  const { resyncKey } = useLive()
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  // Refetched on every resync, so a dropped socket cannot leave a stale total on
  // screen: the reconnect re-reads the stored counters rather than resuming a stream
  // of deltas it may have missed part of.
  // `ACTIVE,DEPARTING`, not just ACTIVE: a truck pulling away is still being loaded
  // until the session finalises, and asking only for ACTIVE made the screen flip to
  // "Not counting" and drop the figure mid-departure.
  //
  // `per_page`, not `limit` — `limit` is not a parameter this endpoint has, so it was
  // silently ignored. Harmless here because the list is ordered newest-first, but a
  // parameter that does nothing is a lie about what the request asks for.
  const open = useFetch(
    () => api.sessions({ status: 'ACTIVE,DEPARTING', per_page: 1 }),
    [resyncKey],
  )
  const [live, setLive] = useState<{
    sack: number
    removed: number
    net: number
    human: number
    vehicle: number
    animal: number
  } | null>(null)
  // Which categories are being counted, so a figure is shown only for something actually
  // being looked for. Refetched on resync alongside the session for the same reason: a
  // reconnecting client must not carry a stale idea of what the cameras are doing.
  // Unknown selection falls back to showing EVERY figure, not none.
  //
  // The two failure directions are not equal. Showing a tile for a category nobody is
  // counting displays a 0 that is arguably misleading — but hiding the sack figure while
  // that request is in flight or has failed removes the number the operator is actually
  // watching, mid-load, for a reason nothing on screen explains. A momentary extra zero
  // is recoverable; a blank where the count was is not.
  const counting = selected ?? ALL_KEYS

  const session: SessionSummary | undefined = open.data?.items?.[0]

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'count') {
          // Straight from the message, not `previous + 1`: the server sends the
          // post-commit totals, and adding locally would drift the moment one
          // message is missed.
          setLive({
            sack: message.loaded,
            removed: message.removed,
            net: message.net,
            human: message.human_count,
            vehicle: message.vehicle_count,
            animal: message.animal_count,
          })
        }
        if (message.t === 'session') {
          setLive(null)
          open.reload()
        }
      },
      [open.reload],
    ),
  )

  const shown = FIGURES.filter((figure) => counting.includes(figure.key))

  // Keyed by CATEGORY name, so `FIGURES` can be driven straight off the selection with no
  // second mapping from 'sack' to 'loaded' for one of the four.
  const counts = live ?? {
    sack: session?.loaded_count ?? 0,
    removed: session?.removed_count ?? 0,
    net: session?.net_count ?? 0,
    human: session?.human_count ?? 0,
    vehicle: session?.vehicle_count ?? 0,
    animal: session?.animal_count ?? 0,
  }

  // SAC-42: Start loading asks what to count before it opens the load.
  //
  // A two-step press rather than a modal. The operator is standing at a truck watching a
  // screen, and the thing they came to do is press one button — so the choice appears in
  // place, pre-filled with what the camera is already set to, and confirming is the second
  // press. `null` means the prompt is closed.
  const [asking, setAsking] = useState<string[] | null>(null)

  const act = async (run: () => Promise<unknown>) => {
    setBusy(true)
    setActionError(null)
    try {
      await run()
      setLive(null)
      open.reload()
    } catch (exc) {
      setActionError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="rounded-lg border border-line bg-surfaceMuted p-3">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold text-ink">
          {session ? 'Counting now' : 'Not counting'}
          <span className="ml-2 text-xs font-normal text-inkFaint">
            {session
              ? `load #${session.id}`
              : 'press Start loading when the truck is in position'}
          </span>
        </p>
        {session ? (
          <Button disabled={busy} onClick={() => act(() => api.endSession(session.id))}>
            End loading
          </Button>
        ) : (
          <Button
            tone="primary"
            disabled={busy || areaId === null}
            onClick={() => setAsking(selected ?? available)}
          >
            Start loading
          </Button>
        )}
      </div>

      {asking !== null && (
        <div className="mb-3 space-y-2 rounded-lg border border-info/40 bg-info/10 p-3">
          <p className="text-sm font-semibold text-ink">What should this load count?</p>
          <CategoryChecks
            available={available}
            selected={asking}
            onToggle={(name) =>
              setAsking(
                asking.includes(name) ? asking.filter((c) => c !== name) : [...asking, name],
              )
            }
            idPrefix="start"
          />
          {/* Pinned to the load, so this stays the answer for its whole life even if
              somebody changes the camera halfway through — and so the finished record can
              still say what it was counting. */}
          <p className="text-xs text-inkMuted">
            This choice applies to this load only. The camera's own settings are used for the
            next one.
          </p>
          {/* At least one is required (SAC-43). A load that counts nothing produces an
              empty record while the video looks like it is working, so the button is
              disabled rather than the operator being allowed to start and then wonder why
              no number ever moves. The server refuses it too — a rule enforced only in one
              client is a rule the next client will not have. */}
          {asking.length === 0 && (
            <p className="text-xs font-medium text-warn">
              Tick at least one category — a load has to count something.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              tone="primary"
              disabled={busy || areaId === null || asking.length === 0}
              onClick={() =>
                act(async () => {
                  await api.startSession(areaId as number, asking)
                  setAsking(null)
                })
              }
            >
              {asking.length === 0
                ? 'Start counting'
                : `Start counting ${asking.map((c) => words(c).label).join(', ')}`}
            </Button>
            <Button disabled={busy} onClick={() => setAsking(null)}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      <ErrorNote error={open.error} />
      <ErrorNote error={actionError} />

      {/* One figure: sacks loaded. Asked for directly, and it is the number this
          system exists to produce — three tiles made the reader pick which one to
          believe.

          "Taken back off" appears ONLY when it is not zero. Removals are rare, and a
          permanent zero is noise; but a loaded total of 14 with 2 put back reads as
          "14 are on the truck" unless something says otherwise, and silently letting
          that stand would be the display misleading the person relying on it. So it is
          a small line under the number rather than a tile beside it — present when it
          changes the meaning, absent when it does not. */}
      {/* One grid, every tile the same size. `sm:grid-cols-2` rather than a column count
          computed from how many are selected: a tile that changed width depending on what
          else was ticked would make the figures jump around as an operator experimented,
          and a wide lone tile reads as a different kind of thing from a narrow one. */}
      {shown.length > 0 && (
        <div className="grid gap-2 sm:grid-cols-2">
          {shown.map((figure) => (
            <Figure
              key={figure.key}
              label={figure.label}
              value={counts[figure.key]}
              tone={figure.tone}
              frame={figure.frame}
            />
          ))}
        </div>
      )}

      {/* Only when it is not zero. Removals are rare and a permanent 0 is noise, but 14
          loaded with 2 put back reads as "14 are on the truck" unless something says
          otherwise — and letting that stand would be the display misleading the person
          relying on it. */}
      {counting.includes('sack') && counts.removed > 0 && (
        <p className="mt-2 text-center text-sm text-warn">
          {counts.removed} taken back off — {counts.net} still on the truck
        </p>
      )}

      {counting.length === 0 && (
        <p className="rounded border border-warn/40 bg-warn/15 px-2 py-3 text-center text-sm font-medium text-warn">
          Nothing is selected to count — tick a category below.
        </p>
      )}

      {session?.has_unverified_gap && (
        <p className="mt-2 rounded border border-critical/40 bg-critical/15 px-2 py-1 text-xs font-medium text-critical">
          Part of this load went unwatched — the total may be incomplete.
        </p>
      )}
      {session?.preexisting_sacks && (
        <p className="mt-2 rounded border border-warn/40 bg-warn/15 px-2 py-1 text-xs font-medium text-warn">
          Sacks were already on the truck when this load started. They are not counted.
        </p>
      )}
    </section>
  )
}
