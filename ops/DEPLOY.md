# Deploying the sack counting system

For somebody with SSH access to the VM. It assumes no knowledge of how the system was
built. Everything here is a command you can copy; where a value has to come from you,
it is written `<like-this>`.

**Host prep for a brand new machine** — drivers, disks, time sync — is
`ops/install.md`. This document is about getting the software on and knowing whether
it worked.

---

> ## ⚠ READ THIS BEFORE YOU DEPLOY
>
> **This system has no login.** There is no username, no password, no session — by
> design, deferred to v2 (BRD C6, recorded as risk **R-06**). Anyone who can reach it
> can watch live camera video of identifiable workers, download recorded footage, and
> post corrections that change counted figures.
>
> **The VM it runs on has a public IP address, and its network security group
> currently allows ports 80 and 1935 from the entire internet.** That is written down
> in `docs/release-notes.md` as an open item on the go-live checklist: *"NSG
> restricted: 1935 to the publishing phone's address, 80 to the operator subnet. Both
> are open to the internet as this is written."*
>
> **So: deploying this as it stands publishes an unauthenticated video system to the
> internet.** Not "in theory" and not "if someone finds it" — port 80 answers to
> anybody who connects. The deploy script cannot fix this, because the exposure is in
> the cloud network configuration and not in the code.
>
> **Restrict the network first — §7 has the exact commands.** If you cannot do that
> before you deploy, deploy and then do it immediately, and treat everything the
> cameras saw in between as having been publicly readable.

---

## 1. What gets deployed

Eight containers, from this one repository:

| Container | What it is | Fails how |
|---|---|---|
| `postgres` | PostgreSQL 16 — every count, load and correction | nothing works |
| `redis` | Redis 7 — live counts and worker heartbeats | dashboard loads, nothing is counted |
| `minio` | Object store for session archives | archives cannot be stored |
| `api` | FastAPI — the REST API and WebSocket | dashboard has no data |
| `session-manager` | Opens and closes loads | trucks never get a load |
| `camera-workers` | One supervisor, one process per camera | **nothing is counted** |
| `upload-worker` | Analyses uploaded video files | uploads sit in PROCESSING |
| `frontend` | The built dashboard, served by nginx, which also proxies the API | no dashboard |

A ninth, `mediamtx`, exists only behind `--profile ingest` for a phone that pushes
video in over the internet (`ops/phone-over-internet.md`). If you are not doing that,
you never start it and port 1935 never opens.

What is published on the host, and to where:

| Port | Bound to | What |
|---|---|---|
| **80** | `0.0.0.0` | Dashboard and API. **No login.** Restrict it — §7 |
| 8080 | `127.0.0.1` | The api directly. Loopback by default; nothing needs it |
| 9000 / 9001 | `127.0.0.1` | MinIO API and console. Loopback by default |
| 1935 | `0.0.0.0` | RTMP ingest, **only** with `--profile ingest` |
| 5432, 6379, 8554 | not published | Reachable only between containers |

---

## 2. First run only: prepare the host

SSH in, then:

```bash
# 1. The checkout
sudo mkdir -p /opt/sackcount && cd /opt/sackcount
sudo git clone <repository-url> SackDetection
cd SackDetection

# 2. The data directory. The containers run as uid 10001 and are NOT root, so this
#    has to exist and be owned by 10001 BEFORE the first start. If Docker creates it
#    instead it will be root-owned, and every service silently loses the ability to
#    write clips, archives and logs.
sudo mkdir -p /data && sudo chown 10001:10001 /data

# 3. The environment file
sudo cp .env.example .env
sudo nano .env          # see below — every REPLACE_ME must go
```

### What to set in `.env`

`.env.example` explains every variable in place. The five that **must** be set, and
that the stack refuses to start without:

| Variable | Secret? | Notes |
|---|---|---|
| `POSTGRES_PASSWORD` | **yes** | Letters and digits only saves you the trouble below |
| `DATABASE_URL` | **yes** (contains the password) | Same password, **percent-encoded** |
| `REDIS_URL` | no | `redis://redis:6379/0` |
| `MINIO_ACCESS_KEY` | treat as private | The object store's user |
| `MINIO_SECRET_KEY` | **yes** | **At least 8 characters** or MinIO will not start |

Also set `MEDIA_ROOT=/data` and `TZ` for the site.

> **The database password is written twice and not the same way both times.**
> `POSTGRES_PASSWORD` takes it literally. `DATABASE_URL` is a URL, so `@ : / ? # %` must
> be percent-encoded there — `@` becomes `%40` and `%` becomes `%25`. Leave a raw `@` and
> every service reports `failed to resolve host 'rest-of-password@postgres'`, which reads
> as a broken network and is not one. (Measured, because this paragraph has been wrong in
> both directions: SQLAlchemy splits the credentials off at the **first** `@`, so
> `make_url("postgresql+psycopg://user:Admin@sack123@postgres:5432/db")` returns
> `host='sack123@postgres'`. `:`, `/`, `?` and `#` in the password do parse correctly here;
> encode them anyway. A camera RTSP URL is the opposite case — `urllib` splits at the *last*
> `@` — and a correction that carried that result across to this paragraph was wrong.)
> **A password of letters and digits only avoids the whole subject.**

There are no default credentials anywhere in this stack, deliberately. `docker
compose` will refuse to start and name the variable it wants; `ops/deploy.sh` refuses
earlier still, and also refuses while any `REPLACE_ME` placeholder is left in `.env`.

Now go and do §7. Then come back.

---

## 3. Deploy

One command, from the repository root:

```bash
cd /opt/sackcount/SackDetection
sudo ./ops/deploy.sh 2>&1 | tee -a /data/logs/deploy.log
```

That is the whole deployment. It:

1. checks docker, `.env`, every credential, the compose files and the data directory —
   and stops before changing anything if any of that is wrong;
2. tags the images currently running `:previous`, and notes the current commit;
3. **takes a database dump before any migration runs**, and refuses to continue if it
   cannot write one;
4. fast-forwards the checkout;
5. rebuilds **every** image (`docker compose build api` would build one of five —
   that mistake once left three workers running last week's code after a deploy that
   looked successful);
6. starts postgres, redis and minio and waits for their healthchecks;
7. runs `alembic upgrade head` — **migrations are not automatic**, and a deploy
   without this step fails later with `column ... does not exist`;
8. starts the rest of the stack;
9. checks health *through nginx* and reads the answer, not just the status code;
10. **puts the previous version back if that check fails.**

Useful flags: `--dry-run` prints every command and changes nothing; `--no-git` deploys
the tree as it stands; `--timeout 300` waits longer on a slow host; `--ref <commit>`
deploys a specific commit — which is also how you redeploy an older one on purpose.
`./ops/deploy.sh --help` lists them all.

It is safe to run twice. It never removes a volume, never runs `docker compose down
-v`, and never downgrades the database.

Exit codes, if you are calling it from something else:

| Code | Meaning |
|---|---|
| 0 | deployed and healthy |
| 1 | deploy failed, rolled back, healthy again on the old version |
| 2 | deploy failed, rolled back, **still unhealthy — needs a person** |
| 3 | preflight failed; nothing was changed |
| 4 | another deploy is already running |

---

### 3.1 Deploying from a machine that is not the VM

`ops/deploy-to-vm.sh` does the whole thing — preflight, transfer, `ops/deploy.sh`, verify —
from anywhere `az` is authenticated. Run `./ops/deploy-to-vm.sh --dry-run` first: it prints
every command it would send and changes nothing.

It exists because the VM has been deployed by hand through `az vm run-command` three times
— 20 August, 21 August and 7 September — and the procedure was reconstructed from scratch
each time. `GATES.md` carries five `Deployed | YES` rows, but only three of them name
`run-command` or the chunked patch; the other two record a deployed tree without a
mechanism, so counting them would overstate what this script replaces. The record is the
20 August entry in
`docs/release-notes.md` and `GATES.md` rows 1294 and 1787.

Four things about it are deliberate:

* **It never handles a credential.** `az` must already be authenticated; the script checks
  and refuses otherwise. Nothing sensitive goes into a run-command script body, because
  Azure retains those bodies in the VM's command history.
* **A dirty VM tree stops the deploy.** It is not overwritten. Somebody changed the machine
  by hand and that is a decision for a person.
* **The patch is hash-verified before it is applied.** On 21 August a chunked transfer was
  silently truncated because one chunk never arrived (`GATES.md:1437`); only the sha256
  caught it. The script refuses to apply a patch that fails its hash.
* **Verification reads the payload, not the status code.** `/` must contain this app's
  title, because nginx answers 200 with its own placeholder when the frontend image is
  broken. That is SAC-72's finding; the ticket is in Jira and `GATES.md:1793` links its
Confluence note, so the wording here is a paraphrase rather than a quotation — there is
no solution-note file in this tree to quote from.

Transport is decided at run time: it probes `git fetch` on the VM and falls back to the
chunked patch when that fails, because the VM holds no git credential **until §3.2 is set
up**. After that it holds a read-only deploy key and the fetch probe succeeds, so this
script's patch path becomes the fallback it was always meant to be rather than the only
route.

The VM in the deployment record is **Ubuntu 22.04**, name **`sackcount`**, resource
group **`SACKCOUNT-RG`**, and the checkout lives at **`/opt/sackcount/SackDetection`**.
Its public IP is deliberately not written here, because this file ships in the offline
bundle and an address belonging to one deployment must not travel to somebody else's site.
`ops/deploy-to-vm.sh` resolves it from the VM name through `az`, and
`test_no_real_address_or_mac_ships_outside_the_named_exemptions` fails if it comes back.
What still ships is one exempt **file**, `docs/release-notes.md`, and the test's comment
enumerates the three literals in it: the VM's address twice, and a MAC once. `GATES.md`
carries the address too but is on `MUST_NOT_SHIP`, so it never reaches a bundle and this
rule never sees it. Not "the one place" — that comment records an earlier version of
itself saying exactly that and being wrong about its own subject, and this sentence is not
going to be the second. The VM name is written here because it was not:
§1 recorded the resource group alone (this section is new, and the paragraph moved here
out of it), `ops/deploy-to-vm.sh` filled the gap with the repository's name, and
`az vm show -g SACKCOUNT-RG -n SackDetection` answers `ResourceNotFound`. Resource-group
names are case-insensitive in ARM, so `sackcount-rg` in §7.1 resolves too — the VM name
was the only thing ever wrong. It has **no GPU** — no
GPU size can be allocated on that Azure subscription — so do **not** pass `--gpu`.
Adding the GPU overlay on a host with no NVIDIA runtime fails the deploy.

---

### 3.2 Deploying automatically when `main` moves

**Read §3.3 first, and note which of the two you can actually use today.** §3.3's pipeline
is the better mechanism and needs GitHub Actions to be running. Actions on this repository
is **down as of 7 September** — every run since dies in about four seconds with 404 logs —
so until it recovers this timer is the route that works, and §3.3 is the one to set up when
it does. Both can be installed; the timer stands down on its own while §3.3's runner is
present.

`.github/workflows/ci.yml` does not deploy. Its five jobs are `backend`, `security`,
`compose`, `ops-scripts` and `frontend`, and every lowercase `deploy` in it is either a
comment or a *test of* `ops/deploy.sh` — that it is executable, that `--help` runs, that
no script in `ops/` can destroy the database — never a run of it. (`grep -in deploy` also
finds line 208, an `::error::` message in the `compose` job's `.env.example` guard that
names this file. Still not a deploy.) `deploy.yml`, added for §3.3, is the workflow that
does; before it existed a push to `main` updated GitHub and left the VM on whatever commit
it last pulled, which is what this timer was written for.

Two scripts change that, and the direction they run in is the point: **the VM pulls.**

| | |
|---|---|
| `ops/vm-autodeploy-install.sh` | run once, on the VM, as root |
| `ops/vm-autodeploy.sh` | run by a systemd timer every 2 minutes thereafter |

```bash
# on the VM, once
sudo /opt/sackcount/SackDetection/ops/vm-autodeploy-install.sh
```

It generates a deploy key, points `origin` at SSH, puts `HEAD` back on `main` with an
upstream, installs `sackcount-autodeploy.timer`, and prints a public key. Add that key at
**Settings → Deploy keys → Add deploy key**, leaving *Allow write access* **unchecked**.
Within two minutes of adding it the VM deploys `main` on its own, and nothing needs
pasting into a Run command box again.

**Why the VM pulls rather than CI pushing.** A deploy job in Actions needs a credential
that reaches production — an Azure service principal or an SSH key — stored in GitHub
where every workflow run can read it. Pulling needs no inbound credential at all: the
only secret is a read-only deploy key generated on the VM that never leaves it, so
nothing outside the VM can start a deploy and nothing outside the VM has to be trusted
with one. And it does not depend on CI, which **is currently down on this repository** —
every run since 7 September dies in about four seconds with logs answering 404. It is not
that CI never works: run 454 on `main` passed in 680 seconds on 6 September, the day before
this section was written, and 148 runs have completed on `main`. That is the point. A deploy
step in Actions is available exactly when Actions is, and the two outages this project has
had were both in Actions. (Earlier prose in `docs/github-completeness.md` and
`docs/release-notes.md` says CI "has never executed"; that was true when written and is not
now. Corrected here rather than there, because those are dated records.)

**Why a deploy key and not a PAT.** It is scoped to one repository, it cannot push, and
revoking it is one click that breaks nothing else. The install script prints only the
public half; the private half is written to `/root/.ssh/` and never printed, because the
script is meant to be pasted into Azure's Run command box and Azure keeps those bodies in
the VM's command history — a rule the 20 August release note states and which predates
this section by three weeks. It was broken once, on 7 September, when a PAT went into a
Run command body during a hand deploy and now has to be rotated; that deploy and its
consequences are recorded in `docs/release-notes.md`.

**What it refuses to do**, each of which is a deploy that does not happen rather than a
deploy that goes wrong:

| Situation | What happens |
|---|---|
| `main` has not moved | nothing, silently — a timer that logs every 2 minutes fills the disk it shares with the video |
| any of the refusals below persists | logged **once**, then only when it changes. Each of them lasts until a person acts, and the one that made this necessary is the gap between running the install script and authorising the deploy key: `git fetch` fails throughout. `systemctl status sackcount-autodeploy` still says why the current run did nothing, because stderr is written every time |
| `main` was force-pushed backwards | refused and logged. Reverting production unattended is a person's call |
| the checkout is dirty, or on another branch | refused. Somebody is working there |
| `HEAD` is detached | refused, naming the fix. The 7 September hand deploy's `git checkout FETCH_HEAD` left it that way (`docs/release-notes.md`), so this is not hypothetical |
| the deploy fails its health gate | `ops/deploy.sh` rolls back and the log says which of its exit codes came out |

**It does not gate on CI, deliberately.** `ops/deploy.sh` already health-checks through
nginx reading the payload and rolls back on failure, so a bad commit costs a rollback and
not an outage. Asking GitHub whether a commit is green would need an API token on the VM,
and CI is down as of 7 September — a gate on it would mean nothing deploys at all until
somebody fixes Actions, rather than deploying only what is green. When CI is healthy that
gate is worth adding, and the note below says what it would take.

Its exit codes, because a wrapper's codes are what a timer and an operator read:

| Code | Meaning |
|---|---|
| 0 | nothing to do, or deployed and healthy |
| **10** | **`ops/vm-autodeploy.sh` itself refused, before any deploy was attempted** — one of the rows above |
| 1–4 | passed straight through from `ops/deploy.sh`; its header documents each |

10 rather than 1 for a refusal, because `ops/deploy.sh` already uses 1 for something much
worse — *deploy failed, rollback ran, the stack is healthy again on the OLD version.* The
refusals are the codes this wrapper emits most often, and exiting 1 on them told
`systemctl status` that production had been rolled back when nothing was attempted at all.
A `set -e` abort inside the wrapper (an unreadable `$APP_DIR`, an unopenable lock file)
still exits 1 and is indistinguishable from `ops/deploy.sh`'s 1 on the code alone — read
the log, which names which one happened.

Where to look when it matters:

```bash
tail -f /data/logs/autodeploy.log             # the record: what deployed, when, and the outcome
systemctl status sackcount-autodeploy.service # the run happening now
systemctl list-timers sackcount-autodeploy    # when it next fires
systemctl disable --now sackcount-autodeploy.timer   # stop it deploying while you work on the host
```

---

### 3.3 Deploying automatically on every push — the pipeline

`.github/workflows/deploy.yml` runs on every push to `main` and deploys that commit to the
VM, and **no credential is stored in GitHub for it.** One caveat on "every": with
`concurrency` serialising deploys, a run queued behind one in flight is superseded when a
newer push arrives — so the tip always lands and intermediate commits may be skipped, which
is the right behaviour and not what "every push deploys" would suggest.

```bash
# on the VM, once — the token comes from the GitHub page named below
sudo REG_TOKEN=<token> /opt/sackcount/SackDetection/ops/runner-install.sh
```

Get the token at **Settings → Actions → Runners → New self-hosted runner**. It is
expires in an hour and can only register a runner — the script stores it nowhere. (Earlier
text here called it single-use as well; GitHub documents the expiry and not that, so the
claim is dropped rather than repeated.) That is the only step, and there is not a second one.

**Why a self-hosted runner rather than a hosted one reaching in.** A hosted runner needs a
credential that reaches production — an Azure service principal or an SSH key — held in
repository secrets where every workflow run in the repository can read it. A self-hosted
runner dials *out* to GitHub and GitHub never dials in, so there is nothing inbound to
store and nothing to rotate.

**It also solves the problem every hand deploy in this project came from.** The VM holds no
git credential, which is why the tree has previously moved as a chunked patch. On a
self-hosted runner `actions/checkout` runs *on the VM* using the automatic per-run
`GITHUB_TOKEN`, so the code arrives with nothing pasted and nothing kept. The workflow then
fetches that commit into `/opt/sackcount/SackDetection` **from the runner's own workspace on
local disk** — no network, no credential — which keeps the deployed checkout's history, so
`ops/deploy.sh --ref <sha>` rollback still works. `rsync` would have been simpler and would
have left the deployed tree unable to say which commit it is.

What the job does, in order, and what stops it:

| Step | Refuses when |
|---|---|
| check out the pushed commit (full history, for rollback) | — |
| fetch it into the deployed checkout and detach onto it | `/opt/sackcount/SackDetection` has uncommitted changes — somebody is working on the host |
| `sudo ops/deploy.sh --no-git` | any of its own nine stages; it rolls back and the job fails with its exit code |
| assert `<title>Sack Count</title>` and `/api/health` | `/` answers without the title — nginx serving its own placeholder — or `db`/`redis` are false |

`--no-git` because the step before it already moved the tree; `ops/deploy.sh`'s own step 5/9
would try to fast-forward from `origin`, which is the fetch the VM cannot do.

The title is asserted rather than the status code for the reason §3.1 gives: nginx answers
**200** with a placeholder when the frontend image has no bundle in it, so a status-code
check passes the exact failure this gate exists to catch.

**The runner is not root.** `ops/runner-install.sh` gives it its own unprivileged account
and exactly two `NOPASSWD` rights — `ops/deploy.sh`, and `git -C` on the deployed checkout.
A blanket `NOPASSWD: ALL` would make a workflow file a root shell on the production host,
and a workflow file is editable by anyone who can push.

`concurrency: deploy-vm` with `cancel-in-progress: false`: one deploy at a time, and never
cancel one mid-flight, because `ops/deploy.sh` takes a database dump and moves image tags
and being interrupted between those is the one state its rollback cannot reason about.

Where to look:

```bash
journalctl -u 'actions.runner.*' -f          # the runner, on the VM
cd /opt/actions-runner && ./svc.sh status    # is it up
cd /opt/actions-runner && ./svc.sh stop      # stop deploying while you work on the host
```

§3.2's timer is the fallback for when Actions itself is down, **which it is as of
7 September** — so on this host, today, §3.2 is what deploys and this section is what to
set up when Actions recovers.

The two are safe together, but not for the reason an earlier version of this line gave. It
said the timer "only acts when `main` has moved and the tree is clean, which a completed
pipeline deploy has already made false". Wrong in mechanism and in outcome: a pipeline
deploy leaves the checkout **detached**, and the timer's first check refuses a detached
HEAD — so it refused on every firing, exit 10, systemd permanently red, telling the
operator to undo the pipeline's own state. What actually makes them safe is that
`ops/vm-autodeploy.sh` now **stands down** while a runner service is installed, and says
so. To hand deploys back to the timer, stop the runner.

---

## 4. Verify it came up

The deploy script does all of this and rolls back if it fails. Do it by hand when you
want to look for yourself.

### Every container running

```bash
docker compose ps
```

Eight services, all `running`. `api` and `frontend` should also read `(healthy)`.
Anything `restarting` is crash-looping — go to §8.

### The dashboard and the API

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1/          # 200 — the SPA
curl -sS http://127.0.0.1/api/health                                 # the JSON below
```

**Reading `/api/health` is the part that matters, and a `200` on its own means very
little.** The api answers 200 with `"db": false` when the database is unreachable — on
purpose, so the dashboard can say what is wrong instead of failing to load. Check the
fields:

```bash
curl -sS http://127.0.0.1/api/health | python3 -m json.tool | head -40
```

| Field | Must be | If it is not |
|---|---|---|
| `db` | `true` | The api cannot reach PostgreSQL. Check `DATABASE_URL` — §8 |
| `redis` | `true` | No live counts and no heartbeats |
| `workers["session-manager"]` | `true` | Loads never open or close |
| `workers["camera-supervisor"]` | `true` | **Nothing is being counted** |
| `workers["camera-worker:<id>"]` | `true` per camera | That camera is not being read |
| `cameras[].status` | `OK` per camera | `OFFLINE` is a camera, a URL or a password — not a bad deploy |

Fetching it on **port 80 rather than 8080** is deliberate: it goes through nginx, which
is the path a person's browser uses. The api being fine while nginx sends to a stale
address is a real failure that has happened here — every page answered `502 Bad
Gateway` while the api logged a clean startup.

### Migrations actually applied

```bash
docker compose run --rm --no-deps -T api alembic current
docker compose run --rm --no-deps -T api alembic heads
```

The two must name the same revision. If `current` is behind, or empty, migrations did
not run:

```bash
docker compose run --rm --no-deps -T api alembic upgrade head
```

`alembic current` printing nothing at all means the database has no tables yet — this
is a first deploy that has not migrated.

### The whole picture

`docker compose logs --tail=50 api session-manager camera-workers` should show startup
lines and no tracebacks.

> **There is no System page on the dashboard.** This paragraph used to continue: *"On
> the dashboard, **Settings → System**: every service chip green. A red chip means
> nothing is being counted, whatever the camera dots say."* Do not look for it — the
> dashboard has five routes (`/`, `/cameras`, `/cameras/:id`, `/loads`, `/loads/:id`,
> `/settings`) and Settings holds loading points, how loads start, what each camera
> counts, recording retention and cross-checking. No System section, no service chips.
>
> **`/api/health` on port 80 is the check, and it is the whole check** — the field
> table above is the green-chip list, in the only place it exists. (`GET
> /api/system/settings`, referenced in a comment in `config/config.yaml`, is not a
> route either; it returns `{"detail":"Not Found"}`.) Verified by loading every page in
> a browser against a healthy stack — `docs/LOCAL-SETUP.md` §9.

---

## 5. Everyday operations

```bash
# Logs, live
docker compose logs -f api session-manager camera-workers

# Restart one service (no code change)
docker compose restart camera-workers

# Pick up a change to .env — restart is NOT enough, it reuses the old environment
docker compose up -d --force-recreate

# Nightly backups (ops/backup.sh, 7-day rotation)
crontab -e
# 30 1 * * * /opt/sackcount/SackDetection/ops/backup.sh >> /data/logs/backup.log 2>&1
```

**A backup nobody has restored is not a backup.** `ops/install.md` §4 has the restore
rehearsal; do it once before go-live.

Disk: container logs are capped (10 MB × 3 per container), but video is not. Watch
`/data`. At 95% full the system stops recording and refuses uploads and **keeps
counting** — that is deliberate, not a fault.

Do **not** run `docker image prune` right after a deploy: it deletes the `:previous`
images a rollback needs. Prune when you are happy with the running version.

---

## 6. Rolling back

`ops/deploy.sh` rolls back on its own if the health check fails. You are here because
you want to undo a deploy that *passed* — it came up healthy and is behaving wrongly.

```bash
# Fastest, if the previous images are still on the host (they are, unless you pruned):
docker tag sackcount-api:previous            sackcount-api:latest
docker tag sackcount-session-manager:previous sackcount-session-manager:latest
docker tag sackcount-camera-workers:previous  sackcount-camera-workers:latest
docker tag sackcount-upload-worker:previous   sackcount-upload-worker:latest
docker tag sackcount-frontend:previous        sackcount-frontend:latest
git reset --hard <the-previous-commit>
docker compose up -d --force-recreate
```

or, to rebuild the previous commit from source instead:

```bash
sudo ./ops/deploy.sh --ref <the-previous-commit>
```

The previous commit is in the deploy log (`/data/logs/deploy.log`) — the script prints
`commit` on success and the rollback command in its summary. `git log --oneline -5`
also has it.

**The database is not rolled back, and that is on purpose.** `alembic downgrade` on a
live database can drop columns and everything in them. These migrations are additive,
so the previous code runs against the newer schema. If you genuinely need the old
schema, that is a restore from the pre-deploy dump in `/data/backups/predeploy-db-*.sql.gz`
and a decision for a person, not a script.

Nothing in the rollback path removes a volume. **Never `docker compose down -v`** —
that deletes the database.

---

## 7. Restricting the network — do this

The system has no authentication of its own. **The network is the entire security
control.** Two layers, and you need both: the Azure network security group, and the
firewall on the VM itself.

### 7.1 Azure network security group

Portal: **Virtual machine → Networking → Network security group → Inbound security
rules.** Resource group `sackcount-rg`.

| Port | Source must be | Why |
|---|---|---|
| **80** | your operator subnet or office IP — **never `Any`/`0.0.0.0/0`** | Dashboard and API, no login on either |
| **1935** | the publishing phone's public IP only — and only if you use RTMP ingest | Anybody who reaches it can feed video into your counter |
| 22 | your admin IP | SSH |
| everything else | deny | 8080, 9000, 9001, 5432 are loopback or unpublished; do not open them |

With the Azure CLI, substituting your own values:

```bash
RG=sackcount-rg
NSG=<your-nsg-name>          # az network nsg list -g $RG -o table
OPERATOR=<your.office.ip.or.cidr>

# Dashboard: operator network only
az network nsg rule update -g $RG --nsg-name $NSG --name <the-port-80-rule> \
  --source-address-prefixes "$OPERATOR"

# RTMP ingest, only if you use it. The existing rule is called AllowRTMP1935.
az network nsg rule update -g $RG --nsg-name $NSG --name AllowRTMP1935 \
  --source-address-prefixes "<phone-public-ip>/32"

# Check what you actually have, and read the Source column of every Allow rule:
az network nsg rule list -g $RG --nsg-name $NSG -o table
```

A phone on mobile data changes address. When publishing stops working, re-check
`ifconfig.me` on the phone before assuming anything else is broken.

### 7.2 Host firewall on the VM

```bash
# Allow SSH FIRST. Enabling ufw without this locks you out of the machine.
sudo ufw allow from <your-admin-ip> to any port 22 proto tcp
sudo ufw default deny incoming
sudo ufw allow from <operator-subnet> to any port 80 proto tcp
sudo ufw enable
sudo ufw status verbose
```

### 7.3 Confirm it from outside

From a machine that is **not** on the operator network:

```bash
curl -sS --max-time 5 http://<vm-public-ip>/api/health   # must FAIL/time out
nc -zv <vm-public-ip> 8080                               # must be refused
nc -zv <vm-public-ip> 5432                               # must be refused
nc -zv <vm-public-ip> 9000                               # must be refused
```

Those four checks are a release condition (`docs/security-verdict.md` §3), and they
are the only part of this that cannot be verified from the repository. **Write the
result down** — the security package has a place for it and it is currently blank.

### 7.4 What this still does not fix

Restricting the network does not add authentication. Everyone who can reach the
dashboard has full control of it, and corrections are attributed to nobody. Corrections
are append-only and the AI's original count is immutable, so tampering is *visible*
rather than silent — that is the whole of the mitigation. R-06 needs a named person to
accept it in writing; it is not closed by anything in this document.

---

## 8. When the health check fails

The deploy script will already have rolled back and told you which check failed. Work
down this table.

| Symptom | Cause | What to do |
|---|---|---|
| `.env not found` / a credential missing | `.env` absent or incomplete | `cp .env.example .env` and fill it in (§2) |
| `still has a placeholder password` | `REPLACE_ME` left in `.env` | Set real values. This stack has no other credentials |
| `MINIO_SECRET_KEY is shorter than 8 characters` | MinIO refuses it | Use ≥ 8 characters. Otherwise minio never becomes healthy and the whole stack waits on it |
| Every service reports `failed to resolve host '...@postgres'` | A raw `@` in the password inside `DATABASE_URL`: SQLAlchemy splits the credentials off at the **first** `@`, so the rest of the password is read as the host — which is how an `@` gets inside the host name in that message (§2) | Percent-encode it: `@` → `%40`, and `%` → `%25` if the password has one (§2) |
| `health.db is false` | api cannot reach PostgreSQL | `docker compose logs postgres`; check `DATABASE_URL` names `postgres:5432` and the password matches `POSTGRES_PASSWORD`. Changing `POSTGRES_PASSWORD` after the first start does **not** change the running database — see §9 |
| `health.redis is false` | Redis unreachable | `docker compose logs redis`; `REDIS_URL=redis://redis:6379/0` |
| `session-manager is not beating` / `camera-supervisor is not beating` | The worker is dead or crash-looping | `docker compose logs --tail=100 session-manager camera-workers`. A config key the image does not know about crash-loops every backend service on purpose, rather than ignoring it |
| Every page is `502 Bad Gateway` | nginx is sending to a stale api address | `docker compose restart frontend`. `ops/nginx.conf` re-resolves every 10s to prevent this; a 502 that persists means the api is genuinely down |
| Dashboard is a blank page or 404 | The frontend image has no bundle in it | `docker compose build frontend && docker compose up -d frontend`. If `npm run build` fails, the dashboard cannot be deployed — that is a code fix, not an ops one |
| Cameras show `OFFLINE` but everything else is green | Camera URL, credentials or network | Not a deploy failure. `ops/usb-camera.md`, `ops/phone-over-internet.md` |
| `alembic upgrade head` failed | A migration error | Read the traceback. The failed revision rolled back with its transaction; earlier ones in the same run are applied. `/data/backups/predeploy-db-*.sql.gz` is the way back to exactly the old schema |
| Rollback finished and it is *still* unhealthy (exit 2) | The fault is not the new code | `docker compose ps`, `docker compose logs --tail=200`. Look at the host: disk full, clock wrong, docker daemon unhealthy |

Two commands worth knowing:

```bash
docker compose logs --tail=200 --timestamps          # everything, recent
docker compose exec -T postgres psql -U sackcount -d sackcount -c '\dt'   # do the tables exist
```

---

## 9. Things that surprise people

**Changing `POSTGRES_PASSWORD` in `.env` does nothing** to an existing database.
PostgreSQL only reads it when the data volume is first created. To change it for real:

```bash
docker compose exec postgres psql -U sackcount -d sackcount \
  -c "ALTER USER sackcount WITH PASSWORD '<new>';"
# then update BOTH .env lines — POSTGRES_PASSWORD and DATABASE_URL (percent-encoded)
docker compose up -d --force-recreate
```

**`docker compose restart` does not pick up `.env` changes.** It reuses the
container's existing environment. Use `up -d --force-recreate`.

**`docker compose build api` builds one image, not four.** The api and the three
workers are separate images from the same build context. `ops/deploy.sh` names none of
them, which builds all of them; if you build by hand, do the same.

**MinIO's console is on 9001 and bound to loopback.** Reach it over an SSH tunnel
rather than opening the port:

```bash
ssh -L 9001:127.0.0.1:9001 <user>@<vm>     # then http://localhost:9001
```

**The api's own port 8080 is bound to loopback too.** Everything is available on port
80 under `/api/`. If you truly need it on the network, set `API_BIND_ADDR=0.0.0.0` in
`.env` — and restrict port 8080 in the NSG *first*.

**Recording a live load writes no video file yet.** The per-camera recording policy is
stored and honoured, and nothing produces the MP4. A live load's archive contains its
counts and its event log and no video. Uploaded videos do carry video.

**The shipped detector has never been measured on your site's cameras.** Counts from
an unlabelled camera read low — about 25% low on the footage measured so far. Treat
figures as approximate until a model is trained on that camera's own frames, and do
not put an unverified count on a docket.
