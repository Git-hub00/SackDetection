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

function Figure({ label, value, tone }: { label: string; value: number; tone: string }) {
  return (
    <div className="rounded-lg border border-ok/40 bg-ok/10 px-4 py-5 text-center">
      <p className="text-sm font-semibold uppercase tracking-wider text-slate-400">{label}</p>
      <p className={`mt-1 font-bold tabular-nums leading-none text-7xl sm:text-9xl ${tone}`}>
        {value}
      </p>
    </div>
  )
}

export function LiveCount({ areaId }: { areaId: number | null }) {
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
  const [live, setLive] = useState<{ loaded: number; removed: number; net: number } | null>(null)

  const session: SessionSummary | undefined = open.data?.items?.[0]

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'count') {
          // Straight from the message, not `previous + 1`: the server sends the
          // post-commit totals, and adding locally would drift the moment one
          // message is missed.
          setLive({ loaded: message.loaded, removed: message.removed, net: message.net })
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
  }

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
            onClick={() => act(() => api.startSession(areaId as number))}
          >
            Start loading
          </Button>
        )}
      </div>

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
      <Figure label="Sacks loaded" value={counts.loaded} tone="text-ok" />
      {counts.removed > 0 && (
        <p className="mt-2 text-center text-sm text-warn">
          {counts.removed} taken back off — {counts.net} still on the truck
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
