<#
.SYNOPSIS
  Lists every device that answered on the subnet, or picks out the one camera you name.

.DESCRIPTION
  ON macOS OR LINUX, USE ops/find-camera.sh INSTEAD. This file is Windows-only: `arp -a`
  prints MAC addresses with dashes here and with colons there, and
  Get-NetAdapterStatistics does not exist there at all. The .sh twin normalises every MAC
  spelling and reads the table with `ip neigh` on Linux or `arp -an` on macOS.
  Keep the two in step -- if you change what one prints, change the other.
  backend/tests/test_find_camera_twins.py fails when they drift.

  WITH NO -Mac IT LISTS, IT DOES NOT PICK. That is the useful behaviour when there is
  more than one camera on the LAN, and the only possible behaviour before anybody has
  read a MAC off a label. Give -Mac when you know it and want the one line.

  NOTE ON THE RTSP PATHS PRINTED BELOW: they are guesses, and every make spells the path
  differently. Two cameras on one LAN can need two different paths. Each camera prints its
  own correct format on its own web page -- usually Setting > Network > Port. Read it off
  there rather than sweeping; ops/camera-brands.md lists the common ones per make.

  A camera left on DHCP moves address constantly. Behind Windows Internet Connection
  Sharing it is worse: the ICS lease table resets whenever the service restarts or the
  cable is unplugged, and both happen repeatedly while a camera is being mounted. Observed
  on one camera in a single afternoon: .3, .196, .126.

  So -Mac finds it by hardware address instead. A MAC does not change, which makes it the
  only stable handle on a camera whose IP will not sit still.

  **The real fix is a static address in the camera** -- Setting > Network > TCP/IP, Mode
  Static. This script is for finding it the first time, and for the times somebody forgot.

.PARAMETER Mac
  The camera's hardware address, off its label or its own web page. Any spelling:
  dashes or colons, upper or lower case, or twelve run-together hex digits. Omit it to
  list everything instead.

.PARAMETER Subnet
  First three octets to sweep. 192.168.137 is Windows Internet Connection Sharing;
  192.168.1 and 192.168.0 are most routers, and many cameras' factory static.

.NOTES
  Written after a one-line version of this returned `http://1`.

  The bug is worth recording because it is the shape this project keeps finding: PowerShell
  does not wrap a single result in an array, so

      $ip = ($line -split '\s+' | Where-Object { $_ -match '^\d' })[0]

  indexes the first CHARACTER of the matched string rather than the first element of a
  list. It printed a plausible-looking URL instead of failing, which is worse than
  crashing -- a check that produces a wrong answer confidently is the defect class this
  whole codebase is written against.

  The version below uses regex captures, which have no array-versus-scalar behaviour to
  get wrong, and it validates before it prints.

  The MAC normaliser zero-pads each octet. Windows `arp -a` does not abbreviate, but the
  MAC a person types might -- and the .sh twin has to handle macOS `arp`, which prints
  `0:15:5d:1:2:3`. Stripping separators alone turns that into eight digits, which matches
  nothing and, in a listing, prints back as a MAC that does not exist.

  NOT VERIFIED BY RUNNING. No Windows machine was available. `bash -n` has no PowerShell
  equivalent here, so what is checked is the twin comparison in
  backend/tests/test_find_camera_twins.py and nothing more. Treat the first run on a real
  Windows machine as the test, and fix this file if it is wrong.
#>

param(
  # Empty means "list every device that answered". A default MAC here would be one site's
  # camera hard-coded into everyone else's tool, and would report "not found" for the rest
  # of the world.
  [string]$Mac = "",
  [string]$Subnet = "192.168.137",
  [string]$CameraUser = "admin",
  # A guess, and deliberately the same guess the .sh twin makes. See the note above.
  [string]$StreamPath = "/video/live?channel=1&subtype=1"
)

$ErrorActionPreference = "Stop"

function Say($t)  { Write-Host "  $t" }
function Good($t) { Write-Host "  OK $t" -ForegroundColor Green }
function Bad($t)  { Write-Host "  X  $t" -ForegroundColor Red }

# Twelve lowercase hex digits, or "" if it is not a MAC. Each octet is zero-padded before
# the digits are joined, so 0:15:5d:1:2:3 and 00-15-5D-01-02-03 and 00155D010203 are one
# address. Returning "" rather than a short string means the caller cannot accidentally
# compare two different-length things and call them unequal for the wrong reason.
function NormMac($value) {
  if (-not $value) { return "" }
  $lower = $value.ToLowerInvariant()
  if ($lower -match '[:-]') {
    $parts = $lower -split '[:-]'
    if ($parts.Count -ne 6) { return "" }
    $out = ""
    foreach ($p in $parts) {
      $hex = ($p -replace '[^0-9a-f]', '')
      if ($hex.Length -lt 1 -or $hex.Length -gt 2) { return "" }
      $out += $hex.PadLeft(2, '0')
    }
    return $out
  }
  $flat = ($lower -replace '[^0-9a-f]', '')
  if ($flat.Length -ne 12) { return "" }
  return $flat
}

function PrettyMac($norm) {
  # 00155d010203 -> 00:15:5d:01:02:03, the spelling printed on labels. A colon after every
  # pair except the last; `-replace` is regex here, which is what is wanted, and `(?!$)`
  # is what stops it appending a trailing colon.
  return ($norm -replace '(.{2})(?!$)', '$1:')
}

# Validate what was typed before sweeping 254 addresses on the strength of it.
$Want = ""
if ($Mac) {
  $Want = NormMac $Mac
  if ($Want.Length -ne 12) {
    Bad "'$Mac' is not a MAC address."
    Say "Expected something like 0a:1b:2c:3d:4e:5f -- six octets, colons or dashes,"
    Say "either case, or twelve run-together hex digits. It is printed on the camera's"
    Say "own label, and on its web page under Setting > Network > TCP/IP."
    Say "Or drop -Mac and this lists every device it finds."
    exit 1
  }
}

if ($Subnet -notmatch '^\d{1,3}\.\d{1,3}\.\d{1,3}$') {
  Bad "'$Subnet' is not the first three octets of an IPv4 address."
  Say "Expected something like 192.168.1 -- three numbers, no trailing dot."
  exit 1
}
foreach ($o in ($Subnet -split '\.')) {
  if ([int]$o -gt 255) {
    Bad "'$Subnet' has an octet above 255."
    exit 1
  }
}

if ($Want) { Write-Host "Sweeping $Subnet.1-254 for $Mac ..." }
else       { Write-Host "Sweeping $Subnet.1-254 for anything that answers ..." }
Say "(a camera needs ~90s from power-on: it boots first, asks for an address second)"

# SACK_FAKE_ARP_TABLE is the .sh twin's test hook and is honoured here for the same reason:
# the parser is the part that can be wrong without anybody noticing, and no CI machine has
# a camera on its LAN. Loud on purpose, and checked BEFORE the sweep so test mode does not
# spend a minute pinging 254 addresses it is not going to look at.
$table = $env:SACK_FAKE_ARP_TABLE
if ($table) {
  Say "*** SACK_FAKE_ARP_TABLE is set: the table below is not this machine's. Test mode. ***"
  $lines = $table -split "`r?`n"
} else {
  # Populate the ARP cache. Replies are discarded on purpose -- some camera firmware
  # ignores ICMP entirely, and ARP is what actually proves something is on the wire.
  1..254 | ForEach-Object { ping -n 1 -w 80 "$Subnet.$_" | Out-Null }
  $lines = arp -a
}

if (-not $lines) {
  Bad "The ARP table came back empty, which means the read itself failed."
  Say "Run it by hand and see what it says:  arp -a"
  exit 1
}

# Parse into rows FIRST, then either list them all or pick one. Both modes read the same
# rows, so what -Mac selects from is exactly what no -Mac shows.
$rows = New-Object System.Collections.ArrayList
$seen = New-Object System.Collections.Generic.HashSet[string]
foreach ($line in $lines) {
  if (-not $line) { continue }
  $ipM  = [regex]::Match($line, '(\d{1,3}(?:\.\d{1,3}){3})')
  # GREEDY (`+`, not `{5}`), then counted. A fixed six-octet pattern matches the first six
  # octets of a longer link address and yields a hardware address that does not exist.
  $macM = [regex]::Match($line, '([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2})+)')
  if (-not $ipM.Success -or -not $macM.Success) { continue }
  $ip  = $ipM.Groups[1].Value
  # NormMac already returns "" for anything that is not exactly six octets.
  $nm  = NormMac $macM.Groups[1].Value
  if ($nm.Length -ne 12) { continue }
  # Broadcast and IPv4-multicast entries are not devices. Windows lists ff-ff-ff-ff-ff-ff
  # and 01-00-5e-.. on every run, and counting them as "devices that answered" inflates
  # the number an operator reads to work out which camera is missing.
  #
  # FILTERED BY MAC ONLY, NEVER BY ADDRESS. See the .sh twin: dropping every address ending
  # .255 hides a real host, because on a /23 or a /16 x.x.1.255 is an ordinary address.
  if ($nm -eq 'ffffffffffff' -or $nm.StartsWith('01005e') -or $nm.StartsWith('3333')) { continue }
  # The first line of `arp -a` is `Interface: <this machine> --- 0xf` and carries no MAC,
  # so it never reaches here. Duplicates across interfaces do, and are collapsed.
  if (-not $seen.Add("$ip $nm")) { continue }
  [void]$rows.Add([pscustomobject]@{ Ip = $ip; Mac = $nm })
}

function ReportOne($ip) {
  Say "Web page   http://$ip"
  Say "RTSP       rtsp://${CameraUser}:<password>@${ip}:554${StreamPath}"
  Say "Relay it   .\ops\push-camera.ps1 -CameraIp $ip"
}

function PathAdvice {
  Write-Host ""
  Say "THE STREAM PATH ABOVE IS A GUESS AND YOURS MAY DIFFER. Every make spells it"
  Say "differently, and two cameras on one LAN can need two different paths:"
  Say "  Dahua / CP Plus OEM   /cam/realmonitor?channel=1&subtype=1"
  Say "                        /video/live?channel=1&subtype=1"
  Say "  Hikvision OEM         /Streaming/Channels/102"
  Say "  Axis                  /axis-media/media.amp"
  Say "  Reolink               /h264Preview_01_sub"
  Say "  ONVIF-generic         /onvif1  or  /stream1"
  Write-Host ""
  Say "Do not sweep for it. Each camera prints its own correct format on its own web"
  Say "page -- usually Setting > Network > Port, sometimes under RTSP or Streaming."
  Say "On the first camera this project met, twelve paths were guessed by hand while"
  Say "that page sat there stating the right one. ops/camera-brands.md lists more."
}

function NotFoundAdvice {
  Say "Is anything transmitting at all? Above zero means something is alive and asking"
  Say "for an address that nothing is handing out. Zero means it did not boot, so"
  Say "power-cycle it -- and the injector, if it is powered over Ethernet -- and wait"
  Say "two full minutes."
  Write-Host ""
  Write-Host '    $a=(Get-NetAdapterStatistics -Name "Ethernet 2").ReceivedBytes'
  Write-Host '    Start-Sleep 20'
  Write-Host '    (Get-NetAdapterStatistics -Name "Ethernet 2").ReceivedBytes - $a'
  Write-Host ""
  Say "Replace 'Ethernet 2' with your adapter; Get-NetAdapter names them, and a USB"
  Say "adapter is the one that appears only when the lead is plugged in."
  Write-Host ""
  Say "Then widen the search -- it may not be on $Subnet at all. Common ranges:"
  Say "  .\ops\find-camera.ps1 -Subnet 192.168.1     # most routers, and many factory statics"
  Say "  .\ops\find-camera.ps1 -Subnet 192.168.0     # most other routers"
  Say "  .\ops\find-camera.ps1 -Subnet 192.168.137   # Windows Internet Connection Sharing"
  Say "  .\ops\find-camera.ps1 -Subnet 10.0.0        # some corporate LANs"
  Write-Host ""
  Say "If you do not know the subnet, read it off this machine:  ipconfig"
  Say "then sweep the first three octets of each IPv4 Address it lists."
}

# ------------------------------------------------------------------ LIST MODE
if (-not $Want) {
  if ($rows.Count -eq 0) {
    Write-Host ""
    Bad "Nothing answered on $Subnet.1-254."
    NotFoundAdvice
    exit 1
  }
  Write-Host ""
  Good "$($rows.Count) device(s) answered on $Subnet"
  Write-Host ""
  Say "Not all of these are cameras -- this machine, the router and anything else on the"
  Say "LAN answer ARP too. A camera is the one whose http:// page shows a login for a"
  Say "camera, and whose MAC matches the label on its body."
  foreach ($r in ($rows | Sort-Object Ip)) {
    Write-Host ""
    Good "$($r.Ip)   ($(PrettyMac $r.Mac))"
    ReportOne $r.Ip
  }
  PathAdvice
  Write-Host ""
  Say "To follow one of these across reboots, pass its MAC:"
  Say "  .\ops\find-camera.ps1 -Mac <the MAC printed above>"
  Say "Better: give the camera a static address -- Setting > Network > TCP/IP, Mode"
  Say "Static -- and this script is never needed for it again."
  exit 0
}

# ---------------------------------------------------------------- SELECT MODE
$hit = $rows | Where-Object { $_.Mac -eq $Want } | Select-Object -First 1
if (-not $hit) {
  Write-Host ""
  Bad "$Mac did not answer on $Subnet.1-254."
  if ($rows.Count -gt 0) {
    Say "$($rows.Count) other device(s) did answer, so the sweep itself worked. Either the"
    Say "MAC is wrong, or the camera is on a different subnet. Drop -Mac to see them:"
    Say "  .\ops\find-camera.ps1 -Subnet $Subnet"
  }
  NotFoundAdvice
  exit 1
}

Write-Host ""
Good "Camera at $($hit.Ip)"
Write-Host ""
ReportOne $hit.Ip
PathAdvice
Write-Host ""
Say "Stop it moving: in the camera, Setting > Network > TCP/IP > Mode Static,"
Say "an address on $Subnet outside the DHCP pool, mask 255.255.255.0,"
Say "gateway $Subnet.1. Then this script is only ever needed once."
