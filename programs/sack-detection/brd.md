# Business Requirements Document (BRD)
## AI-Based Sack Detection, Counting & Video Analysis System

| Field | Value |
|---|---|
| Document version | 1.4 |
| Date | 14 August 2026 (errata 15 August; scope additions 18 and 19 August 2026; product-build scope 19 August 2026) |
| Status | Draft — pending resolution of Open Questions (Section 15) |
| Project stage | MVP requirements |
| Deployment scope | Single mill location |
| Primary interface | Web dashboard |
| Data sources | Live CCTV streams + operator-uploaded video files |
| Source document | Requirements Q&A transcript (Q1–Q60) |

**How to read this document:** every functional requirement (FR), business rule (BR), non-functional requirement (NFR), and data requirement (DR) carries an ID, a MoSCoW priority, and a source — either a question number (Qn) from the requirements Q&A transcript or **Derived**, meaning the requirement was identified during gap analysis of that transcript rather than stated directly in it. Measurable acceptance targets live in Sections 3 and 12, undecided items in the Open Questions register (Section 15), known risks in Section 16, and full Q&A-to-requirement traceability in Section 19.

> Requirements marked **[Proposed — confirm]** are defaults chosen by the author and require explicit business sign-off; until signed off, they are working assumptions, not commitments.

<!-- traceability:ignore-start -->
**Errata (1.0 → 1.0.1).** Editorial only; no requirement was added, removed or reworded. The ids named below are historical, which is why this block is excluded from the traceability audit.

- FR-105 cited `FR-1102` for poor-view detection. No such requirement is defined anywhere in this document, and the traceability audit flagged it as a dangling cross-reference. Corrected to FR-1003 (Poor-view alert), which lists camera movement among its triggers and is what FR-105's sentence describes.
<!-- traceability:ignore-end -->

**Scope change (1.3 → 1.4), 19 August 2026 — the product build.** An approved prototype was
built into the product (SAC-64 … SAC-74), and four of its features are new scope rather than
new screens for old scope. Written here because the traceability audit reads its requirement
ids out of this document: a feature with no id here is a feature the audit reports nothing
about, and silence that reads as coverage is the failure this project exists to refuse.

- **New Section 10.14c: FR-1801…FR-1807, BR-33…BR-35.** More than one counting camera per
  loading point, with the disagreement between them shown rather than averaged away; a phone
  as a camera source; starting a load by hand at a loading point; the day and week figures;
  the site's own settings; and what a screen says when live updates stop arriving.
- **One existing requirement is CONTRADICTED and the contradiction is not resolved here.**
  FR-1702 (1.3) says a detector cannot be chosen without its measured accuracy beside it.
  The build instruction for the new dashboard was *"never show model names, accuracy,
  bring-up warnings or calibration in the UI"*, and the detector picker was removed with the
  rest. The API still refuses an invalid detector and still carries every figure; **no screen
  presents them.** A requirement and an instruction that cannot both be obeyed is a decision
  for a person, not for the agent that noticed it, so it is recorded as an open conflict —
  see OQ-21 — and FR-1702 is left standing and unmet in its user-facing half.
- **FR-1308's clip retention becomes a setting** whose default is the 90 days the FSD
  specified (FS-904). Nothing yet reads that setting, which is stated in the FSD and in the
  release notes rather than left to be discovered.
- **No requirement is withdrawn or reworded by this change.** Two of them lost their user
  interface — FR-801…FR-810 (uploaded video: the screen is gone, the API is not) and FR-105
  (zone calibration: the editor is gone) — which is recorded as descoped *interface*, exactly
  as the 17 August deletions were. **NFR-204's 0.97 floor is untouched and still NOT MET**;
  this build measured nothing about accuracy and changed no detector. DR-102 remains open.

**Scope change (1.2 → 1.3), 19 August 2026.** One request — *"is that model enhanced? if
no enhance the model and accurate detection"* — and the answer to the question it asked was
**no**, in a way nothing in the product was showing.

- The detector the system runs (`sack-detector-cuval-v1`) has **no measured precision and
  no measured recall**; its own evaluation file says *"No precision, no recall, no ground
  truth"*. The detector fine-tuned on this site's own camera **has** them — precision
  0.6851, recall 0.6760 — and was not the one running. Both facts were true for four days
  and neither appeared on any screen.
- **New Section 10.14b: FR-1701…FR-1703, BR-31, BR-32.** A camera can nominate its own
  detector; a detector cannot be chosen without its measured accuracy beside it; a model
  that cannot count sacks is refused at the point it is set.
- **No requirement is withdrawn or reworded by this change.** NFR-204's 0.97 floor is
  untouched and is still **NOT MET** — the site-tuned model is measured at 0.685/0.676,
  which is progress and is not the floor. DR-102 (one hand-counted clip) remains the only
  thing that can settle it.

**Scope change (1.1 → 1.2), 19 August 2026.** Four requests, and one of them is the first
**withdrawal** this document has recorded.

- **FR-1304 (automatic evidence clips) is WITHDRAWN**, along with the anomaly-snapshot half
  of FR-1301 and FR-1308. Asked for directly: *"i previous requirement i say that i need
  snap shot of the anamoly in the sack and the short clips in anamoly of the sack so now i
  dont want that."* The requirement is struck through rather than deleted, because a
  requirement that vanishes leaves a reader unable to tell a withdrawal from an oversight.
- **Section 10.14a**: session archives in object storage, downloadable as one zip
  (FR-1601…FR-1603).
- **Section 10.12** gains FR-1604 and FR-1605: what a session row must record about its own
  time, and that a count is on the row from the moment it is committed rather than
  reconciled when the load ends.
- **NFR-206**: the dashboard's colour contrast, now that the palette is light. Written as a
  requirement because inverting a palette silently changes every contrast ratio, and
  "looks fine" is not a check anybody can repeat.

**Scope addition (1.0.1 → 1.1), 18 August 2026.** The product owner asked for three
things this document did not contain: recognition of people, road vehicles and animals
alongside sacks; a separate count for each; and operator control over which of the four
are looked for at all. That is new scope, not a clarification of existing scope, so it is
written here as requirements (Section 10.14, BR-26…BR-28, NFR-205) rather than left to
live only in the tickets and the code.

The reason for writing it down at all is mechanical: the traceability audit reads its
requirement ids out of this document. A feature with no id here is a feature the audit
reports nothing about — it cannot be covered and it cannot be a gap — so the matrix would
have gone on claiming a complete picture while saying nothing whatever about the largest
change since the pilot. Silence that reads as coverage is the failure this project is
built to avoid, and a requirements document is not exempt from it.

---

# 1. Executive Summary

The project delivers an AI-powered system that watches vehicle-loading activity at a mill through CCTV cameras, detects and tracks each individual sack, and maintains an accurate live **net sack count per vehicle** (sacks loaded minus sacks removed). The system runs with minimal human supervision, continues operating when nobody is watching the dashboard, survives camera and server interruptions, and never hides its own uncertainty: whenever it cannot confidently determine what happened, it flags the moment, saves video evidence, and lets an operator review and correct the count later while preserving the original AI result.

Alongside live monitoring, the system provides a second input path: the operator can **upload recorded loading videos (up to 2 GB per file)** and receive the same detection, tracking, and counting analysis as a live session, including an annotated playback view in the dashboard showing bounding boxes and the running count.

The business goal is a count trustworthy enough to replace manual tally counting. Because "100% accuracy" is not a verifiable engineering target, this document defines measurable accuracy metrics and acceptance thresholds (Section 12, NFR-201 to NFR-204) that operationalize the intent "as close to 100% as practically possible."

---

# 2. Business Problem

Vehicles arrive at the mill and workers load sacks manually, one by one or several at a time; a conveyor belt is sometimes used. Determining exactly how many sacks entered each vehicle currently requires manual observation, which fails in practice because:

- Multiple workers load simultaneously, sometimes carrying more than one sack each.
- Sacks overlap, occlude each other, and move at unpredictable speeds.
- Sacks are sometimes removed after loading, and workers rearrange sacks inside the vehicle.
- More than one vehicle is occasionally loaded at the same time, sometimes in the same camera view.
- Loading happens indoors and outdoors, day and night, in dust and changing light.
- Nobody can watch continuously, and manual tallies are error-prone and unauditable.

Miscounts create direct commercial exposure (disputes over dispatched quantity), and the absence of evidence makes disputes unresolvable after the fact.

---

# 3. Business Objectives & Success Metrics

**Primary objective.** For every vehicle-loading session, automatically produce a net sack count that matches a trusted manual physical count, with all periods of reduced confidence explicitly flagged and evidenced.

**Formula.** Net Sack Count = Sacks Loaded − Sacks Removed. (Example: 100 loaded, 3 removed → final count 97.)

**Measurable success metrics [Proposed — confirm]:**

| # | Metric | Definition | MVP target |
|---|---|---|---|
| M1 | Net-count accuracy | 1 − (\|AI net − manual net\| ÷ manual net), per session | ≥ 99.5% under standard conditions; ≥ 98% under hard conditions (night, dust, heavy occlusion, conveyor, multi-vehicle) |
| M2 | Exact-session rate | % of validation sessions where AI net equals manual net exactly | ≥ 90% standard; ≥ 75% hard |
| M3 | Flagged-error coverage | % of sessions with a count error where the system raised at least one uncertainty/health alert covering the error period | ≥ 95% |
| M4 | Count update latency | Time from confirmed load/removal event to dashboard update | ≤ 2 seconds |
| M5 | Recovery correctness | Sessions restored after server restart with correct last-known count | 100% of tested restarts |

M3 exists because the business accepted that errors will occur (Q10, Q60): the system's obligation when it errs is to have flagged the risky period so a human can audit it. An unflagged error is a more serious failure than a flagged one.

---

# 4. Scope

## 4.1 In Scope (MVP)

AI sack detection; individual sack tracking; net counting per vehicle; loading and removal event detection; vehicle detection with temporary IDs (Vehicle 1, 2, 3…); multiple simultaneous vehicles; multiple cameras with cross-camera sack de-duplication; automatic and manual session start/end; 24/7 automatic mode and manual mode; live web dashboard with annotated CCTV video and session details; camera health monitoring; AI uncertainty detection with evidence clips; loading-session history with search and filters; first/final vehicle images; optional full-session recording with operator-chosen retention and download; annotated (overlay) saved/downloaded video; manual count correction with audit trail; server-restart session recovery; catch-up analysis from recorded NVR footage where technically available; **uploaded-video analysis (≤ 2 GB per file) with counting results and annotated playback**; **recognition and separate counting of people, road vehicles and animals, under operator control per camera and per session (Section 10.14)**; **more than one counting camera per loading point with their tallies cross-checked, an Android phone as a camera source, loads started by hand at a loading point, the day's and the week's figures, and the site's own settings (Section 10.14c)**; one mill location.

## 4.2 Out of Scope (MVP)

Mobile application and mobile monitoring; vehicle number-plate recognition; vehicle-type classification (lorry/tempo/mini-truck) — FR-1501's `vehicle` category answers *how many road vehicles were seen*, and deliberately not *what kind*; user login and multi-role access (Admin/Supervisor/Manager); downloadable PDF reports; daily summary dashboards and analytics; sack type/brand/size/weight classification; multi-mill management; audible alarms; estimation of the quantity of pre-existing sacks already inside a vehicle.

---

# 5. Stakeholders & Users

| Role | MVP involvement |
|---|---|
| Mill owner / business sponsor | Approves requirements, accuracy targets, open-question decisions, and acceptance results |
| Operator (single logical user) | Views live activity and counts, reviews alerts and clips, starts/ends sessions manually, switches cameras, decides full-video recording and retention, downloads videos, uploads videos for analysis, corrects counts |
| Workers | Appear on camera; no system interaction. Subject of privacy obligations (NFR-601, OQ-09) |
| Implementation team | Builds and validates the system against this BRD |

No login is required in the MVP; corrections are attributed generically to "Operator" (Q30, Q31). Named accountability arrives with authentication in a future version.

---

# 6. Definitions

- **Sack** — a filled bag of mill product handled by workers or conveyor. Physical specification (size range, material, weight classes, colour range) is an open item (OQ-07) and is required for dataset design.
- **Loading zone** — the calibrated region of a camera view within which vehicle-loading activity is monitored.
- **Vehicle interior boundary** — the per-vehicle region (in camera view) crossing into which constitutes "entering the vehicle." Because a 2D camera cannot literally verify that a sack "remains inside" a closed cargo body, counting is defined against this calibrated boundary plus track persistence rules (BR-01, OQ-18).
- **Session** — the period during which one vehicle is being loaded/unloaded, from first loading activity to confirmed departure or manual end.
- **Track** — the maintained identity of one physical sack across consecutive frames (and across cameras after de-duplication).
- **Loading event / Removal event** — a confirmed +1 / −1 transition for a specific track against a specific vehicle.
- **Uncertainty event** — a period where the AI's confidence in its own counting falls below threshold; always alerted and evidenced, never silently guessed through.
- **Live session** — a session produced from live CCTV streams. **Upload session** — an analysis produced from an operator-uploaded video file; stored and labelled separately (FR-808).
- **Standard / hard conditions** — see M1; the exhaustive condition list is in Section 17.

---

# 7. Assumptions

- A1. At least one existing CCTV camera provides an unobstructed view of the loading action area; exact placement is not yet fixed (Q2).
- A2. An accessible video feed (e.g., RTSP) or a workable capture interface exists or can be installed for each camera used (Q13, Q14).
- A3. Where the recorded-footage catch-up feature (FR-1204) is required, the NVR/DVR exposes recorded footage programmatically or via retrievable export. If it does not, catch-up degrades to the missing-footage procedure (BR-19). This assumption is unverified (OQ-01) and is a project risk (R-03).
- A4. Sufficient real loading footage from this mill can be collected and annotated before model training (DR-101). Without it, no accuracy target in this document is achievable.
- A5. The mill can provide manual ground-truth counts during validation (Section 17).
- A6. Continuous operator monitoring will not exist (Q8); alert review happens after the fact (FR-1005).

# 8. Constraints

- C1. Single mill, single physical location for MVP (Q57).
- C2. Existing CCTV preferred; new cameras only where accuracy demands (Q13, FR-102).
- C3. No fixed loading rate exists; the system must not assume one (Q11).
- C4. Architecture must permit either cloud or local/edge deployment; the choice is deferred to the TDD (Q15, OQ-05).
- C5. Visual alerts only; no sound (Q34).
- C6. No authentication in MVP (Q31) — with the security consequence recorded in NFR-501 and R-06.

# 9. Dependencies

- D1. CCTV inventory and stream-access confirmation (OQ-01) — blocks integration design and the catch-up feature.
- D2. Annotated training dataset (DR-101) — blocks model fine-tuning and every accuracy target.
- D3. Hardware/deployment decision (OQ-05) — blocks performance sizing, upload-processing throughput (NFR-105), and cost.
- D4. Business sign-off of all items marked [Proposed — confirm] and of Section 15 defaults.

---

# 10. Functional Requirements

Each requirement lists a MoSCoW priority and its source: a question number (Qn) from the requirements Q&A transcript, or "Derived" for requirements identified through gap analysis.

## 10.1 Video Input & CCTV Integration

**FR-101 · Existing-CCTV-first integration · Must · Q13.** The system shall integrate with the mill's existing CCTV cameras wherever they provide adequate views.

**FR-102 · Additional dedicated cameras · Should · Q13.** Where existing placement or image quality cannot support the accuracy targets, dedicated cameras may be added specifically for sack counting.

**FR-103 · Broad CCTV compatibility · Must · Q14.** The system shall support common CCTV technologies where an accessible feed exists: IP cameras, RTSP streams, NVR systems, DVR systems, and analog CCTV via capture hardware. Compatibility is bounded by Assumption A2 and the minimum input floor in FR-104.

**FR-104 · Minimum input quality floor · Must · Derived [Proposed — confirm].** Accuracy commitments apply only to feeds meeting a minimum floor of 1080p resolution at 15 fps with the loading area occupying a usable portion of the frame. Feeds below the floor are accepted but flagged on the dashboard as "Below recommended quality — accuracy not warranted." Rationale: "support all CCTV" without a floor makes every accuracy target unfalsifiable.

**FR-105 · Camera onboarding & zone calibration · Must · Derived.** For each camera, an installer/operator workflow shall define the loading zone and vehicle-interior boundary references used by the counting logic, and shall allow recalibration when a camera is moved (linked to FR-1003 poor-view detection, which lists camera movement as a trigger).

## 10.2 Sack Detection

**FR-201 · Sack detection · Must · Q1, Q12.** The AI shall detect sacks in the monitored loading area across varying appearance, orientation, position, handling method, background, lighting, and loading speed.

**FR-202 · Individual detection in groups · Must · Q51.** Every physical sack shall be detected individually even when one worker carries multiple sacks, workers move side-by-side, sacks travel close together on a conveyor, or sacks partially overlap.

**FR-203 · Domain-trained model · Must · Derived.** Detection shall use a model fine-tuned on annotated footage from this mill's actual cameras (DR-101). A generic pretrained model without mill-specific fine-tuning does not satisfy this requirement.

## 10.3 Sack Tracking

**FR-301 · Track continuity · Must · Q19, Q51.** Each detected sack shall be tracked while visible so the same sack is not re-counted as a new object as it moves, is briefly occluded, or is handed between workers.

**FR-302 · Occlusion tolerance · Must · Q9, Q12.** Tracking shall tolerate brief occlusion by workers, other sacks, or structures; where identity cannot be maintained confidently, the system raises an uncertainty event (BR-16) rather than guessing.

**FR-303 · Cross-camera identity · Must · Q47.** Where multiple cameras see the same physical sack, the system shall associate the observations into a single logical track so the sack is counted exactly once (BR-07).

## 10.4 Counting & Event Logic

**FR-401 · Loading event (+1) · Must · Q19, Q20.** A sack is counted +1 only when its track crosses the vehicle-interior boundary and persists inside for a confirmation period; approaching, touching, or resting on the vehicle edge shall not count (BR-01, BR-04).

**FR-402 · Removal event (−1) · Must · Q3.** A previously counted sack whose track clearly exits the vehicle shall decrement the count by 1 (BR-02).

**FR-403 · Rearrangement immunity · Must · Q19.** Movement, rotation, stacking, or reordering of sacks inside the vehicle shall cause no count change and no duplicate events (BR-03).

**FR-404 · Outside-drop handling · Must · Q52.** A sack carried toward the vehicle, dropped outside, picked up, and finally loaded counts +1 exactly once, at final loading (BR-05).

**FR-405 · Confidence gating · Must · Q50.** Events are committed to the count only above the confidence threshold; sub-threshold observations produce uncertainty events instead (BR-16). Threshold ownership and tuning: OQ-15.

## 10.5 Vehicle Detection & Handling

**FR-501 · Vehicle detection · Must · Q1, Q5.** The system shall detect vehicles of any common type in the loading area; number plates are out of scope (Q6).

**FR-502 · Temporary vehicle IDs · Must · Q21, Q22.** Detected vehicles receive temporary identifiers (Vehicle 1, Vehicle 2, …) bound to their sessions. No vehicle-type labels in MVP.

**FR-503 · Multiple simultaneous vehicles · Must · Q16, Q17.** The system shall maintain fully separate live counts for multiple vehicles, whether in different loading areas, the same loading area, or the same camera view.

**FR-504 · Automatic sack-to-vehicle assignment · Must · Q18.** When multiple vehicles are visible, the AI shall assign each loading/removal event to the correct vehicle without operator involvement.

**FR-505 · Pre-existing sack indication · Must · Q36–Q38.** If a vehicle already contains sacks when a session starts, the dashboard shows "Pre-existing sacks detected: Yes" and the session count starts at 0; no estimation of the pre-existing quantity is attempted (BR-09).

## 10.6 Session Management

**FR-601 · Automatic 24/7 mode · Must · Q5, Q53.** The system shall continuously monitor feeds and open a session automatically when genuine loading activity toward a present vehicle begins — not merely when a vehicle arrives (BR-11) and never for sack movement unrelated to a vehicle (BR-12).

**FR-602 · Manual mode · Must · Q5, Q53.** The operator shall be able to start and end sessions manually via Start Loading / End Loading controls, and to select between automatic and manual modes.

**FR-603 · Session persistence through breaks · Must · Q56.** A session stays open through loading pauses of any length while the same vehicle remains present (BR-13).

**FR-604 · Vehicle continuity · Must · Q40.** If a vehicle repositions, changes angle, or briefly leaves and returns to view, the system shall attempt to recognize it as the same vehicle and continue the same session rather than opening a duplicate (BR-14).

**FR-605 · Departure finalization delay · Must · Q39.** On detected departure, the session finalizes only after a 10–20 second delay confirming no further sack movement (BR-15).

## 10.7 Multi-Camera Operation

**FR-701 · Concurrent multi-camera processing · Must · Q59.** The system shall process multiple cameras simultaneously; the MVP reference capacity is 4 concurrent streams [Proposed — confirm, OQ-06], with architecture allowing more cameras later without redesign.

**FR-702 · Cross-camera de-duplication · Must · Q47.** Same sack in two cameras → counted once (see FR-303).

**FR-703 · Cross-camera session unity · Must · Q47, Q49.** Cameras covering the same loading area contribute to one logical vehicle session, not parallel sessions.

**FR-704 · Time synchronization · Must · Derived.** All cameras, the NVR, and the AI server shall share synchronized clocks (e.g., NTP) within a tolerance defined in the TDD; de-duplication (FR-702) and catch-up (FR-1204) are unreliable without it.

## 10.8 Uploaded Video Analysis Module

**FR-801 · Video upload · Must · Derived.** The dashboard shall let the operator upload recorded loading videos with a hard limit of **2 GB per file**. Multiple files may be uploaded; each file is processed as its own upload session.

**FR-802 · Supported formats · Must · Derived [Proposed — confirm].** MP4, MKV, AVI, and MOV containers with H.264 or H.265 video are supported. Unsupported or corrupt files are rejected with a clear, specific error message; files over 2 GB are rejected before transfer completes where technically possible.

**FR-803 · Processing queue & progress · Must · Derived.** Uploaded files enter a processing queue. The dashboard shows per-file status (queued / processing / complete / failed), percentage progress, and an estimated time remaining. Live CCTV counting always has priority over upload processing (NFR-105).

**FR-804 · Identical analysis pipeline · Must · Derived.** Upload sessions run the same detection, tracking, vehicle association, counting rules (BR-01…BR-16), and uncertainty logic as live sessions, so results are comparable and auditable to the same standard.

**FR-805 · Upload results · Must · Derived.** On completion, the system shall present: net sack count, sacks loaded, sacks removed, per-vehicle breakdown when multiple vehicles appear, count-over-time, and a timestamped list of loading, removal, and uncertainty events.

**FR-806 · Annotated playback ("live tracking view") · Must · Derived.** The dashboard shall play back the processed video with bounding boxes on every detected sack and the running count overlaid, with seek control and jump-to-event navigation to each loading/removal/uncertainty timestamp. Note: for uploads this is a playback of completed analysis, not real-time monitoring; the overlay behaves identically to the live view.

**FR-807 · Annotated download · Should · Derived.** The operator may download the annotated output video (overlay burned in), consistent with FR-1307's overlay standard.

**FR-808 · Separate session type · Must · Derived.** Upload sessions are stored in history clearly labelled "Uploaded Video Analysis," searchable alongside live sessions but never confusable with them.

**FR-809 · No automatic effect on live counts · Must · Derived (BR-25).** An upload session never modifies any live session's count automatically. The operator may cite an upload analysis as the reason for a manual correction (FR-1401), preserving the audit trail.

**FR-810 · Upload retention · Should · Derived [Proposed — confirm].** Source uploads and annotated outputs are retained until the operator deletes them, with a storage-usage indicator; automatic purging policy is part of OQ-10.

## 10.9 Live Web Dashboard

**FR-901 · Main live view · Must · Q23, Q48.** The dashboard shall show, per active session: live CCTV video with sack bounding boxes and visible live count; Vehicle ID; session status; loaded, removed, and net counts; session start time and duration; last sack activity time; camera status; AI status; warning count; loading area/camera name; automatic/manual mode; pre-existing-sack indication.

**FR-902 · Clean interface · Must · Q23.** Business information first; internal AI diagnostics kept off the main screen.

**FR-903 · Camera viewing modes · Must · Q49.** Default to the best/main camera; allow manual camera switching; provide a multi-camera grid view. Counting continues regardless of what the operator is viewing.

**FR-904 · Dashboard independence · Must · Q43.** Counting continues when the browser is closed, minimized, or the monitor is off; reopening the dashboard shows the correct current state (BR-21).

## 10.10 Alerts & Uncertainty Handling

**FR-1001 · Uncertainty alerts · Must · Q9, Q50.** On heavy occlusion, overlapping sacks, lost tracking, ambiguous objects, blocked boundaries, or unusual movement, the system continues operating, displays "Attention / Possible Counting Issue," saves a clip of the moment, and links it to the session.

**FR-1002 · Camera-offline alert · Must · Q32.** Feed loss displays "Camera Offline — Sack Count May Be Incomplete" and records outage start, recovery time, and affected session.

**FR-1003 · Poor-view alert · Must · Q33.** Obstruction, dust, darkness, blur, or camera movement displays "Poor Camera View — Counting Accuracy May Be Affected" with start/end times recorded.

**FR-1004 · Visual alert style · Must · Q34.** Severity-coded orange/red banners; no sound in MVP.

**FR-1005 · Alert review queue · Must · Derived.** Because no one watches continuously (A6), every alert persists in a per-session review list until an operator marks it reviewed; session history shows unreviewed-alert counts. This closes the gap between "system alerts" and "nobody saw the alert."

## 10.11 Resilience & Recovery

**FR-1201 · Restart recovery · Must · Q44.** After power loss, crash, or restart, the system automatically restores the active session, last known count, vehicle state, and event state (BR-22).

**FR-1202 · Durable event log · Must · Derived.** Every committed count event is durably persisted at commit time so FR-1201 restores counts exactly, and catch-up (FR-1204) can avoid double-counting already-processed events.

**FR-1203 · Missing-footage handling · Must · Q46.** If downtime footage cannot be retrieved: continue the session from the last verified count, mark the gap "Unverified / Missing Video," warn that the count may be incomplete, record downtime start/recovery times, and route to operator review. The system never silently assumes zero movement during an evidence gap (BR-19).

**FR-1204 · Recorded-footage catch-up · Should · Q45.** Where the NVR retains footage covering AI downtime (A3), the system retrieves and processes it after restart, reconciling the count (e.g., 120 before failure + 5 during downtime → 125) without double-counting (BR-20). If A3 fails at this site, FR-1203 applies instead.

## 10.12 History, Evidence & Retention

**FR-1301 · Session history record · Must · Q24.** Each completed session stores: session ID, vehicle ID, session type (live/upload), date, start/end times, duration, loading events, removal events, final net count, pre-existing-sack flag, alert counts, camera outages, poor-view periods, missing-video periods, corrections with original AI count, first vehicle image, and final loaded-vehicle image. *(1.2: "and linked evidence clips" struck — FR-1304 is withdrawn. The first/final vehicle images of FR-1303 are NOT affected; those are photographs of the truck, not anomaly evidence.)*

**FR-1302 · History search · Must · Q41.** Filter and search by date, time, vehicle ID, final count, session status, session type, and alert presence.

**FR-1303 · First/final vehicle evidence · Must · Q24.** Capture an image (or short clip) of the vehicle near session start and of the loaded vehicle before departure, enabling visual identification without plate recognition.

~~**FR-1304 · Automatic evidence clips · Must · Q9, Q25.** Automatically save clips for
uncertainty events and for significant loading/removal events where useful.~~

> **WITHDRAWN in 1.2, 19 August 2026**, at the product owner's request. No clip and no
> anomaly still is produced or retained. **The uncertainty ALERT is not withdrawn** — it is
> one line of text and it is what stops an uncertain count being read as a certain one. Each
> such alert now records that no evidence was kept, and why: a blank evidence column cannot
> distinguish *nothing was ever going to be kept* from *the clip failed to cut*, and only one
> of those needs acting on. See FS-1305.

**FR-1305 · Optional full-session recording · Must · Q25, Q27.** The operator decides whether to record a full session video and chooses its retention period. Default for unattended automatic sessions: OQ-14 [Proposed default: do not record full video unless the operator has pre-enabled it per camera].

**FR-1306 · Video download · Must · Q27.** Saved full-session videos are downloadable to local disk.

**FR-1307 · AI overlay on saved video · Must · Q27, Q28.** Saved and downloaded videos carry a clean overlay: per-sack bounding boxes, running count, vehicle ID, load/remove markers, session status, and warning indicators, without obscuring the loading action.

**FR-1308 · Retention rules · Must · Q26, Q27.** Images: kept until manually deleted. Full session videos: operator-chosen period. Session archives (FR-1601): kept until manually deleted — an archive is something an operator deliberately made. Storage sizing and disk-full behaviour: OQ-10, NFR-401. *(1.2: the two 90-day clip rules are struck with FR-1304. An installation that already holds clips can still expire them.)* *(1.4: the clip retention window is a site setting (FR-1806) whose default is the 90 days the FSD specified. Nothing yet reads the setting when an asset's expiry is stamped, so changing it does not yet change what is deleted — stated in FSD FS-904 and in the known issues rather than implied by the presence of the control.)*

**FR-1604 · What a session row records about its own time · Must · Req 19/08.** Each
session shall store its start time, its end time, and its **duration**, alongside the counts
and the moment of its most recent count. The duration shall be derived from the two
timestamps rather than written independently of them: a duration that can disagree with its
own start and end is a number nobody can check, and a wrong one is indistinguishable from a
right one.

**FR-1605 · A count is on the row when it is committed · Must · Req 19/08.** A session's
counters shall reflect every committed count event immediately, in the same transaction that
records the event. No counter may be reconciled only when the session ends. Asked for
directly: *"if sack count is increment in one session in that session row it should
increment instantly, not update after ending of the session."*

## 10.13 Corrections & Audit

**FR-1401 · Manual count correction · Must · Q29.** After reviewing evidence, the operator can correct a session's final count (e.g., AI 199 → corrected 200).

**FR-1402 · Audit trail · Must · Q29, Q30.** The original AI count is never overwritten. The system retains original count, corrected count, correction time, reason where provided, and attribution ("Operator" in MVP). Corrections are visible in history, never silent (BR-23, BR-24).

---

## 10.14a Session Archive & Object Storage

*Added in 1.2 on the product owner's request of 19 August 2026, cited as **Req 19/08**.*

**FR-1601 · Session video in object storage · Must · Req 19/08.** A session's video shall be
storable in an S3-compatible object store rather than only on the machine's own media
volume. The counts live in the database and the footage they were derived from lived on one
disk; an object store is a separate failure domain, which is the reason for having one.

**FR-1602 · Download a session as one zip · Must · Req 19/08.** An operator shall be able to
download a session as a single zip file. The archive stored in the object store and the file
the operator downloads shall be the same object, so what is kept and what is handed over
cannot differ.

**FR-1603 · An archive explains itself · Must · Req 19/08.** The archive shall carry, beside
the video: the session record, the full count-event log the counts derive from, and a
plain-language note of what it contains. Where a session has no video, the archive shall say
so explicitly. A zip with an empty video folder and a broken zip are otherwise
indistinguishable to whoever opens it.

## 10.14b Detector Selection per Camera

*Added in 1.3 on the product owner's request of 19 August 2026 — "is that model enhanced?
if no enhance the model and accurate detection" — cited as **Req 19/08b**.*

**FR-1701 · A camera names its own detector · Must · Req 19/08b.** Each camera shall be
able to run a nominated detection model instead of the installation-wide default, and a
camera that nominates none shall follow that default. A detector fine-tuned on one camera
is materially better there and materially worse elsewhere, so "which model" is a fact about
a camera and not about an installation.

**FR-1702 · A detector cannot be chosen blind · Must · Req 19/08b.** Wherever a detector is
offered for selection, the system shall present what has been measured about it —
precision, recall and the provenance of the labels those came from — and shall state
explicitly when nothing has been measured. An unmeasured model shall not be reported as
having scored zero. Choosing between detectors by filename is choosing at random, and the
detector shipped as the default has no measured precision or recall at all.

**FR-1703 · A model that cannot count sacks cannot be selected · Must · Req 19/08b.** The
system shall refuse a nominated detector that is not an installed sack detector, at the
point it is set rather than when a worker next starts. A file that cannot be used shall
still be listed, with the reason it cannot. The context model (BR-19a) is a valid model
file whose first class is `person`; accepted for counting it would report workers as sacks,
at plausible confidence and with no other symptom.

**BR-31 · The general model remains the default · Req 19/08b.** The installation-wide
default shall remain the detector that transfers to an unlabelled camera. A site-specific
model shall never become the default by accident of file ordering or of being newest.

**BR-32 · An upload is analysed with the camera's own detector · Req 19/08b.** Where an
uploaded file names a camera, it shall be analysed with that camera's nominated detector.
An upload exists to settle a disputed live count (FR-801, FR-804); analysed with a
different detector it is guaranteed to disagree about the same footage.

## 10.14c Cross-Checked Counting, Camera Sources, Day Figures and Site Settings

*Added in 1.4 for the product build of 19 August 2026, cited as **Req 19/08c**. The
requests behind it: "if the two cameras at the same place(area) and counting sacks of same
vechicale means the two count should consolidate and compare and give the result seperately
or as one"; "dont forget the camera connecting cctv and the mobile camera by ip webcame …
and this also wanna correctly connect the cameras and live stream that correctly"; and the
approved prototype, which is the specification for the screens.*

**FR-1801 · More than one counting camera per loading point · Must · Req 19/08c.** A loading
point shall be able to have several cameras each keeping **its own sack tally** for the same
load. This supersedes the single-counting-camera model in FSD FS-501: a second camera over
one vehicle bed is how a missed sack becomes visible, and a system that permits only one
counting camera cannot see its own misses. Which camera's picture is the point's main view
remains a separate decision from which cameras count.

**FR-1802 · One figure, with the disagreement shown · Must · Req 19/08c.** A load shall show
**one** count, and where its cameras disagree the losing tally and the size of the gap shall
be shown beside it. Where fewer than two cameras counted, no cross-check shall be presented —
an agreement reported between one camera and itself is a corroboration that never happened,
and it reads as confirmation.

> **Amended 26 August 2026 — which figure wins.** Asked directly on 19 August, the product
> owner chose **the higher of the two tallies** with both shown, and that is what versions
> 1.4 of this document and of the FSD specify. On 26 August the same owner instructed
> otherwise, in these words: *"Match each sack-crossing in camera A to the same physical
> sack in camera B by time + position, then count each real sack once: seen by both → 1;
> seen by only one → include it (after checking it's real, not a false box)."* That is a
> **superseding decision, not a refinement** — the higher-tally rule and a sack-by-sack
> match give different numbers for the same truck — and it is recorded here rather than
> silently applied, because the earlier choice was the owner's own and a reader of this
> document is entitled to see that it was changed and when.
>
> The reason it was changed is measurable and was put to the owner: "take the higher" is
> only safe if a camera can miss a sack but never invent one, and the pilot detector
> measures ~0.83 precision, so it can and does commit a crossing nothing carried. The
> earlier rule therefore believed whichever camera over-counted. FS-507 specifies the
> match. The higher-tally rule survives as the fallback where there is nothing to match.

**FR-1803 · Two kinds of camera source · Must · Req 19/08c.** The system shall accept both an
RTSP CCTV feed and an **Android phone running an IP Webcam server**, as camera *kinds* it
understands rather than as an operational workaround outside the product. For a phone the
operator shall be able to type an address rather than a URL; the system shall discover which
of the app's endpoints answers, store it, and — where none does — report **every candidate it
tried and the fix for each failure**. A bare "cannot reach the camera" is recorded in this
project's own operational notes as the message that wasted hours.

**FR-1804 · Start a load by hand at a loading point · Must · Req 19/08c.** An operator shall
be able to open a load at a named loading point and have it count immediately, without
waiting for automatic detection (FR-601) to decide. Starting a second load where one is
already open shall be refused, naming the load that is open.

**FR-1805 · The day's and the week's figures · Should · Req 19/08c.** The dashboard shall
state, for today: sacks counted, loads finished, loads counting now, people counted, and the
busiest loading point; and shall show the last seven days as a chart with **each day's figure
written on it**. Every figure that includes a load still running shall be computed when it is
read, never cached: a frozen day total beside a live count that has passed it is two answers
to one question with nothing to say which is stale.

**FR-1806 · The site's own settings · Should · Req 19/08c.** The installation shall carry its
own name, whether loads may start by themselves, and the clip retention window (FR-1308), as
settings an operator can change on a screen. There shall be exactly one set of them.

**FR-1807 · The age of the count on screen · Must · Req 19/08c.** Where the live feed stops
delivering, the screen shall state **when the figure it is showing was last true** instead of
continuing to present it as current, and shall keep the figure — it is the last count that
really happened. An open connection that has stopped delivering is indistinguishable from a
healthy one to a viewer, which is why this is a requirement and not a nicety. It is a
statement of age, not an alarm: nothing here judges whether the count is good.

**BR-33 · The higher tally is the load's figure · Req 19/08c.** Where two cameras' tallies
for one load disagree, the higher is the load's count. A camera undercounts when a sack
passes behind a worker or leaves the frame early; **a camera does not invent a sack that
nobody carried.** The lower figure is kept and shown with the gap named, because a gap that
widens over days is how a mill learns a camera needs moving — and an average would destroy
that signal while producing a number no camera saw.

**BR-34 · A load with no per-camera tallies reports what it always reported · Req 19/08c.** Every load finished before FR-1801 existed has no per-camera evidence, and that
absence means *no evidence*, never *counted nothing*. A consolidation that silently changed
historical counts would be worse than not having one.

**BR-35 · A correction still outranks every camera · Req 19/08c.** BR-23's rule is unchanged
by cross-checking: an operator's corrected count outranks the cameras' figures, the counted
figure remains visible beside it, and the cameras' own tallies remain readable underneath so
the correction can be judged against what each camera saw.

## 10.14 Object Categories & Selective Counting

*Added in 1.1 on the product owner's request of 18 August 2026. Sources are that
request rather than the Q&A transcript, and are cited as **Req 18/08** below.*

**FR-1501 · Four object categories · Must · Req 18/08.** The system shall recognise four
categories of object in the monitored view — `sack`, `human`, `vehicle` (road vehicle) and
`animal` — and shall hold a separate, independently reported count for each.

**FR-1502 · Nothing unselected is looked for · Must · Req 18/08.** Which categories are
recognised is the operator's choice. A category that is not selected shall produce no
detection, no overlay box, no event and no count: it is absent from the system's output
entirely, not merely hidden from the screen. The stated test of this requirement is the
operator's own: with `sack` alone selected, people, animals and road vehicles moving through
the frame are ignored completely.

**FR-1503 · Counters do not interact · Must · Req 18/08.** Each selected category increments
only its own counter. No category's count is derived from, or altered by, another's, and the
four are never summed into a single figure.

**FR-1504 · Selection is per camera and per session · Must · Req 18/08.** The selection is
not an installation-wide setting. Each camera carries one, and starting a session asks for
one and records the answer against that session; the camera's own selection applies whenever
no session has answered. The recorded answer is what the session was counted under, and it is
kept with the session so a past count can be read against the rules that produced it.

**FR-1505 · A session must be able to count something · Must · Req 18/08.** A session cannot
be started with no category selected. The system refuses the start, with a reason, rather
than opening a session that is by construction incapable of counting anything.

**FR-1506 · Presence counting for people, vehicles and animals · Must · Req 18/08.** For
`human`, `vehicle` and `animal` the quantity counted is **distinct individuals seen** — each
is counted exactly once, whether it crosses the view or stays in it. This is a different
question from the one `sack` answers, which is loading *events* (BR-01…BR-07), and the two
are reported separately for that reason.

---

# 11. Business Rules

1. **BR-01** Sack confirmed entering and remaining inside the vehicle boundary → **+1** (Q19, Q20).
2. **BR-02** Counted sack confirmed exiting the vehicle → **−1** (Q3).
3. **BR-03** Rearrangement inside the vehicle → no count change, no duplicate events (Q19).
4. **BR-04** Sack resting on the vehicle edge/platform → no count until confirmed inside (Q20).
5. **BR-05** Sack dropped outside, later loaded → +1 once, at final loading (Q52).
6. **BR-06** Multiple sacks moving together → each counted individually (Q51).
7. **BR-07** Same sack in multiple cameras → counted once (Q47).
8. **BR-08** Multiple vehicles → strictly separate per-vehicle counts and automatic assignment (Q16–Q18).
9. **BR-09** Pre-existing sacks → excluded; presence flagged; session starts at 0 (Q36–Q38).
10. **BR-10** Dashboard shows net sacks of the current session only, not total vehicle contents (Q37).
11. **BR-11** Vehicle parked without loading → no session starts (Q55).
12. **BR-12** Sack movement with no vehicle loading → no session, no count (Q54).
13. **BR-13** Loading break with vehicle present → same session stays open (Q56).
14. **BR-14** Vehicle repositions or briefly leaves view → same session continues where recognizable (Q40).
15. **BR-15** Departure → finalize only after a 10–20 s quiet period (Q39).
16. **BR-16** Confidence below threshold → no count commit; uncertainty alert + evidence instead (Q9, Q50).
17. **BR-17** Camera offline → banner + outage timestamps recorded (Q32).
18. **BR-18** Poor camera view → banner + period timestamps recorded (Q33).
19. **BR-19** Unrecoverable footage gap → mark "Unverified / Missing Video"; never assume zero movement (Q46).
20. **BR-20** Recoverable footage gap → automatic catch-up without double counting (Q45).
21. **BR-21** Dashboard closed → counting continues (Q43).
22. **BR-22** Server restart → session and count recovered (Q44).
23. **BR-23** Corrections preserve the original AI count with full audit trail (Q29).
24. **BR-24** Only the Operator corrects counts in MVP; no login (Q30, Q31).
25. **BR-25** Upload-session results never automatically alter live sessions (Derived).
26. **BR-26** A human, road vehicle or animal is counted **once**, on first confirmation of its track — staying in view, being briefly occluded, or being re-detected under the same track adds nothing further (Req 18/08). The identity is scoped to (session, camera, track): one individual seen by two cameras is two, and one individual whose track is lost and re-acquired under a new id is two. Both are stated limits, not defects to be silently absorbed — see FS-1203.
27. **BR-27** An unselected category is not detected at all (FR-1502). Changing the selection takes effect on subsequent frames and never rewrites counts already recorded: the numbers a session already reported stand, because they were true of the rules in force when they were made (Req 18/08).
28. **BR-28** Sack counting rules BR-01…BR-07 are untouched by the presence categories. A presence count is not evidence about a sack count and cannot be used to correct one (Req 18/08).
29. **BR-29** A record that omits evidence says that it omits it, and why. This covers both an uncertainty alert with no clip (FR-1304 withdrawn) and an archive with no video (FR-1603): an absence that is merely blank is indistinguishable from a failure, and only one of the two needs acting on (Req 19/08).
30. **BR-30** A count is durable before it is displayed, and displayed as soon as it is durable. The counters on a session row are a cache of the event log and must never lag it — neither by batching until the load ends (FR-1605) nor by appearing on screen before the write succeeds (FS-305) (Req 19/08).

---

# 12. Non-Functional Requirements

## Performance
**NFR-101 · Count latency · Must · Q35.** Dashboard count updates within 1–2 seconds of a confirmed event.
**NFR-102 · Live-stream processing · Must.** Sustained real-time processing of the MVP camera set (FR-701) at the input floor of FR-104, with no unbounded frame backlog.
**NFR-103 · Variable loading speed · Must · Q11.** No assumption of a fixed sacks-per-minute rate; correctness maintained across slow and burst loading.
**NFR-104 · Dashboard responsiveness · Should.** Live view and session pages usable on a standard mill PC/browser (browser matrix: OQ-16).
**NFR-105 · Upload throughput · Should · Derived [Proposed — confirm].** Upload sessions process at ≥ 1× real-time on the reference hardware (a 60-minute video completes in ≤ 60 minutes), and never degrade live counting below NFR-101/102.

## Accuracy (operationalizing "as close to 100% as possible", Q10)
**NFR-201 · Net-count accuracy · Must.** Meet metric M1 targets per condition class.
**NFR-202 · Exactness · Should.** Meet metric M2.
**NFR-203 · Flagged-error coverage · Must.** Meet metric M3 — miscounts must overwhelmingly occur inside flagged periods.
**NFR-204 · Detection quality gate · Must [Proposed — confirm].** Fine-tuned detector reaches ≥ 0.97 precision and recall for the sack class on a held-out validation set from this mill's cameras before live pilot begins.
**NFR-206 · Dashboard colour contrast · Must · Req 19/08.** Every colour used as text on
the dashboard shall meet WCAG 2.1 AA contrast against the background it is rendered on
(4.5:1 for body text, 3:1 at 18px+). A colour that cannot shall be used as a fill, a border
or a marker beside a word, never as the text itself, and no status shall be conveyed by
colour alone. Written as a requirement rather than left to review because inverting a
palette changes every ratio at once, silently, and the check has to be repeatable by
somebody other than its author.

**NFR-205 · Presence-count rate floor · Must · Req 18/08.** A presence count (FR-1506) is a function of the analysed frame rate, because an individual has to be seen on enough analysed frames to be confirmed as a track. Measured on the pilot VM against one 50-second clip: at 2.0 fps analysed, 4 people and 2 vehicles; at 1.0 fps, 3 and 1; at 0.5 fps, 1 and 0. Below roughly 0.4 fps the count is zero regardless of what is in the frame. The system shall therefore state the analysed rate alongside a presence count and shall not present the number as complete when the rate is below the floor. **Not met as of 18 August 2026:** the rate is surfaced (FR-1002 low-rate banner) but no floor is enforced, and the accuracy of a presence count is unvalidated for the same reason NFR-204 is — there is no hand-counted clip (DR-102).

## Reliability & Availability
**NFR-301 · Continuous operation · Must · Q53.** 24/7 operation with automatic recovery (FR-1201) and durable events (FR-1202).
**NFR-302 · Graceful degradation · Must.** Single-camera failure never halts counting on remaining cameras; every degradation is surfaced (FR-1002/1003).

## Storage & Data
**NFR-401 · Storage management · Must · Derived.** Storage sizing derives from OQ-10; the system shows storage usage, warns at thresholds (e.g., 80/90%), and applies the agreed purge policy rather than failing silently when disk fills.
**NFR-402 · Backup · Should · Derived [Proposed — confirm].** Session/event database backed up daily; evidence media backup policy decided in OQ-10.

## Security & Privacy
**NFR-501 · Network exposure · Must · Derived.** With no login (C6), the dashboard, video streams, downloads, and uploads shall be reachable only from the mill's trusted network segment; no public internet exposure in MVP. Residual risk recorded as R-06.
**NFR-601 · Worker privacy & CCTV compliance · Must · Derived.** The system records identifiable workers; deployment shall comply with applicable Indian data-protection law (including the DPDP Act, 2023) regarding notice, purpose limitation, retention, and access to CCTV-derived personal data. "Images kept permanently" (FR-1308) must be validated against this obligation (OQ-09). *This is a flag for legal review, not legal advice.*

## Environment & Usability
**NFR-701 · Operating conditions · Must · Q12.** Designed for indoor/outdoor, day/night, dust, changing light, crowding, and partial obstruction — with the explicit rule that when conditions defeat reliable vision, the system alerts (FR-1003) rather than silently claiming accuracy.
**NFR-702 · Language & clarity · Should · Derived.** Dashboard language(s) confirmed in OQ-16 [Proposed default: English; Tamil labels as a fast-follow if operators need it].

## Scalability
**NFR-801 · Camera scalability · Must · Q59.** Add cameras beyond the MVP set without architectural redesign.
**NFR-802 · Future expansion · Should · Q57–Q59.** Architecture leaves room for more loading areas, mobile access, and multi-mill without rework of core counting logic.

---

# 13. Data Requirements

**DR-101 · Training dataset · Must · Derived.** Before model training: collect video from this mill's actual cameras spanning day/night, dust, single/multiple workers, conveyor, multi-sack carries, removals, rearrangement, and multiple vehicles; annotate to a written labeling guide (sack and vehicle classes, occlusion rules). Initial working size: on the order of 5,000–15,000 annotated frames with iterative expansion driven by validation errors [Proposed — confirm scope, owner, and tooling in OQ-04]. **This is the project's largest schedule risk (R-01); no accuracy target stands without it.**

**DR-102 · Validation/ground-truth data · Must · Q60.** Independent sessions with trusted manual counts, held out from training, covering every condition in Section 17.

**DR-103 · Event data model · Must.** Persist per-event: timestamp, camera(s), track ID, vehicle ID, event type (+1/−1/uncertainty), confidence, and evidence link — sufficient to reconstruct any session count from its event log.

**DR-104 · Time base · Must.** All stored timestamps in a single synchronized time base (FR-704).

---

# 14. Technology Direction (informative — binding choices belong in the TDD)

**Detector.** Fine-tune **RF-DETR-Large** on the mill dataset (classes: `sack`, `vehicle`). As of mid-2026 it offers 56.5 COCO AP50:95 at 6.8 ms (T4, TensorRT) with 33.9M parameters, leads the RF100-VL domain-transfer benchmark relevant to custom datasets like this one, and its Nano–Large weights are Apache 2.0 — safe for a commercial product. Credible fallback at similar accuracy and identical license: **DEIM-D-FINE (L/X)**. **YOLO26/YOLO11** are technically viable but AGPL-3.0, which forces either open-sourcing or a paid enterprise license for a commercial deployment. XL/2XL RF-DETR variants use Roboflow's PML-1.0 license and are not recommended for this product without a license review.

**Tracker & event logic.** Detection alone cannot satisfy BR-01…BR-16. Pair the detector with a multi-object tracker (ByteTrack/BoT-SORT class) and a per-track state machine evaluating zone transitions against the calibrated vehicle-interior boundary (FR-105), with confidence gating (FR-405) and cross-camera association (FR-303). Counting accuracy will be dominated by this layer plus dataset quality — not by marginal detector AP differences.

---

# 15. Open Questions / Pending Requirements Register

Each item blocks or bounds part of this BRD. Working assumptions apply until the owner answers.

| ID | Question | Why it matters | Working assumption |
|---|---|---|---|
| OQ-01 | Exact CCTV inventory: brands, NVR/DVR model, RTSP availability, resolutions, fps, night/IR capability, mounting positions | Blocks integration design (FR-103) and decides whether catch-up (FR-1204) is even possible | RTSP available on at least one adequate camera |
| OQ-02 | Can the NVR/DVR export or stream recorded footage programmatically? | FR-1204 is infeasible without it; feature silently degrades to FR-1203 | Unknown — treat catch-up as "Should," not "Must" |
| OQ-03 | Final accuracy targets: confirm/adjust M1–M5 numbers | Everything in Section 12 is a proposal until signed | M1–M5 as stated |
| OQ-04 | Dataset plan: who records footage, who annotates, which tool, how many hours, worker consent | Largest schedule risk (R-01) | Implementation team collects; ~2–4 weeks of footage across conditions |
| OQ-05 | Deployment: edge GPU on-site vs cloud; hardware budget | Sizing for NFR-102/105, latency, catch-up bandwidth, operating cost | Single on-site GPU workstation |
| OQ-06 | Number of cameras and loading areas in MVP | Sizes FR-701, storage, hardware | 4 streams, 1–2 loading areas |
| OQ-07 | Sack physical spec: dimensions, material (PP woven/jute), weight classes, colour range | Shapes dataset and detection design | 25–50 kg woven sacks, mixed colours |
| OQ-08 | Conveyor details: position, speed, does the belt end inside the vehicle? | Belt-end-inside-vehicle breaks the boundary-crossing logic and needs a special rule | Belt ends at/outside the vehicle edge |
| OQ-09 | Privacy/DPDP posture: worker notice, retention limits, who may view/download footage | "Permanent image retention" and unauthenticated downloads may be non-compliant | Legal review before go-live |
| OQ-10 | Storage budget: disk size, purge policy, backup of media | 90-day clips + permanent images + full videos + 2 GB uploads grow fast; disk-full must not kill counting | 2 TB local, warn at 80%, oldest expiring clips purged first |
| OQ-11 | Alert review cadence: who reviews the FR-1005 queue and how often | Unreviewed alerts nullify metric M3's value | End-of-day review by operator |
| OQ-12 | Closed/covered vehicles: are trucks with closed bodies or tarpaulins loaded here? | A camera cannot see "inside"; boundary-proxy counting (OQ-18) must be accepted for these | Open-body vehicles dominate |
| OQ-13 | Session edge cases: max session duration; vehicle leaves mid-load and returns hours later — same or new session? | Prevents ambiguous history records | >30 min absence = new session |
| OQ-14 | Full-video recording default for unattended automatic sessions | Q25 gives the operator the choice, but Q8/Q43 say nobody may be present to choose | Off unless pre-enabled per camera |
| OQ-15 | Confidence threshold ownership: initial value, who tunes, retuning process after model updates | FR-405/BR-16 behaviour depends on it | Set during validation; changes logged |
| OQ-16 | Dashboard environment: OS/browser versions, screen size at the loading area, language(s) | UI compatibility and NFR-702 | Chrome on Windows, 1080p display, English |
| OQ-17 | Upload sources: are uploaded videos from these same mill cameras or arbitrary devices (phones)? Expected typical duration? | Arbitrary-source video weakens accuracy promises (unknown angle/quality); FR-104 floor applies | Same-mill camera exports |
| OQ-18 | Business acceptance of the boundary-proxy definition of "inside the vehicle" (Section 6) | Q19/Q20 as literally written are unverifiable by a 2D camera for enclosed bodies | Accepted as defined |
| OQ-19 | Model update / retraining policy: cadence, validation gate before deploying a new model, version records in session history | Accuracy drifts as conditions change; sessions must record which model produced them | Model version stored per session |
| OQ-20 | Acceptance authority: who signs off validation results (Section 17) and against which sample size | Prevents an unfalsifiable "as close to 100%" dispute at handover | Mill owner; ≥ 30 sessions, ≥ 3,000 sacks total |
| OQ-21 | **FR-1702 versus the instruction that the dashboard shows no model name, accuracy or bring-up warning.** Which one holds? | FR-1702 exists so nobody chooses a detector blind, and NFR-204's shortfall is stated on the screen that chooses. The new dashboard shows neither. Both cannot be obeyed, and the answer decides whether the pilot's own "not production-valid" statement appears anywhere an operator looks | **None. Recorded as an unresolved conflict**, not as a decision — the API still refuses an invalid detector and still carries every figure, so nothing has been lost that a screen could not restore |

---

# 16. Risks

| ID | Risk | Impact | Mitigation |
|---|---|---|---|
| R-01 | Insufficient or unrepresentative training data | Accuracy targets missed; project stalls at pilot | DR-101 scheduled first; iterative annotation driven by validation failures |
| R-02 | Existing cameras unusable (angle, resolution, night performance) | Detection floor (FR-104) unmet | Early site survey (OQ-01); dedicated cameras per FR-102 |
| R-03 | NVR cannot serve recorded footage | Catch-up (FR-1204) impossible | Verify in OQ-02; rely on FR-1203 unverified-gap handling |
| R-04 | Closed-body/tarpaulin vehicles obscure loading | "Remains inside" unverifiable; boundary proxy weaker | OQ-12/OQ-18 decision; camera placement above tailgate |
| R-05 | Cross-camera de-duplication errors | Double or missed counts in multi-camera areas | Time sync (FR-704), overlap calibration, validation scenario coverage |
| R-06 | No authentication | Anyone on the LAN can view workers, download videos, correct counts | NFR-501 network isolation; authentication prioritized in v2 roadmap |
| R-07 | Storage exhaustion from videos/uploads | Recording and evidence capture fail | NFR-401 thresholds and purge policy (OQ-10) |
| R-08 | Stakeholder expects literal 100% accuracy | Acceptance dispute | M1–M5 signed before build (OQ-03); M3 frames errors as auditable |
| R-09 | Privacy non-compliance (DPDP) | Legal exposure; forced redesign of retention | OQ-09 legal review before go-live |
| R-10 | Upload processing starves live counting | Live counts lag or drop frames | NFR-105 priority rule; queue throttling |

---

# 17. MVP Validation & Acceptance

AI counts are compared against trusted manual physical counts across real or representative sessions covering: single worker; multiple workers; side-by-side carries; one worker with multiple sacks; conveyor loading; fast and slow loading; sack removal; in-vehicle rearrangement; sack dropped outside; multiple vehicles (same and different areas, same camera); multiple cameras with shared visibility; vehicle briefly leaving view; pre-existing sacks; long loading breaks; day, night, poor light, dust, partial obstruction; camera outage; poor camera view; server restart; recoverable and unrecoverable footage gaps; and **uploaded-video sessions of each supported format, including a file near the 2 GB limit**.

Acceptance requires meeting M1–M5 over the OQ-20 sample under the sign-off authority named there. Every failed session must show either a correct count or a flagged period covering the error (M3); an unflagged miscount is an acceptance defect.

---

# 18. Future Roadmap

Vehicle identification (number plates, vehicle types); mobile app with live view, counts, and alerts; user management with roles and named audit attribution; PDF reports and loading certificates; daily/weekly analytics and accuracy trends; sack type/brand/size intelligence; multi-mill centralized monitoring.

---

# 19. Traceability — Q&A to Requirements

| Q | Requirement(s) | Q | Requirement(s) |
|---|---|---|---|
| Q1 | FR-201, FR-501 | Q31 | BR-24, C6 |
| Q2 | A1, FR-105 | Q32 | FR-1002, BR-17 |
| Q3 | FR-402, BR-02 | Q33 | FR-1003, BR-18 |
| Q4 | Out of scope 4.2 | Q34 | FR-1004, C5 |
| Q5 | FR-601, FR-602 | Q35 | NFR-101 |
| Q6 | Out of scope 4.2 | Q36 | FR-505, BR-09 |
| Q7 | FR-901; mobile out of scope | Q37 | BR-10 |
| Q8 | A6, FR-1005 | Q38 | FR-505 |
| Q9 | FR-1001, BR-16 | Q39 | FR-605, BR-15 |
| Q10 | Section 3 metrics, NFR-201 | Q40 | FR-604, BR-14 |
| Q11 | NFR-103, C3 | Q41 | FR-1302 |
| Q12 | NFR-701, FR-201 | Q42 | Out of scope 4.2 |
| Q13 | FR-101, FR-102 | Q43 | FR-904, BR-21 |
| Q14 | FR-103 | Q44 | FR-1201, BR-22 |
| Q15 | C4, OQ-05 | Q45 | FR-1204, BR-20 |
| Q16 | FR-503, BR-08 | Q46 | FR-1203, BR-19 |
| Q17 | FR-503 | Q47 | FR-303, FR-702, BR-07 |
| Q18 | FR-504 | Q48 | FR-901 |
| Q19 | FR-401, FR-403, BR-01/03 | Q49 | FR-903 |
| Q20 | FR-401, BR-04 | Q50 | FR-405, BR-16 |
| Q21 | FR-502 | Q51 | FR-202, BR-06 |
| Q22 | Out of scope 4.2 | Q52 | FR-404, BR-05 |
| Q23 | FR-901, FR-902 | Q53 | FR-601, NFR-301 |
| Q24 | FR-1301, FR-1303 | Q54 | BR-12 |
| Q25 | FR-1304, FR-1305 | Q55 | BR-11 |
| Q26 | FR-1308 | Q56 | FR-603, BR-13 |
| Q27 | FR-1305–FR-1307 | Q57 | C1 |
| Q28 | FR-1307 | Q58 | Out of scope 4.2 |
| Q29 | FR-1401, FR-1402, BR-23 | Q59 | FR-701, NFR-801 |
| Q30 | BR-24 | Q60 | Section 17, DR-102 |

Derived requirements (no direct Q&A source): FR-104, FR-105, FR-203, FR-704, FR-801–FR-810, FR-1005, FR-1202, NFR-105, NFR-2xx targets, NFR-401/402, NFR-501, NFR-601, NFR-702, DR-101–DR-104, BR-25, Sections 14–16.

*End of document.*
