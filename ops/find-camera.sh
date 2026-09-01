#!/usr/bin/env bash
# Prints the camera's current address, and the URLs to use with it.
#
# macOS / Linux twin of ops/find-camera.ps1. Same job, same output, different tools:
# that script uses Windows `arp -a` and `Get-NetAdapterStatistics`; this one uses
# `ip neigh` on Linux and BSD `arp -an` on macOS, because macOS has no `ip` command.
# Keep the two in step -- if you change what one prints, change the other.
#
# WHY FIND IT BY MAC RATHER THAN BY ADDRESS
#   A camera left on DHCP moves. Observed on one CP Plus unit in a single afternoon:
#   .3, .196, .126, .50 -- four addresses, same camera. Every DHCP server resets its
#   lease table when it restarts or the cable is unplugged, and both happen repeatedly
#   while a camera is being mounted. A hardware address does not change, which makes it
#   the only stable handle on a camera whose IP will not sit still.
#
#   THE REAL FIX IS A STATIC ADDRESS IN THE CAMERA -- Setting > Network > TCP/IP, Mode
#   Static. This script is for finding it the first time, and for the times somebody
#   forgot.
#
# WHY IT READS ARP RATHER THAN TRUSTING PING REPLIES
#   Some camera firmware ignores ICMP completely. It still answers ARP, because ARP is
#   how the packet gets addressed at all. So the pings below are only there to make the
#   kernel populate its ARP table; their replies are discarded on purpose. A camera that
#   never answers a ping is still found.
#
# WHAT IS VERIFIED, AND WHAT IS NOT
#   Verified by running, on Linux:
#     * argument parsing and --help;
#     * MAC normalisation (0a-1b-2c-3d-4e-5f, 0a:1b:2c:3d:4e:5f, 0A1B2C3D4E5F all equal);
#     * IPv4 validation (999.999.1.1 and 256.1.1.1 rejected, not just pattern-matched);
#     * the table parser below, against captured real output of all three formats --
#       `ip neigh` (Linux), `arp -an` (macOS, including its abbreviated octets and
#       `(incomplete)` rows) and `arp -a` (Windows dashes). It found the right
#       address in each and returned empty rather than a wrong answer when absent;
#     * `bash -n` and `shellcheck` clean.
#
#   NOT verified, anywhere: the sweep itself and the live ARP read. The host this was
#   written on has no `ping`, `arp`, `ip` or `ifconfig` installed at all, so no address
#   was ever swept from it and no real ARP table was ever read. What was tested is the
#   parsing of that output, not the commands that produce it.
#
#   The macOS branches are written from the macOS ping(8), arp(8) and netstat(1) man
#   pages, not from a run, and each is marked "# UNVERIFIED (macOS)" where it appears.
#   Treat the first run on a real network as the test, and fix this file if it is wrong.
#
# USAGE
#   ./ops/find-camera.sh                                  # list every device on this range
#   ./ops/find-camera.sh --subnet 192.168.1               # list, on a range you name
#   ./ops/find-camera.sh --mac 0a:1b:2c:3d:4e:5f          # pick out one known camera
#   ./ops/find-camera.sh --mac 0a:1b:2c:3d:4e:5f --subnet 192.168.1
#
# WHICH RANGE, WITH NO --subnet: the one this machine is on. This script runs on the
# machine that has to reach the camera, so that machine's own address is the only evidence
# there is. If this machine is on MORE THAN ONE range it refuses and asks which -- a
# counting server usually has one leg on the camera network and one on the office network,
# and nothing here can know which side the camera is on. This used to default to
# 192.168.137, one particular laptop's Internet-Connection-Sharing range, which meant
# every other site's copy swept an empty range and reported the camera missing.
#
# WITH NO --mac IT LISTS, IT DOES NOT PICK. Every address that answered is printed with
# its MAC, which is what you want with more than one camera on the LAN, or with a camera
# whose MAC you have not read off its label yet. Give --mac only when you know it and want
# the one line. The MAC above is a made-up example; yours is on the camera's label.
#
# No password is asked for and none is needed: this finds an address, it does not open a
# stream. ops/push-camera.sh is the one that needs credentials.

set -euo pipefail

# EMPTY BY DEFAULT, AND THAT IS THE FEATURE. Empty means "list everything that answered"
# -- the useful behaviour on a LAN with several cameras, and the only possible behaviour
# before anyone has read a MAC off a label. A default MAC here would be one site's camera
# hard-coded into everyone else's tool, and would report "not found" for the whole rest of
# the world.
#
# When set: dashes or colons, upper or lower case -- normalised before comparison, so the
# address you copied off a Windows `arp -a` (which prints dashes) is accepted unchanged.
MAC=""
# EMPTY BY DEFAULT, FOR THE SAME REASON THE MAC IS. This was `192.168.137` -- the range
# Windows Internet Connection Sharing hands out, i.e. the range this script's author was on
# with one camera plugged into a laptop. It is one site's network hard-coded into everyone
# else's tool, and it is WORSE than the MAC default was: with an empty MAC the tool lists
# everything and you see the truth, but with the wrong subnet it sweeps a range where
# nothing lives and prints "Nothing answered on 192.168.137.1-254". An operator whose
# camera is sitting on 192.168.1.108 reads that as "the camera is unreachable".
#
# Empty means "work it out from this machine's own addresses, and refuse rather than guess".
# See derive_subnet below.
SUBNET=""
# "given" or "derived". Read in the nothing-answered path, where the two cases need
# different advice: a range you named may be the wrong range, and a range derived from this
# machine is definitely the right range with nothing on it.
SUBNET_SOURCE="given"
CAMERA_USER="admin"
# Sub-stream, not main. Analysis is the bottleneck, not bandwidth -- see ops/first-camera.md.
STREAM_PATH="/video/live?channel=1&subtype=1"

usage() {
    # The comment block at the top of this file IS the help text. The range ends at the
    # line before `set -euo pipefail`, found rather than hard-coded so that editing the
    # header cannot silently truncate --help.
    sed -n "2,$(($(grep -n '^set -euo pipefail' "$0" | head -1 | cut -d: -f1) - 1))p" "$0" \
        | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

while [ $# -gt 0 ]; do
    case "$1" in
        # An EMPTY --mac is a mistake, not a request to list. `--mac "$CAMERA_MAC"` with
        # that variable unset is the shape this arrives in, and silently listing every
        # device with exit 0 reads as success. Omitting --mac entirely is how you list.
        #
        # printf rather than bad()/say(): argument parsing runs BEFORE those are defined,
        # and calling them here failed with "bad: command not found" -- a refusal that
        # reads as a broken script rather than as a refusal.
        --mac) [ -n "${2:-}" ] || {
                 printf '  X  --mac was given an empty value.\n' >&2
                 printf '  Omit --mac entirely to list every device found.\n' >&2
                 exit 1; }
               MAC="$2"; shift 2 ;;
        # An EMPTY --subnet is a mistake for the same reason an empty --mac is: it is the
        # shape `--subnet "$CAMERA_SUBNET"` takes with that variable unset, and falling
        # back to the derivation would sweep a range the operator did not ask for.
        --subnet) [ -n "${2:-}" ] || {
                    printf '  X  --subnet was given an empty value.\n' >&2
                    printf '  Omit --subnet entirely to derive it from this machine.\n' >&2
                    exit 1; }
                  SUBNET="$2"; SUBNET_SOURCE="given"; shift 2 ;;
        --user) CAMERA_USER="$2"; shift 2 ;;
        --stream-path) STREAM_PATH="$2"; shift 2 ;;
        -h|--help) usage 0 ;;
        *) printf 'unknown argument: %s\n' "$1" >&2; usage 2 ;;
    esac
done

# Empty argument prints a bare newline, not two spaces and a newline.
say()  { if [ -z "${1:-}" ]; then printf '\n'; else printf '  %s\n' "$1"; fi; }
head_() { printf '\n== %s\n' "$1"; }
bad()  { printf '  X  %s\n' "$1" >&2; }
good() { printf '  OK %s\n' "$1"; }

# ---------------------------------------------------------------------------------
# Platform. The differences are small and every one of them is a real bug if ignored.
# ---------------------------------------------------------------------------------
OS="$(uname -s)"
case "$OS" in
    Darwin)
        # UNVERIFIED (macOS). macOS ping(8): "-W waittime  Time in MILLISECONDS to wait
        # for a reply for each packet sent." Linux iputils ping(8) spells the same flag
        # "-W timeout  Time to wait for a response, in SECONDS." Passing the Linux value
        # to macOS ping asks it to wait 1 millisecond, which finds nothing; passing the
        # macOS value to Linux ping asks it to wait 200 seconds per address, which takes
        # fourteen hours. Same flag letter, three orders of magnitude apart.
        PING_WAIT_ARGS=(-c 1 -W 300)
        BREW_HINT="brew install iproute2mac   # only if you want 'ip'; not needed by this script"
        ;;
    Linux)
        PING_WAIT_ARGS=(-c 1 -W 1)
        BREW_HINT="sudo apt install iproute2 net-tools iputils-ping"
        ;;
    *)
        bad "Unsupported OS: $OS"
        say "This script covers macOS and Linux. On Windows use ops/find-camera.ps1."
        exit 1
        ;;
esac

# ---------------------------------------------------------------------------------
# Tools. Fail with the install command rather than with a 'command not found'.
# ---------------------------------------------------------------------------------
have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------------------------
# Validate what you typed BEFORE complaining about what is installed. A typo in the MAC
# is your mistake and a missing `ping` is the machine's, and being told about the second
# one while the first is still there wastes a trip back to the terminal.
# ---------------------------------------------------------------------------------
# Normalise a MAC to twelve lowercase hex digits, so 0a-1b-2c-3d-4e-5f,
# 0a:1b:2c:3d:4e:5f and 0A1B2C3D4E5F all compare equal. Windows prints dashes, macOS
# and Linux print colons, and people write down whichever they saw.
#
# ZERO-PADS EACH OCTET, and that is the part that matters. BSD `arp` -- so macOS -- drops
# leading zeros per octet: `00:00:5e:00:53:01` prints as `0:0:5e:0:53:1`. Stripping the
# separators and nothing else turns that into the eight digits `005e0531`, which then never
# equals any real twelve-digit MAC. The old version did
# exactly that. In select mode it merely failed to match; the moment this script also LISTS
# what it found, the same eight digits get printed back as `00:5e:05:31` -- a MAC that does
# not exist, shown as fact. So each octet is padded before the digits are joined.
#
# A run of hex with no separators is passed through unchanged: that is the form people
# paste off a label, and there are no octet boundaries in it to pad.
# Twelve lowercase hex digits, or NOTHING. Empty is the only rejection value, which is
# what the .ps1 twin returns too -- an earlier version returned a short string here and ""
# there, and the two disagreed on six spellings. They agreed on the *consequence* only
# because both callers happen to test for length 12; that is a coincidence, not a contract.
#
# Two bugs are fixed in this version and both were found by a reviewer, not by a test:
#
#   * `for o in $octets` was UNQUOTED, so bash globbed each field against the working
#     directory. A field that happened to match a filename expanded to that filename.
#   * a leading, trailing or doubled separator was silently swallowed on this side and
#     rejected on the other, so `--mac 0a:1b:2c:3d:4e:5f:` found the camera on Linux and
#     was refused as "not a MAC address" on Windows. Both now treat it as the paste
#     artefact it is: empty fields are dropped, and exactly six must remain.
norm_mac() {
    local raw="$1" lower out="" o
    local -a parts=() kept=()
    lower="$(printf '%s' "$raw" | tr 'A-F' 'a-f')"
    case "$lower" in
        *:*|*-*) ;;
        *)  # No separators: the run-together form printed on a label. Twelve or nothing.
            out="$(printf '%s' "$lower" | tr -cd '0-9a-f')"
            [ ${#out} -eq 12 ] && printf '%s' "$out"
            return 0 ;;
    esac
    # `read -ra` rather than a for-loop over an unquoted variable: no globbing. Non-space
    # IFS characters do not collapse, so `0a::1b` yields an empty middle field, which the
    # loop below drops.
    IFS=':-' read -ra parts <<<"$lower"
    for o in "${parts[@]}"; do
        # REJECT a non-hex character; do NOT strip it. `tr -cd '0-9a-f'` deleted the bad
        # digit, so `--mac 0a:1b:2c:3d:4e:5G` became `...4e:5` and then padded to `...4e:05`
        # -- a DIFFERENT device, reported with exit 0 while the script echoed back the
        # string the operator had typed. A typo has to be a refusal, never a redirection.
        case "$o" in
            *[!0-9a-f]*) return 0 ;;
            "") continue ;;
        esac
        # EVERY EXIT FROM HERE IS `return 0`, printing nothing on rejection. A bare
        # `return` returns the PREVIOUS command's status, so a rejection returned 1 -- and
        # under `set -e` the caller's `WANT="$(norm_mac "$MAC")"` then killed the whole
        # script silently, with no message at all. A typo in --mac produced an empty
        # terminal and exit 1: a refusal indistinguishable from a crash.
        [ ${#o} -le 2 ] || return 0   # three hex digits is not an octet
        kept+=("$o")
    done
    [ ${#kept[@]} -eq 6 ] || return 0
    for o in "${kept[@]}"; do
        if [ ${#o} -eq 1 ]; then out="${out}0${o}"; else out="${out}${o}"; fi
    done
    printf '%s' "$out"
    return 0
}

# Each octet checked against 255, because '^([0-9]{1,3}\.){3}[0-9]{1,3}$' happily accepts
# 999.999.1.1 and then fails much later with a message about the network.
valid_ipv4() {
    local ip="$1" o
    printf '%s' "$ip" | grep -qE '^([0-9]{1,3}\.){3}[0-9]{1,3}$' || return 1
    for o in $(printf '%s' "$ip" | tr '.' ' '); do
        [ "$o" -le 255 ] || return 1
    done
    return 0
}

# No --mac is not an error: it selects list-everything mode. A --mac that is not a MAC IS
# an error, and is caught here rather than after a 254-address sweep.
WANT=""
if [ -n "$MAC" ]; then
    WANT="$(norm_mac "$MAC")"
    if [ ${#WANT} -ne 12 ]; then
        # Deliberately does NOT quote a digit count. norm_mac returns empty for anything
        # that is not a MAC, so "it has 0 hex digits" would have been false for a value
        # like 0a:1b:2c, which has six.
        bad "'$MAC' is not a MAC address."
        say "Expected six groups of one or two hex digits: 0a:1b:2c:3d:4e:5f -- colons or"
        say "dashes, either case -- or the twelve run-together digits printed on a label."
        say "It is printed on the camera's own label, and on its web page under"
        say "Setting > Network > TCP/IP. Or drop --mac and this lists every device found."
        exit 1
    fi
fi

# ---------------------------------------------------------------------------------
# WHICH RANGE TO SWEEP, when --subnet was not given.
#
# The tool runs on the machine that has to reach the camera, so that machine's own
# addresses are the only evidence available about where the camera might be. This does NOT
# guess:
#
#   exactly one /24 on this machine  ->  sweep it, and say where the number came from
#   more than one                    ->  REFUSE, list them, ask which
#   none                             ->  REFUSE, say the interface has no address yet
#
# The refusal on more than one is the important case and it is not laziness. A counting
# server is normally dual-homed: one leg on the mill's camera VLAN and one on the office
# network. `ip route get` would hand back the DEFAULT route, which is the office leg --
# the wrong one, confidently. There is nothing on this machine that knows which leg the
# camera is on, so the operator is asked instead of being told something false.
#
# TEST HOOK: SACK_FAKE_HOST_IP, one or more addresses separated by spaces or commas. Same
# contract as SACK_FAKE_ARP_TABLE -- loud, and a test asserts the real path still runs
# with it unset.
# ---------------------------------------------------------------------------------
FAKE_HOST_IP="${SACK_FAKE_HOST_IP:-}"

# CAN this machine's addresses be read at all? "No address" and "no way to look" are
# different answers and the second one must not be reported as the first. This host is the
# proof: it has an address and reaches the internet, but no `ip` and no `ifconfig`, and the
# first version of this code told it "this machine has no ordinary IPv4 address" -- a claim
# it had no evidence for. A tool that cannot look must say it cannot look.
have_address_reader() {
    [ -n "$FAKE_HOST_IP" ] && return 0
    have ip && return 0
    have ifconfig && return 0
    # `hostname -I` is a third reader and it earns its place: on THIS host neither `ip` nor
    # `ifconfig` exists, so without it the .sh refused to derive anything while the .ps1
    # twin -- which reads addresses through .NET and needs no external command -- happily
    # derived them. Two twins disagreeing about whether the machine has an address is the
    # kind of split that gets one platform's behaviour tested and the other's assumed.
    # Not on macOS: BSD hostname(1) has no -I.
    [ "$OS" = Linux ] && have hostname && return 0
    return 1
}

# Every global IPv4 this machine holds, one per line. Loopback and link-local excluded:
# 127.x is not a range a camera is on, and 169.254.x means DHCP failed, which is a state to
# report rather than a range to sweep.
host_addresses() {
    if [ -n "$FAKE_HOST_IP" ]; then
        # TRAILING NEWLINE, and it is not cosmetic: `printf '%s'` here dropped the LAST
        # address, because `while read` exits without running its body when the final line
        # has no newline. With one address in the variable that meant zero candidates and
        # the script refused with "this machine has no ordinary IPv4 address"; with two it
        # silently used the first and never noticed the second. Found by running it.
        # Both ',' and ' ' are translated to newline: tr's per-character semantics are
        # exactly what is wanted, so `192.168.1.42,10.20.30.9` splits into two addresses.
        # SC2020 flags the doubled '\n' as a possible word-for-string replacement, which it
        # is not -- the target set simply repeats. It is info-level, so `--severity=warning`
        # (what CI runs) never saw it; the bare invocation did, and it is a false positive.
        # shellcheck disable=SC2020
        printf '%s\n' "$FAKE_HOST_IP" | tr ', ' '\n\n'
        return 0
    fi
    if have ip; then
        # `scope global` is what drops 127.0.0.1 and 169.254.x without grepping for them.
        ip -4 -o addr show scope global 2>/dev/null | awk '{ print $4 }' | cut -d/ -f1
    elif [ "$OS" = Linux ] && have hostname; then
        # Space-separated on one line, and it prints every address including loopback on
        # some builds -- sweepable_address below is what filters it, which is why that
        # filter lives in host_subnets and not in the readers.
        hostname -I 2>/dev/null | tr ' ' '\n'
    elif have ifconfig; then
        # UNVERIFIED (macOS): `inet 192.168.1.42 netmask 0xffffff00 broadcast ...`.
        # BSD ifconfig has no `scope global`, so loopback and link-local are filtered here.
        ifconfig 2>/dev/null | awk '/[ \t]inet /{ print $2 }' \
            | grep -v -e '^127\.' -e '^169\.254\.' || true
    fi
    return 0
}

# Loopback, link-local, multicast, broadcast and 0.0.0.0 are not ranges a camera is on.
# THE FILTER LIVES HERE, not in the readers, because there are three readers and only this
# one is on every path. It was in the `ifconfig` branch alone at first, and the test hook
# then accepted `127.0.0.1` and swept `127.0.0.1-254` with a straight face -- a wrong answer
# produced confidently, which is the exact failure this script keeps being fixed for.
sweepable_address() {
    case "$1" in
        127.*|169.254.*|0.*) return 1 ;;
    esac
    # 224.0.0.0/4 and up: multicast and reserved. First octet 224-255, which also covers
    # 255.255.255.255 -- listed separately at first, until the rule forbidding a `.255`
    # filter caught it. That rule is right: `.255` IS a host address on any prefix shorter
    # than /24, so a script that drops it hides a real device. The separate clause was
    # redundant as well as forbidden, so it is gone rather than exempted.
    case "${1%%.*}" in
        2[2-5][0-9]) [ "${1%%.*}" -lt 224 ] || return 1 ;;
    esac
    return 0
}

# The distinct /24s behind those addresses. Two addresses on one /24 are not a question.
host_subnets() {
    local a
    # A PLAIN `read`, and the trailing newline in host_addresses is what makes that safe.
    # This loop carried `|| [ -n "$a" ]` as a second guard against a reader whose output
    # lacks a final newline. Both were then mutated separately and BOTH SURVIVED -- each
    # covered for the other, so no test could tell which one was doing the work, and a
    # future edit could have removed either with the suite still green. Every reader here
    # ends its output with a newline (`ip`, `ifconfig`, `hostname -I | tr`, and the hook's
    # own `printf '%s\n'`), so the second guard could not be reached even deliberately.
    # Two mechanisms where one suffices, and one of them untestable: the untestable one is
    # gone, and removing the newline is now a mutation the suite kills.
    #
    # A THIRD guard, `[ -n "$a" ] || continue`, lived here as well and had the SAME property:
    # `valid_ipv4 ""` already returns false (the empty string matches no dotted quad), so an
    # empty line is dropped by `valid_ipv4` whether or not the emptiness check runs. Deleting
    # the emptiness check alone changed no output and survived the suite -- an equivalent
    # mutant, the same shape the pair above was removed for. It is gone too. The two guards
    # that remain each carry weight a test can see: `valid_ipv4` drops an out-of-range octet
    # (192.168.1.999), `sweepable_address` drops loopback/link-local/multicast, and both are
    # pinned individually and together in TestHostSubnetsFiltersEachKindOfAddress.
    host_addresses | while IFS= read -r a; do
        valid_ipv4 "$a" || continue
        sweepable_address "$a" || continue
        printf '%s\n' "${a%.*}"
    done | sort -u
}

if [ -z "$SUBNET" ]; then
    if [ -n "$FAKE_HOST_IP" ]; then
        say "*** SACK_FAKE_HOST_IP is set: the range below is not this machine. Test mode. ***"
        printf '  *** SACK_FAKE_HOST_IP is set: test mode. ***\n' >&2
    fi
    if ! have_address_reader; then
        bad "None of 'ip', 'hostname' or 'ifconfig' is available, so this machine cannot"
        bad "be asked which range it is on. That is not the same as having no address."
        say "Install one of them:  $BREW_HINT"
        printf '\n'
        say "Or name the range yourself and skip the question entirely:"
        say "  ./ops/find-camera.sh --subnet 192.168.1"
        exit 1
    fi
    CANDIDATES="$(host_subnets)"
    CANDIDATE_COUNT="$(printf '%s\n' "$CANDIDATES" | grep -c . || true)"
    if [ "$CANDIDATE_COUNT" -eq 1 ]; then
        SUBNET="$CANDIDATES"
        SUBNET_SOURCE="derived"
        say "No --subnet given, so sweeping the range this machine is on: $SUBNET.1-254"
    elif [ "$CANDIDATE_COUNT" -gt 1 ]; then
        bad "This machine is on $CANDIDATE_COUNT ranges, and only you know which one the camera is on."
        say "Nothing here can tell them apart -- a counting server usually has one leg on"
        say "the camera network and one on the office network, and sweeping the office one"
        say "would report the camera missing when it is fine. So: pick one."
        printf '\n'
        printf '%s\n' "$CANDIDATES" | while IFS= read -r c; do
            [ -n "$c" ] && say "  ./ops/find-camera.sh --subnet $c"
        done
        printf '\n'
        say "If you do not know, the camera is on the same range as the switch it is"
        say "plugged into. Its factory static is often 192.168.1.108."
        exit 1
    else
        bad "This machine has no ordinary IPv4 address, so there is no range to sweep."
        say "Either the network cable is out, or DHCP has not answered yet (which shows up"
        say "as a 169.254.x.x address, and that is not a range any camera is on). Check:"
        if have ip; then
            say "  ip -4 addr show      # is there an inet line that is not 127.0.0.1?"
            say "  ip -brief link       # is the interface UP?"
        elif have ifconfig; then
            say "  ifconfig             # is there an inet line that is not 127.0.0.1?"
        else
            # No `ip` and no `ifconfig`, so the reader that got this far was `hostname -I`
            # (this host is the proof: it has neither). Naming `ifconfig` here sent the
            # operator to a command that is not installed; name the reader that actually is.
            say "  hostname -I          # any address that is not 127.0.0.1 or 169.254.x?"
        fi
        printf '\n'
        say "Or name the range yourself, if you know it:"
        say "  ./ops/find-camera.sh --subnet 192.168.1"
        exit 1
    fi
fi

# The subnet is the first three octets, so it is checked as an address ending .1
if ! valid_ipv4 "$SUBNET.1"; then
    bad "'$SUBNET' is not the first three octets of an IPv4 address."
    say "Expected something like 192.168.1 -- three numbers, no trailing dot."
    exit 1
fi

# ---------------------------------------------------------------------------------
# TEST HOOK. Set SACK_FAKE_ARP_TABLE to the text of an ARP table and this script parses
# and reports on that instead of sweeping a real network. It exists because the parser and
# the two output modes are the parts that can be wrong in a way nobody notices, and no CI
# machine has a camera on its LAN -- backend/tests/test_find_camera_twins.py drives the
# real script through it against captured real `ip neigh`, `arp -an` and `arp -a` output.
#
# It is loud on purpose, and a test asserts that with the variable unset the script still
# demands ping and a real ARP reader, so this cannot quietly become the normal path.
# ---------------------------------------------------------------------------------
FAKE_TABLE="${SACK_FAKE_ARP_TABLE:-}"
if [ -n "$FAKE_TABLE" ]; then
    # BOTH STREAMS. Failures here go to stderr, so a run redirected with `> cameras.txt`
    # showed the failure in the terminal and hid the fact that the whole table was fake.
    # Whichever stream somebody is reading, they must see that these are not real numbers.
    say "*** SACK_FAKE_ARP_TABLE is set: no network is being swept. Test mode. ***"
    printf '  *** SACK_FAKE_ARP_TABLE is set: test mode, no network swept. ***\n' >&2
fi

if [ -z "$FAKE_TABLE" ] && ! have ping; then
    bad "ping is not installed, and the sweep needs it to populate the ARP table."
    say "macOS: ping ships with the system; if it is missing your PATH is wrong."
    say "Linux: sudo apt install iputils-ping"
    exit 1
fi

# `ip neigh` on Linux, BSD `arp -an` on macOS. macOS has no `ip` at all, which is the
# single most common reason a Linux-written script fails on a Mac.
ARP_READER=""
if [ -n "$FAKE_TABLE" ]; then
    ARP_READER="fake"
elif have ip; then
    ARP_READER="ip"
elif have arp; then
    ARP_READER="arp"
else
    bad "Neither 'ip' nor 'arp' is installed, so the ARP table cannot be read."
    say "Install one of them:  $BREW_HINT"
    exit 1
fi

if [ -n "$WANT" ]; then
    printf 'Sweeping %s.1-254 for %s ...\n' "$SUBNET" "$MAC"
else
    printf 'Sweeping %s.1-254 for anything that answers ...\n' "$SUBNET"
fi
say "(a camera needs ~90s from power-on: it boots first, asks for an address second)"

# All 254 at once. Sequentially, even at a 300 ms timeout, this is over a minute of
# standing in a mill waiting; in parallel it is about as long as the timeout.
if [ "$ARP_READER" != "fake" ]; then
    for n in $(seq 1 254); do
        ping "${PING_WAIT_ARGS[@]}" "$SUBNET.$n" >/dev/null 2>&1 &
    done
    wait 2>/dev/null || true
fi

# ---------------------------------------------------------------------------------
# Read the table. Both formats put the address and the MAC on one line, in different
# orders, so each is parsed with its own expression rather than one clever shared one.
#   Linux  `ip neigh`: 192.168.1.108 dev eth0 lladdr 0a:1b:2c:3d:4e:5f REACHABLE
#   macOS  `arp -an` : ? (192.168.1.108) at 0a:1b:2c:3d:4e:5f on en5 ifscope [ethernet]
# ---------------------------------------------------------------------------------
if [ "$ARP_READER" = "fake" ]; then
    TABLE="$FAKE_TABLE"
elif [ "$ARP_READER" = "ip" ]; then
    TABLE="$(ip neigh show 2>/dev/null || true)"
else
    # -a numeric-ish on both BSD and net-tools; -n stops it trying to reverse-resolve
    # every address, which on a mill LAN with no DNS is a multi-second stall per row.
    # UNVERIFIED (macOS): flag spelling read off arp(8), not run.
    TABLE="$(arp -an 2>/dev/null || arp -a 2>/dev/null || true)"
fi

# An empty table is NOT proof the read failed. `ip neigh show` prints nothing at all on a
# freshly-plugged interface where nothing has been resolved yet, which is exactly the state
# somebody is in when they run this sixty seconds after connecting a camera. Saying "the
# read itself failed" there sends them to debug their own tooling instead of waiting.
if [ -z "$TABLE" ]; then
    bad "The ARP table is empty: nothing on $SUBNET has been resolved yet."
    say "That is the normal state on an interface that has only just come up. Either the"
    say "sweep reached nothing, or the read itself failed, and these tell them apart:"
    if [ "$ARP_READER" = "ip" ]; then
        say "  ip neigh show          # empty here too means nothing has answered"
        say "  ip -brief link         # is the interface actually UP?"
    else
        say "  arp -an                # empty here too means nothing has answered"
        say "  ifconfig               # is the interface actually up, with an address?"
    fi
    printf '\n'
    say "A camera needs about 90 seconds from power-on. If it has had that, widen the sweep:"
    say "  ./ops/find-camera.sh --subnet 192.168.1"
    exit 1
fi

# ---------------------------------------------------------------------------------
# What to do when the sweep found nothing (or not the thing you asked for). Both modes
# print this, so the two cannot give different advice for the same situation.
# ---------------------------------------------------------------------------------
not_found_advice() {
    say "Is anything transmitting at all? Above zero means something is alive and asking"
    say "for an address that nothing is handing out. Zero means it did not boot, so"
    say "power-cycle it -- and the injector, if it is powered over Ethernet -- and wait"
    say "two full minutes."
    printf '\n'
    if [ "$OS" = "Darwin" ]; then
        # UNVERIFIED (macOS). netstat -ib prints per-interface byte counters; column 7
        # (Ibytes) is the received count. Read off netstat(1), not run.
        say "  netstat -ib | awk '\$1==\"en5\"{print \$7; exit}'   # note the number"
        say "  sleep 20"
        say "  netstat -ib | awk '\$1==\"en5\"{print \$7; exit}'   # compare"
        say ""
        say "Replace en5 with your adapter. 'networksetup -listallhardwareports' names them,"
        say "and a USB adapter is the port that appears only when the lead is plugged in."
    else
        say "  cat /sys/class/net/<iface>/statistics/rx_bytes   # note the number"
        say "  sleep 20"
        say "  cat /sys/class/net/<iface>/statistics/rx_bytes   # compare"
        say ""
        say "'ip -brief link' names the interfaces."
    fi
    printf '\n'
    say "Then widen the search -- it may not be on $SUBNET at all. Common ranges:"
    say "  ./ops/find-camera.sh --subnet 192.168.1     # most routers, and many factory statics"
    say "  ./ops/find-camera.sh --subnet 192.168.0     # most other routers"
    say "  ./ops/find-camera.sh --subnet 192.168.137   # Windows Internet Connection Sharing"
    say "  ./ops/find-camera.sh --subnet 10.0.0        # some corporate LANs"
    printf '\n'
    say "If you do not know the subnet, read it off the machine the camera is plugged into:"
    if [ "$OS" = "Darwin" ]; then
        say "  ifconfig | grep 'inet '        # then sweep the first three octets of each"
    else
        say "  ip -brief addr                 # then sweep the first three octets of each"
    fi
}

# Parse the table into "<ip> <normalised-mac>" rows FIRST, then either list them all or
# pick the one asked for. Both modes read the same rows, so what --mac selects from is
# exactly what no --mac shows you; a camera visible in the list and "not found" by --mac
# would be a bug in the comparison, not a difference in what was scanned.
#
# Deliberately extract-then-validate rather than one clever regex. The PowerShell twin
# carries a note about a one-liner version of itself that printed `http://1` -- it had
# indexed the first CHARACTER of a string instead of the first element of a list, and
# produced a plausible wrong answer instead of failing. A check that is confidently wrong
# is worse than one that crashes.
ROWS=""
OTHER_SUBNETS=""
while IFS= read -r line; do
    [ -n "$line" ] || continue
    # GREEDY, then counted. `([0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2}` matches the first
    # SIX octets of a longer link address, so an InfiniBand interface -- whose `ip neigh`
    # lladdr is TWENTY octets -- came out as its first six, a hardware address that does
    # not exist, printed as fact beside a real IP. `+` takes the whole run instead, and the
    # octet count below rejects it. The captured twenty-octet address is in
    # backend/tests/test_find_camera_twins.py, which is where a value that has to be
    # reproduced belongs; a six-octet slice of it must not be quoted here, because a
    # reader cannot tell a real hardware address in a comment from one in a default.
    line_macs="$(printf '%s' "$line" | grep -oE '([0-9a-fA-F]{1,2}[:-])+[0-9a-fA-F]{1,2}' || true)"
    [ -n "$line_macs" ] || continue
    row_ip="$(printf '%s' "$line" | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1 || true)"
    [ -n "$row_ip" ] || continue
    valid_ipv4 "$row_ip" || continue
    # An `(incomplete)` row on macOS carries an address and no usable MAC; the MAC regex
    # above already rejected those, so anything here has both.
    first_mac="$(printf '%s' "$line_macs" | head -1)"
    # Exactly twelve hex digits, or the row is dropped. Because norm_mac pads each octet
    # to two, the digit count IS the octet count doubled -- a three-octet fragment gives
    # six, a twenty-octet InfiniBand address gives forty, and only a real six-octet MAC
    # gives twelve. One check, not two.
    #
    # There was a separator count here as well. A mutation run removed it and every test
    # still passed, which is the definition of a check that is not doing anything: it can
    # never be the reason a row is dropped, because the length check gets there first. A
    # guard that cannot fail is a guard nobody can test, so it went.
    row_mac="$(norm_mac "$first_mac")"
    [ ${#row_mac} -eq 12 ] || continue
    # Broadcast and IPv4-multicast entries are not devices. Windows `arp -a` lists
    # ff-ff-ff-ff-ff-ff and 01-00-5e-.. on every run, and counting them as "devices that
    # answered" inflates the number an operator reads to work out which camera is missing.
    #
    # FILTERED BY MAC ONLY, NEVER BY ADDRESS. An earlier version of this also dropped any
    # address ending .255, on the assumption that .255 is always a broadcast. It is not:
    # on a /23 or a /16, x.x.1.255 is an ordinary host address, and a camera sitting on it
    # was reported as "Nothing answered" -- the script hiding the very thing it exists to
    # find. The broadcast MAC identifies a broadcast row on its own; the address does not.
    case "$row_mac" in ffffffffffff|01005e*|3333*) continue ;; esac
    # ORDER MATTERS, and getting it wrong was a defect this fix introduced rather than one
    # it inherited. With the non-device filter AFTER the subnet split, a broadcast row on
    # 255.255.255.255 and a multicast row on 224.0.0.251 were not dropped -- they were
    # counted as "other ranges" and printed back as
    #     ./ops/find-camera.sh --subnet 255.255.255
    # which is advice to sweep a range that cannot hold a camera. The .ps1 twin had the
    # order right and this side did not, which is also how the twins came to diverge.
    # ONLY ROWS ON THE SWEPT SUBNET. The ARP table is the whole machine's, not this
    # sweep's: a Docker bridge on 172.17.x, a Wi-Fi interface on another range, and a VPN
    # are all in it. Reporting those under the heading "N device(s) answered on $SUBNET"
    # is a wrong answer, and it was one -- a reviewer ran this and got
    #
    #     OK 3 device(s) answered on 192.168.137
    #     OK 10.0.0.5    OK 172.17.0.1    OK 192.168.1.108
    #
    # with exit 0, and with the not-found advice suppressed because the count was not zero.
    # Every machine that runs this project has a Docker bridge, so it was not an edge case.
    #
    # They are counted separately rather than thrown away: if the camera is not in the list,
    # knowing which OTHER ranges have devices on them is the most useful next thing to know.
    case "$row_ip" in
        "$SUBNET".*) ;;
        *) OTHER_SUBNETS="${OTHER_SUBNETS}${row_ip%.*}
"
           continue ;;
    esac
    # THE STATE FIELD IS NOT NOISE. `ip neigh` and `arp` both say whether an entry is
    # current, and an earlier version parsed that off and threw it away -- so a camera that
    # had moved left a STALE row beside its live REACHABLE one, and which of the two got
    # reported was decided by `sort` collation. Measured: `OK Camera at 192.168.1.196`
    # naming the STALE address with exit 0, and list mode saying "2 device(s)" for one
    # camera. That is the DHCP churn this script's own header cites as its reason to exist,
    # answered with the wrong address.
    #
    # Sorted so that current entries win: the freshness rank is the first field, dropped
    # again before anything is printed.
    # TWO RANKS, not three. A first version had "fresh" (0), "unknown" (1) and "stale" (2),
    # and a mutation showed the 0-versus-1 distinction could be deleted with every test
    # still green. It is unreachable: every `ip neigh` row carries a state keyword, and no
    # `arp -a` or `arp -an` row carries one, so a table never mixes the two -- rank 0 and
    # rank 1 cannot both appear for the same MAC. A level no input can reach is a level no
    # test can pin, which is the third dead guard this file has produced. Collapsed, so
    # both values are reachable and both are tested.
    #
    # On Windows and macOS nothing is ranked stale, so two rows for one MAC tie and the
    # caution fires -- which is right: those tables genuinely do not say which is current.
    case "$line" in
        *STALE*|*stale*|*FAILED*|*INCOMPLETE*) row_rank=1 ;;
        *)                                     row_rank=0 ;;
    esac
    ROWS="${ROWS}${row_rank} ${row_ip} ${row_mac}
"
done <<EOF
$TABLE
EOF

# The table can list the same address twice across interfaces, so collapse duplicates.
# TWO tables, and the second is not redundant. ALL_ROWS keeps every distinct address, so
# select mode can tell an operator that one hardware address appeared twice; ROWS keeps one
# row per MAC for the listing and the count.
#
# The first version of this kept only ROWS and then tried to warn about duplicates from it,
# which is a guard that can never fire -- the same dead-check shape a mutation run caught
# twice already in this file. Sorted by MAC, then freshness, then address, so the first row
# per MAC is the current one.
ALL_ROWS="$(printf '%s' "$ROWS" | sed '/^$/d' | sort -k3,3 -k1,1n -k2,2)"
ROWS="$(printf '%s\n' "$ALL_ROWS" | awk 'NF && !seen[$3]++ { print $2, $3 }')"
# `grep -c .`, not `wc -l`. Command substitution strips the trailing newline, so `wc -l`
# reports one fewer line than there are rows -- it said "2 device(s)" above three of them
# on the first run of this. A count that is confidently one short is the defect class this
# file's own notes are about, so it is counted by non-empty line instead of by newline.
ROW_COUNT="$(printf '%s\n' "$ROWS" | grep -c . || true)"
OTHER_SUBNETS="$(printf '%s' "$OTHER_SUBNETS" | sed '/^$/d' | sort -u)"
OTHER_COUNT="$(printf '%s\n' "$OTHER_SUBNETS" | grep -c . || true)"

# Said in both modes, because "the camera is not here" and "the camera is somewhere else"
# are the same question from an operator's side.
other_subnet_hint() {
    [ "$OTHER_COUNT" -gt 0 ] || return 0
    printf '\n'
    say "The ARP table also holds devices on $OTHER_COUNT other range(s), which this sweep did"
    say "not touch. If the camera is not listed above, it may be on one of these:"
    while IFS= read -r s; do
        [ -n "$s" ] || continue
        say "  ./ops/find-camera.sh --subnet $s"
    done <<EOF
$OTHER_SUBNETS
EOF
}

# ---------------------------------------------------------------------------------
# Print the "Web page / RTSP / Relay it" block for one address. Used by both modes so
# that the single-camera and multi-camera outputs cannot drift apart.
# ---------------------------------------------------------------------------------
report_one() {
    local ip="$1"
    say "Web page   http://$ip"
    say "RTSP       rtsp://${CAMERA_USER}:<password>@${ip}:554${STREAM_PATH}"
    say "Relay it   ./ops/push-camera.sh --camera-ip $ip"
}

path_advice() {
    printf '\n'
    say "THE STREAM PATH ABOVE IS A GUESS AND YOURS MAY DIFFER. Every make spells it"
    say "differently, and two cameras on one LAN can need two different paths:"
    say "  Dahua / CP Plus OEM   /cam/realmonitor?channel=1&subtype=1"
    say "                        /video/live?channel=1&subtype=1"
    say "  Hikvision OEM         /Streaming/Channels/102"
    say "  Axis                  /axis-media/media.amp"
    say "  Reolink               /h264Preview_01_sub"
    say "  ONVIF-generic         /onvif1  or  /stream1"
    say ""
    say "Do not sweep for it. Each camera prints its own correct format on its own web"
    say "page -- usually Setting > Network > Port, sometimes under RTSP or Streaming."
    say "On the first camera this project met, twelve paths were guessed by hand while"
    say "that page sat there stating the right one. ops/camera-brands.md lists more."
}

# ---------------------------------------------------------------------------------
# LIST MODE -- no --mac given.
# ---------------------------------------------------------------------------------
if [ -z "$WANT" ]; then
    if [ "$ROW_COUNT" -eq 0 ]; then
        printf '\n'
        bad "Nothing answered on $SUBNET.1-254."
        # WHERE THE RANGE CAME FROM CHANGES THE ANSWER. If the operator named it, the most
        # likely explanation is that they named the wrong one. If it was derived from this
        # machine's own address, then the range is certainly right and it is genuinely
        # empty -- and sending that operator away to double-check the number they never
        # typed wastes the trip.
        if [ "$SUBNET_SOURCE" = "derived" ]; then
            say "That range came from this machine's own address, so it is the right range"
            say "and nothing on it answered. The camera is either not powered, not plugged"
            say "into this network, or still booting (about 90 seconds from power-on)."
        else
            say "You named that range. If the camera is on a different one, this sweep could"
            say "not have seen it -- omit --subnet and this machine's own range is used."
        fi
        # BEFORE the generic advice, because "there are devices, just not here" is a much
        # better answer than "check your cabling" and this is the case the reviewer hit.
        other_subnet_hint
        not_found_advice
        exit 1
    fi
    printf '\n'
    good "$ROW_COUNT device(s) answered on $SUBNET"
    printf '\n'
    say "Not all of these are cameras -- your own machine, the router and anything else on"
    say "the LAN answer ARP too. A camera is the one whose http:// page shows a login for a"
    say "camera, and whose MAC matches the label on its body."
    printf '\n'
    while IFS=' ' read -r ip mac; do
        [ -n "$ip" ] || continue
        # Print the MAC in the colon spelling people read off labels.
        pretty="$(printf '%s' "$mac" | sed 's/../&:/g; s/:$//')"
        printf '\n'
        good "$ip   ($pretty)"
        report_one "$ip"
    done <<EOF
$ROWS
EOF
    path_advice
    other_subnet_hint
    printf '\n'
    say "To follow one of these across reboots, pass its MAC:"
    say "  ./ops/find-camera.sh --mac <the MAC printed above>"
    say "Better: give the camera a static address -- Setting > Network > TCP/IP, Mode"
    say "Static -- and this script is never needed for it again."
    exit 0
fi

# ---------------------------------------------------------------------------------
# SELECT MODE -- --mac given.
# ---------------------------------------------------------------------------------
# Read from ALL_ROWS, not ROWS: the whole point is to notice when one MAC carried two
# addresses. Fields are `rank ip mac`.
IP=""
BEST_RANK=""
TIED_ADDRESSES=""
while IFS=' ' read -r row_rank ip mac; do
    [ -n "$mac" ] || continue
    [ "$mac" = "$WANT" ] || continue
    if [ -z "$IP" ]; then
        # First match is the freshest -- ALL_ROWS is sorted by MAC, then rank, then address.
        IP="$ip"; BEST_RANK="$row_rank"
    fi
    # Only rows AT THE BEST RANK are a genuine tie. A stale row beside a live one is not
    # ambiguous: freshness resolved it, and warning there would cry wolf on the ordinary
    # case of a camera that moved once. Warning only on a tie is also what makes this
    # guard testable -- there are now two fixtures with opposite expectations.
    [ "$row_rank" = "$BEST_RANK" ] || continue
    TIED_ADDRESSES="${TIED_ADDRESSES}${ip}
"
done <<EOF
$ALL_ROWS
EOF
TIED_ADDRESSES="$(printf '%s' "$TIED_ADDRESSES" | sed '/^$/d' | sort -u)"

if [ -z "$IP" ]; then
    printf '\n'
    bad "$MAC did not answer on $SUBNET.1-254."
    if [ "$ROW_COUNT" -gt 0 ]; then
        say "$ROW_COUNT other device(s) did answer, so the sweep itself worked. Either the"
        say "MAC is wrong, or the camera is on a different subnet. Drop --mac to see them:"
        say "  ./ops/find-camera.sh --subnet $SUBNET"
    fi
    other_subnet_hint
    not_found_advice
    exit 1
fi

printf '\n'
good "Camera at $IP"
# TWO ADDRESSES FOR ONE MAC, both equally fresh, is a guess -- and a guess printed as a
# fact is the failure this script keeps producing. Freshness resolves it when the table
# says which row is current; when it does not, say so rather than picking quietly.
DUPES="$(printf '%s\n' "$TIED_ADDRESSES" | grep -c . || true)"
if [ "${DUPES:-0}" -gt 1 ]; then
    printf '\n'
    say "CAUTION: $DUPES addresses in the ARP table carry this hardware address, and the"
    say "table does not say which is current. The one above is a guess between:"
    while IFS= read -r a; do [ -n "$a" ] && say "  $a"; done <<EOF
$TIED_ADDRESSES
EOF
    say "A camera that has just moved leaves its old address behind. Clear the stale entry"
    if [ "$ARP_READER" = "ip" ]; then say "  sudo ip neigh flush all"; else say "  sudo arp -d -a"; fi
    say "then run this again. Or give the camera a static address and never do this twice."
fi
printf '\n'
report_one "$IP"
path_advice
printf '\n'
say "Stop it moving: in the camera, Setting > Network > TCP/IP > Mode Static,"
say "an address on $SUBNET outside the DHCP pool, mask 255.255.255.0,"
say "gateway $SUBNET.1. Then this script is only ever needed once."
