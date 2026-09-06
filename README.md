# SackDetection

AI-based sack detection, counting and video analysis for mill vehicle-loading bays.

The system watches loading bays through CCTV, detects and tracks each individual
sack, and maintains a live **net count per vehicle** — sacks loaded minus sacks
removed — so a loading session ends with a number nobody had to tally by hand. The
same pipeline runs over operator-uploaded recordings (up to 2 GB) and plays them
back annotated. When the model is not confident it does not guess: it flags the
moment, saves the evidence, and routes it to operator review.

> ### ➜ Setting it up: [`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md)
>
> **macOS, Windows and Linux**, with the install commands for each — Homebrew, winget,
> apt — a fresh-clone transcript, both run paths, the tests and their real baselines, and
> a troubleshooting list of errors somebody actually hit. It states per command which
> platform it was run on.
>
> **The one thing to know before you start:** a stack running on your own machine can
> open a camera on the same network — *Add a camera*, paste the RTSP link, done. The Azure
> VM cannot, because `192.168.x.x` means "on the network of whoever is asking". That
> single difference decides whether you need a relay, and it is the first section of the
> guide. Cameras on a local stack: §9a.

> ### ➜ Running, but not doing what you expect: [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md)
>
> For somebody at a mill in front of the dashboard, organised by **what they can see**
> rather than by which subsystem is at fault — a camera that will not connect, a picture
> with the count stuck at zero, `Camera Offline` on a camera that is plainly on, several
> cameras where only some work, a count that looks wrong, a page that will not load. Any
> number of cameras, any mix of makes, direct on the LAN or pushed through the relay.
>
> It opens with **what working actually looks like**, screen by screen, because somebody
> who cannot recognise the working state cannot diagnose the broken one. Every message it
> quotes is the exact string the code produces, with the file and line of the component
> that renders it — and where a sentence exists that no screen shows, it says so.
>
> Connecting a camera in the first place is [`ops/first-camera.md`](ops/first-camera.md);
> RTSP addresses by make are [`ops/camera-brands.md`](ops/camera-brands.md).

## Status: pilot, not production

Read this before quoting anything about accuracy.

- **The detection-quality floor is not met.** NFR-204 asks for ≥ 0.97 precision and
  recall for the `sack` class on a held-out validation set from the deployment
  site's own cameras. The best measured figures are well below that, and the
  evaluation verdict on every shipped model is `BRING_UP`, not `PASS`. See
  [`GATES.md`](GATES.md) and the per-model `*.eval.json` files in
  [`models/`](models/).
- **No hand-counted reference clip exists yet** (DR-102). Until somebody at the site
  writes down what they counted, precision and recall for this footage cannot be
  measured at all — so the floor is not merely unmet, it is unmeasured.
- **The API says so; the dashboard does not.** This entry used to read *"The dashboard
  says so. While no model has been measured against a human count, every screen carries
  `Bring-up model — counts not production-valid`."* No screen carries it. The shell
  renders no banner strip, no model name and no accuracy wording, deliberately, and
  `frontend/src/__tests__/shell.test.tsx` asserts it does not. `model.banner` is still
  `true` in [`config/config.yaml`](config/config.yaml) and no longer puts anything on a
  screen. The fact now lives in `GET /api/health` as `"bring_up_model": true`, and in
  the per-model `*.eval.json` verdicts. Checked by loading the dashboard and Settings
  in a browser against a fresh install — [`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md) §9.
- **There is no authentication.** None. Access control is the host firewall's job
  and nothing else's — see [Security posture](#security-posture).

Closing the accuracy gap needs labelled frames from the deployment cameras and a
fine-tuning run ([`ops/install.md`](ops/install.md) §3a-bis and §3b). It is not a
configuration change.

## What it does

Fourteen modules, specified in [`docs/fsd.md`](docs/fsd.md) §1:

| Module | Responsibility |
|---|---|
| M1 | Camera registration, stream probing, quality floor, calibration editor |
| M2 | Detection and tracking (`sack`, `vehicle`) on sampled frames |
| M3 | Counting engine — the per-track state machine that commits count events |
| M4 | Vehicle and loading-session lifecycle |
| M5 | Multi-camera coordination for bays covered by more than one camera |
| M6 | Alerts and the operator review queue |
| M7 | Web dashboard — live counts, annotated overlay, settings |
| M8 | Uploaded video analysis through the identical M2→M3→M4 pipeline |
| M9 | Recording, evidence capture and retention |
| M10 | Operator corrections, audit trail and history |
| M11 | Recovery and catch-up after an outage |
| M12 | Object categories and selective counting (people, vehicles, animals) |
| M13 | Session archive, record and presentation |
| M14 | Detector selection and model evidence |

Two things worth knowing about the design, because both are load-bearing:

**The context model counts nothing, structurally.** A second COCO-pretrained
detector runs beside the sack detector so the video also shows people, vehicles and
animals with their own counters. Its classes are `human`, `animal` and
`road_vehicle`; the counting trackers consume only `sack` and `vehicle`, so a
context detection has no path to the sack count. `CompositeDetector` also refuses a
`sack` or `vehicle` arriving *from* that model. Details in
[`models/README.md`](models/README.md).

**A model that cannot count sacks cannot be selected for counting.** Detector choice
is validated against the model catalogue and its sidecar `role`, not against the
filesystem — a real, loadable ONNX whose class 0 happens to be `person` is refused
rather than quietly accepted.

## Run it locally

> **➜ [`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md) is the step-by-step guide, and it is
> a transcript rather than a description** — every command in it was executed against a
> pristine `git clone`, with the real error messages it hit on the way. Use it if you
> want a working install; the summary below is orientation, not instructions.
>
> It covers prerequisites with tested versions, the `.env` file, both the Docker Compose
> path and running backend and frontend directly, migrations, the test suites and their
> real baselines, and a troubleshooting list of errors somebody actually met.

Requires Docker with Compose v2. A GPU is needed for on-site throughput but not to
bring the stack up. **Per-platform prerequisites with install commands — Homebrew for
macOS, winget for Windows, apt for Linux — are [`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md)
§1a.** On Windows, work inside WSL2; that section says why.

```bash
cp .env.example .env
```

Then edit `.env`. Two entries have no working defaults on purpose:

- `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` — required whenever
  `object_store.enabled` is true, which it is by default. Compose refuses to start
  rather than exposing session video behind well-known credentials. The secret must
  be at least 8 characters.
- `POSTGRES_PASSWORD` **and** `DATABASE_URL` both carry the database password, and
  not written the same way: `POSTGRES_PASSWORD` is literal, `DATABASE_URL` is a URL
  so `: / ? # @ %` must be percent-encoded there. A raw `@` makes every service
  report `failed to resolve host '...@postgres'`, which looks like a network fault and
  is not one: SQLAlchemy splits the credentials off at the **first** `@`, so the rest of
  the password is read as the host name. Measured —
  `make_url("postgresql+psycopg://user:Admin@sack123@postgres:5432/db")` returns
  `host='sack123@postgres'`. `%` has to be encoded too (`%25`), because `make_url`
  percent-*decodes* what it hands back: `%` followed by two hex digits becomes a different
  character, so `%40` in the password arrives as `@`. `:`, `/`, `?` and `#` do parse
  correctly inside a `DATABASE_URL` password; encode them anyway, because one rule beats a
  rule with exceptions. **A camera RTSP URL is the opposite case and not this rule** — there
  the authority splits at the *last* `@`, so a raw `@` parses correctly while `/`, `?` and
  `#` end the authority (`docs/release-notes.md`).
  The simplest fix for both is a password of letters and digits only. `.env.example` has
  the full table.

Create the media root **before** the first `up` — containers run as uid 10001, and a
bind mount Docker auto-creates is root-owned, which breaks every media write:

```bash
mkdir -p data && sudo chown 10001:10001 data
docker compose up -d --build
```

On a host with an NVIDIA GPU and the container toolkit installed, add the overlay so
the camera and upload workers get the device:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

| Service | URL | Notes |
|---|---|---|
| Dashboard | `http://localhost/` | nginx, proxies `/api`, `/ws`, `/stream` to the API |
| API + OpenAPI docs | `http://localhost:8080/api/docs` | FastAPI |
| MinIO console | `http://localhost:9001` | S3 endpoint on `:9000` |
| Ingest (RTMP) | `rtmp://<host>:1935/phone/live` | `--profile ingest` only, see below |

PostgreSQL and Redis publish **no** host ports — they are reachable only on the
compose network.

> **Migrations are a step of their own. They do NOT run on api start.** This line
> previously read *"Alembic migrations run on API start, so there is no separate
> migrate step"*, and that was wrong — it is the reason a fresh clone appears broken.
> Nothing in the image, the compose file or the api's startup invokes Alembic. Without
> this command the api serves HTTP and 500s on every request with
> `relation "cameras" does not exist`, while `session-manager` crash-loops on
> `relation "sessions" does not exist`:
>
> ```bash
> docker compose run --rm --no-deps -T api alembic upgrade head
> docker compose restart api session-manager camera-workers upload-worker
> ```
>
> `ops/DEPLOY.md` §3 step 7 and `ops/install.md` §4 both say so — install.md having
> already been corrected for the same mistake once. This file was the one still
> disagreeing. Verified on a pristine clone —
> [`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md) §4.4 is the transcript.

First run, in this order — the order matters, because a camera with no calibration
counts nothing and a bay with no primary camera commits nothing:

1. Add cameras (RTSP URL or capture device).
2. Calibrate each one: loading-zone polygon, vehicle-bed reference band, and — for a
   camera looking *into* the bed — the fixed bed outline.
3. Mark a primary camera per loading area.
4. Check the live annotated overlay.

[`ops/install.md`](ops/install.md) is the authoritative bring-up guide and carries a
troubleshooting table. The most common "everything is green but counts stay at zero"
causes are all listed there.

**Cameras, whatever the make and however many.**
[`ops/first-camera.md`](ops/first-camera.md) is the guide: which of two completely
different setups you are doing (the stack on the camera's network, or not), how to find
any camera's RTSP address, every way it can fail and what to do about each, and what
running several cameras costs in frame rate.
[`ops/camera-brands.md`](ops/camera-brands.md) is the per-make address table — Hikvision,
Dahua and its OEMs, Axis, Reolink, TP-Link/Tapo, Uniview and ONVIF — and it marks which
of its rows are verified on hardware and which are transcribed from vendor documentation.

**Cameras that are not on the Docker host's network.** A phone or a USB camera can
be relayed in: [`ops/phone-over-internet.md`](ops/phone-over-internet.md),
[`ops/usb-camera.md`](ops/usb-camera.md), [`ops/usb-to-cloud.md`](ops/usb-to-cloud.md).
The `ingest` profile starts MediaMTX and is the only service in the stack that
listens on a public port, so it requires the `MTX_PUBLISH_*` credentials.

`MTX_INGEST_PATHS` is a comma-separated list of ingest paths — one per camera, each
`app/stream` — and leaving it unset means `phone/live` alone, exactly as before. Entry 1
takes `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS` and entry *N* takes `MTX_PUBLISH_USER_N` /
`MTX_PUBLISH_PASS_N`, so **the list is positional and reordering it moves credentials
between paths**; `ops/make-ingest-config.sh` prints the pairing on every run because it
cannot validate what you intended. Applying any change to the list needs
`docker compose --profile ingest up -d --force-recreate mediamtx`, which **drops whatever
is publishing at that moment** — every live publisher has to reconnect.

## Develop and test

```bash
# Backend — needs a live PostgreSQL; see docs/LOCAL-SETUP.md §6 for the one-liner
pip install -e './backend[dev]'
cd backend && python3 -m pytest -q          # unit + integration
python3 -m ruff check . && python3 -m mypy app

# Frontend
cd frontend && npm ci
npm test            # vitest
npm run lint        # tsc --noEmit
npm run dev         # vite dev server
```

`mypy app`, not `mypy .` — that is what CI gates on. `mypy .` also walks `tests/`,
which is not clean and is not checked: it reports 144 errors in 31 files. This line
used to say `python3 -m mypy .`.

**On Windows, `python3` is spelled `py -3`** — `python3.exe` there is an App Execution
Alias that opens the Microsoft Store instead of running Python. The `-m` prefix matters on
every platform: a bare `pytest` or `mypy` resolves to a standalone tool environment
without this project's dependencies, and *partially* passes rather than failing cleanly.
[`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md) §1 and §1a have both traps with their real
error text.

On a fresh clone the suites give **1751 passed / 8 skipped** (backend) and **252
passed** (frontend). Eight skips, not five: five need a reachable MinIO, one needs a
real RTSP publisher (`ops/get-mediamtx.sh`), and two need site footage that is
deliberately not committed. All eight are statements about the machine, not the code —
[`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md) §6 lists them with their own skip reasons.

Two pytest markers gate the slow paths: `slow` (the real-RTSP soak in
`test_live_stream_lag.py` and the NFR-101 tail check in `test_acceptance.py` — each
measures a real server or this host rather than the code) and `postgres` (needs a live
PostgreSQL). Nothing runs the `slow` ones on a schedule: CI deselects them (`-m "not
slow"`, `ci.yml` line 69) and `.github/workflows/` holds only `ci.yml`, so they are
evidence only when somebody runs them. ONNX Runtime
is an optional extra (`./backend[onnx]`), deliberately: the counting path stays
provable with no inference runtime installed at all.

> **The test fixtures DROP the schema of whatever database `DATABASE_URL` names.**
> `fresh_migrated_engine` in `backend/tests/dbutil.py` runs `DROP SCHEMA public CASCADE`
> before migrating. Never point it at a database another process is using — including
> your own dev database. Failures that move around between runs are the symptom.

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs **five** jobs — backend
(ruff, format, mypy, tests, plus a **100 % branch coverage gate on the counting
engine**), security (bandit, `pip-audit` over both the shipped closure and the full
environment), compose validation including the GPU overlay, ops-scripts, and frontend
(`npm ci`, `npm test -- --run`, `npm run build`, `npm audit`, lines 239-257). This said
"four jobs" and listed four of the five; `ops-scripts` has been in the file since it was
written. Counted from the file rather than from memory, because a stale count here is
what a claim that a job does not exist at all gets built on.

None of it has ever executed: every run of every job completes `failure` in 1-3 seconds
with no steps and `runner_id: 0` (**SAC-77**), so these are the gates a contributor has
to run locally — the workflow file is a description of what should happen, not evidence
that it did.

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI API, session manager, camera supervisor, upload worker, vision pipeline, Alembic migrations, tests |
| `frontend/` | React + TypeScript + Vite + Tailwind dashboard |
| `config/config.yaml` | Every tunable threshold and limit; bind-mounted read-only |
| `models/` | Shipped ONNX detectors with `.meta.json` / `.eval.json` sidecars — read [`models/README.md`](models/README.md) before quoting a number |
| `training/` | Fine-tune, evaluate, export, register scripts; synthetic data generator; per-site records under `training/sites/` |
| `tools/` | `analyse_clip.py`, `compare_detectors.py`, `traceability.py` |
| `ops/` | Host prep, bring-up, ingest and relay guides; backup script; nginx and MediaMTX config |
| `docs/` | FSD, TDD, UX design, threat model, security verdict, test exit report, traceability, release notes |
| `programs/sack-detection/` | BRD, program profile, per-ticket review records |
| `GATES.md` | Gate ledger — what was approved, when, and what was explicitly not |

Model weights, training run outputs and the site working area are **not** in git:
`runs/`, `work/`, `training/runs/`, `*.pt`, `*.engine`, and any loose `yolo*.pt` /
`yolo*.onnx` at the repo root (ultralytics downloads its weights into the working
directory). `models/*.onnx` is the one deliberate exception, so a fresh clone runs.
See [`.gitignore`](.gitignore), which explains each rule.

## Documentation map

| Document | Location |
|---|---|
| Business Requirements Document | [`programs/sack-detection/brd.md`](programs/sack-detection/brd.md) |
| Program profile (Gate 0) | [`programs/sack-detection/program.yaml`](programs/sack-detection/program.yaml) |
| Functional Specification | [`docs/fsd.md`](docs/fsd.md) |
| Technical Design | [`docs/tdd.md`](docs/tdd.md) |
| UX design | [`docs/ux-design.md`](docs/ux-design.md) |
| Threat model | [`docs/threat-model.md`](docs/threat-model.md) |
| Security verdict | [`docs/security-verdict.md`](docs/security-verdict.md) |
| Test exit report | [`docs/test-exit-report.md`](docs/test-exit-report.md) |
| Requirement traceability | [`docs/traceability.md`](docs/traceability.md) |
| Release notes | [`docs/release-notes.md`](docs/release-notes.md) |
| Acceptance verdicts (generated) | [`docs/acceptance-report.json`](docs/acceptance-report.json) |
| Local setup on macOS, Windows or Linux, from a fresh clone | [`docs/LOCAL-SETUP.md`](docs/LOCAL-SETUP.md) |
| Pinned dependency versions (generated; `pyproject.toml` is authoritative) | [`backend/requirements.txt`](backend/requirements.txt) |
| Host prep and bring-up | [`ops/install.md`](ops/install.md) |
| Model provenance and measurements | [`models/README.md`](models/README.md) |
| Site fine-tuning records | [`training/sites/README.md`](training/sites/README.md) |
| Gate ledger | [`GATES.md`](GATES.md) |
| Agent role charters | [`.claude/skills/roles/`](.claude/skills/roles/) |

Live project tracking: [Jira SAC](https://sharpmindlabs.atlassian.net/jira/software/projects/SAC/boards/830)
and [Confluence](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/overview).

## Security posture

**The MVP has no authentication or authorization** (R-06, NFR-501). Anyone who can
reach the dashboard, API, streams or uploads has full operator access. Network
isolation is therefore mandatory, not advisory: the host firewall must restrict
ports 80, 8080, 9000 and 9001 to the operator subnet, and verifying that from a
non-operator subnet is a release checklist item.

Secrets live in `.env`, which is gitignored (`.env.example` is the tracked
template). `config/config.yaml` is committed and contains no credentials — the
object-store keys come from the environment. `ops/mediamtx.yml` is generated from
its template because it holds the ingest publish password, and is gitignored too.

Backups are `ops/backup.sh` via cron. A backup nobody has restored is not a backup;
`ops/install.md` §4 has the restore rehearsal.

## How work flows here

Built and operated by an agentic SDLC: Claude agents do the work, a human approves
at the gates.

1. Every change rides a branch and lands via pull request.
2. Tests are written before code.
3. A different agent reviews every pull request; an author never merges its own
   change unreviewed. Architecture-sensitive paths get a tech-lead review;
   risk-tagged paths get a security review.
4. Every PR carries what / why / risk / tests / rollback, a linked Jira ticket and a
   Confluence solution note.
5. Human gates: 0 scope, 1 design, 3 plan, 5 security risk, 6 change advisory,
   7 production. Nothing crosses a gate without explicit human approval, and no
   agent deploys to production.
