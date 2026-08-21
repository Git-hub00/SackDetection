<#
.SYNOPSIS
  Relays a camera on THIS machine's local network up to the counting stack.

.DESCRIPTION
  ON macOS OR LINUX, USE ops/push-camera.sh INSTEAD. This file is Windows-only: it uses
  Get-NetAdapter, Restart-Service SharedAccess and SecureString, none of which exist
  there. The .sh twin does the same job with `ip neigh` / `arp -an` and `read -rs`.
  Keep the two in step -- if you change what one does, change the other.

  YOU MAY NOT NEED THIS SCRIPT AT ALL. It exists for one situation: the counting stack
  cannot reach your camera, which in practice means the stack is on the Azure VM and the
  camera is on a mill LAN. If you are running the stack LOCALLY on a machine that is on
  the same LAN as the camera, the stack reaches the camera directly -- add a camera in the
  dashboard, paste the RTSP URL, done. No relay, no ffmpeg, no ingest credentials. See
  docs/LOCAL-SETUP.md, "Cameras on a local stack".

  NOTE ON -StreamPath: the default below is the DOCUMENTED Dahua path. On the first real
  CP Plus camera it returned 404, as did eleven other candidates; the path that worked was
  `/video/live?channel=1&subtype=1`. Do not sweep paths -- the camera prints its own
  correct format under Setting > Network > Port. Read it off there and pass -StreamPath.

  The counting stack runs in Azure. A camera on a private cable or a mill LAN is not
  reachable from there — `192.168.x.x` means "on the network of whoever is asking", and the
  server is asking from a data centre. Measured, from inside the deployed api container,
  against a real camera on somebody's laptop:

      elapsed 8.0s   ok=False   failure=not_decodable
      Stream timeout triggered after 8012.8 ms

  Nothing was wrong with that camera. The packets simply had nowhere to go.

  So this machine bridges the two networks: it is on the camera's cable AND on the
  internet, and ffmpeg reads from one and writes to the other. No router change, no port
  forwarding, no IP forwarding — the bridging happens in the application.

  What this script does that doing it by hand does not:

    * finds the USB-Ethernet adapter by its hardware description, so a different USB port
      (which renames it Ethernet 3, Ethernet 4 …) cannot silently point everything at the
      wrong interface;
    * URL-ENCODES the passwords. A camera password containing `@` — `Pass@12345` is a real
      example — splits an RTSP URL at the wrong place, because `@` is the separator between
      credentials and host. The stream then fails for a reason that looks like a wrong
      password and is not. This is the single most common self-inflicted failure here;
    * proves the camera with ffprobe BEFORE starting the relay, so a camera fault and a
      relay fault cannot be confused for each other;
    * restarts the relay if it drops, because a mounted camera gets knocked and a cable
      gets nudged, and a silent stop reads as a counting fault.

  Nothing is written to disk and no password is passed as a command-line argument, so
  credentials do not land in the shell history or in the process list.

.EXAMPLE
  .\push-camera.ps1
  .\push-camera.ps1 -CameraIp 192.168.137.3 -VmHost 20.219.133.103
#>

param(
  # Leave empty to discover it. Set it to skip discovery.
  [string]$CameraIp = "",
  # The counting stack's public address.
  [string]$VmHost = "20.219.133.103",
  # The ingest path already configured on the stack.
  [string]$IngestPath = "phone/live",
  # Sub-stream. The main stream buys nothing: analysis is the bottleneck, not bandwidth.
  [string]$StreamPath = "/cam/realmonitor?channel=1&subtype=1",
  [string]$CameraUser = "admin",
  # Re-encode instead of stream-copying. Needed only if the camera sends H.265, which the
  # ingest container format cannot carry. Costs CPU.
  [switch]$Reencode,
  # Skip the Internet Connection Sharing restart.
  [switch]$NoIcsRestart
)

$ErrorActionPreference = "Stop"

function Say($m) { Write-Host "  $m" }
function Head($m) { Write-Host ""; Write-Host "== $m" -ForegroundColor Cyan }
function Bad($m)  { Write-Host "  $m" -ForegroundColor Red }
function Good($m) { Write-Host "  $m" -ForegroundColor Green }

# ── 1. The adapter ──────────────────────────────────────────────────────────────
Head "The camera-side network adapter"
$nic = Get-NetAdapter | Where-Object {
  $_.InterfaceDescription -match "USB.*(Ethernet|GbE|LAN)" -or $_.InterfaceDescription -match "(Realtek|ASIX|AX881).*USB"
} | Select-Object -First 1

if (-not $nic) {
  Bad "No USB-Ethernet adapter found."
  Say "If your lead is a thin cable with RJ45 one end and USB the other and no module in"
  Say "the middle, it is a console cable, not an adapter: no chipset, no interface, ever."
  Say "A real adapter makes a NEW network connection appear when you plug it in."
  Say ""
  Say "Adapters this machine can see:"
  Get-NetAdapter | Select-Object Name, InterfaceDescription, Status | Format-Table -AutoSize
  exit 1
}
Say "$($nic.Name)  —  $($nic.InterfaceDescription)"
Say "status $($nic.Status), link $($nic.LinkSpeed)"
if ($nic.Status -ne "Up") {
  Bad "The link is down, so nothing is electrically connected to that adapter."
  Say "Check the injector's own power brick is in the mains and its LED is lit, and that"
  Say "the camera is on the PoE / P+D port and this machine on the LAN / Data port."
  Say "A USB adapter carries data only — PoE is 48 V and USB gives 5 V, so it cannot"
  Say "power the camera. That needs the injector or the camera's 12 V supply."
  exit 1
}
Good "link is up"

# ── 2. Internet Connection Sharing ──────────────────────────────────────────────
# ICS is what hands the camera an address. Most CP Plus units ship as DHCP clients, so
# with no DHCP server they get no address at all and sit there broadcasting DISCOVERs.
# ICS also stops answering after the cable has been unplugged and replugged, which it will
# be, repeatedly, while a camera is being mounted.
if (-not $NoIcsRestart) {
  Head "Restarting Internet Connection Sharing"
  try {
    Restart-Service SharedAccess -Force
    Good "restarted"
  } catch {
    Bad "could not restart SharedAccess: $($_.Exception.Message)"
    Say "Run this window as Administrator, or pass -NoIcsRestart if you use a router instead."
  }
}

# ── 3. Find the camera ──────────────────────────────────────────────────────────
if (-not $CameraIp) {
  Head "Finding the camera"
  $mine = (Get-NetIPAddress -InterfaceIndex $nic.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
           Select-Object -First 1).IPAddress
  if (-not $mine) { Bad "That adapter has no IPv4 address. Turn ICS on, or set one by hand."; exit 1 }
  $prefix = ($mine -split '\.')[0..2] -join '.'
  Say "sweeping $prefix.1-254 from $mine — the camera boots first and asks for an address"
  Say "second, so this needs it to have been powered for about 90 seconds"

  1..254 | ForEach-Object { Start-Process -FilePath ping -ArgumentList "-n","1","-w","80","$prefix.$_" -NoNewWindow -Wait -RedirectStandardOutput $null } | Out-Null

  # Read ARP rather than trusting ping replies: a camera that ignores ICMP still answers
  # ARP, and ARP is what proves something is there.
  $rows = (arp -a) -split "`n" | Where-Object { $_ -match "^\s+$([regex]::Escape($prefix))\.\d+\s+([0-9a-f]{2}-){5}[0-9a-f]{2}\s+dynamic" }
  $found = @()
  foreach ($r in $rows) {
    $p = ($r -split '\s+') | Where-Object { $_ }
    if ($p[0] -ne $mine) { $found += [pscustomobject]@{ IP = $p[0]; MAC = $p[1] } }
  }
  if ($found.Count -eq 0) {
    Bad "Nothing answered on that cable."
    Say "Is it transmitting at all? Run this and see whether the number is above zero:"
    Say ""
    Say '  $a=(Get-NetAdapterStatistics -Name "' + $nic.Name + '").ReceivedBytes'
    Say '  Start-Sleep 20'
    Say '  (Get-NetAdapterStatistics -Name "' + $nic.Name + '").ReceivedBytes - $a'
    Say ""
    Say "Above zero: the camera is alive and asking for an address that nothing is giving"
    Say "it — re-run this script as Administrator so the ICS restart works. Zero: it did"
    Say "not boot, so power-cycle the injector and wait two full minutes."
    exit 1
  }
  $found | Format-Table -AutoSize
  $CameraIp = $found[0].IP
  Good "using $CameraIp"
}

# ── 4. Credentials, typed rather than stored ─────────────────────────────────────
Head "Credentials"
Say "Nothing here is saved, echoed, or passed as a command-line argument."
$camPassSecure = Read-Host "Camera password for '$CameraUser'" -AsSecureString
$pubUser       = Read-Host "Ingest publish user   (MTX_PUBLISH_USER on the server)"
$pubPassSecure = Read-Host "Ingest publish password (MTX_PUBLISH_PASS)" -AsSecureString

function Plain($secure) {
  [Runtime.InteropServices.Marshal]::PtrToStringAuto(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}
# THE important line. `@ : / ? #` are URL separators, and the password sits inside a URL.
# An unencoded `@` in a password splits the URL at the wrong place and the stream fails in
# a way that looks exactly like a wrong password.
$camPassEnc = [System.Uri]::EscapeDataString((Plain $camPassSecure))
$pubUserEnc = [System.Uri]::EscapeDataString($pubUser)
$pubPassEnc = [System.Uri]::EscapeDataString((Plain $pubPassSecure))

$rtsp = "rtsp://${CameraUser}:${camPassEnc}@${CameraIp}:554${StreamPath}"
$rtmp = "rtmp://${VmHost}:1935/${IngestPath}?user=${pubUserEnc}&pass=${pubPassEnc}"
$shown = "rtsp://${CameraUser}:...@${CameraIp}:554${StreamPath}"
Say "camera : $shown"
Say "target : rtmp://${VmHost}:1935/${IngestPath}?user=...&pass=..."

# ── 5. ffmpeg present? ──────────────────────────────────────────────────────────
Head "ffmpeg"
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
  Bad "ffmpeg is not on PATH."
  Say "Install it with:  winget install --id Gyan.FFmpeg  -e"
  Say "then open a NEW terminal so PATH is picked up."
  exit 1
}
Good ((ffmpeg -version 2>&1 | Select-Object -First 1))

# ── 6. Prove the camera before blaming the relay ────────────────────────────────
Head "Proving the camera"
Say "ffprobe first, so a camera fault and a relay fault cannot be confused."
$probe = & ffprobe -v error -rtsp_transport tcp -select_streams v:0 `
           -show_entries "stream=codec_name,width,height" -of default=nw=1 `
           -timeout 8000000 $rtsp 2>&1
if ($LASTEXITCODE -ne 0) {
  Bad "The camera did not answer."
  ($probe | Out-String).Trim().Split("`n") | ForEach-Object { Say $_ }
  Say ""
  Say "401 / Unauthorized      the password is wrong. Note that a password containing @"
  Say "                        is handled by this script, so that is not the cause here."
  Say "404 / Not found         wrong stream path. Read the real one off the camera's own"
  Say "                        page under Setup - Network - RTSP, and pass -StreamPath."
  Say "                        Hikvision-OEM CP Plus units use /Streaming/Channels/102."
  Say "timeout / no route      wrong address, or the camera stopped answering."
  exit 1
}
($probe | Out-String).Trim().Split("`n") | ForEach-Object { Good $_ }
if (($probe | Out-String) -match "hevc") {
  Bad "This camera is sending H.265, which the ingest format cannot carry."
  Say "Either set the camera to H.264 in Setup - Encode, which is better, or re-run this"
  Say "with -Reencode to convert on this machine at the cost of CPU."
  if (-not $Reencode) { exit 1 }
}

# ── 7. Relay, and keep it up ────────────────────────────────────────────────────
Head "Relaying — leave this window open"
Say "Closing it stops the stream, and the camera tile goes Offline within seconds."
Say "That is the system reporting the truth, not a fault."
Say "Ctrl+C to stop."
$vcodec = if ($Reencode) { @("-c:v","libx264","-preset","veryfast","-tune","zerolatency","-b:v","1500k") }
          else { @("-c:v","copy") }
$attempt = 0
while ($true) {
  $attempt++
  Write-Host ""
  Say "relay attempt $attempt — $(Get-Date -Format 'HH:mm:ss')"
  # -rtsp_transport tcp: UDP drops packets over Wi-Fi and smears the picture in a way that
  # reads as a detector fault. -an: nothing here uses audio, and several camera audio
  # codecs cannot go into FLV at all, which makes ffmpeg fail for reasons unrelated to video.
  & ffmpeg -hide_banner -loglevel warning -stats -rtsp_transport tcp -i $rtsp -an @vcodec -f flv $rtmp
  Bad "relay stopped (exit $LASTEXITCODE) — retrying in 5s"
  Start-Sleep -Seconds 5
}
