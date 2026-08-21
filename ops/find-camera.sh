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
#     * MAC normalisation (f8-20-97-6a-16-8f, f8:20:97:6a:16:8f, F820976A168F all equal);
#     * IPv4 validation (999.999.1.1 and 256.1.1.1 rejected, not just pattern-matched);
#     * the table parser below, against captured real output of all three formats --
#       `ip neigh` (Linux), `arp -an` (macOS, including its abbreviated `0:15:5d:...`
#       octets and `(incomplete)` rows) and `arp -a` (Windows dashes). It found the right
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
#   ./ops/find-camera.sh                                  # defaults below
#   ./ops/find-camera.sh --mac f8:20:97:6a:16:8f --subnet 192.168.1
#   ./ops/find-camera.sh --subnet 192.168.137 --user admin
#
# No password is asked for and none is needed: this finds an address, it does not open a
# stream. ops/push-camera.sh is the one that needs credentials.

set -euo pipefail

# Dashes or colons, upper or lower case -- normalised before comparison, so the address
# you copied off a Windows `arp -a` (which prints dashes) is accepted here unchanged.
MAC="f8-20-97-6a-16-8f"
# Windows Internet Connection Sharing hands out 192.168.137.x. A router is usually
# 192.168.0.x or 192.168.1.x. A camera on its factory static is 192.168.1.108.
SUBNET="192.168.137"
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
        --mac) MAC="$2"; shift 2 ;;
        --subnet) SUBNET="$2"; shift 2 ;;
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
# Normalise a MAC to twelve lowercase hex digits, so f8-20-97-6a-16-8f,
# f8:20:97:6a:16:8f and F820976A168F all compare equal. Windows prints dashes, macOS
# and Linux print colons, and people write down whichever they saw.
norm_mac() { printf '%s' "$1" | tr 'A-F' 'a-f' | tr -cd '0-9a-f'; }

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

WANT="$(norm_mac "$MAC")"
if [ ${#WANT} -ne 12 ]; then
    bad "'$MAC' is not a MAC address: it has ${#WANT} hex digits, not 12."
    say "Expected something like f8:20:97:6a:16:8f (colons or dashes, either case)."
    exit 1
fi

# The subnet is the first three octets, so it is checked as an address ending .1
if ! valid_ipv4 "$SUBNET.1"; then
    bad "'$SUBNET' is not the first three octets of an IPv4 address."
    say "Expected something like 192.168.137 -- three numbers, no trailing dot."
    exit 1
fi

if ! have ping; then
    bad "ping is not installed, and the sweep needs it to populate the ARP table."
    say "macOS: ping ships with the system; if it is missing your PATH is wrong."
    say "Linux: sudo apt install iputils-ping"
    exit 1
fi

# `ip neigh` on Linux, BSD `arp -an` on macOS. macOS has no `ip` at all, which is the
# single most common reason a Linux-written script fails on a Mac.
ARP_READER=""
if have ip; then
    ARP_READER="ip"
elif have arp; then
    ARP_READER="arp"
else
    bad "Neither 'ip' nor 'arp' is installed, so the ARP table cannot be read."
    say "Install one of them:  $BREW_HINT"
    exit 1
fi

printf 'Sweeping %s.1-254 for %s ...\n' "$SUBNET" "$MAC"
say "(a camera needs ~90s from power-on: it boots first, asks for an address second)"

# All 254 at once. Sequentially, even at a 300 ms timeout, this is over a minute of
# standing in a mill waiting; in parallel it is about as long as the timeout.
for n in $(seq 1 254); do
    ping "${PING_WAIT_ARGS[@]}" "$SUBNET.$n" >/dev/null 2>&1 &
done
wait 2>/dev/null || true

# ---------------------------------------------------------------------------------
# Read the table. Both formats put the address and the MAC on one line, in different
# orders, so each is parsed with its own expression rather than one clever shared one.
#   Linux  `ip neigh`: 192.168.1.108 dev eth0 lladdr f8:20:97:6a:16:8f REACHABLE
#   macOS  `arp -an` : ? (192.168.1.108) at f8:20:97:6a:16:8f on en5 ifscope [ethernet]
# ---------------------------------------------------------------------------------
if [ "$ARP_READER" = "ip" ]; then
    TABLE="$(ip neigh show 2>/dev/null || true)"
else
    # -a numeric-ish on both BSD and net-tools; -n stops it trying to reverse-resolve
    # every address, which on a mill LAN with no DNS is a multi-second stall per row.
    # UNVERIFIED (macOS): flag spelling read off arp(8), not run.
    TABLE="$(arp -an 2>/dev/null || arp -a 2>/dev/null || true)"
fi

if [ -z "$TABLE" ]; then
    bad "The ARP table came back empty, which means the read itself failed."
    say "Run it by hand and see what it says:"
    if [ "$ARP_READER" = "ip" ]; then say "  ip neigh show"; else say "  arp -an"; fi
    exit 1
fi

# Find the line whose MAC, once normalised, equals the one we want. Then take the first
# dotted quad on that line as the address.
#
# Deliberately a two-step match rather than one regex. The PowerShell twin carries a note
# about a one-liner version of itself that printed `http://1` -- it had indexed the first
# CHARACTER of a string instead of the first element of a list, and produced a plausible
# wrong answer instead of failing. A check that is confidently wrong is worse than one
# that crashes, so this one extracts, then validates, then uses.
IP=""
while IFS= read -r line; do
    [ -n "$line" ] || continue
    line_macs="$(printf '%s' "$line" | grep -oE '([0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2}' || true)"
    [ -n "$line_macs" ] || continue
    while IFS= read -r m; do
        [ -n "$m" ] || continue
        if [ "$(norm_mac "$m")" = "$WANT" ]; then
            IP="$(printf '%s' "$line" | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1 || true)"
            break
        fi
    done <<EOF
$line_macs
EOF
    [ -n "$IP" ] && break
done <<EOF
$TABLE
EOF

if [ -z "$IP" ]; then
    printf '\n'
    bad "Not found."
    say "Is anything transmitting at all? Above zero means the camera is alive and asking"
    say "for an address that nothing is handing out. Zero means it did not boot, so"
    say "power-cycle the injector and wait two full minutes."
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
    say "Then widen the search. The camera may not be on $SUBNET at all:"
    say "  ./ops/find-camera.sh --subnet 192.168.1     # factory static range"
    exit 1
fi

# Validate before printing. See the note above about confidently wrong answers.
if ! valid_ipv4 "$IP"; then
    bad "Found the MAC but could not read an address out of the ARP table."
    exit 1
fi

printf '\n'
good "Camera at $IP"
printf '\n'
say "Web page   http://$IP"
say "RTSP       rtsp://${CAMERA_USER}:<password>@${IP}:554${STREAM_PATH}"
printf '\n'
say "The stream path above is the one MEASURED WORKING on the real CP Plus camera."
say "The documented Dahua path -- /cam/realmonitor?channel=1&subtype=1 -- returned 404 on"
say "it, as did eleven other candidates. Do not sweep paths: the camera prints its own"
say "correct format on its web page under Setting > Network > Port. Read it off there."
printf '\n'
say "Relay it   ./ops/push-camera.sh --camera-ip $IP"
printf '\n'
say "Stop it moving: in the camera, Setting > Network > TCP/IP > Mode Static,"
say "IP $SUBNET.50, mask 255.255.255.0, gateway $SUBNET.1. Then this script is"
say "only ever needed once."
