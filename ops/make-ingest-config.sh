#!/usr/bin/env bash
# Render ops/mediamtx.yml from the template — macOS/Linux twin of
# ops/make-ingest-config.ps1. See ops/phone-over-internet.md.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
template="$root/ops/mediamtx.template.yml"
output="$root/ops/mediamtx.yml"
env_file="$root/.env"

fail() { printf '\nFAILED: %s\n  Fix:  %s\n' "$1" "$2" >&2; exit 1; }

[ -f "$env_file" ] || fail ".env does not exist." \
    "cp .env.example .env, then set MTX_PUBLISH_USER and MTX_PUBLISH_PASS"

# Parsed, not sourced: .env is config, and sourcing would execute whatever is in it.
read_key() {
    sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$env_file" \
        | tail -1 | tr -d '"'"'"'' | xargs || true
}
user="$(read_key MTX_PUBLISH_USER)"
pass="$(read_key MTX_PUBLISH_PASS)"

[ -n "$user" ] && [ -n "$pass" ] || fail \
    "MTX_PUBLISH_USER / MTX_PUBLISH_PASS are not set in .env." \
    "Set both. They have no defaults because this port is public."
[ "$pass" != "change-me-long-and-random" ] || fail \
    "MTX_PUBLISH_PASS is still the example value." \
    "Pick a real one. This is the only thing stopping strangers publishing into your counter."
[ "${#pass}" -ge 12 ] || fail \
    "MTX_PUBLISH_PASS is shorter than 12 characters." \
    "Use something long. This port is reachable from the internet."
case "$user$pass" in
    *:*|*'#'*) fail "the user or password contains ':' or '#'." \
        "Use letters, digits and -_ only: ':' breaks the RTMP URL and '#' starts a YAML comment." ;;
esac

sed -e "s|__PUBLISH_USER__|$user|g" -e "s|__PUBLISH_PASS__|$pass|g" "$template" > "$output"

echo "Wrote ops/mediamtx.yml for publish user '$user'."
echo "Now:  docker compose --profile ingest up -d"
