<#
.SYNOPSIS
  Prints the camera's current address, and the URLs to use with it.

.DESCRIPTION
  ON macOS OR LINUX, USE ops/find-camera.sh INSTEAD. This file is Windows-only: `arp -a`
  prints MAC addresses with dashes here and with colons there, and
  Get-NetAdapterStatistics does not exist there at all. The .sh twin normalises both MAC
  spellings and reads the table with `ip neigh` on Linux or `arp -an` on macOS.
  Keep the two in step -- if you change what one prints, change the other.

  NOTE ON THE RTSP PATH PRINTED BELOW: `/cam/realmonitor?channel=1&subtype=1` is the
  documented Dahua path. On the first real CP Plus camera it returned 404, as did eleven
  other candidates; the one that worked was `/video/live?channel=1&subtype=1`. The camera
  prints its own correct format under Setting > Network > Port -- read it off there rather
  than sweeping.

  A camera left on DHCP behind Windows Internet Connection Sharing moves address
  constantly: ICS's lease table resets whenever the service restarts or the cable is
  unplugged, and both happen repeatedly while a camera is being mounted. Observed on one
  camera in a single afternoon: .3, .196, .126.

  So this finds it by MAC instead. A hardware address does not change, which makes it the
  only stable handle on a camera whose IP will not sit still.

  **The real fix is a static address in the camera** — Setting > Network > TCP/IP, Mode
  Static. This script is for finding it the first time, and for the times somebody forgot.

.NOTES
  Written after a one-line version of this returned `http://1`.

  The bug is worth recording because it is the shape this project keeps finding: PowerShell
  does not wrap a single result in an array, so

      $ip = ($line -split '\s+' | Where-Object { $_ -match '^\d' })[0]

  indexes the first CHARACTER of the matched string rather than the first element of a
  list. It printed a plausible-looking URL instead of failing, which is worse than
  crashing — a check that produces a wrong answer confidently is the defect class this
  whole codebase is written against.

  The version below uses a regex capture, which has no array-versus-scalar behaviour to
  get wrong.
#>

param(
  # Your camera's hardware address. Find it once with `arp -a` and it never changes.
  [string]$Mac = "aa-bb-cc-dd-ee-ff",
  # ICS uses 192.168.137.x. A router would be 192.168.0.x or similar.
  [string]$Subnet = "192.168.137",
  [string]$CameraUser = "admin"
)

Write-Host "Sweeping $Subnet.1-254 for $Mac ..."
Write-Host "(a camera needs ~90s from power-on: it boots first, asks for an address second)"

# Populate the ARP cache. Replies are discarded on purpose — some camera firmware ignores
# ICMP entirely, and ARP is what actually proves something is on the wire.
1..254 | ForEach-Object { ping -n 1 -w 80 "$Subnet.$_" | Out-Null }

$line = (arp -a | Select-String ([regex]::Escape($Mac)) | Select-Object -First 1).Line
if (-not $line) {
  Write-Host ""
  Write-Host "Not found." -ForegroundColor Red
  Write-Host "  Is anything transmitting at all? Run this - above zero means the camera is"
  Write-Host "  alive and asking for an address that nothing is handing out, which is an ICS"
  Write-Host "  restart away. Zero means it did not boot, so power-cycle and wait 2 minutes."
  Write-Host ""
  Write-Host '    $a=(Get-NetAdapterStatistics -Name "Ethernet 2").ReceivedBytes'
  Write-Host '    Start-Sleep 20'
  Write-Host '    (Get-NetAdapterStatistics -Name "Ethernet 2").ReceivedBytes - $a'
  exit 1
}

# A regex capture, deliberately. See the note above.
if ($line -notmatch '(\d{1,3}(?:\.\d{1,3}){3})') {
  Write-Host "Found the MAC but could not read an address out of: $line" -ForegroundColor Red
  exit 1
}
$ip = $Matches[1]

Write-Host ""
Write-Host "  Camera at $ip" -ForegroundColor Green
Write-Host ""
Write-Host "  Web page   http://$ip"
Write-Host "  RTSP       rtsp://${CameraUser}:<password>@${ip}:554/cam/realmonitor?channel=1&subtype=1"
Write-Host "             (Hikvision-OEM units: /Streaming/Channels/102)"
Write-Host ""
Write-Host "  Relay it   .\ops\push-camera.ps1 -CameraIp $ip"
Write-Host ""
Write-Host "  Stop it moving: in the camera, Setting > Network > TCP/IP > Mode Static," -ForegroundColor Yellow
Write-Host "  IP $Subnet.50, mask 255.255.255.0, gateway $Subnet.1. Then this script is" -ForegroundColor Yellow
Write-Host "  only ever needed once." -ForegroundColor Yellow
