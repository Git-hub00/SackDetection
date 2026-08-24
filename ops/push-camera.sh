#!/usr/bin/env bash
# Relays a camera on THIS machine's local network up to the counting stack.
#
# macOS / Linux twin of ops/push-camera.ps1. Keep the two in step.
#
# ---------------------------------------------------------------------------------
# READ THIS FIRST: YOU MAY NOT NEED THIS SCRIPT AT ALL
# ---------------------------------------------------------------------------------
# This script exists for ONE situation: the counting stack is running somewhere that
# cannot reach your camera -- in practice, on the Azure VM. Measured from inside the
# deployed api container, against a real camera on somebody's laptop:
#
#     elapsed 8.0s   ok=False   failure=not_decodable
#     Stream timeout triggered after 8012.8 ms
#
# Nothing was wrong with that camera. `192.168.x.x` means "on the network of whoever is
# asking", and the VM is asking from a data centre. The packets had nowhere to go.
#
# IF YOU ARE RUNNING THE STACK LOCALLY -- on the laptop or the mill PC, per
# docs/LOCAL-SETUP.md -- AND THAT MACHINE IS ON THE SAME LAN AS THE CAMERA, then the
# stack reaches the camera directly. Add a camera in the dashboard, paste the RTSP URL,
# and it connects. NO RELAY. NO ffmpeg. NO INGEST CREDENTIALS. Do not run this script.
#
# Use this script only when something between the stack and the camera cannot be crossed.
# ---------------------------------------------------------------------------------
#
# WHAT THIS DOES THAT DOING IT BY HAND DOES NOT
#
#   * URL-ENCODES THE PASSWORDS. The password sits inside a URL, so a character that ends
#     the authority ends the address with it. Measured against a URL parser: a raw `/`,
#     `?` or `#` breaks the URL outright -- `rtsp://admin:Mill/North@10.0.0.5:554/live`
#     does not parse at all, because the authority stops at the first `/` and the port
#     becomes the text `Mill`. The stream then fails in a way that looks EXACTLY like a
#     wrong password and is not one. A raw `@` is NOT one of these: the parser splits
#     userinfo at the LAST `@`, so `Mill@North` survives unencoded. Everything outside
#     `A-Za-z0-9.~_-` is encoded anyway, so there is one rule to remember instead of a
#     list of exceptions to it.
#   * PROVES THE CAMERA WITH ffprobe BEFORE STARTING THE RELAY, so a camera fault and a
#     relay fault cannot be confused for each other.
#   * FINDS THE STREAM PATH RATHER THAN GUESSING IT. A 404 means RTSP answered and the
#     password worked and only the path is wrong, so a 404 on the configured path is not
#     fatal here: the known candidates are swept, the one that answers is reported and
#     used. THE SWEEP IS THE FALLBACK, NOT THE ANSWER -- the camera prints its own correct
#     format on its web page under Setting > Network > Port, and on the first real camera
#     twelve paths were guessed by hand while that page sat there stating the right one.
#   * FINDS THE CAMERA BY MAC when you do not give it an address, because a camera on
#     DHCP moves -- one moved four times in an afternoon.
#   * RESTARTS THE RELAY if it drops, because a mounted camera gets knocked and a cable
#     gets nudged, and a silent stop reads as a counting fault.
#
# Nothing is written to disk and NO PASSWORD IS ACCEPTED AS AN ARGUMENT, so credentials
# do not land in shell history or in the process list. You will be prompted.
#
# WHAT IS VERIFIED, AND WHAT IS NOT
#   Verified by running, on Linux:
#     * argument parsing, --help, and the refusal of a password given as an argument;
#     * the URL-encoder -- Mill/North -> Mill%2FNorth, a:b/c?d#e%f -> a%3Ab%2Fc%3Fd%23e%25f,
#       round-tripped through a URL parser back to the right host, user and password;
#     * MAC normalisation and IPv4 validation (999.999.1.1 rejected);
#     * the ARP table parser, against captured real output of `ip neigh`, `arp -an`
#       (macOS format) and `arp -a` (Windows dashes);
#     * mask(), against the real credential-bearing line ffprobe emits;
#     * the stream-path sweep, against an unreachable address: every candidate is tried,
#       each failure is named, and the run ends in the 404 guidance rather than hanging.
#       No camera here returns 404, so the SUCCESS branch of the sweep is not verified;
#     * the ffprobe invocation, against an unreachable address -- this ffmpeg accepts the
#       flags and exits 1 rather than hanging;
#     * `bash -n` and `shellcheck` clean.
#
#   NOT verified, anywhere: the discovery sweep and the relay itself. The host this was
#   written on has no `ping`, `arp`, `ip` or `ifconfig`, no camera and no ingest to
#   publish to. The macOS branches are written from the macOS man pages, not from a run,
#   and are marked "# UNVERIFIED (macOS)" where they appear.
#
# USAGE
#   ./ops/push-camera.sh                                   # discover, then prompt
#   ./ops/push-camera.sh --camera-ip 192.168.1.108
#   ./ops/push-camera.sh --camera-ip 192.168.1.108 --vm-host 203.0.113.10
#   ./ops/push-camera.sh --camera-ip 192.168.1.108 --reencode       # camera sends H.265
#
#   Addresses above are examples. 192.168.1.108 is a common factory static; yours is
#   whatever the camera actually answers on -- ops/find-camera.sh will tell you.

set -euo pipefail

CAMERA_IP=""
VM_HOST=""
INGEST_PATH="phone/live"
# NEITHER documented path is a winner and this one is not treated as one.
# /cam/realmonitor?channel=1&subtype=1 is right on most Dahua-OEM units and returned 404
# on the real CP Plus camera this was written against; /video/live?channel=1&subtype=1 is
# right on that one and wrong on the others. Hard-coding either overfits to one camera, so
# a 404 here costs one extra probe rather than a failure: STREAM_PATH_CANDIDATES below is
# swept and the path that answers is reported and used.
# THE AUTHORITY IS THE CAMERA, NOT THIS LINE. Setting > Network > Port prints the unit's
# own RTSP format string. Read it off there and pass --stream-path. See ops/first-camera.md.
# Identical to $StreamPath in ops/push-camera.ps1: the two are twins, and a default that
# differed by platform is how the pair came to disagree in the first place.
STREAM_PATH="/cam/realmonitor?channel=1&subtype=1"
# Swept in this order when the configured path 404s. Same twelve, same order, in the .ps1.
STREAM_PATH_CANDIDATES=(
    "/cam/realmonitor?channel=1&subtype=0"
    "/cam/realmonitor?channel=1&subtype=1"
    "/video/live?channel=1&subtype=0"
    "/video/live?channel=1&subtype=1"
    "/Streaming/Channels/101"
    "/Streaming/Channels/102"
    "/live"
    "/live/ch0"
    "/h264/ch1/main/av_stream"
    "/stream1"
    "/video1"
    "/media/video1"
)
CAMERA_USER="admin"
CAMERA_MAC=""
SUBNET=""
REENCODE=0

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
        --camera-ip) CAMERA_IP="$2"; shift 2 ;;
        --vm-host) VM_HOST="$2"; shift 2 ;;
        --ingest-path) INGEST_PATH="$2"; shift 2 ;;
        --stream-path) STREAM_PATH="$2"; shift 2 ;;
        --camera-user) CAMERA_USER="$2"; shift 2 ;;
        --mac) CAMERA_MAC="$2"; shift 2 ;;
        --subnet) SUBNET="$2"; shift 2 ;;
        --reencode) REENCODE=1; shift ;;
        -h|--help) usage 0 ;;
        # Refused explicitly rather than ignored: somebody WILL try, and a password in
        # argv is readable by every process on the machine and lands in shell history.
        --camera-pass|--password|--pass|--ingest-pass|--ingest-user)
            printf 'Refusing %s: credentials are never taken as arguments.\n' "$1" >&2
            printf 'They would land in your shell history and in the process list.\n' >&2
            printf 'You will be prompted for them instead.\n' >&2
            exit 2 ;;
        *) printf 'unknown argument: %s\n' "$1" >&2; usage 2 ;;
    esac
done

# Empty argument prints a bare newline, not two spaces and a newline.
say()   { if [ -z "${1:-}" ]; then printf '\n'; else printf '  %s\n' "$1"; fi; }
head_() { printf '\n== %s\n' "$1"; }
bad()   { printf '  X  %s\n' "$1" >&2; }
good()  { printf '  OK %s\n' "$1"; }

have() { command -v "$1" >/dev/null 2>&1; }

OS="$(uname -s)"
case "$OS" in
    Darwin)
        FFMPEG_HINT="brew install ffmpeg"
        IFACE_HINT="networksetup -listallhardwareports    # or: ifconfig -a"
        ;;
    Linux)
        FFMPEG_HINT="sudo apt install ffmpeg    # Fedora/RHEL: sudo dnf install ffmpeg"
        IFACE_HINT="ip -brief address    # or: ifconfig -a"
        ;;
    *)
        bad "Unsupported OS: $OS"
        say "This script covers macOS and Linux. On Windows use ops/push-camera.ps1."
        exit 1 ;;
esac

# ---------------------------------------------------------------------------------
# 1. Where is the video going?
# ---------------------------------------------------------------------------------
head_ "Where the video is going"
if [ -z "$VM_HOST" ]; then
    bad "No --vm-host given, so I do not know where to push the stream."
    say ""
    say "If the stack is running ON THIS MACHINE or anywhere on this LAN, you do not want"
    say "this script at all -- add the camera in the dashboard and paste the RTSP URL:"
    say ""
    say "    rtsp://${CAMERA_USER}:<password>@<camera-ip>:554${STREAM_PATH}"
    say ""
    say "That connects directly. See docs/LOCAL-SETUP.md, 'Cameras on a local stack'."
    say ""
    say "If the stack really is remote and unable to reach the camera, give it its address:"
    say "    ./ops/push-camera.sh --vm-host <the-stack-public-address> --camera-ip <camera>"
    exit 2
fi
say "target host : $VM_HOST (RTMP ingest, port 1935, path $INGEST_PATH)"

# ---------------------------------------------------------------------------------
# 2. The camera's address
# ---------------------------------------------------------------------------------
# There is no Internet Connection Sharing step here, and that is deliberate. The
# PowerShell twin restarts the Windows `SharedAccess` service, which is what hands the
# camera an address on a direct laptop link. macOS and Linux have no equivalent service
# to restart -- macOS uses System Settings > General > Sharing > Internet Sharing, Linux a
# NetworkManager "shared" connection -- so inventing a command here would be inventing a
# command. If nothing is handing out addresses, the camera sits on its factory static
# (usually 192.168.1.108) and you put this machine on that subnet by hand; see
# ops/first-camera.md section 2b.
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

if [ -z "$CAMERA_IP" ]; then
    head_ "Finding the camera"
    if [ -z "$CAMERA_MAC" ] || [ -z "$SUBNET" ]; then
        bad "No --camera-ip, and discovery needs both --mac and --subnet."
        say "Find it once and it never changes:"
        say "    ./ops/find-camera.sh --mac <aa:bb:cc:dd:ee:ff> --subnet 192.168.137"
        say "Interfaces on this machine:  $IFACE_HINT"
        exit 2
    fi
    have ping || { bad "ping is not installed; discovery needs it."; exit 1; }
    WANT="$(norm_mac "$CAMERA_MAC")"
    [ ${#WANT} -eq 12 ] || { bad "'$CAMERA_MAC' is not a MAC address."; exit 1; }

    case "$OS" in
        # UNVERIFIED (macOS): -W is MILLISECONDS on macOS ping(8) and SECONDS on Linux
        # iputils ping(8). Same letter, three orders of magnitude apart.
        Darwin) PING_ARGS=(-c 1 -W 300) ;;
        *)      PING_ARGS=(-c 1 -W 1) ;;
    esac

    say "sweeping $SUBNET.1-254 for $CAMERA_MAC"
    say "(a camera needs ~90s from power-on: it boots first, asks for an address second)"
    for n in $(seq 1 254); do
        ping "${PING_ARGS[@]}" "$SUBNET.$n" >/dev/null 2>&1 &
    done
    wait 2>/dev/null || true

    # Replies are discarded; ARP is what proves something is on the wire. Firmware that
    # ignores ICMP entirely is common and still answers ARP.
    if have ip; then
        TABLE="$(ip neigh show 2>/dev/null || true)"
    elif have arp; then
        # UNVERIFIED (macOS): flag spelling read off arp(8), not run.
        TABLE="$(arp -an 2>/dev/null || arp -a 2>/dev/null || true)"
    else
        bad "Neither 'ip' nor 'arp' is installed, so the ARP table cannot be read."
        exit 1
    fi

    while IFS= read -r line; do
        [ -n "$line" ] || continue
        macs="$(printf '%s' "$line" | grep -oE '([0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2}' || true)"
        [ -n "$macs" ] || continue
        while IFS= read -r m; do
            [ -n "$m" ] || continue
            if [ "$(norm_mac "$m")" = "$WANT" ]; then
                CAMERA_IP="$(printf '%s' "$line" | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1 || true)"
                break
            fi
        done <<EOF
$macs
EOF
        [ -n "$CAMERA_IP" ] && break
    done <<EOF
$TABLE
EOF

    if [ -z "$CAMERA_IP" ]; then
        bad "Nothing with that MAC answered on $SUBNET."
        say "ops/find-camera.sh prints the full diagnosis, including how to tell a camera"
        say "that has not booted from one that booted and got no address."
        exit 1
    fi
    good "using $CAMERA_IP"
fi

valid_ipv4 "$CAMERA_IP" || {
    bad "'$CAMERA_IP' is not an IPv4 address."
    exit 1
}

# ---------------------------------------------------------------------------------
# 3. ffmpeg
# ---------------------------------------------------------------------------------
head_ "ffmpeg"
have ffmpeg  || { bad "ffmpeg is not on PATH.";  say "Install it:  $FFMPEG_HINT"; exit 1; }
have ffprobe || { bad "ffprobe is not on PATH."; say "Install it:  $FFMPEG_HINT"; exit 1; }
good "$(ffmpeg -version 2>&1 | head -1)"

# ---------------------------------------------------------------------------------
# 4. Credentials, typed rather than stored
# ---------------------------------------------------------------------------------
head_ "Credentials"
say "Nothing here is saved, echoed, or passed as a command-line argument."
if [ ! -t 0 ]; then
    bad "Standard input is not a terminal, so the passwords cannot be read safely."
    say "Run this from an interactive shell. Piping a password in would put it somewhere."
    exit 1
fi
printf '  Camera password for %s: ' "$CAMERA_USER"
IFS= read -rs CAM_PASS; printf '\n'
printf '  Ingest publish user   (MTX_PUBLISH_USER on the server): '
IFS= read -r PUB_USER
printf '  Ingest publish password (MTX_PUBLISH_PASS): '
IFS= read -rs PUB_PASS; printf '\n'
[ -n "$CAM_PASS" ] || { bad "Empty camera password."; exit 1; }
[ -n "$PUB_USER" ] || { bad "Empty ingest user."; exit 1; }
[ -n "$PUB_PASS" ] || { bad "Empty ingest password."; exit 1; }

# THE important function. `/ ? #` end the authority of a URL and the password sits inside
# the authority, so an unencoded one of those makes the address unparseable -- measured:
# the port of `rtsp://admin:Mill/North@10.0.0.5:554/live` comes out as the text `Mill` --
# and the stream then fails in a way that looks exactly like a wrong password. `@` and `:`
# do parse correctly (userinfo splits at the last `@`, user from password at the first
# `:`), and are encoded anyway so that there is one rule here and not three.
# Verified on Linux against Mill/North -> Mill%2FNorth, round-tripped through a URL parser.
#
# Note for anyone reading a working URL back: a URL parser does NOT percent-decode the
# password it hands you, so a `%40` here stays `%40` there. ffmpeg does the decoding.
# ASCII passwords only: this walks bytes, so a non-ASCII character is encoded byte-wise,
# which is what RFC 3986 wants but has not been tested against a camera.
urlencode() {
    local s="$1" out='' i c
    local LC_ALL=C
    for (( i = 0; i < ${#s}; i++ )); do
        c="${s:i:1}"
        case "$c" in
            [a-zA-Z0-9.~_-]) out="$out$c" ;;
            *) out="$out$(printf '%%%02X' "'$c")" ;;
        esac
    done
    printf '%s' "$out"
}

CAM_PASS_ENC="$(urlencode "$CAM_PASS")"
PUB_USER_ENC="$(urlencode "$PUB_USER")"
PUB_PASS_ENC="$(urlencode "$PUB_PASS")"

# ffmpeg and ffprobe echo the URL they were given -- credentials and all -- into their own
# error text. Verified: a failed probe printed its whole URL back, credentials included --
#     rtsp://admin:<the encoded password>@192.0.2.1:554/...: Connection refused
# So every line of their output goes through this before it is displayed. The repository
# already holds this line: a camera refusal from the API quotes the address with the
# username and password replaced, because a password in a log line is a leaked password
# whether or not anyone meant to log it.
mask() {
    sed -e "s|:${CAM_PASS_ENC}@|:...@|g" \
        -e "s|pass=${PUB_PASS_ENC}|pass=...|g" \
        -e "s|user=${PUB_USER_ENC}|user=...|g"
}

# A function rather than one assignment, because the sweep below may settle on a
# different stream path and the relay must then use THAT url, not the one first built.
rtsp_for() { printf 'rtsp://%s:%s@%s:554%s' "$CAMERA_USER" "$CAM_PASS_ENC" "$CAMERA_IP" "$1"; }

RTSP="$(rtsp_for "$STREAM_PATH")"
RTMP="rtmp://${VM_HOST}:1935/${INGEST_PATH}?user=${PUB_USER_ENC}&pass=${PUB_PASS_ENC}"
say "camera : rtsp://${CAMERA_USER}:...@${CAMERA_IP}:554${STREAM_PATH}"
say "target : rtmp://${VM_HOST}:1935/${INGEST_PATH}?user=...&pass=..."

# ---------------------------------------------------------------------------------
# 5. Prove the camera before blaming the relay
# ---------------------------------------------------------------------------------
head_ "Proving the camera"
say "ffprobe first, so a camera fault and a relay fault cannot be confused."
# -timeout is microseconds for the rtsp demuxer. -rtsp_transport tcp because UDP drops
# packets and smears the picture in a way that reads as a detector fault.
PROBE=""
probe_path() {          # $1 stream path, $2 -timeout in microseconds; sets PROBE
    local rc
    set +e
    PROBE="$(ffprobe -v error -rtsp_transport tcp -timeout "$2" \
        -select_streams v:0 -show_entries stream=codec_name,width,height \
        -of default=nw=1 "$(rtsp_for "$1")" 2>&1)"
    rc=$?
    set -e
    return "$rc"
}

if probe_path "$STREAM_PATH" 8000000; then PROBE_RC=0; else PROBE_RC=$?; fi
PROBE_FIRST="$PROBE"

# A 404 is the one failure worth acting on rather than only reporting: it means RTSP
# answered AND the password worked, and only the path is wrong. So the known candidates
# are swept and the one that answers is used. A wrong default therefore costs one extra
# probe instead of a run that stops.
if [ "$PROBE_RC" -ne 0 ] && printf '%s' "$PROBE_FIRST" | grep -q '404'; then
    bad "404 on $STREAM_PATH -- RTSP answered and the password worked. The PATH is wrong."
    say ""
    say "THE CAMERA ALREADY KNOWS THE ANSWER. Open http://${CAMERA_IP}/ and read"
    say "Setting > Network > Port. It prints this unit's own RTSP format string:"
    say "    RTSP Format: rtsp://<Username>:<Password>@<IP Address>:554/video/live?channel=1&subtype=0"
    say "That page is the authority. On the first real camera twelve paths were guessed by"
    say "hand while that page sat there stating the right one. The sweep below is the"
    say "FALLBACK, for when you cannot get into the camera's web page at all."
    say ""
    say "sweeping ${#STREAM_PATH_CANDIDATES[@]} known paths, up to 4s each"
    for cand in "${STREAM_PATH_CANDIDATES[@]}"; do
        # `if`, not `[ ... ] && continue`: under `set -e` a false test as the last command
        # of the loop body ends the script instead of skipping one candidate.
        if [ "$cand" = "$STREAM_PATH" ]; then continue; fi
        if probe_path "$cand" 4000000; then
            PROBE_RC=0
            STREAM_PATH="$cand"
            good "answered: $cand"
            say "using it for this run. Next time pass it directly:"
            say "    --stream-path '$cand'"
            say "and confirm it against Setting > Network > Port, which is the authority."
            break
        fi
        say "no answer: $cand"
    done
    # The relay must use the path that answered, not the one first built.
    RTSP="$(rtsp_for "$STREAM_PATH")"
    if [ "$PROBE_RC" -ne 0 ]; then
        # The configured path's error, not the last candidate's: that is the one that
        # says what the camera did, and the sweep's tail is all the same 404.
        PROBE="$PROBE_FIRST"
        bad "None of the ${#STREAM_PATH_CANDIDATES[@]} known paths answered either."
    fi
fi

if [ "$PROBE_RC" -ne 0 ]; then
    bad "The camera did not answer."
    printf '%s\n' "$PROBE" | mask | while IFS= read -r l; do say "$l"; done
    printf '\n'
    say "READ THE ERROR IN THE ORDER THEY ARRIVE. Each is progress over the one above it,"
    say "and nothing in the messages themselves says so:"
    printf '\n'
    say "  connection reset, no RTSP reply at all"
    say "      'RTSP over TLS' is switched on in the camera. It is FACTORY-ENABLED on"
    say "      some CP Plus firmware: the camera accepts TCP on 554 and then resets the"
    say "      connection before any RTSP status line. Untick it --"
    say "      Setting > System > Safety > System Service > RTSP over TLS."
    say "      rtsps:// is not a supported transport anywhere in this product."
    say "      The tell: a wrong password gets a 401, so NO reply at all means the"
    say "      conversation never started."
    printf '\n'
    say "  401 Unauthorized"
    say "      RTSP works, the password did not. Note that a password containing @ is"
    say "      handled by this script, so that is NOT the cause here."
    printf '\n'
    say "  404 Not Found"
    say "      RTSP works, the password worked, the PATH is wrong -- and the sweep above"
    say "      already tried every path this script knows, so guessing is finished."
    say "      THE CAMERA PRINTS ITS OWN CORRECT FORMAT. Open http://${CAMERA_IP}/ and"
    say "      read Setting > Network > Port, which states it outright:"
    say "        RTSP Format: rtsp://<Username>:<Password>@<IP Address>:554/video/live?channel=1&subtype=0"
    say "      Pass that path as --stream-path. On the camera this was written against it"
    say "      was /video/live?channel=1&subtype=1, NOT the documented Dahua"
    say "      /cam/realmonitor?channel=1&subtype=1 -- which is why neither is hard-coded"
    say "      as the answer and why that page, not this list, is the authority."
    printf '\n'
    say "  timeout / no route"
    say "      wrong address, or the camera stopped answering. ./ops/find-camera.sh"
    exit 1
fi

printf '%s\n' "$PROBE" | mask | while IFS= read -r l; do good "$l"; done

if printf '%s' "$PROBE" | grep -qi 'hevc'; then
    bad "This camera is sending H.265, which the FLV ingest format cannot carry."
    say "H.265 is a common factory default and it CANNOT be stream-copied into FLV."
    say "Better: set the SUB-STREAM to H.264 in the camera, Setting > Camera > Video."
    say "Or re-run with --reencode to convert here, at the cost of CPU."
    [ "$REENCODE" -eq 1 ] || exit 1
fi

# ---------------------------------------------------------------------------------
# 6. Relay, and keep it up
# ---------------------------------------------------------------------------------
head_ "Relaying -- leave this window open"
say "Closing it stops the stream, and the camera tile goes Offline within seconds."
say "That is the system reporting the truth, not a fault."
say "Ctrl+C to stop."
say ""
# ffmpeg's output below is deliberately NOT piped through mask(). Its progress line ends
# in a carriage return rather than a newline, so any line-oriented filter holds the whole
# thing back until the process exits -- and a moving `frame=` counter is the one signal
# that says the relay is working. Keeping it live is worth more than masking it.
say "NOTE: if ffmpeg errors below, its message may quote the stream URL with the"
say "encoded camera password in it. Do not paste this window into a chat or a ticket"
say "without deleting that line."

if [ "$REENCODE" -eq 1 ]; then
    VCODEC=(-c:v libx264 -preset veryfast -tune zerolatency -b:v 1500k)
else
    VCODEC=(-c:v copy)
fi

attempt=0
while true; do
    attempt=$((attempt + 1))
    printf '\n'
    say "relay attempt $attempt -- $(date '+%H:%M:%S')"
    # -an: nothing here uses audio, and several camera audio codecs cannot go into FLV at
    # all, which makes ffmpeg fail for a reason unrelated to video.
    set +e
    ffmpeg -hide_banner -loglevel warning -stats \
        -rtsp_transport tcp -i "$RTSP" \
        -an "${VCODEC[@]}" -f flv "$RTMP"
    rc=$?
    set -e
    bad "relay stopped (exit $rc) -- retrying in 5s"
    sleep 5
done
