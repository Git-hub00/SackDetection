# Put an Android phone's camera on the end of a USB cable and print the URL to paste.
#
#   .\ops\usb-camera.ps1
#
# What it does, and why each step is a check rather than an assumption: every one of
# these can fail silently and leave you with a camera row that never produces a frame,
# which this project treats as the worst possible outcome.
#
#   1. adb is installed                  -> otherwise nothing else can work
#   2. exactly one phone is authorised   -> "unauthorized" is the commonest failure and
#                                            looks identical to "not plugged in"
#   3. the RTSP app is actually serving  -> forwarding a dead port succeeds happily
#   4. the tunnel is up                  -> adb forward is silent on success
#   5. the port answers THROUGH it       -> the only proof that matters
#
# See ops/usb-camera.md for the phone-side setup and the Wi-Fi-free alternative.

$ErrorActionPreference = "Stop"
$PhonePort = 8080
$HostPort  = 8080

function Fail($message, $fix) {
    Write-Host ""
    Write-Host "FAILED: $message" -ForegroundColor Red
    Write-Host "  Fix:  $fix"
    exit 1
}

Write-Host "1/5  Looking for adb..."
$adb = Get-Command adb -ErrorAction SilentlyContinue
if (-not $adb) {
    Fail "adb is not installed or not on PATH." `
         "Install Android platform-tools: winget install Google.PlatformTools"
}
Write-Host "     found: $($adb.Source)"

Write-Host "2/5  Looking for your phone..."
# Skip the header line; keep only lines that name a state.
$lines = (& adb devices) | Select-Object -Skip 1 | Where-Object { $_ -match '\S' }
$ready = @($lines | Where-Object { $_ -match "`tdevice$" })
$unauthorised = @($lines | Where-Object { $_ -match "unauthorized" })

if ($unauthorised.Count -gt 0) {
    Fail "the phone is connected but not authorised." `
         "Unlock the phone and tap 'Allow USB debugging'. Tick 'Always allow'."
}
if ($ready.Count -eq 0) {
    Fail "no phone detected over USB." `
         "Enable Developer options -> USB debugging, then replug the cable. A charge-only cable will not work."
}
if ($ready.Count -gt 1) {
    Fail "more than one device is connected ($($ready.Count))." `
         "Unplug the others: this script must not guess which one is your camera."
}
Write-Host "     connected: $($ready[0])"

Write-Host "3/5  Checking the camera app is serving on the phone..."
# `adb shell curl` is not always present, so ask the phone's own TCP stack instead.
$listening = & adb shell "cat /proc/net/tcp /proc/net/tcp6 2>/dev/null" |
    Select-String -Pattern (":{0:X4} " -f $PhonePort) -Quiet
if (-not $listening) {
    Fail "nothing is listening on port $PhonePort on the phone." `
         "Open IP Webcam and tap 'Start server' at the bottom, then run this again."
}
Write-Host "     the phone is serving on port $PhonePort"

Write-Host "4/5  Opening the tunnel over the cable..."
& adb forward --remove tcp:$HostPort 2>$null | Out-Null   # idempotent re-runs
& adb forward tcp:$HostPort tcp:$PhonePort | Out-Null
Write-Host "     localhost:$HostPort  ->  phone:$PhonePort"

Write-Host "5/5  Proving it answers through the cable..."
try {
    Invoke-WebRequest -Uri "http://127.0.0.1:$HostPort" -TimeoutSec 5 -UseBasicParsing | Out-Null
} catch {
    Fail "the tunnel is open but the phone did not answer." `
         "Restart the server in IP Webcam, then run this again."
}

Write-Host ""
Write-Host "Ready." -ForegroundColor Green
Write-Host ""
Write-Host "  Preview it yourself:  http://127.0.0.1:$HostPort"
Write-Host ""
Write-Host "  Paste this as the camera's Stream URL:"
Write-Host ""
Write-Host "      rtsp://host.docker.internal:$HostPort/h264_ulaw.sdp" -ForegroundColor Cyan
Write-Host ""
Write-Host "  host.docker.internal, NOT 127.0.0.1 — the containers have their own"
Write-Host "  localhost, and 127.0.0.1 there means the container itself."
Write-Host ""
Write-Host "  Running without Docker? Use  rtsp://127.0.0.1:$HostPort/h264_ulaw.sdp"
Write-Host ""
Write-Host "  The tunnel dies when the cable is unplugged. Re-run this script after"
Write-Host "  replugging; the camera row does not need recreating."
