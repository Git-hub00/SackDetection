#!/usr/bin/env bash
# Render ops/mediamtx.yml from the template — macOS/Linux twin of
# ops/make-ingest-config.ps1. See ops/phone-over-internet.md.
#
#   ./ops/make-ingest-config.sh          password from .env  (normal)
#   ./ops/make-ingest-config.sh --open   anonymous publishing (see below)
set -euo pipefail

OPEN=0
[ "${1:-}" = "--open" ] && OPEN=1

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

# Checked in BOTH modes. docker-compose.yml requires these two variables before it
# mounts anything, so leaving them unset in --open mode would move the failure from
# here — where it can be explained — to `docker compose up`, whose message would then
# tell you to run this script, which you just did.
[ -n "$user" ] && [ -n "$pass" ] || fail \
    "MTX_PUBLISH_USER / MTX_PUBLISH_PASS are not set in .env." \
    "Set both. They have no defaults because this port is public. In --open mode the values are ignored, but compose still checks they exist."

if [ "$OPEN" -eq 0 ]; then
    [ "$pass" != "change-me-long-and-random" ] || fail \
        "MTX_PUBLISH_PASS is still the example value." \
        "Pick a real one. This is the only thing stopping strangers publishing into your counter."
    [ "${#pass}" -ge 12 ] || fail \
        "MTX_PUBLISH_PASS is shorter than 12 characters." \
        "Use something long. This port is reachable from the internet."
    # ':' splits the credential in an rtmp:// URL, '#' starts a YAML comment, and
    # '&' '=' '?' break the ?user=&pass= query string the credential must travel in,
    # because MediaMTX has no other way to receive it over RTMP.
    case "$user$pass" in
        *[:#\&=?]*) fail "the user or password contains one of : # & = ?" \
            "Use letters, digits and -_ only. These break either the RTMP query string or the YAML." ;;
    esac
fi

if [ "$OPEN" -eq 1 ]; then
    # Anonymous publishing. For a client that cannot send ?user=&pass= at all —
    # MediaMTX implements no challenge-response handshake for RTMP, only query
    # parameters, so this is not always the client's fault.
    sed -e 's|  - user: __PUBLISH_USER__|  - user: any|' \
        -e 's|    pass: __PUBLISH_PASS__|    pass:|' "$template" > "$output"
    if grep -q '__PUBLISH_' "$output"; then
        rm -f "$output"
        fail "the template's publisher block did not match the expected shape." \
             "ops/mediamtx.template.yml changed; update this script to match."
    fi
    cat <<'EOF'

Wrote ops/mediamtx.yml with ANONYMOUS PUBLISHING.

  Port 1935 now accepts video from anyone who can reach it. The password is no
  longer the control, so the network has to be:

    1. Find the publisher's public IP — open ifconfig.me on the phone
    2. Restrict the ingest rule in your cloud firewall to that address only
    3. On mobile data that address changes; re-check it when publishing stops

  Go back to a password with:  ./ops/make-ingest-config.sh
EOF
else
    sed -e "s|__PUBLISH_USER__|$user|g" -e "s|__PUBLISH_PASS__|$pass|g" "$template" > "$output"
    echo "Wrote ops/mediamtx.yml for publish user '$user'."
fi

echo "Now:  docker compose --profile ingest up -d --force-recreate mediamtx"
