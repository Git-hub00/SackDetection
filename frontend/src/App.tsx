/**
 * The shell: the top bar, the rail, and the screen inside it.
 *
 * Five screens and nothing else, in the order the work happens — Dashboard, Cameras, Loads,
 * Alerts, then Setup on its own. The rail carries a count beside Cameras and Loads because
 * "how many loads are there" is asked far more often than it is worth a click.
 *
 * **Alerts is FS-701's screen 5 and it carries the unreviewed count** — `ux-design.md` §3:
 * "Alerts (badge: unreviewed count)". FS-602 words its badge as a count of ACTIVE alerts;
 * this one counts what the screen it opens actually holds, and that is the deliberate
 * reading. A badge showing 1 that leads to an empty queue — an active condition somebody
 * has already ticked — is a badge that lies about its own destination, and `system.py`
 * already carries the scar from answering one of these two questions with the other. The
 * active conditions get the surface FS-602 gives them: the banner strip on the live view,
 * which is unmissable and does not need a number to be counted from across the room.
 *
 * The three things in the top right are, in order: the theme control, the mill's name with
 * the clock under it, and the initials circle that opens the name editor. They are the same
 * on every screen, so no screen can forget them.
 */

import { useEffect, useRef } from 'react'
import { NavLink, Route, Routes, useLocation } from 'react-router-dom'
import { api } from './api/client'
import { SiteName } from './components/SiteName'
import { ThemeControl } from './components/ThemeControl'
import { useUnreviewedAlerts } from './hooks/useAlerts'
import { useFetch, useInterval } from './hooks/useFetch'
import { Alerts } from './pages/Alerts'
import { Cameras } from './pages/Cameras'
import { CameraDetail } from './pages/CameraDetail'
import { Dashboard } from './pages/Dashboard'
import { LoadDetail } from './pages/LoadDetail'
import { Loads } from './pages/Loads'
import { Settings } from './pages/Settings'
import { useLive } from './ws/LiveContext'

/** How often the rail's counts are re-read. They are a convenience, not a figure anybody
 *  acts on, so they cost one request a minute rather than a poll per screen. */
const RAIL_POLL_MS = 60_000

function NavItem({
  to,
  icon,
  label,
  count,
  end = false,
}: {
  to: string
  icon: string
  label: string
  count?: number | null
  end?: boolean
}) {
  return (
    <NavLink to={to} end={end} className="nav-item">
      <span className="ico">{icon}</span> {label}
      {/* No count is rendered rather than a 0 while it is unknown: an installation with no
          cameras and one whose camera list failed to load are different situations. */}
      {count !== null && count !== undefined && <span className="nav-count num">{count}</span>}
    </NavLink>
  )
}

export function App() {
  const { resyncKey } = useLive()
  const location = useLocation()
  const main = useRef<HTMLElement>(null)

  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const loads = useFetch(() => api.sessions({ type: 'LIVE', per_page: 1 }), [resyncKey])
  // The queue is polled and pushed by the hook itself, so the rail's badge moves without
  // waiting for RAIL_POLL_MS below. It is the one rail count that is not a convenience: a
  // flag nobody has read is the thing this badge exists to stop being invisible.
  const queue = useUnreviewedAlerts()
  useInterval(() => {
    cameras.reload()
    loads.reload()
  }, RAIL_POLL_MS)

  // A new screen starts at the top. Following a link from the bottom of the Loads table and
  // landing halfway down a load's page reads as a rendering fault.
  useEffect(() => {
    // `scrollTop`, not `scrollTo`: the property is what every browser implements on an
    // element, and it is what a test environment implements too.
    if (main.current) main.current.scrollTop = 0
  }, [location.pathname])

  return (
    <div className="shell">
      <header className="topbar">
        <span className="logo">
          <span className="logo-mark">◧</span> Sack Count
        </span>
        <div className="topbar-right">
          <ThemeControl />
          <SiteName />
        </div>
      </header>
      <div className="body">
        <nav className="rail">
          <div className="nav-group">
            <div className="nav-heading">Counting</div>
            <NavItem to="/" end icon="▤" label="Dashboard" />
            <NavItem to="/cameras" icon="◉" label="Cameras" count={cameras.data?.length ?? null} />
            <NavItem to="/loads" icon="▦" label="Loads" count={loads.data?.page.total ?? null} />
            {/* No count while the queue is unknown, and 0 is a real answer that is worth
                showing: "nothing to look at" is a fact an operator wants, and it is not the
                same as a failed read. `NavItem` already renders 0 and withholds null. */}
            <NavItem
              to="/alerts"
              icon="⚠"
              label="Alerts"
              count={queue.data === null ? null : queue.data.length}
            />
          </div>
          <div className="nav-group">
            <div className="nav-heading">Setup</div>
            <NavItem to="/settings" icon="⚙" label="Settings" />
          </div>
        </nav>
        <main className="main" ref={main}>
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/cameras" element={<Cameras />} />
            <Route path="/cameras/:id" element={<CameraDetail />} />
            <Route path="/loads" element={<Loads />} />
            <Route path="/loads/:id" element={<LoadDetail />} />
            <Route path="/alerts" element={<Alerts />} />
            <Route path="/settings" element={<Settings />} />
            <Route
              path="*"
              element={
                <div className="page">
                  <div className="empty">That screen does not exist.</div>
                </div>
              }
            />
          </Routes>
        </main>
      </div>
    </div>
  )
}
