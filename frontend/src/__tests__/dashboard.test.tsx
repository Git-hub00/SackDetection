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
import { LiveProvider } from '../ws/LiveContext'
import type { ConnectionState, LiveHandlers, LiveMessage } from '../api/client'
import { BRING_UP_TEXT } from '../components/common'
import { CameraTile } from '../components/CameraTile'
import { CalibrationEditor } from '../components/CalibrationEditor'
import { SessionDetail } from '../pages/SessionDetail'
import { Uploads, TOO_LARGE } from '../pages/Uploads'
import { Settings, CamerasOnly } from '../pages/Settings'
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
  human_count: 0,
  vehicle_count: 0,
  animal_count: 0,
  detect_categories: null as string[] | null,
  corrected_net: null as number | null,
  started_at: '2026-08-14T09:00:00Z',
  ended_at: '2026-08-14T09:40:00Z',
  finalized_at: '2026-08-14T09:41:00Z',
  // SAC-58. 40 minutes, as the database would derive it.
  duration_s: 2400,
  last_count_at: '2026-08-14T09:38:00Z',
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
  analysis_fps: 12,
  banners: [] as string[],
  probe: { fps: 12 },
  calibration: null,
  recording_policy: 'OFF',
  recording_retention_days: null,
  // SAC-42: null is "never configured", which the backend resolves to everything.
  detect_categories: null as string[] | null,
  // SAC-61: null is "the global default", not "no detector".
  detect_model: null as string | null,
}

/** SAC-61. The two detectors this repository actually ships, with their real figures.
 *
 *  Real numbers rather than round ones, because the property under test is that an
 *  UNMEASURED model is rendered differently from a measured one — and a fixture that gave
 *  both of them numbers could not tell those two renderings apart. */
const DEFAULT_DETECTOR = {
  path: 'models/sack-detector-cuval-v1.onnx',
  name: 'sack-detector-cuval-v1',
  is_default: true,
  layout: 'yolov5',
  input_size: 640,
  classes: ['sack'],
  precision: null as number | null,
  recall: null as number | null,
  map50: null as number | null,
  label_provenance: 'none' as string | null,
  caveat: 'No precision, no recall, no ground truth.',
  meets_floor: false,
  measured: false,
  problem: null as string | null,
}

const SITE_DETECTOR = {
  path: 'models/sack-detector-north-out-v1.onnx',
  name: 'sack-detector-north-out-v1',
  is_default: false,
  layout: 'yolo11',
  input_size: 512,
  classes: ['sack', 'vehicle'],
  precision: 0.6851 as number | null,
  recall: 0.676 as number | null,
  map50: 0.6659 as number | null,
  label_provenance: 'assisted' as string | null,
  caveat: null as string | null,
  meets_floor: false,
  measured: true,
  problem: null as string | null,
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
        {
          id: 1,
          name: 'Bay 1 north',
          status: 'OK',
          below_floor: false,
          fps: 12,
          lag_ms: 80,
          analysis_fps: 12,
          banners: [],
        },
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
    '/api/detectors': [DEFAULT_DETECTOR, SITE_DETECTOR],
    // SAC-42: vocabulary and timing only. The selection lives on each camera and on the
    // open load.
    '/api/detection-categories': {
      available: ['sack', 'human', 'vehicle', 'animal'],
      selected: ['sack', 'human', 'vehicle', 'animal'],
      apply_delay_s: 3,
      manual_sessions_required: false,
    },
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
    path: 'sessions/7/annotated.mp4',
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
      await userEvent.click(screen.getByRole('button', { name: /points into the truck/i }))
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

// ── Guarantees that outlived the screens which used to show them ────────────

describe('honesty survives the reduction (SAC-42)', () => {
  /**
   * The stale badge was covered by `describe('honesty about staleness')`, which
   * rendered the Live page. That page is gone; the badge is not — it lives in the
   * shell, and it is the only thing that tells an operator a figure on screen may
   * be older than it looks. Losing its test with the page would have left the
   * dashboard free to show stale numbers silently.
   */
  it('still says so when the connection drops', async () => {
    const { connect, socket } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/uploads']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByRole('navigation')).toBeInTheDocument())
    act(() => socket.setState('closed'))
    expect(await screen.findByText(/figures are stale/i)).toBeInTheDocument()
  })

  /**
   * FS-306. The badge was asserted on the Live card; an upload's result page is
   * where it has to appear now, because that is the only screen left that reports
   * a count. Without it, NET reads as "sacks on this truck" when it means "sacks
   * loaded during this analysis" — the difference the operator is owed.
   */
  it('still flags an analysis whose truck arrived with cargo aboard', async () => {
    routes['/api/sessions/7'] = { ...DETAIL, preexisting_sacks: true }
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/sessions/7']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText(/pre-existing sacks/i)).toBeInTheDocument()
  })
})

describe('managing a camera (SAC-43)', () => {
  /**
   * Reported from the deployed VM: "it shows one camera and there is no remove
   * button". A camera pointing at a URL that can never open leaves a worker
   * crash-looping behind a permanently red row, and there was no way to remove it.
   */
  it('removes a camera, but only on a second click', async () => {
    let deleted: number | null = null
    routes['DELETE /api/cameras/1'] = () => {
      deleted = 1
      return null
    }
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/cameras']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    await userEvent.click(await screen.findByRole('button', { name: 'Remove' }))
    expect(deleted).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Remove — confirm' }))
    await waitFor(() => expect(deleted).toBe(1))
  })

  it('lets a mistaken click back out', async () => {
    let deleted: number | null = null
    routes['DELETE /api/cameras/1'] = () => {
      deleted = 1
      return null
    }
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/cameras']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    await userEvent.click(await screen.findByRole('button', { name: 'Remove' }))
    await userEvent.click(screen.getByRole('button', { name: 'Keep' }))
    expect(screen.getByRole('button', { name: 'Remove' })).toBeInTheDocument()
    expect(deleted).toBeNull()
  })

  /**
   * "what is calibration and bed options idk what was that". The buttons named
   * internal concepts and left the operator to map them onto their own camera. They
   * are named by where the camera POINTS now — the only thing the operator knows
   * without reading the FSD.
   */
  it('names the counting area by where the camera points', async () => {
    const { connect } = fakeSocket()
    render(
      <MemoryRouter initialEntries={['/cameras']}>
        <LiveProvider connect={connect}>
          <App />
        </LiveProvider>
      </MemoryRouter>,
    )
    await userEvent.click(await screen.findByRole('button', { name: 'Set counting area' }))
    expect(await screen.findByRole('button', { name: /whole truck/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /points into the truck/i })).toBeInTheDocument()
    for (const jargon of [/loading zone/i, /fixed bed/i, /bed band/i]) {
      expect(screen.queryByRole('button', { name: jargon })).toBeNull()
    }
  })
})

// ── The connected camera on screen ─────────────────────────────────────────

describe('the camera screen shows what the camera is doing (SAC-46)', () => {
  it('shows the annotated stream, large, for a connected camera', async () => {
    mount(<CamerasOnly />, '/cameras', '/cameras')

    const stream = await screen.findByAltText('Annotated stream from Bay 1 north')
    expect(stream.getAttribute('src')).toContain('/stream/1.mjpeg')
    // Reducing the dashboard to two screens deleted the only view of a live camera.
    // The size is the point: this is watched from across a room while a truck loads.
    expect(stream.className).toContain('max-h-[70vh]')
  })

  it('states the rate it is analysing at even when the rate is fine', async () => {
    mount(<CamerasOnly />, '/cameras', '/cameras')
    // A number shown only when it is bad is a number nobody can sanity-check, and its
    // absence would then mean both "healthy" and "never measured".
    expect(await screen.findByText(/analysing 12.0 frames\/second/)).toBeTruthy()
  })

  it('says the rate is unmeasured rather than implying zero', async () => {
    routes['/api/cameras'] = [{ ...CAMERA, analysis_fps: null }]
    mount(<CamerasOnly />, '/cameras', '/cameras')
    expect(await screen.findByText(/rate not measured yet/)).toBeTruthy()
  })

  it('shows the server-built warnings verbatim', async () => {
    const warning = 'Analysing at 2.0 fps — only 3 looks per sack, counts may be low (needs 4 fps)'
    routes['/api/cameras'] = [{ ...CAMERA, analysis_fps: 2, banners: [warning] }]
    mount(<CamerasOnly />, '/cameras', '/cameras')
    // Verbatim, not re-derived here: two surfaces deriving the same warning from the
    // same row is how they come to disagree, and one of them is the one being read.
    expect(await screen.findByText(warning)).toBeTruthy()
  })

  it('draws a slow-rate warning as an advisory and an outage as critical', async () => {
    const slow = 'Analysing at 2.0 fps — only 3 looks per sack, counts may be low (needs 4 fps)'
    const gone = 'Camera Offline — Sack Count May Be Incomplete'
    routes['/api/cameras'] = [{ ...CAMERA, analysis_fps: 2, banners: [slow, gone] }]
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // Colouring both red would make a dead camera look like a slow one — the single
    // distinction an operator most needs from this screen.
    expect((await screen.findByText(slow)).className).toContain('text-warn')
    expect((await screen.findByText(gone)).className).toContain('text-critical')
  })

  it('does not pretend to show a picture from a camera that is not sending', async () => {
    routes['/api/cameras'] = [{ ...CAMERA, status: 'OFFLINE' as const, analysis_fps: null }]
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByText(/no picture — the camera is not sending/)).toBeTruthy()
    expect(screen.queryByAltText('Annotated stream from Bay 1 north')).toBeNull()
  })

  it('puts the counting camera first', async () => {
    routes['/api/cameras'] = [
      { ...CAMERA, id: 2, name: 'Spare', is_primary: false },
      { ...CAMERA, id: 1, name: 'Counting one', is_primary: true },
    ]
    mount(<CamerasOnly />, '/cameras', '/cameras')

    await screen.findByAltText('Annotated stream from Counting one')
    const names = screen.getAllByAltText(/Annotated stream from/).map((node) => node.getAttribute('alt'))
    // The primary's counts are the ones that reach the record, so it is the one
    // somebody watching a load has to be looking at.
    expect(names[0]).toBe('Annotated stream from Counting one')
  })
})

// ── The count on the screen ────────────────────────────────────────────────

describe('the running count is on the screen, not only in the video (SAC-52)', () => {
  const OPEN = {
    id: 12,
    type: 'LIVE',
    area_id: 1,
    vehicle_label: 'Vehicle 1',
    status: 'ACTIVE' as const,
    mode: 'MANUAL',
    preexisting_sacks: false,
    loaded_count: 6,
    removed_count: 1,
    net_count: 5,
    human_count: 2,
    vehicle_count: 1,
    animal_count: 0,
    detect_categories: null,
    corrected_net: null,
    started_at: '2026-08-18T05:00:00Z',
    ended_at: null,
    finalized_at: null,
    alert_count: 0,
    unreviewed_alert_count: 0,
    has_unverified_gap: false,
  }

  const withOpenSession = (extra: Record<string, unknown> = {}) => {
    routes['/api/sessions'] = {
      items: [{ ...OPEN, ...extra }],
      page: { total: 1, page: 1, per_page: 25 },
    }
  }

  it('seeds the figures from the stored counters', async () => {
    withOpenSession()
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // One figure: sacks loaded. The burned-in overlay could only show the net, at
    // video resolution, and three tiles made the reader pick which one to believe.
    expect(await screen.findByText('Sacks loaded')).toBeTruthy()
    expect(screen.getByText('6')).toBeTruthy()
    expect(screen.queryByText('Sacks on the truck')).toBeNull()
  })

  it('advances on a durable count message rather than incrementing locally', async () => {
    withOpenSession()
    const socket = mount(<CamerasOnly />, '/cameras', '/cameras')
    await screen.findByText('Sacks loaded')

    // The server publishes the post-commit totals (FS-305). Taking them verbatim means
    // a missed message cannot leave the screen permanently one behind, and nothing
    // appears on screen that is not already stored.
    act(() => {
      socket.emit({
        t: 'count',
        session_id: 12,
        vehicle: 'Vehicle 1',
        loaded: 9,
        removed: 1,
        net: 8,
        human_count: 0,
        vehicle_count: 0,
        animal_count: 0,
        event: 'LOAD',
        ts: '2026-08-18T05:10:00Z',
      })
    })

    expect(await screen.findByText('9')).toBeTruthy()
  })

  it('offers Start loading when nothing is open, because a bed camera cannot self-start', async () => {
    routes['/api/sessions'] = { items: [], page: { total: 0, page: 1, per_page: 25 } }
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByText('Not counting')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Start loading' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'End loading' })).toBeNull()
  })

  it('offers End loading while a load is open', async () => {
    withOpenSession()
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByRole('button', { name: 'End loading' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Start loading' })).toBeNull()
  })

  it('mentions removals only when there have been some', async () => {
    // A permanent "0 taken back off" is noise. But a loaded total of 14 with 2 put
    // back reads as "14 are on the truck" unless something says otherwise, so the
    // line appears exactly when it changes what the big number means.
    withOpenSession({ loaded_count: 14, removed_count: 0, net_count: 14 })
    mount(<CamerasOnly />, '/cameras', '/cameras')
    await screen.findByText('Sacks loaded')
    expect(screen.queryByText(/taken back off/)).toBeNull()
  })

  it('says how many were taken back off when some were', async () => {
    withOpenSession({ loaded_count: 14, removed_count: 2, net_count: 12 })
    mount(<CamerasOnly />, '/cameras', '/cameras')
    expect(await screen.findByText(/2 taken back off — 12 still on the truck/)).toBeTruthy()
  })

  it('says so when part of the load went unwatched', async () => {
    withOpenSession({ has_unverified_gap: true })
    mount(<CamerasOnly />, '/cameras', '/cameras')
    // The one thing that must never be silent: a total that is missing sacks nobody saw.
    expect(await screen.findByText(/went unwatched/)).toBeTruthy()
  })

  it('says so when sacks were already aboard', async () => {
    withOpenSession({ preexisting_sacks: true })
    mount(<CamerasOnly />, '/cameras', '/cameras')
    expect(await screen.findByText(/already on the truck/)).toBeTruthy()
  })
})

// ── SAC-48: waiting for the camera vs cannot reach it ──────────────────────

describe('a camera that has not been started reads differently from one that is unreachable', () => {
  const offlineCamera = (banners: string[]) => {
    routes['/api/cameras'] = [{ ...CAMERA, status: 'OFFLINE', banners }]
  }

  it('says to press start when the server is answering', async () => {
    offlineCamera(['Waiting for the camera to start — no video yet'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // The operator's next action is on the phone, not on the network.
    expect(await screen.findByText(/press start on the phone/)).toBeTruthy()
    expect(screen.queryByText(/the camera is not sending/)).toBeNull()
  })

  it('says the camera is not sending when it cannot be reached', async () => {
    offlineCamera(['Camera Offline — Sack Count May Be Incomplete'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByText(/the camera is not sending/)).toBeTruthy()
    expect(screen.queryByText(/press start on the phone/)).toBeNull()
  })

  it('tones the waiting banner as an advisory, not an outage', async () => {
    offlineCamera(['Waiting for the camera to start — no video yet'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // Orange, not red. Colouring this like a real outage is what makes a genuine outage
    // beside it look ordinary — the same reasoning as the low-rate warning.
    const banner = await screen.findByText('Waiting for the camera to start — no video yet')
    expect(banner.className).toContain('warn')
    expect(banner.className).not.toContain('critical')
  })
})

// ── SAC-41/42 · FS-1206: choosing what is counted, per camera and per load ──

describe('the operator chooses which categories are counted', () => {
  const OPEN_LOAD = {
    id: 12,
    type: 'LIVE',
    area_id: 1,
    vehicle_label: 'Vehicle 1',
    status: 'ACTIVE',
    mode: 'MANUAL',
    preexisting_sacks: false,
    loaded_count: 6,
    removed_count: 0,
    net_count: 6,
    human_count: 2,
    vehicle_count: 1,
    animal_count: 0,
    detect_categories: null as string[] | null,
    corrected_net: null,
    started_at: '2026-08-18T05:00:00Z',
    ended_at: null,
    finalized_at: null,
    alert_count: 0,
    unreviewed_alert_count: 0,
    has_unverified_gap: false,
  }

  /** `camera` is this camera's standing selection; `load` is what an open load pinned.
   *  Passing them separately is the point of the suite: the precedence between them is
   *  what SAC-42 added. */
  const withSelection = (
    camera: string[] | null,
    load: string[] | null = null,
    session: Record<string, unknown> = {},
  ) => {
    routes['/api/cameras'] = [{ ...CAMERA, detect_categories: camera }]
    routes['/api/sessions'] = {
      items: [{ ...OPEN_LOAD, detect_categories: load, ...session }],
      page: { total: 1, page: 1, per_page: 25 },
    }
  }

  it('shows a figure for every category in force and none for the rest', async () => {
    withSelection(['sack', 'human'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByText('Sacks loaded')).toBeTruthy()
    expect(screen.getByText('People seen')).toBeTruthy()
    // A tile reading 0 for a category nobody is looking at would say "none were there"
    // when the truth is "nobody asked". Absence cannot be misread that way.
    expect(screen.queryByText('Vehicles seen')).toBeNull()
    expect(screen.queryByText('Animals seen')).toBeNull()
  })

  it("uses the open load's own selection over the camera's", async () => {
    // The camera says sacks only; the load was started counting people too. The load wins,
    // because changing a camera mid-load must not change what the load is counting.
    withSelection(['sack'], ['sack', 'human'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByText('People seen')).toBeTruthy()
    expect(screen.getByText('Sacks loaded')).toBeTruthy()
  })

  it('hides the sack figure when sacks are not being counted', async () => {
    withSelection(['human', 'animal'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByText('People seen')).toBeTruthy()
    expect(screen.getByText('Animals seen')).toBeTruthy()
    expect(screen.queryByText('Sacks loaded')).toBeNull()
  })

  it('treats a never-configured camera as counting everything', async () => {
    // `null` is not `[]`. Rendering it as nothing ticked would claim the camera counts
    // nothing while the backend has it counting everything.
    withSelection(null)
    mount(<CamerasOnly />, '/cameras', '/cameras')

    expect(await screen.findByText('Sacks loaded')).toBeTruthy()
    expect(screen.getByText('People seen')).toBeTruthy()
    expect(screen.getByText('Vehicles seen')).toBeTruthy()
    expect(screen.getByText('Animals seen')).toBeTruthy()
  })

  it('advances each category independently from the live message', async () => {
    withSelection(['sack', 'human', 'vehicle', 'animal'])
    const socket = mount(<CamerasOnly />, '/cameras', '/cameras')
    await screen.findByText('People seen')

    act(() => {
      socket.emit({
        t: 'count',
        session_id: 12,
        vehicle: 'Vehicle 1',
        loaded: 6,
        removed: 0,
        net: 6,
        human_count: 3,
        vehicle_count: 1,
        animal_count: 0,
        event: 'HUMAN',
        ts: '2026-08-18T05:10:00Z',
      })
    })

    // People moved 2 → 3; the sack figure did not move. Separate counters mean a person
    // walking past must not touch the number the mill is paid on.
    const people = (await screen.findByText('People seen')).parentElement
    expect(people?.textContent).toContain('3')
    const sacks = screen.getByText('Sacks loaded').parentElement
    expect(sacks?.textContent).toContain('6')
  })

  it('says so when nothing at all is selected', async () => {
    withSelection([])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // Silence would be indistinguishable from a broken camera. An operator who unticked
    // everything by accident has to be able to see that is what happened.
    expect(await screen.findByText(/Nothing is selected to count/)).toBeTruthy()
    expect(screen.queryByText('Sacks loaded')).toBeNull()
  })

  it('keeps the figures visible when the vocabulary cannot be read', async () => {
    withSelection(null)
    delete routes['/api/detection-categories']
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // The two failure directions are not equal. A momentary extra zero is recoverable;
    // blanking the count an operator is watching mid-load, for a reason nothing on screen
    // explains, is not.
    expect(await screen.findByText('Sacks loaded')).toBeTruthy()
  })

  it("saves a tick to that camera and shows what the server stored", async () => {
    withSelection(['sack'])
    const sent: string[] = []
    // The fake PUT persists, like the real one. A stub that echoed a change without
    // storing it would let a client pass while never re-reading the stored selection.
    routes['PUT /api/cameras/1'] = (body?: string) => {
      sent.push(body ?? '')
      const stored = {
        ...CAMERA,
        detect_categories: JSON.parse(body ?? '{}').detect_categories as string[],
      }
      routes['/api/cameras'] = [stored]
      return stored
    }
    mount(<CamerasOnly />, '/cameras', '/cameras')

    const box = await screen.findByLabelText('People')
    await userEvent.click(box)

    await waitFor(() => expect(sent.length).toBe(1))
    expect(JSON.parse(sent[0]).detect_categories).toContain('human')
    // The figure appears because the SERVER said human is selected, not because the box was
    // clicked. A screen that trusted the click would show a category being counted that the
    // worker had never been told about.
    expect(await screen.findByText('People seen')).toBeTruthy()
  })

  it('reverts the checkbox when saving fails', async () => {
    withSelection(['sack', 'human'])
    routes['PUT /api/cameras/1'] = undefined
    mount(<CamerasOnly />, '/cameras', '/cameras')

    const box = await screen.findByLabelText('People')
    expect((box as HTMLInputElement).checked).toBe(true)
    await userEvent.click(box)

    // Left unticked optimistically, the screen would claim people are no longer being
    // counted while the worker went on counting them.
    await waitFor(() =>
      expect((screen.getByLabelText('People') as HTMLInputElement).checked).toBe(true),
    )
  })

  it('warns that loads will not open on their own without sacks', async () => {
    withSelection(['human'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // Automatic start/end rides on the mill model's vehicle class, which does not run when
    // sacks are unticked. Discovering that when a load fails to open would be far worse
    // than reading it here.
    expect(await screen.findByText(/loads will not start and end on their own/)).toBeTruthy()
  })

  it('says a running load has its own selection', async () => {
    withSelection(['sack'], ['sack', 'human'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // Without this line, ticking a box mid-load and seeing the counters not change looks
    // like the checkbox is broken.
    expect(await screen.findByText(/changes here apply to the next one/)).toBeTruthy()
  })

  it('states how long a change takes to reach the camera', async () => {
    withSelection(['sack'])
    mount(<CamerasOnly />, '/cameras', '/cameras')

    // The worker re-reads on a TTL. A screen implying the tick was instant would be wrong
    // by a few seconds at exactly the moment somebody was checking it worked.
    expect(await screen.findByText(/within 3 seconds/)).toBeTruthy()
  })
})

describe('starting a load asks what to count', () => {
  const NO_SESSION = () => {
    routes['/api/sessions'] = { items: [], page: { total: 0, page: 1, per_page: 25 } }
  }

  it('prompts before opening the load, pre-filled from the camera', async () => {
    NO_SESSION()
    routes['/api/cameras'] = [{ ...CAMERA, detect_categories: ['sack', 'human'] }]
    mount(<CamerasOnly />, '/cameras', '/cameras')

    await userEvent.click(await screen.findByText('Start loading'))

    expect(await screen.findByText('What should this load count?')).toBeTruthy()
    // Pre-filled, not blank: the operator is standing at a truck and the common case is
    // "the same as usual". A blank prompt would make every load a data-entry task.
    const prompt = screen.getByText('What should this load count?').parentElement!
    expect((within(prompt).getByLabelText('Sacks') as HTMLInputElement).checked).toBe(true)
    expect((within(prompt).getByLabelText('People') as HTMLInputElement).checked).toBe(true)
    expect((within(prompt).getByLabelText('Animals') as HTMLInputElement).checked).toBe(false)
  })

  it('sends the chosen categories with the load', async () => {
    NO_SESSION()
    routes['/api/cameras'] = [{ ...CAMERA, detect_categories: ['sack'] }]
    const sent: string[] = []
    routes['POST /api/sessions/start'] = (body?: string) => {
      sent.push(body ?? '')
      return { ...SESSION, id: 20, status: 'ACTIVE', detect_categories: ['sack', 'animal'] }
    }
    mount(<CamerasOnly />, '/cameras', '/cameras')

    await userEvent.click(await screen.findByText('Start loading'))
    const prompt = screen.getByText('What should this load count?').parentElement!
    await userEvent.click(within(prompt).getByLabelText('Animals'))
    await userEvent.click(screen.getByText(/^Start counting/))

    await waitFor(() => expect(sent.length).toBe(1))
    expect(JSON.parse(sent[0])).toEqual({ area_id: 1, detect_categories: ['sack', 'animal'] })
  })

  it('will not start a load that counts nothing', async () => {
    NO_SESSION()
    routes['/api/cameras'] = [{ ...CAMERA, detect_categories: ['sack'] }]
    const sent: string[] = []
    routes['POST /api/sessions/start'] = (body?: string) => {
      sent.push(body ?? '')
      return SESSION
    }
    mount(<CamerasOnly />, '/cameras', '/cameras')

    await userEvent.click(await screen.findByText('Start loading'))
    const prompt = screen.getByText('What should this load count?').parentElement!
    // Untick the only one that was ticked.
    await userEvent.click(within(prompt).getByLabelText('Sacks'))

    expect(await screen.findByText(/Tick at least one category/)).toBeTruthy()
    // Disabled rather than allowed-then-confused: a load counting nothing produces an
    // empty record while the video looks like it is working.
    const confirm = screen.getByText('Start counting').closest('button')!
    expect(confirm.hasAttribute('disabled')).toBe(true)
    await userEvent.click(confirm)
    expect(sent).toEqual([])
  })

  it('can be cancelled without opening a load', async () => {
    NO_SESSION()
    const sent: string[] = []
    routes['POST /api/sessions/start'] = (body?: string) => {
      sent.push(body ?? '')
      return SESSION
    }
    mount(<CamerasOnly />, '/cameras', '/cameras')

    await userEvent.click(await screen.findByText('Start loading'))
    await userEvent.click(screen.getByText('Cancel'))

    expect(screen.queryByText('What should this load count?')).toBeNull()
    // Nothing was started. A prompt whose Cancel still opened the load would be worse than
    // no prompt at all.
    expect(sent).toEqual([])
  })
})

// ── SAC-58/59 · the stored duration, and the session archive ────────────────

describe('what a session row says about its own time', () => {
  it('shows the stored duration rather than recomputing it', async () => {
    // 2400 s. Recomputing from the timestamps would give the same answer HERE, which is
    // exactly why the fixture makes them disagree below.
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByText('Duration')).toBeTruthy()
    expect(screen.getByText('40m 0s')).toBeTruthy()
  })

  it('prefers the database figure when it disagrees with the timestamps', async () => {
    // A load whose end time was corrected after the fact: the generated column follows
    // the correction, and the screen must show what is stored rather than its own sum.
    // If the UI recomputed, this would read 40m and be wrong about the record.
    routes['/api/sessions/7'] = { ...DETAIL, duration_s: 754 }
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByText('12m 34s')).toBeTruthy()
    expect(screen.queryByText('40m 0s')).toBeNull()
  })

  it('shows a running clock for an open load, never a zero duration', async () => {
    // `duration_s` is null while a load is open. Rendering that as "0m 0s" would say a
    // load that has been running for half an hour took no time at all.
    routes['/api/sessions/7'] = {
      ...DETAIL,
      status: 'ACTIVE',
      duration_s: null,
      ended_at: null,
    }
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByText('Running for')).toBeTruthy()
    expect(screen.queryByText('Duration')).toBeNull()
    expect(screen.queryByText('0m 0s')).toBeNull()
  })

  it('says when the last count landed', async () => {
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    // The question a total cannot answer: still counting, or gone quiet?
    expect(await screen.findByText('Last count')).toBeTruthy()
  })
})

describe('storing a session as a zip', () => {
  const ARCHIVE = {
    id: 77,
    kind: 'SESSION_ARCHIVE',
    size_bytes: 5_242_880,
    path: 's3://sackcount-sessions/sessions/000007/session-000007.zip',
    camera_id: null,
    ts_start: null,
    ts_end: null,
    retention_until: null,
  }

  it('offers no download until an archive actually exists', async () => {
    // The failure being ruled out: a download button that 404s. That is the same class
    // of fault as a count on screen that was never stored — the UI promising something
    // the record does not contain.
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    expect(await screen.findByRole('button', { name: /Store in object storage/ })).toBeTruthy()
    expect(screen.queryByText(/Download zip/)).toBeNull()
    expect(screen.getByText(/Not stored yet/)).toBeTruthy()
  })

  it('links to the stored zip once there is one', async () => {
    routes['/api/sessions/7'] = { ...DETAIL, media: [ARCHIVE] }
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')

    const link = (await screen.findByText(/Download zip/)) as HTMLAnchorElement
    expect(link.getAttribute('href')).toBe('/api/sessions/7/archive.zip')
    // The size is shown so a 5 MB download is not a surprise on a mill connection.
    expect(link.textContent).toContain('5.0 MB')
    // And where it went, so an operator can find it in the bucket.
    expect(screen.getByText(/s3:\/\/sackcount-sessions/)).toBeTruthy()
  })

  it('says a store failed, in the words the server used', async () => {
    // The whole reason storing is its own button. A one-click "download" that archived
    // first would report an unreachable object store as a failed download, and send the
    // operator to look at their browser.
    routes['POST /api/sessions/7/archive'] = () => {
      throw new Error('object storage is not configured')
    }
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    const button = await screen.findByRole('button', { name: /Store in object storage/ })
    fireEvent.click(button)
    expect(await screen.findByText(/object storage is not configured/)).toBeTruthy()
  })

  it('says plainly when the archive contains no video', async () => {
    // Live-session recording writes no file on this build. An operator who downloads a
    // zip and finds no video must not have to guess whether the archive is broken.
    routes['POST /api/sessions/7/archive'] = () => ({
      session_id: 7,
      key: 'sessions/000007/session-000007.zip',
      uri: 's3://b/k',
      size_bytes: 2048,
      raw_bytes: 2100,
      videos: 0,
    })
    mount(<SessionDetail />, '/sessions/7', '/sessions/:id')
    fireEvent.click(await screen.findByRole('button', { name: /Store in object storage/ }))
    expect(await screen.findByText(/no video was recorded for this session/)).toBeTruthy()
  })
})

describe('choosing which detector a camera counts with (SAC-61 · FS-1403)', () => {
  /**
   * The point of these tests is the *accuracy figures*, not the dropdown.
   *
   * A picker that offered two filenames would be a picker that makes the choice at
   * random — and the two filenames here are a detector with no measured accuracy at all
   * and one measured at 68.5% / 67.6%. Every case below asserts that the difference
   * between those two reaches the screen, because the one thing this control must not do
   * is present an unmeasured model as an equal option.
   */

  it('shows the measured accuracy on each option, and says so when there is none', async () => {
    mount(<Settings />)
    const select = (await screen.findByLabelText('Detection model')) as HTMLSelectElement
    const options = Array.from(select.options).map((o) => o.textContent ?? '')

    // The default, which has never been measured. The words matter: "never measured" is
    // not the same claim as 0%, and a UI that showed 0% would be the more confident of
    // the two while being the wrong one.
    expect(options[0]).toContain('sack-detector-cuval-v1')
    expect(options[0]).toContain('never measured')
    expect(options[0]).not.toContain('0.0%')

    // The site-tuned one, with its real figures and where its labels came from.
    expect(options[1]).toContain('precision 68.5%')
    expect(options[1]).toContain('recall 67.6%')
    expect(options[1]).toContain('assisted labels')
  })

  it('warns that the selected model has no measured accuracy at all', async () => {
    // A camera on the default is a camera counting with an unmeasured detector. That is
    // the state the whole system was in for four days with nothing on any screen saying
    // so, so it is asserted here rather than left as a comment.
    mount(<Settings />)
    expect(
      await screen.findByText(/sack-detector-cuval-v1 has no measured accuracy/),
    ).toBeTruthy()
  })

  it('warns that a measured model is still below the floor, with its numbers', async () => {
    // 68.5% is progress and it is not enough. The banner has to say both, because "we
    // measured it" reads as "it passed" unless the number is next to the floor.
    routes['/api/cameras'] = [{ ...CAMERA, detect_model: SITE_DETECTOR.path }]
    mount(<Settings />)
    const note = await screen.findByText(/below the 97% required/)
    expect(note.textContent).toContain('precision 68.5%')
    expect(note.textContent).toContain('sack-detector-north-out-v1')
  })

  it('sends the chosen path, and the empty string to go back to the default', async () => {
    const sent: string[] = []
    routes['PUT /api/cameras/1'] = (body?: string) => {
      sent.push(body ?? '')
      return { ...CAMERA, detect_model: JSON.parse(body ?? '{}').detect_model || null }
    }
    mount(<Settings />)
    const select = (await screen.findByLabelText('Detection model')) as HTMLSelectElement

    fireEvent.change(select, { target: { value: SITE_DETECTOR.path } })
    await waitFor(() => expect(sent.length).toBe(1))
    expect(JSON.parse(sent[0]).detect_model).toBe(SITE_DETECTOR.path)

    // Back to the default. `""`, not null — null on a PUT means "not part of this
    // request", so sending it would leave the override in place while the screen showed
    // it cleared.
    fireEvent.change(select, { target: { value: '' } })
    await waitFor(() => expect(sent.length).toBe(2))
    expect(JSON.parse(sent[1]).detect_model).toBe('')
  })

  it('puts the selection back when the server refuses it', async () => {
    // A select showing a model the server did not accept is the screen lying about which
    // detector this camera counts with — and the number it produces would then be
    // attributed to the wrong model in any later dispute.
    routes['PUT /api/cameras/1'] = () => {
      throw new Error("'models/typo.onnx' is not an installed counting detector")
    }
    mount(<Settings />)
    const select = (await screen.findByLabelText('Detection model')) as HTMLSelectElement
    fireEvent.change(select, { target: { value: SITE_DETECTOR.path } })

    expect(await screen.findByText(/is not an installed counting detector/)).toBeTruthy()
    await waitFor(() => expect(select.value).toBe(''))
  })

  it('offers an unusable detector but will not let it be selected', async () => {
    // Listed with its reason rather than filtered out. An operator who has just written a
    // sidecar with a typo needs to see the typo; a model that silently does not appear
    // teaches them nothing and looks like the install failed.
    routes['/api/detectors'] = [
      DEFAULT_DETECTOR,
      { ...SITE_DETECTOR, problem: "names layout 'yolov9', which this build cannot decode" },
    ]
    mount(<Settings />)
    const select = (await screen.findByLabelText('Detection model')) as HTMLSelectElement
    const broken = Array.from(select.options).find((o) => o.value === SITE_DETECTOR.path)
    expect(broken?.disabled).toBe(true)
    expect(broken?.textContent).toContain('unusable')
  })

  it('says the change needs a worker restart rather than implying it is live', async () => {
    // The category checkboxes ARE re-read on a TTL and say so. The detector is loaded once
    // at worker start, so repeating that wording here would be false in the direction that
    // matters: an operator would believe the new model was already counting.
    mount(<Settings />)
    expect(await screen.findByText(/Takes effect when this camera's worker next starts/)).toBeTruthy()
  })
})
