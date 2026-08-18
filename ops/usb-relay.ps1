<#
.SYNOPSIS
  Phone camera -> USB cable -> this laptop -> the cloud VM. No Larix, no watermark.

.DESCRIPTION
  The counting stack runs on a VM in Azure. A USB cable ends at this laptop, so the
  cable alone cannot deliver anything to the VM — something on this laptop has to
  carry the last hop. That is all this script is: adb brings the phone's stream down
  the cable, ffmpeg pushes it up to the VM's ingest, and the VM cannot tell the
  difference between this and the phone app it replaces.

  Nothing changes on the VM. The camera row, its calibration and the open session all
  keep working, because the stream arrives at the same address under the same name.

  What this fixes: the Larix watermark that sat over the middle of every frame, right
  where the sacks are. What it does NOT fix: the VM analyses about 1.7 frames per
  second because the detector needs ~0.75 s per frame on four shared CPUs. A cable
  cannot change that; a GPU can.

.PARAMETER Target
  Full RTMP URL to publish to, credentials included. Taken from .env when omitted.

.EXAMPLE
  .\ops\usb-relay.ps1 -Target "rtmp://20.219.133.103:1935/phone/live?user=phone&pass=secret"
#>
[CmdletBinding()]
param(
    [string]$Target,
    [string]$VmHost,
    [int]$PhonePort = 8080,
    [int]$HostPort = 8080,
    [switch]$Once
)

$ErrorActionPreference = 'Stop'

function Fail([string]$What, [string]$Fix) {
    Write-Host ""
    Write-Host "  X  $What" -ForegroundColor Red
    if ($Fix) { Write-Host "     $Fix" -ForegroundColor Yellow }
    Write-Host ""
    exit 1
}
function Ok([string]$Message) { Write-Host "  OK  $Message" -ForegroundColor Green }
function Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

# ---------------------------------------------------------------------------
# Where to publish
# ---------------------------------------------------------------------------
if (-not $Target) {
    $envFile = Join-Path (Split-Path -Parent $PSScriptRoot) ".env"
    $user = $null; $pass = $null
    if (Test-Path $envFile) {
        foreach ($line in Get-Content $envFile) {
            if ($line -match '^\s*MTX_PUBLISH_USER\s*=\s*(.+)$') { $user = $Matches[1].Trim() }
            if ($line -match '^\s*MTX_PUBLISH_PASS\s*=\s*(.+)$') { $pass = $Matches[1].Trim() }
        }
    }
    if (-not $VmHost -or -not $user -or -not $pass) {
        Fail "I do not know where to send the video." @"
Pass the full address, credentials and all:
  .\ops\usb-relay.ps1 -Target "rtmp://<vm-ip>:1935/phone/live?user=<user>&pass=<pass>"
Or pass -VmHost <vm-ip> with MTX_PUBLISH_USER / MTX_PUBLISH_PASS set in .env
"@
    }
    $Target = "rtmp://${VmHost}:1935/phone/live?user=$user&pass=$pass"
}
# Masked everywhere it is printed: this window gets screenshotted and pasted into chats.
$shown = $Target -replace '(pass=)[^&]*', '$1***'

Write-Host ""
Write-Host "  Phone -> USB cable -> this laptop -> $($shown -replace '\?.*','')" -ForegroundColor White
Write-Host ""

# ---------------------------------------------------------------------------
# 1. The tools
# ---------------------------------------------------------------------------
Step "Checking the two tools this needs"
if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
    Fail "adb is not installed (it carries the video down the cable)." `
         "Install it:  winget install Google.PlatformTools    then open a NEW terminal."
}
Ok "adb found"
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Fail "ffmpeg is not installed (it sends the video to the VM)." `
         "Install it:  winget install Gyan.FFmpeg    then open a NEW terminal."
}
Ok "ffmpeg found"

# ---------------------------------------------------------------------------
# 2. The phone
# ---------------------------------------------------------------------------
Step "Looking for your phone"
$devices = @(adb devices | Select-Object -Skip 1 | Where-Object { $_.Trim() -ne "" })
$authorised = @($devices | Where-Object { $_ -match "\sdevice$" })
$unauthorised = @($devices | Where-Object { $_ -match "unauthorized" })

if ($unauthorised.Count -gt 0) {
    # Distinguished from "not plugged in" on purpose: the two look identical from the
    # laptop, and the fix is entirely on the phone's screen.
    Fail "The phone is plugged in but has not allowed this laptop." `
         "Look at the phone: tick 'Always allow from this computer' and press Allow."
}
if ($authorised.Count -eq 0) {
    Fail "No phone found on the cable." @"
Check, in this order:
  1. Is it a DATA cable? Many cables only carry power, and that looks exactly like this.
  2. Phone: Settings -> About phone -> tap 'Build number' 7 times, then
     Settings -> System -> Developer options -> USB debugging = ON
  3. Unplug and plug back in.
"@
}
if ($authorised.Count -gt 1) {
    Fail "More than one Android device is connected." "Unplug the others - I cannot guess which is the camera."
}
Ok "phone connected and authorised"

# ---------------------------------------------------------------------------
# 3. The tunnel
# ---------------------------------------------------------------------------
Step "Opening the tunnel through the cable"
adb forward --remove tcp:$HostPort 2>$null | Out-Null
adb forward tcp:$HostPort tcp:$PhonePort | Out-Null
Ok "localhost:$HostPort now reaches the phone's port $PhonePort"

# ---------------------------------------------------------------------------
# 4. Is IP Webcam actually serving?
# ---------------------------------------------------------------------------
# Forwarding a dead port succeeds silently, so the tunnel opening proves nothing on
# its own. This is the first check that involves the app.
Step "Asking the phone whether the camera server is running"
try {
    $null = Invoke-WebRequest -UseBasicParsing -TimeoutSec 6 -Uri "http://127.0.0.1:$HostPort/status.json"
    Ok "IP Webcam is serving"
} catch {
    Fail "Nothing answered on the phone's port $PhonePort." @"
On the phone, open IP Webcam, scroll to the bottom and press 'Start server'.
Leave that screen open. Then run this script again.
"@
}

# ---------------------------------------------------------------------------
# 5. Which stream does this version of the app offer?
# ---------------------------------------------------------------------------
# Probed rather than assumed. IP Webcam's endpoints differ between versions, and a
# hard-coded guess fails as "no video" with nothing to point at. Whichever answers
# first is used, and which one it was gets printed.
Step "Finding the phone's video stream"

function Probe([string]$Url, [string[]]$Extra) {
    $args = @('-v', 'error', '-select_streams', 'v:0',
              '-show_entries', 'stream=codec_name', '-of', 'default=nw=1:nk=1') + $Extra + @('-i', $Url)
    $out = [System.IO.Path]::GetTempFileName()
    $proc = Start-Process -FilePath ffprobe -ArgumentList $args -NoNewWindow -PassThru -RedirectStandardOutput $out -RedirectStandardError ([System.IO.Path]::GetTempFileName())
    if (-not $proc.WaitForExit(9000)) { try { $proc.Kill() } catch {}; Remove-Item $out -Force -ErrorAction SilentlyContinue; return $null }
    $codec = (Get-Content $out -ErrorAction SilentlyContinue | Select-Object -First 1)
    Remove-Item $out -Force -ErrorAction SilentlyContinue
    if ($proc.ExitCode -ne 0 -or -not $codec) { return $null }
    return $codec.Trim()
}

$candidates = @(
    @{ Url = "rtsp://127.0.0.1:$HostPort/h264_ulaw.sdp"; Extra = @('-rtsp_transport','tcp'); Name = "RTSP h264" },
    @{ Url = "rtsp://127.0.0.1:$HostPort/h264_pcm.sdp";  Extra = @('-rtsp_transport','tcp'); Name = "RTSP h264 (pcm)" },
    @{ Url = "http://127.0.0.1:$HostPort/video";         Extra = @();                        Name = "MJPEG" }
)
$chosen = $null
foreach ($candidate in $candidates) {
    $codec = Probe $candidate.Url $candidate.Extra
    if ($codec) { $chosen = $candidate; $chosen.Codec = $codec; break }
    Write-Host "     ...$($candidate.Name) did not answer" -ForegroundColor DarkGray
}
if (-not $chosen) {
    Fail "The phone is serving, but no video stream could be opened." @"
In IP Webcam check: 'Video preferences' is set, and no username/password is set
under 'Login/password' (leave both blank). Then press Start server again.
"@
}
Ok "using $($chosen.Name) - codec $($chosen.Codec)"

# ---------------------------------------------------------------------------
# 6. Relay
# ---------------------------------------------------------------------------
# H264 is copied through untouched: no re-encode means this laptop does almost no
# work and the picture the model sees is the picture the phone captured. MJPEG has
# to be converted, because RTMP cannot carry it.
if ($chosen.Codec -eq 'h264') {
    $encode = @('-c:v', 'copy')
    $note = "passing the video through untouched (no quality loss, almost no CPU)"
} else {
    $encode = @('-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'zerolatency', '-g', '30', '-b:v', '2500k')
    $note = "converting $($chosen.Codec) to H264 (RTMP cannot carry $($chosen.Codec))"
}

Write-Host ""
Step "Sending to the VM - $note"
Write-Host "     $shown" -ForegroundColor DarkGray
Write-Host "     Leave this window open. Press Ctrl+C to stop." -ForegroundColor Yellow
Write-Host ""

$common = @('-nostdin', '-loglevel', 'warning')
if ($chosen.Extra) { $common += $chosen.Extra }
$ffargs = $common + @('-i', $chosen.Url) + $encode + @('-an', '-f', 'flv', $Target)

do {
    $started = Get-Date
    & ffmpeg @ffargs
    $ran = [int]((Get-Date) - $started).TotalSeconds
    if ($Once) { break }
    # A dropped stream is normal here - the cable gets nudged, the phone's screen
    # sleeps. Reconnecting is the difference between a relay and a demo.
    Write-Host ""
    Write-Host "  ! the stream stopped after ${ran}s - reconnecting in 2s (Ctrl+C to quit)" -ForegroundColor Yellow
    Start-Sleep -Seconds 2
} while ($true)
