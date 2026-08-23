#!/usr/bin/env bash
# SAC-93. The checks that must pass before the `ingest` profile starts, i.e. before
# port 1935 is published to the internet.
#
#   ./ops/preflight-ingest.sh          exit 0 = safe to start the ingest profile
#
# Run automatically by ops/deploy.sh whenever a run deploys the ingest profile, and by
# hand before a raw `docker compose --profile ingest up` — ops/phone-over-internet.md §2.
#
# WHY THIS FILE EXISTS
#
# `docker compose config` cannot test for a file, and `${VAR:?}` fires only on unset or
# empty. Between them they left the one thing that actually matters unchecked: whether
# ops/mediamtx.yml — the file that carries the publish password — exists at all.
# docker-compose.yml used to claim its `:?` guard covered that. It did not, and the
# result was a documented path (`cp .env.example .env`, then `docker compose --profile
# ingest up`) on which every check in the repository exited 0 while MediaMTX ran on its
# built-in defaults: `user: any`, action `publish`, empty IP list. Anonymous video into
# the counter from anywhere on the internet.
#
# So the precondition this script enforces is the file, not the variable. The variable
# checks are still here, because a placeholder password and a missing config are
# INDEPENDENT failures and either one alone loses the port.
#
# EXIT CODES, so callers and tests can tell the cases apart rather than grep the text:
#   0  every check passed
#   3  a precondition failed — nothing was changed, the message says what to run
#   4  called wrongly (bad argument, or the repository layout is not what it expects)
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
config="$root/ops/mediamtx.yml"
template="$root/ops/mediamtx.template.yml"
env_file="$root/.env"

# The generator's own name, once, because every message here ends by pointing at it and
# an operator on Windows runs the other one.
GEN_SH="./ops/make-ingest-config.sh"
GEN_PS1=".\\ops\\make-ingest-config.ps1"

C_RED=''; C_GRN=''; C_OFF=''
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RED=$'\033[31m'; C_GRN=$'\033[32m'; C_OFF=$'\033[0m'
fi

ok()   { printf '  %sOK%s      %s\n' "$C_GRN" "$C_OFF" "$*"; }
die()  { printf '\n%sREFUSED%s %s\n\n  Fix:  %s\n\n' "$C_RED" "$C_OFF" "$1" "$2" >&2
         printf 'Port 1935 was NOT started. Nothing on this host was changed.\n' >&2
         exit 3; }
usage() { printf 'Usage: ./ops/preflight-ingest.sh\n' >&2; }

case "${1:-}" in
    '') ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'unknown argument %s\n' "$1" >&2; usage; exit 4 ;;
esac
[ "$#" -le 1 ] || { usage; exit 4; }

# Not a precondition an operator can fix by editing .env — this is "you are not running
# this from the tree it belongs to", so it is exit 4 and not 3.
[ -f "$template" ] || {
    printf 'ops/mediamtx.template.yml is missing; this is not a SackDetection checkout\n' >&2
    exit 4
}

printf 'Ingest preflight (port 1935 is public — ops/phone-over-internet.md)\n'

###############################################################################
# 1. The rendered config exists AND IS A REGULAR FILE
###############################################################################
# Ordered most-specific first. A generic "not found" message is worse than useless to
# the operator who already hit the old defect, because a directory IS there and `ls`
# shows it — they would reasonably conclude the check is broken and work around it.
if [ -d "$config" ]; then
    die "ops/mediamtx.yml is a DIRECTORY, not the rendered config.

  Docker created it. An older docker-compose.yml bind-mounted ops/mediamtx.yml as a
  single file; Docker fabricates a missing bind-mount source as an empty directory, so
  the first \`docker compose --profile ingest up\` on a tree where the generator had
  never run left this behind. The generator cannot overwrite it either — it fails with a
  bare \`Is a directory\`.

  It is empty and nothing reads it. Remove it and render the real file." \
        "rmdir '$config' && $GEN_SH        (Windows: rmdir the folder, then $GEN_PS1)"
fi
if [ -e "$config" ] && [ ! -f "$config" ]; then
    # Symlink to nothing, socket, fifo, device. Not reachable by any documented step,
    # but the check is "is a regular file", so say what was actually found rather than
    # letting an odd type fall through to the not-found branch and confuse the reader.
    found="$(stat -c '%F' "$config" 2>/dev/null || stat -f '%HT' "$config" 2>/dev/null || echo 'not a regular file')"
    die "ops/mediamtx.yml is a ${found}, not a regular file. MediaMTX will refuse it." \
        "rm '$config' && $GEN_SH"
fi
if [ ! -e "$config" ]; then
    die "ops/mediamtx.yml does not exist, so MediaMTX has no publish credentials.

  It is gitignored — it holds the password — so a fresh checkout never has it. It is
  rendered from ops/mediamtx.template.yml, and starting the ingest profile without it
  publishes port 1935 with MediaMTX's built-in defaults, which allow ANY anonymous
  client to publish. This stack has no login of its own (BRD C6, R-06): that password
  is the only control on the port." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi
if [ ! -s "$config" ]; then
    # A truncated render — an interrupted generator, a full disk, a `touch`. MediaMTX
    # accepts an empty YAML and logs `configuration loaded`, then runs on every default
    # it has. Measured: it opens 1935 with no auth configured at all.
    die "ops/mediamtx.yml is empty. MediaMTX accepts an empty config and runs on its
  built-in defaults, which allow anonymous publishing — and it still logs
  'configuration loaded', so the log looks correct." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi
ok "ops/mediamtx.yml is a regular non-empty file"

###############################################################################
# 2. The rendered config is not a half-finished render
###############################################################################
# The generator deletes its output on every failure precisely so this cannot happen, so
# reaching here means the file was produced some other way — edited by hand, restored
# from a backup, copied from the template. The template's placeholder tokens are the
# tell, and a placeholder password is not a password.
if grep -q '__PUBLISH_' "$config"; then
    die "ops/mediamtx.yml still contains the template's __PUBLISH_* placeholders, so
  the password in it is the literal text '__PUBLISH_PASS__'." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi
ok "no template placeholders left in the rendered config"

###############################################################################
# 3. .env's ingest credentials are real values
###############################################################################
# Independent of everything above: the file can exist and be perfectly well-formed
# while carrying a password copied straight out of .env.example. `${VAR:?}` in
# docker-compose.yml cannot see this — a placeholder is a non-empty string — and
# ops/deploy.sh's scan only runs on a deploy, not on a raw `docker compose up`.
#
# .env is PARSED, not sourced: it is config, and sourcing would execute whatever is in
# it. Anchored at the start of the line so a commented-out `#MTX_PUBLISH_USER_2=` in a
# freshly copied .env.example is not read as a setting.
if [ -f "$env_file" ]; then
    offenders=''
    while IFS= read -r line; do
        [ -n "$line" ] && offenders="${offenders}${line}
"
    done < <(
        grep -nE '^[[:space:]]*MTX_[A-Z0-9_]*(USER|PASS)[A-Z0-9_]*=.*(REPLACE_ME|REPLACE|change-me|changeme|CHANGEME)' \
            "$env_file" 2>/dev/null |
            sed -E 's/^([0-9]+):[[:space:]]*([A-Z0-9_]+)=.*/    line \1: \2/' || true
    )
    # Reduced to `line N: KEY` and never the value. A preflight that echoed the
    # offending line verbatim would print a half-edited credential into a terminal, a CI
    # log, and whatever scrollback the operator later pastes into a ticket.
    if [ -n "$offenders" ]; then
        die "the ingest credentials in .env are still placeholders from .env.example:

${offenders}
  A placeholder is a non-empty string, so compose interpolates it happily and the
  \`:?\` guard in docker-compose.yml does not fire. It would become the publish
  password on a public port." \
            "set real values in .env, then re-run $GEN_SH"
    fi
    ok ".env holds no placeholder ingest credentials"
else
    # Not fatal here. docker-compose.yml's `:?` guards stop `up` with a clear message
    # when the variables are absent altogether, and the generator refuses a missing
    # .env in its own words. Duplicating that as a hard stop would put a third message
    # on the same failure.
    printf '  --      no .env at %s; compose will refuse the variables itself\n' "$env_file"
fi

printf '\n%sIngest preflight passed.%s Port 1935 will start with the credentials in ops/mediamtx.yml.\n' \
    "$C_GRN" "$C_OFF"
