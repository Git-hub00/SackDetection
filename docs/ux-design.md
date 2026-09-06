# UX Design — AI-Based Sack Detection, Counting & Video Analysis System

| Field | Value |
|---|---|
| Document version | 1.0 |
| Date | 14 August 2026 |
| Status | Phase 1 design baseline (Gate 1) |
| Implements | FSD M7 (FS-701…FS-707), FR-901…FR-904, FR-1004, NFR-702, NFR-104 |

## 1. Design principles

1. **The net count is the product.** On every screen where a session appears,
   the net count is the largest element (FS-702). Everything else supports it.
2. **Business information first (FR-902).** Track IDs, confidences, and model
   internals live behind a "Diagnostics" toggle, default off.
3. **Degradation is always visible, never silent (NFR-701).** Camera offline,
   poor view, below-floor feeds, missing video, bring-up model — each has a
   persistent visual marker. The operator must never be able to say "it looked
   fine" when it wasn't.
4. **Everything the AI is unsure about is one click from its evidence.** An
   alert without its clip is a rumor; the clip opens in place.
5. **No sound (C5).** Severity is carried by color, position, and persistence.

## 2. Visual language

**Status colors** (severity-coded per FR-1004):

| Token | Use | Color |
|---|---|---|
| `status-ok` | healthy camera / AI dot, counted sack box | green `#16a34a` |
| `status-warn` | orange banners: UNCERTAIN_*, POOR_VIEW, BELOW_FLOOR, pending sack box | orange `#ea580c` |
| `status-critical` | red banners: CAMERA_OFFLINE, MISSING_VIDEO, STORAGE/SYSTEM | red `#dc2626` |
| `status-info` | counted-inside sack box, links, selected states | blue `#2563eb` |
| `status-neutral` | chrome, secondary text | slate `#475569` |

**Type scale.** Net count: 48px bold tabular numerals. Loaded/Removed: 20px.
Section headers: 16px semibold. Body/labels: 14px. Timestamps/meta: 12px.
Numbers are tabular so a count changing from 99→100 does not shift layout.

**Overlay grammar (FS-703, applies identically to live, playback, burned-in):**
green box = tracked sack; orange box = CROSSING/PENDING; blue box = COUNTED;
vehicle box with label chip; interior-zone outline toggleable; running net
count top-left; "+1"/"−1" flash at commit point for 800 ms.

## 3. Application shell

Left navigation (persistent): **Live · Grid · History · Alerts (badge:
unreviewed count) · Uploads · Settings**. Top strip: stacked active alert
banners (FS-602) — newest on top, each with camera/session context and a
"view" action; banners clear on condition end, records persist. Global badges
on the strip when applicable: `Bring-up model — counts not production-valid`,
`Storage 82% used`.

## 4. Screens

### 4.1 Live (FS-702)
Two-column layout. Left: annotated video of selected camera (default: area
Primary), camera switcher, diagnostics toggle. Right: one **session card per
active vehicle**: vehicle label; status chip (ACTIVE/DEPARTING); NET (huge),
Loaded, Removed; start time + duration; last sack activity; mode (Auto/Manual)
with mode selector per area; pre-existing-sacks badge ("Pre-existing sacks
detected: Yes"); camera + AI health dots; unreviewed-alert count → links to
Alerts filtered to this session. Footer controls: **Start Loading** /
**End Loading** (End requires a confirm click; it finalizes immediately,
FS-405). All values update via WebSocket push ≤2 s; a "reconnecting…" toast on
WS drop, then full resync.

### 4.2 Multi-camera grid (FS-704)
2×2 (extendable) tiles of annotated streams with camera name + health dot;
click focuses that camera in Live. A tile in OFFLINE/POOR_VIEW state shows the
banner text over a frozen last frame with timestamp.

> ~~A tile in OFFLINE/POOR_VIEW state shows the banner text~~ — **RETIRED 2026-09-06
> (SAC-145): not as shipped.** On 2026-08-31 the owner asked for the health sentences off the
> grid; `components/CameraTile.tsx` does not import `CameraBanners`, and measured 2026-09-06
> `pages/CameraDetail.tsx:356` is the only place in `frontend/src/` that renders it. The
> shipped tile carries the picture (or *"No picture"*), the name, the count, the `Live` tag,
> the loading point, *"Open camera →"*, and its pills — one `Pill`
> (`Offline`/`Watching`/`Waiting for a truck`) and, while counting a load, a `ShortCountPill`
> and a `CountingPill` as well. This paragraph is the design as
> specified, kept for the record; `docs/TROUBLESHOOTING.md` §1.2 is the screen as built.

### 4.3 Session detail (FS-705)
Header: vehicle label, type (Live/Upload), status, model version. Count block:
AI net (and "Corrected: N" beside it when corrections exist — original never
hidden). Timeline: chronological events (+1/−1/uncertainty/outage/gap), each
row jumps to its evidence clip or video timestamp. Sections: alerts (with
review state), camera interruptions / poor-view / missing-video periods
(red "Unverified / Missing Video" band when present), first & final vehicle
images side by side, saved videos with download buttons, correction history
(old → new, time, actor, reason), **Correct Count** button → correction form
(corrected net required, reason optional, evidence reference optional).

### 4.4 History (FS-706)
Filter bar: date range, time, vehicle label, final count (exact or range),
status, session type (Live / Uploaded Video Analysis), has-alerts,
has-unreviewed-alerts. Table rows: session id, type badge, vehicle, date,
duration, net (+corrected indicator), alert count (orange when unreviewed>0),
flags (missing-video, below-floor). Row click → Session detail.

### 4.5 Alert review (FS-604)
Queue of unreviewed alerts (filters: session, camera, type, date). Each row
opens the evidence clip inline with the alert's context and a **Mark
reviewed** action stamping time. Nothing auto-expires. Empty state: "No
unreviewed alerts — all clear."

### 4.6 Uploads (FS-801/803/805/806)
Dropzone + file picker (multi-file). Client-side >2 GB refusal with exact
message. Per-file card: name, size, state (QUEUED / PROCESSING / COMPLETED /
FAILED / CANCELLED), % progress, elapsed, ETA, cancel; "Processing (yielding
to live)" state shown when preempted. Completed card links to the Upload
session: results header (net/loaded/removed, per-vehicle breakdown),
count-over-time chart, event list with jump-to-timestamp, annotated player
(full seek + event markers), **Download annotated** / **Download source**,
**Use as correction reference** → deep-link to a live session's correction
form (FS-809). Storage-used-by-uploads indicator.

### 4.7 Settings (FS-701)
Cameras: list with status, probe info, below-floor badge; add camera form
(name, area, RTSP URL, Primary flag) with exact probe errors; per-camera
recording policy (Off/On/Ask + retention days); **calibration editor**: live
frame with polygon drawing for the loading zone and a horizontal band drag
for the vehicle-bed reference; versioned saves; "recalibration recommended"
notice when POOR_VIEW/moved is active. Areas: create/rename, mode Auto/Manual.
Storage: usage meter with 80/90/95% markers, by-kind breakdown, purge policy
text. System: health panel (per-camera fps/lag, GPU, DB, Redis), model
versions table with active marker.

## 5. Key user journeys

1. **Unattended day → evening review.** Operator opens dashboard → Alerts
   badge shows 7 → reviews each clip → 2 corrections made from evidence →
   history shows corrected counts with audit trail. Time budget: <15 min.
2. **Live dispute.** Vehicle owner disputes count at the gate → operator opens
   Session detail → shows final image + event timeline → downloads annotated
   video as evidence.
3. **Uploaded footage.** Operator drags 1.8 GB MP4 → watches queue progress →
   opens results → jumps to the two uncertainty events → uses "correction
   reference" on the matching live session.
4. **New camera.** Add camera → probe fails (auth) → exact error shown → fix
   URL → probe OK → draw loading zone + bed band → Primary assigned → live.

## 6. Language & accessibility

English at MVP; all user-facing strings centralized for a Tamil fast-follow
(OQ-16/NFR-702). Contrast ≥ WCAG AA for all status colors on their
backgrounds; alerts never rely on color alone (icon + text); all video
controls keyboard-reachable; target displays 1080p (Chrome on Windows,
standard mill PC — NFR-104).
