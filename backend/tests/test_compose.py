"""SAC-7 AC1: the compose stack declares every TDD §4 service correctly."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

BACKEND_SERVICES = {
    "api",
    "session-manager",
    "camera-workers",
    "upload-worker",
    "catchup-worker",
    "retention-worker",
}


def _compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def test_all_tdd_services_present() -> None:
    services = set(_compose()["services"])
    assert services >= BACKEND_SERVICES | {"postgres", "redis", "frontend"}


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
    assert "8080:8080" in services["api"]["ports"]
    assert "80:80" in services["frontend"]["ports"]


def test_catchup_worker_is_on_demand() -> None:
    assert _compose()["services"]["catchup-worker"].get("profiles") == ["catchup"]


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
    assert "image" not in frontend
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
