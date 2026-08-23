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

THE .PS1 CANNOT BE EXECUTED HERE

There is no PowerShell on this machine, so `TestTheTwinsAgree` is inspection — and it is
written the way `test_push_camera_twins.py` is written, for the reason given there: exact
operators and exact values, extracted from each file's own list, never "the token appears
somewhere". `test_both_deny_lists_select_the_same_files` goes further and **runs** the rule:
it lifts both deny lists out of both scripts and applies them, in Python, to this
repository's real `git ls-files` output, then asserts the two selections are equal *and*
equal to what the .sh actually put in the bundle. A list that matches by text but selects
differently fails there.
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

#: The one site-specific literal still shipping, named so it is visible in CI rather than
#: quietly true. `20.219.133.103` is the pilot Azure VM's public address and it appears
#: twice in `docs/release-notes.md`, which is a dated historical record of what ran where —
#: editing it would falsify the record, and that call belongs to whoever owns the release
#: notes, not to the packaging step. Every *script* default was fixed instead. If this
#: entry is ever emptied, delete it; the assertion is on the exact set, so leaving a stale
#: exemption behind fails too.
SITE_SPECIFIC_EXEMPTIONS = {"docs/release-notes.md"}

#: What the site-specific sweep reads. Text the far end could copy a literal out of;
#: `.onnx` weights would produce byte sequences that look like addresses and mean nothing.
TEXTUAL_SUFFIXES = {
    ".sh", ".ps1", ".md", ".yml", ".yaml", ".conf", ".py", ".ts", ".tsx", ".json",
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


def bundle_files(root: Path) -> set[str]:
    """Every file in a bundle, as forward-slashed paths relative to its root."""
    return {str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()}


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
    shutil.copy(SH, root / "ops" / "package.sh")

    git = [
        "git", "-c", "user.email=t@example.com", "-c", "user.name=T",
        "-c", "commit.gpgsign=false",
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
        "--no-archive", "--out", str(tiny_repo / "dist"),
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
        named = [cfg["model"]["active"], cfg["model"]["context"]]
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
            f
            for f in bundle_files(bundle)
            if Path(f).name == ".env" or f == "ops/mediamtx.yml"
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
                "--no-archive", "--out", str(tiny_repo / "dist-secret"),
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
                "--no-archive", "--out", str(tiny_repo / "dist-secret2"),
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
        assert byte_total == sum(
            (bundle / ln.split("  ", 1)[1]).stat().st_size for ln in lines
        )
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
        assert re.fullmatch(
            r"version \S+\ncommit  \S+\nimages  (in|ex)cluded\n", text
        ), repr(text)

    def test_two_runs_of_the_same_tree_produce_the_identical_manifest(
        self, tiny_repo: Path
    ) -> None:
        """The twin guarantee, tested on the .sh side by running it twice. If this script
        is not reproducible against itself, the .ps1 has nothing to be identical to."""
        first = run_package(
            "--no-archive", "--out", str(tiny_repo / "det-a"),
            script=tiny_repo / "ops" / "package.sh",
        )
        second = run_package(
            "--no-archive", "--out", str(tiny_repo / "det-b"),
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

    def test_a_tracked_path_with_a_newline_is_refused_by_both_twins(self, tiny_repo: Path) -> None:
        """The one shape the two scripts cannot both read: the .sh takes NUL-delimited
        records and survives it, the .ps1 reads git's line-oriented output and would split
        the path in two — so the same tree would yield two different manifests and the
        byte-identity guarantee would be quietly false. Refused on both, so it can never
        become a divergence."""
        bad = tiny_repo / "we\nird.txt"
        bad.write_text("x", encoding="utf-8")
        git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=T"]
        subprocess.run([*git, "add", "-f", "we\nird.txt"], cwd=tiny_repo, check=True)  # noqa: S603
        try:
            done = run_package(
                "--no-archive", "--out", str(tiny_repo / "dist-nl"),
                script=tiny_repo / "ops" / "package.sh",
            )
            out = done.stdout + done.stderr
            assert done.returncode != 0, "a newline in a tracked path did not stop the build"
            # Not `"newline" in out`. A mutation run found that assertion passing with the
            # guard REMOVED: downgrade the `die` to a warning and the script walks on, the
            # path splits in two, `stat` fails on the fragment, and the byte total becomes
            # `total + ` — a bash arithmetic syntax error. That exits non-zero and the
            # warning still carries the word "newline", so "it failed and said newline"
            # was true of a crash as well as of the refusal. What has to be asserted is
            # that the script REFUSED — its own sentence — and that it did not blunder
            # into a failure on the way.
            assert "a tracked path contains a newline. Rename it" in out, (
                f"the build stopped, but not with the refusal:\n{out}"
            )
            for crash in ("syntax error", "cannot statx", "No such file or directory"):
                assert crash not in out, (
                    f"the guard did not refuse cleanly; the run crashed with {crash!r}:\n{out}"
                )
        finally:
            subprocess.run([*git, "rm", "-q", "--cached", "we\nird.txt"], cwd=tiny_repo, check=True)  # noqa: S603
            bad.unlink()


class TestVerifyActuallyDetectsDamage:
    """`--verify` is what the far end runs, and it is the only reason publishing the digest
    is worth anything. Each case damages a real copy and asserts a non-zero exit — a
    verifier that returns 0 on everything would pass every "it verifies" test ever written.
    """

    @staticmethod
    def _copy(bundle: Path, tmp_path: Path) -> Path:
        # The models are 200 MB and irrelevant to tamper detection; a lightweight copy
        # keeps four negative tests from costing a gigabyte of I/O.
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
            "\n".join(header) + "\n" + body
            + f"TOTAL {len(lines)} files {total_bytes} bytes "
            + f"sha256={hashlib.sha256(body.encode()).hexdigest()}\n",
            encoding="utf-8",
        )
        return dest

    def test_an_untouched_copy_verifies(self, bundle: Path, tmp_path: Path) -> None:
        copy = self._copy(bundle, tmp_path)
        done = run_package("--verify", str(copy))
        assert done.returncode == 0, done.stdout + done.stderr
        assert "verified" in done.stdout

    def test_a_changed_byte_is_caught(self, bundle: Path, tmp_path: Path) -> None:
        copy = self._copy(bundle, tmp_path)
        victim = copy / "ops" / "nginx.conf"
        victim.write_bytes(victim.read_bytes() + b"\n# one added comment\n")
        done = run_package("--verify", str(copy))
        assert done.returncode != 0, done.stdout + done.stderr
        assert "CHANGED" in done.stdout + done.stderr

    def test_a_deleted_file_is_caught(self, bundle: Path, tmp_path: Path) -> None:
        copy = self._copy(bundle, tmp_path)
        (copy / "ops" / "nginx.conf").unlink()
        done = run_package("--verify", str(copy))
        assert done.returncode != 0
        assert "MISSING" in done.stdout + done.stderr

    def test_deleting_a_line_from_the_manifest_is_caught(
        self, bundle: Path, tmp_path: Path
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
        done = run_package("--verify", str(copy))
        assert done.returncode != 0, done.stdout + done.stderr
        assert "TOTAL line" in done.stdout + done.stderr

    def test_pointing_it_at_the_wrong_directory_says_so(self, bundle: Path, tmp_path: Path) -> None:
        done = run_package("--verify", str(tmp_path))
        assert done.returncode != 0
        assert "not an extracted bundle" in done.stdout + done.stderr


class TestTheTwinsAgree:
    """`ops/package.sh` and `ops/package.ps1` must produce a byte-identical MANIFEST.txt.
    PowerShell cannot be executed here, so these assert exact operators and exact values —
    the method and the reason are `test_push_camera_twins.py`'s.
    """

    def test_the_deny_lists_are_the_same_lists_in_the_same_order(self) -> None:
        """Order matters less than membership here, but it is asserted anyway: the two files
        are read side by side by whoever changes one, and a reordered list is a diff nobody
        can check at a glance."""
        assert extract_sh_array("EXCLUDE_DIRS") == extract_ps1_array("ExcludeDirs")
        assert extract_sh_array("EXCLUDE_FILES") == extract_ps1_array("ExcludeFiles")

    def test_both_deny_lists_select_the_same_files(self, bundle: Path) -> None:
        """The rule, RUN rather than read. Both lists are lifted out and applied, in Python,
        to this repository's real `git ls-files` output; the two selections must be equal to
        each other AND to what the .sh actually put in the bundle. Two lists that match by
        text but select differently — a prefix missing its trailing slash, say — fail here
        and nowhere else."""
        tracked = [
            p
            for p in subprocess.run(  # noqa: S603
                ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
            ).stdout.split("\0")
            if p
        ]

        def select(dirs: list[str], files: list[str]) -> set[str]:
            return {
                p
                for p in tracked
                if not any(p.startswith(d) for d in dirs) and p not in files
            }

        by_sh = select(extract_sh_array("EXCLUDE_DIRS"), extract_sh_array("EXCLUDE_FILES"))
        by_ps1 = select(extract_ps1_array("ExcludeDirs"), extract_ps1_array("ExcludeFiles"))
        assert by_sh == by_ps1
        # VERSION and MANIFEST.txt are written by the script, not selected from the tree.
        assert by_sh == bundle_files(bundle) - {"VERSION", "MANIFEST.txt"}

    def test_the_image_lists_are_identical(self) -> None:
        assert extract_sh_array("BUNDLED_IMAGES") == extract_ps1_array("BundledImages")

    def test_both_write_the_same_manifest_header(self) -> None:
        """Three comment lines, byte for byte. A different wording in one script is a
        different file, and the whole guarantee is byte-identity."""
        header = [
            "# sackcount deployment bundle",
            "# sha256  path   (paths relative to this file, sorted bytewise, LF line endings)",
            "# Check with:  ./ops/package.sh --verify .",
        ]
        for line in header:
            assert f"'{line}\\n'" in sh_text() or f'"{line}\\n"' in sh_text(), line
            assert f'"{line}`n"' in ps1_text(), line

    def test_both_separate_the_digest_from_the_path_with_exactly_two_spaces(self) -> None:
        """One space instead of two is a manifest that looks right, diffs clean against
        nothing, and is a different file from the other twin's."""
        assert "printf '%s  %s\\n'" in sh_text()
        assert '"$(Sha256File $full)  $path"' in ps1_text()

    def test_both_write_the_same_total_line(self) -> None:
        assert "'TOTAL %s files %s bytes sha256=%s\\n'" in sh_text()
        assert '"TOTAL $($lines.Count) files $totalBytes bytes sha256=$totalSha`n"' in ps1_text()

    def test_both_write_the_same_three_version_lines(self) -> None:
        for key in ("version %s", "commit  %s", "images  %s"):
            assert f"'{key}\\n'" in sh_text(), key
        assert '"version $bundleVersion`n"' in ps1_text()
        assert '"commit  $commit`n"' in ps1_text()
        assert '"images  $imagesWord`n"' in ps1_text()

    def test_both_ask_git_the_same_question(self) -> None:
        assert "git describe --tags --always --dirty" in sh_text()
        assert "git describe --tags --always --dirty" in ps1_text()

    def test_the_powershell_side_defeats_every_default_that_would_break_byte_identity(self) -> None:
        """Four PowerShell defaults, any one of which silently produces a different file.
        Each is asserted on the exact construct, because "the file mentions Ordinal
        somewhere" would be satisfied by a comment."""
        ps1 = ps1_text()
        # CODE ONLY. Every construct banned below is NAMED in this script's `<# … #>`
        # header, which is where the reason for banning it lives — so a plain `not in`
        # search over the whole file asserts the opposite of what it means and fails on a
        # perfectly correct script. The block comment is cut out first, then line comments.
        body = re.sub(r"<#.*?#>", "", ps1, flags=re.DOTALL)
        code = "\n".join(
            line for line in body.splitlines() if not line.lstrip().startswith("#")
        )
        assert "Get-FileHash" in code, "the comment stripper removed the code as well"
        # Get-FileHash returns UPPERCASE; sha256sum returns lowercase.
        assert ".Hash.ToLowerInvariant()" in ps1
        # Sort-Object is culture-dependent; `LC_ALL=C sort` is not.
        assert "[System.Array]::Sort($array, [System.StringComparer]::Ordinal)" in ps1
        assert "Sort-Object" not in code, (
            "Sort-Object is culture-dependent; use the Ordinal comparer"
        )
        # Set-Content/Out-File add a BOM and CRLF on Windows.
        assert "New-Object System.Text.UTF8Encoding($false)" in ps1
        assert "[System.IO.File]::WriteAllText($path, $text, $Utf8NoBom)" in ps1
        assert "Out-File" not in code, "Out-File writes a BOM"
        # No CRLF anywhere in a written string.
        assert "`r`n" not in code, "a CRLF escape in the PowerShell twin"

    def test_the_shell_side_sorts_bytewise_and_not_by_locale(self) -> None:
        assert 'LC_ALL=C sort -o "$SHIP_LIST" "$SHIP_LIST"' in sh_text()
        assert "LC_ALL=C sort" in sh_text().split("STAGED_LIST=", 1)[1], (
            "the staged list is sorted with the locale's collation"
        )

    def test_both_refuse_an_env_file_and_a_rendered_ingest_config(self) -> None:
        for text in (sh_text(), ps1_text()):
            assert "refusing to package" in text
            assert "ops/mediamtx.yml" in text
            assert ".env.example" in text, "the exemption for .env.example is missing"

    def test_both_refuse_a_newline_in_a_tracked_path(self) -> None:
        for text in (sh_text(), ps1_text()):
            assert "a tracked path contains a newline" in text

    def test_both_offer_the_same_choice_about_images(self) -> None:
        """The option pair the brief asks for, and the output that says which ran. A mode
        the operator cannot tell they are in is the reason a bundle reaches an air-gapped
        machine with nothing in it."""
        assert "--with-images" in sh_text() and "--no-images" in sh_text()
        assert "$WithImages" in ps1_text() and "$NoImages" in ps1_text()
        assert "MODE: --no-images (the default)." in sh_text()
        assert "MODE: --with-images (air-gapped)." in sh_text()
        assert "MODE: -NoImages (the default)." in ps1_text()
        assert "MODE: -WithImages (air-gapped)." in ps1_text()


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
        assert 'VM_HOST=""' in sh
        assert '[string]$VmHost = "",' in ps1
        assert "No --vm-host given" in sh
        assert "No -VmHost given" in ps1


class TestTheDocumentAndTheScriptDoNotDrift:
    def test_every_flag_the_script_accepts_is_documented(self) -> None:
        """A packaging doc that omits a flag is survivable. A doc that omits `--with-images`
        is the reason a bundle reaches an air-gapped machine and cannot be installed."""
        accepted = set(re.findall(r"^\s+(--[a-z-]+)\)", sh_text(), re.MULTILINE))
        assert accepted, "no options parsed out of ops/package.sh"
        doc = PACKAGING_DOC.read_text(encoding="utf-8")
        missing = {flag for flag in accepted if flag not in doc}
        assert missing == set(), f"undocumented flags: {sorted(missing)}"

    def test_every_relative_link_in_the_bundle_resolves_or_is_a_documented_casualty(
        self, bundle: Path
    ) -> None:
        """`docs/` ships entire because of this: a subset saves 388 KB — 0.2% of the bundle
        — and produces a manual full of dead links. The exact casualty set is in
        `docs/PACKAGING.md` §1 and is asserted here, so dropping a doc from the bundle fails
        a test instead of reaching a customer."""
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

    def test_the_doc_names_the_real_sizes_and_they_are_still_true(self, bundle: Path) -> None:
        """The measured table in §1. Checked against the bundle rather than trusted, because
        a size table is exactly the kind of thing that stops being true silently."""
        doc = PACKAGING_DOC.read_text(encoding="utf-8")
        files = bundle_files(bundle)
        megabytes = sum((bundle / p).stat().st_size for p in files) / 1048576
        assert f"| **{len(files)}** |" in doc, (
            f"docs/PACKAGING.md does not say the bundle is {len(files)} files"
        )
        assert f"{megabytes:.1f} MB" in doc, (
            f"docs/PACKAGING.md does not say the bundle is {megabytes:.1f} MB"
        )
