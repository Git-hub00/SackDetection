# Is everything a fresh clone needs actually committed?

Checked twice, by two methods that share no code and can fail independently. The question
being answered is narrow and practical: **somebody clones this repository onto a machine that
has never seen it, follows the documents, and does not hit a missing file.**

Run against `origin/main` at `2d96fc7`, using a tree extracted with `git archive` rather than
the working tree — the working tree carries untracked build output, caches and stray model
files that would make an absent file look present. That distinction is the whole reason the
first method is trustworthy.

## Method A — every path the tree references must exist in the tree

258 path references considered: markdown links (a reader clicks these), bind mounts in
compose, `source`d files, and paths passed to scripts.

**That number is not independently re-derivable and should not be read as one.** Two
independent re-runs disagree with it and with each other: one counted **133** in the three
stated categories and **1,634** on a broader match, the other **134** and **1,558**. The gap
is "paths passed to scripts" and, for the larger pair, "a broader match" — neither of which
this document ever defined precisely enough to reproduce, which is why three sweeps produce
three answers. **No reference *count* in this document is authoritative, including 258.** What
is authoritative is the *outcome*, and the tree it was measured on: **two real findings** on
`origin/main` at `2d96fc7`. Each has been reproduced by somebody other than the author of the
row — SAC-86 by re-running the `git log` quoted below (re-run again for this revision, which is
how the correction under it was found), SAC-93 by a reviewer re-running the compose and
`docker run` commands quoted in its own section. Bare filenames inside prose are
excluded on purpose — `` `sources.py` `` in a sentence is not a claim that a file sits at that
path, and a first version of this check that counted them reported 68 "findings" of which 66
were English.

### Two real findings

**The first: `programs/sack-detection/reviews/SAC-13-verification.md` did not exist when this
was written, on any branch.** The second is **SAC-93**, which arrived from a row in the
not-a-defect table below and has its own section further down.

`GATES.md` and `programs/sack-detection/reviews/SAC-13-decision-memo.md` both link to it, and
both describe it as a targeted verification pass that "checks each fix against the specific
claim its commit makes, including mutation testing where a claim could be proven false".

```
$ git log --all --oneline -- '*SAC-13-verification*'      # when this was written
$
```

No output on any branch, at that point. This is worse than a broken link. SAC-13 hit the
three-round review cap, and the memo asks a human to approve **on the stated basis that the
post-round-3 fixes never received an adversarial review round** — offering the verification
pass as one of the two things done instead of one. One of those two things was never done. Tracked as **SAC-86**,
which asks for the pass to be *performed* and the record *corrected*, not for the link to be
quietly fixed.

**Since written, SAC-86 has been acted on and this finding is no longer current on every
branch.** The file now exists on `origin/sac86-verification`, added by commit `da5a0eb` — an
ancestor of that branch's current tip, which is deliberately not named here: this line has
twice quoted a tip SHA (`ada2035` most recently) that had already moved by the time it was
read, and a branch head is not a property this audit can keep correct.

```
$ git log --all --oneline -- '*SAC-13-verification*'
da5a0eb SAC-86: perform the verification pass that two documents said had been performed
$ git ls-tree -r --name-only origin/sac86-verification | grep SAC-13-verification
programs/sack-detection/reviews/SAC-13-verification.md
```

It is **not** on `origin/main`, which is the tree this audit is about and where `GATES.md`'s
link is still dangling, so the finding stands for `main` and closes when that branch merges.
The unqualified "no output on any branch" does not, and is corrected here rather than left to
read as current.

### Four references examined — TWO are not defects, and two were this audit's own mistakes

Recorded so nobody repeats the reasoning. **This heading said "three are not defects, and the
fourth was this audit's own mistake" until SAC-135, and the count moved because a second row was
struck.** Two rows below are now struck through: `ops/mediamtx.yml` (the original mistake, SAC-93)
and `ops/make-ingest-config`, which this table called a comment when it was a live instruction
Compose prints to the operator. So: **two** non-defects, `ops/env.example` and `ops/bin`, and two
rows that were reasoned about rather than run.

The lesson is the one this section keeps re-teaching, and it now has two instances instead of one:
a row asserting that something is *not* a defect, written from reading rather than running, is
worth less than no row at all — because "recorded so nobody re-investigates" is an instruction to
stop looking.

| Reference | Why it is fine |
|---|---|
| `ops/mediamtx.yml` — from `docker-compose.yml` | ~~Guarded by `${MTX_PUBLISH_USER:?}` / `${MTX_PUBLISH_PASS:?}`, so a clone that has not run the generator fails before any mount happens.~~ **WRONG. It is this table's own defect — the row was reasoned about rather than run — and is the second real finding; see the correction below (SAC-93).** |
| `ops/env.example` — from `.github/workflows/ci.yml` | CI asserts this file does **not** exist. There is one env template and it is `.env.example`, because that is the path `README.md`, `ops/install.md` and `ops/DEPLOY.md` all tell an operator to copy. The reference is a guard against the wrong one coming back. |
| `ops/make-ingest-config` — from `docker-compose.yml` | ~~A comment naming the script pair without an extension. Both `.sh` and `.ps1` are committed.~~ **WRONG, and wrong the same way as the row above it — reasoned about rather than run.** It was not a comment. `docker-compose.yml:277-278` carried it inside `${MTX_PUBLISH_USER:?run ops/make-ingest-config first; ...}`, and Compose **prints that message to the operator** when the variable is unset — the first ingest deploy — so it was a live instruction naming a command that exists only as `.sh` / `.ps1`. Fixed in SAC-135; the message now names both twins. The token is still discussed by its bare stem **here and in `docs/release-notes.md`**, which is what this document is for, so it stays unresolvable and stays on `EXPECTED_UNRESOLVABLE` — for that reason, not the one this row used to give. |
| `ops/bin` — from `ops/get-mediamtx.sh` | That script's own second line says the directory is untracked, and the script creates it. |

### The TWO rows in the table above that were reasoned about rather than run

*(This heading said "the one row" until SAC-135 round 4. The section below still describes the first — `ops/mediamtx.yml`, SAC-93 — because that is the one with a correction worth reading. The second is `ops/make-ingest-config`, struck in the table above, and its story is there.)*

**This is the most serious thing in this document, and this audit filed it as a PASS.**

The row claimed the compose guard stops Docker creating a *directory* named `mediamtx.yml`.
Measured on a clean `git archive` of `main`, following this document's own Method B:

```
$ cp .env.example .env                    # the documented first step
$ docker compose -f docker-compose.yml --profile ingest config -q ; echo $?
0                                          # the guard did NOT fire
$ ls ops/mediamtx.yml
ls: cannot access 'ops/mediamtx.yml': No such file or directory
$ docker run --rm -v "$PWD/ops/mediamtx.yml:/mediamtx.yml:ro" alpine:3 /bin/true
$ stat -c '%F' ops/mediamtx.yml
directory
```

`${VAR:?}` fires only on **unset or empty**. `.env.example` ships non-empty *placeholders*,
which are neither — so the guard is inert on the exact path every install document describes.
Docker then creates a directory, mediamtx mounts it over its config, finds none, and boots on
built-in defaults: **an RTMP ingest server with no publish password**, on the port this same
release records as internet-facing and probed by five hosts in 24 hours, with the publish
password named as the only thing stopping them.

`ops/deploy.sh` does not close it either. Its `REPLACE_ME` scan catches the placeholder case,
but **nothing anywhere checks that `ops/mediamtx.yml` exists** — `grep -n mediamtx.yml
ops/deploy.sh` returns nothing. An operator who sets a real, long, random password and forgets
the generator gets no password at all, and every check in the repository says they did it
right.

Filed as **SAC-93**. Two things worth naming about how it got here:

* **Every other row in that table was verified by running something. This one was reasoned
  from the presence of the `:?` syntax** — the exact check-a-description-of-the-thing shape
  this document was written to look for, committed inside the document looking for it.
* `docs/LOCAL-SETUP.md` shows `docker compose --profile ingest config --quiet  # exit 0` as
  the expected result. That is the inert guard presented as a passing check.

## Method B — the committed tree, exercised

Method A reads references. Method B runs things. Neither can cover for the other: a tree with
no broken references can still fail to start, and a tree that starts can still contain a
document pointing nowhere.

| Check | Result |
|---|---|
| Every committed `.py` compiles (`python3 -m compileall backend tools training`) | **PASS** |
| `docker compose -f docker-compose.yml config -q`, from `.env.example` copied to `.env` and nothing else | **PASS** |
| `docker compose -f docker-compose.yml --profile ingest config -q` | **PASS** |
| `docker compose -f docker-compose.yml -f docker-compose.gpu.yml config -q` | **PASS** |
| `docker-compose.gpu.yml` **alone** | **fails, correctly** — `service "camera-workers" has neither an image nor a build context specified`. It is an overlay. Every document that names it uses both `-f` flags; checked. |
| `frontend/package-lock.json` committed | **PASS** — lockfileVersion 3, **239 packages** plus the root entry (240 objects in `packages`) |
| `npm ci` resolves that lockfile | **PASS** — `npm ci --dry-run --no-audit --no-fund` in `frontend/` exits 0 and prints `added 239 packages` (239 `add` lines, no `node_modules` written). Row restored after being deleted for being unrun; the measurement is attached because "works" without one is what got it deleted. Two scope notes: **`--dry-run` resolves the lockfile, it does not install**, and this one row was run in a clean `git worktree` checkout rather than a `git archive` extraction. `frontend/` is untouched by this branch and `.gitattributes` declares no `export-ignore`, so the two carry the same bytes — but the procedure differs from every other row here and is named rather than glossed. |
| Alembic chain | **PASS** — 11 migrations, one root, exactly one head (`f1b3d76c8e59`), no forks, every `down_revision` naming a migration that exists |
| Both detectors `config/config.yaml` names are committed | **PASS** — `models/coco-context-yolov8m.onnx`, `models/sack-detector-cuval-v1.onnx` |
| No secret in the committed `config/config.yaml` | **PASS** — no secret-shaped key at all. MinIO credentials come only from `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`; `backend/app/core/settings.py:333-334` reads them from the environment and `object_store.py:222` names both variables when they are absent |
| Every third-party import **that `backend/` uses** is a declared dependency | **PASS** — all declared (root *count* removed; see below) |
| Every third-party import **in the whole tree** | **FAIL** — see below |

### The import row, corrected

The row above originally attached a root *count* to its PASS (*"12 roots"*). **That count is
removed, not corrected** — nothing in the tree enforces it and every re-count disagrees, because
the number depends entirely on what you decide to count: **10** third-party roots under
`backend/app/`, **11** under `backend/` once test-only `pytest` is included, **13** if the
`training/` reach (`export`) and `backend/`'s own test package are swept in, **14** counting
`alembic`. A figure that moves with its own definition and has no test behind it is exactly what
this audit exists to warn about, so it is gone. What *is* reproducible, and is the actual finding,
is that the same check run across `backend/`, `tools/` and `training/` shows **`torch` and
`ultralytics` declared in no manifest anywhere in the tree**. Confirmed:

```
$ grep -rniE '^\s*"?(torch|ultralytics)"?\s*[><=~]' backend/pyproject.toml backend/requirements.txt training/*.txt
$                                        # nothing
$ grep -rln 'import torch\|from ultralytics' backend/ tools/ training/
training/import_yolov5.py
training/export.py
training/evaluate.py
training/finetune.py
```

The check itself was sound; **its sentence claimed more than its scope**. It measured
`backend/` and said "the tree". The four files that need those packages are all in
`training/`, which is the retraining pipeline and is not part of any deployment — so this
does not break a fresh clone's *runtime*. It does mean **anybody trying to retrain a
detector from a fresh clone has to discover `torch` and `ultralytics` by hitting an
ImportError**, which is its own defect and is not this document's to fix.

### One thing Method B surfaced that is worse than a trap

`backend/tests/test_export_parity.py:20` inserts `training/` onto `sys.path` and imports
`export` from it:

```python
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "training"))
from export import MIN_AGREEMENT, MIN_IOU, _agreement, _iou, two_leg_parity
```

It collects 26 tests and the import resolves. Without `training/`, **pytest does not lose 26
tests — it aborts**:

```
$ python3 -m pytest backend/tests/test_export_parity.py -q --co     # training/ absent
ERROR backend/tests/test_export_parity.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
no tests collected, 1 error
exit code 2
```

A collection error interrupts the run, so the consequence is not "a smaller suite" but **no
suite at all**. `training/` is 346 MiB of the 552 MiB tracked, so excluding it is exactly what
a bundle wants to do — and that has to be stated wherever the bundle is documented rather than
left for somebody to trip over. The first version of this section said "cannot run the full
suite", which understated it.

**And it is not the only such reach.** `backend/tests/test_export_parity.py` reaches into
`training/` (above); `backend/tests/test_palette_parity.py` reaches into `frontend/`; and more
sibling directories are load-bearing than the first version of this section named. The fact a
bundle needs is qualitative and is pinned by the tests that do the reaching: **the backend suite
imports from sibling directories, so a bundle that ships only `backend/` does not run a smaller
suite — it fails.** `training/` aborts collection outright (exit code 2, shown above); the others
turn into failures rather than an abort.

The per-directory **failure counts** this section used to tabulate — `ops/ +53`, `frontend/ +27`,
`config/ +3`, `.github/ +2`, and the summary "four directories" — are **removed, not corrected.**
Every one of them was wrong, and nothing in this repository enforces any of them:

* `config/` does not cost 3 failures. With `SACKCOUNT_CONFIG` unset the suite raises
  `SettingsError: config file not found` (`backend/app/core/settings.py:311-314`) across hundreds
  of tests, so the "delta from parking `config/`" is not +3, it is undefined — a figure quoted
  without the precondition that decides it is not a figure.
* `ops/` costs far more than 53 (it misses whole files such as `test_ingest_paths` and
  `test_push_camera_twins`), and the load-bearing set is **at least six** directories, not four:
  `models/` and `training/` were absent from the table entirely.

These numbers depend on preconditions and an environment the table never stated, and a
measured-once count with no test behind it is precisely the shape this audit was written to
distrust. The load-bearing *fact* survives because tests enforce it; the counts do not, and are
gone rather than restated a fourth time.

## What this does not cover

* **CI has never executed on this repository.** Every workflow run dies in about four seconds
  with `created_at == run_started_at` and logs returning 404 — on `main` as well. So "the checks
  pass" is not available as evidence for anything here, and every PASS above is a run on this host
  that can be quoted, not a green tick. Tracked as SAC-77; it needs one billing action from a
  GitHub organisation owner and nothing else.

  Earlier versions of this line quoted a *number* of dead runs (192, then 233). The number is
  **removed, not updated again**: it climbs on its own with every push, nothing in the repository
  enforces it, and the count was never the point — that CI has never run is. It is a live figure
  from `gh run list`, not a property of the tree, and does not belong in a committed audit.
* **Actually starting the stack from a clone.** Method B validates the compose *definition*;
  it does not bring containers up. Doing that from a pristine extraction is the packaging
  work, and belongs with the bundle rather than here.
* **The 8,802 files under `training/dataset/`** were excluded from the extraction by size.
  (This said 8,818, which is the count for the whole of `training/` — the label was wrong, not
  the exclusion.) Their
  presence in the tree is confirmed by `git ls-tree`; their contents are not audited.

## Repository size, since it decides what packaging can do

Every row below is one tree — `origin/main` at `2d96fc7`, which is what this audit was run
against and what this PR branches from — so the columns sum. **The unit is MiB**, 2²⁰ bytes,
because these are `git ls-tree -r -l` blob-byte totals divided by 1048576; an earlier version of
this table labelled the same numbers MB, which they are not. The tracked total in decimal MB is
**578.4**.

| | Size (MiB) | Files |
|---|---|---|
| `training/` | 346.37 | 8,818 |
| `models/` | 200.89 | 12 |
| `backend/` | 2.44 | 153 |
| everything else | 1.88 | 135 |
| **tracked total** | **551.58** | **9,118** |

**This branch is two files larger than that**: `docs/github-completeness.md` (this document) and
`backend/tests/test_documented_claims.py`. On the branch, `backend/` is **154** files and
everything else **136**, for **9,120 files / 551.64 MiB**. `docs/release-notes.md` carries the
same table and the same pair of numbers; a previous version of this PR had one document saying
135 and the other 136, and a total row that did not add up.

**The total was challenged and it holds.** A reviewer measured 9,122 files / 551.7 MB; the size
agrees to rounding once its unit is read as MiB, the file count does not. Re-derived here from
`git ls-tree -r -l origin/main`, summing blob sizes: **9,118 files, 551.58 MiB**. Recorded
because a figure that survives a challenge is worth as much as one that is corrected by it, and
because the tracked-vs-working-tree distinction this section opens with is precisely where such
counts diverge.

`models/` is deliberately committed — `models/README.md` records why, per file: without the
weights a fresh clone starts a stack whose detector has nothing to load, and "counts nothing"
becomes indistinguishable from "not set up yet", which is the failure this project exists to
avoid. `training/dataset/synth/` is **4,400** JPEGs (and 4,400 label files) that no deployment
needs, and is the bulk of why a clone is expensive. **Two figures in this paragraph were wrong
when written:** it said "3,200-odd", and it said a clone costs 1.3 GB with history — `.git`
measured **533 MiB** when that was written, so the 1.3 GB was neither measured nor reproducible.
That figure is a `du` of a working checkout and drifts with every fetch, unlike the `ls-tree`
totals above; it is quoted as of writing, not as a property of the repository.
