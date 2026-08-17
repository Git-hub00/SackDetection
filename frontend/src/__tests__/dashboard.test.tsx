/**
 * Dashboard tests.
 *
 * These are deliberately not "does the component render" tests. Every case here
 * asserts one of the properties that stop this dashboard from presenting a wrong or
 * unverified count as a good one:
 *
 * * a lost socket makes the screen look stale rather than current,
 * * a reconnect refetches instead of resuming a stream of deltas,
 * * a correction never hides the AI's own figure,
 * * a missing-video period is stated on the session that contains it,
 * * an unvalidated model keeps its banner,
 * * an oversized file is refused with the exact FS-801 wording,
 * * a degraded camera tile says the picture is frozen and when.
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactElement } from 'react'
import { LiveProvider, SILENCE_TIMEOUT_MS } from '../ws/LiveContext'
import type { ConnectionState, LiveHandlers, LiveMessage } from '../api/client'
import { BRING_UP_TEXT } from '../components/common'
import { CameraTile } from '../components/CameraTile'
import { CalibrationEditor } from '../components/CalibrationEditor'
import { SessionDetail } from '../pages/SessionDetail'
import { History } from '../pages/History'
import { Alerts } from '../pages/Alerts'
import { Uploads, TOO_LARGE } from '../pages/Uploads'
import { Settings } from '../pages/Settings'
import { Live } from '../pages/Live'
import { App } from '../App'

// ── Fake socket ────────────────────────────────────────────────────────────

interface Socket {
  emit: (message: LiveMessage) => void
  setState: (state: ConnectionState) => void
  reconnect: () => void
  resyncs: number
}

function fakeSocket(): { socket: Socket; connect: (handlers: LiveHandlers) => () => void } {
  const socket: Socket = {
    emit: () => {},
    setState: () => {},
    reconnect: () => {},
    resyncs: 0,
  }
  const connect = (handlers: LiveHandlers) => {
    socket.emit = handlers.onMessage
    socket.setState = handlers.onState
    socket.reconnect = () => {
      socket.resyncs += 1
      handlers.onState('open')
      handlers.onResync()
    }
    handlers.onState('open')
    handlers.onResync()
    socket.resyncs += 1
    handlers.onMessage({
      t: 'hello',
      resync: ['sessions'],
      bring_up_model: false,
      model_version_name: 'sack-detector-v1',
    })
    return () => {}
  }
  return { socket, connect }
}

/** `path` must be given when the component reads route params (useParams). */
function mount(ui: ReactElement, route = '/', path?: string): Socket {
  const { socket, connect } = fakeSocket()
  render(
    <MemoryRouter initialEntries={[route]}>
      <LiveProvider connect={connect}>
        {path ? (
          <Routes>
            <Route path={path} element={ui} />
          </Routes>
        ) : (
          ui
        )}
      </LiveProvider>
    </MemoryRouter>,
  )
  return socket
}

// ── Fake API ───────────────────────────────────────────────────────────────

const SESSION = {
  id: 7,
  type: 'LIVE',
  area_id: 1,
  vehicle_label: 'Vehicle 3',
  status: 'COMPLETED',
  mode: 'AUTO',
  preexisting_sacks: true,
  loaded_count: 42,
  removed_count: 2,
  net_count: 40,
  corrected_net: null as number | null,
  started_at: '2026-08-14T09:00:00Z',
  ended_at: '2026-08-14T09:40:00Z',
  finalized_at: '2026-08-14T09:41:00Z',
  alert_count: 1,
  unreviewed_alert_count: 1,
}

const DETAIL = {
  ...SESSION,
  notes: [{ kind: 'BLIND_WINDOW', message: 'unwatched for 14 s', at: '2026-08-14T09:20:00Z' }],
  events: [
    {
      id: 1,
      camera_id: 1,
      track_id: 5,
      vehicle_label: 'Vehicle 3',
      type: 'LOAD' as const,
      source: 'PRIMARY',
      ts: '2026-08-14T09:05:00Z',
      confidence: 0.93,
      evidence_asset_id: null,
      video_ts: 95,
    },
  ],
  corrections: [],
  alerts: [
    {
      id: 11,
      session_id: 7,
      camera_id: 1,
      code: 'UNCERTAIN_CROSSING',
      severity: 'orange',
      message: 'ambiguous crossing at the tailgate',
      started_at: '2026-08-14T09:06:00Z',
      ended_at: null,
      evidence_asset_id: 99,
      reviewed_at: null,
    },
  ],
  gaps: [
    {
      id: 3,
      camera_id: 1,
      started_at: '2026-08-14T09:19:50Z',
      ended_at: '2026-08-14T09:20:04Z',
      status: 'UNRECOVERED',
    },
  ],
  media: [],
  model_version_name: 'sack-detector-v1',
  bring_up_model: false,
}

const CAMERA = {
  id: 1,
  name: 'Bay 1 north',
  area_id: 1,
  stream_url: 'rtsp://cam/1',
  is_primary: true,
  status: 'OK' as const,
  below_floor: false,
  probe: { fps: 12 },
  calibration: null,
  recording_policy: 'OFF',
  recording_retention_days: null,
}

const routes: Record<string, unknown> = {}

function json(body: unknown, status = 200) {
  return {
    ok: status < 400,
    status,
    statusText: 'OK',
    json: async () => body,
  } as unknown as Response
}

beforeEach(() => {
  Object.assign(routes, {
    '/api/areas': [{ id: 1, name: 'Bay 1', auto_sessions_possible: true }],
    '/api/cameras': [CAMERA],
    '/api/sessions': { items: [SESSION], page: { total: 1, page: 1, per_page: 25 } },
    '/api/sessions/7': DETAIL,
    '/api/alerts': DETAIL.alerts,
    '/api/uploads': [],
    '/api/health': {
      cameras: [
        { id: 1, name: 'Bay 1 north', status: 'OK', below_floor: false, fps: 12, lag_ms: 80, banners: [] },
      ],
      db: true,
      redis: true,
      gpu: null,
      model_version_name: 'sack-detector-v1',
      bring_up_model: false,
    },
    '/api/storage': {
      used_pct: 41.2,
      total_bytes: 1024 ** 4,
      free_bytes: 600 * 1024 ** 3,
      by_kind: { UPLOAD_SRC: 1024 ** 3 },
      level: 'OK',
    },
    '/api/models': [],
  })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = String(input)
      const path = url.split('?')[0]
      if (init?.method && init.method !== 'GET') {
        const handler = routes[`${init.method} ${path}`]
        if (typeof handler === 'function') return json((handler as (b?: string) => unknown)(init.body as string))
        return json(handler ?? {}, handler === undefined ? 404 : 200)
      }
      const body = routes[path]
      return body === undefined ? json({ detail: 'not found' }, 404) : json(body)
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

// ── Staleness & resync ─────────────────────────────────────────────────────

describe('honesty about staleness', () => {
  it('says figures are stale when the socket closes', async () => {
    const socket = mount(<Live />, '/live')
    await screen.findByText('Vehicle 3 · Bay 1')
    expect(screen.queryByText(/figures are stale/)).not.toBeInTheDocument()

    socket.setState('closed')
    expect(await screen.findByText('Disconnected — figures are stale')).toBeInTheDocument()
  })

  it('distinguishes reconnecting from disconnected', async () => {
    const socket = mount(<Live />, '/live')
    await screen.findByText('Vehicle 3 · Bay 1')
    socket.setState('connecting')
    expect(await screen.findByText(/Reconnecting — figures may be stale/)).toBeInTheDocument()
  })

  it('says figures are stale when the socket is open but has gone quiet', async () => {
    // The case `readyState` cannot see, and the one that actually happened: the
    // message bus restarted, thirteen counts were published, none arrived, and every
    // dashboard kept rendering its last number as current with no badge at all. An
    // open socket delivering nothing is indistinguishable from a healthy one until
    // something measures the silence.
    vi.useFakeTimers()
    try {
      const socket = mount(<Live />, '/live')
      await vi.advanceTimersByTimeAsync(0)
      expect(screen.queryByText(/stale/)).not.toBeInTheDocument()

      // The socket never closes and never errors. It simply stops.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(SILENCE_TIMEOUT_MS + 1_000)
      })
      expect(screen.getByText('No updates received — figures are stale')).toBeInTheDocument()

      // And it clears again the moment anything arrives, including a bare ping.
      await act(async () => {
        socket.emit({ t: 'ping', ts: '2026-08-14T12:00:00Z' })
      })
      expect(screen.queryByText(/No updates received/)).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('re-reads the cameras on a timer so a dead worker cannot stay green', async () => {
    // Live is the default screen and was the only one without this. A worker that
    // dies publishes no `camera` message, so nothing pushed — the dot stayed green
    // and the count stayed frozen indefinitely. `/api/cameras` reports OFFLINE when
    // no worker has beaten recently, so re-reading it is the whole fix.
    vi.useFakeTimers()
    try {
      mount(<Live />, '/live')
      await vi.advanceTimersByTimeAsync(0)
      const before = (fetch as unknown as { mock: { calls: unknown[][] } }).mock.calls.filter(
        (call) => String(call[0]).includes('/api/cameras'),
      ).length

      await act(async () => {
        await vi.advanceTimersByTimeAsync(16_000)
      })

      const after = (fetch as unknown as { mock: { calls: unknown[][] } }).mock.calls.filter(
        (call) => String(call[0]).includes('/api/cameras'),
      ).length
      expect(after).toBeGreaterThan(before)
    } finally {
      vi.useRealTimers()
    }
  })

  it('refetches on reconnect rather than resuming deltas (FS-707)', async () => {
    const socket = mount(<History />, '/history')
    await screen.findByText('Vehicle 3')
    const before = (fetch as unknown as { mock: { calls: unknown[] } }).mock.calls.length

    socket.reconnect()

    await waitFor(() =>
      expect(
        (fetch as unknown as { mock: { calls: unknown[] } }).mock.calls.length,
      ).toBeGreaterThan(before),
    )
  })

  it('fetches a session it has never seen instead of rendering the delta alone', async () => {
    const socket = mount(<Live />, '/live')
    await screen.findByText('Vehicle 3 · Bay 1')
    const before = (fetch as unknown as { mock: { calls: unknown[] } }).mock.calls.length

    socket.emit({
      t: 'count',
      session_id: 999, // not in the fetched list
      vehicle: 'Vehicle 9',
      loaded: 1,
      removed: 0,
      net: 1,
      event: 'LOAD',
      ts: '2026-08-14T10:00:00Z',
    })

    await waitFor(() =>
      expect(
        (fetch as unknown as { mock: { calls: unknown[] } }).mock.calls.length,
      ).toBeGreaterThan(before),
    )
    // And it must not have invented a card for a session it knows nothing about.
    expect(screen.queryByText('Vehicle 9')).not.toBeInTheDocument()
  })
})

// ── Counts and their caveats ───────────────────────────────────────────────

describe('a count never appears without its caveats', () => {
  it('keeps the AI net visible beside a correction (BR-23)', async () => {
    routes['/api/sessions/7'] = { ...DETAIL, corrected_net: 38 }
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')

    const aiNet = await screen.findByText('AI net')
    expect(aiNet.nextElementSibling).toHaveTextContent('40')
    const corrected = screen.getByText('Corrected net')
    expect(corrected.nextElementSibling).toHaveTextContent('38')
    expect(screen.getByText(/unchanged and kept for audit/i)).toBeInTheDocument()
  })

  it('states the missing-video period on the session that contains it', async () => {
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByText(/Unverified \/ Missing Video/)).toBeInTheDocument()
    expect(screen.getByText(/may not be counted/i)).toBeInTheDocument()
  })

  it('surfaces session notes that explain an odd count', async () => {
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByText('BLIND_WINDOW')).toBeInTheDocument()
    expect(screen.getByText('unwatched for 14 s')).toBeInTheDocument()
  })

  it('flags pre-existing sacks on the live card (FS-306)', async () => {
    routes['/api/sessions'] = {
      items: [{ ...SESSION, status: 'ACTIVE' }],
      page: { total: 1, page: 1, per_page: 25 },
    }
    mount(<Live />, '/live')
    expect(await screen.findByText(/Pre-existing sacks detected: Yes/)).toBeInTheDocument()
  })

  it('shows the corrected figure alongside the original in history', async () => {
    routes['/api/sessions'] = {
      items: [{ ...SESSION, corrected_net: 38 }],
      page: { total: 1, page: 1, per_page: 25 },
    }
    mount(<History />, '/history')
    const row = (await screen.findByText('Vehicle 3')).closest('tr')!
    const netCell = within(row).getByText(/→ 38/).closest('td')!
    // Both figures in one cell: the AI's net is not replaced by the correction.
    expect(netCell.textContent).toContain('40')
    expect(netCell.textContent).toContain('38')
  })

  it('flags an incomplete count in the history list, not only on the detail page', async () => {
    // FS-1103/BR-19 in the place it is actually read. History is scanned, not
    // opened row by row, so a session that went unwatched mid-load must not render
    // identically to one that was watched end to end — otherwise the number reads
    // as verified when nothing verified it.
    routes['/api/sessions'] = {
      items: [
        { ...SESSION, id: 7, has_unverified_gap: true },
        { ...SESSION, id: 8, vehicle_label: 'Vehicle 4', has_unverified_gap: false },
      ],
      page: { total: 2, page: 1, per_page: 25 },
    }
    mount(<History />, '/history')

    const flagged = (await screen.findByText('Vehicle 3')).closest('tr')!
    expect(within(flagged).getByText(/unverified \/ missing video/i)).toBeInTheDocument()
    const clean = screen.getByText('Vehicle 4').closest('tr')!
    expect(within(clean).queryByText(/unverified \/ missing video/i)).toBeNull()
  })

  it('keeps the bring-up banner up when the model is not validated', async () => {
    const { socket, connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/live']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    socket.emit({
      t: 'hello',
      resync: [],
      bring_up_model: true,
      model_version_name: 'synthetic-bringup',
    })
    expect(await screen.findByText(BRING_UP_TEXT)).toBeInTheDocument()
  })

  it('defaults to bring-up before the server has said otherwise', () => {
    // The cautious default: an unanswered socket must not read as a validated model.
    render(
      <MemoryRouter initialEntries={['/live']}>
        <LiveProvider connect={() => () => {}}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    expect(screen.getByText(BRING_UP_TEXT)).toBeInTheDocument()
  })
})

// ── Degradation is visible ─────────────────────────────────────────────────

describe('degradation is visible', () => {
  it('copies the last frame to a canvas and stamps it, once a live feed drops', async () => {
    // jsdom has no real decoder, so the capture is driven by stubbing what the
    // component reads: a decoded size and a 2d context.
    const stream = document.createElement('img')
    Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', {
      configurable: true,
      value: 640,
    })
    Object.defineProperty(HTMLImageElement.prototype, 'naturalHeight', {
      configurable: true,
      value: 360,
    })
    const drawImage = vi.fn()
    HTMLCanvasElement.prototype.getContext = vi.fn(() => ({ drawImage })) as never
    void stream

    const { rerender } = render(<CameraTile id={1} name="Bay 1 north" status="OK" />)
    expect(screen.getByRole('img').getAttribute('src')).toContain('/stream/1.mjpeg')

    rerender(<CameraTile id={1} name="Bay 1 north" status="OFFLINE" />)

    expect(screen.getByText('Camera offline')).toBeInTheDocument()
    // A frozen frame with no timestamp is indistinguishable from a live one.
    expect(await screen.findByText(/^frozen /)).toBeInTheDocument()
    // And the frame itself must SURVIVE. Asserting only the label would pass while
    // the tile went black, which is what UX §4.2 asks it not to do.
    expect(drawImage).toHaveBeenCalled()
    expect(screen.getByLabelText('Last frame from Bay 1 north')).toBeVisible()
  })

  it('does not claim a frozen frame when the copy produced nothing', () => {
    // Nothing was ever decoded, so there is no last frame to show. Stamping a
    // freeze time here would assert the camera was working at that moment.
    Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', {
      configurable: true,
      value: 0,
    })
    render(<CameraTile id={1} name="Bay 1 north" status="OFFLINE" />)
    expect(screen.getByText('no frame received')).toBeInTheDocument()
    expect(screen.getByText('no picture available')).toBeInTheDocument()
    expect(screen.queryByText(/^frozen /)).not.toBeInTheDocument()
  })

  it('shows poor-view text rather than a plain black tile', () => {
    render(<CameraTile id={1} name="Bay 1" status="POOR_VIEW" />)
    expect(screen.getByText(/Poor view — counts may be incomplete/)).toBeInTheDocument()
  })

  it('carries the below-floor badge', () => {
    render(<CameraTile id={1} name="Bay 1" status="OK" belowFloor />)
    expect(screen.getByText('BELOW FLOOR')).toBeInTheDocument()
  })

  it('gives camera status as text as well as colour', () => {
    render(<CameraTile id={1} name="Bay 1" status="OK" />)
    // WCAG AA: colour alone cannot be the carrier.
    expect(screen.getByText('OK')).toBeInTheDocument()
  })
})

// ── Uploads ────────────────────────────────────────────────────────────────

describe('uploads', () => {
  it('refuses an oversized file client-side with the exact FS-801 string', async () => {
    mount(<Uploads />, '/uploads')
    const picker = document.querySelector('input[type=file]') as HTMLInputElement
    const big = new File(['x'], 'huge.mp4', { type: 'video/mp4' })
    Object.defineProperty(big, 'size', { value: 3 * 1024 * 1024 * 1024 })

    await userEvent.upload(picker, big)

    expect(await screen.findByText(TOO_LARGE)).toBeInTheDocument()
    expect(TOO_LARGE).toBe('File exceeds the 2 GB limit')
    // Refused before any request: the browser must not send 3 GB to learn this.
    const posts = (fetch as unknown as { mock: { calls: [string, RequestInit?][] } }).mock.calls
    expect(posts.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
  })

  it('names the preempted state the way NFR-105 describes it', async () => {
    routes['/api/uploads'] = [
      {
        id: 4,
        filename: 'yard.mp4',
        size_bytes: 1024,
        status: 'PREEMPTED',
        progress: 0.4,
        error: null,
        total_frames: 900,
        session_id: null,
        created_at: '2026-08-14T09:00:00Z',
        eta_seconds: null,
      },
    ]
    mount(<Uploads />, '/uploads')
    expect(await screen.findByText('Processing (yielding to live)')).toBeInTheDocument()
    // A dash, not a fabricated number, when the ETA is unknown.
    expect(screen.getByText('ETA —')).toBeInTheDocument()
  })

  it('keeps queueing after one file is refused', async () => {
    const posted: string[] = []
    routes['POST /api/uploads'] = () => {
      posted.push('one')
      return { ...(routes['/api/uploads'] as unknown[])[0] ?? { id: 1 } }
    }
    routes['/api/uploads'] = []
    mount(<Uploads />, '/uploads')
    const picker = document.querySelector('input[type=file]') as HTMLInputElement

    const big = new File(['x'], 'huge.mp4', { type: 'video/mp4' })
    Object.defineProperty(big, 'size', { value: 3 * 1024 * 1024 * 1024 })
    const ok = new File(['y'], 'fine.mp4', { type: 'video/mp4' })
    Object.defineProperty(ok, 'size', { value: 2048 })

    await userEvent.upload(picker, [big, ok])

    expect(await screen.findByText(TOO_LARGE)).toBeInTheDocument()
    await waitFor(() => expect(posted.length).toBe(1))
  })

  // FS-804: which camera shot the footage decides the counting region the analysis
  // runs with. On a camera whose bed was traced by hand it is the difference
  // between the right number and a confident zero, so it has to reach the request.

  it('sends no camera when the operator picks none', async () => {
    const bodies: FormData[] = []
    routes['POST /api/uploads'] = (body?: unknown) => {
      bodies.push(body as FormData)
      return { id: 1 }
    }
    routes['/api/uploads'] = []
    mount(<Uploads />, '/uploads')
    const picker = document.querySelector('input[type=file]') as HTMLInputElement
    await userEvent.upload(picker, new File(['y'], 'fine.mp4', { type: 'video/mp4' }))

    await waitFor(() => expect(bodies.length).toBe(1))
    // Absent, not an empty string: the field is `int | None` server-side.
    expect(bodies[0].has('camera_id')).toBe(false)
  })

  it('sends the chosen camera so the file is counted against its calibration', async () => {
    const bodies: FormData[] = []
    routes['POST /api/uploads'] = (body?: unknown) => {
      bodies.push(body as FormData)
      return { id: 1 }
    }
    routes['/api/uploads'] = []
    mount(<Uploads />, '/uploads')

    const select = await screen.findByRole('combobox', {
      name: 'Camera this footage came from',
    })
    await userEvent.selectOptions(select, String(CAMERA.id))
    const picker = document.querySelector('input[type=file]') as HTMLInputElement
    await userEvent.upload(picker, new File(['y'], 'fine.mp4', { type: 'video/mp4' }))

    await waitFor(() => expect(bodies.length).toBe(1))
    expect(bodies[0].get('camera_id')).toBe(String(CAMERA.id))
    expect(screen.getByText(/calibrated loading zone and bed/)).toBeInTheDocument()
  })
})

// ── Upload playback (FS-805 / FS-806) ──────────────────────────────────────

describe('uploaded-session playback', () => {
  const ANNOTATED = {
    id: 55,
    kind: 'UPLOAD_ANNOTATED',
    size_bytes: 1024,
    camera_id: null,
    ts_start: null,
    ts_end: null,
    retention_until: null,
  }

  it('labels events by their position in the video, not by when the analysis ran', async () => {
    // `ts` on an uploaded event is when the worker processed the frame. A recording
    // of yesterday's 16:00 load is therefore stamped with whenever somebody pressed
    // Upload, which tells a viewer nothing about where to look.
    routes['/api/sessions/7'] = { ...DETAIL, type: 'UPLOAD', media: [ANNOTATED] }
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByRole('button', { name: '1:35' })).toBeInTheDocument()
  })

  it('jumps the annotated player to the moment the count changed', async () => {
    routes['/api/sessions/7'] = { ...DETAIL, type: 'UPLOAD', media: [ANNOTATED] }
    // jsdom implements neither of these on HTMLMediaElement.
    const play = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockResolvedValue(undefined as unknown as void)
    Element.prototype.scrollIntoView = vi.fn()
    try {
      mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
      await userEvent.click(await screen.findByRole('button', { name: '1:35' }))
      const player = document.querySelector('video') as HTMLVideoElement
      expect(player.currentTime).toBe(95)
      expect(play).toHaveBeenCalled()
    } finally {
      play.mockRestore()
    }
  })

  it('shows a plain offset on a live session, where wall-clock is the truth', async () => {
    // No video to seek and `ts` is the real world, so a seek control would be a
    // button that does nothing.
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByText('+5:00')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '1:35' })).not.toBeInTheDocument()
  })
})

// ── Settings ───────────────────────────────────────────────────────────────

describe('settings', () => {
  it('warns when no camera in an area can start a session', async () => {
    // A camera calibrated to a fixed bed counts correctly and can never START a
    // session — it never sees a whole vehicle. Unsaid, an area of them sits in
    // Auto, green, counting nothing: the same silent zero one layer up from the
    // one fixed-bed mode was added to remove.
    routes['/api/areas'] = [{ id: 1, name: 'Bay 1', auto_sessions_possible: false }]
    mount(<Settings />, '/settings')
    expect(await screen.findByText(/Automatic start cannot work/)).toBeInTheDocument()
  })

  it('stays quiet when a camera can see the vehicle', async () => {
    mount(<Settings />, '/settings')
    await screen.findByText('Bay 1')
    expect(screen.queryByText(/Automatic start cannot work/)).not.toBeInTheDocument()
  })
})

// ── Alerts ─────────────────────────────────────────────────────────────────

describe('alert review', () => {
  it('says so when an alert has no clip instead of showing an empty player', async () => {
    routes['/api/alerts'] = [{ ...DETAIL.alerts[0], evidence_asset_id: null }]
    mount(<Alerts />, '/alerts')
    await userEvent.click(await screen.findByRole('button', { name: 'Evidence' }))
    expect(screen.getByText(/No evidence clip was saved/)).toBeInTheDocument()
  })

  it('warns that a clip is partial before the reviewer draws a conclusion from it', async () => {
    // The review queue is where "the clip shows nothing" becomes "nothing
    // happened". A 40%-covered clip that plays like any other invites that
    // inference, so the coverage is stated next to the player rather than left in
    // the payload.
    routes['/api/alerts'] = [
      {
        ...DETAIL.alerts[0],
        evidence_asset_id: 3,
        extra: { clip: 'partial', clip_coverage: 0.4 },
      },
    ]
    mount(<Alerts />, '/alerts')
    await userEvent.click(await screen.findByRole('button', { name: 'Evidence' }))
    expect(screen.getByText(/Partial evidence — only 40%/)).toBeInTheDocument()
  })

  it('shows the all-clear only when the queue is genuinely empty', async () => {
    routes['/api/alerts'] = []
    mount(<Alerts />, '/alerts')
    expect(await screen.findByText('No unreviewed alerts — all clear.')).toBeInTheDocument()
  })

  it('marks an alert reviewed and stamps the time', async () => {
    let reviewed = false
    routes['POST /api/alerts/11/review'] = () => {
      reviewed = true
      return { ...DETAIL.alerts[0], reviewed_at: '2026-08-14T12:00:00Z' }
    }
    mount(<Alerts />, '/alerts')
    await userEvent.click(await screen.findByRole('button', { name: 'Mark reviewed' }))
    await waitFor(() => expect(reviewed).toBe(true))
  })
})

// ── Calibration ────────────────────────────────────────────────────────────

describe('calibration editor', () => {
  it('refuses a polygon too small to be a zone', async () => {
    const onSave = vi.fn()
    render(
      <CalibrationEditor cameraId={1} onSave={onSave} onCancel={() => {}} />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Save calibration' }))
    // A 0- or 2-point zone makes the camera count nothing and raise nothing.
    expect(screen.getByText(/needs at least 3 points/)).toBeInTheDocument()
    expect(onSave).not.toHaveBeenCalled()
  })

  it('refuses a bed band too thin to be usable', async () => {
    const onSave = vi.fn()
    render(
      <CalibrationEditor
        cameraId={1}
        initialZone={[
          [0.1, 0.1],
          [0.9, 0.1],
          [0.9, 0.9],
        ]}
        initialBand={{ y1: 0.5, y2: 0.505 }}
        onSave={onSave}
        onCancel={() => {}}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Save calibration' }))
    expect(screen.getByText(/too thin to be usable/)).toBeInTheDocument()
    expect(onSave).not.toHaveBeenCalled()
  })

  it('normalises an upside-down band before saving', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    render(
      <CalibrationEditor
        cameraId={1}
        initialZone={[
          [0.1, 0.1],
          [0.9, 0.1],
          [0.9, 0.9],
        ]}
        initialBand={{ y1: 0.8, y2: 0.2 }}
        onSave={onSave}
        onCancel={() => {}}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Save calibration' }))
    await waitFor(() => expect(onSave).toHaveBeenCalled())
    expect(onSave.mock.calls[0][1]).toEqual({ y1: 0.2, y2: 0.8 })
  })

  it('is operable from the keyboard', async () => {
    render(<CalibrationEditor cameraId={1} onSave={vi.fn()} onCancel={() => {}} />)
    const top = screen.getByRole('slider', { name: 'Vehicle bed top' })
    const before = Number(top.getAttribute('aria-valuenow'))
    top.focus()
    await userEvent.keyboard('{ArrowDown}')
    expect(Number(top.getAttribute('aria-valuenow'))).toBeGreaterThan(before)
  })

  // ── Fixed bed outline ────────────────────────────────────────────────────
  //
  // A camera looking down INTO the bed never sees a vehicle-shaped object, so the
  // pipeline derives no counting region from it and reports a healthy zero forever.
  // Tracing the bed by hand is the only thing that makes that camera countable, so
  // these tests guard the whole path from the toggle to the saved value.

  const TRIANGLE: [number, number][] = [
    [0.1, 0.1],
    [0.9, 0.1],
    [0.9, 0.9],
  ]

  it('sends no bed outline when none was drawn', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    render(
      <CalibrationEditor
        cameraId={1}
        initialZone={TRIANGLE}
        initialBand={{ y1: 0.2, y2: 0.8 }}
        onSave={onSave}
        onCancel={() => {}}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Save calibration' }))
    await waitFor(() => expect(onSave).toHaveBeenCalled())
    // null, not undefined and not []: the server clears a stale outline on null.
    expect(onSave.mock.calls[0][2]).toBeNull()
  })

  it('round-trips an existing bed outline', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    render(
      <CalibrationEditor
        cameraId={1}
        initialZone={TRIANGLE}
        initialBand={{ y1: 0.2, y2: 0.8 }}
        initialBed={TRIANGLE}
        onSave={onSave}
        onCancel={() => {}}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Save calibration' }))
    await waitFor(() => expect(onSave).toHaveBeenCalled())
    expect(onSave.mock.calls[0][2]).toEqual(TRIANGLE)
  })

  it('refuses a half-drawn bed outline rather than dropping it', async () => {
    const onSave = vi.fn()
    render(
      <CalibrationEditor
        cameraId={1}
        initialZone={TRIANGLE}
        initialBand={{ y1: 0.2, y2: 0.8 }}
        initialBed={[[0.2, 0.2], [0.8, 0.2]]}
        onSave={onSave}
        onCancel={() => {}}
      />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Save calibration' }))
    expect(screen.getByText(/needs at least 3 points, or none at all/)).toBeInTheDocument()
    expect(onSave).not.toHaveBeenCalled()
  })

  it('routes clicks to the bed outline once bed mode is selected', async () => {
    // jsdom gives every element a zero-sized box, and the editor refuses to convert
    // a click against a zero-sized frame (that would be a divide-by-zero producing a
    // garbage zone). Give it a real rectangle so the click has somewhere to land.
    const rect = vi
      .spyOn(Element.prototype, 'getBoundingClientRect')
      .mockReturnValue({ left: 0, top: 0, width: 200, height: 100 } as DOMRect)
    try {
      const onSave = vi.fn().mockResolvedValue(undefined)
      render(
        <CalibrationEditor
          cameraId={1}
          initialZone={TRIANGLE}
          initialBand={{ y1: 0.2, y2: 0.8 }}
          onSave={onSave}
          onCancel={() => {}}
        />,
      )
      await userEvent.click(screen.getByRole('button', { name: /Draw fixed bed/ }))
      const frame = screen.getByRole('presentation')
      // fireEvent, not userEvent: userEvent synthesises its own pointer coordinates
      // and would send every click to (0, 0), which passes the "did it append?" half
      // of this test while proving nothing about the conversion.
      for (const [x, y] of [
        [20, 20],
        [180, 20],
        [180, 80],
      ]) {
        fireEvent.click(frame, { clientX: x, clientY: y })
      }
      await userEvent.click(screen.getByRole('button', { name: 'Save calibration' }))
      await waitFor(() => expect(onSave).toHaveBeenCalled())
      // The zone is untouched — bed clicks must not silently extend it.
      expect(onSave.mock.calls[0][0]).toEqual(TRIANGLE)
      expect(onSave.mock.calls[0][2]).toEqual([
        [0.1, 0.2],
        [0.9, 0.2],
        [0.9, 0.8],
      ])
    } finally {
      rect.mockRestore()
    }
  })
})

// ── Shell ──────────────────────────────────────────────────────────────────

describe('application shell', () => {
  it('stacks active alert banners', async () => {
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/uploads']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    expect(
      await screen.findByText(/UNCERTAIN_CROSSING: ambiguous crossing at the tailgate/),
    ).toBeInTheDocument()
  })

  /**
   * SAC-41. The product owner asked to be left with two things: analyse a video,
   * and connect a camera. This asserts the reduction rather than trusting it —
   * a stray `<Route>` or `NAV` entry left behind would put a screen back on a
   * dashboard that is meant to have two.
   */
  it('offers exactly the two screens that were asked for', async () => {
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/uploads']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    const nav = screen.getByRole('navigation')
    const links = within(nav)
      .getAllByRole('link')
      .map((a) => a.textContent?.trim())
    expect(links).toEqual(['Analyse video', 'Cameras'])
    for (const gone of ['Live', 'Grid', 'History', 'Alerts', 'Settings']) {
      expect(within(nav).queryByText(gone)).toBeNull()
    }
  })

  it('lands on the upload screen, because there is no live wall to land on', async () => {
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText(/Upload video for analysis/i)).toBeInTheDocument()
  })

  /**
   * The result of an analysis is still a session, and its page is still routed —
   * just unlisted. Removing the route with the nav entry would have deleted the
   * screen that shows the count, the timeline and the annotated video: the whole
   * point of uploading.
   */
  it('keeps an upload result reachable even though it is not in the nav', async () => {
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/sessions/7']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText(/Session #7/i)).toBeInTheDocument()
  })

  it('drops a banner whose condition has ended', async () => {
    routes['/api/alerts'] = [{ ...DETAIL.alerts[0], ended_at: '2026-08-14T09:07:00Z' }]
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/live']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    await screen.findByRole('navigation')
    await waitFor(() =>
      expect(screen.queryByText(/UNCERTAIN_CROSSING: ambiguous/)).not.toBeInTheDocument(),
    )
  })

  it('shows the storage badge past 80% only', async () => {
    routes['/api/storage'] = {
      used_pct: 87.4,
      total_bytes: 1024 ** 4,
      free_bytes: 1024 ** 3,
      by_kind: {},
      level: 'WARN',
    }
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/live']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText('Storage 87% used')).toBeInTheDocument()
  })
})

// ── Ending a session ───────────────────────────────────────────────────────

describe('ending a session', () => {
  it('requires a second click because finalising is immediate (FS-405)', async () => {
    routes['/api/sessions'] = {
      items: [{ ...SESSION, status: 'ACTIVE' }],
      page: { total: 1, page: 1, per_page: 25 },
    }
    let ended = false
    routes['POST /api/sessions/7/end'] = () => {
      ended = true
      return SESSION
    }
    mount(<Live />, '/live')

    await userEvent.click(await screen.findByRole('button', { name: 'End Loading' }))
    expect(ended).toBe(false)

    await userEvent.click(screen.getByRole('button', { name: 'Confirm — finalise now' }))
    await waitFor(() => expect(ended).toBe(true))
  })
})
