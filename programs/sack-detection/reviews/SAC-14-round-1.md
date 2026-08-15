# SAC-14 · independent review round 1 — CHANGES REQUESTED

**Commit reviewed:** `ac1a392` · **Reviewer:** independent agent (did not author the change)
**Scope:** `app/api/routers/live.py`, `app/api/main.py`, `app/api/deps.py`, the media-serving and
`/api/storage` parts of `app/api/routers/system.py`, `frontend/src/ws/LiveContext.tsx`,
`frontend/src/hooks/useFetch.ts`, `tests/test_api.py` (TestMedia + anything touching live).

Baseline: `tests/test_api.py` 81 passed; frontend 32 passed; `python3 -m mypy app` clean across the
scope (the one error is in `app/services/vehicle_images.py`, an untracked WIP file from another
agent working in this tree — noted because the working tree was dirty throughout this review;
every finding below was read and reproduced against `ac1a392`, and the only working-tree change to
a scope file is a docstring addition in `mjpeg_stream`).

Everything here was reproduced against a real Redis and the real migrated PostgreSQL, not argued
from the code. **Ten mutations were run; the four aimed at `live.py` all survived a green suite.**

---

## Blockers

### B1 — The MJPEG relay can never deliver a single frame: the worker writes a *key*, the relay subscribes to a *channel*

`LiveReporter._publish_frame` (`app/vision/camera_worker.py:304`) is the only producer of camera
frames:

```python
self._safe(lambda: self._redis.set(frames_key(self._camera_id), buffer.tobytes(), ex=10))
```

`frames_key(1)` is `"frames:1"`. The relay (`live.py:63`) does:

```python
await pubsub.subscribe(FRAME_CHANNEL.format(camera_id=camera_id))   # "frames:1"
```

The names match; the namespaces do not. `SET` writes the keyspace, `SUBSCRIBE` reads pub/sub. A
`SET` never produces a pub/sub message, and keyspace notifications are off (`redis:7` default,
confirmed: `notify-keyspace-events` is `''`; even enabled they publish to
`__keyspace@0__:frames:1` carrying the literal `"set"`, not the JPEG).

Measured two ways:

* Isolated: 30 `SET`s → **0** messages received on the channel; one `PUBLISH` on the same channel →
  1 message. So the subscriber works; the producer is on the other side of Redis.
* End to end, driving the real endpoint with the real settings and 40 frames published exactly the
  way the worker publishes them: **`relay emitted 0 parts / 0 bytes`**.

What the operator sees. `frames()` yields nothing, so the response is a 200 with headers and an
empty body that never ends. nginx holds it for `proxy_read_timeout 1h`. The `<img>` in `CameraTile`
never paints and never fires an error, and `CameraTile` has no `onError` handler — the tile is
`degraded=false` whenever a worker is beating, so it renders the empty `<img>`, a green
`StatusDot`, and no banner. FS-703, FS-105's preview and FS-704's grid tile are all this one
endpoint, so **the entire live view is blank on every screen and nothing anywhere says so.**

The fix is a one-line decision (publish frames, or have the relay poll `GET`), but it must be made
in `redisbus.py` so producer and consumer cannot drift again — which is what that module's
docstring says it exists to prevent. `frames_key` returning a name usable as either is how this got
through.

### B2 — A Redis restart permanently silences every open WebSocket, and the socket stays open

Reproduced against the real endpoint by restarting a real Redis under a connected client
(`redis-cli shutdown nosave`, then restart — what `restart: unless-stopped`, an OOM kill, or any
ops restart of the `redis` service does):

```
connect     -> ['hello', 'ping', 'ping', 'ping', 'ping', 'ping']
HEALTHY  1 count published -> ['count']          # the push works
REDIS RESTARTED -> []
BROKEN   6 counts published -> NOTHING
BROKEN   6 MORE counts published -> NOTHING — and no ping either
waiting 45 s past the 30 s ping window ...
AFTER 45s -> STILL NOTHING (no ping)
count published 55 s after the restart -> NEVER ARRIVES
socket still OPEN: True | close frame: none
```

13 durably-committed counts published, none delivered. No close frame, no error, the client's
keep-alive still accepted, and **nothing logged** — I grepped the whole run for any diagnostic and
the only app log line is `api_started`. `_pump`'s exception path never runs because there is no
exception: the task **hangs** inside `pubsub.get_message`, so the 30 s keep-alive never fires
again either.

Two consequences for the fix, both load-bearing:

1. **`try/except` around `_pump` plus "close the socket" does not fix this.** I also injected a
   `ConnectionError` (the `client-output-buffer-limit pubsub` eviction / `CLIENT KILL` shape) and
   that path is broken too — the task dies, the endpoint's `while True: await
   socket.receive_text()` keeps the socket open, six further counts reach nobody, and the stored
   exception is only retrieved in the `finally` after the client eventually disconnects, under
   `contextlib.suppress`. So the raising case needs the socket closed *and* the error logged; the
   hanging case needs a timeout the Redis client actually enforces (`socket_timeout` /
   `health_check_interval`) or a server-side watchdog on "have I relayed or pinged recently".
2. Until nginx's `proxy_read_timeout 1h` expires, the dashboard shows the pre-restart count as
   current. In dev (vite's ws proxy) there is no such timeout at all.

### B3 — The client's only staleness signal is `readyState`, and it throws away the server's liveness frame

`connectLive` sets `state` from `socket.onopen` / `socket.onclose` and nothing else.
`LiveContext.onMessage` handles `{t:'ping'}` with `if (message.t === 'ping') return` — discarded
before it reaches any listener, and no timer is armed by it. `StaleBadge` renders `null` whenever
`state === 'open'`.

So in B2's scenario the socket is open, `state === 'open'`, no badge appears, and `Live.tsx` never
refetches (its only triggers are `count`/`session`/`camera` messages and `resyncKey`, which bumps
only on reconnect). The Live session card keeps rendering `session.net_count` from the last REST
fetch, with the socket-state badge suppressed, for as long as the TCP connection survives. That is
the failure this whole contract is written to prevent, and the header comment claims it is
prevented: *"a screen that shows a number while `state !== 'open'` must show `StaleBadge`"* — the
premise is that `state !== 'open'` is a reliable proxy for "not receiving", and it is not.

This is a separate defect from B2, not a symptom: the server already emits `{t:'ping'}` every 30 s
idle, which is exactly the signal a watchdog needs, and B2's proof shows the pings **stop** when
the push dies. A client-side "no frame of any kind in ~90 s → `state = 'closed'`, drop the socket,
reconnect" turns both of B2's shapes into a visible stale badge plus a resync. Nothing else the
client currently receives can distinguish a live socket from a dead one.

I am filing this despite SAC-13 round 1 having recorded `LiveContext` as "the staleness story is
honest — do not re-check": that check covered the cautious `bringUp` default, `resyncKey` on
connect, and `StaleBadge` placement, all of which I confirm are correct. The open-but-silent case
was not considered, and it is the one that matters.

---

## Majors

### M1 — A relay that stops mid-stream leaves a frozen picture with no freeze stamp, and the documented keep-alive is dead code

This survives B1's fix, so it needs its own answer. `FRAME_TIMEOUT_S = 5.0` is documented as *"how
long the relay waits for a new frame before sending a keep-alive part"*, but no keep-alive part is
ever emitted, and the constant can never take effect: the only use is
`timeout=min(remaining, FRAME_TIMEOUT_S)` where `remaining ≤ interval = 1/mjpeg_fps = 0.1 s` at the
configured 10 fps. At any `mjpeg_fps ≥ 0.2` the `min` is always `remaining`.

The consequence, once frames do flow: when the camera stops publishing (RTSP backoff, a worker
wedged before it writes a status, the frame-bus `_safe` swallowing publish failures) or the
generator dies on a Redis error, the multipart stream simply stops. A browser holds the last
complete part on screen indefinitely. `CameraTile` only stamps "frozen HH:MM" when `status`
*transitions* into a degraded value, so a stalled stream with a still-OK row is a frozen frame
presented as live, under a green dot. The relay has no way to say "I have nothing" — not a status
part, not a close, not a timestamp — which is what `FRAME_TIMEOUT_S` was evidently meant to be.

### M2 — A lost media volume reads as a healthy system with a frozen storage badge

`storage()` calls `shutil.disk_usage(settings.media_root)` unguarded. With the media root
unreadable (an unmounted bind mount, a pulled disk — the whole point of `MEDIA_ROOT` being a
volume) I measured:

```
storage with media_root present : 200
storage with media_root MISSING : 500 Internal Server Error
health with media_root MISSING  : 200
```

`/api/health` reports `db`, `redis`, `workers` and the model, and never touches the media root, so
it says the system is fine. On the shell side `App.tsx` computes the badge from `storage.data`
only and renders no `ErrorNote` for `storage.error`, and `useFetch` deliberately keeps the last
good `data` on a failed refetch — correct behaviour in general, but here it means the always-on
badge **freezes at its last value** (or never appears) while every clip, still and upload write is
failing. Only the Settings screen renders `storage.error`, and only if someone opens it.

FS-905's WARN/ALERT/STOP ladder is unreachable in this state, which is the honesty problem: the
one number that says "we are about to stop being able to keep evidence" is silently stale. This
should be a 503 (or a `level` the schema can express as unknown) naming the media root, and
`/api/health` should include it.

### M3 — When a camera worker dies, nothing reaches the socket, and the Live screen keeps its green dot indefinitely

`camera_supervisor._mark_offline` writes `Camera.status = "OFFLINE"` and logs — it does **not**
publish to `ws:cameras` (only `LiveReporter.set_status` does, and that process is gone). It writes
no `Alert` row either, so the shell's `BannerStrip` — driven by `GET /api/alerts?active=true` —
stays empty.

Now follow the Live screen: `cameras = useFetch(() => api.cameras(), [resyncKey])`, reloaded only
on a `camera` message; `resyncKey` bumps only on socket reconnect; there is no `useInterval`. The
socket is healthy, so nothing reconnects. Result: the camera that has stopped counting shows a
green `StatusDot`, a live-looking tile, and no banner, on the default route, for as long as the
page stays open. `Grid.tsx` has the 15 s `useInterval` for exactly this reason and its comment says
so (*"a camera that stops publishing may not generate a status message at all"*); Live never got
the same treatment.

The in-scope half is the contract: `EVENT_CHANNELS` carries only change events, and a worker's
death is the one camera event that by construction cannot produce one. Either the supervisor
publishes the transition it already writes, or the socket's idle frame carries camera state (it
already carries `cameras` in `hello`), or Live polls like Grid. This is not a re-report of SAC-13
R2-M1 — that was about `/api/health` and `/api/cameras`, and I confirmed both now apply the
override correctly.

---

## Minors

| # | Finding |
|---|---|
| m1 | **`hello.cameras` carries the raw DB status with no worker-liveness override**, unlike `/api/health` and `/api/cameras`. Latent today — the client's `LiveMessage` hello variant does not declare `cameras` and no screen reads it — but it is the same green-dot-for-a-dead-worker payload the R2-M1 fix removed from the other two places, sitting in the third. Either apply the override or drop the field. |
| m2 | **`resyncHints` is plumbed from the server through `LiveContext` and read by nobody.** The server's `resync` list (`/api/sessions?status=ACTIVE`, `/api/alerts?unreviewed=true`) is decoration; screens refetch off `resyncKey` instead, which happens to cover more. Harmless, but it reads as a contract that is being honoured when it is not. |
| m3 | **Blocking DB I/O on the event loop.** `mjpeg_stream` and `websocket` are `async def` but use the sync `_session_factory()` directly (2 queries per WS connect, 1 per stream connect). The sync REST endpoints run in the threadpool and are unaffected, but a stalled PostgreSQL freezes the loop and therefore every live view and every WS push, while `/api/health` — a threadpool endpoint — keeps answering and reports `db: false`. Small in absolute terms; worth `run_in_threadpool` for the two calls. |
| m4 | **`@app.on_event("startup")` is deprecated** and emits a warning on every app construction (133 warnings per suite run, mostly this). Lifespan is the supported form. |
| m5 | **The upload push omits `eta_seconds`**, which `client.ts`'s `upload` variant declares. Uploads.tsx refetches rather than reading the field, so it is only a type that overstates the wire. |
| m6 | `mjpeg_stream`'s "a slow client is dropped, never buffered" is true of the API process (only `newest` is kept) but the buffering moves to Redis: while `yield` is blocked on a stalled browser the relay stops draining, and Redis grows that subscriber's output buffer to `client-output-buffer-limit pubsub` (32 MB default) before killing the connection. That is bounded, not unbounded — but the kill surfaces as M1's silent stop. |

---

## Test gaps

**`live.py` has no tests at all.** Four mutations survived a fully green 81-test suite:

| Mutation | Result |
|---|---|
| the `hello` frame is never sent | 81 passed |
| `FRAME_CHANNEL` renamed to `"totally-wrong:{camera_id}"` | 81 passed |
| `_pump` drops every message instead of sending it | 81 passed |
| `EVENT_CHANNELS` reduced to a channel nobody publishes on | 81 passed |

The only test that touches the relay is
`test_the_openapi_document_covers_every_documented_endpoint`, which asserts
`/stream/{camera_id}.mjpeg` is present in the schema — a presence check that passes against an
endpoint that can never emit a byte. That is the shape of test the brief warns about: it made the
route look covered.

Two more permissive fakes:

* **The frontend `fakeSocket` cannot express B3.** It replaces `connectLive` entirely and exposes
  `setState` directly, so `describe('honesty about staleness')` proves only that `StaleBadge`
  renders when something calls `onState('closed')`. Nothing models a socket that is open and
  silent, and the fake never emits `{t:'ping'}` — so the suite passes against a client with no
  liveness watchdog and would pass if the server's ping were deleted.
* **The no-worker override is pinned in one direction only.** Forcing `camera.status = "OFFLINE"`
  unconditionally in `list_cameras` passes all 81 tests: because Redis is absent in the test
  environment, `_worker_liveness` returns all-False for every test, so no test ever exercises "a
  worker *is* beating, so keep the row's status". Removing the override is caught
  (`test_a_camera_with_no_worker_is_reported_offline_not_ok`); inverting it is not.

Also unpinned: **CORS**. Adding `"*"` to `allow_origins` passes all 81 tests, though `main.py`'s
docstring presents the explicit allow-list as a deliberate control against an unauthenticated LAN
API (threat model R-06). One request with an `Origin` header would hold it.

Missing media cases: the traversal test covers only `/etc/passwd`. The relative, deep-relative and
symlink shapes are all handled correctly (below) but nothing stops a future refactor from breaking
them.

---

## What I verified as correct — do not re-check

* **Media path containment (`_resolved_path`), 11 cases, all through the real app.** `ok.bin` and
  an absolute path inside the root → 200; absolute outside → 409; `../outside/secret.bin` → 409;
  `a/b/../../../outside/secret.bin` → 409; a symlink inside the root pointing at a file outside →
  409; a symlinked *directory* inside the root → 409; `/etc/passwd` → 409; `.` (a directory) →
  410; `""` → 410; a URL-encoded `%2e%2e/` in the stored path → 410 (it is a literal filename, not
  a traversal). **No case leaked a byte from outside the root**, on either `/api/media/{id}` or
  `/download`. URL-level traversal (`/api/media/../../etc/passwd`, percent-encoded, and a `;`
  injection) is 404 — the path parameter is an `int`, so no request-supplied path reaches the
  filesystem. A missing file under a valid root is 410, not 500.
* **Evidence protection by kind, exercised per kind:** `CLIP`, `ANNOTATED` and `REF_FRAME` → 409;
  `IMAGE_FIRST`, `FULL_VIDEO`, `UPLOAD_SRC` → 204. `Alert.evidence_asset_id` is `ON DELETE SET
  NULL` and clips are `CLIP`, so an alert cannot lose the row it points at through this endpoint.
* **Broadcast fan-out isolation.** There is no shared bus: every WS client and every MJPEG viewer
  gets its own Redis client and its own `PubSub`. One client raising on `send_text` cannot affect
  another — `_pump` simply returns for that socket. This is the right trade at 4 cameras and a
  handful of dashboards, and it is why B2 does not take out all clients at once (each is
  independently silenced).
* **No connection leak on viewer disconnect.** I specifically suspected the cleanup
  `with contextlib.suppress(Exception): await pubsub.unsubscribe() ...` of skipping
  `client.close()` under cancellation, since `CancelledError` is not an `Exception`. Measured:
  `connected_clients` 1 → 11 with ten viewers streaming → back to 1 within 2 s of cancelling all
  ten, and still 1 after 8 s. **Refuted — not a finding.**
* **No per-client-per-tick database query.** `_pump` is a pure Redis→socket relay; the DB is
  touched twice per WS *connect* (active model + camera list) and once per stream connect (camera
  existence). At 4 cameras and several dashboards this is negligible. The per-count cost is on the
  client side by design — `Live.tsx` refetches `/api/sessions` rather than trusting the delta's
  `net`, which is the right call for a number that must come from `count_events`.
* **The `hello` frame's cautious defaults.** `bringUp` starts `true` and is re-read from every
  `hello`, so a first paint before the server answers shows the bring-up banner rather than hiding
  it, and a reconnect cannot lose it. (The docstrings in both `live.py` and `LiveContext.tsx`
  claim the state travels on *every message*; it travels on `hello` only. The behaviour is the safe
  one — only the comments overstate it.)
* **A delta for a session the client has never seen** triggers `sessions.reload()` in `Live.tsx`
  rather than rendering a card from the delta — so a session started while the operator was on
  another tab cannot appear with a net of 1 and no context. Verified in the code and covered by the
  frontend suite.
* **`useFetch`** — re-confirmed only incidentally while tracing M2: stale data survives a failed
  refetch and the monotonic `run` guard drops out-of-order replies. Correct, as SAC-13 recorded.
* **Payload shapes match between publisher and client** for `count` (`events._publish`), `session`,
  `alert` and `camera`; extra server fields (`event`, `started_at`, `frames_done`) are ignored
  harmlessly. Only `eta_seconds` (m5) is declared and never sent.
* **`python3 -m mypy app`** is clean across every file in this scope.
