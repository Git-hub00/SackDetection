#!/usr/bin/env bash
# Render ops/mediamtx.yml from the template — macOS/Linux twin of
# ops/make-ingest-config.ps1. See ops/phone-over-internet.md.
#
#   ./ops/make-ingest-config.sh          password from .env  (normal)
#   ./ops/make-ingest-config.sh --open   anonymous publishing (see below)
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
set -euo pipefail

# The path the pilot VM publishes to today, and therefore the default: an .env written
# before MTX_INGEST_PATHS existed must keep rendering what it rendered before.
DEFAULT_PATH="phone/live"
# The password .env.example used to carry. Kept by name because refusing it is what
# stops a documented example value reaching a public port.
EXAMPLE_PASS="change-me-long-and-random"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
template="$root/ops/mediamtx.template.yml"
output="$root/ops/mediamtx.yml"
env_file="$root/.env"

fail() { printf '\nFAILED: %s\n  Fix:  %s\n' "$1" "$2" >&2; exit 1; }
warn() { printf '\nWARNING: %s\n  %s\n' "$1" "$2" >&2; }

OPEN=0
case "${1:-}" in
    '') ;;
    --open) OPEN=1 ;;
    # A mistyped flag used to render the PASSWORD config while the operator believed
    # they had asked for the anonymous one, and the only symptom was on the phone.
    *) fail "unknown argument '$1'." "The only option is --open (anonymous publishing)." ;;
esac
[ "$#" -le 1 ] || fail "too many arguments." "Usage: ./ops/make-ingest-config.sh [--open]"

[ -f "$env_file" ] || fail ".env does not exist." \
    "cp .env.example .env, then set MTX_PUBLISH_USER and MTX_PUBLISH_PASS"

# Parsed, not sourced: .env is config, and sourcing would execute whatever is in it.
# Anchored at the start of the line, so a commented-out `#MTX_PUBLISH_USER_2=` in a
# freshly copied .env.example is not read as a setting.
read_key() {
    sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$env_file" \
        | tail -1 | tr -d '"'"'"'' | xargs || true
}
trim() { printf '%s' "$1" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//'; }

# ── The path list ─────────────────────────────────────────────────────────────────
paths_csv="$(read_key MTX_INGEST_PATHS)"
[ -n "$paths_csv" ] || paths_csv="$DEFAULT_PATH"

paths=()
seen_paths=""
IFS=',' read -r -a raw_paths <<< "$paths_csv"
for raw in ${raw_paths[@]+"${raw_paths[@]}"}; do
    entry="$(trim "$raw")"
    [ -n "$entry" ] || continue
    # Two segments, and only characters that survive an rtmp:// URL and a YAML key.
    # MediaMTX builds the path as `"/" + app + "/" + stream`, so a one-segment name is
    # refused by the server as unconfigured AND by Larix as "Can't find rtmp app and
    # stream" — see the comment in ops/mediamtx.template.yml, which cost a full round of
    # debugging to write.
    printf '%s' "$entry" \
        | grep -qE '^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$' || fail \
        "MTX_INGEST_PATHS entry '$entry' is not an app/stream pair." \
        "Two segments of letters, digits, - _ and . — e.g. cam2/live. One segment is refused by the server as unconfigured and by Larix outright."
    case " $seen_paths " in
        *" $entry "*) fail "MTX_INGEST_PATHS lists '$entry' twice." \
            "Give every camera its own path. Two publishers on one path is a wrong count that nothing reports: MediaMTX takes the second stream and the worker reads whichever frames arrive." ;;
    esac
    seen_paths="$seen_paths $entry"
    paths+=("$entry")
done
[ "${#paths[@]}" -gt 0 ] || fail "MTX_INGEST_PATHS is set but declares no path." \
    "Remove it to get the default '$DEFAULT_PATH', or list one path per camera: MTX_INGEST_PATHS=phone/live,cam2/live"

# A credential for a path nobody declared is a camera the operator believes is
# configured and is not: the rendered file would simply never mention it.
# `sed` and not `tr -d`, which would delete the newlines too and hand the loop below one
# long concatenation of every key name.
extra_keys="$(grep -oE '^[[:space:]]*MTX_PUBLISH_(USER|PASS)_[0-9]+' "$env_file" \
    | sed 's/^[[:space:]]*//' | sort -u || true)"
for key in $extra_keys; do
    idx="${key##*_}"
    if [ "$idx" = "1" ]; then
        fail "$key is set, and index 1 does not take a suffix." \
            "The first path uses MTX_PUBLISH_USER / MTX_PUBLISH_PASS — docker-compose.yml requires those two by name. Rename it, or move that camera later in MTX_INGEST_PATHS."
    fi
    if [ "$idx" -gt "${#paths[@]}" ]; then
        fail "$key is set but MTX_INGEST_PATHS declares only ${#paths[@]} path(s), so it would be ignored." \
            "Add that camera's path to MTX_INGEST_PATHS as entry ${idx}, or delete the variable."
    fi
done

# ── One credential pair per path ──────────────────────────────────────────────────
check_placeholder() {   # $1 variable name, $2 value
    case "$2" in
        "$EXAMPLE_PASS") fail "$1 is still the example value." \
            "Pick a real one. This is the only thing stopping strangers publishing into your counter." ;;
        # The same strings ops/deploy.sh refuses, so a placeholder cannot pass here and
        # fail preflight later — after the port is already open.
        *REPLACE_ME*|*REPLACE*|*change-me*|*changeme*|*CHANGEME*)
            fail "$1 still holds a placeholder from .env.example." \
                "Pick a real value. ops/deploy.sh refuses these strings too, so this would only fail later." ;;
    esac
}
check_chars() {         # $1 variable name, $2 value
    # ':' splits the credential in an rtmp:// URL, '#' starts a YAML comment, and
    # '&' '=' '?' break the ?user=&pass= query string the credential must travel in,
    # because MediaMTX has no other way to receive it over RTMP.
    case "$2" in
        *[:#\&=?]*) fail "$1 contains one of : # & = ?" \
            "Use letters, digits and -_ only. These break either the RTMP query string or the YAML." ;;
    esac
    # A space survives the YAML and then breaks the same query string, and nothing
    # reports it: the phone says authentication failed with the right password typed in.
    case "$2" in
        *[[:space:]]*) fail "$1 contains a space." \
            "Use letters, digits and -_ only. A space breaks the ?user=&pass= query string the credential travels in." ;;
    esac
}

users=()
passes=()
summaries=()
seen_users=""
index=0
for path in "${paths[@]}"; do
    index=$((index + 1))
    if [ "$index" -eq 1 ]; then
        user_var="MTX_PUBLISH_USER"; pass_var="MTX_PUBLISH_PASS"
    else
        user_var="MTX_PUBLISH_USER_$index"; pass_var="MTX_PUBLISH_PASS_$index"
    fi
    user="$(read_key "$user_var")"
    pass="$(read_key "$pass_var")"

    # The FIRST pair is checked in BOTH modes. docker-compose.yml requires those two
    # variables before it mounts anything, so leaving them unset in --open mode would
    # move the failure from here — where it can be explained — to `docker compose up`,
    # whose message would then tell you to run this script, which you just did. Compose
    # knows nothing about the later pairs, and --open ignores every credential, so those
    # are required only when a password is what will be rendered.
    if [ "$index" -eq 1 ] || [ "$OPEN" -eq 0 ]; then
        if [ -z "$user" ] || [ -z "$pass" ]; then
            if [ "$index" -eq 1 ]; then
                fail "MTX_PUBLISH_USER / MTX_PUBLISH_PASS are not set in .env." \
                    "Set both. They have no defaults because this port is public. In --open mode the values are ignored, but compose still checks they exist."
            fi
            fail "$user_var / $pass_var are not set in .env — the credentials for '$path'." \
                "Set both, or take '$path' out of MTX_INGEST_PATHS. Every declared path needs its own pair: one credential shared by two cameras means a stolen one publishes to both."
        fi
    fi

    if [ "$OPEN" -eq 1 ]; then
        # Anonymous publishing. For a client that cannot send ?user=&pass= at all —
        # MediaMTX implements no challenge-response handshake for RTMP, only query
        # parameters, so this is not always the client's fault.
        users+=("any")
        passes+=("")
        summaries+=("$(printf "  %-24s publish user 'any' — ANONYMOUS" "$path")")
        continue
    fi

    check_placeholder "$user_var" "$user"
    check_placeholder "$pass_var" "$pass"
    check_chars "$user_var" "$user"
    check_chars "$pass_var" "$pass"
    [ "${#pass}" -ge 12 ] || fail "$pass_var is shorter than 12 characters." \
        "Use something long. This port is reachable from the internet."
    case " $seen_users " in
        *" $user "*) fail "$user_var repeats a publish user another path already uses." \
            "Give every camera its own user. A shared credential publishes to both paths, so a stolen one is not contained to the camera it was taken from." ;;
    esac
    seen_users="$seen_users $user"

    users+=("$user")
    passes+=("$pass")
    summaries+=("$(printf "  %-24s publish user '%s'   (%s / %s)" "$path" "$user" "$user_var" "$pass_var")")
done

case " $seen_paths " in
    *" $DEFAULT_PATH "*) ;;
    *) warn "MTX_INGEST_PATHS does not include '$DEFAULT_PATH'." \
        "A camera row reading rtsp://mediamtx:8554/$DEFAULT_PATH goes OFFLINE as soon as mediamtx reloads, and a publisher still pushing to it is refused as unconfigured. Put it back if that is not what you meant." ;;
esac

# ── Render ────────────────────────────────────────────────────────────────────────
# `#@` lines are template directives and never reach the output; the block between
# `#@repeat` and `#@end` is emitted once per declared path. A one-path render is
# therefore byte-for-byte the file this script produced before the list existed.
UNCLOSED=0
emit_line() {           # $1 template line, $2 user, $3 pass, $4 path
    local line="$1"
    # The replacements are QUOTED. Since bash 5.2 an unquoted `&` in the replacement of
    # `${var//pat/repl}` means "the text that matched", so a credential containing `&`
    # substituted itself away and left `__PUBLISH_USER__` in the value — found by
    # disabling the character check below and watching the placeholder guard fire.
    # `&` is refused anyway, and PowerShell's .Replace() never had this behaviour, so
    # this is the two scripts agreeing about a case neither should ever reach.
    line="${line//__PUBLISH_USER__/"$2"}"
    line="${line//__PUBLISH_PASS__/"$3"}"
    line="${line//__PUBLISH_PATH__/"$4"}"
    # An empty password (--open) renders as `pass:`, not `pass: `. The two parse the
    # same, but the rendered file is what an operator reads while debugging, and the two
    # modes should differ only where they must.
    case "$line" in *': ') line="${line%' '}" ;; esac
    printf '%s\n' "$line"
}
render_config() {
    local line b in_block=0 k
    local -a block=()
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" =~ ^[[:space:]]*#@ ]]; then
            case "$line" in
                *'#@repeat') in_block=1; block=() ;;
                *'#@end')
                    in_block=0
                    k=0
                    while [ "$k" -lt "${#paths[@]}" ]; do
                        for b in ${block[@]+"${block[@]}"}; do
                            emit_line "$b" "${users[$k]}" "${passes[$k]}" "${paths[$k]}"
                        done
                        k=$((k + 1))
                    done
                    ;;
            esac
            continue
        fi
        if [ "$in_block" -eq 1 ]; then
            block+=("$line")
        else
            printf '%s\n' "$line"
        fi
    done < "$template"
    [ "$in_block" -eq 0 ] || UNCLOSED=1
}

render_config > "$output"

# Every check below deletes the output first. A half-rendered config on a public port is
# worse than none: mediamtx would start, and the operator would be debugging the phone.
if [ "$UNCLOSED" -eq 1 ]; then
    rm -f "$output"
    fail "the template has a #@repeat that #@end never closes." \
         "ops/mediamtx.template.yml changed; everything after that #@repeat rendered nothing at all."
fi
if grep -q '__PUBLISH_' "$output"; then
    rm -f "$output"
    fail "the template's publisher block did not match the expected shape." \
         "ops/mediamtx.template.yml changed; update this script to match."
fi
# The output is asserted, not assumed: every declared path must come out with a publish
# permission, a read permission and its own entry under `paths:`. A template edit that
# left the publisher entry outside its #@repeat would otherwise render one credential for
# two cameras, and the second camera's symptom is `authentication failed` — with a
# correct password.
for path in "${paths[@]}"; do
    escaped="$(printf '%s' "$path" | sed -e 's/\./\\./g')"
    perms="$(grep -c "^        path: $escaped\$" "$output" || true)"
    keys="$(grep -c "^  $escaped:\$" "$output" || true)"
    if [ "$perms" -ne 2 ] || [ "$keys" -ne 1 ]; then
        rm -f "$output"
        fail "the rendered config gives '$path' $perms permission line(s) and $keys path key(s), not 2 and 1." \
             "ops/mediamtx.template.yml changed shape; check its #@repeat blocks."
    fi
done

if [ "$OPEN" -eq 1 ]; then
    cat <<'EOF'

Wrote ops/mediamtx.yml with ANONYMOUS PUBLISHING.

  Port 1935 now accepts video from anyone who can reach it. The password is no
  longer the control, so the network has to be:

    1. Find the publisher's public IP — open ifconfig.me on the phone
    2. Restrict the ingest rule in your cloud firewall to that address only
    3. On mobile data that address changes; re-check it when publishing stops

  Go back to a password with:  ./ops/make-ingest-config.sh
EOF
    printf '\n  Anonymous on EVERY path below, not only the first:\n'
else
    printf '\nWrote ops/mediamtx.yml for %s ingest path(s):\n' "${#paths[@]}"
fi
# Printed because MTX_INGEST_PATHS is positional: the second path takes the _2 pair, so
# reordering the list moves the credentials with it. This is where that becomes visible.
for line in ${summaries[@]+"${summaries[@]}"}; do
    printf '%s\n' "$line"
done

echo
echo "Now:  docker compose --profile ingest up -d --force-recreate mediamtx"
echo "      That recreates the container: any publisher streaming RIGHT NOW is dropped"
echo "      and has to reconnect. Nothing else in the stack restarts."
