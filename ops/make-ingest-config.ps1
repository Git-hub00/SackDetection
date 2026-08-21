# Render ops/mediamtx.yml from the template, substituting the publish credentials
# from .env. Run once, and again whenever you change the password or add a camera.
#
#   .\ops\make-ingest-config.ps1
#
# The rendered file is gitignored: the secret belongs in .env and nowhere else.
# See ops/phone-over-internet.md.
#
# ONE PATH AND ONE CREDENTIAL PAIR PER CAMERA, READ FROM .env
#
#   MTX_INGEST_PATHS=phone/live,cam2/live    comma-separated, `app/stream` each
#   MTX_PUBLISH_USER   / MTX_PUBLISH_PASS    the FIRST path's credentials
#   MTX_PUBLISH_USER_2 / MTX_PUBLISH_PASS_2  the second path's; _3 the third's
#
# MTX_INGEST_PATHS unset means `phone/live` with the unsuffixed pair — the config this
# script has always produced, byte for byte — so a VM already relaying a camera into
# `phone/live` renders exactly what it renders today until its .env says otherwise.
#
# A SECOND CAMERA MUST NOT SHARE THE FIRST ONE'S PATH. Two publishers on one path is a
# wrong count with nothing reporting it: MediaMTX accepts the second stream, the camera
# worker reads whichever frames arrive, and both cameras still look healthy. So the list
# is refused if it repeats a path, every path is given its own credential, and the
# path-to-credential pairing is printed at the end where the operator can see it — the
# list is positional, and a reordered list moves credentials with it.
#
# BEHAVIOURAL TWIN of ops/make-ingest-config.sh. Same variables, same defaults, same
# refusals, same rendered bytes. PowerShell cannot run in CI here, so the twin property
# is asserted by backend/tests/test_ingest_paths.py comparing the two files rule by
# rule — if you change a rule in one, change it in the other in the same commit.

param(
    # Anonymous publishing. For a client that cannot send ?user=&pass= at all —
    # MediaMTX has no RTMP challenge-response handshake, so this is not always the
    # client's fault. Prints what you must do instead of a password.
    [switch]$Open
)

$ErrorActionPreference = "Stop"
$root     = Split-Path -Parent $PSScriptRoot
$template = Join-Path $root "ops\mediamtx.template.yml"
$output   = Join-Path $root "ops\mediamtx.yml"
$envFile  = Join-Path $root ".env"

# The path the pilot VM publishes to today, and therefore the default: an .env written
# before MTX_INGEST_PATHS existed must keep rendering what it rendered before.
$DefaultPath = "phone/live"
# The password .env.example used to carry. Kept by name because refusing it is what
# stops a documented example value reaching a public port.
$ExamplePass = "change-me-long-and-random"

function Fail($message, $fix) {
    Write-Host ""
    Write-Host "FAILED: $message" -ForegroundColor Red
    Write-Host "  Fix:  $fix"
    exit 1
}
function Warn($message, $detail) {
    Write-Host ""
    Write-Host "WARNING: $message" -ForegroundColor Yellow
    Write-Host "  $detail" -ForegroundColor Yellow
}

if (-not (Test-Path $envFile)) {
    Fail ".env does not exist." "cp .env.example .env, then set MTX_PUBLISH_USER and MTX_PUBLISH_PASS"
}

# Read the keys out of .env. Deliberately not `Invoke-Expression` on the file: .env is
# config, not a script, and executing it would run whatever is in it. The pattern is
# anchored, so a commented-out `#MTX_PUBLISH_USER_2=` in a freshly copied .env.example
# is not read as a setting.
$settings = @{}
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
        $settings[$Matches[1]] = $Matches[2].Trim().Trim('"').Trim("'")
    }
}

# ── The path list ─────────────────────────────────────────────────────────────────
$pathsCsv = $settings["MTX_INGEST_PATHS"]
if ([string]::IsNullOrWhiteSpace($pathsCsv)) { $pathsCsv = $DefaultPath }

$paths = @()
foreach ($raw in ($pathsCsv -split ',')) {
    $entry = $raw.Trim()
    if ($entry -eq "") { continue }
    # Two segments, and only characters that survive an rtmp:// URL and a YAML key.
    # MediaMTX builds the path as `"/" + app + "/" + stream`, so a one-segment name is
    # refused by the server as unconfigured AND by Larix as "Can't find rtmp app and
    # stream" — see the comment in ops/mediamtx.template.yml, which cost a full round of
    # debugging to write.
    if ($entry -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$') {
        Fail "MTX_INGEST_PATHS entry '$entry' is not an app/stream pair." `
             "Two segments of letters, digits, - _ and . — e.g. cam2/live. One segment is refused by the server as unconfigured and by Larix outright."
    }
    if ($paths -ccontains $entry) {
        Fail "MTX_INGEST_PATHS lists '$entry' twice." `
             "Give every camera its own path. Two publishers on one path is a wrong count that nothing reports: MediaMTX takes the second stream and the worker reads whichever frames arrive."
    }
    $paths += $entry
}
if ($paths.Count -eq 0) {
    Fail "MTX_INGEST_PATHS is set but declares no path." `
         "Remove it to get the default '$DefaultPath', or list one path per camera: MTX_INGEST_PATHS=phone/live,cam2/live"
}

# A credential for a path nobody declared is a camera the operator believes is
# configured and is not: the rendered file would simply never mention it.
foreach ($key in ($settings.Keys | Sort-Object)) {
    if ($key -cmatch '^MTX_PUBLISH_(USER|PASS)_([0-9]+)$') {
        $idx = [int]$Matches[2]
        if ($idx -eq 1) {
            Fail "$key is set, and index 1 does not take a suffix." `
                 "The first path uses MTX_PUBLISH_USER / MTX_PUBLISH_PASS — docker-compose.yml requires those two by name. Rename it, or move that camera later in MTX_INGEST_PATHS."
        }
        if ($idx -gt $paths.Count) {
            Fail "$key is set but MTX_INGEST_PATHS declares only $($paths.Count) path(s), so it would be ignored." `
                 "Add that camera's path to MTX_INGEST_PATHS as entry $idx, or delete the variable."
        }
    }
}

# ── One credential pair per path ──────────────────────────────────────────────────
function Check-Placeholder($name, $value) {
    if ($value -ceq $ExamplePass) {
        Fail "$name is still the example value." `
             "Pick a real one. This is the only thing stopping strangers publishing into your counter."
    }
    # The same strings ops/deploy.sh refuses, so a placeholder cannot pass here and fail
    # preflight later — after the port is already open. Case-sensitive, like the .sh.
    if ($value -cmatch 'REPLACE_ME|REPLACE|change-me|changeme|CHANGEME') {
        Fail "$name still holds a placeholder from .env.example." `
             "Pick a real value. ops/deploy.sh refuses these strings too, so this would only fail later."
    }
}
function Check-Chars($name, $value) {
    # ':' splits the credential in an rtmp:// URL, '#' starts a YAML comment, and
    # '&' '=' '?' break the ?user=&pass= query string the credential must travel in,
    # because MediaMTX has no other way to receive it over RTMP.
    if ($value -match '[:#&=?]') {
        Fail "$name contains one of : # & = ?" `
             "Use letters, digits and -_ only. These break either the RTMP query string or the YAML."
    }
    # A space survives the YAML and then breaks the same query string, and nothing
    # reports it: the phone says authentication failed with the right password typed in.
    if ($value -match '\s') {
        Fail "$name contains a space." `
             "Use letters, digits and -_ only. A space breaks the ?user=&pass= query string the credential travels in."
    }
}

$users     = @()
$passes    = @()
$summaries = @()
$seenUsers = @()
for ($i = 0; $i -lt $paths.Count; $i++) {
    $path  = $paths[$i]
    $index = $i + 1
    if ($index -eq 1) {
        $userVar = "MTX_PUBLISH_USER"; $passVar = "MTX_PUBLISH_PASS"
    } else {
        $userVar = "MTX_PUBLISH_USER_$index"; $passVar = "MTX_PUBLISH_PASS_$index"
    }
    $user = $settings[$userVar]
    $pass = $settings[$passVar]

    # The FIRST pair is checked in BOTH modes. docker-compose.yml requires those two
    # variables before it mounts anything, so leaving them unset in -Open mode would
    # move the failure from here — where it can be explained — to `docker compose up`,
    # whose message would then tell you to run this script, which you just did. Compose
    # knows nothing about the later pairs, and -Open ignores every credential, so those
    # are required only when a password is what will be rendered.
    if (($index -eq 1) -or (-not $Open)) {
        if ([string]::IsNullOrWhiteSpace($user) -or [string]::IsNullOrWhiteSpace($pass)) {
            if ($index -eq 1) {
                Fail "MTX_PUBLISH_USER / MTX_PUBLISH_PASS are not set in .env." `
                     "Set both. They have no defaults because this port is public. In -Open mode the values are ignored, but compose still checks they exist."
            }
            Fail "$userVar / $passVar are not set in .env — the credentials for '$path'." `
                 "Set both, or take '$path' out of MTX_INGEST_PATHS. Every declared path needs its own pair: one credential shared by two cameras means a stolen one publishes to both."
        }
    }

    if ($Open) {
        # Anonymous publishing. For a client that cannot send ?user=&pass= at all —
        # MediaMTX implements no challenge-response handshake for RTMP, only query
        # parameters, so this is not always the client's fault.
        $users     += "any"
        $passes    += ""
        $summaries += ("  {0,-24} publish user 'any' — ANONYMOUS" -f $path)
        continue
    }

    Check-Placeholder $userVar $user
    Check-Placeholder $passVar $pass
    Check-Chars $userVar $user
    Check-Chars $passVar $pass
    if ($pass.Length -lt 12) {
        Fail "$passVar is shorter than 12 characters." `
             "Use something long. This port is reachable from the internet."
    }
    if ($seenUsers -ccontains $user) {
        Fail "$userVar repeats a publish user another path already uses." `
             "Give every camera its own user. A shared credential publishes to both paths, so a stolen one is not contained to the camera it was taken from."
    }
    $seenUsers += $user

    $users     += $user
    $passes    += $pass
    $summaries += ("  {0,-24} publish user '{1}'   ({2} / {3})" -f $path, $user, $userVar, $passVar)
}

if (-not ($paths -ccontains $DefaultPath)) {
    Warn "MTX_INGEST_PATHS does not include '$DefaultPath'." `
         ("A camera row reading rtsp://mediamtx:8554/" + $DefaultPath + " goes OFFLINE as soon as mediamtx reloads, and a publisher still pushing to it is refused as unconfigured. Put it back if that is not what you meant.")
}

# ── Render ────────────────────────────────────────────────────────────────────────
# `#@` lines are template directives and never reach the output; the block between
# `#@repeat` and `#@end` is emitted once per declared path. A one-path render is
# therefore byte-for-byte the file this script produced before the list existed.
function Emit-Line($line, $user, $pass, $path) {
    $out = $line.Replace("__PUBLISH_USER__", $user).
                 Replace("__PUBLISH_PASS__", $pass).
                 Replace("__PUBLISH_PATH__", $path)
    # An empty password (-Open) renders as `pass:`, not `pass: `. The two parse the
    # same, but the rendered file is what an operator reads while debugging, and the two
    # modes should differ only where they must.
    if ($out.EndsWith(": ")) { $out = $out.Substring(0, $out.Length - 1) }
    return $out
}

$rendered = @()
$block    = @()
$inBlock  = $false
foreach ($line in (Get-Content $template)) {
    if ($line -match '^\s*#@') {
        if ($line -match '#@repeat$') { $inBlock = $true; $block = @(); continue }
        if ($line -match '#@end$') {
            $inBlock = $false
            for ($k = 0; $k -lt $paths.Count; $k++) {
                foreach ($b in $block) {
                    $rendered += (Emit-Line $b $users[$k] $passes[$k] $paths[$k])
                }
            }
        }
        continue
    }
    if ($inBlock) { $block += $line } else { $rendered += $line }
}

# Every check below refuses to write the file. A half-rendered config on a public port
# is worse than none: mediamtx would start, and the operator would be debugging the
# phone.
if ($inBlock) {
    Fail "the template has a #@repeat that #@end never closes." `
         "ops/mediamtx.template.yml changed; everything after that #@repeat rendered nothing at all."
}
$text = ($rendered -join "`n") + "`n"
if ($text -cmatch '__PUBLISH_') {
    Fail "the template's publisher block did not match the expected shape." `
         "ops/mediamtx.template.yml changed; update ops/make-ingest-config.ps1 to match."
}
# The output is asserted, not assumed: every declared path must come out with a publish
# permission, a read permission and its own entry under `paths:`. A template edit that
# left the publisher entry outside its #@repeat would otherwise render one credential for
# two cameras, and the second camera's symptom is `authentication failed` — with a
# correct password.
foreach ($path in $paths) {
    $permLine = "        path: " + $path
    $keyLine  = "  " + $path + ":"
    $perms = @($rendered | Where-Object { $_ -ceq $permLine }).Count
    $keys  = @($rendered | Where-Object { $_ -ceq $keyLine }).Count
    if (($perms -ne 2) -or ($keys -ne 1)) {
        Fail "the rendered config gives '$path' $perms permission line(s) and $keys path key(s), not 2 and 1." `
             "ops/mediamtx.template.yml changed shape; check its #@repeat blocks."
    }
}

$text | Set-Content -Path $output -NoNewline -Encoding utf8

if ($Open) {
    Write-Host ""
    Write-Host "Wrote ops\mediamtx.yml with ANONYMOUS PUBLISHING." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "  Port 1935 now accepts video from anyone who can reach it." -ForegroundColor Yellow
    Write-Host "  The password is no longer the control, so the network has to be:" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "    1. Find your phone's public IP  ->  open ifconfig.me on the phone"
    Write-Host "    2. Azure: edit the AllowRTMP1935 rule, set Source = IP Addresses,"
    Write-Host "       Source IP = that address"
    Write-Host "    3. On mobile data that address changes. Re-check it when publishing"
    Write-Host "       stops working, or use WiFi with a fixed address."
    Write-Host ""
    Write-Host "  Go back to a password with:  .\ops\make-ingest-config.ps1" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "  Anonymous on EVERY path below, not only the first:" -ForegroundColor Yellow
} else {
    Write-Host ""
    Write-Host "Wrote ops\mediamtx.yml for $($paths.Count) ingest path(s):" -ForegroundColor Green
}
# Printed because MTX_INGEST_PATHS is positional: the second path takes the _2 pair, so
# reordering the list moves the credentials with it. This is where that becomes visible.
foreach ($line in $summaries) { Write-Host $line }

Write-Host ""
Write-Host "Now:  docker compose --profile ingest up -d --force-recreate mediamtx"
Write-Host "      That recreates the container: any publisher streaming RIGHT NOW is dropped"
Write-Host "      and has to reconnect. Nothing else in the stack restarts."
