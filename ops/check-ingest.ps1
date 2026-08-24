param(
    # Run ONLY the rendered-config verdict (section 3) and exit with its code, so the one
    # security-relevant part of this script can be executed by a test instead of grepped.
    # 0 = publishing needs a password on every declared path, 3 = refused, matching
    # ops/preflight-ingest.sh so the two platforms answer with the same numbers.
    [switch]$ConfigOnly,
    # Which file to judge. Defaults to ops\mediamtx.yml beside this script.
    [string]$ConfigPath,
    # Acknowledge a deliberate `make-ingest-config -Open` render, the way
    # `ops/preflight-ingest.sh --allow-anonymous` does. Without it, -ConfigOnly exits 3 on
    # an anonymous-publish config: nothing in the FILE distinguishes a deliberate open
    # render from one that lost its credentials, so only the operator can.
    [switch]$AllowAnonymous
)

# One command that checks the whole phone-camera chain and says what to do next.
#
#   .\ops\check-ingest.ps1
#   .\ops\check-ingest.ps1 -ConfigOnly [-ConfigPath X]   # just the config verdict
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
$anonymous = $false
function Ok    ($m) { Write-Host "  [ OK ] $m" -ForegroundColor Green }
function Bad   ($m, $fix) {
    $script:fail++
    Write-Host "  [FAIL] $m" -ForegroundColor Red
    Write-Host "         fix: $fix" -ForegroundColor Yellow
}
function Note  ($m) { Write-Host "         $m" -ForegroundColor DarkGray }
function Head  ($m) { Write-Host ""; Write-Host $m -ForegroundColor Cyan }

Push-Location $root

if (-not $ConfigOnly) {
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
}

# SAC-93. THIS SECTION USED TO PRINT A FALSE PASS, and it is the F1 defect on the only
# path a Windows operator has. It read the FIRST `- user:` line in the file and nothing
# else, so:
#
#   user: "" / pass: ""      -> did not match `user: any`, fell to the else branch, and
#                               printed "[ OK ] publishing requires a password" for a
#                               config MEASURED against mediamtx:1.9.3 as ACCEPTING an
#                               anonymous publish (`is publishing to path`).
#   no authInternalUsers:    -> `$publisher` was $null, neither branch ran, and the script
#                               said NOTHING AT ALL about authentication — on the config
#                               whose absent key makes MediaMTX fall back to its built-in
#                               `user: any` + `publish` default. The whole breach, silent.
#   named user / empty pass  -> "requires a password". A user name is not a password, and
#                               this script prints the name.
#
# So the verdict is now computed from every entry, per declared path, and ANYTHING IT
# CANNOT CLASSIFY IS A FAILURE rather than a pass — the property that keeps it from being
# defeated by the next shape nobody anticipated. It does not enumerate bad configs; it
# requires a good one.
#
# IT IS A TEXT PARSE, and this repository has been bitten by text parses before. Windows
# PowerShell has no YAML parser in the box, so the choice is a careful line walk or no
# check at all on the platform where the operator actually is. The mitigation is the
# direction it fails in: an unreadable block is REFUSED, and the authoritative gate is
# still ops/preflight-ingest.sh, which uses a real parser. Anything this reports as a
# failure is a failure; a pass here is weaker than a pass there, and says so.
function Test-IngestConfig {
    param([Parameter(Mandatory)][string]$Path)

    # Three separate verdicts on the file itself, most specific first, because `Test-Path`
    # alone says "it exists" for a DIRECTORY named mediamtx.yml — and that is the state an
    # operator is most likely to be in when they reach for this script. An older
    # docker-compose.yml bind-mounted ops\mediamtx.yml as a single file, and Docker
    # fabricates a missing bind-mount source as an empty directory, so the first
    # `--profile ingest up` on a tree where the generator had never run created one.
    # `Test-Path` was then true, this check said nothing, Get-Content failed on a
    # directory, and the operator was told their config declared no paths — a false
    # diagnosis of a real problem.
    if (Test-Path $Path -PathType Container) {
        Bad "ops\mediamtx.yml is a DIRECTORY, not the rendered config — Docker created it" `
            "Remove the folder, then render the real file: Remove-Item -Recurse '$Path' ; .\ops\make-ingest-config.ps1"
        Note "Nothing reads that folder. mediamtx exits with 'read /ops/mediamtx.yml: is a directory' until it is gone."
        return $null
    }
    if (-not (Test-Path $Path -PathType Leaf)) {
        Bad "ops\mediamtx.yml does not exist" ".\ops\make-ingest-config.ps1 -Open"
        return $null
    }
    if ((Get-Item $Path).Length -eq 0) {
        # This said "MediaMTX would run on its defaults, which allow anonymous publishing".
        # MEASURED against bluenviron/mediamtx:1.9.3 it does not: an empty config declares
        # no `paths`, MediaMTX logs `configuration loaded`, and then refuses EVERY publish —
        # anonymous and credentialled alike — with `closed: path 'phone/live' is not
        # configured`. Empty is fail-closed. It is still a stop, because no video can ever
        # arrive, but the reason is the opposite of the one this used to give and an
        # operator who cannot trust the reason cannot triage from it.
        Bad "ops\mediamtx.yml is EMPTY — it declares no paths, so MediaMTX refuses every publish with 'path ... is not configured'" `
            ".\ops\make-ingest-config.ps1"
        return $null
    }

    $lines = @(Get-Content $Path)

    # ── the declared paths ────────────────────────────────────────────────────────────
    # The two-space-indented `name:` keys after the top-level `paths:`. ALL of them, not
    # the first — there is one per camera now (see MTX_INGEST_PATHS in .env.example), and
    # the phone steps below can only walk one path at a time. Reporting one path out of
    # two would make this script a confident verdict on a camera it never looked at.
    $declaredPaths = @()
    $inPaths = $false
    foreach ($line in $lines) {
        if ($line -match '^paths:') { $inPaths = $true; continue }
        if ($inPaths -and $line -match '^\S') { $inPaths = $false }
        if ($inPaths -and $line -match '^\s*#') { continue }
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
    else {
        Bad "no path is declared in ops\mediamtx.yml — MediaMTX refuses every publish with 'path ... is not configured'" `
            ".\ops\make-ingest-config.ps1"
    }

    # ── the authInternalUsers block, entry by entry ───────────────────────────────────
    if (-not ($lines | Select-String -Pattern '^authInternalUsers:' -Quiet)) {
        Bad "ops\mediamtx.yml has NO authInternalUsers BLOCK, so it sets no publish password at all" `
            ".\ops\make-ingest-config.ps1"
        Note "MediaMTX does not fail closed on that. With the key absent it uses its built-in"
        Note "default of 'user: any' with a 'publish' permission, so ANYONE ON THE INTERNET CAN"
        Note "PUBLISH into the counter. Measured against mediamtx:1.9.3: 'is publishing to path'."
        Note "The file declares its paths and lists its settings, so it reads as complete."
        return $declared
    }

    $entries = @()
    $current = $null
    $perm = $null
    $inAuth = $false
    $unreadable = @()
    foreach ($line in $lines) {
        if ($line -match '^authInternalUsers:\s*(.*)$') {
            $inAuth = $true
            if ($Matches[1].Trim() -ne '') { $unreadable += $line.Trim() }
            continue
        }
        if (-not $inAuth) { continue }
        if ($line -match '^\S') { $inAuth = $false; continue }   # next top-level key
        if ($line -match '^\s*#' -or $line.Trim() -eq '') { continue }

        if ($line -match '^\s*-\s+user:\s*(.*)$') {
            $current = [ordered]@{ User = $Matches[1].Trim().Trim('"').Trim("'"); Pass = ''; Perms = @() }
            $entries += $current
            $perm = $null
        }
        elseif ($line -match '^\s*-\s+action:\s*(.*)$') {
            if ($null -eq $current) { $unreadable += $line.Trim(); continue }
            $perm = [ordered]@{ Action = $Matches[1].Trim().Trim('"').Trim("'"); Path = '*' }
            $current.Perms += $perm
        }
        elseif ($line -match '^\s*pass:\s*(.*)$') {
            if ($null -eq $current) { $unreadable += $line.Trim(); continue }
            $current.Pass = $Matches[1].Trim().Trim('"').Trim("'")
        }
        elseif ($line -match '^\s*path:\s*(.*)$') {
            if ($null -ne $perm) { $perm.Path = $Matches[1].Trim().Trim('"').Trim("'") }
        }
        elseif ($line -match '^\s*(ips|permissions):' ) { continue }
        elseif ($line -match '^\s*-') { $unreadable += $line.Trim() }
    }

    if ($unreadable.Count -gt 0) {
        Bad ("ops\mediamtx.yml has authInternalUsers lines this check cannot classify: " + ($unreadable -join " | ")) `
            ".\ops\make-ingest-config.ps1"
        Note "It refuses what it cannot read rather than guessing. Re-render, or run"
        Note "./ops/preflight-ingest.sh on a machine with python3 + PyYAML for a real parse."
        return $declared
    }
    if ($entries.Count -eq 0) {
        Bad "ops\mediamtx.yml has an authInternalUsers block with no entries, so nobody is authorised to publish" `
            ".\ops\make-ingest-config.ps1"
        return $declared
    }

    # Every correct config HAS an entry with `user: any` — the camera worker, which reads
    # back over the unpublished port 8554. So the question is never "does the file mention
    # authentication", it is whether an unauthenticated client can PUBLISH.
    $anon = @($entries | Where-Object { $_.User -eq 'any' -and ($_.Perms | Where-Object { $_.Action -eq 'publish' }) })
    $noName = @($entries | Where-Object { $_.User -eq '' -and ($_.Perms | Where-Object { $_.Action -eq 'publish' }) })
    $noPass = @($entries | Where-Object { $_.User -ne '' -and $_.User -ne 'any' -and $_.Pass -eq '' -and ($_.Perms | Where-Object { $_.Action -eq 'publish' }) })
    $good   = @($entries | Where-Object { $_.User -ne '' -and $_.User -ne 'any' -and $_.Pass -ne '' })

    foreach ($e in $noName) {
        if ($e.Pass -eq '') {
            # MEASURED against mediamtx:1.9.3, verdict from the server log because ffmpeg
            # exits 0 either way: user "" + pass "" ACCEPTS an anonymous publish.
            Bad "ops\mediamtx.yml grants publish through an entry with NO USER NAME AND NO PASSWORD (empty user, empty pass) — measured against mediamtx:1.9.3 that ACCEPTS an anonymous publish" `
                ".\ops\make-ingest-config.ps1"
        }
        else {
            Bad "ops\mediamtx.yml grants publish through an entry with NO USER NAME (a password, but no name) — the generator never writes that, so this file was produced some other way" `
                ".\ops\make-ingest-config.ps1"
            Note "Measured: an anonymous publish against this shape IS refused, so the port is not"
            Note "open to strangers. It is still wrong: this script prints the user name as the"
            Note "value to set on the publisher, and there is none to print."
        }
    }
    foreach ($e in $noPass) {
        Bad ("ops\mediamtx.yml grants publish to user '" + $e.User + "' whose password is EMPTY — a user name is not a secret, and this script prints it") `
            ".\ops\make-ingest-config.ps1"
    }

    if ($anon.Count -gt 0) {
        # A supported mode (-Open) AND what a lost credential looks like. Nothing in the
        # file distinguishes them, so this names the state rather than blessing it.
        $script:anonymous = $true
        Note ""
        Write-Host "  [ !! ] publishing is ANONYMOUS — user 'any' holds a publish grant" -ForegroundColor Red
        Note "No credentials are needed on the phone. That is what -Open renders, and it is also"
        Note "what a config that LOST its credentials looks like — the file cannot tell you which."
        Note "The cloud firewall is the only control on this port now. Restrict 1935 to the phone's IP."
        return $declared
    }
    if ($noName.Count -gt 0 -or $noPass.Count -gt 0) { return $declared }

    # Finally: does every declared path actually have an authenticated publisher? A path
    # with no publish grant accepts nothing — the camera reading it back goes offline and
    # the publisher is refused — so a config that cannot work is reported before the phone
    # step rather than after somebody presses record.
    $covered = @()
    foreach ($e in $good) {
        foreach ($p in $e.Perms) {
            if ($p.Action -eq 'publish') { $covered += $p.Path }
        }
    }
    $orphans = @($declaredPaths | Where-Object { $covered -notcontains $_ -and $covered -notcontains '*' })
    if ($declaredPaths.Count -eq 0) { return $declared }
    if ($orphans.Count -gt 0) {
        Bad ("these declared paths have no authenticated publisher: " + ($orphans -join ", ")) `
            ".\ops\make-ingest-config.ps1"
        Note "A declared path with no publish grant accepts nothing at all."
        return $declared
    }
    Ok "ADVISORY: the config FILE requires a password on every declared path"
    Note "Append ?user=USER&pass=PASS to the Larix URL. If that fails, re-render with -Open."
    Note "ADVISORY ONLY: this Windows check inspects the file. It does NOT evaluate an external"
    Note "authMethod (http/jwt), and cannot certify the running server. ops/preflight-ingest.sh"
    Note "is the authoritative gate; run it, or the container preflight, before trusting this."
    Note "This reads the FILE. MediaMTX also takes configuration from its environment and the"
    Note "environment wins — one variable is enough — so this is not a verdict on the server."
    return $declared
}

if ($ConfigOnly) {
    if (-not $ConfigPath) { $ConfigPath = $config }
    Head "3. The rendered config"
    $null = Test-IngestConfig -Path $ConfigPath
    Pop-Location
    if ($fail -gt 0) {
        Write-Host ""
        Write-Host "$fail check(s) failed on $ConfigPath." -ForegroundColor Red
        exit 3
    }
    if ($anonymous -and -not $AllowAnonymous) {
        # The state is stated, not blessed. Same rule and same exit code as
        # ops/preflight-ingest.sh, so the two platforms answer with the same number.
        Write-Host ""
        Write-Host "REFUSED: ops\mediamtx.yml allows ANONYMOUS PUBLISHING." -ForegroundColor Red
        Write-Host "  If that is deliberate, re-run with -AllowAnonymous and restrict port 1935" -ForegroundColor Yellow
        Write-Host "  to the publisher's address. If it is not, render the password version:" -ForegroundColor Yellow
        Write-Host "  .\ops\make-ingest-config.ps1" -ForegroundColor Yellow
        exit 3
    }
    Write-Host ""
    if ($anonymous) {
        Write-Host "Config verdict: ANONYMOUS PUBLISHING, acknowledged. The firewall is the only control." -ForegroundColor Red
    }
    else {
        Write-Host "Config verdict (ADVISORY): the config FILE requires a password on every declared path." -ForegroundColor Yellow
        Write-Host "  Advisory only — not a verdict on the running server (the environment can override," -ForegroundColor Yellow
        Write-Host "  and an external authMethod is not evaluated here). ops/preflight-ingest.sh is the gate." -ForegroundColor Yellow
    }
    exit 0
}

Head "3. The rendered config"
$declared = Test-IngestConfig -Path $config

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
