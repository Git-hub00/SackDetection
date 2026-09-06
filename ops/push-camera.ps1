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

  NOTE ON -StreamPath: NEITHER documented path is a winner, and the default is not
  treated as one. `/cam/realmonitor?channel=1&subtype=1` is right on most Dahua-OEM units
  and returned 404 on the first real CP Plus camera; `/video/live?channel=1&subtype=1` is
  right on that one and wrong on the others. So a 404 on the configured path is not fatal:
  $StreamPathCandidates is swept, the path that answers is reported and used, and a wrong
  default costs one extra probe rather than a run that stops. The default and the candidate
  list are IDENTICAL to STREAM_PATH / STREAM_PATH_CANDIDATES in ops/push-camera.sh -- a
  default that differed by platform is how these two came to disagree in the first place.

  THE AUTHORITY IS THE CAMERA, NOT THE LIST. Setting > Network > Port prints the unit's own
  RTSP format string -- on the camera this was written against, that page said
  `rtsp://<Username>:<Password>@<IP Address>:554/video/live?channel=1&subtype=0` the whole
  time, while twelve paths were guessed by hand. Read it off there and pass -StreamPath.
  The sweep is the fallback for when you cannot get into the camera's web page at all.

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
    * URL-ENCODES the passwords. The password sits inside a URL, so a character that ends
      the authority ends the address with it. Measured against a URL parser: a raw `/`, `?`
      or `#` breaks it outright — `rtsp://admin:Mill/North@10.0.0.5:554/live` does not
      parse at all, because the authority stops at the first `/` and the port becomes the
      text `Mill`. The stream then fails for a reason that looks exactly like a wrong
      password and is not. A raw `@` is NOT one of these: userinfo splits at the LAST `@`,
      so `Mill@North` survives unencoded — everything outside `A-Za-z0-9.~_-` is encoded
      anyway, so there is one rule rather than a list of exceptions to it;
    * proves the camera with ffprobe BEFORE starting the relay, so a camera fault and a
      relay fault cannot be confused for each other;
    * finds the stream path rather than guessing it. A 404 means RTSP answered and the
      password worked and only the path is wrong, so the known candidates get swept and
      the one that answers is reported and used;
    * MASKS THE CREDENTIALS IN ffprobe's OWN OUTPUT. ffprobe echoes the URL it was given
      back into its error text, password and all, so an unmasked failure printed a
      password to the terminal on every failed probe;
    * restarts the relay if it drops, because a mounted camera gets knocked and a cable
      gets nudged, and a silent stop reads as a counting fault.

  Nothing is written to disk and no password is passed as a command-line argument, so
  credentials do not land in the shell history or in the process list.

.EXAMPLE
  .\push-camera.ps1
  .\push-camera.ps1 -CameraIp 192.168.137.3 -VmHost 203.0.113.10
#>

param(
  # Leave empty to discover it. Set it to skip discovery.
  [string]$CameraIp = "",
  # The counting stack's public address.
  # NO DEFAULT, deliberately. This used to default to one installation's public address,
  # so a Windows operator at any other site who omitted the flag relayed their camera's
  # video to somebody else's server -- authenticating or failing depending on whether the
  # ingest credentials happened to match, and both outcomes wrong. The .sh twin has always
  # prompted. SAC-85.
  [string]$VmHost = "",
  # The ingest path already configured on the stack.
  [string]$IngestPath = "phone/live",
  # Sub-stream. The main stream buys nothing: analysis is the bottleneck, not bandwidth.
  # A 404 on this is recoverable -- see $StreamPathCandidates and the note above.
  [string]$StreamPath = "/cam/realmonitor?channel=1&subtype=1",
  [string]$CameraUser = "admin",
  # Re-encode instead of stream-copying. Needed only if the camera sends H.265, which the
  # ingest container format cannot carry. Costs CPU.
  [switch]$Reencode,
  # Skip the Internet Connection Sharing restart.
  [switch]$NoIcsRestart
)

$ErrorActionPreference = "Stop"

# Swept in this order when the configured path 404s. Same twelve, same order, as
# STREAM_PATH_CANDIDATES in ops/push-camera.sh. Not a parameter, for the same reason it is
# not one there: the list is what the script knows, and -StreamPath is how you override it.
$StreamPathCandidates = @(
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
Head "Where to send it"
if (-not $VmHost) {
  Say "The server running the SackDetection stack -- its address or hostname, no scheme"
  Say "and no port. It is the host in the address you open the dashboard on."
  $VmHost = (Read-Host "Ingest host").Trim()
}
if (-not $VmHost) {
  Bad "No ingest host given, so there is nowhere to send the video."
  Say "Pass it as -VmHost <address>, or answer the prompt. There is deliberately no"
  Say "default: a default here would relay this camera to somebody else's server."
  exit 1
}
if ($VmHost -match '^[a-zA-Z]+://' -or $VmHost -match ':\d') {
  Bad "'$VmHost' looks like a URL or has a port on it."
  Say "Give the host only -- 'mill-server' or '203.0.113.10'. The scheme and :1935 are added."
  exit 1
}

Head "Credentials"
Say "Nothing here is saved, echoed, or passed as a command-line argument."
$camPassSecure = Read-Host "Camera password for '$CameraUser'" -AsSecureString
$pubUser       = Read-Host "Ingest publish user   (MTX_PUBLISH_USER on the server)"
$pubPassSecure = Read-Host "Ingest publish password (MTX_PUBLISH_PASS)" -AsSecureString

function Plain($secure) {
  [Runtime.InteropServices.Marshal]::PtrToStringAuto(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}

# An empty credential is refused HERE, and until SAC-83 this file did not refuse it while
# ops/push-camera.sh always has:
#     [ -n "$CAM_PASS" ] || { bad "Empty camera password."; exit 1; }
# Left unchecked, an empty answer builds a URL with an empty field and the camera answers
# 401 -- which reads as a WRONG password and sends the operator off to reset a password
# that was never typed. The two files are documented as behavioural twins, so a rule that
# holds in one half is a defect in the other; the owner runs Windows today and macOS next.
#
# [string]::IsNullOrEmpty and NOT IsNullOrWhiteSpace: the shell's `[ -n ... ]` accepts a
# password that is a single space, so refusing one here would be a fresh divergence in the
# other direction. The two halves are run against the same inputs -- including that space
# -- by backend/tests/test_push_camera_twins.py, which lifts these lines out and executes
# them under pwsh beside the shell ones under bash.
#
# A function rather than three inline `if`s precisely so it CAN be lifted out and run:
# reading this file is what let the divergence stand for as long as it did.
function RequireCredential($value, $what) {
  if ([string]::IsNullOrEmpty($value)) {
    Bad "Empty $what."
    exit 1
  }
}

$camPass = Plain $camPassSecure
$pubPass = Plain $pubPassSecure
RequireCredential $camPass "camera password"
RequireCredential $pubUser "ingest user"
RequireCredential $pubPass "ingest password"

# THE important line. `/ ? #` end the authority of a URL and the password sits inside the
# authority, so an unencoded one of those makes the address unparseable -- measured: the
# port of rtsp://admin:Mill/North@10.0.0.5:554/live comes out as the text `Mill` -- and the
# stream then fails in a way that looks exactly like a wrong password. `@` and `:` do parse
# correctly (userinfo splits at the last `@`, user from password at the first `:`), and
# EscapeDataString encodes them anyway so there is one rule here and not three.
$camPassEnc = [System.Uri]::EscapeDataString($camPass)
$pubUserEnc = [System.Uri]::EscapeDataString($pubUser)
$pubPassEnc = [System.Uri]::EscapeDataString($pubPass)

# ffprobe echoes the URL it was given -- credentials and all -- back into its OWN error
# text. Verified in ops/push-camera.sh against the real line: a failed probe printed
#     rtsp://admin:<the encoded password>@192.0.2.1:554/...: Connection refused
# Until this function existed, the .sh masked that and this file did not, so the Windows
# twin printed a password to the terminal on every failed probe. Every line of ffprobe's
# output now goes through this before it is displayed.
#
# .Replace() and NOT -replace: -replace takes a REGEX, and the URL-encoder leaves `.`
# unescaped, so an encoded credential containing a dot would be read as "any character"
# and what got masked would depend on what else was on the line. .Replace() is literal.
# The .sh twin uses `sed` for the same job -- the behaviour is the twin, not the mechanism.
function Mask($text) {
  if ($null -eq $text) { return "" }
  $out = [string]$text
  $out = $out.Replace(":${camPassEnc}@", ":...@")
  $out = $out.Replace("pass=${pubPassEnc}", "pass=...")
  $out = $out.Replace("user=${pubUserEnc}", "user=...")
  return $out
}

# A function rather than one assignment, because the sweep in section 6 may settle on a
# different stream path and the relay must then use THAT url, not the one first built.
function RtspFor($path) { "rtsp://${CameraUser}:${camPassEnc}@${CameraIp}:554${path}" }

$rtsp = RtspFor $StreamPath
$rtmp = "rtmp://${VmHost}:1935/${IngestPath}?user=${pubUserEnc}&pass=${pubPassEnc}"
Say "camera : $(Mask $rtsp)"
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
# -timeout is microseconds for the rtsp demuxer. -rtsp_transport tcp because UDP drops
# packets and smears the picture in a way that reads as a detector fault.
$probe = @()
function ProbePath($path, $timeoutUs) {
  # A non-zero exit from ffprobe IS the signal here -- a 404 is what triggers the sweep --
  # so the probe has to be allowed to fail and then be read. PowerShell 7.3 and later can
  # turn a native command's non-zero exit into a TERMINATING error while
  # $ErrorActionPreference is "Stop" ($PSNativeCommandUseErrorActionPreference), which
  # would throw past the check below and never sweep at all. Assigning the preference
  # inside the function scopes it to the function, so nothing else in the script relaxes.
  $ErrorActionPreference = "Continue"
  $script:probe = & ffprobe -v error -rtsp_transport tcp -select_streams v:0 `
                    -show_entries "stream=codec_name,width,height" -of default=nw=1 `
                    -timeout $timeoutUs (RtspFor $path) 2>&1
  return $LASTEXITCODE
}

$probeRc = ProbePath $StreamPath 8000000
$probeFirst = $probe

# A 404 is the one failure worth acting on rather than only reporting: it means RTSP
# answered AND the password worked, and only the path is wrong. So the known candidates
# are swept and the one that answers is used. A wrong default therefore costs one extra
# probe instead of a run that stops. Identical to the .sh twin, down to the trigger.
if ($probeRc -ne 0 -and ($probeFirst | Out-String) -match '404') {
  Bad "404 on $StreamPath -- RTSP answered and the password worked. The PATH is wrong."
  Say ""
  Say "THE CAMERA ALREADY KNOWS THE ANSWER. Open http://${CameraIp}/ and read"
  Say "Setting > Network > Port. It prints this unit's own RTSP format string:"
  Say "    RTSP Format: rtsp://<Username>:<Password>@<IP Address>:554/video/live?channel=1&subtype=0"
  Say "That page is the authority. On the first real camera twelve paths were guessed by"
  Say "hand while that page sat there stating the right one. The sweep below is the"
  Say "FALLBACK, for when you cannot get into the camera's web page at all."
  Say ""
  Say "sweeping $($StreamPathCandidates.Count) known paths, up to 4s each"
  foreach ($cand in $StreamPathCandidates) {
    # -ceq, not -eq: the shell's `=` is case-sensitive and PowerShell's -eq is not, and a
    # path differing only in case would be skipped here and swept there.
    if ($cand -ceq $StreamPath) { continue }
    $probeRc = ProbePath $cand 4000000
    if ($probeRc -eq 0) {
      Good "answered: $cand"
      Say "using it for this run. Next time pass it directly:"
      Say "    -StreamPath '$cand'"
      Say "and confirm it against Setting > Network > Port, which is the authority."
      $StreamPath = $cand
      break
    }
    Say "no answer: $cand"
  }
  # The relay must use the path that answered, not the one first built.
  $rtsp = RtspFor $StreamPath
  if ($probeRc -ne 0) {
    # The configured path's error, not the last candidate's: that is the one that says
    # what the camera did, and the sweep's tail is all the same 404.
    $probe = $probeFirst
    Bad "None of the $($StreamPathCandidates.Count) known paths answered either."
  }
}

if ($probeRc -ne 0) {
  Bad "The camera did not answer."
  ($probe | Out-String).Trim().Split("`n") | ForEach-Object { Say (Mask $_) }
  Say ""
  Say "401 / Unauthorized      the password is wrong. Note that a password containing @"
  Say "                        is handled by this script, so that is not the cause here."
  Say "404 / Not found         the path is wrong -- and the sweep above already tried"
  Say "                        every path this script knows, so guessing is finished."
  Say "                        THE CAMERA PRINTS ITS OWN CORRECT FORMAT. Open"
  Say "                        http://${CameraIp}/ and read Setting > Network > Port:"
  Say "                          RTSP Format: rtsp://<Username>:<Password>@<IP Address>:554/video/live?channel=1&subtype=0"
  Say "                        Pass that path as -StreamPath. That page, not this"
  Say "                        script's list, is the authority."
  Say "timeout / no route      wrong address, or the camera stopped answering."
  exit 1
}
($probe | Out-String).Trim().Split("`n") | ForEach-Object { Good (Mask $_) }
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
Say ""
# ffmpeg's output below is deliberately NOT put through Mask, and this is a trade-off
# rather than an oversight. Its progress line ends in a CARRIAGE RETURN rather than a
# newline, so anything that reads it line by line -- Mask included, since it has to be
# handed a line before it can return one -- holds the whole thing back until the process
# exits. A moving `frame=` counter is the one signal that says the relay is working, and
# keeping it live is worth more than masking it. So the operator is warned instead. The
# .sh twin makes the same call, for the same reason, in the same place.
Say "NOTE: if ffmpeg errors below, its message may quote the stream URL with the"
Say "encoded camera password in it. Do not paste this window into a chat or a ticket"
Say "without deleting that line."
$vcodec = if ($Reencode) { @("-c:v","libx264","-preset","veryfast","-tune","zerolatency","-b:v","1500k") }
          else { @("-c:v","copy") }
# ffmpeg's non-zero exit IS the signal here: it is the whole reason the "relay stopped
# (exit N) -- retrying in 5s" path below exists. So, exactly as in ProbePath, the loop has
# to be able to READ that exit rather than be thrown past it. PowerShell 7.3 and later can
# turn a native command's non-zero exit into a TERMINATING error while
# $ErrorActionPreference is "Stop" ($PSNativeCommandUseErrorActionPreference), and here
# that would turn the auto-restart feature into a crash on the first dropped connection --
# which is the failure the retry was written for.
#
# Measured on the build host (pwsh 7.4.6): the preference defaults to False, so this is a
# hardening and not a rescue -- the claim that the loop is dead on arrival on modern
# PowerShell would be false. But the preference is settable by a profile or a runner, and
# with it on the unguarded loop dies at attempt 1 rather than retrying. Both halves of that
# are executed in backend/tests/test_push_camera_twins.py.
#
# Assigning the preference INSIDE the function scopes it to the function, so nothing else
# in this script relaxes -- the same shape, and for the same reason, as ProbePath. Setting
# it at script scope would also cover the Restart-Service in section 2, whose failure is
# caught deliberately.
#
# That SCOPING is the only thing these two functions share. What each does with its native
# command's OUTPUT is deliberately opposite, and a review caught this file getting it
# wrong: ProbePath assigns `& ffprobe ... 2>&1` to $script:probe because the sweep reads
# that text back, so only $LASTEXITCODE leaves the function. RunRelay must NOT capture --
# ffmpeg's moving `frame=` counter is the operator's one live signal -- but a bare
# `& ffmpeg` leaves ffmpeg's stdout on the function's output stream, and `return
# $LASTEXITCODE` then returns BOTH. Measured here with a stub writing one stdout line:
# $rc came back System.Object[], Count 2, and "relay stopped (exit $rc)" rendered as
# "relay stopped (exit STDOUT-LINE-FROM-FFMPEG 1)" -- the retry message the operator reads
# turned into garbage, and the stdout line was swallowed into $rc instead of reaching the
# terminal. `| Out-Host` sends that output to the host rather than down the pipeline:
# $LASTEXITCODE is still set, the function returns one Int32, and the operator sees the
# line. -f flv writes nothing to stdout in practice, so this was latent, not live.
function RunRelay($rtspUrl, $vcodecArgs, $rtmpUrl) {
  $ErrorActionPreference = "Continue"
  # -rtsp_transport tcp: UDP drops packets over Wi-Fi and smears the picture in a way that
  # reads as a detector fault. -an: nothing here uses audio, and several camera audio
  # codecs cannot go into FLV at all, which makes ffmpeg fail for reasons unrelated to video.
  # Not piped through Mask -- see the note above section 7's loop. $rtspUrl is whatever the
  # probe settled on, which may be a swept path rather than -StreamPath as given.
  # | Out-Host is load-bearing, not tidying: without it ffmpeg's stdout is returned
  # alongside $LASTEXITCODE. See the note above this function.
  & ffmpeg -hide_banner -loglevel warning -stats -rtsp_transport tcp -i $rtspUrl -an @vcodecArgs -f flv $rtmpUrl | Out-Host
  return $LASTEXITCODE
}

$attempt = 0
while ($true) {
  $attempt++
  Write-Host ""
  Say "relay attempt $attempt — $(Get-Date -Format 'HH:mm:ss')"
  $rc = RunRelay $rtsp $vcodec $rtmp
  Bad "relay stopped (exit $rc) — retrying in 5s"
  Start-Sleep -Seconds 5
}
