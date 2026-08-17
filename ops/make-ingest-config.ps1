# Render ops/mediamtx.yml from the template, substituting the publish credentials
# from .env. Run once, and again whenever you change the password.
#
#   .\ops\make-ingest-config.ps1
#
# The rendered file is gitignored: the secret belongs in .env and nowhere else.
# See ops/phone-over-internet.md.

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

if ([string]::IsNullOrWhiteSpace($user) -or [string]::IsNullOrWhiteSpace($pass)) {
    Fail "MTX_PUBLISH_USER / MTX_PUBLISH_PASS are not set in .env." `
         "Set both. They have no defaults because this port is public."
}
if ($pass -eq "change-me-long-and-random") {
    Fail "MTX_PUBLISH_PASS is still the example value." `
         "Pick a real one. This is the only thing stopping strangers publishing into your counter."
}
if ($pass.Length -lt 12) {
    Fail "MTX_PUBLISH_PASS is shorter than 12 characters." `
         "Use something long. This port is reachable from the internet."
}
# A ':' would split the credential in an rtmp:// URL, and '#' starts a YAML comment.
if ($pass -match '[:#]' -or $user -match '[:#]') {
    Fail "the user or password contains ':' or '#'." `
         "Use letters, digits and -_ only: ':' breaks the RTMP URL and '#' starts a YAML comment."
}

(Get-Content $template -Raw).
    Replace("__PUBLISH_USER__", $user).
    Replace("__PUBLISH_PASS__", $pass) |
    Set-Content -Path $output -NoNewline -Encoding utf8

Write-Host "Wrote ops\mediamtx.yml for publish user '$user'." -ForegroundColor Green
Write-Host "Now:  docker compose --profile ingest up -d"
