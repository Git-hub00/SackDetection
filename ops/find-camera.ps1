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
  First three octets to sweep. Omit it and the range is taken from this machine's own
  address -- this script runs on the machine that has to reach the camera, so that is the
  only evidence available. If this machine is on more than one range the script REFUSES and
  asks which, because a counting server normally has one leg on the camera network and one
  on the office network and nothing here knows which side the camera is on.
  For reference when you do name one: 192.168.1 and 192.168.0 are most routers and many
  cameras' factory static; 192.168.137 is Windows Internet Connection Sharing.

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

  WHAT IS VERIFIED BY RUNNING, AND WHAT IS NOT. This block said "NOT VERIFIED BY RUNNING"
  until 23 Aug, and that is no longer true: PowerShell 7.4.6 runs this file under
  backend/tests/test_find_camera_twins.py, which parses it, drives list mode and select
  mode against captured `arp -a` output through the SACK_FAKE_ARP_TABLE hook, asserts every
  line it prints as written, refuses a MAC typo and an empty -Mac, reads its failures off
  stderr, derives the subnet from a fixed set of host addresses, and compares the real
  NormMac against the real norm_mac on twenty spellings.

  Running it found a defect three review rounds of reading it had not: a camera that had
  moved was reported as two devices, and select mode named whichever address `arp` listed
  first.

  STILL NOT VERIFIED: this file has never run on Windows. The ping sweep and the live
  `arp -a` read are the parts pwsh-on-Linux cannot exercise, and `Get-NetAdapterStatistics`
  does not exist off Windows. Treat the first run on a real Windows machine as the test for
  those, and fix this file if it is wrong.
#>

param(
  # Empty means "list every device that answered". A default MAC here would be one site's
  # camera hard-coded into everyone else's tool, and would report "not found" for the rest
  # of the world.
  [string]$Mac = "",
  # EMPTY BY DEFAULT, FOR THE SAME REASON THE MAC IS. This was "192.168.137" -- the range
  # Windows Internet Connection Sharing hands out, i.e. the range this script was written
  # on with one camera plugged into a laptop. It is one site's network hard-coded into
  # everyone else's tool, and it is worse than the MAC default was: with an empty MAC the
  # tool lists everything and you see the truth, but with the wrong subnet it sweeps a range
  # where nothing lives and reports "Nothing answered on 192.168.137.1-254". An operator
  # whose camera is on 192.168.1.108 reads that as "the camera is unreachable".
  # Empty means "work it out from this machine's own addresses, and refuse rather than
  # guess" -- see the derivation below.
  [string]$Subnet = "",
  [string]$CameraUser = "admin",
  # A guess, and deliberately the same guess the .sh twin makes. See the note above.
  [string]$StreamPath = "/video/live?channel=1&subtype=1"
)

$ErrorActionPreference = "Stop"

function Say($t)  { Write-Host "  $t" }
function Good($t) { Write-Host "  OK $t" -ForegroundColor Green }

# FAILURES GO TO STDERR. `Write-Host` writes to the information stream, which a redirect
# captures along with everything else -- so `.\ops\find-camera.ps1 > cameras.txt` put the
# reason for a failure into the file and left the terminal silent, which reads as a script
# that hung. The .sh twin has always sent its failures to stderr and has a test pinning it;
# this side had neither.
#
# [Console]::Error.WriteLine rather than Write-Error: Write-Error raises, and with
# $ErrorActionPreference = "Stop" that would terminate before the Say lines that explain
# what to do about it ever print.
function Bad($t)  {
  [Console]::Error.WriteLine("  X  $t")
}

# Twelve lowercase hex digits, or "" if it is not a MAC. Each octet is zero-padded before
# the digits are joined, so 0:15:5d:1:2:3 and 00-15-5D-01-02-03 and 00155D010203 are one
# address. Returning "" rather than a short string means the caller cannot accidentally
# compare two different-length things and call them unequal for the wrong reason.
function NormMac($value) {
  if (-not $value) { return "" }
  $lower = $value.ToLowerInvariant()
  if ($lower -match '[:-]') {
    # Empty fields are DROPPED, not rejected. A leading, trailing or doubled separator is
    # a paste artefact: `0a:1b:2c:3d:4e:5f:` is the same address. The .sh twin used to
    # swallow those and this side used to refuse them, so the same --mac found the camera
    # on Linux and was told "not a MAC address" on Windows. Six kept octets or nothing.
    $kept = @()
    foreach ($p in ($lower -split '[:-]')) {
      # REJECT a non-hex character; do NOT strip it. Deleting the bad digit turned
      # `0a:1b:2c:3d:4e:5G` into `...4e:5`, which then padded to `...4e:05` -- a DIFFERENT
      # device, reported as the camera with exit 0 while the script echoed back what the
      # operator had typed. A typo has to be a refusal, never a redirection.
      if ($p.Length -eq 0) { continue }
      if ($p -notmatch '^[0-9a-f]{1,2}$') { return "" }
      $kept += $p
    }
    if ($kept.Count -ne 6) { return "" }
    $out = ""
    foreach ($h in $kept) { $out += $h.PadLeft(2, '0') }
    return $out
  }
  $flat = ($lower -replace '[^0-9a-f]', '')
  if ($flat.Length -ne 12) { return "" }
  return $flat
}

# THE SWEEP MUST BE ALLOWED TO FAIL. Most of 254 addresses do not answer, and `ping`
# exits non-zero for each one. PowerShell 7.3 and later turns a native command's non-zero
# exit into a TERMINATING error while $ErrorActionPreference is "Stop"
# ($PSNativeCommandUseErrorActionPreference), so with "Stop" set at the top of this file
# the FIRST unanswered address would kill the script before the ARP table is ever read --
# and the first unanswered address is usually 192.168.x.1 or .2.
#
# Assigning the preference INSIDE this function scopes it to the function, so nothing else
# in the script relaxes. ops/push-camera.ps1 already does exactly this around its ffprobe
# call and documents why; this file was written without it, and a reviewer caught that the
# new Windows path was dead on arrival on any modern PowerShell.
function SweepArpCache($subnet) {
  $ErrorActionPreference = "Continue"
  1..254 | ForEach-Object { ping -n 1 -w 80 "$subnet.$_" 2>&1 | Out-Null }
}

# THE READ MUST ALSO BE ALLOWED TO FAIL. Windows `arp -a` exits NON-ZERO when the cache is
# empty -- which is precisely the state the "table came back empty" branch below exists to
# report. Left at top level under $ErrorActionPreference = "Stop", that exit terminated the
# script before the branch could run, so the one situation with a written explanation was
# the one that could never reach it. Same trap as the ping sweep, one line further down,
# and the round-one fix only covered the sweep.
function ReadArpTable {
  $ErrorActionPreference = "Continue"
  $out = arp -a 2>&1
  # A non-zero exit with no rows is "nothing resolved yet", not a crash. Return what came
  # back and let the caller decide; $LASTEXITCODE is deliberately not consulted, because
  # an empty cache and a broken command are told apart by the CONTENT, not the status.
  return $out
}

function PrettyMac($norm) {
  # 00155d010203 -> 00:15:5d:01:02:03, the spelling printed on labels. A colon after every
  # pair except the last; `-replace` is regex here, which is what is wanted, and `(?!$)`
  # is what stops it appending a trailing colon.
  return ($norm -replace '(.{2})(?!$)', '$1:')
}

# Validate what was typed before sweeping 254 addresses on the strength of it.
# `-Mac ""` -- which is what `-Mac $env:CAMERA_MAC` looks like when that variable is not
# set -- must not silently list everything and exit 0. Omitting the parameter is how you
# list. PSBoundParameters distinguishes "not passed" from "passed as empty".
if ($PSBoundParameters.ContainsKey('Mac') -and -not $Mac) {
  Bad "-Mac was given an empty value."
  Say "Omit -Mac entirely to list every device found."
  exit 1
}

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

# ---------------------------------------------------------------------------- SUBNET
# WHICH RANGE TO SWEEP, when -Subnet was not given. Deliberately the same three-way answer
# as the .sh twin: exactly one range on this machine -> sweep it and say where the number
# came from; more than one -> REFUSE and ask; none -> REFUSE and say why.
#
# The refusal on more than one is the point. `Get-NetRoute` would hand back the DEFAULT
# route, which on a dual-homed counting server is the OFFICE leg -- the wrong one,
# confidently. Nothing on this machine knows which leg the camera is on.
#
# .NET rather than Get-NetIPAddress: `GetAllNetworkInterfaces` is present on every
# PowerShell, including pwsh on Linux and macOS, and needs no module. Get-NetIPAddress is
# Windows-only, so a test could not have run this path.
#
# TEST HOOK: SACK_FAKE_HOST_IP, addresses separated by spaces or commas. Same contract as
# SACK_FAKE_ARP_TABLE -- loud, and a test asserts the real path still runs with it unset.
function SweepableAddress($ip) {
  if ($ip -match '^(127\.|169\.254\.|0\.)') { return $false }
  # First octet 224 and up: multicast and reserved, which also covers 255.255.255.255. That
  # was a separate clause until the twin rule forbidding a `.255` filter caught it -- and
  # that rule is right, because `.255` is a real host address on any prefix shorter than /24.
  $first = [int]($ip -split '\.')[0]
  if ($first -ge 224) { return $false }
  return $true
}

# Each octet checked against 255, not just the dotted-quad SHAPE. `^\d{1,3}(\.\d{1,3}){3}$`
# accepts 192.168.1.999, and the .sh twin's `valid_ipv4` rejects it -- so a fake host
# address of 192.168.1.999 derived a range here (swept 192.168.1) while the .sh refused it,
# the two twins disagreeing about the same invalid input under a suite that was green. Same
# octet-range semantics as `valid_ipv4`, so the pair agrees.
function ValidIPv4($ip) {
  if ($ip -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { return $false }
  foreach ($o in ($ip -split '\.')) {
    if ([int]$o -gt 255) { return $false }
  }
  return $true
}

function HostAddresses {
  $fake = $env:SACK_FAKE_HOST_IP
  if ($fake) { return @($fake -split '[,\s]+' | Where-Object { $_ }) }
  $out = New-Object System.Collections.ArrayList
  # Own scope for the preference: a down or virtual adapter throws on GetIPProperties(),
  # and under `$ErrorActionPreference = "Stop"` at the top of this file one bad adapter
  # would kill the whole script rather than being skipped.
  $ErrorActionPreference = "Continue"
  try {
    foreach ($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
      if ($nic.OperationalStatus -ne 'Up') { continue }
      try {
        foreach ($ua in $nic.GetIPProperties().UnicastAddresses) {
          if ($ua.Address.AddressFamily -eq 'InterNetwork') {
            [void]$out.Add($ua.Address.ToString())
          }
        }
      } catch { continue }
    }
  } catch { }
  return @($out)
}

# The distinct /24s. Two addresses on one /24 are not a question worth asking.
function HostSubnets {
  $seen = New-Object System.Collections.Generic.HashSet[string]
  foreach ($a in @(HostAddresses)) {
    if (-not (ValidIPv4 $a)) { continue }
    if (-not (SweepableAddress $a)) { continue }
    [void]$seen.Add(($a -replace '\.\d+$', ''))
  }
  return @($seen | Sort-Object)
}

# AN EXPLICIT EMPTY -Subnet IS A MISTAKE, NOT A REQUEST TO DERIVE. `-Subnet
# "$env:CAMERA_SUBNET"` with that variable unset is the shape this arrives in, and falling
# through to the derivation would sweep a range the operator never asked for and never saw
# named. `-not $Subnet` cannot tell "" from absent, so the binding is asked instead -- the
# same distinction the .sh twin makes for an empty --mac and an empty --subnet, and the .ps1
# was the half that did not make it.
if ($PSBoundParameters.ContainsKey('Subnet') -and -not $Subnet) {
  Bad "-Subnet was given an empty value."
  Say "Omit -Subnet entirely to derive it from this machine."
  exit 1
}

$subnetSource = "given"
if (-not $Subnet) {
  if ($env:SACK_FAKE_HOST_IP) {
    Say "*** SACK_FAKE_HOST_IP is set: the range below is not this machine. Test mode. ***"
    [Console]::Error.WriteLine("  *** SACK_FAKE_HOST_IP is set: test mode. ***")
  }
  # @() AT THE CALL SITE, not just inside the function. `return @($x)` unrolls on the way
  # out, so a single-element array arrives as a scalar string -- and `$candidates[0]` on a
  # string is its first CHARACTER, which turned 192.168.1 into "1" and then swept "1.1-254".
  # This is the exact trap this file's own .NOTES block was written about, and it caught this
  # code anyway. Found by running it; no reading of it would have.
  $candidates = @(HostSubnets)
  if ($candidates.Count -eq 1) {
    # `[0]` under `Count -eq 1` is the only element, so `[0]` and `[-1]` are the same
    # value and no fixture can tell them apart -- a mutation to `[-1]` survives, and
    # correctly so. Recorded rather than given a test that could not fail. What IS tested is
    # that a single candidate yields the whole range and not its first character, which is
    # the mistake this line actually made.
    $Subnet = $candidates[0]
    $subnetSource = "derived"
    Say "No -Subnet given, so sweeping the range this machine is on: $Subnet.1-254"
  } elseif ($candidates.Count -gt 1) {
    Bad "This machine is on $($candidates.Count) ranges, and only you know which one the camera is on."
    Say "Nothing here can tell them apart -- a counting server usually has one leg on the"
    Say "camera network and one on the office network, and sweeping the office one would"
    Say "report the camera missing when it is fine. So: pick one."
    Write-Host ""
    foreach ($c in $candidates) { Say "  .\ops\find-camera.ps1 -Subnet $c" }
    Write-Host ""
    Say "If you do not know, the camera is on the same range as the switch it is plugged"
    Say "into. Its factory static is often 192.168.1.108."
    exit 1
  } else {
    Bad "No ordinary IPv4 address was found on any adapter that is up."
    Say "Either the cable is out, or DHCP has not answered yet -- which shows up as a"
    Say "169.254.x.x address, and that is not a range any camera is on. Check:"
    Say "  Get-NetIPAddress -AddressFamily IPv4"
    Say "  Get-NetAdapter"
    Write-Host ""
    Say "Or name the range yourself, if you know it:"
    Say "  .\ops\find-camera.ps1 -Subnet 192.168.1"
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
  # To stderr as well as stdout: a redirect must not be able to hide the fact that the
  # numbers below did not come from this machine.
  Say "*** SACK_FAKE_ARP_TABLE is set: the table below is not this machine's. Test mode. ***"
  [Console]::Error.WriteLine("  *** SACK_FAKE_ARP_TABLE is set: test mode, no network swept. ***")
  $lines = $table -split "`r?`n"
} else {
  SweepArpCache $Subnet
  $lines = ReadArpTable
}

if (-not $lines) {
  # NOT proof the read failed. `arp -a` prints nothing at all on an interface that has only
  # just come up, which is exactly where somebody is sixty seconds after connecting a
  # camera. Asserting "the read failed" there sends them to debug their own tooling instead
  # of waiting. The .sh twin was corrected first and this side was left behind.
  Bad "The ARP table is empty: nothing on $Subnet has been resolved yet."
  Say "That is the normal state on an interface that has only just come up. Either the"
  Say "sweep reached nothing, or the read itself failed, and these tell them apart:"
  Say "  arp -a                 # empty here too means nothing has answered"
  Say "  Get-NetAdapter         # is the adapter actually Up?"
  Write-Host ""
  Say "A camera needs about 90 seconds from power-on. If it has had that, widen the sweep:"
  Say "  .\ops\find-camera.ps1 -Subnet 192.168.1"
  exit 1
}

# Parse into rows FIRST, then either list them all or pick one. Both modes read the same
# rows, so what -Mac selects from is exactly what no -Mac shows.
$rows = New-Object System.Collections.ArrayList
$seen = New-Object System.Collections.Generic.HashSet[string]
$otherSubnets = New-Object System.Collections.Generic.HashSet[string]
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
  # ONLY ROWS ON THE SWEPT SUBNET. `arp -a` is the whole machine's table -- a Docker
  # bridge on 172.17.x, a Wi-Fi interface on another range, a VPN. Listing those under
  # "N device(s) answered on $Subnet" is a wrong answer, and the .sh twin was measured
  # doing exactly that. Counted separately, because if the camera is not in the list then
  # knowing which other ranges have devices is the most useful next thing to know.
  if (-not $ip.StartsWith("$Subnet.")) {
    $other = $ip.Substring(0, $ip.LastIndexOf('.'))
    if (-not $otherSubnets.Contains($other)) { [void]$otherSubnets.Add($other) }
    continue
  }
  # DEDUPED ON THE PAIR, so a camera that has moved keeps BOTH of its rows here and the
  # collapse below picks one per MAC. Deduping on the pair alone was the .ps1 half of the
  # bug a reviewer found on the .sh: two addresses for one hardware address were reported
  # as two devices, and select mode named whichever `arp` happened to list first.
  if (-not $seen.Add("$ip $nm")) { continue }
  # NO FRESHNESS RANKING ON THIS PLATFORM, deliberately. Windows `arp -a` has no freshness
  # column -- its Type is `dynamic` or `static`, and neither says whether the entry is
  # current. The .sh twin gets a real signal from `ip neigh` (REACHABLE / STALE) and ranks
  # on it; there is nothing equivalent to use here. Inventing a preference from the Type
  # column would be a guess dressed as a fact, and a rank field that is always the same
  # value would be a decision that cannot decide -- so every row ties, and the tie is
  # admitted out loud in select mode rather than resolved silently.
  [void]$rows.Add([pscustomobject]@{ Ip = $ip; Mac = $nm })
}

# ONE ROW PER HARDWARE ADDRESS for the listing and the count. `$allRows` keeps every row so
# select mode can say when a MAC carried two addresses; `$rows` is what gets listed. Two
# tables, and the second is not redundant -- the .sh twin's first attempt at this warning
# read it off the collapsed table, where the count is always one and the guard can never
# fire. Sorted by MAC then address, so which row is chosen does not depend on the order
# `arp` happened to print -- with no freshness signal to rank on, the choice is arbitrary
# and a stable arbitrary choice is at least reproducible.
$allRows = @($rows | Sort-Object Mac, Ip)
$seenMac = New-Object System.Collections.Generic.HashSet[string]
$rows = New-Object System.Collections.ArrayList
foreach ($r in $allRows) { if ($seenMac.Add($r.Mac)) { [void]$rows.Add($r) } }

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

# Said in both modes: "the camera is not here" and "the camera is somewhere else" are the
# same question from an operator's side. Mirrors other_subnet_hint() in the .sh twin.
function OtherSubnetHint {
  if ($otherSubnets.Count -eq 0) { return }
  Write-Host ""
  Say "The ARP table also holds devices on $($otherSubnets.Count) other range(s), which this sweep did"
  Say "not touch. If the camera is not listed above, it may be on one of these:"
  foreach ($s in ($otherSubnets | Sort-Object)) { Say "  .\ops\find-camera.ps1 -Subnet $s" }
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
    # WHERE THE RANGE CAME FROM CHANGES THE ANSWER. If the operator named it, the likeliest
    # explanation is that they named the wrong one. If it was derived from this machine's
    # own address then the range is certainly right and it is genuinely empty, and sending
    # that operator away to re-check a number they never typed wastes the trip.
    if ($subnetSource -eq "derived") {
      Say "That range came from this machine's own address, so it is the right range and"
      Say "nothing on it answered. The camera is either not powered, not plugged into this"
      Say "network, or still booting (about 90 seconds from power-on)."
    } else {
      Say "You named that range. If the camera is on a different one this sweep could not"
      Say "have seen it -- omit -Subnet and this machine's own range is used."
    }
    OtherSubnetHint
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
  OtherSubnetHint
  Write-Host ""
  Say "To follow one of these across reboots, pass its MAC:"
  Say "  .\ops\find-camera.ps1 -Mac <the MAC printed above>"
  Say "Better: give the camera a static address -- Setting > Network > TCP/IP, Mode"
  Say "Static -- and this script is never needed for it again."
  exit 0
}

# ---------------------------------------------------------------- SELECT MODE
$matching = @($allRows | Where-Object { $_.Mac -eq $Want })
$hit = $matching | Select-Object -First 1
if (-not $hit) {
  Write-Host ""
  Bad "$Mac did not answer on $Subnet.1-254."
  if ($rows.Count -gt 0) {
    Say "$($rows.Count) other device(s) did answer, so the sweep itself worked. Either the"
    Say "MAC is wrong, or the camera is on a different subnet. Drop -Mac to see them:"
    Say "  .\ops\find-camera.ps1 -Subnet $Subnet"
  }
  OtherSubnetHint
  NotFoundAdvice
  exit 1
}

Write-Host ""
Good "Camera at $($hit.Ip)"
# TWO ADDRESSES FOR ONE MAC is a guess, and on Windows it is always a guess: `arp -a` never
# marks one entry current, so every row ties (see the parsing comment above) and any
# duplicate at all is a tie. A guess printed as a fact is the failure this script keeps
# producing, so it is said out loud instead.
$tied = $matching
if ($tied.Count -gt 1) {
  Write-Host ""
  Say "CAUTION: $($tied.Count) addresses in the ARP table carry this hardware address, and"
  Say 'arp -a does not say which is current. The one above is a guess between:'
  foreach ($r in $tied) { Say "  $($r.Ip)" }
  Say "A camera that has just moved leaves its old address behind. Clear the stale entry"
  Say "  arp -d *"
  Say "then run this again. Or give the camera a static address and never do this twice."
}
Write-Host ""
ReportOne $hit.Ip
PathAdvice
Write-Host ""
Say "Stop it moving: in the camera, Setting > Network > TCP/IP > Mode Static,"
Say "an address on $Subnet outside the DHCP pool, mask 255.255.255.0,"
Say "gateway $Subnet.1. Then this script is only ever needed once."
