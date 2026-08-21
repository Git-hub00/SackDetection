"""SAC-7 AC1: the compose stack declares every TDD §4 service correctly."""

from __future__ import annotations

from pathlib import Path

import yaml

from tests.ingestutil import GOOD_PASS, Render, default_render, live_env, render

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
        thing with extra steps."""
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

    def test_it_writes_the_file_compose_mounts(self, tmp_path: Path) -> None:
        """The generator's output path and the bind mount's source have to be the
        same string, or compose creates a DIRECTORY there and mediamtx exits."""
        mounts = _compose()["services"]["mediamtx"]["volumes"]
        assert any(str(m).startswith("./ops/mediamtx.yml:") for m in mounts), mounts
        _, _, rendered = self._run(tmp_path)
        assert rendered.is_file()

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


class TestTheIngestSelfCheck:
    """SAC-37 follow-up: `ops/check-ingest.ps1`.

    Getting one phone publishing took six rounds of an operator pasting logs, and
    five of those went to the wrong suspect — each symptom pointed somewhere
    plausible and wrong. The script exists so the whole chain is checked in one
    command, in the order that eliminates the most, and so the *next* person does
    not repeat the sequence.

    PowerShell cannot run here, so these assertions are about drift: the script
    prints the URLs an operator types, and if those ever disagree with the template
    the script becomes a confident source of the wrong answer — worse than no
    script at all.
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
