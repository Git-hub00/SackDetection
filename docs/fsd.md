# Functional Specification Document (FSD)
## AI-Based Sack Detection, Counting & Video Analysis System

| Field | Value |
|---|---|
| Document version | 1.4 |
| Date | 14 August 2026 (M12 added 18 August; M13 and M14 added 19 August 2026; amended 19 August 2026 for the product build — see Section 16) |
| Status | Draft — implements BRD v1.4 |
| Source documents | BRD v1.0; Requirements Q&A transcript (Q1–Q60) |
| Companion document | Technical Design Document (TDD) v1.0 |

**Purpose.** This FSD translates every requirement in BRD v1.0 into concrete, testable system behavior: modules, states, flows, screens, inputs, outputs, and error handling. Each functional spec (FS-xxx) cites the BRD requirement(s) it implements. Where the BRD marks an item [Proposed — confirm], this FSD adopts the BRD's working assumption and states the concrete value used.

**Reading rules.** "Shall" = mandatory behavior. All timing values, thresholds, and limits given here are the system defaults; every one of them is a named configuration parameter (see TDD §13) so it can be tuned during validation without code change.

---

# 1. System Overview & Module Map

| Module | Name | Implements (BRD) |
|---|---|---|
| M1 | Camera & Calibration Management | FR-101…FR-105, FR-1002, FR-1003, FR-1803 |
| M2 | Detection & Tracking | FR-201…FR-203, FR-301…FR-303 |
| M3 | Counting Engine | FR-401…FR-405, BR-01…BR-07, BR-16 |
| M4 | Vehicle & Session Management | FR-501…FR-505, FR-601…FR-605, BR-08…BR-15, FR-1804 |
| M5 | Multi-Camera Coordination | FR-701…FR-704, FR-1801, FR-1802, BR-33, BR-34 |
| M6 | Alerts & Review | FR-1001…FR-1005, BR-17, BR-18 |
| M7 | Web Dashboard | FR-901…FR-904, FR-1805, FR-1806, FR-1807 |
| M8 | Uploaded Video Analysis | FR-801…FR-810, BR-25 |
| M9 | Recording, Evidence & Retention | FR-1301, FR-1303…FR-1308 |
| M10 | Corrections, Audit & History | FR-1302, FR-1401, FR-1402, BR-23, BR-24 |
| M11 | Recovery & Catch-Up | FR-1201…FR-1204, BR-19…BR-22 |
| M14 | Detector Selection & Model Evidence | FR-1701…FR-1703, BR-31, BR-32 |
| M12 | Object Categories & Selective Counting | FR-1501…FR-1506, BR-26…BR-28, NFR-205 |
| M13 | Session Archive, Record & Presentation | FR-1601…FR-1603, FR-1604, FR-1605, BR-29, BR-30, NFR-206 |

Data flows: cameras (M1) feed frames to detection/tracking (M2); M2 emits per-frame observations to the counting engine (M3), which commits count events against sessions owned by M4; M5 arbitrates when several cameras cover one area; M6 raises alerts from any module; M7 renders everything live; M8 runs the same M2+M3+M4 pipeline over uploaded files; M9 persists media; M10 records corrections; M11 guarantees durability. M12 sits across M2, M3, M4 and M7 rather than beside them: it decides which classes M2 looks for, holds a second counting rule alongside M3's, is scoped by M4's sessions, and is chosen and displayed in M7.

---

# 2. M1 — Camera & Calibration Management

**FS-101 · Camera registration (FR-101, FR-103).** The operator adds a camera with: display name, loading-area assignment, stream URL (RTSP) or capture-device ID, and a Primary flag (see FS-501). On save, the system probes the stream and records resolution, frame rate, and codec. Probe failure → camera saved in state `UNREACHABLE` with a specific error (connection refused / auth failed / timeout / unsupported codec).

**FS-102 · Quality-floor check (FR-104).** After probing, if resolution < 1920×1080 or frame rate < 15 fps, the camera is flagged `BELOW_FLOOR`. It still operates, but every session using it carries a persistent badge "Below recommended quality — accuracy not warranted," and validation metrics exclude it.

**FS-103 · Calibration editor (FR-105).** For each camera the operator draws on a live frame: (a) the **loading-zone polygon** — the region where activity is monitored; (b) the **vehicle-bed reference band** — the horizontal band where vehicle cargo openings appear, used to derive per-vehicle interior zones (FS-306). Calibrations are versioned; saving a new calibration records who/when and takes effect immediately. If a `POOR_VIEW/CAMERA_MOVED` alert (FS-604) is active, the editor shows a "recalibration recommended" notice. (c) an optional **fixed bed outline** — see FS-308; the editor draws it as a second polygon and refuses a partly-drawn one, on the same grounds as (a).

**FS-104 · Camera health (FR-1002, FR-1003, BR-17, BR-18).**
- `OFFLINE`: no decodable frame for > 10 s → banner "Camera Offline — Sack Count May Be Incomplete"; outage start/end timestamps stored and linked to any active session.
- `POOR_VIEW`: sustained (> 15 s) low brightness, high blur (variance-of-Laplacian below threshold), > 60% frame occlusion, or scene-shift versus the calibration reference frame → banner "Poor Camera View — Counting Accuracy May Be Affected"; period start/end stored.
- Recovery clears the banner automatically and stores the end timestamp.

**FS-105 · Live preview (FR-903).** Any registered camera can be previewed with the annotated overlay (FS-703) regardless of Primary status.

**FS-106 · Camera source kinds and candidate probing (FR-101, FR-103, FR-1803, FR-1002).** A camera carries a **kind**, and the kind decides what the operator types and what the system opens. Two kinds exist: `RTSP` — an ordinary CCTV camera, or the ingest server a phone publishes to — and `IPWEBCAM`, an Android phone running the IP Webcam app.

This is a new specification rather than a widened sentence in FS-101, because FS-101 enumerates "stream URL (RTSP) or capture-device ID" and an MJPEG endpoint served by a phone over HTTP is neither of those things. Writing it into FS-101 would have made that sentence describe three things while still reading like two.

- **`RTSP` is used exactly as typed.** Nothing rewrites the URL, adds a port to it, or probes anything else. Every camera registered before this specification existed is this kind by default, so the requirement on that path is that it is *unchanged*, not that it is compatible.
- **`IPWEBCAM` is an address, and the endpoint is discovered.** The operator types a bare host, a `host:port`, or a full URL. The app serves video on several endpoints and has moved them between its own versions, so the candidates are tried in a fixed order — the MJPEG stream, the older build's MJPEG path, then the app's RTSP endpoint if that option is switched on — and **the candidate that answered is stored as the camera's stream URL**. A phone's address changes routinely (a new DHCP lease, an app update), and what a worker opens must be what was proven rather than what was typed months ago.
- **The kind is stored, not inferred from the URL scheme.** A phone can legitimately end up on an `rtsp://` URL because the app serves one when that option is enabled. A camera whose kind was inferred from its scheme would then be re-probed as a single fixed URL, and a phone that had simply been handed a new address would read as a dead camera instead of one that moved.

**The failure detail is the specified behaviour, not a nicety.** A probe that cannot open the camera reports **every candidate it tried and how each one failed**, and names the fix first. Six failures are distinguished — nothing listening, timed out, the name did not resolve, authentication demanded, something answered that is not video, and it answered as video but produced no picture — because they have *different fixes*: press Start server at the bottom of the app's screen; the phone is asleep or has moved; check the address; clear the login and password in the app, which capture cannot carry; it is answering with something that is not IP Webcam; lower the resolution in the app's video preferences. A bare "cannot reach the camera" is recorded in `ops/usb-to-cloud.md` as the message that wasted hours on this project, and reproducing it would be a regression in operability even where capture worked.

The three-way distinction is made **at the protocol level before a decoder is involved**, because a decoder cannot make it: the capture layer returns the same "could not open" for a refused connection, an authentication challenge and an HTML error page. Only something that claims to be video is then handed to the decoder to prove that it is. The probe carries a timeout at both stages, so a sleeping phone cannot hold a camera worker.

**A failed probe is a finding about the camera, not a failed request.** It is reported as a successful answer carrying `ok: false`, the sentence, and the candidates; a client's error handler would otherwise reduce all six diagnoses to one status code. A successful probe stores what it learned — the working URL, the frame size, and the quality-floor verdict — and **a failed one deliberately leaves the stored frame size alone**, because calibrations are scaled against it (FS-103) and overwriting it would silently invalidate the operator's zone: a camera that was merely switched off would come back needing recalibration.

**An IP Webcam stream has no readable frame rate**, and that is treated as *below the quality floor* (FS-102) rather than as a number. The MJPEG demuxer carries no timestamps, so the capture layer reports a fabricated 25 fps; storing that would put an accuracy claim on a camera nobody has measured. It travels as the `BELOW_FLOOR` flag and its badge, never as a rate.

**Not specified here, deliberately:** carrying credentials on an IP Webcam stream. The documented operational setting is that the app's login and password are left blank, and a phone that demands authentication is refused *with clearing it as the fix* rather than by storing a credential in the camera row.

---

# 3. M2 — Detection & Tracking

**FS-201 · Detection (FR-201, FR-202, FR-203).** Every sampled frame from an active camera is run through the fine-tuned two-class detector (`sack`, `vehicle`). Detections below `conf_display` (default 0.40) are discarded; detections ≥ `conf_display` are tracked; only tracks whose crossing-time confidence ≥ `conf_commit` (default 0.65) may produce count events (FS-305). The detector is a versioned artifact (TDD §14); every session records the model version that produced it.

**FS-202 · Tracking (FR-301, FR-302).** Detections are associated frame-to-frame into tracks with persistent IDs. A track survives occlusion up to `track_buffer` (default 2.5 s) without a matching detection; reappearance within the buffer and gating distance keeps the same ID. Track loss beyond the buffer follows the loss rules in FS-304.

**FS-203 · Per-frame observation record.** For each frame, M2 emits: camera ID, timestamp, and for each track {track ID, class, bbox, confidence, zone membership flags}. This observation stream is the sole input to M3 — counting logic never re-reads pixels.

---

# 4. M3 — Counting Engine

**FS-301 · Track state machine (FR-401…FR-404, BR-01…BR-06).** Every `sack` track holds one state:

| State | Meaning | Entry condition |
|---|---|---|
| OUTSIDE | In loading zone, not in any vehicle interior zone | Default on first detection |
| CROSSING | Center point entered a vehicle interior zone | Zone entry from OUTSIDE |
| INSIDE_PENDING | Inside zone, dwell timer running | Continuous presence in zone |
| COUNTED_INSIDE | +1 committed for this track/vehicle | Dwell ≥ `t_confirm_in` (default 1.5 s) with confidence ≥ `conf_commit` |
| EXIT_PENDING | Counted sack left the interior zone, dwell-out timer running | Zone exit from COUNTED_INSIDE |
| REMOVED | −1 committed | Dwell outside ≥ `t_confirm_out` (default 1.5 s) |
| LOST_* | Track lost; suffix records the state it was lost from | No detection > `track_buffer` |

Transitions and rules:
1. OUTSIDE→CROSSING→INSIDE_PENDING→COUNTED_INSIDE produces exactly one **+1** (BR-01). Touching the zone edge without completing the dwell produces nothing (BR-04).
2. COUNTED_INSIDE→EXIT_PENDING→REMOVED produces exactly one **−1** (BR-02). If the sack re-enters the zone before `t_confirm_out`, it returns to COUNTED_INSIDE with no events (edge rearrangement, BR-03).
3. Movement of a COUNTED_INSIDE track that stays within the interior zone never emits events (BR-03).
4. A sack dropped in OUTSIDE, later carried in, counts once at the final completed entry (BR-05).
5. Each track counts independently even when spatially adjacent to others (BR-06); simultaneous crossings by N tracks emit N events.

**FS-302 · Loss handling (FR-302, BR-16).**
- LOST_from_CROSSING or LOST_from_INSIDE_PENDING → **uncertainty event** (FS-601 type `UNCERTAIN_CROSSING`); no count.
- LOST_from_COUNTED_INSIDE → count stands (sack presumed placed and occluded by cargo).
- LOST_from_OUTSIDE → no effect.
- LOST_from_EXIT_PENDING → uncertainty event `UNCERTAIN_EXIT`; count stands until reviewed.

**FS-303 · Ambiguity triggers (FR-405, BR-16).** An uncertainty event is raised (and no count committed) when, during CROSSING/INSIDE_PENDING/EXIT_PENDING: confidence at decision time is in [`conf_display`, `conf_commit`); or two or more sack tracks overlap with IoU > 0.6; or the vehicle interior zone is > 50% occluded by a `person`-sized foreground blob for > 3 s. The dwell timer pauses during the ambiguity and resumes if it clears within `track_buffer`.

**FS-304 · Duplicate suppression.** A (track ID, vehicle, event type) triple can be committed at most once. Re-identified tracks (same ID after occlusion) inherit their event history.

**FS-305 · Event commit (FR-405, BR-16, FR-1202).** Committing an event = one atomic write of the event record (timestamp, camera, track, vehicle, type, confidence, evidence link) + session counter update, then a live push to the dashboard. If the write fails, the count does not change and a `SYSTEM` alert is raised — the dashboard never shows a number that is not durably stored.

**FS-306 · Vehicle interior zone derivation (FR-401, FR-504).** For each detected vehicle, the interior zone = the vehicle's bbox intersected with the camera's vehicle-bed reference band (FS-103), inset by a configurable margin (`bed_inset`, default 5% of bbox). This is the operational definition of "inside the vehicle" per BRD Section 6 and OQ-18; for covered/closed vehicles the zone is the visible loading aperture band.

**FS-308 · Fixed bed zone (FR-105, FR-401, FR-104).** Where a camera is mounted looking *into* a vehicle bed, no vehicle-shaped object appears in frame and FS-306 derives nothing: the camera counts zero while reporting healthy. For such a camera the operator draws the bed once (FS-103c) and the counting region is that outline directly, independent of any detection. The region is the outline's enclosing box — detections are already filtered against the loading-zone polygon before this point, so box and polygon agree on everything that survives. The FS-304 duplicate-suppression key is a constant, so a fixed-bed camera participates in cross-camera de-duplication unchanged.

Fixed-bed mode supplies a counting region and **not** a vehicle, so BR-11 auto-start does not apply to it: an area whose every camera is in this mode reports `auto_sessions_possible: false` and sessions are started with FS-405 manual control. Whether such a bay should instead open sessions on activity is an open question for the site (OQ-18 follow-up), not a default.

**FS-307 · Sack-to-vehicle assignment (FR-504, BR-08).** A crossing is attributed to the vehicle whose interior zone contains the track's center at COUNTED_INSIDE commit time. If two vehicle zones overlap at that point, the event is attributed to the vehicle with greater bbox overlap with the track, and an `UNCERTAIN_ASSIGNMENT` alert is raised for review.

---

# 5. M4 — Vehicle & Session Management

**FS-401 · Vehicle detection & labels (FR-501, FR-502).** `vehicle` detections inside a loading zone become vehicle tracks. The first vehicle of a calendar day is "Vehicle 1", then 2, 3… Labels reset daily; session records keep their label permanently.

**FS-402 · Session lifecycle (FR-601…FR-605, BR-11…BR-15).**

| State | Entry | Exit |
|---|---|---|
| MONITORING | System default per loading area | First qualifying load activity |
| ACTIVE | Auto: a sack track reaches INSIDE_PENDING for a present vehicle (BR-11 — parking alone never starts a session). Manual: operator presses Start Loading | Vehicle departs or operator presses End Loading |
| DEPARTING | Vehicle track absent from the area > 5 s | Timer `t_finalize` (default 15 s, range 10–20 s per BR-15) elapses → COMPLETED; vehicle reappears and is re-associated → back to ACTIVE (same session, BR-14) |
| COMPLETED | Finalization or manual end | Terminal; history record written (FS-1002) |

Loading pauses of any length with the vehicle still present keep the session ACTIVE (BR-13). Sack movement with no vehicle present never creates a session or events (BR-12).

**FS-403 · Vehicle re-association (FR-604, BR-14).** During DEPARTING, and for up to `t_reassociate` (default 30 min, per BRD OQ-13 assumption) after COMPLETED, a returning vehicle in the same area is matched by appearance similarity + size; a match continues/reopens the same session and logs a "vehicle returned" note. Beyond the window, a new session starts.

**FS-404 · Pre-existing sacks (FR-505, BR-09, BR-10).** At session start, sack detections already inside the vehicle interior zone set `preexisting_sacks = Yes` and are registered as COUNTED-equivalent *ghost* tracks with count contribution 0 — so their later movement inside the zone is ignored, but a ghost that fully exits the zone emits **no −1** (they were never +1) and instead raises an `INFO` note. Session count starts at 0 and reflects only this session's events.

"Session start" is a different moment on each path, and both are in scope. Live, it is the instant the session manager assigns a session to the camera. For an **uploaded file or a catch-up range the session begins with the footage**, so adoption happens on the first analysed frame that yields any sack, bounded by `t_confirm_in_s` from the start of the run — past that a sack could legitimately have arrived and earned its count, and adopting it would suppress a real load rather than a phantom one.

**FS-404a · Re-detected ghosts (BR-09).** A ghost whose detections stop for longer than `track_buffer_s` returns under a new track id, and a new id is a new sack to every rule downstream. A brand-new track whose first bounding box overlaps a known ghost's last box by at least `fsm.ghost_footprint_iou` is therefore itself registered as a ghost, inheriting the owner vehicle and the FS-304 dedup history so a chain of re-detections cannot launder the identity. Each suppression emits a `PREEXISTING_REDETECTED` note: withholding a +1 changes the number the mill acts on, and a silent withholding is indistinguishable from a detector that missed the sack.

`seen_outside` cannot serve here. Under a fixed-bed calibration (FS-103) the interior zone is the whole frame, so nothing is ever observed outside it and the FS-404 discriminator is vacuous by construction — position is the only evidence available. Measured on real mill footage: one stationary sack in the stacked wall at the back of a truck was counted three times in 148 seconds.

**FS-405 · Manual controls (FR-602).** Start Loading (select area/camera; creates ACTIVE session bound to the present vehicle or "Vehicle —" if none detected), End Loading (immediate COMPLETED, skipping DEPARTING), and a mode selector Automatic / Manual per loading area. In Manual mode, auto-start (FS-402) is disabled; counting rules are otherwise identical.

**FS-406 · Starting a load by hand at a loading point (FR-602, FR-1804, BR-11, BR-12).** The operator starts a load by naming the **loading point**, which is the way every screen addresses one, and the system opens the same ACTIVE session FS-405 describes. It is the identical state transition through the identical code — two ways of addressing one action, never two implementations of it, because two paths to one state is how this project produced the fault recorded on SAC-62.

Three refusals, each answering the question that was actually asked:

- **A load is already open at that loading point** → refused, naming the open load. FS-503 allows one session per area and a second would split one truck across two records.
- **The loading point does not exist** → refused as *not found*, never as "a load is already open here". Answering the second about a place that is not there sends somebody looking for a truck.
- **An explicitly empty category selection** → refused with nothing created (FS-1206). A load that counts nothing produces an empty record while the video looks like it is working.

Omitting the selection is not the same as sending an empty one: omitted leaves it unrecorded, so the load follows whatever its cameras are set to *and follows them if that changes*, while a copy taken at Start would freeze the load against settings the operator may have been about to correct.

The answer to a successful start is the load's **whole record, including its per-camera breakdown (FS-505)**, because the caller is a screen that is about to display the load it has just started; a summary would send it straight back for the detail it was always going to need.

Whether loads may start *by themselves* at all is a site setting (FS-710). FS-405's per-loading-point Automatic / Manual selector is unchanged and is not replaced by it, and **no per-area override of the site switch is stored today** — a screen must not imply one exists.

---

# 6. M5 — Multi-Camera Coordination

**FS-501 · Counting cameras, and the area's main view (FR-702, FR-703, BR-07, FR-1801, BR-33).** **Amended in 1.4, and this is a change to the counting model rather than an extension of it.** A loading area may now have **more than one counting camera**, each committing count events and each keeping its own tally (FS-505); the single figure a load shows is produced by the consolidation rule (FS-506).

> **What this specification said in versions 1.0 to 1.3, and no longer says:** *"Each loading area designates exactly one **Primary** camera; only the Primary's counting engine commits count events for that area, which structurally guarantees one physical sack → one count even when several cameras see it."* That sentence is superseded, not merely refined, and it is quoted here rather than deleted because the guarantee it names was real and its replacement is a different kind of guarantee. It is recorded as a **G1 (design baseline) impact** in `GATES.md`.

Two flags, answering two questions, and neither is overloaded:

- **`counts_sacks`** — does *this* camera's sack tally count towards the load it is watching. Several cameras in one area may have it set, and that is the feature: two cameras over one vehicle bed produce two independent tallies, and the gap between them is the cross-check the mill asked for.
- **Primary** — whose picture is this area's main view. Exactly one camera per area, unchanged. Overloading one flag with both would mean a site could not begin cross-checking a count without also moving the picture on the dashboard, and could not choose the picture without changing which cameras count. The two decisions are made by different people for different reasons.

The commit gate is therefore **Primary *or* `counts_sacks`**, and the `or` is load-bearing: a Primary that nobody has ticked must keep counting exactly as it does today, or installing this version would stop every existing installation counting at all.

**What the amendment gives up, stated plainly.** The one-camera rule was what made "one physical sack → one count" true *structurally* — by construction, with no arithmetic to get wrong. That is gone. In its place:

1. **The per-camera tallies are separate rows** (FS-505), so two cameras seeing one sack produce one +1 each in their own tallies and the load's figure is never their sum: it is each distinct sack counted once across them where the crossings could be matched (FS-507, rank 2), and the higher of the two where they could not (rank 3). FR-702's cross-camera de-duplication is now satisfied **at the resolution and not at the commit**. *(RETIRED 2026-09-06 (SAC-119): this read "the load's figure is the higher of the two", which FS-507 demoted to the fallback.)*
2. **`sessions.net_count` therefore means something different for a multi-camera load** than it did in 1.3: it is the count of *this session's* LOAD and REMOVE events, which for two counting cameras is the sum of both, and is **not the number of sacks on the truck.** It keeps that meaning deliberately, because it is the invariant restart recovery rebuilds from the event log (FS-1101). Anything that shows a person a number must show the resolved figure (FS-506) instead — which is why the live push carries both, and why only one of the two may be rendered.

Secondary cameras that do not count still run full detection and tracking for display, corroboration and health, and their uncertainty conditions still raise alerts against the same session.

**FS-502 is unchanged by this amendment.** Where the camera promoted on failover was already a counting camera, the promotion decides which picture is primary and not whether counts land; the `UNCERTAIN_HANDOVER` alert is still raised, because track identities do not carry across cameras whatever the flags say.

**FS-502 · Failover.** If the Primary goes `OFFLINE` or `POOR_VIEW` for > 10 s and a healthy Secondary covers the same area, the Secondary is promoted automatically; the switchover moment is logged and an `UNCERTAIN_HANDOVER` alert is raised because track identities do not carry across cameras. If no healthy camera remains, BR-17/BR-19 behavior applies.

**FS-503 · Session unity (FR-703).** All cameras assigned to a loading area contribute to the single session of that area; the dashboard shows one count per vehicle regardless of the camera being viewed. Since 1.4 the *one count* is the resolved figure of FS-506 rather than whichever camera's events reached the session row, and the cameras' own tallies (FS-505) are shown underneath it — one figure on top, the disagreement readable below, which is what keeps this rule true once more than one camera commits.

**FS-504 · Time base (FR-704).** All modules stamp events with the synchronized system clock; camera-reported timestamps are recorded but never used for ordering. A skew monitor raises a `SYSTEM` alert if any stream's embedded time drifts > 2 s from system time.

**FS-505 · Per-camera tallies (FR-1801, FR-703, DR-103).** One tally per (load, camera): sacks loaded, sacks removed, a **net figure derived by the database** from those two, and the time this camera last counted. Until 1.4 a load held one set of counters, so whichever camera's events reached them was the entire record and a second camera's view of the same truck was unrepresentable.

- **Derived, not written.** The net figure is a generated column for the reason `sessions.net_count` and `duration_s` are: it is what the consolidation compares across cameras, and a subtraction the application performs is a subtraction one of several writers can eventually get wrong while every screen goes on displaying it with total confidence.
- **Written in the same transaction and the same statement sequence as the count event and the session counter.** A tally that can be rolled back while the session total stands, or that lands a moment later, is two numbers for one thing — with the cross-check contradicting the total it exists to check.
- **One row per camera per load, guaranteed by the database**, and writers add to it as an upsert rather than reading first: two workers committing a camera's first count at the same moment would otherwise both find no row, both insert, and turn one of the two counts into a failed commit.
- **The camera's own last-count time carries the event's timestamp, not the moment of the write** (the FS-1304 rule, one scope down). At load scope the question is *is this still counting*; at camera scope it is the sharper one the cross-check needs — *which* camera has gone quiet. A pair of cameras 30 apart is a different problem depending on whether the low one stopped an hour ago or is still counting and simply seeing less.
- **Presence events create no tally.** A row created by a person, vehicle or animal event would be a camera that "counted" with a tally of zero, and a single counting camera would then present as a two-camera cross-check with a fabricated agreement on the screen.
- **A load with no camera creates no tally** — an uploaded file or a catch-up replay runs over footage and no camera produced those frames. Such a load has no per-camera evidence and resolves by FS-506's fallback, which is correct rather than a gap.
- **Rebuilt from the event log on restart recovery**, inside the same transaction that rebuilds the session counters (FS-1101), and by replacement rather than reconciliation: a row half-derived from the log and half-remembered from before the crash is a row nobody can tell which half of, and a surviving tally for a camera whose events are gone is not evidence of anything.

**FS-506 · What a load's count IS (FR-1802, BR-33, BR-34, BR-23).** One ranking, in one place, used by every surface that reads a load's figure:

| Rank | Source | When it applies |
|---|---|---|
| 1 | The operator's correction | A person counted by hand and decided (FS-1001). Nothing outranks it. |
| 2 | The **reconciled** figure | Two or more cameras' crossings were matched sack by sack (FS-507). |
| 3 | The **highest** per-camera tally | Two or more cameras watched this load and the reconciliation did not run. |
| 4 | The load's own counters | No per-camera evidence: every load taken before 1.4, and every load watched by one camera that predates the flag. |

**Rank 2 was rank 2's whole content until 1.5.** The highest-tally rule assumed a camera can only *miss* a sack and never count one twice. That assumption is what made "take the higher" safe, and it does not hold on this site: the detector in the pilot measures ~0.83 precision, so a camera can and does commit a crossing nothing carried. Under those conditions the highest-total rule crowns whichever camera double-counted, and it does so silently — the more wrong a camera is in the over direction, the more likely it is to be believed. FS-507 replaces the assumption with the matching it was standing in for.

**The highest tally is kept as rank 3, not deleted.** It applies to every load finished before FS-507 existed, to any load whose reconciliation could not be computed, and to a load whose cameras produced tallies with no per-sack rows to match. In those cases there is no matching to do and the old rule is still the best available reading — which is why rank 3's `NULL` reconciliation is load-bearing rather than a migration default.

**Why the highest and not an average or the Primary's, where rank 3 still applies.** A camera undercounts when a sack passes behind a worker or leaves the frame early; averaging two tallies produces a number no camera saw and destroys the gap signal. **The lower one is always reported beside it with the gap named** — a gap that widens over days is how a mill learns a camera needs moving.

**Rank 3 is not a legacy nicety.** Every load that finished before this specification has no per-camera rows at all, and that absence means *no per-camera evidence* — never *this load counted nothing*. A resolution that read the per-camera tallies alone would turn a year of history into zeros.

**A cross-check is only reported when there is one.** With fewer than two tallies the comparison is absent rather than rendered as agreement: a panel reading "1 camera, 0 apart, they agree" claims a corroboration that never happened, which is worse than saying nothing because it reads as confirmation. Where two or more cameras hold the same highest tally, **all of them** are marked as the load's figure — crowning one would report a one-sided comparison that did not happen.

The rule has two renderings — one for callers holding the rows, one as a database expression for the history filter, which must evaluate "final count" across every load in the database and return one page — and they are pinned to each other by test rather than trusted to stay in step. Nothing else may re-derive the ordering.

**FS-507 · The reconciled count — one truck, several cameras, each sack counted once (FR-702, FR-1802, BR-33, DR-104).** Where two or more cameras committed crossings on one load, the load's figure shall be the number of **distinct physical sacks** those cameras between them saw, not the larger of their two totals.

**How a sack is matched across cameras.** Every committed crossing on the load is grouped into clusters, at most one crossing per camera per cluster; one cluster is one physical sack.

- **Time is the matcher.** All modules stamp events with the synchronized system clock and camera-reported time is never used for ordering (FS-504, DR-104), so two cameras seeing one sack cross produce two stamps separated by the difference between the two pipelines and nothing else. The window is `pipeline.reconcile_window_s`, default **0.5 s** — sized on that difference, and deliberately *not* on the spacing between sacks: at four sacks a minute per worker with several workers on a bed, a window sized to be generous about skew starts merging different sacks, and a merge is an undercount that looks like a confident agreement.
- **Position is a deterministic tie-break, and nothing more.** Two uncalibrated cameras do not share a coordinate frame — the same sack is at a different x and y in each view — so a distance between two cameras' boxes is not a distance in the world. It is used only to decide *which* of two candidate crossings inside the window pairs with which, so the same input always produces the same clustering. It is never a gate.
- **Every member is anchored to the cluster's SEED, never chained.** Anchoring to the last member admitted would let a busy run single-link: A pairs with B, B with C, C with D, and a chain of crossings spanning far more than the window collapses into one sack.

**What is counted, once the clusters exist.**

- A cluster **two or more cameras** contributed to is one sack. That is the corroborated case and the reason a second camera is installed.
- A cluster **one camera** contributed to is *also* one sack, provided that crossing's confidence is at least `pipeline.conf_commit` (**0.65**, the FSM's own commit gate — the same key, deliberately not a second one). A camera can see a sack its neighbour missed — a sack passing behind a worker is invisible to one view and plain in the other — so dropping every uncorroborated crossing would systematically undercount the very cases a second camera was bought to catch. The floor is what keeps a false box from becoming a sack.
- **A lone REMOVE is not counted.** Where the LOAD side keeps an uncorroborated crossing, the REMOVE side requires corroboration, and the asymmetry is intentional: an uncounted LOAD leaves the figure one short, while an uncounted REMOVE *subtracts* a sack from the total on one camera's word. The two errors are not the same size, and the second is the one that makes a truck look emptier than it is.
- **Every dropped crossing is reported, never silently discarded.** The stored breakdown carries the number, and the load's page states it, because "42 sacks" and "42 sacks, and 3 crossings we could not stand behind" are different claims about the same truck.

> **The confidence floor cannot currently reject anything, and this is stated rather than
> implied.** Every camera-attributed `count_events` row is written by the FSM, which already
> refuses to commit below `pipeline.conf_commit` — and this floor IS `conf_commit`. So an
> uncorroborated LOAD always clears it, `dropped_unconfident` is structurally zero in
> production, and the sentence "the floor is what keeps a false box from becoming a sack" is
> true of the FSM's gate rather than of anything this rule adds. It is specified and kept
> because it is the right bar for the question and because it becomes live the moment either
> value is tuned independently or a source other than the FSM writes a camera-attributed
> crossing — but a reader must not take it for a second, tighter check that is running today.
> The owner's requirement ("after checking it's real, not a false box") is met by the FSM
> gate, one layer down, and not twice.

**Where it is computed and what is stored.** At load finalisation, and again on demand from `count_events`. The figure and its breakdown are stored on the load (`sessions.reconciled_count`, `sessions.reconciliation`) rather than derived on read, because FS-706's history filter must evaluate a load's final count inside a `WHERE` clause across every load in the database, and pairwise event matching is not expressible there — the alternative was a history page whose numbers disagreed with the load pages it links to.

**`NULL` means "not reconciled", and that is a distinct state from zero.** It is the truth for every load taken before this specification, every load one camera watched (one camera cannot corroborate itself), and every upload. Both renderings of FS-506's ranking fall through `NULL` to rank 3, so no historical figure changes.

**`sessions.net_count` is untouched** and keeps its FS-1101 meaning — this session's LOAD minus REMOVE events, which with two cameras committing is the sum of both and is not the number of sacks on the truck. That is precisely why the reconciled figure is a separate column rather than an overwrite: the event sum is the invariant restart recovery rebuilds from, and a recovery that rebuilt a reconciled figure by summing events would silently double the load.

**What the operator is shown (FR-1802).** The reconciled figure is the load's headline. Beneath it, each camera's own build-up is charted separately over one shared time span, and the crossings **no other camera corroborated are marked** — that is the part of the figure resting on a single camera's word, and the only part worth opening the footage for. A camera the load's own alerts complain about is named with the reason whether or not it has a chart to draw: a camera that counted for two minutes and then dropped off produces bars and then a flat tail, which is indistinguishable from a quiet spell on the truck. The reason comes from the load's own alert records and never from the camera's present status — a camera offline this morning says nothing about a load that finished last Tuesday.

**A known, measured, untreated risk: constant camera skew (SAC-118).** Past the window nothing
pairs, so every crossing counts separately and the figure is exactly double — measured, 40
sacks read as 80 at 0.6 s skew. Because this figure is rank 2 and the highest tally is rank 3,
a site whose cameras are further out of step than the window gets a figure **worse than the
rule this supersedes**. A per-load guard for it was written and withdrawn: declining when the
cameras corroborated less than half of what they saw fires whenever per-camera recall is below
2/3, and this project's measured sack recall is 0.676 — so it declined ~38% of ordinary loads
and roughly doubled the error on those. The skew is a property of the installation, not of a
load; the fix is to measure the lag per camera pair and raise a named fault, and it is
specified in SAC-118 rather than approximated here.

**Nothing here depends on which detector is running.** The window, the floor and the asymmetry are properties of two pipelines watching one bed, not of a model's weights; the pilot's measured precision is the *reason* the highest-tally rule failed, not an input to the matching. Replacing the detector changes the figures FS-507 reconciles and not one rule by which it reconciles them.

---

# 7. M6 — Alerts & Review

**FS-601 · Alert catalogue (FR-1001…FR-1004).**

| Code | Severity/banner | Trigger | Evidence |
|---|---|---|---|
| UNCERTAIN_CROSSING | Orange — "Attention / Possible Counting Issue" | FS-302/FS-303 during entry | Clip |
| UNCERTAIN_EXIT | Orange — same banner | FS-302 during exit | Clip |
| UNCERTAIN_ASSIGNMENT | Orange — same banner | FS-307 tie-break used | Clip |
| UNCERTAIN_HANDOVER | Orange — same banner | FS-502 promotion | Clip |
| CAMERA_OFFLINE | Red — "Camera Offline — Sack Count May Be Incomplete" | FS-104 | Timestamps |
| POOR_VIEW | Orange — "Poor Camera View — Counting Accuracy May Be Affected" | FS-104 | Snapshot + timestamps |
| MISSING_VIDEO | Red — "Unverified / Missing Video" | FS-1103 | Gap record |
| BELOW_FLOOR | Orange badge | FS-102 | — |
| STORAGE / SYSTEM | Red | FS-905 thresholds; FS-305 write failure; FS-504 skew | Log ref |

**FS-602 · Banner behavior.** Active alerts render as stacked colored banners on the live view and a count badge in navigation; banners clear automatically when the condition ends but the alert record persists.

<!-- traceability:ignore-start -->
~~**FS-603 · Evidence clips (FR-1001, FR-1304).** Every clip-bearing alert saves video from
`clip_pre` (default 10 s) before to `clip_post` (default 10 s) after the trigger, with overlay
burned in, linked to the session and alert.~~

> **WITHDRAWN in 1.2, 19 August 2026**, with FR-1304.
>
> Struck rather than deleted, and **excluded from the traceability audit** by the block
> markers around it — the same mechanism BRD 1.0.1's errata uses. Strikethrough is invisible
> to the audit's id scan, so the moment its implementation went, FS-603 was reported as a
> GAP: *nothing implements this*. That is technically true and misleading in the way that
> matters, because a gap reads as **work somebody should do**, and this is work that was
> undone on request.
>
> **FR-1001's alert itself survives** and is served by FS-601/602/604; only the video is gone.
> FS-1305 records what replaces it, and FR-1304 now resolves through FS-1305 rather than here
> — the withdrawal is the implementation.
<!-- traceability:ignore-end -->

**FS-604 · Review queue (FR-1005).** A dedicated screen lists all unreviewed alerts (filter: session, camera, type, date). Opening an alert plays its clip; "Mark reviewed" stamps time and clears it from the queue. Session records and history rows display their unreviewed-alert count until zero. Nothing auto-expires from the queue.

---

# 8. M7 — Web Dashboard

**FS-701 · Screens.** (1) Live, (2) Multi-camera grid, (3) Session detail, (4) History, (5) Alert review, (6) Uploads, (7) Settings (cameras, calibration, recording, storage).

**FS-702 · Live screen (FR-901, FR-902).** Left: annotated video of the selected camera (default: area Primary; switcher per FR-903). Right panel per active vehicle/session: Vehicle label; session status; Net / Loaded / Removed counts (net rendered largest); start time; duration; last sack activity time; mode (Auto/Manual); pre-existing-sacks badge; camera + AI status dots; unreviewed-alert count. Banner strip on top (FS-602). Manual Start/End controls. All figures update via live push within 2 s of commit (NFR-101); no page refresh.

**FS-703 · Annotated video (FR-902, FR-1307).** Overlay on live and saved video: green bbox per tracked sack (orange while CROSSING/PENDING, blue once COUNTED), vehicle bbox with label, interior-zone outline (toggleable), running net count top-left, and event flashes "+1"/"−1" at commit. Internal diagnostics (track IDs, confidences) are hidden by default behind a "diagnostics" toggle (FR-902).

**FS-704 · Multi-camera grid (FR-903).** 2×2 (extendable) grid of annotated streams; clicking a tile focuses it in the Live screen. Counting is unaffected by what is viewed (FR-904).

**FS-705 · Session detail.** Full record per FR-1301: identity, timing, counts, original AI vs corrected count with correction history, event timeline (each event → jump to evidence), alert list, camera interruption/poor-view/missing-video periods, first/final vehicle images, saved videos with download buttons, model version.

**FS-706 · History (FR-1302).** Table of sessions, filterable by date range, time, vehicle label, final count (exact/range), status, session type (Live/Upload), and alert presence; row click → Session detail.

**FS-707 · Background independence (FR-904, BR-21).** All processing is server-side; browsers are pure viewers. Reopening the dashboard reflects current truth from the server within one refresh cycle.

**FS-708 · Today, and the last seven days (FR-1805, FR-901, FR-902).** The dashboard states, for the whole site: sacks counted today, loads finished today, loads counting right now, people counted today, the busiest loading point, and a bar per day for the last seven local days. One loading point states the same for itself over six days, plus its average per load and its total loading time.

**Every one of these figures is recomputed when it is read.** Nothing is cached and nothing is stamped onto a row at finalisation and read back later. This is the specification and not a performance preference: a day total frozen when the page rendered, sitting beside a live count that has since moved past it, is two answers to one question with nothing on the screen to say which is stale.

Which arithmetic, and why it is this arithmetic:

- **A load belongs to the local calendar day it started on**, in the plant's timezone. FS-401 already resets vehicle labels on the plant's day boundary; a UTC boundary would roll the mill's day over in the middle of the morning shift and file it under yesterday. A timezone the system cannot resolve is refused with a message naming the setting — silently falling back to UTC would put every figure on this screen on the wrong day while the screen looked perfectly healthy.
- **A running load's sacks count towards today; the load does not count towards "loads finished".** They are on the truck already, and it has not finished. Two figures on purpose, so that an owner adding them up by hand gets the answer the screen shows.
- **Loads counting right now is the one figure that is not about a day.** A load that started at 23:50 and is still counting is still counting.
- **Every load contributes its resolved figure** (FS-506), so a day total, a week bar and the load's own page cannot disagree. A total that summed the session counters would, for a two-camera load, add both cameras' events where the load's page shows the higher of the two.
- **Uploaded-video sessions are not loads** and are excluded: they have no loading point, their footage is usually of another day, and a re-analysed clip would add the same sacks twice (FS-808's separation, applied to the aggregates).
- **A failed load is not a finished one** — it was abandoned, not signed off — but its sacks still count towards the day, because those events really happened at that loading point.

**Every bar carries its own figure as text**, always. A wall display and a phone both have no pointer, and a chart that has to be interrogated is a chart nobody reads. **An unknown figure is rendered as words, never as `0`**: an installation with no cameras and one whose request failed are different situations, and a zero states the first about the second.

**FS-709 · Whether the count on screen is current (FR-1807, FR-901, NFR-101).** A count is pushed within NFR-101's two seconds of commit (FS-702), and this specifies what the screen says when the push has stopped arriving.

The live feed sends a keep-alive on a fixed interval whether or not anything is happening, so **silence is a measurable fact rather than an inference**. That mechanism exists because the socket's own state cannot answer the question: an open socket that has stopped delivering looks identical to a healthy one, and on this project thirteen counts were once published, none arrived, and every dashboard went on rendering its last number as current.

- While counts are arriving, an open load says it is counting.
- When they are not, **the same place states when the figure was last true** — "last count four minutes ago" — or that nothing has been counted yet, which is a different statement from a count of zero.
- **The figure itself stays on screen.** It is the last count that really happened, and blanking it would replace a true statement about the past with no statement at all.

**This is a timestamp, not a warning.** No alarm colour, no exclamation, no banner: nothing here judges the count, and the age is the age of the figure beside it because the load's last-count time moves in the same statement as its counter (FS-1304). "142 sacks, now" and "142 sacks, as of four minutes ago" are two different facts, and a screen that states the first when the second is true is the failure this whole document is written against.

On reconnect the screens **refetch from the API** rather than inferring what they missed while the feed was down (FS-707).

**FS-710 · Site settings (FR-1806, FR-1308, FR-602).** The installation's own settings, in **exactly one row**, with that fixed by a database constraint rather than by the care of whoever writes it. A settings table that *can* hold two rows eventually does — an update that lost its condition, a restored backup merged into a live table, two operators saving at once — and the second row is invisible, because every reader takes the first one it finds and they are not all ordered the same way. The site name would then depend on which screen you were looking at.

Three settings: the **site's own name**, shown on every screen; whether **loads may start by themselves** (FS-406, FS-405); and the **clip retention window** (FS-904).

- **Only the fields a request carried are written.** The Settings screen saves the name from one control and the retention window from another, and a save of the name that also reset retention to a default would delete footage nobody asked to delete.
- **The answer is read back from the stored row**, never echoed from the request, so it reports what the database now holds rather than confirming the caller's own input to it.
- **A missing row is refused with a message naming the migration that creates it** — never a set of invented defaults. The defaults live in one place, and a second copy of them here would show a site a retention window nobody had chosen and then sweep clips by it.
- It is deliberately **not** kept with the restart-recovery bookkeeping: what somebody typed on a settings screen must not be reachable by a key collision from a subsystem that treats its own keys as scratch, and a settings write must not race a recovery write.

**Not specified: a per-loading-point override.** Whether loads start by themselves is site-wide today. FS-405's per-area Automatic / Manual selector is unchanged and is not replaced by it, and nothing stores a per-area override of the site switch.

---

# 9. M8 — Uploaded Video Analysis

**FS-801 · Upload UI (FR-801).** The Uploads screen accepts one or more files via file picker or drag-and-drop. Client shows per-file size; files > 2 GB are refused client-side with "File exceeds the 2 GB limit" and, regardless, the server enforces the same limit (upload aborted with a specific error). Multiple files queue independently.

**FS-802 · Validation (FR-802).** Accepted: MP4, MKV, AVI, MOV containers; H.264/H.265 video. On receipt the server inspects the file; failures return exact messages: "Unsupported format — allowed: MP4, MKV, AVI, MOV (H.264/H.265)"; "File is corrupt or unreadable"; "No video stream found". Valid files enter state QUEUED.

**FS-803 · Queue & progress (FR-803).** States: QUEUED → PROCESSING → COMPLETED | FAILED. The screen shows per-file: state, % progress (frames processed ÷ total frames), elapsed, ETA, and a cancel control (QUEUED or PROCESSING). Live camera processing always preempts upload processing (NFR-105); when preempted, state shows "Processing (yielding to live)".

**FS-804 · Analysis (FR-804).** The file is processed by the identical M2→M3→M4 pipeline in offline mode: same model version, thresholds, state machine, business rules, vehicle labeling ("Vehicle 1…" scoped to the file), pre-existing-sack handling, and uncertainty logic. Output events are stamped with video-relative timestamps. The file may name the camera it came from, in which case that camera's calibration — loading zone, bed band and any FS-308 fixed bed — supplies the counting region, scaled to the file's own pixel dimensions; with no camera named the whole frame is monitored. Frame shedding (FSD §13) is **off** offline: a recorded file can take longer, and dropping frames to meet a real-time budget that does not exist would answer the operator's question from a third of the footage. NFR-105's live priority is served by PREEMPTED, which stops the analysis rather than degrading it.

**FS-805 · Results (FR-805).** A completed upload produces an **Upload session**: net/loaded/removed counts, per-vehicle breakdown, count-over-time chart, and a chronological event list (loads, removals, uncertainty alerts) each with a video timestamp.

**FS-806 · Annotated playback (FR-806).** The player streams the annotated output with the FS-703 overlay, full seek bar, event markers on the timeline, and "jump to event" from the event list. This is replay of completed analysis; the overlay and count behave exactly as the live view does.

**FS-807 · Download (FR-807).** "Download annotated video" delivers the burned-in MP4; "Download source" returns the original file while retained.

**FS-808 · Storage & retention (FR-808, FR-810).** Upload sessions appear in History labeled "Uploaded Video Analysis" and never mix into live-session statistics. Source and annotated files persist until the operator deletes them; the Uploads screen shows total storage used by uploads.

**FS-809 · Isolation rule (FR-809, BR-25).** No upload result ever modifies a live session automatically. From an Upload session, "Use as correction reference" deep-links into the manual-correction flow (FS-1001) of a chosen live session, pre-filling the reason field with the upload session reference.

---

# 10. M9 — Recording, Evidence & Retention

**FS-901 · First/final images (FR-1303).** On session ACTIVE, the system captures the best vehicle frame within the first 10 s; on COMPLETED, the last clear frame of the loaded vehicle before departure. Both attach to the session.

**FS-902 · Full-session recording (FR-1305).** Per camera, a recording policy: Off / On / Ask-when-operator-present; default **Off** for unattended automatic sessions (BRD OQ-14 default). When On, raw footage of the whole session is kept and an annotated copy can be generated on demand; at save time the operator (or policy default) sets retention days.

**FS-903 · Downloads & overlay (FR-1306, FR-1307).** All saved session videos download over the LAN with overlay burned in per FS-703.

**FS-904 · Retention engine (FR-1308, FR-1806).** Daily job: clip retention is **a site setting whose default is 90 days** (amended in 1.4 — it was a fixed 90 days in 1.0 to 1.3); first/final images never auto-expire; full videos expire per their chosen retention; upload media exempt (FS-808). Deletions are logged.

**Why the default is 90 and not the 30 the settings mock displayed.** A site that never opens the Settings screen must get what this specification promised, not a third of it; the mock was showing a configured value, not asserting a default. The asymmetry is what decides it rather than a preference: keeping video too long costs disk, which is recoverable, while sweeping it early destroys the only evidence behind a disputed count, which is not. A default that chooses between those two chooses the direction that can be undone. Thirty days remains selectable.

**What is not yet true, recorded here rather than implied.** The retention job deletes by each asset's own stamped expiry date, written when the asset is written, and **nothing yet reads the site setting when stamping it**. So the window is stored and settable, and changing it today changes nothing about what is deleted. How it should compose with a camera's own recording-retention days is an open decision. Until that is wired, a screen offering the setting is offering a control with no consumer, and the release notes carry it as a known issue.

**FS-905 · Storage guard (NFR-401).** Storage meter on Settings; at 80% a STORAGE warning, at 90% a red alert; at 95% new full-session recording and upload acceptance stop with explicit messages while **counting always continues**. Expired-clip purge runs first before any stop.

---

# 11. M10 — Corrections, Audit & History Data

**FS-1001 · Correction flow (FR-1401, BR-23, BR-24).** On a COMPLETED session (live or upload-referenced), Correct Count opens a form: corrected net count (required), reason (optional free text), evidence reference (optional link to clip/upload session). Submission never edits the original: the session then shows "AI count: 199 · Corrected: 200" with full correction history (old value, new value, time, actor = "Operator"). Multiple corrections stack chronologically.

**FS-1002 · Session record (FR-1301).** The COMPLETED record persists every field listed in BRD FR-1301 plus model version and the FS-502/FS-504 log notes; it is immutable except through FS-1001.

---

# 12. M11 — Recovery & Catch-Up

**FS-1101 · Durable state & restart (FR-1201, FR-1202, BR-22).** Committed events are the source of truth; session counters are derivable from them. On process start after crash/power loss the system: reloads all non-COMPLETED sessions, recomputes counters from events, resumes stream processing, and records a restart marker with downtime start (last processed frame time per camera) and recovery time.

**FS-1102 · Catch-up (FR-1204, BR-20).** If an NVR source is configured for a camera (TDD §11), the system requests footage covering [downtime start, recovery time], processes it through the standard pipeline tagged `source=catchup`, commits only events inside the gap window, appends them to the still-open session, and reconciles the live count. A completed catch-up logs "Recovered N events from footage."

**FS-1103 · Unverified gaps (FR-1203, BR-19).** If footage is unavailable or catch-up fails, the gap is stored, the session and history row carry the red "Unverified / Missing Video" mark with exact start/recovery times, the count-may-be-incomplete warning shows on the session, and the gap enters the review queue (FS-604). The system never assumes zero movement in a gap.

---

# 12a. M12 — Object Categories & Selective Counting

*Added in FSD 1.1 to decompose BRD 1.1 Section 10.14. Numbered 12a rather than renumbering
Sections 13–15, because the section numbers are cited from the TDD, the tickets and the gate
ledger, and silently moving them would break references that currently resolve.*

**FS-1201 · The four categories are one list, in one place (FR-1501).** `sack`, `human`,
`vehicle`, `animal`. The list, the detector class each maps to, the event type each writes, the
session column each increments and the operator-facing label each carries are all declared
together in a single module, and every other module reads them from there. The reason is not
tidiness: these five facts have to agree, and the way they stop agreeing is one of them being
edited where the others are not.

One mapping in that table is deliberately not the identity. The mill detector's own `vehicle`
class drives the session lifecycle (FS-401, FS-402) — a `vehicle` detection is what opens a
loading session — so the operator-facing **Vehicle** category reads the COCO
`road_vehicle` class instead. Wiring the checkbox to the mill class would have made ticking
*Vehicle* silently change when sessions start.

**FS-1202 · A selection is obeyed at the detector, not at the display (FR-1502, BR-27).** The
selection is pushed into the composite detector, which decides *which models run at all*: with
`sack` unselected the mill model is not invoked, and with `human`, `vehicle` and `animal` all
unselected the context model is not invoked. Filtering the results instead would satisfy the
screen and not the requirement — the operator asked for unselected categories to be ignored
completely, and a system that detects and discards has still detected. It also costs what the
requirement is partly for: with one model idle the frame budget goes to the other.

Two states must be distinguished and are: **no selection recorded** and **a selection of
nothing**. The first (`NULL`) means nobody has answered yet, and falls through to the next
authority — session, then camera, then all four. The second (an explicit empty list) is an
answer, and is obeyed. Collapsing them would make "count nothing" indistinguishable from
"not configured", and the safe reading of those two is opposite.

**FS-1203 · Presence counting (FR-1506, BR-26, BR-28, DR-103).** `human`, `vehicle` and `animal`
tracks are counted by a separate counter from the sack FSM, because they answer a different
question: *how many distinct individuals were seen*, not *how many loading events occurred*.
A track increments its category's counter once, on reaching `presence.min_hits` (3) confirmed
frames, and never again — so an individual that stays in view is one, and an individual that
walks across the frame is also one.

The durable guarantee is the `count_events` uniqueness constraint on
`(session, camera, track, type)`, and it is the *only* one. There is deliberately no second
in-memory de-duplication layer: two mechanisms that must agree about identity are two
mechanisms that can disagree, and the database constraint is the one that survives a restart.

Its scope is therefore exactly (session, camera, track), with the consequences stated in
BR-26: the same person seen by two cameras counts twice, and the same person re-acquired
under a new track id after a loss beyond `track_buffer` counts twice. Neither is fixed here.
Cross-camera identity for people is a re-identification problem of a different order from
FS-503's sack de-duplication, and claiming it without the evidence to back it would be the
same unfalsifiable accuracy claim NFR-204 exists to prevent.

**FS-1204 · Confidence floors are per class, and measured (FR-1501, NFR-205).** Each context
class carries its own floor, because the same model is not equally good at all three. The
floors in force were measured on mill footage rather than chosen: `human` 0.40,
`road_vehicle` 0.40, `animal` 0.65. The animal floor is higher than either other because
**every animal detection observed on the pilot footage so far has been false** — the highest
was a person in dark clothing at 0.49 — and the floor is set to exclude what was actually
observed rather than to express a preference.

A floor must never be lower than the tracker's `activation_confidence` (0.40): below it a box
is drawn on the overlay and can never be counted, which shows the operator a detection the
count does not contain. A class with no floor is admitted and logged once by name, so an
unfloored class is visible in the log rather than silently trusted.

**FS-1205 · Selection resolution and propagation (FR-1504).** Where a selection comes from, and how a running worker learns it changed. Resolution order is: the open session's recorded selection, else the
camera's, else all four. A camera worker does not receive the selection as a message; it reads
it from the database through a watcher with a short time-to-live (3 s), and keeps its last
known value if that read fails.

This is deliberate and it is the fix for a fault that has already happened once on this
project (SAC-50): a worker that learns about state changes only from a published message is a
worker that is wrong for as long as it takes someone to notice a message was missed. There is
no message to miss here — the worker re-asks. The cost is one indexed read every three
seconds per camera; the benefit is that the failure mode is *three seconds stale*, which is
recoverable, instead of *silently wrong until restart*, which is not.

**FS-1206 · What the operator sees (FR-1503, FR-1505, FR-902).** Four count figures, one per
category, **at the same size** — a count rendered smaller reads as a lesser number, and the
operator asked for four counts, not one count and three annotations. Overlay boxes are
coloured per category and the colours are defined once against the same hex values the
dashboard uses, so a box and its figure cannot drift apart.

Start Loading asks for the selection and will not proceed on an empty one (FR-1505); the
refusal is a rejected request that creates no session, not a disabled button, because a
disabled button is enforcement in the client only. While the selection is still being read,
every figure is shown rather than none: an unknown selection must not be rendered as an empty
one, or a real count disappears from the screen for the duration of a network round-trip.

---

# 12b. M13 — Session Archive, Record & Presentation

*Added in FSD 1.2 to decompose BRD 1.2's Sections 10.14a and 10.12, and NFR-206. Numbered
12b for the reason 12a was: Sections 13–15 are cited from the TDD, the tickets and the gate
ledger, and renumbering them would break references that currently resolve.*

**FS-1301 · The object store contract (FR-1601).** Four operations — put, get, exists,
remove — against one bucket, behind a narrow interface so the archive service does not know
which store it is talking to. Two rules the module exists to enforce:

**A write that did not happen is never reported as one.** Every operation either succeeds or
raises. There is deliberately **no no-op implementation**: a store that silently accepted a
write would give the operator a dashboard saying *archived* about bytes that went nowhere,
which is strictly worse than one saying *not configured*. "Not configured" is its own answer
(HTTP 409, naming both the config key and the environment variables that are missing), never
a failure and never a success.

**Counting never waits on it.** Nothing on the counting path calls into the store. Archiving
happens after a session is finalised, from the API, so an outage delays an archive and
cannot drop a count. That ordering is why archiving is a separate step and not part of
finalize.

Written size is read back from the store rather than trusted from the request: a put that
returned success having written fewer bytes is the failure that produces an unopenable zip,
and the length of what was sent cannot see it. Credentials come from the environment, never
from `config.yaml` — that file is committed and bind-mounted, so a key in it is a key in git
history.

**FS-1302 · What an archive contains (FR-1602, FR-1603, BR-29).** One zip per session,
holding the session record, the complete count-event log, a plain-language README, and
whatever video the session has.

The event log travels with the footage on purpose. A zip containing one video file and
nothing else would be a *worse* download than the video: the video shows what happened, the
log is what the system concluded, and a dispute is settled by reading the two against each
other. DR-103 already requires a count to be reconstructable from its log, so including it
costs kilobytes and makes the archive self-contained. The record carries the **caveats** too
— which categories were being counted, the notes, the pre-existing-cargo flag — because an
archive outlives the dashboard, and a number in it without the reasons it might be wrong is
this project's defining failure moved into a file.

Where a session has no video the README says so **in words**. An empty folder and a
truncated archive are indistinguishable to whoever opens it, and BR-29 forbids leaving that
to be inferred. A media row whose file has gone from the volume is likewise listed as
absent, not omitted, so a reader comparing the manifest against the folder does not conclude
the archive was truncated.

The stored object and the downloaded file are the same bytes (FR-1602), so the archive is
built once and served from the store. Building it on the download path would spend the same
CPU repeatedly for identical output, and — worse — would let a download succeed on an
installation whose object store had never worked. An unarchived session is therefore a 404
naming the request that creates one, and an unreachable store is a 502: *no archive yet*
invites the operator to act, *the store is down* does not, and a single status code for both
would send them to press a button that cannot work.

**FS-1303 · Compression is measured, not assumed (FR-1602).** Deflate on H.264 is a no-op
that costs CPU. Measured on this site's own footage, eight files of 4.7–6.2 MB from the media
volume:

| Member | Deflates to | Cost |
|---|---|---|
| video | 99.46% – 99.87% of original | 116–232 ms per file |
| the event log | 8.3% (12×) | negligible |

So the video member is **stored** and the text members are **deflated**. This is written down
because "we zip it to save space" is the natural assumption and it is false for the largest
thing in the zip; the API reports the pre-zip byte total beside the archive size so nobody
has to take it on trust. A configuration key turns video compression on for a site that
would rather spend the CPU.

**FS-1304 · The session record's own timings (FR-1604, FR-1605, BR-30).** A session row
carries `started_at`, `ended_at`, a **derived** `duration_s`, and `last_count_at`.

`duration_s` is computed by the database from the two timestamps, not written by the
application. Finalize is reached from four places — manual end, the automatic timer, restart
recovery, upload completion — and a duration any of them can write is a duration one of them
will eventually write wrongly, invisibly, because a wrong duration looks exactly like a right
one. It is NULL while the load is open: the duration of something still running is not a fact
about the row, and the screen shows a running clock from `started_at` instead, labelled as
such so an open load cannot be mistaken for a zero-length one.

`last_count_at` moves in the **same statement** as the counter it accompanies, and carries the
event's own timestamp rather than the moment of the write — on a catch-up replay those differ
by hours. It answers the question a total cannot: *is this load still counting, or has it gone
quiet?* On recovery it is rebuilt from the event log alongside the counters, because a row
whose totals came from its log while its clock survived the crash would name a moment its own
log does not contain.

FR-1605 needed no new mechanism: the counter has always moved in the same transaction as the
event (FS-305). What it needed was a test that could tell the difference, and the test reads
the row **while the session is still open** — one taken after the load ended would pass
whether the count landed at commit time or at finalize time.

**FS-1305 · No alert carries evidence (FR-1304 withdrawn, BR-29).** The ring buffer, the clip
cutter and the still writer are gone — removed rather than disabled, because a code path
nothing can reach is one nobody maintains and every reader has to rule out. The configuration
sections that described them are gone too, so a config still carrying them is **refused at
startup**: a site whose file still said "keep clips" would otherwise start, log nothing, and
leave an operator believing footage was being kept.

Every uncertainty row records `evidence: not_recorded` with the reason. FS-901's first/final
vehicle images (FR-1303) are unaffected — those are photographs of the truck, not anomaly
evidence.

**FS-1306 · Palette and contrast (NFR-206, FR-902).** The dashboard is white-primary with a
warm light-brown secondary. Colours are declared as **roles** rather than shades, so the
palette has one definition and a recolour is one edit.

Status and category colours are pinned to the same hex values the burned-in overlay draws
with: a box on the video and the figure counting it must be the same colour, or the operator
has to work out which number belongs to which.

Inverting the palette changed every contrast ratio at once. Several of the pinned hues fail
AA as text on white — the worst is the animal tint at 2.94:1, and a status badge is small
coloured text on a pale wash of its own colour, the least readable arrangement available. So
each hue carries a **darker sibling used only for text**, all clearing 4.5:1, while the tint
keeps the video's value. The ratios are computed by a test from the declared values rather
than asserted in a comment, and every status also carries its word, so colour is never the
only signal.

---

# 12c. M14 — Detector Selection & Model Evidence

*Added in FSD 1.3 to decompose BRD 1.3's Section 10.14b. Numbered 12c for the reason 12a and
12b were: Sections 13–15 are cited from the TDD, the tickets and the gate ledger, and
renumbering them would break references that currently resolve.*

**FS-1401 · The detector catalogue (FR-1702).** The system shall enumerate the counting
detectors installed on the machine and, for each, the precision, recall, mAP50 and label
provenance recorded in its evaluation sidecar. A detector with no recorded figures shall be
reported as *unmeasured* — a distinct state from a recorded zero, which is a measurement
that failed. A file the build cannot decode shall appear in the enumeration carrying the
reason it cannot be used, rather than being omitted: a model absent from the list with no
explanation reads as a failed installation, and the operator cannot see their own mistake.

The enumeration is separate from the model registry (FS-1002). The registry records what has
been *activated*; this records what is *installable*, and the two answered differently in the
case that mattered — the registry named an unmeasured detector as active while a measured one
sat unlisted on disk.

Also enumerated: whether each detector clears NFR-204's 0.97 floor, decided by one rule in
one place so the catalogue and the bring-up banner cannot disagree. **Unmeasured is not
unknown-and-permissive**: a model nobody measured has not cleared a floor, and any other
answer would let the banner come down for a model whose accuracy is still nobody's idea.

**FS-1402 · Setting a camera's detector (FR-1701, FR-1703, BR-31).** A camera shall carry an
optional detector path. Unset means the installation-wide default, and unset shall be stored
as such rather than as a copy of the default's path — a copy freezes that camera against a
default that has since changed, which is a camera running last month's decision with nothing
on screen to say so.

A value shall be validated against the catalogue at the moment it is set, and refused with a
422 naming the detectors that do exist. Validation is against the catalogue and **not against
the filesystem**: a filesystem check accepts the context model, which is a real model file
whose first class is `person`, and the resulting camera would report workers as sacks with no
other symptom. A path accepted here and refused at worker start is a camera that goes offline
hours later behind a status with no explanation, which is why the check is here.

**FS-1403 · The choice is presented with its evidence (FR-1702).** Wherever a detector is
offered, each option shall carry its measured precision and recall or the words *never
measured*, and the selected detector's shortfall against NFR-204 shall be stated on the
screen that selects it. The interface shall also state that the change takes effect when the
camera's worker next starts, because the detector is loaded once at start — repeating the
category checkboxes' "applies within N seconds" would be false in the direction that
matters.

*Comparing two detectors when one of them has no labels.* Not a numbered specification —
`tools/compare_detectors.py` is a developer tool and lives outside the audited code roots,
so an FS id here could only ever report as a gap. It is recorded because it is what
established the finding behind this module: where precision and recall cannot be compared,
it measures the share of a detector's output falling on the static stored-sack background,
the share recurring at the same coordinates in a later sample, and the time per frame. None
of those is accuracy and none is reported as accuracy. They exist because the alternative
was a detection *rate* — which cannot distinguish finding many sacks from finding one wall
many times, and the shipped default's evaluation contains nothing else.

**FS-1404 · An upload follows its camera's detector (BR-32, FR-804).** Where an uploaded file
names a camera, the analysis shall load that camera's detector. FR-804 requires an upload to
be analysed by the same model version as the live session it is compared against; a
different detector guarantees the two disagree about the same footage, which is the one
question an upload exists to settle. A camera deleted between upload and analysis falls back
to the default, for the same reason its calibration does — the footage is still worth
counting.

---

# 13. Error-Handling Matrix

| Condition | System behavior | User-visible result |
|---|---|---|
| RTSP connect/decode failure | Reconnect with exponential backoff (2 s→60 s cap) | CAMERA_OFFLINE banner + timestamps |
| Detector/model file missing or load error | Camera worker halts counting for that camera | SYSTEM alert "AI unavailable on <camera>"; BR-19 gap handling applies |
| Inference overload (frame backlog > 3 s) | Drop to lower sampling rate, log | AI status dot amber; SYSTEM alert if sustained > 60 s |
| Event write failure (DB down) | No count change; retry queue | SYSTEM red alert; live view shows last durable count |
| Disk ≥ 95% | Stop new recordings/uploads, keep counting | STORAGE red alert with exact message |
| Upload > 2 GB | Reject pre-transfer (client) and at server | "File exceeds the 2 GB limit" |
| Upload bad codec/corrupt | Reject in validation | Exact FS-802 message |
| Upload worker crash mid-file | File returns to QUEUED once; second failure → FAILED | Error with retry button |
| NVR unreachable for catch-up | Retry ×3 then give up | FS-1103 unverified gap |
| WebSocket drop | Client auto-reconnect; full state resync on reconnect | Brief "reconnecting…" toast |
| Clock skew > 2 s on a stream | Log + alert | SYSTEM alert naming the camera |
| Start Loading with no category selected | Request refused (422); no session row created | "Select at least one category" beside the button (FS-1206) |
| Selection read fails while a worker is running | Watcher keeps its last known selection and retries on the next expiry | No change on screen; the failure is logged (FS-1205) |
| Context model missing or unloadable | Presence categories are not counted; sack counting continues | SYSTEM alert; the presence figures show no count rather than zero (FS-1203) |
| Archive requested with no object store configured | Refused (409); nothing is written | A message naming the config key and the environment variables that are missing (FS-1301) |
| Object store unreachable during an archive | Refused (502); no media row is written, and a note is added to the session | The failure and its reason are on the session record, not only in a container log (FS-1301) |
| Archive download requested before one was stored | Refused (404) | A message naming the request that creates one — the download never builds it silently (FS-1302) |
| A session's video file has gone from the media volume | The archive is still built, without it | The manifest lists the file as absent rather than omitting it (FS-1302, BR-29) |
| A camera is set to a detector that is not installed | Refused (422); nothing is stored | A message naming the detectors that are installed (FS-1402) |
| A camera is set to the context model, or to a file outside `models/` | Refused (422); nothing is stored | The same message. A real model file whose first class is `person` is not a sack detector (FS-1402) |
| An installed detector's sidecar cannot be read | The detector is listed and cannot be selected | The reason it cannot be used, on the option itself — never a silent absence from the list (FS-1401) |
| The selected detector has no measured accuracy | Counting proceeds; the shortfall is stated | "…has no measured accuracy — counts from it are not production-valid (NFR-204)" beside the control (FS-1403) |
| Start a load at a loading point that already has one open | Refused (409); nothing is created | A message naming the load that is already open there (FS-406) |
| Start a load at a loading point that does not exist | Refused (404) | *Not found* — never "a load is already open here" about a place that is not there (FS-406) |
| An IP Webcam address cannot be reached on any candidate | The camera is marked UNREACHABLE; the stored frame size is left alone | Every candidate that was tried, how each failed, and the fix named first — press Start server / wrong endpoint / clear the app's password (FS-106) |
| An IP Webcam stream reports no usable frame rate | The camera is flagged below the quality floor | The `BELOW_FLOOR` badge, never a fabricated rate (FS-106, FS-102) |
| Two cameras on one load disagree | Each distinct sack counted once across them where their crossings could be matched (FS-507, rank 2); the higher tally where they could not (rank 3) | Both tallies, the gap, and the server's sentence naming which of the two produced the figure (FS-506) — *RETIRED 2026-09-06 (SAC-119): this row read "The higher tally is the load's figure" and "the sentence that the higher is used because a camera misses a sack rather than inventing one", which is rank 3 described as the rule* |
| A load has fewer than two counting cameras | No cross-check is reported | The panel is absent, not rendered as agreement (FS-506) |
| The site settings row is missing | Refused (503); no defaults are invented | A message naming the migration that creates the row (FS-710) |
| The plant timezone is not a timezone the system knows | Today's figures are refused (503) rather than computed on a UTC boundary | A message naming the setting that is wrong (FS-708) |
| The live feed stops delivering while a load is open | Counting is unaffected; the screen stops claiming the figure is current | The last count's age beside the figure, which stays on screen (FS-709) |

---

# 14. Functional Acceptance Criteria

Acceptance is measured against BRD Section 3 metrics on the BRD Section 17 scenario set. Functionally: every scenario in Section 17 must map to observable behavior specified in this FSD (state transitions, alerts, records) with no unspecified outcome; every count shown must be reproducible from the durable event log; every miscount in validation must be covered by at least one alert whose period includes the error (M3 ≥ 95%); count latency ≤ 2 s (M4); 100% restart-recovery correctness on induced failures (M5); upload sessions of each supported container, including a file within 2% of the 2 GB limit, must complete with FS-805 results and FS-806 playback.

# 15. Traceability

Module map (Section 1) provides FR→module coverage; each FS cites its FRs/BRs inline. BRD requirements with no FSD behavior: none. FSD behaviors with no BRD source: FS-304 (duplicate suppression — implied by BR-01/BR-07), FS-404 ghost-track mechanism (implements BR-09 precisely), FS-502 failover (implied by FR-702/NFR-302), FS-905 storage guard (NFR-401).

**Withdrawal, 19 August 2026.** FR-1304 (automatic evidence clips) is withdrawn, with the
anomaly-snapshot parts of FR-1301 and FR-1308. FSD behaviours that served them are removed
rather than disabled (FS-1305). The uncertainty alert itself is retained; what changed is that
a reviewer reads a sentence instead of watching a clip, and the sentence says that is what
happened.

**Coverage lost to descoping, 17 August 2026.** Four dashboard screens — Live, Grid, History, Alerts — were deleted at the product owner's request ("i just need the uplode video and connect camera options"). FS-704's grid view, FS-702's live session view and FS-1103's history mark therefore have no user interface, and the traceability matrix now shows them backed by their API routes alone. This is recorded here rather than left to be inferred from a shrinking matrix: the requirements were not withdrawn, their user interface was, and restoring them is a build rather than a fix.

**Coverage lost to descoping, second wave, 19 August 2026.** The dashboard was rebuilt to an approved prototype of four screens — Dashboard, Cameras, Loads, Settings — and the rebuild removed user interface that specifications in this document require. As above, **no requirement was withdrawn**; what went is the screen. Recorded per item because each is a different kind of loss:

| Specification | What it still has | What it no longer has |
|---|---|---|
| FS-801…FS-808 (M8, uploaded video) | Every API route, the worker, the analysis | **No screen at all.** There is no upload page and no route to one; a file can only be submitted through the API. Module M8 is the feature reached for when somebody doubts a live count. |
| FS-1403 (a detector offered with its measured accuracy) | The catalogue and the refusal in the API (FS-1401, FS-1402) | **No screen.** With the detector picker gone, nothing states a detector's precision, recall, or its shortfall against NFR-204 where the choice is made. FR-1702 says a detector cannot be chosen blind; the API still refuses an invalid one, and the *evidence* is no longer presented to a person. **This is a direct conflict between FR-1702 and the build instruction "never show model names, accuracy, bring-up warnings or calibration in the UI", and it is recorded as unresolved rather than settled here.** |
| FS-103 (calibration editor) | The calibration API and the stored zones | **No editor.** Zones can only be set through the API, and FS-104's camera-movement check needs a calibrated zone to work at all. |
| FS-1306 / NFR-206 (palette and contrast) | The declared palette, and the parity test | The module that declared the dashboard's colour roles was replaced by a theme system of eight themes in two grounds. The contrast rule is unchanged as a requirement; **the check that computed the ratios no longer covers what ships.** |
| FS-1206 (four category counts at the same size) | The four counters in the API and on a load's record | The four-equal-figures rendering. People appear as a column and a day figure; the four-at-one-size rule the operator asked for is not what the new screens do. |
| FS-1401's bring-up banner (NFR-204 not met) | The flag on every live message | **Nothing renders it.** The value arrives at the client and no component consumes it, so the pilot's own "not production-valid" statement is absent from the dashboard. |

---

# 16. Amendment record — 1.4, 19 August 2026

Made while documenting the product build (SAC-64 … SAC-74) **from the merged diffs of both build branches**, not from the build plan.

| Change | What moved |
|---|---|
| **FS-501 amended — the counting model changed** | One Primary committing counts → any number of counting cameras per area, each with its own tally, resolved to one figure. The superseded sentence is quoted in place. **G1 impact.** |
| **FS-503 amended** | The area's one count is now the resolved figure of FS-506. |
| **FS-904 amended** | Fixed 90-day clip retention → a setting defaulting to 90. The setting has no consumer yet, and that is stated in FS-904 rather than implied. |
| **New: FS-106** | Camera source kinds (`RTSP`, `IPWEBCAM`) and candidate probing. FS-101's "stream URL (RTSP) or capture-device ID" does not describe an MJPEG endpoint on a phone, which is why this is a new id and not a wider sentence there. |
| **New: FS-406** | Starting a load by hand at a loading point, and its three refusals. |
| **New: FS-505** | Per-camera tallies: what is stored, when, and what deliberately writes nothing. |
| **New: FS-506** | What a load's count *is* — correction, then the reconciled count (FS-507), then the highest per-camera tally, then the load's own counters. *(RETIRED 2026-09-06 (SAC-119): this listed three ranks and omitted FS-507, the rank that is the figure on every matched two-camera load.)* |
| **New: FS-708** | Today and the last seven days, recomputed on read. |
| **New: FS-709** | Whether the count on screen is current — a timestamp, not a warning. |
| **New: FS-710** | Site settings in one enforced row. |
| Section 13 | Nine rows added for the refusals and failures the above introduce. |
| Section 15 | The second descoping wave, per item. |

**The seven new ids are not yet cited by any module or test**, so the regenerated matrix reports each of them as a `GAP` — which here means *the specification exists and the code has not been annotated to it*, not *nothing implements it*. Every one of the seven is implemented and has tests; they cite neighbouring ids (FS-101, FS-405, FS-503, FS-1101) because these ids did not exist when the code was written. Closing it is one docstring line per module, in files this document's author does not own, and it is listed as an outstanding action in `GATES.md` rather than resolved by loosening an id onto whatever is nearby.

**Nothing in this amendment advances NFR-204.** No accuracy figure changed, no detector changed, and DR-102 — one clip with a person's own tally beside it — remains open. The pilot's bring-up state is exactly what it was before this build.

*End of document.*
