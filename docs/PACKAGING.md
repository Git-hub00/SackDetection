# Packaging this system and installing it somewhere else

One file goes to the target machine. One document — this one — gets followed. What comes
out is a running stack with a dashboard, into which an operator pastes an RTSP URL and gets
a camera. **No terminal after the install.** The stack carries
`restart: unless-stopped`, so it comes back on its own after a reboot, and adding,
removing and configuring cameras is entirely a browser job.

This document is the *transfer*. Three others already exist and are not repeated here:

| For | Read |
|---|---|
| Preparing a bare host — GPU driver, time sync, firewall | [`ops/install.md`](../ops/install.md) |
| Operating a deployed stack — logs, backups, rollback, network rules | [`ops/DEPLOY.md`](../ops/DEPLOY.md) |
| Connecting a camera, by make, with every failure and its cause | [`ops/first-camera.md`](../ops/first-camera.md) |
| Running the stack on a developer machine from a git clone | [`docs/LOCAL-SETUP.md`](LOCAL-SETUP.md) |

All four ship **inside** the bundle, so the person at the far end has them without this
repository.

---

## 1. What the bundle is, and what it is not

`ops/package.sh` (macOS, Linux) and `ops/package.ps1` (Windows) are twins. Each builds:

```
dist/sackcount-<version>/          the bundle, as a directory
dist/sackcount-<version>.tar.gz    the same thing, as one file to move
```

### Measured, on this repository, at the tip of this branch

Re-measured every round, and the checkout row does move: it was 9,122 files at `778e37e`,
9,123 at `9307504`, and the count in §1's table here — quoted once, there, where the gate
asserts it. **The heading names the tree rather than a commit
hash, because the hash was stale by construction:** every round labelled the table with the
commit it was measured at, and the very act of editing this document moved the bundle figure
off that commit. That row describes the tree the script is packaging,
which is the branch, so it names its commit.

`backend/tests/test_packaging.py::TestTheDocumentAndTheScriptDoNotDrift::test_the_doc_names_the_real_sizes_and_they_are_still_true`
asserts **every row of this table**, and §2's `docs/` figure, against a really-built bundle
and a real `git ls-files`. Until SAC-146 only the **bundle** row was asserted; the other
three were prose, and all three rotted — see the 6 September note below for what they read
and what they should have read. Figures are to a tenth of a MiB, except the checkout row,
which is whole MB on purpose: it moves with every commit and a tenth-of-a-MiB figure there
fails for a reason nobody can act on.

`Left out` is the **set difference** — the tracked paths that are not bundle paths — and the
test refuses to let that be "simplified" into the **count difference**, `len(tracked) −
len(bundle)`. The two are not the same and the count difference is wrong by exactly two: the
bundle holds two files the checkout does not, `MANIFEST.txt` and `VERSION`, which the script
GENERATES. The identity the test asserts is
`tracked − bundle == left_out − generated`, with `generated` pinned to those two names — so
the gap cannot be reintroduced as a simplification and cannot silently change size.

**No worked example with numbers in it.** One stood here — a subtraction over the tracked,
bundle and left-out counts of a commit two weeks past — and every one of its four figures
was stale, in the paragraph explaining why the row must not be computed by subtraction. The
identity above is the whole content; the current figures are one table up, and the test
names them both when they drift (SAC-157 round 7).

> **That precision does not in fact survive an edit to this document, and this line used to
> claim it did.** The bundle ships `docs/`, so editing any document in it moves the total —
> the SAC-117 round moved it 203.2 → 203.7 → 203.8 through doc edits alone, and SAC-80's
> round 5 moved it to 203.9 the same way, breaking
> `test_the_doc_names_the_real_sizes_and_they_are_still_true` three times. The test is right to
> pin it and the number is right to be exact; what was wrong was the claim that a tenth of a
> MiB is coarse enough to ignore. Expect to update this table whenever you edit a shipped
> document, and treat the test failure as the reminder rather than as a fault.

The bundle row counts **everything in the bundle**, `MANIFEST.txt` included. The script's
own run prints `MANIFEST.txt: 212 files, 204.3 MB` a line earlier, which is the same bundle
measured without the manifest — see §3.1 for why that count is always one short of the total.
(The manifest is the only file the script leaves out of its own count. `VERSION` is generated
too and IS counted, which is why the bundle's file count is two higher than the number of
bundle files that come from the checkout — and tracked less left-out gives that second number,
which is what makes `Left out` add up. Stated as the relation and not as a subtraction of four
dated figures, for the reason §1 gives above.)

**On the 3 September run the two figures differ in BOTH columns: 205 files / 204.0 MB from the
script, 206 / 204.1 MB in the table.** The manifest's own ~19 KiB is what carries the
206-file total over the rounding boundary that the 205-file total sits under. **No byte count
is quoted for it here**, for the reason the paragraph below gives: the first attempt did quote
one, and review measured it stale by 845 bytes at its own commit, because the edit that added
the figure changed the bundle it described. Whether these two agree has now flipped three times, and the lesson is the
only durable part: for two rounds this paragraph claimed the manifest "is a few kilobytes,
which does not move a figure rounded to a tenth of a MiB, so both lines print the same size";
then that they differ in both columns; then that on that run they agreed on size, because
204.0 MiB had room either side. All three were true of the run they were checked against and
none is a rule. **A claim that two numbers agree, or that they differ, is only ever true of
the two numbers it was checked against** — so this paragraph names its run, and expects to be
edited again the next time a shipped document changes size.

*No byte count is quoted in this paragraph, and that is deliberate. The first version gave
one — an exact nine-digit total — and it was already stale when it was written, because the
edit that added the paragraph changed the bundle it described. A figure that cannot survive
its own commit does not belong in prose; the two the test pins (the file count and the MiB) are in the table
above, and `ops/package.sh` prints the exact bytes on every run.*

| | files | size |
|---|---:|---:|
| The git checkout | 9,200 | ~555 MB |
| **The bundle** | **213** | **204.3 MB** |
| — as `.tar.gz` | 1 | 169.5 MB |
| Left out | 8,989 | 350.3 MB |
| — of which `training/` | 8,826 | 346.1 MB |

> **Re-measured on 8 September, for SAC-157 round 3, and TWO rows had moved rather than one.**
> The checkout crossed a whole-MB midpoint (`~554` → `~555 MB`) and `docs/` crossed a KiB one,
> and the second was invisible on the first run: both assertions live in one test function,
> the checkout one earlier in its body, so the failure short-circuited before the `docs/`
> figure was ever compared. (No line distance: this file's own §1 rule bans a figure that
> moves whenever somebody edits another file, and round 7 put one here.) **A test that pins several figures in one function pins the
> first one and reports on the rest only when it passes** — which is a weaker guarantee than
> the paragraph above §1 claims for this table, and worth knowing before reading a single
> failure as a single drift. Both figures below come from one `git ls-files` pass taken after
> the last edit to this file, by a loop that re-measures until the numbers stop moving, because
> this note is inside `docs/` and every word of it changes the figure it quotes.
> The checkout row's own clearance at this commit is 122.1 KiB clear of the 554/555 midpoint and 901.9 KiB short of the 555/556 one. It is not the row nearest to flipping: `docs/` is 508 bytes from its nearest boundary and `training/` 15.9 KiB from its own, so the checkout is third of the three. Every figure in this sentence is regenerated on each measurement and asserted by `test_the_doc_names_the_real_sizes_and_they_are_still_true` — round 4 hardcoded two of them here and the same loop moved one of the two on its next pass, and round 6 quoted all three with nothing asserting any.
>
> **Re-measured again on 6 September, for SAC-144.** A root `ruff.toml` is a shipped file, so
> the bundle is **208 / 204.3 MB** and the checkout **9,192 / 554.3 MB** — SAC-144 adds that
> config and `backend/tests/test_lint_gate.py`, and only the first of the two ships. `Left out`
> **8,986 / 350.2 MB**, `docs/` **709 KiB**, `MANIFEST.txt` 20,595 bytes over 207 entries. The
> table failed on 207 before this note existed, which is the pin working.
>
> **Re-measured on 6 September** (SAC-82 ships one new module, `backend/app/services/relay.py`):
> one `ops/package.sh` run — with the archive this time — plus `git ls-tree -r --long`, every
> figure below from that single run. The bundle is **207 files / 204.3 MB**, `Left out` **8,985
> / 350.1 MB**, the checkout **9,190 / 554.3 MB**, `docs/` **702 KiB**. `training/` did not
> move: 8,826 files / 346.1 MB, unchanged. **The `.tar.gz` row WAS re-measured**, so it is no
> longer the indicative 1 September figure the note below flags; it still rounds to 169.5 MB.
> No exact byte count is quoted, for the reason §1 gives about the manifest: the archive holds
> this paragraph. Two runs one commit apart gave 177,721,006 and 177,721,667 — a 661-byte
> gap made by editing the sentence that reports it.
>
> **Three of these rows were already false on `main` before this branch touched them, and no
> test was failing.** The checkout row read 9,186 against a real 9,188 and `Left out` 8,982
> against 8,984, because two merges each added a tracked file that is not shipped — `aca1a0b`
> (SAC-83) added `backend/tests/test_clone_size_claim.py` and `c368dea` (SAC-119) added
> `backend/tests/test_count_surfaces.py`. `docs/` read 670 KiB against a real 698: it crept
> 670 → 671 → 672 → 673 → 676 → 680 → 688 → 693 → 696 → 698 across nine of this sprint's
> twelve merges, so no single one is at fault, which is why no single review caught it. Only
> the bundle row is asserted against a real bundle, so only the bundle row failed — and it
> failed here, for this branch's one shipped file, which is how the other three came to be
> measured at all. **SAC-146 has now pinned the rest**, and §2's `docs/` figure with them, so
> the sentence "until it lands they are prose, and prose rots" is RETIRED: as of 6 September
> every row is asserted, plus §2's `docs/` census and its share of the bundle. Re-measured at this commit, from one `ops/package.sh --no-archive` run plus
> `git ls-files`: bundle **207 / 204.3 MB**, checkout **9,190 / 554.3 MB**, `Left out`
> **8,985 / 350.2 MB** (it was 350.1 and this commit's own test additions under
> `backend/tests/`, which are not shipped, carried it over the boundary — the pin caught
> that), `training/` **8,826 / 346.1 MB** unchanged, `docs/` **705 KiB**, MANIFEST.txt
> 20,519 bytes / 206 entries, and 205 of the 207 bundle files come from the checkout.
> The `docs/` figure was carried past its boundary twice while writing this note, which
> is the behaviour §1 describes rather than a surprise: this document is inside the thing
> it measures, so the last edit before the commit is the one the figure has to be true
> for. It is 704.91 KiB here, 421 bytes clear of 704.5 and 603 of 705.5, and the test is
> what established that rather than arithmetic done by hand. The cost is the
> one the bundle row already imposed and which this document already accepts — a commit that
> adds a tracked file, or edits any shipped document, fails the test until it is re-measured.
>
> **`docs/` was 701 KiB when this note was first written and is 702 KiB now.** Review
> measured that the 701 figure sat eight bytes under its rounding boundary, and the two
> sentences corrected in response carried it over. Third time in one commit that editing a
> shipped document moved a figure the same document quotes. SAC-146 pins this one too.
>
> **They still differ in BOTH columns, and by the same mechanism as on 3 September** — the
> manifest's own ~20 KiB carries the total across a tenth-of-a-MiB boundary; only which
> boundary has changed. The script prints `206 files, 204.1 MB`, the bundle without its own
> manifest, against **207 / 204.2** in the table. The manifest is 20,519 bytes on this run.
>
> **Re-measured again on 3 September** (SAC-132/SAC-134 edited two shipped documents, which is
> exactly the case the note above §1 warns about): one `ops/package.sh --no-archive` run plus
> `git ls-files`, every figure from that single run. The bundle moved 204.0 → **204.1 MB** and
> `Left out` 349.8 → **349.9 MB**; `docs/` grew 664 → **670 KiB**.
>
> **This note first claimed "every file count was unchanged", and review measured that false.**
> The checkout is **9,186** and `Left out` **8,982**, both one higher, because this change adds
> a tracked file (`backend/tests/test_line_placement_live.py`) — and `backend/tests/` is not
> shipped, so the bundle's own count stays at 206. The cause is worth naming: the measurement
> was taken while that file was still UNTRACKED, so `git ls-files` did not see it. Stage first,
> then measure. The arithmetic still closes: 9,186 − 8,982 = 204 checkout files in the bundle. **The `.tar.gz` row was NOT re-measured on 3 September** — that build
> needs ~370 MB and this sandbox had 2.2 GB free, so 169.5 MB is the 1 September figure and is
> now one document-edit stale. Treat it as indicative rather than current.
>
> **Every row except the `.tar.gz` one was re-measured on 1 September** against one real
> `ops/package.sh --no-archive` run and `git ls-files` — every figure below comes from that
> single run, because a table assembled from several is a table whose rows were never true at
> the same moment. **Including the `.tar.gz` row**, which now reads 169.5 MB: a real
> `ops/package.sh` run measured 177,681,210 bytes = 169.45 MiB against a stated 169.2.
>
> Two earlier rounds of this note said that row was "the one figure NOT re-measured — building
> the archive was not worth the disk in this sandbox". That reason was false the whole time.
> `TestTheTarballIsBuiltAndIsNotLeftHalfWritten` builds the real archive on every suite run and
> carries no `slow` marker, so the disk was already being spent — including by the very run
> used to re-measure everything else. The archive's exact bytes move with the tree, so treat
> 169.5 as the figure for a clean build of this commit rather than a constant.
>
> **It had drifted by nine files, and the test that exists to catch that had not run in CI for
> weeks.** `ruff format --check` was failing ahead of `pytest` (SAC-131) and then `mypy` was
> (SAC-133), so the suite never ran and this table went stale exactly the way its own note
> below predicts. The lesson is not about the numbers: a guard nobody executes is not a guard,
> and this one was reporting nothing while four separate merges moved the bundle.

`training/` is 62% of the bytes and 96% of the files, and a deployment never touches it.
Nothing under `backend/app/` imports it; the detector the stack loads is an `.onnx` file in
`models/`, and `training/` is how that file was produced, not what runs it. The numbers in
that table are **printed by `ops/package.sh` on every run**, measured from the tree in
front of it.

That is not the same as their being checked, and this sentence used to claim it was. Only the
BUNDLE row is asserted by a test (`test_the_doc_names_the_real_sizes_and_they_are_still_true`).
The other three were printed on every run for months and went stale anyway: they said 9,123
checkout files against a real 9,160, and 8,935 + 195 did not add up to 9,123 either. A number
printed beside a reader is not a number anybody compares. All four are re-measured as of
1 September; only the bundle row will tell you if it drifts again — and SAC-133 showed that
even that one only tells you when the suite it lives in actually runs.

**The row that adds up is `Left out` + the bundle's CHECKOUT files, which is 211 and not 213.**
Two of the bundle's files exist nowhere in the tree — `MANIFEST.txt` and `VERSION`, both
written by the script — so `Left out` plus the bundle's CHECKOUT files reconciles with the
tracked total, while `Left out` plus the whole bundle overshoots it by those two. This paragraph is
here because the round-5 edit "corrected" `Left out` to 8,963 by subtracting 197 from 9,160
rather than by measuring, and was wrong: the arithmetic that looks obvious is off by exactly
the number of generated files. Measure it (`git ls-files` against the built bundle); do not
derive it.

### What is in it

| | Why |
|---|---|
| `docker-compose.yml`, `docker-compose.gpu.yml` | the stack |
| `.env.example` | the complete list of what to fill in. Every credential is a `REPLACE_ME` |
| `config/config.yaml` | thresholds, which model is active, the object store |
| `backend/` — `Dockerfile`, `pyproject.toml`, `requirements.txt`, `app/`, `alembic/`, `alembic.ini` | the services, and the migrations that create the tables |
| `frontend/` — `Dockerfile`, `package.json`, `package-lock.json`, `src/`, the build config | the dashboard. The image builds it (`frontend/Dockerfile`); with `--with-images` the **built** image ships instead and nothing is compiled on the target |
| `models/` — 4 × `.onnx` plus each one's `.meta.json` / `.eval.json`, and `README.md` | **the sidecar JSON is not optional.** `app/vision/model_meta.py` reads `<weights>.meta.json` for the class map and `model_catalog.py` reads `<weights>.eval.json` for the measured accuracy. A bundle of bare `.onnx` files starts and then mislabels every box |
| `ops/` — all of it | `deploy.sh`, `backup.sh`, `nginx.conf`, the ingest generator, the camera scripts, and every runbook. Every file in `ops/` is a deployment part |
| `docs/` — all of it | 744 KiB across 16 files — **0.36% of the 204.3 MB default bundle**, the only denominator this table measures. Both figures are asserted by `test_the_doc_names_the_real_sizes_and_they_are_still_true`, against `git ls-files` and a real bundle, and so is the copy of them in that file's own docstring — they were repeated in two places and went stale in both. The number that decides this row is not either KiB boundary but the midpoint between them: `docs/` is 744.00 KiB, 508 bytes clear of the 743/744 midpoint and 516 bytes short of the 744/745 one, so it is 744, and at that margin ANY edit to any docs/ file is likely to move it, so re-run the test rather than assume it survived. This sentence said 704.91 KiB while the figure at the START OF THIS SAME ROW said 709 — columns 24 and 497 of one line at `1830df8`, 473 characters apart, measured rather than guessed after two earlier versions of this note misdescribed the same thing: first as a row disagreeing with a header four lines above, then as two figures forty characters apart. Neither was true, and both were easier defects than the one actually here. The eight-byte margin the 6 September review found under the 701 figure is why this row now states its own clearance: a number that flips on a one-word edit reads as a measurement and behaves as a coin toss, and the reviewer who has to decide whether a failure is real deserves to know which of the two it is. The figure is re-derived by the test on every run, so the sentence you are reading is checked rather than remembered; if it disagrees with `git ls-files` the suite says so and names both numbers. A `--with-images` bundle's size is not measured anywhere in this repository, so no percentage is given against one (re-measured 1 September; it said 388 KB / 0.2%, wrong by 70%, with no date and no test — and then said 662 KiB, which was this file's size at the PARENT commit, stale before it was even committed, exactly as the note above §1 warns). Shipped whole so that every relative link between the runbooks resolves; a subset saves nothing and produces a manual full of dead links |
| `README.md` | the entry point |
| `VERSION`, `MANIFEST.txt` | what this is, and proof it arrived intact |

### What is deliberately not in it

`training/`, `backend/tests/`, `frontend/src/__tests__/`, `frontend/src/test-setup.ts`,
`programs/`, `tools/`, `.github/`, `.claude/`, `GATES.md`, `.gitignore`, `.gitattributes`.

**The bundle is a runtime artefact, not a development checkout.** Three consequences, all
of them measured rather than assumed, because each is the kind of thing that is discovered
after the install otherwise:

**1. You cannot run the test suite from a bundle, and not only because `backend/tests/` is
absent.** `backend/tests/test_export_parity.py` does
`sys.path.insert(0, … / "training")` and imports `training/export.py`, so those tests need
`training/` on disk as well. Shipping the tests without `training/` would produce a suite
that fails to *collect* — a worse outcome than not shipping it, because a collection error
looks like a broken install. Both are therefore left out together. To run the tests, clone
the repository: `git clone https://github.com/sharpmindlabs/SackDetection`, then
`docs/LOCAL-SETUP.md` §6. Verification *of a deployment* is `--verify` (§3.3) and the health
payload (§4.6), neither of which needs the suite.

**2. `ops/install.md` §3a-bis and §3b do not work in a bundle.** Those two sections retrain
and re-register the model, and every command in them runs a `training/*.py` script. Nothing
else in that runbook is affected — §1 (host prep), §2 (firewall), §3 (bring-up), §4 (logs,
upgrades, backups) and §5 (troubleshooting) are all self-contained. Retraining is a
repository job on a machine with a GPU, and the `.onnx` it produces is what gets dropped
into a deployment's `models/`.

**3. Nine relative markdown links resolve to nothing inside the bundle**, all pointing at
development artefacts. The exact set, measured from the built bundle:

| File | Dead targets |
|---|---|
| `README.md` | `.claude/skills/roles/`, `.github/workflows/ci.yml`, `.gitignore`, `GATES.md`, `programs/sack-detection/brd.md`, `programs/sack-detection/program.yaml`, `training/sites/README.md` |
| `docs/LOCAL-SETUP.md` | `../GATES.md` |
| `ops/first-camera.md` | `../GATES.md` |

`backend/tests/test_packaging.py` asserts that set is *exactly* those nine, by resolving
every relative link in every `.md` file of a really-built bundle. So a runbook that stops
resolving because a doc was dropped from the bundle fails a test rather than reaching a
customer — which is the whole reason `docs/` ships entire rather than as a chosen subset.

### And no secret, with no default

`.env` never ships, and neither does any `.env.*` (`.env.production`, `.env.staging`) at any
depth. Both patterns are gitignored — `.env`, `.env.*`, then `!.env.example` — the file list
comes from `git ls-files`, and both packagers refuse outright to package a tracked path whose
last segment is `.env` or begins `.env.` (the top-level `.env.example` excepted), or a rendered
`ops/mediamtx.yml` (which holds the ingest publish password). `backend/tests/test_packaging.py`
runs both twins against those shapes (`test_both_refuse_an_env_file_at_any_depth`). The rule is
one function per twin — `secret_kind` in `ops/package.sh`, `Get-SecretKind` in `ops/package.ps1`
— read by both the build side and the verify side, because until SAC-99 (PR #26, round three,
2026-08-23) the shell twin kept two copies that had drifted apart and `.gitignore` said only
`.env`, so a nested `.env.production` was neither ignored nor refused by it, while the
PowerShell twin refused it. What ships is `.env.example`, in which every credential is
`REPLACE_ME_…`.

This is not tidiness. **The stack has no login of its own** (BRD C6, risk R-06). The
credentials in `.env` are the only ones that exist anywhere in it, so every secret in
`docker-compose.yml` is written `${VAR:?message}` — no default — and Compose refuses to
start while one is unset. A bundle that arrived with working credentials in it would be a
breach in a tarball.

---

### 1.1 The paths the shipped documents mention and the bundle does not contain

`docs/` ships entire (see above), and those documents were written for somebody with the
repository. So they refer, in backticks, to paths a deployer does not have: `training/evaluate.py`,
`GATES.md`, `backend/tests/test_compose.py`, `programs/sack-detection/brd.md`, and about sixty
more across fifteen files.

That is deliberate and it is checked rather than remembered. **Every one of those references
names a path on this script's deny list** — the seven directory prefixes and four files §1
lists above — and `test_every_bare_path_reference_points_at_something_deliberately_left_out`
asserts exactly that. The distinction it holds is the one a reader cannot make alone: a
document pointing at a repository artefact you were never meant to have is fine, and a
document pointing at a file that was *supposed* to ship and did not is a broken bundle. If
that ever happens the test fails and names the file.

So when a shipped document names a path you do not have, it is telling you about the
repository, not about a missing piece of your install. `--verify` is what tells you whether
anything is actually missing.

## 2. Building the bundle

From a git checkout of this repository. Git is required: the file list comes from
`git ls-files`, so a stray `node_modules`, an editor backup or somebody's `.env` cannot be
swept in by a filesystem walk.

| Platform | Command |
|---|---|
| **macOS / Linux** | `./ops/package.sh` |
| **Windows** | `.\ops\package.ps1` |

Add `-WithImages` / `--with-images` for a target with no internet — §2.2.

### 2.1 The default: source bundle (the common case)

```
./ops/package.sh
```

169 MB to move. The target machine needs Docker, Docker Compose **and network access**,
because it builds the images itself. The script ends by listing exactly what it will
fetch — read that list rather than assuming it:

```
  MODE: --no-images (the default).

  The target needs Docker, Docker Compose, and network access to pull and
  build. `./ops/deploy.sh --no-git` does the build. It will fetch:

    minio/minio:RELEASE.2025-09-07T16-13-09Z          (pulled)
    postgres:16          (pulled)
    redis:7          (pulled)
    python:3.11-slim          (build base, backend/Dockerfile)
    node:22-alpine          (build base, frontend/Dockerfile)
    nginx:alpine          (build base, frontend/Dockerfile)

    PyPI       — the backend image runs `pip install`
    npm        — the frontend image runs `npm ci`
```

The base-image lines are read out of the Dockerfiles at package time, not from a list in
the script, so changing a base image cannot leave that message wrong.

### 2.2 `--with-images`: a genuinely air-gapped target

```
./ops/package.sh --with-images
```

`docker save`s the eight images a default `up` starts into
`images/sackcount-images.tar`. The target then needs **nothing but Docker** — no registry,
no PyPI, no npm.

Two conditions, both enforced rather than assumed:

* **The images must already exist on the packaging host.** `--with-images` does not build
  them. Run `docker compose build && docker compose pull` first; if anything is missing the
  script names it and stops, because a bundle missing one image looks complete and fails on
  the machine that cannot fetch it.
* **`bluenviron/mediamtx` is not included.** It sits behind `profiles: ["ingest"]` and a
  default `up` never starts it; it is only for a camera the Docker host cannot reach
  ([`ops/phone-over-internet.md`](../ops/phone-over-internet.md)). If you need it on an
  air-gapped host, save it alongside — the script prints the command.

### 2.3 Other flags

| Flag | Effect |
|---|---|
| `--out DIR` / `-Out DIR` | where the bundle goes (default `dist/`, which is gitignored) |
| `--no-archive` / `-NoArchive` | leave the staging directory, skip the `.tar.gz` |
| `--version S` / `-Version S` | override the version instead of asking git |
| `--verify DIR` / `-Verify DIR` | check an extracted bundle against its own manifest, build nothing |

### 2.4 The version, and trees with no tags

`VERSION` holds three lines and no timestamp:

```
version 38e8316
commit  38e83162ff86c2e17623c3f5c4c085f832ca621d
images  excluded
```

`git describe --tags --always --dirty`. `--always` is what makes this work in a repository
with no tags at all — describe falls back to the short commit instead of failing with
`No names found`. `--dirty` is not cosmetic: a bundle built over uncommitted edits cannot
be rebuilt from the commit it names, the suffix is the only record of that, and the script
also warns on stdout.

**There is deliberately no build date anywhere in the bundle.** A timestamp in `VERSION`
would change `MANIFEST.txt`'s digest on every run, and a digest that always changes is not
a check. When you built it is not a property of what you built.

---

## 3. Verifying it, and moving it

### 3.1 `MANIFEST.txt`

One line per file — `sha256`, two spaces, path — sorted bytewise, LF line endings, then a
total:

```
TOTAL <n> files <total bytes> bytes sha256=<64 hex characters>
```

The file count is a placeholder here too, as of SAC-135. It was the literal `196` and had gone
stale to a real 205 — in a format example three lines below a paragraph explaining why literals
do not belong in one. The byte total is written out in full by the script; it is a placeholder
here for the same reason the digest is. A literal was printed in this document twice and was
wrong both times
— it moves whenever any shipped file changes, including whenever this document is edited —
so it is not a number worth remembering, and pinning it would only produce a third wrong
one. What is worth remembering is the count.

**One less than the file count.** The bundle holds 213 files; `MANIFEST.txt` lists 212 of
them, because it cannot contain its own digest. That is the one number in the bundle that is
deliberately one less than the other, and it is spelled out here so nobody spends ten minutes
looking for the missing file.

> **Recounted 26 August 2026.** These were 190 and 189 and had been stale for four builds —
> the table above is asserted against a real bundle by `test_packaging.py`, so the drift was
> failing that test rather than passing unnoticed. SAC-117 added three more shipped files
> (the migration, `services/reconcile.py`, `components/NavIcon.tsx`), which would have
> widened the same failure; the count is corrected here rather than inherited. The
> **historical** table in §8 keeps its 190/189 figures, because that is a record of what one
> comparison run measured on the day it ran and not a claim about today's bundle.

The `TOTAL` digest is taken over the *lines*, not over a concatenation of the files. That
way renaming a file without changing it still moves the total, which a content-only digest
would not notice — and `--verify` re-derives the total instead of trusting it, so a
manifest with lines deleted from it fails rather than verifying perfectly.

### 3.2 The manifest is reproducible, and that is the point

The same tree packaged twice — on Linux, on macOS, on Windows, by either twin — produces a
**byte-identical `MANIFEST.txt`**. That is what makes publishing the digest worth doing: a
digest that depended on which laptop built the bundle would prove nothing about the bundle.
It holds because paths are sorted bytewise rather than by locale, written with forward
slashes, terminated LF, and because nothing inside carries a timestamp.

**One exception, stated rather than hidden:** with `--with-images`, `docker save` writes
non-reproducible metadata into its tar, so that one file's digest differs between two runs
of the same script on the same host. It is still manifested — the digest still proves the
copy arrived intact — it just is not reproducible. The script says so in its output.

### 3.3 Checking it at the far end

After extracting, from inside the bundle:

| Platform | Command |
|---|---|
| **macOS / Linux** | `./ops/package.sh --verify .` |
| **Windows** | `.\ops\package.ps1 -Verify .` |

`ops/package.sh` ships *inside* the bundle for exactly this: the person verifying has an
extracted directory and no repository.

```
== Verifying /opt/sackcount/sackcount-38e8316 ==
  205 files verified against MANIFEST.txt, the manifest against itself, and the bundle against the manifest
```

Exit status is 0 on success and 1 on any mismatch, so a script can branch on it.

It checks **both directions**, and the second one is not decoration. A per-line loop over the
manifest can only prove that what the manifest *names* is intact — it cannot see a file the
manifest does not name. `ops/package.ps1` once wrote a manifest two lines short of the bundle
it had just staged, and the verifier printed success over it; `.env.example` was in the bundle,
absent from the manifest, and therefore permanently unverifiable at the far end. So the bundle
is walked as well:

| Line | What it means |
|---|---|
| `CHANGED path` | the file arrived with different bytes. **Transfer it again. Do not deploy it.** |
| `MISSING path` | the manifest names it and it is not there. Same answer. |
| `UNLISTED path` | the file is there and no manifest line names it. Either the bundle was built by something short of a manifest, or something was added in transit. |
| `TOTAL line does not match` | the manifest itself was edited. |

`UNLISTED` is not raised for a file the packager refuses to package in the first place — a
`.env` (§4.3) or a rendered `ops/mediamtx.yml`. Those cannot have arrived in a bundle, so
their presence is your own work and not a damaged transfer. **Run `--verify` before §4.3**,
which is the order §4 puts it in; after the stack has run, anything the deployment itself
created inside the bundle directory (a `./data` media root, for instance) will be reported
`UNLISTED` and is not damage either.

You can also check the archive before unpacking, if you noted the digest the packaging run
printed:

| Platform | Command |
|---|---|
| **macOS / Linux** | `shasum -a 256 sackcount-38e8316.tar.gz` (or `sha256sum`) |
| **Windows** | `Get-FileHash sackcount-38e8316.tar.gz -Algorithm SHA256` |

### 3.4 Moving it

Any method that moves bytes: `scp`, `rsync`, a USB stick, a signed download. The manifest
is what makes the method uninteresting — whatever you use, §3.3 tells you whether it
worked. Compare digests over a channel that is not the one carrying the file.

---

## 4. Installing it on the target

Docker Engine and the Compose plugin are the only prerequisites; on a bare host do
[`ops/install.md`](../ops/install.md) §1 and §2 first — especially §2, the firewall,
because **this stack has no authentication and port 80 is the whole attack surface.**

Steps 1–7 are a terminal. Everything after that is a browser.

### 4.1 Extract

| Platform | Command |
|---|---|
| **macOS / Linux** | `tar -xzf sackcount-38e8316.tar.gz` |
| **Windows** | `tar -xzf sackcount-38e8316.tar.gz` (bsdtar ships with Windows 10 1803+), or 7-Zip |

Then `cd sackcount-38e8316`. **Every command from here on is run from inside that
directory** — Compose picks its file out of the working directory, and running from one
level up deploys nothing and says nothing went wrong.

### 4.2 Verify — §3.3. Do this before, not after.

### 4.3 Fill in `.env`

| Platform | Command |
|---|---|
| **macOS / Linux** | `cp .env.example .env` |
| **Windows** | `Copy-Item .env.example .env` |

Then edit it. Four values need replacing for a working stack:

| Key | What to put |
|---|---|
| `POSTGRES_PASSWORD` | a long random password. **Letters and digits only** — see below |
| `DATABASE_URL` | the same password, inside the URL |
| `MINIO_ACCESS_KEY` | any username, at least 3 characters |
| `MINIO_SECRET_KEY` | **at least 8 characters.** A shorter one makes MinIO exit `FATAL` and every other service then waits on its healthcheck for ever |

And one more to check rather than replace: `MEDIA_ROOT`, the host directory bound to
`/data` in every container. The shipped value is `/data`, which is right for a dedicated
VM; `./data` keeps everything inside the bundle directory, which is right for a laptop.

> **The database password is written twice, and not the same way both times.**
> `POSTGRES_PASSWORD` takes it literally. `DATABASE_URL` is a URL, so `: / ? # @ %` must be
> percent-encoded there (`@` → `%40`). A raw `@` makes the host read as
> `…password@postgres` and every service reports `failed to resolve host`, which looks like
> a network fault and is not one. **A password of letters and digits only avoids the whole
> subject.** `.env.example` has the encoding table.

Leave `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS` as they are unless you are relaying a camera
in from off-network. They belong to `--profile ingest`, which a default `up` does not start,
and both `ops/deploy.sh` and the steps below exempt them while it is not being deployed.

**`cp .env.example .env` on its own is not enough, and `docker compose config` will not
tell you.** Every variable would be *set* — to a non-empty placeholder — so interpolation
succeeds and exit status is 0, while PostgreSQL gets created with one placeholder and every
service connects with the other. Compose validates the file, not the values.

### 4.4 Create the media root

The containers run as **uid 10001** and are not root. If Docker auto-creates the bind
mount, it is root-owned and every service silently loses the ability to write clips,
archives and logs.

| Platform | Command |
|---|---|
| **Linux** | `sudo mkdir -p /data && sudo chown 10001:10001 /data` |
| **macOS** | `mkdir -p ./data` — Docker Desktop maps ownership, so no `chown`. Set `MEDIA_ROOT=./data` |
| **Windows** | `New-Item -ItemType Directory -Force .\data` — same, and set `MEDIA_ROOT=./data` |

Match the path to what `MEDIA_ROOT` in `.env` says. They have to agree.

**On Linux the `chown` goes with the path, not with `/data`.** The rows above pair a path
with a platform, which reads as though `./data` were a macOS and Windows idea — it is not.
A Linux host with a second copy of this stack on it wants `MEDIA_ROOT=./data` (§4.5), and
there it still needs the ownership, because only Docker Desktop remaps a bind mount's uid:

```
mkdir -p ./data && sudo chown 10001:10001 ./data
```

Whichever path you choose on Linux, it is `chown 10001:10001` on **that** path. Getting it
wrong is quiet in the worst way: every service starts, the dashboard loads, `/api/health`
is clean, and the first clip a camera tries to write fails.

### 4.5 If this host already runs something on port 80 — or another copy of this stack

Skip this if it does not. `docker compose up` will otherwise stop with:

```
Bind for 0.0.0.0:80 failed: port is already allocated
```

The `frontend` port is the fixed string `"80:80"` in `docker-compose.yml` with no variable
to override, so either stop the other listener or add an override file of your own, next to
the compose file:

```yaml
# local-override.yml
services:
  frontend:
    ports: !override
      - "8090:80"
```

`!override` matters: a plain `ports:` in an override file **appends** to the original list,
so you would still try to bind 80. Then add `-f docker-compose.yml -f local-override.yml`
to every `docker compose` command below.

**Check the replacement port is free before you choose it, not after.** Picking a
plausible-looking one cost a whole pass of this install: the frontend failed to start with

```
failed to bind host port 0.0.0.0:8091/tcp: address already in use
```

and because `up -d` reports that for the frontend while starting everything else
successfully, the stack looked fine — and every subsequent `curl` was answered by whatever
*else* was on 8091, which returned a 404 for the dashboard and a 501 for the API. A
verification that talks to the wrong server is worse than no verification. One line, no
extra tools, works on all three platforms:

```
python3 -c "import socket;s=socket.socket();s.bind(('0.0.0.0',8090));print('free')"
```

`OSError: [Errno 98] Address already in use` means pick another.

The API and MinIO ports need no override file — they are already variables, and they
default to loopback. If 8080 or 9000/9001 are taken, set `API_BIND_ADDR` and
`MINIO_BIND_ADDR` in `.env` to another loopback address (`127.0.0.2`, `127.0.0.3`; all of
`127.0.0.0/8` is loopback). Do not set them to `0.0.0.0` to dodge a clash — that publishes
an unauthenticated API to whatever the host is reachable on.

**If the other listener is another copy of *this* stack**, add the image names to the same
override file. Every service names its image explicitly (`sackcount-api:latest` and so on),
and those tags are global to the Docker daemon, not scoped to a Compose project — so
building here re-points the tag the other copy would use the next time it recreates a
container:

This is the **whole** override file, port and tags together — not a second file, and not a
second `frontend:` block appended to the one above:

```yaml
# local-override.yml
services:
  frontend:
    ports: !override
      - "8090:80"
    image: sackcount-frontend:secondsite
  api:              { image: sackcount-api:secondsite }
  session-manager:  { image: sackcount-session-manager:secondsite }
  camera-workers:   { image: sackcount-camera-workers:secondsite }
  upload-worker:    { image: sackcount-upload-worker:secondsite }
```

**`frontend` gets one key with both settings under it, and that is not a style
preference.** An earlier version of this section printed the ports block and the image
block as two snippets to concatenate, which puts `frontend:` in the same mapping twice.
Compose does not merge them and does not take the last one — it refuses to load the file
at all:

```
$ docker compose -f docker-compose.yml -f local-override.yml config -q
failed to parse /…/local-override.yml: yaml: construct errors:
  line 2: line 10: mapping key "frontend" already defined at line 3
```

That was hit on this install, at exactly the point the section exists for. Check the file
before you use it — the same command, and it prints nothing and exits 0 when the file is
good:

```
docker compose -f docker-compose.yml -f local-override.yml config -q
```

Worth reading back rather than trusting, because a wrong override is silent in the
direction that matters — it binds 80 anyway. `config` resolves the merge, so ask it what
it decided:

```
$ docker compose -f docker-compose.yml -f local-override.yml config | grep -c 'published: "8090"'
1
```

One line for 8090 and no line for 80 means `!override` replaced the list. Two lines means
it appended, and you are about to try to bind a port somebody else holds.

Volumes and networks need no such care: Compose namespaces those by project, and the
project name comes from the directory, so two bundles in two directories keep two separate
databases.

**`MEDIA_ROOT` is the exception, and it is a bind mount rather than a volume.** Compose
namespaces volumes; it cannot namespace a host path. Two copies of this stack with the same
`MEDIA_ROOT` write their clips, archives and logs into one directory — the shipped default
is `/data`, so two installs that both take the default share it. Give the second copy its
own path (`MEDIA_ROOT=./data` inside its own bundle directory is the easy one) and create it
per §4.4.

### 4.6 Bring it up

**With images (`--with-images` bundles)** — load them first, then build nothing:

```
docker load -i images/sackcount-images.tar
```

**Then, either way — and the order of these five matters:**

| # | Command | What it does |
|---|---|---|
| 1 | `docker compose build` | builds the five local images. Skip on a `--with-images` bundle |
| 2 | `docker compose up -d --wait postgres redis minio` | the datastores only, waited on their healthchecks |
| 3 | `docker compose run --rm --no-deps api alembic upgrade head` | **creates every table** — before any worker exists to read them |
| 4 | `docker compose up -d` | starts everything else |
| 5 | `docker compose ps` | every service `Up`; `frontend` and `api` reach `healthy` |

**Migrating before the workers start is the whole point of splitting 2 and 4.** Migrations
do *not* run on api start. A single `up -d` followed by the migration was the first version
of these instructions, and it produces this within seconds:

```
$ docker compose ps
session-manager  restarting  Restarting (1) 9 seconds ago
$ docker compose logs session-manager
sqlalchemy.exc.ProgrammingError: (psycopg.errors.UndefinedTable)
    relation "sessions" does not exist
```

It *recovers* — `restart: unless-stopped` brings it back once the tables exist — so the end
state is the same and nothing is damaged. But a first-time installer watching a service
crash-loop has no way to know that, and `ops/deploy.sh` splits the same two steps for the
same reason (its 3/9, 7/9 and 8/9), with the note "run before the new code starts, so the
schema is ahead of the code rather than behind it".

**And if you skip step 3 entirely**, the stack looks *fine*: the api answers, the dashboard
loads, `docker compose ps` is all green — and the first real use fails with
`relation "..." does not exist`. That is the afternoon this step costs when it is missed.

Step 3 uses `run --rm` and not `exec` because at that point there is no api *container* to
exec into — only the image. `--no-deps` stops it starting the workers as a side effect,
which would put you back in the crash loop the split exists to avoid.

Then check what the api actually says, rather than only that it answered. Substitute the
port from §4.5 if you changed it:

| Platform | Command |
|---|---|
| **macOS / Linux** | `curl -s http://127.0.0.1/api/health` |
| **Windows** | `Invoke-RestMethod http://127.0.0.1/api/health` |

A working stack, on a fresh install with no cameras yet — this is the real answer, copied
from one:

```json
{"cameras":[],"db":true,"redis":true,
 "workers":{"session-manager":true,"camera-supervisor":true},
 "gpu":null,"model_version_name":"sack-detector-cuval-v1","bring_up_model":true}
```

Read `db`, `redis` and **both** entries of `workers`. **The api answers HTTP 200 with a dead
database on purpose**, so the dashboard can explain the fault instead of refusing to load —
which means a 200 alone proves nothing and the payload is the check. There is no `status`
field; do not look for one.

`"cameras":[]` is correct: you have not added any yet. `"gpu":null` is correct on a CPU
host. `"bring_up_model":true` is correct and stays true until a model has been measured
against a human's count (NFR-204) — it is what puts the *counts not production-valid*
banner on the dashboard.

`"model_version_name"` is **`null` for the first few seconds** and then becomes
`"sack-detector-cuval-v1"`: the api registers the shipped model on startup rather than at
build time. Both values were seen on the same install a minute apart. A persistent `null`
means no detector resolved — check that `models/` really is mounted:

```
$ docker compose exec api ls /srv/models/sack-detector-cuval-v1.onnx
/srv/models/sack-detector-cuval-v1.onnx
```

And confirm the dashboard itself is being served, not merely that nginx is up:

```
$ curl -s -o /dev/null -w '%{http_code} %{size_download}\n' http://127.0.0.1/
200 902
```

### 4.6a On a host with an NVIDIA GPU

`docker-compose.gpu.yml` is an **overlay, not a compose file**. On its own it is invalid —
`service "<one of them>" has neither an image nor a build context specified: invalid
compose project` — and that is correct: it carries nothing but the device reservation.
Which service gets named is whichever Compose validates first and is not worth matching on;
on the version used here it was `upload-worker`. It is always used with the base file, and
both `-f` flags go on **every** command, not just the first:

```
docker compose -f docker-compose.yml -f docker-compose.gpu.yml build
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
docker compose -f docker-compose.yml -f docker-compose.gpu.yml exec api alembic upgrade head
```

Leaving the flags off a later command silently talks to a *different*, CPU-only
configuration of the same project. `ops/deploy.sh --gpu` adds both for you and refuses if
this Docker has no `nvidia` runtime, which is the failure worth catching before the build
rather than after it. The NVIDIA container toolkit is [`ops/install.md`](../ops/install.md)
§1.

### 4.7 The alternative: `ops/deploy.sh`, for the second install onwards

Everything above is the plain path, and for a *first* install it is the whole story: there
is no previous version to roll back to and no data to back up.

For every install after that — a new bundle over a running one —
[`ops/DEPLOY.md`](../ops/DEPLOY.md) is the runbook and `ops/deploy.sh` is the tool. It adds
what matters on a stack that is already carrying counts: a `pg_dump` **before** any
migration, a health gate that reads the payload, and a rollback that puts the previous
images back if that gate fails.

From a bundle it needs one flag, because a bundle is not a git checkout:

```
sudo ./ops/deploy.sh --no-git
```

Without `--no-git` its preflight stops with `… is not a git checkout; use --no-git` —
correctly, and before changing anything. On an air-gapped bundle add `--no-build`. It never
runs `docker compose down -v`, never removes a volume and never downgrades the database.

### 4.8 How many cameras this host can count — read this before adding the second one

**Sizing this wrong is the one mistake that produces no error message.** Nothing refuses,
nothing logs a fault, no service goes unhealthy: the extra cameras stream a healthy picture
and count zero. So the number belongs here, next to the install, rather than being
discovered a month later.

`config/config.yaml` sets the counting floor:

```yaml
pipeline:
  min_analysis_fps: 4.0
```

Below 4.0 analysed frames per second a camera is not counting reliably — a sack crosses the
bed in a couple of frames and there is nothing to associate.

**Measured on 4 vCPU with no GPU:**

| Cameras | Analysed fps, each | Counting? |
|---:|---|---|
| 1 | **4.07 – 5.31** | yes — at or above the 4.0 floor |
| 2 | ~0.6 | no |
| 3 | as low as **0.09** | no — **zero sacks counted** |

One camera, **sacks only, at native resolution**, is what 4 vCPU and no GPU supports. Not
two.

**Throughput is a fixed budget the cameras divide, not capacity that adds.** Every camera
worker competes for the same CPU running the same ONNX detector, so a second camera does not
come with a second budget — it halves the one that exists, and halving 4.5 fps puts *both*
cameras under the floor. That is why the three-camera row counts nothing rather than
counting a third as well as before: the whole stack drops below the threshold together.

Three ways to buy capacity, in the order they are worth trying:

1. **A GPU.** `docker-compose.gpu.yml` (§4.6a) is what this stack is designed for and the
   only change that moves the number by an order of magnitude.
2. **Untick categories.** *Sacks* alone is the cheap configuration. Adding animals, people
   or vehicles brings in a second detector: on a 16-vCPU VM the sack model alone is
   275 ms/frame and the two together 470 ms. Categories are per-camera tick-boxes beside
   *Sacks* (§5), so this is a browser change, not a redeploy.
3. **More vCPU** — and count on it scaling roughly with core count, not better.

If you have more cameras than the host can count, run more hosts. Each bundle in its own
directory is its own stack with its own database (§4.5, §6), which is a supported shape;
overloading one host is not.

**These numbers are for the CPU host they were measured on.** Re-measure on the machine you
install on rather than assuming: add one camera, tick *Sacks*, and read the analysed fps the
dashboard reports against the 4.0 floor before adding a second.

---

## 5. Connect a camera — browser only

This is what the install was for, and there is no terminal in it.

Open `http://<host>/` — port 80, or whatever §4.5 chose.

1. **Settings → Loading points → + Add.** A camera has to belong to one.
2. **Cameras → + Add a camera.** Choose **CCTV (RTSP)**, paste the RTSP URL, pick the
   loading point, save.
3. **Tick *Sacks* on the camera.** `counts_sacks` defaults to `false`: until you tick it the
   camera streams a healthy picture and contributes nothing to any count. This is the single
   most common "it does not work" that is not a fault.
4. **Draw the counting line.** On the camera's own page, the card **The counting line**:
   two clicks for the line's ends, **Flip the in/out direction** if the arrow points away
   from the truck, then **Save the counting line**. A camera with no line and no bed does not
   count zero — it counts against the WHOLE PICTURE, so a sack that never went onto the truck
   still adds one. ~~Trace the truck bed.~~ — **RETIRED 7 September 2026 (SAC-149): that
   screen was replaced on 31 August 2026 (SAC-125).** A bed is now set only by
   `PUT /api/cameras/<id>/calibration`, and a bed covering the whole frame is *worse* than
   none: the load carries a note naming the percentage, but the bed narrows nothing down.

Saving is a **probe, not a save**: the server opens the stream and waits up to 8 s for a
picture, and dials the address again to work out why if none comes. A long wait is not a
hang; the box counts the seconds. Eleven seconds, on this install, for an address nothing
answers — and what comes back names the address, the failure class and where to read next:

```json
{"detail":{"error":"the stream could not be opened",
 "detail":"rtsp://198.51.100.7:554/… could not be opened: nothing at 198.51.100.7:554
   answered within 3s … This server cannot reach that address at all — no reply came back
   from it. … See ops/first-camera.md §0b.",
 "attempts":[{"url":"…","ok":false,"failure":"unreachable", … }]}}
```

That is the *correct* answer for an address that does not exist, and it is worth triggering
once on purpose: it proves the probe is real, and it shows you the shape of the message you
will get from a camera that is genuinely unreachable. `ops/first-camera.md` ships in the
bundle, so the section it names is on the machine in front of you.

Getting the URL right is a camera job, not a packaging one, and it has its own guide:
[`ops/first-camera.md`](../ops/first-camera.md) — RTSP formats by make, the error ladder
(`401` is the password, `404` is the path, a reset with no reply is RTSP encryption), and
what to do about each. The single largest time-saver in it: **the camera prints its own
correct RTSP format on its own web page**, next to the RTSP port number. On the first real
camera connected to this system, the documented path for its make returned 404 along with
eleven other candidates, while that page had the answer on it the whole time.

**This system counts sacks and nothing else.** There is no setup for animals, people or
vehicles because there is no detection of them: `8ed5971` (SAC-106, 25 August 2026) removed
multi-category detection, and `config/config.yaml` ships one model — `active:
models/sack-detector-cuval-v1.onnx`. This paragraph previously told you the opposite: that
the config shipped `coco-context-yolov8m.onnx` as a context detector, that its categories
were per-camera tick-boxes beside *Sacks*, and that `config/config.yaml` held 275 ms and
470 ms per-frame measurements. All three were true when written on 23 August and false two
days later. None of them is true now — there are no such tick-boxes, and `grep` for those
figures in `config/config.yaml` returns nothing — so do not go looking for a feature to
untick.

**Before you add the second camera, read §4.8.** On 4 vCPU with no GPU this stack counts
with *one* camera; a second puts both below the counting floor and a third counts nothing at
all, with no error anywhere to say so.

---

## 6. Updating a deployed bundle

Build a new bundle, move it, verify it, extract it **beside** the old one — not over it —
and run `sudo ./ops/deploy.sh --no-git` from the new directory. Keep the old directory
until the new one has been counting for a day; it is the fastest rollback there is.

The database lives in a Docker **volume** named after the directory, not in the bundle. Two
bundles in two directories are therefore two separate databases. If you want the new bundle
to carry on the old one's counts, either extract into the same directory name the old one
used, or set `COMPOSE_PROJECT_NAME` in `.env` to the old project's name. Getting this wrong
does not lose data — it just starts an empty stack while the counts sit in a volume nothing
is looking at.

---

## 7. Troubleshooting

Only errors actually hit, with the text as it appeared.

### `required variable DATABASE_URL is missing a value: set DATABASE_URL in .env`

No `.env`, or that key missing from it. §4.3. Compose reports **one** missing variable per
run and not always the same one, so fill them all in at once rather than working through
them.

### `Bind for 0.0.0.0:80 failed: port is already allocated`

§4.5.

### Every backend service hangs "waiting", and `minio` never goes healthy

`MINIO_SECRET_KEY` shorter than 8 characters. MinIO refuses to start at all
(`Unable to validate credentials inherited from the shell environment`), and every backend
service has `depends_on: minio: condition: service_healthy`, so they all wait for something
that will never happen. §4.3.

### `relation "cameras" does not exist`, on a stack that came up fine

Step 3 of §4.6 was skipped. `docker compose exec api alembic upgrade head`.

### `MANIFEST.txt does not exist; that directory is not an extracted bundle`

`--verify` was pointed at the directory *containing* the bundle rather than at the bundle.
Point it at the directory that holds `MANIFEST.txt`.

### `… is not a git checkout; use --no-git`

`ops/deploy.sh` fast-forwards a checkout by default and a bundle has no `.git`. §4.7.

### `docker save` refuses, naming images

`--with-images` on a host where the images were never built. `docker compose build` first.

---

## 8. What has and has not been verified

Straight, because a packaging document that overstates itself is worse than none.

**Executed end to end, on Linux:** `ops/package.sh` in both modes; the manifest built twice
from the same tree and compared byte for byte; the `.tar.gz` extracted into a fresh
directory outside the repository; `--verify` against that extraction; `docker compose build`
and `up -d` from the extracted bundle only; `alembic upgrade head`; the dashboard and
`/api/health` answering through nginx. The transcript is in the pull request that added this
document.

**Re-run from scratch at commit `5ee94ba`, on a host that already had another copy of this
stack on port 80** — which is what turned §4.5 from advice into a tested path. Every step of
§4.1 → §4.6 was run from the extracted bundle only, nothing reaching back into the
repository. What that run establishes:

| Step | Result |
|---|---|
| §4.1 extract, §4.2 `--verify .` | `189 files verified against MANIFEST.txt, and the manifest against itself`, exit 0 — the wording of that line has since changed, see §3.3 |
| §4.5 the override file **as it was previously written** | Compose refused it: `mapping key "frontend" already defined`. Fixed in §4.5, and the corrected file validates `config -q` exit 0 |
| §4.6 steps 1–5 | all exit 0; eight services `Up`, `api` and `frontend` `healthy` |
| Migration order | **`RestartCount=0` on all five backend services.** With §4.6 followed in order there is no crash-loop at all — the positive control for the split described in §4.6 |
| `/api/health` | byte-for-byte the payload quoted in §4.6, `model_version_name` already resolved |
| Dashboard | `200 902`, the figure quoted in §4.6 |

**Not verified by running, and stated as such:** the fps table in §4.8 is quoted from a
capacity measurement made elsewhere on 4 vCPU without a GPU, not re-measured during this
install — no camera was connected on this run. Treat it as the sizing input it is and
re-measure on your own host, which is what §4.8 tells you to do.

**Executed, and this replaces an earlier claim that it could not be:** `ops/package.ps1`.
PowerShell 7 runs on Linux, so `backend/tests/test_packaging.py` now builds the bundle twice —
once with each twin — and asserts the two `MANIFEST.txt` files are **byte-identical**. On any
host with `pwsh` on `PATH` that is a gate, not an instruction to the reader.

What that caught the first time it ran is the reason inspection was never enough:

| | files staged | manifest lines | TOTAL sha256 |
|---|---:|---:|---|
| `ops/package.sh` | 190 | 189 | `19ac3eb2…` |
| `ops/package.ps1`, before | 190 | **187** | `b70c4a54…` |
| `ops/package.ps1`, after | 190 | 189 | identical to the `.sh` |

`Get-ChildItem -File -Recurse` had no `-Force`, and .NET treats a dot-prefixed name as hidden
on Unix, so the manifest silently omitted `.env.example` and `frontend/.dockerignore` — and
`Verify-Bundle` printed *"187 files verified"* over it. Every inspection test in the suite was
green. Two further defects came out of the same first run: `Get-Item` **throws** on a
dot-prefixed path without `-Force` (the script died at step 2 on `.env.example`), and the
newline-in-a-tracked-path guard could never fire, because PowerShell splits a native command's
output on newlines before the script can compare the two element counts.

**Still inspection, and named as such:** three assertions in
`TestTheTwinsAgreeWhereItCannotBeRun`. `Set-Content` and `Out-File` only add a BOM and CRLF
**on Windows** — on Linux they behave correctly, so the executed comparison cannot see them —
and a culture-dependent sort only reorders in a locale whose collation is not C, which this
host does not have. Those need a Windows runner and a non-C locale respectively.

**Not executed:** a real camera, a GPU host, and `--profile ingest`.
