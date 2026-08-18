/**
 * SAC-52: the running count, on the screen, in numbers you can read across a room.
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

/** One figure. `big` is reserved for sacks — the number this system exists to produce
 *  and the one an operator is accountable for (UX principle 1). Making all four the same
 *  size would leave the reader to decide which matters, which is a decision the screen
 *  should already have made. */
function Figure({
  label,
  value,
  tone,
  frame,
  big = false,
}: {
  label: string
  value: number
  tone: string
  frame: string
  big?: boolean
}) {
  return (
    <div className={`rounded-lg border px-4 py-5 text-center ${frame}`}>
      <p className="text-sm font-semibold uppercase tracking-wider text-slate-400">{label}</p>
      <p
        className={`mt-1 font-bold tabular-nums leading-none ${
          big ? 'text-7xl sm:text-9xl' : 'text-4xl sm:text-5xl'
        } ${tone}`}
      >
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
type PresenceKey = 'human' | 'vehicle' | 'animal'

const PRESENCE: { key: PresenceKey; label: string; tone: string; frame: string }[] = [
  { key: 'human', label: 'People seen', tone: 'text-person', frame: 'border-person/40 bg-person/10' },
  {
    key: 'vehicle',
    label: 'Vehicles seen',
    tone: 'text-vehicleTint',
    frame: 'border-vehicleTint/40 bg-vehicleTint/10',
  },
  {
    key: 'animal',
    label: 'Animals seen',
    tone: 'text-animalTint',
    frame: 'border-animalTint/40 bg-animalTint/10',
  },
]

/** Every figure key, for the "selection not known yet" fallback above. */
const ALL_KEYS: string[] = ['sack', ...PRESENCE.map((p) => p.key)]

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
    loaded: number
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
            loaded: message.loaded,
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

  const counts = live ?? {
    loaded: session?.loaded_count ?? 0,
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
    <section className="rounded-lg border border-slate-800 bg-slate-950 p-3">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold text-slate-100">
          {session ? 'Counting now' : 'Not counting'}
          <span className="ml-2 text-xs font-normal text-slate-500">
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
          <p className="text-sm font-semibold text-slate-100">What should this load count?</p>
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
          <p className="text-xs text-slate-400">
            This choice applies to this load only. The camera's own settings are used for the
            next one.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              tone="primary"
              disabled={busy || areaId === null}
              onClick={() =>
                act(async () => {
                  await api.startSession(areaId as number, asking)
                  setAsking(null)
                })
              }
            >
              Start counting {asking.length === 0 ? 'nothing' : asking.map((c) => words(c).label).join(', ')}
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
      {counting.includes('sack') && (
        <>
          <Figure
            label="Sacks loaded"
            value={counts.loaded}
            tone="text-ok"
            frame="border-ok/40 bg-ok/10"
            big
          />
          {counts.removed > 0 && (
            <p className="mt-2 text-center text-sm text-warn">
              {counts.removed} taken back off — {counts.net} still on the truck
            </p>
          )}
        </>
      )}

      {/* "seen", not "counted", and it is the whole point of the wording. A sack total is
          a number of loading events; a people total is a number of different individuals
          who appeared. Labelling both "count" would invite adding them up. */}
      {PRESENCE.some((p) => counting.includes(p.key)) && (
        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          {PRESENCE.filter((p) => counting.includes(p.key)).map((p) => (
            <Figure
              key={p.key}
              label={p.label}
              value={counts[p.key]}
              tone={p.tone}
              frame={p.frame}
            />
          ))}
        </div>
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
