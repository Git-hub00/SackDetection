"""`ops/push-camera.sh` and `ops/push-camera.ps1` are twins. This is what holds them so.

WHY THIS FILE EXISTS

The two scripts are documented as behavioural twins and they had silently stopped being
twins in two ways, both found on a real camera rather than by reading:

1. **They disagreed about the stream path.** The .ps1 defaulted to
   `/cam/realmonitor?channel=1&subtype=1` and the .sh to `/video/live?channel=1&subtype=1`.
   The first 404s on the owner's camera and the second is what worked, so the same camera
   and the same operator got a working relay on macOS and a 404 on Windows. Neither path
   is a winner — `/cam/realmonitor` is right on most Dahua-OEM units and `/video/live` on
   this one — so both scripts now SWEEP the known candidates when the configured path
   404s, and both name the camera's own **Setting > Network > Port** page as the authority.
   That page printed the correct format the whole time while twelve paths were guessed.

2. **Only the .sh masked credentials in ffprobe's output.** ffprobe echoes the URL it was
   given, password included, back into its own error text, so the Windows twin printed a
   password to the terminal on every failed probe.

PowerShell CANNOT BE EXECUTED in this environment, so nothing runs the .ps1 and a rule
that exists in one script and not the other is invisible. The .sh side of every rule below
was exercised end to end against a stubbed ffprobe (a 404-on-everything camera, a
404-except-one camera, and a 401 camera, to confirm the sweep fires on 404 and on nothing
else). The .ps1 side is inspection only, so the assertions here name **exact operators and
exact values** rather than looking for a token somewhere in the file: an earlier test in
this repository asserted only that `-cmatch` appeared *somewhere*, and a mutation that made
the check case-insensitive failed nothing because a different `-cmatch` kept it true.

The masking pair goes further than string comparison. Both mask implementations are lifted
OUT of the script text and RUN — sed for the .sh, the extracted `.Replace()` pairs for the
.ps1 — against the real credential-bearing line ffprobe emits, and asserted to produce the
same masked string. That is the closest thing to executing the .ps1 that is available here.
"""

from __future__ import annotations

import re
import subprocess

import pytest

from tests.ingestutil import OPS

SH = OPS / "push-camera.sh"
PS1 = OPS / "push-camera.ps1"

#: The default both scripts must carry. Not a winner and not treated as one — a 404 on it
#: is swept — but it must be the SAME default on both platforms, because a default that
#: differed by platform is the defect this file exists to prevent recurring.
DEFAULT_STREAM_PATH = "/cam/realmonitor?channel=1&subtype=1"

#: Swept, in this order, when the configured path 404s. Order is asserted, not just
#: membership: a sweep that tried `/live` before `/video/live` would settle on whichever
#: generic path a camera happens to answer instead of its documented sub-stream.
CANDIDATES = [
    "/cam/realmonitor?channel=1&subtype=0",
    "/cam/realmonitor?channel=1&subtype=1",
    "/video/live?channel=1&subtype=0",
    "/video/live?channel=1&subtype=1",
    "/Streaming/Channels/101",
    "/Streaming/Channels/102",
    "/live",
    "/live/ch0",
    "/h264/ch1/main/av_stream",
    "/stream1",
    "/video1",
    "/media/video1",
]

#: The page that had the answer printed on it the whole time. Naming it is half of what
#: job the sweep does: the sweep is the fallback, this is the fix.
AUTHORITY = "Setting > Network > Port"

#: Quoted off the camera's own page, verbatim, so an operator reading the failure text
#: recognises the line they are being sent to look at.
AUTHORITY_FORMAT = (
    "RTSP Format: rtsp://<Username>:<Password>@<IP Address>:554/video/live?channel=1&subtype=0"
)


def sh_text() -> str:
    return SH.read_text(encoding="utf-8")


def ps1_text() -> str:
    return PS1.read_text(encoding="utf-8")


class TestNeitherScriptSilentlyFourOhFours:
    """A 404 means RTSP answered and the password worked and only the path is wrong. Both
    scripts must act on that rather than report it, and both must act identically."""

    def test_the_default_stream_path_is_the_same_on_both_platforms(self) -> None:
        """The original defect, asserted directly. The two literals are spelled out per
        script because that is where they diverged: matching on
        `DEFAULT_STREAM_PATH in text` alone would pass while one script still carried the
        other path as its default and merely mentioned this one in a comment."""
        assert f'STREAM_PATH="{DEFAULT_STREAM_PATH}"' in sh_text()
        assert f'[string]$StreamPath = "{DEFAULT_STREAM_PATH}"' in ps1_text()

    def test_both_sweep_the_same_twelve_candidates_in_the_same_order(self) -> None:
        """Extracted from each script's own list rather than searched for, so a candidate
        added to one script and not the other fails here."""
        sh_list = re.search(r"STREAM_PATH_CANDIDATES=\(\n(.*?)\n\)\n", sh_text(), re.DOTALL)
        assert sh_list, "ops/push-camera.sh has no STREAM_PATH_CANDIDATES array"
        ps1_list = re.search(r"\$StreamPathCandidates = @\(\n(.*?)\n\)\n", ps1_text(), re.DOTALL)
        assert ps1_list, "ops/push-camera.ps1 has no $StreamPathCandidates array"

        assert re.findall(r'"([^"]+)"', sh_list.group(1)) == CANDIDATES
        assert re.findall(r'"([^"]+)"', ps1_list.group(1)) == CANDIDATES

    def test_the_sweep_fires_on_404_and_on_nothing_else(self) -> None:
        """A 401 is a wrong password and a timeout is a wrong address; sweeping either
        would waste a minute and then give the same answer. The exact test is named in
        each script — `'404' in both files` would be satisfied by the guidance text."""
        assert "printf '%s' \"$PROBE_FIRST\" | grep -q '404'" in sh_text()
        assert "($probeFirst | Out-String) -match '404'" in ps1_text()

    def test_both_probe_the_configured_path_first_with_the_same_timeout(self) -> None:
        sh_probe = 'if probe_path "$STREAM_PATH" 8000000; then PROBE_RC=0; else PROBE_RC=$?; fi'
        assert sh_probe in sh_text()
        assert "$probeRc = ProbePath $StreamPath 8000000" in ps1_text()

    def test_both_give_each_swept_candidate_the_same_shorter_timeout(self) -> None:
        """Twelve candidates at the 8s probe timeout is a 96-second sweep. The candidate
        timeout is a separate number in both files and it must be the same number."""
        assert 'if probe_path "$cand" 4000000; then' in sh_text()
        assert "$probeRc = ProbePath $cand 4000000" in ps1_text()

    def test_both_skip_the_path_they_already_tried_case_sensitively(self) -> None:
        """`-eq` in PowerShell ignores case and the shell's `=` does not. Left alone, a
        path differing only in case would be skipped on Windows and re-probed on macOS —
        harmless here, but it is the same class of divergence as the default path, and the
        operator asked for identical behaviour."""
        assert 'if [ "$cand" = "$STREAM_PATH" ]; then continue; fi' in sh_text()
        assert "if ($cand -ceq $StreamPath) { continue }" in ps1_text()

    def test_both_relay_over_the_path_that_answered(self) -> None:
        """The point of the sweep. Finding the path and then relaying over the configured
        one would report success and stream nothing, which is the silent failure this whole
        change is against.

        The rebuild is asserted INSIDE the sweep block, after the loop. The first version
        of this test looked for the same line anywhere in the file and was vacuous: the url
        is also built once in section 4 from the configured path, so deleting the rebuild
        left the assertion true — mutation testing caught it, which is why it reads like
        this now.
        """
        sh_rebuild = 'RTSP="$(rtsp_for "$STREAM_PATH")"'
        sh_after_loop = sh_text().split('say "no answer: $cand"\n    done\n', 1)
        assert len(sh_after_loop) == 2, "ops/push-camera.sh has no candidate sweep loop"
        assert sh_rebuild in sh_after_loop[1].split("\nfi\n", 1)[0]

        ps1_after_loop = ps1_text().split('Say "no answer: $cand"\n  }\n', 1)
        assert len(ps1_after_loop) == 2, "ops/push-camera.ps1 has no candidate sweep loop"
        assert "$rtsp = RtspFor $StreamPath" in ps1_after_loop[1].split("\n}\n", 1)[0]

    def test_both_report_which_candidate_answered(self) -> None:
        """ "Report which answered" is a requirement, not a nicety: the operator has to be
        able to pass it next time instead of re-sweeping every start."""
        assert 'good "answered: $cand"' in sh_text()
        assert 'Good "answered: $cand"' in ps1_text()
        assert "--stream-path '$cand'" in sh_text()
        assert "-StreamPath '$cand'" in ps1_text()

    @pytest.mark.parametrize("script", [SH, PS1], ids=["sh", "ps1"])
    def test_both_name_the_camera_page_as_the_authority(self, script: object) -> None:
        """The sweep is the fallback; reading the camera's own page is the answer. Both
        scripts must say so, and both must quote the format line the page actually shows,
        twice — once where the sweep starts and once in the failure text after it fails."""
        text = script.read_text(encoding="utf-8")  # type: ignore[attr-defined]
        assert text.count(AUTHORITY) >= 3, (
            f"{script} mentions {AUTHORITY!r} {text.count(AUTHORITY)} times; the sweep "
            "announcement, the success note and the final guidance each need it"
        )
        assert text.count(AUTHORITY_FORMAT) == 2, (
            f"{script} quotes the camera's own RTSP format line "
            f"{text.count(AUTHORITY_FORMAT)} times, not twice"
        )

    @pytest.mark.parametrize("script", [SH, PS1], ids=["sh", "ps1"])
    def test_neither_script_still_tells_the_operator_not_to_sweep(self, script: object) -> None:
        """Both files used to say so, in the .sh as "Do not sweep candidate paths". They
        now do sweep, and guidance that contradicts the code is worse than none."""
        text = script.read_text(encoding="utf-8")  # type: ignore[attr-defined]
        assert "Do not sweep" not in text
        assert "do not sweep" not in text

    def test_the_powershell_probe_can_see_a_failure_rather_than_throwing_on_it(self) -> None:
        """PowerShell 7.3+ can turn a native command's non-zero exit into a terminating
        error while $ErrorActionPreference is "Stop". ffprobe exiting 1 IS the signal here,
        so the probe function relaxes the preference in its own scope. Without this the
        sweep would never run at all — the throw would carry past the check.

        Asserted inside the function body, not merely present in the file: setting it at
        script scope would relax every other native call too, including the ICS restart
        whose failure is caught deliberately."""
        body = re.search(
            r"function ProbePath\(\$path, \$timeoutUs\) \{(.*?)\n\}\n", ps1_text(), re.DOTALL
        )
        assert body, "ops/push-camera.ps1 has no ProbePath function"
        assert '$ErrorActionPreference = "Continue"' in body.group(1)
        assert ps1_text().count('$ErrorActionPreference = "Continue"') == 1, (
            "the relaxed preference must stay inside ProbePath"
        )
        assert '$ErrorActionPreference = "Stop"' in ps1_text()


class TestFfprobeOutputIsMaskedOnBothPlatforms:
    """ffprobe echoes the URL it was handed — password and all — into its own error text.
    The .sh masked it and the .ps1 did not, so Windows printed a password on every failed
    probe. These tests run both mask implementations rather than compare their source."""

    #: The line a failed probe emits, with the password already URL-encoded the way both
    #: scripts encode it. `Mill/North` -> `Mill%2FNorth` is the case that matters: a raw
    #: `/` in a password ends the URL's authority early, so the address does not parse at
    #: all and the failure looks exactly like a wrong password. (A raw `@` does parse --
    #: userinfo splits at the LAST `@` -- which is why the example here is not one.)
    #: Chosen so that masked and unmasked differ: a fixture like "x" would be hidden by
    #: any sed expression at all, including a wrong one.
    CAM_PASS_ENC = "Mill%2FNorth"
    PUB_USER_ENC = "phone"
    PUB_PASS_ENC = "a-long-random-one"
    PROBE_LINE = (
        f"rtsp://admin:{CAM_PASS_ENC}@192.0.2.1:554/video/live?channel=1&subtype=1: "
        "Connection refused"
    )
    RELAY_LINE = (
        f"rtmp://198.51.100.9:1935/phone/live?user={PUB_USER_ENC}&pass={PUB_PASS_ENC}: Broken pipe"
    )

    def _sh_mask(self, text: str) -> str:
        """Run the .sh's own `mask()` sed expressions, lifted out of the script."""
        body = re.search(r"^mask\(\) \{\n(.*?)^\}$", sh_text(), re.DOTALL | re.MULTILINE)
        assert body, "ops/push-camera.sh has no mask() function"
        exprs = re.findall(r'-e "(s\|.*?\|g)"', body.group(1))
        assert len(exprs) == 3, f"expected three sed expressions, got {exprs}"
        args: list[str] = []
        for expr in exprs:
            args += [
                "-e",
                expr.replace("${CAM_PASS_ENC}", self.CAM_PASS_ENC)
                .replace("${PUB_PASS_ENC}", self.PUB_PASS_ENC)
                .replace("${PUB_USER_ENC}", self.PUB_USER_ENC),
            ]
        return subprocess.run(
            ["sed", *args],
            input=text,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def _ps1_mask(self, text: str) -> str:
        """Apply the .ps1's own `.Replace()` pairs, lifted out of the script. PowerShell
        cannot run here; `.Replace()` is a literal substring replacement and `str.replace`
        is the same operation, so the pairs themselves are what gets exercised."""
        body = re.search(
            r"^function Mask\(\$text\) \{\n(.*?)^\}$", ps1_text(), re.DOTALL | re.MULTILINE
        )
        assert body, "ops/push-camera.ps1 has no Mask function"
        pairs = re.findall(r'\.Replace\("([^"]*)", "([^"]*)"\)', body.group(1))
        assert len(pairs) == 3, f"expected three .Replace() pairs, got {pairs}"
        out = text
        for needle, repl in pairs:
            out = out.replace(
                needle.replace("${camPassEnc}", self.CAM_PASS_ENC)
                .replace("${pubPassEnc}", self.PUB_PASS_ENC)
                .replace("${pubUserEnc}", self.PUB_USER_ENC),
                repl,
            )
        return out

    def test_the_two_masks_produce_the_same_string_from_the_same_ffprobe_line(self) -> None:
        """The parity assertion with teeth. Both implementations are run and their output
        compared, so a mask that merely exists in both files but hides different things
        fails here."""
        assert self._ps1_mask(self.PROBE_LINE) == self._sh_mask(self.PROBE_LINE)
        assert self._ps1_mask(self.RELAY_LINE) == self._sh_mask(self.RELAY_LINE)

    def test_the_camera_password_does_not_survive_either_mask(self) -> None:
        for masked in (self._sh_mask(self.PROBE_LINE), self._ps1_mask(self.PROBE_LINE)):
            assert self.CAM_PASS_ENC not in masked
            assert ":...@192.0.2.1:554" in masked
            # The rest of the line has to survive: the path and the reason are what the
            # operator is reading it for.
            assert "/video/live?channel=1&subtype=1" in masked
            assert "Connection refused" in masked

    def test_the_ingest_credentials_do_not_survive_either_mask(self) -> None:
        for masked in (self._sh_mask(self.RELAY_LINE), self._ps1_mask(self.RELAY_LINE)):
            assert self.PUB_PASS_ENC not in masked
            assert "user=..." in masked
            assert "pass=..." in masked

    def test_every_line_of_probe_output_goes_through_the_mask(self) -> None:
        """Both the failure branch and the success branch. The success branch matters too:
        ffprobe prints warnings to the same stream, and a mask applied only on failure is
        a mask that leaks on the runs that work."""
        sh = sh_text()
        assert 'printf \'%s\\n\' "$PROBE" | mask | while IFS= read -r l; do say "$l"; done' in sh
        assert 'printf \'%s\\n\' "$PROBE" | mask | while IFS= read -r l; do good "$l"; done' in sh
        ps1 = ps1_text()
        assert '($probe | Out-String).Trim().Split("`n") | ForEach-Object { Say (Mask $_) }' in ps1
        assert '($probe | Out-String).Trim().Split("`n") | ForEach-Object { Good (Mask $_) }' in ps1

    def test_the_url_printed_before_the_probe_is_masked_in_both(self) -> None:
        sh_shown = 'say "camera : rtsp://${CAMERA_USER}:...@${CAMERA_IP}:554${STREAM_PATH}"'
        assert sh_shown in sh_text()
        assert 'Say "camera : $(Mask $rtsp)"' in ps1_text()

    def test_the_powershell_mask_is_literal_and_not_a_regex(self) -> None:
        """`-replace` is a regex and the URL-encoder leaves `.` unescaped, so an encoded
        credential containing a dot would match any character and what got masked would
        depend on the rest of the line. `.Replace()` is a literal substring replacement."""
        body = re.search(
            r"^function Mask\(\$text\) \{\n(.*?)^\}$", ps1_text(), re.DOTALL | re.MULTILINE
        )
        assert body
        assert "-replace" not in body.group(1)
        assert body.group(1).count(".Replace(") == 3


class TestTheRelayOutputStaysUnmasked:
    """Deliberate, and the reasoning is the part worth protecting. ffmpeg's progress line
    ends in a carriage return rather than a newline, so any line-oriented filter holds the
    whole thing back until the process exits — and a moving `frame=` counter is the one
    signal that says the relay is working. Keeping it live is worth more than masking it,
    so the operator is warned instead. Somebody tidying the mask over the relay would undo
    the trade-off without knowing it was one."""

    @pytest.mark.parametrize("script", [SH, PS1], ids=["sh", "ps1"])
    def test_the_reasoning_is_recorded_next_to_the_decision(self, script: object) -> None:
        # Case-folded: the .sh writes "carriage return" and the .ps1 capitalises it for
        # emphasis. What has to survive is the reason, not its typography.
        text = script.read_text(encoding="utf-8").lower()  # type: ignore[attr-defined]
        assert "carriage return" in text
        assert "frame=" in text

    @pytest.mark.parametrize("script", [SH, PS1], ids=["sh", "ps1"])
    def test_the_operator_is_warned_instead(self, script: object) -> None:
        text = script.read_text(encoding="utf-8")  # type: ignore[attr-defined]
        assert "its message may quote the stream URL with the" in text
        assert "without deleting that line." in text

    def test_the_relay_invocation_is_not_piped_through_the_mask(self) -> None:
        """Asserted on the invocation itself. `mask` appears elsewhere in both files, so
        its absence from the file would prove nothing and its presence even less."""
        sh_relay = [
            line
            for line in sh_text().splitlines()
            if line.strip().startswith("ffmpeg -hide_banner")
        ]
        assert len(sh_relay) == 1, sh_relay
        assert "mask" not in sh_relay[0]
        ps1_relay = [line for line in ps1_text().splitlines() if "& ffmpeg -hide_banner" in line]
        assert len(ps1_relay) == 1, ps1_relay
        assert "Mask" not in ps1_relay[0]
