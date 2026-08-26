/**
 * The shell: the top bar, the rail, and the screen inside it.
 *
 * Four screens and nothing else, in the order the work happens — Dashboard, Cameras, Loads,
 * then Setup on its own. The rail carries a count beside Cameras and Loads because "how many
 * loads are there" is asked far more often than it is worth a click.
 *
 * There is no dedicated Alerts screen: active conditions get the surface FS-602 gives them,
 * the banner strip on the live view, which is unmissable and does not need a number to be
 * counted from across the room.
 *
 * The three things in the top right are, in order: the theme control, the mill's name with
 * the clock under it, and the initials circle that opens the name editor. They are the same
 * on every screen, so no screen can forget them.
 */

import { useEffect, useRef, useState } from 'react'
import { NavIcon, type NavIconName } from './components/NavIcon'
import { NavLink, Route, Routes, useLocation } from 'react-router-dom'
import { api } from './api/client'
import { SiteName } from './components/SiteName'
import { ThemeControl } from './components/ThemeControl'
import { useFetch, useInterval } from './hooks/useFetch'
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

/** Where the rail's collapsed choice is remembered. Per browser, not per account: it is a
 *  screen-size preference — the operator on the 13" laptop wants the wide live view, the one
 *  on the office monitor wants the labels — and it belongs to the machine, not the person. */
const RAIL_COLLAPSED_KEY = 'rail-collapsed'

/** Read the stored preference, defaulting to expanded.
 *
 *  Wrapped because `localStorage` THROWS rather than returning null in a private window and
 *  wherever site data is blocked. An unreadable preference must leave the rail expanded — the
 *  state every destination is visible in — rather than take the shell down with it. */
function storedCollapsed(): boolean {
  try {
    return window.localStorage.getItem(RAIL_COLLAPSED_KEY) === '1'
  } catch {
    return false
  }
}

function NavItem({
  to,
  icon,
  label,
  count,
  end = false,
  collapsed = false,
}: {
  to: string
  icon: NavIconName
  label: string
  count?: number | null
  end?: boolean
  collapsed?: boolean
}) {
  return (
    // `aria-label` carries the destination when the rail is collapsed and the label text is
    // visually hidden. It must NAME THE COUNT TOO: aria-label overrides the element's
    // contents in the accessible-name computation, so labelling with the bare word would
    // silently drop the count a sighted user still reads beside it — in the expanded rail as
    // well as the collapsed one. The visible text stays a substring of the name (WCAG 2.5.3).
    //
    // `title` only when collapsed: in the expanded rail it would pop a tooltip repeating the
    // word already printed next to the cursor.
    <NavLink
      to={to}
      end={end}
      className="nav-item"
      title={collapsed ? label : undefined}
      aria-label={count !== null && count !== undefined ? `${label}, ${count}` : label}
    >
      <span className="ico">
        <NavIcon name={icon} />
      </span>{' '}
      <span className="nav-label">{label}</span>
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

  const [railCollapsed, setRailCollapsed] = useState(storedCollapsed)

  // Persist on change rather than in the click handler, so the stored value follows the state
  // that actually rendered. Guarded for the same reason the read is: a blocked localStorage
  // must cost the preference, never the shell.
  useEffect(() => {
    try {
      window.localStorage.setItem(RAIL_COLLAPSED_KEY, railCollapsed ? '1' : '0')
    } catch {
      /* preference not persisted; the rail still works for this session */
    }
  }, [railCollapsed])

  const cameras = useFetch(() => api.cameras(), [resyncKey])
  const loads = useFetch(() => api.sessions({ type: 'LIVE', per_page: 1 }), [resyncKey])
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
      <div className={railCollapsed ? 'body rail-is-collapsed' : 'body'}>
        <nav id="rail-nav" className={railCollapsed ? 'rail collapsed' : 'rail'}>
          {/* A real <button> with aria-expanded, not a styled div: the rail is navigation, and
              the control that hides its labels has to be reachable by keyboard and announced
              as a toggle rather than as decoration. */}
          <button
            type="button"
            className="rail-toggle"
            onClick={() => setRailCollapsed((v) => !v)}
            aria-expanded={!railCollapsed}
            aria-controls="rail-nav"
            // Named explicitly rather than from the content: the visible word is "Collapse"
            // in one state and hidden entirely in the other, so leaving the accessible name
            // to the text would rename the control as a side effect of collapsing it.
            aria-label={railCollapsed ? 'Expand menu' : 'Collapse menu'}
            title={railCollapsed ? 'Expand menu' : 'Collapse menu'}
          >
            {/* The arrow alone. The visible word "Collapse" beside it was repeating what
                the arrow says, and it is not needed for a screen reader either: the
                `aria-label` above names the action in both states. */}
            <span className="ico">
              <NavIcon name="chevron" open={!railCollapsed} />
            </span>
          </button>
          <div className="nav-group">
            <div className="nav-heading">Counting</div>
            <NavItem to="/" end icon="dashboard" label="Dashboard" collapsed={railCollapsed} />
            <NavItem
              to="/cameras"
              icon="cameras"
              label="Cameras"
              count={cameras.data?.length ?? null}
              collapsed={railCollapsed}
            />
            <NavItem
              to="/loads"
              icon="loads"
              label="Loads"
              count={loads.data?.page.total ?? null}
              collapsed={railCollapsed}
            />
          </div>
          <div className="nav-group">
            <div className="nav-heading">Setup</div>
            <NavItem to="/settings" icon="settings" label="Settings" collapsed={railCollapsed} />
          </div>
        </nav>
        <main className="main" ref={main}>
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/cameras" element={<Cameras />} />
            <Route path="/cameras/:id" element={<CameraDetail />} />
            <Route path="/loads" element={<Loads />} />
            <Route path="/loads/:id" element={<LoadDetail />} />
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
