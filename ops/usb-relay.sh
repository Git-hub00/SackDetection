#!/usr/bin/env bash
# Phone camera -> USB cable -> this machine -> the cloud VM. No Larix, no watermark.
#
# The counting stack runs on a VM. A USB cable ends at this machine, so the cable
# alone cannot deliver anything to the VM — something here has to carry the last hop.
# adb brings the phone's stream down the cable, ffmpeg pushes it to the VM's ingest,
# and the VM cannot tell the difference between this and the phone app it replaces.
#
# Nothing changes on the VM: the stream arrives at the same address under the same
# name, so the camera row, its calibration and the open session keep working.
#
# Fixes the Larix watermark. Does NOT fix the ~1.7 fps analysis rate — that is the
# detector needing ~0.75 s per frame on the VM's CPUs, and a cable cannot change it.
set -uo pipefail

TARGET="${TARGET:-}"
VM_HOST="${VM_HOST:-}"
PHONE_PORT="${PHONE_PORT:-8080}"
HOST_PORT="${HOST_PORT:-8080}"
ONCE="${ONCE:-}"

while [ $# -gt 0 ]; do
    case "$1" in
        --target) TARGET="$2"; shift 2 ;;
        --vm-host) VM_HOST="$2"; shift 2 ;;
        --phone-port) PHONE_PORT="$2"; shift 2 ;;
        --host-port) HOST_PORT="$2"; shift 2 ;;
        --once) ONCE=1; shift ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

fail() { printf '\n  X  %s\n' "$1" >&2; [ $# -gt 1 ] && printf '     %s\n' "$2" >&2; printf '\n' >&2; exit 1; }
ok()   { printf '  OK  %s\n' "$1"; }
step() { printf '==> %s\n' "$1"; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -z "$TARGET" ]; then
    env_file="$here/../.env"
    user=""; pass=""
    if [ -f "$env_file" ]; then
        user=$(grep -E '^\s*MTX_PUBLISH_USER\s*=' "$env_file" | head -1 | cut -d= -f2- | tr -d ' \r')
        pass=$(grep -E '^\s*MTX_PUBLISH_PASS\s*=' "$env_file" | head -1 | cut -d= -f2- | tr -d ' \r')
    fi
    [ -n "$VM_HOST" ] && [ -n "$user" ] && [ -n "$pass" ] || fail \
        "I do not know where to send the video." \
        "Use --target 'rtmp://<vm-ip>:1935/phone/live?user=<user>&pass=<pass>'"
    TARGET="rtmp://${VM_HOST}:1935/phone/live?user=${user}&pass=${pass}"
fi
# Masked wherever it is printed: this output gets pasted into chats.
SHOWN=$(printf '%s' "$TARGET" | sed 's/\(pass=\)[^&]*/\1***/')

printf '\n  Phone -> USB cable -> this machine -> %s\n\n' "${SHOWN%%\?*}"

step "Checking the two tools this needs"
command -v adb >/dev/null 2>&1 || fail "adb is not installed (it carries the video down the cable)." \
    "Debian/Ubuntu: sudo apt install adb    macOS: brew install android-platform-tools"
ok "adb found"
command -v ffmpeg >/dev/null 2>&1 || fail "ffmpeg is not installed (it sends the video to the VM)." \
    "Debian/Ubuntu: sudo apt install ffmpeg    macOS: brew install ffmpeg"
ok "ffmpeg found"

step "Looking for your phone"
devices=$(adb devices | tail -n +2 | grep -v '^\s*$' || true)
if printf '%s' "$devices" | grep -q 'unauthorized'; then
    # Distinguished from "not plugged in": they look identical from here, and the fix
    # is entirely on the phone's screen.
    fail "The phone is plugged in but has not allowed this machine." \
         "Look at the phone: tick 'Always allow from this computer' and press Allow."
fi
count=$(printf '%s' "$devices" | grep -c 'device$' || true)
[ "$count" -ge 1 ] || fail "No phone found on the cable." \
    "1. Is it a DATA cable? 2. Developer options -> USB debugging = ON. 3. Replug."
[ "$count" -le 1 ] || fail "More than one Android device is connected." "Unplug the others."
ok "phone connected and authorised"

step "Opening the tunnel through the cable"
adb forward --remove "tcp:$HOST_PORT" >/dev/null 2>&1 || true
adb forward "tcp:$HOST_PORT" "tcp:$PHONE_PORT" >/dev/null || fail "adb forward failed." "Replug the cable and retry."
ok "localhost:$HOST_PORT now reaches the phone's port $PHONE_PORT"

# Forwarding a dead port succeeds silently, so the tunnel opening proves nothing.
step "Asking the phone whether the camera server is running"
curl -fsS --max-time 6 "http://127.0.0.1:$HOST_PORT/status.json" >/dev/null 2>&1 \
    || fail "Nothing answered on the phone's port $PHONE_PORT." \
            "On the phone: open IP Webcam, scroll down, press 'Start server', leave it open."
ok "IP Webcam is serving"

# Probed rather than assumed: IP Webcam's endpoints differ between versions, and a
# hard-coded guess fails as "no video" with nothing to point at.
step "Finding the phone's video stream"
probe() {
    timeout 9 ffprobe -v error -select_streams v:0 -show_entries stream=codec_name \
        -of default=nw=1:nk=1 $2 -i "$1" 2>/dev/null | head -1
}
CHOSEN_URL=""; CHOSEN_EXTRA=""; CHOSEN_CODEC=""; CHOSEN_NAME=""
for entry in \
    "rtsp://127.0.0.1:$HOST_PORT/h264_ulaw.sdp|-rtsp_transport tcp|RTSP h264" \
    "rtsp://127.0.0.1:$HOST_PORT/h264_pcm.sdp|-rtsp_transport tcp|RTSP h264 (pcm)" \
    "http://127.0.0.1:$HOST_PORT/video||MJPEG"
do
    url=${entry%%|*}; rest=${entry#*|}; extra=${rest%%|*}; name=${rest#*|}
    codec=$(probe "$url" "$extra")
    if [ -n "$codec" ]; then
        CHOSEN_URL="$url"; CHOSEN_EXTRA="$extra"; CHOSEN_CODEC="$codec"; CHOSEN_NAME="$name"; break
    fi
    printf '     ...%s did not answer\n' "$name"
done
[ -n "$CHOSEN_URL" ] || fail "The phone is serving, but no video stream could be opened." \
    "In IP Webcam leave 'Login/password' blank, then press Start server again."
ok "using $CHOSEN_NAME - codec $CHOSEN_CODEC"

# H264 is copied through untouched: no re-encode means almost no CPU here and the
# picture the model sees is the picture the phone captured. MJPEG must be converted,
# because RTMP cannot carry it.
if [ "$CHOSEN_CODEC" = "h264" ]; then
    ENCODE=(-c:v copy)
    NOTE="passing the video through untouched (no quality loss, almost no CPU)"
else
    ENCODE=(-c:v libx264 -preset veryfast -tune zerolatency -g 30 -b:v 2500k)
    NOTE="converting $CHOSEN_CODEC to H264 (RTMP cannot carry $CHOSEN_CODEC)"
fi

printf '\n'
step "Sending to the VM - $NOTE"
printf '     %s\n' "$SHOWN"
printf '     Leave this running. Press Ctrl+C to stop.\n\n'

while :; do
    started=$(date +%s)
    # CHOSEN_EXTRA is a deliberate two-word option pair, so it must stay unquoted.
    # (The directive below has to be a line of its own: shellcheck reads everything
    # after `disable=` as key=value pairs, so prose on the same line makes it discard
    # the directive entirely and the suppression silently stops working.)
    # shellcheck disable=SC2086
    ffmpeg -nostdin -loglevel warning $CHOSEN_EXTRA -i "$CHOSEN_URL" "${ENCODE[@]}" -an -f flv "$TARGET"
    [ -n "$ONCE" ] && break
    # A dropped stream is normal: the cable gets nudged, the phone's screen sleeps.
    # Reconnecting is the difference between a relay and a demo.
    printf '\n  ! the stream stopped after %ss - reconnecting in 2s (Ctrl+C to quit)\n' "$(( $(date +%s) - started ))"
    sleep 2
done
