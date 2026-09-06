/**
 * Typed API client and live socket — the only place the dashboard talks to the
 * backend.
 *
 * Two rules the whole UI depends on:
 *
 * 1. **A number never appears without what qualifies it.** A response that carries a
 *    count also carries what would make somebody read it differently — a correction, the
 *    per-camera figures behind it, whether the load is still open — and the screens
 *    render those beside the figure rather than on a tab nobody opens. Where a figure is
 *    not known the type says `null`, never 0, because those are opposite claims.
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
  /**
   * FS-305. The server's sentence saying a count on this load could not be saved, so the
   * total is lower than what was counted — or `null` when there is nothing to say.
   *
   * Rendered VERBATIM, for the reason `Caveats.tsx` and `CameraBanners.tsx` give: the
   * words are the value, and a second version of them here would give the mill two
   * accounts of one fact and the count sheet a third.
   *
   * `null` on every clean load, which is the load-bearing half. A page that marks every
   * load trains the mill to scroll past the mark.
   */
  count_integrity: string | null
  /** Some window of this session went unwatched — the count may be incomplete. */
  has_unverified_gap: boolean
  /**
   * SAC-67. **The load's count** — the one figure to display.
   *
   * Resolved server-side by one function ranking FOUR sources: a correction if one was
   * made, otherwise the reconciled count (SAC-117 — each distinct sack counted once across
   * the cameras that saw it), otherwise the highest per-camera tally, otherwise
   * `net_count`. Rank 2 was missing from this line and it is the rank that IS the figure on
   * every two-camera load taken since SAC-117. It is on the list payload as well as
   * the detail one, which is what lets the Loads table and a load's own page show the same
   * number. Re-deriving it here would give a two-camera load its own total on one screen
   * and the higher camera's figure on the other.
   */
  final_count: number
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
  /**
   * `red` or `orange`, from the FS-601 catalogue.
   *
   * **Two values, and they cannot say everything that matters.** `CAMERA_OFFLINE` and a
   * failed count write are both `red`, and they are not the same claim: one says sacks
   * may have gone unseen, the other says a sack WAS seen and its total is short. The
   * distinction lives in `code` and in `message`, never in this field — so nothing here
   * may treat red as one meaning.
   */
  severity: string
  message: string
  /** The FS-601 catalogue's heading for `code`, built server-side. Rendered verbatim. */
  banner: string
  started_at: string
  ended_at: string | null
  evidence_asset_id: number | null
  reviewed_at: string | null
  /**
   * Whatever the writer of this row put on it. Two families of key so far, and the type
   * declares both because a type that declares one makes the other unreadable.
   *
   * Evidence provenance: `clip` is complete | partial | unavailable | failed, with
   * `clip_coverage` when partial, and `evidence`/`evidence_reason` where there was never
   * going to be footage (SAC-57).
   *
   * The count-write fault (FS-305): `fault`, and then WHICH sack it was — `event_type` and
   * `track_id` — plus `attempts`, and `resolved_at` once the retry landed. These were on the
   * wire with nothing declared and nothing reading them, so `tsc` would have rejected the
   * first component that tried: a channel that exists end to end and cannot be consumed,
   * which is the shape of failure this whole area exists to close. `Alerts.tsx` reads them.
   *
   * Optional and loosely typed on purpose. This is a JSONB column written by several
   * services and by builds of different ages — a row from a deployed database may carry
   * none of these — so every read is a narrowing, never an assumption.
   */
  extra: {
    clip?: string
    clip_coverage?: number
    reason?: string
    evidence?: string
    evidence_reason?: string
    fault?: string
    event_type?: string
    track_id?: number
    /** Which vehicle the sack was going onto. Part of the sack's identity, because the
     *  counting engine's key is (track, vehicle, type) and the table's is not. */
    vehicle?: string
    attempts?: number
    resolved_at?: string | null
  } | null
}

/** Written into `extra.fault` by the count-write failure path. Mirrors
 *  `app/services/count_integrity.COUNT_WRITE_FAULT`; the name is the wire contract. */
export const COUNT_WRITE_FAULT = 'count_write_failed'

/** What a count-write failure's message has always begun with. Mirrors
 *  `app/services/count_integrity.COUNT_WRITE_MESSAGE_PREFIX`.
 *
 *  The fallback for rows written before `extra.fault` existed — `extra` NULL on every one of
 *  them in the pilot's own table. Declared here, beside the marker, so the load's sentence
 *  and the FS-604 queue recognise the same set of rows: they did not, and the queue was the
 *  half that could not see the legacy rows the sentence pointed it at. */
export const COUNT_WRITE_MESSAGE_PREFIX = 'Event write failed'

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

/**
 * One camera's own tally on one load.
 *
 * **Every count here is THIS CAMERA's, never a session total.** That is the whole reason the
 * three figures are on the wire: on a cross-checked load the session columns hold the sum of
 * both cameras' events — `loaded_count` 77 for a truck that took 40 — so a screen printing
 * those beside the load's headline says "77 put on, 0 taken off" under a count of 40, and
 * asserts that 37 sacks came back off a truck nothing came off. The figures that make the
 * sentence true are the winning camera's own.
 */
export interface PerCameraCount {
  camera_id: number
  camera_name: string
  net_count: number
  /** This camera's own +1s: sacks it saw settle on the bed. */
  loaded_count: number
  /** This camera's own -1s: sacks it saw come back off. 0 on every camera when nothing came
   *  off, which is the point — it is not a stand-in for "unknown". */
  removed_count: number
  /**
   * True for EVERY camera holding the highest tally, so a tie reads as a tie rather than one
   * camera being crowned over another that agreed with it.
   *
   * Decided server-side by the one consolidation function, so a screen cannot pick a different
   * winner than the count sheet.
   */
  is_highest: boolean
  /** When this camera's most recent count landed. `null` if it has not counted since the tally
   *  was rebuilt — a 30-apart pair reads differently depending on whether the low camera
   *  stopped an hour ago or is still going. */
  last_count_at: string | null
}

/**
 * What the cameras on one truck agree and disagree about.
 *
 * `null` when fewer than two cameras counted, in which case the screen says nothing
 * about cameras at all — a cross-check panel showing one camera implies a comparison
 * that did not happen.
 */
export interface Consolidated {
  /** The load's count: the highest per-camera figure. */
  count: number
  /** Highest minus lowest. A widening gap is how a mill learns a camera needs moving. */
  gap: number
  agree: boolean
  /** The server's sentence about the gap, shown verbatim so the words cannot drift
   *  between this screen and the count sheet. */
  note: string
}

/**
 * The load's count as DISTINCT sacks across its cameras (SAC-117).
 *
 * `null` for every load one camera watched, every upload, and every load that finished
 * before the reconciliation existed — the same absence `consolidated` uses, and for the
 * same reason: one camera cannot corroborate itself.
 *
 * When this is present it IS `final_count`, and `per_camera` becomes the evidence for it
 * rather than the source of it.
 */
export interface Reconciled {
  /** Distinct sacks — LOAD clusters minus REMOVE clusters. This is the load's figure. */
  net: number
  loaded: number
  removed: number
  /** Sacks two or more cameras saw. Counted once each, not once per camera. */
  corroborated: number
  /** Sacks one camera saw alone. Mostly-single-camera is a figure worth hand-checking. */
  single_camera: number
  /** Every crossing not counted, both reasons together — the margin on this figure. */
  dropped: number
  /** Single-camera LOAD crossings below the confidence bar. Probably never happened, so
   *  the figure is right without them. */
  dropped_unconfident: number
  /** Single-camera REMOVE crossings nothing corroborated. These probably DID happen, so
   *  the figure reads HIGH by this many — a different claim from the line above, which is
   *  why the server counts them apart. */
  dropped_uncorroborated_remove: number
  camera_count: number
  /** The server's sentence, shown verbatim so no two screens word it differently. */
  note: string
}

export interface SessionDetail extends SessionSummary {
  /** Every camera that counted on this load, highest first. `[]` for every load taken
   *  before per-camera counting existed. */
  per_camera: PerCameraCount[]
  consolidated: Consolidated | null
  reconciled: Reconciled | null
  notes: SessionNote[]
  events: CountEvent[]
  corrections: Correction[]
  alerts: Alert[]
  gaps: Gap[]
  media: MediaAsset[]
  model_version_name: string | null
  bring_up_model: boolean
}

/** RTSP CCTV, or the IP Webcam app on an Android phone. The difference is a URL
 *  shape rather than a different screen, so it is shown as a word and nothing branches
 *  on it in the UI. */
export type CameraKind = 'RTSP' | 'IPWEBCAM'

export interface Camera {
  id: number
  name: string
  area_id: number
  stream_url: string
  kind: CameraKind
  /**
   * This camera contributes a sack count at its loading point.
   *
   * More than one camera per point may have it, and that is the cross-check the mill
   * wants — a second camera on the same truck is how a missed sack gets caught. It is
   * deliberately NOT `is_primary`, which means something else (whose picture is the
   * point's main view) and would have had to mean both.
   */
  counts_sacks: boolean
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
   * The yard's own words for where this is — "Front weighbridge side". Optional, and
   * `null` when nobody wrote one: a loading point with no note renders without one
   * rather than with an invented description.
   */
  note: string | null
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

/** SAC-66. The mill's own settings, one row. */
export interface SiteSettings {
  site_name: string
  auto_start_loads: boolean
  clip_retention_days: number
}

/**
 * The front page's figures, computed server-side.
 *
 * `busiest_area` is `null` when nothing has been loaded today, and the screen says so in
 * words. A busiest point of "—, 0 loads" would be a fact the mill did not state.
 */
export interface DashboardToday {
  date: string
  sacks_today: number
  loads_finished: number
  loads_running: number
  busiest_area: { id: number; name: string; loads: number } | null
  /** Seven entries, oldest first, today last. */
  week: { day: string; sacks: number }[]
}

/** The same arithmetic as `DashboardToday`, narrowed to one loading point. */
export interface AreaToday {
  sacks_today: number
  loads_finished: number
  /** `null` when nothing has finished here today. Rendered as words, never as 0 — an
   *  average of zero sacks a truck is a claim, and it is not the one being made. */
  avg_per_load: number | null
  minutes_total: number
  /** Six entries, oldest first, today last. */
  week: { day: string; sacks: number }[]
}

/**
 * SAC-68. What happened when the camera was probed just now.
 *
 * `detail` is the server's sentence, shown verbatim. For an IP Webcam phone it names
 * which candidate URL answered, or every candidate that was tried — "cannot reach the
 * camera" with no detail is the thing `ops/usb-to-cloud.md` records as having wasted
 * hours, so the words are the server's and are not summarised here.
 */
export interface CameraProbe {
  ok: boolean
  detail: string
  width?: number
  height?: number
  fps?: number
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

/**
 * `status` on an `ApiError` when the request never reached a server at all.
 *
 * Zero because there was no HTTP response to take a status from, and callers that branch on
 * a status (`exc.status === 404`) must not match this by accident.
 */
export const NO_RESPONSE = 0

/**
 * What a screen says when nothing answered.
 *
 * `fetch` rejects with the BROWSER'S words for a dead server — `Failed to fetch` in
 * Chromium, `NetworkError when attempting to fetch resource.` in Firefox — and every screen
 * in this product renders that verbatim inside its own sentence: *"The loads could not be
 * read: Failed to fetch"*. A mill cannot act on that, and it does not say what has actually
 * happened.
 *
 * Three things are worth saying and only the third is obvious:
 *
 * 1. what failed — this screen could not reach the system;
 * 2. **that counting is probably still running.** The cameras are separate processes writing
 *    straight to the database; the dashboard being unreachable does not stop a single sack
 *    being counted. Without this sentence the natural reading of a blank screen during a
 *    load is that the count has been lost, which would send somebody to restart the one
 *    thing that is still working;
 * 3. what to do.
 */
export const NO_RESPONSE_MESSAGE =
  'this screen cannot reach the counting system. Counting itself may well be running — ' +
  'the cameras record straight to the database and do not go through this screen. ' +
  'If the system was just restarted, wait a moment and try again; otherwise it needs starting.'

/**
 * The sentence to show for a refusal body, or `null` to fall back to the status line.
 *
 * **One function, because this is the THIRD time this parse has been wrong in this file.**
 * The first was SAC-81 — reading `detail.error` before `detail.detail`, which threw away
 * the diagnosis and put "the stream could not be opened" on screen for a server that had
 * already worked out that the address is unreachable and the stream has to be pushed. The
 * second was the copy of that parse in `uploadFile`, where a plain-string `detail` was
 * dropped and `500 could not store the upload: [Errno 28] No space left on device` reached
 * an operator as `500 Internal Server Error`. Both were the same defect: the server said
 * something useful and the client replaced it with a status code. The pattern is what needs
 * fixing, not each instance, so both call sites now come here and a fourth copy has nowhere
 * to grow. (`CameraOut.banners` shipped with no consumer at all while two tickets claiming
 * to surface it were closed — same family, one field over.)
 *
 * The third instance, fixed here: **FastAPI's own validation errors are an ARRAY**, and
 * `typeof [] === 'object'` in JavaScript, so an array walked into the object branch, found
 * no `.detail` and no `.error`, and left the status line standing. Measured against a real
 * 422 from `POST /api/cameras` with an unknown `kind`:
 *
 * | what the operator saw | what the server said |
 * |---|---|
 * | `422 Unprocessable Entity` | `Input should be 'RTSP' or 'IPWEBCAM'` |
 *
 * The array is checked before the object branch because `typeof [] === 'object'` would
 * otherwise send it there. **That ordering is defensive rather than load-bearing, and this
 * comment used to overstate it**: measured by moving the block below the object branch,
 * behaviour is identical (tsc 0, vitest 0), because an array carries neither `detail` nor
 * `error`, so the object branch falls through and returns `null`. Deleting the block is
 * what breaks (vitest 1). So it is the BRANCH that is load-bearing; the position keeps it
 * true of any future object branch that reads a key an array could have — `length`, say —
 * rather than of this one.
 */
/**
 * What each body field is CALLED on the screen the operator is looking at.
 *
 * The same reason `KIND_WORDS` exists, one level down: a refusal has to name something the
 * operator can see. FastAPI names the field from the schema, so a camera added with the
 * address cleared said
 *
 *     stream_url: String should have at least 1 character
 *
 * beside a box labelled **Camera address** — a column name and a Python type in a sentence
 * meant for a mill. A field with no entry here keeps its API name, which is honest: an
 * unrecognised field is better named badly than named wrongly.
 *
 * `cameras.test.tsx` renders the dialog and looks each of these words up as a LABEL, so a
 * relabelled field cannot leave this table pointing at words that are no longer on screen.
 */
export const FIELD_WORDS: Record<string, string> = {
  name: 'Give it a name',
  area_id: 'Which loading point',
  kind: 'What kind of camera',
  stream_url: 'Camera address',
}

/**
 * SAC-82. Where a relayed camera's video has to be sent, as the server generated it.
 *
 * The credentials are NAMED and not carried: `publish_user_setting` is the key in `.env`
 * that holds the publish user, not the user. A password on the wire to a browser is a
 * password in a screenshot, and this stack has no login of its own (R-06).
 */
export interface RelayTarget {
  /** `app/stream` — the ingest path this camera owns and no other camera may share. */
  path: string
  publish_url: string
  publish_user_setting: string
  publish_pass_setting: string
  config_command: string
  /** Whether the ingest server already knows this path, or has to be regenerated first. */
  ready: boolean
}

export interface RelayedCamera {
  camera: Camera
  relay: RelayTarget
}

export function refusalMessage(detail: unknown): string | null {
  // The API's refusal messages are written for operators (the exact FS-802 upload strings,
  // for instance), so they are surfaced verbatim instead of being replaced by a generic
  // failure.
  if (typeof detail === 'string') return detail || null
  if (Array.isArray(detail)) {
    // FastAPI: `[{loc: ['body','kind'], msg: "Input should be 'RTSP' or 'IPWEBCAM'", …}]`.
    // The field is named from `loc` because "Input should be …" alone does not say WHICH
    // input, and a body with several bad fields is several sentences — in the screen's
    // words, via `FIELD_WORDS`, because `loc` carries the schema's.
    const lines = detail
      .map((item) => {
        const entry = item as { loc?: unknown; msg?: unknown }
        if (typeof entry?.msg !== 'string' || !entry.msg) return null
        const where = Array.isArray(entry.loc)
          ? entry.loc
              .filter((part) => part !== 'body' && typeof part !== 'number')
              .map((part) => FIELD_WORDS[String(part)] ?? String(part))
              .join('.')
          : ''
        return where ? `${where}: ${entry.msg}` : entry.msg
      })
      .filter((line): line is string => line !== null)
    return lines.length > 0 ? lines.join('; ') : null
  }
  if (detail && typeof detail === 'object') {
    // SAC-81: `detail` before `error`. A refused camera answers with BOTH — `error` is the
    // headline that fits every failure ("the stream could not be opened") and `detail` is
    // the sentence that says which one it actually was and what to do about it. Reading
    // `error` first threw the whole diagnosis away at the door, so a server that had worked
    // out "this address is not reachable from here, push the stream instead" still put "the
    // stream could not be opened" on the screen. That is half of the owner's "didnt show
    // any warning message": there was a message, and it was the one sentence that says
    // nothing.
    const shape = detail as { detail?: unknown; error?: unknown }
    // Recursive on `detail`, so a nested array or string is read by the same rules rather
    // than by a second set written here.
    const inner = 'detail' in shape ? refusalMessage(shape.detail) : null
    if (inner) return inner
    if ('error' in shape) return String(shape.error)
  }
  return null
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    })
  } catch (exc: unknown) {
    // A rejected `fetch` is not a failed request, it is no request: nothing answered. The
    // browser's own wording is kept as the `detail` — it is the only clue to a DNS or TLS
    // fault, and an on-call engineer reading a screenshot needs it — while the sentence a
    // person reads is ours. See NO_RESPONSE_MESSAGE.
    throw new ApiError(NO_RESPONSE, NO_RESPONSE_MESSAGE, exc)
  }
  if (!response.ok) {
    let detail: unknown
    let message = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      detail = body?.detail ?? body
      message = refusalMessage(detail) ?? message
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
  /** The note is the yard's own words for the place and is sent with the name, because
   *  the form asks for both at once. NOT in contract §3 — reported to the orchestrator. */
  createArea: (name: string, note?: string) =>
    request<Area>('/api/areas', {
      method: 'POST',
      body: JSON.stringify(note === undefined ? { name } : { name, note }),
    }),
  renameArea: (id: number, name: string) =>
    request<Area>(`/api/areas/${id}`, { method: 'PUT', body: JSON.stringify({ name }) }),
  /** Settings offers "Remove" on a loading point. NOT in contract §3 — reported to the
   *  orchestrator; the shape is the sibling of `deleteCamera`, which does exist. */
  deleteArea: (id: number) => request<void>(`/api/areas/${id}`, { method: 'DELETE' }),

  cameras: () => request<Camera[]>('/api/cameras'),
  /** SAC-43: there was no way to remove a camera, so every wrong URL was permanent. */
  deleteCamera: (id: number) =>
    request<void>(`/api/cameras/${id}`, { method: 'DELETE' }),
  /**
   * Add a camera.
   *
   * Build the body as a literal of exactly the fields being set. The API refuses a request
   * field its schema does not know rather than dropping it silently, so handing it a whole
   * `Camera` read back from `cameras()` is a 422 — `CameraOut` carries fields (`status`,
   * `banners`, `analysis_fps`) that no request model has.
   */
  createCamera: (body: {
    name: string
    area_id: number
    stream_url: string
    is_primary: boolean
    /** NOT in contract §3, which only adds these to the response. Reported. */
    kind?: CameraKind
    counts_sacks?: boolean
  }) => request<Camera>('/api/cameras', { method: 'POST', body: JSON.stringify(body) }),
  /**
   * SAC-82. Add a camera this server cannot reach, and get back where to send its video.
   *
   * No address is sent, because the operator does not have one that works from here — that
   * is the whole reason this route exists. The server allocates an ingest path no other
   * camera holds and answers with the RTMP address to publish to.
   *
   * Written BELOW `createCamera` on purpose. Inserted above it, the warning block that
   * belongs to `createCamera` was left sitting on this function — two doc comments on the
   * relay route and none on the one whose 422 the warning is about. Review caught it; the
   * order is the fix.
   */
  createRelayCamera: (body: {
    name: string
    area_id: number
    is_primary: boolean
    counts_sacks: boolean
  }) =>
    request<RelayedCamera>('/api/cameras/relay', { method: 'POST', body: JSON.stringify(body) }),
  /**
   * Change one or more of a camera's settings.
   *
   * Send only the fields being changed. The type permits a wider object than the API accepts
   * — a `Partial<Camera>` held in a variable passes structurally — and the server now refuses
   * unknown fields, so spreading a fetched camera in here is a 422 rather than a no-op.
   */
  updateCamera: (
    id: number,
    body: Partial<
      Pick<
        Camera,
        | 'name'
        | 'stream_url'
        | 'is_primary'
        | 'detect_model'
        /** `counts_sacks` is written from the camera screen's toggle and from Settings.
         *  NOT in contract §3 — reported to the orchestrator. */
        | 'counts_sacks'
        | 'kind'
      >
    >,
  ) =>
    request<Camera>(`/api/cameras/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  /**
   * Store this camera's traced bed and watched part (FS-103).
   *
   * Back, with a screen behind it. It was removed when the calibration screen was dropped —
   * *"calibration is not something this UI shows at all"* — and the consequence was the
   * defect SAC-80 is about: tracing a bed became a hand-written API call, so a camera in the
   * field ended up holding the whole frame as its bed, which silences every explanation the
   * product has for a count of zero.
   *
   * Coordinates are fractions of the frame, 0 to 1, never pixels. The server validates by
   * converting to pixels against this camera's probed size and refuses a shape that would be
   * degenerate — including a bed that covers the watched part, which is the one this endpoint
   * used to accept.
   *
   * **The screen pre-empts SOME of those refusals, not all of them**, and the difference is
   * which ones need the camera's pixel size. From the shapes alone it can see an outline that
   * MEETS itself — crossing, touching, or doubling back onto another part of itself — too few
   * corners, a shape enclosing no area, an upside-down band and the coverage rule, and it
   * disables Save with the reason named for those. THREE need the probed frame size the screen
   * does not have — a bed, a band or a watched part too small in PIXELS — and those arrive as
   * the server's own sentence after the save, shown verbatim. Three rather than "exactly
   * three": a fourth needs the frame size as well and takes a watched part AND a band both
   * inside one pixel to reach, and its sentence is developer-facing.
   *
   * (There is no separate "bed drawn on a line"
   * refusal — that IS `polygonArea(bed) <= AREA_THAT_IS_NO_AREA`, already named by "enclosing
   * no area". Listing it twice was this branch's own doing, and the identical duplicate was
   * corrected in `docs/TROUBLESHOOTING.md` one commit before this file.)
   *
   * The corrections this one comment has needed, kept because the list is the argument for
   * reading it carefully: the first version claimed the screen caught everything; the second
   * named two of the three; the third left out the enclosing-no-area refusals; the fourth said
   * "crosses itself" for a rule widened to three causes and "a flat bed" for one that had
   * stopped meaning axis-aligned; the fifth listed one rule twice; the sixth said "exactly
   * three" of a count that is three only if you discount a fourth.
   */
  setCalibration: (
    id: number,
    body: {
      loading_zone: [number, number][]
      bed_band: { y1: number; y2: number }
      fixed_bed_zone?: [number, number][] | null
      // An optional line-crossing counting line: two ends plus a point on the truck side.
      // Null (or omitted) keeps the camera on bed counting, matching the server's default.
      counting_line?: {
        a: [number, number]
        b: [number, number]
        inside: [number, number]
      } | null
      // `ref_frame` is deliberately absent. The server's `CalibrationIn.ref_frame` is a BOOL
      // defaulting to true, and this type declared it `string | null` — so a caller obeying
      // the type would have been refused with a 422. Nothing here sends it; the field is
      // omitted rather than declared wrongly.
    },
  ) =>
    request<Camera>(`/api/cameras/${id}/calibration`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  // Removed with the screens that called them, rather than left as a suggestion that those
  // screens exist: `setRecording` (per-camera retention, superseded by the one site-wide
  // "how long to keep recordings"), and `setAreaMode` (per-point AUTO/MANUAL, superseded by
  // the site-wide "how loads start"). The endpoints still exist server-side.

  sessions: (filters: Record<string, unknown> = {}) =>
    request<Paged<SessionSummary>>(`/api/sessions${query(filters)}`),
  session: (id: number) => request<SessionDetail>(`/api/sessions/${id}`),
  startSession: (area_id: number) =>
    request<SessionSummary>('/api/sessions/start', {
      method: 'POST',
      body: JSON.stringify({ area_id }),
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
    let response: Response
    try {
      response = await fetch('/api/uploads', { method: 'POST', body: form })
    } catch (exc: unknown) {
      throw new ApiError(NO_RESPONSE, NO_RESPONSE_MESSAGE, exc)
    }
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      const detail = body?.detail ?? body
      // This route used to hold its own copy of the parse — the second of the three
      // described on `refusalMessage`, and it dropped a plain-string `detail`, which is the
      // shape of the one refusal here that matters most: `500 could not store the upload:
      // [Errno 28] No space left on device` reached the operator as "500 Internal Server
      // Error". It shares the one function now; a copy is how the next shape gets missed in
      // one place and handled in the other.
      const message = refusalMessage(detail) ?? `${response.status} ${response.statusText}`
      throw new ApiError(response.status, message, detail)
    }
    return (await response.json()) as Upload
  },

  health: () => request<Health>('/api/health'),

  storage: () => request<Storage>('/api/storage'),

  /** SAC-59. Build this session's zip and put it in the object store.
   *
   *  Separate from the download on purpose: this is the call that can fail, and it fails
   *  with a reason (409 no store configured, 502 store unreachable). A download link that
   *  built the archive on demand would hide both. */
  archiveSession: (id: number) =>
    request<SessionArchive>(`/api/sessions/${id}/archive`, { method: 'POST' }),

  // ── SAC-66 additions (contract §3) ───────────────────────────────────────

  site: () => request<SiteSettings>('/api/site'),
  updateSite: (body: Partial<SiteSettings>) =>
    request<SiteSettings>('/api/site', { method: 'PUT', body: JSON.stringify(body) }),

  /**
   * Start a load by hand at this loading point.
   *
   * 409 when a load is already open here.
   */
  startLoadAt: (areaId: number) =>
    request<SessionDetail>(`/api/areas/${areaId}/loads`, {
      method: 'POST',
      body: JSON.stringify({}),
    }),

  /**
   * Finish a load and save its count.
   *
   * This calls the EXISTING `/end`, not contract §3's `/finish`. §3 says not to add a
   * second route if `/end` already does exactly this, and it does — so there is one URL
   * for one action rather than two that have to be kept in step. The method is named for
   * what the button says.
   *
   * **Its response is not a figure to display.** Callers re-read the load afterwards; see the
   * note in `LoadActions.finish`.
   */
  finishLoad: (id: number) =>
    request<SessionSummary>(`/api/sessions/${id}/end`, { method: 'POST' }),

  dashboardToday: () => request<DashboardToday>('/api/dashboard/today'),
  areaToday: (id: number) => request<AreaToday>(`/api/areas/${id}/today`),

  /** Probe the camera now and say what answered. */
  testCamera: (id: number) =>
    request<CameraProbe>(`/api/cameras/${id}/test`, { method: 'POST' }),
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
/**
 * The camera's picture, as an MJPEG stream an `<img src>` can carry.
 *
 * One function, because the URL is written into three screens (the dashboard's live
 * card, a camera tile, the camera screen) and a stream path that is right on two of them
 * is a black box on the third.
 *
 * Contract §5's path, and the one the server answers on: the live router is mounted under
 * `/api/live` (and, for older clients, at the bare path as well), and nginx proxies
 * `/api/live/` through to it. An earlier version of this note said the prefix was missing and
 * that this path was wrong — it was true for about an hour, and left behind it would have told
 * the next reader the picture was broken when it works.
 */
export const liveStreamUrl = (cameraId: number) => `/api/live/stream/${cameraId}.mjpeg`

// ── Live socket ────────────────────────────────────────────────────────────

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
      /**
       * **The load's count — the only figure on this message to put in front of a person.**
       *
       * Resolved server-side by the same function every screen and the count sheet go
       * through: a correction if one was made, otherwise the highest per-camera tally,
       * otherwise the session net. Advance the displayed figure from THIS.
       */
      count: number
      /**
       * The session's own net: `loaded - removed` over **every** event committed against
       * this load, from every camera that counted it.
       *
       * **Not a displayable figure.** With two `counts_sacks` cameras on one loading point
       * both commit, so this is the SUM of what they each saw — a truck carrying 40 sacks
       * watched by cameras that saw 40 and 37 arrives here as 77. Printing it would put 77
       * on the live card while the load's own page said 40, which is the exact fault the
       * resolved figure above exists to prevent. It is carried because it is the truthful
       * count of this session's events and it is the existing wire name; it is not what a
       * screen shows.
       */
      net: number
      /** Same caveat as `net`: totals over every event, so a per-camera sum once two
       *  cameras count into one load. */
      loaded: number
      removed: number
      event: 'LOAD' | 'REMOVE'
      ts: string
    }
  | { t: 'session'; session_id: number; status: SessionStatus }
  // `event` is what the server calls this: `opened` for a new incident, `updated` when an
  // open one's text changed (a disk going from "will stop at 95%" to "has STOPPED"),
  // `closed` when the condition ended, and `reviewed` when somebody ticked a row. The first
  // three change what the banner strip should be showing, which is why the consumer
  // refetches on any of them rather than only on `opened` — a banner that will not clear is
  // as misleading as one that never appeared; `reviewed` changes the rail badge and the
  // queue, which is why `_announce_review` publishes it.
  //
  // `reviewed` was missing from this union while the server published it (round one's F12,
  // round two's Mi2). Harmless in effect, because the hook keys on `t` alone — and wrong
  // about its own wire, so `tsc` would have REJECTED a correct `message.event === 'reviewed'`
  // check. A type that forbids the true statement is the shape of defect this file's own
  // `extra` block was just widened to end.
  | {
      t: 'alert'
      event?: 'opened' | 'updated' | 'closed' | 'reviewed'
      id: number
      code: string
      severity: string
      message?: string
      camera_id: number | null
      session_id: number | null
    }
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
