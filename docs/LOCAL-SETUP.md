# Running this on your own machine

For somebody who has just cloned the repository and wants it working. Two ways are
described: the whole stack in Docker, and the backend and frontend run directly for
development. Both were executed end to end before this was written.

**Everything below is a transcript.** Every command was run against a *pristine*
`git clone` of `main` — not a working tree that already had a `.env`, a built image or
an installed dependency in it — and every error message is the text that really
appeared. Where something could not be executed here, it says so and says why, rather
than describing what would probably happen.

---

## 0. What this was verified on

| | |
|---|---|
| OS | Ubuntu 24.04.4 LTS, `Linux 6.18.44-fc-v21 x86_64` |
| Python | **3.11.15** at `/usr/local/bin/python3` (`backend/pyproject.toml` requires `>=3.11`) |
| Node | **v22.22.2**, npm **10.9.7** |
| Docker | **29.3.1** |
| Docker Compose | **v5.1.1** (plugin, `docker compose` — not `docker-compose`) |
| git | 2.43.0 |
| ffmpeg / ffprobe | 6.1.1 — used by the backend for RTSP and file decode, and by some tests |
| PostgreSQL | `postgres:16` inside the stack; PostgreSQL 16.13 on the host for tests |
| GPU | **none.** Everything here is CPU-only |

Commit verified: `053cac2`.

A GPU is needed for on-site throughput. It is **not** needed to bring the stack up, run
the tests, or see the dashboard.

---

## 1. Prerequisites

- **Docker with Compose v2 or later**, for path A. `docker compose version` must
  answer; `docker-compose` (the old Python script) is not what this repository uses.
- **Python 3.11+**, for path B and for the backend tests.
- **Node 20+**, for path B and the frontend tests. Not needed for path A at all — the
  frontend image builds the bundle inside the image.
- **ffmpeg** on the host, for path B and for a handful of tests.
- **About 4 GB of free disk** for path A. The backend image is 1.9 GB and is tagged
  five times (one build, five service names); the clone itself is 1.1 GB, of which
  201 MB is `models/` and 484 MB is `.git`.

### The `pytest` / `mypy` trap — read this before you run anything

If `pytest`, `mypy` or `ruff` are installed as standalone tools (a `uv tool install`,
pipx, or similar), the bare command resolves to **that tool's own environment**, which
does not have this project's dependencies in it. It does not fail cleanly. It runs, and
partially passes:

```
$ cd backend && pytest -q tests/test_counting_fsm.py
>   import yaml
E   ModuleNotFoundError: No module named 'yaml'

app/core/settings.py:23: ModuleNotFoundError
...
PytestConfigWarning: Unknown config option: asyncio_mode
6 failed, 113 passed, 1 warning in 0.53s
```

`which pytest` printed `/root/.local/bin/pytest`, whose shebang is
`#!/root/.local/share/uv/tools/pytest/bin/python`. The same file, run through the
interpreter that actually has the project installed:

```
$ cd backend && python3 -m pytest -q tests/test_counting_fsm.py
119 passed in 0.44s
```

**Always use `python3 -m pytest`, `python3 -m mypy`, `python3 -m ruff`.** The
`Unknown config option: asyncio_mode` warning is the tell — it means `pyproject.toml`
was read by a pytest that has no `pytest-asyncio`, so the async tests were never
configured.

---

## 2. Get the code

```bash
git clone https://github.com/sharpmindlabs/SackDetection
cd SackDetection
```

Nothing else needs downloading. In particular **the detectors are committed**, so a
fresh clone has a model to run — see §8.

---

## 3. Secrets: the `.env` file

**A fresh clone cannot start the stack.** That is deliberate. This system has no
authentication of its own (risk R-06), so the credentials in `.env` are the only ones
that exist anywhere in it, and every secret in `docker-compose.yml` is written
`${VAR:?message}` — no default. A secret with a default is not a secret, so there is
no fallback to fall back to.

Proof, in a clone with no `.env` at all:

```
$ docker compose config --quiet
error while interpolating x-backend.environment.DATABASE_URL: required variable
DATABASE_URL is missing a value: set DATABASE_URL in .env (see .env.example)
$ echo $?
1
```

> **Compose names only ONE missing variable at a time, and not always the same one.**
> The first run of that command here reported `MINIO_ACCESS_KEY`; the second, with
> nothing changed, reported `DATABASE_URL`. Do not work through them one error at a
> time expecting a stable order — fill in all of them from `.env.example` at once.

### `.env.example` already exists and is complete

It is tracked at the repository root and covers **every** variable the compose files
interpolate. That is not a claim from reading it; it was checked by extracting every
`${...}` from `docker-compose.yml` and `docker-compose.gpu.yml` and comparing:

| Variable | Compose says | In `.env.example` |
|---|---|---|
| `DATABASE_URL` | **required, no default** | yes |
| `POSTGRES_PASSWORD` | **required, no default** | yes |
| `REDIS_URL` | **required, no default** | yes |
| `MINIO_ACCESS_KEY` | **required, no default** | yes |
| `MINIO_SECRET_KEY` | **required, no default** | yes |
| `MTX_PUBLISH_USER` | **required, no default** | yes |
| `MTX_PUBLISH_PASS` | **required, no default** | yes |
| `POSTGRES_USER` | has default (`sackcount`) | yes |
| `POSTGRES_DB` | has default (`sackcount`) | yes |
| `MEDIA_ROOT` | has default (`./data`) | yes |
| `TZ` | has default (`Asia/Kolkata`) | yes |
| `API_BIND_ADDR` | has default (`127.0.0.1`) | yes, commented out |
| `MINIO_BIND_ADDR` | has default (`127.0.0.1`) | yes, commented out |

Seven variables have no default. Compose refuses to start while any one of them is
unset, and names it.

`MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS` belong to the `mediamtx` service, which sits
behind `--profile ingest` and is not started by a default `up`. Compose interpolates
the whole file regardless of profile, so they still have to be *present* — the
placeholders in `.env.example` satisfy that. Leave them alone unless you are actually
publishing video in from off-network.

### Copy it and fill it in

```bash
cp .env.example .env
$EDITOR .env
```

Five lines need real values for a local run:

| Line | What to put |
|---|---|
| `POSTGRES_PASSWORD` | anything. **Letters and digits only** — see the warning below |
| `DATABASE_URL` | the same password, inside the URL |
| `MINIO_ACCESS_KEY` | any username |
| `MINIO_SECRET_KEY` | **at least 8 characters** — tested; a 6-character one makes MinIO exit `FATAL` and the whole stack then waits on its healthcheck for ever |
| `MEDIA_ROOT` | `./data` is fine locally (the file ships `/data`, which is right for the VM) |

> **The database password is written twice, and not the same way both times.**
> `POSTGRES_PASSWORD` takes it literally. `DATABASE_URL` is a URL, so `: / ? # @ %` in
> the password must be percent-encoded there (`@` → `%40`). A raw `@` makes the host
> read as `<rest-of-password>@postgres` and every service reports `failed to resolve
> host`, which looks like a network fault and is not one. **A password of letters and
> digits only avoids the entire subject.** `.env.example` has the full table.

### `cp .env.example .env` on its own makes `docker compose config` pass — and the stack still will not work

This is worth stating plainly, because it is the kind of check that looks like a
verification and is not one:

```
$ cp .env.example .env
$ docker compose config --quiet ; echo $?
0
```

Exit 0. Every variable is *set* — to `REPLACE_ME_...`, which is a non-empty string, so
interpolation succeeds. But `POSTGRES_PASSWORD` and the password inside `DATABASE_URL`
are two *different* placeholders, so PostgreSQL will be created with one password and
every service will connect with the other. **`docker compose config` validates the
file, not the values.** Editing is not optional.

With real values in place, all three configurations validate:

```
$ docker compose config --quiet                                        # exit 0
$ docker compose --profile ingest config --quiet                       # exit 0
$ docker compose -f docker-compose.yml -f docker-compose.gpu.yml config --quiet   # exit 0
```

`.env` is gitignored (`.gitignore:28`), confirmed with `git check-ignore -v .env`.
Nothing in it belongs in a commit.

---

## 4. Path A — the whole stack in Docker

### 4.1 Create the media root first

Containers run as uid 10001 and are not root. If Docker auto-creates the bind mount it
is root-owned, and every service silently loses the ability to write clips, archives
and logs.

```bash
mkdir -p data && sudo chown 10001:10001 data
```

### 4.2 Build

```bash
docker compose build
```

A few minutes on 4 vCPUs — the pip install of the backend dependencies is the bulk of
it, at ~60 s for that one layer. It ended with:

```
 Image sackcount-upload-worker:latest Built
 Image sackcount-api:latest Built
 Image sackcount-camera-workers:latest Built
 Image sackcount-frontend:latest Built
 Image sackcount-session-manager:latest Built
```

One backend image, tagged four times, plus the frontend. Build **everything** —
`docker compose build api` builds one of five, and leaves four workers on old code.

> **Two clones on one machine fight over these tags.** The `image:` names in
> `docker-compose.yml` are fixed strings, not project-scoped, so a build from a second
> checkout retags `sackcount-api:latest` and friends out from under the first one.
> Containers already running keep the image they started with, but the next `up` in the
> other checkout will use whatever was built last. One checkout per machine, or expect
> to rebuild.

### 4.3 Start

```bash
docker compose up -d
```

### 4.4 Run the migrations — this is a separate step and the stack does not work without it

**Nothing runs Alembic for you.** Not the image, not the api's startup, not compose.
`backend/Dockerfile` copies `alembic.ini` and `alembic/` in precisely so that you can
run it by hand, and `ops/DEPLOY.md` §3 step 7 and `ops/install.md` §4 both say so
outright.

This is what a fresh `up` looks like before you do it. The api starts, serves HTTP, and
500s on everything:

```
INFO:     Started server process [1]
INFO:     Application startup complete.
INFO:     127.0.0.1:51776 - "GET /api/health HTTP/1.1" 500 Internal Server Error
...
psycopg.errors.UndefinedTable: relation "cameras" does not exist
LINE 2: FROM cameras ORDER BY cameras.id
```

and `session-manager` crash-loops beside it — `docker compose ps` shows it
`Restarting (1)`:

```
sqlalchemy.exc.ProgrammingError: (psycopg.errors.UndefinedTable)
relation "sessions" does not exist
LINE 2: FROM sessions
```

The fix, and the step you must not skip:

```bash
docker compose run --rm --no-deps -T api alembic upgrade head
```

which printed twelve revisions, ending:

```
INFO  [alembic.runtime.migration] Running upgrade  -> 9da8f9030fd9, initial schema TDD s5
...
INFO  [alembic.runtime.migration] Running upgrade d9ec3f4a5b82 -> f1b3d76c8e59, loading-point notes, camera kinds, per-camera counts, site settings
```

Use `run --rm --no-deps` rather than `exec`: on a fresh clone the api container may be
unhealthy or restarting, and `exec` needs a running one. Check where you are with:

```bash
docker compose run --rm --no-deps -T api alembic current   # -> f1b3d76c8e59 (head)
docker compose run --rm --no-deps -T api alembic heads     # must name the same revision
```

`alembic current` printing nothing means the database has no tables yet.

Then restart the services that gave up:

```bash
docker compose restart api session-manager camera-workers upload-worker
```

The api reported `healthy` on the first healthcheck after that.

> **There is no `alembic downgrade` step in this document, and there should not be one
> anywhere.** Downgrading a live database can drop columns and everything in them. The
> way back from a bad migration is a restore from a dump, not a downgrade.

### 4.5 Confirm

```bash
$ docker compose ps
api               Up 18 minutes (healthy)
camera-workers    Up 17 minutes
frontend          Up 17 minutes (healthy)
minio             Up 21 minutes (healthy)
postgres          Up 21 minutes (healthy)
redis             Up 21 minutes (healthy)
session-manager   Up 18 minutes
upload-worker     Up 17 minutes
```

Eight services. `api` and `frontend` also read `(healthy)`; the three workers have no
healthcheck by design. See §9 for what to look at next.

### 4.6 On a machine with an NVIDIA GPU

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

Only on a host that really has the GPU **and** the container toolkit — the overlay
reserves an nvidia device, so on a host without one every worker fails to start.

**Not executed here.** This machine has no GPU. What *was* executed is
`docker compose -f docker-compose.yml -f docker-compose.gpu.yml config --quiet`, which
exits 0 — that proves the overlay is well-formed, and nothing about whether it runs.

---

## 5. Path B — backend and frontend directly

For development, where you want a reload loop rather than an image rebuild. You supply
PostgreSQL and Redis yourself.

### 5.1 Install the backend

```bash
pip install -e './backend[dev]'
```

Add `[dev,onnx]` if you want the inference runtime. ONNX Runtime is optional on
purpose: the counting path stays provable with no inference runtime installed at all.

### 5.2 PostgreSQL and Redis

The stack's own PostgreSQL and Redis publish **no host ports** — they are reachable
only on the compose network — so path B cannot borrow them. Run your own. Containers
are the least invasive way:

> **Every credential in this section is a throwaway and must never leave your machine.**
> `sackcount`, `devminio`, `devminiosecret` are chosen to be memorable, not strong, and the
> containers below bind to `127.0.0.1` so nothing off this machine can reach them anyway.
>
> Spelling that out because this repository goes out of its way to stop a weak secret
> arriving by inertia: `docker-compose.yml` gives **no secret a default** and refuses to
> interpolate without an env file, deliberately, because the stack has no authentication of
> its own (risk R-06). A setup guide that shows `PASSWORD=sackcount` with no caveat is
> exactly the inertia that design exists to prevent — someone copies the block that worked.
> Values for anything reachable by anyone else are generated, not typed from memory.

```bash
docker run -d --name sc-dev-db  -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER=sackcount -e POSTGRES_PASSWORD=sackcount \
  -e POSTGRES_DB=sackcount_dev postgres:16
docker run -d --name sc-dev-redis -p 127.0.0.1:6379:6379 redis:7
```

### 5.3 Migrate, then serve

The backend reads its configuration from `config/config.yaml` (found relative to the
repository root, or via `SACKCOUNT_CONFIG`) and its credentials from the environment
only — `DATABASE_URL` and `REDIS_URL` are required and have no defaults.

```bash
cd backend
export DATABASE_URL="postgresql+psycopg://sackcount:sackcount@127.0.0.1:5432/sackcount_dev"
export REDIS_URL="redis://127.0.0.1:6379/1"
export MEDIA_ROOT="$PWD/../devdata"
export MINIO_ACCESS_KEY=devminio
export MINIO_SECRET_KEY=devminiosecret
mkdir -p "$MEDIA_ROOT"

python3 -m alembic upgrade head
python3 -m alembic current                 # -> f1b3d76c8e59 (head)
python3 -m uvicorn app.api.main:app --host 127.0.0.1 --port 8080
```

Startup log from that run:

```
{"model": "sack-detector-cuval-v1", "model_id": 1, "verdict": "BRING_UP", "event": "model_registered", ...}
{"bind": "0.0.0.0", "port": 8080, "lan_only": true, "event": "api_started", ...}
INFO:     Application startup complete.
```

The shipped detector registers itself on first start. `/api/docs` answers 200.

> **`uvicorn` serves the API and nothing else.** `session-manager` and the camera
> supervisor are separate processes, and `/api/health` says so honestly — running only
> uvicorn gives `"workers": {"session-manager": false, "camera-supervisor": false}`.
> Start them in their own terminals when you need them:
>
> ```bash
> python3 -m app.services.session_manager_main
> python3 -m app.vision.camera_supervisor
> python3 -m app.services.upload_worker_main
> ```

### 5.4 The frontend

```bash
cd frontend
npm ci        # "added 217 packages, and audited 218 packages in 12s / found 0 vulnerabilities"
npm run dev
```

```
  VITE v8.2.1  ready in 328 ms
  ➜  Local:   http://127.0.0.1:5173/
```

> **The dev server proxies to port 8080, hard-coded.** `frontend/vite.config.ts` sends
> `/api`, `/stream` and `/ws` to `http://localhost:8080`. Whatever is serving 8080 is
> what the dashboard talks to — your `uvicorn`, or the containerised api, whichever
> holds the port. If the dashboard loads but has no data, that is the first thing to
> check.

Verified end to end with **no containers serving the API at all**:
`http://127.0.0.1:5173/` returned 200, `http://127.0.0.1:5173/api/health` proxied
through to the `uvicorn` from §5.3 and returned

```json
{"cameras":[],"db":true,"redis":true,
 "workers":{"session-manager":false,"camera-supervisor":false},
 "gpu":null,"model_version_name":"sack-detector-cuval-v1","bring_up_model":true}
```

— the two `false` workers being the proof that it was the bare `uvicorn` answering and
not a container — and the dashboard rendered the same empty state described in §9.

---

## 6. Tests

### Backend

The suite needs a **live PostgreSQL**. `backend/tests/conftest.py` defaults to:

```
postgresql+psycopg://sackcount:sackcount@localhost:5432/sackcount_test
redis://localhost:6379/0
```

so a role `sackcount` (password `sackcount`) and a database `sackcount_test` is the
zero-configuration path. Nothing in the repository creates them for you — CI gets them
from a `postgres:16` service container (`.github/workflows/ci.yml`), and locally the
same thing works:

```bash
docker run -d --name sc-test-db -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER=sackcount -e POSTGRES_PASSWORD=sackcount \
  -e POSTGRES_DB=sackcount_test postgres:16
```

Then:

```bash
cd backend
python3 -m pytest -q
python3 -m ruff check .          # "All checks passed!"
python3 -m ruff format --check . # "142 files already formatted"
python3 -m mypy app              # "Success: no issues found in 67 source files"
```

> ### ⚠ The test fixtures DROP the schema of whatever database they point at
>
> `backend/tests/dbutil.py`:
>
> ```python
> def wipe_schema(engine):
>     with engine.begin() as conn:
>         conn.execute(text("DROP SCHEMA public CASCADE"))
>         conn.execute(text("CREATE SCHEMA public"))
> ```
>
> `fresh_migrated_engine` calls that and then migrates to head. It is a module-scoped
> fixture, so it happens repeatedly during a run.
>
> **Never point `DATABASE_URL` at a database anything else is using.** Not your dev
> database, and absolutely not a stack you care about. There is no confirmation prompt
> and no dry run.
>
> This is not theoretical. Two runs against the shared `sackcount_test` while another
> process was also using it produced *different* failures each time — first
> `4 failed`, then `3 failed`, from this set:
>
> ```
> FAILED tests/test_camera_worker_process.py::TestSigtermRunsTheShutdownPath::test_the_row_says_offline_afterwards[running]
> FAILED tests/test_load_counts.py::test_the_correction_records_the_figure_the_operator_was_shown
> FAILED tests/test_site_api.py::TestStartingALoadByHand::test_this_route_and_sessions_start_open_the_same_kind_of_load
> ```
>
> The same suite, same commit, against a database nobody else had: **0 failures**. If
> you see failures that move around, suspect the database before the code — give
> yourself a private one:
>
> ```bash
> export DATABASE_URL="postgresql+psycopg://sackcount:sackcount@127.0.0.1:5432/my_own_test_db"
> export REDIS_URL="redis://127.0.0.1:6379/7"
> ```

#### The baseline, measured on a fresh clone

```
1751 passed, 8 skipped, 479 warnings in 92.25s (0:01:32)
```

Frontend:

```
 Test Files  8 passed (8)
      Tests  252 passed (252)
```

**252 frontend tests is exactly the expected figure.** The backend number is not:
the recorded baseline for this repository is **1754 passed / 5 skipped**, and a fresh
clone on a clean machine gives **1751 passed / 8 skipped**. Same total — 1759 — so
nothing is missing; three tests that *pass* on a fully-equipped machine *skip* on a
bare one. Which three, with their own words:

| Skipped | Reason given | What it needs |
|---|---|---|
| 5 × `tests/test_session_archive.py` | `set MINIO_TEST_ENDPOINT, MINIO_ACCESS_KEY and MINIO_SECRET_KEY to run the archive tests against a real MinIO` | a reachable MinIO |
| 1 × `tests/test_live_stream_lag.py:375` | `no mediamtx binary (set MEDIAMTX_BIN or run ops/get-mediamtx.sh)` | a real RTSP server to publish into |
| 2 × `tests/test_postprocess_equivalence.py:267` | `sack-detector-north-out-v1 or the site frames are not on this host` | the site's own frames, which are **not in the repository** |

So the honest statement is: **eight** tests skip on a fresh clone, of which six are the
MinIO-and-RTSP story and two need site footage that is deliberately not committed. All
eight are statements about the machine, not about the code.

The five MinIO ones were checked rather than assumed. With the stack's own MinIO up:

```bash
export MINIO_TEST_ENDPOINT=127.0.0.1:9000
export MINIO_ACCESS_KEY=... MINIO_SECRET_KEY=...
python3 -m pytest -q tests/test_session_archive.py
# 16 passed in 7.05s      (11 that always run + the 5 that had been skipping)
```

The RTSP one needs `ops/get-mediamtx.sh` run first; that was **not executed here**.

#### Markers

Two markers gate slow paths and are not in the figures above unless you ask for them:
`slow` (near-2 GiB uploads, soak simulations — nightly only) and `postgres` (needs a
live PostgreSQL).

### Frontend

```bash
cd frontend
npm ci
npm test          # vitest
npm run lint      # tsc --noEmit — silent on success
```

---

## 7. What the compose stack publishes

| Port | Bound to | What |
|---|---|---|
| **80** | `0.0.0.0` | Dashboard **and** the API through nginx. **No login in front of it** |
| 8080 | `127.0.0.1` | the api directly. Nothing in the product needs it |
| 9000 / 9001 | `127.0.0.1` | MinIO API and console |
| 1935 | `0.0.0.0` | RTMP ingest — **only** under `--profile ingest` |
| 5432, 6379, 8554 | not published | reachable only between containers |

There is no authentication anywhere in this stack (risk R-06). On a laptop behind a
router that is a local matter. On anything with a public address it is not: port 80
answers to whoever connects. `ops/DEPLOY.md` §7 has the network restrictions and is
required reading before this is exposed to anything.

---

## 8. Models — a fresh clone has a detector

`models/` keeps the shipped ONNX detectors **committed**, against the usual rule about
weights in git, precisely so a fresh clone runs. Confirmed in the clean checkout:
`git ls-files models/` lists all four `.onnx` files with their sidecars, `git status` is
clean, and the directory is 201 MB on disk.

```
coco-context-yolov8m.onnx           103 MB
sack-detector-cuval-v1.onnx          83 MB
coco-context-yolov8n.onnx            12 MB
sack-detector-north-out-v1.onnx      10 MB
```

**The active detector by default is `sack-detector-cuval-v1`**, set explicitly at
`config/config.yaml` → `model.active: models/sack-detector-cuval-v1.onnx` so that
which model a fresh install runs is a decision rather than an accident of alphabetical
order. Both a fresh containerised start and a fresh direct start registered it without
being asked:

```
{"model": "sack-detector-cuval-v1", "model_id": 1, "verdict": "BRING_UP", "event": "model_registered"}
```

and `GET /api/models` on a fresh database returns exactly one row, `is_active: true`,
`validated: false`.

The verdict is `BRING_UP`, not `PASS`, on every shipped model. Read
[`models/README.md`](../models/README.md) before quoting any accuracy figure, and
[`GATES.md`](../GATES.md) for what was and was not approved.

---

## 9. What a working install looks like

**URL: `http://localhost/`** — port 80, served by nginx, which also proxies `/api`,
`/ws` and `/stream` to the api. That is the one address the product is used through.
`http://localhost:8080/api/docs` is the API's own OpenAPI page.

### `/api/health` is the check that means something

A `200` on its own means very little: the api answers 200 with `"db": false` on purpose
when the database is unreachable, so the dashboard can explain the fault instead of
failing to load. Read the fields. On a correct fresh install with **no camera
connected**:

```json
{
  "cameras": [],
  "db": true,
  "redis": true,
  "workers": {
    "session-manager": true,
    "camera-supervisor": true
  },
  "gpu": null,
  "model_version_name": "sack-detector-cuval-v1",
  "bring_up_model": true
}
```

`gpu: null` is correct on a CPU host. `cameras: []` is correct until you add one.

### The dashboard, with no camera connected

Loaded at `http://localhost/` in Chromium and read off the rendered page:

- A left rail: **COUNTING** — Dashboard, Cameras `0`, Loads `0` — and **SETUP** —
  Settings.
- Heading **Dashboard** with today's date, and a **Cameras** button top-right.
- Four tiles, all empty and all saying so in words rather than with a dash:
  **Sacks loaded today** `0` / "0 loads" · **Trucks loaded** `0` / "all finished" ·
  **People seen** `0` / "each person once" · **Busiest point** "No loads yet" /
  "nothing counted today".
- **Last 7 days** — seven bars, every one `0`; "Average a day this week 0", "Best day 0".
- **Loading points right now** — *"No loading points yet. Add one in Settings to attach
  a camera."*
- **Recent loads** — *"No loads have finished yet."*

`/cameras` shows *"No cameras yet. Add one and it will appear here."* and an **+ Add a
camera** button. `/settings` shows Loading points (empty), "How loads start" with
*Start a load on its own* enabled, recording retention at **90 days**, and "What each
camera counts" (empty).

If that is what you see, the install is correct and the next step is a camera —
[`ops/first-camera.md`](../ops/first-camera.md).

> **The dashboard does not show a bring-up banner, and that is current and
> intentional.** `config/config.yaml` still has `model.banner: true`, but the shell
> deliberately renders no banner strip, no model name and no accuracy wording anywhere
> — `frontend/src/__tests__/shell.test.tsx` asserts it does not
> (*"has no banner strip, no storage badge and no model name"*). Neither the dashboard
> nor Settings mentions the model. The absence of a banner is **not** a sign of a
> broken install; `"bring_up_model": true` in `/api/health` is where that fact lives
> now. Do not go looking for the banner as a health check.

---

## 10. Troubleshooting

Only errors actually hit while writing this, with the text as it appeared.

### `Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?`

`docker --version` answers from the client alone, so this can surprise you late. Start
the daemon (`sudo systemctl start docker`, or `sudo dockerd` where there is no systemd)
and check `docker info` prints a **Server** section, not just a Client one.

### `required variable DATABASE_URL is missing a value: set DATABASE_URL in .env`

No `.env`, or that key missing from it. §3. Remember it reports **one** variable per
run and not always the same one.

### `Bind for 0.0.0.0:80 failed: port is already allocated`

```
Error response from daemon: failed to set up container networking: driver failed
programming external connectivity on endpoint fresh-clone-frontend-1 (...):
Bind for 0.0.0.0:80 failed: port is already allocated
```

Something else has port 80 — very often another copy of this same stack. The
`frontend` port is the fixed string `"80:80"` in `docker-compose.yml`, with no variable
to override it, so the options are: stop the other listener, or add a small override
file of your own:

```yaml
# port-override.yml
services:
  frontend:
    ports: !override
      - "8090:80"
```

```bash
docker compose -f docker-compose.yml -f port-override.yml up -d frontend
```

`!override` matters: a plain `ports:` in an override file *appends* to the original
list, so you would still try to bind 80. That is how the dashboard was reached on this
machine, at `http://127.0.0.1:8090/`.

### Every backend service hangs "waiting" for ever, and `minio` never goes healthy

A `MINIO_SECRET_KEY` shorter than 8 characters. MinIO refuses to start at all:

```
FATAL Unable to validate credentials inherited from the shell environment: Invalid credentials
      > Please provide correct credentials
      HINT:
        MINIO_ROOT_USER length should be at least 3, and MINIO_ROOT_PASSWORD length at least 8 characters
```

Every backend service has `depends_on: minio: condition: service_healthy`, so they all
sit and wait. **It reads as a hung stack rather than as a rejected password** — the
reason is only in `docker compose logs minio`. Lengthen the secret and `up` again.

### `failed to bind host port 127.0.0.1:5432/tcp: address already in use`

Something already serves PostgreSQL — a host install, or a container from earlier. The
compose stack itself does **not** publish 5432, so this is never the stack. Find it
before starting a second one; two PostgreSQLs on one port is a long afternoon.

### `502 Bad Gateway` from nginx at `/api/health` while `/` returns 200

```
<html><head><title>502 Bad Gateway</title></head>
...<hr><center>nginx/1.31.3</center>
```

The SPA is being served and the api behind it is not answering. `docker compose ps`
will show `api` as `unhealthy` or `restarting`; `docker compose logs api` says why. On
a fresh clone the reason is almost always the missing migration — §4.4.

### `relation "cameras" does not exist` / `relation "sessions" does not exist`

The migrations have not been run. §4.4. This is the single most likely reason a fresh
clone appears broken.

### `SettingsError: config invalid (/srv/config/config.yaml)` with `Extra inputs are not permitted`

```
app.core.settings.SettingsError: config invalid (/srv/config/config.yaml):
2 validation errors for FileConfig
pipeline.max_sack_bed_width_frac
  Extra inputs are not permitted [type=extra_forbidden, input_value=0.8, input_type=float]
fsm.exit_continuity_iou
  Extra inputs are not permitted [type=extra_forbidden, input_value=0.01, input_type=float]
```

**A stale image against a fresh config.** `config/` is bind-mounted read-only and live,
so it updates the moment you `git pull`; the code that validates it is baked into the
image and does not. Pull new config keys, skip the rebuild, and the running api rejects
its own repository's configuration file. Both keys above exist in `backend/app/core/settings.py`
on `main` — the image was simply older than the checkout.

Fix: `docker compose build && docker compose up -d`. Build everything, not one service.

### `ModuleNotFoundError: No module named 'yaml'` from a test run

You are running the wrong `pytest`. §1.

### `mypy` reports 144 errors

```
$ python3 -m mypy .
Found 144 errors in 31 files (checked 130 source files)
$ python3 -m mypy app
Success: no issues found in 67 source files
```

The gate is **`mypy app`**, which is what CI runs. `mypy .` also walks `tests/`, which
is not clean and is not checked. The errors are real but out of scope; a clean `mypy .`
is not a thing this repository has ever had.

### Tests fail differently on each run

Database contention. §6.

---

## 11. What is not verified here, and why

Stated so nothing in this document is mistaken for something it is not:

- **The GPU overlay was not run.** No GPU on this machine. Its compose configuration
  validates; that is all that is claimed.
- **The `ingest` profile was not started.** `docker compose --profile ingest config`
  validates, but `mediamtx` mounts `ops/mediamtx.yml`, which is gitignored and
  generated by `ops/make-ingest-config.sh` from a template. A fresh clone does not have
  that file. Starting the profile without generating it first is not something this
  document has tested — `ops/phone-over-internet.md` owns that path.
- **`docker compose up -d` was executed with port 80 already taken** by an unrelated
  listener on this machine. Every service came up; only `frontend` failed to bind, and
  it was then started on another port. The eight-service healthy state in §4.5 is real,
  with `frontend` on 8090 instead of 80.
- **The RTSP-publisher test was not run.** It needs `ops/get-mediamtx.sh`.
- **No camera was connected.** Everything about counting — calibration, the bed
  outline, live overlay — is [`ops/first-camera.md`](../ops/first-camera.md), and
  nothing in this document has exercised it.

---

## Where to go next

| For | Read |
|---|---|
| Connecting a camera and actually getting a count | [`ops/first-camera.md`](../ops/first-camera.md) |
| Host prep on a new machine, firewall, backups | [`ops/install.md`](../ops/install.md) |
| Deploying to a server, verification, rollback | [`ops/DEPLOY.md`](../ops/DEPLOY.md) |
| A camera the Docker host cannot reach | [`ops/phone-over-internet.md`](../ops/phone-over-internet.md), [`ops/usb-camera.md`](../ops/usb-camera.md) |
| What the detectors are and are not | [`models/README.md`](../models/README.md) |
| What the system is specified to do | [`docs/fsd.md`](fsd.md), [`docs/tdd.md`](tdd.md) |

**Keep this document current.** If you change `docker-compose.yml`, `.env.example`,
`backend/pyproject.toml`, `frontend/package.json`, the migrations or the test baselines,
change this file in the same pull request — and run the step you changed before you
write down what it does.
