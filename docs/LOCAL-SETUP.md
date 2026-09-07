# Running this on your own machine

For somebody who has just cloned the repository and wants it working. Two ways are
described: the whole stack in Docker, and the backend and frontend run directly for
development. Both were executed end to end before this was written.

**macOS, Windows and Linux are all covered.** Where the three differ, each gets its own
command rather than one command and a note saying "adjust as appropriate". Which of them
a step was actually *run* on is stated every time — see §0.

**Everything below is a transcript.** Every command was run against a *pristine*
`git clone` of `main` — not a working tree that already had a `.env`, a built image or
an installed dependency in it — and every error message is the text that really
appeared. Where something could not be executed here, it says so and says why, rather
than describing what would probably happen.

> ### ➜ Already running, and something is wrong? [`docs/TROUBLESHOOTING.md`](TROUBLESHOOTING.md)
>
> This document is about *getting it installed*, and §10 below covers the errors an
> install throws. The other document is for when it is **installed and behaving oddly** —
> organised by what you can see on a screen rather than by which part is at fault: a
> camera that will not connect, a picture with a count stuck at zero, `Camera Offline` on
> a camera that is plainly on, several cameras where only some work, a count that looks
> wrong. It starts with **what working actually looks like**, screen by screen, because
> that is how you tell whether you have a problem at all.

---

## Read this first: where you run the stack decides whether your camera works

**This is the most useful paragraph in the document.** It is worth a day of anybody's
time, because it already cost one.

> **A stack running on your own machine can reach a camera on the same network.
> The Azure VM cannot.**

| Asking from | The camera's address | What happens |
|---|---|---|
| **the deployed Azure VM**, in a data centre | `rtsp://192.168.137.42/…` | **fails.** Measured from inside the deployed api container: 8.0 s, then `ok=False`, `failure=not_decodable`, `Stream timeout triggered after 8012.8 ms` |
| **a laptop or mill PC on the same LAN** as the camera | `rtsp://192.168.137.42/…` — the same URL | **connects.** *Add a camera* → paste the link → save |

`192.168.x.x` means "on the network of whoever is asking". Nothing was wrong with the
camera in the first row. The packets had nowhere to go.

So when you run this locally, on a machine that is on the camera's network:

- **You do not need the relay.** No `ffmpeg` bridging, no `ops/push-camera.sh`, no
  `ops/push-camera.ps1`, no RTMP ingest, no `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS`, no
  `--profile ingest`.
- You add the camera in the dashboard, paste
  `rtsp://user:pass@<camera-ip>:554/<path>`, and it opens a real connection before it
  saves anything.

**The relay exists for one case only: the stack cannot reach the camera.** In practice
that means the Azure VM with the camera on a mill LAN. If you have read
`ops/push-camera.ps1`, `ops/push-camera.sh` or `ops/first-camera.md` §0b and concluded
that relaying is always part of connecting a camera — it is not, and this section exists
to stop that conclusion.

**[§9a](#9a-cameras-on-a-local-stack--the-direct-path) is the local camera path, start to
finish.**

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

### Which platform each instruction was actually run on

Read this before trusting a command in this document, and treat it as the document's own
statement about its limits. It is here because a guide that silently presents an
unverified step as a tested one is the exact failure this project keeps correcting.

| | Linux | macOS | Windows |
|---|---|---|---|
| Where the transcripts came from | **executed**, on the host in the table above | **not executed** | **not executed** |
| Prerequisite install commands (§1a) | `apt` lines executed | **Homebrew lines NOT executed** — taken from each formula's own name on `formulae.brew.sh` | **winget lines NOT executed** — taken from each package's own id in the winget manifest repository |
| Docker Compose path (§4) | executed | not executed. Docker Desktop is the supported route and the compose files contain nothing platform-specific — no `platform:` pin, no host paths, no `network_mode: host` | not executed. Docker Desktop on the WSL2 backend |
| Backend/frontend directly (§5) | executed | not executed | not executed |
| Tests (§6) | executed | not executed | not executed. **The `python3` spelling in §6 is wrong on Windows** — see §1a |
| `ops/find-camera.sh`, `ops/push-camera.sh` | **partly.** Executed: argument handling, `--help`, IPv4 and MAC validation, URL-encoding, credential masking, the `ffprobe` call, `bash -n`, `shellcheck`. `find-camera.sh` is additionally run **end to end** — both list mode and select mode — against captured real output of `ip neigh` / `arp -an` / `arp -a` fed in through its `SACK_FAKE_ARP_TABLE` test hook (`backend/tests/test_find_camera_twins.py`: 281 tests, 403 assertions). **An earlier version of this row claimed "every mutation an independent reviewer aimed at it is killed". That was false when written.** Round three of the review confirmed three of the reviewer's mutations (M3, M4, M5) still survived; they were absent from the list I checked because the review summary named them without describing them, and I reported the list as complete. Mutation results are only worth quoting per round, with the round named. **Not "every failure path" — that claim was false and was measured: 5 of the script's 8 failure exits are reached by the suite.** The three that are not: an unsupported OS and both ARP readers being absent cannot be produced on this host, and the empty-table branch is unreachable *through the hook by construction* — an empty `SACK_FAKE_ARP_TABLE` turns the hook off rather than supplying an empty table. Those three are source-reviewed only. **Not** executed: the network sweep itself and the relay — this host has no `ping`, `arp`, `ip` or `ifconfig` installed, and no camera | not executed. macOS branches inside the scripts are marked `# UNVERIFIED (macOS)` at each line | **partly, and this changed on 23 Aug.** PowerShell 7.4.6 is now installed on this host, so `find-camera.ps1` is **executed** — 13 tests run the real file under `pwsh`: it is parsed, list mode and select mode are run against captured `arp -a` output through the same `SACK_FAKE_ARP_TABLE` hook, a MAC typo and an empty `-Mac` are refused, failures are read off stderr, and the real `NormMac` is compared with the real `norm_mac` on 20 spellings. At `677e767`, in round four, when the file was first executed under pwsh, twelve behavioural mutations were run against it and all twelve were killed by exit code — a result that holds for that head and round, not a standing claim about every mutation. Running it found a real defect the twin comparison had not: a camera that had moved was reported as two devices. **Not** executed here: the ping sweep itself (no `ping` on this host) and anything needing a real Windows `arp` |
| `backend/requirements.txt` | resolved and dry-run-installed here | **not installed on macOS** | **not installed on Windows** |

**Nothing in this document was run on a Mac or on Windows.** The macOS and Windows
commands are transcribed from each tool's own published documentation, and every one of
them is marked. Where a platform difference is a real trap rather than a spelling change
— `python3` on Windows, `-W` on macOS `ping`, the `chown` in §4.1 — it gets its own
warning at the point of use.

**If you are the first person to run this on a Mac or on Windows: correct this file as
you go.** A command that turned out to be wrong is worth more written down than
remembered.

---

## 1. Prerequisites

- **Docker with Compose v2 or later**, for path A. `docker compose version` must
  answer; `docker-compose` (the old Python script) is not what this repository uses.
- **Python 3.11+**, for path B and for the backend tests.
- **Node 20+**, for path B and the frontend tests. Not needed for path A at all — the
  frontend image builds the bundle inside the image.
- **ffmpeg** on the host, for path B and for a handful of tests.
- **About 4 GB of free disk** for path A. The backend image is 1.9 GB and is tagged
  five times (one build, five service names); the clone itself is **1.1 GB**, and the
  single largest thing in it is not what most people guess. Read the next section before
  you start a clone on a slow connection.

### What the 1.1 GB is, and why the biggest part of it stays

Measured on `53d2fef`, 6 September 2026, from **git itself** rather than from a `du` of
somebody's checkout — a `du` also counts whatever that checkout has fetched since it was
made, which is why the figure has been quoted differently in the past.

| Part of a fresh clone | Size | Files | Measured with |
|---|---|---|---|
| the history it downloads (`.git`) | **483 MiB** (506.3 MB) | — | `echo origin/main \| git pack-objects --revs --stdout --delta-base-offset \| wc -c` |
| the working tree it checks out | **554 MiB** (580.8 MB) | 9,185 | `git ls-tree -r -l 53d2fef`, summing blob sizes |
| — of which `training/dataset/synth/` | **346 MiB** — 62.5% | 8,801 | as above, filtered on that prefix |
| — of which `models/` | **201 MiB** — 36.3% | 14 | as above, filtered on that prefix |
| — everything else: all the code, tests, docs, ops scripts, fixtures and config | **7 MiB** — 1.3% | 370 | as above |
| **on disk after `git clone`** | **1.01 GiB** (1.09 GB) | | the first two rows, added |

So **the generated training images are the largest single item in the clone**, larger than
the four shipped detectors, and 99% of the *working tree* is those two directories — 62.5%
plus 36.3%, the two rows above. That is the checkout, not the download: the table's first
row is what a clone pulls down and the second is what it writes out, and this paragraph is
about the second. The 7 MiB left over is the entire system.

`models/` stays and that decision is already recorded, per file, in
[`models/README.md`](../models/README.md): without the weights a fresh clone starts a
stack whose detector has nothing to load, and "counts nothing" becomes indistinguishable
from "not set up yet" — which is the failure this project exists to avoid.

**`training/dataset/synth/` also stays, tracked, and this is the record of that decision.**
Three options were considered: leave it and state the cost here; stop tracking it and
regenerate it from `training/synth/generate.py`; or split it into a separate artefact. It
stays, because untracking it does not buy what it looks like it buys:

* **Removing it from `main` would not make a clone smaller to download.** Those 346 MiB are
  already written into the 483 MiB of history. A `git rm` adds a commit and leaves every
  byte in the pack; only the *checkout* gets smaller, and only for people who clone
  afterwards. The download only comes back by rewriting history, which changes every commit
  id in the repository — and that needs the owner's explicit say-so, which has not been
  given, so it was not done.
* **It is the only copy.** `training/synth/generate.py` is seeded rather than shuffled
  (`SEED_BASE` per split, disjoint by construction), so the scenes are regenerable in
  principle. Whether it reproduces these exact files byte for byte across Pillow and NumPy
  versions has **not** been tested, and nothing here should be read as saying it has.

What would change this decision: the owner asking for a history rewrite, or somebody
needing to work here on a connection that makes 1 GB a real cost.

**A shallow clone is not the answer either, and that was measured rather than assumed.**
Summing on-disk object sizes: all 317 commits come to 496.7 MiB, and the single newest
commit *by itself* comes to 479.1 MiB. History beyond the current tree is 17.6 MiB — 3.5%.
`git clone --depth 1` therefore saves about 18 MiB of a 1.01 GiB clone. The pack is not
history, it is this tree's blobs — and not only its JPEGs: **63.9%** of the 506.3 MB is the
synth JPEGs and **34.9%** is the four `.onnx` detectors. Each share was measured by packing
the set without that extension and differencing (`git rev-list --objects origin/main`, drop
the matching lines, `git pack-objects --stdout --delta-base-offset | wc -c`). Neither format
delta-compresses against anything, which is why 554 MiB of working tree packs to 483 MiB
rather than to a fraction of it.

`backend/tests/test_clone_size_claim.py` recomputes the working-tree half of the table above
from git on every run, so those four rows cannot go quietly stale. **The other two rows are
not recomputed and this is the difference.** The `.git` row is *attributed* — the test pins
its literal and checks the command and date stay printed beside it, which freezes the number
rather than checking it, so re-run that command yourself when the history grows. The
`on disk after git clone` row is the first two added, so it is only ever as fresh as the
`.git` row. The 63.9% / 34.9% split in the paragraph above is attributed the same way.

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

> **On Windows that command is spelled differently, and the wrong spelling fails in a
> confusing way.** See §1a — Windows. Everywhere else in this document, `python3` means
> `py -3` on Windows.

### The second trap: two people running the suite at once destroy each other's results

**If anything else on this machine might be running `pytest` at the same time, pass
`--basetemp`.** Pytest's `tmp_path` factory puts its scratch under a per-user directory —
`/tmp/pytest-of-<user>` — and it *rotates* it, deleting older `pytest-N` directories to keep
the last few. Two runs by the same user therefore delete each other's temporary files
mid-flight, and what you get is not a clean failure:

```
$ python3 -m pytest -q                       # while another run was in progress
401 errors    FileNotFoundError: [Errno 2] No such file or directory: '/tmp/pytest-of-root/pytest-0'

$ python3 -m pytest -q --basetemp=/some/private/dir/basetemp   # same tree, same commit
1947 passed, 5 skipped                        # exit 0
```

Both runs were on the same commit against the same database. **Four hundred and one of those
errors were an artefact of sharing a directory**, and every one of them is an `ERROR` rather
than a `FAILED` — a distinction worth learning, because errors mean the test never got to run
its assertions.

**Why this is worth a section rather than a footnote.** Pytest reports errors with a non-zero
exit code, exactly as it reports real failures. So if you are mutation-testing — break the
code, run the suite, and treat a non-zero exit as "the mutation was caught" — **a concurrent
run makes a mutation that nothing catches look caught.** That is a false negative in the one
technique this project uses to check whether its tests can fail at all.

### Two different disasters, and the error text is how you tell them apart

An earlier episode here produced *"663 errors, identically in the baseline and in the
mutant"*. It was first written up as caused by the `-p no:randomly` flag that happened to be
on the command line. Then it was written up — **by me, in this section, and that was also
wrong** — as caused by the tmp-directory race above. Neither is right, and the second guess
was made while correcting the first, which is worth more than the answer.

**Reproduced deliberately and diagnosed: 663 is the number of tests in this suite that need a
database, and 663 errors means the database is gone.** The signature is unmissable once you
read it:

```
E  psycopg.OperationalError: connection failed: connection to server at "127.0.0.1", port 55390 failed:
   Connection refused
```

On the run that finally settled it, the cause was that **the Docker daemon on the host had
died**, taking the test database with it mid-run. `docker info` said
`Cannot connect to the Docker daemon`. It came back with `nohup dockerd &` and the suite was
clean.

So there are **two** large-error-count failures and they are not the same thing:

| errors | error text | cause |
|---|---|---|
| ~401 | `FileNotFoundError: .../pytest-of-root/pytest-N` | two runs sharing a basetemp |
| ~663 | `psycopg.OperationalError: ... Connection refused` | no database — check `docker info` and your container |

**Read the error text before attributing a number.** Both give a non-zero exit, both look
catastrophic, and both are environmental rather than anything about the code — so in a mutation
sweep either one manufactures a kill. Three different explanations have now been offered for
the 663 figure and two of them were wrong, each stated confidently, which is the argument for
reading the traceback rather than the count.

Do not pass `-p no:randomly` — the suite genuinely depends on `pytest-randomly` being active —
but it was never the cause of this.

The habit that avoids all of it: give every run its own basetemp **and** its own database,
and tear both down afterwards.

```
python3 -m pytest -q --basetemp="$MYDIR/basetemp"
```

---

## 1a. Prerequisites per platform, with the commands

Same four things everywhere — Docker, Python 3.11+, Node 20+, ffmpeg — installed three
different ways. Pick your platform and run the block.

**None of the macOS or Windows commands in this section were executed.** They are the
package names and ids published by Homebrew and winget respectively. The Linux block was
executed. This is restated at each block rather than only in §0 because this is the
section people copy from.

### macOS — Homebrew

*NOT EXECUTED HERE.* Formula names read from `formulae.brew.sh`; the machine this was
written on is Linux.

Homebrew first, if you do not have it — from <https://brew.sh>:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Then:

```bash
brew install python@3.11 node ffmpeg git shellcheck
brew install --cask docker            # Docker Desktop, which provides `docker compose`
```

> **The Docker cask has been renamed.** Older instructions say `--cask docker`; newer
> Homebrew calls it `--cask docker-desktop`. If the first is rejected, try the second.
> Not verified here — check with `brew info --cask docker` before assuming either.

Then **start Docker Desktop from Applications once**, and wait for the whale in the menu
bar to stop animating. `docker --version` answers from the client binary alone and will
happily report a version while the engine is not running — §10 has the error that
produces.

Check what you got:

```bash
docker compose version      # must answer; `docker-compose` is not what this repo uses
python3 --version           # must be 3.11 or newer
node --version              # must be 20 or newer
ffmpeg -version | head -1
```

> **`python3` on a Mac may not be the Python you just installed.** macOS ships its own
> `python3` (3.9 with the Xcode command line tools), and Homebrew's `python@3.11` is
> keg-only on some setups, meaning it is installed but not linked onto `PATH`. If
> `python3 --version` says 3.9, use the versioned binary explicitly —
> `python3.11 -m pytest`, `python3.11 -m venv .venv` — or put Homebrew's bin directory
> ahead of `/usr/bin` on `PATH`. `brew --prefix python@3.11` prints where it went.
> `backend/pyproject.toml` requires `>=3.11`, so 3.9 fails at install time, not later.

**Apple Silicon.** **Nothing in this repository pins an image architecture** — this part is
verified, by reading the files rather than by building: `backend/Dockerfile` is
`FROM python:3.11-slim`, and `grep platform docker-compose.yml docker-compose.gpu.yml`
returns nothing. So Docker resolves each image for the host architecture, and an M-series
Mac should get `arm64` images natively rather than emulated ones.

**Whether every image and wheel has an `arm64` build was NOT checked** — that needs a
registry it cannot reach from here, and a build. The four third-party images are all
widely-published multi-arch ones (`postgres:16`, `redis:7`, `minio/minio`,
`bluenviron/mediamtx`), so the likelier failure is a Python wheel inside the backend
image. The two candidates worth naming are `onnxruntime` and `opencv-python-headless`. **If
the image build fails on an M-series Mac, that is the interesting result — record which
package it was.**

**The GPU overlay is not usable on a Mac at all.** `docker-compose.gpu.yml` reserves an
nvidia device; Apple GPUs are not exposed to Linux containers by any Docker Desktop
version. Use the CPU path. That is not a limitation of this repository.

### Windows — winget

*NOT EXECUTED HERE.* Package ids read from the winget manifests; the machine this was
written on is Linux. The `Gyan.FFmpeg` id is the one this repository already uses in
`ops/push-camera.ps1`, so it is at least internally consistent.

In an **Administrator** PowerShell:

```powershell
winget install --id Git.Git -e
winget install --id Python.Python.3.11 -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id Gyan.FFmpeg -e
winget install --id Docker.DockerDesktop -e
```

Then **close and reopen the terminal** so `PATH` is picked up. A freshly installed tool
not being found is almost always this and not a failed install.

> ### ⚠ `python3` does not work on Windows, and it fails in a way that looks like Python is broken
>
> Windows ships an *App Execution Alias* named `python3.exe` that opens the Microsoft
> Store instead of running anything. So a command copied from this document verbatim can
> open a shop page, or print
>
> ```
> Python was not found; run without arguments to install from the Microsoft Store...
> ```
>
> even with Python correctly installed and on `PATH`.
>
> **Use the Python launcher instead. Everywhere this document says `python3`, type `py -3`:**
>
> ```powershell
> py -3 -m pytest
> py -3 -m mypy app
> py -3 -m ruff check .
> py -3 -m alembic upgrade head
> py -3 -m uvicorn app.api.main:app --host 127.0.0.1 --port 8080
> ```
>
> `py -3` is installed by the python.org and winget packages and resolves to the real
> interpreter. The `-m` part matters for exactly the same reason as on Linux — §1's
> `pytest`/`mypy` trap is not platform-specific.
>
> You can also turn the aliases off: *Settings → Apps → Advanced app settings → App
> execution aliases*, and switch off both `python.exe` and `python3.exe` entries that
> point at the App Installer. Not verified here.

**Docker Desktop needs the WSL2 backend.** Enable it during install, or afterwards in
*Docker Desktop → Settings → General → Use the WSL 2 based engine*. `wsl --install` from
an Administrator prompt installs WSL2 itself if it is not there. A reboot is normally
required and Docker Desktop says so.

> ### Put the clone inside WSL2, not on `C:\`
>
> Two reasons, and the second one is the one that wastes an afternoon:
>
> 1. **Speed.** A bind mount from `C:\Users\...` into a Linux container crosses a
>    filesystem translation layer. The 1.1 GB clone and the media root are both on it.
> 2. **Ownership.** §4.1 needs `data/` owned by uid 10001. There is no `chown` on
>    `C:\`, and the containers run as a non-root user that must be able to write clips
>    and archives. Inside WSL2 the ordinary Linux command works.
>
> So: open **Ubuntu** (or your WSL distribution), and work there:
>
> ```bash
> # inside WSL2 — this is a Linux shell, so every Linux command in this document applies
> cd ~
> git clone https://github.com/sharpmindlabs/SackDetection
> cd SackDetection
> ```
>
> Docker Desktop with the WSL2 engine shares the daemon into the distribution, so
> `docker compose` works from that shell with nothing further to configure — enable your
> distribution under *Settings → Resources → WSL integration* if it is not already.
>
> **Working inside WSL2 makes the Linux instructions in this document correct for you**,
> including `python3` rather than `py -3`, and including the two `.sh` camera scripts.
> That is the shortest path to a working install on Windows. Not verified here.

**PowerShell script execution.** `ops/*.ps1` may be blocked by execution policy on first
run — `cannot be loaded because running scripts is disabled on this system`. For the
current session only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Scoped to the process on purpose: it lapses when the window closes, rather than changing
a machine-wide security setting to run one script.

### Linux — apt

*EXECUTED.* This is the platform §0's table describes, and the rest of this document is
its transcript.

```bash
sudo apt update
sudo apt install -y python3 python3-pip python3-venv nodejs npm ffmpeg git shellcheck
```

Docker from the distribution's packages is often too old to have `docker compose` as a
plugin. Use Docker's own repository — <https://docs.docker.com/engine/install/> — and
check with:

```bash
docker compose version      # must answer, not `docker-compose`
```

`sudo systemctl start docker` if the daemon is not running; §10 has the error it gives if
you forget.

### What you need, whichever platform

| | Needed for | Minimum |
|---|---|---|
| Docker + Compose v2 | path A (§4) | `docker compose version` must answer |
| Python | path B (§5), tests (§6) | **3.11** — `backend/pyproject.toml` requires `>=3.11` |
| Node | path B (§5), frontend tests | **20** |
| ffmpeg / ffprobe | path B, some tests, the relay scripts | any recent build; 6.1.1 here |
| shellcheck | only if you edit `ops/*.sh` | any |
| Free disk | path A | **~4 GB** — see §1 |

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

**More than one camera relayed in.** Two more `.env` keys exist and are deliberately absent
from the table above: that table lists what the **compose files** interpolate, and these are
read by `ops/make-ingest-config.*` instead — compose never sees them. `.env.example` ships
both, commented out.

`MTX_INGEST_PATHS` is a comma-separated list of ingest paths, each `app/stream`; unset, it
means `phone/live` alone and the rendered config is byte for byte what it has always been.
Entry 1 takes `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS` (compose requires those two by name)
and entry *N* takes `MTX_PUBLISH_USER_N` / `MTX_PUBLISH_PASS_N`. Two things follow, and
neither is enforced:

* **The list is positional, so reordering it moves credentials between paths.** Both
  cameras would still authenticate and still publish, each into the other's stream.
  `ops/make-ingest-config.sh` **prints the path-to-credential pairing on every run**
  because it cannot validate intent — that printout is the only check there is.
* **Applying a change needs `docker compose --profile ingest up -d --force-recreate
  mediamtx`, which drops whatever is publishing at that moment.** MediaMTX reads its config
  once at startup, so the container has to be recreated; every live publisher is
  disconnected and has to reconnect. Nothing else in the stack restarts.

If you are running the stack on the camera's own LAN, none of this applies — see
§9a. The relay and its credentials exist only for cameras the Docker host cannot reach.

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
> the password must be percent-encoded there (`@` → `%40`, `%` → `%25`). A raw `@` makes
> the host read as `<rest-of-password>@postgres` and every service reports `failed to
> resolve host`, which looks like a network fault and is not one. Measured, because this
> line has been wrong in both directions: `make_url("postgresql+psycopg://user:Admin@sack123@postgres:5432/db")`
> returns `host='sack123@postgres'` — **SQLAlchemy splits the credentials off at the first
> `@`, not the last**, which is the whole reason `app/core/db.py` refuses a host containing
> one. `:`, `/`, `?` and `#` in a `DATABASE_URL` password do parse correctly; encode them
> anyway, one rule beats a rule with exceptions. A camera RTSP URL behaves the *opposite*
> way — `urllib` splits at the last `@`, so there a raw `@` parses correctly and `/`, `?`,
> `#` are what end the authority — and a correction that carried the RTSP result across to this
> paragraph was wrong. **A password of letters and digits only avoids the entire subject.**
> `.env.example` has the full table.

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

> **The middle line is not evidence that the ingest profile is ready to start, and this
> document used to present it as if it were** (SAC-93). `docker compose config` reads the
> *file*. It cannot test the host, so it cannot see that `ops/mediamtx.yml` — the
> generated file holding the publish password for the one port this stack exposes to the
> internet — is absent. It exits 0 with the file missing, exactly as it exits 0 with a
> `.env` full of `REPLACE_ME`, and for the same reason.
>
> ```
> $ ls ops/mediamtx.yml
> ls: cannot access 'ops/mediamtx.yml': No such file or directory
> $ docker compose --profile ingest config --quiet ; echo $?
> 0
> ```
>
> The check that *does* test the host is `./ops/preflight-ingest.sh` (exit 0 pass, exit 3
> refuse). `ops/deploy.sh` runs it whenever a run deploys the ingest profile; run it by
> hand before a raw `docker compose --profile ingest up`.
>
> **It needs python3 with PyYAML** — it parses `ops/mediamtx.yml` with a real parser to
> decide whether publishing needs a password, and a check that cannot run must not report
> success, so a host without PyYAML is **refused (exit 3)** rather than passed. That makes
> it a hard prerequisite for the ingest profile:
>
> ```
> $ python3 -c 'import yaml'          # silence = you have it
> $ sudo apt install python3-yaml     # Debian/Ubuntu;  or:  pip install PyYAML
> ``` And since a check nobody runs
> protects nobody, `docker-compose.yml` now hands MediaMTX the config path as an argument
> and mounts `./ops` as a directory, so a missing or non-regular `ops/mediamtx.yml` makes
> the container **exit 1** instead of starting on MediaMTX's built-in defaults — which
> allow anonymous publishing from any address.

`.env` is gitignored (`.gitignore:28`), confirmed with `git check-ignore -v .env`.
Nothing in it belongs in a commit.

---

## 4. Path A — the whole stack in Docker

### 4.1 Create the media root first

Containers run as uid 10001 and are not root. If Docker auto-creates the bind mount it
is root-owned, and every service silently loses the ability to write clips, archives
and logs.

**Linux** — *executed*:

```bash
mkdir -p data && sudo chown 10001:10001 data
```

**macOS** — *not executed*:

```bash
mkdir -p data
```

> **Do not run the `chown` on a Mac, and do not need to.** Docker Desktop for macOS runs
> the containers inside its own Linux VM and maps bind-mounted files through VirtioFS,
> which presents them to the container as owned by the accessing user. There is no uid
> 10001 on macOS to chown to, and `sudo chown 10001:10001 data` would leave a directory
> owned by a numeric uid that no account holds — confusing later, for no benefit.
>
> **Not verified.** If the api logs permission errors writing under `/data`, this
> assumption is the first thing to test: `docker compose run --rm --no-deps -T api touch
> /data/write-test` either works or names the reason.

**Windows** — *not executed*. Work inside WSL2 and use the Linux commands above; see
§1a. A `data/` directory on `C:\` has no `chown`, which is the second of the two reasons
that section gives for keeping the clone inside the WSL2 filesystem.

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

On Windows, from a PowerShell prompt, that is:

```powershell
py -3 -m pip install -e ".\backend[dev]"
```

> **Use a virtual environment if this is not a throwaway machine.** Nothing in the
> repository requires one, and the transcripts in this document were taken without one,
> but `pip install -e` writes into whichever Python is on `PATH`:
>
> ```bash
> python3 -m venv .venv && source .venv/bin/activate     # macOS / Linux
> ```
> ```powershell
> py -3 -m venv .venv ; .\.venv\Scripts\Activate.ps1     # Windows
> ```

#### `pyproject.toml` or `requirements.txt`? — `pyproject.toml`, and here is why both exist

There are two dependency files and they are not alternatives:

| File | What it is | Who reads it |
|---|---|---|
| [`backend/pyproject.toml`](../backend/pyproject.toml) | **AUTHORITATIVE.** The declared dependencies, as version *floors*, with the reasons written beside them | the build backend, `backend/Dockerfile`, CI, and the `pip install -e` above |
| [`backend/requirements.txt`](../backend/requirements.txt) | **GENERATED.** One *resolution* of those floors, pinned exactly | nothing automatically — it is for reproducing and auditing an install |

**Install with `pip install -e './backend[dev]'`, not from `requirements.txt`.** The
requirements file holds the *runtime* closure only — the 60 packages that go into the
images — so an install from it has no `pytest`, no `ruff` and no `mypy`, and the gates in
§6 will not run.

`requirements.txt` is there for when you want the exact versions rather than the newest
ones that satisfy the floors:

```bash
pip install -r backend/requirements.txt      # exact runtime versions, no dev tooling
```

It was generated from a real resolution, not written by hand — its own header carries the
command that produced it, so it can be regenerated and diffed. **A raised pin in
`requirements.txt` does nothing**: `backend/Dockerfile` runs `pip install ".[onnx]"`,
which reads `pyproject.toml`. Version floors belong there.

> **It is not a cross-platform lockfile, and it says so.** It is one resolution made on
> the Linux host in §0. Two entries carry environment markers because the package is
> genuinely absent elsewhere — `uvloop` has no Windows wheels at all, and SQLAlchemy does
> not require `greenlet` on Apple Silicon. Installing from it on another platform also
> resolves each pinned package's own dependencies, so you may additionally get something
> not listed (`colorama` on Windows, via `click`). That is expected.
>
> **It was dry-run installed on Linux only.** Not on macOS, not on Windows.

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

Measured again later, at commit `cf1ebe3`, on the same Linux host with a **private**
database (`DATABASE_URL` pointed at a database of its own, and `REDIS_URL` at its own
Redis db — see the warning above):

```
1779 passed, 8 skipped, 483 warnings in 147.38s (0:02:27)
```

**The totals moved because tests were added, not because tests broke.** The useful figures
to compare are *failures* (zero, both times) and the *skip* count (8, both times, and
those eight are statements about the machine — see the table below). Elsewhere a figure of
**1782 passed / 5 skipped** is quoted for a fully-equipped host: same 1787 total, three
tests passing there that skip here. **Expect the passed/skipped split to differ by
machine and the sum not to.** If you see a *failure*, that is a different thing, and the
first suspect is database contention rather than the code.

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
`slow` (the real-RTSP soak in `test_live_stream_lag.py`, the NFR-101 tail check in
`test_acceptance.py`) and `postgres` (needs a live PostgreSQL). "Unless you ask" is the
whole story for `slow`: CI runs `-m "not slow"` and `.github/workflows/` holds only
`ci.yml`, so no schedule runs them — if you want that evidence, run it yourself, and run
the NFR-101 one on an uncontended box, because it measures the host as much as the code.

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

If that is what you see, the install is correct and the next step is a camera — §9a
below, then [`ops/first-camera.md`](../ops/first-camera.md).

> **The dashboard does not show a bring-up banner, and that is current and
> intentional.** `config/config.yaml` still has `model.banner: true`, but the shell
> deliberately renders no banner strip, no model name and no accuracy wording anywhere
> — `frontend/src/__tests__/shell.test.tsx` asserts it does not
> (*"has no banner strip, no storage badge and no model name"*). Neither the dashboard
> nor Settings mentions the model. The absence of a banner is **not** a sign of a
> broken install; `"bring_up_model": true` in `/api/health` is where that fact lives
> now. Do not go looking for the banner as a health check.

---

## 9a. Cameras on a local stack — the direct path

This is the section the top of the document points at, and the reason running locally is
worth doing.

**Your stack is on the camera's network, so it can open the camera itself.** Add a
camera, paste the RTSP link, save. No relay, no `ffmpeg`, no ingest credentials, no
`--profile ingest`. Everything in this section assumes only that the machine running the
stack and the camera are on the same LAN. **Any make of camera, and any number of them.**

Six steps, in the order that wastes the least time. §9a.7 is the fallback for when the
stack cannot reach the camera at all, which most readers will not need, and §9a.8 is what
changes when you add a second camera.

> **This section is the local-install path only.** The camera guide proper is
> [`ops/first-camera.md`](../ops/first-camera.md) — RTSP addresses by make, everything that
> can go wrong and what to do about it, and how to run several cameras at once. The steps
> below are the local shortcuts through it, and they say where they hand over rather than
> repeating it. Where the two disagree, the camera guide is the one that was rewritten
> last.

### 9a.1 Find the camera

A camera on DHCP **moves**, whatever make it is. One unit was observed on four addresses
in a single afternoon — `.3`, `.196`, `.126`, `.50` — because every DHCP server resets its
lease table when it restarts or the cable is unplugged, and both happen repeatedly while a
camera is being mounted. So find it by MAC, which does not change.

Your make may also ship a discovery tool that finds a camera with no DHCP lease at all —
the ones per make are listed in [`ops/first-camera.md`](../ops/first-camera.md) §2, along
with ONVIF discovery, which is make-independent.

**Start by listing everything.** With no MAC given, the script prints every device that
answered, each with its hardware address and its three URLs. That is the right first
command when you have several cameras, or one whose label you have not read yet:

| Platform | Command |
|---|---|
| **macOS / Linux** | `./ops/find-camera.sh --subnet 192.168.1` |
| **Windows** | `.\ops\find-camera.ps1 -Subnet 192.168.1` |

It looks like this — note that not everything listed is a camera; your own machine and the
router answer ARP too, so the way to tell is to open each `http://` page:

```
  OK 3 device(s) answered on 192.168.1

  OK 192.168.1.1   (00:00:5e:00:53:11)
  Web page   http://192.168.1.1
  RTSP       rtsp://admin:<password>@192.168.1.1:554/video/live?channel=1&subtype=1
  Relay it   ./ops/push-camera.sh --camera-ip 192.168.1.1

  OK 192.168.1.108   (0a:1b:2c:3d:4e:5f)
  ...
```

**Then follow one camera by its MAC.** Once you know which address is which camera, pass
its hardware address and the script picks out that one. Any spelling works — colons,
dashes, upper case, lower case, or the twelve run-together digits printed on the label:

| Platform | Command |
|---|---|
| **macOS / Linux** | `./ops/find-camera.sh --mac aa:bb:cc:dd:ee:ff --subnet 192.168.1` |
| **Windows** | `.\ops\find-camera.ps1 -Mac aa-bb-cc-dd-ee-ff -Subnet 192.168.1` |

The two are twins and print the same thing. The split exists because macOS has no `ip`
command, Windows `arp -a` prints MAC addresses with dashes where macOS and Linux use
colons, and macOS `ping -W` counts **milliseconds** where Linux `ping -W` counts
**seconds** — the same flag letter, three orders of magnitude apart. The `.sh` script
handles all three; each macOS-specific line in it is marked `# UNVERIFIED (macOS)`
because it was written from the man pages, not from a Mac.

**Then stop it moving.** Set a static address in the camera — commonly *Network → TCP/IP
→ Mode Static*, and the menu differs by make. After that, neither script is needed again.

### 9a.2 Get the RTSP address — read it off the camera, do not guess it

**Not duplicated here.** [`ops/first-camera.md`](../ops/first-camera.md) §3 is the whole
method, for any make of camera, in the order that wastes the least time: read the format
off the camera's own web page, then ask it over ONVIF, then look up the make in
[`ops/camera-brands.md`](../ops/camera-brands.md), then sweep candidates. Almost everybody
stops at the first step.

The one thing worth repeating here, because it is the largest single time-saver in either
document: **the camera prints its own correct RTSP format on its own web page**, beside
the RTSP port number. On the first real camera connected to this system the *documented*
path for its make returned 404, along with eleven other documented candidates — and that
page had the right answer on it the whole time.

Use the camera's **second (smaller) stream**, not its main one. Looking at the picture is
the slow part, not carrying it; a 1080p main stream buys nothing and costs frame rate you
will notice.

### 9a.3 Camera settings that make a correct URL fail

**Not duplicated here** — [`ops/first-camera.md`](../ops/first-camera.md) §3c covers all of
them with what each error looks like: transport-layer encryption on the RTSP port
(factory-enabled on some firmware, and it resets the connection with no reply at all),
H.265 as a factory default, non-standard RTSP ports, digest-versus-basic authentication,
and concurrent-connection limits.

**One of them is different on a local stack, and in your favour:** the **H.265**
constraint is the *relay's*, not the counting stack's. A local stack reads the RTSP stream
directly and H.265 is not in its way. Normalise the second stream to H.264 anyway while
you are in the camera's settings — it costs nothing and it keeps the relay available as a
fallback — but it is not a blocker here.

### 9a.4 Prove the URL before touching the dashboard

This separates a camera fault from a stack fault, and one of them is not ours.

```bash
# macOS / Linux — percent-encode punctuation in the password; / ? # break the URL outright
ffprobe -v error -rtsp_transport tcp -timeout 8000000 \
  -select_streams v:0 -show_entries stream=codec_name,width,height -of default=nw=1 \
  "rtsp://admin:PASSWORD@192.168.1.108:554/<stream-path>"
```

```powershell
# Windows — same command; PowerShell needs no change beyond the quoting
ffprobe -v error -rtsp_transport tcp -timeout 8000000 `
  -select_streams v:0 -show_entries stream=codec_name,width,height -of default=nw=1 `
  "rtsp://admin:PASSWORD@192.168.1.108:554/<stream-path>"
```

*The flags above were executed here* against an unreachable address, which confirms this
ffmpeg build accepts them and exits non-zero rather than hanging:

```
$ ffprobe ... "rtsp://admin:EXAMPLE%40pass@192.0.2.1:554/Streaming/Channels/102"
[tcp @ 0x…] Connection to tcp://192.0.2.1:554?timeout=3000000 failed: Connection refused
rtsp://admin:EXAMPLE%40pass@192.0.2.1:554/Streaming/Channels/102: Connection refused
$ echo $?
1
```

Note what that output also shows: **ffprobe echoes the URL, password included, into its
own error text.** Do not paste that line into a chat or a ticket without deleting the
credential. `ops/push-camera.sh` masks it before printing; a command you type yourself
does not.

VLC does the same job with no terminal — *Media → Open Network Stream*, paste the URL. **Run
it on the machine that runs the stack**, not on your own laptop: that is what makes it a
test of the stack's route rather than of yours. If VLC shows a picture there, the URL is
right and any later failure belongs to this system.

> **Punctuation in the password.** `/`, `?` and `#` destroy an RTSP URL outright —
> measured, with the transcripts, in [`ops/first-camera.md`](../ops/first-camera.md) §3d,
> which also corrects what this document used to claim about `@`. Encode `: / ? # @ %`, or
> simplest of all, use a long password with no punctuation in it. The full encoding table
> is the same one `.env.example` gives for `DATABASE_URL`.

### 9a.5 Read the errors in the order they arrive

Each line is **progress** over the one above it, and nothing in the messages says so,
which is why staring at one feels like getting nowhere. The full ladder — nine rows, from
a URL that never parsed through to a moving frame counter — is
[`ops/first-camera.md`](../ops/first-camera.md) §3e.

The three that matter most on a local stack:

| What you see | What it means | What to do |
|---|---|---|
| connection reset, **no RTSP reply at all** (`Failed reading RTSP data`, `-10054` on Windows) | RTSP is not serving plaintext | untick the camera's RTSP encryption setting — §9a.3 |
| **`401 Unauthorized`** | RTSP works, the password did not | check it, and encode its punctuation |
| **`404 Not Found`** | RTSP works, the password worked, the **path** is wrong | read the path off the camera's own page — §9a.2. Do not sweep |

**"Nothing at all until the timeout" should not happen on a local stack.** That is the
data-centre case from the top of this document, and if you are seeing it, the machine
running the stack is not on the camera's network after all.

### 9a.6 Add it in the dashboard

*Settings → Loading points → + Add* (a camera must belong to one), then *Cameras → + Add
a camera*, choose **CCTV (RTSP)**, paste the URL, pick the loading point, save.

**Saving is a probe, not a save.** The server opens the stream and waits up to 8 s for a
picture; if none comes it dials the address once more to work out why. The box counts the
seconds and states the worst case, so a long wait is not a hang. On a local stack the
refusal *this server cannot reach that address at all* should not appear — that message is
the data-centre case from the top of this document.

> **A private address is judged by the probe, not by its shape (SAC-82, 6 Sep 2026).** The
> stack does not refuse `192.168.x.x` or `10.x.x.x` for being private; it opens it like any
> other address, and the sentence above holds because on this deployment it opens. Only when
> the probe has already failed does a private address get its own refusal —
> *that address is on a private network and did not answer* — which names the range and
> points at the push route. On a local stack that means the camera is off, the address is
> wrong, or something is between you and it; **§9a.7** is the fallback, and it is still the
> one most readers will never need.

**Two things will then make it count zero with a perfect picture**, and they are the two
biggest defects this product has had:

1. **`counts_sacks` defaults to `false`.** Tick **Sacks** on the camera. Until you do, it
   streams a healthy tile and contributes nothing to any count.
2. **A camera with no counting line and no bed does not count zero — it counts against the
   whole picture**, so a sack that never went onto the truck still adds one. **Draw the
   counting line**: it is the card headed **The counting line** on the camera's own page, and
   since SAC-125 (31 August) it is the only calibration the dashboard can create. A bed still
   works and is still supported, but it is set only by
   `PUT /api/cameras/<id>/calibration`, and a bed covering the *whole frame* is worse than
   none — it used to silence the diagnostic that would have told you, and since SAC-80 it does
   not (the load carries a note naming the percentage), but the bed still narrows nothing
   down.

Both are [`ops/first-camera.md`](../ops/first-camera.md) §4 and §5, which is where the
measurements live. Do not skip §5; it is worth more than every threshold in the system.

### 9a.7 When the stack genuinely cannot reach the camera

Only then. The stack is on the Azure VM, or on a different network segment with no route
to the camera. A machine that *is* on both networks bridges them in the application —
`ffmpeg` reads from one and pushes to the other. No router change, no port forwarding.

| Platform | Script |
|---|---|
| **macOS / Linux** | [`ops/push-camera.sh`](../ops/push-camera.sh) |
| **Windows** | [`ops/push-camera.ps1`](../ops/push-camera.ps1) |

Both prompt for credentials rather than taking them as arguments — a password in `argv`
is readable by every process on the machine and lands in shell history. Both URL-encode
what you type, prove the camera with `ffprobe` before starting the relay so a camera fault
and a relay fault cannot be confused, and restart the relay if it drops.

`ops/first-camera.md` §0b is the full runbook for that path, including the ingest
credentials and the one open port it needs.

### 9a.8 More than one camera

A local stack has no relay and therefore no ingest paths to configure, so adding a second
camera is the same six steps again with two flags to get right — and one cost to know
about before you mount anything.

* **`counts_sacks` is per camera and any number may have it set.** Two cameras over one
  truck bed is a deliberate cross-check: each keeps its own tally, the load's figure is
  never their sum: since SAC-117 it is the **reconciled** count — the two cameras'
  crossings grouped into one cluster per physical sack — falling back to the **higher**
  of the two tallies for a load no reconciliation was computed for. The gap between the
  two cameras is shown underneath either way.
* **`is_primary` is per loading point and exactly one camera can hold it.** It decides
  whose picture is the main view and nothing about counting. Setting it on the second
  camera **silently demotes the first**, so leave it alone when adding to a bed that
  already has a camera.
* **The cost is frame rate, and it is not linear.** More cameras on the same box means
  fewer looks at each sack, and below about four analysed frames a second the count drifts
  down — the dashboard says so per camera rather than leaving you to work it out.

[`ops/first-camera.md`](../ops/first-camera.md) §7 is the whole picture, with the measured
throughput figures and how to buy the frame rate back.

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

**Since 1 September 2026 (SAC-97) a current build prints
`config has keys this build does not know (...)` as its first line instead**, followed by the
three possibilities and the action each needs; the block above is what an older build prints,
which is the build you will be looking at when this happens. And an unknown-key error
(pydantic's `extra_forbidden`) is **not** on its own proof the image is the stale half — a key
removed by an upgrade gives the identical error with the *config* stale, and there deleting it
is the fix. Check the named keys against the config that ships with the build you
mean to run.

**A stale image against a fresh config.** `config/` is bind-mounted read-only and live,
so it updates the moment you `git pull`; the code that validates it is baked into the
image and does not. Pull new config keys, skip the rebuild, and the running api rejects
its own repository's configuration file. Both keys above exist in `backend/app/core/settings.py`
on `main` — the image was simply older than the checkout.

Fix: `docker compose build && docker compose up -d`. Build everything, not one service.

### `ModuleNotFoundError: No module named 'yaml'` from a test run

You are running the wrong `pytest`. §1.

### `Python was not found; run without arguments to install from the Microsoft Store`

**Windows only.** `python3` is an App Execution Alias that opens the Store. Use `py -3`
instead — §1a. Python is installed; the command name is wrong.

### `bad interpreter: /usr/bin/env: No such file or directory`, or `$'\r': command not found`

**A shell script checked out with CRLF line endings**, almost always a clone on Windows
with Git's default `core.autocrlf=true`, then run under WSL2. The `\r` becomes part of the
interpreter name.

`.gitattributes` at the repository root pins every file to LF precisely to prevent this,
so a fresh clone should not hit it. A clone made **before** that file existed still can.
Fix it by re-normalising:

```bash
git rm --cached -r . && git reset --hard
```

The same fault silently corrupts `.env`: `POSTGRES_PASSWORD=secret` with a CRLF ending is
a password with a carriage return on the end. PostgreSQL is then created with one password
and every service connects with another, and it reads as *password authentication failed*
with a password that looks correct on screen.

### `docker: command not found` on macOS, or the whale in the menu bar keeps animating

Docker Desktop is installed but the engine is not up. `docker --version` answers from the
client binary alone, so it can report a version while nothing is running — the same trap
as the Linux daemon entry above. Open Docker Desktop from Applications and wait for it to
settle, then check `docker info` prints a **Server** section and not only a Client one.

### `ping: invalid argument` or a sweep that finds nothing, on a Mac

`ping -W` is **milliseconds** on macOS and **seconds** on Linux. `ops/find-camera.sh`
branches on `uname -s` to handle it, so this should not happen from the script — but it is
what happens if you copy a Linux `ping -c 1 -W 1` by hand: on macOS that waits one
millisecond and nothing has time to answer.

### `zsh: permission denied: ./ops/find-camera.sh`

The executable bit. The two scripts are committed with it set, but a file copied rather
than cloned loses it:

```bash
chmod +x ops/find-camera.sh ops/push-camera.sh
```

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

## 10a. How many cameras this host can actually count on (SAC-87)

**Analysis throughput does not add as cameras are added — it FALLS.** That is the sizing
fact, it is counter-intuitive, and it is why this section exists. Every row below is a
measurement from `docs/release-notes.md`; nothing here is interpolated.

| Cameras | Categories | per-camera fps | aggregate |
|---|---|---|---|
| 1 | sacks only, native 352×288 | 4.07 – 5.31 | **~4.7** |
| 3 | sacks only | 0.93 / 1.00 / 0.93 | **~2.9** |
| 2 | all four (historical) | 0.55 / 0.60 | ~1.15 |
| 3 | all four (historical) | 0.55 / **0.09** / 0.50 | ~1.14 |

Read the first two rows together: going from one camera to three took the **aggregate**
from ~4.7 to ~2.9. The cameras do not merely divide a fixed budget, they contend for it and
lose some of it to the contention, so **per-camera rate falls faster than 1/N**. Do not
compute a per-camera estimate by dividing a single-camera figure — it will be optimistic.

**There is NO two-camera, sacks-only measurement.** The two "all four" rows predate the
removal of the category checkboxes and the context model, so they describe a configuration
this build cannot be put into and are kept only to show the shape. That means the two-camera
case — the most likely first expansion a site will attempt — is **unmeasured**, and this
document will not guess it. Measure it on the host before committing to it.

**The floor is `pipeline.min_analysis_fps`, 4.0 fps.** Only the one-camera row clears it.

**Measured consequence, and the reason to take this seriously:** with three cameras
attached, three loads over about forty minutes counted **0 sacks each** against roughly
forty carried, and `session_camera_counts` held no rows. The detector was drawing boxes the
whole time.

### The working envelope on four cores

**One camera, at the camera's native resolution.** Native beat 720p in the same measurement
— 4.7 fps at 352×288 against 3.1 at 1280×720 — because analysis is the bottleneck and
bandwidth is not, so a bigger picture costs rate and buys nothing.

The single biggest cost in the historical rows is **gone**: the four-category checkboxes
loaded a 99 MB context model beside the sack detector at +319 ms per frame, and unticking
them was worth 2.5× aggregate (1.14 → 2.86 on three cameras). Both the checkboxes and the
context model have since been removed, so today's build starts from the sacks-only rows. Do
not reintroduce a per-camera second model without re-measuring this table.

### Before attaching a second camera

Read the per-camera analysis rate off each camera's page and compare it to 4.0. If
attaching camera N pushes the others below the floor, **they are all now counting badly and
nothing says which camera caused it**.

> ~~the banners fire per camera and are silent about the shared cause~~ — **RETIRED 6 September
> 2026 (SAC-87).** Every camera on the host now also carries one sentence about the host, the
> same on each: `2 cameras share this host — together they are analysed at about 6.7 fps, and 2 cameras need 8 fps (4 each) to count reliably. Run fewer cameras on this host, or give it more cores or a GPU`
> (`host_capacity_banner`, `backend/app/vision/health.py:74-116`; the figures are `f54c440`'s
> two-camera measurement, 3.43 and 3.27 fps, recorded in `backend/app/vision/detect.py`). It is
> on the response that confirms adding a camera, before the new camera's own rate has been
> measured. It still names no single camera as the cause, because the remedy is the host's:
> fewer cameras on it, or more cores or a GPU.

A site that needs several cameras counting needs more cores, a GPU, or more hosts, and that
should be decided from a measurement on the intended hardware rather than from this table.

**Provenance.** Measured on a 4 vCPU host with no GPU that was also running Vite, two
mediamtx instances, two ffmpeg processes and an MJPEG server, so the absolute numbers are
**pessimistic**. Later work reduced thread contention between camera workers, which improves
these figures; the improved numbers are recorded on SAC-87 in Jira and are deliberately not
reproduced here, because this document quotes only what is in the repository. The *shape* —
throughput falling as cameras are added — is what the sizing rule depends on, and it is
reliable. No real camera, GPU, macOS or Windows host was involved.

## 11. What is not verified here, and why

Stated so nothing in this document is mistaken for something it is not:

- **The GPU overlay was not run.** No GPU on this machine. Its compose configuration
  validates; that is all that is claimed.
- **The `ingest` profile was not started.** `docker compose --profile ingest config`
  validates, but that says nothing about the host: `mediamtx` needs
  `ops/mediamtx.yml`, which is gitignored and generated by
  `ops/make-ingest-config.sh` from a template, and a fresh clone does not have that
  file. **Validating and being ready to start are different claims, and this document
  used to run them together** — see the note in §3 (SAC-93). What is measured now:
  `./ops/preflight-ingest.sh` exits 3 on a tree with the file absent, and
  `docker compose --profile ingest up mediamtx` on such a tree makes the container exit
  1 with `open /ops/mediamtx.yml: no such file or directory` rather than starting.
  A *successful* ingest bring-up with a phone publishing is still untested here —
  `ops/phone-over-internet.md` owns that path.
- **`docker compose up -d` was executed with port 80 already taken** by an unrelated
  listener on this machine. Every service came up; only `frontend` failed to bind, and
  it was then started on another port. The eight-service healthy state in §4.5 is real,
  with `frontend` on 8090 instead of 80.
- **The RTSP-publisher test was not run.** It needs `ops/get-mediamtx.sh`.
- **No camera was connected.** Everything about counting — calibration, the bed
  outline, live overlay — is [`ops/first-camera.md`](../ops/first-camera.md), and
  nothing in this document has exercised it. §9a's camera *settings* and *error ladder*
  are measured on **one** real camera, a CP Plus Dahua OEM; §9a.6, adding it in the
  dashboard, is not. **No camera of any other make has been connected** — the addresses
  in [`ops/camera-brands.md`](../ops/camera-brands.md) are transcribed from vendor
  documentation and that table marks every row.
- **Nothing was run on macOS or on Windows.** The whole of §1a for those two platforms,
  the `chown` advice in §4.1, the WSL2 route, and every macOS branch inside
  `ops/find-camera.sh` and `ops/push-camera.sh` are written from published documentation
  and marked as such at each point. §0 has the per-platform table. **This is the largest
  gap in this document** and the first thing to fix by running it.
- **The camera-discovery sweep was not run on any platform.** The host has no `ping`,
  `arp`, `ip` or `ifconfig` installed, so no address was ever swept from it. What *was*
  executed in the two `.sh` scripts: argument parsing, IPv4 and MAC validation, the
  URL-encoder, credential masking against real `ffprobe` output, `--help`, `bash -n` and
  `shellcheck`.
- **The relay itself was not run.** No camera, and no ingest to publish to. The `ffprobe`
  flags it uses were executed against an unreachable address, which proves the flags are
  accepted and that it fails rather than hangs; it proves nothing about a stream.
- **`backend/requirements.txt` was resolved and dry-run installed on Linux only.** Not
  installed anywhere, and not on macOS or Windows at all.

---

## Where to go next

| For | Read |
|---|---|
| **A camera on the same network as your local stack** | **§9a above** — the direct path, no relay |
| Connecting a camera of any make, and actually getting a count | [`ops/first-camera.md`](../ops/first-camera.md) |
| The RTSP address for a particular make, and ONVIF discovery | [`ops/camera-brands.md`](../ops/camera-brands.md) |
| Running several cameras at once, and what it costs | [`ops/first-camera.md`](../ops/first-camera.md) §7, and §9a.8 above |
| Every way a camera can fail, and what to do about each | [`ops/first-camera.md`](../ops/first-camera.md) §8, [`docs/failure-messages.md`](failure-messages.md) |
| Listing every camera on a subnet, or finding one whose address keeps moving | [`ops/find-camera.sh`](../ops/find-camera.sh) (macOS/Linux), [`ops/find-camera.ps1`](../ops/find-camera.ps1) (Windows) |
| Host prep on a new machine, firewall, backups | [`ops/install.md`](../ops/install.md) |
| Deploying to a server, verification, rollback | [`ops/DEPLOY.md`](../ops/DEPLOY.md) |
| A camera the stack cannot reach | [`ops/push-camera.sh`](../ops/push-camera.sh) (macOS/Linux), [`ops/push-camera.ps1`](../ops/push-camera.ps1) (Windows), [`ops/first-camera.md`](../ops/first-camera.md) §0b |
| A phone or USB camera instead | [`ops/phone-over-internet.md`](../ops/phone-over-internet.md), [`ops/usb-camera.md`](../ops/usb-camera.md) |
| Exact pinned dependency versions | [`backend/requirements.txt`](../backend/requirements.txt) — generated; [`backend/pyproject.toml`](../backend/pyproject.toml) is authoritative |
| What the detectors are and are not | [`models/README.md`](../models/README.md) |
| What the system is specified to do | [`docs/fsd.md`](fsd.md), [`docs/tdd.md`](tdd.md) |

**Keep this document current.** If you change `docker-compose.yml`, `.env.example`,
`backend/pyproject.toml`, `frontend/package.json`, the migrations or the test baselines,
change this file in the same pull request — and run the step you changed before you
write down what it does.

**And keep the two halves of each script pair in step.** `ops/find-camera.sh` /
`ops/find-camera.ps1` and `ops/push-camera.sh` / `ops/push-camera.ps1` do the same job on
different platforms. A change to one that is not made to the other leaves half the team
with a different tool. Each file says so at the top.

**If you run this on macOS or on Windows, correct the parts marked unverified.** §0 lists
them and §11 says what is missing. Replacing "written from the documentation" with
"executed, and here is the output" is the most valuable edit this document can receive.
