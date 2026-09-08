"""`ops/deploy.sh`'s credential preflight, run as the shipped code.

The block under test is extracted from `ops/deploy.sh` between two marker comments and
executed by bash against generated `.env` files. Extracted rather than reimplemented for
the reason the whole review turned on: a copy of a check proves things about the copy, and
this check's predecessor was wrong in both directions at once —

* it **refused the documented happy path**. `.env.example` says the ingest keys are
  optional and `--profile ingest` only, and nothing in the default stack reads them, but
  preflight demanded `MTX_PUBLISH_PASS`. So `cp .env.example .env` plus the three
  credentials the stack actually needs was rejected at the gate, while `ci.yml` validated
  the same file and passed it — two gates in one commit disagreeing about one file.
* it **skipped `DATABASE_URL`**, `MINIO_ACCESS_KEY` and `MTX_PUBLISH_USER`. `DATABASE_URL`
  is the one `.env.example` spends twenty lines warning about, because the password appears
  in it twice in two encodings; an unedited one reached `alembic upgrade head` an hour
  later, after a full build, the datastores and a `pg_dump`, and then rolled production
  back for one line.

The header/body ordering test at the bottom is here for the same reason: that header is the
operator-facing summary of a script that can roll back production, and it described an
order the body does not run.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.ingestutil import default_render

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SH = REPO_ROOT / "ops" / "deploy.sh"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

#: The credentials the default stack cannot start without, and a plausible real value for
#: each. Deliberately not read from the script: this is the test's own statement of what a
#: filled-in `.env` looks like, so a preflight that stopped requiring one of them would
#: still be measured against the operator's happy path rather than against itself.
FILLED = {
    "POSTGRES_PASSWORD": "8Kd0-long-random-postgres-secret",
    "DATABASE_URL": "postgresql+psycopg://sackcount:8Kd0-long-random-postgres-secret@postgres:5432/sackcount",
    "MINIO_ACCESS_KEY": "sackcount-store",
    "MINIO_SECRET_KEY": "Zq7-another-long-random-secret",
}

MARKER_START = "# >>> preflight-placeholder-scan"
MARKER_END = "# <<< preflight-placeholder-scan"


def _scan_script() -> str:
    """The shipped block, wrapped in the smallest harness that can run it."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert MARKER_START in text and MARKER_END in text, (
        "the preflight markers are gone from ops/deploy.sh; this test extracts the real "
        "code between them and must not silently fall back to testing nothing"
    )
    block = text.split(MARKER_START, 1)[1].split(MARKER_END, 1)[0]
    assert "REPLACE_ME" in block, "the extracted block is not the placeholder scan"
    return (
        'ENV_PATH="$1"\n'
        'die_preflight() { printf "REFUSED: %s\\n" "$*"; exit 3; }\n'
        f"{block}\n"
        'printf "ACCEPTED\\n"\n'
    )


def _run(env_text: str, tmp_path: Path, *, profiles: str = "") -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / ".env"
    env_file.write_text(env_text, encoding="utf-8")
    script = tmp_path / "scan.sh"
    script.write_text(_scan_script(), encoding="utf-8")
    return subprocess.run(
        ["bash", str(script), str(env_file)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "COMPOSE_PROFILES": profiles},
        timeout=60,
    )


def _fill(*keys: str) -> str:
    """`.env.example` with the named credentials replaced by real-looking values."""
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for key in keys:
        text = re.sub(rf"(?m)^{key}=.*$", f"{key}={FILLED[key]}", text)
    return text


@pytest.fixture()
def filled() -> str:
    """The documented happy path: `cp .env.example .env`, fill the four the stack reads."""
    return _fill(*FILLED)


def test_the_documented_happy_path_is_accepted(filled: str, tmp_path: Path) -> None:
    """`.env.example` documents the ingest keys as optional and `--profile ingest` only,
    and deploy.sh never reads them. Refusing this file is refusing the runbook."""
    result = _run(filled, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "MTX_PUBLISH" not in result.stderr


def test_an_unedited_env_example_is_refused_and_every_placeholder_is_named(
    tmp_path: Path,
) -> None:
    result = _run(ENV_EXAMPLE.read_text(encoding="utf-8"), tmp_path)
    assert result.returncode == 3
    for key in FILLED:
        assert key in result.stderr, f"{key} was not named as still holding a placeholder"


@pytest.mark.parametrize("left_behind", sorted(FILLED))
def test_any_single_unedited_credential_is_refused(left_behind: str, tmp_path: Path) -> None:
    """One at a time, because a scan that caught only the first would pass a test that
    left all four. `DATABASE_URL` and `MINIO_ACCESS_KEY` are the two the old hand-written
    list missed, and `DATABASE_URL` is the one that cost a full build and a rollback."""
    result = _run(_fill(*(key for key in FILLED if key != left_behind)), tmp_path)
    assert result.returncode == 3, f"{left_behind} sailed through preflight"
    assert left_behind in result.stderr


def test_the_ingest_keys_are_required_once_the_run_deploys_ingest(
    filled: str, tmp_path: Path
) -> None:
    """Exempt because the default deploy does not start those services — not exempt in
    general. With the profile selected they are as load-bearing as any other credential:
    the ingest port is the one public thing this stack exposes."""
    result = _run(filled, tmp_path, profiles="ingest")
    assert result.returncode == 3
    assert "MTX_PUBLISH_PASS" in result.stderr
    assert "MTX_PUBLISH_USER" in result.stderr
    # A comma-separated list is how compose is usually told, so it must still match.
    assert _run(filled, tmp_path, profiles="gpu,ingest").returncode == 3


def test_the_refusal_never_prints_the_value_it_is_complaining_about(tmp_path: Path) -> None:
    """The message says which lines need editing. Printing the lines themselves would put
    half-edited credentials into a terminal, a CI log, and whatever scrollback the operator
    later pastes into a ticket."""
    secret = "REPLACE_ME_BUT_ALSO_A_RECOGNISABLE_STRING"
    text = re.sub(r"(?m)^POSTGRES_PASSWORD=.*$", f"POSTGRES_PASSWORD={secret}", _fill(*FILLED))
    result = _run(text, tmp_path)
    assert result.returncode == 3
    assert "POSTGRES_PASSWORD" in result.stderr
    assert secret not in result.stderr + result.stdout


GATE_START = "# >>> preflight-ingest-gate"
GATE_END = "# <<< preflight-ingest-gate"


def _gate_script() -> str:
    """`ops/deploy.sh`'s ingest gate, wrapped in the smallest harness that can run it.

    SAC-93. Extracted and RUN, not read, for a reason a mutation demonstrated: the first
    version of this coverage asserted `"preflight-ingest.sh" in deploy.sh`, and replacing
    the call with `true ||` left that assertion passing — the name was still in the
    comment above it. A test that cannot tell an invocation from a mention is the same
    shape as the defect this gate exists for: a check that reports success.
    """
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert GATE_START in text and GATE_END in text, (
        "the ingest-gate markers are gone from ops/deploy.sh; this test extracts the real "
        "code between them and must not silently fall back to testing nothing"
    )
    block = text.split(GATE_START, 1)[1].split(GATE_END, 1)[0]
    assert "preflight-ingest.sh" in block, "the extracted block is not the ingest gate"
    return (
        'REPO_ROOT="$1"\n'
        'die_preflight() { printf "REFUSED: %s\\n" "$*"; exit 3; }\n'
        'ok() { printf "OK: %s\\n" "$*"; }\n'
        'info() { printf "INFO: %s\\n" "$*"; }\n'
        f"{block}\n"
        'printf "ACCEPTED\\n"\n'
    )


def _ingest_tree(root: Path, *, config: str | None) -> Path:
    """A repository root as far as the gate is concerned: `ops/` with the real preflight
    and template in it, and `ops/mediamtx.yml` present only if `config` is given."""
    ops = root / "ops"
    ops.mkdir(parents=True)
    for name in ("preflight-ingest.sh", "mediamtx.template.yml"):
        shutil.copy(REPO_ROOT / "ops" / name, ops / name)
    (ops / "preflight-ingest.sh").chmod(0o755)
    if config is not None:
        (ops / "mediamtx.yml").write_text(config, encoding="utf-8")
    (root / ".env").write_text("MTX_PUBLISH_USER=phone\nMTX_PUBLISH_PASS=aVeryLongRandomPass\n")
    return root


def _run_gate(root: Path, tmp_path: Path, profiles: str) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "gate.sh"
    script.write_text(_gate_script(), encoding="utf-8")
    return subprocess.run(  # noqa: S603
        ["bash", str(script), str(root)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "COMPOSE_PROFILES": profiles, "NO_COLOR": "1"},
        timeout=60,
    )


def test_the_ingest_gate_refuses_a_deploy_with_no_rendered_config(tmp_path: Path) -> None:
    """The measured defect, as a test. Before SAC-93 an operator who set a real long
    random publish password and forgot `ops/make-ingest-config` got exit 0 out of this
    whole script — `grep -n mediamtx.yml ops/deploy.sh` returned nothing — and port 1935
    then came up with MediaMTX's built-in defaults, which permit anonymous publishing."""
    root = _ingest_tree(tmp_path / "tree", config=None)
    result = _run_gate(root, tmp_path, profiles="ingest")
    assert result.returncode == 3, (
        "ops/deploy.sh accepted an ingest deploy with no ops/mediamtx.yml\n"
        + result.stdout
        + result.stderr
    )


def test_the_ingest_gate_accepts_a_prepared_host(tmp_path: Path) -> None:
    """The other half: a gate that cannot pass gets bypassed."""
    rendered = default_render(tmp_path / "render")
    root = _ingest_tree(tmp_path / "tree", config=rendered.text)
    result = _run_gate(root, tmp_path, profiles="ingest")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ACCEPTED" in result.stdout


def test_the_ingest_gate_stays_out_of_a_deploy_that_does_not_start_ingest(
    tmp_path: Path,
) -> None:
    """The over-reach that has already happened once in this file: an earlier preflight
    demanded the ingest credentials on every run and refused the documented happy path.
    `mediamtx` carries `profiles: ["ingest"]`, so a default deploy never starts it and
    must not be asked for its config."""
    root = _ingest_tree(tmp_path / "tree", config=None)
    for profiles in ("", "gpu"):
        result = _run_gate(root, tmp_path, profiles=profiles)
        assert result.returncode == 0, (profiles, result.stdout + result.stderr)
    # ...and a comma-separated list naming it still counts as deploying it.
    assert _run_gate(root, tmp_path, profiles="gpu,ingest").returncode == 3


def test_env_example_does_not_promise_a_check_the_script_does_not_implement() -> None:
    """The claim on `.env.example` line 13 was false for three of five placeholders.

    Pinned as a pair: the document may only claim the whole-file scan while the script
    actually performs one, and it must state the ingest exemption, because that exemption is
    the difference between the claim being true and being nearly true.
    """
    doc = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "ops/deploy.sh` refuses to deploy while a REPLACE_ME is still in place" in doc
    assert "scans" in doc and "whole file" in doc
    assert "ingest" in doc and "exemption" in doc
    script = DEPLOY_SH.read_text(encoding="utf-8")
    assert "REPLACE_ME" in script, "the document's guarantee has no implementation"


def test_the_header_lists_the_steps_the_body_actually_runs() -> None:
    """The header said backup third and datastores sixth; the body runs datastores 3/9 and
    the backup 4/9, and the body is right — it explains why in a comment. An operator
    reading a rollback-capable script's summary must be able to read it against the console
    lines the run prints."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    printed = re.findall(r'^step "(\d)/(\d)\s+(.+?)"', text, re.MULTILINE)
    listed = re.findall(r"^#\s+(\d)/(\d) (\S+(?: \S+)?)\s+—", text, re.MULTILINE)
    assert printed, "no numbered steps found in the body"
    assert [(n, total) for n, total, _ in listed] == [(n, total) for n, total, _ in printed], (
        "the header's step numbers are not the body's, in the body's order"
    )
    # Compared on a word STEM, not the whole word: the header names stages ("Update",
    # "Migrate") and the body prints what it is doing ("Updating the checkout", "Database
    # migrations"), so "update" is not a substring of "updating". Five characters is enough
    # to tell nine distinct stages apart and short enough to survive rewording either side.
    stem = 5
    for (_, _, header_label), (_, _, body_label) in zip(listed, printed, strict=True):
        wanted = header_label.split()[0].lower()[:stem]
        assert wanted in body_label.lower(), (
            f"header step {header_label!r} does not name the same stage as {body_label!r}"
        )


# ── The dashboard gate's one string, pinned in all three places it is written ─────────
#
# `ops/deploy.sh`'s serves_dashboard() used to compare `%{http_code}` to 200, and its own
# comment described the failure as "a 404". That is not the failure: nginx answers **200**
# and serves its own placeholder when the frontend image has no bundle in it, so the check
# passed the one thing it existed to catch — and `ops/vm-autodeploy.sh` would then log
# "deployed <sha> — healthy" over a dead dashboard, unattended.
#
# It now asserts the page title instead. That makes the title load-bearing in a script
# that can roll back production: rename it in `frontend/index.html` and the next deploy
# rolls itself back, reporting a frontend failure that did not happen. Three files spell it
# and nothing checked that they agreed, which is why this exists.
DASHBOARD_TITLE = "<title>Sack Count</title>"

#: Every file that has to spell it identically, and what each does with it.
DASHBOARD_TITLE_SITES = (
    ("frontend/index.html", "the page that actually emits it"),
    ("ops/deploy.sh", "the health gate that rolls back if it is missing"),
    ("ops/deploy-to-vm.sh", "the remote deploy's own verification of the same thing"),
    (".github/workflows/deploy.yml", "the pipeline's own check, which fails the job"),
)


@pytest.mark.parametrize(("relative_path", "role"), DASHBOARD_TITLE_SITES)
def test_the_dashboard_title_is_the_same_string_everywhere_it_is_written(
    relative_path: str, role: str
) -> None:
    """A rename in one of these three and the production deploy script rolls back a good
    deploy. Asserted per file so the failure names which one drifted, and what it is for."""
    text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    assert DASHBOARD_TITLE in text, (
        f"{relative_path} no longer contains {DASHBOARD_TITLE!r} — {role}.\n"
        f"ops/deploy.sh's serves_dashboard() asserts that exact string and rolls the deploy "
        f"back when it is absent, so the three must agree. If the title was renamed on "
        f"purpose, change it in all three and here."
    )


def test_the_dashboard_gate_reads_the_body_and_not_the_status_code() -> None:
    """The regression is silent: a status-code check still passes every good deploy, so
    nothing fails until the day the frontend image is broken and the gate waves it through.
    Asserted against the function's source rather than its comment."""
    script = (REPO_ROOT / "ops" / "deploy.sh").read_text(encoding="utf-8")
    start = script.index("serves_dashboard() {")
    body = script[start : script.index("\n}\n", start)]
    assert "DASHBOARD_MARK" in body, (
        "serves_dashboard() no longer checks the page body. nginx answers 200 with its own "
        "placeholder when the frontend bundle is missing, so a status-code check passes the "
        "exact failure this gate exists to catch — and ops/vm-autodeploy.sh deploys "
        "unattended behind it."
    )
    assert "http_code" not in body, (
        "serves_dashboard() is comparing a status code again. See the comment above it: the "
        "placeholder nginx serves for a broken frontend image is a 200."
    )


# ── Cited test names have to exist ───────────────────────────────────────────────────
#
# `ops/deploy.sh` carried `test_deploy_dashboard_gate` for one commit. No such test has
# ever existed — it was invented in the same diff that added the two real ones, four lines
# from their definitions. Nothing caught it, because nothing checked.
#
# The scope is deliberate. `ops/` and `docs/` ship in the offline bundle and describe how
# the system is verified TODAY, so a name in them that resolves to nothing is a reader sent
# to run a test that is not there. `programs/.../reviews/` and `programs/.../solution-notes/`
# are dated records of what was true on the day they were written; 40 of the names they cite
# no longer resolve, correctly, because the tests were renamed or removed afterwards.
# Rewriting a historical record to keep a citation green would falsify the record — the same
# call `test_packaging.py` already makes for the pilot VM's address.
CITING_TREES = ("ops", "docs")

#: SAC-157 round 10. Python files whose PROSE cites test names, swept for the same reason as
#: the trees above. `CITING_TREES` covers `.sh` and `.md` only, so when round 9 moved a
#: mutation table out of `docs/release-notes.md` and into a test docstring, its twelve cited
#: names left the only gate that watched them: review corrupted two of them byte-neutrally
#: and the full backend suite stayed byte-identical. Named individually rather than sweeping
#: `backend/` whole, because a test file is full of real definitions and the point here is the
#: prose that CITES them.
CITING_SOURCES = ("backend/tests/test_unexplained_zero.py",)

#: Bare module names are cited as often as function names (`test_pipeline` meaning
#: `test_pipeline.py`), so both count as resolving.
_NAME = re.compile(r"test_[a-z0-9_]{8,}")
_DEF = re.compile(r"^\s*(?:async )?def (test_[A-Za-z0-9_]+)", re.M)


def _every_real_test_name() -> set[str]:
    names: set[str] = set()
    for path in REPO_ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts or "dist" in path.parts:
            continue
        if path.name.startswith("test"):
            names.add(path.stem.removesuffix(".test"))
        if path.suffix in {".py", ".ts", ".tsx"}:
            names.update(_DEF.findall(path.read_text(encoding="utf-8", errors="replace")))
    return names


def test_every_test_name_cited_in_shipped_prose_exists() -> None:
    """A citation nobody can follow is worse than no citation: it reads as verification and
    is not. Measured across `ops/` and `docs/` — what an operator receives — plus the files in
    `CITING_SOURCES`, which an operator does not, added because a mutation table moved into
    a test docstring took its cited names out of every gate's reach."""
    real = _every_real_test_name()
    dangling: dict[str, list[str]] = {}
    cited_paths = [
        path
        for tree in CITING_TREES
        for path in sorted((REPO_ROOT / tree).rglob("*"))
        if path.is_file() and path.suffix in {".sh", ".md"}
    ] + [REPO_ROOT / q for q in CITING_SOURCES]
    for path in cited_paths:
        rel = path.relative_to(REPO_ROOT)
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").split("\n"), 1
        ):
            for name in _NAME.findall(line):
                if name not in real:
                    dangling.setdefault(name, []).append(f"{rel}:{number}")
    assert not dangling, (
        "these test names are cited in files that ship to an operator and resolve to no "
        "test module and no test function:\n"
        + "\n".join(f"    {n}\n        {', '.join(w)}" for n, w in sorted(dangling.items()))
        + "\nEither the test was renamed and the citation was not, or the name was never "
        "real. Both mislead a reader into thinking a claim is verified."
    )
