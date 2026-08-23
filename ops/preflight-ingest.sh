#!/usr/bin/env bash
# SAC-93. The checks that must pass before the `ingest` profile starts, i.e. before
# port 1935 is published to the internet.
#
#   ./ops/preflight-ingest.sh          exit 0 = safe to start the ingest profile
#   INGEST_ALLOW_ANONYMOUS=1 ...       accept a deliberate `make-ingest-config --open`.
#                                      EXACTLY `1` (or `0`/unset for off) — see below.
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
# AND THE FILE IS NOT ENOUGH EITHER — the second round of the same defect.
#
# "The file exists" was the first fix and it was still too weak, in exactly the shape it
# was meant to remove: a config that declares `phone/live` and carries NO
# `authInternalUsers` block at all passed every check here and printed "Port 1935 will
# start with the credentials in ops/mediamtx.yml". Measured against
# bluenviron/mediamtx:1.9.3: that config accepts an ANONYMOUS ffmpeg publish —
# `is publishing to path 'phone/live'` — because when the key is absent MediaMTX falls
# back to its built-in `user: any` + `publish` default. Reachable by a hand-edit, a
# restored backup, or a copy of an older template. The message was worse than the gap,
# because it stated a protection that was not there.
#
# Testing for the STRING `authInternalUsers` would not have fixed it either, and the
# rendered config shows why: every correct config contains an entry with `user: any` —
# the camera worker, which reads back over the unpublished port 8554. The question is
# not whether the file mentions authentication, it is whether an unauthenticated client
# can PUBLISH. So check 3 evaluates the publish grants per declared path:
#
#   - `authInternalUsers` key absent      -> built-in permissive defaults    REFUSE
#   - a `publish` grant to user `any`     -> anonymous publishing            REFUSE*
#   - a `publish` grant with empty pass   -> a user name is not a password   REFUSE
#   - a `publish` grant with NO user name -> measured, see below             REFUSE
#   - no `publish` grant for a path       -> that path cannot be published   REFUSE
#   - every declared path has a publish grant from a named user with a
#     non-empty password                                                    PASS
#
#   * unless the operator says it is deliberate: `ops/make-ingest-config.sh --open` is a
#     supported mode for a publisher that cannot send ?user=&pass= at all, and there its
#     control is the firewall. NOTHING IN THE FILE distinguishes a deliberate --open
#     render from a config that lost its credentials, so only the operator can, with
#     INGEST_ALLOW_ANONYMOUS=1 or --allow-anonymous. That acknowledgement is the point:
#     it turns a silent state into a stated one.
#
# THE NO-USER-NAME SHAPE (`user: ""` with a `publish` permission) gets its own verdict
# because folding it into the `user: any` message MISSTATED WHAT THE SERVER DOES, and a
# security message that cannot be calibrated against is the fault this ticket is about.
# Measured against bluenviron/mediamtx:1.9.3, verdict taken from the SERVER LOG both
# times because ffmpeg exits 0 on a publish the server refused at the auth layer:
#
#   user: ""  pass: ""       anonymous publish ACCEPTED
#                            `INF [RTMP] [conn ...] is publishing to path 'phone/live'`
#   user: ""  pass: <real>   anonymous publish REFUSED
#                            `INF [RTMP] [conn ...] closed: authentication failed`
#
# So the two halves of that shape behave OPPOSITELY, and the old single message asserted
# the first outcome for both. Both are refused — the generator writes neither, so
# reaching either means the file was produced some other way — but each is now told the
# truth about itself. The empty/empty half is real anonymous publishing and is NOT
# offered the acknowledgement: INGEST_ALLOW_ANONYMOUS is scoped to a deliberate `--open`
# render, which writes `user: any`, and widening it to cover a shape no generator emits
# would make it the blanket --force it must not become.
#
# REQUIREMENT: python3 WITH PyYAML. Check 3 parses the config with a real YAML parser,
# and a check that cannot run must not report success — so a host that has neither is
# REFUSED (exit 3) rather than waved through. That makes PyYAML a HARD PREREQUISITE for
# deploying the ingest profile, so it is stated where an operator meets it:
# ops/phone-over-internet.md §2 ("Before you start the profile") and the ingest section of
# docs/LOCAL-SETUP.md. Both are pinned by
# test_the_pyyaml_prerequisite_is_stated_where_an_operator_meets_it — this comment claimed
# it for a round while neither document mentioned PyYAML at all.
#
#   Debian/Ubuntu:  apt install python3-yaml        pip:  pip install PyYAML
#
# WHAT THIS SCRIPT CANNOT ESTABLISH, stated because the last version of it over-claimed:
#
#   1. It reads the CONFIG FILE. MediaMTX also takes configuration from the environment,
#      and the environment WINS over the file. ONE VARIABLE IS ENOUGH — measured against
#      bluenviron/mediamtx:1.9.3 running the fully authenticated config above, verdict
#      taken from the SERVER LOG in every row because ffmpeg exited 0 in all of them,
#      including the publishes the server refused:
#
#        (no variables)
#            closed: authentication failed        <- the file's protection, working
#
#        -e MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish
#            INF [RTMP] [conn 172.17.0.1:48288] is publishing to path 'phone/live',
#            1 track (H264)                      <- ANONYMOUS PUBLISH ACCEPTED, one var
#
#        -e MTX_AUTHINTERNALUSERS_0_USER=any
#            closed: authentication failed        <- the USER variable alone does nothing
#
#        -e MTX_AUTHINTERNALUSERS_0_USER=any \
#        -e MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish
#            is publishing to path 'phone/live'   <- accepted, but the first var was
#                                                   already sufficient on its own
#
#      THIS FILE USED TO SAY THE RECIPE WAS TWO VARIABLES. It is one, and the correction
#      matters in the direction it moves: the two-variable form UNDERSTATES the exposure,
#      and every place that repeated it told an operator the door needed two turns of the
#      key when it needed one. Overstating a breach costs credibility; understating one
#      costs the port.
#
#      MECHANISM, measured, because the previous version got the mechanism right and then
#      drew the wrong conclusion from it. The environment form APPENDS an entry to
#      authInternalUsers rather than replacing the list — with only
#      MTX_AUTHINTERNALUSERS_0_USER=probeuser set, the file's own `phone` credential still
#      published and `probeuser` could not, so the file's entries survive and the appended
#      one is inert while it has no permissions. What the old note then inferred is that
#      the USER variable must therefore be half the recipe. It is not: an entry appended by
#      the PERMISSION variable alone has an EMPTY user and an EMPTY password, which is
#      precisely the `user: ""` / `pass: ""` shape check 3 refuses above — and that shape
#      authorises everyone. Measured on that one-variable container: an anonymous publish
#      is accepted, and so is a publish with deliberately wrong credentials
#      (`?user=bogus&pass=bogus`). The permission variable is the whole recipe; the user
#      variable is decoration.
#
#      The index is read from 0 upward: MTX_AUTHINTERNALUSERS_1_... and _9_... on their own
#      changed nothing (`authentication failed`), so a non-zero index alone is inert.
#
#      So check 3 cannot certify the running server, only the file.
#      `backend/tests/test_compose.py` covers the other half, three ways:
#
#        a. a per-file sweep of every compose filename `docker compose` itself loads —
#           BOTH extensions and both stems (`compose*.y{a,}ml`, `docker-compose*.y{a,}ml`).
#           The glob was `docker-compose*.yml` and a `docker-compose.override.yaml`
#           carrying the one-variable recipe survived the whole suite.
#        b. what `docker compose config` RESOLVES for each documented EXPLICIT-`-f`
#           invocation, because the documented GPU recipe is
#           `-f docker-compose.yml -f docker-compose.gpu.yml` and a control that reads only
#           the base file is a control the documentation routes operators around.
#        c. what a BARE `docker compose --profile ingest config` resolves — no `-f` at all.
#           This is the invocation §2 of ops/phone-over-internet.md publishes, and it is
#           the only one that loads docker-compose.override.y{a,}ml: every `-f` REPLACES
#           compose's automatic discovery, so (b) cannot see that file however many
#           overlays it is handed. (a) and (b) both missed it, and it was enough.
#
#      Sweeps (b) and (c) are also the ONLY coverage of `env_file:` — a compose file that
#      names an env file instead of spelling the variable out is invisible to (a), measured.
#      An `environment:` entry whose VARIABLE NAME is interpolated (`- ${INJECT}`, with
#      INJECT set in a gitignored .env) is refused outright by (a) rather than read,
#      because the name is not in the file and neither sweep resolves the real .env.
#
#      WHAT THE RESOLVED SWEEPS ACTUALLY COVER, since the count is easy to inflate: the
#      overlays are discovered, and the profiles are the ones docker-compose.yml declares
#      plus the default of naming none. Today that is ONE overlay and ONE declared profile
#      (`ingest`, on `mediamtx`), so FOUR resolutions in (b), two of which contain mediamtx
#      at all, plus TWO in (c). It is not eight: `gpu` is an overlay FILE, not a compose
#      profile, so `COMPOSE_PROFILES=gpu` and `gpu,ingest` resolve identically to `` and
#      `ingest`. Counting those spellings separately is how a four-case check gets reported
#      as an eight-case one.
#   2. It does not judge the password. Length, reuse and rotation are the generator's
#      rules, not this script's.
#   3. It does not read `ips:` allow-lists, and that CANNOT PRODUCE A FALSE PASS here:
#      an `ips:` list only ever NARROWS who may use an entry it is attached to, so
#      ignoring it can make this script refuse a config that the network would in fact
#      have protected, never pass one it would not. The uncovered direction is therefore
#      the safe one — a config whose real control is the network gets no credit for it and
#      has to satisfy the password rule anyway. No test covers them, for the same reason.
#   4. It reads the file that is on disk NOW. Nothing stops that file changing between
#      this exit and the container start; that window is uncovered.
#
# RESIDUAL RISK left standing after every check here passes, recorded rather than implied:
#
#   * The environment channel is MITIGATED, NOT CLOSED. The repository's compose files
#     are checked. A `docker run` by hand, a variable exported into the environment
#     `docker compose` is invoked from, or a compose file added outside this repository
#     are not, and cannot be from here.
#   * MTX_PUBLISH_PASS is in the container's environment, so it is readable with
#     `docker inspect` by anyone who can reach the Docker socket. PRE-EXISTING and not
#     changed by this ticket: that variable is a compose-level `:?` precondition on .env,
#     and the password reaches MediaMTX through the rendered YAML, not through it.
#   * Only the owner can determine whether the pilot VM is currently in the broken state,
#     and only the owner can restrict port 1935 in the cloud security group. Nothing in
#     this repository can see or change either.
#
# EXIT CODES, so callers and tests can tell the cases apart rather than grep the text:
#   0  every check passed
#   3  a precondition failed — nothing was changed, the message says what to run
#   4  called wrongly (bad argument, an INGEST_ALLOW_ANONYMOUS value that is not `1` or
#      `0`, or the repository layout is not what it expects)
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
usage() { printf 'Usage: ./ops/preflight-ingest.sh [--allow-anonymous]\n' >&2
          printf '       INGEST_ALLOW_ANONYMOUS=1|0   (exactly that; anything else is exit 4)\n' >&2; }

# Acknowledgement for a deliberate `make-ingest-config --open` render. Also readable from
# the environment, because ops/deploy.sh runs this script with no arguments and the gate
# block there is deliberately kept to "read REPO_ROOT and COMPOSE_PROFILES and nothing
# else" — an env var reaches it without reopening that block.
#
# THE CONTRACT IS EXACTLY `1` OR `0`, and anything else is a MISUSE (exit 4) rather than
# a silent reading. This started as `1|true|TRUE|yes|YES`, and every value in a list like
# that is a value some other spelling is silently absent from: `True`, `Yes`, `on`, `y`
# all read as OFF, and only `1` was ever tested. Two ways to be wrong, and this variable
# decides whether an internet-facing port may run with no password:
#
#   read a typo as ON   -> anonymous publishing waved through by accident. Unacceptable.
#   read a typo as OFF  -> an operator who believes they acknowledged is refused. Safe,
#                          but they cannot tell a refusal-for-that-reason from any other,
#                          and the documented spelling is `1` everywhere, so a value
#                          that is not `1` is more likely a mistake than an intention.
#
# Refusing to interpret is the only reading with no silent case. Exit 4, not 3, because
# nothing about the host was examined — the CALL is wrong.
ALLOW_ANON=0
ALLOW_ANON_FROM=''
case "${INGEST_ALLOW_ANONYMOUS-}" in
    ''|0) ;;
    1)    ALLOW_ANON=1; ALLOW_ANON_FROM='INGEST_ALLOW_ANONYMOUS=1 in the environment' ;;
    *)    printf 'INGEST_ALLOW_ANONYMOUS must be exactly 1 (acknowledge anonymous\n' >&2
          printf 'publishing) or 0/unset (do not). It is set to something else, so this\n' >&2
          printf 'script will not guess which you meant on a port with no login in front\n' >&2
          printf 'of it. No check was run and nothing was started.\n' >&2
          exit 4 ;;
esac

case "${1:-}" in
    '') ;;
    -h|--help) usage; exit 0 ;;
    --allow-anonymous) ALLOW_ANON=1; ALLOW_ANON_FROM='--allow-anonymous on the command line' ;;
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
    # Measured, not assumed: `docker-compose.yml` names this file as MediaMTX's argument,
    # and MediaMTX opens that exact path itself — `mediamtx /ops/mediamtx.yml` with the
    # file missing exits 1 with `open /ops/mediamtx.yml: no such file or directory`. So
    # the compose path FAILS CLOSED here and this message does not claim otherwise; the
    # old wording said the port would start on anonymous defaults, which is what happens
    # only when MediaMTX is started with no config argument at all.
    die "ops/mediamtx.yml does not exist, so there is no ingest config and no publish
  password.

  It is gitignored — it holds the password — so a fresh checkout never has it. It is
  rendered from ops/mediamtx.template.yml. As docker-compose.yml stands, MediaMTX is
  handed this path as an argument and exits 1 rather than starting: the stack fails
  closed, and you get a crash-looping container instead of an open port. This message is
  the readable version of that. MediaMTX started WITHOUT a config argument is the
  dangerous case — it searches, finds nothing, and serves 1935 on built-in defaults that
  allow any anonymous client to publish." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi
if [ ! -s "$config" ]; then
    # A truncated render — an interrupted generator, a full disk, a `touch`.
    #
    # This message used to say an empty config "allows anonymous publishing". MEASURED
    # AGAINST bluenviron/mediamtx:1.9.3, THAT IS NOT WHAT HAPPENS: an empty config
    # declares no `paths`, and every publish — anonymous or credentialled — is refused
    # with `closed: path 'phone/live' is not configured` (ffmpeg exits 187). Empty is
    # FAIL-CLOSED. The old wording erred towards alarm rather than towards false
    # comfort, but a security message that overstates is still a security message nobody
    # can calibrate against, so it says what was observed.
    die "ops/mediamtx.yml is empty, so it declares no paths and MediaMTX refuses every
  publish to it: 'path phone/live is not configured'. The port opens and no video can
  ever arrive — the counter sees nothing and the server log looks healthy, because from
  MediaMTX's side refusing an unconfigured path IS correct behaviour." \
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
# 3. PUBLISHING TO EVERY DECLARED PATH REQUIRES A CREDENTIAL
###############################################################################
# The check the first version of this script was missing. See the header for what it
# does and does not establish; the short version is that it evaluates the config's
# publish grants, and that it refuses anything it cannot positively read as
# authenticated. A shape this cannot classify is a REFUSAL, not a pass — that is the
# property that keeps it from being defeated by the next config nobody anticipated,
# because it does not enumerate bad configs, it requires a good one.
#
# YAML is parsed with a real parser rather than grepped. Every defect this file has had
# came from treating the config as text: `${VAR}` that was never expanded, settings that
# no longer existed, and a `user: any` that a string search cannot tell apart from the
# camera worker's legitimate read-only entry. If the parser is unavailable the check
# cannot run, and a check that cannot run must not report success.
auth_report=''
auth_scan_rc=0
if command -v python3 >/dev/null 2>&1; then
    auth_report="$(python3 -c '
import sys

try:
    import yaml
except Exception:
    print("NOPARSER"); sys.exit(0)

def scalar(v):
    return "" if v is None else str(v)

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
except Exception as exc:
    print("UNREADABLE %s" % type(exc).__name__); sys.exit(0)

if doc is None:
    print("NOCONTENT"); sys.exit(0)
if not isinstance(doc, dict):
    print("NOTMAPPING"); sys.exit(0)

print("METHOD %s" % scalar(doc.get("authMethod", "internal")).strip().lower())

paths = doc.get("paths")
if isinstance(paths, dict):
    for p in paths:
        print("DECLARED %s" % p)
elif paths is not None:
    print("MALFORMED paths-is-not-a-mapping")

if "authInternalUsers" not in doc:
    print("USERS absent"); sys.exit(0)

users = doc["authInternalUsers"]
if users is None:
    print("USERS null"); sys.exit(0)
if not isinstance(users, list):
    print("MALFORMED authInternalUsers-is-not-a-list"); sys.exit(0)

print("USERS %d" % len(users))
for i, u in enumerate(users):
    if not isinstance(u, dict):
        print("MALFORMED user-entry-not-a-mapping"); continue
    name = scalar(u.get("user")).strip()
    pw = scalar(u.get("pass"))
    perms = u.get("permissions") or []
    if not isinstance(perms, list):
        print("MALFORMED permissions-not-a-list"); continue
    for perm in perms:
        if not isinstance(perm, dict):
            print("MALFORMED permission-not-a-mapping"); continue
        if scalar(perm.get("action")).strip().lower() != "publish":
            continue
        target = scalar(perm.get("path")).strip() or "*"
        # MediaMTX treats the literal user `any` as "no credential required".
        #
        # `user: ""` is SPLIT BY ITS PASSWORD rather than folded in with `any`, because
        # measured against 1.9.3 the two halves behave oppositely — empty/empty accepts an
        # anonymous publish, empty/real refuses one. One tag for both made the message
        # false for whichever half the file was actually in. See the header.
        if name.lower() == "any":
            print("ANONPUB %s" % target)
        elif name == "" and pw == "":
            print("NONAMEOPEN %s" % target)
        elif name == "":
            print("NONAMEPASS %s" % target)
        elif pw == "":
            print("EMPTYPASSPUB %s" % target)
        else:
            print("AUTHPUB %s" % target)
' "$config" 2>/dev/null)" || auth_scan_rc=$?
else
    auth_report='NOPARSER'
fi

case "$auth_report" in
    ''|*NOPARSER*)
        die "this host cannot verify that ops/mediamtx.yml requires a password to
  publish. The check needs python3 with PyYAML, and one of them is missing, so the
  answer is unknown — and the whole reason this script exists is that an unverified
  ingest config was reported as a safe one.

  Nothing is wrong with your config as far as this can tell. Nothing is right about it
  either." \
            "install PyYAML (apt install python3-yaml), or acknowledge the gap with INGEST_ALLOW_ANONYMOUS=1 and restrict port 1935 in the firewall yourself"
        ;;
esac
[ "$auth_scan_rc" -eq 0 ] || die "reading ops/mediamtx.yml for its publish permissions failed." \
    "check the file is readable, then $GEN_SH"

auth_line() { printf '%s\n' "$auth_report" | grep "^$1" || true; }

case "$auth_report" in
    *UNREADABLE*|*NOTMAPPING*|*MALFORMED*)
        die "ops/mediamtx.yml is not the shape MediaMTX expects, so whether it requires a
  publish password cannot be determined:

$(printf '%s\n' "$auth_report" | grep -E '^(UNREADABLE|NOTMAPPING|MALFORMED)' | sed 's/^/    /')

  This preflight refuses what it cannot read rather than guessing. If you edited the
  config by hand, re-render it instead — the generator is the only thing that produces a
  shape every check here understands." \
            "$GEN_SH        (Windows: $GEN_PS1)"
        ;;
esac

method="$(auth_line METHOD | awk '{print $2}')"
if [ -n "$method" ] && [ "$method" != "internal" ]; then
    die "ops/mediamtx.yml sets authMethod: ${method}, so publish authorisation is decided
  by an external service and not by anything in this file. This preflight can only
  verify MediaMTX's own internal user list, so it cannot tell you whether port 1935 is
  protected — and it will not imply that it can." \
        "use authMethod: internal (what $GEN_SH renders), or acknowledge with INGEST_ALLOW_ANONYMOUS=1 having checked the external authoriser yourself"
fi

declared="$(auth_line DECLARED | awk '{print $2}')"
if [ -z "$declared" ]; then
    die "ops/mediamtx.yml declares no paths under \`paths:\`, so MediaMTX refuses every
  publish to it with 'path ... is not configured'. Nothing can ever be counted through
  this ingest — measured against mediamtx:1.9.3, both an anonymous and a credentialled
  publish are refused." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi

# `authInternalUsers` ABSENT is the F1 breach itself, and it is worth its own message
# because the file looks complete: it declares its path and lists its settings.
case "$auth_report" in
    *'USERS absent'*)
        die "ops/mediamtx.yml has no authInternalUsers block, so it sets NO PUBLISH
  PASSWORD AT ALL. MediaMTX does not fail closed on that — with the key absent it uses
  its built-in default, which is \`user: any\` with a \`publish\` permission and an empty
  IP list. Measured against mediamtx:1.9.3 with a config exactly like this one: an
  anonymous ffmpeg publish is ACCEPTED, 'is publishing to path'.

  The file declares its paths and lists its settings, so it reads as complete. A
  hand-edit, a restored backup, or a copy of an older template all land here." \
            "$GEN_SH        (Windows: $GEN_PS1)"
        ;;
    *'USERS null'*)
        die "ops/mediamtx.yml has an authInternalUsers block with no entries in it, so no
  client — with or without a password — is authorised to publish. Measured: every
  publish is refused. The port opens and no video can arrive." \
            "$GEN_SH        (Windows: $GEN_PS1)"
        ;;
esac

empty_pass_pub="$(auth_line EMPTYPASSPUB | awk '{print $2}')"
if [ -n "$empty_pass_pub" ]; then
    die "ops/mediamtx.yml grants publish to a named user whose password is EMPTY, on:

$(printf '%s\n' "$empty_pass_pub" | sed 's/^/    /')

  A user name is not a secret — it is rendered into this file and printed by
  ops/check-ingest.ps1. Anyone who knows it can publish." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi

# `user: ""` with a `publish` grant. Two verdicts, because the server gives two answers
# and the single message this replaces asserted the first one for both cases.
noname_open="$(auth_line NONAMEOPEN | awk '{print $2}')"
if [ -n "$noname_open" ]; then
    die "ops/mediamtx.yml grants publish through an entry with NO USER NAME AND NO
  PASSWORD (\`user: \"\"\`, \`pass: \"\"\`), on:

$(printf '%s\n' "$noname_open" | sed 's/^/    /')

  Measured against mediamtx:1.9.3, verdict read from the server log: an ffmpeg publish
  with no credentials at all is ACCEPTED — 'is publishing to path'. So this is anonymous
  publishing, written in a shape the generator never emits.

  It is refused outright and not offered INGEST_ALLOW_ANONYMOUS, which acknowledges a
  deliberate '$GEN_SH --open' render — that writes \`user: any\`, not a nameless entry.
  Re-render rather than acknowledge: a config nothing in this repository produces is one
  nobody can tell you the rest of." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi

noname_pass="$(auth_line NONAMEPASS | awk '{print $2}')"
if [ -n "$noname_pass" ]; then
    die "ops/mediamtx.yml grants publish through an entry with NO USER NAME but a
  non-empty password, on:

$(printf '%s\n' "$noname_pass" | sed 's/^/    /')

  Measured against mediamtx:1.9.3, verdict read from the server log: an anonymous publish
  against this shape IS REFUSED — 'closed: authentication failed' — so unlike the
  no-name-no-password case the port is not open to strangers, and this message does not
  claim it is.

  It is still refused. The generator never writes a nameless entry, so the file was
  produced some other way and this check cannot tell you what else in it was changed;
  ops/check-ingest.ps1 also prints the user name as the value to configure on the
  publisher, and there is none to print." \
        "$GEN_SH        (Windows: $GEN_PS1)"
fi

# Anonymous publishing. A supported mode (`--open`) and also what a lost credential looks
# like, and the file cannot tell you which — so the operator has to.
anon_pub="$(auth_line ANONPUB | awk '{print $2}')"
if [ -n "$anon_pub" ] && [ "$ALLOW_ANON" -eq 0 ]; then
    die "ops/mediamtx.yml allows ANONYMOUS PUBLISHING to:

$(printf '%s\n' "$anon_pub" | sed 's/^/    /')

  A \`publish\` permission is granted to user 'any', so no password is required on a port
  reachable from the internet, in front of a stack with no login of its own (BRD C6,
  R-06). Measured against mediamtx:1.9.3: an ffmpeg publish with no credentials is
  accepted.

  This is EITHER a deliberate '$GEN_SH --open' render, whose control is the firewall and
  not the config, OR a config that has lost its credentials. Nothing in the file
  distinguishes those two, so this script will not decide it for you." \
        "if the password is what you want:  $GEN_SH
        if anonymous is deliberate:       re-run with INGEST_ALLOW_ANONYMOUS=1 and restrict port 1935 to the publisher's address"
fi

# Every declared path needs a publish grant, or that camera cannot publish at all. A path
# covered only by a wildcard grant (`path:` absent, meaning all paths) counts.
auth_pub="$(auth_line AUTHPUB | awk '{print $2}')"
if [ "$ALLOW_ANON" -eq 0 ]; then
    unprotected=''
    # `set -f` because a wildcard grant is the literal string `*`, and an unquoted `*` in
    # a `for` list is expanded against the working directory: without this the wildcard
    # case silently became "every filename in $PWD", matched no declared path, and
    # refused a config that was in fact correctly authenticated. Caught by
    # test_a_wildcard_publish_grant_covers_the_declared_paths.
    set -f
    for d in $declared; do
        covered=0
        for a in $auth_pub; do
            if [ "$a" = "$d" ] || [ "$a" = '*' ]; then covered=1; break; fi
        done
        [ "$covered" -eq 1 ] || unprotected="${unprotected}    ${d}
"
    done
    set +f
    if [ -n "$unprotected" ]; then
        die "these paths are declared in ops/mediamtx.yml but no authenticated publisher
  is allowed to publish to them:

${unprotected}
  A declared path with no publish grant accepts nothing — the camera reading it back
  goes offline and the publisher is refused — so this is a config that cannot work,
  reported before the port opens rather than after somebody presses record." \
            "$GEN_SH        (Windows: $GEN_PS1)"
    fi
fi

if [ -n "$anon_pub" ]; then
    printf '  %s!!%s      ANONYMOUS PUBLISHING is enabled on: %s\n' "$C_RED" "$C_OFF" \
        "$(printf '%s' "$anon_pub" | tr '\n' ' ')"
    printf '          Acknowledged. The firewall is the only control on port 1935.\n'
else
    ok "publishing requires a password on every declared path ($(printf '%s' "$declared" | tr '\n' ' '))"
fi

###############################################################################
# 4. .env's ingest credentials are real values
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

# THE ACKNOWLEDGEMENT IS STATED ON EVERY PASS, including the passes it changed nothing
# about. It is read from the environment, and an EXPORTED variable does not expire: set
# once for a deliberate `--open` deploy, it is still set for the next deploy from that
# shell, and for every deploy from a profile or unit file that exported it. So the run
# where it silently matters is a LATER run, on a config nobody meant to open, and the
# version of this script that printed nothing unless it was exercised gave the operator
# no way to notice. A clean pass is the only place that state is ever visible, so it is
# named there.
if [ "$ALLOW_ANON" -eq 1 ]; then
    printf '\n  %s!!%s      ANONYMOUS-PUBLISH ACKNOWLEDGEMENT IS IN FORCE (%s).\n' \
        "$C_RED" "$C_OFF" "$ALLOW_ANON_FROM"
    printf '          It PERMITS: a config that grants `publish` to user `any` is\n'
    printf '          accepted instead of refused, and the check that every declared path\n'
    printf '          has a publish grant is skipped.\n'
    printf '          It does NOT excuse a missing, empty or unparseable config, a\n'
    printf '          placeholder credential, or a publish grant with no user name.\n'
    printf '          It PERSISTS: an exported variable applies to every later run in the\n'
    printf '          same shell. If it was meant for one deploy, unset it now.\n'
fi

# The old last line was "Port 1935 will start with the credentials in ops/mediamtx.yml",
# printed for a config that had no credentials in it. It is now a statement about what
# was actually read, and it names the thing that was NOT checked, because the environment
# overrides the file and this script never sees the container's environment.
if [ -n "$anon_pub" ]; then
    printf '\n%sIngest preflight passed with ANONYMOUS PUBLISHING acknowledged.%s\n' "$C_RED" "$C_OFF"
    printf 'ops/mediamtx.yml requires no password to publish. Restrict port 1935 in the\n'
    printf 'firewall to the publisher address, and re-check it whenever that address changes.\n'
else
    printf '\n%sIngest preflight passed.%s ops/mediamtx.yml requires a password to publish to\n' \
        "$C_GRN" "$C_OFF"
    printf 'every path it declares. Not checked here: MediaMTX also reads configuration from\n'
    printf 'its environment and the environment wins, so this is a statement about the file.\n'
fi
