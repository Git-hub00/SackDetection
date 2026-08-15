# SAC-18 · independent review round 1 — CHANGES REQUESTED

**Commit reviewed:** `ac1a392` · **Reviewer:** independent agent (did not author this code)
**Scope:** `frontend/src/pages/{Live,Grid,SessionDetail,Settings,Uploads}.tsx`,
`frontend/src/components/{common,CameraTile,CalibrationEditor}.tsx`,
`frontend/src/api/client.ts`, `frontend/src/hooks/useFetch.ts`,
`frontend/src/__tests__/dashboard.test.tsx`.
Out of scope per the brief and not re-reported: `App.tsx`'s banner strip and nav badge,
`CameraTile`'s frozen-frame capture ordering, `History.tsx`'s gap flag and corrected figure,
`Alerts.tsx`'s partial-clip caveat.

Baseline as found: **32 frontend tests green, `tsc --noEmit` clean.** Tree left clean —
the proof file was copied in, run, and removed.

**Verdict: BLOCK.** Two blockers, eight majors, fifteen minors.

The screens are careful about the caveats they *know* they are showing: the correction never
replaces the AI net, the gap band is loud, `ClipCaveat` reads all four provenance values,
`useFetch` genuinely keeps stale data beside an error. The two blockers are both cases where the
mechanism that would have raised doubt asks a question that cannot answer the one being posed —
Live asks the *socket* whether its figures are current, and Session detail asks which model is
active *now* to caveat a count made months ago.

Every finding below is reproduced by a passing assertion in
`.../scratchpad/SAC-18-proof.test.tsx` (12 cases; drop into `frontend/src/__tests__/` and run
`npx vitest run SAC-18-proof`). Nothing here is speculation.

---

## Blockers

### B1 — The Live screen never asks again: a frozen count and a green dot for a dead camera, with no stale marker

**File:** `frontend/src/pages/Live.tsx:52-100` (no `useInterval`),
`frontend/src/ws/LiveContext.tsx:79`

Live is the only screen in the build with no fallback poll. `Grid` re-reads cameras and health
every 15 s and says why — *"A camera that stops publishing may not generate a status message at
all… Belt and braces on purpose"* (`Grid.tsx:37-42`). `Uploads` polls every 3 s. `App` polls every
30 s. `Live` refetches only on a socket **reconnect** (`resyncKey`) or on an inbound `count` /
`session` / `camera` push. So Live's entire freshness guarantee is *push delivery*, and its only
staleness signal is `StaleBadge`, which reads the socket's **transport** state. A socket that is
open but delivering nothing is indistinguishable from a healthy one.

That is not a hypothetical state. Four routes to it, the first needing no bug at all:

1. **A hung camera worker.** The no-worker override is computed per request from the Redis
   heartbeat (`system.py:130-146` in `list_cameras`). A worker that stops beating without dying
   never writes `Camera.status`, so **no `camera` push is emitted** — the only thing that would
   make Live re-read. `GET /api/cameras` would answer `OFFLINE`; Live never asks.
2. `live.py:129-150`: `_pump` (the Redis subscriber) is a separate task from the
   `while True: await socket.receive_text()` loop that holds the socket open. A Redis blip raises
   inside `_pump`, that task dies, and the client's own 20 s keepalive keeps feeding the read
   loop. The socket stays `open` forever and carries nothing.
3. A publish failure on the worker side (the established pattern in this codebase is
   `log.warning` and continue) — the count commits durably and is never pushed.
4. nginx sits in front (TDD §4) and can hold a WebSocket open past the upstream.

**What the operator sees.** Net **40**, badge **ACTIVE**, camera dot **OK**, a live-looking
`<img>`, no stale badge, no error. `Duration` and `Last activity` are frozen too, because nothing
re-renders. Meanwhile the durable count has moved on and nobody is decoding that camera.

The signal that would fix this is already on the wire and is thrown away: `_pump` emits
`{"t":"ping"}` every 30 s of idle, and `LiveContext.tsx:79` is `if (message.t === 'ping') return`.
The push path publishes its own liveness and the client discards it.

**Evidence** (`B1 — Live has no fallback poll`), with `/api/health` reporting the camera `OFFLINE`
with the banner *"No worker is processing this camera — nothing is being counted"*:

```
Live: camera/session fetches before=4 after 120s=4
  tile still reads "OK" · no "Camera offline" · no /stale/i text anywhere
Grid: camera fetches before=2 after 40s=4        (for contrast)
```

**Suggested fix.** Give Live the same `useInterval` Grid has (cameras + sessions, 10–15 s), and
make staleness mean "no data has arrived", not "the TCP connection is up": track the last
`ping`/message timestamp in `LiveContext` and drive `StaleBadge` off it (>90 s with no frame from
a socket that claims to be open is a dead push path). The transport state alone cannot carry this.

---

### B2 — Session detail attributes every count to whichever model is active today, so a bring-up count is shown as production truth

**File:** `frontend/src/pages/SessionDetail.tsx:58` and `:86`,
`backend/app/api/routers/sessions.py:207-209`

`SessionDetail` renders the two things that qualify a historical count:

```jsx
<BringUpBanner active={row.bring_up_model} />
<Item label="Model version">{row.model_version_name ?? '— (none registered)'}</Item>
```

with the comment *"Which model produced the count. A dispute six months later is unanswerable
without it."* Both come from:

```python
model = db.get(ModelVersion, row.model_version_id) if row.model_version_id else active_model(db)
```

`grep -rn "model_version_id" backend/app` returns **only that read and the column definition**.
Nothing anywhere writes `sessions.model_version_id`. It is NULL on every row, so the fallback is
the only branch that ever executes, and the fallback is *the model that is active right now*.

Consequences, both directions:

* A session counted during bring-up, opened after a validated model is activated, shows **no
  bring-up banner** and names the **validated** model as the one that produced the count. This is
  precisely "a bring-up-model count shown as production truth", and Session detail is the screen
  an operator opens when a count is disputed at the gate.
* The converse over-warns: a session counted by a validated model shows the bring-up banner if
  anyone later activates an unvalidated one.

The shell's banner does not cover the gap either: `App.tsx:124` renders
`BringUpBanner active={bringUp}`, and `bringUp` comes from the socket `hello`, which is also
"is the model active *now* unvalidated". **Both** bring-up surfaces on this dashboard answer the
same present-tense question. Neither answers "was this count produced by an unvalidated model",
which is the only question that matters on a historical session — the one place the caveat is
load-bearing.

The label is worse than the missing banner, because it is confidently wrong: it names a specific
model version as the producer of a count that model never saw.

**Evidence.** The grep above is the whole proof — the branch that would make the field correct is
unreachable. `SessionRow.model_version_id` exists (`tables.py:120-122`) and is never assigned.

**Suggested fix.** Stamp `sessions.model_version_id` when a session opens (the worker knows the
engine it loaded; `session_manager`/`upload_worker_main` are the two open paths), and drop the
`active_model` fallback in favour of an explicit "— (not recorded)" so an unstamped legacy row
reads as unknown rather than as today's model. On the frontend, `bring_up_model` on a
`SessionDetail` should be documented as *the model that produced this count* so the field cannot
be re-wired to the live flag again.

---

## Majors

### M1 — Settings says an uncalibrated camera "counts nothing yet". It counts the whole frame.

**File:** `frontend/src/pages/Settings.tsx:273-275`,
`backend/app/vision/camera_worker.py:94-111`, `backend/app/vision/pipeline.py:171-175`

```jsx
{camera.calibration ? 'calibrated' : 'not calibrated — counts nothing yet'}
```

`Calibration.contains()` returns `True` for an empty polygon — *"uncalibrated camera monitors the
whole frame"* — and `_calibration` gives an uncalibrated camera an empty zone with a 0.35–0.95
bed band. Its docstring even names the UI as the compensating control: *"it counts — and the
Settings screen says 'not calibrated' so the operator knows to fix it."* The Settings screen does
not say that; it says the opposite of what the pipeline does.

The operator reading "counts nothing yet" concludes any number they see must come from a
configured camera. With one primary per area it comes from *this* one — counting with FS-103's
loading-zone filter switched off, which is exactly the configuration that counts a sack crossing
anywhere in view. Styled `text-slate-500`, the dimmest colour on the row, next to the neutral
metadata.

**Fix.** `not calibrated — counting the whole frame; accuracy not warranted until a zone is drawn`
(and make it a warning colour). Or change the worker to refuse to count without a zone — but then
the string must still be true, and uploads depend on the empty-zone behaviour.

### M2 — A failed `/api/models` renders as "No model registered. The system cannot count until one is activated."

**File:** `frontend/src/pages/Settings.tsx:42`, `:62`, `:566-567`

`models.error` is fetched and then never passed anywhere: `SystemHealth` receives
`models={models.data ?? []}` and `error={health.error}`. A 500 on `/api/models` therefore renders
the empty state, which is not "the list is empty" but a categorical claim that the system cannot
count. Nothing on the screen mentions a failure.

**Evidence** (`Settings says "No model registered" when /api/models merely failed`): with
`/api/models` returning 500, the text is on screen and no `/500|boom|Server Error/i` appears
anywhere in the document.

**Fix.** Pass `models.error` through and render it; and word the empty state so it cannot be
reached by a failure (`ErrorNote` above, `Empty` only when `models.data` is a real empty array).

### M3 — `useFetch` retains data across a *dependency* change, so Session detail shows the previous session's figures under the new session's URL

**File:** `frontend/src/hooks/useFetch.ts:30-53`, `frontend/src/pages/SessionDetail.tsx:48-53`

Keeping data through a failed *refetch* is right and the docstring defends it well. But the same
`data` is also kept when the **deps** change — i.e. when the fetch is about a different subject —
and the hook gives the caller nothing to detect that with (no `stale` flag, no record of which
deps produced the data). `SessionDetail`'s only gate is `if (!session.data)`, which is false.

React Router keeps the `/sessions/:id` route element mounted across an id change, so navigating
7 → 8 renders **session 7's header, AI net, gap band and corrections** under `/sessions/8` — for
the whole request round-trip with no loading indicator at all, and permanently if that request
fails.

**Evidence** (`shows session 7's counts and caveats under session 8's URL`): after navigating to
`/sessions/8` (which 500s), the page still reads `Session #7`, `AI net 40`, and 7's
*"Unverified / Missing Video"* band.

There is no in-app link from one session to another today, so the reachable trigger is
back/forward between two session URLs — which is why this is a major and not a blocker. It
becomes a blocker the moment a prev/next-session control is added to this screen, which is a
natural thing to add.

**Fix.** Either clear `data` (and `error`) when `deps` change but not when `nonce` does — the hook
already distinguishes them — or return the deps the data was fetched under so a screen can render
"loading session 8…" instead of session 7. Cheapest stopgap: `key={id}` on the route element.

### M4 — Settings' two recording controls overwrite each other, and the box keeps showing the value that was not saved

**File:** `frontend/src/pages/Settings.tsx:234-272`

The policy `<select>` sends `(newPolicy, camera.recording_retention_days)` and the retention
`<input>` sends `(camera.recording_policy, newRetention)` — each carries the *other* field from
the last-fetched `camera` prop. Clicking the select blurs the input first, so the two writes land
in that order and the second one reverts the first.

**Evidence** (`loses the retention the operator just typed when the policy is changed next`): type
`7` into retention, then set the policy to `ON`. Two POSTs; the last body contains
`"retention_days":30`. `retention.value` is still `"7"`. The operator set 7 days, sees 7 days, and
the camera keeps 30.

Two related faults in the same block:

* `<input type="number" min={1}>` is advisory — there is no form submit, so nothing enforces it.
  `event.target.value ? Number(...) : null` treats the string `"0"` as truthy, so **`retention_days: 0`
  is sent** (`accepts retention 0 from the box that says min=1` — posted body contains
  `"retention_days":0`). The backend's `Field(ge=1)` refuses it, but `request()` cannot read
  FastAPI's list-shaped 422 body, so the operator gets a bare **"422 Unprocessable Entity"**
  with the box still showing 0. The screen neither refuses it nor explains the refusal.
* The input is uncontrolled (`defaultValue`), so it never reflects the stored value again after
  any save, refetch, or another operator's change.

**Fix.** One `PATCH`-shaped write per interaction built from local form state, not from the stale
prop; make the input controlled; validate `>= 1` client-side with the reason; and teach
`request()` to render FastAPI's `detail: [{loc, msg}]` shape.

### M5 — Live drops `has_unverified_gap`: an incomplete count is shown as a clean one

**File:** `frontend/src/pages/Live.tsx:285-343`, `frontend/src/api/client.ts:37-38`

`SessionSummary.has_unverified_gap` is documented on the type as *"Some window of this session
went unwatched — the count may be incomplete"*, is populated by `list_sessions` for every page
including Live's `status=ACTIVE,DEPARTING` request, and is rendered **only** by `History.tsx:297`.
`SessionCard` renders `preexisting_sacks` and `unreviewed_alert_count` and ignores this one.

So the screen that shows the count *while the truck is still in the bay* — the only moment
anything can be done about it — renders `Net loaded 40` at `text-5xl` with no mark, while the
history row for the same session, from the same field, is flagged red. FS-1103 names both.

**Evidence** (`renders net 40 large with no unverified mark for a session with a gap`): with
`has_unverified_gap: true`, `queryByText(/unverified|missing video|incomplete/i)` is null on all
three.

SAC-13 round-3 has since found that the backend flag is `False` on every row of a default install
because nothing moves a gap off `PENDING`. That is the other half of the same requirement: fixing
it makes History honest and leaves Live silent, because Live does not read the field at all.

**Fix.** The same band `History` uses, above the counts on the card.

### M6 — Three fetch errors are never rendered, and each one turns a failure into a confident screen

**File:** `Grid.tsx:23` (`health.error`), `Live.tsx:53` (`areas.error`), `Uploads.tsx:30`
(`storage.error`)

`useFetch` reports the error correctly; these three callers discard it.

* **Grid / `health`.** `healthById` goes empty, so `(live?.banners ?? []).map(...)` renders
  nothing. Every per-camera notice disappears — including *"No worker is processing this camera —
  nothing is being counted"*, the mechanism added in SAC-13 for exactly this display — and fps/lag
  fall to `—`, which is already the normal reading for `lag_ms` (still always null). The wall of
  tiles looks calmer than before the failure. Proven: `Grid silently drops the no-worker banner
  when /api/health fails` — no banner text, no error note.
* **Live / `areas`.** `(areas.data ?? []).map(...)` renders **no "Start Loading" buttons**, so the
  screen reads *"No vehicle is being loaded right now."* with no way to start one and no reason
  given — and FS-403's manual start is the only control there. Every card's area name also
  degrades to `—`. Proven: `Live shows no way to start a session, and no reason, when /api/areas
  fails`.
* **Uploads / `storage`.** The disk-usage line in the panel header just vanishes.

**Fix.** `<ErrorNote>` for each, and for Live an explicit "loading areas unavailable" beside the
missing buttons rather than an empty row.

### M7 — An upload whose worker died reads as work in progress, with an ETA that grows on every poll

**File:** `frontend/src/pages/Uploads.tsx:177-224`, `backend/app/api/routers/uploads.py:278-289`

A killed worker leaves the row `PROCESSING` with `progress` frozen. `Uploads` polls it every 3 s
(`anyActive`) and renders: status **PROCESSING** in `text-info` blue, a blue bar at **60%**,
`60%`, `900 frames`, `elapsed 3600s` — and an **ETA**, because `_with_eta` recomputes
`elapsed / progress - elapsed` from `datetime.now()` against a progress that never moves. The ETA
therefore *increases on every poll*, which is the strongest possible signal that work is
happening. `reclaim_stale` only intervenes after `STALE_AFTER_S = 900`, and only if a worker is
alive to run it (`upload_worker_main.py:190` is the sole caller).

The card cannot do better because the fact it needs is not on the wire: `Upload.updated_at` exists
on the table (`tables.py:299`) and is absent from `UploadOut`.

**Evidence** (`shows PROCESSING, a 60% bar and a live ETA for a row nothing is touching`):
`PROCESSING · 60% · ETA 2400s`, one hour after `created_at`, and
`queryByText(/stall|stuck|no progress|stopped responding/i)` is null.

**Fix.** Put `updated_at` on `UploadOut` and have the card say *"no progress for 12 min"* (and
suppress the ETA) past a threshold well below the 15-minute reclaim, so the reclaim confirms what
the screen already said instead of being the first hint.

### M8 — The calibration editor maps clicks against a 16:9 `object-cover` box, so on any other camera the saved zone is not the zone the operator drew

**File:** `frontend/src/components/CalibrationEditor.tsx:44-51`, `:112-116`, `:118-135`

`relative()` converts `clientX/clientY` to 0–1 against `frame.getBoundingClientRect()`. The box's
height comes from the `<img class="aspect-video w-full object-cover">` inside it, so the box is
always 16:9 and the source frame is **scaled and cropped** to fill it. The mapping is only an
identity when the source is 16:9.

FS-102 keeps sub-1080p cameras running with a BELOW_FLOOR badge, so 4:3 and 5:4 encoders are
supported hardware, not an edge case. For a 1280×960 source in a 16:9 box, only source
y ∈ [0.125, 0.875] is visible: a click at box y maps to source `0.125 + 0.75·y`. A bed band the
operator drags to the visible top and bottom of the bed is stored shifted and ~25% compressed;
the API scales it by `probe["height"]` and stores it without complaint. Wider-than-16:9 sources
lose the same accuracy horizontally instead.

The overlay hides it: the SVG uses `preserveAspectRatio="none"` over the same box, so the polygon
is drawn exactly where the operator clicked. Nothing on screen — or in the 200 response — reveals
that the pipeline is using different pixels. The symptom is a silently degraded or zero count on
a camera whose dot is green, which is the failure this component's docstring says it exists to
prevent.

**Fix.** `object-contain` and map against the letterboxed content rect, or compute the mapping
from the `<img>`'s `naturalWidth/naturalHeight` versus its rendered box. Cheap belt: refuse to
save when the rendered aspect ratio does not match `probe.width/probe.height`.

---

## Minors

1. **Compact tiles carry status in colour only, and the test that guards this uses the other
   variant.** `CameraTile` passes `label={compact ? '' : undefined}` to `StatusDot`, and `'' ?? status`
   is `''`. Every Grid tile is `compact`; Live's camera chips pass `label=""` too. The degraded
   banner covers OFFLINE/UNREACHABLE/POOR_VIEW, so only "OK" is lost — but
   `dashboard.test.tsx:444` (*"gives camera status as text as well as colour"*) renders
   `<CameraTile>` **without** `compact`, i.e. the one configuration no screen ships. Proven in
   `compact tile status is colour only`.
2. `CameraTile`'s degraded banner is `bg-critical/90` for `POOR_VIEW` as well, so an orange
   condition is painted as red — while `StatusDot` correctly paints it `bg-warn` two lines below.
3. **Panel titles assert zero while loading and after a failure**: `All cameras (0)`, `Queue (0)`,
   `Cameras (0)`, `Loading areas (0)`. Settings' Storage and System panels render `Loading…`
   *forever* after a failed fetch (beside the error, so not silent — just wrong).
4. **Grid's focus link is dead.** `Grid.tsx:67` navigates to `/live?camera=${camera.id}`; `Live`
   never reads a search param (only `Alerts` uses `useSearchParams`). Clicking the offline tile
   lands on Live showing the *primary's* healthy stream. Proven in `Grid's focus link`.
5. A `CANCELLED` upload keeps a blue, in-progress-coloured bar frozen at its last progress; only
   `text-slate-500` — the dimmest style in `STATUS_STYLE` — distinguishes it. (`FAILED` is handled
   properly with a red bar.)
6. `row.error` is never cleared by `claim_next`/`_set_status`, so a reclaimed-then-finished upload
   shows a red *"The worker analysing this file stopped responding"* box next to **COMPLETED**.
   (Also filed as SAC-13 round-3 minor 2 — same defect, from the backend side.)
7. The FS-801 string is declared twice — `Uploads.tsx:22` and `backend/.../uploads.py:34` — despite
   the module docstring's claim that it is *"imported from a single constant rather than typed
   twice"*. The values match today (verified, along with the 2 GiB cap); nothing keeps them matching.
8. `rejected` is keyed by `item.name`, so two refused files with the same basename collide on the
   React key.
9. `confirmEnd` is not cleared when `End Loading` fails, leaving the destructive
   *"Confirm — finalise now"* button armed underneath an error note.
10. The `+1` flash is set from the push message while the number comes from the refetch, so a
    failed refetch animates `+1` over an unchanged net. The `ErrorNote` explains it; the animation
    still asserts an event the figure does not show.
11. `Live` never passes `active` to `CameraTile`, so the selected camera's tile has no selected
    border (the prop exists and is styled).
12. `LiveContext`'s docstring says `bringUp` *"comes from the server on every connect and every
    count message"*. It is read from `hello` only; `count` messages do not carry it. Harmless
    today (hello arrives on every connect) but the comment describes a redundancy that is absent.
13. `SessionDetail`'s red gap band still keys on `gaps.length > 0` regardless of status, so a
    `RECOVERED` window raises "may not be counted". Carried unfixed from SAC-13 round-1 minor 3.
14. Upload `progress` is `0.0` rather than "unknown" when the frame count is unavailable, so the
    bar and label sit at `0%` for the whole run. Carried unfixed from SAC-13 round-1 minor 1;
    `UploadOut.progress` is still a non-optional float.
15. `request()` cannot read FastAPI's list-shaped 422 body, so any Pydantic field-level rejection
    reaches the operator as `"422 Unprocessable Entity"` (see M4). Application-raised 422s use
    `detail: str` or `detail: {error}` and are surfaced verbatim, which is correct.

---

## Test gaps — including tests that pass against broken code

* **The fake fetch strips the query string** (`dashboard.test.tsx:213`:
  `const path = url.split('?')[0]`), so no test can distinguish two requests to the same path.
  Two consequences worth naming:
  * The shell test *"stacks active alert banners and badges the nav"* feeds one fixture to both
    `alerts({active:true})` and `alerts({unreviewed:true})`. Reverting the banner strip to
    `unreviewed` — SAC-13's B5, the fix this suite is meant to protect — **still passes**.
  * `routes['/api/sessions']` answers Live's `?status=ACTIVE,DEPARTING` and History's filtered
    request identically. The fixture `SESSION` has `status: 'COMPLETED'`, so three Live tests
    (`:233`, `:242`, `:263`) render a **COMPLETED** session as an active card with a working
    "End Loading" button and never notice. A broken status filter cannot fail this suite.
* **`Grid` and `Settings` are never mounted by any test.** The camera wall and the entire
  configuration surface — including the calibration save path and both recording controls — have
  no coverage. M2, M4, M6 and M8 all live there.
* **No test exercises a failed fetch on any screen.** Every error-vs-empty path in scope is
  untested, which is why M2 and M6 exist.
* The `/api/health` fixture omits `workers`, so the worker-liveness chips — added for SAC-13's B2,
  the "runs, reports healthy, counts nothing" case — have no test at all.
* `SESSION`/`DETAIL` omit `has_unverified_gap`, which is why its absence from Live (M5) is
  invisible to the suite.
* Nothing asserts that Live refetches on a timer, because there is no timer (B1).

---

## What I verified as correct — do not re-check these

* **`useFetch`'s failed-refetch behaviour.** Stale data is kept and the error is set beside it;
  `latest.current` plus the `alive` flag correctly drop both out-of-order and post-unmount
  responses. I exercised the interleaving in both orders. The gap is only the *deps*-change case
  (M3) — the refetch case is right and the docstring's reasoning holds.
* **Loading vs zero on Live.** A card exists only when its payload does, so `net_count: 0` renders
  `0` and "not loaded yet" renders no card. There is no path by which unknown reads as zero on
  that screen. (`sessions.loading` correctly suppresses the "No vehicle is being loaded" empty
  state during the first fetch.)
* **Session detail renders every caveat in its payload.** `notes` (kind, message, time), `gaps`
  (count, per-camera window, status), `alerts` (code, message, reviewed state, evidence link) and
  `corrections` (old → new, actor, reason, evidence ref), with the AI net kept beside the
  corrected figure and an explicit "kept for audit" line. `ClipCaveat` handles all four `clip`
  values and `AlertOut.extra` is genuinely on the wire. The only unread field is
  `has_unverified_gap`, which is redundant there because `gaps` is strictly richer.
* **The 2 GB refusal.** The client's `2 * 1024 ** 3` is byte-for-byte
  `config/config.yaml: uploads.max_bytes: 2147483648`, and `TOO_LARGE` matches `uploads.py:34`
  character for character. The refusal fires before any POST is issued (asserted in the existing
  suite, re-checked).
* **`request()`'s message extraction** for `{detail: "…"}` and `{detail: {error: "…"}}`, which is
  what carries the exact FS-802 strings ("No video stream found" / "File is corrupt or
  unreadable"), the decompression-bomb measurements and the capacity refusals to the Uploads card
  verbatim. Only the list-shaped 422 is unhandled (minor 15).
* **The primary invariant.** `update_camera` demotes every other camera in the same area in one
  statement when `is_primary: true` is set, so Settings' "make primary" cannot create two
  primaries; and there is no demote control, so it cannot leave an area with none. FS-501 is safe
  from this screen.
* **Calibration validation, both ends.** The editor refuses <3 points and a band under 2%, and
  normalises an inverted band whichever way it was dragged; the API additionally refuses a
  sub-pixel band (`MIN_BAND_PX`) and a zone under `MIN_ZONE_AREA_PX`, each with a message naming
  the measurement. Stored `calibration.current` is normalised 0–1, so the editor round-trips its
  own values correctly on a re-open — I checked this specifically because a pixel round-trip would
  have been silent. The remaining hole is the aspect-ratio mapping (M8), not the validation.
* **Timestamps.** Every datetime column is `DateTime(timezone=True)`, so `formatTime`,
  `formatDuration` and `Timeline.offset` cannot be parsing a naive string as browser-local. I
  looked for that class of bug specifically and it is not present.
* **`/api/media/{id}/download` exists** (`system.py:397`), so Session detail's "download" links on
  saved video resolve.
* **The no-worker override reaches `/api/cameras`.** `list_cameras` applies it as well as
  `/api/health` (SAC-13 round-2 M1 is fixed), so Grid and Live take a status that already accounts
  for a dead worker — the remaining exposure is that Live never asks again (B1), not that the
  answer is wrong.
* **Cautious bring-up defaults.** `LiveProvider` initialises `bringUp` to `true` before the server
  answers and `is_bring_up(None)` is `True`, so a dashboard that has heard nothing shows the
  banner. Both directions checked. The defect is the *tense* of the question (B2), not the default.
* **`CalibrationEditor`'s keyboard operability** (`ArrowUp`/`ArrowDown`, shift for a coarse step,
  correct `aria-valuenow`), and `StatusDot`'s text-plus-colour construction in its non-compact
  form.
