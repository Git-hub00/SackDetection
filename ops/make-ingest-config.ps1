# Render ops/mediamtx.yml from the template, substituting the publish credentials
# from .env. Run once, and again whenever you change the password.
#
#   .\ops\make-ingest-config.ps1
#
# The rendered file is gitignored: the secret belongs in .env and nowhere else.
# See ops/phone-over-internet.md.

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

function Fail($message, $fix) {
    Write-Host ""
    Write-Host "FAILED: $message" -ForegroundColor Red
    Write-Host "  Fix:  $fix"
    exit 1
}

if (-not (Test-Path $envFile)) {
    Fail ".env does not exist." "cp .env.example .env, then set MTX_PUBLISH_USER and MTX_PUBLISH_PASS"
}

# Read the two keys out of .env. Deliberately not `Invoke-Expression` on the file:
# .env is config, not a script, and executing it would run whatever is in it.
$settings = @{}
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
        $settings[$Matches[1]] = $Matches[2].Trim().Trim('"').Trim("'")
    }
}

$user = $settings["MTX_PUBLISH_USER"]
$pass = $settings["MTX_PUBLISH_PASS"]

# Checked in BOTH modes. docker-compose.yml requires these two variables before it
# mounts anything, so leaving them unset in -Open mode would move the failure from
# here — where it can be explained — to `docker compose up`, whose message would then
# tell you to run this script, which you just did.
if ([string]::IsNullOrWhiteSpace($user) -or [string]::IsNullOrWhiteSpace($pass)) {
    Fail "MTX_PUBLISH_USER / MTX_PUBLISH_PASS are not set in .env." `
         "Set both. They have no defaults because this port is public. In -Open mode the values are ignored, but compose still checks they exist."
}
if (-not $Open) {
    if ($pass -eq "change-me-long-and-random") {
        Fail "MTX_PUBLISH_PASS is still the example value." `
             "Pick a real one. This is the only thing stopping strangers publishing into your counter."
    }
    if ($pass.Length -lt 12) {
        Fail "MTX_PUBLISH_PASS is shorter than 12 characters." `
             "Use something long. This port is reachable from the internet."
    }
    # A ':' would split the credential in an rtmp:// URL, '#' starts a YAML comment,
    # and '&' or '=' would break the ?user=&pass= query string it has to travel in.
    if ($pass -match '[:#&=?]' -or $user -match '[:#&=?]') {
        Fail "the user or password contains one of : # & = ?" `
             "Use letters, digits and -_ only. These characters break either the RTMP query string or the YAML."
    }
}

if ($Open) {
    (Get-Content $template -Raw).
        Replace("  - user: __PUBLISH_USER__`r`n    pass: __PUBLISH_PASS__", "  - user: any`r`n    pass:").
        Replace("  - user: __PUBLISH_USER__`n    pass: __PUBLISH_PASS__", "  - user: any`n    pass:") |
        Set-Content -Path $output -NoNewline -Encoding utf8

    if ((Get-Content $output -Raw) -match "__PUBLISH_") {
        Fail "the template's publisher block did not match the expected shape." `
             "ops/mediamtx.template.yml changed; update ops/make-ingest-config.ps1 to match."
    }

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
} else {
    (Get-Content $template -Raw).
        Replace("__PUBLISH_USER__", $user).
        Replace("__PUBLISH_PASS__", $pass) |
        Set-Content -Path $output -NoNewline -Encoding utf8

    Write-Host "Wrote ops\mediamtx.yml for publish user '$user'." -ForegroundColor Green
}
Write-Host "Now:  docker compose --profile ingest up -d --force-recreate mediamtx"
