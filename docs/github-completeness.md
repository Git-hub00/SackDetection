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

**That number is not independently re-derivable and should not be read as one.** A reviewer
running its own sweep counted **133** in the same stated categories, and 1,634 with a broader
definition. The gap is "paths passed to scripts", which this document never defined precisely
enough to reproduce. What *is* reproducible, and what matters, is the outcome: **one real
finding**, and it reproduces exactly. Bare filenames inside prose are
excluded on purpose — `` `sources.py` `` in a sentence is not a claim that a file sits at that
path, and a first version of this check that counted them reported 68 "findings" of which 66
were English.

### One real finding

**`programs/sack-detection/reviews/SAC-13-verification.md` does not exist and never has.**

`GATES.md` and `programs/sack-detection/reviews/SAC-13-decision-memo.md` both link to it, and
both describe it as a targeted verification pass that "checks each fix against the specific
claim its commit makes, including mutation testing where a claim could be proven false".

```
$ git log --all --oneline -- '*SAC-13-verification*'
$
```

No output on any branch. This is worse than a broken link. SAC-13 hit the three-round review
cap, and the memo asks a human to approve **on the stated basis that the post-round-3 fixes
never received an adversarial review round** — offering the verification pass as one of the
two things done instead of one. One of those two things was never done. Tracked as **SAC-86**,
which asks for the pass to be *performed* and the record *corrected*, not for the link to be
quietly fixed.

### Four references examined and found not to be defects

Recorded so nobody re-investigates them.

| Reference | Why it is fine |
|---|---|
| `ops/mediamtx.yml` — from `docker-compose.yml` | ~~Guarded by `${MTX_PUBLISH_USER:?}` / `${MTX_PUBLISH_PASS:?}`, so a clone that has not run the generator fails before any mount happens.~~ **WRONG, and it is this audit's one real mistake — see the correction below (SAC-93).** |
| `ops/env.example` — from `.github/workflows/ci.yml` | CI asserts this file does **not** exist. There is one env template and it is `.env.example`, because that is the path `README.md`, `ops/install.md` and `ops/DEPLOY.md` all tell an operator to copy. The reference is a guard against the wrong one coming back. |
| `ops/make-ingest-config` — from `docker-compose.yml` | A comment naming the script pair without an extension. Both `.sh` and `.ps1` are committed. |
| `ops/bin` — from `ops/get-mediamtx.sh` | That script's own second line says the directory is untracked, and the script creates it. |

### The one row in the table above that was reasoned about rather than run — and it was wrong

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
| `frontend/package-lock.json` committed | **PASS** — lockfileVersion 3, **239 packages** plus the root entry (240 objects in `packages`), so `npm ci` is possible |
| Alembic chain | **PASS** — 11 migrations, one root, exactly one head (`f1b3d76c8e59`), no forks, every `down_revision` naming a migration that exists |
| Both detectors `config/config.yaml` names are committed | **PASS** — `models/coco-context-yolov8m.onnx`, `models/sack-detector-cuval-v1.onnx` |
| No secret in the committed `config/config.yaml` | **PASS** — no secret-shaped key at all. MinIO credentials come only from `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`; `backend/app/core/settings.py:333-334` reads them from the environment and `object_store.py:222` names both variables when they are absent |
| Every third-party import **that `backend/` uses** is a declared dependency | **PASS** — 12 roots, all declared |
| Every third-party import **in the whole tree** | **FAIL** — see below |

### The import row, corrected

The row above originally read *"every third-party import is declared — 12 roots"*. An
independent reviewer re-ran it across `backend/`, `tools/` and `training/` and got **13
roots (14 counting `alembic`)**, of which **`torch` and `ultralytics` are declared in no
manifest anywhere in the tree**. Confirmed:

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
suite at all**. `training/` is 346 MB of the 552 MB tracked, so excluding it is exactly what a
bundle wants to do — and that has to be stated wherever the bundle is documented rather than
left for somebody to trip over. The first version of this section said "cannot run the full
suite", which understated it.

**And it is not the only such reach — this document named one of five, and not the largest.**
`backend/tests/test_palette_parity.py` reaches into `frontend/`: 18 tests with it, 18 failures
without. A reviewer then parked each sibling directory in turn and counted the *additional*
failures against a constant baseline:

| parked | extra failures | spread over |
|---|---|---|
| `ops/` | **+53** | `test_compose` 42, `test_deploy_preflight` 10, `test_camera_sources` 1 |
| `frontend/` | **+27** | palette 18, camera_sources 4, upload_alerts 3, unexplained_zero 1, compose 1 |
| `config/` | +3 | |
| `.github/` | +2 | |

So the sentence above understated its own finding twice: `frontend/` costs 27 failures across
five files rather than 18 in one, and **`ops/` — the biggest by a factor of two — was not
mentioned at all.** The reach is a property of the suite, not of one test file, and the honest
statement is that four sibling directories are load-bearing for the backend tests.

## What this does not cover

* **CI has never executed on this repository.** **233** workflow runs at the time of writing, every one dead in about four
  seconds with `created_at == run_started_at` and logs returning 404 — on `main` as well. So
  "the checks pass" is not available as evidence for anything here, and every PASS above is a
  run on this host that can be quoted, not a green tick. Tracked as SAC-77; it needs one
  billing action from a GitHub organisation owner and nothing else.

  An earlier version of this line said 192. That was the count when it was written, and it has
  risen by 41 while nothing about the code changed — which is the point rather than a
  correction: 41 more runs, 41 more failures, no build involved.
* **Actually starting the stack from a clone.** Method B validates the compose *definition*;
  it does not bring containers up. Doing that from a pristine extraction is the packaging
  work, and belongs with the bundle rather than here.
* **The 8,802 files under `training/dataset/`** were excluded from the extraction by size.
  (This said 8,818, which is the count for the whole of `training/` — the label was wrong, not
  the exclusion.) Their
  presence in the tree is confirmed by `git ls-tree`; their contents are not audited.

## Repository size, since it decides what packaging can do

| | Size | Files |
|---|---|---|
| `training/` | 346.4 MB | 8,818 |
| `models/` | 200.9 MB | 12 |
| `backend/` | 2.4 MB | 153 |
| everything else | **1.9 MiB** | **136** |
| **tracked total** | **551.6 MB** | **9,118** |

**The total was challenged and it holds.** A reviewer measured 9,122 files / 551.7 MB. Re-derived
here from `git ls-tree -r -l origin/main`, summing blob sizes: **9,118 files, 551.6 MiB** — and
9,119 on this branch, which adds exactly one file (this document). Recorded because a figure that
survives a challenge is worth as much as one that is corrected by it, and because the tracked-vs-working-tree
distinction this section opens with is precisely where such counts diverge.

`models/` is deliberately committed — `models/README.md` records why, per file: without the
weights a fresh clone starts a stack whose detector has nothing to load, and "counts nothing"
becomes indistinguishable from "not set up yet", which is the failure this project exists to
avoid. `training/dataset/synth/` is **4,400** JPEGs (and 4,400 label files) that no deployment
needs, and is the bulk of why a clone is expensive. **Two figures in this paragraph were wrong
when written:** it said "3,200-odd", and it said a clone costs 1.3 GB with history — `.git`
here measures **533 MB**, so the 1.3 GB was neither measured nor reproducible.
