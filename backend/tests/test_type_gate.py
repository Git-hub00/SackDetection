"""SAC-133. The suite must run before every static gate, and the checker must be pinned.

`mypy app` had been failing on `main` with six errors, and it ran in the `backend` job ahead of
`pytest`. A failing step ends the job, so the suite behind it never ran and the reported failure
was the typecheck every time. SAC-131 had already found `ruff format --check` doing precisely
this, moved it behind the tests, argued the general principle in the workflow's own comment, and
left `mypy` where it was — so the merge that fixed SAC-131 still did not run pytest in CI.

`mypy>=1.10` was also a floor, and `warn_unused_ignores = true` makes every `# type: ignore` in
`app/` specific to the checker that judged it, so a floor lets CI and a developer get different
answers from one tree.

## Read this before trusting this file

**There is no list here of what this file catches, and that absence is deliberate.** Five
earlier versions of this docstring each carried one, and review falsified all five — rounds
1, 2, 3, 4 and 6, after which the list was removed rather than rewritten a sixth time.

Round 7 falsified no list. It found something worse, and it is the one worth understanding,
because it was not a gap between two tests. It was the suite step being **exempt from the
only rule this file exists to enforce**:

    - name: Tests (unit + integration, coverage)
      working-directory: backend
      run: |
        mypy app
        pytest -q -m "not slow" --cov=app --cov-branch --cov-report=term-missing

All 17 tests green — 17 is what the tree review was looking at (`4c7b438`) contained.
Round 7's fix took it to 22, and 22 is where this mutation stops passing: reconstructed in
a worktree, `4c7b438` + the mutation gives `17 passed`, exit 0, and `187668c` + the same
mutation gives `2 failed, 20 passed`, exit 1.
Measured under the shell GitHub actually uses for `run:` blocks
(`bash --noprofile --norc -eo pipefail`), a failing first line exits 127 and `pytest`
produces no output whatsoever. That is SAC-133 verbatim — the ticket this file was written
to make impossible — and it passed because the before-suite loop both sliced
`steps[: indices[-1]]` and skipped `position in indices`, excluding the suite step twice.
Nine more defeats came with it, including a bracket test in front of the suite (permitted on
the stated grounds that `[ … ]` "RUNs nothing itself", which is wrong: it is the `test`
builtin and it returns a status), `set +eo pipefail` (the old `e\b` could not match the `o`
that follows it), a workflow-level `env:` one YAML level above anything this file read, and
`testpaths` in `pyproject.toml`, unwatched beside an `addopts` that was watched.

**So this file works two ways, and round 9 corrected the balance between them.**

The patterns above are a *denylist*: one per route review has used. They are kept because each
assertion message records how that route worked, and that history is the most useful thing here.
The `ALLOWED_*` sets are an *allowlist*, and what matters about them is not coverage but which
way an unforeseen change fails: an unknown step key fails, a second command in the suite step
fails, a flag not on the suite's list fails. (A variable pytest reads also fails, but by the
other mechanism — `PYTEST_ENV_NAME` is a denylist regex, and `ALLOWED_ENV_NAMES` is an empty
EXEMPTION set that makes nothing fail. An unforeseen variable this job needs passes, which is
the round-9 correction.) None of those
needed anyone to imagine the specific attack.

**But an allowlist that refuses ordinary work gets deleted, and rounds 7 and 8 built one.**
Round 9 measured it: of thirteen routine maintenance edits — a job `timeout-minutes`, a
workflow `permissions:` block (GitHub's own hardening advice), `concurrency:`, a Python
version bump, a new gate after the suite, an `upload-artifact` step, a new environment
variable, a third service, a `filterwarnings` key, a step-level `env:`, and a setup step
running `python --version` — **eleven of the thirteen failed this file**. One of them,
adding a gate after the suite, is precisely what this file's own one-sentence rule tells you
to do.

Ten of those eleven pass now. The eleventh — `python --version` in front of the suite — is
still refused, deliberately: a NEW command in that position has to be added to
`PERMITTED_COMMAND` with a reason, because that position is the whole subject of SAC-133.

(Round 10 tried to fix an earlier version of this sentence — ten edits listed against a
stated eleven — by appending `actions/upload-artifact`, which was already in the list. Round
11 caught the duplicate. The missing one was always `python --version`.)

So the line is drawn by a question rather than by an inventory: **does this bear on whether the
suite runs, and whether what can fail can fail the build?**

* It does → policed. The suite's own flags, the commands before it, the gates' own commands,
  `if:`/`continue-on-error:`/`shell:`, `on:` reachability, `checkout`'s `ref:`, `runs-on`,
  pytest's `addopts`/`testpaths`, mypy's `ignore_errors`/`exclude`, ruff's `exclude`, and any
  variable pytest reads.
* It does not → not this file's business. `permissions`, `concurrency`, a JOB-level
  `timeout-minutes` (a STEP-level one is caught — it is not an allowlisted step key, and
  round 16 measured both),
  extra services, service image TAGS, non-pytest environment variables, `uses:` steps after
  the suite, action version bumps, other `[tool.pytest.ini_options]` keys.

Two checks have been **reversed** on that test, and both reversals are recorded rather than
quietly dropped.

`python-version` is no longer pinned (round 9). An unresolvable version makes
`actions/setup-python` fail, so the JOB goes red — loud, and this ticket is about a job going
GREEN with the suite unrun. Refusing a routine 3.11 → 3.12 bump to prevent a failure that is
already obvious is exactly how a guard earns its deletion.

Service image tags are no longer pinned (round 13), for the same reason applied to the same
shape of edit: `redis:7` → `redis:8` failed this file, and a wrong tag cannot go green
quietly. The image NAME is still pinned, so swapping postgres for mysql is still refused —
measured, along with a gutted health probe and an emptied `image:`.

Both reversals share one gap, and it is worth naming rather than glossing: GitHub's runner
is not available in this container, so the LOUDNESS itself — a failed service or a failed
`setup-python` turning the job red — is reasoned from the action's contract, not measured.
What IS measured, for the tag half, is that `conftest.py` has no skip-if-no-database (one
conftest in the tree, no `skip` and no `pytest_collection_modifyitems` in it), so a
database the tests cannot use fails them rather than quietly skipping them.

## What this file is a defence against, which took ten rounds to state honestly

**Accidents and regressions. Not an adversary.**

Ten rounds of adversarial review found roughly a hundred ways past this file. Every one was
fixed, and every round found more. That is not a sequence that converges, and the reason is
structural rather than a shortage of effort: **anyone who can edit `ci.yml` can edit this file
too.** A guard living in the tree it guards cannot outrank someone with write access to that
tree — at the limit, they delete it. Bound 2 below is that same fact in miniature.

So the useful question is not "can this be defeated" — it can, and the git history is a
catalogue of how. The question is "does it catch what actually happens", and what actually
happens is a person moving a step, adding a check in the wrong place, narrowing a marker
expression to speed a local run up, or setting a config key without knowing it decides
collection. Every one of those is caught, and each assertion message says why.

The routes review used that are NOT caught are recorded here rather than left implied, because
a limit nobody wrote down is indistinguishable from an oversight:

* **An `addopts` that stops pytest running tests at all** — `--setup-plan`, `--fixtures`,
  `--collect-only`. The rule below judges `addopts` by the same allowlist as the command
  line and fires on anything that leaves tests running (`-x` → exit 1, measured), but a
  value that disables the run disables the check with it. All three exit 0 with no test
  executed; they do NOT print the same thing, and an earlier draft of this bullet said they
  did. Measured against a run of THIS FILE: `--setup-plan` and `--fixtures` print
  `no tests ran`, while `--collect-only` reports its whole collected count instead. On the
  REAL suite command none of them prints `no tests ran` at all —
  `test_no_level_of_this_workflow_sets_an_unexpected_environment_variable` records that with
  its invocation named. `--collect-only` reports its collected count either way. Two
  measurements of different commands, not a contradiction. Exit 0 with nothing run is
  the property that matters, and it is the one this bound is about.
* **Indirection through an environment variable the shell expands and `shlex` does not** —
  `--cov-report=$COV_REPORT` with `COV_REPORT` set to `term-missing --setup-plan`. `shlex` sees
  one token whose head is allowlisted; bash sees two words. Measured: zero tests, exit 0.
  Closing it would need this file to model shell expansion, which is a shell, not a test.
* **A gate step that edits its own environment before running** — writing a config file, or
  `$GITHUB_PATH`, on the line above `mypy app`. Any command is permitted after the suite,
  deliberately (round 9 blocked on the alternative), and this is the cost of that.

Each of those requires someone to sit down and construct a bypass. None is a slip. Recording
them is the honest position; claiming they are closed would be the tenth false claim in a file
whose entire subject is false claims.

**The tests are the specification.** Read them; do not read a summary of them.

Two bounds follow from what this file *reads*, rather than from anyone's judgement about
coverage. Round 7 also found me over-reading the second, so both are stated more narrowly:

1. It parses `ci.yml` and `pyproject.toml`. It cannot see inside what those merely name — a
   `pip install` running a package's build code, an `npm ci` postinstall, a Makefile target, a
   shell script, an action rewritten upstream behind a mutable tag, a `conftest.py` skipping
   at collection, or a branch-protection setting that is not a file in this tree.
2. It cannot fire when the configuration stops pytest from collecting it. Measured: with
   `addopts = "--collect-only"` this file reports every test it holds as *collected*, runs
   none of them, and exits 0 — no count is quoted here because this file's own test count
   rises whenever it grows, and a figure that rots is how rounds 12-18 each lost a sentence. The
   SAC-9 coverage gate — checked in the hope it would backstop that — prints `FAIL Required
   test coverage of 100% not reached. Total coverage: 22.83%` and exits 0 as well.

   **Bound 2 covers less than I claimed for it.** It applies only where pytest never runs.
   It is not a defence for a route where pytest runs, this file runs, and it passes anyway —
   which is what every one of round 7's blockers was. A check that must survive that needs to
   live outside pytest, and this one does not.

Neither bound is a coverage claim, and neither says the holes are gone. Holes almost certainly
remain inside what this file *does* read — six versions of this paragraph have said something
like that and been proved right each time.

The rule the file exists to hold is one sentence, and it does not depend on the tests being
complete: **if you add anything to the `backend` job that can fail, put it after the suite.**
"""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess
import tomllib

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/ci.yml"
PYPROJECT = REPO / "backend/pyproject.toml"

#: Every file pytest may read config from, taken from `_pytest.config.findpaths`'s own
#: `config_names` in the installed pytest rather than from memory:
#:
#:     pytest.toml, .pytest.toml, pytest.ini, .pytest.ini, pyproject.toml, tox.ini, setup.cfg
#:
#: Round 8 found the previous list wrong in both directions. It missed `pytest.toml`,
#: `.pytest.toml` and `.pytest.ini` — all three of which OUTRANK `pyproject.toml`, so any of
#: them silently wins and the `addopts`/`testpaths` checks below read the loser; measured, a
#: `backend/pytest.toml` with a narrowed `testpaths` took collection to 42 tests and this
#: guard to zero, with every test still green. And its comment claimed all three entries
#: outrank `pyproject.toml`, when `tox.ini` and `setup.cfg` rank BELOW it.
#:
#: They are all still listed, because a rival appearing at all means this file is reading a
#: file pytest may be ignoring — which is worth failing on whichever side of `pyproject.toml`
#: it sits.
#: mypy and ruff read rival files that OUTRANK `pyproject.toml` in just the way
#: `pytest.ini` does — and round 10 switched both gates off with them while every test here
#: stayed green: `backend/mypy.ini` with `ignore_errors = True` made `mypy app` report
#: `Success: no issues found in 69 source files` over a real error, and `backend/ruff.toml`
#: took `ruff format --check` from 172 files to `No Python files found`, exit 0. The
#: spelling matters and round 13 measured it: a rival `ruff.toml` REPLACES the whole ruff
#: configuration, `line-length = 100` included, so `exclude = ["app"]` turns the gate RED
#: (`87 files would be reformatted`, exit 1) rather than silent. `exclude = ["*"]` is the
#: one that goes quiet. Either way the rival is what needs watching, which is the point.
#: The precedent for watching rivals was already in this file; only pytest had it.
GATE_CONFIG_RIVALS = (
    "backend/mypy.ini",
    "backend/.mypy.ini",
    "backend/ruff.toml",
    "backend/.ruff.toml",
)

PYTEST_CONFIG_RIVALS = (
    "backend/pytest.toml",
    "backend/.pytest.toml",
    "backend/pytest.ini",
    "backend/.pytest.ini",
    "backend/tox.ini",
    "backend/setup.cfg",
)

# --------------------------------------------------------------------------------------
# The inversion, added in round 7. Everything above this line is a DENYLIST: a pattern per
# way a reader thought of to break the ordering. Seven rounds of review defeated that
# approach thirty-odd times, and round 7's first blocker was the worst of them — a checker
# on the line ABOVE `pytest`, inside the suite step's own `run:`, which every one of the
# then-17 tests passed because both halves of the before-suite loop excluded the suite step
# itself. Measured: `mypy_that_does_not_exist app` then `pytest -q` under GitHub's own
# `bash --noprofile --norc -eo pipefail` exits 127 with no pytest output. That is SAC-133
# verbatim, with the guard fully green.
#
# So the keys and the shapes below are an ALLOWLIST. The difference that matters is which
# way an unforeseen change fails: a denylist passes it, an allowlist rejects it and makes
# somebody write down why it is safe. That is the only property here worth trusting, and it
# is a property of the structure rather than of anyone's imagination.
#
# Every value was read off the workflow before being imposed, so none of this is aspiration.

#: Top-level keys. PyYAML parses the `on:` key as the boolean `True`, which is why
#: `_workflow_keys` normalises it — and why a workflow-level `env:` was invisible to the
#: previous version: nothing read the top level at all, so `env: PYTEST_ADDOPTS` one level
#: above the job walked past a check that merged only step and job env.
ALLOWED_WORKFLOW_KEYS = frozenset(
    {"name", "on", "jobs", "permissions", "concurrency", "defaults", "env"}
)

#: Job keys. Refusing the unknown is what makes `needs`, `if`, `continue-on-error` and
#: `strategy` fail here without any of them being named.
#:
#: `defaults` and `timeout-minutes` are permitted, and this comment used to claim both were
#: refused. `timeout-minutes` is ordinary maintenance (round 9 blocked on its rejection);
#: `defaults` is allowed as a KEY and judged on its content by
#: `test_every_run_step_uses_a_shell_that_stops_on_the_first_failure`, because the harm is a
#: shell without `-e`, not the key existing.
ALLOWED_JOB_KEYS = frozenset(
    {
        "runs-on",
        "services",
        "env",
        "steps",
        "timeout-minutes",
        "permissions",
        "concurrency",
        "outputs",
        "defaults",
    }
)

#: Step keys. `shell`, `if`, `continue-on-error` and `id` are out, which closes round 6's
#: `shell: bash {0}` route and the `if: false` routes from rounds 3 and 4 at their source.
#:
#: `env` is IN, and this comment used to claim it was out and that its absence closed
#: round 5's `PYTEST_ADDOPTS` route. Round 9 let it in — a step-level `PIP_NO_CACHE_DIR` is
#: an ordinary edit — and round 11 caught the comment still saying otherwise.
#:
#: Which check is load-bearing matters, and round 16 measured it rather than reasoning about
#: it. Round 5's own route — `env: {PYTEST_ADDOPTS: "--collect-only"}` — is closed by
#: `_neutered_by_env`, which is reached from two places — one test directly and the
#: `_suite_indices` helper that many others use — so deleting the env-name test does NOT reopen
#: it. Measured, with the test removed and the mutation asserted present in the parsed YAML:
#: `PYTEST_ADDOPTS=--collect-only` still FAILS the guard, rc 1, because `_neutered_by_env`
#: catches it (control: with the test merely deleted and nothing mutated, rc 0). What
#: deleting it DOES reopen is every value outside `NOT_REALLY_THE_SUITE` —
#: `PYTEST_ADDOPTS=--setup-plan` then passes, rc 0. Statuses rather than tallies, because
#: this file's own test count rises whenever it grows.
#: Keep the test, for that reason rather than round 5's.
ALLOWED_STEP_KEYS = frozenset({"name", "run", "uses", "with", "working-directory", "env"})

#: Environment variable names pytest itself reads, refused at any level of the backend job.
#: A DENYLIST of names — not, as an earlier draft of this comment had it, an allowlist of
#: them. These are the names that can empty the suite while `ci.yml` still reads correctly,
#: so these are the ones refused, rather than an exact roster of PERMITTED names: round 9
#: showed that roster rejecting an ordinary `MINIO_URL` and a `PIP_NO_CACHE_DIR` — two of
#: the thirteen routine edits it tried, eleven of which failed this file.
PYTEST_ENV_NAME = re.compile(r"^(PYTEST|PY_|PYTHONPATH$|PYTHONDONTWRITEBYTECODE$)", re.I)

#: Names matching the pattern above that are nevertheless safe. Empty today, and an entry
#: here needs a sentence saying why the variable cannot change what gets collected.
ALLOWED_ENV_NAMES: frozenset[str] = frozenset()

#: Every flag the suite command may carry, and nothing else. Round 9 walked past
#: `NOT_REALLY_THE_SUITE` twice, both times on the command line rather than in `env:`:
#:
#:   * `--setup-plan` (and `--fixtures`, `--setup-only`, `--fixtures-per-test`) — measured,
#:     all four exit 0 with no test executed: `--setup-plan` and `--setup-only` print
#:     `5 skipped, 1 deselected`, `--fixtures` and `--fixtures-per-test` print `1 deselected`
#:     and nothing else. Round 7 had already WRITTEN these four flags into this file's
#:     docstring while closing only the `env:` route, so the knowledge sat three lines
#:     above the hole for two rounds.
#:   * an explicit path, or `-o testpaths=…` — pytest consults `testpaths` ONLY when no path
#:     argument is given, so pinning `testpaths` pinned the loser. Round 9 measured it
#:     collecting 42 tests instead of the whole suite, exit 0, guard green.
#:
#: A denylist of flags has now failed three times, so this is the allowlist. Note the parse:
#: `shlex.split` on the ORIGINAL `run:`, not on `_shell_text`'s dequoted view — a real shell
#: parser keeps `-m "not slow"` as one token AND resolves `--collect"-only"` to
#: `--collect-only`, which is what round 8 needed the quote-stripping hack for.
ALLOWED_SUITE_FLAGS = frozenset({"-q", "-m", "--cov", "--cov-branch", "--cov-report"})

#: Flags that take a separate value token, so the token after them is not a stray path.
SUITE_FLAGS_TAKING_A_VALUE = frozenset({"-m"})

#: …and `-m`'s value is not skipped over, because it decides what runs. Round 10:
#: `-m "not slow and not postgres"` silently drops every postgres-marked test and exits 0.
#: NO figure is quoted here at all. The reason is repeated wherever a reader meets the
#: temptation to add one back, rather than stated once and forgotten: a count that includes
#: this file's own tests rises whenever this file grows. Round 21
#: found the collected pair written in round 10 stale by two; round 22 then found the
#: replacement sentence justifying its one remaining number by the wrong invariant —
#: measured, the deselected count is postgres-marked PLUS slow-marked (1001 + 1, disjoint),
#: not postgres alone, so one more `slow` test anywhere moves it too.
#:
#: What survives without a number is the trap the raw figure hid: pytest reports those
#: deselected tests against the FULL total, not against the smaller set that
#: `-m "not slow"` alone collects. Every other subsetting
#: route — a bare path, `-o testpaths=`, `testpaths`, `-k` — was policed. `working-directory`
#: is pinned too but does NOT belong on that list: rounds 24 and 25 measured that in this tree
#: every other value collects nothing (exit 5) or the whole suite, so it cannot subset here.
#: This is the shape a developer reaches for to speed up a local run and then commits by
#: accident.
EXPECTED_MARKER_EXPRESSION = "not slow"

#: Keys in `pyproject.toml` that switch a GATE off, as opposed to the suite. Round 9 reached
#: round 8's own accepted blocker — "took the typecheck from 69 source files to 1" — through a
#: file this test already parses: `[tool.mypy] ignore_errors = true` makes `mypy app` print
#: `Success: no issues found in 69 source files` over a REAL error and exit 0, which is worse
#: than narrowing the path because the reassuring sentence survives intact. `[tool.ruff]
#: exclude = ["app", "tests"]` takes `ruff format --check` from 172 files to 16, both exit 0.
#: Keys that must be ABSENT: each one switches a gate off outright.
GATE_DISABLING_ABSENT = {
    "mypy": ("ignore_errors", "disable_error_code"),
    "ruff": ("exclude", "extend-exclude", "force-exclude"),
}

#: Keys that legitimately exist and whose VALUE is pinned, because narrowing them is silent.
#: `[tool.mypy] exclude = ["alembic/"]` is real and right — migrations are not typechecked —
#: so the key cannot simply be banned. Adding `"app/services/"` to it would skip that package
#: with `mypy app` still reporting success, which is the same harm as `mypy app/__init__.py`
#: and just as quiet. `follow_imports = "skip"` silences everything imported.
GATE_CONFIG_PINNED = {
    ("mypy", "exclude"): ["alembic/"],
    ("mypy", "follow_imports"): None,
}

#: The runner. `runs-on: self-hosted-gpu-box` leaves every test here green and the job
#: waiting forever for a runner that does not exist, so the suite never runs.
EXPECTED_RUNS_ON = "ubuntu-latest"

#: `with:` keys each permitted action may carry, and the values that decide WHAT is tested.
#: Round 8's worst finding used none of the routes this file watched: `actions/checkout` with
#: `with: {ref: main}` makes CI check out `main` instead of the pull request's head, so every
#: gate passes against code that is not under review — silent, plausible, and it makes the
#: whole suite meaningless. `checkout` therefore takes no `with:` at all. A wrong
#: `python-version` or `node-version` fails setup and the suite never runs.
#:
#: `cache-dependency-path` is permitted because round 24 measured this guard refusing it, and
#: it is ordinary work. The reason first written here was wrong: it said the input is needed
#: when the requirements file is not at the repository root, but `setup-python`'s pip default
#: is the RECURSIVE glob `**/requirements.txt` with `**/pyproject.toml` as backup, so depth
#: never requires it. The real reason is better. CI installs from `backend/pyproject.toml`
#: (`pip install -e "./backend[dev,onnx]"`), while the default keys the cache on
#: `backend/requirements.txt` — a file whose own header reads "GENERATED. Do not hand-edit …
#: `backend/pyproject.toml` is AUTHORITATIVE" and which that install never reads. Pointing the
#: key at the file actually installed from is the correct use of the input.
#:
#: It selects a cache key, so a wrong value is LOUD — `setup-python` throws
#: "No file in … matched" when the glob matches nothing, the step fails and the suite never
#: runs, exactly like a wrong `python-version` above. It cannot make a gate pass vacuously,
#: which is the property this file polices. A guard that refuses routine work is the guard
#: round 9 showed on its way to being deleted.
ALLOWED_WITH: dict[str, frozenset[str]] = {
    "actions/checkout": frozenset(),
    "actions/setup-python": frozenset({"python-version", "cache", "cache-dependency-path"}),
    "actions/setup-node": frozenset({"node-version"}),
    "actions/cache": frozenset({"path", "key", "restore-keys"}),
}
#: Values pinned because getting them wrong is SILENT. `ref:` on checkout is the whole list:
#: it makes CI test a different commit from the one under review, and every gate then passes
#: against code nobody looked at — which is why `actions/checkout` takes no `with:` at all
#: above. A wrong `python-version` or `node-version` is loud (setup fails, the job goes red),
#: so round 8's pins on those are gone: round 9 showed them rejecting an ordinary 3.11 -> 3.12
#: bump, and refusing a routine upgrade to prevent a failure that is already obvious is how a
#: guard earns its deletion.
PINNED_WITH: dict[tuple[str, str], str] = {}

#: The services the suite talks to, by image NAME — the tag is deliberately not pinned.
#: A service that never reports healthy blocks the whole job: round 8 set postgres's
#: `--health-cmd` to `false` and no step in the job ran at all, with every test in this
#: file still green — a tally is not quoted, for the reason given at `EXPECTED_MARKER_EXPRESSION`.
#: That is what `EXPECTED_HEALTH_PROBE` closes, and it is the load-bearing half.
#:
#: The tag was pinned here until round 13, which is round 9's mistake repeated: `redis:7`
#: to `redis:8` is an ordinary infrastructure bump and it failed this guard. Nothing is
#: lost by letting it through, because no tag can produce a SILENT pass — `conftest.py`
#: has no skip-if-no-database, so the `postgres`-marked tests fail loudly against a server
#: that does not suit them rather than quietly turning into skips. Swapping the image for
#: a different piece of software is still refused.
#:
#: The name is taken as everything before the first `:` or `@`, so a DIGEST pin —
#: `postgres@sha256:…` — reads as `postgres` and passes. Round 13 reported digest pins as
#: silently passing; measured, they were being REFUSED, which would have made pinning by
#: digest — a supply-chain improvement — fail the guard. The split on `@` is that fix, and
#: the correction went the other way from the review for once.
#:
#: A REGISTRY prefix is still refused: measured, `public.ecr.aws/docker/library/postgres:16`
#: and `docker.io/postgres:16` both fail here.
#: That is deliberate rather than an oversight — a guard failure says "name the change",
#: and pulling the same software from somewhere else is a change worth naming.
EXPECTED_SERVICE_IMAGES = {"postgres": "postgres", "redis": "redis"}
EXPECTED_HEALTH_PROBE = "pg_isready"

#: The triggers the workflow must fire on. Deleting `pull_request:` leaves every test in
#: this file green while the job never runs on a pull request again.
REQUIRED_TRIGGERS = ("push", "pull_request")

#: `pytest` in the suite step is invoked with no path, so this decides what is collected.
SUITE_WORKING_DIRECTORY = "backend"

#: `[tool.pytest.ini_options]` keys that decide WHAT IS COLLECTED. Round 9 removed a blanket
#: key allowlist because it rejected `filterwarnings`, which cannot change collection — and
#: round 10 then cut the suite to 42 tests with `python_files = ["test_geometry.py"]`, a
#: sibling of the `testpaths` that was pinned. So the rule is neither "all keys" nor "one
#: key": it is the keys that decide collection, which are refused or pinned individually.
#: Keys that cannot change collection remain nobody's business here.
COLLECTION_DECIDING_INI_KEYS = (
    "addopts",
    "python_files",
    "python_classes",
    "python_functions",
    "norecursedirs",
    "collect_ignore",
    "collect_ignore_glob",
)
EXPECTED_TESTPATHS = ["tests"]

#: Shell keywords that CONSUME the status of the command they guard, so that command
#: cannot end the step under `-e`. `do` is deliberately absent: a loop body's status is
#: not consumed. Executed by `SHELL_FACTS` rather than asserted here —
#: `[ ! -e backend/pyproject.toml ]` alone exits 1 and the step ends, while
#: `if [ ! -e backend/pyproject.toml ]; then :; fi` exits 0. A repo-owned path on purpose:
#: round 19 found this sentence citing `/etc/hostname`, which macOS does not have.
#: `while` and `until` were here and are deliberately gone. They consume a status, but they
#: also loop: round 8 stalled the job with `while true; do echo waiting; done` in front of the
#: suite, built entirely from allowlisted pieces, and the suite never ran because the job hit
#: its timeout. `true` left PERMITTED_COMMAND for the same reason. Neither appears in the
#: backend job today, so removing both costs nothing.
STATUS_CONSUMING = ("if", "elif")

#: A `test` expression. Permitted ONLY when status-consumed, which is the correction to
#: round 6's rationale: the old comment said brackets "RUN nothing themselves, which is why
#: they are safe". They run the `test` builtin and return a status, and round 7 blocked the
#: suite with a false bracket test in front of it. `SHELL_FACTS` executes the pair:
#: `[ ! -e backend/pyproject.toml ]` exits 1 under `-e` and the step ends. (Earlier drafts
#: illustrated it with `backend/app/TODO`, which proves nothing — that path has never
#: existed, so the test SUCCEEDS — and then with `/etc/hostname`, which macOS lacks.)
BRACKET_TEST = re.compile(r"\[\s.*\s\]|test\s+[-\w].*")


#: Shell that must not appear in a gate step at all. `&` covers backgrounding (`cmd & wait`
#: reports the status of `wait`, not of `cmd`) and, deliberately, `&&` along with it — a
#: chained command is not the single command being gated, even though its failure does
#: still fail the build. `set` covers every `set +…` spelling without the guard having to
#: know which letters disable `errexit`.
FORBIDDEN_IN_A_GATE = re.compile(
    r"&|\bset\s|\bwait\b|\btrap\s|\beval\s"
    r"|\bif\s|\bthen\b|\belse\b|\bfi\b|\bfor\s|\bdo\b|\bdone\b|\bwhile\s|\buntil\s"
)

#: The full suite, identified by the marker expression only IT carries. A bare `pytest` would
#: also match the SAC-9 coverage gate that runs later and a `pytest --version` decoy placed
#: earlier — review used exactly that decoy to defeat version 2.
FULL_SUITE = re.compile(r"pytest\b.*not slow")

#: …and these make a `pytest -m "not slow"` invocation NOT the suite. Round 1 was defeated by a
#: `pytest --version` decoy; the round-2 fix for that removed the "exactly one suite step"
#: assertion, which let a `--collect-only` decoy back in. Both are excluded by what they DO.
#:
#: `-k` and `--deselect` are here because they subset the suite while leaving the marker
#: expression in place, and read as the suite to anything matching on `not slow` alone. The
#: route is a PASSING SUBSET, not an emptied suite. Measured as a contrast rather than a
#: count, because the count includes this file's own tests: `pytest -m "not slow"
#: -k test_nothing` runs a handful, deselects the rest and exits 0, while a `-k` matching
#: nothing at all exits 5 and FAILS the step — so the harmless spelling is the loud one.
#:
#: `(?<![\w-])-k\b` rather than `-k\b` so it cannot fire on a `k` inside a longer flag;
#: `--co\b` likewise does not match the real command's `--cov=app`, which was checked
#: rather than assumed.
#:
#: `-x` is deliberately NOT here. It stops at the first failure, which still FAILS the step, so
#: it is not a way to make the suite pass without running.
NOT_REALLY_THE_SUITE = re.compile(
    r"--collect-only|--version|--co\b|--help|--ignore|--deselect|(?<![\w-])-k\b"
)

#: Shell keywords stripped from the FRONT of a split command before it is judged. Round 4
#: asked for legitimate setup control flow to stop being rejected; round 5 found the fix —
#: `(if|then|...)\b.*` — had turned every keyword into a licence for whatever followed it, so
#: `if ! mypy app; then exit 1; fi` passed. Stripping the keyword and judging the REMAINDER is
#: what makes `then pip install -r …` permitted and `then mypy app` not.
#:
#: Round 6: the round-5 rewrite dropped the `\b`, so the alternation ate word prefixes —
#: `docker build .` became `cker build .` and `doecho hello` became `echo hello`, which
#: `PERMITTED_COMMAND` then licensed. The `\b` cannot simply be appended, because `!` is not a
#: word character and `\b` after it can never match (the same defect this round found in the
#: old `CANNOT_FAIL`), so the keywords carry it and `!` sits outside the group.
CONTROL_PREFIX = re.compile(r"^(?:(?:if|then|else|elif|fi|do|done|while|until)\b|!)\s*")

#: Constructs that make a command's exit status meaningless. A gate that cannot fail is not a
#: gate, and it can be neutered in shell without touching `continue-on-error`, which is the key
#: this file already watched.
#:
#: This started as `\|\|\s*(true|:|exit\s+0)\b` — an enumeration of swallowers — and round 6
#: showed the enumeration losing twice over. `\b` after `:` can never match, so the `:` branch
#: was dead code the whole time; and `|| /bin/true` and `|| echo ok` swallow a failure just as
#: well without appearing in the list. Extending the list is the move that has already failed.
#:
#: So the rule replaces the list: **no `||` at all** in the `backend` job's `run:` steps. That
#: was checked before it was imposed — EVERY `run:` block in that job contains zero `||`
#: today, so this costs nothing and no legitimate command has to be exempted. The step and
#: block counts are deliberately not quoted: adding a gate after the suite changes both, and
#: that is exactly what this file's one-sentence rule tells you to do. Other
#: jobs DO use `||` legitimately (`compose` twice, `ops-scripts` once) and are out of scope
#: here, which is why the rule is job-scoped rather than file-scoped.
SWALLOWS_FAILURE = re.compile(r"\|\|")

#: The other two ways a `run:` block discards a failure, neither of which involves `||`.
#: `set +e` turns off the `-e` that GitHub's default `bash --noprofile --norc -eo pipefail {0}`
#: supplies, so a failing line no longer ends the step. A bare `exit 0` is watched for a
#: NARROWER reason, and an earlier draft of this comment got it wrong in the direction that
#: matters: under `-e` it does NOT end the step successfully whatever ran before — measured,
#: `false; exit 0` exits 1, because the failure ends the step before `exit 0` is reached.
#: What it does do is end the step successfully after a command whose failure `-e` does not
#: catch, which is why both are watched. Round 6 named both. Zero backend steps use either
#: today.
DISABLES_ERREXIT = re.compile(r"set\s+-?\+[a-z]*e|set\s+\+o\s+errexit\b")
FORCES_SUCCESS = re.compile(r"\bexit\s+0\b")

#: `shell:` values that keep the `-e` the rule above depends on. The keyword forms `bash` and
#: `sh` do; a custom command string does not have to — `shell: bash {0}` runs without `-e`, so
#: only the LAST line's status becomes the step's status, and a two-line block of `pytest …`
#: then `echo done` exits 0 with the suite red. Round 6 asked for `shell:` to be read; this is
#: why it matters. No backend step sets `shell:` today, and neither the job nor the workflow
#: sets `defaults.run`.
SAFE_SHELLS = ("bash", "sh")

#: Command substitution can run anything, so it is refused outright rather than parsed.
SUBSTITUTION = re.compile(r"\$\(|`")

#: Individual COMMANDS a step may run before the suite: fetch, provide a runtime, install,
#: change directory. Matched with `fullmatch` against each command separately, after splitting
#: on `&&`, `||`, `;`, `|` and newlines — because `re.match` against the whole block is what
#: let `pip install … && mypy app` through.
PERMITTED_COMMAND = re.compile(
    r"""(
          (sudo\s+)?apt-get\s+.*
        | (python3?\s+-m\s+)?pip\s+install\s+.*
        | npm\s+(ci|install)(\s+.*)?
        # `cd` — and the assertion checks the target EXISTS. Round 8 stopped the suite
        # with `cd vendor/wheels && pip install …`. The mechanism is narrower than three
        # drafts of this comment claimed, and `SHELL_FACTS` now executes both halves: a BARE
        # `cd` to a missing directory exits 1 and ends the step, but `-e` exempts the LEFT
        # operand of `&&`, so `cd bad && pip install …; pytest -q` exits 0 having run the
        # suite. What stopped round 8's suite is the chain being the step's ONLY command.
        # This check fires either way, because `_commands` splits the chain and judges
        # `cd vendor/wheels` on its own.
        | cd\s+[\w./-]+
        # `echo` with NO redirection. Round 6: bare `echo\s+.*` licensed
        # `echo "PYTEST_ADDOPTS=--collect-only" >> "$GITHUB_ENV"`, which sets the suite's
        # environment from a step whose own `env:` key is empty — so
        # `_neutered_by_env` reads a clean step and the suite still collects nothing.
        # Refusing the redirection is the narrower of the two fixes review offered and
        # the one that does not require this file to model `$GITHUB_ENV` semantics.
        # `[^<>]` and not `.*`; no backend step echoes anything today, so this is free.
        | echo\s+[^<>]*
        # Shell control flow in a SETUP step is ordinary — `if [ -f requirements.txt ]; then
        # pip install -r …; fi`. Review found the previous version rejecting it, because
        # splitting on `;` turns the keywords into their own "commands". Crying wolf is how
        # guards get deleted, so the keywords are named rather than the splitting relaxed.
        # A loop HEADER, which evaluates its word list and runs nothing itself. The command
        # a loop body runs is judged separately, because `_commands` splits the block and
        # every piece stands on its own.
        #
        # A bracket test used to be permitted here too, on the stated grounds that `[ … ]`
        # "RUNs nothing itself". That is false — it is the `test` builtin and it returns a
        # status — and round 7 stopped the suite with `[ ! -e /etc/hostname ]` in front of
        # it. Brackets are handled by BRACKET_TEST + STATUS_CONSUMING now, which is reached
        # BEFORE this pattern, so the branch here was both dead and carrying a rationale
        # BRACKET_TEST's own comment disproves. Round 11 caught the dead branch; round 13
        # caught this sentence still naming a path that has never existed.
        | for\s+\w+\s+in\s+[\w\s./*"'$-]+
    )""",
    re.VERBOSE,
)

#: Actions a step may `uses:` before the suite. An allowlist, not "anything with a `uses:` key":
#: version 2 skipped every such step unconditionally, so `uses: astral-sh/ruff-action@v3` sat in
#: front of the suite and nothing failed.
PERMITTED_ACTION = (
    "actions/checkout",
    "actions/setup-python",
    "actions/setup-node",
    "actions/cache",
)

#: The gates that must exist behind the suite. Named because reordering must not become deleting.
#: Whole commands now, not fragments. Round 8 narrowed the typecheck to a single file with
#: `mypy app/__init__.py`, which CONTAINS the old fragment `mypy app` — 69 source files
#: checked became 1 — and narrowed both ruff gates the same way. Exact matching is what makes
#: that fail, and it means these strings must be the commands as the shell sees them, paths
#: included.
REQUIRED_GATES_AFTER = ("mypy app", "ruff format --check backend", "ruff check backend")


def _workflow() -> dict:
    """The whole workflow, with `on:` normalised back from the boolean PyYAML makes of it.

    YAML 1.1 reads a bare `on` as true, so `workflow["on"]` is a `KeyError` and
    `workflow[True]` is the trigger mapping. Round 7's fifth blocker lived in that
    surprise: nothing read the top level, so a workflow-level `env:` — the same key name
    as the job's, one level up, in a file this test already parses — set the suite's
    environment invisibly.
    """
    raw = yaml.safe_load(WORKFLOW.read_text())
    return {("on" if key is True else str(key)): value for key, value in raw.items()}


def _backend_job() -> dict:
    return _workflow()["jobs"]["backend"]


def _backend_steps() -> list[dict]:
    return [step for step in _backend_job()["steps"] if isinstance(step, dict)]


def _neutered_by_env(step: dict, job_env: dict | None = None) -> bool:
    """Whether a step's environment turns its `pytest` into a no-op.

    Round 5's route: leave the suite's command untouched and add
    `env: {PYTEST_ADDOPTS: "--collect-only"}`. Zero tests execute, the step exits 0, the job
    goes green, every gate behind it runs, and nothing about the `run:` line looks wrong.
    `NOT_REALLY_THE_SUITE` had been applied to `run` only — this file read five step keys and
    ignored the rest, which is the root cause the round-5 reviewer named.
    """
    env = {**(job_env or {}), **(step.get("env") or {})}
    return any(NOT_REALLY_THE_SUITE.search(str(value)) for value in env.values())


def _run_without_comments(step: dict) -> str:
    """A step's `run:` with comment lines removed.

    Round 5 replaced the suite's whole `run:` with `# pytest -q -m "not slow" …` plus an
    `echo`, and `FULL_SUITE` matched the COMMENT — so the suite was "present" to this file,
    absent to the build, and every gate behind it still ran. Exactly the harm `if: false` on
    the suite produced, by a different route.
    """
    lines = [ln for ln in str(step.get("run", "")).splitlines() if not ln.strip().startswith("#")]
    return "\n".join(lines)


def _shell_text(step: dict) -> str:
    r"""A step's `run:` as the SHELL will see it, not as the YAML file spells it.

    Three round-8 defeats lived in the gap between those two:

    * `--collect"-only"` — bash concatenates adjacent quoted tokens into
      `--collect-only`, so the suite collects and runs nothing and exits 0, while a regex
      looking for the literal `--collect-only` in the YAML scalar sees nothing. Measured:
      `printf "%s" --collect"-only"` prints `--collect-only`.
    * a folded block scalar (`run: >`) — YAML joins its lines with SPACES, so splitting on
      newlines yields one "command" and `mypy app pytest -q …` reads as a single suite
      invocation. `ci.yml` already uses `>` for the coverage gate, so this is not exotic.
    * a trailing `\` line continuation — the shell joins the lines, the newline split did
      not, and the guard rejected a legitimately re-wrapped suite command.

    So: drop comments, join continuations, then remove quote characters. Removing quotes is
    safe for what this file asks — `-m "not slow"` becomes `-m not slow`, which `FULL_SUITE`
    still matches — and it is what makes concatenation visible.
    """
    text = _run_without_comments(step)
    text = re.sub(r"\\\n\s*", " ", text)  # shell line continuation
    return text.replace('"', "").replace("'", "")


def _run_joined(step: dict) -> str:
    """Comments dropped and `\\` continuations joined, but quoting LEFT INTACT.

    `_shell_text` also strips quote characters, which is right for substring matching and
    wrong for `shlex.split`: dequoting turns `-m "not slow"` into two bare tokens that read
    as stray paths. Round 9's fix for the suite's flags used `_run_without_comments`, which
    kept the quotes but not the joining, so a legitimately re-wrapped suite command was
    rejected. This is the view the token walk needs — both, and neither more.
    """
    return re.sub(r"\\\n\s*", " ", _run_without_comments(step))


def _collapsed(step: dict) -> str:
    """`_shell_text` with every run of whitespace squeezed to one space."""
    return " ".join(_shell_text(step).split())


def _commands_with_guards(step: dict) -> list[tuple[str, str | None]]:
    """Each command, paired with the shell keyword that was stripped off the front of it.

    `_commands` throws that keyword away, and round 7 showed why it matters: `[ -f x ]`
    guarded by `if` cannot end the step, while the identical text standing alone exits 1
    and does. One list cannot answer both questions, so this one keeps the guard and
    `_commands` stays a thin wrapper for the callers that do not need it.
    """
    out: list[tuple[str, frozenset[str]]] = []
    for part in re.split(r"&&|\|\||;|\||\n", _shell_text(step)):
        cleaned = part.strip().strip("()").strip()
        # EVERY keyword stripped, not the last one. Round 8: `guard = … or guard` inside
        # this loop meant `if ! [ -f x ]` recorded `!` — the second match overwrote the
        # first — and the guard was then judged un-consumed, so a shape PERMITTED_COMMAND's
        # own comment names as legitimate was rejected. The status IS consumed by `if`.
        seen: set[str] = set()
        while True:
            match = CONTROL_PREFIX.match(cleaned)
            if match is None:
                break
            word = match.group(0).strip()
            if word:
                seen.add(word)
            stripped = CONTROL_PREFIX.sub("", cleaned, count=1).strip()
            if stripped == cleaned:
                break
            cleaned = stripped
        if cleaned:
            out.append((cleaned, frozenset(seen)))
    return out


def _commands(step: dict) -> list[str]:
    """Every individual command in a step's `run:`, however it was chained or wrapped.

    Split on every chaining operator AND newlines, unwrapped from subshell parens, then
    stripped of leading shell keywords so the command a construct guards is judged on its own.
    """
    parts = re.split(r"&&|\|\||;|\||\n", _shell_text(step))
    out = []
    for part in parts:
        cleaned = part.strip().strip("()").strip()
        while True:
            stripped = CONTROL_PREFIX.sub("", cleaned, count=1).strip()
            if stripped == cleaned:
                break
            cleaned = stripped
        if cleaned:
            out.append(cleaned)
    return out


def _suite_indices(steps: list[dict]) -> list[int]:
    hits = [
        i
        for i, s in enumerate(steps)
        if FULL_SUITE.search(_shell_text(s))
        and not NOT_REALLY_THE_SUITE.search(_shell_text(s))
        and not _neutered_by_env(s)
    ]
    assert hits, (
        "no step in the backend job runs the whole suite. This test identifies it by the "
        '`-m "not slow"` marker expression; if the suite is now invoked differently, teach '
        "FULL_SUITE the new shape rather than loosening it to a bare `pytest`, which a "
        "`pytest --version` step would also match."
    )
    return hits


def _label(step: dict) -> str:
    return str(step.get("name") or step.get("uses") or step.get("run", ""))[:80]


class TestNothingStandsBetweenTheJobAndItsSuite:
    """The ordering IS the fix. Restating it in a comment is what failed twice."""

    def test_every_command_before_the_suite_only_sets_up(self) -> None:
        """Before the FIRST suite step, and between any two of them.

        Review split the suite into two `-m "not slow"` steps and put `bandit -r app` between
        them: one bound was `indices[0]` and the other `indices[-1] + 1`, so the interstice
        belonged to neither test and half the suite sat behind a gate.
        """
        steps = _backend_steps()
        indices = _suite_indices(steps)
        # `indices[-1] + 1`, and no `position in indices` skip: round 7's first blocker was
        # `mypy app` on the line ABOVE `pytest` inside the suite step, which both of those
        # exclusions waved through. A suite step's own commands are judged; only the suite
        # invocation itself, and whatever follows it in that step, are exempt.
        for position, step in enumerate(steps[: indices[-1] + 1]):
            if "uses" in step:
                continue  # judged by test_every_action_before_the_suite_is_an_allowlisted_one
            pairs = _commands_with_guards(step)
            if position in indices:
                suite_at = next(
                    (i for i, (command, _) in enumerate(pairs) if FULL_SUITE.search(command)),
                    len(pairs),
                )
                pairs = pairs[:suite_at]
            for command, guard in pairs:
                if BRACKET_TEST.fullmatch(command):
                    assert set(guard) & set(STATUS_CONSUMING), (
                        f"step {_label(step)!r} runs the test expression\n    {command[:200]}\n"
                        f"before the suite, guarded by {sorted(guard)!r}. `[ … ]` is the `test` "
                        f"builtin: it returns a status, and GitHub runs `run:` under `-e`, so a "
                        f"false one ends the step and the suite behind it never runs. "
                        f"`SHELL_FACTS` executes this: `[ ! -e backend/pyproject.toml ]` alone "
                        f"exits 1. Only {STATUS_CONSUMING} "
                        f"consume the status — `do` does not. The previous version of this file "
                        f"permitted any bracket test on the stated grounds that they 'RUN "
                        f"nothing themselves, which is why they are safe', and review blocked "
                        f"the suite with one."
                    )
                    continue
                if command.startswith("cd "):
                    target = command[3:].strip()
                    where = step.get("working-directory")
                    candidates = [REPO / target]
                    if where:
                        candidates.append(REPO / str(where) / target)
                    assert any(c.is_dir() for c in candidates), (
                        f"step {_label(step)!r} runs `{command}` before the suite, and none "
                        f"of {[str(c) for c in candidates]} is a directory in this "
                        f"repository. `SHELL_FACTS` executes this: a BARE `cd` to a missing "
                        f"directory exits 1 and ends the step. Inside a `cd bad && …` chain "
                        f"`-e` exempts the left operand, so what stops the suite there is the "
                        f"chain being the step's only command. Round 8 used "
                        f"`cd vendor/wheels && pip install …`, built entirely from allowlisted "
                        f"pieces."
                    )
                    continue
                assert PERMITTED_COMMAND.fullmatch(command), (
                    f"step {_label(step)!r} runs this before the suite:\n"
                    f"    {command[:200]}\n"
                    f"A failing step ends the job, so anything here can stop `pytest` from "
                    f"running at all — the SAC-133 defect, which was itself SAC-131's one step "
                    f"earlier. Move it after the tests. Each command is checked separately, "
                    f"because chaining a checker onto an install with `&&`, or putting it on the "
                    f"next line of a `run:` block, is how the previous version of this rule was "
                    f"defeated. If it genuinely must run first, add it to PERMITTED_COMMAND with "
                    f"the reason. This includes commands inside the suite step itself, above "
                    f"the `pytest` line — which is where review put `mypy app` to reintroduce "
                    f"SAC-133 with all 17 tests of the day green."
                )

    def test_every_action_before_the_suite_is_an_allowlisted_one(self) -> None:
        """`uses:` is not a synonym for setup — a linter ships as an action too."""
        steps = _backend_steps()
        indices = _suite_indices(steps)
        for position, step in enumerate(steps[: indices[-1]]):
            if position in indices:
                continue
            uses = step.get("uses")
            if uses is None:
                continue
            assert any(str(uses).startswith(f"{a}@") or str(uses) == a for a in PERMITTED_ACTION), (
                f"step {_label(step)!r} uses the action {uses!r} before the suite. The previous "
                f"version of this rule skipped every step with a `uses:` key, so "
                f"`astral-sh/ruff-action@v3` could sit in front of the suite untouched. If this "
                f"action only sets up, add its prefix to PERMITTED_ACTION."
            )

    def test_the_suite_is_a_hard_gate(self) -> None:
        steps = _backend_steps()
        for index in _suite_indices(steps):
            assert not steps[index].get("continue-on-error"), (
                "the suite is `continue-on-error`. Putting it first and then making it advisory "
                "is worse than leaving it last: the job goes green with failing tests."
            )

    def test_the_suite_is_not_switched_off_by_a_condition(self) -> None:
        """The hole review fell straight through, and the worst of the nine.

        `if: false` on the suite — or anything plausible like
        `if: github.event_name == 'push'` — leaves every static gate behind it running and the
        job green having executed NO tests. That is SAC-131's harm with a tick beside it. The
        test before this one checked `continue-on-error` on the suite and the one after it the
        whole job; a third, further down, checks `if:` on the steps AFTER the suite. The
        suite's own `if:` belonged to none of them.
        """
        steps = _backend_steps()
        for index in _suite_indices(steps):
            assert "if" not in steps[index], (
                f"the suite step carries `if: {steps[index].get('if')!r}`. A conditional suite "
                f"reads as present and can execute nothing, while the gates behind it still run "
                f"and the job still goes green. If some run genuinely must skip the tests, it "
                f"must also skip the gates, and that decision belongs here explicitly."
            )

    def test_the_whole_job_is_a_hard_gate(self) -> None:
        """One level up, and strictly worse than demoting the suite alone."""
        job = _backend_job()
        assert not job.get("continue-on-error"), (
            "the `backend` job itself is `continue-on-error`, which makes every gate in it "
            "advisory at once — the suite, the typecheck, the format check and the coverage "
            "gate. Nothing below this line can matter if this is set."
        )
        assert "if" not in job, (
            f"the `backend` job carries `if: {job.get('if')!r}`. A skipped job satisfies a "
            f"required check, so this switches off every gate in one line — and the previous "
            f"version of this test claimed to cover 'one level up' while checking only "
            f"`continue-on-error`."
        )
        assert not job.get("needs"), (
            f"the `backend` job now `needs: {job.get('needs')!r}`. That makes this job's gates "
            f"conditional on another job succeeding, so a failure elsewhere skips them all "
            f"rather than failing them. The previous docstring disclaimed cross-job gating as "
            f"'out of reach of a YAML-and-TOML reader'; `needs:` is a key in this same file, so "
            f"the disclaimer excused a check that costs one line."
        )

    def test_the_static_gates_after_it_are_hard_gates_too(self) -> None:
        steps = _backend_steps()
        for step in steps[_suite_indices(steps)[-1] + 1 :]:
            assert not step.get("continue-on-error"), (
                f"step {_label(step)!r} is `continue-on-error`. Ordering was the fix for "
                f"SAC-133, not softening: type errors and unformatted code should still fail "
                f"the build."
            )

    def test_no_gate_is_switched_off_by_a_condition(self) -> None:
        """`if: false` leaves a gate present to a grep and absent to the build."""
        steps = _backend_steps()
        for step in steps[_suite_indices(steps)[-1] + 1 :]:
            run = str(step.get("run", ""))
            if not any(gate in run for gate in REQUIRED_GATES_AFTER):
                continue
            assert "if" not in step, (
                f"step {_label(step)!r} is one of the gates this ticket exists to keep, and it "
                f"carries `if: {step.get('if')!r}`. A conditional gate reads as present and "
                f"behaves as absent. If the condition is genuinely wanted, say why here and "
                f"exempt this step deliberately."
            )

    def test_nothing_in_this_job_is_allowed_to_swallow_a_failure(self) -> None:
        """`|| true` is `continue-on-error` written in shell, and it was unwatched.

        Round 5 appended it to the suite (which then runs and cannot fail the build) and to
        `mypy app` (where `test_the_gates_the_ticket_named_are_actually_present` still found
        the substring and called the gate present). A gate that cannot fail is not a gate,
        and this file was checking the YAML key while ignoring the shell.

        Round 6 then broke the FIX two ways. The pattern enumerated swallowers, so
        `|| /bin/true` and `|| echo ok` walked past it — and its `:` branch could never fire
        at all, because `\b` after a non-word character matches nothing. Enumeration was the
        error, so this now refuses `||` outright; see SWALLOWS_FAILURE for the check that no
        legitimate use exists in this job. It also reads the run through
        `_run_without_comments`, because a `# || true` in a comment must not make the test
        argue about a line the shell never sees.
        """
        for step in _backend_steps():
            run = _run_without_comments(step)
            assert not SWALLOWS_FAILURE.search(run), (
                f"step {_label(step)!r} chains a command with `||`:\n    {run.strip()[:200]}\n"
                f"In this job that is how a gate stops being able to fail — `|| true`, `|| :`, "
                f"`|| /bin/true`, `|| echo ok` and `|| exit 0` all do it, which is why the rule "
                f"is `||` itself rather than a list of the ones anyone thought of. No step in "
                f"this job needs one today. If a command is genuinely allowed to fail, say so "
                f"with `continue-on-error` where a reader will see it, and expect the tests "
                f"above to argue with you."
            )
            assert not DISABLES_ERREXIT.search(run), (
                f"step {_label(step)!r} runs `set +e` (or `set +o errexit`):\n"
                f"    {run.strip()[:200]}\nGitHub runs `run:` under `bash -eo pipefail`, so "
                f"turning `-e` off means a failing line no longer ends the step and only the "
                f"last line's status is reported. That is `|| true` applied to a whole block."
            )
            assert not FORCES_SUCCESS.search(run), (
                f"step {_label(step)!r} contains a bare `exit 0`:\n    {run.strip()[:200]}\n"
                f"Nothing in this job needs one, and its presence means somebody is reasoning "
                f"about the step's exit status by hand. The `compose` and `ops-scripts` jobs "
                f"use `exit 1` to FAIL, which is the opposite.\n"
                f"The previous version of this message claimed a trailing `exit 0` 'ends the "
                f"step successfully whatever ran before it'. That is false under GitHub's "
                f"`-e` shell — measured, `false; exit 0` exits 1, because the failure already "
                f"ended the step. Kept as a smell, described accurately."
            )

    def test_every_run_step_uses_a_shell_that_stops_on_the_first_failure(self) -> None:
        """The `-e` every other test in this class quietly assumes.

        `shell: bash {0}` — a command string rather than the `bash` keyword — runs the block
        without `-e`. A failing line then does not end the step, and the step's status is the
        status of its LAST line, so `pytest …` followed by `echo done` exits 0 with the suite
        red. Round 6 asked for `shell:` to be read; this is the reason it is worth reading.
        `defaults.run` does the same thing for every step at once, at job or workflow level.
        """
        workflow = yaml.safe_load(WORKFLOW.read_text())
        for scope, holder in (("workflow", workflow), ("backend job", _backend_job())):
            shell = ((holder.get("defaults") or {}).get("run") or {}).get("shell")
            assert shell is None or shell in SAFE_SHELLS, (
                f"{scope} sets `defaults.run.shell: {shell!r}`, which applies to every `run:` "
                f"step in scope. Only the {SAFE_SHELLS} keywords are known to keep the `-e` "
                f"that makes a failing line end its step; a custom command string need not."
            )
        for step in _backend_steps():
            if "run" not in step:
                continue
            shell = step.get("shell")
            assert shell is None or shell in SAFE_SHELLS, (
                f"step {_label(step)!r} sets `shell: {shell!r}`. Only the {SAFE_SHELLS} "
                f"keywords are known to keep `-e`; `bash {{0}}` and friends drop it, and then "
                f"a multi-line block reports only its last line's status. If this shell is "
                f"genuinely wanted, add it to SAFE_SHELLS with the flags it runs under."
            )

    def test_nothing_before_the_suite_writes_to_the_step_environment(self) -> None:
        """`$GITHUB_ENV` sets the environment of LATER steps, including the suite's.

        `_neutered_by_env` reads the YAML `env:` keys, which is where round 5 hid
        `PYTEST_ADDOPTS: --collect-only`. Writing the same variable to `$GITHUB_ENV` from an
        earlier step reaches the suite with every `env:` key in the file still empty, so that
        check would read a clean step and pass. Round 6 named this. `PERMITTED_COMMAND` now
        refuses redirection in `echo` too, which stops the usual spelling; this test states
        the reason so the regex is not the only place it is recorded.
        """
        steps = _backend_steps()
        indices = _suite_indices(steps)
        for step in steps[: indices[-1] + 1]:
            run = _run_without_comments(step)
            for magic in ("GITHUB_ENV", "GITHUB_PATH"):
                assert magic not in run, (
                    f"step {_label(step)!r} writes to ${magic} before the suite:\n"
                    f"    {run.strip()[:200]}\nThat sets the environment every later step "
                    f"runs under, so it can neuter the suite ("
                    f"`PYTEST_ADDOPTS=--collect-only`) or put a wrapper on $PATH, while every "
                    f"`env:` key in this workflow stays empty and looks clean."
                )

    def test_the_suite_runs_from_the_backend_root(self) -> None:
        """`working-directory` decides WHICH tests `pytest` can even see.

        The command carries no path, so the directory is the argument. **Two earlier drafts
        of this docstring were wrong about what that does, in opposite directions.** The
        first said `backend/tests/fixtures` "runs a subset, exits 0" and dismissed a
        directory that does not exist as demonstrating nothing; round 24 measured both
        failing the step identically. Its replacement then invented a mechanism: that pytest
        collects the intersection of `testpaths` and the invocation directory's subtree. It
        does not. `Config._decide_args` consults `testpaths` **only** when
        `invocation_dir == rootpath`; from anywhere else `testpaths` is ignored entirely and
        the invocation directory's own subtree becomes the argument. Round 25 separated the
        two models decisively: a test file placed OUTSIDE `testpaths` and collected from its
        own directory gives `1 passed` and **exit 0** — precisely the silent subset the
        intersection rule says is impossible.

        So the all-or-nothing behaviour measured below is a fact about THIS TREE, not a rule
        of pytest: every test file in this repository lives under `backend/tests`, so no
        other directory holds one. From `backend/tests/fixtures` (which exists and holds no
        test file), `backend/app` and `backend/alembic`, the CI command prints `no tests ran`
        and exits **5** (`NO_TESTS_COLLECTED`) — loud, not silent. Add one test file under
        `backend/app` and `working-directory: backend/app` starts running a subset at exit 0.

        Which is why the reason for pinning it is neither of the ones written here before.
        It is NOT that other values break the suite: `backend/tests` collects the same suite
        `backend` does and prints the same coverage TOTAL. Measured rather than reasoned, and
        the measurement also settles why: there is no `backend/tests/app` directory, and
        coverage still reported the same statement count from there, so `--cov=app` is naming
        a module and not a path relative to the working directory.
        It is that `backend` is the only value whose meaning is obvious to a reader, that
        every other directory today collects nothing, and that both of those are one file
        away from changing. One line to close, in a key this file already reads.
        """
        steps = _backend_steps()
        for index in _suite_indices(steps):
            assert steps[index].get("working-directory") == "backend", (
                f"the suite runs with `working-directory: "
                f"{steps[index].get('working-directory')!r}`, not 'backend'. `pytest` is "
                f"invoked with no path, so this directory is what gets collected. Measured, "
                f"every other directory in this tree either exits 5 with `no tests ran` or "
                f"collects the whole suite anyway — but that holds only because every test "
                f"file lives under `backend/tests`, and `pyproject.toml`'s `testpaths` is "
                f"ignored from anywhere but the rootdir. If the backend has genuinely moved, "
                f"change the expected path here deliberately."
            )

    def test_no_command_before_the_suite_uses_substitution(self) -> None:
        """`$(...)` and backticks can run anything, so they are refused rather than parsed.

        `indices[-1] + 1` and no `position in indices` skip: round 8 found the suite step
        still excluded from this check and from the `$GITHUB_ENV` one — the same double
        exclusion round 7's first blocker was about, fixed in the before-suite loop and left
        standing in these two. `$(echo --collect-'only')` in the suite's own `run:` reaches
        the same harm as the quoted flag.
        """
        steps = _backend_steps()
        indices = _suite_indices(steps)
        for step in steps[: indices[-1] + 1]:
            run = _run_without_comments(step)
            assert not SUBSTITUTION.search(run), (
                f"step {_label(step)!r} uses command substitution before the suite:\n"
                f"    {run.strip()[:200]}\nAnything can hide in there, and this file reads "
                f"YAML rather than executing shell, so it is refused instead of guessed at."
            )

    def test_the_suites_environment_does_not_turn_it_into_a_no_op(self) -> None:
        """A `run:` that reads correctly and an `env:` that empties it."""
        job = _backend_job()
        steps = _backend_steps()
        for index in _suite_indices(steps):
            assert not _neutered_by_env(steps[index], job.get("env")), (
                f"the suite's environment neuters it: step env "
                f"{steps[index].get('env')!r}, job env {job.get('env')!r}. "
                f"`PYTEST_ADDOPTS=--collect-only` collects the suite and runs none of it, "
                f"exits 0, and leaves every gate behind it running against untested code."
            )

    def test_pytests_own_configuration_does_not_subset_the_suite(self) -> None:
        """`addopts` neuters every `pytest` in the repo at once, and `ci.yml` still reads right.

        `[tool.pytest.ini_options] addopts = "--ignore=tests/…"` silently drops files from the
        CI suite, the coverage gate and a developer's local run together. Nothing sets
        `addopts` today. Not a route review used; the file is already open below for the mypy
        pin, so it costs a dict lookup.

        **The limit here is structural rather than an oversight, and it is bigger than it
        first looks.** A check inside pytest cannot fire when the configuration stops pytest
        from collecting it. So the rule, and there is no list this time: *any* `addopts` that
        keeps this file from running defeats this test.

        Measured, because the first draft of this paragraph got it wrong: `--collect-only`
        exits 0, reporting every test collected and running none. `--ignore=tests/test_type_gate.py`
        exits 0 too — CI invokes `pytest` with no path, so `--ignore` excludes the file
        outright. (Against an explicit `pytest tests/test_type_gate.py` it does NOT, because
        an explicit path beats `--ignore`; that difference is what made an earlier measurement
        of mine read as a catch.) The one that does not get away is an `addopts` which stops
        the WHOLE suite — `-k test_nothing_at_all` exits 5, pytest's own NO_TESTS_COLLECTED,
        and CI fails on it.

        So this test catches the accident, not the adversary: someone adding
        `addopts = "--ignore=tests/test_slow_thing.py"` to speed up local runs and silently
        dropping it from CI as well, or a rival config file appearing. Both proved by mutation.
        Someone who excludes this file on purpose is not caught, and cannot be from here.
        """
        for rival in GATE_CONFIG_RIVALS:
            assert not (REPO / rival).exists(), (
                f"{rival} now exists and OUTRANKS `pyproject.toml` for that tool, so the "
                f"[tool.mypy] / [tool.ruff] assertions above are reading a file the gate "
                f"ignores. Measured: `backend/mypy.ini` with `ignore_errors = True` makes "
                f"`mypy app` report `Success: no issues found in 69 source files` over a real "
                f"type error and exit 0. Teach this test to read the new file rather than "
                f"deleting the assertion."
            )
        for rival in PYTEST_CONFIG_RIVALS:
            assert not (REPO / rival).exists(), (
                f"{rival} now exists. pytest reads it in preference to pyproject.toml, so the "
                f"`addopts` assertion below is checking a file pytest ignores. Teach this test "
                f"to read the new file rather than deleting the assertion."
            )
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
        ini = data.get("tool", {}).get("pytest", {}).get("ini_options", {})

        # No blanket key check. Round 9 found one rejecting `filterwarnings`, which cannot
        # change collection — one of eleven routine edits it failed, and a guard that fails
        # routine edits gets deleted rather than fixed. What is checked instead is the keys
        # that DO decide collection, one at a time: `testpaths` pinned to EXPECTED_TESTPATHS
        # immediately below, `addopts` judged by ALLOWED_SUITE_FLAGS further down, and the
        # remaining COLLECTION_DECIDING_INI_KEYS required absent in the loop after that.
        # Round 7's inversion exists because `addopts` was watched while its sibling
        # `testpaths` was not, and `testpaths` decides collection outright:
        # `testpaths = ["tests/test_geometry.py"]` was measured collecting 42 tests, this
        # file zero of them.
        assert ini.get("testpaths") == EXPECTED_TESTPATHS, (
            f"`testpaths = {ini.get('testpaths')!r}`, not {EXPECTED_TESTPATHS!r}. The suite "
            f"step invokes `pytest` with no path, so this is what gets collected: narrowing it "
            f"runs a subset and still exits 0. Between this and the working-directory "
            f"assertion, what 'the suite' means is pinned in both places it is decided."
        )
        # The gates live in the same file as the suite's configuration, and round 9 switched
        # two of them off from here while every test in this file stayed green.
        tools = data.get("tool", {})
        for (tool, key), expected in GATE_CONFIG_PINNED.items():
            actual = tools.get(tool, {}).get(key)
            assert actual == expected, (
                f"[tool.{tool}] {key} is {actual!r}, not {expected!r}. Narrowing what a gate "
                f"looks at is silent: `mypy app` still prints `Success: no issues found` and "
                f"exits 0 over the files it no longer reads. If the new value is right, change "
                f"it here deliberately and say what stopped being checked."
            )
        # …and every `[[tool.mypy.overrides]]` entry, because the override table is a second
        # grammar for the same switch. Round 11 found the docstring claiming both grammars
        # were handled while neither `disable_error_code` nor the table was read at all —
        # and silencing a noisy error code at top level is an ordinary edit, not a crafted
        # bypass, so it is the accident this file exists for. Measured before the fix:
        # `[tool.mypy] disable_error_code = ["return-value"]` made `mypy app` report
        # `Success: no issues found in 69 source files` over a real error and exit 0.
        for index, override in enumerate(tools.get("mypy", {}).get("overrides", []) or []):
            switched_off = sorted(set(GATE_DISABLING_ABSENT["mypy"]) & set(override))
            assert not switched_off, (
                f"[[tool.mypy.overrides]] entry {index} (module "
                f"{override.get('module')!r}) sets {switched_off!r}. That silences the "
                f"typecheck for those modules while `mypy app` still reports success over "
                f"the errors it no longer shows."
            )
        for tool, keys in GATE_DISABLING_ABSENT.items():
            present = sorted(set(keys) & set(tools.get(tool, {})))
            assert not present, (
                f"[tool.{tool}] now sets {present!r}. That switches off a gate this ticket "
                f"exists to keep, from a file `ci.yml` never mentions — "
                f"`[tool.mypy] ignore_errors = true` reports `Success: no issues found in 69 "
                f"source files` over a real type error and exits 0, and `[tool.ruff] exclude` "
                f"takes the format check from 172 files to 16. Reordering a gate behind the "
                f"tests is the fix; disabling it here is not."
            )

        # `addopts` gets the SAME allowlist the command line gets, because round 10 found
        # the command line migrated to an allowlist while this check was left on the denylist
        # that had just been proved incomplete. (The two sat three lines apart in round 10's
        # tree; no distance is quoted for this one, because that is a number about this file.)
        #
        # It fires for any flag that leaves tests running — measured, `addopts = "-x"` stops
        # at the first failure and exits 1, so this check runs and catches it. No tally is
        # quoted: that one is made up entirely of THIS file's tests, so it rises every time a
        # test is added here. It CANNOT fire for a flag that stops them running:
        # `addopts = "--setup-plan"` gives `no tests ran`, exit 0, because the configuration
        # disables the very run that would catch it. That is bound 2 in the docstring, not a
        # gap in this rule, and the distinction was measured rather than assumed.
        addopts = ini.get("addopts")
        if addopts:
            tokens = shlex.split(str(addopts))
            offending = [
                token
                for token in tokens
                if token.startswith("-") and token.split("=", 1)[0] not in ALLOWED_SUITE_FLAGS
            ]
            assert not offending, (
                f"pyproject.toml sets `addopts = {addopts!r}`, carrying {offending!r}. That "
                f"applies to EVERY `pytest` invocation in the repository, so `ci.yml` can read "
                f"perfectly and no test executes anywhere. Judged by the same allowlist as the "
                f"suite's own flags, because a denylist of flags has failed three times."
            )

        # Collection-deciding siblings. `testpaths` was pinned above; round 10 cut the suite
        # to 42 tests through `python_files`, which nothing read.
        for key in COLLECTION_DECIDING_INI_KEYS:
            if key == "addopts":
                continue
            assert key not in ini, (
                f"[tool.pytest.ini_options] now sets `{key}`. That decides what gets "
                f"collected for every `pytest` in the repository at once — measured, "
                f'round 10 measured `python_files = ["test_geometry.py"]` collecting 42 '
                f"tests out of the whole suite — while `ci.yml` still read correctly. Pin "
                f"it here deliberately."
            )

    def test_the_workflow_the_job_and_every_step_carry_only_known_keys(self) -> None:
        """The inversion, in one test. An unknown key fails instead of passing.

        This is the only test here that gets *stronger* against changes nobody anticipated,
        and it is why it exists. Every other check in this file names a route; this one
        names the keys that are allowed and refuses the rest, so `shell:` (round 6), `if:`
        on a step or the job (rounds 3 and 4), `continue-on-error:`, `needs:` (round 3) and
        `strategy:` all fail here without being listed anywhere.

        Three keys this docstring used to claim were refused are now PERMITTED, and the
        checks that actually close them live elsewhere: a step's `env:` (closed by
        `PYTEST_ENV_NAME`, which judges variable names rather than the key), `defaults:`
        (closed by the shell check, which judges the shell rather than the key), and a
        JOB-level `timeout-minutes:` (not closed at all, because it is ordinary
        maintenance — though a STEP-level one IS closed, right here, because it is not an
        allowlisted step key; measured both). Round 11 found this paragraph still crediting
        this test with all three.

        It will also fail on a legitimate addition, and that is the deliberate trade after
        seven rounds: the assertion message tells you to add the key and say why. Crying
        wolf gets a guard deleted, so the wolf must be worth answering — an unknown key in
        the job whose ordering is the entire subject of SAC-133 is.
        """
        workflow = _workflow()
        assert set(workflow) <= ALLOWED_WORKFLOW_KEYS, (
            f"the workflow has top-level key(s) "
            f"{sorted(set(workflow) - ALLOWED_WORKFLOW_KEYS)!r}. A workflow-level `env:` sets "
            f"the environment of every step in every job, including the suite's, and the "
            f"previous version of this file read only step and job env — so "
            f"`env: {{PYTEST_ADDOPTS: --collect-only}}` here was invisible to it. If the new "
            f"key is harmless, add it to ALLOWED_WORKFLOW_KEYS and say so."
        )
        job = _backend_job()
        assert set(job) <= ALLOWED_JOB_KEYS, (
            f"the `backend` job has key(s) {sorted(set(job) - ALLOWED_JOB_KEYS)!r}. Several "
            f"job keys switch every gate in the job off at once — `if:`, `needs:`, "
            f"`continue-on-error:` — and `defaults: {{run: {{shell: 'bash {{0}}'}}}}` drops the "
            f"`-e` that makes a failing line end its step. Add it here deliberately or move "
            f"it."
        )
        for step in _backend_steps():
            extra = set(step) - ALLOWED_STEP_KEYS
            assert not extra, (
                f"step {_label(step)!r} has key(s) {sorted(extra)!r}, which this file has "
                f"never been taught to read. Review has used three such keys to defeat it: "
                f"`env:` to make the suite collect nothing, `shell:` to run a block without "
                f"`-e` so only its last line's status counts, and `if:` to skip the suite "
                f"while every gate behind it still ran. Add the key to ALLOWED_STEP_KEYS "
                f"together with the check that makes it safe — not on its own."
            )

    def test_the_values_inside_the_allowlisted_keys_are_pinned_too(self) -> None:
        """Round 8: the round-7 inversion allowlisted the KEYS and left the VALUES unread.

        Four mutations used nothing but permitted keys and all 22 tests stayed green:
        `runs-on: self-hosted-gpu-box` (the job never gets a runner), `actions/checkout`
        with `with: {ref: main}` (CI tests `main`, not the pull request — every gate green
        against code nobody is reviewing), `setup-python` with `python-version: "3.99"`
        (setup fails, suite never runs), and `services.postgres.options` with
        `--health-cmd "false"` (the service never reports healthy and NO step in the job
        runs at all).

        An allowlist of keys is only as good as what it says about their contents.
        """
        job = _backend_job()
        assert job.get("runs-on") == EXPECTED_RUNS_ON, (
            f"`runs-on: {job.get('runs-on')!r}`, not {EXPECTED_RUNS_ON!r}. A label no runner "
            f"carries leaves the job queued forever, which is a suite that never runs."
        )
        services = job.get("services") or {}
        # The two the suite talks to must be present and pinned. ADDITIONAL services are not
        # this file's business: an unhealthy one fails the job loudly rather than letting it go
        # green, and round 9 found this rejecting a perfectly ordinary third service.
        missing = set(EXPECTED_SERVICE_IMAGES) - set(services)
        assert not missing, (
            f"the job no longer declares the service(s) {sorted(missing)!r}. The suite talks "
            f"to both postgres and redis; without them it cannot run."
        )
        for name, expected_image in EXPECTED_SERVICE_IMAGES.items():
            image = str(services[name].get("image") or "")
            assert re.split(r"[:@]", image, maxsplit=1)[0] == expected_image, (
                f"service {name!r} is `image: {image!r}`, which is not {expected_image!r}. "
                f"The tag is not pinned — bump it freely — but the suite talks to this "
                f"particular piece of software."
            )
        probe = str((services.get("postgres") or {}).get("options") or "")
        assert EXPECTED_HEALTH_PROBE in probe, (
            f"postgres's health probe no longer mentions {EXPECTED_HEALTH_PROBE!r}:\n"
            f"    {probe[:200]}\nA service that cannot report healthy blocks every step in "
            f"the job, so the suite does not run and neither does anything else — and the "
            f"job's failure names the container rather than the tests."
        )
        # Only steps BEFORE the suite. A `uses:` step after it — `actions/upload-artifact`,
        # say — cannot stop `pytest` running, and round 9 found this rejecting exactly that
        # while the file's own one-sentence rule says to put such things after the suite. A
        # guard that fails the thing its own rule tells you to do is a guard that gets deleted.
        steps = _backend_steps()
        for step in steps[: _suite_indices(steps)[-1] + 1]:
            uses = str(step.get("uses") or "")
            if not uses:
                continue
            action = uses.split("@")[0]
            allowed = ALLOWED_WITH.get(action)
            assert allowed is not None, (
                f"step {_label(step)!r} uses {uses!r}, which has no entry in ALLOWED_WITH. "
                f"Add one saying which `with:` keys it may carry."
            )
            given = set(step.get("with") or {})
            assert given <= allowed, (
                f"step {_label(step)!r} passes `with: {sorted(given - allowed)!r}` to "
                f"{action}, which is not in its allowlist. `actions/checkout` in particular "
                f"takes no `with:` here: `ref:` would make CI check out a different commit "
                f"from the one under review, and every gate would pass against code nobody "
                f"looked at."
            )
            for key, expected in ((k[1], v) for k, v in PINNED_WITH.items() if k[0] == action):
                actual = (step.get("with") or {}).get(key)
                assert str(actual) == expected, (
                    f"step {_label(step)!r} sets `{key}: {actual!r}` on {action}, not "
                    f"{expected!r}. A runtime that does not resolve fails setup, and the "
                    f"suite behind it never runs."
                )

    def test_the_suite_step_runs_the_suite_and_nothing_else(self) -> None:
        """Round 7's first blocker, stated as its own rule.

        `run: |` with `mypy app` above `pytest -q -m "not slow" …` is SAC-133 restored:
        measured under GitHub's `bash --noprofile --norc -eo pipefail`, a failing first
        line exits 127 and `pytest` produces no output at all. The guard passed it because
        the before-suite loop sliced `steps[: indices[-1]]` and then also skipped
        `position in indices`, so the suite step was excluded twice over.

        The loop above now judges those commands. This states the simpler invariant
        directly, because a rule worth one line should not be an emergent property of a
        slice.
        """
        steps = _backend_steps()
        for index in _suite_indices(steps):
            collapsed = _collapsed(steps[index])
            assert collapsed.startswith("pytest "), (
                f"the suite step {_label(steps[index])!r} does not START with `pytest`:\n"
                f"    {collapsed[:200]}\nRound 8 got `mypy app` in front of it through a "
                f"folded block scalar (`run: >`), which YAML joins with SPACES — so the "
                f"newline split saw one command, `len(commands) == 1` held, and "
                f"`FULL_SUITE.search` matched inside it. Measured, what then ran was "
                f"`mypy app pytest -q -m not slow …`, which mypy rejects with exit 2 and "
                f"`pytest` is never invoked. `ci.yml` already uses `>` for the coverage "
                f"gate, so this is an everyday spelling rather than an exotic one."
            )
            # B3: the suite step was exempt from FORBIDDEN_IN_A_GATE, which was applied only
            # to steps AFTER it. Round 9: `pytest … & wait` runs the suite, prints its
            # failures, and exits 0 — measured, `false & wait` exits 0 — so the job goes green
            # with a red suite, which is strictly worse than the `continue-on-error` that
            # `test_the_suite_is_a_hard_gate` exists to forbid. Rounds 7 and 8 each found this
            # same double-exclusion elsewhere and each declared it fixed; this is its third
            # home.
            found = FORBIDDEN_IN_A_GATE.search(_shell_text(steps[index]))
            assert not found, (
                f"the suite step {_label(steps[index])!r} uses shell ({found.group(0)!r}) "
                f"around `pytest`:\n    {_collapsed(steps[index])[:200]}\nBackgrounding "
                f"(`&`), `set`, `wait`, `trap`, `eval` and control flow can all stop the "
                f"suite's exit status being the step's. `&&` is matched by the `&` in that "
                f"list and is refused too, though for a different reason: a chained suite "
                f"still fails the build, but the step then runs something that is not the "
                f"suite. Keep the suite step to the suite."
            )
            # B1 + B2: the flags, parsed by a real shell parser and allowlisted.
            tokens = shlex.split(_run_joined(steps[index]))
            assert tokens and tokens[0] == "pytest", (
                f"the suite step runs {tokens[:1]!r}, not `pytest`."
            )
            position = 1
            while position < len(tokens):
                token = tokens[position]
                assert token.startswith("-"), (
                    f"the suite command carries the bare argument {token!r}:\n"
                    f"    {_collapsed(steps[index])[:200]}\npytest consults `testpaths` ONLY "
                    f"when no path is given on the command line, so a path here silently "
                    f"replaces the whole suite and `testpaths = ['tests']` pins the loser. "
                    f"Round 9 measured it collecting 42 tests instead of the whole "
                    f"suite, exit 0."
                )
                head = token.split("=", 1)[0]
                assert head in ALLOWED_SUITE_FLAGS, (
                    f"the suite command carries {token!r}, which is not one of "
                    f"{sorted(ALLOWED_SUITE_FLAGS)}.\n    "
                    f"{_collapsed(steps[index])[:200]}\nThis is an allowlist because a "
                    f"denylist of flags has failed three times: `--collect-only` (round 1), "
                    f"then the `env:` route (round 7), then `--setup-plan`, `--fixtures`, "
                    f"`--setup-only` and `--fixtures-per-test` typed straight into this line "
                    f"(round 9) — each runs zero tests and exits 0. If a new flag is "
                    f"genuinely wanted, add it here and say what it does to collection."
                )
                if head in SUITE_FLAGS_TAKING_A_VALUE:
                    value = tokens[position + 1] if position + 1 < len(tokens) else ""
                    if head == "-m":
                        assert value == EXPECTED_MARKER_EXPRESSION, (
                            f"the suite selects `-m {value!r}`, not "
                            f"{EXPECTED_MARKER_EXPRESSION!r}. The marker expression decides "
                            f"what RUNS: round 10 measured `not slow and not postgres` "
                            f"cutting its tree to 2,126 collected — the figure is that "
                            f"round's, not this tree's — and it "
                            f"exited 0. Narrowing it to speed a local run up and committing "
                            f"that is an ordinary accident, which is why it is pinned."
                        )
                    position += 2
                else:
                    position += 1
            commands = _commands(steps[index])
            assert len(commands) == 1 and FULL_SUITE.search(commands[0]), (
                f"the suite step {_label(steps[index])!r} runs {len(commands)} commands:\n"
                + "\n".join(f"    {c[:160]}" for c in commands)
                + "\nIt must run the suite and nothing else. Anything sharing that `run:` "
                "block above the `pytest` line can end the step before the suite is "
                "reached, which is the defect this whole ticket exists to fix. Put it in "
                "its own step after the tests."
            )
            assert steps[index].get("working-directory") == SUITE_WORKING_DIRECTORY, (
                f"the suite runs with `working-directory: "
                f"{steps[index].get('working-directory')!r}`, not "
                f"{SUITE_WORKING_DIRECTORY!r}."
            )

    def test_no_level_of_this_workflow_sets_an_unexpected_environment_variable(self) -> None:
        """Refuse the names pytest reads. See `PYTEST_ENV_NAME` for why it is a denylist.

        `_neutered_by_env` matched `NOT_REALLY_THE_SUITE` against env values, and round 7
        found five more pytest flags it did not list — `--setup-plan`, `--fixtures`,
        `--setup-only`, `--fixtures-per-test`, `--markers` — each of which runs zero tests
        and exits 0, exactly like the `--collect-only` it did list.

        Measured, all five, through this exact route (`PYTEST_ADDOPTS=<flag>` on the real
        suite command): every one exits 0 with no test executed — no `N passed` summary
        line at all, though the word `passed` does occur inside test NAMES, seven times
        under `--setup-plan`, which is why "no `passed` in the output" was the wrong way to
        say it — and
        **none of them prints `no tests ran`**, which is what an earlier draft of this
        docstring claimed for all five. `--setup-plan` and `--setup-only` end
        `5 skipped, 1 deselected`; `--fixtures` and `--fixtures-per-test` end
        `1 deselected`; `--markers` ends with the last line of the marker list. Exit 0 and
        nothing run is the load-bearing part; the sentence quoting one output for five
        different commands was not.

        A sixth would have been found next round, which is why no value is enumerated here
        and no name pytest reads is permitted in any spelling. Variables this job does need
        and pytest does not read are nobody's business here — round 9 removed the roster
        that refused them, and `PYTEST_ENV_NAME` carries that reasoning.
        """
        workflow = _workflow()
        job = _backend_job()
        levels = [("workflow", workflow.get("env")), ("backend job", job.get("env"))]
        levels += [(_label(s), s.get("env")) for s in _backend_steps()]
        for where, env in levels:
            # Judged by DANGER, not by an exact roster. Round 9 showed the roster rejecting a
            # perfectly ordinary `MINIO_URL` and a step-level `PIP_NO_CACHE_DIR` — eleven of
            # thirteen routine maintenance edits failed this file, and a guard that fails on
            # routine maintenance gets deleted rather than fixed. What actually bears on the
            # invariant is a variable pytest reads, so that is what is refused.
            dangerous = {name for name in (env or {}) if PYTEST_ENV_NAME.match(str(name))}
            dangerous -= ALLOWED_ENV_NAMES
            assert not dangerous, (
                f"{where} sets {sorted(dangerous)!r}. Variables pytest reads can empty the "
                f"suite while its `run:` line still reads correctly — `PYTEST_ADDOPTS` most "
                f"of all, and there are more flags that do it than anyone has listed. Other "
                f"environment variables are not this file's business; these are."
            )

    def test_every_command_after_the_suite_is_a_known_gate(self) -> None:
        """The other end of the allowlist: a gate must be a gate, not shell around one.

        Round 7 made `mypy app` unable to fail three ways that no denylist listed:
        `set +eo pipefail` (`DISABLES_ERREXIT` matched `e\b`, which cannot match the `o`
        that follows — the same defect as round 6's dead `:` branch), `if mypy app; then
        echo ok; fi`, and `mypy app & wait`. Measured: `if false; then echo ok; fi` exits 0,
        and `false & wait` exits 0.

        `FORBIDDEN_IN_A_GATE` refuses all three by naming the SHELL, not the commands: a
        gate step may run anything, but not with `&`, `set`, `wait`, `trap`, `eval` or
        control flow around it. An earlier version of this sentence credited an allowlist of
        gate command shapes — round 9 found that allowlist rejecting `bandit -r app -ll`,
        round 10 deleted it — `PERMITTED_AFTER_SUITE` is no longer defined anywhere, and
        this sentence is now the only place the name occurs — and the comment inside the
        loop below already says so.
        """
        steps = _backend_steps()
        for step in steps[_suite_indices(steps)[-1] + 1 :]:
            if "run" not in step:
                continue
            run = _run_without_comments(step)
            found = FORBIDDEN_IN_A_GATE.search(run)
            assert not found, (
                f"the gate step {_label(step)!r} uses shell ({found.group(0)!r}) around its "
                f"command:\n    {run.strip()[:200]}\nBackgrounding (`&`), `set`, `wait`, "
                f"`trap`, `eval` and control flow all let the gate's own exit status stop "
                f"being the step's. A gate is one command whose failure fails the build, so "
                f"a chain is refused too — `&&` is matched by the `&` in that list, which is "
                f"why this can fire on a `pip install X && X ...`. Put the setup in the "
                f"install step and leave the gate as the command being gated."
            )
            # No allowlist of command SHAPES here, deliberately. A step after the suite
            # cannot stop `pytest` running, so adding a real new gate — `bandit -r app -ll`,
            # say — is exactly what this file's one-sentence rule asks for, and round 9 found
            # the shape allowlist rejecting it. What still matters after the suite is that the
            # named gates are present as whole commands (test_the_gates_the_ticket_named_are_
            # actually_present) and that nothing wraps them in shell that discards their exit
            # status — which is the FORBIDDEN_IN_A_GATE check just above.

    def test_the_workflow_still_fires_on_a_pull_request(self) -> None:
        """A gate that never runs passes always — the whole SAC-131/133 lesson, one level up.

        Deleting `pull_request:` from `on:` leaves every other test in this file green and
        stops the job running on pull requests at all. It is a key in the file this test
        already parses; the only reason it went unread is that nobody looked above `jobs:`.
        """
        triggers = _workflow().get("on")
        assert isinstance(triggers, dict), (
            f"`on:` is {triggers!r}, which this test cannot read. Note that YAML 1.1 parses a "
            f"bare `on` as the boolean true — `_workflow` normalises that."
        )
        for trigger in REQUIRED_TRIGGERS:
            assert trigger in triggers, (
                f"the workflow no longer fires on `{trigger}` — `on:` has "
                f"{sorted(triggers)!r}. Every gate in this file is worth nothing on a change "
                f"that never triggers the workflow."
            )
        # Present is not the same as reachable. Round 8 kept `pull_request` in `on:` and
        # stopped the workflow firing on any pull request twice over — once with
        # `branches: [no-such-branch]` and once with `paths-ignore: ['**']` — both green.
        filters = triggers.get("pull_request") or {}
        # `types` belongs here: it REPLACES the default [opened, synchronize, reopened], so
        # `types: [labeled]` stops CI firing when a pull request is opened or pushed to. This
        # branch does not match `on.push.branches`, so `pull_request` is the only trigger that
        # runs CI for it at all.
        narrowing = {
            "branches",
            "branches-ignore",
            "paths",
            "paths-ignore",
            "types",
        } & set(filters)
        assert not narrowing, (
            f"`on.pull_request` now carries {sorted(narrowing)!r}: {filters!r}. Any of those "
            f"can exclude the pull requests this workflow exists to gate while leaving "
            f"`pull_request` in `on:` for a reader to find — `paths-ignore: ['**']` excludes "
            f"all of them. If some pull requests genuinely must skip CI, that belongs here "
            f"explicitly."
        )

    def test_the_gates_the_ticket_named_are_actually_present(self) -> None:
        """The other direction: reordering must not have deleted a gate outright."""
        steps = _backend_steps()
        # Whole commands, from the SHELL's view with comments stripped. Round 8 defeated the
        # substring-over-raw-YAML version twice: `mypy app/__init__.py` contains `mypy app`
        # and narrowed the typecheck from 69 source files to 1, and deleting the `Typecheck`
        # step outright while leaving `# mypy app` in another step's `run:` block left this
        # assertion satisfied by a COMMENT — the same defect round 5 found in `FULL_SUITE`,
        # fixed there and left standing here.
        after: list[str] = []
        for step in steps[_suite_indices(steps)[-1] + 1 :]:
            after.extend(_commands(step))
        for command in REQUIRED_GATES_AFTER:
            assert command in after, (
                f"`{command}` no longer runs after the suite as a command in its own right. "
                f"What does run there is:\n"
                + "\n".join(f"    {c[:160]}" for c in after)
                + "\nThis is an exact match, not a substring: `mypy app/__init__.py` "
                "contains the text `mypy app` and typechecks one file instead of sixty-nine. "
                "Moving a gate behind the tests is the fix; narrowing or deleting it is not."
            )


class TestTheCheckerVersionIsPinnedRatherThanFloored:
    """A gate whose findings depend on which version resolved is a gate nobody can act on."""

    @staticmethod
    def _dev_requirements() -> list[str]:
        """The `dev` extra, PARSED — not regexed out of the raw text.

        Review defeated the regex version by commenting the line out
        (`# dropped for now: "mypy==2.3.1",`): the pattern still matched, the test stayed green,
        and CI would have installed no mypy at all and died on command-not-found.
        """
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
        return list(data["project"]["optional-dependencies"]["dev"])

    def test_mypy_is_a_dev_dependency_at_all(self) -> None:
        specs = [r for r in self._dev_requirements() if re.match(r"^mypy\b", r)]
        assert specs, (
            "mypy is not in backend/pyproject.toml's `dev` extra. CI runs `mypy app`, so it "
            "would fail on command-not-found rather than on a type error."
        )

    def test_mypy_is_pinned_to_an_exact_version(self) -> None:
        for spec in (r for r in self._dev_requirements() if re.match(r"^mypy\b", r)):
            assert "==" in spec, (
                f'mypy is specified as "{spec}". `warn_unused_ignores` is on, which makes every '
                f"`# type: ignore` in `app/` specific to the checker that judged it, so a floor "
                f"lets CI and a developer disagree about the same tree. Pin it exactly."
            )


#: The shell facts this file's checks are built on, executed rather than transcribed.
#:
#: Round 17 found a comment claiming a bare `exit 0` "ends the step successfully whatever ran
#: before" — false under GitHub's `-e` shell, and false for TEN rounds, while an assertion
#: message elsewhere in this same file recorded that very phrase as already disproved. (No
#: line distance is quoted: both endpoints are still here, so any figure invites a reader to
#: recompute it against a tree that has moved. Round 17's was 430; it is not any more.)
#: Review's conclusion
#: is why this table exists: *"Had the claim lived in an executed assertion instead of a
#: quoted one, the false sentence could not have existed."*
#:
#: Round 18 then found the first version of this table unable to express the biggest shell
#: fact in the file — that `shell: bash {0}` runs WITHOUT `-e`, which is the sole reason
#: `SAFE_SHELLS` exists and is reasoned from throughout this file — because it hard-coded one
#: shell. Each row now names its own, and each row asserts what the step actually DID
#: (stdout) rather than only its status: without that, "a failing line ends the step" and
#: "a failing line is ignored" are indistinguishable, since both can exit 1.
#:
#: `REACHED` in an expected stdout means the line after the interesting one still ran. Its
#: absence means the step ended first. That is the whole subject of SAC-133 in one word.
#:
#: One class is deliberately NOT here: a command that never returns. The file reasons from
#: `while true; do echo waiting; done` (round 8 stalled the job with it), and a row for that
#: would hang this suite rather than fail it. `SUBPROCESS_TIMEOUT` bounds every row anyway,
#: so a future addition that hangs fails loudly instead of never finishing.
#:
#: Paths here are repo-owned on purpose. The first version used `/etc/hostname`, which round
#: 18 showed failing in a namespace without that file — telling the developer to go rewrite
#: comments that were correct. `docs/LOCAL-SETUP.md` says macOS is supported and macOS has no
#: `/etc/hostname`. Using `backend/pyproject.toml` also makes `cwd=REPO` load-bearing, which
#: round 18 measured it was not.

#: GitHub's default shell for a `run:` block: `-e` on, pipefail on.
SHELL_WITH_ERREXIT = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c")

#: What `shell: bash {0}` gives instead — no `-e`, no `pipefail`. The difference between
#: these two tuples IS round 6's finding.
SHELL_WITHOUT_ERREXIT = ("bash", "--noprofile", "--norc", "-c")

#: `-e` without `pipefail`, so the two can be told apart. Both tuple comments above mention
#: pipefail; until round 19 nothing executed it.
SHELL_WITHOUT_PIPEFAIL = ("bash", "--noprofile", "--norc", "-e", "-c")

#: What to call each tuple when a row fails. `shell[-2]` gave `'pipefail'`, `'--norc'` and
#: `'-e'` for the three tuples — distinct, but naming the wrong thing: the shell WITHOUT `-e`
#: was labelled `--norc`, which says nothing about the one difference this table exists to
#: draw, and the `-eo pipefail` shell was labelled `pipefail`. Round 20 caught that; an
#: earlier version of THIS comment then said the argv printed `--norc` for all three, which
#: is false — it printed it for one of three.
SHELL_NAMES = {
    SHELL_WITH_ERREXIT: "-eo pipefail (GitHub's default for `run:`)",
    SHELL_WITHOUT_ERREXIT: "no -e (what `shell: bash {0}` gives)",
    SHELL_WITHOUT_PIPEFAIL: "-e without pipefail",
}

SUBPROCESS_TIMEOUT = 30

#: (shell, command, expected status, expected stdout, what the file reasons from it)
SHELL_FACTS: tuple[tuple[tuple[str, ...], str, int, str, str], ...] = (
    (
        SHELL_WITH_ERREXIT,
        "false; echo REACHED",
        1,
        "",
        "under `-e` a failing line ends the step; the next line never runs",
    ),
    (
        SHELL_WITH_ERREXIT,
        "false; exit 0",
        1,
        "",
        "so a trailing `exit 0` CANNOT rescue it — round 17's blocker 2",
    ),
    (
        SHELL_WITHOUT_ERREXIT,
        "false; echo REACHED",
        0,
        "REACHED",
        "`shell: bash {0}` drops `-e`, so the status is the LAST line's — why SAFE_SHELLS exists",
    ),
    (
        SHELL_WITH_ERREXIT,
        "set +e; false; echo REACHED",
        0,
        "REACHED",
        "`set +e` does the same from inside the block — why DISABLES_ERREXIT exists",
    ),
    (
        SHELL_WITH_ERREXIT,
        "! true; echo REACHED",
        0,
        "REACHED",
        "`-e` exempts a negated command, so a failure there does not end the step",
    ),
    (
        SHELL_WITH_ERREXIT,
        "! true; exit 0",
        0,
        "",
        "...and THERE a trailing `exit 0` does end it successfully, which is why both are watched",
    ),
    (
        SHELL_WITH_ERREXIT,
        "[ ! -e backend/pyproject.toml ]; echo REACHED",
        1,
        "",
        "a bracket test runs the `test` builtin and returns a status that can end the step",
    ),
    (
        SHELL_WITH_ERREXIT,
        "if [ ! -e backend/pyproject.toml ]; then :; fi; echo REACHED",
        0,
        "REACHED",
        "...unless a keyword consumes that status — why BRACKET_TEST needs STATUS_CONSUMING",
    ),
    (
        SHELL_WITH_ERREXIT,
        "[ ! -e backend/NEVER_EXISTED ]; echo REACHED",
        0,
        "REACHED",
        "`! -e` on an absent path SUCCEEDS, so such an example proves nothing (rounds 13/14)",
    ),
    (
        SHELL_WITH_ERREXIT,
        "for i in 1; do false; done; echo REACHED",
        1,
        "",
        "`do` is NOT status-consuming: a loop body's failure ends the step",
    ),
    (
        SHELL_WITH_ERREXIT,
        "false & wait; echo REACHED",
        0,
        "REACHED",
        "backgrounding reports `wait`'s status, not the command's — why `&` is forbidden in a gate",
    ),
    (
        SHELL_WITH_ERREXIT,
        "cd /no/such/directory; echo REACHED",
        1,
        "",
        "a BARE `cd` to a missing directory ends the step; round 8 used it inside an `&&` "
        "chain, where the next row shows `-e` does not fire",
    ),
    (
        SHELL_WITH_ERREXIT,
        "cd /no/such/directory && echo X; echo REACHED",
        0,
        "REACHED",
        "...but inside an `&&` chain it does NOT end the step: `-e` exempts the left operand",
    ),
    (
        SHELL_WITH_ERREXIT,
        "false || true; echo REACHED",
        0,
        "REACHED",
        "`|| true` swallows the failure — why no `||` at all is permitted in the backend job",
    ),
    (
        SHELL_WITH_ERREXIT,
        "false || :; echo REACHED",
        0,
        "REACHED",
        "...and `:` does too, the branch round 6's `\\b` could never match",
    ),
    (
        SHELL_WITH_ERREXIT,
        "false || echo ok",
        0,
        "ok",
        "...and ANY command, which is why enumerating them failed — see the swallower pattern",
    ),
    (SHELL_WITH_ERREXIT, "false || exit 0", 0, "", "...including `exit 0`"),
    (
        SHELL_WITH_ERREXIT,
        "mypy_that_does_not_exist app; printf REACHED",
        127,
        "",
        "SAC-133 verbatim: a checker above the suite exits 127 and the next command never "
        "runs. `printf` is a builtin, so an empty stdout cannot mean it was merely missing",
    ),
    (
        SHELL_WITH_ERREXIT,
        "false | true; echo REACHED",
        1,
        "",
        "`pipefail` makes a pipeline fail on ANY stage, not just the last",
    ),
    (
        SHELL_WITHOUT_PIPEFAIL,
        "false | true; echo REACHED",
        0,
        "REACHED",
        "...and without it the same pipeline is silently fine — why the tuples differ",
    ),
    (
        SHELL_WITH_ERREXIT,
        "false && echo X; echo REACHED",
        0,
        "REACHED",
        "`-e` does not fire on the left of `&&`, so a chained gate does not end the step",
    ),
    (
        SHELL_WITH_ERREXIT,
        'printf "%s" --collect"-only"',
        0,
        "--collect-only",
        "the shell resolves quote concatenation, which is why shlex parses the raw `run:`",
    ),
)


class TestTheShellFactsThisFileArguesFromAreTrue:
    """Execute the shell semantics the comments reason about, rather than quoting them.

    This class holds no opinion about `ci.yml`. It exists because review keeps finding this
    file's PROSE defective while what it asserts about `ci.yml` and `pyproject.toml` holds —
    the count is deliberately not written down, because it rose with each round and two
    earlier versions of this sentence were wrong about it: one said "seven" long after it was
    twelve, and its replacement said EVERY round since round 11, which is false. Rounds 18,
    19 and 20 each found a defect in THIS TABLE'S OWN machinery, and the middle two are
    easy to get backwards — an earlier version of this sentence did. Round 18: the table
    could not express a fact whose shell differed, which is why every row now carries its own
    shell and asserts its stdout. Round 19: the path guard exempted an outside dependency,
    and its regex CRIED WOLF on an in-repo relative path, reading `./backend/x` as
    `/backend/x`. Round 20: the lookbehind that fixed that false positive had silently
    stopped catching `../`, which matters because `cwd=REPO` makes `../x` outside the
    repository — so the MISS was round 20's finding, not round 19's — and its failure message
    named the shells by indexing their argv. One of the prose defects was a shell
    claim that stood false for ten rounds beside its own correction. Facts a `subprocess`
    call can settle should be settled by one.
    """

    def test_every_shell_fact_this_file_relies_on_still_behaves_that_way(self) -> None:
        wrong = []
        for shell, command, status, output, why in SHELL_FACTS:
            try:
                done = subprocess.run(
                    [*shell, command],
                    cwd=REPO,
                    capture_output=True,
                    text=True,
                    timeout=SUBPROCESS_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                wrong.append(
                    f"`{command}` did not finish within {SUBPROCESS_TIMEOUT}s — a row must "
                    f"terminate; see the note about `while true` above — {why}"
                )
                continue
            got = done.stdout.strip()
            if done.returncode != status or got != output:
                wrong.append(
                    f"`{command}` under {SHELL_NAMES[shell]} gave (rc={done.returncode}, "
                    f"stdout={got!r}), not (rc={status}, stdout={output!r}) — {why}"
                )
        assert not wrong, (
            "the shell no longer behaves the way this file's checks assume:\n    "
            + "\n    ".join(wrong)
            + "\nEvery row here is the stated reason some check in this file exists. If the "
            "shell has genuinely changed, those checks and the comments explaining them are "
            "now wrong too — fix them in the same commit, and do not just update the row."
        )

    def test_no_row_names_a_path_outside_this_repository(self) -> None:
        """Round 18's blocker 1, made impossible rather than fixed once.

        The first version of this table asserted on `/etc/hostname`. In a namespace without
        that file the row failed and told the developer to go rewrite comments that were
        correct — and `docs/LOCAL-SETUP.md` says macOS is supported, where the file does not
        exist at all. A row that can fail for a reason unrelated to this file's correctness
        is the crying-wolf failure this whole file is written to avoid.

        So a row may only name paths this repository owns. `/no/such/directory` is the one
        exemption and it is safe in the opposite direction — the row needs it ABSENT, so no
        host can supply it and make the row lie.

        Round 19 found the first version of this guard exempting `/bin/true` as well, for a
        row that needed that file to EXIST: on a host whose `/bin` lacks it the row gave
        (127, '') against a declared (0, 'REACHED') and blamed the developer's comments —
        round 18's blocker 1 again, inside the guard written to prevent it. The row is gone
        rather than the exemption widened, because `false || echo ok` already proves what it
        was there for: measured, the denylist it disproves misses `echo ok` exactly as it
        missed `/bin/true`.

        This checks PATHS, including a `../` escape — round 20 found the lookbehind that
        killed a `./backend/x` false positive had also stopped catching `../`, which matters
        because `cwd=REPO`. What still sails past is a bare command name resolved through
        `$PATH`, a lone `~`, and an unexpanded `$HOME`; measured, `cd ~/x` IS caught, as
        `/x`. So the rows use shell builtins wherever the point allows, and round 20
        confirmed that holds — all rows behave identically under
        `PATH=/nonexistent-bin:/usr/bin:/bin HOME=/nonexistent-home` — the real directories
        are needed only so `bash` itself still resolves; without them the test errors rather
        than proving anything, which round 23 found the earlier recipe doing.
        """
        outside = []
        for _shell, command, _status, _output, _why in SHELL_FACTS:
            pattern = r"(?<![\w/.])/[\w./-]+|(?<![\w.])\.\./[\w./-]*"
            for token in re.findall(pattern, command):
                if token.startswith("/no/such/"):
                    continue
                outside.append(f"`{command}` reaches for {token!r}")
        assert not outside, (
            "a shell-fact row depends on a path outside this repository:\n    "
            + "\n    ".join(outside)
            + "\nUse a repo-owned path — `backend/pyproject.toml`, say — so the row cannot "
            "fail on a host that simply has a different filesystem."
        )
