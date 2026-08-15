# Technical Design Document (TDD)
## AI-Based Sack Detection, Counting & Video Analysis System

| Field | Value |
|---|---|
| Document version | 1.0 |
| Date | 14 August 2026 |
| Status | Draft — implements BRD v1.0 and FSD v1.0 |
| Source documents | BRD v1.0; FSD v1.0 |
| Target platform | Ubuntu 24.04 LTS, single on-site GPU server (BRD OQ-05 default) |

**Purpose.** This TDD specifies the buildable design: architecture, stack, schemas, APIs, pipeline algorithms, configuration, deployment, and tests. Every FSD behavior maps to a component here. Defaults follow BRD working assumptions: 4 cameras / 1–2 loading areas (OQ-06), edge deployment (OQ-05), 2 TB media storage (OQ-10).

**Hard constraint carried through this design:** the detection model's *weights* are produced by an offline fine-tuning process on real mill footage (§14). The software ships fully functional with a COCO-pretrained bring-up checkpoint so the system runs end-to-end on day one, but production counting accuracy (BRD M1–M3) is achieved only after the §14 training/validation loop completes. No part of this document removes that dependency.

---

# 1. Architecture Overview

```
                        ┌──────────────────────── GPU SERVER ────────────────────────┐
 RTSP cams ──────────►  │  camera-worker ×N (one process per camera)                 │
 (4 × 1080p15)          │   decode → sample → detect (TensorRT) → track (ByteTrack)  │
                        │   → counting FSM → event commit ──► PostgreSQL             │
                        │   → annotated JPEG frames ──► Redis (frame bus)            │
 NVR (optional) ──────► │  catchup-worker (on demand, offline pipeline)              │
 Uploaded files ──────► │  upload-worker (offline pipeline, GPU low-priority)        │
                        │  session-manager  (vehicle/session FSM, areas, failover)   │
                        │  api  (FastAPI: REST + WebSocket + MJPEG relay)            │
                        │  retention-worker (cron: purge, storage guard)             │
                        │  postgres · redis · media volume (/data)                   │
                        └──────────────┬─────────────────────────────────────────────┘
                                       ▼
                          Operator browser (React SPA, LAN only)
```

Process model: each camera gets an isolated worker (crash containment, FR-1201); the session-manager owns cross-camera state (FSD M4/M5) and is the only writer of `sessions`; camera workers are the only writers of `count_events` and `observations`-derived alerts; all inter-process signaling via Redis pub/sub; all durable truth in PostgreSQL (FSD FS-305, FS-1101).

# 2. Technology Stack

| Layer | Choice | Version | License | Why |
|---|---|---|---|---|
| Language (backend) | Python | 3.11 | PSF | CV/ML ecosystem |
| Detector | RF-DETR-Large, fine-tuned (`rfdetr` pkg) | ≥1.9 | Apache 2.0 | Accuracy + domain transfer + commercial-safe license (BRD §14) |
| Inference runtime | ONNX Runtime → TensorRT FP16 | TRT 10.x | — | 1080p15 ×4 real-time on one GPU |
| Tracking | Deterministic greedy-IoU tracker (in-tree) — **deviation, see §2.1** | — | — | Occlusion tolerance via a loss buffer + proximity-gated re-identification |
| Video I/O | FFmpeg + OpenCV | 6.x / 4.10 | LGPL/Apache | RTSP decode, file decode, MP4 mux, overlay draw |
| API | FastAPI + Uvicorn | 0.11x | MIT | Async REST + WebSocket in one service |
| DB | PostgreSQL | 16 | PostgreSQL | Transactions for event commits, JSONB calibration |
| DB access | SQLAlchemy 2 + Alembic | — | MIT | Typed models + migrations |
| Queue / bus | Redis (streams + pub/sub) | 7 | RSALv2* | Upload queue, frame bus, live push fan-out |
| Frontend | React 18 + Vite + TypeScript + Tailwind | — | MIT | SPA dashboard |
| Live video to browser | MJPEG (multipart) per camera @ 10 fps | — | — | Sub-second latency, zero client deps; HLS/WebRTC deferred |
| Saved/upload playback | MP4 (H.264) over HTTP range | — | — | Native `<video>` seek + event markers |
| Containerization | Docker Compose + NVIDIA Container Toolkit | — | — | Reproducible single-host deploy |
| Time sync | chrony (host) | — | GPL | FR-704 |
| Logs | structlog JSON → files | — | MIT | Debuggable, greppable |

\* Redis 7.2 remains fine for on-prem single-host use; swap to Valkey (BSD) if license posture requires — API-compatible.

## 2.1 Deviation: tracker (recorded at SAC-10 review)

This document originally specified **ByteTrack via `supervision`**. The build
ships a deterministic in-tree greedy-IoU tracker instead. What is gained and
what is lost, stated plainly:

**Gained.** Exact determinism (same inputs → same track ids, asserted in CI),
no third-party MOT dependency in the counting path, and a loss buffer plus a
proximity-gated re-identification rule that are unit-testable frame by frame.

**Lost.** ByteTrack's Kalman motion model and its two-stage
high/low-confidence association. Concretely: when two sacks cross paths, motion
prediction would keep them apart, whereas a greedy IoU/proximity match can swap
their identities at the crossover frame.

**Why that matters and how it is bounded.** Track identity IS counting
semantics — FS-304 deduplicates by `(track, vehicle, type)` — so an identity
swap can produce a spurious REMOVE+LOAD pair. It cannot silently change the
NET count for two sacks in the same vehicle, and every swap is visible in the
event log. The deviation is therefore acceptable for the MVP but must be
re-validated against real mill footage: **crossing-path scenarios are a named
row of the BRD §17 validation matrix**, and if on-site accuracy (M1/M2) falls
short, promoting the tracker to ByteTrack — or adding a motion model — is the
first remedy, requiring no change to the counting engine because both feed the
same `TrackedObject` contract.

`supervision` is pinned in reserve for the §14 training tooling, which is not
yet in-tree; nothing imports it today and it is not used in the live counting
path.


# 3. Repository Layout

```
sackcount/
├── docker-compose.yml            # all services, GPU reservation
├── .env.example                  # environment variables
├── config/
│   └── config.yaml               # all tunables (§13)
├── backend/
│   ├── pyproject.toml
│   ├── app/
│   │   ├── api/                  # FastAPI routers: cameras, sessions, events,
│   │   │   ...                   # alerts, uploads, media, corrections, health, ws
│   │   ├── core/                 # settings loader, logging, time, redis, db
│   │   ├── models/               # SQLAlchemy models (mirror §5 DDL)
│   │   ├── schemas/              # Pydantic request/response (mirror §6)
│   │   ├── services/
│   │   │   ├── session_manager.py    # FSD M4/M5 FSMs, failover, labels
│   │   │   ├── alerting.py           # FSD M6 catalogue, clip requests
│   │   │   ├── retention.py          # FSD M9 jobs, storage guard
│   │   │   ├── corrections.py        # FSD M10
│   │   │   └── recovery.py           # FSD M11 boot recovery, gap records
│   │   └── vision/
│   │       ├── stream.py             # RTSP/file decode, reconnect backoff
│   │       ├── detector.py           # ONNX/TensorRT wrapper, model registry
│   │       ├── tracker.py            # ByteTrack adapter
│   │       ├── geometry.py           # zones, interior-zone derivation (FS-306)
│   │       ├── counting_fsm.py       # FS-301…FS-305 (pure, unit-tested)
│   │       ├── overlay.py            # FS-703 renderer (live + burn-in)
│   │       ├── pipeline.py           # wires stream→detect→track→fsm→commit
│   │       ├── camera_worker.py      # live entrypoint (one per camera)
│   │       ├── offline_runner.py     # upload + catch-up entrypoint
│   │       └── health.py             # offline/poor-view/skew detectors (FS-104)
│   ├── alembic/                  # migrations
│   └── tests/                    # unit + integration (§17), fixtures/videos/
├── frontend/
│   └── src/{pages,components,api,ws}/   # screens per FSD FS-701
├── training/
│   ├── dataset/                  # COCO-format layout (§14)
│   ├── finetune.py               # RF-DETR fine-tune entry
│   ├── export.py                 # ONNX + TensorRT engine build
│   └── evaluate.py               # P/R gate vs NFR-204
└── ops/
    ├── backup.sh                 # nightly pg_dump + config
    └── install.md                # host prep: driver, CUDA, chrony, dirs
```

# 4. Runtime Services (docker-compose)

| Service | Image/base | Replicas | GPU | Role |
|---|---|---|---|---|
| postgres | postgres:16 | 1 | — | Durable truth |
| redis | redis:7 | 1 | — | Queue, frame bus, pub/sub |
| api | backend | 1 | — | REST, WS, MJPEG relay, media serving |
| session-manager | backend | 1 | — | Session/vehicle FSMs, failover, labels |
| camera-worker | backend | 1 per enabled camera (managed by api on config) | shared | Live pipeline |
| upload-worker | backend | 1 | shared, low priority | FSD M8 processing |
| catchup-worker | backend | 0..1 on demand | shared | FSD M11 catch-up |
| retention-worker | backend | 1 | — | Purge, storage guard, backups trigger |
| frontend | nginx serving built SPA | 1 | — | Static UI, proxies /api /ws /stream |

Restart policy `unless-stopped` on all services (FR-1201). Media volume mounted at `/data` on all backend services.

# 5. Database Schema (PostgreSQL 16)

```sql
CREATE TABLE loading_areas (
  id SERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE);

CREATE TABLE cameras (
  id SERIAL PRIMARY KEY,
  name TEXT NOT NULL, area_id INT NOT NULL REFERENCES loading_areas(id),
  stream_url TEXT NOT NULL, is_primary BOOL NOT NULL DEFAULT FALSE,
  status TEXT NOT NULL DEFAULT 'UNREACHABLE',        -- OK|OFFLINE|POOR_VIEW|UNREACHABLE
  below_floor BOOL NOT NULL DEFAULT FALSE,           -- FS-102
  probe JSONB, calibration JSONB,                    -- polygons, bed band, version, ref frame path
  recording_policy TEXT NOT NULL DEFAULT 'OFF',      -- OFF|ON|ASK  (FS-902)
  recording_retention_days INT,
  nvr JSONB,                                         -- catch-up source cfg or NULL (§11)
  created_at TIMESTAMPTZ DEFAULT now());

CREATE TABLE model_versions (
  id SERIAL PRIMARY KEY, name TEXT NOT NULL, engine_path TEXT NOT NULL,
  metrics JSONB, is_active BOOL NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ DEFAULT now());

CREATE TABLE sessions (
  id BIGSERIAL PRIMARY KEY,
  type TEXT NOT NULL,                                -- LIVE|UPLOAD
  area_id INT REFERENCES loading_areas(id),          -- NULL for UPLOAD
  vehicle_label TEXT NOT NULL,                       -- 'Vehicle 1' (FS-401)
  status TEXT NOT NULL,                              -- ACTIVE|DEPARTING|COMPLETED|PROCESSING|FAILED
  mode TEXT NOT NULL DEFAULT 'AUTO',                 -- AUTO|MANUAL
  preexisting_sacks BOOL NOT NULL DEFAULT FALSE,
  loaded_count INT NOT NULL DEFAULT 0,
  removed_count INT NOT NULL DEFAULT 0,
  net_count INT GENERATED ALWAYS AS (loaded_count - removed_count) STORED,
  corrected_count INT,                               -- latest correction, original never changes
  model_version_id INT REFERENCES model_versions(id),
  started_at TIMESTAMPTZ, ended_at TIMESTAMPTZ, finalized_at TIMESTAMPTZ,
  upload_id BIGINT,                                  -- FK set for UPLOAD sessions
  notes JSONB DEFAULT '[]');                         -- returned-vehicle, failover, restart notes
CREATE INDEX ON sessions (started_at DESC); CREATE INDEX ON sessions (status);

CREATE TABLE count_events (
  id BIGSERIAL PRIMARY KEY,
  session_id BIGINT NOT NULL REFERENCES sessions(id),
  camera_id INT REFERENCES cameras(id),
  track_id BIGINT NOT NULL, vehicle_label TEXT NOT NULL,
  type TEXT NOT NULL,                                -- LOAD|REMOVE
  source TEXT NOT NULL DEFAULT 'LIVE',               -- LIVE|CATCHUP|UPLOAD
  ts TIMESTAMPTZ NOT NULL,                           -- video-relative stored in extra for uploads
  confidence REAL NOT NULL, evidence_asset_id BIGINT, extra JSONB,
  UNIQUE (session_id, camera_id, track_id, type));   -- FS-304 duplicate suppression
CREATE INDEX ON count_events (session_id, ts);

CREATE TABLE alerts (
  id BIGSERIAL PRIMARY KEY,
  session_id BIGINT REFERENCES sessions(id), camera_id INT REFERENCES cameras(id),
  code TEXT NOT NULL, severity TEXT NOT NULL,        -- FS-601 catalogue
  message TEXT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL, ended_at TIMESTAMPTZ,
  evidence_asset_id BIGINT, reviewed_at TIMESTAMPTZ);
CREATE INDEX ON alerts (reviewed_at) WHERE reviewed_at IS NULL;

CREATE TABLE media_assets (
  id BIGSERIAL PRIMARY KEY,
  kind TEXT NOT NULL,        -- IMAGE_FIRST|IMAGE_FINAL|CLIP|FULL_VIDEO|ANNOTATED|UPLOAD_SRC|UPLOAD_ANNOTATED|REF_FRAME
  path TEXT NOT NULL, size_bytes BIGINT NOT NULL,
  session_id BIGINT REFERENCES sessions(id), camera_id INT,
  ts_start TIMESTAMPTZ, ts_end TIMESTAMPTZ,
  retention_until TIMESTAMPTZ,                       -- NULL = keep until manual delete
  created_at TIMESTAMPTZ DEFAULT now());
CREATE INDEX ON media_assets (retention_until) WHERE retention_until IS NOT NULL;

CREATE TABLE corrections (
  id BIGSERIAL PRIMARY KEY, session_id BIGINT NOT NULL REFERENCES sessions(id),
  original_net INT NOT NULL, corrected_net INT NOT NULL,
  reason TEXT, evidence_ref TEXT, actor TEXT NOT NULL DEFAULT 'Operator',
  created_at TIMESTAMPTZ DEFAULT now());

CREATE TABLE uploads (
  id BIGSERIAL PRIMARY KEY, filename TEXT NOT NULL, size_bytes BIGINT NOT NULL,
  status TEXT NOT NULL DEFAULT 'QUEUED',             -- QUEUED|PROCESSING|COMPLETED|FAILED|CANCELLED
  progress REAL NOT NULL DEFAULT 0, error TEXT,
  total_frames BIGINT, session_id BIGINT REFERENCES sessions(id),
  created_at TIMESTAMPTZ DEFAULT now());

CREATE TABLE gaps (                                   -- FS-1101/1103
  id BIGSERIAL PRIMARY KEY, camera_id INT NOT NULL REFERENCES cameras(id),
  session_id BIGINT REFERENCES sessions(id),
  started_at TIMESTAMPTZ NOT NULL, ended_at TIMESTAMPTZ NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING');           -- PENDING|RECOVERED|UNVERIFIED

CREATE TABLE system_state (key TEXT PRIMARY KEY, value JSONB, updated_at TIMESTAMPTZ);
-- keys: last_frame_ts:<camera_id>, restart_marker, vehicle_label_counter:<date>
```

Event-commit transaction (FS-305): `INSERT count_events` + `UPDATE sessions SET loaded_count/removed_count` in one transaction; on success, `PUBLISH ws:events`. The `UNIQUE` constraint enforces FS-304 idempotency, including across catch-up replays.

---

# 6. API Specification

Base `/api`. JSON unless noted. No auth in MVP (BRD C6); bind LAN only (§16).

**Cameras & calibration**
- `GET /cameras` · list with status, probe, below_floor
- `POST /cameras` `{name, area_id, stream_url, is_primary}` → probes, creates; 422 with probe error detail on failure
- `PUT /cameras/{id}` · update fields; `PUT /cameras/{id}/calibration` `{loading_zone:[[x,y]...], bed_band:{y1,y2}, ref_frame:true}` → versions stored in JSONB
- `POST /cameras/{id}/recording` `{policy, retention_days}`
- `GET /stream/{camera_id}.mjpeg` · multipart/x-mixed-replace annotated live stream (10 fps)

**Areas** — `GET/POST /areas`

**Sessions**
- `GET /sessions?type&status&area_id&vehicle&date_from&date_to&count_min&count_max&has_alerts&page` (FS-706 filters)
- `GET /sessions/{id}` · full FS-705 payload: counts, corrections[], events[], alerts[], gaps[], media[]
- `POST /sessions/start` `{area_id}` · manual start (FS-405); `POST /sessions/{id}/end` · manual end
- `POST /sessions/{id}/corrections` `{corrected_net, reason?, evidence_ref?}` → appends; original immutable
- `PUT /areas/{id}/mode` `{mode: AUTO|MANUAL}`

**Alerts** — `GET /alerts?unreviewed=true&...`; `POST /alerts/{id}/review`

**Uploads**
- `POST /uploads` · multipart; server aborts >2 GiB with 413 `{error:"File exceeds the 2 GB limit"}`; validation errors 422 with exact FS-802 message; returns `{upload_id}`
- `GET /uploads` / `GET /uploads/{id}` · state, progress, eta_seconds; `POST /uploads/{id}/cancel`
- `GET /uploads/{id}/result` → the linked UPLOAD session id

**Media** — `GET /media/{id}` (HTTP Range supported for MP4 seek); `GET /media/{id}/download`; `DELETE /media/{id}` (uploads/full videos/images only)

**System** — `GET /health` `{cameras:[{id,status,fps,lag_ms}], gpu, db, redis}`; `GET /storage` `{used_pct, by_kind}`

**WebSocket `/ws`** — server pushes JSON messages:
```json
{"t":"count","session_id":7,"vehicle":"Vehicle 1","loaded":121,"removed":2,"net":119,"event":"LOAD","ts":"..."}
{"t":"session","session_id":7,"status":"DEPARTING"}
{"t":"alert","id":33,"code":"UNCERTAIN_CROSSING","severity":"orange","camera_id":2,"session_id":7}
{"t":"camera","camera_id":2,"status":"OFFLINE"}
{"t":"upload","upload_id":4,"status":"PROCESSING","progress":0.42,"eta_seconds":510}
```
Client resyncs via `GET /sessions?status=ACTIVE` + `GET /alerts?unreviewed` on (re)connect (FS-707, error matrix "WS drop").

# 7. Vision Pipeline (per camera worker)

1. **Decode** `stream.py`: FFmpeg RTSP (TCP), reconnect backoff 2→60 s; frames timestamped with system clock at decode; `last_frame_ts:<cam>` persisted each second (gap detection).
2. **Sample** to `pipeline_fps` = 12 (skip frames; never queue >3 s of backlog — shed to 8 fps and raise SYSTEM if sustained, per FSD §13 matrix).
3. **Detect** `detector.py`: TensorRT FP16 engine, input per model (704×704 letterbox), classes `{sack, vehicle}`; thresholds `conf_display=0.40`, `conf_commit=0.65`.
4. **Track** `tracker.py`: ByteTrack `track_activation_threshold=0.40, minimum_matching_threshold=0.8, lost_track_buffer=30` (2.5 s @12 fps) — sack class; vehicles tracked with IoU tracker + `t_vehicle_absent=5 s`.
5. **Geometry** `geometry.py`: point-in-polygon on bbox bottom-center for loading zone; interior zone per FS-306 = vehicle bbox ∩ bed band, inset `bed_inset=0.05`.
6. **Counting FSM** `counting_fsm.py`: exact FS-301…FS-304 semantics; pure function of (prev_state, observation, clock) → (state, events, alerts). Parameters `t_confirm_in=1.5 s`, `t_confirm_out=1.5 s`, ambiguity rules FS-303 (`iou_ambig=0.6`, `occl_frac=0.5`, `occl_secs=3`). **This module owns every business rule and is exhaustively unit-tested (§17).**
7. **Commit** per FS-305 transaction; evidence clip requests sent to overlay/recorder with `clip_pre=10 s` ring buffer.
8. **Overlay+publish** `overlay.py`: draw per FS-703; JPEG q=70 → Redis `frames:<cam>`; api relays as MJPEG.

Session/vehicle FSMs (FS-401…FS-405) run in session-manager, consuming worker observations from Redis (`obs:<area>`), owning labels (`Vehicle N` daily counter in system_state), `t_finalize=15 s`, `t_reassociate=30 min`, ghost-track registration (FS-404) pushed back to the worker FSM at session start.

# 8. Multi-Camera (FSD M5)

Primary-only commit enforced structurally: workers for non-primary cameras run the FSM in **shadow mode** (state + alerts, no count commits). Failover: session-manager watches camera status; promotion flips shadow→commit on the healthy secondary, logs note, raises `UNCERTAIN_HANDOVER`. Track identity does not transfer; counted state is preserved at session level (counts derive from committed events, not worker memory). Skew monitor compares RTSP RTP timestamps to system clock; >2 s → SYSTEM alert (FS-504).

# 9. Live Streaming, Recording & Overlay

- Live: MJPEG per camera (10 fps) — adequate for a LAN dashboard; upgrade path to WebRTC noted, not MVP.
- Ring buffer: per camera, encoded 15 s H.264 segment ring in `/data/ring/<cam>/` enabling `clip_pre` capture.
- Evidence clips: ffmpeg cut ring segments → single MP4, overlay burned by re-render from stored observations (deterministic replay), saved under `/data/media/clips/YYYY/MM/DD/`.
- Full-session recording (policy ON): ffmpeg segment muxer records raw; annotated copy generated on demand by offline overlay pass (same renderer).
- All saved video H.264 MP4 `yuv420p` for universal browser playback.

# 10. Upload Service (FSD M8)

Flow: `POST /uploads` streams to `/data/media/uploads/src/` with hard 2 GiB cap enforced during streaming (abort + cleanup on exceed) → `ffprobe` validation (container/codec/stream checks, exact FS-802 messages) → row QUEUED → Redis stream `q:uploads`. `upload-worker` pops one at a time; `offline_runner.py` executes the identical pipeline (§7 steps 3–7) reading the file at max decode speed, `source=UPLOAD`, timestamps = video-relative (stored in `extra.video_ts`, wall `ts` = processing time); progress = frames_done/total_frames pushed each 2 s. GPU sharing: worker checks live-lag gauge; if any camera lag >1.5 s it sleeps 500 ms between batches ("yielding to live", NFR-105). Output: annotated MP4 (§9 renderer) + UPLOAD session with events/alerts; failure policy per FSD error matrix (auto-requeue once).

# 11. Recovery & Catch-Up (FSD M11)

Boot: recovery.py loads non-COMPLETED sessions, recomputes counters from `count_events` (single source of truth), writes restart note, computes per-camera gap = [`last_frame_ts`, now], inserts `gaps` rows. Catch-up: if `cameras.nvr` configured — adapter interface `NvrSource.fetch(cam, t0, t1) -> local file(s)` with two MVP implementations: (a) RTSP playback URL template (many NVRs expose `.../Playback?starttime=...`), (b) watched import folder for manual export. Fetched footage runs through offline_runner with `source=CATCHUP`; only events with video time inside the gap are committed (UNIQUE constraint guards replays); gap → RECOVERED. Fetch failure ×3 → UNVERIFIED + MISSING_VIDEO alert (FS-1103).

# 12. Retention & Storage (FSD M9)

Layout `/data/media/{images,clips,full,uploads/{src,annotated},ring}/YYYY/MM/DD/`. retention-worker hourly: delete assets with `retention_until < now` (clips get created_at+90 d; images NULL; full videos per choice; uploads NULL); storage guard thresholds 80/90/95% per FS-905 (purge-first, then stop recordings/uploads, never counting); deletions logged to `alerts(code=STORAGE, severity=info)` trail. Nightly `ops/backup.sh`: `pg_dump` + config → `/data/backups/` (7-day rotation).

# 13. Configuration (config/config.yaml — single source of tunables)

```yaml
pipeline: {fps: 12, conf_display: 0.40, conf_commit: 0.65}
fsm: {t_confirm_in_s: 1.5, t_confirm_out_s: 1.5, track_buffer_s: 2.5,
      iou_ambig: 0.6, occl_frac: 0.5, occl_secs: 3, bed_inset: 0.05}
sessions: {t_vehicle_absent_s: 5, t_finalize_s: 15, t_reassociate_min: 30}
health: {offline_after_s: 10, poor_view_after_s: 15, skew_alert_s: 2}
quality_floor: {min_width: 1920, min_height: 1080, min_fps: 15}
clips: {pre_s: 10, post_s: 10, retention_days: 90}
uploads: {max_bytes: 2147483648, containers: [mp4, mkv, avi, mov], codecs: [h264, hevc]}
storage: {root: /data, warn_pct: 80, alert_pct: 90, stop_pct: 95}
stream_out: {mjpeg_fps: 10, jpeg_quality: 70}
model: {active: auto}          # resolved from model_versions.is_active
server: {bind: 0.0.0.0, port: 8080, lan_only: true}
```
Env vars: `DATABASE_URL`, `REDIS_URL`, `MEDIA_ROOT`, `TZ`. Every FSD default cross-references a key here.

### 2.2 Deviation register — where the build does less than the FSD says

Recorded here rather than in a commit message or a review file, because a gate
reader needs to price these and a reader of the code needs to know they exist.
Each entry states the requirement, what is actually implemented, why, and what the
residual risk is. None of them is a silent substitution.

| Requirement | What is built | Why | Residual risk |
|---|---|---|---|
| **FS-104 "> 60% frame occlusion"** | The fraction of near-black pixels (`health.dark_max`), reported as "lens blocked or scene dark" | Distinguishing an obstruction from darkness needs a foreground model the two-class detector (§14) cannot provide. The reason string deliberately does not claim an obstruction the pixels cannot separate from night. | A dark night raises the same condition as a covered lens. Both are genuine POOR_VIEW causes, so the *period* is correct; only the diagnosis is ambiguous. |
| **FS-104 camera movement** | Fraction of coarse grid cells outside the loading zone whose standardised intensity changed (`health.scene_change_max`) | Detects translation, rotation and zoom alike, costs ~1.8 ms at 1080p, and is confined to the area the calibration itself says is static — inside the loading zone a truck legitimately replaces the view, and no comparison against a stored snapshot can separate that from a knock. | Requires a calibrated loading zone that leaves ≥16 static grid cells. With no calibration, or a zone covering the frame, the check reports itself **unavailable** (`CameraHealth.movement_check_active` is False) rather than reporting "unmoved". |
| **FS-104 camera movement, reference frame** | The stored calibration reference if supplied; otherwise the worker's first frame, with a logged warning | Nothing assigned a reference before, so the check was inert on every camera. | With an adopted reference, movement is judged relative to *worker start*: a camera moved before a restart reads as unmoved. A stored reference (`media_assets.kind = REF_FRAME`) removes this and is preferred. |
| **FS-104 frozen stream** | Not detected | A camera repeating one decodable frame is reachable and its image quality passes all four FS-104 signals. The FSD specifies no frozen-stream check and none was invented. | A frozen feed counts nothing while reporting OK. `TestKnownLimitation` pins the behaviour so the gap cannot be mistaken for coverage. |
| **FS-303 occlusion trigger** ("interior zone > 50% occluded for > 3 s") | `VehicleZone.occlusion_frac` is left at 0.0, so the third UNCERTAIN_CROSSING trigger never fires | The trigger needs a per-zone foreground blob measure — a background model plus its tuning, which is a design decision rather than wiring. The cheap alternative (differencing the static calibration reference) would flag the truck, the sacks and every lighting change, which is worse than an honest zero. | A person standing in the bed can produce a possibly-wrong count inside no flagged period, weakening BRD M3's "every miscount covered by an alert". This is the one deviation that costs an accuracy metric. |
| **FSD §13 "Event write failure → retry queue"** | A bounded in-process queue (`max_retry_queue`, default 256) plus FSM rollback | The FSM rollback alone re-earns the count only while the sack stays tracked; a truck departing during a database outage would lose it. The queue is not durable across a process restart. | A worker killed with entries pending loses those counts. The queue reports `retries_dropped` and raises a SYSTEM alert when full, so the loss is visible rather than silent. FS-1101 recovery reconciles from committed events, which cannot recover what was never written. |
| **Threat model surface 2 "`ffprobe` validation"** | OpenCV `VideoCapture`: open the container, read the dimensions, decode one frame | A stronger check than metadata parsing — a file whose headers lie still fails, because a frame must actually decode. It also avoids a second video toolchain in the API image. | ffmpeg's demuxers are still reached (OpenCV links them), so the CVE exposure recorded in the security verdict is unchanged either way. The distinct FS-802 failure messages ("no video stream" vs "corrupt or unreadable") are derived from whether the container opened with real dimensions. |
| **FS-902 full-session recording** | The policy column, the retention field, the API and the download all exist; nothing writes the session MP4 | The recorder is a separate concern from counting and the policy defaults to Off for unattended sessions (BRD OQ-14), so no configured deployment depends on it. | Turning the policy On produces no file. The Settings screen shows the policy honestly, but an operator could enable it and get nothing. This is the deviation most likely to surprise someone. |
| **FS-806/807 annotated upload playback** | Analysis, results, event list and source download exist; the burned-in annotated copy is not written | The overlay renderer exists and is tested (it draws the live MJPEG); wiring it to a second file-writing pass is work, not design. | "Download annotated" has nothing to serve for an upload. Source download works, and the live path's overlay is unaffected. |

### 13a. Addendum — keys added during build

The block above is the TDD v1.0 baseline. The keys below were added while implementing the
sections that reference them, because the FSD reading rules require **every** threshold to be a
named key here: a value hard-coded in a module cannot be retuned during validation without a
code change. Each entry names the requirement that forced it. `config/config.yaml` and the
closed pydantic schema in `app/core/settings.py` are the enforced form of this table.

| Section · key | Default | Requirement it serves |
|---|---|---|
| `health.brightness_min` | 40 | FS-104 poor-view: mean luma floor |
| `health.blur_min` | 100 | FS-104 poor-view: variance-of-Laplacian floor |
| `health.dark_max` | 0.60 | FS-104 poor-view: near-black frame fraction |
| `health.scene_shift_max_px` | 12 | FS-104/FR-1003 camera movement, measured in pixels of displacement |
| `pipeline.shed_fps`, `max_backlog_s`, `recover_backlog_s`, `sustained_shed_s` | 8, 3.0, 1.5, 60 | FSD §13 inference-overload row (shed rate + hysteresis + sustained alert) |
| `pipeline.reconnect_start_s`, `reconnect_max_s` | 2.0, 60.0 | FSD §13 RTSP backoff row (2 s → 60 s cap) |
| `fsm.max_dwell_credit_frames` | 3 | FS-301 dwell: an absence is never credited as presence, denominated in frames so a shed sampling rate cannot inflate it |
| `fsm.iou_ambig_exit_margin` | 0.10 | FS-302 ambiguity hysteresis (enter 0.6, leave 0.5) |
| `fsm.alert_cooldown_s` | 5 | FS-601 one clip-bearing alert per track per cooldown |
| `fsm.lost_retention_s` | 1800 | Bounds the LOST_* track table; matches the FS-403 re-association window |
| `tracker.min_iou`, `max_center_distance_px`, `max_jump_box_multiple` | 0.2, 250, 1.5 | FS-202 association and re-identification gates |

# 14. Model Lifecycle (offline, prerequisite for production accuracy)

1. **Data** `training/dataset/` COCO format: `images/{train,val,test}`, `annotations/*.json`; sourcing per BRD DR-101 (mill footage across all Section 17 conditions); labeling guide: box every visible sack ≥40 px, class `sack`; box every vehicle, class `vehicle`; occluded >70% → skip; consistent through handoffs.
2. **Fine-tune** `finetune.py`: RF-DETR-Large from published checkpoint, 2 classes, standard `rfdetr` train API; early-stop on val AP.
3. **Gate** `evaluate.py`: precision & recall ≥0.97 on held-out mill test set (BRD NFR-204) → else iterate data.
4. **Export** `export.py`: ONNX → TensorRT FP16 engine on the deployment GPU; smoke-test parity (≤0.5 AP delta vs ONNX).
5. **Register** insert `model_versions` row, flip `is_active`; workers hot-reload on notify; every session stamps its model_version_id (BRD OQ-19).
Bring-up mode: repo ships a script to fetch the public COCO-pretrained RF-DETR-L checkpoint mapped to a proxy class for end-to-end testing; the UI shows "Bring-up model — counts not production-valid" until a gated fine-tuned model is active.

# 15. Performance & Sizing

Reference host: Ubuntu 24.04, 8-core CPU, 32 GB RAM, 1× NVIDIA GPU ≥16 GB (RTX 4000 Ada / A4000 / T4-class), 2 TB NVMe at `/data`. Budget: RF-DETR-L ≈7–10 ms/frame TRT-FP16 → 4 cams ×12 fps = 48 inf/s ≈ 0.5 GPU; upload worker consumes slack. Latency budget to meet NFR-101 (≤2 s): decode+sample ≤150 ms, inference ≤15 ms, FSM ≤1 ms, commit ≤20 ms, WS push ≤50 ms; dwell confirm (1.5 s) is the intentional dominant term. Frame lag gauge per camera exported at `/health`.

# 16. Security & Privacy Posture

No auth (BRD C6): api and frontend bind to LAN interface; deployment instructions require an isolated VLAN/firewall rule set (allow operator subnet only). Media paths served by id lookup only (no path input → no traversal). Upload endpoint rate-limited (3 concurrent, 10/hour) to protect disk. All worker containers run non-root; media volume least-privilege. Privacy: retention engine + deletion logging support BRD NFR-601; permanent-image retention flagged for the OQ-09 legal review — configurable `images_retention_days` exists but defaults to permanent per BRD FR-1308.

# 17. Testing Strategy

- **Unit — counting_fsm (highest value):** golden scenario table covering every BR-01…BR-16 case: clean load; edge-touch no-count; drop-outside-then-load; removal; edge re-entry (no −1); rearrangement; N simultaneous crossings; loss in each state; confidence-band ambiguity; ghost pre-existing tracks. Target 100% branch coverage of the FSM.
- **Unit:** geometry, retention date math, label counter, upload validation messages.
- **Integration:** dockerized stack + fixture videos (checked into `tests/fixtures/`, short synthetic + recorded clips) played through offline_runner; assert exact event sequences, session records, alert codes; restart-recovery test kills camera-worker mid-session and asserts M5 metric; catch-up test with import-folder adapter; upload tests per container format + a ~2 GB generated file + oversize rejection.
- **API contract:** schema tests for every §6 endpoint; WS message shapes.
- **Frontend:** component tests for Live counters, banner stack, upload progress; e2e happy path (Playwright).
- **Acceptance harness:** script ingesting a labeled validation set (session → true counts) and emitting BRD M1–M5 metrics report.

# 18. Deployment & Operations

Host prep (`ops/install.md`): NVIDIA driver + Container Toolkit, chrony against LAN/NTP source (FR-704), `/data` on NVMe, firewall LAN-only. Bring-up: `docker compose up -d` → open dashboard → add cameras → calibrate zones → (bring-up model auto-active) → verify live overlay → schedule §14 training. Logs: JSON to `/data/logs/<service>/`, 14-day rotation. Upgrades: `docker compose pull && up -d`; Alembic migrations run on api start. Backups: §12 nightly.

# 19. Production-Readiness Checklist (definition of done)

1. All §17 suites green in CI; FSM branch coverage 100%.
2. Fine-tuned model passes NFR-204 gate and is active; bring-up banner gone.
3. BRD Section 17 scenario matrix executed on-site; M1–M5 met and signed per OQ-20.
4. 72-hour soak: zero unrecovered crashes, storage guard exercised, restart-recovery verified live.
5. Catch-up verified against the site NVR **or** OQ-02 formally answered "unavailable" and UNVERIFIED-gap flow accepted instead.
6. LAN isolation verified from a non-operator subnet; OQ-09 privacy review recorded.
7. Operator can perform unaided: add camera, calibrate, run manual session, review alert, correct count, upload a video, download annotated output.

# 20. Open Technical Items (mapped to BRD OQs)

NVR adapter specifics (OQ-01/02) · final threshold values after validation (OQ-15) · GPU model purchase (OQ-05) · camera count beyond 4 (OQ-06) · image-retention setting after legal review (OQ-09) · Tamil UI strings (OQ-16) · authentication design (post-MVP, R-06).

*End of document.*
