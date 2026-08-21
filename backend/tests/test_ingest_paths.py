"""SAC-82: N ingest paths, one per camera, from a list in .env.

WHY THIS FILE EXISTS

A real CCTV camera was relayed into the pilot VM's ingest and took over `phone/live` —
the only path that existed — because that was the only path there was to publish to.
The phone and the camera then had one path between them, and **two publishers on one
path is a wrong count with nothing surfacing it**: MediaMTX accepts the second stream,
the camera worker reads whichever frames arrive, and both cameras go on reporting
healthy. Nothing in the stack, the dashboard or the logs says a count came from two
sources.

So the path list is now data (`MTX_INGEST_PATHS`), a second camera is a line in .env,
and a third is another line. The generator is what stands between a public port and
strangers, which is why these tests RENDER it and parse the result rather than reading
the template: every defect this feature has shipped got past a test that inspected the
template and never ran the script.

Two properties are load-bearing beyond "it works":

1. **The single-path render is unchanged, byte for byte.** The owner's camera is
   publishing to `phone/live` while this is being read. A rename, a re-scoped
   permission or a moved credential variable would drop a live stream.
2. **Every refusal happens before anything is written.** A half-rendered config on a
   public port is worse than none: mediamtx starts, and the operator debugs the phone.

PowerShell cannot run in this environment, so the .ps1 twin is asserted rule by rule
against the .sh in `test_the_two_generators_stay_twins` — the twin property is
documented in both scripts and there is no other check on it here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.ingestutil import (
    GOOD_PASS,
    LIVE_PATH,
    OPS,
    SECOND_PASS,
    SINGLE_CAMERA_GOLDEN,
    THIRD_PASS,
    default_render,
    env_text,
    live_env,
    render,
    render_ok,
    template_text,
)

TWO_CAMERAS = env_text(
    MTX_INGEST_PATHS=f"{LIVE_PATH},cam2/live",
    MTX_PUBLISH_USER="phone",
    MTX_PUBLISH_PASS=GOOD_PASS,
    MTX_PUBLISH_USER_2="yardcam",
    MTX_PUBLISH_PASS_2=SECOND_PASS,
)

THREE_CAMERAS = env_text(
    MTX_INGEST_PATHS=f"{LIVE_PATH},cam2/live,cam3/live",
    MTX_PUBLISH_USER="phone",
    MTX_PUBLISH_PASS=GOOD_PASS,
    MTX_PUBLISH_USER_2="yardcam",
    MTX_PUBLISH_PASS_2=SECOND_PASS,
    MTX_PUBLISH_USER_3="gatecam",
    MTX_PUBLISH_PASS_3=THIRD_PASS,
)


class TestOnePathAndOneCredentialPerCamera:
    """The rendered config, parsed. Structure, not string matching: the first version of
    this config passed a test that searched the file for a substring while declaring
    settings MediaMTX had removed."""

    def test_each_camera_gets_its_own_entry_scoped_to_its_own_path(self, tmp_path: Path) -> None:
        """One `authInternalUsers` entry per declared path, publish-only, and allowed on
        that path and no other.

        The "and no other" half is the point. A publish permission covering both paths
        would let one camera's credential publish into the other camera's stream, which
        is the wrong count this ticket exists to prevent — arriving through the
        credential system instead of through a shared path name.
        """
        result = render_ok(tmp_path, TWO_CAMERAS)
        assert result.declared == [LIVE_PATH, "cam2/live"]

        publishers = result.entries_allowing("publish")
        assert len(publishers) == len(result.declared), publishers
        for publisher, path in zip(publishers, result.declared, strict=True):
            assert result.paths_allowed(publisher, "publish") == {path}
            assert result.paths_allowed(publisher, "read") == set(), (
                "a publish credential must not also read the footage back"
            )
            assert len(publisher["permissions"]) == 1, publisher

    def test_the_credentials_land_on_the_paths_they_were_written_for(self, tmp_path: Path) -> None:
        """MTX_INGEST_PATHS is positional and the suffixes are indices, so a swap here
        is silent: both cameras would authenticate, both would publish, and each would
        be filling the other's stream."""
        publishers = render_ok(tmp_path, TWO_CAMERAS).entries_allowing("publish")
        assert [(user["user"], user["pass"]) for user in publishers] == [
            ("phone", GOOD_PASS),
            ("yardcam", SECOND_PASS),
        ]

    def test_the_worker_can_read_every_path_and_publish_to_none(self, tmp_path: Path) -> None:
        """The anonymous reader is the camera worker. A path it cannot read is a camera
        that reports OFFLINE while the publisher streams happily into it — both halves
        look correct in isolation, which is the hardest state to debug from."""
        result = render_ok(tmp_path, TWO_CAMERAS)
        readers = result.entries_allowing("read")
        assert len(readers) == 1, readers
        reader = readers[0]
        assert reader["user"] == "any"
        assert reader["pass"] in (None, "")
        assert result.paths_allowed(reader, "read") == set(result.declared)
        assert result.paths_allowed(reader, "publish") == set(), (
            "the anonymous entry must never be able to publish"
        )

    def test_a_third_camera_is_a_line_of_config_not_a_change_of_code(self, tmp_path: Path) -> None:
        """The wall this ticket moves. A hard-coded second path would have put the same
        wall two cameras out."""
        result = render_ok(tmp_path, THREE_CAMERAS)
        assert result.declared == [LIVE_PATH, "cam2/live", "cam3/live"]
        assert len(result.entries_allowing("publish")) == 3
        assert result.paths_allowed(result.entries_allowing("read")[0], "read") == {
            LIVE_PATH,
            "cam2/live",
            "cam3/live",
        }

    def test_undeclared_paths_stay_undeclared(self, tmp_path: Path) -> None:
        """`source: publisher` and an explicit list, so a publisher cannot invent a
        stream by pushing to a name nobody configured."""
        result = render_ok(tmp_path, TWO_CAMERAS)
        assert result.config["pathDefaults"]["source"] == "publisher"
        assert "cam3/live" not in result.declared

    def test_two_cameras_may_not_share_one_path(self, tmp_path: Path) -> None:
        """The failure this whole ticket is about, refused where it can still be
        explained rather than at the counter.

        Both credential pairs are set deliberately. The first version of this test set
        only the first pair, so it passed on the MISSING SECOND CREDENTIAL — mutation
        testing (removing the duplicate-path check) failed no test at all, which is how
        a vacuous test looks from the outside: green, and about nothing.
        """
        result = render(
            tmp_path,
            env_text(
                MTX_INGEST_PATHS=f"{LIVE_PATH},{LIVE_PATH}",
                MTX_PUBLISH_USER="phone",
                MTX_PUBLISH_PASS=GOOD_PASS,
                MTX_PUBLISH_USER_2="yardcam",
                MTX_PUBLISH_PASS_2=SECOND_PASS,
            ),
        )
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file
        assert "twice" in result.output, result.output

    def test_two_cameras_may_not_share_one_publish_user(self, tmp_path: Path) -> None:
        """A shared credential is a stolen credential that publishes to both cameras,
        and it also depends on MediaMTX's entry-matching order to work at all."""
        result = render(
            tmp_path,
            env_text(
                MTX_INGEST_PATHS=f"{LIVE_PATH},cam2/live",
                MTX_PUBLISH_USER="phone",
                MTX_PUBLISH_PASS=GOOD_PASS,
                MTX_PUBLISH_USER_2="phone",
                MTX_PUBLISH_PASS_2=SECOND_PASS,
            ),
        )
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file

    def test_a_one_segment_path_is_refused(self, tmp_path: Path) -> None:
        """MediaMTX builds the path as `"/" + app + "/" + stream`, so `phone` alone is
        refused by the server as unconfigured and by Larix outright. That mistake has
        already cost one operator a full round of debugging on a stack where the
        firewall and the credentials were both correct."""
        result = render(
            tmp_path,
            env_text(
                MTX_INGEST_PATHS="phone",
                MTX_PUBLISH_USER="phone",
                MTX_PUBLISH_PASS=GOOD_PASS,
            ),
        )
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file


class TestEveryCredentialIsChecked:
    """The rules the single-credential version enforced, now enforced per camera.

    Each of these would otherwise surface as `authentication failed` on the publisher —
    the one message that is indistinguishable from every other cause of itself.
    """

    # ':' splits the credential in an rtmp:// URL, '#' starts a YAML comment, and
    # '&' '=' '?' break the ?user=&pass= query string the credential must travel in,
    # because MediaMTX has no other way to receive one over RTMP.
    FORBIDDEN = [":", "#", "&", "=", "?"]

    @pytest.mark.parametrize("char", FORBIDDEN)
    @pytest.mark.parametrize("key", ["MTX_PUBLISH_USER", "MTX_PUBLISH_PASS"])
    def test_the_first_camera_refuses_each_forbidden_character(
        self, key: str, char: str, tmp_path: Path
    ) -> None:
        env = {"MTX_PUBLISH_USER": "phone", "MTX_PUBLISH_PASS": GOOD_PASS}
        env[key] = f"aVeryLong{char}Value"
        result = render(tmp_path, env_text(**env))
        assert result.returncode != 0, f"{key}={env[key]!r} was accepted: {result.output}"
        assert not result.wrote_a_file

    @pytest.mark.parametrize("char", FORBIDDEN)
    @pytest.mark.parametrize("key", ["MTX_PUBLISH_USER_2", "MTX_PUBLISH_PASS_2"])
    def test_the_second_camera_refuses_each_forbidden_character(
        self, key: str, char: str, tmp_path: Path
    ) -> None:
        """The second camera's credential travels down the same RTMP query string. A
        check that covered only the first pair would be a check on the camera that is
        already working."""
        env = {
            "MTX_INGEST_PATHS": f"{LIVE_PATH},cam2/live",
            "MTX_PUBLISH_USER": "phone",
            "MTX_PUBLISH_PASS": GOOD_PASS,
            "MTX_PUBLISH_USER_2": "yardcam",
            "MTX_PUBLISH_PASS_2": SECOND_PASS,
        }
        env[key] = f"aVeryLong{char}Value"
        result = render(tmp_path, env_text(**env))
        assert result.returncode != 0, f"{key}={env[key]!r} was accepted: {result.output}"
        assert not result.wrote_a_file

    @pytest.mark.parametrize(
        "key,value",
        [
            ("MTX_PUBLISH_PASS", "short"),
            ("MTX_PUBLISH_PASS", "elevenchars"),
            ("MTX_PUBLISH_PASS", "change-me-long-and-random"),
            ("MTX_PUBLISH_PASS", "REPLACE_ME_WITH_A_LONG_RANDOM_PASSWORD"),
            ("MTX_PUBLISH_USER", "REPLACE_ME_WITH_A_PUBLISH_USERNAME"),
            ("MTX_PUBLISH_PASS", "a long enough pass"),
        ],
        ids=["short", "eleven", "example", "placeholder-pass", "placeholder-user", "spaces"],
    )
    def test_the_first_camera_refuses_a_credential_that_cannot_work(
        self, key: str, value: str, tmp_path: Path
    ) -> None:
        """Eleven characters is in here because an off-by-one on the length check is
        the kind of thing a `>= 12` test with a five-character password never notices.

        The `.env.example` placeholders are refused too: the example value the old
        check named (`change-me-long-and-random`) is no longer the string the template
        ships, so refusing only that one would have let `REPLACE_ME_WITH_A_LONG_RANDOM_
        PASSWORD` — 38 characters, no forbidden punctuation — onto a public port.
        """
        env = {"MTX_PUBLISH_USER": "phone", "MTX_PUBLISH_PASS": GOOD_PASS}
        env[key] = value
        result = render(tmp_path, env_text(**env))
        assert result.returncode != 0, f"{key}={value!r} was accepted: {result.output}"
        assert not result.wrote_a_file

    def test_the_example_value_is_refused_by_name_and_not_just_as_a_placeholder(
        self, tmp_path: Path
    ) -> None:
        """`change-me-long-and-random` matches the generic placeholder rule too, so the
        check that names it changes no verdict — only the message.

        The message is the part worth keeping: it says which value is wrong and what it
        was protecting. This is pinned on its own because deleting the named check
        failed no test at all when it was mutated, and "the rule is redundant" and "the
        rule is untested" look identical from a green run.
        """
        result = render(
            tmp_path,
            env_text(MTX_PUBLISH_USER="phone", MTX_PUBLISH_PASS="change-me-long-and-random"),
        )
        assert result.returncode != 0
        assert "still the example value" in result.output, result.output
        assert "strangers publishing into your counter" in result.output

    @pytest.mark.parametrize(
        "key,value",
        [
            ("MTX_PUBLISH_PASS_2", "short"),
            ("MTX_PUBLISH_PASS_2", "elevenchars"),
            ("MTX_PUBLISH_PASS_2", "change-me-long-and-random"),
            ("MTX_PUBLISH_PASS_2", "REPLACE_ME_WITH_A_SECOND_LONG_RANDOM_PASSWORD"),
        ],
        ids=["short", "eleven", "example", "placeholder"],
    )
    def test_the_second_camera_refuses_a_credential_that_cannot_work(
        self, key: str, value: str, tmp_path: Path
    ) -> None:
        env = {
            "MTX_INGEST_PATHS": f"{LIVE_PATH},cam2/live",
            "MTX_PUBLISH_USER": "phone",
            "MTX_PUBLISH_PASS": GOOD_PASS,
            "MTX_PUBLISH_USER_2": "yardcam",
            "MTX_PUBLISH_PASS_2": SECOND_PASS,
        }
        env[key] = value
        result = render(tmp_path, env_text(**env))
        assert result.returncode != 0, f"{key}={value!r} was accepted: {result.output}"
        assert not result.wrote_a_file

    def test_a_declared_path_with_no_credential_is_refused(self, tmp_path: Path) -> None:
        """Rendering it anyway would declare a path nobody can publish to, and the
        camera's symptom would be `authentication failed` — pointing at the password,
        the one thing that is not wrong."""
        result = render(
            tmp_path,
            env_text(
                MTX_INGEST_PATHS=f"{LIVE_PATH},cam2/live",
                MTX_PUBLISH_USER="phone",
                MTX_PUBLISH_PASS=GOOD_PASS,
            ),
        )
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file
        assert "MTX_PUBLISH_USER_2" in result.output and "cam2/live" in result.output

    def test_a_credential_for_a_path_nobody_declared_is_refused(self, tmp_path: Path) -> None:
        """The other half of the same mistake: the operator adds the camera's password
        and forgets its path. Rendering would then quietly ignore the credential, and
        the camera would be refused as unconfigured with a correct password set."""
        result = render(
            tmp_path,
            live_env(MTX_PUBLISH_USER_3="gatecam", MTX_PUBLISH_PASS_3=THIRD_PASS),
        )
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file
        assert "MTX_INGEST_PATHS" in result.output

    def test_a_suffixed_first_credential_is_refused_rather_than_ignored(
        self, tmp_path: Path
    ) -> None:
        """`MTX_PUBLISH_USER_1` looks right and is not read: docker-compose.yml requires
        the unsuffixed names, so the first camera must use those. Silently ignoring it
        would leave the operator's edit with no effect and no message."""
        result = render(tmp_path, live_env(MTX_PUBLISH_USER_1="phone"))
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file
        assert "MTX_PUBLISH_USER" in result.output

    def test_an_unknown_argument_is_refused_rather_than_treated_as_normal(
        self, tmp_path: Path
    ) -> None:
        """`--Open` used to render the PASSWORD config while the operator believed they
        had asked for the anonymous one, and the only symptom was on the phone."""
        result = render(tmp_path, live_env(), "--Open")
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file


class TestNoPlaceholderReachesThePort:
    """`__PUBLISH_PASS__` left in the file would BE the password, on a public port.

    The check lives in the generator; this asserts it for every camera count and both
    modes, because the substitution is now per-camera and a template edit that moved a
    line out of its `#@repeat` block would leave one entry unrendered rather than all
    of them.
    """

    @pytest.mark.parametrize("cameras", [1, 2, 3])
    @pytest.mark.parametrize("mode", [(), ("--open",)])
    def test_nothing_that_looks_like_a_placeholder_survives(
        self, cameras: int, mode: tuple[str, ...], tmp_path: Path
    ) -> None:
        env = [live_env(), TWO_CAMERAS, THREE_CAMERAS][cameras - 1]
        result = render_ok(tmp_path, env, *mode)
        assert "__PUBLISH_" not in result.text, (cameras, mode)

    def test_the_generator_refuses_a_template_it_cannot_fill(self, tmp_path: Path) -> None:
        """A template whose `#@repeat` markers no longer bracket the publisher entry
        leaves `__PUBLISH_USER__` in the output. That must be a hard failure with
        nothing written, not a config that starts."""
        broken = template_text().replace("  #@repeat\n", "", 1)
        result = render(tmp_path, live_env(), template=broken)
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file, "a config with placeholders was written"

    def test_the_generator_refuses_a_shape_it_can_fill_but_should_not(self, tmp_path: Path) -> None:
        """The other kind of template edit: one that substitutes cleanly and is still
        wrong.

        Here the read-permission block is duplicated, so every path is granted two read
        permissions. No placeholder survives, so the placeholder guard says nothing —
        the generator's own count of what it wrote is the only thing that notices. That
        check was added defensively and, mutated out, failed no test until this one: a
        guard nothing exercises is a guard nobody will keep.
        """
        block = (
            "      #@repeat\n      - action: read\n        path: __PUBLISH_PATH__\n      #@end\n"
        )
        template = template_text()
        assert block in template, "the read-permission block is not the shape assumed here"
        result = render(tmp_path, live_env(), template=template.replace(block, block * 2, 1))
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file
        assert "permission line" in result.output, result.output


class TestThePilotVmsPathIsUntouched:
    """The owner's CCTV camera is publishing to `phone/live` while this runs.

    Everything here is about that being a no-op: same path name, same credential
    variables, same permissions, same bytes.
    """

    def test_the_default_is_the_path_that_is_live(self, tmp_path: Path) -> None:
        """An .env written before MTX_INGEST_PATHS existed must keep working. There is
        no second source of truth for this default: it is the generator's."""
        result = default_render(tmp_path)
        assert result.declared == [LIVE_PATH]

    def test_it_still_reads_the_unsuffixed_credential_variables(self, tmp_path: Path) -> None:
        """docker-compose.yml requires MTX_PUBLISH_USER / MTX_PUBLISH_PASS by name, and
        the VM's .env has exactly those two set."""
        publishers = default_render(tmp_path).entries_allowing("publish")
        assert len(publishers) == 1
        assert (publishers[0]["user"], publishers[0]["pass"]) == ("phone", GOOD_PASS)
        assert publishers[0]["permissions"] == [{"action": "publish", "path": LIVE_PATH}]

    def test_the_single_camera_render_is_byte_for_byte_what_it_was(self, tmp_path: Path) -> None:
        """The fixture was captured from the generator as it stood before the path list
        existed, on the same .env this test writes.

        Bytes and not structure, deliberately: the rendered file is what an operator
        reads while debugging a stream that will not connect, and every comment in it
        records something that cost a real debugging round. If this fails, the render
        for the LIVE path changed — read the diff before regenerating the fixture, and
        regenerate it only when the change to the live path is the intended one.
        """
        result = default_render(tmp_path)
        assert result.text == SINGLE_CAMERA_GOLDEN.read_text(encoding="utf-8")

    def test_the_open_mode_render_differs_only_by_the_credential_lines(
        self, tmp_path: Path
    ) -> None:
        """`--open` used to be an exact two-line replacement on the template. It is now
        a credential value per camera, so this pins the two renders to the same
        relationship they had before: the publisher's user and pass, and nothing else.
        """
        golden = SINGLE_CAMERA_GOLDEN.read_text(encoding="utf-8")
        expected = golden.replace(
            f"  - user: phone\n    pass: {GOOD_PASS}\n",
            "  - user: any\n    pass:\n",
        )
        assert expected != golden, "the fixture no longer contains the publisher block"
        assert render_ok(tmp_path, live_env(), "--open").text == expected

    def test_the_findings_the_template_records_survive_into_the_rendered_file(
        self, tmp_path: Path
    ) -> None:
        """Three comments in the template are the whole return on three debugging
        rounds, and the rendered file is where an operator reads them. The `#@`
        directive lines are stripped at render time — these must not be."""
        text = default_render(tmp_path).text
        for finding in (
            '`"/" + app + "/" + stream`',  # the path is BOTH URL segments
            "do not exist in MediaMTX 1.9.x",  # publishUser/publishPass were removed
            "MediaMTX does not expand `${VAR}` inside its YAML",  # why a template exists
            "[RTMP] closed: path 'phone/live' is not configured",  # the observed log line
            "Can't find rtmp app and stream",  # what Larix says to a one-segment URL
        ):
            assert finding in text, f"the rendered config lost: {finding}"

    def test_dropping_the_live_path_is_allowed_but_never_silent(self, tmp_path: Path) -> None:
        """An operator who edits MTX_INGEST_PATHS and forgets `phone/live` takes the
        live camera off the air on the next recreate. The generator cannot know whether
        that was meant, so it renders and says so."""
        result = render_ok(
            tmp_path,
            env_text(
                MTX_INGEST_PATHS="cam2/live",
                MTX_PUBLISH_USER="phone",
                MTX_PUBLISH_PASS=GOOD_PASS,
            ),
        )
        assert result.declared == ["cam2/live"]
        assert "WARNING" in result.output
        assert LIVE_PATH in result.output

    def test_it_says_that_applying_the_config_drops_a_live_publisher(self, tmp_path: Path) -> None:
        """The instruction it prints restarts mediamtx. On this VM that disconnects a
        camera that is counting, so the operator has to be told before they run it —
        not after the stream stops."""
        output = default_render(tmp_path).output.lower()
        assert "--force-recreate mediamtx" in output
        assert "dropped" in output and "reconnect" in output


class TestOpenModeKeepsItsOnlyRemainingControl:
    """`--open` removes the password because some publishers cannot send one: MediaMTX
    accepts RTMP credentials only as `?user=&pass=` query parameters and has no
    challenge-response handshake. The network becomes the control, so the instruction
    that says so is the last thing standing between the port and the internet."""

    def test_every_path_publishes_anonymously(self, tmp_path: Path) -> None:
        result = render_ok(tmp_path, TWO_CAMERAS, "--open")
        publishers = result.entries_allowing("publish")
        assert len(publishers) == 2
        for publisher, path in zip(publishers, result.declared, strict=True):
            assert publisher["user"] == "any"
            assert publisher["pass"] in (None, "")
            assert result.paths_allowed(publisher, "publish") == {path}
            assert result.paths_allowed(publisher, "read") == set()

    def test_it_still_prints_what_replaces_the_password(self, tmp_path: Path) -> None:
        """Silently removing the only access control would be the worst outcome here."""
        lowered = render_ok(tmp_path, TWO_CAMERAS, "--open").output.lower()
        assert "anonymous" in lowered
        assert "ip" in lowered and "firewall" in lowered
        assert "ifconfig.me" in lowered

    def test_it_says_the_anonymity_covers_every_path(self, tmp_path: Path) -> None:
        """With one path the sentence was complete. With two, an operator could read it
        as applying to the camera they were fixing."""
        output = render_ok(tmp_path, TWO_CAMERAS, "--open").output
        assert "EVERY path" in output
        assert output.count("ANONYMOUS") >= 2

    def test_it_leaves_no_copy_of_any_password(self, tmp_path: Path) -> None:
        """Someone who switches to `--open` because the password never worked should not
        still be shipping it in a file they now believe is credential-free."""
        text = render_ok(tmp_path, TWO_CAMERAS, "--open").text
        assert GOOD_PASS not in text
        assert SECOND_PASS not in text

    def test_it_does_not_demand_credentials_it_will_not_use(self, tmp_path: Path) -> None:
        """The first pair is still required in both modes, because docker-compose.yml
        refuses to start without it. The later pairs are not: compose does not know
        about them, and --open ignores every credential it is given."""
        result = render_ok(
            tmp_path,
            env_text(
                MTX_INGEST_PATHS=f"{LIVE_PATH},cam2/live",
                MTX_PUBLISH_USER="phone",
                MTX_PUBLISH_PASS=GOOD_PASS,
            ),
            "--open",
        )
        assert result.declared == [LIVE_PATH, "cam2/live"]

    @pytest.mark.parametrize("mode", [(), ("--open",)])
    def test_both_modes_still_require_the_variables_compose_checks(
        self, mode: tuple[str, ...], tmp_path: Path
    ) -> None:
        result = render(tmp_path, env_text(MTX_PUBLISH_USER="phone"), *mode)
        assert result.returncode != 0, result.output
        assert not result.wrote_a_file


class TestTheTwoGeneratorsStayTwins:
    """`ops/make-ingest-config.sh` and `.ps1` are documented as behavioural twins, and
    the owner is about to work on macOS as well as Windows.

    PowerShell cannot run here, so nothing executes the .ps1 — which makes a rule that
    exists in one script and not the other completely invisible. The consequence is
    specific: a credential accepted on macOS and refused on Windows, or worse, accepted
    on Windows and refused on macOS *after* the operator has already put it on the
    camera. So every rule is named here and looked for in both files.
    """

    @staticmethod
    def _scripts() -> tuple[str, str]:
        return (
            (OPS / "make-ingest-config.sh").read_text(encoding="utf-8"),
            (OPS / "make-ingest-config.ps1").read_text(encoding="utf-8"),
        )

    @pytest.mark.parametrize(
        "rule",
        [
            "MTX_INGEST_PATHS",  # the list itself
            "MTX_PUBLISH_USER",  # the first camera's pair, unsuffixed
            "MTX_PUBLISH_PASS",
            "MTX_PUBLISH_USER_",  # and the suffixed form for the rest
            "MTX_PUBLISH_PASS_",
            "phone/live",  # the default, and the path that is live
            "change-me-long-and-random",  # the example value both must refuse
            "REPLACE_ME",  # the placeholder family both must refuse
            "CHANGEME",
            "[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*",  # the path shape
            "#@repeat",  # the template directives
            "#@end",
            "__PUBLISH_USER__",  # the placeholders they substitute
            "__PUBLISH_PASS__",
            "__PUBLISH_PATH__",
            "ANONYMOUS",  # what open mode must announce
            "ifconfig.me",  # and the instruction that replaces the password
            "--force-recreate mediamtx",  # the restart that drops a live publisher
        ],
    )
    def test_both_scripts_carry_the_same_rule(self, rule: str) -> None:
        sh, ps1 = self._scripts()
        assert rule in sh, f"ops/make-ingest-config.sh no longer mentions {rule!r}"
        assert rule in ps1, f"ops/make-ingest-config.ps1 no longer mentions {rule!r}"

    def test_the_powershell_twin_substitutes_placeholders_the_template_has(self) -> None:
        """The .sh has a guard that catches a reformatted template (it greps its own
        output for `__PUBLISH_`); the .ps1 has the same guard, but only against the
        placeholder names it happens to know. If the template renamed one, -Open would
        write a file with a placeholder in it and this is the only thing that would
        notice."""
        import re

        template = (OPS / "mediamtx.template.yml").read_text(encoding="utf-8")
        _, ps1 = self._scripts()
        literals = {lit for lit in re.findall(r'"(__PUBLISH_[A-Z]+__)"', ps1)}
        assert literals, "the .ps1 no longer names the placeholders it substitutes"
        for literal in literals:
            assert literal in template, (
                f"the .ps1 substitutes {literal}, which the template does not contain — "
                "it would render a config with a placeholder still in it"
            )

    def test_the_powershell_twin_still_renders_anonymously_for_open_mode(self) -> None:
        """-Open is a switch on the .ps1 and `--open` on the .sh; both must end up with
        `any` and an empty password rather than a credential."""
        _, ps1 = self._scripts()
        assert "[switch]$Open" in ps1
        assert '$users     += "any"' in ps1
        assert '$passes    += ""' in ps1

    def test_the_powershell_twin_is_case_sensitive_where_the_shell_is(self) -> None:
        """PowerShell's `-match` and `-eq` ignore case and the shell's `case` does not.
        Left alone, `Change-Me-Long-And-Random` would be refused on Windows and accepted
        on macOS — the same .env, two verdicts.

        The exact operators are named. An earlier version of this test asserted only
        that `-cmatch` appeared *somewhere*, and a mutation that made the placeholder
        check case-insensitive failed nothing, because a different `-cmatch` elsewhere
        in the file kept the assertion true.
        """
        _, ps1 = self._scripts()
        assert "$value -ceq $ExamplePass" in ps1
        assert "-cmatch 'REPLACE_ME|REPLACE|change-me|changeme|CHANGEME'" in ps1
        assert "$paths -ccontains $entry" in ps1, "a repeated path must be case-sensitive"
        assert "$seenUsers -ccontains $user" in ps1, "a shared user must be case-sensitive"

    def test_the_two_scripts_enforce_the_same_numbers_and_characters(self) -> None:
        """The rules that are values rather than words, spelled out per script.

        `"12" in both files` was the first version of this and it was vacuous: changing
        the .ps1's minimum to zero left other 12s in the file and failed no test. What a
        twin needs asserted is the comparison itself.
        """
        sh, ps1 = self._scripts()
        assert '[ "${#pass}" -ge 12 ]' in sh
        assert "$pass.Length -lt 12" in ps1
        assert "*[:#\\&=?]*" in sh
        assert "-match '[:#&=?]'" in ps1
        assert "*[[:space:]]*" in sh
        assert "-match '\\s'" in ps1
        assert "*REPLACE_ME*|*REPLACE*|*change-me*|*changeme*|*CHANGEME*" in sh
