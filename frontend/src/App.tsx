/**
 * Application shell — UX §3.
 *
 * The shell owns the three things that must be true on *every* screen, so no screen
 * can forget them:
 *
 * 1. The stacked alert banner strip (FS-602), newest first, cleared when the
 *    condition ends.
 * 2. The bring-up badge whenever no model has cleared NFR-204.
 * 3. The storage badge past 80%.
 *
 * Putting these in the shell rather than in each page is the difference between "the
 * operator was told" and "the operator was told on the screens we remembered".
 */

import { NavLink, Route, Routes } from 'react-router-dom'
import { useCallback } from 'react'
import { api } from './api/client'
import { useFetch, useInterval } from './hooks/useFetch'
import { useLive, useLiveMessages } from './ws/LiveContext'
import { BannerStrip, BringUpBanner, StaleBadge } from './components/common'
import { SessionDetail } from './pages/SessionDetail'
import { Uploads } from './pages/Uploads'
import { CamerasOnly } from './pages/Settings'

/**
 * SAC-41: two screens, by request of the product owner — "i only want the upload
 * video and the camera connection feature".
 *
 * Live, Grid, History and Alerts are removed from the dashboard. The BACKEND that
 * serves them is untouched: sessions, count events, alerts and media are what an
 * analysed upload is made of, and its result page reads all four. Deleting them
 * would take the upload feature with them.
 *
 * `/sessions/:id` therefore stays routed but unlisted — it is where an upload's
 * result lives, reached by clicking a finished analysis. That is the "big monitor
 * and values" screen.
 */
const NAV = [
  { to: '/uploads', label: 'Analyse video' },
  { to: '/cameras', label: 'Cameras' },
]

export function App() {
  const { state, resyncKey, bringUp } = useLive()

  // Two different questions, so two different requests. `active` is "the condition
  // is still happening" and drives the banners; `unreviewed` is "nobody has looked
  // at it" and drives the nav badge. Sharing one request meant marking an alert
  // reviewed deleted the "Camera Offline" banner while the camera was still down.
  const active = useFetch(() => api.alerts({ active: true, limit: 50 }), [resyncKey])
  // No unreviewed-alert count is fetched any more: the Alerts screen it badged is
  // gone (SAC-41), and polling an endpoint on an interval to render nothing is the
  // kind of leftover that reads as an oversight rather than a decision. `active` is
  // still fetched — it drives the banner strip, which stays.
  const storage = useFetch(() => api.storage(), [resyncKey])

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'alert') {
          active.reload()
        }
      },
      [active.reload],
    ),
  )
  useInterval(() => {
    active.reload()
    storage.reload()
  }, 30_000)

  const banners = (active.data ?? [])
    // Belt and braces: the server already filters to ended_at IS NULL, and a banner
    // for a condition that has ended belongs in history, not at the top of a screen
    // (FS-602 "banners clear on condition end").
    .filter((alert) => alert.ended_at === null)
    .slice(0, 5)
    .map((alert) => ({
      text: `${alert.code}: ${alert.message}`,
      severity: (alert.severity === 'red' ? 'red' : 'orange') as 'red' | 'orange',
    }))

  const storageBadge =
    storage.data && storage.data.used_pct >= 80
      ? `Storage ${storage.data.used_pct.toFixed(0)}% used`
      : null

  return (
    <div className="min-h-screen bg-surfaceMuted text-ink">
      {/* SAC-60. A masthead, then the two panes.
       *
       *  The old shell put the product name, the nav and the connection state in one
       *  narrow left column, which made the socket badge — the thing that says whether
       *  any number on screen is current — the smallest item on the page. It is in the
       *  masthead now, opposite the title, where it is read before the numbers are. */}
      <header className="sticky top-0 z-10 border-b border-line bg-surface">
        <div className="flex items-center justify-between gap-4 px-4 py-2.5">
          <div className="flex items-baseline gap-2.5">
            <span className="text-base font-semibold tracking-tight">Sack Detection</span>
            <span className="text-[11px] uppercase tracking-wider text-inkFaint">
              counting &amp; video analysis
            </span>
          </div>
          <div className="flex items-center gap-3">
            {storageBadge && (
              <span className="rounded border border-warn/50 bg-warn/15 px-2 py-0.5 text-xs font-medium text-warnDeep">
                {storageBadge}
              </span>
            )}
            <StaleBadge state={state} />
          </div>
        </div>
      </header>

      <div className="flex">
        <nav className="w-48 shrink-0 border-r border-line bg-surface px-2 py-3">
          <ul className="space-y-0.5">
            {NAV.map((item) => (
              <li key={item.to}>
                <NavLink
                  to={item.to}
                  className={({ isActive }) =>
                    // A left rule as well as a fill: the active item has to be findable
                    // without relying on a colour difference alone.
                    `flex items-center justify-between rounded-r border-l-2 px-3 py-2 text-sm ${
                      isActive
                        ? 'border-accent bg-accentSoft font-medium text-accent'
                        : 'border-transparent text-inkMuted hover:bg-surfaceMuted hover:text-ink'
                    }`
                  }
                >
                  {item.label}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>

        <main className="min-w-0 flex-1 space-y-3 p-4">
          <BannerStrip banners={banners} />
          <BringUpBanner active={bringUp} />

          <Routes>
            {/* Upload IS the landing page now; there is no live wall to land on. */}
            <Route path="/" element={<Uploads />} />
            <Route path="/uploads" element={<Uploads />} />
            <Route path="/cameras" element={<CamerasOnly />} />
            {/* Unlisted, and required: an upload's result page. */}
            <Route path="/sessions/:id" element={<SessionDetail />} />
            <Route
              path="*"
              element={<p className="text-sm text-inkMuted">That screen does not exist.</p>}
            />
          </Routes>
        </main>
      </div>
    </div>
  )
}
