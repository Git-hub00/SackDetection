#!/usr/bin/env bash
# Put an Android phone's camera on the end of a USB cable and print the URL to paste.
# macOS / Linux twin of ops/usb-camera.ps1 — see that file and ops/usb-camera.md.
set -euo pipefail

PHONE_PORT=8080
HOST_PORT=8080

fail() {
    printf '\nFAILED: %s\n  Fix:  %s\n' "$1" "$2" >&2
    exit 1
}

echo "1/5  Looking for adb..."
command -v adb >/dev/null 2>&1 || fail \
    "adb is not installed or not on PATH." \
    "macOS: brew install android-platform-tools   Linux: sudo apt install adb"
echo "     found: $(command -v adb)"

echo "2/5  Looking for your phone..."
devices=$(adb devices | tail -n +2 | grep -v '^[[:space:]]*$' || true)
if grep -q 'unauthorized' <<<"$devices"; then
    fail "the phone is connected but not authorised." \
         "Unlock the phone and tap 'Allow USB debugging'. Tick 'Always allow'."
fi
ready=$(grep -c $'\tdevice$' <<<"$devices" || true)
[ "$ready" -ne 0 ] || fail \
    "no phone detected over USB." \
    "Enable Developer options -> USB debugging, then replug. A charge-only cable will not work."
[ "$ready" -eq 1 ] || fail \
    "more than one device is connected ($ready)." \
    "Unplug the others: this script must not guess which one is your camera."
echo "     connected: $(grep $'\tdevice$' <<<"$devices" | head -1)"

echo "3/5  Checking the camera app is serving on the phone..."
# Ask the phone's own TCP stack — `curl` is not always present on Android.
hex_port=$(printf ':%04X ' "$PHONE_PORT")
if ! adb shell "cat /proc/net/tcp /proc/net/tcp6 2>/dev/null" | grep -qi "$hex_port"; then
    fail "nothing is listening on port $PHONE_PORT on the phone." \
         "Open IP Webcam and tap 'Start server' at the bottom, then run this again."
fi
echo "     the phone is serving on port $PHONE_PORT"

echo "4/5  Opening the tunnel over the cable..."
adb forward --remove "tcp:$HOST_PORT" >/dev/null 2>&1 || true   # idempotent re-runs
adb forward "tcp:$HOST_PORT" "tcp:$PHONE_PORT" >/dev/null
echo "     localhost:$HOST_PORT  ->  phone:$PHONE_PORT"

echo "5/5  Proving it answers through the cable..."
curl -fsS --max-time 5 "http://127.0.0.1:$HOST_PORT" >/dev/null || fail \
    "the tunnel is open but the phone did not answer." \
    "Restart the server in IP Webcam, then run this again."

cat <<EOF

Ready.

  Preview it yourself:  http://127.0.0.1:$HOST_PORT

  Paste this as the camera's Stream URL:

      rtsp://host.docker.internal:$HOST_PORT/h264_ulaw.sdp

  host.docker.internal, NOT 127.0.0.1 — the containers have their own localhost,
  and 127.0.0.1 there means the container itself.

  Running without Docker? Use  rtsp://127.0.0.1:$HOST_PORT/h264_ulaw.sdp

  The tunnel dies when the cable is unplugged. Re-run this script after replugging;
  the camera row does not need recreating.
EOF
