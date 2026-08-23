# One command that checks the whole phone-camera chain and says what to do next.
#
#   .\ops\check-ingest.ps1
#
# Why this exists: getting a phone publishing into this stack took an operator six
# rounds of copy-pasting logs, and five of those rounds were spent on the wrong
# suspect because each symptom pointed somewhere plausible and wrong. Every check
# below is one that was actually needed, in the order that eliminates the most.
#
# See ops/phone-over-internet.md for the whole story.

$ErrorActionPreference = "Continue"
$root   = Split-Path -Parent $PSScriptRoot
$config = Join-Path $root "ops\mediamtx.yml"

$fail = 0
function Ok    ($m) { Write-Host "  [ OK ] $m" -ForegroundColor Green }
function Bad   ($m, $fix) {
    $script:fail++
    Write-Host "  [FAIL] $m" -ForegroundColor Red
    Write-Host "         fix: $fix" -ForegroundColor Yellow
}
function Note  ($m) { Write-Host "         $m" -ForegroundColor DarkGray }
function Head  ($m) { Write-Host ""; Write-Host $m -ForegroundColor Cyan }

Push-Location $root

Head "1. The ingest server"
$ps = docker compose --profile ingest ps mediamtx 2>&1 | Out-String
if ($ps -match "Up ") {
    Ok "mediamtx is running"
} elseif ($ps -match "Restarting|Exit") {
    Bad "mediamtx is not staying up" "docker compose logs mediamtx --tail 20 — usually a missing or stale ops\mediamtx.yml"
} else {
    Bad "mediamtx is not running" "docker compose --profile ingest up -d mediamtx   (the --profile is required every time)"
}

Head "2. Port 1935"
if ((netstat -an | Select-String ":1935.*LISTENING").Count -gt 0) {
    Ok "something is listening on 1935"
} else {
    Bad "nothing is listening on 1935" "start mediamtx (check 1)"
}

$rules = @(Get-NetFirewallRule -Direction Inbound -Action Allow -Enabled True 2>$null |
    Where-Object { ($_ | Get-NetFirewallPortFilter).LocalPort -contains 1935 })
if ($rules.Count -gt 0) {
    Ok "Windows Firewall allows inbound 1935 ($($rules.Count) rule(s))"
} else {
    Bad "no Windows Firewall rule for inbound 1935" 'run as Administrator: New-NetFirewallRule -DisplayName "RTMP ingest 1935" -Direction Inbound -Protocol TCP -LocalPort 1935 -Action Allow'
}
Note "The cloud security group is separate and this script cannot see it."

Head "3. The rendered config"
# SAC-93. Three separate verdicts, most specific first, because `Test-Path` alone says
# "it exists" for a DIRECTORY named mediamtx.yml — and that is the state an operator is
# most likely to be in when they reach for this script. An older docker-compose.yml
# bind-mounted ops\mediamtx.yml as a single file, and Docker fabricates a missing
# bind-mount source as an empty directory, so the first `--profile ingest up` on a tree
# where the generator had never run created one. `Test-Path` was then true, this check
# said nothing, Get-Content failed on a directory, and the operator was told their
# config declared no paths — a false diagnosis of a real problem.
if (Test-Path $config -PathType Container) {
    Bad "ops\mediamtx.yml is a DIRECTORY, not the rendered config — Docker created it" `
        "Remove the folder, then render the real file: Remove-Item -Recurse '$config' ; .\ops\make-ingest-config.ps1"
    Note "Nothing reads that folder. mediamtx exits with 'read /ops/mediamtx.yml: is a directory' until it is gone."
    $declared = $null
} elseif (-not (Test-Path $config -PathType Leaf)) {
    Bad "ops\mediamtx.yml does not exist" ".\ops\make-ingest-config.ps1 -Open"
    $declared = $null
} elseif ((Get-Item $config).Length -eq 0) {
    # This said "MediaMTX would run on its defaults, which allow anonymous publishing".
    # MEASURED against bluenviron/mediamtx:1.9.3 it does not: an empty config declares no
    # `paths`, MediaMTX logs `configuration loaded`, and then refuses EVERY publish —
    # anonymous and credentialled alike — with `closed: path 'phone/live' is not
    # configured`. Empty is fail-closed. It is still a stop, because no video can ever
    # arrive, but the reason is the opposite of the one this used to give and an operator
    # who cannot trust the reason cannot triage from it.
    Bad "ops\mediamtx.yml is EMPTY — it declares no paths, so MediaMTX refuses every publish with 'path ... is not configured'" `
        ".\ops\make-ingest-config.ps1"
    $declared = $null
} else {
    $lines = Get-Content $config
    # The declared paths: the two-space-indented `name:` keys after the top-level
    # `paths:`. ALL of them, not the first — there is one per camera now (see
    # MTX_INGEST_PATHS in .env.example), and the phone steps below can only walk one
    # path at a time. Reporting one path out of two would make this script a confident
    # verdict on a camera it never looked at.
    $declaredPaths = @()
    $inPaths = $false
    foreach ($line in $lines) {
        if ($line -match '^paths:') { $inPaths = $true; continue }
        if ($inPaths -and $line -match '^\s+#') { continue }
        if ($inPaths -and $line -match '^  (\S+):\s*$') { $declaredPaths += $Matches[1] }
    }
    $declared = $null
    if ($declaredPaths.Count -gt 0) { $declared = $declaredPaths[0] }
    if ($declared) {
        Ok "declared path: $declared"
        if ($declaredPaths.Count -gt 1) {
            Note ("ops\mediamtx.yml declares " + $declaredPaths.Count + " paths: " + ($declaredPaths -join ", "))
            Note "Step 6 below checks the FIRST one only. For another camera, put its path first in MTX_INGEST_PATHS, re-render, and run this again."
        }
    }
    else { Bad "no path is declared in ops\mediamtx.yml" ".\ops\make-ingest-config.ps1 -Open" }

    $publisher = ($lines | Select-String -Pattern '^\s+- user:' | Select-Object -First 1).Line
    if ($publisher -match 'user:\s*any') {
        Ok "publishing is ANONYMOUS (-Open mode) — no credentials needed on the phone"
        Note "The cloud firewall is what protects this port now. Restrict 1935 to the phone's IP."
    } elseif ($publisher) {
        Ok "publishing requires a password"
        Note "Append ?user=USER&pass=PASS to the Larix URL. If that fails, re-render with -Open."
    }
}

Head "4. Did mediamtx load THIS file?"
$loaded = docker compose logs mediamtx 2>&1 | Select-String "configuration loaded" | Select-Object -Last 1
if ($loaded) {
    Ok $loaded.Line.Trim()
    Note "If that timestamp is older than your last make-ingest-config run, the container kept the old file:"
    Note "  docker compose --profile ingest up -d --force-recreate mediamtx"
} else {
    Bad "mediamtx never logged 'configuration loaded'" "docker compose logs mediamtx --tail 20"
}

Head "5. This VM's public address"
try {
    $ip = (Invoke-WebRequest -Uri "https://ifconfig.me/ip" -UseBasicParsing -TimeoutSec 10).Content.Trim()
    Ok "public IP: $ip"
} catch {
    $ip = "<VM-public-IP>"
    Bad "could not determine the public IP" "check outbound internet on the VM"
}

if ($declared) {
    Write-Host ""
    Write-Host "  Larix URL   : rtmp://${ip}:1935/$declared" -ForegroundColor White
    Write-Host "  Target type : Default (no authorization)" -ForegroundColor White
    Write-Host "  Camera URL  : rtsp://mediamtx:8554/$declared" -ForegroundColor White
    Note "Azure public IPs are Dynamic by default and change when the VM stops. Set it to Static."
}

if ($fail -gt 0) {
    Write-Host ""
    Write-Host "$fail check(s) failed. Fix those first — the phone cannot succeed past them." -ForegroundColor Red
    Pop-Location
    exit 1
}

Head "6. Now the phone"
Write-Host "  Open Larix and press the red record button." -ForegroundColor White
Write-Host "  Watching the log for 30 seconds..." -ForegroundColor White
Start-Sleep -Seconds 30

$recent = docker compose logs mediamtx --since 40s 2>&1 | Out-String
Write-Host ""
if ($recent -match "is publishing to path '([^']+)'") {
    $path = $Matches[1]
    Write-Host "CONNECTED. The phone is publishing to path '$path'." -ForegroundColor Green
    Write-Host ""
    Write-Host "Next: dashboard -> Settings -> Cameras -> Add camera" -ForegroundColor White
    Write-Host "  RTSP URL : rtsp://mediamtx:8554/$path" -ForegroundColor White
    Write-Host "  Keep the phone recording while you press Probe and add." -ForegroundColor White
} elseif ($recent -match "path '([^']+)' is not configured") {
    $wanted = $Matches[1]
    Write-Host "The phone reached the server, but published to path '$wanted'." -ForegroundColor Red
    Write-Host "The config declares '$declared'. MediaMTX joins BOTH url segments." -ForegroundColor Yellow
    Write-Host "  fix: set the Larix URL to  rtmp://${ip}:1935/$declared" -ForegroundColor Yellow
} elseif ($recent -match "authentication failed") {
    Write-Host "The phone reached the server and was refused on credentials." -ForegroundColor Red
    Write-Host "  fix: .\ops\make-ingest-config.ps1 -Open" -ForegroundColor Yellow
    Write-Host "       docker compose --profile ingest up -d --force-recreate mediamtx" -ForegroundColor Yellow
    Write-Host "       then clear the Login/Password fields in Larix and remove ?user=&pass= from the URL" -ForegroundColor Yellow
} elseif ($recent -match "\[RTMP\].*opened") {
    Write-Host "The phone connected, then the connection ended without publishing." -ForegroundColor Red
    Write-Host "  fix: docker compose logs mediamtx --tail 20   — the reason is on the 'closed:' line" -ForegroundColor Yellow
} else {
    Write-Host "NOTHING ARRIVED. No connection attempt reached mediamtx at all." -ForegroundColor Red
    Write-Host ""
    Write-Host "That is a network problem, not a server one. In order:" -ForegroundColor Yellow
    Write-Host "  1. Is the URL in Larix exactly  rtmp://${ip}:1935/$declared  ?" -ForegroundColor Yellow
    Write-Host "  2. Cloud security group: inbound TCP 1935 allowed from the phone's address?" -ForegroundColor Yellow
    Write-Host "     Open ifconfig.me ON THE PHONE for its current address. Mobile data changes it." -ForegroundColor Yellow
    Write-Host "  3. Try the phone on the other network (WiFi instead of mobile data, or the reverse)." -ForegroundColor Yellow
    Write-Host "     Some carriers and office networks block outbound port 1935." -ForegroundColor Yellow
    Write-Host "  4. Did you actually press record? Larix shows a timer when it is trying." -ForegroundColor Yellow
}

Pop-Location
