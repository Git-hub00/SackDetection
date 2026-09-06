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

**PowerShell could not be executed here when this file was written**, so nothing ran the
.ps1 and a rule that existed in one script and not the other was invisible. The .sh side of
every rule below was exercised end to end against a stubbed ffprobe (a 404-on-everything
camera, a 404-except-one camera, and a 401 camera, to confirm the sweep fires on 404 and on
nothing else). The .ps1 side was inspection only, so the assertions here name **exact
operators and exact values** rather than looking for a token somewhere in the file: an
earlier test in this repository asserted only that `-cmatch` appeared *somewhere*, and a
mutation that made the check case-insensitive failed nothing because a different `-cmatch`
kept it true. Those pins are still pins and are still worth their exactness.

**THAT IS NO LONGER TRUE, AND THE PARAGRAPH ABOVE IS IN THE PAST TENSE FOR THAT REASON.**
`pwsh` is installed on this host — `shutil.which("pwsh")` finds it — so from SAC-83
the .ps1 half of a rule is lifted out of the real file and RUN beside the .sh half, in the
section below marked *"Both halves of the two rules below are EXECUTED, not read"*. Those
tests SKIP where pwsh is absent rather than silently passing, and the skip is loud, because
a quietly-skipped test is exactly how an un-run twin goes review rounds unnoticed. What is
still NOT executed is the script end to end: section 1 calls `Get-NetAdapter`, which is
Windows-only. So a claim in this file is one of two things — a rule that is run, or an
expression pin over text that is not — and saying which is the point.

Do not restore the old sentence without running `pwsh --version` first. This repository has
already paid for it twice: `test_compose.py` records a header that claimed PowerShell could
not run while the script it described was executable ("the sentence was doing real damage"),
and `test_find_camera_twins.py` records three consecutive review rounds on the same claim,
with a regression test pinning the correction.

The masking pair predates pwsh being available here and goes further than string comparison
in any case. Both mask implementations are lifted OUT of the script text and exercised —
sed for the .sh, the extracted `.Replace()` pairs for the .ps1 — against the real
credential-bearing line ffprobe emits, and asserted to produce the same masked string. It
was the closest thing to executing the .ps1 that was available before pwsh was.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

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


PWSH = shutil.which("pwsh")

#: The PowerShell functions that wrap a native command whose non-zero exit is a SIGNAL
#: rather than a fault, and which therefore relax `$ErrorActionPreference` in their own
#: scope. Both are named here so that the "exactly this many relaxations" assertion below
#: is derived from the list rather than from a number somebody has to remember to bump.
PS1_NATIVE_EXIT_GUARDED = ("ProbePath", "RunRelay")


def ps1_function_body(name: str) -> str:
    """The body of a top-level `function <name>(...) { ... }` in the .ps1, by brace depth.

    Brace-matched rather than regex-terminated: the two guarded functions both contain
    `{` and `}` inside comments and strings, and a lazy `\\{(.*?)\\n\\}` stops at the first
    line that begins with a closing brace, which is not necessarily the function's own.
    """
    text = ps1_text()
    start = text.index(f"function {name}(")
    open_brace = text.index("{", start)
    depth = 0
    for i in range(open_brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace + 1 : i]
    raise AssertionError(f"ops/push-camera.ps1: function {name} has no closing brace")


def ps1_function_source(name: str) -> str:
    """The whole `function <name>(...) { ... }` text, signature included, ready to be
    dot-sourced into a pwsh session. Built from the same brace match as the body."""
    text = ps1_text()
    start = text.index(f"function {name}(")
    signature = text[start : text.index("{", start)]
    return signature + "{" + ps1_function_body(name) + "}"


def sh_helpers() -> str:
    """The .sh's own `say`/`head_`/`bad`/`good` definitions, lifted verbatim.

    Lifted rather than re-written because `bad()` decides both the marker and the STREAM
    the refusal goes to, and a stand-in that guessed either would make the parity
    comparison a comparison with the stand-in."""
    defs = re.findall(r"^(?:say|head_|bad|good)\(\)\s+\{.*$", sh_text(), re.MULTILINE)
    assert len(defs) == 4, f"expected four .sh helper definitions, got {defs}"
    return "\n".join(defs)


def ps1_helpers() -> str:
    """The .ps1's own `Say`/`Head`/`Bad`/`Good` definitions, lifted verbatim."""
    defs = re.findall(r"^function (?:Say|Head|Bad|Good)\(\$m\)\s*\{.*$", ps1_text(), re.MULTILINE)
    assert len(defs) == 4, f"expected four .ps1 helper definitions, got {defs}"
    return "\n".join(defs)


def ps1_literal(value: str) -> str:
    """A PowerShell single-quoted literal. No expansion, so nothing in `value` is code."""
    return "'" + value.replace("'", "''") + "'"


def run_pwsh(script: str) -> subprocess.CompletedProcess[str]:
    assert PWSH, "run_pwsh called without pwsh"
    return subprocess.run(
        [PWSH, "-NoLogo", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=180,
    )


def strip_markers(text: str) -> list[str]:
    """The message lines of a refusal, with each platform's own marker taken off.

    The .sh writes `  X  Empty camera password.` and the .ps1 `  Empty camera password.`
    in red — a divergence that predates this suite and is not what these tests are about.
    What has to match is the SENTENCE. PowerShell's error rendering is also stripped: an
    `exit 1` from inside a function is a plain exit, but a `Write-Host` in red arrives with
    ANSI escapes when the host thinks it has a terminal.
    """
    out: list[str] = []
    for raw in re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines():
        line = raw.strip()
        if line.startswith("X "):
            line = line[2:].strip()
        if line:
            out.append(line)
    return out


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
        whose failure is caught deliberately.

        SAC-83 gave the relay loop the same guard, so the file now holds TWO relaxations.
        The count assertion is kept — it is what stops a third appearing at script scope —
        but it is now derived from the guarded functions rather than hard-coded at one.
        """
        assert PS1_NATIVE_EXIT_GUARDED == ("ProbePath", "RunRelay")
        for name in PS1_NATIVE_EXIT_GUARDED:
            body = ps1_function_body(name)
            assert '$ErrorActionPreference = "Continue"' in body, (
                f"{name} does not relax the native-exit preference in its own scope"
            )
        assert ps1_text().count('$ErrorActionPreference = "Continue"') == len(
            PS1_NATIVE_EXIT_GUARDED
        ), (
            "every relaxed preference must stay inside one of "
            f"{PS1_NATIVE_EXIT_GUARDED}; script scope would relax the ICS restart too"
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
        """Apply the .ps1's own `.Replace()` pairs, lifted out of the script.

        Run in Python rather than under `pwsh`, which predates pwsh being available here
        and is still sound: `.Replace()` is a literal substring replacement and
        `str.replace` is the same operation, so the PAIRS are what gets exercised either
        way. What must not be read into this is that PowerShell cannot run — it can, and
        the sections below execute it."""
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


# ---------------------------------------------------------------------------------------
# SAC-83. Both halves of the two rules below are EXECUTED, not read.
# ---------------------------------------------------------------------------------------
# `pwsh` is installed on this host — `shutil.which("pwsh")` finds it — so the .ps1
# half of a rule can be lifted out and run beside the .sh half, which is the standard the
# masking pair above already sets and the standard SAC-83 asks the rest of the suite to
# meet. Every test that needs it skips, rather than silently passing, where pwsh is absent.
#
# What is NOT executed, and this matters: `ops/push-camera.ps1` cannot be run end to end
# here. Section 1 calls `Get-NetAdapter`, which is Windows-only, and under the file's own
# `$ErrorActionPreference = "Stop"` that throws before anything below it runs. So the rules
# are lifted out of the real file — by brace match and by regex over its own text, never
# retyped — and run in isolation. The lift is asserted (a rule that moved or was renamed
# fails the extraction), but a lifted rule is still one step short of the whole script.


class TestThisFileNoLongerClaimsPowerShellCannotRun:
    """It could not, when the header above the first section was written. It can now.

    `test_find_camera_twins.py` needed three review rounds to get this same sentence out of
    a header, and `test_compose.py` records the damage the version of it there did: a
    security verdict checked by searching for the string the script prints, because the
    header said running the script was not an option. This file's own header carried the
    claim through the commit that taught it to execute the .ps1, and a reader who stops at
    the header stops there. So the correction is pinned rather than trusted.
    """

    #: The claim, in the wordings this repository has actually seen it written in.
    BANNED = (
        "PowerShell CANNOT BE EXECUTED",
        "PowerShell cannot be executed",
        "PowerShell cannot run here",
        "PowerShell could not run here",
    )

    def test_no_wording_of_the_claim_survives_in_this_file(self) -> None:
        text = Path(__file__).read_text(encoding="utf-8")
        # The past-tense record of the retracted claim is what this file is supposed to
        # keep, so only lines that ASSERT it in the present count.
        for wording in self.BANNED:
            hits = [
                line
                for line in text.splitlines()
                if wording in line and "BANNED" not in line and not line.strip().startswith('"')
            ]
            assert not hits, (
                f"{wording!r} is back in this file, which executes the .ps1 under pwsh "
                f"{PWSH!r}: {hits}"
            )

    def test_the_header_says_in_the_past_tense_what_it_used_to_say(self) -> None:
        """A deletion loses the reason the pins below the header are as exact as they are.
        The claim is retired — quoted, dated, marked superseded — not removed."""
        doc = __doc__ or ""
        assert "PowerShell could not be executed here when this file was written" in doc
        assert "THAT IS NO LONGER TRUE" in doc
        assert "`pwsh` is installed on this host" in doc

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed: nothing to run")
    def test_the_header_claims_only_that_pwsh_runs_and_it_does(self) -> None:
        """The header's claim is that pwsh EXECUTES here, so that is what is checked.

        An earlier version of this test pinned the installed version to `7.4.6`, and the
        header asserted that same version as the installed one. Both were measured, both
        were true of this box, and both were FALSE on the CI runner, which carries 7.6.5 —
        the suite went red on a machine where every twin rule the file exists to check was
        working perfectly. A version is a property of a host, not of this repository, and
        pinning one turns "these tests run the .ps1" into "these tests run the .ps1 on one
        particular machine". The version still appears where it belongs: labelling the
        `$PSNativeCommandUseErrorActionPreference` measurement below, which IS a reading
        taken on one host and is written as one.
        """
        r = run_pwsh("$PSVersionTable.PSVersion.Major.ToString()")
        assert r.returncode == 0, r.stdout + r.stderr
        assert r.stdout.strip().isdigit(), f"pwsh gave no version: {r.stdout!r}"

    def test_no_specific_pwsh_version_is_claimed_as_installed(self) -> None:
        """The guard for the defect above: prose may report a version it MEASURED, but must
        not assert one as installed, because that is false on any host with a different one."""
        text = Path(__file__).read_text(encoding="utf-8")
        bad = re.findall(r"`?pwsh`? \d+\.\d+\.\d+ is installed", text)
        assert bad == [], (
            f"this file asserts a specific pwsh version as installed: {bad}. "
            "Say that pwsh is installed; name a version only to label a measurement."
        )


def sh_credential_rule() -> str:
    """The .sh's three empty-credential refusals, lifted verbatim from the script."""
    lines = re.findall(
        r'^\[ -n "\$(?:CAM_PASS|PUB_USER|PUB_PASS)" \] \|\| \{ bad "[^"]*"; exit 1; \}$',
        sh_text(),
        re.MULTILINE,
    )
    assert len(lines) == 3, f"expected three refusals in ops/push-camera.sh, got {lines}"
    return "\n".join(lines)


def ps1_credential_calls() -> list[str]:
    """The .ps1's three `RequireCredential` call lines, in the order the script makes them.

    Lifted rather than retyped: retyping them would test the order this file remembers
    instead of the order the script uses, which is the exact shape of vacuous check this
    suite exists to avoid."""
    calls = re.findall(r'^RequireCredential \$\w+ "[^"]*"$', ps1_text(), re.MULTILINE)
    assert len(calls) == 3, f"expected three RequireCredential calls, got {calls}"
    return calls


def run_sh_snippet(
    body: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    script = "set -euo pipefail\n" + sh_helpers() + "\n" + body
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=180,
        env={**os.environ, **(env or {})},
    )


@pytest.mark.skipif(not PWSH, reason="pwsh not installed: the .ps1 rules cannot be executed here")
class TestEmptyCredentialsAreRefusedOnBothPlatforms:
    """SAC-83's first finding, and the one that had a Windows operator in front of it.

    `ops/push-camera.sh` has always refused an empty camera password, ingest user or
    ingest password. `ops/push-camera.ps1` did not: it went on to build
    `rtsp://admin:@10.0.0.5:554/...`, the camera answered **401**, and a 401 is the
    script's own documented signal for *the password is wrong* — so the operator is sent
    to reset a password that was never typed. The two files are documented as behavioural
    twins and the owner is on Windows.

    Both halves are RUN here against the same inputs and their verdicts compared. A test
    asserting that the word `Empty` appears in both files would pass on a file that only
    mentioned it in a comment.
    """

    #: (camera password, ingest user, ingest password, the sentence expected, or None for
    #: "both must accept"). The accepted rows are as load-bearing as the refused ones: a
    #: guard that refused everything would satisfy the refusals alone.
    CASES = [
        ("", "phone", "pub-pass", "Empty camera password."),
        ("cam-pass", "", "pub-pass", "Empty ingest user."),
        ("cam-pass", "phone", "", "Empty ingest password."),
        ("", "", "", "Empty camera password."),
        ("cam-pass", "phone", "pub-pass", None),
        # A single space. `[ -n " " ]` is TRUE in the shell, so the .ps1 must use
        # IsNullOrEmpty and not IsNullOrWhiteSpace or it diverges the other way.
        (" ", "phone", "pub-pass", None),
        ("cam-pass", " ", "pub-pass", None),
        ("cam-pass", "phone", " ", None),
    ]

    def _sh_verdict(self, cam: str, user: str, pub: str) -> tuple[int, list[str]]:
        r = run_sh_snippet(
            sh_credential_rule() + "\nprintf 'ACCEPTED\\n'\n",
            env={"CAM_PASS": cam, "PUB_USER": user, "PUB_PASS": pub},
        )
        return r.returncode, strip_markers(r.stdout + r.stderr)

    def _ps1_verdict(self, cam: str, user: str, pub: str) -> tuple[int, list[str]]:
        script = "\n".join(
            [
                '$ErrorActionPreference = "Stop"',
                ps1_helpers(),
                ps1_function_source("RequireCredential"),
                f"$camPass = {ps1_literal(cam)}",
                f"$pubUser = {ps1_literal(user)}",
                f"$pubPass = {ps1_literal(pub)}",
                *ps1_credential_calls(),
                'Write-Host "ACCEPTED"',
            ]
        )
        r = run_pwsh(script)
        return r.returncode, strip_markers(r.stdout + r.stderr)

    @pytest.mark.parametrize(
        ("cam", "user", "pub", "sentence"), CASES, ids=[f"case{i}" for i in range(len(CASES))]
    )
    def test_both_halves_reach_the_same_verdict(
        self, cam: str, user: str, pub: str, sentence: str | None
    ) -> None:
        """The parity assertion with teeth: exit codes and message lines from both, run."""
        sh_rc, sh_out = self._sh_verdict(cam, user, pub)
        ps_rc, ps_out = self._ps1_verdict(cam, user, pub)
        assert (sh_rc, sh_out) == (ps_rc, ps_out), (
            f"the twins disagree on ({cam!r}, {user!r}, {pub!r}): "
            f"sh exited {sh_rc} saying {sh_out}, ps1 exited {ps_rc} saying {ps_out}"
        )
        if sentence is None:
            assert (sh_rc, sh_out) == (0, ["ACCEPTED"])
        else:
            assert sh_rc == 1
            assert sh_out == [sentence]

    def test_the_powershell_half_refuses_at_all(self) -> None:
        """The defect itself, stated without reference to the .sh: before SAC-83 an empty
        camera password ran the whole script and reached ffprobe."""
        rc, out = self._ps1_verdict("", "phone", "pub-pass")
        assert rc == 1, out
        assert out == ["Empty camera password."]


@pytest.mark.skipif(not PWSH, reason="pwsh not installed: the .ps1 block cannot be executed here")
class TestTheWholeCredentialBlockIsWiredUp:
    """The rule above is run in isolation; this runs the .ps1's whole credential section —
    prompts, refusals and URL-encoding — so that a `RequireCredential` that is correct but
    never called, or called after the URL is built, fails.

    One substitution is made and it is not cosmetic. `Plain()` converts a SecureString to a
    String through `Marshal::PtrToStringAuto`, and `Auto` marshals as **ANSI on Unix** and
    Unicode on Windows. Measured on this host: `Plain` applied to a SecureString holding
    `s3cret` returns `s` — it stops at the first NUL byte of the UTF-16 buffer. That is a
    property of running a Windows-only script on Linux, not a defect in the script, so the
    harness supplies its own `Plain` and the real one is left to Windows. Everything else
    in the block — the prompt order, the refusals, their order, and the encoding — is the
    file's own text.
    """

    def _run(self, cam: str, user: str, pub: str) -> subprocess.CompletedProcess[str]:
        text = ps1_text()
        start = text.index('Head "Credentials"')
        end_marker = "$pubPassEnc = [System.Uri]::EscapeDataString($pubPass)"
        block = text[start : text.index(end_marker) + len(end_marker)]

        plain = ps1_function_source("Plain")
        assert block.count(plain) == 1, "the credential block no longer defines Plain()"
        block = block.replace(plain, "# Plain() is supplied by the harness -- see docstring")

        script = "\n".join(
            [
                '$ErrorActionPreference = "Stop"',
                ps1_helpers(),
                "function Plain($secure) { return [string]$secure }",
                f"$script:answers = @({ps1_literal(cam)}, {ps1_literal(user)}, {ps1_literal(pub)})",
                "$script:idx = 0",
                "function Read-Host {",
                "  param([Parameter(Position=0)][string]$Prompt, [switch]$AsSecureString)",
                "  $v = [string]$script:answers[$script:idx]",
                "  $script:idx++",
                "  return $v",
                "}",
                '$CameraUser = "admin"',
                block,
                'Write-Host "ENCODED cam=[$camPassEnc] user=[$pubUserEnc] pass=[$pubPassEnc]"',
            ]
        )
        return run_pwsh(script)

    @pytest.mark.parametrize(
        ("cam", "user", "pub", "sentence"),
        [
            ("", "phone", "pub-pass", "Empty camera password."),
            ("cam-pass", "", "pub-pass", "Empty ingest user."),
            ("cam-pass", "phone", "", "Empty ingest password."),
        ],
    )
    def test_an_empty_answer_stops_the_block_before_any_url_is_built(
        self, cam: str, user: str, pub: str, sentence: str
    ) -> None:
        r = self._run(cam, user, pub)
        out = r.stdout + r.stderr
        assert r.returncode == 1, out
        assert sentence in strip_markers(out), out
        assert "ENCODED" not in out, "the block carried on and built a URL anyway:\n" + out

    def test_a_full_set_of_answers_is_encoded_the_way_the_url_needs(self) -> None:
        """The accept path, and the reason the encoder is there. `Mill/North` must come out
        `Mill%2FNorth`: a raw `/` ends the URL's authority and the address stops parsing,
        which fails in a way that looks exactly like a wrong password."""
        r = self._run("Mill/North", "phone", "p@ss")
        out = r.stdout + r.stderr
        assert r.returncode == 0, out
        assert "ENCODED cam=[Mill%2FNorth] user=[phone] pass=[p%40ss]" in out, out

    def test_a_password_that_is_one_space_is_accepted_and_encoded(self) -> None:
        """The IsNullOrWhiteSpace trap, run: the shell accepts `" "`, so this must too."""
        r = self._run(" ", "phone", "pub-pass")
        out = r.stdout + r.stderr
        assert r.returncode == 0, out
        assert "ENCODED cam=[%20] user=[phone] pass=[pub-pass]" in out, out


def sh_relay_loop() -> str:
    """The .sh's relay loop, lifted verbatim. It is the last block in the file."""
    text = sh_text()
    loop = text[text.index("attempt=0\nwhile true; do") :].rstrip("\n")
    assert loop.endswith("done"), "ops/push-camera.sh: the relay loop is no longer last"
    return loop


def ps1_relay_loop() -> str:
    """The .ps1's relay loop, lifted verbatim. It is the last block in the file."""
    text = ps1_text()
    loop = text[text.index("$attempt = 0\nwhile ($true) {") :].rstrip("\n")
    assert loop.endswith("}"), "ops/push-camera.ps1: the relay loop is no longer last"
    return loop


#: The line the stub below writes to STDOUT, as distinct from the one it writes to stderr.
#:
#: It is here because a stub that wrote only to stderr hid a real defect for a whole review
#: round. `RunRelay` ended `& ffmpeg ...` with the call left on the function's OUTPUT
#: stream, so `return $LASTEXITCODE` returned ffmpeg's stdout with it: measured, `$rc` came
#: back `System.Object[]` of Count 2 and `"relay stopped (exit $rc)"` rendered as
#: `relay stopped (exit <the stdout line> 1)`. ffmpeg writes its diagnostics to stderr and
#: `-f flv <url>` writes nothing to stdout, so a stderr-only stub can never see it. This
#: line is what makes the two assertions below load-bearing.
FFMPEG_STDOUT_LINE = "stub ffmpeg: frame= 42 fps=25 q=-1.0 size= 128kB"


@pytest.fixture(scope="module")
def failing_ffmpeg() -> object:
    """A directory holding an `ffmpeg` that exits 1, to put at the front of PATH.

    A relay that stops IS the case the retry exists for, and it is the only case in which
    the exit-code handling below is reached at all, so the stub fails. It also writes one
    line to STDOUT and one to stderr, because the two streams are handled differently by
    each twin and only the stdout one can catch the defect described at
    `FFMPEG_STDOUT_LINE`. Real ffmpeg's `-stats` counter is a stderr writer; the stdout
    line stands in for the case `-f <muxer> -` or a chatty build produces."""
    with tempfile.TemporaryDirectory() as tmp:
        stub = os.path.join(tmp, "ffmpeg")
        with open(stub, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                f'echo "{FFMPEG_STDOUT_LINE}"\n'
                'echo "stub ffmpeg: relay dropped" >&2\n'
                "exit 1\n"
            )
        os.chmod(stub, 0o755)
        yield tmp


class TestTheRelayRetriesRatherThanThrowing:
    """SAC-83's second finding. `8c36ebe` fixed this inside `ProbePath` and stopped there.

    ffmpeg's non-zero exit is the SIGNAL the relay loop is built around — it is what the
    *"relay stopped (exit N) — retrying in 5s"* path is for. PowerShell 7.3 and later can
    turn a native command's non-zero exit into a **terminating** error while
    `$ErrorActionPreference` is `"Stop"`, and `ops/push-camera.ps1` sets `"Stop"` at the
    top. With that in force the loop throws on the first dropped connection instead of
    retrying, which turns the auto-restart feature into a crash.

    Measured on this host (pwsh 7.4.6): `$PSNativeCommandUseErrorActionPreference` defaults
    to **False**, so an unguarded loop is not dead on arrival — the ticket's "may throw" is
    the honest tense. But the preference is settable by a profile or a runner, and the test
    below sets it and shows the difference: guarded, the loop reaches attempt 2; unguarded,
    it dies at attempt 1. Both scripts' loops are RUN, against a stubbed failing ffmpeg.

    `sleep` / `Start-Sleep` is replaced in each harness so the loop stops after two
    attempts instead of running forever at five seconds a turn. That substitution is the
    harness's, not the script's, and it is the only one.
    """

    def test_the_shell_loop_retries_when_ffmpeg_fails(self, failing_ffmpeg: str) -> None:
        """The .sh half, and the reason it is here: it is the reference behaviour the
        PowerShell half is supposed to be a twin of. `set -e` is on, so `set +e` around the
        relay is the shell's equivalent of the scoped preference."""
        harness = "\n".join(
            [
                "RETRIES=0",
                "sleep() {",
                "  RETRIES=$((RETRIES + 1))",
                '  if [ "$RETRIES" -lt 2 ]; then return 0; fi',
                "  printf 'HARNESS: retried %s\\n' \"$RETRIES\"",
                "  exit 0",
                "}",
                'RTSP="rtsp://admin:...@192.0.2.1:554/live"',
                'RTMP="rtmp://198.51.100.9:1935/phone/live"',
                "VCODEC=(-c:v copy)",
                sh_relay_loop(),
            ]
        )
        r = run_sh_snippet(harness, env={"PATH": failing_ffmpeg + os.pathsep + os.environ["PATH"]})
        out = r.stdout + r.stderr
        assert r.returncode == 0, out
        assert "relay attempt 1" in out and "relay attempt 2" in out, out
        assert "relay stopped (exit 1) -- retrying in 5s" in out, out
        # The reference behaviour for the stream question: the shell runs ffmpeg in the
        # loop, so its stdout goes straight to the terminal and `rc=$?` is the status
        # alone. The PowerShell twin has to reach the same two facts a different way.
        assert FFMPEG_STDOUT_LINE in out, out

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed: the .ps1 loop cannot be executed")
    def test_the_powershell_loop_retries_with_the_native_exit_preference_on(
        self, failing_ffmpeg: str
    ) -> None:
        """The guarded loop, run under the preference that would otherwise throw past the
        retry. Reaching `relay attempt 2` is the whole assertion: it can only happen if the
        non-zero exit was READ rather than thrown."""
        assert PWSH
        script = "\n".join(
            [
                '$ErrorActionPreference = "Stop"',
                "$PSNativeCommandUseErrorActionPreference = $true",
                ps1_helpers(),
                ps1_function_source("RunRelay"),
                "$script:retries = 0",
                "function Start-Sleep {",
                "  param([int]$Seconds)",
                "  $script:retries++",
                "  if ($script:retries -lt 2) { return }",
                '  Write-Host "HARNESS: retried $script:retries"',
                "  exit 0",
                "}",
                '$rtsp = "rtsp://admin:...@192.0.2.1:554/live"',
                '$rtmp = "rtmp://198.51.100.9:1935/phone/live"',
                '$vcodec = @("-c:v","copy")',
                ps1_relay_loop(),
            ]
        )
        r = subprocess.run(
            [PWSH, "-NoLogo", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "PATH": failing_ffmpeg + os.pathsep + os.environ["PATH"]},
        )
        out = r.stdout + r.stderr
        assert r.returncode == 0, (
            "the relay loop died on the first failing ffmpeg instead of retrying:\n" + out
        )
        assert "relay attempt 1" in out and "relay attempt 2" in out, out
        assert "relay stopped (exit 1)" in out, out
        assert FFMPEG_STDOUT_LINE in out, (
            "ffmpeg's stdout never reached the terminal, so RunRelay captured it into "
            "$rc instead of writing it to the host:\n" + out
        )

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed: RunRelay cannot be executed")
    def test_the_relay_returns_the_exit_code_and_not_ffmpegs_output_with_it(
        self, failing_ffmpeg: str
    ) -> None:
        """The defect the loop test above can only see sideways, measured head on.

        `return $LASTEXITCODE` returns the function's whole output stream, not just the
        expression after `return`. A bare `& ffmpeg ...` leaves everything ffmpeg writes to
        stdout on that stream, so `$rc` comes back an `Object[]` and every use of it -- the
        operator's `relay stopped (exit $rc)` line first -- is wrong. `| Out-Host` is what
        keeps the return value one `Int32`, and this asserts the type and the count rather
        than a rendered string, because a rendering can be coincidentally right.

        `ProbePath` needs the opposite treatment and gets it: it CAPTURES into
        `$script:probe` because the sweep reads that text back. The two are the same only
        in how they scope `$ErrorActionPreference`.
        """
        assert PWSH
        script = "\n".join(
            [
                '$ErrorActionPreference = "Continue"',
                ps1_helpers(),
                ps1_function_source("RunRelay"),
                '$rtsp = "rtsp://admin:...@192.0.2.1:554/live"',
                '$rtmp = "rtmp://198.51.100.9:1935/phone/live"',
                '$vcodec = @("-c:v","copy")',
                "$rc = RunRelay $rtsp $vcodec $rtmp",
                'Write-Host "TYPE: $($rc.GetType().FullName) COUNT: $(@($rc).Count)"',
                'Write-Host "RENDERED: [relay stopped (exit $rc)]"',
            ]
        )
        r = subprocess.run(
            [PWSH, "-NoLogo", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "PATH": failing_ffmpeg + os.pathsep + os.environ["PATH"]},
        )
        out = r.stdout + r.stderr
        assert "TYPE: System.Int32 COUNT: 1" in out, (
            "RunRelay returned ffmpeg's output along with the exit code:\n" + out
        )
        assert "RENDERED: [relay stopped (exit 1)]" in out, out
        assert FFMPEG_STDOUT_LINE in out, (
            "ffmpeg's stdout was swallowed instead of being written to the host:\n" + out
        )

    def test_the_guard_is_inside_the_relay_call_and_not_merely_in_the_file(self) -> None:
        """AC2 asks for this explicitly, and the reason is the shape of the probe fix: a
        relaxation at script scope would also cover the `Restart-Service SharedAccess` in
        section 2, whose failure is caught and reported on purpose.

        The loop itself must therefore hold no bare `& ffmpeg` — it has to go through the
        guarded function, or the guard is somewhere the relay does not run."""
        loop = ps1_relay_loop()
        assert "& ffmpeg" not in loop, (
            "the relay loop invokes ffmpeg directly, so the scoped guard cannot cover it"
        )
        assert "$rc = RunRelay $rtsp $vcodec $rtmp" in loop
        assert '$ErrorActionPreference = "Continue"' in ps1_function_body("RunRelay")
        body = ps1_function_body("RunRelay")
        assert "& ffmpeg -hide_banner" in body
        # The pipe reads like tidying and is not: see the test above and the note in the
        # .ps1. Pinned here as well as executed, because the executed test skips where
        # pwsh is absent and this one does not.
        ffmpeg_call = next(line for line in body.splitlines() if "& ffmpeg -hide_banner" in line)
        assert ffmpeg_call.rstrip().endswith("| Out-Host"), (
            "RunRelay's ffmpeg call no longer ends in | Out-Host, so its stdout is back on "
            f"the function's output stream and is returned with the exit code: {ffmpeg_call!r}"
        )

    def test_the_shell_twin_still_scopes_its_own_equivalent_to_the_relay(self) -> None:
        """The .sh's `set +e` / `set -e` pair is the same idea in the other language: it is
        around the relay call and nowhere wider. `set -euo pipefail` at the top is what
        makes it necessary, and a `set +e` left on would disarm the rest of the script."""
        loop = sh_relay_loop()
        assert "set +e\n" in loop and "set -e\n" in loop
        assert (
            loop.index("set +e\n") < loop.index("ffmpeg -hide_banner") < loop.index("    set -e\n")
        )
        assert sh_text().count("set +e") == 2, "set +e appears somewhere new"
