"""`ops/package.sh` builds the artefact a deployment is installed from. This is what holds it.

WHY THIS FILE IS SHAPED THE WAY IT IS

The failure mode this repository keeps finding is a check that inspects a *description* of
a thing instead of the thing. Asserting that `ops/package.sh` contains the string
`training` proves nothing at all: the word appears in the header comment, in the deny list,
and in the sizes it prints, so the assertion stays true through every mutation that would
actually ship 346 MB of training pipeline to a customer. So the tests below **run the real
script and assert on the bundle it produced.** `test_no_training_path_exists_anywhere` walks
an extracted bundle. That is a fact about the artefact.

TWO FIXTURES, BECAUSE THEY BUY DIFFERENT THINGS

* `bundle` runs `ops/package.sh` once against **this repository** — 203 MB, and about
  45 seconds, most of it hashing `.onnx` weights twice (once for the manifest, once for the
  script's own read-back). That cost buys the only assertions that matter about real
  content: that the models and their sidecar JSON are there, that no secret is, that every
  runbook link still resolves, that no site-specific address ships.
* `tiny_repo` builds a throwaway git repository with the same *shape* — a `training/`, a
  `models/`, an `ops/` — and packages it twice in well under a second. That cost buys the
  things the big fixture cannot afford or cannot arrange: byte-for-byte determinism across
  two runs, a tree with **no tags at all**, a force-added `.env`, and a tracked path with a
  newline in it.

Both run the shipped script. Neither reads its source to decide whether it works.

BOTH TWINS ARE RUN

`ops/package.ps1` is executed here, by `pwsh`, on any host that has it. `TestTheTwoPackagersAgree`
builds a bundle with **each** script and asserts the two `MANIFEST.txt` files are
byte-identical — which is the actual guarantee, and the only way to check it. Reading one
script for the string `Ordinal` and the other for `LC_ALL=C` asserts that two authors had
the same intention; comparing two files they produced asserts that they agree.

That matters because inspection missed a real defect for the whole life of this branch.
`Get-ChildItem -File -Recurse` has no `-Force`, and on Unix .NET calls a dot-prefixed name
hidden, so the `.ps1` wrote a 187-line manifest over a 189-file bundle — no `.env.example`,
no `frontend/.dockerignore` — and `Verify-Bundle` printed *"187 files verified"* over it.
Every inspection test in this file passed on that. Nothing short of running both and
diffing the output would have caught it.

`TestTheTwinsAgreeWhereItCannotBeRun` is what remains of inspection, and it is small: three
assertions about failure modes that need a machine this host is not — a Windows filesystem,
or a locale whose collation is not C. Each says which, in its own docstring. If PowerShell
is absent the executed tests skip and say so; they do not silently pass.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
OPS = REPO_ROOT / "ops"
SH = OPS / "package.sh"
PS1 = OPS / "package.ps1"
COMPOSE = REPO_ROOT / "docker-compose.yml"
PACKAGING_DOC = REPO_ROOT / "docs" / "PACKAGING.md"

#: Every credential `docker-compose.yml` interpolates. Each one must be written `${VAR:?…}`
#: — required, no default — because this stack has no login of its own (BRD C6, R-06) and a
#: secret with a default is not a secret. A bundle that made one optional would be a
#: security regression shipped by the packaging step.
REQUIRED_VARS = (
    "DATABASE_URL",
    "POSTGRES_PASSWORD",
    "REDIS_URL",
    "MINIO_ACCESS_KEY",
    "MINIO_SECRET_KEY",
    "MTX_PUBLISH_USER",
    "MTX_PUBLISH_PASS",
)

#: The subset of those that actually carry a credential, and must therefore still be a
#: placeholder in the shipped `.env.example`. `REDIS_URL` is deliberately not here: it is
#: `redis://redis:6379/0`, there is no password on it, and Redis publishes no host port —
#: it is *required* without being *secret*, and demanding a REPLACE_ME on it would be
#: asserting a rule the file does not follow and should not.
PLACEHOLDER_VARS = tuple(v for v in REQUIRED_VARS if v != "REDIS_URL")

#: Files a deployment cannot start without. Named individually rather than by directory: a
#: bundle can contain `backend/` and still be missing `alembic.ini`, and that failure
#: surfaces as "No 'script_location' key found" at the step that creates every table.
MUST_SHIP = (
    "docker-compose.yml",
    "docker-compose.gpu.yml",
    ".env.example",
    "VERSION",
    "MANIFEST.txt",
    "config/config.yaml",
    "backend/Dockerfile",
    "backend/pyproject.toml",
    "backend/requirements.txt",
    "backend/alembic.ini",
    "backend/app/api/main.py",
    "frontend/Dockerfile",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/vite.config.ts",
    "frontend/src/main.tsx",
    "models/README.md",
    "ops/deploy.sh",
    "ops/package.sh",
    "ops/package.ps1",
    "ops/nginx.conf",
    "ops/mediamtx.template.yml",
    "ops/DEPLOY.md",
    "ops/install.md",
    "ops/first-camera.md",
    "docs/PACKAGING.md",
    "docs/LOCAL-SETUP.md",
    "README.md",
)

#: Paths that must be absent. The first is the 346 MB the whole exercise is about; the rest
#: are either a test suite that cannot run without it, or a file that carries a live
#: credential.
MUST_NOT_SHIP = (
    "training",
    "backend/tests",
    "frontend/src/__tests__",
    "frontend/src/test-setup.ts",
    "programs",
    "tools",
    ".github",
    ".claude",
    "GATES.md",
    ".env",
    "ops/mediamtx.yml",
)

#: Measured from the built bundle, and documented in `docs/PACKAGING.md` §1. Asserted as an
#: exact set: a doc dropped from the bundle adds an entry here and fails, and a link fixed
#: upstream removes one and also fails, which is the prompt to update the doc.
EXPECTED_DEAD_LINKS = {
    "README.md": {
        ".claude/skills/roles/",
        ".github/workflows/ci.yml",
        ".gitignore",
        "GATES.md",
        "programs/sack-detection/brd.md",
        "programs/sack-detection/program.yaml",
        "training/sites/README.md",
    },
    "docs/LOCAL-SETUP.md": {"../GATES.md"},
    "ops/first-camera.md": {"../GATES.md"},
}

#: Bare paths that READ like a bundle-relative path, resolve nowhere at all, and are
#: nonetheless correct. Two are files that must NOT exist:
#:   * `ops/mediamtx.yml` is the rendered ingest config. It is gitignored and the packagers
#:     refuse to put it in a bundle, so every document naming it is telling the reader about a
#:     file they will create.
#:
#:     This bullet used to end "and `ops/deploy.sh` renders it on the target". **That was
#:     false**, and round 4 of review caught the correction being written under the WRONG
#:     bullet — attached to `backend/.env.production` below, six lines from the sentence it was
#:     about, while the falsehood stayed where a reader meets it first. It is struck here now.
#:
#:     `grep -n mediamtx ops/deploy.sh` returns ONE line, and it is a comment recording that a
#:     grep for it found nothing. `deploy.sh` runs `ops/preflight-ingest.sh`, which REFUSES
#:     when the file is absent; the renderers are `ops/make-ingest-config.sh` and `.ps1`. A
#:     reader who believed deploy.sh rendered it would skip the generator — SAC-93's exact
#:     failure, port 1935 public with no publish password — and SAC-93 is the finding this very
#:     comment block exists to record. `ops/package.sh` carried a second copy of the same
#:     claim, never swept until round 4; it is corrected there too.
#:   * `backend/.env.production` appears only inside the two packagers' own comments, as
#:     the example of the credential file that must never be tracked. It is the defect
#:     those comments describe, not a reference to something the reader should find.
#:
#: SAC-135 added four more, and how they got here is worth keeping. This rule had never
#: run in CI — `ruff format --check` and then `mypy` were failing ahead of the suite for
#: weeks (SAC-131, SAC-133) — so when the suite finally ran it reported six at once. Three
#: of the six are described, correctly and in detail, by `docs/github-completeness.md`,
#: whose whole purpose is to explain references that do not resolve. Describing them is
#: what puts them in a shipped document and therefore in front of this sweep, so that
#: document can never be silent about them and this set can never be empty of them:
#:   * `ops/env.example` — `github-completeness.md:89`: CI asserts this file does NOT
#:     exist. There is one env template, `.env.example`, because that is the path README,
#:     `ops/install.md` and `ops/DEPLOY.md` all tell an operator to copy. The reference is
#:     a guard against the wrong one coming back.
#:   * `ops/bin` — `:91`: `ops/get-mediamtx.sh`'s own second line says the directory is
#:     untracked, and the script creates it.
#:   * `ops/make-ingest-config` — `:90`: `github-completeness.md` and `docs/release-notes.md`
#:     DISCUSS the script pair by its extensionless stem. Both twins are committed (`.sh`,
#:     `.ps1`), and naming the pair is what those two documents are for, so the token has to
#:     stay unresolvable there.
#:
#:     Review round 2 corrected the reason this entry originally carried, which said the bare
#:     form appears only as `docker-compose.yml`'s comment and never as an instruction. Both
#:     halves were false. `docker-compose.yml:277-278` had it in a `${VAR:?message}` default
#:     — not a comment, and Compose PRINTS that message to the operator when the variable is
#:     unset, which is the first ingest deploy. So there were TWO live instructions naming a
#:     command that does not exist, not the one at `ops/phone-over-internet.md:519`; both are
#:     now fixed. This sweep never saw either, because it reads backticked tokens out of
#:     shipped documents and neither was backticked — which is worth knowing about its reach
#:     rather than treating a green run as proof no such instruction exists.
#: And one is a dated historical record:
#:   * `backend/app/vision/categories.py` — `docs/release-notes.md` records what SAC-41
#:     built. The module was deliberately deleted when the four-category feature was
#:     removed. Editing the entry to quieten this sweep would falsify the record, which is
#:     the same call already made for the pilot VM's address further down this file.
#:
#: Anything else appearing here is a document pointing at nothing, which is the reference
#: most likely to strand a stranger — nothing anywhere will resolve it. A model named
#: `models/<id>` with no extension is NOT in that class and must not be added: the file is
#: there under a real filename, so the fix is to name it (`...onnx`), which is what
#: `docs/TROUBLESHOOTING.md` now does.
#:
#: (Those two lines were one sentence severed in an earlier edit: the tail sat orphaned
#: seventy lines below, above a different tuple, and the head ran straight into the comment
#: for this one. Rejoined in round 8 — review found it while reading the block whose subject
#: is stale self-description.)


#: Every citation the comments in this file make into another document, as the TOKEN that
#: must be there and how often. Round 8's reason for this existing is exact: four of these
#: citations were wrong when written (off by 9, 9, 9 and 7), a fifth rotted DURING that pull
#: request because the change added eleven lines above it — and the round-7 commit message
#: claimed "each corrected citation was then checked by reading that line". Nothing asserted
#: them, so nothing stopped the next one rotting. Now something does.
#:
#: This paragraph described a `<document>:<line>` table until SAC-161, and the sentence
#: survived the tuple it defined by one commit — a comment block whose own subject is stale
#: self-description, left stale. Corrected in round 7.
#: **SAC-161. Cited by CONTENT, not by line.** Each row is (document, token, how many
#: times that token must appear in it).
#:
#: These were line citations for two days and the numbers were re-derived SIX times —
#: 1748 -> 1829 -> 1841 -> 1914 -> 1997 -> broken again, and 1805 -> 1886 -> 1898 -> 1971
#: -> 2054 -> broken again. `docs/release-notes.md` grows a dated section at the TOP on
#: every round, so **every citation below line 8 shifts by the length of that section**,
#: and the last break was caused by the very round that filed this ticket. Each time it was
#: this assertion that noticed, which is it working — but six manual re-derivations is a
#: structural problem, not bad luck.
#:
#: The old comment argued a line number was worth the churn because "the section this points
#: into could be deleted without anything noticing". A content citation catches that case
#: BETTER: the token vanishing fails here, and a count catches a token that is silently
#: duplicated as well. What a line number caught over and above that is nothing — a
#: paragraph moving between sections is not a defect. So the churn bought nothing.
#:
#: It is deliberately NOT self-updating. A count a script rewrites at commit time is a count
#: nobody is told has changed; this fires, and a human decides whether the document or the
#: expectation is wrong.
CITED_TOKENS = (
    ("docs/github-completeness.md", "ops/env.example", 2),
    ("docs/github-completeness.md", "ops/make-ingest-config", 4),
    ("docs/github-completeness.md", "ops/bin", 2),
    ("docs/release-notes.md", "backend/app/vision/categories.py", 1),
    # The pilot VM's public address, twice: once in the header's own deployment note and
    # once inside a dated historical record of what ran where.
    ("docs/release-notes.md", "20.219.133.103", 2),
    # The six-octet slice of an InfiniBand link address, in the same historical record.
    # SAC-157 round 3 pinned this and `GATES.md`'s copy of the address, both of which the
    # comment below had described with wrong line numbers — ":8 and :1591" while the tuple
    # above it said 1805, and ":399" for a line that was 694. Two of three wrong, in a
    # comment whose own subject is stale citations.
    ("docs/release-notes.md", "80:00:00:48:fe:80", 1),
    # `GATES.md` is on MUST_NOT_SHIP so no bundle rule sees it; that is a reason not to
    # strip the address, not a reason not to assert it.
    ("GATES.md", "20.219.133.103", 1),
)

EXPECTED_UNRESOLVABLE = {
    "backend/.env.production",
    "backend/app/vision/categories.py",
    "ops/bin",
    "ops/env.example",
    "ops/make-ingest-config",
    "ops/mediamtx.yml",
}

#: The site-specific literals still shipping, named so they are visible in CI rather than
#: quietly true. `docs/release-notes.md` holds TWO, not one — an earlier version of this
#: comment said "the one" and was wrong about its own subject:
#:
#:   * `20.219.133.103`, the pilot Azure VM's public address, twice;
#:   * `80:00:00:48:fe:80`, the six-octet slice of an InfiniBand link address, once.
#:
#: **No line numbers, by rule (SAC-161).** This comment once gave three — :8, :1591 and
#: :399 — while the tuple above it said 1805 for the second: two of the three wrong, in a
#: comment whose own subject is stale citations. Every release-notes line number shifts by
#: the length of each new dated section, so the tuple above now asserts the TOKEN and its
#: COUNT instead, and this comment describes what is there rather than where.
#:
#: Both are in a dated historical record of what ran where and what was measured. Editing
#: it would falsify the record, and that call belongs to whoever owns the release notes,
#: not to the packaging step. Every *script* default and example was fixed instead.
#:
#: `GATES.md` carries the same address for the same reason — it quotes a page an
#: acceptance run actually opened. It is on MUST_NOT_SHIP, so it never reaches a bundle and
#: this rule never sees it; it is named here so nobody concludes from a green run that the
#: repository is clean of the address. It is not. The bundle is. It IS asserted —
#: `("GATES.md", "20.219.133.103", 1)` above. The earlier version of this comment said
#: ":1423", corrected itself to ":1450" in the same breath, and then argued that GATES.md
#: gaining a section on every gate round was a reason to give no number at all.
#: **That conclusion was half right and the half it got wrong cost two days.** A drifting
#: fact IS a reason to assert it — but asserting the LINE is what churned, six times over.
#: Asserting the token and its count catches the deletion this cares about and survives
#: every section added above it (SAC-161).
#:
#: If this entry is ever emptied, delete it; the assertion is on the exact set, so leaving
#: a stale exemption behind fails too.
SITE_SPECIFIC_EXEMPTIONS = {"docs/release-notes.md"}

#: What the site-specific sweep reads. Text the far end could copy a literal out of;
#: `.onnx` weights would produce byte sequences that look like addresses and mean nothing.
TEXTUAL_SUFFIXES = {
    ".sh",
    ".ps1",
    ".md",
    ".yml",
    ".yaml",
    ".conf",
    ".py",
    ".ts",
    ".tsx",
    ".json",
}


# ──────────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────────
def sh_text() -> str:
    return SH.read_text(encoding="utf-8")


def ps1_text() -> str:
    return PS1.read_text(encoding="utf-8")


def run_package(
    *args: str, cwd: Path | None = None, script: Path = SH
) -> subprocess.CompletedProcess[str]:
    """Run the shipped packaging script. `PYTHONDONTWRITEBYTECODE` because these runs copy
    trees around and a stray `__pycache__` in a staging directory would be manifested."""
    return subprocess.run(  # noqa: S603
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
        cwd=str(cwd) if cwd else None,
        env={
            "PATH": os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "HOME": str(Path.home()),
        },
    )


#: `pwsh` if this host has it. PowerShell 7 runs on Linux and macOS, so the Windows twin
#: is executable nearly everywhere — and where it is not, the tests that need it skip
#: loudly rather than being quietly replaced by a weaker inspection.
PWSH = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(
    PWSH is None,
    reason="pwsh is not on PATH; ops/package.ps1 cannot be executed on this host",
)

#: The two packagers. Every test written against this tuple runs against both, which is
#: what "twins" has to mean if it is going to be checked.
TWINS = ("sh", pytest.param("ps1", marks=needs_pwsh))


def run_package_ps1(
    *args: str, cwd: Path | None = None, script: Path = PS1
) -> subprocess.CompletedProcess[str]:
    """Run the shipped PowerShell twin. Same signature and same minimal environment as
    `run_package`, so a test can be parametrised over the two of them."""
    assert PWSH, "run_package_ps1 called without pwsh; the caller should carry needs_pwsh"
    return subprocess.run(  # noqa: S603
        [PWSH, "-NoProfile", "-File", str(script), *args],
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
        cwd=str(cwd) if cwd else None,
        env={
            "PATH": os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "HOME": str(Path.home()),
        },
    )


def twin_verify(twin: str, target: Path | str) -> subprocess.CompletedProcess[str]:
    """`--verify DIR` on one twin, `-Verify DIR` on the other. The flags are spelled
    differently; what they have to detect is identical, which is the point.

    `Path | str`, not `Path`, and that is load-bearing: `str(Path("/a/b/")) == "/a/b"`, so a
    caller wanting to hand the script a trailing separator cannot route it through `Path`.
    A mutation of the trailing-slash fix SURVIVED against a version of this helper that took
    only `Path` — the test believed it was passing `bundle/` and was passing `bundle`."""
    arg = target if isinstance(target, str) else str(target)
    if twin == "sh":
        return run_package("--verify", arg)
    return run_package_ps1("-Verify", arg)


def twin_build(
    twin: str, out: Path, cwd: Path | None = None, script_dir: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Build a bundle with one twin, no tarball. `script_dir` points at a copy of `ops/`
    other than this repository's, for the throwaway-repository fixtures."""
    if twin == "sh":
        script = (script_dir / "package.sh") if script_dir else SH
        return run_package("--no-archive", "--out", str(out), cwd=cwd, script=script)
    script = (script_dir / "package.ps1") if script_dir else PS1
    return run_package_ps1("-NoArchive", "-Out", str(out), cwd=cwd, script=script)


def sole_bundle_dir(out: Path) -> Path:
    made = [q for q in out.iterdir() if q.is_dir()]
    assert len(made) == 1, f"expected one bundle directory in {out}, got {made}"
    return made[0]


def bundle_files(root: Path) -> set[str]:
    """Every file in a bundle, as forward-slashed paths relative to its root."""
    return {str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()}


def tf_manifest(tarball: Path) -> str:
    """The MANIFEST.txt from inside a tarball, without extracting the tarball."""
    import tarfile

    with tarfile.open(tarball, "r:gz") as tf:
        member = next(m for m in tf.getmembers() if m.name.endswith("/MANIFEST.txt"))
        handle = tf.extractfile(member)
        assert handle is not None
        return handle.read().decode("utf-8")


def manifest_lines(root: Path) -> list[str]:
    text = (root / "MANIFEST.txt").read_text(encoding="utf-8")
    return [
        line
        for line in text.split("\n")
        if line and not line.startswith("#") and not line.startswith("TOTAL ")
    ]


def extract_sh_array(name: str) -> list[str]:
    """The quoted entries of a bash array, in file order."""
    block = re.search(rf"^{name}=\(\n(.*?)^\)$", sh_text(), re.DOTALL | re.MULTILINE)
    assert block, f"ops/package.sh has no {name} array"
    return re.findall(r'^\s*"([^"]+)"', block.group(1), re.MULTILINE)


def extract_ps1_array(name: str) -> list[str]:
    """The quoted entries of a PowerShell array literal, in file order."""
    block = re.search(rf"^\${name} = @\(\n(.*?)^\)$", ps1_text(), re.DOTALL | re.MULTILINE)
    assert block, f"ops/package.ps1 has no ${name} array"
    return re.findall(r'^\s*"([^"]+)"', block.group(1), re.MULTILINE)


def sh_parser_flags() -> set[str]:
    """Every option token the argument parser handles, read from its `case "$1" in … esac`
    arms — the one place that decides what `ops/package.sh` accepts. This is the only way to
    check the OTHER direction of the `--help` drift: a flag the parser takes that no `usage()`
    line documents cannot be found by probing `--help`, because `--help` is exactly where it
    is missing. The catch-all `*)` and any non-flag arm are dropped."""
    block = re.search(
        r'while \[ \$# -gt 0 \]; do\n\s*case "\$1" in\n(.*?)^\s*esac',
        sh_text(),
        re.DOTALL | re.MULTILINE,
    )
    assert block, "ops/package.sh: could not find the option parser's case block"
    flags: set[str] = set()
    for arm in re.findall(r"^\s*([^\s)]+)\)", block.group(1), re.MULTILINE):
        flags.update(token for token in arm.split("|") if token.startswith("-"))
    return flags


# ──────────────────────────────────────────────────────────────────────────────────
# Fixtures — both of them run the real script
# ──────────────────────────────────────────────────────────────────────────────────
@pytest.fixture(scope="session")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One real bundle from this repository. `--no-archive`: the tarball adds a minute of
    gzip over 200 MB of weights and every assertion below is about the directory."""
    out = tmp_path_factory.mktemp("real-bundle")
    done = run_package("--no-archive", "--out", str(out))
    assert done.returncode == 0, done.stdout + done.stderr
    made = [p for p in out.iterdir() if p.is_dir()]
    assert len(made) == 1, f"expected one bundle directory, got {made}"
    return made[0]


@pytest.fixture(scope="session")
def ps1_bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The same repository, packaged by the PowerShell twin. A second 203 MB and a second
    pass of SHA-256 over the weights, and it buys the one assertion that cannot be reached
    any other way: that the two scripts produce the same file."""
    if PWSH is None:
        pytest.skip("pwsh is not on PATH; ops/package.ps1 cannot be executed on this host")
    out = tmp_path_factory.mktemp("ps1-bundle")
    done = run_package_ps1("-NoArchive", "-Out", str(out))
    assert done.returncode == 0, done.stdout + done.stderr
    return sole_bundle_dir(out)


@pytest.fixture(scope="session")
def tiny_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A throwaway git repository with the same shape as this one and **no tags**.

    No tags is the point of half of it: `git describe` fails outright with `No names found`
    unless `--always` is passed, and a packaging script that only works in a tagged tree
    fails on the first branch anybody cuts.
    """
    root = tmp_path_factory.mktemp("tiny-repo")
    for path, body in {
        "docker-compose.yml": "services: {}\n",
        ".env.example": "POSTGRES_PASSWORD=REPLACE_ME\n",
        "config/config.yaml": "model: {}\n",
        "backend/app/main.py": "print('hi')\n",
        "backend/tests/test_thing.py": "def test_x(): pass\n",
        "frontend/src/App.tsx": "export const App = () => null\n",
        "frontend/src/__tests__/App.test.tsx": "test('x', () => {})\n",
        "frontend/src/test-setup.ts": "// setup\n",
        "models/m.onnx": "not really a model\n",
        "models/m.meta.json": '{"0": "sack"}\n',
        "ops/mediamtx.template.yml": "paths: {}\n",
        "training/export.py": "MIN_IOU = 0.5\n",
        "training/data/huge.txt": "x" * 4096,
        "programs/brd.md": "# brd\n",
        "tools/analyse.py": "pass\n",
        "GATES.md": "# gates\n",
        ".gitignore": ".env\n",
        ".gitattributes": "* text=auto\n",
    }.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    (root / "ops").mkdir(exist_ok=True)
    # Both twins, so every refusal below can be demanded of both. `copy2` rather than
    # `copy`: `copy` does not carry the mode across, and ops/package.sh has to stay
    # executable for the same reason it does inside a bundle.
    shutil.copy2(SH, root / "ops" / "package.sh")
    shutil.copy2(PS1, root / "ops" / "package.ps1")

    git = [
        "git",
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=T",
        "-c",
        "commit.gpgsign=false",
    ]
    subprocess.run([*git, "init", "-q", "-b", "main"], cwd=root, check=True)  # noqa: S603
    subprocess.run([*git, "add", "-A"], cwd=root, check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-qm", "tiny"], cwd=root, check=True)  # noqa: S603
    tags = subprocess.run([*git, "tag"], cwd=root, capture_output=True, text=True, check=True)  # noqa: S603
    assert tags.stdout.strip() == "", "the tiny repo must have no tags; that is what it tests"
    return root


@pytest.fixture(scope="session")
def tiny_bundle(tiny_repo: Path) -> Path:
    done = run_package(
        "--no-archive",
        "--out",
        str(tiny_repo / "dist"),
        script=tiny_repo / "ops" / "package.sh",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    made = [p for p in (tiny_repo / "dist").iterdir() if p.is_dir()]
    assert len(made) == 1, made
    return made[0]


# ──────────────────────────────────────────────────────────────────────────────────
class TestTheBundleReallyLeavesTrainingOut:
    """The claim the whole exercise rests on, asserted against the artefact."""

    def test_no_training_path_exists_anywhere(self, bundle: Path) -> None:
        """Walked, not grepped for. `ops/install.md` §3b quotes `training/evaluate.py` in a
        shell command, so any text search over the bundle finds the word `training` in a
        bundle that is perfectly correct — and would keep finding it in one that shipped
        the whole pipeline."""
        offenders = [p for p in bundle.rglob("*") if "training" in p.relative_to(bundle).parts]
        assert offenders == [], offenders

    @pytest.mark.parametrize("path", MUST_NOT_SHIP)
    def test_nothing_that_should_be_left_out_is_in(self, bundle: Path, path: str) -> None:
        assert not (bundle / path).exists(), f"{path} is in the bundle and should not be"

    def test_the_bundle_is_a_small_fraction_of_the_checkout(self, bundle: Path) -> None:
        """Not a hard-coded 203 MB — that number moves with every model change and a test
        that has to be edited on every legitimate change gets edited without being read.
        The ratio is the property: this must stay an artefact you can email."""
        tracked = subprocess.run(  # noqa: S603
            ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        ).stdout.split("\0")
        tracked = [p for p in tracked if p]
        repo_bytes = sum((REPO_ROOT / p).stat().st_size for p in tracked)
        files = bundle_files(bundle)
        bundle_bytes = sum((bundle / p).stat().st_size for p in files)

        assert len(files) < len(tracked) * 0.10, f"{len(files)} of {len(tracked)} files"
        assert bundle_bytes < repo_bytes * 0.50, f"{bundle_bytes} of {repo_bytes} bytes"
        # And the other direction, so "excludes training/" cannot be satisfied by a bundle
        # that excludes almost everything and does not work.
        assert bundle_bytes > repo_bytes * 0.20, (
            f"{bundle_bytes} of {repo_bytes} bytes — that is too small to contain the models"
        )

    def test_no_shipped_python_file_reaches_outside_the_bundle(self, bundle: Path) -> None:
        """`backend/tests/test_export_parity.py` does `sys.path.insert(…/ "training")` and
        imports `training/export.py`. Shipping it without `training/` would give a suite
        that fails to COLLECT, which reads like a broken install rather than a missing
        directory — so the tests and the pipeline are left out together. This asserts the
        bundle carries nothing else with that habit."""
        offenders = [
            str(p.relative_to(bundle))
            for p in bundle.rglob("*.py")
            if "sys.path" in p.read_text(encoding="utf-8", errors="replace")
        ]
        assert offenders == [], offenders


class TestTheBundleHasWhatADeploymentNeeds:
    @pytest.mark.parametrize("path", MUST_SHIP)
    def test_the_essentials_ship(self, bundle: Path, path: str) -> None:
        assert (bundle / path).is_file(), f"{path} is missing from the bundle"

    def test_every_model_the_config_names_is_present_with_its_sidecar(self, bundle: Path) -> None:
        """The bug this prevents is not a missing model, it is a missing `.meta.json`.
        `app/vision/model_meta.py` reads `<weights>.meta.json` for the class map and
        `model_catalog.py` reads `<weights>.eval.json` for the measured accuracy — so a
        bundle of bare `.onnx` files starts, runs, and labels every box from the historical
        defaults instead of from the model in front of it. Read out of the config rather
        than hard-coded, so switching the active model cannot leave this test passing on
        the wrong file."""
        cfg = yaml.safe_load((bundle / "config" / "config.yaml").read_text(encoding="utf-8"))
        named = [cfg["model"]["active"]]
        named = [n for n in named if n and n != "auto"]
        assert named, "config/config.yaml names no model at all"
        for rel in named:
            weights = bundle / rel
            assert weights.is_file(), f"config names {rel} and the bundle does not have it"
            assert weights.stat().st_size > 1_000_000, f"{rel} is too small to be a model"
            assert weights.with_suffix(".meta.json").is_file(), f"{rel} has no .meta.json beside it"

    def test_the_migrations_and_their_ini_ship_together(self, bundle: Path) -> None:
        """`backend/Dockerfile` COPYs `alembic.ini` and `alembic/`. Either one alone gives
        an image that starts perfectly and fails `alembic upgrade head` — the step that
        creates every table — with a message about configuration."""
        assert (bundle / "backend" / "alembic.ini").is_file()
        versions = bundle / "backend" / "alembic" / "versions"
        assert versions.is_dir()
        assert list(versions.glob("*.py")), "no migration revisions in the bundle"

    def test_the_ops_scripts_are_still_executable(self, bundle: Path) -> None:
        """`cp` without `-p` drops the mode, and the first thing the far end types is
        `./ops/deploy.sh`. The failure is `Permission denied` on a file that is plainly
        there, which reads as a corrupt transfer."""
        for script in sorted((bundle / "ops").glob("*.sh")):
            assert script.stat().st_mode & 0o111, f"{script.name} is not executable in the bundle"

    def test_the_gpu_file_is_an_overlay_and_is_never_offered_alone(self, bundle: Path) -> None:
        """`docker-compose.gpu.yml` alone is invalid — `service "camera-workers" has neither
        an image nor a build context` — and that is correct: it carries only the device
        reservation. Every document has to use both `-f` flags, so a doc that mentions the
        gpu file without the base file next to it is telling somebody to run something that
        cannot work."""
        gpu = yaml.safe_load((bundle / "docker-compose.gpu.yml").read_text(encoding="utf-8"))
        for name, svc in gpu["services"].items():
            assert "image" not in svc and "build" not in svc, f"{name} is not overlay-shaped"
        doc = (bundle / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
        for line in doc.splitlines():
            if "docker-compose.gpu.yml" not in line or "docker compose" not in line:
                continue
            assert "-f docker-compose.yml" in line, (
                f"gpu file used without the base file: {line.strip()}"
            )


class TestNoSecretShipsAndNoneBecomesOptional:
    """Risk R-06: there is no authentication anywhere in this stack, so the credentials in
    `.env` are the only ones that exist. Packaging is a step that could quietly relax that.
    """

    def test_no_environment_file_and_no_rendered_ingest_config(self, bundle: Path) -> None:
        found = [
            f for f in bundle_files(bundle) if Path(f).name == ".env" or f == "ops/mediamtx.yml"
        ]
        assert found == [], found

    @pytest.mark.parametrize("var", REQUIRED_VARS)
    def test_every_secret_in_the_shipped_compose_file_is_still_required(
        self, bundle: Path, var: str
    ) -> None:
        """`${VAR:?…}` and never `${VAR:-…}` or a bare `${VAR}`. Asserted on the file that
        SHIPS, not on the repository's copy: the bundle is what gets deployed, and a
        packaging step that rewrote a compose file would be exactly how this regressed."""
        text = (bundle / "docker-compose.yml").read_text(encoding="utf-8")
        uses = re.findall(rf"\$\{{{var}(.{{0,2}})", text)
        assert uses, f"{var} is not interpolated in the shipped docker-compose.yml at all"
        for suffix in uses:
            assert suffix.startswith(":?"), (
                f"${{{var}{suffix}}} has a default or no failure message; a secret with a "
                "default is not a secret"
            )

    def test_the_shipped_env_example_still_has_no_real_value_in_it(self, bundle: Path) -> None:
        text = (bundle / ".env.example").read_text(encoding="utf-8")
        for var in PLACEHOLDER_VARS:
            match = re.search(rf"^{var}=(.*)$", text, re.MULTILINE)
            assert match, f"{var} is missing from the shipped .env.example"
            value = match.group(1)
            assert "REPLACE" in value.upper() or "CHANGE" in value.upper(), (
                f"{var} in the shipped .env.example is not a placeholder"
            )

    #: Every shape an env file takes in this repository, at the depths they actually occur.
    #: `.env` is the one docs/PACKAGING.md §4.3 tells an operator to create; the rest are
    #: what people write beside it — `.env.production`, `.env.staging`, `ops/.env.local`.
    ENV_PATHS = (".env", ".env.production", "backend/.env.production", "ops/deep/.env.local")

    @pytest.mark.parametrize("rel", ENV_PATHS)
    def test_every_env_file_shape_is_gitignored_and_not_merely_refused(self, rel: str) -> None:
        """The FIRST lock, and it was open. `.gitignore` said `.env` and nothing else, so
        `backend/.env.production` was not ignored at all — `git check-ignore` exited 1 on it
        and a plain `git add -A` swept it into the index with no `-f` and no warning. The
        packager's refusal is the second lock and is asserted separately; this one asserts
        that a credential file never becomes a tracked file in the first place, because once
        it is tracked every tool downstream of `git ls-files` has to remember to refuse it.
        """
        done = subprocess.run(  # noqa: S603
            ["git", "check-ignore", "-q", "--no-index", rel],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, (
            f"{rel} is NOT gitignored (git check-ignore exit {done.returncode}); a plain "
            "`git add -A` would track a live credential"
        )

    def test_the_env_template_is_still_visible_to_git(self) -> None:
        """The other side of widening `.gitignore`: `.env.example` is the one env file that
        MUST stay tracked, because it is the only thing in the bundle telling a deployer
        which variables exist. A pattern broad enough to catch `.env.production` is broad
        enough to swallow the template too, and nothing else here would notice."""
        done = subprocess.run(  # noqa: S603
            ["git", "check-ignore", "-q", "--no-index", ".env.example"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 1, ".env.example has become gitignored; the template must ship"
        tracked = subprocess.run(  # noqa: S603
            ["git", "ls-files", "--", ".env.example"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        assert tracked.stdout.strip() == ".env.example"

    def test_a_force_added_env_file_is_refused_rather_than_packaged(self, tiny_repo: Path) -> None:
        """`git ls-files` cannot see `.env` because it is gitignored — which is a property
        of a *configuration file somebody can change*. This is the second lock: a
        `git add -f .env` must stop the build, not ride along in the tarball. Arranged for
        real in the throwaway repo, because it cannot be arranged in this one."""
        env = tiny_repo / ".env"
        env.write_text("POSTGRES_PASSWORD=this-would-be-a-live-credential\n", encoding="utf-8")
        git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=T"]
        subprocess.run([*git, "add", "-f", ".env"], cwd=tiny_repo, check=True)  # noqa: S603
        try:
            done = run_package(
                "--no-archive",
                "--out",
                str(tiny_repo / "dist-secret"),
                script=tiny_repo / "ops" / "package.sh",
            )
            assert done.returncode != 0, "the build succeeded with a tracked .env in the tree"
            assert ".env" in done.stdout + done.stderr
            assert not (tiny_repo / "dist-secret").exists() or not list(
                (tiny_repo / "dist-secret").rglob(".env")
            ), "a .env reached the staging directory"
        finally:
            subprocess.run([*git, "rm", "-q", "--cached", ".env"], cwd=tiny_repo, check=True)  # noqa: S603
            env.unlink()

    def test_the_refusal_never_prints_the_credential_it_found(self, tiny_repo: Path) -> None:
        """A preflight that echoes the offending line puts a half-edited credential into a
        terminal, a CI log, and whatever scrollback somebody later pastes into a ticket."""
        env = tiny_repo / ".env"
        secret = "aVeryDistinctiveSecretValue"
        env.write_text(f"POSTGRES_PASSWORD={secret}\n", encoding="utf-8")
        git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=T"]
        subprocess.run([*git, "add", "-f", ".env"], cwd=tiny_repo, check=True)  # noqa: S603
        try:
            done = run_package(
                "--no-archive",
                "--out",
                str(tiny_repo / "dist-secret2"),
                script=tiny_repo / "ops" / "package.sh",
            )
            assert done.returncode != 0
            assert secret not in done.stdout + done.stderr
        finally:
            subprocess.run([*git, "rm", "-q", "--cached", ".env"], cwd=tiny_repo, check=True)  # noqa: S603
            env.unlink()


class TestTheManifestIsRealAndReproducible:
    def test_it_covers_every_file_in_the_bundle_exactly_once(self, bundle: Path) -> None:
        listed = [line.split("  ", 1)[1] for line in manifest_lines(bundle)]
        assert len(listed) == len(set(listed)), "a path is listed twice"
        assert set(listed) == bundle_files(bundle) - {"MANIFEST.txt"}

    def test_every_digest_is_the_real_digest(self, bundle: Path) -> None:
        """Recomputed here, in Python, rather than by re-running the script's own verifier:
        a manifest that agrees with the code that wrote it and with nothing else is not a
        check on anything."""
        import hashlib

        for line in manifest_lines(bundle):
            want, path = line.split("  ", 1)
            got = hashlib.sha256((bundle / path).read_bytes()).hexdigest()
            assert got == want, path

    def test_the_total_line_matches_the_lines_above_it(self, bundle: Path) -> None:
        import hashlib

        lines = manifest_lines(bundle)
        total = [
            ln
            for ln in (bundle / "MANIFEST.txt").read_text(encoding="utf-8").split("\n")
            if ln.startswith("TOTAL ")
        ]
        assert len(total) == 1, total
        match = re.fullmatch(r"TOTAL (\d+) files (\d+) bytes sha256=([0-9a-f]{64})", total[0])
        assert match, total[0]
        count, byte_total, digest = int(match.group(1)), int(match.group(2)), match.group(3)
        assert count == len(lines)
        assert byte_total == sum((bundle / ln.split("  ", 1)[1]).stat().st_size for ln in lines)
        assert digest == hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest()

    def test_it_is_lf_only_with_no_bom_and_sorted_bytewise(self, bundle: Path) -> None:
        """All three are how a PowerShell twin silently produces a different file: CRLF from
        `Set-Content`, a BOM from `Out-File`, and a culture-dependent `Sort-Object`."""
        raw = (bundle / "MANIFEST.txt").read_bytes()
        assert b"\r" not in raw, "CRLF in the manifest"
        assert not raw.startswith(b"\xef\xbb\xbf"), "BOM at the start of the manifest"
        listed = [line.split("  ", 1)[1] for line in manifest_lines(bundle)]
        assert listed == sorted(listed, key=lambda s: s.encode()), "not sorted bytewise"

    def test_the_version_file_carries_no_timestamp(self, bundle: Path) -> None:
        """A build date would change the manifest digest on every run, and a digest that
        always changes is not a check. Asserted as "no four-digit year and no clock time"
        rather than by listing the three allowed keys, because the failure to catch is
        somebody ADDING a line."""
        text = (bundle / "VERSION").read_text(encoding="utf-8")
        assert not re.search(r"\b(19|20)\d{2}\b", text), (
            f"VERSION looks like it has a date: {text!r}"
        )
        assert not re.search(r"\d{2}:\d{2}", text), f"VERSION looks like it has a time: {text!r}"
        assert re.fullmatch(r"version \S+\ncommit  \S+\nimages  (in|ex)cluded\n", text), repr(text)

    def test_two_runs_of_the_same_tree_produce_the_identical_manifest(
        self, tiny_repo: Path
    ) -> None:
        """The twin guarantee, tested on the .sh side by running it twice. If this script
        is not reproducible against itself, the .ps1 has nothing to be identical to."""
        first = run_package(
            "--no-archive",
            "--out",
            str(tiny_repo / "det-a"),
            script=tiny_repo / "ops" / "package.sh",
        )
        second = run_package(
            "--no-archive",
            "--out",
            str(tiny_repo / "det-b"),
            script=tiny_repo / "ops" / "package.sh",
        )
        assert first.returncode == 0, first.stdout + first.stderr
        assert second.returncode == 0, second.stdout + second.stderr
        a = next((tiny_repo / "det-a").iterdir()) / "MANIFEST.txt"
        b = next((tiny_repo / "det-b").iterdir()) / "MANIFEST.txt"
        assert a.read_bytes() == b.read_bytes()

    def test_a_tree_with_no_tags_still_gets_a_version(self, tiny_bundle: Path) -> None:
        """`git describe` without `--always` fails with `No names found` in an untagged
        repository, which is every repository until somebody cuts a release."""
        text = (tiny_bundle / "VERSION").read_text(encoding="utf-8")
        version = re.search(r"^version (\S+)$", text, re.MULTILINE)
        assert version, text
        assert version.group(1) not in ("", "unknown"), text
        assert re.fullmatch(r"[0-9a-f]{7,40}", version.group(1)), (
            f"expected a bare commit in an untagged tree, got {version.group(1)!r}"
        )


class TestVerifyActuallyDetectsDamage:
    """`--verify` is what the far end runs, and it is the only reason publishing the digest
    is worth anything. Each case damages a real copy and asserts a non-zero exit — a
    verifier that returns 0 on everything would pass every "it verifies" test ever written.

    Every case runs against BOTH twins. The `.ps1` verifier used to print success over a
    manifest two lines shorter than the bundle it had just written, which is the single
    worst thing a verifier can do, and no test in this file was in a position to notice.
    """

    @staticmethod
    def _copy(bundle: Path, tmp_path: Path) -> Path:
        # The models are 200 MB and irrelevant to tamper detection; a lightweight copy
        # keeps the negative cases from costing a gigabyte of I/O per twin.
        dest = tmp_path / bundle.name
        dest.mkdir()
        keep = [ln.split("  ", 1)[1] for ln in manifest_lines(bundle) if not ln.endswith(".onnx")]
        drop = [ln for ln in manifest_lines(bundle) if ln.endswith(".onnx")]
        for rel in keep:
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bundle / rel, dest / rel)
        # Rewrite the manifest for the reduced copy, with a correct TOTAL, so the copy is a
        # VALID bundle before it is damaged. Otherwise every case below would pass for the
        # wrong reason.
        import hashlib

        lines = [ln for ln in manifest_lines(bundle) if ln not in drop]
        body = "\n".join(lines) + "\n"
        total_bytes = sum((dest / ln.split("  ", 1)[1]).stat().st_size for ln in lines)
        header = (bundle / "MANIFEST.txt").read_text(encoding="utf-8").split("\n")[:3]
        (dest / "MANIFEST.txt").write_text(
            "\n".join(header)
            + "\n"
            + body
            + f"TOTAL {len(lines)} files {total_bytes} bytes "
            + f"sha256={hashlib.sha256(body.encode()).hexdigest()}\n",
            encoding="utf-8",
        )
        return dest

    @staticmethod
    def _shorten(copy: Path, victim: str) -> None:
        """Delete one line from the manifest, leave the file where it is, and rewrite TOTAL
        so the manifest is internally consistent. This is the exact shape ops/package.ps1
        used to ship: a short manifest that adds up, over a complete bundle. Only a check
        that walks the bundle can see it."""
        import hashlib

        manifest = copy / "MANIFEST.txt"
        text = manifest.read_text(encoding="utf-8")
        header = [ln for ln in text.split("\n") if ln.startswith("#")]
        body = manifest_lines(copy)
        kept = [ln for ln in body if not ln.endswith("  " + victim)]
        assert len(kept) == len(body) - 1, f"wanted to drop exactly one line for {victim}"
        joined = "\n".join(kept) + "\n"
        total_bytes = sum((copy / ln.split("  ", 1)[1]).stat().st_size for ln in kept)
        manifest.write_text(
            "\n".join(header)
            + "\n"
            + joined
            + f"TOTAL {len(kept)} files {total_bytes} bytes "
            + f"sha256={hashlib.sha256(joined.encode()).hexdigest()}\n",
            encoding="utf-8",
        )
        assert (copy / victim).exists(), "the file must still be on disk; that is the point"

    @pytest.mark.parametrize("twin", TWINS)
    def test_an_untouched_copy_verifies(self, twin: str, bundle: Path, tmp_path: Path) -> None:
        copy = self._copy(bundle, tmp_path)
        done = twin_verify(twin, copy)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "verified" in done.stdout

    @pytest.mark.parametrize("twin", TWINS)
    def test_a_changed_byte_is_caught(self, twin: str, bundle: Path, tmp_path: Path) -> None:
        copy = self._copy(bundle, tmp_path)
        victim = copy / "ops" / "nginx.conf"
        victim.write_bytes(victim.read_bytes() + b"\n# one added comment\n")
        done = twin_verify(twin, copy)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "CHANGED" in done.stdout + done.stderr

    @pytest.mark.parametrize("twin", TWINS)
    def test_a_deleted_file_is_caught(self, twin: str, bundle: Path, tmp_path: Path) -> None:
        copy = self._copy(bundle, tmp_path)
        (copy / "ops" / "nginx.conf").unlink()
        done = twin_verify(twin, copy)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "MISSING" in done.stdout + done.stderr

    @pytest.mark.parametrize("twin", TWINS)
    def test_deleting_a_line_from_the_manifest_is_caught(
        self, twin: str, bundle: Path, tmp_path: Path
    ) -> None:
        """The case a per-file loop cannot see. Remove the nginx.conf line AND the file and
        every remaining digest still matches perfectly; only the re-derived TOTAL notices
        that anything is gone."""
        copy = self._copy(bundle, tmp_path)
        manifest = copy / "MANIFEST.txt"
        kept = [
            ln
            for ln in manifest.read_text(encoding="utf-8").split("\n")
            if "ops/nginx.conf" not in ln
        ]
        manifest.write_text("\n".join(kept), encoding="utf-8")
        (copy / "ops" / "nginx.conf").unlink()
        done = twin_verify(twin, copy)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "TOTAL line" in done.stdout + done.stderr

    @pytest.mark.parametrize("twin", TWINS)
    def test_an_added_file_is_caught(self, twin: str, bundle: Path, tmp_path: Path) -> None:
        """The other direction, which used to pass silently on both twins. A file that
        arrived in a transfer and is in nobody's manifest is unaccounted for, and `--verify`
        is the only thing between it and a deployment."""
        copy = self._copy(bundle, tmp_path)
        (copy / "ops" / "extra-thing.conf").write_text("who put this here\n", encoding="utf-8")
        done = twin_verify(twin, copy)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "UNLISTED ops/extra-thing.conf" in done.stdout + done.stderr

    @pytest.mark.parametrize("twin", TWINS)
    def test_a_short_manifest_over_a_complete_bundle_is_caught(
        self, twin: str, bundle: Path, tmp_path: Path
    ) -> None:
        """The blocker this whole class exists for. `ops/package.ps1` wrote a manifest two
        lines short of the bundle beside it and this function printed success over it — so a
        `.ps1`-built bundle could never have detected that `.env.example` arrived damaged.
        The manifest here is deliberately SELF-CONSISTENT: correct TOTAL, every listed digest
        right. Only the bundle-side sweep can tell it is short."""
        copy = self._copy(bundle, tmp_path)
        self._shorten(copy, ".env.example")
        done = twin_verify(twin, copy)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "UNLISTED .env.example" in done.stdout + done.stderr

    @pytest.mark.parametrize("twin", TWINS)
    @pytest.mark.parametrize("kind", ["file", "directory"])
    def test_an_added_symlink_is_caught(
        self, twin: str, kind: str, bundle: Path, tmp_path: Path
    ) -> None:
        """A symlink is a file the manifest does not name, and `find . -type f` walks straight
        past one. Measured before the fix, on the same extracted directory: `.sh` said
        "189 files verified" and exited 0 while `.ps1` said `UNLISTED` and exited 1 — so the
        documented far-end step, the one a stranger runs on the Linux target, declared a
        bundle complete with an unaccounted pointer out of it. The directory case is here
        because fixing only the file case swapped the disagreement round the other way:
        `find \\( -type f -o -type l \\)` sees a symlinked directory and `Get-ChildItem -File`
        does not.
        """
        copy = self._copy(bundle, tmp_path)
        target = "/etc/hostname" if kind == "file" else "/etc"
        (copy / "leaked-pointer").symlink_to(target)
        done = twin_verify(twin, copy)
        out = done.stdout + done.stderr
        assert done.returncode != 0, f"{twin} verified a bundle with a {kind} symlink in it:\n{out}"
        assert "UNLISTED leaked-pointer" in out, (
            f"{twin} exited {done.returncode} but not because of the symlink:\n{out}"
        )

    @pytest.mark.parametrize("twin", TWINS)
    def test_a_manifested_file_that_became_a_symlink_to_the_right_bytes_is_accepted(
        self, twin: str, bundle: Path, tmp_path: Path
    ) -> None:
        """The other direction of the same change, and the reason it is not simply "refuse all
        symlinks": what the manifest promises is CONTENT. A manifested path replaced by a
        symlink whose target holds exactly the right bytes has arrived intact, and both twins
        must say so — otherwise widening the sweep turns a working transfer over a filesystem
        that de-duplicates into a false alarm at the far end."""
        copy = self._copy(bundle, tmp_path)
        victim = copy / "ops" / "nginx.conf"
        elsewhere = tmp_path / "nginx.conf.real"
        shutil.copy2(victim, elsewhere)
        victim.unlink()
        victim.symlink_to(elsewhere)
        done = twin_verify(twin, copy)
        assert done.returncode == 0, (
            f"{twin} called a symlink to the correct bytes damage:\n{done.stdout}{done.stderr}"
        )

    @pytest.mark.parametrize("twin", TWINS)
    def test_a_trailing_slash_on_the_target_is_not_damage(
        self, twin: str, bundle: Path, tmp_path: Path
    ) -> None:
        """`./ops/package.sh --verify dist/sackcount-abc1234/` is what tab-completion types.
        The `.ps1` cut every relative path with `Substring($rootFull.Length + 1)` against a
        root that had kept its trailing separator, shifted all 189 of them left by one
        character, and reported every single one UNLISTED — exit 1, "do not deploy this copy",
        over a bundle that was perfectly intact. The `.sh` took the same argument without
        complaint, so this was a third twin disagreement about one directory, and the person
        it lands on is the stranger at the far end who re-transfers 169 MB and gets the
        identical answer."""
        copy = self._copy(bundle, tmp_path)
        done = twin_verify(twin, f"{copy}/")
        out = done.stdout + done.stderr
        assert done.returncode == 0, f"{twin} failed on a trailing slash:\n{out}"
        assert "UNLISTED" not in out, f"{twin} reported phantom unlisted files:\n{out}"

    @pytest.mark.parametrize("twin", TWINS)
    @pytest.mark.parametrize("rel", [".env", "backend/.env.production", "ops/mediamtx.yml"])
    def test_a_file_the_packager_refuses_to_ship_is_not_called_damage(
        self, twin: str, rel: str, bundle: Path, tmp_path: Path
    ) -> None:
        """The bundle-side sweep must not turn `--verify` into a nuisance. An operator who
        has done docs/PACKAGING.md §4.3 has a `.env` in the bundle directory and a rendered
        `ops/mediamtx.yml` beside it. Neither can have arrived in a bundle — the packager
        refuses to put them in one — so neither is a damaged transfer.

        `backend/.env.production` is the case that matters now: the --verify side already
        forgave it while the build side happily PACKAGED it, which is how one tree produced a
        bundle with a live credential in it and a manifest that blessed the credential. The
        two sides read one list, and this is that list seen from the verify end."""
        copy = self._copy(bundle, tmp_path)
        victim = copy / rel
        victim.parent.mkdir(parents=True, exist_ok=True)
        victim.write_text("POSTGRES_PASSWORD=whatever-they-typed\n", encoding="utf-8")
        done = twin_verify(twin, copy)
        assert done.returncode == 0, (
            f"{twin} called {rel} damage; the build side refuses to ship it, so it cannot "
            f"have arrived in a bundle:\n{done.stdout}{done.stderr}"
        )

    @pytest.mark.parametrize("twin", TWINS)
    def test_pointing_it_at_the_wrong_directory_says_so(
        self, twin: str, bundle: Path, tmp_path: Path
    ) -> None:
        done = twin_verify(twin, tmp_path)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "not an extracted bundle" in done.stdout + done.stderr


@needs_pwsh
class TestTheTwoPackagersAgree:
    """The byte-identical-manifest guarantee, checked by building the bundle twice — once
    with each twin — and diffing what came out. This is the whole claim, and until pwsh was
    put on the PATH nothing in this repository was in a position to check it.

    What it caught the first time it ran: 189 files from `ops/package.sh` against 187 from
    `ops/package.ps1`, missing `.env.example` and `frontend/.dockerignore`, because
    `Get-ChildItem -File -Recurse` has no `-Force` and .NET calls a dot-prefixed name hidden
    on Unix. Two different manifests, two different digests, and every inspection test in
    this file green.
    """

    def test_the_manifests_are_byte_identical(self, bundle: Path, ps1_bundle: Path) -> None:
        """Byte-for-byte, not line-set-equal. Line order, the two-space separator, digest
        case, LF endings and the absence of a BOM are all inside this one comparison, and
        each of them was a separate inspection test that could be satisfied by a comment."""
        sh_bytes = (bundle / "MANIFEST.txt").read_bytes()
        ps1_bytes = (ps1_bundle / "MANIFEST.txt").read_bytes()
        if sh_bytes != ps1_bytes:
            sh_only = sorted(set(manifest_lines(bundle)) - set(manifest_lines(ps1_bundle)))
            ps1_only = sorted(set(manifest_lines(ps1_bundle)) - set(manifest_lines(bundle)))
            raise AssertionError(
                "the two packagers wrote different manifests.\n"
                f"  .sh  : {len(manifest_lines(bundle))} lines\n"
                f"  .ps1 : {len(manifest_lines(ps1_bundle))} lines\n"
                f"  only in .sh  : {sh_only[:10]}\n"
                f"  only in .ps1 : {ps1_only[:10]}"
            )

    def test_they_stage_the_same_files(self, bundle: Path, ps1_bundle: Path) -> None:
        """Separately from the manifest, because a manifest can agree with another manifest
        while both are short of the bundle they describe. This compares the trees."""
        assert bundle_files(bundle) == bundle_files(ps1_bundle)

    def test_the_manifest_covers_every_file_in_both_bundles(
        self, bundle: Path, ps1_bundle: Path
    ) -> None:
        """The assertion that fails on the original `.ps1`: 190 files staged, 187 manifested.
        A manifest short of its own bundle is a bundle whose missing pieces are permanently
        unverifiable at the far end."""
        for root, which in ((bundle, ".sh"), (ps1_bundle, ".ps1")):
            listed = {ln.split("  ", 1)[1] for ln in manifest_lines(root)}
            on_disk = bundle_files(root) - {"MANIFEST.txt"}
            assert listed == on_disk, f"{which}: manifest and bundle disagree"

    def test_the_version_files_are_byte_identical(self, bundle: Path, ps1_bundle: Path) -> None:
        """Both twins ask git the same question and write the same three lines. Asserted on
        the two files rather than on two source strings, so a difference in how either one
        parses `git describe` output shows up here."""
        assert (bundle / "VERSION").read_bytes() == (ps1_bundle / "VERSION").read_bytes()

    def test_the_deny_lists_select_the_same_files(self, bundle: Path, ps1_bundle: Path) -> None:
        """Run, not read. Both bundles are compared against this repository's real
        `git ls-files` output with each script's own deny list lifted out and applied. A list
        that matches by text but selects differently — a prefix missing its trailing slash —
        fails here, and so does a list that matches but is applied differently."""
        tracked = [
            q
            for q in subprocess.run(  # noqa: S603
                ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
            ).stdout.split("\0")
            if q
        ]

        def select(dirs: list[str], files: list[str]) -> set[str]:
            return {q for q in tracked if not any(q.startswith(d) for d in dirs) and q not in files}

        by_sh = select(extract_sh_array("EXCLUDE_DIRS"), extract_sh_array("EXCLUDE_FILES"))
        by_ps1 = select(extract_ps1_array("ExcludeDirs"), extract_ps1_array("ExcludeFiles"))
        assert by_sh == by_ps1
        # VERSION and MANIFEST.txt are written by the script, not selected from the tree.
        assert by_sh == bundle_files(bundle) - {"VERSION", "MANIFEST.txt"}
        assert by_sh == bundle_files(ps1_bundle) - {"VERSION", "MANIFEST.txt"}

    def test_both_print_the_same_image_list_and_the_same_mode(self) -> None:
        """The image list and the mode banner, taken from each script's OWN OUTPUT rather
        than from its source. A mode the operator cannot tell they are in is the reason a
        bundle reaches an air-gapped machine with nothing in it, and a list that drifted
        between the twins is a bundle that is complete on one platform only."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            sh_out = twin_build("sh", Path(tmp) / "sh")
            ps1_out = twin_build("ps1", Path(tmp) / "ps1")
        assert sh_out.returncode == 0, sh_out.stdout + sh_out.stderr
        assert ps1_out.returncode == 0, ps1_out.stdout + ps1_out.stderr

        def pulled(text: str) -> list[str]:
            return sorted(re.findall(r"^\s+(\S+)\s+\(pulled\)$", text, re.MULTILINE))

        assert pulled(sh_out.stdout) == pulled(ps1_out.stdout) != []
        assert "MODE: --no-images (the default)." in sh_out.stdout
        assert "MODE: -NoImages (the default)." in ps1_out.stdout

    #: Every depth an env file occurs at. The top-level `.env` is the one the old test
    #: arranged, and it is why this survived: `refuse_secrets` matched `.env`, `*/.env` and
    #: `.env.*` but NOT `*/.env.*`, so the only shape it missed was the one no test wrote.
    ENV_DEPTHS = (".env", "backend/.env.production", "ops/deep/nested/.env.local")

    @pytest.mark.parametrize("rel", ENV_DEPTHS)
    def test_both_refuse_an_env_file_at_any_depth(self, tiny_repo: Path, rel: str) -> None:
        """Run on both twins, in a throwaway repository, with a real credential in a real
        tracked env file at three different depths.

        `backend/.env.production` is the blocker this round. Measured on one tree before the
        fix: the `.sh` exited **0** with the file staged, written into `MANIFEST.txt`, and
        `--verify`-blessed with the credential inside it, while the `.ps1` exited **1** and
        refused. Three things were wrong at once — a credential left in a tarball, the
        manifest vouched for it so every signal the operator had said the bundle was clean,
        and the twins selected different files from one tree, which made the byte-identical
        guarantee silently conditional on the tree containing no env file.

        The assertion is the refusal's own sentence, naming the path. "Non-zero exit" is not
        enough and this file has been bitten by that before: a script that crashes for an
        unrelated reason also exits non-zero, and a test that accepts it passes on the crash
        instead of on the refusal. So the crash shapes are asserted absent too.
        """
        secret = "hunter2-do-not-print-me"  # noqa: S105
        env = tiny_repo / rel
        env.parent.mkdir(parents=True, exist_ok=True)
        env.write_text(f"POSTGRES_PASSWORD={secret}\n", encoding="utf-8")
        git = [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run([*git, "add", "-f", rel], cwd=tiny_repo, check=True)  # noqa: S603
        try:
            for twin in ("sh", "ps1"):
                out_dir = tiny_repo / f"dist-env-{rel.replace('/', '_')}-{twin}"
                done = twin_build(twin, out_dir, cwd=tiny_repo, script_dir=tiny_repo / "ops")
                out = done.stdout + done.stderr
                assert done.returncode != 0, f"{twin} packaged {rel}:\n{out}"
                assert (
                    f"refusing to package {rel}: it is an environment file and may hold "
                    "live credentials"
                ) in out, (
                    f"{twin} exited {done.returncode}, but not because of the credential in "
                    f"{rel}:\n{out}"
                )
                assert secret not in out, f"{twin} printed the credential it found:\n{out}"
                for crash in (
                    "syntax error",
                    "cannot statx",
                    "No such file or directory",
                    "Cannot find path",
                ):
                    assert crash not in out, (
                        f"{twin} did not refuse cleanly; it crashed with {crash!r}:\n{out}"
                    )
                staged = list(out_dir.rglob(Path(rel).name)) if out_dir.exists() else []
                assert staged == [], f"{twin} staged {rel} anyway: {staged}"
        finally:
            subprocess.run([*git, "rm", "-q", "--cached", rel], cwd=tiny_repo, check=True)  # noqa: S603
            env.unlink()

    #: The one list, seen from the BUILD end. `True` means the packager must refuse to put
    #: this path in a bundle; `False` means it is ordinary content and must ship.
    ONE_LIST = (
        (".env", True),
        ("backend/.env.production", True),
        ("ops/mediamtx.yml", True),
        ("backend/notes.txt", False),
    )

    @pytest.mark.parametrize(("rel", "refused"), ONE_LIST)
    def test_the_build_side_refuses_exactly_what_the_verify_side_forgives(
        self, tiny_repo: Path, tiny_bundle: Path, tmp_path: Path, rel: str, refused: bool
    ) -> None:
        """The two halves of `secret_kind` / `Get-SecretKind`, checked against each other by
        RUNNING them rather than by reading them.

        This is the property that was false. `is_local_edit` on the --verify side listed
        `*/.env.*` and `refuse_secrets` on the build side did not, under a comment saying
        they were one list — the third time in this project two lists have claimed to be one
        and were not. A comment cannot hold that invariant and neither can a test that reads
        the source, because the two blocks read identically at a glance. So each path is put
        in front of both ends and the answers are required to be each other's mirror: a path
        the packager refuses to ship is a path `--verify` must forgive finding, and a path
        the packager ships is a path `--verify` must report when it is unmanifested.
        """
        git = [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "-c",
            "commit.gpgsign=false",
        ]
        # ── the build end ──────────────────────────────────────────────────────────
        tracked = tiny_repo / rel
        tracked.parent.mkdir(parents=True, exist_ok=True)
        tracked.write_text("POSTGRES_PASSWORD=live-credential\n", encoding="utf-8")
        subprocess.run([*git, "add", "-f", rel], cwd=tiny_repo, check=True)  # noqa: S603
        try:
            for twin in ("sh", "ps1"):
                out_dir = tiny_repo / f"dist-one-{rel.replace('/', '_')}-{twin}"
                done = twin_build(twin, out_dir, cwd=tiny_repo, script_dir=tiny_repo / "ops")
                out = done.stdout + done.stderr
                if refused:
                    assert done.returncode != 0, f"{twin} built a bundle containing {rel}:\n{out}"
                    assert f"refusing to package {rel}" in out, f"{twin}: {out}"
                else:
                    assert done.returncode == 0, f"{twin} refused ordinary content {rel}:\n{out}"
                    assert (sole_bundle_dir(out_dir) / rel).exists(), f"{twin} dropped {rel}"
        finally:
            subprocess.run([*git, "rm", "-q", "--cached", rel], cwd=tiny_repo, check=True)  # noqa: S603
            tracked.unlink()

        # ── the --verify end, same path, same expectation mirrored ────────────────
        copy = tmp_path / tiny_bundle.name
        shutil.copytree(tiny_bundle, copy)
        planted = copy / rel
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_text("POSTGRES_PASSWORD=live-credential\n", encoding="utf-8")
        for twin in ("sh", "ps1"):
            done = twin_verify(twin, copy)
            out = done.stdout + done.stderr
            if refused:
                assert done.returncode == 0, (
                    f"{twin} --verify called {rel} damage, but the build side refuses to ship "
                    f"it, so it cannot have arrived in a bundle:\n{out}"
                )
            else:
                assert done.returncode != 0, (
                    f"{twin} --verify ignored an unmanifested {rel}; only paths the packager "
                    f"REFUSES may be forgiven:\n{out}"
                )
                assert f"UNLISTED {rel}" in out, f"{twin}: {out}"

    def test_both_ship_a_tracked_path_whose_first_character_is_culture_ignorable(
        self, tiny_repo: Path
    ) -> None:
        """Selection decided which files ship using culture-sensitive comparisons, while every
        SORT in the `.ps1` was carefully Ordinal. Measured in `pwsh` on this host, with
        U+00AD SOFT HYPHEN in front of the path:

            $p.StartsWith("training/")                              -> True   (CurrentCulture)
            $p.StartsWith("training/", [StringComparison]::Ordinal) -> False
            $p -ceq ".env"  with a soft hyphen in front of $p       -> True   (!)
            bash: case "$p" in "training/"*)                        -> no match

        `-ceq` is case-sensitive but STILL linguistic, so the fix is not "use -ceq"; it is
        Ordinal on every path comparison. Demonstrated end to end before the fix, on one
        throwaway tree containing a directory named U+00AD + "training": the `.sh` wrote 12
        manifest lines, the `.ps1` wrote 11, and `cmp` exited 1. Two manifests from one tree
        is exactly the guarantee this branch exists to make true.
        """
        soft = "\u00ad"
        # Two ignorable-prefixed paths, one for each kind of comparison selection makes.
        #   {soft}training/x.py exercises `OrdStarts $path "training/"` (Test-Excluded): a
        #       culture-sensitive `StartsWith` treats the prefix as absent and EXCLUDES it.
        #   {soft}.env          exercises `OrdEq $leaf ".env"` (Get-SecretKind): a
        #       culture-sensitive `-ceq` treats the prefix as absent and REFUSES it, so the
        #       `.ps1` dies while the byte-comparing `.sh` ships it. Its sibling site,
        #       `OrdStarts $leaf ".env."`, was already covered; this exact-`.env` OrdEq site
        #       was not, and a mutation of it to `-ceq` survived every packaging test.
        # Both paths must reach BOTH bundles, and the two manifests must stay byte-identical.
        added = {f"{soft}training/x.py": "x = 1\n", f"{soft}.env": "PLACEHOLDER=x\n"}
        for name, body in added.items():
            target = tiny_repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        git = [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run([*git, "add", "-f", *added], cwd=tiny_repo, check=True)  # noqa: S603
        try:
            manifests: dict[str, bytes] = {}
            for twin in ("sh", "ps1"):
                out_dir = tiny_repo / f"dist-ordinal-{twin}"
                done = twin_build(twin, out_dir, cwd=tiny_repo, script_dir=tiny_repo / "ops")
                assert done.returncode == 0, done.stdout + done.stderr
                manifests[twin] = (sole_bundle_dir(out_dir) / "MANIFEST.txt").read_bytes()
            assert manifests["sh"] == manifests["ps1"], (
                "the twins disagree about a tree containing an ignorable character; one of "
                "them is comparing paths linguistically instead of by byte"
            )
            for name in added:
                assert name.encode("utf-8") in manifests["sh"], (
                    f"{name!r} reached neither bundle — both twins excluded it, which would "
                    "make them agree for the wrong reason and hide the defect this test is for"
                )
        finally:
            for name in added:
                subprocess.run([*git, "rm", "-q", "--cached", name], cwd=tiny_repo, check=True)  # noqa: S603
                (tiny_repo / name).unlink()

    def test_both_refuse_a_tracked_path_with_a_newline(self, tiny_repo: Path) -> None:
        """The one shape the twins cannot both read: the `.sh` handles NUL-delimited records
        and the `.ps1` reads git's line-oriented output, so the same tree would produce two
        different manifests and the byte-identity guarantee would be quietly false.

        Both must refuse, and both must refuse ON PURPOSE. Not `"newline" in out`: a
        mutation run found that assertion passing with the `.sh` guard REMOVED — downgrade
        the `die` to a warning, the path splits in two, `stat` fails on the fragment and the
        byte total becomes a bash arithmetic syntax error, which exits non-zero while still
        printing the word "newline". So the refusal's own sentence is asserted, and so is
        the absence of every crash the missing guard produces on either twin.

        The predecessor of this test ran the `.sh` only, while its name said "both twins".
        The `.ps1` guard was dead — it compared two element counts that PowerShell had
        already made equal by splitting native output on newlines — and this test is what
        found it.
        """
        bad = tiny_repo / "we\nird.txt"
        bad.write_text("x\n", encoding="utf-8")
        git = [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run([*git, "add", "-f", "we\nird.txt"], cwd=tiny_repo, check=True)  # noqa: S603
        try:
            for twin in ("sh", "ps1"):
                done = twin_build(
                    twin,
                    tiny_repo / f"dist-nl-{twin}",
                    cwd=tiny_repo,
                    script_dir=tiny_repo / "ops",
                )
                out = done.stdout + done.stderr
                assert done.returncode != 0, f"{twin} accepted a newline path: {out}"
                assert "a tracked path contains a newline" in out, f"{twin}: {out}"
                for crash in (
                    "syntax error",
                    "cannot statx",
                    "No such file or directory",
                    "Cannot find path",  # what the .ps1 crashes with when the guard is dead
                ):
                    assert crash not in out, (
                        f"{twin} did not refuse cleanly; the run crashed with {crash!r}:\n{out}"
                    )
        finally:
            subprocess.run([*git, "rm", "-q", "--cached", "we\nird.txt"], cwd=tiny_repo, check=True)  # noqa: S603
            bad.unlink()


class TestTheTwinsAgreeWhereItCannotBeRun:
    """What is left of inspection, and why each one is still inspection.

    Everything else in `TestTheTwinsAgree` has been replaced by `TestTheTwoPackagersAgree`,
    which runs both scripts and diffs the manifests. These three cannot be replaced on this
    host, and each says what machine it would take.
    """

    def test_the_deny_lists_are_the_same_lists_in_the_same_order(self) -> None:
        """Not a behavioural claim — `test_the_deny_lists_select_the_same_files` covers the
        behaviour by running it. This asserts a property of the SOURCE, deliberately: the two
        files are read side by side by whoever changes one, and a reordered list is a diff
        nobody can check at a glance. There is no artefact this could be read off."""
        assert extract_sh_array("EXCLUDE_DIRS") == extract_ps1_array("ExcludeDirs")
        assert extract_sh_array("EXCLUDE_FILES") == extract_ps1_array("ExcludeFiles")
        assert extract_sh_array("BUNDLED_IMAGES") == extract_ps1_array("BundledImages")

    def test_the_two_headers_describe_the_same_secret_rule(self) -> None:
        """The `WHAT IS NOT IN HERE` headers are prose, and no executed comparison can pin
        prose — which is how they drifted, and how this ticket started. The `.ps1` header
        once said only "`.env` is gitignored" and named `Deny-Secrets`, the build-side
        caller, while the `.sh` said "`.env` and `.env.*` … at every depth" and named
        `secret_kind`, the shared list itself. A reader checking one twin against the other
        met two different rules over code that was already byte-identical. Both headers must
        state the depth rule and name the one function that IS the whole of the list, or they
        can disagree again in prose while the manifests stay equal.

        There is no artefact this reads off; it is inspection, and it stays in this class."""
        sh_header = re.match(r"(?:#.*\n)+", sh_text())
        ps1_header = re.search(r"<#(.*?)#>", ps1_text(), re.DOTALL)
        assert sh_header and ps1_header, "a twin's header block could not be located"
        for text, listname in (
            (sh_header.group(0), "secret_kind"),
            (ps1_header.group(1), "Get-SecretKind"),
        ):
            assert "`.env` and `.env.*`" in text, f"{listname}: header dropped the `.env.*` rule"
            assert "at every depth" in text, f"{listname}: header dropped 'at every depth'"
            assert listname in text, f"header no longer names its shared list {listname}"

    def test_the_powershell_side_defeats_the_defaults_that_only_bite_on_windows(self) -> None:
        """Three PowerShell defaults that produce a *different file* — but only on a machine
        this is not. `Set-Content` and `Out-File` write CRLF and a BOM **on Windows**; on
        Linux they write LF and no BOM, so a manifest built here with them would be
        byte-correct and the executed comparison would pass. Asserting the constructs is the
        only check available until this suite runs on Windows.

        The comment block is cut out first: every construct banned here is NAMED in the
        script's `<# … #>` header, which is where the reason for banning it lives, so a plain
        `not in` over the whole file asserts the opposite of what it means.
        """
        ps1 = ps1_text()
        body = re.sub(r"<#.*?#>", "", ps1, flags=re.DOTALL)
        code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
        assert "Get-FileHash" in code, "the comment stripper removed the code as well"
        assert "New-Object System.Text.UTF8Encoding($false)" in ps1
        assert "[System.IO.File]::WriteAllText($path, $text, $Utf8NoBom)" in ps1
        assert "Out-File" not in code, "Out-File writes a BOM on Windows"
        assert "Set-Content" not in code, "Set-Content writes a BOM and CRLF on Windows"
        assert "`r`n" not in code, "a CRLF escape in the PowerShell twin"

    def test_both_sides_sort_bytewise_and_not_by_the_host_locale(self) -> None:
        """`Sort-Object` is culture-dependent and `sort` without `LC_ALL=C` follows the
        locale — and the order only DIFFERS in a locale whose collation is not C. This host
        has three locales, all of them C or POSIX (`locale -a`), so there is no way to build
        two bundles here that would disagree. Inspection until then."""
        assert 'LC_ALL=C sort -o "$SHIP_LIST" "$SHIP_LIST"' in sh_text()
        assert "LC_ALL=C sort" in sh_text().split("STAGED_LIST=", 1)[1], (
            "the staged list is sorted with the locale's collation"
        )
        assert "[System.Array]::Sort($array, [System.StringComparer]::Ordinal)" in ps1_text()
        ps1_code = "\n".join(
            line
            for line in re.sub(r"<#.*?#>", "", ps1_text(), flags=re.DOTALL).splitlines()
            if not line.lstrip().startswith("#")
        )
        assert "Sort-Object" not in ps1_code, (
            "Sort-Object is culture-dependent; use the Ordinal comparer"
        )


class TestTheRepositoryRootIsEstablishedAndNotGuessed:
    """`readlink -f` is GNU. A BSD readlink prints a usage line to stderr and nothing to
    stdout, and the empty string used to flow through `dirname ""` -> `.` and `cd . && pwd`
    -> $PWD, so the repository root became the PARENT of wherever the operator stood. If
    that parent was itself a git checkout the packager exited 0 with the WRONG REPOSITORY
    in the bundle, a VERSION naming the wrong commit, and a manifest that verified.

    Reproduced with a shim, the way the reviewer found it, because there is no BSD here.
    """

    @staticmethod
    def _nested_repos(tmp_path: Path) -> tuple[Path, Path]:
        """An outer git repository with a project git repository inside it — the shape that
        turns a resolution failure into the wrong bundle rather than an error."""
        git = [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "-c",
            "commit.gpgsign=false",
        ]
        outer = tmp_path / "outer"
        project = outer / "project"
        (project / "ops").mkdir(parents=True)
        shutil.copy2(SH, project / "ops" / "package.sh")
        (project / "inside.txt").write_text("the project's own file\n", encoding="utf-8")
        (outer / "outer-only.txt").write_text(
            "a file from the WRONG repository\n", encoding="utf-8"
        )
        for root, add in ((project, "-A"), (outer, "outer-only.txt")):
            subprocess.run([*git, "init", "-q", "-b", "main"], cwd=root, check=True)  # noqa: S603
            subprocess.run([*git, "add", add], cwd=root, check=True)  # noqa: S603
            subprocess.run([*git, "commit", "-qm", "t"], cwd=root, check=True)  # noqa: S603
        return outer, project

    @staticmethod
    def _bsd_readlink_shim(tmp_path: Path) -> Path:
        """A `readlink` with no `-f`, and no `realpath` at all: macOS before 12.3."""
        shim = tmp_path / "shim"
        shim.mkdir()
        (shim / "readlink").write_text(
            "#!/bin/sh\n"
            'for a in "$@"; do\n'
            "  case \"$a\" in -*f*) echo 'usage: readlink [-n] [file ...]' >&2; exit 1 ;; esac\n"
            "done\n"
            'exec /usr/bin/readlink "$@"\n',
            encoding="utf-8",
        )
        (shim / "realpath").write_text(
            "#!/bin/sh\necho 'realpath: command not found' >&2\nexit 127\n", encoding="utf-8"
        )
        for f in shim.iterdir():
            f.chmod(0o755)
        return shim

    def test_a_readlink_without_f_still_packages_the_right_repository(self, tmp_path: Path) -> None:
        """The measurement that named this finding: `EXIT=0`, `1 files staged`, the outer
        repository's file in the bundle, the outer commit in VERSION, and MANIFEST.txt
        verifying itself. It must now package the project — or refuse."""
        outer, project = self._nested_repos(tmp_path)
        shim = self._bsd_readlink_shim(tmp_path)
        out = tmp_path / "out"
        done = subprocess.run(  # noqa: S603
            ["bash", "./ops/package.sh", "--no-archive", "--out", str(out)],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            cwd=str(project),
            env={
                "PATH": f"{shim}:{os.environ['PATH']}",
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": str(Path.home()),
            },
        )
        text = done.stdout + done.stderr
        if done.returncode != 0:
            # Refusing is the other acceptable answer, and the one the script promises when
            # nothing on the host can resolve a path at all.
            assert "cannot resolve this script's own path" in text or "disagree" in text, text
            assert not out.exists() or not any(out.iterdir()), (
                f"it refused but still wrote something into {out}"
            )
            return
        built = sole_bundle_dir(out)
        files = bundle_files(built)
        assert "inside.txt" in files, f"the project's own file is missing: {sorted(files)}"
        assert "outer-only.txt" not in files, (
            f"it packaged the OUTER repository: {sorted(files)}\n{text}"
        )
        outer_head = subprocess.run(  # noqa: S603
            ["git", "rev-parse", "HEAD"], cwd=outer, capture_output=True, text=True, check=True
        ).stdout.strip()
        assert outer_head not in (built / "VERSION").read_text(encoding="utf-8"), (
            "VERSION names the outer repository's commit"
        )

    def test_an_unresolvable_script_path_refuses_instead_of_guessing(self, tmp_path: Path) -> None:
        """What a total resolution failure looks like from inside the script: a `$0` that
        does not name a file. The old code turned that into `$PWD`'s parent and carried on.
        Nothing may be built, and the exit must be non-zero."""
        done = subprocess.run(  # noqa: S603
            ["bash", "-c", SH.read_text(encoding="utf-8"), "--no-archive"],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            cwd=str(tmp_path),
            env={
                "PATH": os.environ["PATH"],
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": str(Path.home()),
            },
        )
        text = done.stdout + done.stderr
        assert done.returncode != 0, text
        assert "cannot resolve this script's own path" in text, text
        assert list(tmp_path.iterdir()) == [], f"it refused but wrote {list(tmp_path.iterdir())}"


class TestTheTarballIsBuiltAndIsNotLeftHalfWritten:
    """Every other test in this file passes `--no-archive`, so until now the `tar` step was
    the one part of the packager no test had ever executed — on a branch whose whole purpose
    is *one file to move*."""

    def test_the_real_tarball_is_built_and_holds_the_bundle_and_no_training(
        self, tmp_path: Path
    ) -> None:
        """Built from this repository, opened, asserted, and deleted in the same test: 169 MB
        of tarball is not something to leave lying in a temp directory on a host with a few
        gigabytes free. `getnames()` reads the member index, so nothing is extracted."""
        import tarfile

        out = tmp_path / "archive"
        done = run_package("--out", str(out))
        assert done.returncode == 0, done.stdout + done.stderr
        tarballs = sorted(out.glob("*.tar.gz"))
        assert len(tarballs) == 1, f"expected one tarball, got {tarballs}"
        tarball = tarballs[0]
        try:
            assert tarball.stat().st_size > 100 * 1024 * 1024, (
                f"{tarball.name} is only {tarball.stat().st_size} bytes"
            )
            with tarfile.open(tarball, "r:gz") as tf:
                members = tf.getmembers()
                # ── The shape of every member, not just the files it names ──────────────
                # `-C sackcount-<version>` is what keeps these out; the PR body argues it in
                # prose. These three lines assert it of the artefact, so `tar -x` at the far
                # end cannot be steered outside the bundle by a future change: no absolute
                # path, no `..` that climbs out of the extract directory, and no symlink or
                # hardlink pointing anywhere at all.
                assert [m.name for m in members if m.name.startswith("/")] == [], (
                    "the tarball carries an absolute member path"
                )
                assert [m.name for m in members if ".." in m.name.split("/")] == [], (
                    "the tarball carries a `..` member that would extract outside the bundle"
                )
                assert [m.name for m in members if m.issym() or m.islnk()] == [], (
                    "the tarball carries a symlink or hardlink member"
                )
                # Files only. A tar member list also carries a directory entry for every
                # level, and comparing those against a manifest of files is a comparison
                # between two different things.
                names = [m.name for m in members if m.isfile()]
            top = {n.split("/", 1)[0] for n in names}
            assert top == {tarball.name[: -len(".tar.gz")]}, (
                f"the tarball does not hold exactly one top-level directory: {sorted(top)}"
            )
            inner = {n.split("/", 1)[1] for n in names if "/" in n}
            for must in (
                "MANIFEST.txt",
                "VERSION",
                "docker-compose.yml",
                ".env.example",
                "ops/package.sh",
                "ops/package.ps1",
                "docs/PACKAGING.md",
            ):
                assert must in inner, f"{must} is not in the tarball"
            leaked = sorted(n for n in inner if n.startswith(("training/", "backend/tests/")))
            assert leaked == [], f"the tarball carries excluded paths: {leaked[:5]}"
            # The manifest inside the tarball must cover the tarball's own contents.
            listed = {
                ln.split("  ", 1)[1]
                for ln in tf_manifest(tarball).splitlines()
                if ln and not ln.startswith("#") and not ln.startswith("TOTAL ")
            }
            assert listed == {n for n in inner if n != "MANIFEST.txt"} - {""}
        finally:
            tarball.unlink(missing_ok=True)
            shutil.rmtree(out, ignore_errors=True)

    def test_a_tar_that_runs_out_of_room_leaves_no_tarball_at_the_canonical_name(
        self, tmp_path: Path
    ) -> None:
        """A full disk is the failure this branch is most likely to hit, because the bundle
        is 203 MB and the tarball is another 169. `tar` exits 2 having already written most
        of a file, and the original script left that file sitting at
        `dist/sackcount-<version>.tar.gz`: right name, wrong length, nothing saying so.

        `ulimit -f` is the deterministic stand-in. It is a PER-FILE limit, so the tree is
        many small files — every `cp` during staging stays under it and only the one big
        tarball at the end crosses it.
        """
        git = [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "-c",
            "commit.gpgsign=false",
        ]
        repo = tmp_path / "repo"
        (repo / "ops").mkdir(parents=True)
        (repo / "blobs").mkdir()
        shutil.copy2(SH, repo / "ops" / "package.sh")
        # Incompressible, so gzip cannot bring the tarball back under the limit.
        for i in range(40):
            (repo / "blobs" / f"b{i}.bin").write_bytes(os.urandom(204800))
        subprocess.run([*git, "init", "-q", "-b", "main"], cwd=repo, check=True)  # noqa: S603
        subprocess.run([*git, "add", "-A"], cwd=repo, check=True)  # noqa: S603
        subprocess.run([*git, "commit", "-qm", "t"], cwd=repo, check=True)  # noqa: S603

        out = repo / "dist"
        done = subprocess.run(  # noqa: S603
            ["bash", "-c", f"ulimit -f 1024; exec bash ./ops/package.sh --out {out}"],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            cwd=str(repo),
            env={
                "PATH": os.environ["PATH"],
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": str(Path.home()),
            },
        )
        text = done.stdout + done.stderr
        assert done.returncode != 0, f"tar should have failed under a 512 KB limit:\n{text}"
        assert sorted(out.glob("*.tar.gz")) == [], (
            "a half-written tarball was left at the canonical name: "
            f"{[(q.name, q.stat().st_size) for q in out.glob('*.tar.gz')]}"
        )
        assert sorted(out.glob("*.partial")) == [], (
            f"the .partial was not cleaned up: {sorted(out.glob('*.partial'))}"
        )
        assert "was NOT created" in text, text


class TestTheBundledImageListMatchesCompose:
    @staticmethod
    def _compose() -> dict:
        return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))

    def test_it_is_exactly_the_images_a_default_up_starts(self) -> None:
        """The list lives in both scripts because two hand-written lists are cheaper to keep
        equal than two YAML parsers. This is what keeps them honest against the compose
        file: a service added to compose without being added there fails here rather than on
        an air-gapped machine that cannot fetch it."""
        want = {
            svc["image"]
            for svc in self._compose()["services"].values()
            if "image" in svc and not svc.get("profiles")
        }
        assert set(extract_sh_array("BUNDLED_IMAGES")) == want

    def test_the_ingest_image_is_left_out_because_it_is_profile_gated(self) -> None:
        """Asserted as a pair: that mediamtx really is behind a profile, and that it really
        is absent. Either half alone would keep passing if the other changed."""
        mediamtx = self._compose()["services"]["mediamtx"]
        assert mediamtx.get("profiles") == ["ingest"]
        assert mediamtx["image"] not in extract_sh_array("BUNDLED_IMAGES")
        for text in (sh_text(), ps1_text()):
            assert "bluenviron/mediamtx:1.9.3" in text, (
                "the air-gapped operator is not told which image they still have to fetch"
            )


class TestNothingSiteSpecificShips:
    """Extends to the whole bundle the rule the camera scripts are meant to follow. Two real
    violations were shipping when this was written: `ops/find-camera.*` defaulted to a real
    camera's MAC (`f8:20:97:…`, a registered vendor OUI), and `ops/push-camera.ps1`
    defaulted `-VmHost` to the pilot VM's public address while its `.sh` twin correctly
    refused to guess. Both are fixed; this keeps them fixed and covers everything else.
    """

    IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
    MAC = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")

    @classmethod
    def _ip_is_safe(cls, text: str) -> bool:
        """RFC 1918 private, loopback, and the three RFC 5737 documentation ranges. Anything
        else in a shipped file is somebody's real machine."""
        try:
            addr = ipaddress.IPv4Address(text)
        except ValueError:
            return True  # not an address: a version number, a netmask fragment
        return (
            addr.is_private
            or addr.is_loopback
            or addr.is_multicast
            or addr.is_unspecified
            or addr.is_reserved
            or any(
                addr in ipaddress.ip_network(net)
                for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
            )
        )

    @classmethod
    def _mac_is_safe(cls, text: str) -> bool:
        """Either the RFC 7042 documentation range, or a locally-administered address — the
        second bit of the first octet set, which no vendor may assign, so it cannot be a
        real device."""
        flat = text.replace(":", "").replace("-", "").lower()
        return bool(int(flat[:2], 16) & 0b10) or flat.startswith("00005e0053")

    def test_no_real_address_or_mac_ships_outside_the_named_exemptions(self, bundle: Path) -> None:
        found: dict[str, set[str]] = {}
        for path in sorted(bundle.rglob("*")):
            if not path.is_file() or path.suffix not in TEXTUAL_SUFFIXES:
                continue
            rel = str(path.relative_to(bundle))
            text = path.read_text(encoding="utf-8", errors="replace")
            hits = {h for h in self.IPV4.findall(text) if not self._ip_is_safe(h)}
            hits |= {h for h in self.MAC.findall(text) if not self._mac_is_safe(h)}
            if hits:
                found[rel] = hits
        assert set(found) == SITE_SPECIFIC_EXEMPTIONS, (
            f"site-specific literals outside the exemption list: "
            f"{ {k: sorted(v) for k, v in found.items() if k not in SITE_SPECIFIC_EXEMPTIONS} }; "
            f"and exemptions that are now clean: {SITE_SPECIFIC_EXEMPTIONS - set(found)}"
        )

    @pytest.mark.parametrize(
        "name", ["find-camera.sh", "find-camera.ps1", "package.sh", "package.ps1"]
    )
    def test_no_camera_script_defaults_to_a_real_device(self, bundle: Path, name: str) -> None:
        """The rule stated on the shape that broke: a **default**. A real MAC quoted in a
        comment wastes a reader's time; a real MAC as the value a no-argument run uses sends
        an operator hunting a camera on another continent, or pushes their video at
        somebody else's server."""
        text = (bundle / "ops" / name).read_text(encoding="utf-8")
        for match in self.MAC.finditer(text):
            assert self._mac_is_safe(match.group(0)), (
                f"ops/{name} carries the real MAC {match.group(0)}"
            )
        for match in self.IPV4.finditer(text):
            assert self._ip_is_safe(match.group(0)), (
                f"ops/{name} carries the real address {match.group(0)}"
            )

    def test_the_relay_script_still_refuses_to_guess_where_to_push(self, bundle: Path) -> None:
        """`ops/push-camera.ps1` defaulted `-VmHost` to the pilot VM. Anybody who ran it
        without the flag pushed their camera at that machine, and the run looked like it was
        working. Both twins must now have an empty default and refuse."""
        sh = (bundle / "ops" / "push-camera.sh").read_text(encoding="utf-8")
        ps1 = (bundle / "ops" / "push-camera.ps1").read_text(encoding="utf-8")
        # The property, which is what the defect was about: neither twin has a default.
        assert 'VM_HOST=""' in sh
        assert '[string]$VmHost = "",' in ps1
        # And each says so in its own words. These are TEXT assertions and nothing more:
        # they prove the sentence is in the file, NOT that the script stops. The refusal
        # path was read by hand — `ops/push-camera.ps1:211-221` is top-level, in no
        # function and no try, and `$VmHost` is untouched between the param block and it,
        # so ffmpeg at :402 is unreachable with an empty value — but reading is not a test,
        # and there is no behavioural coverage of either twin's empty-host path. Naming the
        # gap rather than implying it is closed: a `.ps1` that printed this sentence as a
        # warning and fell through would pass every assertion here.
        #
        # This test used to demand the `.sh`'s sentence from BOTH twins, so it failed on a
        # `.ps1` that was behaving as SAC-84/SAC-85 asked.
        #
        # 2026-09-01: the `.sh` refuses outright; the `.ps1` PROMPTS first and refuses only
        # if the prompt comes back empty, which is what SAC-84/SAC-85 asked for -- a Windows
        # operator runs it by double-click, where a flag is not on offer. Pinning the
        # `.sh`'s wording on the `.ps1` was pinning a design the ticket had rejected.
        assert "No --vm-host given" in sh
        assert "No ingest host given" in ps1
        # The `.ps1` also states why there is no default. Kept because it is the sentence a
        # reader hits when they go looking for the default they expected to find, and the
        # next person to add one back would have to delete it first.
        assert "There is deliberately no" in ps1


class TestTheDocumentAndTheScriptDoNotDrift:
    def test_every_flag_the_script_accepts_is_documented(self) -> None:
        """A packaging doc that omits a flag is survivable. A doc that omits `--with-images`
        is the reason a bundle reaches an air-gapped machine and cannot be installed.

        This used to regex the option parser out of the script's SOURCE — `^\\s+(--[a-z-]+)\\)`
        — which is the anti-pattern this file opens by naming: it inspected a description of
        the flags instead of the flags. The script implements `--help`, so the list is
        available from the thing itself. Every flag `--help` advertises is then PROVED to be
        one the parser really takes, by handing it to the script and watching it not be
        rejected, and a flag that does not exist is handed over too — otherwise "accepted"
        would be a claim about nothing.

        `<flag> --help` is the probe: parsing is left to right, so an unknown option exits 2
        before it ever reaches `--help`, and a known one is consumed and then prints usage.
        Nothing is built, so this costs nothing.
        """
        helped = run_package("--help")
        assert helped.returncode == 0, f"--help exited {helped.returncode}: {helped.stderr}"
        advertised = set(re.findall(r"^\s+(--[a-z-]+)", helped.stdout, re.MULTILINE))
        assert len(advertised) >= 5, (
            f"only {sorted(advertised)} parsed out of --help; the Options block has probably "
            "changed shape and this test has stopped checking anything"
        )

        def is_accepted(flag: str) -> bool:
            # Once with no value, once with one, because some of these take an argument and
            # asking the source which is exactly what this test stopped doing.
            for probe in ((flag, "--help"), (flag, "probe-value", "--help")):
                if run_package(*probe).returncode == 0:
                    return True
            return False

        rejected = sorted(f for f in advertised if not is_accepted(f))
        assert rejected == [], (
            f"--help advertises {rejected}, but the script does not accept them; the help "
            "text and the parser have drifted apart"
        )

        # The negative control. Without it, `is_accepted` returning True for everything —
        # including a flag nobody implemented — would look like a pass.
        bogus = run_package("--definitely-not-a-real-flag", "--help")
        assert bogus.returncode != 0, "the script accepted a flag that does not exist"
        assert "unknown option" in bogus.stdout + bogus.stderr

        # ── The other direction, which the check above cannot see (N9) ──────────────────
        # Everything `--help` advertises is proven real above. That is one-directional: a
        # flag the parser's `case` block handles but no `usage()` line documents survives it
        # untouched, because probing `--help` can only ever range over what `--help` prints.
        # So the parser's own arms are read — the single place that decides what the script
        # accepts — and every one must appear somewhere in the `--help` text.
        parser_flags = sh_parser_flags()
        assert {"--with-images", "--help"} <= parser_flags, (
            f"the option parser was not located; got {sorted(parser_flags)}"
        )
        undocumented = sorted(f for f in parser_flags if f not in helped.stdout)
        assert undocumented == [], (
            f"the parser accepts {undocumented}, but --help never names them: a flag was "
            "added to the case block with no line in usage(), and the two have drifted apart"
        )

        doc = PACKAGING_DOC.read_text(encoding="utf-8")
        missing = {flag for flag in advertised if flag not in doc}
        assert missing == set(), f"undocumented flags: {sorted(missing)}"

    def test_every_token_this_file_cites_is_still_in_the_document_it_cites(self) -> None:
        """A citation nobody checks is a citation that rots — and ours rotted six times.

        **This used to cite by LINE and that was the defect (SAC-161).** Four of the numbers
        were wrong the day they were written — `github-completeness.md:80/81/82` were really
        89/90/91, and `release-notes.md:1503` was 1510 — in a comment block whose whole
        subject is claims "reasoned about rather than run". A fifth was correct on `main` and
        rotted inside the pull request that added eleven lines above it. Then two numbers
        were re-derived five more times in two days, and broke a sixth time in the round that
        filed the ticket: `docs/release-notes.md` grows a dated section at the TOP on every
        round, so every citation below line 8 shifts by that section's length.

        So the citation is now the TOKEN and its COUNT, which is strictly stronger than a
        line number for the case that matters. A section being deleted fails here, because
        the token goes with it. A token silently duplicated fails here too, which no line
        citation caught. And a paragraph moving between sections — the only thing a line
        number detected that this does not — is not a defect.

        The count is deliberately not self-updating: a number a script rewrites at commit
        time is a number nobody is told has changed. This fires, and a human decides whether
        the document or the expectation is wrong.
        """
        # SAC-157 round 8. The same escape round 7 closed on `CONTENT_CITATIONS` and left
        # open here, in the sibling tuple from the same commit: a parametrized-style loop
        # over a tuple reports nothing when a ROW is deleted, so the gate can be silenced by
        # removing the citation instead of fixing it. Review drove through it in one line.
        assert {(d, t) for d, t, _ in CITED_TOKENS} == {
            ("docs/github-completeness.md", "ops/env.example"),
            ("docs/github-completeness.md", "ops/make-ingest-config"),
            ("docs/github-completeness.md", "ops/bin"),
            ("docs/release-notes.md", "backend/app/vision/categories.py"),
            ("docs/release-notes.md", "20.219.133.103"),
            ("docs/release-notes.md", "80:00:00:48:fe:80"),
            ("GATES.md", "20.219.133.103"),
        }, (
            "a (document, token) pair has been added to or removed from CITED_TOKENS. If a "
            "comment in this file really stopped citing that token, update this set in the "
            "same commit; if it did not, restore the row rather than deleting the row to "
            "silence the gate."
        )
        for document, token, expected in CITED_TOKENS:
            path = REPO_ROOT / document
            assert path.exists(), f"{document} is cited by this file and does not exist"
            found = path.read_text(encoding="utf-8").count(token)
            assert found == expected, (
                f"this file cites {token!r} in `{document}` and expects it {expected} "
                f"time(s); the document holds it {found} time(s). If the document changed "
                f"deliberately, update the count in CITED_TOKENS. If it did not, something "
                f"deleted or duplicated a reference this file depends on. Do not delete this "
                f"assertion — it exists because citation after citation here went stale, one "
                f"of them during the change that fixed the previous batch."
            )

    def test_every_relative_link_in_the_bundle_resolves_or_is_a_documented_casualty(
        self, bundle: Path
    ) -> None:
        """`docs/` ships entire because of this: a subset saves 748 KiB and produces a manual
        full of dead links. The exact casualty set is in `docs/PACKAGING.md` §1 and is
        asserted here, so dropping a doc from the bundle fails a test instead of reaching a
        customer.

        748 KiB is the 16 tracked files under `docs/`, and it is **0.36% of the 204.3 MB
        default bundle** — the only denominator this tree actually measures.

        Round 9 (SAC-146): both figures in this paragraph are now ASSERTED, from this
        docstring, by `test_the_doc_names_the_real_sizes_and_they_are_still_true` — against
        `git ls-files` for the KiB and against the real bundle for the percentage. They had
        gone stale twice by being repeated in two places with nothing comparing them; they
        can no longer disagree with `docs/PACKAGING.md` §2 without a test failing.

        Two corrections live in this paragraph, both found by review rather than by me.
        Round 6: it said 662 KiB, which was `docs/`'s size at the PARENT commit, stale before
        it was committed, and `docs/PACKAGING.md` §1 had already been fixed while this copy
        had not. Round 7: the fix itself then added a *second* false figure — "0.12% of the
        553.8 MB `--with-images` one". That was never a bundle size at all: it was the **git
        checkout** (`ops/package.sh:14`, `docs/PACKAGING.md:80`), so 0.12% was the checkout's
        share wearing a bundle's label, in the very sentence claiming to name its denominator.

        Round 8 then found that the round-7 "fix" had deleted the claim from THIS docstring
        and simultaneously published it into `docs/PACKAGING.md:138` — a file that ships in
        every bundle — while the same document said at line 80 that the figure was the
        checkout. Removed from both. The checkout row is a whole-MB figure rather than a
        tenth-of-a-megabyte one, because the exact number moves with every commit and had
        already drifted from 553.8 to 553.9 inside this pull request. (It read `~554 MB`
        here and at the docstring below until SAC-157 round 4, by which time the row itself
        said `~555`: two unasserted copies of an asserted figure, in the file whose whole
        subject is unasserted copies of asserted figures.)
        No `--with-images` size is measured anywhere in this tree — `ops/package.sh:6` says
        only that the flag "adds `docker save`, ~+1 GB" — so no percentage is stated against
        it here. Naming a denominator is worth nothing if the name is wrong."""
        link = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
        dead: dict[str, set[str]] = {}
        for md in sorted(bundle.rglob("*.md")):
            for target in link.findall(md.read_text(encoding="utf-8", errors="replace")):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                clean = target.split("#", 1)[0]
                if not clean:
                    continue
                if not (md.parent / clean).exists():
                    dead.setdefault(str(md.relative_to(bundle)), set()).add(clean)
        assert dead == EXPECTED_DEAD_LINKS

    def test_every_bare_path_reference_points_at_something_deliberately_left_out(
        self, bundle: Path
    ) -> None:
        """The markdown-link check above only sees `[text](target)`. Most of what a runbook
        points at is a BARE PATH in backticks — `training/evaluate.py`, `GATES.md` — and
        those are invisible to it.

        This docstring used to name an exact census ("There are 63 of them ... across 15
        files"). That number has now been wrong three times — 63 written, 64 at the next
        review, 65 after two comments were added to `ops/package.sh` — because it moves
        whenever any shipped document is edited, and nothing asserted it. A remembered
        count that drifts is worse than no count: it reads as a measurement. What is
        asserted below instead is the property, plus a floor that only fires if the token
        regex has stopped matching.

        Listing them is not the useful assertion; the useful one is that **every single one
        names a path the deny list deliberately excluded.** That distinguishes the two cases
        a reader cannot tell apart: a document referring to a repository artefact a deployer
        was never meant to have, which is fine and is what all 63 are, versus a document
        referring to a file that was SUPPOSED to ship and did not, which is a broken bundle.
        If a doc ever names something the packager dropped by accident, it fails here.
        """
        tracked = {
            q
            for q in subprocess.run(  # noqa: S603
                ["git", "ls-files", "-z"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split("\0")
            if q
        }

        def with_parents(paths: set[str]) -> set[str]:
            out = set(paths)
            for q in paths:
                parts = q.split("/")
                for i in range(1, len(parts)):
                    out.add("/".join(parts[:i]))
            return out

        known_to_repo = with_parents(tracked)
        known_to_bundle = with_parents(bundle_files(bundle))

        # Normalised without the trailing slash, because the tokens in the documents are
        # written both ways — `training/` and `training/evaluate.py` — and the deny list
        # only ever spells the directory form.
        excluded = {
            d.rstrip("/")
            for d in extract_sh_array("EXCLUDE_DIRS") + extract_sh_array("EXCLUDE_FILES")
        }
        token = re.compile(r"`([^`\n]+)`")
        pathish = re.compile(r"^[A-Za-z0-9_./-]+$")

        dangling: dict[str, set[str]] = {}
        for f in sorted(bundle.rglob("*")):
            if not f.is_file() or f.suffix not in {".md", ".sh", ".ps1", ".yml", ".yaml", ".conf"}:
                continue
            for m in token.finditer(f.read_text(encoding="utf-8", errors="replace")):
                raw = m.group(1).strip()
                if not pathish.match(raw) or raw in {".", "..", "./"}:
                    continue
                cand = raw.removeprefix("./").rstrip("/")
                if not cand or cand not in known_to_repo or cand in known_to_bundle:
                    continue
                dangling.setdefault(str(f.relative_to(bundle)), set()).add(cand)

        def is_denied(q: str) -> bool:
            return any(q == d or q.startswith(d + "/") for d in excluded)

        not_excluded = {
            where: sorted(q for q in refs if not is_denied(q)) for where, refs in dangling.items()
        }
        not_excluded = {k: v for k, v in not_excluded.items() if v}
        assert not_excluded == {}, (
            "a shipped document points at a repository path that is NOT on the deny list, "
            f"so it should have been in the bundle and is not: {not_excluded}"
        )
        # And the sweep has to have found something, or the regex quietly stopped matching
        # and this test became an assertion about nothing.
        found = sum(len(v) for v in dangling.values())
        assert found >= 50, (
            f"the bare-path sweep found only {found} references; the token regex has "
            "probably stopped matching. This floor is a tripwire, not a census: the real "
            "count sits in the sixties and moves with every documentation edit, so it is "
            "deliberately not pinned exactly — but the sweep losing a third of its reach "
            "means it has broken."
        )

    def test_a_bare_path_that_resolves_nowhere_is_named_rather_than_skipped(
        self, bundle: Path
    ) -> None:
        """The sweep above can only see references that resolve IN THE REPOSITORY. Its filter
        reads `if not cand or cand not in known_to_repo or cand in known_to_bundle: continue`,
        so a shipped document naming a path that exists in neither the repository nor the
        bundle was skipped in silence — and that is the worst of the three cases, because
        nothing anywhere will ever resolve it. A reader following it has no recourse.

        1,004 path-shaped tokens fall through that filter, and almost all of them are plainly
        not paths — `up`, `PASS`, `mypy`, `/api/health`, `POOR_VIEW/CAMERA_MOVED`, bare
        filenames mentioned in prose. Asserting on the raw set would be asserting on noise.
        So the sweep is narrowed to tokens that READ as a bundle-relative path — they contain
        a slash and begin with a directory that exists in the bundle — which is the shape a
        reader will actually try to open, and which resolves nowhere.

        That predicate found three, of which one was a real break on its first run:
        `ops/phone-over-internet.md`'s troubleshooting table said *"Run `ops/make-ingest-config`
        and start again"* and no such file exists — the twins are `.sh` and `.ps1`. It had been
        invisible for the whole life of the sweep. The remaining entries are in
        `EXPECTED_UNRESOLVABLE` with a reason each — SIX of them as of SAC-135, not the two this
        docstring named for months. That is not drift in the predicate: this rule had never once
        run in CI, because `ruff format --check` and then `mypy` were failing ahead of the suite
        (SAC-131, SAC-133). The first run reported six at once, and one of them was a second
        live instruction naming a command that does not exist — `docker-compose.yml`'s
        `${MTX_PUBLISH_USER:?run ops/make-ingest-config first}`, which Compose prints to the
        operator. So "invisible for the whole life of the sweep" understated it: the sweep
        itself was invisible.
        """
        tracked = {
            q
            for q in subprocess.run(  # noqa: S603
                ["git", "ls-files", "-z"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split("\0")
            if q
        }

        def with_parents(paths: set[str]) -> set[str]:
            out = set(paths)
            for q in paths:
                parts = q.split("/")
                for i in range(1, len(parts)):
                    out.add("/".join(parts[:i]))
            return out

        known_to_repo = with_parents(tracked)
        known_to_bundle = with_parents(bundle_files(bundle))
        # The bundle's own top-level directories. A token beginning with one of these is
        # making a promise about this bundle, which is what makes it worth checking.
        tops = {q.split("/")[0] for q in known_to_bundle if "/" in q}
        assert tops, "no top-level directories found in the bundle"

        token = re.compile(r"`([^`\n]+)`")
        pathish = re.compile(r"^[A-Za-z0-9_./-]+$")
        nowhere: dict[str, set[str]] = {}
        for f in sorted(bundle.rglob("*")):
            if not f.is_file() or f.suffix not in {".md", ".sh", ".ps1", ".yml", ".yaml", ".conf"}:
                continue
            for m in token.finditer(f.read_text(encoding="utf-8", errors="replace")):
                raw = m.group(1).strip()
                if not pathish.match(raw) or raw in {".", "..", "./"}:
                    continue
                cand = raw.removeprefix("./").rstrip("/")
                if not cand or cand in known_to_bundle or cand in known_to_repo:
                    continue
                if "/" not in cand or cand.split("/")[0] not in tops:
                    continue
                nowhere.setdefault(cand, set()).add(str(f.relative_to(bundle)))

        unexpected = {c: sorted(w) for c, w in nowhere.items() if c not in EXPECTED_UNRESOLVABLE}
        assert unexpected == {}, (
            "a shipped document points at a bundle-relative path that exists in neither the "
            f"bundle nor the repository, so nothing will ever resolve it: {unexpected}"
        )
        # A stale exemption is a bug too: it would hide the next real one behind a name that
        # no longer occurs.
        assert set(nowhere) == EXPECTED_UNRESOLVABLE, (
            "EXPECTED_UNRESOLVABLE names something the sweep no longer finds; drop it: "
            f"{sorted(EXPECTED_UNRESOLVABLE - set(nowhere))}"
        )

    def test_the_doc_names_the_real_sizes_and_they_are_still_true(self, bundle: Path) -> None:
        """The measured table in §1. Checked against the bundle rather than trusted, because
        a size table is exactly the kind of thing that stops being true silently.

        **Every row is now asserted.** Until SAC-146 only the bundle row was, and the other
        three rotted exactly as an unasserted number does: on `main` the checkout row read
        9,186 against a real 9,188 and `Left out` 8,982 against 8,984 (two merges each added
        a tracked file that is not shipped), and §2's `docs/` figure read 670 KiB against a
        real 698. Nothing failed, because nothing was looking.

        `Left out` is measured as **tracked-minus-bundle**, never by subtracting the bundle
        total from the checkout total. §1 explains why: the obvious arithmetic is off by
        exactly the two files the script GENERATES — `MANIFEST.txt` and `VERSION` — which are
        in the bundle and are not tracked. The gap is pinned twice below, in this test's own
        body: `generated == ["MANIFEST.txt", "VERSION"]` names the two files, and
        `len(tracked) - len(files) == len(left_out) - len(generated)` is the identity, so the
        shortcut cannot be reintroduced as a "simplification".

        **No worked example with numbers, and both reasons are round 7's own findings.** One
        stood here — a subtraction over the counts of a commit two weeks past — with all four
        figures stale and nothing asserting them, in the paragraph explaining why this row
        must not be computed by subtraction. And it credited the pin to
        `assert_left_out_is_not_derived_by_subtraction`, which no module in this repository
        defines: a fabricated citation, in the file whose subject is citations that resolve to
        nothing. (Not "exists nowhere" — these two sentences are themselves hits for it, as
        review pointed out by running the grep the claim invites.)

        **Accept the consequence.** §1 already states it for the bundle row and it now holds
        for all four: a commit that adds or removes a tracked file, or that edits any document
        the bundle ships (this file's own §1 included), fails this test until the table is
        updated. That is the point of a pin, not a fault in it — re-run
        `ops/package.sh --no-archive` and copy the figures it prints.

        Units are chosen so a figure is not one byte from flipping, because such a figure
        fails for no reason anybody can act on. **No clearance number is quoted for any row
        here, on purpose** — every one of them is a function of the tree and moves with every
        commit. §1's own re-measurement note carries them, regenerated by
        `tools/measure-packaging.py` along with the rows and asserted at the end of
        `test_the_doc_names_the_real_sizes_and_they_are_still_true`. Named rather than
        alluded to: "the loop that writes the rows" stood here while no loop was in the tree
        at all, and "asserted" stood in four places while nothing asserted a clearance.

        Three claims stood here and every one was measurably wrong, which is why none is
        made now. "200-odd KiB of clearance either side" was out by an order of magnitude.
        Its replacement, "the checkout row is the one that gets closest", was **also false**:
        the checkout row is third of three, and the row genuinely nearest to flipping is the
        one §2 already states a clearance for. The third attempt then restated all three
        clearances four lines under the paragraph above promising none — with two of the
        three wrong, including the 44.2 KiB figure the second attempt's own postmortem had
        already identified as false. Three tries, and the failure each time was quoting a
        number **here** that only §1's generator can keep true. So: the ranking claim stands,
        because it is a fact about the tree's shape rather than a figure; the figures live in
        §1 and §2, regenerated with the rows by `tools/measure-packaging.py` and asserted
        against the tree at the end of this test's own body — which round 7 added, after two
        rounds in which this sentence and three others said "asserted" and nothing was. The
        bundle,
        `Left out` and `training/` rows are to a tenth of a MiB, which is what the script
        prints; `docs/` is whole KiB and its share of the bundle is two decimals.
        """
        doc = PACKAGING_DOC.read_text(encoding="utf-8")
        files = bundle_files(bundle)
        megabytes = sum((bundle / p).stat().st_size for p in files) / 1048576

        # --- the bundle row -------------------------------------------------------------
        # The whole ROW, as the other three rows are asserted — not a document-wide
        # substring. Review falsified `204.3 MB` to `204.4` in the row and this passed,
        # because other occurrences keep the substring alive — historical notes, §2's own
        # clearance sentence, and a sample MANIFEST.txt line. The
        # same "satisfied by another occurrence" hole this test closed for the docstring
        # echo, still open on the row it is named for. Pre-existing on `main`; one line.
        bundle_row = f"| **The bundle** | **{len(files)}** | **{megabytes:.1f} MB** |"
        assert bundle_row in doc, (
            f"docs/PACKAGING.md §1 does not carry the row\n    {bundle_row}\n"
            f"the bundle measures {len(files)} files and {megabytes:.2f} MB."
        )

        # --- the checkout row -----------------------------------------------------------
        tracked = [
            q
            for q in subprocess.run(  # noqa: S603
                ["git", "ls-files", "-z"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split("\0")
            if q
        ]
        tracked_bytes = sum((REPO_ROOT / q).stat().st_size for q in tracked)
        checkout_row = (
            f"| The git checkout | {len(tracked):,} | ~{tracked_bytes / 1048576:.0f} MB |"
        )
        assert checkout_row in doc, (
            f"docs/PACKAGING.md §1 does not carry the row\n    {checkout_row}\n"
            f"`git ls-files` counts {len(tracked):,} files totalling {tracked_bytes:,} bytes "
            f"({tracked_bytes / 1048576:.2f} MB) in this tree."
        )

        # --- the `Left out` row, measured, NOT derived ----------------------------------
        left_out = [q for q in tracked if q not in files]
        left_bytes = sum((REPO_ROOT / q).stat().st_size for q in left_out)
        left_row = f"| Left out | {len(left_out):,} | {left_bytes / 1048576:.1f} MB |"
        assert left_row in doc, (
            f"docs/PACKAGING.md §1 does not carry the row\n    {left_row}\n"
            f"{len(left_out):,} tracked files are absent from the bundle, totalling "
            f"{left_bytes:,} bytes ({left_bytes / 1048576:.2f} MB)."
        )

        # The gap §1 warns about, pinned. If someone rewrites the line above as
        # `len(tracked) - len(files)` this fires, and the message says why it is wrong.
        generated = sorted(files - set(tracked))
        assert generated == ["MANIFEST.txt", "VERSION"], (
            "the bundle's generated files have changed; `Left out` is tracked-minus-bundle "
            f"and the gap against naive subtraction is exactly this set: {generated}"
        )
        assert len(tracked) - len(files) == len(left_out) - len(generated), (
            "the arithmetic §1 describes no longer closes"
        )

        # --- the `training/` row ---------------------------------------------------------
        training = [q for q in left_out if q.startswith("training/")]
        training_bytes = sum((REPO_ROOT / q).stat().st_size for q in training)
        training_row = (
            f"| — of which `training/` | {len(training):,} | {training_bytes / 1048576:.1f} MB |"
        )
        assert training_row in doc, (
            f"docs/PACKAGING.md §1 does not carry the row\n    {training_row}\n"
            f"`training/` is {len(training):,} files, {training_bytes:,} bytes."
        )

        # --- §2's `docs/` figure, and the copy of it in this file's own docstring --------
        docs_files = [q for q in tracked if q.startswith("docs/")]
        docs_bytes = sum((REPO_ROOT / q).stat().st_size for q in docs_files)
        kib = f"{docs_bytes / 1024:.0f} KiB"
        share = f"{100 * docs_bytes / (megabytes * 1048576):.2f}%"
        census = f"{kib} across {len(docs_files)} files"
        assert census in doc, (
            f"docs/PACKAGING.md §2 does not say `docs/` is {census}; it is {docs_bytes:,} bytes "
            f"in {len(docs_files)} tracked files."
        )
        assert f"**{share} of the {megabytes:.1f} MB default bundle**" in doc, (
            f"docs/PACKAGING.md §2 does not say `docs/` is {share} of the {megabytes:.1f} MB bundle"
        )
        # The same two figures are repeated in a docstring in this file, which is how they
        # went stale twice before (rounds 6 and 7, both recorded there). Asserted from the
        # attribute, so the repetition cannot drift away from the document.
        echo = self.test_every_relative_link_in_the_bundle_resolves_or_is_a_documented_casualty
        repeated = echo.__doc__ or ""
        # The two SENTENCES, not the two figures. `kib in repeated` was the check for two
        # rounds and it is satisfied by either occurrence, so falsifying one of the pair
        # survived: one of the pair could be falsified while the other kept the substring
        # alive. (The illustration used to quote both phrasings with figures in them, and one
        # of the two figures was a round stale — an ungated figure the loop's own regex could
        # not even reach, because the phrase wraps mid-match. Described, not quoted.)
        #
        # Both phrasings are written by `tools/measure-packaging.py`, so both are asserted
        # here in the exact form it writes them.
        assert f"a subset saves {kib}" in repeated, (
            f"the docstring of {echo.__name__} says how much a `docs/` subset saves and no "
            f"longer agrees with the tree: it must say `a subset saves {kib}`."
        )
        assert f"{kib} is the {len(docs_files)} tracked files" in repeated, (
            f"the docstring of {echo.__name__} restates §2's census and no longer agrees "
            f"with the tree: it must say `{kib} is the {len(docs_files)} tracked files`."
        )
        # The SHARE and its DENOMINATOR. `share in repeated` alone was the check, and the
        # loop also writes the `204.3 MB` beside it — a fourth ungated figure, found by
        # review after round 8 asserted there were three. It is the only denominator this
        # tree measures, so it is the one copy that could silently stop matching the bundle.
        assert f"{share} of the {megabytes:.1f} MB" in repeated, (
            f"the docstring of {echo.__name__} repeats §2's share and its denominator and no "
            f"longer agrees with the tree: it must say `{share} of the {megabytes:.1f} MB`. "
            f"The bundle measures {megabytes:.2f} MB."
        )

        # --- the three CLEARANCES, which were quoted for two rounds and asserted by nothing
        #
        # SAC-157 round 7 (blocker). Round 6 shipped the rule "quote a rotting figure only
        # where a gate asserts it", named these three as the exemplar, and stated in FOUR
        # places that this test asserted them. It did not. Two of the three were then false
        # at HEAD, broken by round 6's own last commit — which changed one test file, moved
        # the checkout total, and left the checkout clearance describing the commit before.
        #
        # A clearance is the distance from a rounded figure to the midpoint that would flip
        # it, so it is the only number that says whether a drift failure is a real change or
        # a rounding coin-toss. §2 states that in as many words. That makes it worth
        # asserting and not worth deleting.
        #
        # Derived here rather than parsed out of the document: the test computes what the
        # tree says and requires the document to contain that string, exactly as every row
        # above works. Same accepted consequence as those rows — any commit that changes the
        # tree size fails this until `tools/measure-packaging.py` is re-run — and that is the
        # point of a pin. Run it LAST, after every other edit, because it measures the tree
        # that contains the file it writes.
        checkout_mib = round(tracked_bytes / 1048576)
        checkout_clear = tracked_bytes - int((checkout_mib - 0.5) * 1048576)
        checkout_short = int((checkout_mib + 0.5) * 1048576) - tracked_bytes
        checkout_sentence = (
            f"{checkout_clear / 1024:,.1f} KiB clear of the {checkout_mib - 1}/{checkout_mib} "
            f"midpoint and {checkout_short / 1024:,.1f} KiB short of the "
            f"{checkout_mib}/{checkout_mib + 1} one"
        )
        assert checkout_sentence in doc, (
            f"docs/PACKAGING.md §1's checkout clearance does not match this tree. It must "
            f"read:\n    {checkout_sentence}\nThe checkout is {tracked_bytes:,} bytes over "
            f"{len(tracked):,} tracked files. Re-run `tools/measure-packaging.py` — and re-run "
            f"it after your LAST edit, since any change to any tracked file moves this."
        )

        docs_kib_round = round(docs_bytes / 1024)
        docs_clear = docs_bytes - int((docs_kib_round - 0.5) * 1024)
        docs_short = int((docs_kib_round + 0.5) * 1024) - docs_bytes
        # To the end of the CLAUSE, not to "one". `so it is {kib_round}` is a fifth figure the
        # loop writes, and stopping the assertion one word early left it ungated — review
        # falsified 741 to 174 byte-neutrally and the packaging suite stayed green. Three
        # rounds have now shipped "nothing here writes a figure the gate does not check";
        # this is the boundary that kept making it false.
        docs_sentence = (
            f"{docs_bytes / 1024:.2f} KiB, {docs_clear:,} bytes clear of the "
            f"{docs_kib_round - 1}/{docs_kib_round} midpoint and {docs_short:,} bytes short "
            f"of the {docs_kib_round}/{docs_kib_round + 1} one, so it is {docs_kib_round},"
        )
        assert docs_sentence in doc, (
            f"docs/PACKAGING.md §2's `docs/` clearance does not match this tree. It must "
            f"read:\n    {docs_sentence}\n`docs/` is {docs_bytes:,} bytes. Re-run "
            f"`tools/measure-packaging.py`."
        )

        # §1's ranking sentence quotes `docs/`'s nearest boundary as well, and round 7 shipped
        # that one unasserted under a sentence promising the whole sentence was asserted —
        # round 6's blocker surviving inside the sentence written to close it. Asserted here.
        assert f"`docs/` is {min(docs_clear, docs_short)} bytes from its nearest boundary" in doc, (
            f"docs/PACKAGING.md §1's ranking sentence gives `docs/`'s nearest boundary and "
            f"disagrees with this tree: it is {min(docs_clear, docs_short)} bytes. Re-run "
            f"`tools/measure-packaging.py`."
        )

        # `training/` is a tenth-of-a-MiB row, so its midpoints sit 0.05 MiB either side.
        training_mib = round(training_bytes / 1048576, 1)
        training_clear = training_bytes - int((training_mib - 0.05) * 1048576)
        training_short = int((training_mib + 0.05) * 1048576) - training_bytes
        training_nearest = min(training_clear, training_short)
        assert f"`training/` {training_nearest / 1024:,.1f} KiB from its own" in doc, (
            f"docs/PACKAGING.md §1 ranks the rows by how close each is to flipping and gives "
            f"`training/` as {training_nearest / 1024:,.1f} KiB from its own boundary; the "
            f"document disagrees. `training/` is {training_bytes:,} bytes. Re-run "
            f"`tools/measure-packaging.py`."
        )

        # And the ranking claim itself, which is a fact about the tree's shape rather than a
        # figure — the one part of that sentence three successive rounds got wrong by
        # reasoning instead of measuring.
        #
        # **What this pin is and is not**, because review was right to ask. The three
        # clearances are compared as absolute BYTES across rows rounded at three different
        # granularities — `docs/` to the KiB, `training/` to a tenth of a MiB, the checkout to
        # the whole MB — so the ordering is largely a consequence of those unit choices and
        # the pin will hold across most trees. It is not a deep invariant. It is still worth
        # asserting: the sentence it guards makes exactly this ranking claim to a reviewer
        # deciding whether a drift failure is real, three rounds stated it from reasoning and
        # got it wrong, and a change of unit on any row — or `training/` shrinking by two
        # orders of magnitude — flips it. Cheap, and it fires where the prose would go stale.
        nearest = min(checkout_clear, checkout_short)

        # The document's own RANKING WORDS, not just the tree's ordering. Review falsified
        # "third of the three" to "first of the three" byte-neutrally and the whole packaging
        # suite stayed green: the inequality below asserts what the TREE says, and nothing
        # asserted what the DOCUMENT says about it. That is the last survivor of 23
        # byte-neutral falsifications, and it falsified the generator's own claim that every
        # figure it writes is checked here.
        ordered = sorted(
            (
                (min(docs_clear, docs_short), "`docs/`"),
                (training_nearest, "`training/`"),
                (nearest, "the checkout"),
            )
        )
        place = {name: rank for rank, (_, name) in enumerate(ordered)}
        assert place["the checkout"] == 2, (
            "docs/PACKAGING.md §1's ranking sentence says the checkout is third of the three "
            f"and the tree now ranks it {place['the checkout'] + 1}. Rewrite the sentence — "
            f"`tools/measure-packaging.py` writes the words as well as the figures."
        )
        assert "It is not the row nearest to flipping" in doc, (
            "docs/PACKAGING.md §1's ranking sentence must say the checkout is not the row "
            "nearest to flipping. The generator writes this clause and the same sentence's "
            "other ranking claim was gated without it. Re-run `tools/measure-packaging.py`."
        )
        assert "so the checkout is third of the three" in doc, (
            "docs/PACKAGING.md §1 must say the checkout is third of the three; the tree agrees "
            "and the document does not. Re-run `tools/measure-packaging.py`."
        )

        assert min(docs_clear, docs_short) < training_nearest < nearest, (
            "docs/PACKAGING.md §1 says `docs/` is nearest to flipping, `training/` second "
            "and the checkout third. Measured now: docs/ "
            f"{min(docs_clear, docs_short):,} B, training/ {training_nearest:,.0f} B, "
            f"checkout {nearest:,.0f} B. The ranking sentence needs rewriting, not the "
            "figures."
        )
