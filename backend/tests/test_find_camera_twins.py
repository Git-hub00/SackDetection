"""ops/find-camera.sh and ops/find-camera.ps1 are twins, and one of them cannot be run here.

FS-1102. Two things are checked, and they are different in kind:

1.  The .sh is EXECUTED, through the SACK_FAKE_ARP_TABLE hook, against captured real output
    of `ip neigh` (Linux), `arp -an` (macOS) and `arp -a` (Windows). Its list mode, its
    select mode and both of its not-found paths are driven and their text asserted. This is
    the real script, not a copy of it.

2.  The .ps1 cannot be executed -- no PowerShell here -- so its MAC normaliser is lifted
    out and run as a transliteration, and the rest is compared against the .sh
    structurally. That is weaker and is labelled weaker. Anything asserted about the .ps1
    by reading its source says only "this line exists", which is exactly the check-a-
    description-of-the-thing shape this repository keeps finding defects in. The
    normaliser is the part where the two could silently disagree about a real address, so
    that one is run.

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
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SH = REPO / "ops/find-camera.sh"
PS1 = REPO / "ops/find-camera.ps1"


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

#: A camera whose address ends .255. On a /23 or a /16 that is an ordinary host address, not
#: a broadcast. Filtering by address rather than by MAC hid it completely.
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


def run_sh(table: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the real ops/find-camera.sh against a fixed ARP table."""
    env = dict(os.environ, SACK_FAKE_ARP_TABLE=table)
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

    @pytest.mark.parametrize("path", [SH, PS1])
    def test_no_mac_shaped_literal_is_assigned_as_a_default_anywhere(self, path: Path) -> None:
        """The narrow assertions above pass if the default moves to a different line. This
        one looks for the SHAPE -- six hex octets in a string literal -- outside comments,
        so relocating the defect does not get past it."""
        offenders = []
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("<#"):
                continue
            for m in re.finditer(r'"([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})"', line):
                offenders.append(f"{path.name}:{lineno}: {m.group(1)}")
        assert not offenders, (
            "A MAC-address literal appears in executable code:\n  "
            + "\n  ".join(offenders)
            + "\nExample MACs belong in comments and help text. A MAC in code is a default."
        )

    @pytest.mark.parametrize("path", [SH, PS1])
    def test_no_routable_ip_is_assigned_as_a_default(self, path: Path) -> None:
        """Same reasoning for addresses. A default that is a real public address points
        every copy of the tool at one installation's server."""
        allowed_prefixes = ("192.168.", "10.", "172.16.", "127.", "0.")
        doc_ranges = ("192.0.2.", "198.51.100.", "203.0.113.")
        offenders = []
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("<#"):
                continue
            for m in re.finditer(r'"(\d{1,3}(?:\.\d{1,3}){2,3})"', line):
                addr = m.group(1)
                if addr.startswith(allowed_prefixes) or addr.startswith(doc_ranges):
                    continue
                offenders.append(f"{path.name}:{lineno}: {addr}")
        assert not offenders, (
            "A routable IP literal appears in executable code:\n  " + "\n  ".join(offenders)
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
        """"Not found" alone cannot be acted on. Knowing the sweep itself worked is what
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
    assert "$parts.Count -ne 6" in src
    assert "-replace '[^0-9a-f]', ''" in src
    assert ".PadLeft(2, '0')" in src
    assert "$flat.Length -ne 12" in src

    if not value:
        return ""
    lower = value.lower()
    if re.search(r"[:-]", lower):
        parts = re.split(r"[:-]", lower)
        if len(parts) != 6:
            return ""
        out = ""
        for p in parts:
            hexpart = re.sub(r"[^0-9a-f]", "", p)
            if not 1 <= len(hexpart) <= 2:
                return ""
            out += hexpart.rjust(2, "0")
        return out
    flat = re.sub(r"[^0-9a-f]", "", lower)
    return flat if len(flat) == 12 else ""


def sh_norm_mac(value: str) -> str:
    """Run the .sh's own norm_mac by sourcing the script's function region."""
    body = re.search(r"^norm_mac\(\) \{\n(.*?)^\}$", sh_text(), re.DOTALL | re.MULTILINE)
    assert body, "ops/find-camera.sh has no norm_mac function"
    script = f"norm_mac() {{\n{body.group(1)}}}\nnorm_mac \"$1\"\n"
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

    @pytest.mark.parametrize("spelling", ["not-a-mac", "", "aa:bb", "0a:1b:2c:3d:4e:5f:6a"])
    def test_neither_invents_twelve_digits_out_of_something_that_is_not_a_mac(
        self, spelling: str
    ) -> None:
        """The .sh returns a short string and the .ps1 returns "": different values, same
        consequence, because both callers test for length 12. What must never happen is
        either of them returning twelve digits for a non-MAC."""
        assert len(sh_norm_mac(spelling)) != 12
        assert len(ps1_norm_mac(spelling)) != 12


class TestTheTwoScriptsOfferTheSameThings:
    """Read-only comparisons. These say "both files contain this", which is weaker than
    running them -- but the .ps1 cannot be run here, and a path list that exists in one
    script and not the other is a real way for a Windows operator to be told less."""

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
        at. The .sh guards it; the .ps1 must too."""
        t = ps1_text()
        assert t.index("$env:SACK_FAKE_ARP_TABLE") < t.index("1..254 | ForEach-Object")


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

    def test_a_success_writes_nothing_to_stderr(self) -> None:
        r = run_sh(LINUX_IP_NEIGH, "--subnet", "192.168.1")
        assert r.returncode == 0
        assert not r.stderr.strip(), f"a successful run wrote to stderr: {r.stderr!r}"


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
        """.255 is only a broadcast on a /24. On a /23 or a /16 it is a host, and a camera
        was sitting on one. Filtering by address made the script hide the thing it exists
        to find, and report "Nothing answered" -- which reads as a dead camera."""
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
        """Read-only, and it is the .ps1 half that needs it -- that file cannot be run here,
        and `{5}` versus `+` is a one-character difference with a wrong-answer consequence."""
        assert "([0-9a-fA-F]{1,2}[:-])+[0-9a-fA-F]{1,2}" in sh_text(), (
            "the .sh MAC regex is not greedy; a fixed count slices longer link addresses"
        )
        assert "([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2})+)" in ps1_text(), (
            "the .ps1 MAC regex is not greedy"
        )
