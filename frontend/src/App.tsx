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
import { Live } from './pages/Live'
import { Grid } from './pages/Grid'
import { History } from './pages/History'
import { SessionDetail } from './pages/SessionDetail'
import { Alerts } from './pages/Alerts'
import { Uploads } from './pages/Uploads'
import { Settings } from './pages/Settings'

const NAV = [
  { to: '/live', label: 'Live' },
  { to: '/grid', label: 'Grid' },
  { to: '/history', label: 'History' },
  { to: '/alerts', label: 'Alerts' },
  { to: '/uploads', label: 'Uploads' },
  { to: '/settings', label: 'Settings' },
]

export function App() {
  const { state, resyncKey, bringUp } = useLive()

  // Two different questions, so two different requests. `active` is "the condition
  // is still happening" and drives the banners; `unreviewed` is "nobody has looked
  // at it" and drives the nav badge. Sharing one request meant marking an alert
  // reviewed deleted the "Camera Offline" banner while the camera was still down.
  const active = useFetch(() => api.alerts({ active: true, limit: 50 }), [resyncKey])
  const unreviewedAlerts = useFetch(() => api.alerts({ unreviewed: true, limit: 50 }), [resyncKey])
  const storage = useFetch(() => api.storage(), [resyncKey])

  useLiveMessages(
    useCallback(
      (message) => {
        if (message.t === 'alert') {
          active.reload()
          unreviewedAlerts.reload()
        }
      },
      [active.reload, unreviewedAlerts.reload],
    ),
  )
  useInterval(() => {
    active.reload()
    unreviewedAlerts.reload()
    storage.reload()
  }, 30_000)

  const unreviewed = unreviewedAlerts.data?.length ?? 0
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
                  {item.label === 'Alerts' && unreviewed > 0 && (
                    <span className="rounded-full bg-warn px-1.5 text-[10px] font-bold text-white">
                      {unreviewed}
                    </span>
                  )}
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
            <Route path="/" element={<Live />} />
            <Route path="/live" element={<Live />} />
            <Route path="/grid" element={<Grid />} />
            <Route path="/history" element={<History />} />
            <Route path="/sessions/:id" element={<SessionDetail />} />
            <Route path="/alerts" element={<Alerts />} />
            <Route path="/uploads" element={<Uploads />} />
            <Route path="/settings" element={<Settings />} />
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
