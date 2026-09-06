# Every way this can fail, and what it says

An audit of the whole application against one standard, written after SAC-81 — a camera that
refused with *"the stream could not be opened"*, which was true, useless, and pointed
nowhere. That message cost a day. This document asks whether the rest of the product has the
same disease.

## The standard

A failure message passes only if it does all three:

1. **States the fault.** Not a status code, not a stack trace, not silence.
2. **Says which fault it was**, wherever the system can tell them apart. One sentence
   covering *no route*, *wrong password* and *wrong path* is the SAC-81 defect. Its siblings
   are what this document hunts.
3. **Directs the operator.** Something a mill can act on, in mill-owner English.

A row is `PASS` only if all three hold. `PARTIAL` means 1 and 2 hold and 3 does not — honest
but with nowhere to go. `FAIL` means 1 or 2 is broken: silence, a status code, or one
sentence standing in for several different faults with different fixes.

**Silent failures are ranked above everything else.** A wrong answer with nothing on screen
to say so is worse than an error, because nobody goes looking.

## How this was measured

Every row marked *measured* was **triggered**, and the "what the operator sees" column is
what actually came back — not what the source says it will. That distinction is the whole
point: the SAC-81 message was correct in `sources.py` and was destroyed one layer up in
`client.ts`, so a message judged by reading the code is not audited. The API rows were
triggered against a real app over a real migrated database (`TestClient`, and again with
`raise_server_exceptions=False` where the question was what a browser gets). The camera
worker rows were triggered by running the real `camera_worker.run()` in a real child process
and reading its stdout, its exit code and the camera row afterwards.

Rows marked **NOT TRIGGERED** are exactly that. They are not assumed good.

**This document is a dated audit snapshot, and the rows below are the state it found.** They
are not edited when the code changes, because a row rewritten in place loses the finding that
justified the work. What changed afterwards is recorded in dated sections at the end — §7 for
the fixes made in the audit pass itself, and **§10 for everything after it**. Sections 1.2, 2
and 5 have rows §10 supersedes; each one is named there.

## Headline

| | |
|---|---|
| Failure paths enumerated | **68** |
| Pass all three tests | **34** |
| `PARTIAL` — honest, no direction | **8** |
| `FAIL` | **25** |
| of those, **silent** — nothing reaches any screen | **12** |
| Rows that could not be triggered, marked unaudited | **1** (plus six areas listed in §9) |

Of the 25 failures, **17 are one defect**: the server computed a specific, operator-facing
sentence and it reached no screen. That is why §5 exists as a section of its own.

### The single worst thing

**Anything that stops a camera worker is reported to the operator as "Camera Offline", and
the sentence naming the real fault is thrown away.**

A missing detector file, a detector that dies mid-run, a database the worker cannot reach, a
malformed `config.yaml`, ten consecutive frame failures — all of them end with
`Camera.status = OFFLINE` and the dashboard saying *"Camera Offline — Sack Count May Be
Incomplete"*. Which sends the operator to the cable, the switch and the camera. Which is
where a day was already lost.

The diagnosis exists. `model_resolve.NoModelAvailable` is a paragraph written for exactly
this person — it names the three places it looked, tells them to train or register a model,
and says why it refused to start. Measured: it reaches **stderr, as a Python traceback**, and
nothing else. The camera row moves to `OFFLINE`, the log line is `camera_worker_stopped` —
byte-identical to the line a clean, deliberate stop writes — and the screen says the camera
is offline.

That is SAC-81 exactly, one layer down, on the surface that already cost the day.

---

## 1. The camera path

### 1.1 A worker that cannot start, or dies

| # | Surface | How to trigger | What the operator sees now | Verdict | Sev |
|---|---|---|---|---|---|
| 1.1a | Camera worker · no detector weights | Empty `models/`, no active `model_versions` row, `model.active: auto`. **Measured** by running the real `run()` in a child process. | Dashboard: *"Camera Offline — Sack Count May Be Incomplete"*. Camera page: *"No picture from this camera"*. Log: `camera_worker_stopped`. The `NoModelAvailable` paragraph goes to stderr only. | **FAIL** — states a fault, names the wrong one, directs the operator to the camera when the fault is a file on the server | **P1** |
| 1.1b | Camera worker · database unreachable at startup | Stop Postgres, start a worker | Nothing at all. The crash happens before `LiveReporter` exists, so no status is written: the row keeps whatever it had, including `OK`. Only the supervisor's `camera_worker_died exitcode=1` says anything. | **FAIL** — silent; a camera can read `OK` with no worker behind it until the API's heartbeat override catches up | **P1** |
| 1.1c | Camera worker · detector dies mid-run | ONNX runtime fault on a live frame | `SYSTEM` alert *"AI unavailable on this camera: …"* raised by the pipeline → `LiveReporter.on_alert` has no mapping for `SYSTEM` → `log.warning` and return. Source closed, loop ends, status `OFFLINE`. Screen: *"Camera Offline"*. | **FAIL** — the specific sentence exists and reaches only the log | **P1** |
| 1.1d | Camera worker · N consecutive frame failures | Corrupt frames from a decoder | Same as 1.1c: *"camera worker stopped after N consecutive frame failures: …"* → log only → *"Camera Offline"* | **FAIL** | **P1** |
| 1.1e | Camera worker · `config.yaml` malformed or a key missing | Break `config.yaml` | `SettingsError` naming the file and the key. Reaches stderr. Every worker exits; every camera eventually reads `OFFLINE` with the generic sentence. | **FAIL** — the message is excellent and invisible | **P2** |
| 1.1f | Camera supervisor · camera row disappears | Delete a camera while its worker runs | `log.error("camera_missing")`, worker returns, supervisor stops restarting. Correct, and there is nothing to show — the camera is gone from the screen too. | **PASS** | — |

### 1.2 What the API computes and nothing renders

The backend builds a per-camera `banners` list for exactly this purpose. `CameraOut.banners`
and `CameraHealthOut.banners` carry it, `client.ts` declares the field, and its own comment
says it is *"built server-side so every surface says the same thing about the same camera"*.

**Nothing in the frontend renders it.** `grep banners src/` returns the type declaration and
nothing else.

| # | The sentence the server sends | What it was written to prevent | Where it goes | Verdict | Sev |
|---|---|---|---|---|---|
| 1.2a | *"Waiting for the camera to start — no video yet"* | SAC-48, whose entire point is that this is **not** an outage: the stream server answered, nothing is publishing, press start on the phone. The comment in `health.py` says an offline sentence here *"starts a hunt for a network fault"*. | Nowhere. The tile says `Offline` / `No picture`. | **FAIL** — the exact wrong-fault substitution SAC-48 exists to prevent | **P1** |
| 1.2b | *"Analysing at 2.1 fps — only 3 looks per sack, counts may be low (needs 5 fps)"* | SAC-45. A camera can be online, sharp, in focus and still be analysed too slowly to follow a dropping sack — **the count drifts down silently**. | Burned into the video overlay only. `_banners_for`'s own comment says it is *"shown … on the camera card"*. It is not. | **FAIL** — silent low count. This is the worst *class* of defect in the brief | **P1** |
| 1.2c | *"No worker is processing this camera — nothing is being counted"* | Distinguishing "the stream is down" (a cable) from "no process is decoding" (a service). The constant's own comment says *"the fix is different"*. | Nowhere, **twice over**: nothing rendered banners, and `/api/cameras` — the only camera endpoint the dashboard fetches — never built this one. It was assembled by `/api/health` alone, which no component calls. | **FAIL** | **P1** |
| 1.2d | *"Below recommended quality — accuracy not warranted"* | FS-102. An IP Webcam phone has no readable frame rate and always lands here. | Nowhere. | **FAIL** | **P2** |
| 1.2e | *"Poor Camera View — Counting Accuracy May Be Affected"* | FS-104. Lens blocked, blurred, or the camera has been knocked — which invalidates the calibrated bed. | Nowhere. `status: 'POOR_VIEW'` is treated as *connected*, so the tile shows the picture with a green **Live** dot and no caveat. | **FAIL** — a knocked camera looks healthy | **P1** |

### 1.3 Adding and testing a camera — the SAC-81 surface

| # | Surface | How to trigger | What the operator sees now | Verdict | Sev |
|---|---|---|---|---|---|
| 1.3a | `POST /api/cameras` · stream will not open | Add a camera on an unreachable address. **Measured** in `test_camera_sources.py`. | 422, `detail.detail` = the fix named first, then every candidate URL tried and how each failed. Rendered verbatim by `SetupDialogs`. | **PASS** | — |
| 1.3b | `POST /api/cameras` · address is not a URL | `rtsp://` with no host | 422 naming which part is missing | **PASS** | — |
| 1.3c | `POST /api/cameras/{id}/test` | Call the endpoint (the *Check this camera now* button that used to call it was removed on 2026-08-31) | 200 `ok:false` with the server's sentence and the candidates, rendered verbatim | **PASS** | — |
| 1.3d | `POST /api/cameras` · point does not exist | **Measured** | 422 `"area_id does not exist"` | **PARTIAL** — names the field, not what to do; unreachable from the UI, which only offers points that exist | P4 |
| 1.3e | `POST /api/cameras/{id}/calibration` · zone too small | **Measured** in `test_delete_area.py` / `test_api.py` | *"the loading zone covers 812 px² of a 1920x1080 frame — too small to contain a sack, so the camera would count nothing"* | **PASS** — a model row for the whole document | — |
| 1.3f | Camera detector chosen that is not installed | Set `detect_model` to a typo | 422 from `UnknownDetector` naming the installed detectors | **PASS** | — |
| 1.3g | `POST /api/cameras` · a **private** address that did not answer | SAC-82. Add `rtsp://192.168.1.70:554/Streaming/Channels/101` from a stack that is not on that LAN. **Measured** in `test_relay_camera.py::TestAPrivateAddressIsJudgedByTheProbeAndNotByTheString`. | 422, `error` = *"that address is on a private network and did not answer"*, `detail` = the redacted address, which range it is in, and *"Choose ‘this camera cannot be reached from the internet’"* — the RELAY option's own label in `SetupDialogs`. `attempts` carries the real dial and `relay: true` is the flag a client keys on. **Conditional on the probe having failed:** the same address on a stack that CAN open it is created as an ordinary pulled camera (`docs/LOCAL-SETUP.md` §9a), which is the deviation from the ticket's own acceptance criterion and is why this is a narrowing of 1.3a rather than a replacement for it. | **PASS** | — |

### 1.4 The camera screen

| # | Surface | How to trigger | What the operator sees now | Verdict | Sev |
|---|---|---|---|---|---|
| 1.4a | *"Count sacks on this camera"* / *"Stop counting"* fails | 500 or a refusal from `PUT /api/cameras/{id}` while a load is running | **Nothing.** `setError` writes to a state whose only renderer sits inside the *Start a load* card, which is not mounted while a load is running. No toast on this path either. The button appears to do nothing and the operator believes the change took. | **FAIL** — silent, and the belief it leaves behind is about whether this camera's tally counts | **P1** |
| 1.4b | Ticking a category fails | Refuse `PUT /api/cameras/{id}` | Toast *"People could not be changed on Dock cam"*, the tick put back to the stored value, and the server's sentence rendered under the ticks. **Checked and cleared**: the state looked unrendered like 1.4a, but the control that sets it lives inside the same card as its renderer and cannot be pressed while a load is running, so the sentence is always beside the thing that failed. | **PASS** | — |
| 1.4c | The camera list cannot be read | API down | *"The cameras could not be read: …"* plus a **Try again** button, and three distinguished cases (error / still reading / genuinely not found) | **PASS** — exemplary | — |
| 1.4d | The picture drops | Kill the relay | *"The camera stopped sending — trying again"*, and it does retry | **PASS** | — |
| 1.4e | Removing a camera fails | Refuse the DELETE | Rendered in the dialog, separate state so one sentence cannot appear twice | **PASS** | — |

---

## 2. Loads and the dashboard

| # | Surface | How to trigger | What the operator sees now | Verdict | Sev |
|---|---|---|---|---|---|
| 2a | *Start a load* is disabled | A point whose camera is offline, **or** a point with no camera at all | A greyed button and *"camera not connected"*. Two different faults with two different fixes — go and look at the camera, versus add a camera in Settings — under one sentence, and no `title` on the disabled button to say even that much. | **FAIL** — SAC-81's shape, and the operator cannot start a load | **P2** |
| 2b | `POST /api/sessions/start` · a load is already open here | **Measured** | 409 *"area already has an open session (7, ACTIVE)"* | **PARTIAL** — names the load, does not say to finish it first | P3 |
| 2c | `POST /api/areas/{id}/loads` · nothing ticked | **Measured** | 422 *"select at least one category to count — a load that counts nothing would produce an empty record while the cameras appear to be working"* | **PASS** | — |
| 2d | `POST /api/sessions/{id}/end` · already finished | **Measured** | 409 *"session is already COMPLETED"* | **PARTIAL** — no direction, but there is nothing to do; the screen re-reads | P4 |
| 2e | Correcting a load that is still running | **Measured** | 409 *"session 7 is ACTIVE; a correction can only be applied once loading has finished, because it fixes the final count and this count is still moving"* | **PASS** | — |
| 2f | A load's page cannot be read | API down | *"That load could not be read: …"* | **PASS** | — |
| 2g | The loads table refresh fails over rows already read | Refuse the second poll | Rows stay, with *"The loads could not be read: …"* above them | **PASS** — stale-with-a-warning, deliberately | — |
| 2h | Removing a loading point that still has a camera | **Measured** | 409 quoting the server verbatim: *"still has 1 camera on it (Dock cam)"* | **PASS** | — |
| 2i | The live feed goes quiet | Kill Redis; the socket stays open and mute | `CountingPill` stops calling the count current and says when the last one landed. The watchdog makes silence measurable. | **PASS** — the best-handled failure in the product | — |
| 2j | A count event cannot be written | Break the `count_events` insert | A `SYSTEM` alert row *"Event write failed — count unchanged: …"*. **The frontend consumes no alerts at all** (§5b), so: the sack was counted, the write failed, the total is low by one, and no screen says so. | **FAIL** — silent wrong count · **closed, see §10 (23 Aug 2026)** | **P1** |
| 2k | A presence sighting cannot be written | Same | Pipeline note *"a human seen on track 4 could not be recorded — the human count is low by one"*. Written to `result.notes`, which on the live path nothing persists. | **FAIL** — silent | P2 |
| 2l | A count is suppressed as a duplicate the engine thought was new | One sack moved between two trucks | `SYSTEM` alert *"… count not stored"*, **and the load's own sentence**: the suppressed count is one the engine decided and the table refused, so the total is short by it and every one of the eight surfaces says so | **FAIL** — silent · **closed, see §10 (23 Aug 2026)** | P2 |
| 2m | Timezone `TZ` is not a real timezone | `TZ=Asia/Kolkatta` | 503 *"the plant timezone TZ='Asia/Kolkatta' is not a timezone this system knows …; today's figures would be computed on the wrong day boundary, so they are not being computed at all"* | **PASS** — refuses rather than silently using UTC, which in a +05:30 yard would file a shift under the wrong day | — |
| 2n | The count sheet download | Always available | Built in the browser from data already on screen; cannot fail against the network | **PASS** | — |
| 2o | *Download clip* when the file is gone from the volume | Unmount or hand-delete the media volume; the `media_assets` row survives | `<a href download>` on `/api/media/{id}`. A 410 *"the media file is no longer on disk"* is a JSON body the browser will not show — Chromium reports a failed download with no reason. Retention deletes the row with the file, so this is the unmounted-volume and hand-deleted case, not the ordinary one. | **FAIL** — silent | P2 |

---

## 3. Storage and dependencies

| # | Surface | How to trigger | What the operator sees now | Verdict | Sev |
|---|---|---|---|---|---|
| 3a | Archive or download an archive with `object_store.enabled: true` and no MinIO credentials — **the shipped default with no `.env`** | **Measured** with `raise_server_exceptions=False`: `POST /api/sessions/1/archive` → **`500`, body `Internal Server Error`**, not even JSON | A bare 500. `build_object_store` raises `ObjectStoreError` **inside the FastAPI dependency**, before the route body runs, so `_store_or_409` — which exists to name `object_store.enabled` and both environment variables — is **unreachable code**. FSD §"Failure modes" specifies a 409 with that message. | **FAIL** — a status code where a specification requires a sentence | **P1** |
| 3b | Object store switched off cleanly (`enabled: false`) | Set it false | 409 *"object storage is not configured — set object_store.enabled in config.yaml and MINIO_ACCESS_KEY / MINIO_SECRET_KEY in the environment"* | **PASS** | — |
| 3c | MinIO unreachable during an archive | Stop MinIO | `ObjectStoreError("object store unreachable: …")` → `ArchiveError` → 502 with the reason, and a note on the session record | **PASS** | — |
| 3d | MinIO returns a short write | **NOT TRIGGERED** — needs a MinIO that truncates | Source reads back the stored size and refuses: *"stored N bytes of M — the object is truncated"* | **unaudited** | — |
| 3e | No archive has been made yet | **Measured** | 404 *"no archive has been stored for session 7 — POST /api/sessions/7/archive to create one"* | **PASS** | — |
| 3f | Media volume cannot be measured | `chmod 000` the media root | `GET /api/storage` → 503 `{error: "the media volume could not be measured", media_root, reason}` — deliberately not a 500, so the Settings badge is not frozen at its last good value | **PASS** | — |
| 3g | Disk at the STOP threshold | Fill the volume past `stop_pct` | 507 *"Storage is full — uploads are stopped until space is freed. Counting continues."* | **PASS** | — |
| 3h | Postgres down · API read | Stop Postgres | `GET /api/health` reports `db: false`. Every other endpoint 500s, and the screens say *"The loads could not be read: 500 Internal Server Error"*. Nothing says the database is down, and **nothing renders `/api/health` at all** (§5a). | **FAIL** — the one field that names this fault is fetched by nobody | **P2** |
| 3i | Redis down · API | Stop Redis | `health.redis: false` (§5a: unrendered). The websocket connects, then the pump reports the bus unresponsive and closes; the client reconnects and `CountingPill` marks the counts stale. | **PARTIAL** — staleness is honest, the cause is not named | P2 |
| 3j | Redis down · MJPEG relay | Stop Redis, open a camera | The generator raises after the 200 has been sent. The response body ends; Chromium fires no `error` for a stream that already decoded a frame, so the last frame stays. The camera-status poll is what eventually takes it down. | **PARTIAL** — covered by another mechanism, says nothing itself | P3 |
| 3k | Redis down · worker publishing | Stop Redis | `LiveReporter._safe` swallows to `log.debug`. Counting continues and is durable, which is right; the live view simply stops. | **PARTIAL** | P3 |
| 3l | Redis down · `POST /api/sessions/{id}/end` | Stop Redis, finish a load | The button succeeds; the assignment announcement is logged as a warning. Deliberate — the committer refuses a closed session anyway. | **PASS** | — |
| 3m | API process not running at all | Stop the backend | Every screen shows the browser's own network wording — *"The loads could not be read: Failed to fetch"* in Chromium, different text in Firefox. It is not a sentence a mill can act on and it does not say the backend is down. | **FAIL** — every screen, every read | **P2** |

---

## 4. The upload path

**No screen consumes any of this.** `api.uploads`, `api.upload`, `api.uploadFile` and
`api.cancelUpload` exist in `client.ts` and no component calls them; there is no Uploads
page. These rows therefore audit the **API response**, which is what a caller gets, and are
capped at P3 because no operator is in front of them.

| # | Surface | How to trigger | What the caller sees now | Verdict | Sev |
|---|---|---|---|---|---|
| 4a | A `.txt` file | **Measured** | 422 `{"error": "Unsupported format — allowed: MP4, MKV, AVI, MOV (H.264/H.265)"}` | **PASS** | — |
| 4b | An `.mp4` that is not a video | **Measured** | 422 `{"error": "File is corrupt or unreadable", "probe": {...}}` | **PASS** | — |
| 4c | Audio-only container | Export a video-less MKV | 422 *"No video stream found"* — deliberately distinct from 4b, because the two send somebody to different places | **PASS** | — |
| 4d | Over 2 GB | Stream a larger file | 413 *"File exceeds the 2 GB limit"*, aborted mid-stream with the partial file removed | **PASS** | — |
| 4e | A resolution / frame-rate / duration bomb | 16k frames, 1000 fps metadata | 422 naming the bound **and the measurement**: *"Video resolution 16384x16384 exceeds the 7680x4320 limit."* | **PASS** | — |
| 4f | Camera id that does not exist | **Measured** | 422 *"That camera does not exist. Pick one from the list, or leave it unset."* | **PASS** — refused rather than silently analysed with whole-frame settings | — |
| 4g | Too many uploads at once | Queue past `max_concurrent` | 429 *"Too many uploads are already being processed. Wait for one to finish."* | **PASS** | — |
| 4h | Disk full | Past `stop_pct` | 507 *"Storage is full — uploads are stopped until space is freed. Counting continues."* | **PASS** | — |
| 4i | **Storage write fails mid-upload** | `ENOSPC` while streaming to disk | Server sends 500 `detail: "could not store the upload: [Errno 28] No space left on device"` — a **string** `detail`. `api.uploadFile` only looks for `detail.error`, so a string is discarded and the caller gets *"500 Internal Server Error"*. **This is SAC-81's exact shape in a second copy of the parse.** | **FAIL** — the specific diagnosis is destroyed at the door | P3 |
| 4j | The analysis crashes midway | Feed a file that breaks the decoder | `Upload.error = "Analysis failed: <python exception>"`, status `FAILED`, and the partial session kept and marked | **PARTIAL** — honest, but the sentence is a Python exception and there is no direction | P3 |
| 4k | The stored file has vanished before analysis | Delete it from `media/uploads` | `Upload.error = "The uploaded file is no longer on disk."` | **PARTIAL** — no direction | P3 |
| 4l | An upload is cancelled | Press cancel | Status `CANCELLED`, the partial session kept and labelled, and the status test is in the `WHERE` clause so a race cannot resurrect it | **PASS** | — |
| 4m | Preview of a queued upload | Open the preview before the worker starts | The relay waits 20 s rather than 5, so a queued upload does not look like a dead one | **PASS** | — |
| 4n | Redis down during a preview | Stop Redis | The generator raises after the 200; the `<img>` keeps its last frame or shows nothing. No message. | **FAIL** — silent, no surface | P3 |

---

## 5. Whole surfaces the API serves and no screen reads

Not individual messages — whole diagnostic channels that exist end-to-end on the wire and
have no consumer. Recorded because §1.2, 2j and 3h all reduce to one of these.

| # | Channel | What is on it | Consumers in `src/` | Sev |
|---|---|---|---|---|
| 5a | `GET /api/health` | `db`, `redis`, per-service and per-camera worker liveness, the active model, the bring-up flag, and every camera's banners | **none** | P2 |
| 5b | `GET /api/alerts`, and `SessionDetail.alerts` | Every `SYSTEM` write failure, every counting uncertainty (the FS-604 review queue), camera outage periods, clock skew, and the storage alert | **none** | P1 for 2j; the queue itself needs a screen and is out of an audit's scope |
| 5c | `GET /api/storage` | The storage meter and its `WARN`/`ALERT`/`STOP` level | **none** | P3 |
| 5d | `SessionDetail.gaps` | Which windows of a load went unwatched | **none** — though the boolean `has_unverified_gap` beside it *is* rendered, as a sentence and a pill | P3 |

`camera.banners` (§1.2) is the fifth and the worst, and is listed there rather than here
because each of its five sentences is a distinct wrong-fault substitution.

---

## 6. Rows that pass, kept on purpose

Not padding. These are the shapes the fixes were modelled on, and the reason the codebase
scores as well as it does on the read paths.

* **`useFetch`'s three rules.** A failed refetch keeps the data and shows the error beside
  it; a late reply cannot overwrite a newer one; and data is dropped when the *question*
  changes but kept when only the *answer* is refreshed. That last distinction is why
  `/loads/7` → `/loads/8` no longer shows load 7's figures under load 8's heading.
* **`EmptyBecause`.** Three states — could not be read, still reading, genuinely empty — in
  one component, so no list in the product can render an error as emptiness.
* **`null` is never `0`.** `duration_s`, `avg_per_load`, `analysis_fps`, `busiest_area`,
  `final_count` are all nullable precisely because a zero and an unknown are opposite
  claims, and each is rendered in words.
* **The counting-region notes.** A count of nothing and a count that had nowhere to happen
  used to reach the screen in identical words. The server now decides which happened and
  writes the sentence; `Caveats.tsx` renders it verbatim.
* **`storage_verdict` has one ladder.** The endpoint, the retention worker and the upload
  guard all consult it, after two mutations of a duplicate copy survived the whole suite.

---

## 7. Fixed in this pass

Seven fixes, each with tests, each mutation-verified. `backend/tests/test_failure_messages.py`
and `frontend/src/__tests__/failure-messages.test.tsx` hold them.

| # | Fix | FS |
|---|---|---|
| 1.2a–e | **The camera's banners are rendered** — on the camera's own page, verbatim (`components/CameraBanners.tsx`, mounted at `pages/CameraDetail.tsx:356` and nowhere else in `frontend/src/`, measured 2026-09-06). Five server-side diagnoses that reached nobody now reach that screen. *~~on the grid tile and on the camera's own page~~ — **RETIRED 2026-09-06 (SAC-145):** 2026-08-31 took them off the grid at the owner's request; `CameraTile.tsx` does not import the component.* | FS-104 |
| 1.1a–e | **A worker that cannot start, or that dies, records why.** `LiveReporter.set_fault` writes the sentence to `system_state` (the same mechanism SAC-48 used for "waiting"), `run()` gained the `except Exception` it never had, and the API renders that sentence **in place of** the generic offline one — because "Camera Offline" is a false claim about a camera that is sitting there perfectly reachable. Cleared once a worker starts, so a fault does not outlive its repair. | FS-104 |
| 1.2c | **`/api/cameras` now builds the no-worker sentence too.** It was only ever built by `/api/health`, which nothing in the dashboard fetches — so the one banner distinguishing a stopped service from a pulled cable could not reach a screen even once the banners were rendered. It joins the offline sentence rather than replacing it: the two do not contradict each other, and FS-104's wording is only displaced by a sentence that makes it untrue. | FS-104 |
| 3a | **Object storage enabled without credentials answers the specified 409**, naming both variables and both ways out, instead of a bare 500. | FS-1301 |
| 1.4a | The camera screen's *count sacks* toggle reports its own failure — a toast for what did not happen, and the server's reason in the card that is mounted whether or not a load is running. | FS-101 |
| 2a | *Start a load* says **which of three** reasons it is disabled, and what to do about each (`yard.ts`'s `cannotStartHere`). | FS-405 |
| 3m | A backend that is not answering produces a sentence instead of the browser's `Failed to fetch` — including the fact that counting itself is probably still running, which is the half nobody would guess. | FS-802 |
| 4i | `uploadFile` reads a string `detail` — the second copy of the SAC-81 parse, with the bug still in it. | FS-802 |

### Mutation verification

Each fix was broken, the suite run, and the fix restored. Two mutations survived the first
pass and are recorded here rather than hidden — both were vacuous tests, and both were
closed:

* **`reporter.clear_fault()` deleted from `run()`** — every test still passed, because the
  test called `clear_fault` directly and so described the method rather than testing that
  anything used it. `run()` is `# pragma: no cover`, so only a process test can cover the
  wiring. Now 2 tests fail.
* **`no_worker=False` wired into `list_cameras`** — every test still passed, because the one
  test of that endpoint had a fault set, and a fault replaces the offline sentence, which
  makes whether the no-worker one was built unobservable. Now 1 test fails.

## 8. Left undone, and why

* **5b, the alert queue (P1 for row 2j).** A failed count write raises an alert row and no
  screen reads it. Closing it properly means a review screen — FS-604 — which is a feature,
  not an audit fix. The narrower half of it (say on the load's own page that a count write
  failed) needs a field on `SessionSummary` and a migration. Both are bigger than this pass.
* **2j/2k/2l at the source.** These are the same defect as 5b from the other end.
* **2o, the clip download.** Fixing it properly means fetching the file and reading the
  error body rather than handing the URL to the browser, which changes how large downloads
  behave. Worth doing deliberately, not in an audit.
* **3h, naming Postgres as the cause on screen.** The honest fix is rendering `/api/health`
  (5a), which is a new panel.
* **4j/4k wording.** No screen consumes them; rewording an API string nobody reads is
  motion, not progress.
* **Everything in §4 below P3.**

Two things were investigated, found not to be defects, and left alone. Both are recorded
because "looks wrong, is deliberate" is worth writing down once:

* **Row 1.4b** — a camera's category ticks. The failure state looked unrendered in the same
  way 1.4a was, but the control that sets it lives inside the card that renders it and cannot
  be reached while a load is running. The sentence is always beside the thing that failed.
* **`/api/health` reporting a dead worker's last analysis rate** while `/api/cameras`
  withholds it. That asymmetry is a documented decision with a test pinning it: health is the
  diagnostic surface and the last rate a worker managed is what somebody investigating wants;
  the operator surface withholds it because a stale reading presented as current is a
  measurement nobody took. A change to "tidy up the inconsistency" was written, found to
  contradict that test, and reverted.

## 9. What could not be triggered here

Marked unaudited rather than assumed good.

* **A real camera.** No camera on this host. The camera-source paths were audited through
  `test_camera_sources.py`'s recorded failures and by reading the resolver, not by unplugging
  anything. The deployed VM has a real camera publishing to it and was deliberately not
  touched.
* **MinIO.** Not running here. 3c and 3d are read from source, and 3c's wrapping is covered
  by `test_session_archive.py`.
* **A GPU path.** CPU-only host.
* **A truncated object-store write (3d).**
* **`ENOSPC` on the media volume (4i's server half).** The client half of 4i was triggered
  directly against the parse.
* **The browser-level rows** (2o, 3j, 4n) were reasoned from the measured Chromium
  behaviour already recorded in `CameraPicture.tsx` and `live.py`, not re-measured.

---

## 10. After the audit — dated changes

§7 records what the audit pass itself fixed. This section records what happened to these rows
**afterwards**, newest first. The rows above are left as the audit found them: a row rewritten
in place destroys the evidence that justified the work, and a reader six months from now
cannot tell an audit finding from a later edit.

### 6 September 2026 — SAC-94: the alert ROW is reconciled too, not only the sentence

The 23 August entry below says of a retry that recovers a lost sack: *"the API's sentence is
reconciled against `count_events` at read time: an outstanding row whose sack is durably stored
is a recovered one, whatever the bookkeeping says."* That closed the number an operator reads on
the load. It did not touch **the row**, and
the row is what `GET /api/alerts` serves: `AlertOut.message` and `AlertOut.extra` are the stored
columns, so the FS-604 unreviewed set went on describing a stored sack as a lost one while the
load's own page said the total was whole. One load, two answers, from two endpoints of one API.

`EventCommitter._resolve_system_alert` is the writer that should have stamped it, and it is a
best-effort second transaction after the count commits — a worker that dies between the two, or
a database that accepts the count insert and refuses the alert UPDATE moments later, leaves
`extra["resolved_at"]` absent for ever.

So the answer the read path derives per request is now written back onto the row on restart,
beside the FS-1101 counter rebuild and from the same event log, by the same join
(`services/events.py::reconcile_count_write_alerts`, called from `recovery.recover_on_start`).
Three properties are the point of it, and each has a test that fails without it:

* **Only a sack proved durable is stamped.** Another truck's stored write, another crossing's,
  and a row that carries no sack identity at all are all left outstanding. Clearing one of those
  would drop a sack from a total with nothing on screen to say so.
* **It cannot cost a counter rebuild.** The sweep runs in its own transaction after the rebuild
  has committed, and a sweep that fails — the read refused, or the COMMIT of its own stamps
  refused, which is the same flapping database this entry opens with — stamps nothing, reports
  nothing and is logged rather than raised: the line is `count_write_alerts_unreconciled`. A
  service does not fail to start over bookkeeping.
* **It is idempotent.** A second start stamps nothing further and appends no second suffix.

Read-time reconciliation stays: between a count landing and the next restart the row is still
wrong, and the load's page must not be. `RecoveryReport.alerts_reconciled` carries the number of
stamps that *committed* — it is assigned after the sweep's commit, never before — into
`recovery_complete`, and into the `startup_recovery` line both the session manager and the
catch-up worker log on start.

**What this does NOT do**, and what is therefore retired here:

> *"Not fixed here, and not by widening this sentence either — separating the two counts is
> reconciliation work and belongs with SAC-94, which already owns the FS-604 row that this
> channel and the queue can disagree about."* — 23 August 2026 (later), below.

**RETIRED 6 September 2026.** SAC-94 shipped and separates nothing. It touches only whether a
row still claims its sack is lost, never what kind of thing the row is about, so the entry
below — the table, the measured identity, and the reasoning for the floor — describes the
behaviour exactly as it still is. Only the sentence assigning that work to SAC-94 is withdrawn:
the work is unowned again.

Also unchanged: the FS-604 unreviewed set still has **no screen**. `useUnreviewedAlerts` is
exported from `frontend/src/hooks/useAlerts.ts` and nothing calls it — §7 of
`docs/TROUBLESHOOTING.md` holds that marker, and it holds after this change. What SAC-94 fixes
is what the API says about the row, so that the queue is right on the day it gets a reader.

### 23 August 2026 (later) — a lost presence sighting turns a load's sack figure into a floor

Recorded because it is user-visible, it is not what any row above describes, and nobody had
written it down. **It is not a defect and is deliberately not fixed** — the direction is the
conservative one — but the wording it produces says more than the reader will take it to mean.

`count_integrity`'s sentence is about **sacks**. The alert row it reads is written by
`EventCommitter._raise_system_alert` for *any* count-write failure, and that includes the
HUMAN/VEHICLE/ANIMAL presence events of row 2k's surface, which go through the same committer.
A presence sighting has no truck behind it, so `CameraPipeline._presence_draft` passes no
`vehicle_key` and the alert row carries `extra["vehicle_key"] = None`. That row still names a
sack-shaped identity, but one that cannot be told apart from another crossing of the same
track — so it is counted, and it makes the whole answer a floor:

| Rows outstanding on the load | `Outstanding` | The sentence every surface prints |
|---|---|---|
| one lost sack, identity written | `sacks=1, exact=True` | *"A sack counted on this load could not be saved, so this total may be lower than what was counted."* |
| that sack **plus a failed presence write** | `sacks=2, exact=False` | *"At least 2 sacks counted on this load could not be saved, and the record does not say how many."* |

Measured, not argued: the presence row's identity is
`(1, 'HUMAN', 9, None, '2026-08-14T10:00:00+00:00')` and `is_discriminating` is `False`.

So one lost sack and one lost person read as *"At least 2 sacks"*. The figure is a floor and a
floor never understates a shortfall, which is why it stands: forcing it back to an exact count
is review Mo1's defect reintroduced, and the surfaces that print it are the ones that go to the
weighbridge. What it is not is precise about *what* was lost. The honest reading of that
sentence today is "at least two counted things on this load were not saved, and at least one of
them was a sack".

Not fixed here, and not by widening this sentence either — separating the two counts is
reconciliation work and belongs with SAC-94, which already owns the FS-604 row that this
channel and the queue can disagree about.

### 23 August 2026 — row 2j is closed, and §1.2 and §5 are superseded

**Row 2j (P1, the single worst thing left): closed.** *"A count event cannot be written"* — the
sack was counted, the write failed, the total was low by one, and no screen said so.

Three surfaces now carry it, because `GET /api/alerts` and `SessionDetail.alerts` had served
the fact all along and nothing in `frontend/src/` had fetched either:

| What | Where |
|---|---|
| A sentence on the load, derived from its outstanding count-write alerts | `app/services/count_integrity.py` → `SessionSummary.count_integrity` |
| The FS-602 banner strip, on `active=true` | `components/AlertBanners.tsx`, `pages/Dashboard.tsx` |
| The FS-604 review queue at `/alerts`, with the four filters and *Mark reviewed* | `pages/Alerts.tsx`, `hooks/useAlerts.ts` |

**Every surface that prints a load's total carries the sentence**, and that list is written
down in `Caveats.tsx` with a test asserting it against the components: the loads table, the
load's own page, the **downloaded count sheet**, the camera screen, the dashboard's live card,
the Loads running card, the Finish dialog and the camera grid tile. The count sheet is called
out because it is the one surface that leaves the building — printed, carried to the
weighbridge, read hours later by somebody who cannot go back and look — and it was the surface
that had no caveat while the header of `Caveats.tsx` asserted it did.

**Two defects in the first version of that work, found by independent review and fixed here
(SAC-91).** Both are worth recording, because both turned a *silent* wrong count into a
*stated* one that was wrong in a new way, which is not an improvement:

* **The sentence counted alert rows, not sacks.** `SackPipeline._drain_retry_queue`
  re-attempts every queued draft once per frame and each failure wrote another row, so one
  lost sack said *"5 sacks counted on this load could not be saved"* — measured, and measured
  again on the pilot database as six rows inside 69 seconds on one session. `extra["track_id"]`
  now identifies the sack, `_raise_system_alert` coalesces onto that identity (the FS-304
  dedup quadruple) and counts attempts on the row, and the sentence counts **distinct sacks**.
  Where a row cannot say which sack — rows written before `extra` existed are in deployed
  databases now, with `extra` NULL — the sentence gives a floor and says the record does not
  settle how many, rather than counting rows.
* **A retry that succeeded left the load flagged for ever**, over a total that was by then
  correct. `EventCommitter` now stamps `extra["resolved_at"]` when the count becomes durable
  (on `committed`, and on a `duplicate` whose stored row is proved to be **this** sack), and
  the sentence is derived from what is **outstanding** rather than from what ever failed. The
  row stays in the FS-604 queue with its resolution on it, because FS-604 says nothing
  auto-expires and a write that failed and recovered is an episode a reviewer should see.

  The qualification on `duplicate` is not a detail — see 2l below. And because a stamp written
  by a best-effort second transaction can simply not be written at all, the API's sentence is
  reconciled against `count_events` at read time: an outstanding row whose sack is durably
  stored is a recovered one, whatever the bookkeeping says. The surface reads the count, not a
  description of the count.

**Rows above that this supersedes:**

* **§1.2's heading** — *"Nothing in the frontend renders it… `grep banners src/` returns the
  type declaration and nothing else"* — has been false since `b32abef` and `68058ac`
  (22–23 August 2026). All five sentences 1.2a–e reach the screen, and §7 already records the
  fix. The heading is the stale part, not the table. *~~on the grid tile and the camera's own
  page~~ — **RETIRED 2026-09-06 (SAC-145):** true when written, false since 2026-08-31. They
  reach the camera's own page only (`pages/CameraDetail.tsx:356`); the grid tile carries the
  name, the loading point and the Offline/Live mark.*
* **§5b** — *"`GET /api/alerts`, and `SessionDetail.alerts` · Consumers in `src/`: **none**"* —
  is superseded by this section. Both have consumers, and the queue §5b called out as needing
  a screen of its own has one.
* **§5's framing sentence** — *"whole diagnostic channels that exist end-to-end on the wire and
  have no consumer"* — still holds for 5a, 5c and 5d, which are unchanged and still have none.
* **§8's first two bullets** (*"5b, the alert queue (P1 for row 2j)"* and *"2j/2k/2l at the
  source"*) are closed for 2j **and now for 2l**. **2k is not**: a presence sighting that
  cannot be written still goes to `result.notes`, which nothing on the live path persists.

  **2l's earlier declination described the opposite failure and is withdrawn.** It read:
  *"`count_integrity` recognises the count-write fault only, deliberately, so a load is never
  told its total is short because a sack was counted twice."* A sack counted twice is an
  over-count, and 2l is not that. 2l is a count the engine decided and the table **refused**:
  `pipeline.py` says of that answer that it "drops a real count. Never treated as benign", so
  the total is too LOW by it, which is precisely what this channel is for. The sentence was
  written about a fault in the other direction and then used to decline a fault in this one.

  The same confusion had produced a live defect on the write side, found by round two of the
  review (B1): `EventCommitter` treated a `duplicate` as proof the count was stored, cleared
  the load's short-count flag on it, and a load short by two read clean on all eight surfaces.
  It is closed by asking the stored row **which sack it is** — the table's key is `(session,
  camera, track, type)` and the engine's is `(track, vehicle, type)`, and the difference is
  exactly one sack moved between two trucks. A duplicate that belongs to a different sack now
  raises the count-write alert instead of clearing one, which is what closes 2l as a
  by-product: the fault already wrote a SYSTEM row that no load sentence claimed, and now the
  load says its total is short.

**Not closed, and not attempted here:** 2o (the clip download), 3h (naming Postgres on
screen), 5a, 5c and 5d. §8's reasoning for each still stands.

## 11. Added 23 August 2026 — the operator scripts, which this document had never covered

**Appended rather than folded into the sections above.** Everything before this line is one
measurement pass with its own date and its own method statement (§"How this was measured"); a
later finding edited into it would make that pass look like it had found something it did not.
So this is a section, and it says when.

**The gap it fills: §1 is called "The camera path" and stops at the API.** It never covered
`ops/find-camera.*` or `ops/push-camera.*`, which are the first things an operator runs and the
only things they run before anything works. A tool that says *"Nothing answered on
192.168.137.1-254"* when the camera is fine is a wrong answer stated confidently — the exact
standard §"The standard" sets — and it went unaudited because the audit's scope was drawn
around the product rather than around what an operator meets.

Every row below was **triggered**, on both twins where both have the path, and the text is what
came back. The `.sh` was run under `bash`; the `.ps1` under PowerShell 7.4.6. Both accept a
fixed ARP table through `SACK_FAKE_ARP_TABLE` and a fixed set of host addresses through
`SACK_FAKE_HOST_IP`, and both announce loudly on **stdout and stderr** when either hook is set,
so a run redirected to a file cannot hide that the numbers are not real.

| | condition | what the operator sees | verdict |
|---|---|---|---|
| **10a** | this machine is on more than one range, and no `--subnet` given | `X  This machine is on 2 ranges, and only you know which one the camera is on.` then *"Nothing here can tell them apart — a counting server usually has one leg on the camera network and one on the office network"*, then one ready-to-run command per range | *measured, both twins.* Refuses rather than guessing. The alternative — deriving from the default route — would pick the office leg and report the camera missing |
| **10b** | no sweepable address on this machine | `X  This machine has no ordinary IPv4 address, so there is no range to sweep.` then how to check, then how to name the range by hand | *measured, both twins.* Loopback, link-local, `0.x` and multicast are all excluded, so a DHCP failure reads as a DHCP failure |
| **10c** | no way to *read* this machine's addresses | `X  None of 'ip', 'hostname' or 'ifconfig' is available, so this machine cannot` / `X  be asked which range it is on. That is not the same as having no address.` | *measured on the `.sh`* by running it with a `PATH` holding everything except the three readers. **This row exists because the first version reported it as 10b** — a claim the tool had no evidence for, on a host that has an address and no tool to read it with |
| **10d** | `--subnet` / `-Subnet` given with an empty value | `X  --subnet was given an empty value.` / `Omit --subnet entirely to derive it from this machine.` | *measured, both twins.* `--subnet "$CAMERA_SUBNET"` with that variable unset is the shape this arrives in; deriving instead would sweep a range the operator never saw named |
| **10e** | a typo in the MAC | `X  '0a:1b:2c:3d:4e:5G' is not a MAC address.` and the accepted spellings | *measured, both twins.* A typo is refused, never silently repaired — an earlier version stripped the bad character and found a **different device**, reporting it with exit 0 |
| **10f** | one hardware address on two or more addresses, none marked current | `CAUTION: 3 addresses in the ARP table carry this hardware address, and` / `arp -a does not say which is current. The one above is a guess between:` then each address, then `arp -d *` | *measured on the `.ps1`* (Windows `arp -a` has no freshness column, so every duplicate is a tie there) and on the `.sh` with all rows STALE. The `.sh` stays **silent** when `ip neigh` marks one REACHABLE, because then it is not a guess |
| **10g** | nothing answered, and the range was **derived** | `That range came from this machine's own address, so it is the right range and nothing on it answered.` | *measured.* Distinct from 10h on purpose |
| **10h** | nothing answered, and the range was **named by the operator** | `You named that range. If the camera is on a different one, this sweep could not have seen it — omit --subnet and this machine's own range is used.` | *measured.* Two failures that look identical and have opposite remedies; sending the 10g operator to re-check a number they never typed wastes the trip |

### The row that is a missing message rather than a wrong one

| | condition | what the operator sees | verdict |
|---|---|---|---|
| **10i** | the `ingest` profile is started with `ops/mediamtx.yml` absent | **nothing.** `docker compose --profile ingest config -q` exits **0** | ***measured, and it is a defect — SAC-93.*** `${VAR:?}` fires only on unset-or-empty and `.env.example` ships non-empty placeholders, so the guard is inert on the documented path. Docker then creates a **directory** where the config should be and mediamtx boots on built-in defaults: **no publish password on port 1935.** A refusal belongs here and there is none |

10i is the shape this document exists to find, arriving from the opposite direction: not a
message that says the wrong thing, but a **silence where a refusal was believed to be**. It was
recorded as a passing check in a separate audit precisely because the check exits 0.

### What is still not covered

* **`ops/push-camera.*` failure text is not audited.** The default-value refusals are tested,
  but the relay's own failure paths — a rejected publish, a dropped connection mid-stream, a
  wrong stream path — are not, and needing a real ingest server plus a real camera is why.
* **Neither twin has run on the platform it is for.** The `.sh` has never run on macOS and the
  `.ps1` has never run on Windows; PowerShell 7.4.6 on Linux exercises the parser and the
  control flow, not `arp -a` or `Get-NetAdapterStatistics`. Every macOS branch is marked
  `# UNVERIFIED (macOS)` at the line.
* **The sweep itself.** This host has no `ping`, so no address was ever swept from it. What is
  audited is the parsing of captured real output, not the commands that produce it.
* **Two messages changed on branches still under review** and are deliberately absent here
  rather than recorded as shipped: the camera-kind refusal on PR #22, and the troubleshooting
  guide's Redis-outage tells on PR #24. A message that has not been merged has not shipped, and
  this document records what an operator meets.
