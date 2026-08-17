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
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <div className="flex min-h-screen">
        <nav className="w-44 shrink-0 border-r border-slate-800 bg-slate-900/50 p-3">
          <p className="mb-4 text-sm font-bold leading-tight">
            Sack Detection
            <span className="block text-[10px] font-normal uppercase tracking-wider text-slate-500">
              counting &amp; analysis
            </span>
          </p>
          <ul className="space-y-1">
            {NAV.map((item) => (
              <li key={item.to}>
                <NavLink
                  to={item.to}
                  className={({ isActive }) =>
                    `flex items-center justify-between rounded px-2 py-1.5 text-sm ${
                      isActive
                        ? 'bg-info/15 font-medium text-info'
                        : 'text-slate-300 hover:bg-slate-800'
                    }`
                  }
                >
                  {item.label}
                </NavLink>
              </li>
            ))}
          </ul>
          <div className="mt-4 border-t border-slate-800 pt-3">
            <StaleBadge state={state} />
          </div>
        </nav>

        <main className="min-w-0 flex-1 space-y-3 p-4">
          <BannerStrip banners={banners} />
          <BringUpBanner active={bringUp} />
          {storageBadge && (
            <div className="rounded border border-warn/50 bg-warn/15 px-3 py-1.5 text-sm text-warn">
              {storageBadge}
            </div>
          )}

          <Routes>
            {/* Upload IS the landing page now; there is no live wall to land on. */}
            <Route path="/" element={<Uploads />} />
            <Route path="/uploads" element={<Uploads />} />
            <Route path="/cameras" element={<CamerasOnly />} />
            {/* Unlisted, and required: an upload's result page. */}
            <Route path="/sessions/:id" element={<SessionDetail />} />
            <Route
              path="*"
              element={<p className="text-sm text-slate-400">That screen does not exist.</p>}
            />
          </Routes>
        </main>
      </div>
    </div>
  )
}
