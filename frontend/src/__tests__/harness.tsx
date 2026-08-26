/**
 * Test harness: a fake API, a fake socket, and the providers the screens need.
 *
 * Two rules these tests are written to:
 *
 * * **Assert on what is rendered.** Never on a prop, never on "the mock was called". A
 *   test that a save handler fired proves the handler fired; it does not prove the screen
 *   then showed the stored value, and that is the part an operator sees. Where a request
 *   matters, the assertion is on the SCREEN AFTER the response — plus, where the URL itself
 *   is the behaviour under test (which camera was written to), on the recorded request.
 * * **No live server.** The endpoints in contract §3 are being written concurrently, so
 *   every response here is a fixture shaped to the contract. If the contract and the
 *   backend disagree, these tests fail against the contract, which is the intended
 *   direction.
 */

import { render, type RenderResult } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { vi } from 'vitest'
import type { ReactElement } from 'react'
import type {
  Alert,
  Area,
  Camera,
  ConnectionState,
  LiveHandlers,
  LiveMessage,
  PerCameraCount,
  Reconciled,
  SessionDetail,
  SessionSummary,
} from '../api/client'
import { ToastProvider } from '../components/Toast'
import { SiteProvider } from '../site/SiteProvider'
import { ThemeProvider } from '../theme/ThemeProvider'
import { LiveProvider } from '../ws/LiveContext'

// ── the socket ────────────────────────────────────────────────────────────

export interface FakeSocket {
  emit: (message: LiveMessage) => void
  setState: (state: ConnectionState) => void
  reconnect: () => void
}

export function fakeSocket(): {
  socket: FakeSocket
  connect: (handlers: LiveHandlers) => () => void
} {
  const socket: FakeSocket = { emit: () => {}, setState: () => {}, reconnect: () => {} }
  const connect = (handlers: LiveHandlers) => {
    socket.emit = handlers.onMessage
    socket.setState = handlers.onState
    socket.reconnect = () => {
      handlers.onState('open')
      handlers.onResync()
    }
    handlers.onState('open')
    handlers.onResync()
    handlers.onMessage({
      t: 'hello',
      resync: ['sessions'],
      bring_up_model: false,
      model_version_name: null,
    })
    return () => {}
  }
  return { socket, connect }
}

// ── the API ───────────────────────────────────────────────────────────────

/**
 * Keys are `'/api/areas'` for a GET, or `'POST /api/areas'` for anything else.
 *
 * A function value is called with `(body, search)` — the parsed request body and the query
 * string — and may return a `Refuse` to answer with a status. The query is passed because
 * one path answers several questions here: `/api/sessions` is asked for the open loads and
 * for the finished ones, and a fixture that ignored the filter would put a running load in
 * the history table and call it a pass.
 */
export type ApiRoutes = Record<string, ApiRoute>

/** A fixture: the value to answer with, or a function of the request. Spelled as a union
 *  rather than `unknown` so a handler written inline gets its parameters typed. */
export type ApiRoute =
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  | ((body: any, search: string) => unknown)
  | Refuse
  | Hang
  | object
  | string
  | number
  | boolean
  | null
  | undefined

export class Refuse {
  constructor(
    readonly status: number,
    readonly detail: unknown,
  ) {}
}

/**
 * A request that never answers.
 *
 * A hang is not a failure and it is not an empty result: it is the state a screen is in for the
 * first second of every visit, and for as long as a slow network lasts. It has its own marker
 * because "no data yet" and "no data" are the two things a screen must not confuse.
 */
export class Hang {}

export interface ApiCall {
  method: string
  path: string
  body: unknown
}

export interface FakeApi {
  routes: ApiRoutes
  calls: ApiCall[]
  /** The last body sent to this method+path, parsed. */
  bodyOf: (key: string) => unknown
}

function response(body: unknown, status = 200): Response {
  return {
    ok: status < 400,
    status,
    statusText: status < 400 ? 'OK' : 'Error',
    json: async () => body,
  } as unknown as Response
}

export function fakeApi(routes: ApiRoutes = {}): FakeApi {
  const api: FakeApi = {
    routes: { ...DEFAULT_ROUTES, ...routes },
    calls: [],
    bodyOf: (key) => {
      const [method, path] = key.includes(' ') ? key.split(' ') : ['GET', key]
      return api.calls.filter((call) => call.method === method && call.path === path).at(-1)?.body
    },
  }

  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string | URL, init?: RequestInit) => {
      const path = String(input).split('?')[0]
      const method = init?.method ?? 'GET'
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body
      api.calls.push({ method, path, body })
      const search = String(input).slice(path.length)
      const handler = api.routes[method === 'GET' ? path : `${method} ${path}`]
      const value =
        typeof handler === 'function'
          ? (handler as (b: unknown, s: string) => unknown)(body, search)
          : handler
      if (value instanceof Refuse) return response({ detail: value.detail }, value.status)
      if (value instanceof Hang)
        // Resolves the fetch but never the body, which is what a hanging request looks like to
        // the caller: no data, no error, still loading.
        return { ...response(null), json: () => new Promise<never>(() => {}) } as unknown as Response
      if (value === undefined) return response({ detail: `no fixture for ${method} ${path}` }, 404)
      return response(value)
    }),
  )
  return api
}

// ── fixtures ──────────────────────────────────────────────────────────────

/** Today at a fixed local time, so a test cannot be broken by the hour it runs in. */
export const at = (hhmm: string, daysAgo = 0): string => {
  const [h, m] = hhmm.split(':').map(Number)
  const date = new Date()
  date.setDate(date.getDate() - daysAgo)
  date.setHours(h, m, 0, 0)
  return date.toISOString()
}

/** A timestamp a known number of minutes old, for asserting on an age exactly. */
export const minutesAgo = (n: number): string => new Date(Date.now() - n * 60_000).toISOString()

export const area = (over: Partial<Area> = {}): Area => ({
  id: 1,
  name: 'Main gate',
  note: 'Front weighbridge side',
  auto_sessions_possible: true,
  ...over,
})

export const camera = (over: Partial<Camera> = {}): Camera => ({
  id: 1,
  name: 'Main gate — loading side',
  area_id: 1,
  stream_url: 'rtsp://192.168.1.61/stream1',
  kind: 'RTSP',
  counts_sacks: true,
  is_primary: true,
  status: 'OK',
  below_floor: false,
  analysis_fps: 12,
  banners: [],
  probe: null,
  calibration: null,
  recording_policy: 'ALWAYS',
  recording_retention_days: 30,
  detect_model: null,
  ...over,
})

/**
 * A finished load.
 *
 * `final_count` is ALWAYS derived here the way the server derives it — correction, then the
 * highest per-camera tally, then the net — so a fixture cannot quietly disagree with the rule
 * every screen reads, including when one fixture is built by spreading another. To model a
 * server that disagrees, spread the result and set the field after: `{ ...load(), final_count: 9 }`.
 */
/**
 * One camera's tally on one load.
 *
 * `loaded_count` defaults to the net and `removed_count` to 0 — the ordinary case, where nothing
 * came back off — so a test that cares about removals states them and one that does not is not
 * quietly asserting a coincidence. Both are THIS camera's own figures, never a session total.
 */
export const tally = (over: Partial<PerCameraCount> & { net_count: number }): PerCameraCount => ({
  camera_id: 1,
  camera_name: 'Main gate — loading side',
  loaded_count: over.loaded_count ?? over.net_count + (over.removed_count ?? 0),
  removed_count: 0,
  is_highest: false,
  last_count_at: null,
  ...over,
})

/**
 * A reconciliation, with every field the server sends defaulted.
 *
 * Defaulted rather than spelled out at each use so that adding a field the server sends is
 * one edit here instead of one per fixture. Defaults describe a load where every sack was
 * corroborated and nothing was dropped, so a test that cares about the single-camera share
 * or the dropped margin has to say so — a fixture cannot fall into those states by omission.
 */
export const reconciled = (over: Partial<Reconciled> & { net: number }): Reconciled => ({
  loaded: over.net + (over.removed ?? 0),
  removed: 0,
  corroborated: over.net,
  single_camera: 0,
  dropped: (over.dropped_unconfident ?? 0) + (over.dropped_uncorroborated_remove ?? 0),
  dropped_unconfident: 0,
  dropped_uncorroborated_remove: 0,
  camera_count: 2,
  note: `${over.net} sacks put on, counted once each across 2 cameras.`,
  ...over,
})

export const load = (over: Partial<SessionSummary> = {}): SessionSummary => {
  const row: SessionSummary = {
    id: 1042,
    type: 'LIVE',
    area_id: 1,
    vehicle_label: 'Truck',
    status: 'COMPLETED',
    mode: 'AUTO',
    preexisting_sacks: false,
    loaded_count: 415,
    removed_count: 3,
    net_count: 412,
    corrected_net: null,
    started_at: at('06:12'),
    ended_at: at('06:50'),
    finalized_at: at('06:51'),
    duration_s: 38 * 60,
    last_count_at: at('06:49'),
    alert_count: 0,
    unreviewed_alert_count: 0,
    // `null` by default, so every existing fixture describes a load whose total is whole.
    // A fixture that defaulted this to a sentence would put the short-count mark on every
    // test's load and make the one test that cares about it prove nothing.
    count_integrity: null,
    has_unverified_gap: false,
    final_count: 412,
    ...over,
  }
  return { ...row, final_count: row.corrected_net ?? row.net_count }
}

export const detail = (over: Partial<SessionDetail> = {}): SessionDetail => {
  const row: SessionDetail = {
    ...load(over as Partial<SessionSummary>),
    per_camera: [],
    consolidated: null,
    // `null` by default for the same reason `consolidated` is: an unreconciled load is the
    // ordinary case (one camera, an upload, anything before SAC-117), and a fixture that
    // defaulted to a reconciliation would put a cross-camera figure on every test's load.
    reconciled: null,
    notes: [],
    events: [],
    corrections: [],
    alerts: [],
    gaps: [],
    media: [],
    model_version_name: null,
    bring_up_model: false,
    ...over,
  }
  return {
    ...row,
    // The SERVER's ranking, in the same order: a correction, else the reconciled figure
    // (SAC-117), else the highest per-camera tally, else the session's own net. A fixture
    // that skips a rank hands every test a `final_count` the real API would never send —
    // here it meant a reconciled load's page rendered 40 in the headline beside "42 put on,
    // 0 taken off", which is a contradiction the product does not actually produce.
    final_count:
      row.corrected_net ?? row.reconciled?.net ?? row.consolidated?.count ?? row.net_count,
  }
}

export const page = <T,>(items: T[]) => ({
  items,
  page: { total: items.length, page: 1, per_page: 50 },
})

export const site = (over: Record<string, unknown> = {}) => ({
  site_name: 'Sri Lakshmi Rice Mill',
  auto_start_loads: true,
  clip_retention_days: 30,
  ...over,
})

export const dashboard = (over: Record<string, unknown> = {}) => ({
  date: new Date().toISOString().slice(0, 10),
  sacks_today: 1226,
  loads_finished: 3,
  loads_running: 1,
  busiest_area: { id: 1, name: 'Main gate', loads: 2 },
  week: [
    { day: '2026-08-13', sacks: 1562 },
    { day: '2026-08-14', sacks: 1408 },
    { day: '2026-08-15', sacks: 1598 },
    { day: '2026-08-16', sacks: 1487 },
    { day: '2026-08-17', sacks: 1204 },
    { day: '2026-08-18', sacks: 1352 },
    { day: '2026-08-19', sacks: 1226 },
  ],
  ...over,
})

export const areaToday = (over: Record<string, unknown> = {}) => ({
  sacks_today: 539,
  loads_finished: 2,
  avg_per_load: 206,
  minutes_total: 65,
  week: [
    { day: '2026-08-14', sacks: 330 },
    { day: '2026-08-15', sacks: 284 },
    { day: '2026-08-16', sacks: 298 },
    { day: '2026-08-17', sacks: 232 },
    { day: '2026-08-18', sacks: 340 },
    { day: '2026-08-19', sacks: 539 },
  ],
  ...over,
})

/** Enough for any screen to render without a 404. Individual tests override. */
export const alert = (over: Partial<Alert> = {}): Alert => ({
  id: 7001,
  session_id: null,
  camera_id: 1,
  code: 'CAMERA_OFFLINE',
  severity: 'red',
  message: 'Main gate — loading side has sent nothing since 06:31.',
  // The FS-601 catalogue heading, as the server builds it. A fixture that left this blank
  // would let a component fall back to the raw code and still pass.
  banner: 'Camera Offline — Sack Count May Be Incomplete',
  started_at: at('06:31'),
  ended_at: null,
  evidence_asset_id: null,
  reviewed_at: null,
  extra: null,
  ...over,
})

export const DEFAULT_ROUTES: ApiRoutes = {
  '/api/site': site(),
  '/api/areas': [area()],
  '/api/cameras': [camera()],
  '/api/sessions': page([]),
  '/api/dashboard/today': dashboard({ loads_running: 0 }),
  '/api/areas/1/today': areaToday(),
  // An empty list by default, and NOT absent: without a fixture the strip renders "Alerts
  // could not be read", which is correct behaviour and would put an error banner on every
  // screen in this suite. The default a test should get is a mill with nothing wrong.
  '/api/alerts': [],
}

// ── mounting ──────────────────────────────────────────────────────────────

export function mount(
  ui: ReactElement,
  { route = '/', path }: { route?: string; path?: string } = {},
): { socket: FakeSocket; view: RenderResult } {
  const { socket, connect } = fakeSocket()
  const view = render(
    <ThemeProvider>
      <MemoryRouter initialEntries={[route]}>
        <LiveProvider connect={connect}>
          <SiteProvider>
            <ToastProvider>
              {path ? (
                <Routes>
                  <Route path={path} element={ui} />
                </Routes>
              ) : (
                ui
              )}
            </ToastProvider>
          </SiteProvider>
        </LiveProvider>
      </MemoryRouter>
    </ThemeProvider>,
  )
  return { socket, view }
}
