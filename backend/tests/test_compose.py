"""SAC-7 AC1: the compose stack declares every TDD §4 service correctly."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from tests.ingestutil import (
    GOOD_PASS,
    PREFLIGHT_MISUSED,
    Render,
    check_ingest,
    default_render,
    live_env,
    preflight,
    render,
    render_ok,
    template_text,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

#: SAC-42 removed `catchup-worker` and `retention-worker`. Their whole job was the
#: features that went: replaying an NVR range into a missed period, and expiring the
#: evidence clips this build no longer writes. A worker kept for a feature that does
#: not exist is a container to keep alive, a log to ignore, and a thing to explain.
BACKEND_SERVICES = {
    "api",
    "session-manager",
    "camera-workers",
    "upload-worker",
}


def _compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


#: The filename patterns `docker compose` itself looks for in the working directory,
#: as globs. BOTH EXTENSIONS, and both the `compose` and `docker-compose` stems.
#:
#: The version of this list that shipped was the single glob `docker-compose*.yml`, and a
#: `docker-compose.override.yaml` carrying an anonymous-publish variable survived the
#: whole suite green: `.yaml` is not `.yml`, and the override file is exactly the one a
#: bare `docker compose --profile ingest up` — the documented invocation — loads by
#: itself. A sweep that reads a NARROWER set of files than production does is the same
#: defect this ticket exists for, one layer up.
COMPOSE_FILE_GLOBS = (
    "compose*.yml",
    "compose*.yaml",
    "docker-compose*.yml",
    "docker-compose*.yaml",
)


def compose_files_in(root: Path) -> list[Path]:
    """Every compose file in `root`, base first, then the rest by name.

    Parameterised on `root` so the discovery itself is testable: pointed at a `tmp_path`
    holding one overlay per spelling, it either finds them or it does not, and
    `test_compose_file_discovery_covers_every_spelling_compose_loads` is that test. The
    version of this that could only look at REPO_ROOT could not be shown to have the hole
    it had.
    """
    base = root / "docker-compose.yml"
    found: set[Path] = set()
    for pattern in COMPOSE_FILE_GLOBS:
        found.update(root.glob(pattern))
    # `base` is prepended WITHOUT checking that it exists, deliberately: if it is ever
    # renamed, every caller here fails loudly on FileNotFoundError instead of quietly
    # sweeping one file fewer. So `base in compose_files()` is TRUE BY CONSTRUCTION and
    # asserting it in a caller is a guard that cannot fire — one was removed from
    # test_mediamtx_is_passed_no_auth_setting_in_its_environment for exactly that reason.
    # Do not add it back.
    return [base, *sorted(path for path in found if path != base)]


def compose_files() -> list[Path]:
    """Every compose file in the repository root, base first, then overlays by name.

    DISCOVERED rather than listed, because the control this feeds read
    `docker-compose.yml` and nothing else, and the file that walked through it —
    `docker-compose.gpu.yml` — is named in the README's own GPU instructions. A hard-coded
    list is a list that a new overlay is absent from on the day it is added.
    """
    return compose_files_in(REPO_ROOT)


def environment_keys(service: object) -> list[str]:
    """The variable NAMES one compose service's `environment:` sets, either form.

    Compose accepts a mapping (`KEY: value`) and a list (`- KEY=value`, or a bare `- KEY`
    that inherits from the host). Names only: one of these values IS the publish password
    once a real `.env` is the env file, and a test that puts a value in an assertion
    message writes it into CI output.
    """
    if not isinstance(service, dict):
        return []
    environment = service.get("environment") or {}
    if isinstance(environment, dict):
        return [str(key) for key in environment]
    if isinstance(environment, list):
        return [str(entry).split("=", 1)[0].strip() for entry in environment]
    return []


def unreadable_environment_entries(service: object) -> list[str]:
    """List-form `environment:` entries whose VARIABLE NAME this file cannot read.

    Compose's list form is one string per entry, `NAME=value`, and the whole string is
    interpolated before it is split. So an entry whose text before the first `=` contains
    a `$` has a name that is not in the file at all — it is in whatever env file compose
    is invoked with. Both halves of the MTX_AUTH* control then read a name that is not the
    one production gets:

      - the per-file sweep sees the literal `${INJECT}`, which does not start with
        `MTX_AUTH`, so it passes;
      - the resolved sweep runs with `--env-file .env.example` (deliberately, so it never
        reads a developer's real credentials), so `${INJECT}` resolves to nothing and it
        passes too.

    MEASURED against the shipped tree, `docker compose --profile ingest config`:

        overlay entry                              production (.env)        sweep (.env.example)
        - ${INJECT}                                MTX_AUTHINTERNALUSERS_   key `''`
                                                   0_PERMISSIONS_0_ACTION
        - ${PREFIX}_0_PERMISSIONS_0_ACTION=publish  the same variable        key `_0_PERM...`

    So the answer is to REFUSE a name this file cannot resolve, rather than to read a
    placeholder and report on it. Anything unreadable is a failure, not a pass — the same
    property `ops/preflight-ingest.sh` uses on a config shape it cannot classify.

    ONLY THE LIST FORM. In the mapping form compose does not interpolate keys at all:
    measured, `${KEYONLY}: publish` resolves to the literal key `$${KEYONLY}` under both
    the real `.env` and `.env.example`, so it can never become an `MTX_AUTH*` setting and
    a check for it would be a guard that cannot fire. Interpolation in the VALUE
    (`- MTX_AUTH...=${VAL}`) and a bare inherited `- MTX_AUTH...` both leave the name
    legible, so the ordinary sweep already catches them; measured, it does.
    """
    if not isinstance(service, dict):
        return []
    environment = service.get("environment") or {}
    if not isinstance(environment, list):
        return []
    return [str(entry) for entry in environment if "$" in str(entry).split("=", 1)[0]]


def declared_profiles() -> set[str]:
    """Every profile name any service in `docker-compose.yml` puts itself behind."""
    names: set[str] = set()
    for service in (_compose().get("services") or {}).values():
        if isinstance(service, dict):
            for profile in service.get("profiles") or []:
                names.add(str(profile))
    return names


#: The three ideas whose CO-OCCURRENCE is the false claim: the variable guard, a verb of
#: protection, and the config file as the thing protected. Kept as word groups rather than
#: as sentences because the version of this check that pinned two exact phrases caught a
#: verbatim revert and nothing else.
_GUARD_WORDS = ("${var:?", ":?", "guard", "interpolat")
_PROTECT_WORDS = ("prevent", "stop", "protect", "ensure", "guarantee", "cover")
_OBJECT_WORDS = ("directory", "folder", "file exist", "mediamtx.yml", "fabricat")

#: A sentence end followed by whitespace. Not a bare `.`: this prose is full of
#: `ops/preflight-ingest.sh` and `mediamtx.yml`, and splitting on every dot would cut
#: filenames in half and hide a claim in the pieces.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")


def comment_spans(text: str) -> list[str]:
    """Every SENTENCE, and every adjacent sentence PAIR, in the comments of `text`.

    Contiguous `#` lines are one paragraph, joined with the markers and the line wrapping
    removed; a bare `#` ends the paragraph, which is how this file separates them. The
    result is what the comment SAYS rather than how it happens to be wrapped — the
    per-line version of this let a two-line paraphrase through, because a YAML comment
    breaks wherever the column limit falls.

    Pairs are included because a claim also splits across a full stop, and a pair is the
    widest span that does not put two unrelated sentences of a long paragraph together.
    """
    paragraphs: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        body = stripped[1:].strip() if stripped.startswith("#") else ""
        if body:
            current.append(body)
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))

    spans: list[str] = []
    for paragraph in paragraphs:
        sentences = [s for s in _SENTENCE_BREAK.split(paragraph) if s]
        spans.extend(sentences)
        spans.extend(
            f"{first} {second}" for first, second in zip(sentences, sentences[1:], strict=False)
        )
    return spans


def claims_the_guard_guards_the_file(span: str) -> bool:
    """Does this span credit the `${VAR:?}` guards with protecting the config file?

    Three word groups that have to CO-OCCUR: the variable guards, a verb of protection,
    and the file or a directory as the thing protected.

    WHAT THIS DOES AND DOES NOT REACH, measured rather than asserted, because the version
    of this docstring that said "the property, not the wording — whatever words it uses"
    claimed more than it does. Measured by inserting each paraphrase into
    `docker-compose.yml` and counting offenders at sentence, sentence-pair, triple and
    paragraph width:

      "The `:?` guard PREVENTS Docker fabricating a directory..."   caught (verb in list)
      "The `:?` guard BLOCKS Docker from fabricating a directory"   SURVIVES at every width
      "Interpolation PRECLUDES a fabricated mediamtx.yml directory" SURVIVES at every width

    So the reach is bounded by `_PROTECT_WORDS`, not by the span width, and one sentence
    with a verb outside those six defeats it. That is a real limit and it is stated rather
    than papered over: enumerating the English verbs for "stops" is a game this check
    cannot win, and widening the list is what makes it fire on correct prose. What it does
    buy is the reword that actually got past the literal-string version of this check on
    this ticket: the shipped claim "prevents Docker silently creating a DIRECTORY" became
    "stops Docker fabricating a folder", and BOTH spellings use a verb in this list
    (`prevent`, `stop`) while sharing no pinnable phrase. That is the case a two-phrase
    check missed and this one catches.
    """
    lowered = " ".join(span.lower().split())
    return (
        any(word in lowered for word in _GUARD_WORDS)
        and any(word in lowered for word in _PROTECT_WORDS)
        and any(word in lowered for word in _OBJECT_WORDS)
    )


def require_docker() -> None:
    """`docker compose config` is a hard requirement of the resolved sweeps, not a bonus.

    It FAILS rather than skips, and the reason is narrower and stronger than "checked less
    strongly": `env_file:` IS ONLY EVER COVERED HERE. The per-file sweep reads
    `environment:` keys, and an `env_file: ./mtx-extra.env` naming a file that sets
    `MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish` is INVISIBLE to it — measured on
    this tree: the per-file sweep reports nothing while `docker compose config` resolves
    the variable onto the mediamtx service. So skipping these tests would not weaken the
    `env_file:` coverage, it would remove all of it, on the one channel that carries a
    setting no compose file spells out.

    `docker compose config` needs the CLI only; it does not contact the daemon.
    """
    assert shutil.which("docker") is not None, (
        "the `docker` CLI is not on PATH, so the merged-configuration sweeps cannot run. "
        "They FAIL rather than skip: they are the only coverage of `env_file:`, which the "
        "per-file `environment:` sweep cannot see at all, and they are the only checks "
        "that read the files a bare `docker compose up` auto-discovers. A security check "
        "that quietly does not run is the shape this ticket exists for. `docker compose "
        "config` needs the CLI only; it does not contact the daemon."
    )


def run_compose_config(root: Path, args: list[str], why: str) -> dict:
    """`docker compose ... config --format json` in `root`, parsed. The merge is COMPOSE's.

    Re-implementing overlay merging here would put the test's idea of how compose composes
    between the reader and the answer, and the whole reason these tests exist is that a
    merged-in setting was missed.
    """
    require_docker()
    command = ["docker", "compose", "--env-file", str(REPO_ROOT / ".env.example")]
    command += [*args, "config", "--format", "json"]
    done = subprocess.run(  # noqa: S603
        command,
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, (
        f"`docker compose config` could not resolve {why}, so the auth-setting sweep "
        f"could not run at all — a security check that cannot execute must fail, not "
        f"skip:\n{done.stderr}"
    )
    return json.loads(done.stdout)


def resolve_compose(overlay: Path | None, profile: str | None) -> dict:
    """One documented EXPLICIT-`-f` invocation, resolved: the GPU recipe's shape."""
    args = ["-f", str(REPO_ROOT / "docker-compose.yml")]
    if overlay is not None:
        args += ["-f", str(overlay)]
    if profile is not None:
        args += ["--profile", profile]
    return run_compose_config(REPO_ROOT, args, " ".join(args))


def resolve_auto_discovered(root: Path, profile: str | None) -> dict:
    """A BARE `docker compose` in `root` — NO `-f` — so compose discovers its own files.

    This is the invocation the documentation actually publishes: `docker compose --profile
    ingest up`. Every `-f` on a compose command line REPLACES automatic discovery, so the
    explicit-`-f` sweep above — however many overlays it is handed — never reads
    `docker-compose.override.y{a,}ml`, and that file is loaded by production and by
    nothing else here. A `docker-compose.override.yaml` setting
    `MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION: publish` passed the whole suite for
    exactly that reason.

    `--env-file .env.example` is still passed, and it does NOT disable discovery — only
    `-f` does; measured, the override file is still picked up with it present. It is there
    because the base file's `${VAR:?}` guards make a bare `config` exit 1 with no env
    file at all, and because `.env.example` is committed, so this resolves on a fresh
    checkout and can never read a developer's real credentials.
    """
    args = ["--profile", profile] if profile is not None else []
    return run_compose_config(root, args, f"a bare `docker compose` in {root}")


def is_gitignored(relative: str) -> bool:
    """Does git ignore this path? Asked of GIT, not of `.gitignore`'s text.

    `(REPO_ROOT / ".gitignore").read_text().split()` was the old way and it is wrong in
    both directions. `.gitignore` here carries long prose comments explaining each rule,
    and `.split()` returns every WORD of them — the sentence "models/ carries the shipped
    detectors" contributes the token `models/`, so the mounted-and-committed `models`
    directory read as ignored the moment the comparison stopped being exact-match. It
    also misses every real pattern that is not a bare literal: `/data/`, `*.onnx`,
    negations like `!models/*.onnx`, and directory-only semantics.

    `git check-ignore` applies the actual rules, negations included. Exit 0 = ignored,
    1 = not ignored.

    BOTH the bare name and the trailing-slash form are asked, because a directory-only
    pattern is only recognised as one when git can tell the path is a directory. The
    media root is the case that matters: `.gitignore:83` is `/data/`, the directory does
    not exist on a fresh checkout, and `git check-ignore data` therefore says NOT ignored
    while `git check-ignore data/` says ignored. For this rule the honest reading is "git
    would ignore this under either interpretation" — a source that is ignored as a
    directory is exactly the case Docker fabricates.
    """
    for candidate in (relative, relative.rstrip("/") + "/"):
        done = subprocess.run(  # noqa: S603
            ["git", "check-ignore", "-q", "--", candidate],
            cwd=REPO_ROOT,
            capture_output=True,
            check=False,
        )
        assert done.returncode in (0, 1), (
            f"git check-ignore failed for {candidate!r}: rc={done.returncode} "
            f"{done.stderr.decode(errors='replace')}"
        )
        if done.returncode == 0:
            return True
    return False


#: `${NAME}`, `${NAME:-default}` or `${NAME:?message}` occupying a whole string.
_INTERPOLATION = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:-|:\?)(.*))?\}$", re.DOTALL)


def mount_host_source(entry: object) -> str | None:
    """The HOST side of one compose `volumes:` entry, as a FRESH CHECKOUT would see it.

    Split out as a named function with its own tests because two separate defects lived
    in the three lines this replaces, and neither was reachable by any test of
    `docker-compose.yml` as it happens to be written today:

      * the long (mapping) form was handled by an `isinstance(mount, dict)` branch that
        no mount in the file uses, so the branch was DEAD — a mutation that broke it
        could not fail anything. It is supported here on purpose, because compose accepts
        it and the next person to add a mount may well use it, and it is covered by
        `TestMountHostSource` rather than by hoping the file changes shape.
      * `str(...).split(":")[0]` cut `${MEDIA_ROOT:-./data}` at the colon INSIDE the
        interpolation and produced `${MEDIA_ROOT`, which then matched nothing and was
        dropped.

    Returns None for a named volume (`pgdata:/var/lib/...`) and for a source this cannot
    resolve, so a caller sweeping for host paths does not treat either as one. A
    `${VAR:?...}` source is unresolvable by construction: a fresh checkout has no value
    for it, which is the whole point of `:?`.
    """
    if isinstance(entry, dict):
        if str(entry.get("type", "bind")) != "bind":
            return None
        raw = str(entry.get("source", ""))
    else:
        text = str(entry)
        # The first `:` that is NOT inside a `${...}` interpolation ends the host part.
        depth = 0
        cut = len(text)
        index = 0
        while index < len(text):
            if text.startswith("${", index):
                depth += 1
                index += 2
                continue
            char = text[index]
            if char == "}" and depth:
                depth -= 1
            elif char == ":" and not depth:
                cut = index
                break
            index += 1
        raw = text[:cut]

    if not raw:
        return None
    matched = _INTERPOLATION.match(raw)
    if matched is not None:
        # `${VAR:-default}` -> the default, which is what a host with no .env gets.
        if matched.group(2) == ":-":
            raw = matched.group(3)
        else:
            return None
    if not raw:
        return None
    # A named volume has no path separator and no leading dot; `./x`, `/x`, `../x` do.
    if not raw.startswith((".", "/")):
        return None
    return raw


def test_all_tdd_services_present() -> None:
    services = set(_compose()["services"])
    assert services >= BACKEND_SERVICES | {"postgres", "redis", "frontend", "minio"}


def test_minio_credentials_are_required_not_defaulted() -> None:
    """SAC-59. `${VAR:?...}`, not `${VAR:-default}`.

    This stack has no authentication of its own (R-06), so MinIO's keys are the only
    control in front of the session video. A default would put well-known credentials on
    a published port, and the operator would have no way to notice: the store would come
    up and work.
    """
    env = _compose()["services"]["minio"]["environment"]
    for key in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"):
        assert ":?" in str(env[key]), f"{key} must be required, not defaulted"


def test_minio_has_a_healthcheck_the_backend_waits_on() -> None:
    """A backend that starts before the store is a backend whose first archive fails.

    The healthcheck is asserted to exist AND to be depended on, because either half
    alone is useless: an unchecked dependency starts too early, and a check nobody waits
    for is decoration.
    """
    compose = _compose()
    assert "healthcheck" in compose["services"]["minio"]
    for name in BACKEND_SERVICES:
        depends = compose["services"][name]["depends_on"]
        assert depends["minio"]["condition"] == "service_healthy", name


def test_minio_data_is_on_a_named_volume() -> None:
    """The point of the store is that the video outlives this container. A bind mount
    into the media volume would put it back in the failure domain it exists to leave."""
    compose = _compose()
    assert "miniodata" in compose["volumes"]
    assert "miniodata:/data" in compose["services"]["minio"]["volumes"]


def test_restart_policy_unless_stopped_everywhere() -> None:
    for name, svc in _compose()["services"].items():
        assert svc.get("restart") == "unless-stopped", f"{name} must restart unless-stopped"


def test_backend_services_mount_data_and_config() -> None:
    services = _compose()["services"]
    for name in BACKEND_SERVICES:
        volumes = services[name].get("volumes", [])
        assert any(str(v).endswith(":/data") for v in volumes), f"{name} missing /data mount"
        assert any(":/srv/config:ro" in str(v) for v in volumes), f"{name} missing config mount"


def test_datastores_publish_no_host_ports() -> None:
    services = _compose()["services"]
    for name in ("postgres", "redis"):
        assert "ports" not in services[name], f"{name} must stay compose-internal (threat model)"


def test_api_exposes_8080_and_frontend_80() -> None:
    services = _compose()["services"]
    # The API's publish spec carries a BIND ADDRESS now, so a literal-string match on
    # "8080:8080" tests the wrong thing. What actually matters is the security property
    # the address was added for: 8080 must not be published on every interface, because
    # the stack has no authentication of its own and the VM has a public IP. So pin the
    # property, not the spelling — that also means a future change of default host still
    # has to keep 8080 off 0.0.0.0.
    api_ports = [str(p) for p in services["api"]["ports"]]
    assert any(p.endswith("8080:8080") for p in api_ports), api_ports
    assert not any(p.startswith("0.0.0.0:") for p in api_ports), (
        "the api must not default to publishing on every interface"
    )
    assert "127.0.0.1" in "".join(api_ports), "the default bind address must be loopback"
    assert "80:80" in services["frontend"]["ports"]


def test_the_removed_workers_are_really_gone() -> None:
    """SAC-42. Replaces the test that asserted `catchup-worker` was profile-gated.

    Asserted rather than assumed because a compose file is the one place a deleted
    feature can keep running: nothing imports it, no test touches it, and it starts
    on every `up` regardless.
    """
    services = _compose()["services"]
    for gone in ("catchup-worker", "retention-worker"):
        assert gone not in services, f"{gone} still starts on every `docker compose up`"


def test_gpu_overlay_reserves_nvidia_devices() -> None:
    overlay = yaml.safe_load((REPO_ROOT / "docker-compose.gpu.yml").read_text(encoding="utf-8"))
    for name in ("camera-workers", "upload-worker"):
        devices = overlay["services"][name]["deploy"]["resources"]["reservations"]["devices"]
        assert devices[0]["driver"] == "nvidia"
        assert "gpu" in devices[0]["capabilities"]


# ── What a fresh clone actually gets ───────────────────────────────────────
#
# These are the "does `docker compose up` produce a working system" checks. Both
# guard faults that were live in this file and that no other test could see,
# because every other test runs on a host where the repository root is the working
# directory and the dashboard was built by hand.


def test_the_shipped_model_is_mounted_into_the_backend_services() -> None:
    """Without this the containers resolve no detector at all.

    `model_resolve.REPO_ROOT` is three parents up from `app/vision/`, which is
    `/srv` given the image's `WORKDIR /srv/backend`. So the mount target is not
    decorative: it is what makes one code path work on a host and in Docker. Miss
    it and the host counts while the containers do not — the worse of the two
    failures, because only one of them is visible while you are testing.
    """
    for name, svc in _compose()["services"].items():
        if name not in BACKEND_SERVICES:
            continue
        mounts = svc.get("volumes") or []
        assert any(str(m).startswith("./models:/srv/models") for m in mounts), (
            f"{name} cannot see models/, so it will start with no detector"
        )


def test_the_dashboard_is_built_from_source_not_bind_mounted() -> None:
    """`frontend/dist` is gitignored.

    Bind-mounting it served an empty directory on a fresh clone — the dashboard
    404'd under a stack that was otherwise running correctly — and it made Node a
    prerequisite for anyone who only wanted to run the system.
    """
    frontend = _compose()["services"]["frontend"]
    assert frontend.get("build") == "./frontend"
    # A local image NAME is fine and is what a rollback re-points. What must never happen
    # is a REGISTRY reference, which would serve a bundle built somewhere else instead of
    # this repository's source — the thing this test exists to prevent. `build:` above and
    # the dist-mount assertion below already carry the rest of the intent.
    assert "/" not in str(frontend.get("image", "")), (
        f"that looks like a registry ref: {frontend.get('image')!r}"
    )
    mounts = [str(m) for m in (frontend.get("volumes") or [])]
    assert not any("frontend/dist" in m for m in mounts), (
        "dist is gitignored; mounting it means a clone serves nothing"
    )
    assert (REPO_ROOT / "frontend" / "Dockerfile").is_file()


def test_the_model_mount_is_read_only() -> None:
    """A worker has no business writing to the model it is running."""
    for name, svc in _compose()["services"].items():
        if name not in BACKEND_SERVICES:
            continue
        for mount in svc.get("volumes") or []:
            if str(mount).startswith("./models:"):
                assert str(mount).endswith(":ro"), f"{name} mounts models/ writable"


class TestTheImageCanRunTheDocumentedSetup:
    """SAC-32: every file the setup guide's commands need is inside the image.

    `docker compose exec api alembic upgrade head` is step 5 of the setup guide and
    the step that creates every table. The image copied only `pyproject.toml` and
    `app/`, so alembic ran in a directory with no `alembic.ini` and failed with
    "No 'script_location' key found in configuration" — every time, for everyone,
    on a stack that was otherwise up and healthy.

    Nothing tested this because the whole suite runs on a host, where `alembic.ini`
    is simply present in the working directory. These assertions are about the
    IMAGE, so they fail if a future edit drops the files again.
    """

    @staticmethod
    def _dockerfile() -> str:
        return (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")

    @staticmethod
    def _copied(dockerfile: str) -> list[str]:
        """Sources named by COPY lines, ignoring --from build stages."""
        sources = []
        for line in dockerfile.splitlines():
            stripped = line.strip()
            if not stripped.upper().startswith("COPY "):
                continue
            parts = [p for p in stripped.split()[1:] if not p.startswith("--")]
            sources.extend(parts[:-1])
        return sources

    def test_the_migration_config_is_in_the_image(self) -> None:
        assert "alembic.ini" in self._copied(self._dockerfile()), (
            "alembic cannot find script_location without alembic.ini; "
            "`alembic upgrade head` fails and the database stays empty"
        )

    def test_the_migrations_themselves_are_in_the_image(self) -> None:
        """The ini alone points at a directory that would not exist."""
        assert "alembic" in self._copied(self._dockerfile()), (
            "alembic.ini names script_location = alembic; that directory must ship too"
        )

    def test_script_location_names_a_directory_that_is_copied(self) -> None:
        """Ties the two together: whatever the ini points at has to be in the image.

        Written against the ini rather than the literal string "alembic" so that
        renaming the directory cannot silently reintroduce the bug.
        """
        ini = (REPO_ROOT / "backend" / "alembic.ini").read_text(encoding="utf-8")
        location = next(
            line.split("=", 1)[1].strip()
            for line in ini.splitlines()
            if line.strip().startswith("script_location")
        )
        assert location in self._copied(self._dockerfile())
        assert (REPO_ROOT / "backend" / location).is_dir()

    def test_the_migrations_directory_actually_holds_revisions(self) -> None:
        """A copied but empty directory would upgrade to nothing and report success —
        the same silent-success shape as every other fault on this project."""
        versions = REPO_ROOT / "backend" / "alembic" / "versions"
        assert list(versions.glob("*.py")), "no migrations to run"

    def test_the_api_service_is_the_one_the_guide_names(self) -> None:
        """The guide says `docker compose exec api ...`. If that service is renamed
        the instruction breaks in a way that reads as the user's mistake."""
        assert "api" in _compose()["services"]


class TestUsbPhoneCamera:
    """SAC-36: a phone on a USB cable, reached through `adb forward`.

    The cable carries an ordinary RTSP connection — `adb forward` publishes the
    phone's port on the HOST's localhost, and the camera URL then has to name
    `host.docker.internal`, because a container's own localhost is the container.

    Docker Desktop resolves that name for free; plain Docker on Linux does not. So
    without the mapping the identical URL works on Windows and macOS and fails on a
    Linux install with "the stream could not be opened" — a platform-dependent
    failure with nothing on screen to suggest the platform is why.
    """

    @staticmethod
    def _hosts(service: dict) -> list[str]:
        return [str(entry) for entry in (service.get("extra_hosts") or [])]

    def test_every_backend_service_can_reach_the_host(self) -> None:
        for name, svc in _compose()["services"].items():
            if name not in BACKEND_SERVICES:
                continue
            assert any("host.docker.internal" in entry for entry in self._hosts(svc)), (
                f"{name} cannot resolve host.docker.internal, so a USB-tethered phone "
                "is unreachable from it on Linux"
            )

    def test_it_maps_to_the_host_gateway(self) -> None:
        """`host-gateway` is the docker-provided alias for the host. A literal IP here
        would work on one machine and break on the next."""
        for name, svc in _compose()["services"].items():
            if name not in BACKEND_SERVICES:
                continue
            for entry in self._hosts(svc):
                if entry.startswith("host.docker.internal"):
                    assert entry.endswith(":host-gateway"), f"{name}: {entry}"

    def test_the_helper_scripts_and_guide_ship(self) -> None:
        """The URL to paste is not guessable — `host.docker.internal` versus
        `127.0.0.1` is the whole difference between working and not — so the thing
        that prints it has to be in the repository, not in a chat message."""
        for name in ("usb-camera.ps1", "usb-camera.sh", "usb-camera.md"):
            assert (REPO_ROOT / "ops" / name).is_file(), f"ops/{name} is missing"

    def test_the_guide_and_the_scripts_agree_on_the_url(self) -> None:
        """Two scripts and a document all print a URL an operator copies verbatim. If
        they ever disagree, one of them silently teaches the wrong thing — and the
        difference that matters (`host.docker.internal` versus `127.0.0.1`) is one an
        operator has no way to reason about.

        The port is normalised because the scripts hold it in a variable, which is
        right: hard-coding 8080 in three places to satisfy a test would be the test
        dictating worse code. Everything else is compared literally.
        """
        expected = "rtsp://host.docker.internal:8080/h264_ulaw.sdp"
        for name in ("usb-camera.ps1", "usb-camera.sh", "usb-camera.md"):
            text = (REPO_ROOT / "ops" / name).read_text(encoding="utf-8")
            for variable in ("${HOST_PORT}", "$HOST_PORT", "$HostPort"):
                text = text.replace(variable, "8080")
            assert expected in text, f"ops/{name} does not name {expected}"


class TestPhoneOverInternetIngest:
    """SAC-37: a phone that cannot be reached from the Docker host.

    The stack runs on a remote VM; the phone is on someone's desk behind carrier
    NAT. Nothing can dial it, so the direction inverts — the phone publishes to the
    VM and the worker reads it back over the compose network.

    These assertions are about the part that is dangerous: this is the only service
    in the file that listens on a public address, on a system that has no login.
    """

    @staticmethod
    def _ingest() -> dict:
        return _compose()["services"]["mediamtx"]

    def test_it_is_off_unless_asked_for(self) -> None:
        """Most installs have the camera on the same network and must not get a
        public listener they never asked for."""
        assert self._ingest().get("profiles") == ["ingest"]

    def test_publish_credentials_have_no_default(self) -> None:
        """`:?` makes compose refuse to start rather than substitute an empty string.
        An anonymous publisher on a public address means anyone who finds the port
        can feed video into the counting system — and a default password is the same
        thing with extra steps.

        SAC-93: this test asserts the guard's PRESENCE, and that is all it can assert.
        It passed on every version of `docker-compose.yml` that let port 1935 come up
        with no publish authentication at all, because `:?` fires only on unset or empty
        and the failure had nothing to do with either. Presence is worth one line;
        `TestTheIngestConfigIsARealPrecondition` below tests the effect.
        """
        environment = self._ingest()["environment"]
        for key in ("MTX_PUBLISH_USER", "MTX_PUBLISH_PASS"):
            assert ":?" in str(environment[key]), f"{key} must be required, not defaulted"

    def test_only_the_ingest_port_is_public(self) -> None:
        """8554 is the readback port. Publishing it would expose the footage to
        anyone who found it; containers reach it by service name instead."""
        published = [str(p) for p in self._ingest().get("ports", [])]
        assert published == ["1935:1935"], published

    def test_the_template_generator_and_guide_ship(self) -> None:
        for name in (
            "mediamtx.template.yml",
            "make-ingest-config.ps1",
            "make-ingest-config.sh",
            "phone-over-internet.md",
        ):
            assert (REPO_ROOT / "ops" / name).is_file(), f"ops/{name} is missing"

    def test_the_rendered_config_is_never_committed(self) -> None:
        """It holds the publish password. The template is what belongs in git."""
        ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        assert "ops/mediamtx.yml" in ignore

    def test_the_template_uses_the_auth_schema_this_version_actually_has(self) -> None:
        """The first version of this config used `publishUser`/`publishPass`, which
        were REMOVED from MediaMTX in 1.x in favour of `authInternalUsers`. The
        service would have refused the file — and the test that shipped it only
        checked that a string appeared somewhere, so it passed."""
        import yaml

        text = (REPO_ROOT / "ops" / "mediamtx.template.yml").read_text(encoding="utf-8")
        config = yaml.safe_load(text)
        assert config["authMethod"] == "internal"
        assert isinstance(config.get("authInternalUsers"), list)
        # Only in prose, explaining why it is wrong — never as a setting.
        body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        for removed in ("publishUser:", "publishPass:"):
            assert removed not in body, f"{removed} does not exist in MediaMTX 1.x"

    def test_the_template_does_not_expect_shell_style_substitution(self) -> None:
        """MediaMTX does not expand `${VAR}` in its YAML. The first version wrote
        `publishPass: ${MTX_PUBLISH_PASS}`, which would have made the literal string
        the password — committed to git, on a public port."""
        text = (REPO_ROOT / "ops" / "mediamtx.template.yml").read_text(encoding="utf-8")
        body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        assert "${" not in body, "MediaMTX will not expand this; render it instead"
        assert "__PUBLISH_USER__" in body and "__PUBLISH_PASS__" in body

    def test_publishing_is_scoped_to_the_one_declared_path(self) -> None:
        """A stolen publish credential must not also read the footage back, nor
        invent new streams on the server."""
        import yaml

        config = yaml.safe_load(
            (REPO_ROOT / "ops" / "mediamtx.template.yml").read_text(encoding="utf-8")
        )
        publisher = next(u for u in config["authInternalUsers"] if u["user"] == "__PUBLISH_USER__")
        # Derived from `paths`, not hardcoded: the declared path changed from `phone`
        # to `phone/live` once a real server showed MediaMTX joins both URL segments,
        # and a hardcoded name here would have had to be edited rather than pass.
        declared = list(config["paths"])
        assert publisher["permissions"] == [{"action": "publish", "path": declared[0]}]

    def test_the_template_carries_no_real_secret(self) -> None:
        text = (REPO_ROOT / "ops" / "mediamtx.template.yml").read_text(encoding="utf-8")
        import yaml

        for user in yaml.safe_load(text)["authInternalUsers"]:
            assert user["pass"] in (None, "", "__PUBLISH_PASS__"), user

    def test_the_guide_gives_the_internal_url_not_the_public_one(self) -> None:
        """The camera URL must name the service, not the VM's public IP: sending the
        video out to the internet and back would add latency for nothing, and 8554
        is not published anyway. This is the single line an operator copies wrong."""
        guide = (REPO_ROOT / "ops" / "phone-over-internet.md").read_text(encoding="utf-8")
        assert "rtsp://mediamtx:8554/phone" in guide

    def test_the_ingest_config_refuses_undeclared_paths(self, tmp_path: Path) -> None:
        """Explicitly declared paths and `source: publisher`, so a publisher cannot
        create a stream of its own by pushing to a name nobody configured.

        SAC-82 made the path list data (`MTX_INGEST_PATHS`), so the template now carries
        `__PUBLISH_PATH__` and the declared names only exist in the RENDER. This asserts
        the render an unedited pilot .env produces — which is the file MediaMTX reads,
        and the stronger of the two things to check.
        """
        import yaml

        template = yaml.safe_load(
            (REPO_ROOT / "ops" / "mediamtx.template.yml").read_text(encoding="utf-8")
        )
        assert template["pathDefaults"]["source"] == "publisher"
        assert default_render(tmp_path).declared == ["phone/live"], (
            "MediaMTX joins the RTMP app and stream segments, so the declared path "
            "must be the pair — `phone` alone gets `path 'phone/live' is not configured`"
        )

    def test_only_rtmp_in_and_rtsp_out_are_enabled(self) -> None:
        """Every other listener is a public port serving a playback path nothing
        here uses."""
        import yaml

        config = yaml.safe_load(
            (REPO_ROOT / "ops" / "mediamtx.template.yml").read_text(encoding="utf-8")
        )
        assert config["rtmp"] is True and config["rtsp"] is True
        for off in ("hls", "webrtc", "srt", "api", "metrics", "pprof", "playback"):
            assert config[off] is False, f"{off} should be off on a public address"


class TestTheDocumentedRtmpUrl:
    """SAC-37 follow-up: the URL the operator types into the phone.

    Three corrections landed here, every one found on a real device and none of them
    by anything in this repository. The rule this class now encodes is the one
    MediaMTX 1.9.3 actually implements, in ``createURL``
    (internal/protocols/rtmp/conn.go)::

        url.ParseRequestURI("/" + app + "/" + play)

    followed by ``pathNameAndQuery``, which trims a trailing slash and takes the
    path. **The stream path is the WHOLE path of the URL, both segments joined.**

    What went wrong on the way to that one sentence:

    1. The guide gave `rtmp://<IP>:1935/phone`. Larix Broadcaster refuses a
       single-segment URL outright — "Can't find rtmp app and stream". So two
       segments is not a style choice.
    2. The replacement was `/live/phone`, on the belief that the LAST segment was
       the path. The server answered `path 'live' is not configured`.
    3. That log was then read as "the FIRST segment is the path" — wrong again, and
       wrong in a way that *looked* confirmed, because the next URL (`/phone/live`)
       stopped producing a path error and started producing an auth error, which
       auth being checked first fully explains. With authentication removed the
       server said what it had meant all along::

           [RTMP] closed: path 'phone/live' is not configured

       Both segments arrive. The path is the pair.

    The lesson worth keeping is not about RTMP. Twice a partial log was treated as
    confirmation of a theory it did not distinguish, and each time the next symptom
    was different enough to feel like progress. `_path` below is derived from the
    source, and the assertion is that the DECLARED path equals the whole thing —
    not that some segment of it appears somewhere.
    """

    @staticmethod
    def _path(url: str) -> str:
        """The stream path MediaMTX resolves: every segment, joined, no query.

        Not "the first segment" and not "the last" — see the class docstring for
        what each of those beliefs cost.
        """
        after_scheme = url.split("://", 1)[1]
        return "/".join(s for s in after_scheme.split("?")[0].split("/")[1:] if s)

    @staticmethod
    def _segments(url: str) -> list[str]:
        after_scheme = url.split("://", 1)[1]
        return [s for s in after_scheme.split("?")[0].split("/")[1:] if s]

    @classmethod
    def _real_urls(cls) -> list[str]:
        """The URLs an operator types, not the schema illustration.

        The guide quotes `rtmp://host:port/APP/STREAM` to explain the shape RTMP
        clients demand. Placeholders are capitalised throughout, so an all-caps
        segment marks a form to read rather than an address to use.
        """
        import re

        guide = (REPO_ROOT / "ops" / "phone-over-internet.md").read_text(encoding="utf-8")
        found = re.findall(r"rtmp://[^\s`'\"]+", guide)
        return [u for u in found if not any(s.isupper() for s in cls._segments(u))]

    @staticmethod
    def _rendered(tmp_path: Path) -> Render:
        """The config an unedited pilot .env produces, not the template.

        SAC-82 moved the path list into `MTX_INGEST_PATHS`, so the template's `paths`
        key is `__PUBLISH_PATH__` and the real names only appear once it is rendered.
        That is the better thing to compare the guide against anyway: the guide's URLs
        have to match the file MediaMTX loads, and the template is not that file.
        """
        return default_render(tmp_path)

    def test_the_publish_url_has_an_app_and_a_stream_segment(self) -> None:
        """Larix refuses a single-segment URL — "Can't find rtmp app and stream".

        Skips URLs with a query string: those are the ffmpeg form, which is
        single-segment on purpose so the query lands where MediaMTX reads it.
        """
        urls = [u for u in self._real_urls() if "?" not in u]
        assert urls, "the guide must give an rtmp:// URL to publish to"
        for url in urls:
            assert len(self._segments(url)) >= 2, (
                f"{url} has one path segment; Larix will not save it"
            )

    def test_the_whole_url_path_is_the_declared_mediamtx_path(self, tmp_path: Path) -> None:
        """The assertion that the last two corrections both got wrong.

        MediaMTX joins the app and the stream and matches the RESULT against
        `paths`. Observed on a real server with authentication removed, so nothing
        masked it::

            [RTMP] closed: path 'phone/live' is not configured

        Declaring only `phone` while the operator publishes to `/phone/live` means
        the phone connects, authenticates, and is then refused — with the firewall
        and the credentials both already correct, which is the hardest possible
        state to debug from.
        """
        declared = set(self._rendered(tmp_path).declared)
        for url in self._real_urls():
            path = self._path(url)
            assert path in declared, (
                f"{url} publishes to path {path!r}, which is not in {declared} — "
                "MediaMTX joins both segments and will refuse it as unconfigured"
            )

    def test_the_publish_permission_covers_that_path(self, tmp_path: Path) -> None:
        """A permission scoped to `phone` does not cover `phone/live`. If the two
        drift apart the symptom is `authentication failed`, which points at the
        password — the one thing that would not be wrong."""
        rendered = self._rendered(tmp_path)
        publishers = rendered.entries_allowing("publish")
        allowed = {path for u in publishers for path in rendered.paths_allowed(u, "publish")}
        for url in self._real_urls():
            path = self._path(url)
            assert path in allowed, f"{url} targets {path!r}; publish allows {allowed}"

    def test_the_rtsp_readback_names_the_same_path(self) -> None:
        """The camera reads back what the phone published. If the two ever diverge
        the phone streams happily into a path nobody reads, the camera reports
        OFFLINE, and both halves look correct in isolation."""
        import re

        guide = (REPO_ROOT / "ops" / "phone-over-internet.md").read_text(encoding="utf-8")
        # `[\w/]+` deliberately: the path has a slash in it, and a `\w+` pattern
        # here would have matched `phone` out of `phone/live` and passed while the
        # camera URL was wrong.
        rtsp = set(re.findall(r"rtsp://mediamtx:8554/([\w/]+)", guide))
        assert rtsp, "the guide must give the RTSP URL the camera uses"
        for url in self._real_urls():
            assert self._path(url) in rtsp, (
                f"{url} publishes to a path the guide never reads back from {rtsp}"
            )

    def test_the_read_permission_covers_the_readback_path(self, tmp_path: Path) -> None:
        """The camera worker is the anonymous reader. Scoping its permission to a
        path nobody publishes to gives an OFFLINE camera and a clean log."""
        rendered = self._rendered(tmp_path)
        allowed = {path for u in rendered.users for path in rendered.paths_allowed(u, "read")}
        for url in self._real_urls():
            assert self._path(url) in allowed, f"{self._path(url)!r} not readable: {allowed}"


class TestTheIngestConfigGeneratorRuns:
    """SAC-37 follow-up: run `ops/make-ingest-config.sh` for real, both modes.

    Every defect this feature has shipped got past tests that *inspected* the
    template and never rendered it. The first one wrote settings MediaMTX 1.x
    removed, and the test passed because it searched the file for a string. The
    file that reaches a public port is the RENDERED one, so that is what these
    tests produce and then parse.

    `-Open` mode exists because MediaMTX accepts RTMP credentials only as query
    parameters on the app segment, which a phone publisher does not send (see
    TestTheDocumentedRtmpUrl). The control moves to the firewall — but the
    *other* safety properties must survive the rewrite, which is the point of
    `test_open_mode_keeps_the_publish_scope`: an anonymous publisher that could
    also read the footage back, or invent paths, would be a much worse trade
    than the one being made deliberately.
    """

    @classmethod
    def _run(
        cls, tmp_path: Path, *args: str, env_lines: str | None = None
    ) -> tuple[int, str, Path]:
        """SAC-82 moved the render into `tests/ingestutil.py`: two copies of a helper
        that has to stay in step with the generator are two copies that will not."""
        if env_lines is None:
            env_lines = live_env()
        result = render(tmp_path, env_lines, *args)
        return result.returncode, result.output, result.path

    def test_password_mode_renders_the_configured_credentials(self, tmp_path: Path) -> None:
        code, output, rendered = self._run(tmp_path)
        assert code == 0, output
        config = yaml.safe_load(rendered.read_text(encoding="utf-8"))
        publisher = config["authInternalUsers"][0]
        assert (publisher["user"], publisher["pass"]) == ("phone", GOOD_PASS)

    def test_no_placeholder_survives_either_mode(self, tmp_path: Path) -> None:
        """A leftover `__PUBLISH_PASS__` would BE the password, on a public port."""
        for args in ((), ("--open",)):
            code, output, rendered = self._run(tmp_path / f"m{len(args)}", *args)
            assert code == 0, output
            assert "__PUBLISH_" not in rendered.read_text(encoding="utf-8"), args

    def test_open_mode_publishes_anonymously(self, tmp_path: Path) -> None:
        code, output, rendered = self._run(tmp_path, "--open")
        assert code == 0, output
        publisher = yaml.safe_load(rendered.read_text(encoding="utf-8"))["authInternalUsers"][0]
        assert publisher["user"] == "any"
        assert publisher["pass"] in (None, "")

    def test_open_mode_leaves_no_copy_of_the_password(self, tmp_path: Path) -> None:
        """Someone who switches to `-Open` because the password never worked should
        not still be shipping it in a file they now think is credential-free."""
        _, _, rendered = self._run(tmp_path, "--open")
        assert GOOD_PASS not in rendered.read_text(encoding="utf-8")

    def test_open_mode_keeps_the_publish_scope(self, tmp_path: Path) -> None:
        """Anonymous *publish to one path* is the deliberate trade. Anonymous read,
        or anonymous anything-goes, is not."""
        _, _, rendered = self._run(tmp_path, "--open")
        config = yaml.safe_load(rendered.read_text(encoding="utf-8"))
        users, declared = config["authInternalUsers"], list(config["paths"])
        assert users[0]["permissions"] == [{"action": "publish", "path": declared[0]}]
        assert users[1]["permissions"] == [{"action": "read", "path": declared[0]}]

    def test_open_mode_says_what_replaces_the_password(self, tmp_path: Path) -> None:
        """Silently removing the only access control would be the worst outcome
        here — the operator has to be told the firewall is now the control."""
        _, output, _ = self._run(tmp_path, "--open")
        lowered = output.lower()
        assert "anonymous" in lowered
        assert "ip" in lowered and "firewall" in lowered

    def test_both_modes_require_the_variables_compose_checks(self, tmp_path: Path) -> None:
        """docker-compose.yml marks MTX_PUBLISH_* with `:?`, so an unset value stops
        `up` before anything is mounted. If `--open` accepted an empty .env the
        failure would move from here to there, where the message tells you to run
        this script — which you just did."""
        for i, args in enumerate(((), ("--open",))):
            code, output, rendered = self._run(
                tmp_path / f"e{i}", *args, env_lines="MTX_PUBLISH_USER=phone\n"
            )
            assert code != 0, f"{args} accepted a .env compose will reject: {output}"
            assert not rendered.exists()

    def test_password_mode_refuses_a_password_that_cannot_work(self, tmp_path: Path) -> None:
        """':' splits the credential in an rtmp:// URL and '&' '=' '?' break the query
        string it has to travel in; the example value and a short one are simply
        weak. Each of these would otherwise fail later, as `authentication failed`,
        which is indistinguishable from every other cause of that message."""
        rejected = ("change-me-long-and-random", "short", "has:colon", "has=equals")
        for i, password in enumerate(rejected):
            code, output, rendered = self._run(
                tmp_path / f"p{i}",
                env_lines=f"MTX_PUBLISH_USER=phone\nMTX_PUBLISH_PASS={password}\n",
            )
            assert code != 0, f"{password!r} was accepted: {output}"
            assert not rendered.exists()

    def test_it_writes_the_file_compose_reads(self, tmp_path: Path) -> None:
        """The generator's output and the file MediaMTX opens have to be the same path.

        This used to assert the mount source literally began `./ops/mediamtx.yml:` — and
        its own docstring said that mount "creates a DIRECTORY there and mediamtx exits"
        if the paths disagree. Both halves of that were the SAC-93 defect: Docker creates
        the directory whenever the source is missing, agreement or not, and MediaMTX did
        not exit, it came up on defaults that allow anonymous publishing. So the mount is
        now `./ops` (committed, therefore never fabricated) with the file named as an
        argument, and the invariant this test is really about — the generator writes what
        compose reads — is asserted against the argument.
        """
        mediamtx = _compose()["services"]["mediamtx"]
        command = mediamtx["command"]
        named = " ".join(command) if isinstance(command, list) else str(command)
        assert named.endswith("/mediamtx.yml"), named
        assert any(
            named.startswith(str(m).split(":")[1].rstrip("/") + "/") for m in mediamtx["volumes"]
        ), (named, mediamtx["volumes"])
        _, _, rendered = self._run(tmp_path)
        assert rendered.is_file()
        assert rendered.name == Path(named).name

    def test_the_powershell_twin_substitutes_what_the_template_contains(self) -> None:
        """The operator this was built for is on Windows, and PowerShell cannot run
        here.

        `-Open` used to work by replacing an exact two-line block, and this test checked
        that literal against the template. SAC-82 made the credentials per camera, so
        both scripts now substitute placeholder TOKENS instead — the same failure is
        still possible (a renamed token in the template would have the .ps1 write a
        config with a placeholder in it), so the token names are what gets checked.
        Rule-by-rule parity between the two scripts lives in
        `tests/test_ingest_paths.py::TestTheTwoGeneratorsStayTwins`.
        """
        template = (REPO_ROOT / "ops" / "mediamtx.template.yml").read_text(encoding="utf-8")
        script = (REPO_ROOT / "ops" / "make-ingest-config.ps1").read_text(encoding="utf-8")

        import re

        literals = set(re.findall(r'"(__PUBLISH_[A-Z]+__)"', script))
        assert literals, "the .ps1 no longer names the placeholders it substitutes"
        for literal in literals:
            assert literal in template, (
                f"the .ps1 substitutes {literal}, which the template does not contain — "
                "-Open would silently leave a placeholder in the rendered file"
            )
        assert "-Open" in script and '"any"' in script


class TestTheIngestConfigIsARealPrecondition:
    """SAC-93. Port 1935 must not be able to come up without `ops/mediamtx.yml`.

    THE DEFECT THIS CLASS EXISTS FOR, and why the existing coverage did not catch it.

    `ops/mediamtx.yml` holds the publish password. It is gitignored and does not exist
    until `ops/make-ingest-config.*` renders it. `docker-compose.yml` bind-mounted it as
    a SINGLE FILE, and Docker fabricates a missing bind-mount source as an empty
    directory — so on a tree where the generator had never run, MediaMTX got no config
    and fell back to its built-in defaults. Those defaults are `user: any`, action
    `publish`, `ips: []`: measured against a real container, an anonymous stranger with
    no credentials gets `is publishing to path 'phone/live'`. On the one port this stack
    publishes to the internet, in front of a system with no login of its own (BRD C6,
    R-06), the publish password is the ENTIRE control.

    Two documented paths reached it, both measured on a clean archive of `main`:

      cp .env.example .env; docker compose --profile ingest config -q   -> exit 0
      real random password, generator not run; ops/deploy.sh --dry-run  -> exit 0

    `docker-compose.yml` claimed its `${VAR:?}` guards prevented exactly this. `:?`
    fires only on unset or empty, and every placeholder `.env.example` ships is a
    non-empty string, so the guard never fired — and it could not test for a file in any
    case. `grep -n mediamtx.yml ops/deploy.sh` returned nothing.

    THE TEST-SHAPE THAT MISSED IT is the reason this class is separate. The old
    assertion was `":?" in str(environment[key])` — the guard's *presence*. It would
    have passed on every broken version above, and it did. So nothing here inspects a
    check; every test below puts a tree into one exact state and asserts what the
    shipped code DOES about it, by exit code.
    """

    @staticmethod
    def _mediamtx() -> dict:
        return _compose()["services"]["mediamtx"]

    @staticmethod
    def _mounts() -> list[dict[str, str]]:
        """The mediamtx bind mounts, as `{source, target}` — long or short form."""
        parsed = []
        for mount in TestTheIngestConfigIsARealPrecondition._mediamtx()["volumes"]:
            if isinstance(mount, dict):
                parsed.append({"source": str(mount["source"]), "target": str(mount["target"])})
            else:
                source, target = str(mount).split(":")[:2]
                parsed.append({"source": source, "target": target})
        return parsed

    # ── The headline: the profile cannot validate its way past a missing config ──────

    def test_the_ingest_profile_is_refused_when_the_config_is_absent(self, tmp_path: Path) -> None:
        """The one assertion that had to exist and did not.

        `docker compose --profile ingest config -q` exits 0 with this file missing — it
        reads the compose file and cannot test the host, so no amount of compose
        validation can carry this. `ops/preflight-ingest.sh` is what tests the host, and
        this is the state it was written for: a fresh checkout, generator never run.
        """
        result = preflight(tmp_path, config_kind="absent", env=live_env())
        assert result.refused, (
            "the ingest preflight ACCEPTED a tree with no ops/mediamtx.yml. Port 1935 "
            f"would start with MediaMTX's built-in defaults, which allow anonymous "
            f"publishing from any address.\n{result.output}"
        )

    def test_the_refusal_names_the_generator_that_fixes_it(self, tmp_path: Path) -> None:
        """A refusal an operator cannot act on sends them looking for a way round it."""
        result = preflight(tmp_path, config_kind="absent", env=live_env())
        assert "make-ingest-config" in result.output, result.output

    def test_an_absent_config_is_diagnosed_as_absent(self, tmp_path: Path) -> None:
        """Each state gets its own diagnosis, and this test exists because a mutation
        proved it needed to.

        Deleting the existence check alone still produced exit 3 — `[ ! -s ]` is true for
        a file that is not there, so the empty-file branch caught it and said "is empty"
        about a file that did not exist. Refusing for a reason that is not the reason is
        the same class of fault as this whole ticket: the operator is told to re-render a
        file they never had, and the one true statement (it is missing) is the one they
        do not get. Exit code AND diagnosis, or the message drifts silently.
        """
        result = preflight(tmp_path, config_kind="absent", env=live_env())
        assert result.refused, result.output
        assert "does not exist" in result.output, (
            f"an absent config is not reported as absent:\n{result.output}"
        )
        assert "is empty" not in result.output, (
            f"an absent config is being reported as an empty one:\n{result.output}"
        )

    def test_deploy_keeps_the_markers_the_gate_is_tested_through(self) -> None:
        """The check has to be WIRED IN, not merely present — the whole defect was a
        guard that existed and did nothing.

        Whether it RUNS is tested by executing the shipped block:
        `tests/test_deploy_preflight.py::test_the_ingest_gate_refuses_a_deploy_with_no_rendered_config`.
        That test extracts the code between these markers, so this one only guards the
        markers. It is here rather than there because losing them would make that test
        skip its subject rather than fail — and this file is where the SAC-93 story is
        told.

        The first version of this test asserted `"preflight-ingest.sh" in deploy.sh` and
        nothing more. Replacing the call with `true ||` left it passing: the name was
        still in the comment above the call. A test that cannot tell an invocation from
        a mention has the same shape as the defect it is guarding.
        """
        deploy = (REPO_ROOT / "ops" / "deploy.sh").read_text(encoding="utf-8")
        for marker in ("# >>> preflight-ingest-gate", "# <<< preflight-ingest-gate"):
            assert marker in deploy, (
                f"{marker} is gone from ops/deploy.sh, so the test that RUNS the ingest "
                "gate has nothing to extract"
            )

    def test_the_operator_starting_it_by_hand_is_told_to_run_it(self) -> None:
        """`ops/deploy.sh` is not the only way port 1935 opens.
        ops/phone-over-internet.md §2 is how a hand-started `mediamtx` gets brought up,
        and a preflight only the deploy script knows about does not cover that path."""
        guide = (REPO_ROOT / "ops" / "phone-over-internet.md").read_text(encoding="utf-8")
        assert "preflight-ingest.sh" in guide, (
            "ops/phone-over-internet.md never mentions the preflight, so an operator "
            "running `docker compose --profile ingest up` by hand is not told to run it"
        )

    # ── Docker must not be able to fabricate the config ─────────────────────────────

    def test_docker_cannot_fabricate_the_config_path(self) -> None:
        """The root cause, asserted directly.

        A single-file bind mount whose source does not exist makes Docker CREATE A
        DIRECTORY there. `ops/mediamtx.yml` is generated and gitignored, so on a fresh
        checkout it never exists — which made the mount itself the bug. The mount source
        must be a path that is committed and therefore always present.
        """
        ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for mount in self._mounts():
            source = mount["source"].removeprefix("./")
            assert source not in ignored.split(), (
                f"mediamtx bind-mounts {mount['source']}, which .gitignore names. A "
                "gitignored source does not exist on a fresh checkout, and Docker "
                "fabricates a missing bind-mount source as an empty directory — so "
                "MediaMTX would start with no config and no publish authentication"
            )
            assert (REPO_ROOT / source).exists(), (
                f"mediamtx bind-mounts {mount['source']}, which is not in the "
                "repository, so Docker will invent it"
            )

    def test_mediamtx_is_handed_the_config_path_explicitly(self) -> None:
        """Mounting the directory is only half of it. MediaMTX searches for a config when
        it is given no argument, and finding none it runs on built-in defaults that allow
        anonymous publishing. Named as an argument, it opens that exact path itself and
        exits 1 when it cannot: `open /ops/mediamtx.yml: no such file or directory`, or
        `read /ops/mediamtx.yml: is a directory`. That is what makes a raw
        `docker compose --profile ingest up` fail closed rather than fail open.
        """
        command = self._mediamtx().get("command")
        assert command, (
            "mediamtx is given no config argument, so it falls back to searching — and "
            "on finding nothing it serves 1935 with anonymous publish permitted"
        )
        named = " ".join(command) if isinstance(command, list) else str(command)
        assert named.endswith("mediamtx.yml"), named
        # The argument has to land inside something actually mounted, or it names a path
        # that only ever exists in the image.
        targets = [m["target"].rstrip("/") for m in self._mounts()]
        assert any(named.startswith(f"{target}/") for target in targets), (
            f"the config argument {named} is not under any mount: {targets}"
        )

    def test_mediamtx_is_passed_no_auth_setting_in_its_environment(self) -> None:
        """The other door into the same room, and the limit on what the preflight can
        promise.

        MEASURED: a container running the fully authenticated `ops/mediamtx.yml`, started
        with `MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish` — that ONE variable,
        nothing else — accepts an ANONYMOUS publish, `is publishing to path 'phone/live'`.
        `MTX_AUTHINTERNALUSERS_0_USER=any` on its own does not: `authentication failed`.
        The verdict is the server log in both cases because ffmpeg exits 0 either way.
        MediaMTX takes configuration from the environment as well as the file, and the
        environment wins. This docstring said the recipe was both variables together; one
        is enough, and the two-variable form understated it.

        So `ops/preflight-ingest.sh` reading the config file can never certify the running
        server; it says so in its own pass message. This test covers the half the preflight
        cannot: no compose file in this repository may hand MediaMTX an auth setting that
        silently overrides the file the preflight just checked.

        EVERY compose file, not `docker-compose.yml`. The version of this check that
        shipped read the base file alone, and a mutation that put
        `MTX_AUTHINTERNALUSERS_0_USER: any` in `docker-compose.gpu.yml` passed a green
        suite — while the documented GPU invocation is
        `-f docker-compose.yml -f docker-compose.gpu.yml`, so the hole sat exactly where
        the documentation sends operators. The companion tests below assert the same
        property against what `docker compose` actually RESOLVES; this one is the
        file-level sweep, and it needs no Docker.

        EVERY SPELLING of "every compose file", too. The glob was `docker-compose*.yml`,
        which is not `docker-compose*.yaml`, and a `docker-compose.override.yaml` carrying
        an anonymous-publish variable survived this sweep and the whole suite. The patterns
        are now `COMPOSE_FILE_GLOBS` and
        `test_compose_file_discovery_covers_every_spelling_compose_loads` checks them
        against a directory built to hold one file per spelling.

        AND AN UNREADABLE VARIABLE NAME IS A FAILURE HERE, not a pass. A list-form entry
        whose text before the `=` is interpolated (`- ${INJECT}`) does not contain the name
        production sets, and both halves of this control read a different name than the
        container gets. See `unreadable_environment_entries` for the measurement.

        THE FAMILY, not one member. Narrowing the prefix to `MTX_AUTHMETHOD` was itself a
        surviving mutation: `authInternalUsers`, `authHTTPAddress` and `authJWTJWKS` are
        all reachable as `MTX_AUTH*` and each one is sufficient on its own.

        `MTX_PUBLISH_USER` / `MTX_PUBLISH_PASS` are present and are NOT such settings —
        no `publishUser`/`publishPass` parameter exists in MediaMTX 1.x, which is the
        whole reason the password is substituted into the YAML. Measured: MediaMTX 1.9.3
        starts normally with both set and ignores them. They are here as a compose-level
        `:?` precondition on `.env`, nothing more.
        """
        for path in compose_files():
            parsed = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            for name, service in (parsed.get("services") or {}).items():
                for key in environment_keys(service):
                    assert not key.upper().startswith("MTX_AUTH"), (
                        f"{path.name} passes {key} to the {name} service. MediaMTX reads "
                        "configuration from the environment and the environment OVERRIDES "
                        "the config file, so this silently replaces the publish "
                        "authentication that ops/preflight-ingest.sh just verified in "
                        "ops/mediamtx.yml"
                    )
                if name != "mediamtx":
                    continue
                unreadable = unreadable_environment_entries(service)
                assert not unreadable, (
                    f"{path.name} gives the mediamtx service an `environment:` entry whose "
                    f"VARIABLE NAME is interpolated, so this file does not contain the name "
                    f"production will set: {unreadable}. Neither half of this control can "
                    "read it — the per-file sweep sees the literal `${...}`, and the "
                    "resolved sweep runs against .env.example while production resolves "
                    "against .env — so an MTX_AUTH* setting hidden behind one is invisible "
                    "to both. Measured: `- ${INJECT}` with INJECT set in a gitignored .env "
                    "puts MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish on the "
                    "container while both sweeps pass. Spell the name out; interpolate the "
                    "VALUE if something has to vary"
                )

    def test_no_documented_invocation_resolves_to_a_mediamtx_auth_setting(self) -> None:
        """The same property asked of the merged result rather than of the files.

        A per-file sweep answers "does any file contain this". The question that decides
        whether port 1935 is safe is "does the stack an operator is TOLD to start contain
        this after compose has merged every `-f`", and those differ: compose merges
        `environment:` key by key across overlays, so a setting can arrive from a file the
        base never mentions. This runs `docker compose config` — the real merge — for each
        documented invocation and scans every service in the result.

        WHAT THIS ACTUALLY COVERS, stated because the count is easy to inflate. The
        overlays are DISCOVERED (`docker-compose*.yml` minus the base), and the profiles
        are the ones `docker-compose.yml` itself declares, plus the default of naming
        none. Today that is one overlay and one declared profile — `ingest`, on
        `mediamtx` — so four resolutions, of which two contain `mediamtx` at all. It is
        NOT "eight combinations": `gpu` is an OVERLAY FILE, not a compose profile, so
        `--profile gpu` selects nothing and `COMPOSE_PROFILES=gpu` resolves identically to
        naming no profile at all. Counting those spellings as separate coverage is how a
        four-case test gets reported as an eight-case one. A new overlay or a new
        `profiles:` value is picked up here without editing this test.

        `.env.example` is the env file, because it is committed and it is what
        `docs/LOCAL-SETUP.md` tells an operator to copy — so this resolves on a fresh
        checkout, needs no `.env`, and cannot read a developer's real credentials. Only
        variable NAMES are ever put in a failure message.
        """
        base = REPO_ROOT / "docker-compose.yml"
        overlays = [path for path in compose_files() if path != base]
        assert overlays, (
            "no overlay files were discovered, so this test resolved only the base file "
            "and the GPU invocation the documentation publishes went unchecked"
        )
        profiles = declared_profiles()
        assert "ingest" in profiles, (
            f"docker-compose.yml declares no `ingest` profile ({sorted(profiles)}); the "
            "mediamtx service is the whole subject of this test and a resolution that "
            "omits it asserts nothing"
        )

        saw_mediamtx = False
        for overlay in [None, *overlays]:
            for profile in [None, *sorted(profiles)]:
                resolved = resolve_compose(overlay, profile)
                services = resolved.get("services") or {}
                if "mediamtx" in services:
                    saw_mediamtx = True
                where = (
                    " ".join(
                        filter(
                            None,
                            [
                                overlay.name if overlay else "",
                                f"--profile {profile}" if profile else "",
                            ],
                        )
                    )
                    or "docker-compose.yml alone"
                )
                for name, service in services.items():
                    for key in environment_keys(service):
                        assert not key.upper().startswith("MTX_AUTH"), (
                            f"`docker compose config` for [{where}] resolves {key} onto "
                            f"the {name} service. MediaMTX reads configuration from the "
                            "environment and the environment OVERRIDES the config file, "
                            "so this silently replaces the publish authentication that "
                            "ops/preflight-ingest.sh just verified in ops/mediamtx.yml"
                        )
        assert saw_mediamtx, (
            "no resolution contained the mediamtx service, so this test passed without "
            "looking at the container the assertion is about"
        )

    def test_a_bare_docker_compose_up_resolves_to_no_mediamtx_auth_setting(self) -> None:
        """THE INVOCATION THE DOCUMENTATION ACTUALLY PUBLISHES, which the sweeps above
        cannot see.

        `ops/phone-over-internet.md` §2 and `docs/LOCAL-SETUP.md` both tell an operator to
        run a bare `docker compose --profile ingest up`. Compose then discovers its own
        files, and `docker-compose.override.yml` / `.yaml` is loaded by that path and by no
        other. EVERY `-f` on a compose command line REPLACES that discovery, so the
        explicit-`-f` sweep above never reads the override file no matter how many overlays
        it is handed.

        The two together were exactly enough to lose the port. MEASURED on this tree, a
        `docker-compose.override.yaml` containing

            services:
              mediamtx:
                environment:
                  MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION: publish

        resolved that variable onto the mediamtx service under a bare
        `docker compose --profile ingest config`, resolved NOTHING under
        `-f docker-compose.yml`, and passed the full suite at 2002 passed / 8 skipped,
        exit 0 — the file-level sweep missing it because `.yaml` was outside its glob, and
        the resolved sweep missing it because explicit `-f` had switched discovery off.
        That is the same defect this PR criticises in the old base-file-only check: a
        control that reads a narrower set of files than production does.

        `test_the_bare_resolution_really_reads_an_auto_discovered_override` below proves
        this assertion can fire, by running the same resolver against a directory that has
        one.
        """
        profiles = declared_profiles()
        assert "ingest" in profiles, (
            f"docker-compose.yml declares no `ingest` profile ({sorted(profiles)}); the "
            "mediamtx service is the whole subject of this test"
        )
        saw_mediamtx = False
        for profile in [None, *sorted(profiles)]:
            resolved = resolve_auto_discovered(REPO_ROOT, profile)
            services = resolved.get("services") or {}
            saw_mediamtx = saw_mediamtx or "mediamtx" in services
            where = f"--profile {profile}" if profile else "no --profile"
            for name, service in services.items():
                for key in environment_keys(service):
                    assert not key.upper().startswith("MTX_AUTH"), (
                        f"a bare `docker compose {where} config` — no `-f`, so compose "
                        f"discovers its own files — resolves {key} onto the {name} "
                        "service. That is the invocation the guide publishes, and "
                        "MediaMTX's environment OVERRIDES the config file that "
                        "ops/preflight-ingest.sh just verified"
                    )
        assert saw_mediamtx, (
            "no bare resolution contained the mediamtx service, so this test passed "
            "without looking at the container the assertion is about"
        )

    def test_the_bare_resolution_really_reads_an_auto_discovered_override(
        self, tmp_path: Path
    ) -> None:
        """Proof that the assertion above can fire — the guard this project has added dead
        seven times.

        A test that only ever runs against a clean tree cannot distinguish "compose
        discovered the override and it was clean" from "compose never looked". So the same
        resolver is pointed at a directory that holds the base file and a
        `docker-compose.override.yaml`, and it has to come back with the variable. In
        `tmp_path` rather than REPO_ROOT: a test that writes a compose file into the
        repository root is a test that leaves one there when it fails.
        """
        shutil.copy(REPO_ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
        (tmp_path / "docker-compose.override.yaml").write_text(
            "services:\n"
            "  mediamtx:\n"
            "    environment:\n"
            "      MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION: publish\n",
            encoding="utf-8",
        )
        resolved = resolve_auto_discovered(tmp_path, "ingest")
        mediamtx = (resolved.get("services") or {}).get("mediamtx") or {}
        keys = [key for key in environment_keys(mediamtx) if key.upper().startswith("MTX_AUTH")]
        assert keys == ["MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION"], (
            "a bare `docker compose config` in a directory containing "
            "docker-compose.override.yaml did NOT resolve the variable that file sets "
            f"(found {keys}). Either automatic discovery is not being exercised — some "
            "`-f` crept back into resolve_auto_discovered, which switches it off — or the "
            "override filename compose loads has changed. Until this passes, the sweep "
            "above is asserting nothing about auto-discovered files"
        )

    def test_compose_file_discovery_covers_every_spelling_compose_loads(
        self, tmp_path: Path
    ) -> None:
        """`docker-compose*.yml` was the glob, and `.yaml` is not `.yml`.

        A `docker-compose.override.yaml` setting an anonymous-publish variable survived the
        file sweep for that one reason. Asked of a directory built to contain one file per
        spelling compose looks for, so the answer is a count and not a reading of the
        pattern string.
        """
        spellings = [
            "docker-compose.yml",
            "docker-compose.override.yml",
            "docker-compose.override.yaml",
            "docker-compose.gpu.yaml",
            "compose.yaml",
            "compose.override.yml",
        ]
        for name in spellings:
            (tmp_path / name).write_text("services: {}\n", encoding="utf-8")
        (tmp_path / "notcompose.yml").write_text("services: {}\n", encoding="utf-8")
        found = {path.name for path in compose_files_in(tmp_path)}
        missing = sorted(set(spellings) - found)
        assert not missing, (
            f"compose file discovery misses {missing}. `docker compose` loads those names "
            "on its own, so a file the sweep cannot see is a file production reads and "
            "this control does not"
        )
        assert "notcompose.yml" not in found, sorted(found)

    def test_the_generator_still_writes_the_file_compose_reads(self, tmp_path: Path) -> None:
        """The two halves have to agree. A fix that moved the mount without moving the
        generator's output — or the reverse — reads as correct in either file alone and
        leaves the port exactly as exposed as before.
        """
        rendered = default_render(tmp_path)
        assert rendered.path.name == "mediamtx.yml"
        named = self._mediamtx()["command"]
        named = " ".join(named) if isinstance(named, list) else str(named)
        mount = next(m for m in self._mounts() if named.startswith(m["target"].rstrip("/") + "/"))
        inside = named[len(mount["target"].rstrip("/")) + 1 :]
        source = Path(mount["source"].removeprefix("./")) / inside
        assert source == Path("ops/mediamtx.yml"), (
            f"compose reads {source}, the generator writes ops/mediamtx.yml — a "
            f"rendered config nothing mounts protects nothing"
        )

    # ── The directory an affected operator already has ──────────────────────────────

    def test_a_directory_at_the_config_path_is_diagnosed_as_a_directory(
        self, tmp_path: Path
    ) -> None:
        """Anyone who already hit this has a DIRECTORY at ops/mediamtx.yml — Docker put
        it there. "File not found" would not match what they see: `ls` shows the name,
        so a not-found message reads as a broken check and invites working around it.
        """
        result = preflight(tmp_path, config_kind="directory", env=live_env())
        assert result.refused, result.output
        lowered = result.output.lower()
        assert "director" in lowered, (
            f"the directory case is not named as a directory:\n{result.output}"
        )
        assert "rmdir" in lowered, (
            "the message does not say how to clear the directory. The generator cannot "
            f"overwrite it — it fails with a bare `Is a directory`:\n{result.output}"
        )

    def test_the_windows_self_check_also_separates_the_directory_case(self) -> None:
        """`ops/preflight-ingest.sh` has no PowerShell twin, so on Windows the operator's
        diagnostic is `ops/check-ingest.ps1`. `Test-Path` alone answers TRUE for a
        directory, which made that script report a config that declared no paths — a
        confident wrong diagnosis of a real problem."""
        script = (REPO_ROOT / "ops" / "check-ingest.ps1").read_text(encoding="utf-8")
        assert "-PathType Container" in script, (
            "check-ingest.ps1 does not distinguish a directory at ops\\mediamtx.yml from "
            "the rendered file; Test-Path is true for both"
        )
        assert "-PathType Leaf" in script

    # ── The other shapes of "the file is there and still wrong" ─────────────────────

    def test_an_empty_config_is_refused(self, tmp_path: Path) -> None:
        """Still refused — but NOT for the reason this test and two shipped messages used
        to give.

        The claim was that MediaMTX runs an empty config on built-in defaults "which allow
        anonymous publishing". MEASURED against bluenviron/mediamtx:1.9.3, publishing to
        `phone/live` with and without credentials, using the server log as the oracle:
        BOTH are refused, with `closed: path 'phone/live' is not configured` (ffmpeg exits
        187). An empty config declares no paths, and MediaMTX will not accept a stream on
        a path nobody configured. Empty is FAIL-CLOSED.

        It is still a refusal because no video can ever arrive, which is its own silent
        wrong answer: the port listens, the log says `configuration loaded`, and the count
        is simply absent. But the reason had to be corrected — an alarming wrong reason is
        still a wrong reason, and it is the one an operator triages from.
        """
        result = preflight(tmp_path, config_kind="empty", env=live_env())
        assert result.refused, result.output
        lowered = result.output.lower()
        assert "not configured" in lowered or "declares no paths" in lowered, (
            "the empty-config refusal does not say what actually happens (every publish "
            f"refused as an unconfigured path):\n{result.output}"
        )
        assert "anonymous" not in lowered, (
            "the empty-config refusal claims anonymous publishing again. Measured: every "
            f"publish to an empty config is refused, not accepted:\n{result.output}"
        )

    def test_neither_shipped_script_says_an_empty_config_allows_anonymous_publishing(
        self, tmp_path: Path
    ) -> None:
        """The two messages F3 named, pinned in both scripts — by RUNNING both.

        `ops/preflight-ingest.sh` and `ops/check-ingest.ps1` each told the operator that an
        empty `ops/mediamtx.yml` would leave MediaMTX "running on defaults which allow
        anonymous publishing". Measured across five config shapes: an empty config declares
        no paths and MediaMTX refuses EVERY publish, anonymous and credentialled alike,
        with `closed: path 'phone/live' is not configured`. Those messages were wrong in
        the frightening direction rather than the comfortable one, which is why they
        survived review — but a security tool whose stated cause is wrong cannot be
        calibrated against, and the next person to read it goes hunting for a breach that
        is not there.

        THIS TEST USED TO EXTRACT THE POWERSHELL BRANCH AS TEXT, because its docstring said
        the script "cannot be run here". That was false — pwsh 7 runs here — and the
        extraction was pinned to a `}` in column zero, so it silently widened to the whole
        file the moment the branch moved inside a function, and the whole file legitimately
        discusses anonymous publishing. Both scripts are now RUN and their real output read,
        which is what the shell half always did.
        """
        empty_sh = preflight(tmp_path / "sh", config_kind="empty", env=live_env())
        empty_ps = check_ingest(tmp_path / "ps", config_kind="empty")
        for label, output in (
            ("ops/preflight-ingest.sh", empty_sh.output),
            ("ops/check-ingest.ps1", empty_ps.output),
        ):
            lowered = output.lower()
            assert "anonymous" not in lowered, (
                f"{label} tells the operator an EMPTY config allows anonymous publishing. "
                "Measured against mediamtx:1.9.3: an empty config declares no paths and "
                f"every publish is refused with 'path ... is not configured'.\n{output}"
            )
            assert "not configured" in lowered, (
                f"{label} does not tell the operator what actually happens to an empty "
                f"config (every publish refused as an unconfigured path):\n{output}"
            )

    def test_an_unrendered_template_is_refused(self, tmp_path: Path) -> None:
        """A file copied from the template rather than rendered from it makes the
        literal text `__PUBLISH_PASS__` the publish password."""
        result = preflight(tmp_path, config=template_text(), env=live_env())
        assert result.refused, result.output
        assert "__PUBLISH_" in result.output, result.output

    # ── The config exists, is well-formed, and STILL SETS NO PASSWORD ───────────────
    #
    # The second round of SAC-93. "The file exists" was the first fix and it let through
    # the case below with exit 0 and the words "Port 1935 will start with the credentials
    # in ops/mediamtx.yml" — a config with no credentials in it at all.
    #
    # Every expectation in this section was MEASURED against bluenviron/mediamtx:1.9.3
    # before it was asserted, by starting the server on a loopback port with that exact
    # config and publishing to it with ffmpeg. The oracle is the SERVER LOG line
    # `is publishing to path`, and not ffmpeg's exit code: ffmpeg exits 0 on a publish the
    # server refused at the auth layer, so an ffmpeg-only test of this would have
    # concluded that authentication does not work at all.
    #
    #   config shape                     anonymous publish   credentialled publish
    #   ------------------------------   -----------------   ---------------------
    #   full render (authenticated)      REFUSED             accepted
    #   no authInternalUsers key         ACCEPTED  <- gap    accepted
    #   authInternalUsers: (empty)       refused             refused
    #   --open render (user: any)        accepted            accepted
    #   empty file                       refused             refused

    #: A config that declares a path and carries no auth block whatsoever. Well-formed
    #: YAML, plausible, and MediaMTX serves it with `user: any` + publish.
    NO_AUTH_CONFIG = (
        "logLevel: info\nrtmp: yes\nrtmpAddress: :1935\n"
        "pathDefaults:\n  source: publisher\npaths:\n  phone/live:\n"
    )

    def test_a_config_that_sets_no_publish_password_is_refused(self, tmp_path: Path) -> None:
        """THE F1 CASE, and the reason this section exists.

        Measured: mediamtx:1.9.3 given this config logs `is publishing to path
        'phone/live'` for an ffmpeg publish carrying NO credentials. With the
        `authInternalUsers` key absent MediaMTX does not fail closed — it falls back to a
        built-in default of `user: any` with a `publish` permission and an empty IP list.

        Before this check the preflight exited 0 here and printed "Port 1935 will start
        with the credentials in ops/mediamtx.yml", which is the defect this whole ticket
        is about wearing the fix's clothes: a stated protection that is not there.
        """
        result = preflight(tmp_path, config=self.NO_AUTH_CONFIG, env=live_env())
        assert result.refused, (
            "a config that sets no publish password at all was accepted, and the port "
            f"would have started on MediaMTX's anonymous defaults:\n{result.output}"
        )
        # The MESSAGE is asserted, not only the exit code, and that is deliberate.
        # Removing this branch is an EQUIVALENT MUTANT on exit code alone: the
        # "no authenticated publisher for a declared path" check downstream also refuses
        # this config, so the gate stays shut either way. What changes is what the
        # operator is told — "no authInternalUsers block" points at the missing block,
        # while "no authenticated publisher" reads like a permissions typo. This ticket is
        # about a message that misdirected, so the messages are part of the contract.
        assert "authInternalUsers" in result.output, (
            "the refusal does not name the missing authInternalUsers block, so it "
            "describes a symptom rather than the cause the operator has to fix:\n"
            f"{result.output}"
        )

    def test_stripping_the_auth_block_out_of_a_real_render_is_refused(self, tmp_path: Path) -> None:
        """The same gap by the route an operator actually travels.

        Not a hand-built fixture: take the file the generator produces and delete the
        block a hand-edit, a partial backup restore, or a copy of a pre-1.x template
        would have lost. Everything else about the file stays exactly right, which is
        what makes it dangerous — it reads as complete.
        """
        good = default_render(tmp_path / "render")
        lines = good.text.splitlines(keepends=True)
        kept, dropping = [], False
        for line in lines:
            if line.startswith("authInternalUsers:"):
                dropping = True
                continue
            if dropping and (line.startswith((" ", "\t", "#")) or not line.strip()):
                continue
            dropping = False
            kept.append(line)
        stripped = "".join(kept)
        # Asserted against the PARSED document, not the text: the file's own header
        # comment discusses `authInternalUsers`, so a substring test would fail on prose
        # while the key was genuinely gone — and would pass if the key survived inside a
        # differently-worded comment. The parse is the thing MediaMTX and the preflight
        # both act on.
        parsed = yaml.safe_load(stripped)
        assert "authInternalUsers" not in parsed, sorted(parsed)
        assert "phone/live" in parsed["paths"], (
            "the surgery removed the declared path too, so this is the empty-config case "
            "and not the case this test claims to cover"
        )

        result = preflight(tmp_path / "check", config=stripped, env=live_env())
        assert result.refused, (
            f"a real render with its auth block deleted was accepted:\n{result.output}"
        )

    def test_the_camera_workers_anonymous_read_entry_is_not_read_as_anonymous_publish(
        self, tmp_path: Path
    ) -> None:
        """Why "does the file contain `user: any`?" is the WRONG check, and would have
        been a second false guard rather than a fix.

        EVERY correct render contains `user: any` — the camera worker, which reads the
        stream back over port 8554 and is anonymous on purpose because the alternative is
        a second password inside a stream URL that the dashboard displays. A string test
        for `user: any` would refuse every correct config; a string test for
        `authInternalUsers` would accept the `--open` one. The question is scoped to the
        ACTION, so the correct render has to pass with that entry present.
        """
        good = default_render(tmp_path / "render")
        assert "user: any" in good.text, (
            "the render no longer has the anonymous reader this test is about; if that "
            "changed on purpose, this test needs rewriting rather than deleting"
        )
        result = preflight(tmp_path / "check", config=good.text, env=live_env())
        assert result.returncode == 0, (
            "the anonymous READ entry was read as an anonymous publish grant, so a "
            f"correct config is refused:\n{result.output}"
        )

    def test_an_open_render_is_refused_until_it_is_acknowledged(self, tmp_path: Path) -> None:
        """`--open` is a supported mode and also indistinguishable, in the file, from a
        config that lost its credentials. So the file cannot decide it and the operator
        has to: refused by default, accepted with INGEST_ALLOW_ANONYMOUS=1.

        Measured: the `--open` render accepts an anonymous ffmpeg publish. That is the
        documented intent — its control is the firewall — but nothing in the config says
        whether that was chosen or lost, and silently passing it is what the last version
        of this script did for every credential-less config.
        """
        opened = render_ok(tmp_path / "render", live_env(), "--open")
        assert "user: any" in opened.text

        refused = preflight(tmp_path / "refuse", config=opened.text, env=live_env())
        assert refused.refused, (
            f"anonymous publishing was accepted with no acknowledgement:\n{refused.output}"
        )
        # As above: dropping this branch leaves the gate shut via the declared-path check,
        # so only the message distinguishes them — and "anonymous publishing is enabled"
        # is the sentence that tells the operator whether to fix the config or the
        # firewall.
        assert "ANONYMOUS" in refused.output, (
            "the refusal does not say that the config allows anonymous publishing, which "
            "is the one fact that decides what the operator does next:\n"
            f"{refused.output}"
        )

        allowed = preflight(
            tmp_path / "allow",
            config=opened.text,
            env=live_env(),
            extra_env={"INGEST_ALLOW_ANONYMOUS": "1"},
        )
        assert allowed.returncode == 0, (
            "a deliberate --open render cannot be deployed even when acknowledged, which "
            f"makes the gate one an operator has to route around:\n{allowed.output}"
        )
        assert "ANONYMOUS" in allowed.output, (
            "the acknowledged run does not say that anonymous publishing is on. An "
            "acknowledged risk that prints like a clean pass is not acknowledged:\n"
            f"{allowed.output}"
        )

    def test_the_acknowledgement_does_not_excuse_a_missing_config(self, tmp_path: Path) -> None:
        """The acknowledgement is scoped to "anonymous is deliberate" and must not become
        a blanket --force. A missing config is still a missing config."""
        result = preflight(
            tmp_path,
            config_kind="absent",
            env=live_env(),
            extra_env={"INGEST_ALLOW_ANONYMOUS": "1"},
        )
        assert result.refused, result.output
        assert "does not exist" in result.output, (
            "an absent config acknowledged as anonymous is refused, but for the wrong "
            "stated reason — the message has to say the file is missing, not that it is "
            f"empty:\n{result.output}"
        )

    def test_the_acknowledgement_variable_refuses_every_spelling_but_one(
        self, tmp_path: Path
    ) -> None:
        """`INGEST_ALLOW_ANONYMOUS` decides whether an internet-facing port may run with
        no publish password. It used to be `case ... in 1|true|TRUE|yes|YES)`, and only
        `1` was ever tested.

        A list of accepted spellings is a list that other spellings are silently ABSENT
        from: `True`, `Yes`, `on`, `y` and `2` all read as OFF under that case, and an
        operator who typed one believed they had acknowledged. Two ways to be wrong, and
        the dangerous one is a typo read as ON. So the contract is EXACTLY `1` for on and
        `0`/unset for off, and anything else is exit 4 — the CALL is wrong, nothing about
        the host was examined, and refusing to interpret is the only reading with no
        silent case.

        Exit 4 and not 3 is the load-bearing part of the assertion. Both are non-zero, so
        a test that only checked "did not pass" would go green on a script that read
        `true` as OFF and then refused for some entirely different reason.
        """
        good = default_render(tmp_path / "render")
        misuses = (
            "true",
            "TRUE",
            "True",
            "yes",
            "YES",
            "Yes",
            "on",
            "y",
            "2",
            "01",
            " 1",
            "1 ",
            "-1",
        )
        # Numbered, not slugged from the value: `" 1"` and `"1 "` slug to the same name,
        # and the second run then reuses the first run's tree instead of building its own.
        for index, value in enumerate(misuses):
            result = preflight(
                tmp_path / f"misuse-{index}",
                config=good.text,
                env=live_env(),
                extra_env={"INGEST_ALLOW_ANONYMOUS": value},
            )
            assert result.returncode == PREFLIGHT_MISUSED, (
                f"INGEST_ALLOW_ANONYMOUS={value!r} exited {result.returncode}, not "
                f"{PREFLIGHT_MISUSED}. Every spelling but `1` and `0` has to be refused as "
                "a misuse; read as OFF it is a silent no-op an operator believes in, and "
                f"read as ON it waves anonymous publishing through:\n{result.output}"
            )

        # And the two that ARE the contract still work, or this is a blanket refusal.
        for value in ("0", ""):
            result = preflight(
                tmp_path / f"off-{value or 'empty'}",
                config=good.text,
                env=live_env(),
                extra_env={"INGEST_ALLOW_ANONYMOUS": value},
            )
            assert result.returncode == 0, (
                f"INGEST_ALLOW_ANONYMOUS={value!r} means OFF and a fully authenticated "
                f"config still has to pass:\n{result.output}"
            )

    def test_a_misspelled_acknowledgement_never_opens_the_port(self, tmp_path: Path) -> None:
        """The direction that matters. Whatever the script does with a value it does not
        recognise, it must not be "treat it as the acknowledgement" — that is anonymous
        publishing waved through by a typo."""
        opened = render_ok(tmp_path / "render", live_env(), "--open")
        for value in ("true", "yes", "TRUE", "on", "2"):
            result = preflight(
                tmp_path / f"open-{value}",
                config=opened.text,
                env=live_env(),
                extra_env={"INGEST_ALLOW_ANONYMOUS": value},
            )
            assert result.returncode != 0, (
                f"INGEST_ALLOW_ANONYMOUS={value!r} was read as the acknowledgement and an "
                f"anonymous-publish config passed the gate:\n{result.output}"
            )

    def test_the_acknowledgement_is_reported_on_every_pass_it_is_in_force_for(
        self, tmp_path: Path
    ) -> None:
        """It PERSISTS. It is read from the environment, and an exported variable does not
        expire: set once for a deliberate `--open` deploy, it is still set for the next
        deploy from that shell, and for every deploy from a profile or unit file that
        exported it.

        So the run where it silently matters is a LATER run, on a config nobody meant to
        open — and the version of this script that printed nothing unless the
        acknowledgement was actually exercised gave the operator no way to notice. This
        asserts the notice on a FULLY AUTHENTICATED config, which is the pass where the
        acknowledgement changed nothing and is therefore invisible.
        """
        good = default_render(tmp_path / "render")
        held = preflight(
            tmp_path / "in-force",
            config=good.text,
            env=live_env(),
            extra_env={"INGEST_ALLOW_ANONYMOUS": "1"},
        )
        assert held.returncode == 0, held.output
        assert "IN FORCE" in held.output, (
            "the acknowledgement was in force on a passing run and the run said nothing "
            f"about it, which is how it stays set for deploys nobody meant it for:\n{held.output}"
        )
        assert "INGEST_ALLOW_ANONYMOUS" in held.output, (
            "the notice does not name the variable, so an operator cannot find what to "
            f"unset:\n{held.output}"
        )
        assert "PERSISTS" in held.output or "unset" in held.output, (
            "the notice does not say that an exported value stays set for later runs. "
            f"That persistence is the whole reason it is printed:\n{held.output}"
        )
        assert "skipped" in held.output.lower() or "PERMITS" in held.output, (
            "the notice does not say what the acknowledgement permits, so it reads as a "
            f"warning with no content:\n{held.output}"
        )

        # The other half: a run with no acknowledgement must not print one. A notice on
        # every pass regardless of state is a notice that carries no information.
        clean = preflight(tmp_path / "clean", config=good.text, env=live_env())
        assert clean.returncode == 0, clean.output
        assert "IN FORCE" not in clean.output, (
            f"a run with no acknowledgement claims one is in force:\n{clean.output}"
        )

        # And it names WHERE it came from, because the two channels are found in different
        # places: an exported variable, or an argument in whatever invoked the script.
        flagged = preflight(
            tmp_path / "flag", "--allow-anonymous", config=good.text, env=live_env()
        )
        assert flagged.returncode == 0, flagged.output
        assert "--allow-anonymous" in flagged.output, (
            "the notice does not distinguish the command-line flag from the environment "
            f"variable, so it sends the operator looking in the wrong place:\n{flagged.output}"
        )

    def test_a_publish_grant_with_no_user_name_is_refused_and_told_the_truth(
        self, tmp_path: Path
    ) -> None:
        """`user: ""` with a `publish` permission, both halves of it.

        Dropping this branch is a mutation that SURVIVED: with it gone the empty-name
        entry falls through to "a named user with a password" and `user: "" pass: <real>`
        is read as an AUTHENTICATED publisher, so the config passes.

        And the message it used to carry was false for half the shape. Measured against
        bluenviron/mediamtx:1.9.3, verdict read from the SERVER LOG both times because
        ffmpeg exits 0 on a publish the server refused at the auth layer:

          user: ""  pass: ""       anonymous publish ACCEPTED
                                   `is publishing to path 'phone/live'`
          user: ""  pass: <real>   anonymous publish REFUSED
                                   `closed: authentication failed`

        The two halves behave OPPOSITELY and the old single message asserted the first
        outcome for both. Both are refused — the generator writes neither — but a security
        message nobody can calibrate against is the fault this ticket is about, so each
        half is now told the truth about itself.
        """

        def config(password: str) -> str:
            return (
                "authMethod: internal\n"
                "authInternalUsers:\n"
                '  - user: ""\n'
                f"    pass: {password}\n"
                "    permissions:\n"
                "      - action: publish\n"
                "        path: phone/live\n"
                "paths:\n  phone/live:\n"
            )

        wide_open = preflight(tmp_path / "open", config=config('""'), env=live_env())
        assert wide_open.refused, (
            "a publish grant with no user name and no password was accepted. Measured, "
            f"that config accepts an anonymous publish:\n{wide_open.output}"
        )
        assert "NO USER NAME" in wide_open.output, (
            f"the refusal does not name the shape it found:\n{wide_open.output}"
        )
        assert "ACCEPTED" in wide_open.output, (
            "the empty-name-empty-password half does accept an anonymous publish and the "
            f"message has to say so — that is what decides urgency:\n{wide_open.output}"
        )

        with_password = preflight(tmp_path / "pass", config=config(GOOD_PASS), env=live_env())
        assert with_password.refused, (
            "a publish grant with no user name was accepted as an authenticated "
            f"publisher:\n{with_password.output}"
        )
        assert "NO USER NAME" in with_password.output, (
            f"the refusal does not name the shape it found:\n{with_password.output}"
        )
        assert "REFUSED" in with_password.output, (
            "the empty-name-with-password half is REFUSED by the server, and this message "
            "must not repeat the other half's claim that an anonymous publish is "
            f"accepted:\n{with_password.output}"
        )
        assert "is publishing to path" not in with_password.output, (
            "this message asserts the accepted-publish outcome for the half that the "
            "server refuses. That is the false statement this test exists for:\n"
            f"{with_password.output}"
        )

        # Scoped, not a --force: the acknowledgement covers a deliberate `--open` render,
        # which writes `user: any`. It does not cover a shape no generator emits.
        acknowledged = preflight(
            tmp_path / "ack",
            config=config('""'),
            env=live_env(),
            extra_env={"INGEST_ALLOW_ANONYMOUS": "1"},
        )
        assert acknowledged.refused, (
            "INGEST_ALLOW_ANONYMOUS waved through a nameless publish grant, which makes "
            f"it the blanket --force it must not become:\n{acknowledged.output}"
        )

    def test_a_publish_grant_with_an_empty_password_is_refused(self, tmp_path: Path) -> None:
        """A named user with no password. The user name is rendered into this file and
        printed by ops/check-ingest.ps1, so it is not a secret."""
        config = (
            "authMethod: internal\n"
            "authInternalUsers:\n"
            "  - user: phone\n"
            "    pass:\n"
            "    permissions:\n"
            "      - action: publish\n"
            "        path: phone/live\n"
            "paths:\n  phone/live:\n"
        )
        result = preflight(tmp_path, config=config, env=live_env())
        assert result.refused, result.output
        assert "EMPTY" in result.output, (
            "the refusal does not say the password is empty. Without this the branch is "
            "an equivalent mutant of the declared-path check and the operator is sent "
            f"looking for a missing permission instead of a missing password:\n{result.output}"
        )

    def test_a_declared_path_nobody_may_publish_to_is_refused(self, tmp_path: Path) -> None:
        """Not a security hole — MediaMTX refuses the publish — but a config that cannot
        work, and the failure it produces is the silent kind: the publisher is refused,
        the camera row goes offline, and the count is simply absent."""
        config = (
            "authMethod: internal\n"
            "authInternalUsers:\n"
            "  - user: phone\n"
            "    pass: aVeryLongRandomPass\n"
            "    permissions:\n"
            "      - action: publish\n"
            "        path: phone/live\n"
            "paths:\n  phone/live:\n  cam2/live:\n"
        )
        result = preflight(tmp_path, config=config, env=live_env())
        assert result.refused, (
            f"cam2/live has no publisher and the config was accepted:\n{result.output}"
        )
        assert "cam2/live" in result.output, (
            f"the refusal does not name the path that has no publisher:\n{result.output}"
        )

    def test_a_wildcard_publish_grant_covers_the_declared_paths(self, tmp_path: Path) -> None:
        """A permission with no `path` means all paths in MediaMTX. The check must credit
        that rather than demanding a literal per-path entry, or it refuses a config that
        is genuinely authenticated — and a gate that refuses correct input gets removed.
        """
        config = (
            "authMethod: internal\n"
            "authInternalUsers:\n"
            "  - user: phone\n"
            "    pass: aVeryLongRandomPass\n"
            "    permissions:\n"
            "      - action: publish\n"
            "paths:\n  phone/live:\n  cam2/live:\n"
        )
        result = preflight(tmp_path, config=config, env=live_env())
        assert result.returncode == 0, result.output

    def test_a_config_that_cannot_be_parsed_is_refused_not_assumed_safe(
        self, tmp_path: Path
    ) -> None:
        """Fail closed. This is the property that stops the check being defeated by the
        next config shape nobody thought of: it does not enumerate bad configs, it
        requires a good one, so anything unreadable is a refusal."""
        result = preflight(tmp_path, config="authInternalUsers: [oh: no: yes\n", env=live_env())
        assert result.refused, (
            f"unparseable YAML was treated as an authenticated config:\n{result.output}"
        )

    def test_a_host_that_cannot_parse_the_config_is_refused_not_waved_through(
        self, tmp_path: Path
    ) -> None:
        """The fail-open case, and the one that needed a built PATH to reach at all.

        The auth check needs python3 with PyYAML. On a host that has neither, the answer to
        "does this config require a password" is UNKNOWN — and the entire lesson of this
        ticket is that unknown must not print as fine. So it refuses, and names the
        install.

        `python3` is present at both `/usr/bin` and `/usr/local/bin` here, so the branch is
        unreachable under the normal test PATH: a mutation that turned this refusal into a
        pass survived the suite because nothing could execute it. The PATH below carries
        the utilities the script needs and no `python3`, which is what a minimal deploy
        host looks like.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(parents=True)
        # `bash` included because the helper invokes the script as `bash <path>` and that
        # is resolved through this PATH too.
        for tool in ("bash", "grep", "sed", "awk", "stat", "tr", "cat", "rm", "env", "dirname"):
            found = shutil.which(tool)
            if found:
                (bin_dir / tool).symlink_to(found)
        assert shutil.which("python3", path=str(bin_dir)) is None, (
            "the constructed PATH still has a python3 on it, so this test cannot reach "
            "the branch it is about"
        )

        good = default_render(tmp_path / "render")
        result = preflight(
            tmp_path / "check",
            config=good.text,
            env=live_env(),
            extra_env={"PATH": str(bin_dir)},
        )
        assert result.refused, (
            "with no YAML parser available the preflight reported success. It cannot know "
            "whether the config requires a publish password, and 'unverified' printing as "
            f"'safe' is the defect this whole ticket is about:\n{result.output}"
        )
        assert "PyYAML" in result.output, (
            f"the refusal does not name what to install to fix it:\n{result.output}"
        )

    def test_an_external_auth_method_is_not_certified_by_this_script(self, tmp_path: Path) -> None:
        """`authMethod: http` moves the decision to a service this script cannot see. The
        honest answer is "I cannot tell you", and the honest exit code for a gate that
        cannot tell you is a refusal — with the acknowledgement available for the operator
        who has checked the authoriser themselves."""
        config = (
            "authMethod: http\nauthHTTPAddress: http://authserver/auth\npaths:\n  phone/live:\n"
        )
        result = preflight(tmp_path, config=config, env=live_env())
        assert result.refused, result.output
        assert "authMethod" in result.output, result.output

    def test_the_pass_message_does_not_claim_credentials_it_did_not_check(self) -> None:
        """The exact sentence that shipped over the gap, pinned as text because the defect
        WAS the text. It said "Port 1935 will start with the credentials in
        ops/mediamtx.yml" while the config it had just approved contained none."""
        script = (REPO_ROOT / "ops" / "preflight-ingest.sh").read_text(encoding="utf-8")
        # COMMENTS ARE EXCLUDED ON PURPOSE. The header quotes the sentence it removed,
        # because "this used to claim X and X was false" is the most useful thing that
        # file can tell the next reader. What must not come back is the script PRINTING
        # it, so only executable lines are searched.
        code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
        assert "will start with the credentials in" not in code, (
            "the preflight again asserts that the port starts with credentials. It reads "
            "the config file; it cannot see the container's environment, and the "
            "environment overrides the file"
        )

    def test_the_pass_message_states_what_it_did_not_verify(self, tmp_path: Path) -> None:
        """MEASURED: adding MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish — one
        variable — to a container running the fully authenticated config makes an anonymous
        publish succeed, `is publishing to path`. (MTX_AUTHINTERNALUSERS_0_USER=any alone
        does not; this docstring used to name that one, which is the variable that does
        nothing by itself.) So a clean pass here is a statement about a FILE, and it has to
        say so — an operator who reads it as a statement about the running server has been
        misled by a security gate.
        """
        good = default_render(tmp_path / "render")
        result = preflight(tmp_path / "check", config=good.text, env=live_env())
        assert result.returncode == 0, result.output
        lowered = result.output.lower()
        assert "environment" in lowered, (
            "the pass message does not mention that MediaMTX also takes configuration "
            f"from its environment, and that the environment wins:\n{result.output}"
        )

    # ── Placeholder refusal, independent of the file ────────────────────────────────

    def test_a_placeholder_credential_is_refused_even_with_a_valid_config(
        self, tmp_path: Path
    ) -> None:
        """Two INDEPENDENT failures, so two independent checks. A perfectly rendered
        config plus a `.env` straight out of `.env.example` still puts a password
        published in a public git repository on an internet-facing port, and `${VAR:?}`
        cannot see it: a placeholder is a non-empty string."""
        good = default_render(tmp_path / "render")
        result = preflight(
            tmp_path / "check",
            config=good.text,
            env="MTX_PUBLISH_USER=phone\nMTX_PUBLISH_PASS=REPLACE_ME_WITH_A_LONG_RANDOM_PASSWORD\n",
        )
        assert result.refused, f"a placeholder publish password was accepted:\n{result.output}"

    def test_the_refusal_never_prints_the_credential(self, tmp_path: Path) -> None:
        """The message says which LINE and which KEY, never the value. A preflight that
        echoed the offending line would print a half-edited credential into a terminal,
        a CI log, and whatever scrollback gets pasted into a ticket.

        THIS TEST WAS VACUOUS AND IS THE REASON THE PATTERN BELOW IS SPELLED OUT.

        It used to pass `config_kind="absent"` with a non-placeholder password. Both
        halves defeated it. The absent config short-circuits at check 1, so the `.env`
        scan this test is about never ran; and the password contained no placeholder
        token, so even had the scan run it would not have matched. `assert secret not in
        output` was therefore true for two independent reasons that have nothing to do
        with redaction — a mutation that made the scan echo the whole offending line
        survived the entire suite.

        Three assertions, copied from
        `test_deploy_preflight.py::test_the_refusal_never_prints_the_value_it_is_complaining_about`,
        because no two of them are sufficient:

          1. the run REFUSED               — the scan reached a verdict
          2. the KEY is named              — the scan RAN and matched this line
          3. the VALUE is absent           — what the test is actually about

        Assertion 2 is the one that makes 3 mean anything: without it, "the secret is not
        in the output" is also what you get from output that was never produced.
        """
        # Contains a placeholder token, so the scan matches it, AND is recognisable in
        # output — the same construction the deploy preflight's twin uses.
        secret = "REPLACE_ME_BUT_ALSO_A_RECOGNISABLE_STRING"
        good = default_render(tmp_path / "render")
        result = preflight(
            tmp_path / "check",
            config=good.text,
            env=f"MTX_PUBLISH_USER=phone\nMTX_PUBLISH_PASS={secret}\n",
        )
        assert result.refused, (
            "a placeholder publish password was not refused, so this test is not "
            f"exercising the .env scan at all:\n{result.output}"
        )
        assert "MTX_PUBLISH_PASS" in result.output, (
            "the refusal does not name the offending key, so the .env scan did not run "
            f"and the redaction assertion below proves nothing:\n{result.output}"
        )
        assert secret not in result.output, result.output

    # ── And it passes when the tree is right ────────────────────────────────────────

    def test_a_correctly_prepared_tree_passes(self, tmp_path: Path) -> None:
        """The half that stops this being a check that refuses everything. A gate that
        cannot pass gets bypassed, and a bypassed gate is the state this defect was
        already in."""
        good = default_render(tmp_path / "render")
        result = preflight(tmp_path / "check", config=good.text, env=live_env())
        assert result.returncode == 0, result.output

    # ── The false statements must not come back ─────────────────────────────────────

    def test_the_compose_comment_no_longer_claims_the_guard_protects_the_file(self) -> None:
        """`docker-compose.yml` used to say the `:?` guards were "checked before any
        mount happens, so it also prevents Docker silently creating a DIRECTORY named
        mediamtx.yml when the generator has not been run." That sentence is why nobody
        looked: it described a protection that did not exist, next to code that looked
        like it.

        THE MECHANISM THE CLAIM CONTRADICTS: `${VAR:?}` fires on UNSET OR EMPTY and on
        nothing else, so a non-empty placeholder defeats it entirely and it cannot test
        for a file at all. That is the original SAC-93 defect, and any comment crediting
        `:?` with protecting the config file is false however it is worded.

        THE LITERAL-STRING VERSION OF THIS TEST WAS NOT ENOUGH, and the way it failed is
        worth keeping in view because it is this ticket's own shape a third time. It
        pinned two exact phrases, so it caught a verbatim revert and nothing else: any
        REWORDING of the same false claim — the mutation that demonstrated it changed
        "prevents Docker silently creating a DIRECTORY" to "stops Docker fabricating a
        folder" — sailed through a green suite. A guard against one spelling of a
        sentence is not a guard against the belief the sentence encodes.

        THEN THE PROPERTY CHECK WAS PER-LINE, and a TWO-LINE PARAPHRASE walked straight
        through it: put the guard on one comment line and the protection on the next and
        no single line carries all three ideas. A YAML comment wraps wherever the column
        limit falls, so line boundaries are typography — they are not where the meaning
        divides. So the span is now the SENTENCE, rebuilt from the contiguous comment
        paragraph with the `#` markers and the wrapping removed, plus each pair of
        ADJACENT sentences, which is where a claim split across a full stop lands.

        Sentence-and-pair rather than the whole paragraph, and the reason is a MARGIN
        rather than a present failure. MEASURED on the shipped text, offenders at every
        width: sentence-and-pair 0, three-sentence 0, whole-paragraph 0. So the earlier
        claim here — that at paragraph width the file's true sentence "co-occurs with the
        `:?` it is contrasted with" and the check "would fail on the very text that fixed
        the defect" — DOES NOT REPRODUCE. It does not fail today. What is true, and is why
        the width stays where it is:

          add ANY ONE of the six `_PROTECT_WORDS` to the `:?` paragraph in
          `docker-compose.yml` and paragraph width goes to 1 offender while
          sentence-and-pair stays at 0. Measured for all six words, individually.

        That paragraph is four sentences and 64 words of deliberate explanation of what
        the guards CANNOT do, and the two ideas are already in it: sentence 1 carries the
        guard (```:?` fires on UNSET OR EMPTY`) and sentence 3 carries the object ("file
        existence is ops/preflight-ingest.sh and the `command:` above"). Only a verb of
        protection is missing. So paragraph width is one ordinary word of prose away from
        firing on the very text that fixed the defect, and a check that fires on correct
        wording is a check somebody deletes. A margin of one word is not a margin.

        A THREE-SENTENCE paraphrase does survive sentence-and-pair width, and that is
        expected rather than a hole: pairs are ADJACENT, so splitting one claim across
        three sentences puts no two of the three ideas in the same span. Measured — it is
        caught at triple and paragraph width and not below. The trade is deliberate in the
        direction stated above: a claim spread thin enough to evade this is a claim
        somebody wrote around a known check, whereas paragraph width fails on prose
        somebody wrote correctly.

        Every compose file, for the same reason the auth-setting sweep above reads every
        compose file: an overlay is a place a comment can live too.
        """
        for path in compose_files():
            compose = path.read_text(encoding="utf-8")
            for claim in (
                "prevents Docker silently creating a DIRECTORY",
                "checked before any mount happens",
            ):
                assert claim not in compose, (
                    f"{path.name} claims {claim!r} again. `:?` fires only on unset or "
                    "empty and cannot test for a file"
                )

            offenders = [
                f"  {span}"
                for span in comment_spans(compose)
                if claims_the_guard_guards_the_file(span)
            ]
            assert not offenders, (
                f"a comment in {path.name} credits the `:?` variable guards with "
                "protecting the config FILE. They fire on unset or empty and cannot test "
                "for a file at all — that is the belief this ticket exists to remove. If "
                "the sentence is the TRUE one about what they cannot do, keep it in its "
                "own paragraph and name the check that does cover the file, the way the "
                "note above `command:` does:\n" + "\n".join(offenders)
            )

    def test_the_release_note_does_not_state_the_breach_unconditionally(self) -> None:
        """F5. `docs/release-notes.md` asserted the directory -> anonymous-publish outcome
        with no qualifier, while `docker-compose.yml` and `ops/phone-over-internet.md` both
        correctly called it version-dependent.

        MEASURED on Docker 29.3.1: mounting a directory over the image's `/mediamtx.yml`
        makes `docker run` exit **125** — `runc create failed: ... not a directory: Are you
        trying to mount a directory onto a file` — and the container never starts. So on a
        current Docker that route is fail-closed and the unconditional phrasing was
        unsupported.

        Overstating a breach is not the safe direction to be wrong in. It is how a document
        stops being usable as evidence, and this project has already paid once for a
        security claim nobody could reproduce.
        """
        notes = (REPO_ROOT / "docs" / "release-notes.md").read_text(encoding="utf-8")
        assert "depended on the Docker version" in notes or "version-dependent" in notes, (
            "release-notes.md does not qualify the directory-over-file outcome by Docker "
            "version. On 29.3.1 runc refuses the mount with exit 125 and nothing starts"
        )
        assert "29.3.1" in notes, (
            "release-notes.md does not say which Docker version the claim was tested on. "
            "A version-dependent outcome with no version named is not reproducible"
        )
        assert "125" in notes, (
            "release-notes.md does not record the exit code measured for the refused "
            "directory mount"
        )

    def test_the_pyyaml_prerequisite_is_stated_where_an_operator_meets_it(self) -> None:
        """`ops/preflight-ingest.sh` says PyYAML "is stated where an operator meets it:
        ops/phone-over-internet.md §2 and docs/LOCAL-SETUP.md". For one round that was
        ASPIRATIONAL — neither document mentioned PyYAML at all, and the script was
        claiming its own prerequisite was documented while it was not.

        It matters more than a doc nit because of how the script FAILS without it: a host
        with no PyYAML is REFUSED, exit 3. So an operator hits a hard stop on a
        prerequisite that appears nowhere in the runbook they were following, on the step
        that opens a public port.

        Both documents, because the script names both and an operator reads one of them.
        """
        for relative in ("ops/phone-over-internet.md", "docs/LOCAL-SETUP.md"):
            doc = (REPO_ROOT / relative).read_text(encoding="utf-8")
            assert "PyYAML" in doc, (
                f"{relative} does not mention PyYAML, and ops/preflight-ingest.sh's header "
                "says the prerequisite is stated there. A host without it is refused with "
                "exit 3, so an undocumented prerequisite is a hard stop the runbook does "
                "not prepare anyone for"
            )
            assert "python3" in doc, (
                f"{relative} names PyYAML but not python3; the requirement is both"
            )

        script = (REPO_ROOT / "ops" / "preflight-ingest.sh").read_text(encoding="utf-8")
        assert "phone-over-internet.md" in script and "LOCAL-SETUP.md" in script, (
            "preflight-ingest.sh no longer names the documents that carry its "
            "prerequisite, so nothing keeps those two in step with it"
        )

    def test_no_shipped_file_understates_the_environment_override_recipe(self) -> None:
        """The recipe is ONE variable, and three shipped files said two.

        MEASURED against bluenviron/mediamtx:1.9.3, verdict from the SERVER LOG in every
        case because ffmpeg exits 0 even on a publish the server refused:

            (no variables)                                    authentication failed
            MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish   IS PUBLISHING TO PATH
            MTX_AUTHINTERNALUSERS_0_USER=any                   authentication failed
            both together                                      is publishing to path

        So the permission variable alone is sufficient and the user variable is inert on
        its own — the opposite of the inference these files had drawn. The mechanism they
        described was right: the environment form APPENDS an entry rather than replacing
        the list (measured — with only `_0_USER=probeuser` set, the file's own credential
        still published and `probeuser` could not). What was missed is that an entry
        appended by the permission variable alone carries an EMPTY user and an EMPTY
        password, which is the very shape `ops/preflight-ingest.sh` check 3 refuses, and
        that shape authorises everyone: on that container an anonymous publish and a
        publish with deliberately wrong credentials were both accepted.

        Pinned as a POSITIVE property — each file names the sufficient variable and says
        one is enough — and deliberately NOT as a search for "two variables". Correcting a
        claim leaves prose that reports the old version of it ("an earlier draft said
        both"), and a check that fires on the sentence recording the fix is a check
        somebody deletes. That failure mode is the whole subject of the comment-claim test
        above.

        Understating an exposure is the worse direction to be wrong in: an operator who is
        told the door needs two turns of the key does not check the one-turn case.
        """
        sufficient = "MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION"
        for relative in (
            "ops/preflight-ingest.sh",
            "ops/phone-over-internet.md",
            "docs/release-notes.md",
        ):
            text = (REPO_ROOT / relative).read_text(encoding="utf-8")
            assert sufficient in text, (
                f"{relative} discusses the environment override without naming "
                f"{sufficient}, which is the one variable that is sufficient on its own"
            )
            assert "one variable" in text.lower(), (
                f"{relative} does not state that ONE variable is enough to make an "
                "anonymous publish succeed against a fully authenticated config. Measured: "
                f"{sufficient}=publish alone gives `is publishing to path`. Saying it takes "
                "two understates the exposure"
            )

    def test_local_setup_does_not_present_compose_validation_as_readiness(self) -> None:
        """`docs/LOCAL-SETUP.md` listed `docker compose --profile ingest config --quiet
        # exit 0` under "all three configurations validate", which reads as evidence the
        profile is ready to start. It exits 0 with the config file absent."""
        doc = (REPO_ROOT / "docs" / "LOCAL-SETUP.md").read_text(encoding="utf-8")
        assert "preflight-ingest.sh" in doc, (
            "LOCAL-SETUP.md still presents `--profile ingest config` exit 0 without "
            "saying what it does not cover, or naming the check that does"
        )


class TestOtherSingleFileBindMounts:
    """SAC-93 sweep. Every single-file bind mount in `docker-compose.yml` has the same
    latent shape, and whether it is a live defect turns on ONE property: is the source
    committed to the repository?

    Docker fabricates a missing bind-mount source as an empty directory, always. It is
    only harmless when the source cannot be missing. So this is not a test about
    mediamtx — it is the general rule, applied to every mount in the file, so the next
    generated or gitignored path someone mounts as a file is caught by a failing test
    instead of by an open port.
    """

    @staticmethod
    def _bind_mounts() -> list[tuple[str, str]]:
        """`(service, source)` for every HOST-PATH bind mount in the file.

        Uses `mount_host_source` so the sweep sees `${MEDIA_ROOT:-./data}` too. The
        version of this helper that shipped in the first round of SAC-93 kept only
        sources starting with `./`, and `${MEDIA_ROOT:-./data}` does not — so the mount
        that four backend services share was silently absent from a sweep whose docstring
        said "applied to all of them". A coverage gap in a security sweep reads exactly
        like coverage.
        """
        found = []
        for name, service in _compose()["services"].items():
            for mount in service.get("volumes", []) or []:
                source = mount_host_source(mount)
                if source is not None and source.startswith("./"):
                    found.append((name, source.removeprefix("./")))
        return found

    #: Bind-mount sources that are allowed to be absent on a fresh checkout, each with
    #: the reason a fabricated empty DIRECTORY at that path is harmless. This is the
    #: refinement the first version of the rule needed. "Is the source committed?" is not
    #: actually the property that decides whether the SAC-93 shape bites: Docker always
    #: fabricates a missing source as a directory, and that is only a defect when the
    #: container expected a FILE. A media root is a directory either way, so an empty one
    #: is exactly right — it is where clips get written, and `ops/deploy.sh` creates it
    #: with the right owner before the first `up`.
    #:
    #: An entry here is a claim that has to be argued, which is the point: the next
    #: gitignored source someone mounts has to either ship or be justified in this dict,
    #: and a gitignored FILE mount cannot be justified at all.
    MAY_BE_FABRICATED = {
        "data": (
            "the MEDIA_ROOT default. The container target /data is a DIRECTORY, so a "
            "fabricated empty directory is the correct shape and not a wrong one; "
            "ops/deploy.sh creates it owned by uid 10001 before the first up, because "
            "root-owned is the failure that actually happens here."
        ),
    }

    def test_every_bind_mount_source_is_in_the_repository(self) -> None:
        """The rule, stated once and applied to all of them.

        Sources in `docker-compose.yml` at the time of writing, and their verdict:

          config        (api and workers, directory)  committed — config/config.yaml
          models        (api and workers, directory)  committed — the shipped .onnx files
          ops           (mediamtx, directory)         committed
          ops/nginx.conf (frontend, SINGLE FILE)      committed, so it cannot be missing
          data          (api and workers, directory)  gitignored, EXEMPT — see below
          ops/mediamtx.yml (mediamtx, SINGLE FILE)    WAS gitignored — the SAC-93 defect

        `ops/nginx.conf` is the one to watch. It has the identical shape to the defect
        and is safe only because it ships: were it ever generated, gitignored, or
        environment-specific, Docker would create a directory at that path on a fresh
        checkout and nginx would start serving its own default site with no proxy to the
        API — the dashboard 404ing under a stack that reports itself healthy. That is the
        same failure as this ticket with a different blast radius, so it is covered by
        the same rule rather than left as a comment.

        `data` reaches this sweep only since the `${MEDIA_ROOT:-./data}` fix; it is
        gitignored and it is fine, for the reason recorded in `MAY_BE_FABRICATED`.
        """
        swept = self._bind_mounts()
        assert swept, "the sweep found no bind mounts at all, so it is asserting nothing"
        for service, source in swept:
            if source in self.MAY_BE_FABRICATED:
                continue
            assert not is_gitignored(source), (
                f"{service} bind-mounts {source}, which .gitignore names. It will not "
                "exist on a fresh checkout, and Docker creates a DIRECTORY for a missing "
                "bind-mount source — so the container gets a directory where it expected "
                f"its file (SAC-93). If an empty directory is genuinely harmless at that "
                f"path, say why in {type(self).__name__}.MAY_BE_FABRICATED"
            )
            assert (REPO_ROOT / source).exists(), (
                f"{service} bind-mounts {source}, which is not in the repository"
            )

    def test_the_media_root_mount_is_swept_and_not_skipped(self) -> None:
        """The regression guard for the gap itself.

        `${MEDIA_ROOT:-./data}` was dropped by the old sweep, so this asserts the sweep
        SEES it — on every service that mounts it. A sweep that silently covers less than
        its docstring claims is the same defect as the one this ticket is about, one level
        up: a check believed to protect something that it did not look at.
        """
        swept = self._bind_mounts()
        for service in BACKEND_SERVICES:
            assert (service, "data") in swept, (
                f"the bind-mount sweep does not see {service}'s ${{MEDIA_ROOT:-./data}} "
                f"mount. Swept: {sorted(swept)}"
            )

    def test_every_exemption_is_still_used(self) -> None:
        """An exemption for a mount that no longer exists is a licence nobody revoked."""
        sources = {source for _, source in self._bind_mounts()}
        for exempt in self.MAY_BE_FABRICATED:
            assert exempt in sources, (
                f"{exempt!r} is exempted from the bind-mount rule but nothing mounts it "
                "any more; delete the exemption"
            )

    def test_the_frontend_config_is_a_committed_file(self) -> None:
        """Named separately from the sweep because it is the one remaining single-file
        mount, and "it happens to be committed" is the entire reason it is safe."""
        assert (REPO_ROOT / "ops" / "nginx.conf").is_file()


class TestIsGitignored:
    """`is_gitignored` — because the sweep's verdict is only as good as this answer.

    The specific trap: `.gitignore` in this repository is heavily commented, and reading
    it as whitespace-separated tokens turns comment PROSE into patterns. These cases are
    the ones that were wrong.
    """

    def test_a_committed_and_mounted_directory_is_not_ignored(self) -> None:
        """`models/` appears inside a `.gitignore` COMMENT ("models/ carries the shipped
        detectors so a fresh clone RUNS"). Reading the file as tokens made the mounted,
        committed `models` directory look gitignored."""
        assert not is_gitignored("models")
        assert not is_gitignored("config")
        assert not is_gitignored("ops")
        assert not is_gitignored("ops/nginx.conf")

    def test_the_negation_is_honoured(self) -> None:
        """`*.onnx` is ignored but `!models/*.onnx` un-ignores the shipped detectors. A
        text scan cannot represent that; git can."""
        assert is_gitignored("some/stray.onnx")
        assert not is_gitignored("models/coco-context-yolov8n.onnx")

    def test_the_paths_this_ticket_is_about(self) -> None:
        assert is_gitignored("ops/mediamtx.yml"), (
            "ops/mediamtx.yml must stay gitignored — it holds the publish password"
        )
        assert is_gitignored("data"), "the /data/ rule should cover the media root"
        assert is_gitignored(".env")


class TestMountHostSource:
    """`mount_host_source` — the parser the bind-mount sweep depends on.

    Tested directly, and not only through `docker-compose.yml`, because the sweep can
    only ever exercise the forms that file happens to use today. Both of the parser's
    defects were invisible for exactly that reason: the mapping-form branch was dead, and
    the interpolated source was dropped in silence. A sweep is worth no more than its
    parser, so the parser gets its own tests and its own mutation surface.
    """

    def test_short_form_relative_path(self) -> None:
        assert mount_host_source("./config:/srv/config:ro") == "./config"

    def test_short_form_read_write(self) -> None:
        assert mount_host_source("./models:/srv/models") == "./models"

    def test_a_named_volume_is_not_a_host_path(self) -> None:
        """`pgdata:/var/lib/postgresql/data` is a volume. Docker does not fabricate a
        host directory for it and the SAC-93 rule does not apply."""
        assert mount_host_source("pgdata:/var/lib/postgresql/data") is None
        assert mount_host_source("miniodata:/data") is None

    def test_interpolation_with_a_default_resolves_to_the_default(self) -> None:
        """THE F7 CASE. A fresh checkout has no .env, so the default is what Docker uses
        — and the colon inside `${...}` must not be read as the host/container
        separator. `str(entry).split(':')[0]` returned `${MEDIA_ROOT` here."""
        assert mount_host_source("${MEDIA_ROOT:-./data}:/data") == "./data"

    def test_interpolation_without_a_default_is_unresolvable(self) -> None:
        """`${VAR:?...}` has no value on a fresh checkout by design, so the sweep cannot
        say where it points and must not guess."""
        assert mount_host_source("${SOME_ROOT:?set it}:/data") is None
        assert mount_host_source("${SOME_ROOT}:/data") is None

    def test_long_form_mapping(self) -> None:
        """THE M11 CASE — the branch that no mount in the file reaches. Supported, so
        covered here rather than left as unreachable code."""
        assert mount_host_source({"type": "bind", "source": "./ops", "target": "/ops"}) == "./ops"

    def test_long_form_without_an_explicit_type_is_still_a_bind(self) -> None:
        assert mount_host_source({"source": "./config", "target": "/srv/config"}) == "./config"

    def test_long_form_volume_is_not_a_host_path(self) -> None:
        assert (
            mount_host_source(
                {"type": "volume", "source": "pgdata", "target": "/var/lib/postgresql/data"}
            )
            is None
        )

    def test_long_form_resolves_an_interpolated_source(self) -> None:
        assert mount_host_source({"source": "${MEDIA_ROOT:-./data}", "target": "/data"}) == "./data"

    def test_an_absolute_host_path_is_a_host_path(self) -> None:
        assert mount_host_source("/var/run/docker.sock:/var/run/docker.sock:ro") == (
            "/var/run/docker.sock"
        )


class TestTheIngestSelfCheck:
    """SAC-37 follow-up: `ops/check-ingest.ps1`.

    Getting one phone publishing took six rounds of an operator pasting logs, and
    five of those went to the wrong suspect — each symptom pointed somewhere
    plausible and wrong. The script exists so the whole chain is checked in one
    command, in the order that eliminates the most, and so the *next* person does
    not repeat the sequence.

    Most of these assertions are about DRIFT: the script prints the URLs an operator
    types, and if those ever disagree with the template the script becomes a confident
    source of the wrong answer — worse than no script at all.

    THIS DOCSTRING USED TO SAY "PowerShell cannot run here", AND THAT WAS FALSE. pwsh 7
    runs on Linux and macOS, this project already uses it as a review gate over
    `ops/*.ps1`, and the sentence was doing real damage: it justified checking a security
    verdict by searching for the string the script prints. Which is how
    `[ OK ] publishing requires a password` came to be printed for a config MEASURED as
    accepting an anonymous publish — a search for that string finds it either way.
    `TestTheIngestSelfCheckActuallyRuns` below EXECUTES the script.
    """

    @staticmethod
    def _script() -> str:
        return (REPO_ROOT / "ops" / "check-ingest.ps1").read_text(encoding="utf-8")

    def test_it_ships(self) -> None:
        assert (REPO_ROOT / "ops" / "check-ingest.ps1").is_file()

    def test_it_reads_the_declared_path_instead_of_hardcoding_one(self) -> None:
        """The declared path has already changed once (`phone` -> `phone/live`).
        A script with the name baked in would have kept printing the old URL."""
        script = self._script()
        assert "$declared" in script
        assert "rtmp://${ip}:1935/$declared" in script, (
            "the Larix URL it prints must come from the config, not from a literal"
        )
        assert "rtsp://mediamtx:8554/$declared" in script, (
            "the camera URL it prints must come from the config, not from a literal"
        )

    def test_it_names_the_target_type_that_exists(self) -> None:
        """Two earlier guides named a Larix target type that either performs an
        unsupported handshake or is not in the dropdown at all."""
        assert "Default (no authorization)" in self._script()

    def test_it_checks_every_link_that_has_actually_broken(self) -> None:
        """One missing check is one more round of pasting logs."""
        script = self._script()
        for probe, why in (
            ("--profile ingest ps mediamtx", "the container was down"),
            (":1935.*LISTENING", "nothing was listening"),
            ("Get-NetFirewallPortFilter", "Windows Firewall blocked it"),
            ("configuration loaded", "the container kept a stale config"),
            ("ifconfig.me", "the VM's public IP had changed"),
            ("is publishing to path", "the only line that proves success"),
            ("is not configured", "the declared path did not match"),
            ("authentication failed", "the config was the password version"),
        ):
            assert probe in script, f"no check for: {why}"

    def test_it_distinguishes_nothing_arriving_from_a_server_refusal(self) -> None:
        """The distinction that took the longest to make. A refusal is a config
        fault; silence is a firewall or an address fault. Conflating them sent an
        operator to the migrations and the database while the real fault was a
        one-word path."""
        script = self._script()
        assert "NOTHING ARRIVED" in script
        assert "network problem, not a server one" in script

    def test_it_stops_before_the_phone_step_when_the_vm_is_not_ready(self) -> None:
        """Asking someone to press record while mediamtx is down produces a
        'nothing arrived' verdict that blames their network."""
        script = self._script()
        assert "exit 1" in script
        assert script.index("$fail -gt 0") < script.index("6. Now the phone")


class TestTheIngestSelfCheckActuallyRuns:
    r"""SAC-93 round 4. `ops/check-ingest.ps1` EXECUTED, not searched.

    THE DEFECT THESE EXIST FOR. The script decided whether publishing needed a password by
    reading the FIRST `- user:` line in the file and nothing else:

        $publisher = ($lines | Select-String -Pattern '^\s+- user:' |
                      Select-Object -First 1).Line
        if     ($publisher -match 'user:\s*any') { Ok "publishing is ANONYMOUS ..." }
        elseif ($publisher)                       { Ok "publishing requires a password" }

    So a config whose publisher entry is `user: ""` / `pass: ""` did not match `any`, fell
    to the `elseif`, and printed **[ OK ] publishing requires a password** — for a config
    MEASURED against bluenviron/mediamtx:1.9.3, verdict from the server log, as ACCEPTING
    an anonymous publish (`is publishing to path 'phone/live', 1 track (H264)`). And a
    config with NO `authInternalUsers` block at all left `$publisher` null, so neither
    branch ran and the script said NOTHING — on the config whose absent key makes MediaMTX
    fall back to its built-in `user: any` + `publish` default, also measured as ACCEPTED.
    That is F1's exact shape, on the only path a Windows operator has, in a file this PR
    edited.

    Every other test on this script is a string search, and no string search can catch it:
    the string a search would look for is the string the script prints.

    ffmpeg exited 0 on all five configs measured, including the two the server refused, so
    every verdict quoted here is read from the server log and none from an exit code.
    """

    @staticmethod
    def _good(tmp_path: Path) -> str:
        """The real generator's output, so the pass case is the shipped artifact."""
        return default_render(tmp_path / "render").text

    def test_a_real_render_passes(self, tmp_path: Path) -> None:
        result = check_ingest(tmp_path, config=self._good(tmp_path))
        assert result.returncode == 0, result.output
        assert "requires a password" in result.output, result.output

    def test_a_nameless_passwordless_publisher_is_refused_not_called_protected(
        self, tmp_path: Path
    ) -> None:
        """The false pass itself. MEASURED: this config accepts an anonymous publish."""
        config = self._good(tmp_path).replace(
            f"- user: phone\n    pass: {GOOD_PASS}", '- user: ""\n    pass: ""'
        )
        assert '- user: ""' in config, config
        result = check_ingest(tmp_path / "check", config=config)
        assert result.refused, (
            'ops/check-ingest.ps1 did not refuse a config with `user: ""` / `pass: ""` '
            "holding the publish grant. Measured against mediamtx:1.9.3 that config "
            f"ACCEPTS an anonymous publish:\n{result.output}"
        )
        assert "requires a password" not in result.output, (
            "ops/check-ingest.ps1 still says publishing requires a password for a config "
            f"that requires none — the original defect verbatim:\n{result.output}"
        )
        assert "NO USER NAME AND NO PASSWORD" in result.output, result.output

    def test_a_config_with_no_auth_block_is_named_rather_than_passed_over(
        self, tmp_path: Path
    ) -> None:
        """The other half: the script used to say NOTHING for the F1 breach."""
        good = self._good(tmp_path)
        start = good.index("authInternalUsers:")
        end = good.index("pathDefaults:")
        config = good[:start] + good[end:]
        # The KEY, not the word: `authInternalUsers` is also named in the template's
        # header comment, which the render carries through.
        assert not any(line.startswith("authInternalUsers:") for line in config.splitlines()), (
            config
        )
        assert "phone/live:" in config, config
        result = check_ingest(tmp_path / "check", config=config)
        assert result.refused, (
            "a config with no authInternalUsers block was not refused. With that key "
            "absent MediaMTX uses its built-in `user: any` + `publish` default; measured "
            f"against mediamtx:1.9.3 an anonymous publish is ACCEPTED:\n{result.output}"
        )
        assert "authInternalUsers" in result.output, (
            "the refusal does not name the missing block, so an operator cannot tell this "
            f"apart from any other failure:\n{result.output}"
        )
        assert "requires a password" not in result.output, result.output

    def test_a_named_publisher_with_an_empty_password_is_refused(self, tmp_path: Path) -> None:
        """A user name is not a secret — this script PRINTS it. MEASURED: with the password
        empty, a publish as that known name succeeds (`is publishing to path`), so the
        name is the whole credential."""
        config = self._good(tmp_path).replace(f"pass: {GOOD_PASS}", 'pass: ""')
        result = check_ingest(tmp_path / "check", config=config)
        assert result.refused, result.output
        assert "EMPTY" in result.output, result.output
        assert "requires a password" not in result.output, result.output

    def test_an_open_render_is_named_and_refused_until_acknowledged(self, tmp_path: Path) -> None:
        """`-Open` is supported, and it is also what a lost credential looks like. The
        script may not decide that for the operator, so it refuses until told."""
        opened = render_ok(tmp_path / "render", live_env(), "--open")
        silent = check_ingest(tmp_path / "silent", config=opened.text)
        assert silent.refused, (
            f"an anonymous-publish config was accepted with no acknowledgement:\n{silent.output}"
        )
        assert "ANONYMOUS" in silent.output, silent.output
        assert "requires a password" not in silent.output, (
            f"an --open render was described as requiring a password:\n{silent.output}"
        )
        told = check_ingest(tmp_path / "told", "-AllowAnonymous", config=opened.text)
        assert told.returncode == 0, told.output
        assert "ANONYMOUS" in told.output, (
            "the acknowledged pass does not restate that publishing is anonymous. An "
            f"acknowledgement that goes silent is one nobody notices is still set:\n{told.output}"
        )

    def test_the_directory_and_empty_states_keep_their_own_verdicts(self, tmp_path: Path) -> None:
        """Both were already right, and both are now proved by running rather than by
        finding `-PathType Container` in the source."""
        as_dir = check_ingest(tmp_path / "dir", config_kind="directory")
        assert as_dir.refused, as_dir.output
        assert "DIRECTORY" in as_dir.output, as_dir.output

        as_empty = check_ingest(tmp_path / "empty", config_kind="empty")
        assert as_empty.refused, as_empty.output
        assert "EMPTY" in as_empty.output, as_empty.output
        assert "anonymous" not in as_empty.output.lower(), (
            "the empty-config message is back to claiming anonymous publishing. Measured: "
            f"an empty config declares no paths and refuses EVERY publish:\n{as_empty.output}"
        )

        missing = check_ingest(tmp_path / "gone", config_kind="absent")
        assert missing.refused, missing.output
        assert "does not exist" in missing.output, missing.output

    def test_a_shape_it_cannot_classify_is_refused_rather_than_passed(self, tmp_path: Path) -> None:
        """The property that keeps a text parse honest. PowerShell has no YAML parser in
        the box, so this check is a line walk — and a line walk that GUESSES is how this
        repository got here. An entry it cannot read is a refusal."""
        config = self._good(tmp_path).replace(
            "  - user: phone", "  - unexpected-key: phone\n  - user: phone"
        )
        result = check_ingest(tmp_path / "check", config=config)
        assert result.refused, (
            "an authInternalUsers block containing a line this check cannot classify was "
            f"accepted. It must refuse what it cannot read:\n{result.output}"
        )
        assert "cannot classify" in result.output, result.output

    def test_the_two_platforms_agree_on_every_shape(self, tmp_path: Path) -> None:
        """The Windows and the macOS/Linux answer to one question, so they must not give
        different answers. `ops/preflight-ingest.sh` is authoritative — it uses a real YAML
        parser — and this pins the PowerShell twin to it by EXIT CODE rather than by
        wording, on the shapes that decide whether the port is open.

        The reason to care: the guide sends Windows operators to `check-ingest.ps1` and
        everyone else to `preflight-ingest.sh`. Two scripts that disagree mean the platform
        an operator happens to be on decides whether they are warned.
        """
        good = self._good(tmp_path)
        cases = {
            "a real render": good,
            "no auth block": good[: good.index("authInternalUsers:")]
            + good[good.index("pathDefaults:") :],
            "nameless, passwordless publisher": good.replace(
                f"- user: phone\n    pass: {GOOD_PASS}", '- user: ""\n    pass: ""'
            ),
            "named publisher, empty password": good.replace(f"pass: {GOOD_PASS}", 'pass: ""'),
            "an --open render": render_ok(tmp_path / "open", live_env(), "--open").text,
        }
        for label, config in cases.items():
            sh = preflight(tmp_path / f"sh-{abs(hash(label))}", config=config, env=live_env())
            ps = check_ingest(tmp_path / f"ps-{abs(hash(label))}", config=config)
            assert (sh.returncode == 0) == (ps.returncode == 0), (
                f"for [{label}] ops/preflight-ingest.sh exits {sh.returncode} and "
                f"ops/check-ingest.ps1 -ConfigOnly exits {ps.returncode}. A Windows "
                "operator and a Linux operator would be told different things about the "
                f"same file.\n--- sh ---\n{sh.output}\n--- ps ---\n{ps.output}"
            )


class TestPhoneOverUsbToTheCloud:
    """SAC-49: the phone reaches the VM down a cable instead of through Larix.

    The operator's reason was the watermark: Larix's free tier prints
    `TEST STREAM POWERED BY LARIX BROADCASTER` across the middle of every frame,
    which is exactly where the sacks are, and the detector cannot see through it.

    The VM needs no change at all — the relay publishes to the same path under the
    same credentials, so MediaMTX, the camera row and its calibration cannot tell
    the difference. Everything here is therefore about the laptop-side scripts, and
    specifically about the parts an operator copies verbatim or depends on silently.
    """

    @staticmethod
    def _text(name: str) -> str:
        return (REPO_ROOT / "ops" / name).read_text(encoding="utf-8")

    def test_the_scripts_and_guide_ship(self) -> None:
        for name in ("usb-relay.ps1", "usb-relay.sh", "usb-to-cloud.md"):
            assert (REPO_ROOT / "ops" / name).is_file(), f"ops/{name} is missing"

    def test_it_publishes_to_the_path_the_worker_reads(self) -> None:
        """`phone/live` is BOTH URL segments, not the first one.

        MediaMTX builds the path from the whole URL, so `phone/live` is the name —
        a relay that published to `phone` would be accepted by the server and never
        seen by the camera, which reads `rtsp://mediamtx:8554/phone/live`.
        """
        for name in ("usb-relay.ps1", "usb-relay.sh", "usb-to-cloud.md"):
            assert "phone/live" in self._text(name), f"ops/{name} does not name phone/live"

    def test_h264_is_copied_rather_than_re_encoded(self) -> None:
        """Re-encoding on the laptop would cost quality and CPU for nothing: the phone
        already produces H264, which is what RTMP carries. Verified against a real
        MediaMTX — `-c:v copy` from RTSP to FLV publishes cleanly."""
        for name in ("usb-relay.ps1", "usb-relay.sh"):
            text = self._text(name)
            assert "copy" in text, f"ops/{name} never copies the stream through"
            assert "libx264" in text, f"ops/{name} has no fallback for a non-H264 phone"

    def test_the_stream_url_is_probed_not_assumed(self) -> None:
        """IP Webcam's endpoints differ between versions. A hard-coded guess fails as
        a blank screen with nothing to point at, so the script tries each and reports
        which one answered."""
        for name in ("usb-relay.ps1", "usb-relay.sh"):
            text = self._text(name)
            assert "h264_ulaw.sdp" in text
            assert "h264_pcm.sdp" in text, f"ops/{name} has only one RTSP candidate"
            assert "/video" in text, f"ops/{name} has no MJPEG fallback"
            assert "ffprobe" in text, f"ops/{name} does not actually test the stream"

    def test_the_publish_password_is_never_printed(self) -> None:
        """This window gets screenshotted into chats. The target is echoed so an
        operator can see where the video is going, which means the password in it has
        to be masked at the point of printing rather than trusted not to appear."""
        for name in ("usb-relay.ps1", "usb-relay.sh"):
            assert "pass=" in self._text(name)
            assert "***" in self._text(name), f"ops/{name} prints the target unmasked"

    def test_it_reconnects_rather_than_exiting(self) -> None:
        """The operator is walking around holding the phone. A cable nudge that ends
        the relay for good would look exactly like the system failing."""
        assert "reconnecting" in self._text("usb-relay.ps1")
        assert "reconnecting" in self._text("usb-relay.sh")

    def test_the_guide_does_not_promise_a_speed_fix(self) -> None:
        """The cable fixes the watermark. It does not touch the ~1.7 fps analysis
        rate, which is the VM's CPU running the detector — and an operator who
        believes otherwise will trust a count this system is already warning about.
        """
        guide = self._text("usb-to-cloud.md")
        assert "1.7 frames per second" in guide
        assert "not for accuracy" in guide or "not a fix for" in guide.lower()


class TestTheProxySurvivesAnApiRestart:
    """SAC-51: the dashboard returned 502 for everything after a routine api rebuild.

    `proxy_pass http://api:8080` resolves the name ONCE, when nginx loads its config.
    Rebuild the api container and it returns on a different address while nginx keeps
    sending to the old one, so every page and every API call answers 502 Bad Gateway —
    with the api itself logging "Application startup complete". Nothing suggests the
    frontend is the thing at fault, and the operator sees a dead product.

    Observed on the deployed VM straight after `docker compose build api && up -d`.
    """

    @staticmethod
    def _conf() -> str:
        return (REPO_ROOT / "ops" / "nginx.conf").read_text(encoding="utf-8")

    def test_a_resolver_is_configured(self) -> None:
        """Without one, nginx cannot re-resolve at all and refuses to start with a
        variable upstream."""
        assert "resolver 127.0.0.11" in self._conf()

    def test_no_upstream_is_resolved_only_once(self) -> None:
        """A literal `proxy_pass http://api:8080` is the defect. Every proxied location
        has to go through a variable, because that is the only form nginx re-resolves."""
        conf = self._conf()
        for line in conf.splitlines():
            stripped = line.strip()
            if not stripped.startswith("proxy_pass"):
                continue
            assert "$" in stripped, f"{stripped} pins the address at config load"

    def test_the_forwarded_path_is_explicit(self) -> None:
        """A variable proxy_pass changes how nginx decides what path to forward, and
        the implicit form is the subtle one. Spelling out `$request_uri` forwards the
        original path and query exactly as the literal form did — getting this wrong
        breaks every route while looking like a small edit."""
        for line in self._conf().splitlines():
            stripped = line.strip()
            if stripped.startswith("proxy_pass"):
                assert "$request_uri" in stripped, stripped

    def test_every_proxied_location_is_covered(self) -> None:
        """API, websocket and MJPEG. Missing one leaves a route that dies on restart
        while the other two recover, which is harder to diagnose than all three."""
        conf = self._conf()
        # Directive lines only. The prose above them quotes `proxy_pass http://api:8080`
        # to explain why it is wrong, and a plain substring count picks that up too.
        directives = [
            line.strip() for line in conf.splitlines() if line.strip().startswith("proxy_pass")
        ]
        # No exact count. The two tests above already iterate EVERY proxy_pass line and
        # require the variable form and an explicit `$request_uri`, which is what actually
        # makes a route survive an api restart — so a count here adds nothing and blocks a
        # legitimate new location. `/api/live/` was added because `/api/live/...` otherwise
        # falls into `location /api/`, which buffers and drops `Upgrade`: the MJPEG picture
        # stalls and the WebSocket handshake fails.
        assert directives, "no location proxies to the api at all"
        for location in (
            "location /api/",
            "location /api/live/",
            "location /ws",
            "location /stream/",
        ):
            assert location in conf, f"{location} is missing; that route dies on restart"
