"""ops/find-camera.sh and ops/find-camera.ps1 are twins, and both of them are now run here.

Three things are checked, and they are different in kind:

1.  The .sh is EXECUTED, through the SACK_FAKE_ARP_TABLE hook, against captured real output
    of `ip neigh` (Linux), `arp -an` (macOS) and `arp -a` (Windows). Its list mode, its
    select mode and both of its not-found paths are driven and their text asserted. This is
    the real script, not a copy of it.

2.  The .ps1 is EXECUTED too, as of 23 Aug, under PowerShell 7.4.6 (`TestThePs1Executed`,
    `TestNormMacExecutedAgainstTheShellTwin`). Every test that runs it is skipped rather
    than silently passed if `pwsh` is absent, so on a host without PowerShell this file
    falls back to (3) and says so in the skip reason.

    For three review rounds it could NOT be run, and the cost of that is worth recording:
    the reviewer's G1 -- a camera that has moved reported as two devices -- was fixed on
    the .sh and left standing on the .ps1, because the check covering the .ps1 half read
    its source and found the lines present. Running the file found the defect in one
    command.

3.  Structural comparisons between the two files, for things neither fixture can reach --
    the option lists, the advice paths, the absence of a site-specific default. These say
    "both files contain this", which is weaker than running them, and each one says so.
    Anything asserted about a script by reading its source says only "this line exists",
    which is exactly the check-a-description-of-the-thing shape this repository keeps
    finding defects in. Where a behaviour can be executed, it is executed.

The specific defect this file exists to prevent from returning:

    MAC="<a real device's hardware address>"   # one site's camera, for everybody

A default MAC makes the tool report "not found" for every camera in the world except one,
and it committed a real device's hardware address. Both scripts now default to empty, which
means "list everything" -- and the list is what somebody with three cameras and no labels
read off needs anyway.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SH = REPO / "ops/find-camera.sh"
PS1 = REPO / "ops/find-camera.ps1"
#: The site-specific-default rules below apply to every operator script, not just the pair
#: this file is named after. Scoping them to two files is how one of them kept its default.
ALL_FOUR_SCRIPTS = [SH, PS1, REPO / "ops/push-camera.sh", REPO / "ops/push-camera.ps1"]


def sh_text() -> str:
    return SH.read_text()


def ps1_text() -> str:
    return PS1.read_text()


# --------------------------------------------------------------------------------------
# Captured real ARP output. Not invented: these are the three formats the three platforms
# actually print, including macOS's abbreviated octets and its `(incomplete)` rows, and
# Windows's `Interface:` header line and its broadcast/multicast entries.
# --------------------------------------------------------------------------------------
LINUX_IP_NEIGH = """\
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
192.168.1.1 dev eth0 lladdr 3c:84:6a:11:22:33 REACHABLE
192.168.1.55 dev eth0  FAILED
192.168.1.77 dev eth0 lladdr bc:ad:28:99:88:77 STALE"""

MACOS_ARP_AN = """\
? (192.168.1.108) at 0a:1b:2c:3d:4e:5f on en5 ifscope [ethernet]
? (192.168.1.1) at 3c:84:6a:11:22:33 on en0 ifscope [ethernet]
? (192.168.1.9) at (incomplete) on en5 ifscope [ethernet]
? (192.168.1.44) at 0:15:5d:1:2:3 on en0 ifscope [ethernet]
? (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]"""

WINDOWS_ARP_A = """\
Interface: 192.168.1.10 --- 0xf
  Internet Address      Physical Address      Type
  192.168.1.1           3c-84-6a-11-22-33     dynamic
  192.168.1.108         0a-1b-2c-3d-4e-5f     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static"""

#: `ip neigh` on a machine with a non-Ethernet interface. The IPoIB link address is twenty
#: octets, and a six-octet regex takes the first six of them -- `80:00:00:48:fe:80` -- which
#: is not a hardware address that exists anywhere. Also carries a three-octet fragment,
#: because too few octets has to be rejected as well as too many.
LINUX_IP_NEIGH_ODD_LINK_LAYERS = """\
192.168.1.20 dev ib0 lladdr 80:00:00:48:fe:80:00:00:00:00:00:00:00:02:c9:03:00:00:10:39 REACHABLE
192.168.1.30 dev eth0 lladdr aa:bb:cc REACHABLE
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE"""

#: A device whose address ends .255. On a /23 or a /16 that is an ordinary host address, not
#: a broadcast, so filtering by address rather than by MAC would hide it.
#:
#: PROVENANCE, because the first version of this comment got it wrong: no camera was ever
#: observed on such an address. An address filter was written into an unmerged branch and
#: removed two steps later, and the comment here described that transient mistake as a
#: field observation. It was not one. What is real is the reasoning -- .255 is only a
#: broadcast on a /24 -- and the test below exists to stop the filter being written again.
LINUX_IP_NEIGH_HOST_ON_255 = """\
192.168.1.255 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE"""

#: Windows's broadcast row, on its own, so that the MAC filter is what has to catch it.
WINDOWS_ARP_A_BROADCAST_ONLY = """\
Interface: 192.168.1.10 --- 0xf
  Internet Address      Physical Address      Type
  192.168.1.108         0a-1b-2c-3d-4e-5f     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static"""

#: The address that appears in every table above, so a test can select it in every format.
CAMERA_IP = "192.168.1.108"
CAMERA_MAC = "0a:1b:2c:3d:4e:5f"
#: macOS prints this one with leading zeros dropped. Only in MACOS_ARP_AN.
ABBREVIATED_IP = "192.168.1.44"
ABBREVIATED_AS_MACOS_PRINTS_IT = "0:15:5d:1:2:3"
ABBREVIATED_IN_FULL = "00:15:5D:01:02:03"


#: A single address, so the derivation below has exactly one answer and existing tests that
#: omit --subnet keep sweeping 192.168.1 as they always did. Passed by DEFAULT rather than
#: per-test because the alternative — every one of those tests refusing with "this machine is
#: on 3 ranges" — would have been read as the tests being broken rather than as the default
#: being gone.
HOST_IP = "192.168.1.42"


def run_sh(
    table: str, *args: str, host_ip: str | None = HOST_IP
) -> subprocess.CompletedProcess[str]:
    """Run the real ops/find-camera.sh against a fixed ARP table.

    `host_ip=None` unsets the hook, which is how the real derivation path is reached."""
    env = dict(os.environ, SACK_FAKE_ARP_TABLE=table)
    if host_ip is None:
        env.pop("SACK_FAKE_HOST_IP", None)
    else:
        env["SACK_FAKE_HOST_IP"] = host_ip
    return subprocess.run(
        ["bash", str(SH), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def both(r: subprocess.CompletedProcess[str]) -> str:
    """stdout and stderr together, which is what a person in a terminal reads.

    The script sends its failures to stderr on purpose -- `find-camera.sh > list.txt`
    should still show you why it failed -- so a test that only reads stdout would report
    a script that says nothing when it in fact says the right thing in the right stream.
    Tests that care WHICH stream a line went to assert on r.stderr directly."""
    return r.stdout + r.stderr


# ======================================================================================
# 1. THE DEFECT THIS FILE IS NAMED AFTER
# ======================================================================================
class TestNeitherScriptShipsSomebodyElsesCamera:
    """A default MAC is a real device's hardware address committed to a public repository,
    and it makes the tool answer "not found" for everyone who is not that device."""

    def test_the_sh_defaults_to_no_mac(self) -> None:
        assert re.search(r'^MAC=""$', sh_text(), re.MULTILINE), (
            "ops/find-camera.sh must default MAC to empty. A hard-coded default is one "
            "site's camera in everybody's tool."
        )

    def test_the_ps1_defaults_to_no_mac(self) -> None:
        assert re.search(r'^\s*\[string\]\$Mac = ""\s*,\s*$', ps1_text(), re.MULTILINE)

    @pytest.mark.parametrize("path", ALL_FOUR_SCRIPTS, ids=lambda p: p.name)
    def test_no_mac_shaped_literal_is_assigned_as_a_default_anywhere(self, path: Path) -> None:
        """The narrow assertions above pass if the default moves to a different line. This
        one looks for the SHAPE -- six hex octets in a string literal -- outside comments.

        BOTH QUOTE STYLES, and all four scripts. A reviewer defeated the first version of
        this test twice over: it matched double-quoted literals only, so re-adding the same
        real MAC in SINGLE quotes reinstated the exact defect with the suite still green;
        and it was parametrized over the find-camera pair only, so the same literal in
        either push-camera twin was out of scope."""
        offenders = []
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("<#"):
                continue
            # THE RULE IS ABOUT ASSIGNMENT, and three spellings of it.
            #
            # Three spellings because a reviewer got the defect back past a rule that knew
            # one: colon/dash separated is what a table prints, TWELVE RUN-TOGETHER hex
            # digits is what a label prints and what this project's own documentation tells
            # people to type, and a dot-separated form is what some vendor tools emit. The
            # first version required five separators, so `$Mac = "f820976a168f"` reinstated
            # the exact defect with the suite green.
            #
            # Assignment because widening the spellings without narrowing the context
            # flagged `if ($nm -eq 'ffffffffffff')` — the broadcast comparison, which is a
            # constant this code must contain. A default is something ASSIGNED; a
            # comparison against a well-known address is not. `=` immediately before the
            # literal is what separates them, and `-eq` / `==` / `in` are not that.
            # THE SEPARATORS ARE THE ONES `NormMac` ACCEPTS, not a guessed subset. A
            # reviewer got a default back past the previous version with
            # `"d8 31 34 aa bb cc"` -- space-separated -- and `NormMac` accepts that,
            # along with dots. A rule narrower than the code it guards is a rule with a
            # hole the exact width of the difference. Verified against pwsh:
            #   0a:1b:2c:3d:4e:5f  0a 1b 2c 3d 4e 5f  0a.1b.2c.3d.4e.5f  0a1b2c3d4e5f
            # all normalise to 0a1b2c3d4e5f.
            mac_body = r"[0-9a-fA-F]{1,2}(?:[\s.:-][0-9a-fA-F]{1,2}){5}|[0-9a-fA-F]{12}"
            for m in re.finditer(rf"""(?<![=!<>-])=\s*['"]({mac_body})['"]""", line):
                offenders.append(f"{path.name}:{lineno}: {m.group(1)}")
        assert not offenders, (
            "A MAC-address literal appears in executable code:\n  "
            + "\n  ".join(offenders)
            + "\nExample MACs belong in comments and help text. A MAC in code is a default."
        )

    @pytest.mark.parametrize("path", ALL_FOUR_SCRIPTS, ids=lambda p: p.name)
    def test_no_routable_ip_is_assigned_as_a_default(self, path: Path) -> None:
        """Same reasoning for addresses, and it has more teeth than the MAC rule: a MAC
        default only fails to find something, while a host default actively sends video
        somewhere. `push-camera.ps1` shipped with this installation's public address as the
        default `-VmHost`, so a Windows operator at any other site who omitted the flag
        relayed their camera to somebody else's server. Both quote styles, all four
        scripts."""
        private_or_loopback = ("192.168.", "10.", "172.16.", "127.", "0.")
        documentation_ranges = ("192.0.2.", "198.51.100.", "203.0.113.")
        offenders = []
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("<#"):
                continue
            for m in re.finditer(r"""['"](\d{1,3}(?:\.\d{1,3}){2,3})['"]""", line):
                addr = m.group(1)
                if addr.startswith(private_or_loopback + documentation_ranges):
                    continue
                offenders.append(f"{path.name}:{lineno}: {addr}")
        assert not offenders, (
            "A routable IP literal appears in executable code:\n  "
            + "\n  ".join(offenders)
            + "\nUse a documentation range (192.0.2.x, 198.51.100.x, 203.0.113.x) in examples, "
            "and prompt for the real value."
        )


# ======================================================================================
# 2. THE .sh, RUN
# ======================================================================================
class TestListModeRunsAndListsWhatItFound:
    @pytest.mark.parametrize(
        "name,table,expected_ips",
        [
            ("ip neigh", LINUX_IP_NEIGH, ["192.168.1.1", "192.168.1.77", CAMERA_IP]),
            ("arp -an", MACOS_ARP_AN, ["192.168.1.1", ABBREVIATED_IP, CAMERA_IP]),
            ("arp -a", WINDOWS_ARP_A, ["192.168.1.1", CAMERA_IP]),
        ],
    )
    def test_every_device_and_only_devices(
        self, name: str, table: str, expected_ips: list[str]
    ) -> None:
        """The count and the rows have to agree with each other and with the table.

        The `arp -a` case is the one with teeth: its table holds five address rows, two of
        which are a broadcast and a multicast group. Reporting "4 devices" there is not a
        crash, it is a wrong number stated as fact to somebody trying to work out which of
        their cameras is missing."""
        r = run_sh(table, "--subnet", "192.168.1")
        assert r.returncode == 0, r.stdout + r.stderr
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert sorted(listed) == sorted(expected_ips), r.stdout
        count = re.search(r"^  OK (\d+) device\(s\) answered", r.stdout, re.MULTILINE)
        assert count, "list mode printed no count"
        assert int(count.group(1)) == len(expected_ips), (
            f"said {count.group(1)} device(s) and then printed {len(listed)} of them"
        )

    def test_each_listed_address_carries_its_own_urls(self) -> None:
        """A list of bare addresses makes the reader build three URLs by hand. Each row
        carries the web page, the RTSP URL and the relay command for that address."""
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        for ip in ("192.168.1.1", "192.168.1.77", CAMERA_IP):
            assert f"Web page   http://{ip}" in r.stdout
            assert f"@{ip}:554" in r.stdout
            assert f"--camera-ip {ip}" in r.stdout

    def test_it_says_out_loud_that_not_everything_listed_is_a_camera(self) -> None:
        """Three addresses under the heading "device(s) answered" invites reading all three
        as cameras. One of them is the router and one is the machine running the sweep."""
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        assert "Not all of these are cameras" in r.stdout

    def test_the_stream_path_is_offered_as_a_guess_not_as_the_answer(self) -> None:
        """The printed path is right for some makes and 404 for others. Printing it without
        that sentence sends somebody to check their cabling over a path mismatch."""
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        assert "THE STREAM PATH ABOVE IS A GUESS" in r.stdout
        for brand_path in (
            "/cam/realmonitor?channel=1&subtype=1",
            "/Streaming/Channels/102",
            "/axis-media/media.amp",
            "/h264Preview_01_sub",
        ):
            assert brand_path in r.stdout, f"{brand_path} not offered"

    def test_nothing_answering_is_a_failure_with_a_reason_and_a_next_step(self) -> None:
        r = run_sh("Interface: 192.168.1.10 --- 0xf", "--subnet", "192.168.1")
        assert r.returncode == 1
        out = both(r)
        assert "Nothing answered on 192.168.1.1-254." in out
        assert "rx_bytes" in out or "ReceivedBytes" in out
        assert "--subnet 192.168.0" in out, "no other subnet suggested"


class TestSelectModeAcceptsEverySpellingOfTheSameAddress:
    @pytest.mark.parametrize(
        "spelling",
        [
            "0a:1b:2c:3d:4e:5f",
            "0A:1B:2C:3D:4E:5F",
            "0a-1b-2c-3d-4e-5f",
            "0A-1B-2C-3D-4E-5F",
            "0A1B2C3D4E5F",
            "0a1b2c3d4e5f",
        ],
    )
    def test_one_camera_six_ways(self, spelling: str) -> None:
        """People write down whichever spelling they saw. Windows prints dashes, macOS and
        Linux print colons, and a label prints it run together."""
        r = run_sh(WINDOWS_ARP_A, "--subnet", "192.168.1", "--mac", spelling)
        assert r.returncode == 0, r.stdout + r.stderr
        assert f"Camera at {CAMERA_IP}" in r.stdout

    def test_a_macos_abbreviated_octet_matches_the_full_form(self) -> None:
        """BSD arp drops leading zeros per octet: `0:15:5d:1:2:3`. Stripping separators and
        nothing else gives eight hex digits, which equals no real MAC -- so the old version
        silently failed to find a camera that was right there in the table."""
        r = run_sh(MACOS_ARP_AN, "--subnet", "192.168.1", "--mac", ABBREVIATED_IN_FULL)
        assert r.returncode == 0, r.stdout + r.stderr
        assert f"Camera at {ABBREVIATED_IP}" in r.stdout

    def test_the_abbreviated_form_is_printed_back_in_full_not_as_eight_digits(self) -> None:
        """The listing prints the MAC beside the address. Eight digits pretty-printed comes
        out as `01:55:d1:23` -- a hardware address that does not exist, shown as fact."""
        r = run_sh(MACOS_ARP_AN, "--subnet", "192.168.1")
        assert "00:15:5d:01:02:03" in r.stdout
        assert "01:55:d1:23" not in r.stdout

    def test_a_mac_that_is_not_in_the_table_says_so_and_says_what_was(self) -> None:
        """ "Not found" alone cannot be acted on. Knowing the sweep itself worked is what
        separates a wrong MAC from a dead camera from the wrong subnet."""
        r = run_sh(WINDOWS_ARP_A, "--subnet", "192.168.1", "--mac", "aa:bb:cc:dd:ee:ff")
        assert r.returncode == 1
        out = both(r)
        assert "aa:bb:cc:dd:ee:ff did not answer" in out
        assert "2 other device(s) did answer" in out
        assert "./ops/find-camera.sh --subnet 192.168.1" in out

    def test_a_typo_is_rejected_before_the_sweep_not_after_it(self) -> None:
        r = run_sh(WINDOWS_ARP_A, "--subnet", "192.168.1", "--mac", "not-a-mac")
        assert r.returncode == 1
        assert "is not a MAC address" in both(r)
        assert "Sweeping" not in both(r), "swept 254 addresses on a typo"

    def test_selecting_finds_exactly_what_listing_showed(self) -> None:
        """The two modes must read the same rows. A camera visible in the list and absent
        from a select on its own MAC would be a bug in the comparison, and would read to an
        operator as a camera that comes and goes."""
        listed = run_sh(MACOS_ARP_AN, "--subnet", "192.168.1")
        pairs = re.findall(
            r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s+\(([0-9a-f:]{17})\)", listed.stdout, re.MULTILINE
        )
        assert len(pairs) == 3, listed.stdout
        for ip, mac in pairs:
            picked = run_sh(MACOS_ARP_AN, "--subnet", "192.168.1", "--mac", mac)
            assert picked.returncode == 0, f"{mac} listed but not selectable"
            assert f"Camera at {ip}" in picked.stdout


class TestTheTestHookCannotBecomeTheNormalPath:
    def test_it_announces_itself(self) -> None:
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        assert "SACK_FAKE_ARP_TABLE is set" in r.stdout
        assert "no network is being swept" in r.stdout

    def test_unset_the_script_still_demands_the_real_tools(self) -> None:
        """Without the hook this must fail on the missing tools, not fall through to an
        empty table and report "nothing answered" -- which would read as a dead camera on a
        machine that simply has no ping installed.

        Skipped where ping and an ARP reader both exist, because there the script would
        legitimately sweep the test runner's own LAN."""
        from shutil import which

        if which("ping") and (which("ip") or which("arp")):
            pytest.skip("this machine has the real tools; nothing to prove")
        env = {k: v for k, v in os.environ.items() if k != "SACK_FAKE_ARP_TABLE"}
        r = subprocess.run(
            ["bash", str(SH), "--subnet", "192.168.1"],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert r.returncode == 1
        assert "is not installed" in both(r)
        assert "Nothing answered" not in both(r)


# ======================================================================================
# 3. THE .ps1, AS FAR AS IT CAN BE CHECKED WITHOUT POWERSHELL
# ======================================================================================
def ps1_norm_mac(value: str) -> str:
    """A transliteration of the .ps1's NormMac, lifted from its source rather than
    re-invented, so that a change to the script that this file does not follow shows up as
    a lifted-pattern mismatch rather than passing quietly.

    PowerShell's `-split '[:-]'`, `-replace '[^0-9a-f]', ''` and `.PadLeft(2, '0')` are
    .NET regex and .NET string operations; Python's `re.split`, `re.sub` and `str.rjust`
    are the same operations over the same inputs for these patterns. What is NOT covered:
    PowerShell's own parsing of the file. Only a real run covers that."""
    body = re.search(r"function NormMac\(\$value\) \{\n(.*?)\n\}\n", ps1_text(), re.DOTALL)
    assert body, "ops/find-camera.ps1 has no NormMac function"
    src = body.group(1)
    # Pin the operations this transliteration stands in for. If the script starts doing
    # something else, these fail rather than the transliteration silently diverging.
    assert "-split '[:-]'" in src
    assert "$p.Length -eq 0) { continue }" in src, "empty fields must be dropped, not rejected"
    assert "$p -notmatch '^[0-9a-f]{1,2}$'" in src, (
        "a non-hex digit must be REJECTED, not stripped -- stripping turned "
        "0a:1b:2c:3d:4e:5G into a different device's address and reported it as the camera"
    )
    assert "$kept.Count -ne 6" in src
    assert "-replace '[^0-9a-f]', ''" in src
    assert ".PadLeft(2, '0')" in src
    assert "$flat.Length -ne 12" in src

    if not value:
        return ""
    lower = value.lower()
    if re.search(r"[:-]", lower):
        kept = []
        for part in re.split(r"[:-]", lower):
            if len(part) == 0:
                continue
            if not re.fullmatch(r"[0-9a-f]{1,2}", part):
                return ""
            kept.append(part)
        if len(kept) != 6:
            return ""
        return "".join(k.rjust(2, "0") for k in kept)
    flat = re.sub(r"[^0-9a-f]", "", lower)
    return flat if len(flat) == 12 else ""


def sh_norm_mac(value: str) -> str:
    """Run the .sh's own norm_mac by sourcing the script's function region."""
    body = re.search(r"^norm_mac\(\) \{\n(.*?)^\}$", sh_text(), re.DOTALL | re.MULTILINE)
    assert body, "ops/find-camera.sh has no norm_mac function"
    script = f'norm_mac() {{\n{body.group(1)}}}\nnorm_mac "$1"\n'
    return subprocess.run(
        ["bash", "-c", script, "_", value], capture_output=True, text=True, timeout=30
    ).stdout


class TestBothNormalisersAgree:
    """The one place the two scripts could disagree about a real address, so it is the one
    place both implementations are run rather than read."""

    @pytest.mark.parametrize(
        "spelling",
        [
            "0a:1b:2c:3d:4e:5f",
            "0A-1B-2C-3D-4E-5F",
            "0a1b2c3d4e5f",
            "0A1B2C3D4E5F",
            ABBREVIATED_AS_MACOS_PRINTS_IT,
            "1:0:5e:0:0:fb",
            "ff:ff:ff:ff:ff:ff",
            "3c:84:6a:11:22:33",
        ],
    )
    def test_same_twelve_digits_from_the_same_spelling(self, spelling: str) -> None:
        got_sh, got_ps1 = sh_norm_mac(spelling), ps1_norm_mac(spelling)
        assert got_sh == got_ps1 == got_sh.lower()
        assert len(got_sh) == 12, f"{spelling!r} -> {got_sh!r}"

    @pytest.mark.parametrize(
        "spelling",
        [
            "not-a-mac",
            "",
            "aa:bb",
            "0a:1b:2c",
            "0a:1b:2c:3d:4e",
            "0a:1b:2c:3d:4e:5f:6a",
            "0aa:1b:2c:3d:4e:5f",
            "zz:zz:zz:zz:zz:zz",
        ],
    )
    def test_both_return_nothing_at_all_for_something_that_is_not_a_mac(
        self, spelling: str
    ) -> None:
        """Both must return the SAME thing, and that thing is empty.

        An earlier version accepted "different values, same consequence, because both
        callers test for length 12" -- which was a coincidence rather than a contract, and
        a reviewer found six spellings where the two disagreed. `0a:1b:2c:3d:4e:5f:` was
        the one that mattered: twelve digits from the .sh, "" from the .ps1, so the same
        --mac found the camera on Linux and was refused as not-a-MAC on Windows."""
        assert sh_norm_mac(spelling) == ""
        assert ps1_norm_mac(spelling) == ""

    @pytest.mark.parametrize(
        "spelling",
        ["0a:1b:2c:3d:4e:5f:", ":0a:1b:2c:3d:4e:5f", "0a::1b:2c:3d:4e:5f", "0a-1b-2c-3d-4e-5f-"],
    )
    def test_a_stray_separator_is_a_paste_artefact_and_both_accept_it(self, spelling: str) -> None:
        """A leading, trailing or doubled separator comes from copying out of a table. It
        is the same address, and both scripts must agree that it is."""
        assert sh_norm_mac(spelling) == "0a1b2c3d4e5f"
        assert ps1_norm_mac(spelling) == "0a1b2c3d4e5f"


class TestTheTwoScriptsOfferTheSameThings:
    """Read-only comparisons. These say "both files contain this", which is weaker than
    running them, and they are kept for the things no fixture reaches -- a path list that
    exists in one script and not the other is a real way for a Windows operator to be told
    less, and most of these lines are advice printed on a failure no fixture produces. The
    behaviours that CAN be executed are executed in `TestThePs1Executed` instead."""

    @pytest.mark.parametrize(
        "brand_path",
        [
            "/cam/realmonitor?channel=1&subtype=1",
            "/video/live?channel=1&subtype=1",
            "/Streaming/Channels/102",
            "/axis-media/media.amp",
            "/h264Preview_01_sub",
        ],
    )
    def test_the_same_brand_paths_are_offered_on_both_platforms(self, brand_path: str) -> None:
        assert brand_path in sh_text(), f"{brand_path} missing from the .sh"
        assert brand_path in ps1_text(), f"{brand_path} missing from the .ps1"

    @pytest.mark.parametrize(
        "sentence",
        [
            "THE STREAM PATH ABOVE IS A GUESS",
            "Not all of these are cameras",
            "device(s) answered on",
            "other device(s) did answer",
            "Setting > Network > TCP/IP",
        ],
    )
    def test_the_same_sentences_are_said_on_both_platforms(self, sentence: str) -> None:
        assert sentence in sh_text(), f"the .sh does not say {sentence!r}"
        assert sentence in ps1_text(), f"the .ps1 does not say {sentence!r}"

    def test_both_have_a_list_mode_and_a_select_mode(self) -> None:
        assert 'if [ -z "$WANT" ]; then' in sh_text(), "the .sh has no list branch"
        assert "if (-not $Want) {" in ps1_text(), "the .ps1 has no list branch"

    def test_both_drop_broadcast_and_multicast_rows(self) -> None:
        """Counting the broadcast entry as a device inflates a number an operator reads to
        work out which camera is missing."""
        assert "ffffffffffff" in sh_text()
        assert "01005e" in sh_text()
        assert "ffffffffffff" in ps1_text()
        assert "01005e" in ps1_text()

    def test_both_honour_the_test_hook(self) -> None:
        assert "SACK_FAKE_ARP_TABLE" in sh_text()
        assert "SACK_FAKE_ARP_TABLE" in ps1_text()

    def test_the_ps1_reads_the_table_before_it_pings(self) -> None:
        """In test mode the sweep is a minute of pinging a network nobody is going to look
        at. The .sh guards it; the .ps1 must too.

        Checks the CALL SITE, not the definition: the sweep now lives in a function that is
        necessarily defined earlier in the file, so comparing the position of the ping loop
        would pass whatever the call order was."""
        t = ps1_text()
        assert t.index("$env:SACK_FAKE_ARP_TABLE") < t.index("SweepArpCache $Subnet")

    def test_the_ps1_sweep_relaxes_the_error_preference_around_the_pings(self) -> None:
        """THE finding that would have made the whole Windows path dead on arrival.

        The file sets `$ErrorActionPreference = "Stop"` at the top, then pings 254 addresses
        most of which do not answer. PowerShell 7.3+ turns a native command's non-zero exit
        into a TERMINATING error while "Stop" is in force
        ($PSNativeCommandUseErrorActionPreference), so the first unanswered address -- which
        is usually .1 or .2 -- kills the script before the ARP table is ever read.

        `ops/push-camera.ps1` already scopes `Continue` around its ffprobe call for exactly
        this reason and documents it. Asserting the preference is assigned INSIDE the sweep
        function is what stops the two files diverging on it again. Cannot be run: no
        PowerShell here."""
        body = re.search(
            r"^function SweepArpCache\(\$subnet\) \{\n(.*?)^\}$",
            ps1_text(),
            re.DOTALL | re.MULTILINE,
        )
        assert body, "ops/find-camera.ps1 has no SweepArpCache function"
        assert '$ErrorActionPreference = "Continue"' in body.group(1), (
            "the ping sweep must relax the error preference; with Stop in force PowerShell "
            "7.3+ terminates on the first address that does not answer"
        )
        assert "1..254" in body.group(1), "the sweep loop is not inside the scoped function"
        # And the file must still be strict everywhere else.
        assert '$ErrorActionPreference = "Stop"' in ps1_text()


class TestFailuresGoToStderr:
    """`./ops/find-camera.sh > cameras.txt` is a thing somebody will do. A failure written
    to stdout ends up in the file and the terminal stays silent, which reads as a script
    that hung. Every failure path here is checked for a non-empty stderr."""

    @pytest.mark.parametrize(
        "table,args",
        [
            ("Interface: 192.168.1.10 --- 0xf", ["--subnet", "192.168.1"]),
            (WINDOWS_ARP_A, ["--subnet", "192.168.1", "--mac", "aa:bb:cc:dd:ee:ff"]),
            (WINDOWS_ARP_A, ["--subnet", "192.168.1", "--mac", "not-a-mac"]),
            (WINDOWS_ARP_A, ["--subnet", "999.1.1"]),
        ],
    )
    def test_the_reason_reaches_stderr(self, table: str, args: list[str]) -> None:
        r = run_sh(table, *args)
        assert r.returncode == 1, f"expected a failure from {args}"
        assert r.stderr.strip(), f"{args} failed silently on stderr"

    def test_a_success_writes_nothing_to_stderr_but_the_test_mode_banner(self) -> None:
        """A clean run must not put diagnostics on stderr — otherwise a caller cannot use a
        non-empty stderr as a signal. The one exception is the fake-table banner, which is
        deliberately on both streams so a redirect cannot hide that the numbers are not
        this machine's."""
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        assert r.returncode == 0
        leftover = [
            ln for ln in r.stderr.splitlines() if ln.strip() and "SACK_FAKE_ARP_TABLE" not in ln
        ]
        assert not leftover, f"a successful run wrote to stderr: {leftover}"


class TestRowsThatAreNotDevicesAndDevicesThatLookLikeRows:
    """The two rules the mutation run found untested. Both had the same failure mode --
    a confidently wrong answer -- pointing in opposite directions: one printed a hardware
    address that does not exist, the other hid a camera that does."""

    def test_a_twenty_octet_link_address_is_dropped_not_truncated_to_six(self) -> None:
        """`80:00:00:48:fe:80:00:00:...:10:39` is an InfiniBand address. Taking its first
        six octets produces `80:00:00:48:fe:80` -- printed beside a real IP as if it were
        that device's MAC, and selectable by it, so somebody could write it on a label."""
        r = run_sh(LINUX_IP_NEIGH_ODD_LINK_LAYERS, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        assert "80:00:00:48:fe:80" not in r.stdout, "a six-octet slice of a longer address"
        assert "192.168.1.20" not in r.stdout, "reported a row whose MAC it could not read"
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert listed == [CAMERA_IP], r.stdout

    def test_a_three_octet_fragment_is_dropped_too(self) -> None:
        """Too few octets has to be rejected as well as too many; a zero-padded three-octet
        value would normalise to six hex digits and fail the length check, but the length
        check is not the one being relied on -- the octet count is."""
        r = run_sh(LINUX_IP_NEIGH_ODD_LINK_LAYERS, "--subnet", "192.168.1")
        assert "192.168.1.30" not in r.stdout
        assert "aa:bb:cc" not in r.stdout

    def test_a_camera_on_an_address_ending_255_is_still_found(self) -> None:
        """.255 is only a broadcast on a /24. On a /23 or a /16 it is an ordinary host, so a
        filter on the address would make the script hide the thing it exists to find and
        report "Nothing answered" -- which reads as a dead camera.

        No camera was observed on such an address; see the fixture's provenance note. This
        test is here to keep an address filter from being written, not to record a sighting."""
        r = run_sh(LINUX_IP_NEIGH_HOST_ON_255, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        assert "192.168.1.255" in r.stdout
        assert "Nothing answered" not in both(r)

    def test_the_broadcast_row_is_still_dropped_by_its_mac(self) -> None:
        """Removing the address filter must not let the broadcast row back in. Windows
        lists it on every single run, so it would inflate every count by one."""
        r = run_sh(WINDOWS_ARP_A_BROADCAST_ONLY, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert listed == [CAMERA_IP], r.stdout
        assert "ff:ff:ff:ff:ff:ff" not in r.stdout

    def test_neither_script_filters_devices_by_address(self) -> None:
        """The rule, not an instance of it. A `.255` test in either file is the bug coming
        back, whatever fixture happens to cover it."""
        for name, text in (("sh", sh_text()), ("ps1", ps1_text())):
            for lineno, line in enumerate(text.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                assert ".255)" not in line and ".255')" not in line, (
                    f"find-camera.{name}:{lineno} filters on an address ending .255, which "
                    f"is a host address on any prefix shorter than /24: {stripped}"
                )

    def test_both_scripts_take_the_whole_octet_run_not_the_first_six(self) -> None:
        """Read-only on both halves, because a fixture would have to carry a 20-octet link
        address to distinguish them and the greedy form is the whole point: `{5}` versus `+`
        is a one-character difference with a wrong-answer consequence."""
        assert "([0-9a-fA-F]{1,2}[:-])+[0-9a-fA-F]{1,2}" in sh_text(), (
            "the .sh MAC regex is not greedy; a fixed count slices longer link addresses"
        )
        assert "([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2})+)" in ps1_text(), (
            "the .ps1 MAC regex is not greedy"
        )


# ======================================================================================
# 4. THE ROUND-TWO TESTS
#
# Written after an independent review ran seventeen of its own mutations against the
# section above and SURVIVED ELEVEN. Every test here exists because a specific mutation
# went unnoticed, and each one names it. The pattern in nine of the eleven was the same:
# **the assertion checked that a string was present somewhere in the output, when the
# defect was in which value that string was built from.**
#
#     assert f"@{ip}:554" in r.stdout      # passes with the port changed to 5544
#     assert f"@{ip}:554" in r.stdout      # passes with the camera user emptied
#     assert f"@{ip}:554" in r.stdout      # passes with the wrong stream path
#
# A substring of the right answer is not the right answer.
# ======================================================================================

#: Two devices sharing a manufacturer prefix. Every earlier fixture had six distinct
#: leading octets, so a select-mode comparison narrowed to the 24-bit OUI matched the right
#: camera by luck and no test could tell.
LINUX_IP_NEIGH_SHARED_OUI = """\
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
192.168.1.109 dev eth0 lladdr 0a:1b:2c:99:88:77 REACHABLE"""

#: The same address on two interfaces, which is what a machine bridged onto one LAN twice
#: actually prints. Without this, `sort -u` and `sort` are indistinguishable.
LINUX_IP_NEIGH_DUPLICATE_ROWS = """\
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
192.168.1.108 dev eth1 lladdr 0a:1b:2c:3d:4e:5f STALE
192.168.1.109 dev eth0 lladdr aa:bb:cc:dd:ee:01 REACHABLE"""

#: A row whose dotted quad is not an address. `ip neigh` does not print these, but the
#: regex that finds them will match any four dot-separated numbers on the line, and the
#: validation that rejects them had no fixture at all.
LINUX_IP_NEIGH_BAD_QUAD = """\
192.168.1.300 dev eth0 lladdr 0a:1b:2c:3d:4e:01 REACHABLE
999.999.1.1 dev eth0 lladdr 0a:1b:2c:3d:4e:02 REACHABLE
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE"""

#: The whole machine's table, which is what `ip neigh` and `arp -a` actually return. Every
#: machine that runs this project has a Docker bridge on 172.17.x.
LINUX_IP_NEIGH_MANY_SUBNETS = """\
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
172.17.0.1 dev docker0 lladdr 02:42:ac:11:00:01 REACHABLE
10.0.0.5 dev wlan0 lladdr aa:bb:cc:dd:ee:01 REACHABLE
192.168.1.1 dev eth0 lladdr 3c:84:6a:11:22:33 REACHABLE"""

#: The full RTSP line the script prints, assembled from every part that can be wrong: the
#: user, the address, the port and the path. Asserting this whole string is what kills the
#: three mutations that changed one of those and left `@{ip}:554` intact.
EXPECTED_RTSP_LINE = "RTSP       rtsp://admin:<password>@{ip}:554/video/live?channel=1&subtype=1"


class TestTheSweptSubnetIsTheOnlySubnetReported:
    """The most severe finding of the review, and it was a wrong answer on the first real
    run rather than an edge case.

    The ARP table belongs to the machine, not to this sweep. A reviewer ran list mode with
    a table holding a Docker bridge and a Wi-Fi interface and got:

        OK 3 device(s) answered on 192.168.137
        OK 10.0.0.5    OK 172.17.0.1    OK 192.168.1.108

    Three addresses, none of them on 192.168.137, under a heading saying they answered on
    it — exit 0, and with the not-found advice suppressed because the count was not zero.
    Invisible to the whole suite above because every fixture kept all of its addresses
    inside the subnet under test.
    """

    def test_only_devices_on_the_swept_subnet_are_listed_or_counted(self) -> None:
        r = run_sh(LINUX_IP_NEIGH_MANY_SUBNETS, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert sorted(listed) == ["192.168.1.1", "192.168.1.108"], r.stdout
        count = re.search(r"^  OK (\d+) device\(s\) answered", r.stdout, re.MULTILINE)
        assert count and int(count.group(1)) == 2, r.stdout
        for elsewhere in ("172.17.0.1", "10.0.0.5"):
            assert f"OK {elsewhere}" not in r.stdout, f"{elsewhere} reported as on 192.168.1"

    def test_nothing_on_the_swept_subnet_is_a_failure_even_when_the_table_is_full(self) -> None:
        """The exact shape the reviewer demonstrated. A table with three devices on other
        ranges and none on the swept one must fail, not succeed with three."""
        r = run_sh(LINUX_IP_NEIGH_MANY_SUBNETS, "--subnet", "192.168.137")
        assert r.returncode == 1, both(r)
        assert "Nothing answered on 192.168.137.1-254." in both(r)
        assert "device(s) answered on 192.168.137" not in r.stdout

    def test_the_other_ranges_are_offered_as_the_next_thing_to_try(self) -> None:
        """Filtering them out silently would trade one wrong answer for a missing one. If
        the camera is not on the swept range, which ranges DO have devices is the single
        most useful next fact, so it is printed as runnable commands."""
        r = run_sh(LINUX_IP_NEIGH_MANY_SUBNETS, "--subnet", "192.168.137")
        out = both(r)
        # Three, not two: swept from 192.168.137, the fixture's 192.168.1 rows are on
        # another range as well.
        assert "3 other range(s)" in out, out
        for elsewhere in ("172.17.0", "10.0.0", "192.168.1"):
            assert f"./ops/find-camera.sh --subnet {elsewhere}" in out, elsewhere

    def test_the_hint_appears_in_select_mode_too(self) -> None:
        r = run_sh(
            LINUX_IP_NEIGH_MANY_SUBNETS, "--subnet", "192.168.137", "--mac", "0a:1b:2c:3d:4e:5f"
        )
        assert r.returncode == 1
        assert "other range(s)" in both(r)

    def test_the_heading_names_the_subnet_that_was_actually_swept(self) -> None:
        """A hard-coded subnet in the heading survived a mutation because every fixture
        used 192.168.1."""
        r = run_sh(
            "192.168.44.7 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE", "--subnet", "192.168.44"
        )
        assert r.returncode == 0, both(r)
        assert "answered on 192.168.44" in r.stdout
        assert "192.168.1" not in r.stdout.split("answered on")[1][:40]


class TestTheWholeLineIsAssertedNotASubstringOfIt:
    """Kills the three mutations that changed the RTSP port, the camera user and the stream
    path while leaving `@{ip}:554` in the output for the old assertion to find."""

    def test_each_row_carries_the_complete_rtsp_url_for_its_own_address(self) -> None:
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        for ip in ("192.168.1.1", "192.168.1.77", CAMERA_IP):
            assert EXPECTED_RTSP_LINE.format(ip=ip) in r.stdout, (
                f"the full RTSP line for {ip} is not present as written; got:\n{r.stdout}"
            )

    def test_each_row_carries_its_own_urls_and_not_another_rows(self) -> None:
        """A mutation made every row print row 0's URLs. Three rows all showing the first
        address is a confidently wrong answer: you dial the wrong camera."""
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        # Split on an address-shaped row only. `^  OK (?=\d)` also matched the heading
        # "OK 3 device(s) answered", so the first block was the whole output and every
        # address appeared in it — the test failed for its own reason, not the code's.
        blocks = re.split(r"^  OK (?=\d{1,3}(?:\.\d{1,3}){3}\s)", r.stdout, flags=re.MULTILINE)[1:]
        assert len(blocks) >= 3, r.stdout
        for block in blocks:
            ip = re.match(r"(\d{1,3}(?:\.\d{1,3}){3})", block)
            if not ip:
                continue
            addr = ip.group(1)
            assert f"Web page   http://{addr}" in block
            assert EXPECTED_RTSP_LINE.format(ip=addr) in block
            assert f"--camera-ip {addr}" in block
            # ANCHORED ON THE LINE END. A plain substring test is wrong here because one
            # address can be a prefix of another: `http://192.168.1.1` is a substring of
            # `http://192.168.1.108`, so the naive assertion failed on correct output.
            for other in {"192.168.1.1", "192.168.1.77", CAMERA_IP} - {addr}:
                assert not re.search(rf"http://{re.escape(other)}$", block, re.MULTILINE), (
                    f"the block for {addr} also prints {other}'s URL"
                )

    def test_the_select_mode_line_is_complete_too(self) -> None:
        r = run_sh(WINDOWS_ARP_A, "--subnet", "192.168.1", "--mac", CAMERA_MAC)
        assert r.returncode == 0, both(r)
        assert EXPECTED_RTSP_LINE.format(ip=CAMERA_IP) in r.stdout


class TestSelectModeMatchesTheWholeAddress:
    def test_two_devices_sharing_a_manufacturer_prefix_are_told_apart(self) -> None:
        """A comparison narrowed to the 24-bit OUI survived every earlier fixture, because
        no two of them shared a leading three octets. Matching on the OUI picks whichever
        device the table happens to list first."""
        first = run_sh(
            LINUX_IP_NEIGH_SHARED_OUI, "--subnet", "192.168.1", "--mac", "0a:1b:2c:3d:4e:5f"
        )
        second = run_sh(
            LINUX_IP_NEIGH_SHARED_OUI, "--subnet", "192.168.1", "--mac", "0a:1b:2c:99:88:77"
        )
        assert first.returncode == 0 and second.returncode == 0, both(first) + both(second)
        assert "Camera at 192.168.1.108" in first.stdout, first.stdout
        assert "Camera at 192.168.1.109" in second.stdout, second.stdout

    def test_a_mac_sharing_only_the_prefix_is_not_a_match(self) -> None:
        r = run_sh(LINUX_IP_NEIGH_SHARED_OUI, "--subnet", "192.168.1", "--mac", "0a:1b:2c:00:00:00")
        assert r.returncode == 1
        assert "did not answer" in both(r)


class TestRowsThatMustNotSurviveTheParser:
    def test_a_dotted_quad_with_an_octet_over_255_is_not_reported(self) -> None:
        """The IPv4 validation on each row had no fixture, so deleting it changed nothing.
        `192.168.1.300` printed as a device would send somebody to an address that cannot
        exist."""
        r = run_sh(LINUX_IP_NEIGH_BAD_QUAD, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert listed == [CAMERA_IP], r.stdout
        assert "192.168.1.300" not in r.stdout
        assert "999.999.1.1" not in r.stdout

    def test_the_same_address_on_two_interfaces_is_counted_once(self) -> None:
        """The deduplication had no fixture either. A machine bridged onto one LAN twice
        prints the same address twice, and counting it twice inflates the number an
        operator reads to work out which camera is missing."""
        r = run_sh(LINUX_IP_NEIGH_DUPLICATE_ROWS, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        count = re.search(r"^  OK (\d+) device\(s\) answered", r.stdout, re.MULTILINE)
        assert count and int(count.group(1)) == 2, r.stdout
        assert r.stdout.count(f"Web page   http://{CAMERA_IP}\n") == 1, r.stdout


class TestAnEmptyMacIsARefusalNotAListing:
    """`--mac "$CAMERA_MAC"` with that variable unset arrives as an empty string. Silently
    listing every device and exiting 0 reads as success."""

    def test_the_sh_refuses_an_empty_mac(self) -> None:
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1", "--mac", "")
        assert r.returncode == 1, both(r)
        assert "empty value" in both(r)
        assert "device(s) answered" not in r.stdout

    def test_the_ps1_refuses_an_empty_mac(self) -> None:
        """Source-checked; no PowerShell here. `PSBoundParameters.ContainsKey` is what
        distinguishes "not passed" from "passed as empty" — a truthiness test on $Mac
        cannot."""
        assert "$PSBoundParameters.ContainsKey('Mac') -and -not $Mac" in ps1_text()


class TestFailuresReachStderrOnBothPlatforms:
    """The .sh had this pinned and the .ps1 did not. `Write-Host` writes to the information
    stream, so `.\\ops\\find-camera.ps1 > cameras.txt` put every reason into the file and
    left the terminal silent — which reads as a script that hung."""

    def test_the_ps1_bad_function_writes_to_stderr(self) -> None:
        body = re.search(
            r"^function Bad\(\$t\)\s*\{\n(.*?)^\}$", ps1_text(), re.DOTALL | re.MULTILINE
        )
        assert body, "ops/find-camera.ps1 has no multi-line Bad function"
        assert "[Console]::Error.WriteLine" in body.group(1), (
            "Bad must write to stderr; Write-Host goes to the information stream and is "
            "swallowed by a redirect"
        )

    def test_the_ps1_does_not_use_write_error_which_would_terminate(self) -> None:
        """Write-Error raises, and with $ErrorActionPreference = "Stop" that terminates
        before the Say lines explaining what to do about it can print."""
        code = [ln for ln in ps1_text().splitlines() if not ln.strip().startswith("#")]
        offenders = [ln for ln in code if "Write-Error" in ln]
        assert not offenders, offenders

    @pytest.mark.parametrize("text", [sh_text, ps1_text], ids=["sh", "ps1"])
    def test_the_test_mode_banner_reaches_stderr_too(self, text) -> None:
        """Failures go to stderr and the banner went only to stdout, so a redirected run
        showed the failure and hid the fact that the numbers were fabricated."""
        src = text()
        assert "SACK_FAKE_ARP_TABLE is set" in src
        # `src is sh_text()` was an IDENTITY test against a freshly-read string, so it was
        # always False and this always took the .ps1 branch -- including for the .sh, where
        # the marker it then looked for does not exist. It passed only because the fallback
        # clause below happened to match. Compare the CALLABLE, not the string.
        marker = ">&2" if text is sh_text else "[Console]::Error.WriteLine"
        banner_region = src[src.index("SACK_FAKE_ARP_TABLE is set") - 400 :][:1200]
        assert marker in banner_region or "test mode, no network swept" in banner_region

    def test_the_sh_banner_is_on_both_streams(self) -> None:
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        assert "SACK_FAKE_ARP_TABLE is set" in r.stdout
        assert "test mode, no network swept" in r.stderr, (
            f"the fake-table warning did not reach stderr: {r.stderr!r}"
        )


class TestThePs1ExpressionsAsWellAsItsBehaviour:
    """Three mutations survived an early review round because the assertions checked that a
    STRING was present when the defect was in the expression that string sat inside. These
    pin the expressions themselves.

    **This class was called `TestThePs1BehavioursThatCannotBeRunHere` and its docstring said
    the .ps1 could not be executed.** That was true for three rounds and is not true now:
    every behaviour named below is also EXECUTED, in `TestThePs1Executed`,
    `TestThePs1OutputIsAssertedInFullNotDescribed`, `TestTheRangeToSweepIsDerivedNotGuessed`
    and `TestTheSweptRangeIsMatchedWholeNotByPrefix`. A reviewer found the stale name and
    was right to: a class whose name asserts a limitation that has been lifted tells the
    next reader not to try.

    Kept rather than deleted, because a pin and a run fail differently and say different
    things. A pin names the line that changed; a run names the output that went wrong. Where
    only one of the two exists for a behaviour, it is the run that is missing and that is a
    gap — not the other way round."""

    def test_select_mode_compares_the_whole_address_for_equality(self) -> None:
        """A mutation to `-ne` made select mode report the first NON-matching device as
        "Camera at …" — a confident wrong answer, and the operator dials the wrong camera."""
        assert "$_.Mac -eq $Want" in ps1_text(), (
            "select mode must compare Mac for equality against Want; a `-ne` here reports "
            "the wrong device as the camera"
        )
        assert "$_.Mac -ne $Want" not in ps1_text()

    def test_the_broadcast_filter_actually_skips_the_row(self) -> None:
        """A mutation emptied the filter's body and left its strings in place. Every
        substring assertion still passed, and the broadcast row came back into the count."""
        # Non-greedy up to the brace: the condition contains `StartsWith('01005e')`, so a
        # `[^)]*` class stops at that inner parenthesis and matches nothing.
        m = re.search(r"if \(\$nm -eq 'ffffffffffff'.*?\) \{([^}]*)\}", ps1_text())
        assert m, "ops/find-camera.ps1 has no broadcast/multicast filter"
        assert "continue" in m.group(1), (
            "the broadcast filter matches the row and then does nothing with it"
        )

    def test_the_off_subnet_filter_actually_skips_the_row(self) -> None:
        m = re.search(
            r"if \(-not \$ip\.StartsWith\(\"\$Subnet\.\"\)\) \{(.*?)\n  \}", ps1_text(), re.DOTALL
        )
        assert m, "ops/find-camera.ps1 does not filter rows to the swept subnet"
        assert "continue" in m.group(1)

    def test_each_listed_row_reports_its_own_address(self) -> None:
        """A mutation made every row print row 0's URLs. Three rows all showing the first
        address reads as three cameras at one address."""
        loop = re.search(
            r"foreach \(\$r in \(\$rows \| Sort-Object Ip\)\) \{(.*?)\n  \}", ps1_text(), re.DOTALL
        )
        assert loop, "ops/find-camera.ps1 has no per-row listing loop"
        body = loop.group(1)
        assert "ReportOne $r.Ip" in body, f"the loop does not report the row's own address: {body}"
        assert "$rows[0]" not in body, "the loop indexes a fixed row"
        assert "$rows[" not in body, "the loop subscripts $rows instead of using $r"

    def test_the_select_mode_report_uses_the_matched_row(self) -> None:
        assert "ReportOne $hit.Ip" in ps1_text()
        assert "ReportOne $rows[0]" not in ps1_text()


class TestTheTestHookCannotQuietlyBecomeTheRealAnswer:
    """The review demonstrated that with a stub `ping` and `ip` on PATH, the hook still
    wins — so the hook takes precedence over real tools rather than only standing in for
    absent ones. That is the correct design for a test hook, but it means the *only* thing
    standing between a fake table and somebody believing it is how loudly it says so."""

    def test_the_hook_wins_even_when_the_real_tools_exist(self, tmp_path: Path) -> None:
        """Documents the precedence deliberately rather than leaving it to be discovered.
        A stub `ping` and `ip` are put first on PATH; the hook's table is still what is
        reported, and the banner still fires."""
        for name, body in (("ping", "#!/bin/sh\nexit 0\n"), ("ip", "#!/bin/sh\necho ''\n")):
            stub = tmp_path / name
            stub.write_text(body)
            stub.chmod(0o755)
        env = dict(
            os.environ,
            SACK_FAKE_ARP_TABLE=LINUX_IP_NEIGH,
            PATH=f"{tmp_path}:{os.environ.get('PATH', '')}",
        )
        r = subprocess.run(
            ["bash", str(SH), "--subnet", "192.168.1"],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert CAMERA_IP in r.stdout, "the hook did not win over the stub tools"
        assert "SACK_FAKE_ARP_TABLE is set" in r.stdout
        assert "test mode, no network swept" in r.stderr, (
            "the hook took precedence over real tools and said so on only one stream"
        )


def executable_part(line: str) -> str:
    """The line with any trailing comment removed, quote-aware.

    The default rules below skipped only lines that *began* with `#`, so a trailing comment
    was executable code as far as they were concerned -- a reviewer defeated one of them by
    writing the banned literal in a comment at the end of a real assignment, and it was
    reported as a defect in code that had none. `#` inside a quoted string is not a comment,
    which is why this walks the line rather than calling `split("#")`."""
    out = []
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            out.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            out.append(ch)
        elif ch == "#" and (not out or out[-1] in " \t"):
            break
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def literal_value(rhs: str) -> str:
    """A right-hand side reduced to the characters a shell or PowerShell would really use.

    Four things defeated the first version of the default rules, and all four are the same
    mistake -- the rule matched one *spelling* of a literal rather than the literal:

      * `VM_HOST=203.0.113.9`                unquoted, and the rule required quotes
      * `VM_HOST="${VM_HOST:-203.0.113.9}"`  the value starts with `$`, and `$` was the
                                             marker for "this is a parameter, not a default"
                                             -- but the text inside `:-` IS the default
      * `VM_HOST="203.0.""113.9"`            adjacent strings, concatenated by the shell
      * `$Subnet = "192.168" + ".137"`       the same trick in PowerShell

    So quotes and concatenation are stripped, `${VAR:-default}` is reduced to its default,
    and what remains is compared against the address shapes. A bare `$2` or `$env:X` reduces
    to nothing, which is correct: taking the operator's value is the opposite of a default."""
    v = rhs.strip().rstrip(",;")
    # `${VAR:-default}` and `${VAR:=default}`: keep the default, drop the variable.
    v = re.sub(r"\$\{[A-Za-z_][A-Za-z0-9_]*:[-=]([^}]*)\}", r"\1", v)
    # JOIN BEFORE STRIPPING, in this order, because `"192.168" + ".137"` with the quotes
    # removed first becomes `192.168  .137` -- two numbers with whitespace between them, and
    # no address regex matches that. Consuming the quotes AROUND the join operator is what
    # makes the concatenation disappear rather than leaving a gap where it was.
    v = re.sub(r"['\"]\s*\+\s*['\"]", "", v)  # "a" + "b"  ->  "ab"
    v = re.sub(r"['\"]\s*['\"]", "", v)  # "a""b"     ->  "ab"
    # Drop every remaining variable reference, so only literal text is left.
    v = re.sub(r"\$(\{[^}]*\}|[A-Za-z_][A-Za-z0-9_:.]*|\d+)", "", v)
    # Now remove the quotes themselves.
    return re.sub(r"['\"]", "", v)


class TestTheDefaultRulesReadValuesNotSpellings:
    """The four defeats above, as tests. Each asserts the reducer really does see through
    one of them -- a rule is only as good as the worst spelling it accepts, and these were
    found by a reviewer writing them, not by anybody reading the rule."""

    @pytest.mark.parametrize(
        "line,expected",
        [
            ("VM_HOST=203.0.113.9", "203.0.113.9"),
            ('VM_HOST="203.0.113.9"', "203.0.113.9"),
            ('VM_HOST="${VM_HOST:-203.0.113.9}"', "203.0.113.9"),
            ('VM_HOST="${VM_HOST:=203.0.113.9}"', "203.0.113.9"),
            ('VM_HOST="203.0.""113.9"', "203.0.113.9"),
            ('[string]$VmHost = "203.0." + "113.9",', "203.0.113.9"),
            ('SUBNET="192.168.""137"', "192.168.137"),
        ],
    )
    def test_every_spelling_of_a_literal_reduces_to_the_literal(
        self, line: str, expected: str
    ) -> None:
        rhs = line.split("=", 1)[1]
        assert literal_value(rhs) == expected, literal_value(rhs)

    @pytest.mark.parametrize(
        "line",
        [
            'VM_HOST="$2"',
            "VM_HOST=$2",
            'SUBNET="$2"',
            "[string]$VmHost = $args[1],",
            'VM_HOST="$env:VM_HOST"',
            '[string]$Subnet = "",',
            'VM_HOST=""',
        ],
    )
    def test_taking_the_operators_value_is_not_a_default(self, line: str) -> None:
        """The property is "no address survives", not "nothing survives". `$args[1]` reduces
        to `[1]` -- the subscript is left behind, and that is fine, because a rule looking
        for a dotted quad cannot be fooled by it. Asserting emptiness instead would have
        forced the reducer to strip characters it has no business stripping."""
        rhs = line.split("=", 1)[1]
        reduced = literal_value(rhs)
        assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\b", reduced), reduced

    def test_a_trailing_comment_is_not_executable_code(self) -> None:
        """The over-fire. A reviewer wrote the banned literal in a trailing comment and the
        rule reported a defect in code that had none, which is as bad as missing one: the
        next person deletes the rule."""
        line = 'CAMERA_USER="admin"   # it was VM_HOST="203.0.113.9" before'
        assert executable_part(line).strip() == 'CAMERA_USER="admin"'

    def test_a_hash_inside_a_string_is_not_a_comment(self) -> None:
        """If it were, the reducer would truncate real code and the rules would silently
        stop looking at everything after the first `#` in a URL or a colour."""
        line = 'STREAM_PATH="/video/live?channel=1#frag"   # trailing'
        assert executable_part(line).strip() == 'STREAM_PATH="/video/live?channel=1#frag"'

    @pytest.mark.parametrize("path", ALL_FOUR_SCRIPTS, ids=lambda p: p.name)
    def test_no_host_or_range_literal_survives_the_reducer(self, path: Path) -> None:
        """The rule, applied with the reducer, over every operator script. Any assignment
        whose reduced value contains a dotted quad or a bare three-octet prefix."""
        quad = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b")
        offenders = []
        for lineno, raw in enumerate(path.read_text().splitlines(), 1):
            line = executable_part(raw)
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "<#")):
                continue
            m = re.search(
                r"(?<![=!<>])=\s*(.+)$",
                line,
            )
            if not m:
                continue
            reduced = literal_value(m.group(1))
            for hit in quad.finditer(reduced):
                offenders.append(f"{path.name}:{lineno}: {hit.group(0)}  <-  {stripped[:80]}")
        assert not offenders, (
            "an address or range literal is assigned as a default:\n  "
            + "\n  ".join(offenders)
            + "\nThere must be no default host and no default range: prompt, derive, or "
            "refuse. A default sends the operator's camera somewhere, or sweeps a range "
            "nothing is on and reports every camera in the world as missing."
        )

    @pytest.mark.parametrize(
        "defeat",
        [
            "VM_HOST=203.0.113.9",
            'VM_HOST="${VM_HOST:-203.0.113.9}"',
            'VM_HOST="203.0.""113.9"',
            'SUBNET="192.168.""137"',
            "SUBNET=192.168.137",
            '  [string]$Subnet = "192.168" + ".137",',
        ],
    )
    def test_the_rule_fires_on_each_defeat(self, defeat: str) -> None:
        """Every one of these survived the earlier rules. If any stops firing here, the rule
        has been narrowed back to a spelling."""
        quad = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b")
        line = executable_part(defeat)
        m = re.search(r"(?<![=!<>])=\s*(.+)$", line)
        assert m, defeat
        assert quad.search(literal_value(m.group(1))), (
            f"{defeat!r} reduced to {literal_value(m.group(1))!r} and was not caught"
        )

    @pytest.mark.parametrize("path", ALL_FOUR_SCRIPTS, ids=lambda p: p.name)
    def test_the_scan_reaches_real_assignments(self, path: Path) -> None:
        """A rule that matches no assignment at all passes on every file."""
        seen = 0
        for raw in path.read_text().splitlines():
            line = executable_part(raw)
            if line.strip().startswith(("#", "<#")) or not line.strip():
                continue
            if re.search(r"(?<![=!<>])=\s*\S", line):
                seen += 1
        assert seen > 15, f"{path.name}: only {seen} assignments seen"


class TestNoScriptDefaultsToAHostAtAll:
    """`test_no_routable_ip_is_assigned_as_a_default` is not enough on its own, and a
    mutation proved it: `[string]$VmHost = '203.0.113.99'` survives, because 203.0.113.x is
    an RFC 5737 documentation range and the rule allows those in examples.

    But the defect was never really "the default is a real address". It was "there is a
    default". A default host sends this camera's video wherever that host points, without
    asking — a documentation address just makes the resulting failure more confusing rather
    than less wrong. The `.sh` twin has always defaulted to empty and prompted; the rule is
    that both do.

    Deliberately narrow: SUBNET and CAMERA_USER keep their defaults. Sweeping the wrong
    subnet costs a second attempt and `admin` is right on most cameras, so a default there
    saves typing without sending anything anywhere.
    """

    def test_the_sh_relay_prompts_for_the_ingest_host(self) -> None:
        text = (REPO / "ops/push-camera.sh").read_text()
        assert re.search(r'^VM_HOST=""$', text, re.MULTILINE), (
            "ops/push-camera.sh must default VM_HOST to empty and prompt"
        )

    def test_the_ps1_relay_prompts_for_the_ingest_host(self) -> None:
        text = (REPO / "ops/push-camera.ps1").read_text()
        assert re.search(r'^\s*\[string\]\$VmHost = ""\s*,\s*$', text, re.MULTILINE), (
            "ops/push-camera.ps1 must default -VmHost to empty and prompt. Any default "
            "here relays the operator's camera to whatever host it names."
        )

    def test_the_ps1_refuses_rather_than_guessing_when_no_host_is_given(self) -> None:
        text = (REPO / "ops/push-camera.ps1").read_text()
        assert "No ingest host given" in text, "an absent host must be refused, not guessed"
        assert 'Read-Host "Ingest host"' in text, "an absent host must be prompted for"

    @pytest.mark.parametrize(
        "path", [REPO / "ops/push-camera.sh", REPO / "ops/push-camera.ps1"], ids=lambda p: p.name
    )
    def test_no_host_shaped_default_of_any_kind(self, path: Path) -> None:
        """The rule as a rule. Any assignment of a dotted quad OR a bare hostname to a
        host-named variable, in either quote style, outside comments."""
        offenders = []
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("<#"):
                continue
            m = re.search(r"""(?:\$?(?:VM_HOST|VmHost))\s*=\s*['"]([^'"]+)['"]""", line)
            # A LITERAL only. `--vm-host) VM_HOST="$2"` is the argument parser taking the
            # value the operator supplied, which is the opposite of a default; matching it
            # made this test fail on correct code.
            if m and m.group(1) and not m.group(1).lstrip().startswith("$"):
                offenders.append(f"{path.name}:{lineno}: {m.group(1)}")
        assert not offenders, (
            "a host default appears in executable code:\n  "
            + "\n  ".join(offenders)
            + "\nThere must be no default: prompt for it. A default sends the operator's "
            "camera wherever it points."
        )


class TestThisFileDoesNotItselfCarryARealAddress:
    """Three separate times, a correction removing the leaked MAC restated it inside the
    sentence explaining why it must not appear. Twice in comments, once in a test docstring
    here. The value is short and memorable, which is exactly what makes it easy to type
    back in while writing about it.

    So: an allow-list. The fixtures legitimately contain MACs — a parser test needs them —
    but every one of them is made up, and any MAC-shaped string that is not on this list is
    either a new fixture that should be added deliberately or a real device pasted in.
    """

    #: Every MAC-shaped string this file is allowed to contain. All invented.
    PERMITTED = {
        "0a:1b:2c:3d:4e:5f",
        "0A:1B:2C:3D:4E:5F",
        "0a-1b-2c-3d-4e-5f",
        "0A-1B-2C-3D-4E-5F",
        "0a:1b:2c:99:88:77",
        "0a:1b:2c:00:00:00",
        "0a:1b:2c:3d:4e:01",
        "0a:1b:2c:3d:4e:02",
        "0a:1b:2c:3d:4e:5f:",
        ":0a:1b:2c:3d:4e:5f",
        "0a::1b:2c:3d:4e:5f",
        "0a-1b-2c-3d-4e-5f-",
        "0a:1b:2c:3d:4e:5f:6a",
        "0a-1b-2c-3d-4e-5f-6a",
        "0aa:1b:2c:3d:4e:5f",
        "3c:84:6a:11:22:33",
        "3c-84-6a-11-22-33",
        "bc:ad:28:99:88:77",
        "bc-ad-28-99-88-77",
        "aa:bb:cc:dd:ee:ff",
        "aa-bb-cc-dd-ee-ff",
        "ff-ff-ff-ff-ff-ff",
        "ff:ff:ff:ff:ff:ff",
        "aa:bb:cc:dd:ee:01",
        "aa:bb:cc:dd:ee:02",
        "02:42:ac:11:00:01",
        "0:15:5d:1:2:3",
        "00:15:5D:01:02:03",
        "00:15:5d:01:02:03",
        "1:0:5e:0:0:fb",
        "01-00-5e-00-00-16",
        "01:00:5e:00:00:fb",
        "zz:zz:zz:zz:zz:zz",
        "80:00:00:48:fe:80",  # the InfiniBand slice this file exists to keep out
        # Typo fixtures, and the fragments the scanner extracts from them: a trailing
        # non-hex character ends the match, so `0a:1b:2c:3d:4e:5G` yields `0a:1b:2c:3d:4e:5`.
        "0a:1b:2c:3d:4e:5z",
        "0a:1b:2c:3d:4e:g5",
        "0a:1b:2c:3d:4e:5",
    }

    def test_no_unlisted_mac_shaped_string_appears_in_this_file(self) -> None:
        text = Path(__file__).read_text()
        # MAXIMAL runs only. A naive six-octet pattern matches a sliding window inside the
        # twenty-octet InfiniBand fixture and reports ten "findings" that are all one
        # string -- the same over-matching mistake this file's own subject matter is about.
        # The run must not be adjacent to another hex digit or separator on either side.
        run = re.compile(
            r"(?<![0-9a-fA-Fz:-])"
            r"([0-9a-fA-Fz]{1,3}(?:[:-][0-9a-fA-Fz]{1,3})+[:-]?)"
            r"(?![0-9a-fA-Fz:-])"
        )
        unlisted = []
        for m in run.finditer(text):
            raw = m.group(1)
            octets = [o for o in re.split(r"[:-]", raw) if o]
            if len(octets) < 6:
                continue  # not a MAC at all
            if len(octets) > 6:
                continue  # longer than a MAC: the odd-link-layer fixtures
            if raw in self.PERMITTED or raw.strip(":-") in self.PERMITTED:
                continue
            unlisted.append(raw)
        assert not sorted(set(unlisted)), (
            "MAC-shaped strings not on the permitted list appear in this file:\n  "
            + "\n  ".join(sorted(set(unlisted)))
            + "\n\nIf one is a new invented fixture, add it to PERMITTED. If one is a real "
            "device's address, remove it -- including from any sentence explaining why real "
            "addresses must not appear here, which is how the last three got in."
        )


# ======================================================================================
# 5. ROUND-THREE TESTS
#
# The second review of this branch found six more things, two of them wrong answers on the
# case the script exists to handle. Every test here names the finding it came from.
# ======================================================================================

#: A camera that moved leaves its old address behind. `ip neigh` says which row is current
#: and an earlier version parsed that field off and discarded it, so which address got
#: reported was decided by `sort` collation — and the STALE one won.
LINUX_IP_NEIGH_STALE_AND_LIVE = """\
192.168.1.196 dev eth0 lladdr 0a:1b:2c:3d:4e:5f STALE
192.168.1.50 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE"""

#: The same MAC on two interfaces, both current. Here freshness cannot resolve it and a
#: single answer is a guess, which has to be said rather than printed as a fact.
LINUX_IP_NEIGH_TWO_LIVE_ROWS = """\
192.168.1.196 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
192.168.1.50 dev eth1 lladdr 0a:1b:2c:3d:4e:5f REACHABLE"""

#: Rows that are not on any usable range at all, mixed with one that is.
LINUX_IP_NEIGH_BROADCAST_AND_MULTICAST = """\
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
224.0.0.251 dev eth0 lladdr 01:00:5e:00:00:fb REACHABLE
255.255.255.255 dev eth0 lladdr ff:ff:ff:ff:ff:ff REACHABLE"""


class TestAStaleEntryMustNotOutrankALiveOne:
    """The severest finding of round two, and it lands on the exact case the script's own
    header cites as its reason to exist: a camera on DHCP that keeps moving."""

    def test_the_current_address_is_reported_not_the_stale_one(self) -> None:
        r = run_sh(LINUX_IP_NEIGH_STALE_AND_LIVE, "--subnet", "192.168.1", "--mac", CAMERA_MAC)
        assert r.returncode == 0, both(r)
        assert "Camera at 192.168.1.50" in r.stdout, (
            f"reported the STALE address, or picked by sort collation:\n{r.stdout}"
        )
        assert "192.168.1.196" not in r.stdout

    def test_a_camera_that_moved_counts_once_not_twice(self) -> None:
        """List mode said "2 device(s)" for one camera, which is a wrong number in the
        direction that makes somebody hunt for a camera they do not have."""
        r = run_sh(LINUX_IP_NEIGH_STALE_AND_LIVE, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        count = re.search(r"^  OK (\d+) device\(s\) answered", r.stdout, re.MULTILINE)
        assert count and int(count.group(1)) == 1, r.stdout
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert listed == ["192.168.1.50"], r.stdout

    def test_freshness_resolving_it_does_not_raise_a_caution(self) -> None:
        """Crying wolf on the ordinary case — a camera that moved once — would train an
        operator to ignore the warning that matters."""
        r = run_sh(LINUX_IP_NEIGH_STALE_AND_LIVE, "--subnet", "192.168.1", "--mac", CAMERA_MAC)
        assert "CAUTION" not in both(r), both(r)

    def test_two_equally_current_rows_are_admitted_as_a_guess(self) -> None:
        """When the table cannot say which is current, one address printed alone is a guess
        stated as a fact. Both are named, with the command that clears the stale entry."""
        r = run_sh(LINUX_IP_NEIGH_TWO_LIVE_ROWS, "--subnet", "192.168.1", "--mac", CAMERA_MAC)
        assert r.returncode == 0, both(r)
        out = both(r)
        assert "CAUTION: 2 addresses" in out, out
        assert "192.168.1.196" in out and "192.168.1.50" in out
        assert "ip neigh flush all" in out or "arp -d -a" in out, "no way out is offered"

    def test_a_single_row_never_raises_a_caution(self) -> None:
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1", "--mac", CAMERA_MAC)
        assert "CAUTION" not in both(r)


class TestATypoInAMacIsRefusedNotRedirected:
    """`--mac 0a:1b:2c:3d:4e:5G` had its bad digit STRIPPED, leaving `...4e:5`, which then
    padded to `...4e:05` — a different device, reported as the camera with exit 0 while the
    script echoed back the string the operator typed. The worst shape available: a wrong
    answer that quotes your own input back at you as confirmation."""

    @pytest.mark.parametrize(
        "typo", ["0a:1b:2c:3d:4e:5G", "0a:1b:2c:3d:4e:5z", "0a:1b:2c:3d:4e:g5", "0a:1b:2c:3d:4e:5!"]
    )
    def test_a_non_hex_digit_is_refused(self, typo: str) -> None:
        r = run_sh(LINUX_IP_NEIGH_SHARED_OUI, "--subnet", "192.168.1", "--mac", typo)
        assert r.returncode == 1, both(r)
        assert "is not a MAC address" in both(r)
        assert "Camera at" not in r.stdout, "a typo was resolved to a device"

    def test_both_normalisers_refuse_the_same_typos(self) -> None:
        for typo in ("0a:1b:2c:3d:4e:5G", "0a:1b:2c:3d:4e:5z", "0a:1b:2c:3d:4e:g5"):
            assert sh_norm_mac(typo) == "", typo
            assert ps1_norm_mac(typo) == "", typo


class TestNonDevicesAreDroppedBeforeTheSubnetSplit:
    """Order-of-operations, and getting it wrong was a defect the round-two fix introduced
    rather than inherited: with the non-device filter after the subnet split, a broadcast row
    was not dropped, it was promoted to an "other range" and printed back as
    `./ops/find-camera.sh --subnet 255.255.255` — advice to sweep a range that cannot hold a
    camera."""

    def test_broadcast_and_multicast_never_appear_as_another_range(self) -> None:
        r = run_sh(LINUX_IP_NEIGH_BROADCAST_AND_MULTICAST, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        out = both(r)
        assert "other range" not in out, out
        for impossible in ("--subnet 255.255.255", "--subnet 224.0.0", "--subnet 239.255.255"):
            assert impossible not in out, impossible

    def test_the_one_real_device_is_still_reported(self) -> None:
        r = run_sh(LINUX_IP_NEIGH_BROADCAST_AND_MULTICAST, "--subnet", "192.168.1")
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert listed == [CAMERA_IP], r.stdout

    def test_both_twins_filter_non_devices_before_splitting_by_subnet(self) -> None:
        """Read-only for the .ps1, which had the order right all along — this is what stops
        the two diverging on it again."""
        sh = sh_text()
        assert sh.index("ffffffffffff|01005e*") < sh.index("# ONLY ROWS ON THE SWEPT SUBNET"), (
            "the .sh splits by subnet before dropping non-devices"
        )
        ps1 = ps1_text()
        assert ps1.index("$nm -eq 'ffffffffffff'") < ps1.index('$ip.StartsWith("$Subnet.")'), (
            "the .ps1 splits by subnet before dropping non-devices"
        )


class TestThePs1ReadsTheTableWithTheErrorPreferenceRelaxed:
    """Round two's F1 fix was half a fix. `SweepArpCache` scoped the pings, and `arp -a` two
    lines later was still at top level under `Stop`. Windows `arp -a` exits NON-ZERO on an
    empty cache — precisely the state the "table came back empty" branch exists to report —
    so the one situation with a written explanation could never reach it.

    Source-checked; no PowerShell here."""

    def test_the_read_is_inside_a_scoped_function(self) -> None:
        body = re.search(
            r"^function ReadArpTable \{\n(.*?)^\}$", ps1_text(), re.DOTALL | re.MULTILINE
        )
        assert body, "ops/find-camera.ps1 has no ReadArpTable function"
        assert '$ErrorActionPreference = "Continue"' in body.group(1)
        assert "arp -a" in body.group(1)

    def test_nothing_calls_arp_outside_that_function(self) -> None:
        """The point of the function is that no bare `arp -a` remains under Stop."""
        offenders = []
        inside_func = False
        # The file opens with a `<# … #>` help block, and its PROSE mentions `arp -a`
        # repeatedly. Those lines do not begin with `#`, so a per-line comment test misses
        # them and this check failed on the documentation rather than on any code — a check
        # firing on a description of the thing instead of the thing.
        inside_block_comment = False
        for lineno, line in enumerate(ps1_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("<#"):
                inside_block_comment = True
                continue
            if inside_block_comment:
                if stripped.endswith("#>"):
                    inside_block_comment = False
                continue
            if line.startswith("function ReadArpTable"):
                inside_func = True
                continue
            if inside_func and line.startswith("}"):
                inside_func = False
                continue
            if inside_func or stripped.startswith("#") or stripped.startswith("Say "):
                continue
            if re.search(r"(?<![\w-])arp -a(?![\w-])", line):
                offenders.append(f"{lineno}: {stripped}")
        assert not offenders, "a bare `arp -a` survives outside ReadArpTable:\n  " + "\n  ".join(
            offenders
        )

    def test_the_empty_table_message_matches_the_sh_twin(self) -> None:
        """Round two's F10 fix landed on the .sh only; the .ps1 still asserted the read had
        failed, which is false on an interface that has just come up."""
        assert "which means the read itself failed" not in ps1_text()
        assert "has been resolved yet" in ps1_text()
        assert "has been resolved yet" in sh_text()


class TestTheDefaultRulesCatchEverySpellingTheyClaimTo:
    """A mutation narrowed the MAC rule back to separator-only and the suite stayed green:
    nothing asserted the rule *itself* catches a run-together literal, only that no script
    currently contains one. So the rule was tested by the absence of the defect rather than
    by its own behaviour — and the run-together form is the one this project's own
    documentation tells people to type.

    These feed synthetic lines through the rule's pattern instead of scanning the scripts.
    """

    #: Every spelling a default could be written in. All invented addresses.
    SPELLINGS = [
        '$Mac = "0a:1b:2c:3d:4e:5f"',
        "$Mac = '0a:1b:2c:3d:4e:5f'",
        '$Mac = "0a-1b-2c-3d-4e-5f"',
        "$Mac = '0a-1b-2c-3d-4e-5f'",
        '$Mac = "0a1b2c3d4e5f"',
        "$Mac = '0a1b2c3d4e5f'",
        # The two spellings a reviewer used to defeat the previous rule.
        '$Mac = "0a 1b 2c 3d 4e 5f"',
        "$Mac = '0a.1b.2c.3d.4e.5f'",
        'MAC="0a1b2c3d4e5f"',
        "MAC='0a-1b-2c-3d-4e-5f'",
    ]

    #: Things that are NOT defaults and must not be flagged. The broadcast comparison is
    #: the one that matters: widening the spellings without narrowing to assignment flagged
    #: `if ($nm -eq 'ffffffffffff')`, a constant this code has to contain.
    NOT_DEFAULTS = [
        "if ($nm -eq 'ffffffffffff') { continue }",
        'if ($nm -eq "0a1b2c3d4e5f") { continue }',
        'case "$row_mac" in ffffffffffff|01005e*) continue ;; esac',
        '--mac) MAC="$2"; shift 2 ;;',
        '  [string]$Mac = "",',
        "# a comment mentioning 0a:1b:2c:3d:4e:5f",
    ]

    @staticmethod
    def _rule_flags(line: str) -> bool:
        """Run the rule's own pattern, lifted from the test that enforces it, so the two
        cannot drift apart."""
        source = Path(__file__).read_text()
        m = re.search(r'mac_body = r"([^"]+)"', source)
        assert m, "the MAC rule no longer defines mac_body"
        mac_body = m.group(1)
        assert re.search(
            r'for m in re\.finditer\(rf"""\(\?<!\[=!<>-\]\)=\\s\*\[\'"\]\(\{mac_body\}\)\[\'"\]"""',
            source,
        ), "the MAC rule's assignment pattern changed shape; update this transliteration"
        return bool(re.search(rf"""(?<![=!<>-])=\s*['"]({mac_body})['"]""", line))

    @pytest.mark.parametrize("line", SPELLINGS)
    def test_every_spelling_of_a_default_is_caught(self, line: str) -> None:
        assert self._rule_flags(line), f"the rule does not catch {line!r}"

    @pytest.mark.parametrize("line", NOT_DEFAULTS)
    def test_a_comparison_or_a_parameter_is_not_a_default(self, line: str) -> None:
        assert not self._rule_flags(line), f"the rule wrongly flags {line!r}"


# ======================================================================================
# 6. THE .ps1, EXECUTED
#
# Every claim about `ops/find-camera.ps1` above this line is an expression pin — a string
# read out of the source — because no PowerShell was available. Three consecutive review
# rounds found the same structural fault as a result: one twin executed, the other asserted,
# and the pins protecting the un-run twin defeatable ten distinct ways. A fourth round of
# pins would not have settled it.
#
# PowerShell 7.4.6 is installed now (`shutil.which("pwsh")` finds it; the binary lives
# under /opt/pwsh and is symlinked onto PATH, and this comment named the unlinked path
# until a reviewer pointed out nobody could follow it), so the tests below RUN the .ps1
# the same captured `arp -a` output the .sh gets. They skip rather than fail where pwsh is
# absent, so the suite still passes on a host without it — but the skip is loud, because a
# silently-skipped test is how the .ps1 went three rounds unexecuted.
# ======================================================================================

#: The escapes PowerShell resolves to a control character inside a double-quoted string.
#: `\`n`, `\`r` and `\`t` are deliberate line breaks and are the ONLY three left out.
#:
#: `\`0` and `\`e` were in the allowed set at first, on the reasoning that they were
#: "intended" like `\`n`. They are not: NUL truncates the line for anything reading the
#: stream, and ESC starts a terminal control sequence that can swallow the text after it or
#: repaint the screen. A reviewer defeated the rule with `\`e` in `ops/push-camera.ps1` and
#: it survived every check. Three characters are legitimate in a message; every other escape
#: in one is a mistake.
PS1_CONTROL_ESCAPES = {
    "a": "BEL",
    "b": "backspace",
    "f": "form feed",
    "v": "vertical tab",
    "0": "NUL, which truncates the line",
    "e": "ESC, which starts a terminal control sequence",
}


class TestNoOutputStringIsMangledByABacktick:
    """PowerShell's escape character inside a double-quoted string is the backtick, so
    `Say "`arp -a` does not ..."` prints a bell character and `rp -a`. That shipped: the test
    beside it asserted a *different* string was present and passed while the sentence it sat
    next to was unreadable.

    Static, and over every `.ps1` in `ops/`, because the executed check can only reach the
    lines a fixture happens to trigger — and most of these lines are advice printed on a
    failure path no fixture reaches."""

    PS1_SCRIPTS = [p for p in ALL_FOUR_SCRIPTS if p.suffix == ".ps1"]

    @staticmethod
    def _double_quoted_strings(text: str) -> list[tuple[int, str]]:
        """Every double-quoted string on a non-comment line, with its line number."""
        found: list[tuple[int, str]] = []
        for lineno, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for m in re.finditer(r'"((?:[^"`]|`.)*)"', line):
                found.append((lineno, m.group(1)))
        return found

    def test_there_are_scripts_to_check(self) -> None:
        """`PS1_SCRIPTS` is derived by suffix; if the derivation breaks, every test below
        passes over an empty list."""
        assert len(self.PS1_SCRIPTS) == 2, self.PS1_SCRIPTS
        for script in self.PS1_SCRIPTS:
            assert script.is_file(), script

    @pytest.mark.parametrize("script", PS1_SCRIPTS, ids=lambda p: p.name)
    def test_the_strings_were_actually_found(self, script: Path) -> None:
        """A regex that matches nothing makes the check below vacuous."""
        strings = self._double_quoted_strings(script.read_text())
        assert len(strings) > 20, f"{script.name}: only {len(strings)} strings matched"

    @pytest.mark.parametrize("script", PS1_SCRIPTS, ids=lambda p: p.name)
    def test_no_string_resolves_to_a_control_character(self, script: Path) -> None:
        offenders = []
        for lineno, body in self._double_quoted_strings(script.read_text()):
            for m in re.finditer(r"`(.)", body):
                if m.group(1) in PS1_CONTROL_ESCAPES:
                    offenders.append(
                        f"{script.name}:{lineno}: `{m.group(1)} is "
                        f"{PS1_CONTROL_ESCAPES[m.group(1)]}, not a literal backtick "
                        f'— in "{body}"'
                    )
        assert not offenders, (
            "a backtick in a double-quoted PowerShell string is an escape, so these lines "
            "print a control character and lose the text after it:\n  " + "\n  ".join(offenders)
        )

    def test_the_rule_catches_the_line_that_shipped(self) -> None:
        """The rule is only worth having if it fires on the real defect."""
        shipped = 'Say "`arp -a` does not say which is current."'
        offenders = [
            m.group(1)
            for _, body in self._double_quoted_strings(shipped)
            for m in re.finditer(r"`(.)", body)
            if m.group(1) in PS1_CONTROL_ESCAPES
        ]
        assert offenders == ["a"], offenders

    def test_deliberate_line_breaks_are_not_flagged(self) -> None:
        """`$table -split "`r?`n"` is how the ARP table is read. A rule that flagged that
        could only be made to pass by breaking the parser, so the rule is run against that
        exact line and must find nothing."""
        real_line = '  $lines = $table -split "`r?`n"'
        assert real_line.strip() in ps1_text(), (
            "this fixture no longer matches the file it protects"
        )
        offenders = [
            m.group(1)
            for _, body in self._double_quoted_strings(real_line)
            for m in re.finditer(r"`(.)", body)
            if m.group(1) in PS1_CONTROL_ESCAPES
        ]
        assert not offenders, offenders


LOCAL_SETUP = REPO / "docs/LOCAL-SETUP.md"


class TestTheSetupDocDoesNotDriftFromTheSuite:
    """`docs/LOCAL-SETUP.md` quotes this file's test count as evidence of how much of the
    operator scripts is really executed. That number has been wrong twice — it said 106 when
    the file had 151, and the row beside it claimed every mutation a reviewer aimed at the
    script was killed while three of them survived.

    A number in prose that nothing checks is a number that drifts, and this whole repository
    exists downstream of one wrong number being believed. So the doc is read and compared
    with the real collection, not with a hand-maintained constant."""

    @staticmethod
    def _quoted_counts() -> tuple[int, int]:
        text = LOCAL_SETUP.read_text()
        m = re.search(r"test_find_camera_twins\.py`: (\d+) tests, (\d+) assertions", text)
        assert m, (
            "docs/LOCAL-SETUP.md no longer quotes this file's counts in the expected shape. "
            "If the sentence moved, move this test with it — do not delete the guard."
        )
        return int(m.group(1)), int(m.group(2))

    def test_the_quoted_test_count_is_the_real_one(self) -> None:
        quoted, _ = self._quoted_counts()
        r = subprocess.run(
            [
                "python3",
                "-m",
                "pytest",
                str(Path(__file__).resolve()),
                "--collect-only",
                "-q",
            ],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=str(REPO / "backend"),
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )
        assert r.returncode == 0, r.stdout + r.stderr
        m = re.search(r"^(\d+) tests collected", r.stdout, re.MULTILINE)
        assert m, r.stdout[-2000:]
        real = int(m.group(1))
        assert quoted == real, (
            f"docs/LOCAL-SETUP.md says {quoted} tests; pytest collects {real}. "
            "Update the doc — the count is quoted there as evidence."
        )

    def test_the_quoted_assertion_count_is_the_real_one(self) -> None:
        _, quoted = self._quoted_counts()
        real = len(re.findall(r"^\s+assert\b", Path(__file__).read_text(), re.MULTILINE))
        assert quoted == real, (
            f"docs/LOCAL-SETUP.md says {quoted} assertions; this file has {real}."
        )

    def test_the_doc_no_longer_says_the_ps1_cannot_be_run(self) -> None:
        """It could not be, for three rounds. It can now, and a doc that still says
        otherwise tells the next person not to bother trying."""
        text = LOCAL_SETUP.read_text()
        assert "find-camera.ps1` cannot be run here at all" not in text, (
            "the doc still claims the .ps1 cannot be executed; it is executed by "
            "TestThePs1Executed under pwsh"
        )

    #: Words that mark a passage as retracting the claim rather than making it.
    RETRACTION = ("was false", "were false", "claimed", "no longer", "survived", "not true")

    #: The banned CLAIM, not one wording of it. The first version matched only the literal
    #: "every mutation ... killed", so the identical claim reworded -- "All mutations aimed
    #: at it were killed", "all twelve were killed" -- walked straight past it (round five,
    #: B3b). A passage makes the claim when it holds the word "mutation(s)", a universal
    #: quantifier (every / all / each / both), and "killed" -- in either order, because the
    #: quantifier may sit beside "mutation" ("every mutation ... killed") or beside "killed"
    #: ("mutations ... all twelve were killed").
    MENTIONS_MUTATION = re.compile(r"\bmutations?\b", re.IGNORECASE)
    SAYS_KILLED = re.compile(r"\bkilled\b", re.IGNORECASE)
    UNIVERSAL = re.compile(r"\b(?:every|all|each|both)\b", re.IGNORECASE)

    #: What lifts the ban besides a retraction: a mutation result is only worth quoting
    #: pinned to WHEN it was measured. A passage that names both its round and a head (a
    #: commit-ish hex token) is a pinned record, not a standing claim -- exactly the rule
    #: the same table cell already states in prose.
    NAMES_ROUND = re.compile(
        r"\bround\s+(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b",
        re.IGNORECASE,
    )
    NAMES_HEAD = re.compile(r"\b[0-9a-f]{7,40}\b", re.IGNORECASE)

    @classmethod
    def _unretracted_claims(cls, text: str) -> list[str]:
        """PASSAGES, NOT LINES was half the fix (round four); matching the CLAIM and not one
        wording is the other half (round five).

        The line-scanning first version exempted any line containing "was false".
        `docs/LOCAL-SETUP.md` is a Markdown table, so the whole row -- the claim and an
        unrelated retraction together -- is ONE line, and the exemption swallowed the very
        claim it guarded. Splitting into passages fixed that. But the matcher still keyed on
        the one spelling "every mutation ... killed", so the same claim reworded survived
        (B3b). It now fires on the claim however it is spelled, and is lifted only by a
        retraction or by a round-and-head pin.

        A guard that cannot fire on the claim it guards is the shape this repository keeps
        removing; pinning the property rather than a wording is what stops the next paraphrase.
        """
        # A passage ends at `. `, a newline, or a table cell boundary `|`. Splitting on all
        # three means a retraction -- or a pin -- in a NEIGHBOURING cell no longer excuses a
        # claim here: the round and the head must sit in the same passage as the claim.
        out = []
        for part in re.split(r"(?<=\.)\s|\n|\|", text):
            if not (
                cls.MENTIONS_MUTATION.search(part)
                and cls.SAYS_KILLED.search(part)
                and cls.UNIVERSAL.search(part)
            ):
                continue
            if any(w in part.lower() for w in cls.RETRACTION):
                continue
            if cls.NAMES_ROUND.search(part) and cls.NAMES_HEAD.search(part):
                continue
            out.append(part.strip()[:200])
        return out

    def test_the_doc_does_not_claim_every_mutation_was_killed(self) -> None:
        """The claim was false when written: M3, M4 and M5 survived round three, and six
        more survived round four. A blanket 'every mutation is killed' cannot be true of a
        file under active review, so the shape of the sentence is banned, not one wording."""
        offenders = self._unretracted_claims(LOCAL_SETUP.read_text())
        assert not offenders, (
            "docs/LOCAL-SETUP.md claims every mutation is killed:\n  " + "\n  ".join(offenders)
        )

    @pytest.mark.parametrize(
        "claim",
        [
            "every mutation an independent reviewer aimed at it is killed",
            "Every mutation aimed at it was killed.",
            "EVERY MUTATION the reviewer wrote had been killed",
            "every mutation are killed",
            # B3b (round five): the same claim reworded off "every mutation", which the
            # spelling-matcher let through and which is why the rule now matches meaning.
            "All mutations aimed at it were killed.",
            "Twelve behavioural mutations were run and all twelve were killed by exit code.",
            "each mutation the reviewer aimed at it was killed",
        ],
    )
    def test_the_rule_fires_on_the_claim_however_it_is_spelled(self, claim: str) -> None:
        """Case, verb, tense AND quantifier all varied, because the first version was
        case-sensitive and keyed on the literal word "every", so a capitalised sentence and
        then a reworded one each walked straight past it."""
        assert self._unretracted_claims(claim), claim

    @pytest.mark.parametrize(
        "claim",
        [
            "At `677e767`, in round four, all twelve mutations were killed by exit code.",
            "Round six at head cb81ef8: every mutation aimed at it was killed.",
        ],
    )
    def test_the_rule_does_not_fire_on_a_claim_pinned_to_a_round_and_head(self, claim: str) -> None:
        """A mutation result IS worth quoting when it names when it was measured. A passage
        that carries both its round and a head is a pinned record, not a standing claim --
        the rule the same table cell states in prose -- and this is what lets the fixed
        `docs/LOCAL-SETUP.md` sentence stand while an unpinned paraphrase does not."""
        assert self._unretracted_claims(claim) == [], claim

    def test_the_rule_fires_when_a_row_holds_the_claim_and_an_unrelated_retraction(
        self,
    ) -> None:
        """The exact configuration that defeated it: one line, one table row, the claim in
        one cell and the word "false" in another."""
        row = (
            "| `ops/find-camera.sh` | **partly.** 163 tests, and every mutation an "
            "independent reviewer aimed at it is killed | a different claim was false | n/a |"
        )
        assert self._unretracted_claims(row), (
            "a claim beside an unrelated retraction was exempted again"
        )

    def test_the_rule_does_not_fire_on_the_retraction_itself(self) -> None:
        """The doc has to be able to SAY the claim was made and was false. A rule that
        banned that too could only be satisfied by deleting the correction."""
        for retraction in (
            'An earlier version claimed "every mutation an independent reviewer aimed at it '
            'is killed". That was false when written.',
            "The row said every mutation was killed; three had survived.",
            "It is not true that every mutation was killed.",
        ):
            assert self._unretracted_claims(retraction) == [], retraction

    def test_the_real_doc_still_carries_the_correction(self) -> None:
        """Not just an absence of the claim. Without this, a future edit could satisfy every
        test above by deleting the paragraph that records the false claim."""
        text = LOCAL_SETUP.read_text()
        assert "every mutation" in text.lower(), (
            "the correction naming the false claim has gone, and the rule above would then "
            "pass on a document that says nothing about it at all"
        )


PWSH = shutil.which("pwsh")

#: Windows `arp -a`, with two addresses carrying one hardware address — a camera that moved.
#: Windows has no freshness column (Type is `dynamic`/`static`, which says nothing about
#: currency), so on this platform any duplicate is a genuine tie.
WINDOWS_ARP_A_MOVED_CAMERA = """\
Interface: 192.168.1.10 --- 0xf
  Internet Address      Physical Address      Type
  192.168.1.196         0a-1b-2c-3d-4e-5f     dynamic
  192.168.1.50          0a-1b-2c-3d-4e-5f     dynamic"""


def run_ps1(
    table: str, *args: str, host_ip: str | None = HOST_IP
) -> subprocess.CompletedProcess[str]:
    """Run the real ops/find-camera.ps1 under pwsh against a fixed ARP table."""
    assert PWSH, "run_ps1 called without pwsh"
    env = dict(os.environ, SACK_FAKE_ARP_TABLE=table)
    if host_ip is None:
        env.pop("SACK_FAKE_HOST_IP", None)
    else:
        env["SACK_FAKE_HOST_IP"] = host_ip
    return subprocess.run(
        [PWSH, "-NoLogo", "-NonInteractive", "-File", str(PS1), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
    )


@pytest.mark.skipif(not PWSH, reason="pwsh not installed: the .ps1 cannot be executed here")
class TestThePs1Executed:
    """The same behaviours the .sh is tested for, run against the .ps1 itself."""

    def test_it_parses(self) -> None:
        """A syntax error in this file would otherwise reach a Windows operator unread —
        there is no `bash -n` equivalent and three review rounds never ran it."""
        r = subprocess.run(
            [
                PWSH,
                "-NoLogo",
                "-NonInteractive",
                "-Command",
                "$e = $null; "
                f"[void][System.Management.Automation.Language.Parser]::ParseFile('{PS1}', "
                "[ref]$null, [ref]$e); if ($e) { $e | ForEach-Object { $_.Message }; exit 1 }",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert r.returncode == 0, r.stdout + r.stderr

    def test_list_mode_lists_only_the_swept_subnet(self) -> None:
        r = run_ps1(WINDOWS_ARP_A, "-Subnet", "192.168.1")
        assert r.returncode == 0, r.stdout + r.stderr
        listed = re.findall(r"^  OK (\d{1,3}(?:\.\d{1,3}){3})\s", r.stdout, re.MULTILINE)
        assert sorted(listed) == ["192.168.1.1", CAMERA_IP], r.stdout
        assert "224.0.0.22" not in r.stdout and "192.168.1.255" not in r.stdout

    def test_a_camera_that_moved_counts_once(self) -> None:
        """G1's .ps1 half. Round three fixed this on the .sh only, and a reviewer
        transliterated the .ps1 loop to show it still reported two devices for one camera."""
        r = run_ps1(WINDOWS_ARP_A_MOVED_CAMERA, "-Subnet", "192.168.1")
        assert r.returncode == 0, r.stdout + r.stderr
        count = re.search(r"^  OK (\d+) device\(s\) answered", r.stdout, re.MULTILINE)
        assert count and int(count.group(1)) == 1, r.stdout

    def test_two_addresses_for_one_mac_are_admitted_as_a_guess(self) -> None:
        """Windows `arp -a` never says which entry is current, so a duplicate is always a
        tie here — and a tie printed as a single answer is a guess stated as a fact."""
        r = run_ps1(WINDOWS_ARP_A_MOVED_CAMERA, "-Subnet", "192.168.1", "-Mac", CAMERA_MAC)
        assert r.returncode == 0, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert "CAUTION: 2 addresses" in out, out
        assert "192.168.1.196" in out and "192.168.1.50" in out
        assert "arp -d" in out, "no way out is offered"

    def test_the_caution_block_is_readable_and_not_mangled_by_an_escape(self) -> None:
        """The line above this one asserted `"arp -d" in out` and passed while the sentence
        beside it rendered as an invisible bell character followed by `rp -a` — PowerShell
        treats a backtick inside a double-quoted string as an escape, and `` `a `` is BEL.

        So this reads the block itself: every line of it, no control characters, and the
        command names intact. Asserting that one nearby string is present is exactly how the
        mangled line survived being written and reviewed."""
        r = run_ps1(WINDOWS_ARP_A_MOVED_CAMERA, "-Subnet", "192.168.1", "-Mac", CAMERA_MAC)
        assert r.returncode == 0, r.stdout + r.stderr
        out = r.stdout + r.stderr
        control = sorted({ch for ch in out if ord(ch) < 32 and ch not in "\n\r\t"})
        assert not control, (
            "the output carries control characters "
            f"{[hex(ord(c)) for c in control]} — a backtick escape in a double-quoted "
            "string, most likely `a (BEL). Rendered:\n" + repr(out)
        )
        start = out.find("CAUTION: 2 addresses")
        assert start != -1, out
        block = out[start:]
        assert "arp -a does not say which is current" in block, (
            "the sentence naming the command that cannot tell them apart is missing or "
            "mangled:\n" + repr(block[:400])
        )
        assert "arp -d" in block, "no way out is offered"

    def test_a_typo_in_a_mac_is_refused(self) -> None:
        r = run_ps1(WINDOWS_ARP_A, "-Subnet", "192.168.1", "-Mac", "0a:1b:2c:3d:4e:5G")
        assert r.returncode == 1, r.stdout + r.stderr
        assert "is not a MAC address" in r.stdout + r.stderr
        assert "Camera at" not in r.stdout

    def test_an_empty_mac_is_refused_not_treated_as_list_mode(self) -> None:
        r = run_ps1(WINDOWS_ARP_A, "-Subnet", "192.168.1", "-Mac", "")
        assert r.returncode == 1, r.stdout + r.stderr
        assert "empty value" in r.stdout + r.stderr
        assert "device(s) answered" not in r.stdout

    def test_failures_reach_stderr(self) -> None:
        """`.\\ops\\find-camera.ps1 > cameras.txt` must not swallow the reason. Asserted by
        reading the streams, not by grepping the source for `[Console]::Error`."""
        r = run_ps1("Interface: 192.168.1.10 --- 0xf", "-Subnet", "192.168.1")
        assert r.returncode == 1
        assert r.stderr.strip(), "a failure wrote nothing to stderr"

    def test_the_sweep_survives_a_failing_native_command(self) -> None:
        """The claim three rounds could not test. `$ErrorActionPreference = "Stop"` is set at
        the top of the file and the sweep pings 254 addresses most of which do not answer.

        Measured on pwsh 7.4.6: `$PSNativeCommandUseErrorActionPreference` defaults to
        **False**, so a failing native command does NOT terminate by default — the earlier
        claim that this file was "dead on arrival on any modern PowerShell" was wrong, and is
        corrected in the file's own comment. But the preference is settable, and a profile or
        a CI runner may set it, in which case an unscoped sweep dies on the first unanswered
        address. So the scoping is still right; it is a hardening, not a rescue."""
        script = f'''
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
$env:SACK_FAKE_ARP_TABLE = @"
{WINDOWS_ARP_A}
"@
& "{PS1}" -Subnet 192.168.1
if ($LASTEXITCODE -ne 0) {{ exit $LASTEXITCODE }}
'''
        r = subprocess.run(
            [PWSH, "-NoLogo", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert r.returncode == 0, (
            "the script died with the native-exit preference on:\n" + r.stdout + r.stderr
        )
        assert CAMERA_IP in r.stdout, r.stdout


@pytest.mark.skipif(not PWSH, reason="pwsh not installed: NormMac cannot be executed here")
class TestNormMacExecutedAgainstTheShellTwin:
    """The transliteration above stands in for `NormMac`. Now the real one runs, against the
    real `norm_mac`, on the same inputs — which is the only way to know the stand-in was
    honest."""

    SPELLINGS = [
        "0a:1b:2c:3d:4e:5f",
        "0A-1B-2C-3D-4E-5F",
        "0a1b2c3d4e5f",
        "0A1B2C3D4E5F",
        "0:15:5d:1:2:3",
        "1:0:5e:0:0:fb",
        "ff:ff:ff:ff:ff:ff",
        "3c:84:6a:11:22:33",
        "0a:1b:2c:3d:4e:5f:",
        ":0a:1b:2c:3d:4e:5f",
        "0a::1b:2c:3d:4e:5f",
        "not-a-mac",
        "",
        "aa:bb",
        "0a:1b:2c",
        "0a:1b:2c:3d:4e",
        "0a:1b:2c:3d:4e:5f:6a",
        "0aa:1b:2c:3d:4e:5f",
        "0a:1b:2c:3d:4e:5G",
        "zz:zz:zz:zz:zz:zz",
    ]

    @staticmethod
    def _real_ps1_norm_mac(values: list[str]) -> dict[str, str]:
        body = re.search(
            r"^function NormMac\(\$value\) \{\n(.*?)^\}$", ps1_text(), re.DOTALL | re.MULTILINE
        )
        assert body, "ops/find-camera.ps1 has no NormMac function"
        args = ",".join("'" + v.replace("'", "''") + "'" for v in values)
        script = (
            "function NormMac($value) {\n" + body.group(1) + "}\n"
            f'foreach ($v in @({args})) {{ "$v`t$(NormMac $v)" }}'
        )
        r = subprocess.run(
            [PWSH, "-NoLogo", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        out: dict[str, str] = {}
        for line in r.stdout.splitlines():
            if "\t" in line:
                k, _, v = line.partition("\t")
                out[k] = v
        return out

    def test_the_real_normalisers_agree_on_every_spelling(self) -> None:
        real = self._real_ps1_norm_mac(self.SPELLINGS)
        mismatches = []
        for spelling in self.SPELLINGS:
            got_ps1 = real.get(spelling, "<missing>")
            got_sh = sh_norm_mac(spelling)
            if got_ps1 != got_sh:
                mismatches.append(f"{spelling!r}: ps1={got_ps1!r} sh={got_sh!r}")
        assert not mismatches, "the twins disagree:\n  " + "\n  ".join(mismatches)

    def test_the_transliteration_matched_the_real_thing(self) -> None:
        """If this fails, every earlier conclusion drawn from `ps1_norm_mac` is suspect."""
        real = self._real_ps1_norm_mac(self.SPELLINGS)
        mismatches = [
            f"{s!r}: real={real.get(s)!r} transliteration={ps1_norm_mac(s)!r}"
            for s in self.SPELLINGS
            if real.get(s, "<missing>") != ps1_norm_mac(s)
        ]
        assert not mismatches, (
            "the Python stand-in for NormMac does not match PowerShell:\n  "
            + "\n  ".join(mismatches)
        )

    @pytest.mark.parametrize("spelling", ["0a 1b 2c 3d 4e 5f", "0a.1b.2c.3d.4e.5f"])
    def test_the_spellings_that_defeated_the_rule_are_real(self, spelling: str) -> None:
        """A reviewer defeated the default-MAC rule with a space-separated literal. This
        confirms `NormMac` really does accept those forms, so the rule has to know them —
        the rule was narrower than the code it guards."""
        real = self._real_ps1_norm_mac([spelling])
        assert real[spelling] == "0a1b2c3d4e5f", real


#: One device, on 192.168.1, for the derivation tests below. Deliberately NOT on the same
#: range as every candidate address used here — a fixture where the derived range and the
#: device's range always agree cannot tell a working derivation from one that ignores the
#: derived value entirely.
ONE_DEVICE_ON_192_168_1 = "192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE"
ONE_DEVICE_ON_192_168_1_WINDOWS = """\
Interface: 192.168.1.10 --- 0xf
  Internet Address      Physical Address      Type
  192.168.1.108         0a-1b-2c-3d-4e-5f     dynamic"""


class TestNoScriptDefaultsToARangeEither:
    """`SUBNET="192.168.137"` shipped in both twins, and `TestNoScriptDefaultsToAHostAtAll`
    let it through on purpose. Its docstring said so:

        Deliberately narrow: SUBNET and CAMERA_USER keep their defaults. Sweeping the
        wrong subnet costs a second attempt ...

    That reasoning is wrong and this class exists because it was written down. Sweeping the
    wrong range does not cost a second attempt — it prints *"Nothing answered on
    192.168.137.1-254"*, which an operator reads as "the camera is not working", not as "I
    should pass a different flag". 192.168.137.x is what Windows Internet Connection Sharing
    hands out, i.e. the range the script was written on with one camera plugged into a
    laptop: one site's network, in everybody else's copy, producing a confident wrong answer.

    `CAMERA_USER="admin"` is genuinely different and keeps its default: it is the factory
    username on nearly every CCTV camera, it is not a secret, and a wrong one produces an
    authentication failure that says so rather than a silent empty result."""

    SUBNET_ASSIGN = re.compile(r"""(?<![=!<>-])=\s*['"](\d{1,3}\.\d{1,3}\.\d{1,3})['"]""")

    @pytest.mark.parametrize("path", ALL_FOUR_SCRIPTS, ids=lambda p: p.name)
    def test_no_three_octet_range_is_assigned_as_a_default(self, path: Path) -> None:
        """Any assignment of a bare three-octet prefix to anything, outside comments. Not
        scoped to a variable named SUBNET: the rule that missed this one was scoped, and
        the hole was exactly the width of its scope."""
        offenders = []
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("<#"):
                continue
            for m in self.SUBNET_ASSIGN.finditer(line):
                offenders.append(f"{path.name}:{lineno}: {m.group(1)}")
        assert not offenders, (
            "a three-octet range is assigned as a default:\n  "
            + "\n  ".join(offenders)
            + "\nThere must be no default range. Derive it from this machine, or refuse — "
            "a wrong range reports every camera in the world as missing."
        )

    def test_the_rule_catches_the_default_that_shipped(self) -> None:
        """The rule is only worth having if it fires on the real line."""
        for shipped in ('SUBNET="192.168.137"', '  [string]$Subnet = "192.168.137",'):
            assert self.SUBNET_ASSIGN.search(shipped), shipped

    def test_the_rule_does_not_fire_on_an_argument_or_a_full_address(self) -> None:
        """`--subnet) SUBNET="$2"` is the parser taking what the operator typed, which is
        the opposite of a default. A four-octet literal is a host address and is covered by
        the host rule, not this one."""
        for benign in (
            '        --subnet) SUBNET="$2"; SUBNET_SOURCE="given"; shift 2 ;;',
            'CAMERA_IP="192.168.1.108"',
            '  [string]$Subnet = "",',
        ):
            assert not self.SUBNET_ASSIGN.search(benign), benign

    @pytest.mark.parametrize("path", ALL_FOUR_SCRIPTS, ids=lambda p: p.name)
    def test_the_scan_actually_reads_lines(self, path: Path) -> None:
        """A rule over an empty line list passes."""
        lines = [
            ln
            for ln in path.read_text().splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        assert len(lines) > 40, f"{path.name}: only {len(lines)} executable lines seen"


class TestTheRangeToSweepIsDerivedNotGuessed:
    """Executed, on both twins. The whole point of removing the default is the behaviour
    that replaces it, and asserting that `SUBNET=""` appears in the file says nothing about
    what happens next."""

    # -------------------------------------------------------------- the .sh twin
    def test_sh_one_address_derives_that_range_and_says_so(self) -> None:
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.42")
        assert r.returncode == 0, both(r)
        out = both(r)
        assert (
            "No --subnet given, so sweeping the range this machine is on: 192.168.1.1-254" in out
        ), out
        assert "1 device(s) answered on 192.168.1" in out, out

    def test_sh_derives_the_range_it_was_given_not_a_fixed_one(self) -> None:
        """The fixture's device is on 192.168.1; this run's machine is on 10.9.8. If the
        derivation were ignored and a constant used, the assertion below would still find a
        192.168.1 device — so the check is that the SWEPT range followed the machine."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="10.9.8.7")
        assert r.returncode == 1, both(r)
        out = both(r)
        assert "sweeping the range this machine is on: 10.9.8.1-254" in out, out
        assert "Nothing answered on 10.9.8.1-254" in out, out
        assert "1 device(s) answered" not in out, "it swept a range it was not on"

    def test_sh_two_ranges_is_a_refusal_that_names_both(self) -> None:
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.42 10.0.0.7")
        assert r.returncode == 1, both(r)
        out = both(r)
        assert "This machine is on 2 ranges" in out, out
        assert "--subnet 192.168.1" in out and "--subnet 10.0.0" in out, out
        assert "device(s) answered" not in out, "it picked one and swept it"

    def test_sh_two_addresses_on_one_range_is_not_a_question(self) -> None:
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.42,192.168.1.43")
        assert r.returncode == 0, both(r)
        assert "This machine is on" not in both(r), both(r)
        assert "1 device(s) answered on 192.168.1" in both(r)

    @pytest.mark.parametrize(
        "address",
        ["127.0.0.1", "169.254.10.5", "0.0.0.0", "224.0.0.22", "255.255.255.255"],
    )
    def test_sh_an_unsweepable_address_is_not_a_range(self, address: str) -> None:
        """127.x is not a range a camera is on and 169.254.x means DHCP never answered.
        Both were accepted at first and `127.0.0.1-254` was swept with a straight face."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip=address)
        assert r.returncode == 1, both(r)
        assert "no ordinary IPv4 address" in both(r), both(r)

    @pytest.mark.parametrize("subnet", ["220.5.5", "223.5.5"])
    def test_sh_a_public_address_near_the_multicast_boundary_is_allowed(self, subnet: str) -> None:
        """A routable, allocated address whose first octet is 220-223 sits INSIDE the
        `2[2-5][0-9]` pattern, so only the inner `-lt 224` guard in sweepable_address lets it
        through. `24.x` -- the value this test carried before -- never matches that pattern,
        so it was allowed with the guard and without it: right answer and wrong answer the
        same value, and the GD1 mutant passed. Replacing the clause with a bare `return 1`
        (GD1) refuses a healthy server on 223.5.5.5 with 'no ordinary IPv4 address', exit 1,
        on a healthy network -- the confident-wrong-answer shape 1561c18 exists to remove."""
        r = run_sh(f"{subnet}.9 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE", host_ip=f"{subnet}.5")
        assert r.returncode == 0, both(r)
        assert f"1 device(s) answered on {subnet}" in both(r), both(r)

    def test_sh_no_address_advice_names_a_reader_that_is_installed(self) -> None:
        """F7. The no-address refusal chose its follow-up advice with `if have ip ... else
        ifconfig`, so on a host with neither `ip` nor `ifconfig` -- where `hostname -I` was
        the reader that got this far -- it told the operator to run `ifconfig`, which is not
        installed. On such a host the advice must name the reader that exists, not one that
        does not."""
        if shutil.which("ip") or shutil.which("ifconfig"):
            pytest.skip("host has ip or ifconfig; the hostname-only advice path is not reached")
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="127.0.0.1")
        out = both(r)
        assert "no ordinary IPv4 address" in out, out
        assert "ifconfig" not in out, "advice named ifconfig, which is not installed here:\n" + out
        assert "hostname -I" in out, out

    def test_sh_loopback_beside_a_real_address_does_not_become_a_question(self) -> None:
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="127.0.0.1 192.168.1.42")
        assert r.returncode == 0, both(r)
        assert "This machine is on" not in both(r), both(r)

    def test_sh_an_explicit_subnet_beats_the_derivation(self) -> None:
        r = run_sh(ONE_DEVICE_ON_192_168_1, "--subnet", "192.168.1", host_ip="10.0.0.7")
        assert r.returncode == 0, both(r)
        out = both(r)
        assert "No --subnet given" not in out, "the derivation ran anyway"
        assert "1 device(s) answered on 192.168.1" in out, out

    def test_sh_an_empty_subnet_is_a_refusal_not_a_derivation(self) -> None:
        """`--subnet "$CAMERA_SUBNET"` with that variable unset. Falling through to the
        derivation would sweep a range the operator did not ask for and did not see."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, "--subnet", "", host_ip="192.168.1.42")
        assert r.returncode == 1, both(r)
        assert "--subnet was given an empty value" in both(r), both(r)
        assert "device(s) answered" not in both(r)

    def test_sh_nothing_answered_reads_differently_when_the_range_was_derived(self) -> None:
        """Two failures that look identical and have opposite remedies: a range you named
        may be the wrong range, and a range taken off this machine is certainly the right
        one. Telling the second operator to re-check a number they never typed wastes the
        trip."""
        table = "10.0.0.9 dev eth0 lladdr aa:bb:cc:dd:ee:ff REACHABLE"
        derived = both(run_sh(table, host_ip="192.168.1.42"))
        given = both(run_sh(table, "--subnet", "192.168.1", host_ip="192.168.1.42"))
        assert "came from this machine" in derived, derived
        assert "You named that range" not in derived, derived
        assert "You named that range" in given, given
        assert "came from this machine" not in given, given

    def test_sh_the_hook_is_not_the_normal_path(self) -> None:
        """With SACK_FAKE_HOST_IP unset the script must consult the real machine. On this
        host that means either a real derivation or an honest refusal — never the fixture
        address, which is what a hook that had leaked into the default would produce."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip=None)
        out = both(r)
        assert "SACK_FAKE_HOST_IP is set" not in out, out
        assert "192.168.1.42" not in out, (
            "the test address appeared with the hook unset, so it is not only a hook"
        )

    def test_sh_no_way_to_look_is_not_reported_as_nothing_to_find(self) -> None:
        """The branch a mutation proved nothing reached. "This machine has no IPv4 address"
        and "I have no tool to read its addresses" are different answers with different
        remedies, and reporting the second as the first is a claim with no evidence behind
        it — this very host is the example: it has an address and reaches the internet, and
        has neither `ip` nor `ifconfig`.

        Reached by running the script with a PATH that holds everything it needs EXCEPT the
        three address readers. That is the only way in: on this host `hostname` exists, so
        `have_address_reader` is satisfied and the branch is otherwise unreachable."""
        needed = [
            "bash",
            "uname",
            "sed",
            "grep",
            "tr",
            "sort",
            "awk",
            "cut",
            "head",
            "seq",
            "cat",
        ]
        withheld = ["ip", "ifconfig", "hostname"]
        with tempfile.TemporaryDirectory() as tmp:
            binn = Path(tmp) / "bin"
            binn.mkdir()
            missing = []
            for tool in needed:
                found = shutil.which(tool)
                if found is None:
                    missing.append(tool)
                else:
                    (binn / tool).symlink_to(found)
            assert not missing, f"cannot build the sandbox PATH, absent: {missing}"
            for tool in withheld:
                assert not (binn / tool).exists(), tool
            env = dict(
                os.environ,
                PATH=str(binn),
                SACK_FAKE_ARP_TABLE=ONE_DEVICE_ON_192_168_1,
            )
            env.pop("SACK_FAKE_HOST_IP", None)
            r = subprocess.run(
                [str(shutil.which("bash") or "bash"), str(SH)],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )
        out = r.stdout + r.stderr
        assert r.returncode == 1, out
        assert "cannot" in out and "which range it is on" in out, out
        assert "no ordinary IPv4 address" not in out, (
            "a missing tool was reported as a missing address:\n" + out
        )
        assert "not the same as having no address" in out, out

    def test_sh_the_sandbox_path_really_withholds_the_readers(self) -> None:
        """If the sandbox above silently still had `hostname` on PATH, that test would pass
        by taking the ordinary derivation and never reaching the branch at all. So the
        negative case is asserted too: with one reader put back, the same run derives."""
        needed = [
            "bash",
            "uname",
            "sed",
            "grep",
            "tr",
            "sort",
            "awk",
            "cut",
            "head",
            "seq",
            "cat",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            binn = Path(tmp) / "bin"
            binn.mkdir()
            for tool in [*needed, "hostname"]:
                found = shutil.which(tool)
                if found:
                    (binn / tool).symlink_to(found)
            assert (binn / "hostname").exists(), "hostname is absent; this test cannot run"
            env = dict(os.environ, PATH=str(binn), SACK_FAKE_ARP_TABLE=ONE_DEVICE_ON_192_168_1)
            env.pop("SACK_FAKE_HOST_IP", None)
            r = subprocess.run(
                [str(shutil.which("bash") or "bash"), str(SH)],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )
        out = r.stdout + r.stderr
        assert "which range it is on" not in out or "cannot" not in out, (
            "the no-reader branch fired with a reader present:\n" + out
        )

    def test_sh_the_hook_announces_itself_on_both_streams(self) -> None:
        """A run redirected with `> cameras.txt` must not hide the fact that the range did
        not come from this machine. The ARP hook already does this; so must this one."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.42")
        assert "SACK_FAKE_HOST_IP is set" in r.stdout, r.stdout
        assert "SACK_FAKE_HOST_IP is set" in r.stderr, r.stderr

    def test_sh_a_range_the_machine_is_not_on_still_reports_other_ranges(self) -> None:
        """The derivation must not swallow the existing "there are devices, just not here"
        hint — that hint is the most useful thing on this path."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="10.9.8.7")
        assert r.returncode == 1
        assert "other range" in both(r), both(r)
        assert "--subnet 192.168.1" in both(r), both(r)

    # ------------------------------------------------------------- the .ps1 twin
    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_one_address_derives_that_range_and_says_so(self) -> None:
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip="192.168.1.42")
        assert r.returncode == 0, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert (
            "No -Subnet given, so sweeping the range this machine is on: 192.168.1.1-254" in out
        ), out
        assert "1 device(s) answered on 192.168.1" in out, out

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_a_single_candidate_is_a_range_not_its_first_character(self) -> None:
        """`return @($x)` unrolls on the way out of a PowerShell function, so a
        single-element array arrives as a string and `$candidates[0]` is its first
        CHARACTER. That turned 192.168.1 into "1" and swept "1.1-254". The file's own .NOTES
        block documents this exact trap and the code fell into it anyway, which is why this
        is asserted on the swept range rather than on the count."""
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip="192.168.1.42")
        out = r.stdout + r.stderr
        assert re.search(r"sweeping the range this machine is on: 192\.168\.1\.1-254", out), out
        assert "on: 1.1-254" not in out, "the array unrolled and a character was indexed"

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_two_ranges_is_a_refusal_that_names_both(self) -> None:
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip="192.168.1.42 10.0.0.7")
        assert r.returncode == 1, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert "This machine is on 2 ranges" in out, out
        assert "-Subnet 192.168.1" in out and "-Subnet 10.0.0" in out, out
        assert "device(s) answered" not in out, "it picked one and swept it"

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    @pytest.mark.parametrize(
        "address", ["127.0.0.1", "169.254.10.5", "0.0.0.0", "224.0.0.22", "255.255.255.255"]
    )
    def test_ps1_an_unsweepable_address_is_not_a_range(self, address: str) -> None:
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip=address)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "No ordinary IPv4 address" in r.stdout + r.stderr, r.stdout + r.stderr

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    @pytest.mark.parametrize("subnet", ["220.5.5", "223.5.5"])
    def test_ps1_a_public_address_near_the_multicast_boundary_is_allowed(self, subnet: str) -> None:
        """The .ps1 twin of F2. SweepableAddress refuses `$first -ge 224`; widening it to
        `-ge 220` (GD7) refuses the routable 220-223 space, and no fixture caught it -- the
        rejecting direction (224.x, above) was tested and the accepting direction was not.
        This exercises the accepting direction and kills GD7."""
        table = (
            f"Interface: {subnet}.10 --- 0xf\n"
            "  Internet Address      Physical Address      Type\n"
            f"  {subnet}.9         0a-1b-2c-3d-4e-5f     dynamic"
        )
        r = run_ps1(table, host_ip=f"{subnet}.5")
        out = r.stdout + r.stderr
        assert r.returncode == 0, out
        assert f"1 device(s) answered on {subnet}" in out, out

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_an_explicit_subnet_beats_the_derivation(self) -> None:
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, "-Subnet", "192.168.1", host_ip="10.0.0.7")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "No -Subnet given" not in r.stdout + r.stderr
        assert "1 device(s) answered on 192.168.1" in r.stdout + r.stderr

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_nothing_answered_reads_differently_when_derived(self) -> None:
        table = """Interface: 10.0.0.5 --- 0xf
  10.0.0.9              aa-bb-cc-dd-ee-ff     dynamic"""
        derived = run_ps1(table, host_ip="192.168.1.42")
        given = run_ps1(table, "-Subnet", "192.168.1", host_ip="192.168.1.42")
        d, g = derived.stdout + derived.stderr, given.stdout + given.stderr
        assert "came from this machine" in d, d
        assert "You named that range" in g, g
        assert "You named that range" not in d and "came from this machine" not in g

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_an_empty_subnet_is_a_refusal_not_a_derivation(self) -> None:
        """`-Subnet "$env:CAMERA_SUBNET"` with that variable unset. The .sh twin already
        refused an empty --subnet; the .ps1 could not, because `-not $Subnet` cannot tell ""
        from absent, so it fell through and swept a range the operator never saw named. It
        asks `$PSBoundParameters` now. This is the pair's second empty-value asymmetry — the
        first was `--mac ""` — and both were found the same way, by trying it."""
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, "-Subnet", "", host_ip="192.168.1.42")
        assert r.returncode == 1, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert "-Subnet was given an empty value" in out, out
        assert "device(s) answered" not in out, "it derived a range instead of refusing"

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_both_twins_refuse_an_empty_range_the_same_way(self) -> None:
        """The property, not the wording: giving the flag with nothing after it is a refusal
        on both, and neither sweeps."""
        sh = run_sh(ONE_DEVICE_ON_192_168_1, "--subnet", "", host_ip="192.168.1.42")
        ps = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, "-Subnet", "", host_ip="192.168.1.42")
        assert sh.returncode == 1 and ps.returncode == 1, (both(sh), ps.stdout + ps.stderr)
        for out in (both(sh), ps.stdout + ps.stderr):
            assert "empty value" in out, out
            assert "device(s) answered" not in out, out

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_the_hook_is_not_the_normal_path(self) -> None:
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip=None)
        out = r.stdout + r.stderr
        assert "SACK_FAKE_HOST_IP is set" not in out, out
        assert "192.168.1.42" not in out, out

    # -------------------------------------------------------------- both twins
    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_both_twins_refuse_the_same_ambiguity(self) -> None:
        """They read addresses by different means — `ip`/`hostname`/`ifconfig` on one side,
        .NET on the other — so agreeing here is a real result, not a tautology. The .sh had
        no reader on this host at first, so it refused to derive anything while the .ps1
        derived happily: one platform tested, the other assumed."""
        sh = both(run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.42 10.0.0.7"))
        ps = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip="192.168.1.42 10.0.0.7")
        ps_out = ps.stdout + ps.stderr
        assert "This machine is on 2 ranges" in sh and "This machine is on 2 ranges" in ps_out
        for r in ("192.168.1", "10.0.0"):
            assert r in sh and r in ps_out


#: Three rows with three distinct hardware addresses, so "every row prints row 0's MAC" and
#: "each row prints its own" are different outputs. With one row they are the same output.
WINDOWS_ARP_A_THREE_DEVICES = """\
Interface: 192.168.1.10 --- 0xf
  Internet Address      Physical Address      Type
  192.168.1.1           3c-84-6a-11-22-33     dynamic
  192.168.1.77          bc-ad-28-99-88-77     dynamic
  192.168.1.108         0a-1b-2c-3d-4e-5f     dynamic"""

#: The .ps1's four output lines, written out in full. A substring of the right answer is not
#: the right answer: `assert f"@{ip}:554" in out` passes with the port changed, the user
#: emptied or the path wrong, and nine of fifteen surviving mutations in an earlier round of
#: this PR had precisely that shape.
PS1_EXPECTED_LINES = (
    "  Web page   http://{ip}",
    "  RTSP       rtsp://admin:<password>@{ip}:554/video/live?channel=1&subtype=1",
    "  Relay it   .\\ops\\push-camera.ps1 -CameraIp {ip}",
)


@pytest.mark.skipif(not PWSH, reason="pwsh not installed: the .ps1 cannot be executed here")
class TestThePs1OutputIsAssertedInFullNotDescribed:
    """Every line the .ps1 prints for a camera, asserted as written, against the running
    script. The .sh twin has had this since round two; the .ps1 never did.

    `EXPECTED_RTSP_LINE` and the whole-line discipline around it were written for the .sh and
    fed only to `run_sh`. A reviewer then changed the .ps1's port to 5544, emptied its camera
    user, turned http into https, gave PrettyMac a trailing colon, flipped the default
    sub-stream to the main stream, and made every row print row 0's MAC. **All six survived.**
    The .ps1 was being RUN and what it PRINTED was still only described -- round three's
    defect one level down, which is how the reviewer put it."""

    @staticmethod
    def _row_blocks(out: str) -> dict[str, str]:
        """The output split into one block per listed address."""
        parts = re.split(r"^  OK (?=\d{1,3}(?:\.\d{1,3}){3}\s)", out, flags=re.MULTILINE)[1:]
        blocks = {}
        for part in parts:
            m = re.match(r"(\d{1,3}(?:\.\d{1,3}){3})", part)
            if m:
                blocks[m.group(1)] = part
        return blocks

    def test_the_fixture_really_has_three_distinct_macs(self) -> None:
        """Guards the fixture, not the code. With two rows sharing a MAC the dedup would
        collapse them and the row-confusion test below would have nothing to detect."""
        macs = re.findall(r"([0-9a-f]{2}(?:-[0-9a-f]{2}){5})", WINDOWS_ARP_A_THREE_DEVICES)
        assert len(macs) == 3 and len(set(macs)) == 3, macs

    def test_the_blocks_were_actually_found(self) -> None:
        """A splitter that matches nothing makes every assertion below vacuous."""
        r = run_ps1(WINDOWS_ARP_A_THREE_DEVICES, "-Subnet", "192.168.1")
        assert r.returncode == 0, r.stdout + r.stderr
        blocks = self._row_blocks(r.stdout)
        assert sorted(blocks) == ["192.168.1.1", "192.168.1.108", "192.168.1.77"], r.stdout

    def test_every_row_carries_all_three_lines_complete(self) -> None:
        """Kills the port, the camera user, the scheme and the stream path in one test,
        because each is a character inside a line that is asserted whole."""
        r = run_ps1(WINDOWS_ARP_A_THREE_DEVICES, "-Subnet", "192.168.1")
        assert r.returncode == 0, r.stdout + r.stderr
        blocks = self._row_blocks(r.stdout)
        assert blocks, r.stdout
        for ip, block in blocks.items():
            for template in PS1_EXPECTED_LINES:
                expected = template.format(ip=ip)
                assert expected in block, (
                    f"the line for {ip} is not present as written.\nexpected: {expected!r}"
                    f"\nblock:\n{block}"
                )

    def test_each_row_reports_its_own_address_and_not_another_rows(self) -> None:
        """A mutation made every row print row 0's URLs. Three rows all naming the first
        address is a confidently wrong answer: you dial the wrong camera."""
        r = run_ps1(WINDOWS_ARP_A_THREE_DEVICES, "-Subnet", "192.168.1")
        blocks = self._row_blocks(r.stdout)
        assert len(blocks) == 3, r.stdout
        for ip, block in blocks.items():
            for other in set(blocks) - {ip}:
                # ANCHORED ON THE LINE END, because one address is a prefix of another:
                # `http://192.168.1.1` is a substring of `http://192.168.1.108`, and the
                # unanchored form of this assertion failed on correct output.
                assert not re.search(rf"http://{re.escape(other)}$", block, re.MULTILINE), (
                    f"the block for {ip} also prints {other}'s web page"
                )

    def test_each_row_reports_its_own_hardware_address(self) -> None:
        """The mutation the reviewer found: `$allRows[0].Mac` for every row. It satisfied a
        test that only asked whether *a* MAC was printed, and it means the operator matches
        the label on one camera against the row of another."""
        r = run_ps1(WINDOWS_ARP_A_THREE_DEVICES, "-Subnet", "192.168.1")
        expected = {
            "192.168.1.1": "3c:84:6a:11:22:33",
            "192.168.1.77": "bc:ad:28:99:88:77",
            "192.168.1.108": "0a:1b:2c:3d:4e:5f",
        }
        for ip, mac in expected.items():
            assert f"  OK {ip}   ({mac})" in r.stdout, (
                f"{ip} is not shown with its own hardware address as written; got:\n{r.stdout}"
            )

    def test_the_pretty_mac_has_no_trailing_separator(self) -> None:
        """`(.{2})(?!$)` versus `(.{2})` is one lookahead, and without it every address
        prints as `0a:1b:2c:3d:4e:5f:` -- which is not a MAC, shown as fact."""
        r = run_ps1(WINDOWS_ARP_A_THREE_DEVICES, "-Subnet", "192.168.1")
        offenders = re.findall(r"\(([0-9a-f:]+:)\)", r.stdout)
        assert not offenders, f"a printed MAC ends in a separator: {offenders}"
        assert "(0a:1b:2c:3d:4e:5f)" in r.stdout, r.stdout

    def test_select_mode_prints_the_same_three_lines_complete(self) -> None:
        r = run_ps1(WINDOWS_ARP_A_THREE_DEVICES, "-Subnet", "192.168.1", "-Mac", CAMERA_MAC)
        assert r.returncode == 0, r.stdout + r.stderr
        for template in PS1_EXPECTED_LINES:
            assert template.format(ip=CAMERA_IP) in r.stdout, (
                f"select mode: {template.format(ip=CAMERA_IP)!r} missing from:\n{r.stdout}"
            )

    def test_the_two_twins_print_the_same_rtsp_line_for_the_same_camera(self) -> None:
        """Both files claim in their own headers to print the same thing. The port, the
        user, the scheme and the stream path are four places for them to drift, and a
        Windows operator reading a different URL from a Linux one is a support call nobody
        can reproduce. The relay line differs by design -- different script, different flag
        spelling -- so it is compared with that one substitution applied."""
        sh = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        ps = run_ps1(WINDOWS_ARP_A_THREE_DEVICES, "-Subnet", "192.168.1")
        assert sh.returncode == 0 and ps.returncode == 0
        line = EXPECTED_RTSP_LINE.format(ip=CAMERA_IP)
        assert line in sh.stdout, sh.stdout
        assert f"  {line}" in ps.stdout or line in ps.stdout, (
            f"the .ps1 prints a different RTSP line.\nsh: {line!r}\nps1:\n{ps.stdout}"
        )


#: THREE addresses for one hardware address, not two. With the two-row fixture the printed
#: count and the hard-coded literal `2` are the same value, so a mutation replacing the count
#: with `2` survived on both twins -- the minimal-fixture case, where the right answer and
#: the wrong answer coincide.
LINUX_IP_NEIGH_MOVED_TWICE = """\
192.168.1.196 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
192.168.1.50 dev eth0 lladdr 0a:1b:2c:3d:4e:5f STALE
192.168.1.7 dev eth0 lladdr 0a:1b:2c:3d:4e:5f STALE"""

WINDOWS_ARP_A_MOVED_TWICE = """\
Interface: 192.168.1.10 --- 0xf
  Internet Address      Physical Address      Type
  192.168.1.196         0a-1b-2c-3d-4e-5f     dynamic
  192.168.1.50          0a-1b-2c-3d-4e-5f     dynamic
  192.168.1.7           0a-1b-2c-3d-4e-5f     dynamic"""


class TestTheAmbiguityCountIsCountedNotAsserted:
    """A camera that has moved leaves its old address in the ARP table, and the tool says so
    rather than guessing silently. The number in that warning is the part that was never
    checked: hard-coding `2` survived on both twins, because the only tie fixture had two
    rows.

    On Windows every duplicate is a tie -- `arp -a` never marks an entry current -- so all
    three rows tie there. On Linux `ip neigh` gives REACHABLE/STALE, so one row is fresher
    and the .sh resolves it instead of warning. Those are different behaviours by design,
    and both are asserted here rather than assumed."""

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_counts_three_tied_addresses_as_three(self) -> None:
        r = run_ps1(WINDOWS_ARP_A_MOVED_TWICE, "-Subnet", "192.168.1", "-Mac", CAMERA_MAC)
        assert r.returncode == 0, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert "CAUTION: 3 addresses" in out, (
            "the tie count is not the number of tied rows:\n" + out
        )
        for addr in ("192.168.1.196", "192.168.1.50", "192.168.1.7"):
            assert addr in out, f"{addr} is tied and was not listed:\n{out}"

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_still_counts_two_as_two(self) -> None:
        """Both arities, so neither number can be the hard-coded one."""
        r = run_ps1(WINDOWS_ARP_A_MOVED_CAMERA, "-Subnet", "192.168.1", "-Mac", CAMERA_MAC)
        assert "CAUTION: 2 addresses" in r.stdout + r.stderr, r.stdout + r.stderr

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_collapses_three_rows_to_one_device(self) -> None:
        r = run_ps1(WINDOWS_ARP_A_MOVED_TWICE, "-Subnet", "192.168.1")
        assert r.returncode == 0, r.stdout + r.stderr
        count = re.search(r"^  OK (\d+) device\(s\) answered", r.stdout, re.MULTILINE)
        assert count and int(count.group(1)) == 1, r.stdout

    def test_sh_prefers_the_reachable_row_and_does_not_warn(self) -> None:
        """The .sh has a real freshness signal and uses it, so three rows with one REACHABLE
        is NOT a tie: it picks the live one and stays quiet. A warning here would be noise,
        and printing a STALE address would be the wrong answer."""
        r = run_sh(LINUX_IP_NEIGH_MOVED_TWICE, "--subnet", "192.168.1", "--mac", CAMERA_MAC)
        assert r.returncode == 0, both(r)
        out = both(r)
        assert "Camera at 192.168.1.196" in out, out
        assert "CAUTION" not in out, (
            "the .sh warned about a tie it had the evidence to resolve:\n" + out
        )

    def test_sh_warns_when_the_freshness_signal_cannot_break_the_tie(self) -> None:
        """All three STALE. Now the .sh has nothing to choose on either, and must say so with
        the right number -- which is where the hard-coded `2` was found."""
        table = LINUX_IP_NEIGH_MOVED_TWICE.replace("REACHABLE", "STALE")
        r = run_sh(table, "--subnet", "192.168.1", "--mac", CAMERA_MAC)
        assert r.returncode == 0, both(r)
        out = both(r)
        assert "CAUTION: 3 addresses" in out, out
        for addr in ("192.168.1.196", "192.168.1.50", "192.168.1.7"):
            assert addr in out, f"{addr} is tied and was not listed:\n{out}"

    def test_the_two_fixtures_really_differ_in_freshness(self) -> None:
        """Guards the fixtures. If both said STALE the two tests above would be one test, and
        the freshness behaviour would be untested in either direction."""
        assert "REACHABLE" in LINUX_IP_NEIGH_MOVED_TWICE
        assert "REACHABLE" not in LINUX_IP_NEIGH_MOVED_TWICE.replace("REACHABLE", "STALE")
        assert LINUX_IP_NEIGH_MOVED_TWICE.count("0a:1b:2c:3d:4e:5f") == 3


class TestHostSubnetsFiltersEachKindOfAddress:
    """F1 and F4. `host_subnets` (`.sh`) and `HostSubnets` (`.ps1`) derive the range to sweep
    from this machine's own addresses, dropping the ones a camera cannot be on. Two filters
    do the work -- an octet-range check and a sweepability check -- and before this round the
    octet check was pinned on neither twin:

      * `.sh`  `valid_ipv4 "$a"`  -- removing it (GD3) swept a bogus range and survived.
      * `.ps1` shape-only regex   -- it accepted 192.168.1.999 where the .sh refused it
                                     (GD6), so the twins disagreed under a green suite.

    The `.ps1` now range-checks octets like the `.sh`, and both filters are pinned here,
    individually and together. The emptiness guard the `.sh` also carried was an equivalent
    mutant -- `valid_ipv4 ""` already refuses the empty string -- and is gone rather than
    given a test that could not fail."""

    def test_sh_an_out_of_range_octet_host_address_is_refused(self) -> None:
        """GD3 / F1 (.sh). 192.168.1.999 is not an address; deriving 192.168.1 from it and
        sweeping is a confident wrong answer. `valid_ipv4` refuses it -- delete that guard
        and the script sweeps 192.168.1 and reports a device that was never there."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.999")
        assert r.returncode == 1, both(r)
        assert "no ordinary IPv4 address" in both(r), both(r)
        assert "device(s) answered" not in both(r), both(r)

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_an_out_of_range_octet_host_address_is_refused(self) -> None:
        """GD6 / F1 (.ps1). Before ValidIPv4 the .ps1 accepted 192.168.1.999, derived
        192.168.1 and reported `1 device(s) answered on 192.168.1`, exit 0 -- while the .sh
        refused the same input. It now refuses it too, so the twins agree."""
        r = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip="192.168.1.999")
        out = r.stdout + r.stderr
        assert r.returncode == 1, out
        assert "No ordinary IPv4 address" in out, out
        assert "device(s) answered" not in out, out

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_the_twins_agree_that_an_out_of_range_octet_is_no_range(self) -> None:
        """F1's thesis made executable: the pair must agree on the same invalid input. Both
        refuse 192.168.1.999; neither derives a range from it."""
        sh = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.999")
        ps = run_ps1(ONE_DEVICE_ON_192_168_1_WINDOWS, host_ip="192.168.1.999")
        assert sh.returncode == 1, both(sh)
        assert ps.returncode == 1, ps.stdout + ps.stderr

    def test_sh_out_of_range_and_unsweepable_addresses_are_dropped_together(self) -> None:
        """F4, jointly. One valid address, one out-of-range octet on a DIFFERENT prefix, and
        one multicast address, fed at once. Only the valid one names a range: the script
        derives exactly 192.168.1 and sweeps it. Dropping `valid_ipv4` would admit 10.0.0.999
        as a second range; dropping `sweepable_address` would admit 224.0.0.5 as a second
        range -- either turns the single derivation into a two-range refusal, so this one
        fixture kills both guard removals at once."""
        r = run_sh(ONE_DEVICE_ON_192_168_1, host_ip="192.168.1.42, 10.0.0.999, 224.0.0.5")
        assert r.returncode == 0, both(r)
        out = both(r)
        assert "1 device(s) answered on 192.168.1" in out, out
        assert "This machine is on" not in out, out


class TestTheAvailableAddressReaderIsReallyUsed:
    """`have hostname` is the reader that works on this host -- there is no `ip` and no
    `ifconfig` here -- and removing it from the .sh survived every test, because every
    derivation test goes through the SACK_FAKE_HOST_IP hook instead. A reader nothing
    exercises is a reader that can be deleted by accident.

    The name says AVAILABLE, not EACH, on purpose: only `hostname` can be exercised here,
    so this class covers `hostname` and the no-reader control, and nothing else. The `ip`
    and `ifconfig` readers cannot be exercised on this host because neither binary is
    installed (`_run_with_only(("ip",))` would find nothing to symlink) -- their deletion
    is an uncovered mutation, disclosed here and in the round-five review as R3 and R4
    rather than pretended-covered by a name that overclaims."""

    #: Everything the script needs that is not an address reader.
    SUPPORT = (
        "bash",
        "uname",
        "sed",
        "grep",
        "tr",
        "sort",
        "awk",
        "cut",
        "head",
        "seq",
        "cat",
    )

    @classmethod
    def _run_with_only(cls, readers: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        """Run the .sh with a PATH holding the support tools plus exactly `readers`."""
        with tempfile.TemporaryDirectory() as tmp:
            binn = Path(tmp) / "bin"
            binn.mkdir()
            for tool in (*cls.SUPPORT, *readers):
                found = shutil.which(tool)
                if found:
                    (binn / tool).symlink_to(found)
            for tool in ("ip", "ifconfig", "hostname"):
                if tool not in readers:
                    assert not (binn / tool).exists(), f"{tool} leaked into the sandbox"
            env = dict(os.environ, PATH=str(binn), SACK_FAKE_ARP_TABLE=ONE_DEVICE_ON_192_168_1)
            env.pop("SACK_FAKE_HOST_IP", None)
            return subprocess.run(
                [str(shutil.which("bash") or "bash"), str(SH)],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )

    def test_hostname_alone_is_enough_to_derive_a_range(self) -> None:
        """`hostname -I` is a real reader with a real code path, and this is the only test
        that goes through it. Whatever this machine's ranges are, the script must either
        derive one or list several -- never claim it has no address."""
        assert shutil.which("hostname"), "hostname is absent; this test cannot run"
        r = self._run_with_only(("hostname",))
        out = r.stdout + r.stderr
        assert "no ordinary IPv4 address" not in out, (
            "hostname -I was available and the script said it had no address:\n" + out
        )
        assert "which range it is on" not in out, (
            "hostname -I was available and the script said it had no way to look:\n" + out
        )
        assert re.search(
            r"(sweeping the range this machine is on|This machine is on \d+ ranges)", out
        ), out

    def test_with_no_reader_at_all_it_says_it_cannot_look(self) -> None:
        """The control for the test above: same sandbox, readers withheld. Without this, the
        first test could pass because the sandbox never withheld anything."""
        r = self._run_with_only(())
        out = r.stdout + r.stderr
        assert r.returncode == 1, out
        assert "which range it is on" in out, out
        assert "no ordinary IPv4 address" not in out, out


class TestTheSweptRangeIsMatchedWholeNotByPrefix:
    """G9, executed on both twins. `192.168.1.` is a string prefix of `192.168.10.5`, so a
    prefix compare without the trailing dot admits a device from a completely different
    range into the count -- and then reports it under the heading "N device(s) answered on
    192.168.1". A wrong answer with nothing surfacing it.

    Both twins are correct today. Neither had an executed fixture that could tell: dropping
    the dot from the .sh's `case "$SUBNET".*` survived every test, and the .ps1's equivalent
    was held only by a source-reading pin."""

    #: A device on 192.168.10 while 192.168.1 is swept. `.10` rather than `.2` because the
    #: defect is specifically a decimal prefix collision, and 192.168.2.x would not collide.
    LINUX_NEIGHBOURING_RANGE = """\
192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
192.168.10.5 dev eth0 lladdr 3c:84:6a:11:22:33 REACHABLE"""

    WINDOWS_NEIGHBOURING_RANGE = """\
Interface: 192.168.1.10 --- 0xf
  Internet Address      Physical Address      Type
  192.168.1.108         0a-1b-2c-3d-4e-5f     dynamic
  192.168.10.5          3c-84-6a-11-22-33     dynamic"""

    def test_the_fixture_addresses_really_do_collide_as_strings(self) -> None:
        """If they did not, this whole class would pass without exercising anything."""
        assert "192.168.10.5".startswith("192.168.1")
        assert not "192.168.10.5".startswith("192.168.1.")

    def test_sh_excludes_the_neighbouring_range_from_the_count(self) -> None:
        r = run_sh(self.LINUX_NEIGHBOURING_RANGE, "--subnet", "192.168.1")
        assert r.returncode == 0, both(r)
        out = both(r)
        assert "1 device(s) answered on 192.168.1" in out, out
        assert "192.168.10.5" not in re.sub(r"--subnet 192\.168\.10\b", "", out), (
            "a device on 192.168.10 was listed under a 192.168.1 sweep:\n" + out
        )

    def test_sh_offers_the_neighbouring_range_rather_than_hiding_it(self) -> None:
        """Excluded from the count is not the same as thrown away. "there are devices, just
        not here" is the most useful thing this script can say."""
        r = run_sh(self.LINUX_NEIGHBOURING_RANGE, "--subnet", "192.168.1")
        assert "--subnet 192.168.10" in both(r), both(r)

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_excludes_the_neighbouring_range_from_the_count(self) -> None:
        r = run_ps1(self.WINDOWS_NEIGHBOURING_RANGE, "-Subnet", "192.168.1")
        assert r.returncode == 0, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert "1 device(s) answered on 192.168.1" in out, out
        assert "192.168.10.5" not in re.sub(r"-Subnet 192\.168\.10\b", "", out), (
            "a device on 192.168.10 was listed under a 192.168.1 sweep:\n" + out
        )

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_offers_other_ranges_when_nothing_at_all_answered(self) -> None:
        """The .sh printed the other-subnet hint on the nothing-answered path and the .ps1
        did not — measured by a reviewer, and it is the case where the hint matters most:
        the operator has an empty list and the answer is sitting in `$otherSubnets`. Removing
        the call again survived every test, so it is asserted here.

        Compounds with the range default that used to exist: on Windows the operator got
        `Nothing answered on 192.168.137.1-254` and nothing else."""
        table = """Interface: 10.0.0.5 --- 0xf
  Internet Address      Physical Address      Type
  10.0.0.9              0a-1b-2c-3d-4e-5f     dynamic"""
        r = run_ps1(table, "-Subnet", "192.168.1")
        assert r.returncode == 1, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert "Nothing answered on 192.168.1.1-254" in out, out
        assert "other range" in out, (
            "nothing answered on the swept range, devices exist on another, and the .ps1 "
            "did not say so:\n" + out
        )
        assert "-Subnet 10.0.0" in out, out

    def test_sh_offers_other_ranges_when_nothing_at_all_answered(self) -> None:
        """The twin of the above, so the pair cannot drift back apart silently."""
        r = run_sh("10.0.0.9 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE", "--subnet", "192.168.1")
        assert r.returncode == 1, both(r)
        out = both(r)
        assert "Nothing answered on 192.168.1.1-254" in out, out
        assert "other range" in out, out
        assert "--subnet 10.0.0" in out, out

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_offers_the_neighbouring_range_rather_than_hiding_it(self) -> None:
        r = run_ps1(self.WINDOWS_NEIGHBOURING_RANGE, "-Subnet", "192.168.1")
        assert "-Subnet 192.168.10" in r.stdout + r.stderr, r.stdout + r.stderr

    def test_sh_select_mode_does_not_find_a_camera_on_the_neighbouring_range(self) -> None:
        """The worse half. In select mode a prefix match would return the OTHER range's
        device as "the camera", with exit 0 and a full set of URLs for it."""
        r = run_sh(
            self.LINUX_NEIGHBOURING_RANGE, "--subnet", "192.168.1", "--mac", "3c:84:6a:11:22:33"
        )
        assert r.returncode == 1, both(r)
        assert "192.168.10.5" not in re.sub(r"--subnet 192\.168\.10\b", "", both(r)), both(r)

    @pytest.mark.skipif(not PWSH, reason="pwsh not installed")
    def test_ps1_select_mode_does_not_find_a_camera_on_the_neighbouring_range(self) -> None:
        r = run_ps1(
            self.WINDOWS_NEIGHBOURING_RANGE, "-Subnet", "192.168.1", "-Mac", "3c:84:6a:11:22:33"
        )
        assert r.returncode == 1, r.stdout + r.stderr
        out = r.stdout + r.stderr
        assert "Camera at" not in out, out
