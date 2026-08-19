/**
 * Typed API client and live socket — the only place the dashboard talks to the
 * backend.
 *
 * Two rules the whole UI depends on:
 *
 * 1. **A number never appears without its caveats.** Every response type carries
 *    the fields that qualify a count (`bringUpModel`, `notes`, alert counts), and
 *    the screens are built so those are rendered next to the figure rather than on
 *    a separate tab nobody opens.
 * 2. **A stale screen must look stale.** The socket reports its own connection
 *    state and, on reconnect, tells the caller to resync from REST (FS-707).
 *    Silently continuing to show the last count received is how an operator ends
 *    up trusting a number from twenty minutes ago.
 */

export type SessionStatus = 'ACTIVE' | 'DEPARTING' | 'COMPLETED' | 'PROCESSING' | 'FAILED'
export type CameraStatus = 'OK' | 'OFFLINE' | 'POOR_VIEW' | 'UNREACHABLE'

export interface SessionSummary {
  id: number
  type: string
  area_id: number | null
  vehicle_label: string
  status: SessionStatus
  mode: string
  preexisting_sacks: boolean
  loaded_count: number
  removed_count: number
  net_count: number
  /** SAC-41 per-category totals. These count DISTINCT INDIVIDUALS SEEN, where
   *  `loaded_count` counts loading events — a different question, so they are never
   *  added to it or to each other. The UI says "seen" for exactly that reason. */
  human_count: number
  vehicle_count: number
  animal_count: number
  /** SAC-42. What was being counted during THIS load — on the row, so a completed load
   *  still explains its own zeros after somebody changes a camera's settings. `null` means
   *  the load did not pin a choice and followed the cameras. */
  detect_categories: string[] | null
  corrected_net: number | null
  started_at: string | null
  ended_at: string | null
  finalized_at: string | null
  /** SAC-58. Whole seconds, derived by the database from start and end.
   *
   *  `null` while the load is open — and that must be rendered as a running clock from
   *  `started_at`, never as `0`. A zero here would read as "the load took no time" on a
   *  load that has been running for an hour. */
  duration_s: number | null
  /** SAC-58. When the most recent count landed. Answers the question a total cannot:
   *  is this load still counting, or has it gone quiet? */
  last_count_at: string | null
  alert_count: number
  unreviewed_alert_count: number
  /** Some window of this session went unwatched — the count may be incomplete. */
  has_unverified_gap: boolean
}

export interface SessionNote {
  kind: string
  message: string
  at?: string
}

export interface CountEvent {
  id: number
  camera_id: number | null
  track_id: number
  vehicle_label: string
  type: 'LOAD' | 'REMOVE'
  source: string
  ts: string
  confidence: number
  evidence_asset_id: number | null
  /**
   * Seconds into the source video. Null on a live session, where `ts` is the real
   * world. On an upload `ts` is when the *analysis* ran, so this is the only
   * timestamp that means anything to someone watching the footage.
   */
  video_ts: number | null
}

export interface Correction {
  id: number
  original_net: number
  corrected_net: number
  reason: string | null
  evidence_ref: string | null
  actor: string
  created_at: string
}

export interface Alert {
  id: number
  session_id: number | null
  camera_id: number | null
  code: string
  severity: string
  message: string
  started_at: string
  ended_at: string | null
  evidence_asset_id: number | null
  reviewed_at: string | null
  /** Evidence provenance: `clip` is complete | partial | unavailable | failed. */
  extra: { clip?: string; clip_coverage?: number; reason?: string } | null
}

export interface Gap {
  id: number
  camera_id: number
  started_at: string
  ended_at: string
  status: string
}

export interface MediaAsset {
  id: number
  kind: string
  size_bytes: number
  /** Where the bytes are: a path under the media root, or `s3://bucket/key` for a
   *  SAC-59 session archive. The scheme is how a client knows which endpoint serves it —
   *  `/api/media/{id}` cannot serve an object-store asset and answers 409 if asked. */
  path: string
  camera_id: number | null
  ts_start: string | null
  ts_end: string | null
  retention_until: string | null
}

export interface SessionDetail extends SessionSummary {
  notes: SessionNote[]
  events: CountEvent[]
  corrections: Correction[]
  alerts: Alert[]
  gaps: Gap[]
  media: MediaAsset[]
  model_version_name: string | null
  bring_up_model: boolean
}

export interface Camera {
  id: number
  name: string
  area_id: number
  stream_url: string
  is_primary: boolean
  status: CameraStatus
  below_floor: boolean
  /**
   * Frames per second the detector is actually managing on this camera, which on a
   * CPU-only host is far below the rate the camera sends. `null` means no worker has
   * measured it — deliberately distinct from a measured low number.
   */
  analysis_fps: number | null
  /** What to tell the operator about this camera right now, built server-side so
   *  every surface says the same thing about the same camera. */
  banners: string[]
  probe: Record<string, unknown> | null
  calibration: Record<string, unknown> | null
  recording_policy: string
  recording_retention_days: number | null
  /** SAC-42. Which categories this camera detects. `null` means never configured — it is
   *  counting everything — and is deliberately different from `[]`, which is an operator
   *  having chosen to count nothing. The screen has to tell those apart. */
  detect_categories: string[] | null
  /** SAC-61. Which sack detector this camera runs. `null` means "the global default",
   *  and that is different from a copied-in path: a null follows `model.active` when
   *  somebody changes it, a stored path freezes this camera against a decision that has
   *  since moved on. */
  detect_model: string | null
}

export interface Area {
  id: number
  name: string
  /**
   * False when every camera in this area is in fixed-bed mode, so no camera ever
   * sees a whole vehicle and BR-11 auto-start cannot fire. Such an area counts
   * correctly once a session exists; somebody has to start it.
   */
  auto_sessions_possible: boolean
}

export interface CameraHealth {
  id: number
  name: string
  status: CameraStatus
  below_floor: boolean
  fps: number | null
  lag_ms: number | null
  analysis_fps: number | null
  banners: string[]
}

export interface Health {
  cameras: CameraHealth[]
  db: boolean
  redis: boolean
  /** Per-service liveness from the heartbeat keys. False = not running, or unknown.
   *  A service that is down must not be able to look like one that is up. */
  workers: Record<string, boolean>
  gpu: Record<string, unknown> | null
  model_version_name: string | null
  bring_up_model: boolean
}

export interface ModelVersion {
  id: number
  name: string
  engine_path: string
  is_active: boolean
  created_at: string
  precision: number | null
  recall: number | null
  dataset: string | null
  /** Cleared NFR-204 (P and R ≥ 0.97). Computed server-side by one rule. */
  validated: boolean
}

/**
 * SAC-61. One installed sack detector, offered as a choice for a camera.
 *
 * Distinct from `ModelVersion`, which is a registry row — that says what has been
 * *activated*, this says what is *installable*, and the two differed in the way that
 * mattered: the registry named an unmeasured detector as active while a measured one sat
 * unlisted on disk.
 *
 * `precision` and `recall` are `null` when nobody measured them. That must be rendered as
 * "never measured" and never as `0`, because those two are opposite claims and the number
 * 0 is the more confident of them.
 */
export interface Detector {
  /** The value to send back as `detect_model`. */
  path: string
  name: string
  /** What a camera with no override is running right now. */
  is_default: boolean
  layout: string
  input_size: number
  classes: string[]
  precision: number | null
  recall: number | null
  map50: number | null
  /** Where the labels behind those figures came from: `none`, `assisted`, `synthetic`,
   *  `human`. A precision measured against the model's own guesses is worth less than one
   *  measured against a person's count, and the difference is invisible in the number. */
  label_provenance: string | null
  /** The evaluation's own sentence about what was NOT measured, verbatim. */
  caveat: string | null
  meets_floor: boolean
  measured: boolean
  /** Why this file cannot be chosen. Listed rather than filtered out, so an operator
   *  whose sidecar has a typo can see the typo. */
  problem: string | null
}

export interface Storage {
  used_pct: number
  total_bytes: number
  free_bytes: number
  by_kind: Record<string, number>
  level: 'OK' | 'WARN' | 'ALERT' | 'STOP'
}

export interface Upload {
  id: number
  filename: string
  size_bytes: number
  status: string
  progress: number
  error: string | null
  total_frames: number | null
  session_id: number | null
  /** Whose calibration this file was counted against. Null means whole-frame. */
  camera_id: number | null
  created_at: string
  eta_seconds: number | null
  /** When the row last actually moved. Null on older rows. */
  updated_at: string | null
}

export interface Paged<T> {
  items: T[]
  page: { total: number; page: number; per_page: number }
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly detail?: unknown,
  ) {
    super(message)
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  })
  if (!response.ok) {
    let detail: unknown
    let message = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      detail = body?.detail ?? body
      // The API's refusal messages are written for operators (the exact FS-802
      // upload strings, for instance), so they are surfaced verbatim instead of
      // being replaced by a generic failure.
      if (typeof detail === 'string') message = detail
      else if (detail && typeof detail === 'object' && 'error' in detail)
        message = String((detail as { error: unknown }).error)
    } catch {
      /* a non-JSON error body: the status line is all we have */
    }
    throw new ApiError(response.status, message, detail)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

function query(params: Record<string, unknown>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const api = {
  areas: () => request<Area[]>('/api/areas'),
  createArea: (name: string) =>
    request<Area>('/api/areas', { method: 'POST', body: JSON.stringify({ name }) }),
  renameArea: (id: number, name: string) =>
    request<Area>(`/api/areas/${id}`, { method: 'PUT', body: JSON.stringify({ name }) }),
  setAreaMode: (id: number, mode: 'AUTO' | 'MANUAL') =>
    request<Area>(`/api/areas/${id}/mode`, { method: 'PUT', body: JSON.stringify({ mode }) }),

  cameras: () => request<Camera[]>('/api/cameras'),
  /** SAC-43: there was no way to remove a camera, so every wrong URL was permanent. */
  deleteCamera: (id: number) =>
    request<void>(`/api/cameras/${id}`, { method: 'DELETE' }),
  createCamera: (body: {
    name: string
    area_id: number
    stream_url: string
    is_primary: boolean
  }) => request<Camera>('/api/cameras', { method: 'POST', body: JSON.stringify(body) }),
  updateCamera: (
    id: number,
    body: Partial<
      Pick<Camera, 'name' | 'stream_url' | 'is_primary' | 'detect_categories' | 'detect_model'>
    >,
  ) =>
    request<Camera>(`/api/cameras/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  setCalibration: (
    id: number,
    body: {
      loading_zone: [number, number][]
      bed_band: { y1: number; y2: number }
      /** FS-103/OQ-18: the bed drawn directly, for cameras that never see a whole
       *  truck. Omitted keeps FS-306's vehicle-derived zone. */
      fixed_bed_zone?: [number, number][] | null
    },
  ) =>
    request<Camera>(`/api/cameras/${id}/calibration`, {
      method: 'PUT',
      body: JSON.stringify({ ...body, ref_frame: true }),
    }),
  setRecording: (id: number, policy: string, retention_days: number | null) =>
    request<Camera>(`/api/cameras/${id}/recording`, {
      method: 'POST',
      body: JSON.stringify({ policy, retention_days }),
    }),

  sessions: (filters: Record<string, unknown> = {}) =>
    request<Paged<SessionSummary>>(`/api/sessions${query(filters)}`),
  session: (id: number) => request<SessionDetail>(`/api/sessions/${id}`),
  // `detect_categories` omitted rather than sent as null when the operator did not
  // choose: omitted means "follow the cameras, including if they change", which is a
  // different and better default than freezing today's settings onto the load.
  startSession: (area_id: number, detect_categories?: string[]) =>
    request<SessionSummary>('/api/sessions/start', {
      method: 'POST',
      body: JSON.stringify(
        detect_categories === undefined ? { area_id } : { area_id, detect_categories },
      ),
    }),
  endSession: (id: number) =>
    request<SessionSummary>(`/api/sessions/${id}/end`, { method: 'POST' }),
  addCorrection: (
    id: number,
    body: { corrected_net: number; reason?: string; evidence_ref?: string },
  ) =>
    request<Correction>(`/api/sessions/${id}/corrections`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  /** `active: true` = the condition is still happening (banners);
   *  `unreviewed: true` = nobody has looked at it yet (the FS-604 queue).
   *  They are different questions — do not answer one with the other. */
  alerts: (filters: Record<string, unknown> = {}) => request<Alert[]>(`/api/alerts${query(filters)}`),
  reviewAlert: (id: number) => request<Alert>(`/api/alerts/${id}/review`, { method: 'POST' }),

  uploads: () => request<Upload[]>('/api/uploads'),
  upload: (id: number) => request<Upload>(`/api/uploads/${id}`),
  cancelUpload: (id: number) => request<Upload>(`/api/uploads/${id}/cancel`, { method: 'POST' }),
  uploadFile: async (file: File, cameraId?: number | null): Promise<Upload> => {
    const form = new FormData()
    form.append('file', file)
    // Omitted rather than sent empty when no camera is chosen: the field is typed
    // `int | None` server-side and an empty string is not either of those.
    if (cameraId != null) form.append('camera_id', String(cameraId))
    const response = await fetch('/api/uploads', { method: 'POST', body: form })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      const detail = body?.detail ?? body
      const message =
        detail && typeof detail === 'object' && 'error' in detail
          ? String((detail as { error: unknown }).error)
          : `${response.status} ${response.statusText}`
      throw new ApiError(response.status, message, detail)
    }
    return (await response.json()) as Upload
  },

  health: () => request<Health>('/api/health'),

  detectionCategories: () => request<DetectionCategories>('/api/detection-categories'),
  setDetectionCategories: (selected: string[]) =>
    request<DetectionCategories>('/api/detection-categories', {
      method: 'PUT',
      body: JSON.stringify({ selected }),
    }),
  storage: () => request<Storage>('/api/storage'),
  models: () => request<ModelVersion[]>('/api/models'),
  /** SAC-61. The detectors installed on the box, with what is measured about each. */
  detectors: () => request<Detector[]>('/api/detectors'),

  /** SAC-59. Build this session's zip and put it in the object store.
   *
   *  Separate from the download on purpose: this is the call that can fail, and it fails
   *  with a reason (409 no store configured, 502 store unreachable). A download link that
   *  built the archive on demand would hide both. */
  archiveSession: (id: number) =>
    request<SessionArchive>(`/api/sessions/${id}/archive`, { method: 'POST' }),
}

/** SAC-59. What `archiveSession` reports back. */
export interface SessionArchive {
  session_id: number
  key: string
  uri: string
  size_bytes: number
  raw_bytes: number
  videos: number
}

export const mediaUrl = (id: number) => `/api/media/${id}`
/** The stored zip. A plain href rather than a fetch: the browser's own download UI
 *  handles a large file better than anything this app would build, and there is nothing
 *  to render. Returns 404 until the archive has been created. */
export const sessionArchiveUrl = (id: number) => `/api/sessions/${id}/archive.zip`
export const streamUrl = (cameraId: number) => `/stream/${cameraId}.mjpeg`

// ── Live socket ────────────────────────────────────────────────────────────

/** SAC-41. What is being detected and counted.
 *
 *  `available` comes from the server rather than being a constant here, so the checkbox
 *  list cannot fall behind the backend's vocabulary — a category the API can count and
 *  the UI cannot show is a feature that appears not to exist. */
export interface DetectionCategories {
  available: string[]
  selected: string[]
  /** Seconds before a change reaches the workers. They re-read on a TTL, so a tick is
   *  not instant; the screen says so rather than implying otherwise. */
  apply_delay_s: number
  /** True when Sack is unticked. Automatic load start/end rides on the mill model's
   *  vehicle class, and that model does not run then. */
  manual_sessions_required: boolean
}

export type LiveMessage =
  | { t: 'hello'; resync: string[]; bring_up_model: boolean; model_version_name: string | null }
  // The server sends this every 10 s whether or not anything is happening, so the
  // client can tell "nothing is going on" from "nothing is reaching me". `ts` is what
  // it was sent at; the watchdog only needs the arrival, but the stamp makes a
  // stalled feed diagnosable from a browser console.
  | { t: 'ping'; ts?: string }
  | {
      t: 'count'
      session_id: number
      vehicle: string
      loaded: number
      removed: number
      net: number
      // Every total, on every message. The screen advances its figures from this, so a
      // payload carrying only the sack pair would leave People frozen until a reload —
      // right in the database and stale on the screen.
      human_count: number
      vehicle_count: number
      animal_count: number
      event: 'LOAD' | 'REMOVE' | 'HUMAN' | 'VEHICLE' | 'ANIMAL'
      ts: string
    }
  | { t: 'session'; session_id: number; status: SessionStatus }
  | { t: 'alert'; id: number; code: string; severity: string; camera_id: number | null; session_id: number | null }
  | { t: 'camera'; camera_id: number; status: CameraStatus; analysis_fps?: number }
  | { t: 'upload'; upload_id: number; status: string; progress: number; eta_seconds: number | null }

/**
 * What the live feed is doing.
 *
 * `connecting` / `open` / `closed` are the socket's own states. `silent` is not: it
 * is an OPEN socket that has stopped delivering, which `LiveContext` detects with a
 * watchdog. It exists as a separate value because it needs different words on
 * screen — "reconnecting" would tell an operator the client is doing something about
 * it, and in this state nothing is.
 */
export type ConnectionState = 'connecting' | 'open' | 'closed' | 'silent'

export interface LiveHandlers {
  onMessage: (message: LiveMessage) => void
  onState: (state: ConnectionState) => void
  /** Called on every (re)connect. FS-707: the client must refetch rather than
   *  assume it saw everything that happened while it was away. */
  onResync: () => void
}

/** Connect with backoff, reporting state so the UI can show that it is stale. */
export function connectLive(handlers: LiveHandlers): () => void {
  let socket: WebSocket | null = null
  let attempt = 0
  let closed = false
  let timer: number | undefined
  let keepAlive: number | undefined

  const open = () => {
    if (closed) return
    handlers.onState('connecting')
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
    socket = new WebSocket(`${scheme}://${window.location.host}/ws`)

    socket.onopen = () => {
      attempt = 0
      handlers.onState('open')
      handlers.onResync()
      // The server reads from the socket to notice a disconnect promptly, so a
      // periodic client message is what keeps that detection timely.
      keepAlive = window.setInterval(() => socket?.send('ping'), 20_000)
    }
    socket.onmessage = (event) => {
      try {
        handlers.onMessage(JSON.parse(event.data) as LiveMessage)
      } catch {
        /* a malformed frame must not tear down the live view */
      }
    }
    socket.onclose = () => {
      window.clearInterval(keepAlive)
      handlers.onState('closed')
      if (closed) return
      attempt += 1
      // 1, 2, 4, 8, 16, capped at 20 s — the same shape as the RTSP backoff, so a
      // reconnect storm cannot be what takes the API down.
      timer = window.setTimeout(open, Math.min(1000 * 2 ** (attempt - 1), 20_000))
    }
    socket.onerror = () => socket?.close()
  }

  open()
  return () => {
    closed = true
    window.clearTimeout(timer)
    window.clearInterval(keepAlive)
    socket?.close()
  }
}
