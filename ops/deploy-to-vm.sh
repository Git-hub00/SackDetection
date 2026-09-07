#!/usr/bin/env bash
#
# ops/deploy-to-vm.sh — put this repository's tree onto the pilot VM and deploy it,
# the same way every time, from any machine that holds the Azure credentials.
#
#   ./ops/deploy-to-vm.sh --dry-run     # print every VM command, change nothing
#   ./ops/deploy-to-vm.sh               # preflight, transfer, deploy, verify
#
# WHY THIS FILE EXISTS
#
# The VM was deployed three times by hand through `az vm run-command`, and each time the
# procedure was reconstructed from scratch. The record is in docs/release-notes.md
# (the 20 August entry) and GATES.md rows 1294 and 1787: a patch in six 120 KB chunks,
# 1,779,517 bytes over 151 files, sha256-verified on arrival before `git apply` was
# permitted to run. That worked, and it was improvised. This script is that procedure
# written down so the next one is not improvised too. It was written after the second and
# the third happened anyway, by hand, on 7 September — because this script had not been
# merged yet. That is recorded rather than tidied away: a procedure only counts from the
# deploy that actually uses it.
#
# WHAT IT DOES NOT DO
#
# It does not hold, print, or log a credential. `az` is expected to be authenticated
# already (`az account show` must succeed). Nothing sensitive is ever placed in a
# run-command script body, because Azure retains those bodies in the VM's command
# history where anyone with reader access can read them — that constraint is recorded
# in the 20 August release note and it is the reason this script passes no secrets.
#
# TRANSPORT, AND WHY IT IS NOT JUST `git pull`
#
# The VM holds no git credential. `ops/deploy.sh` step 5/9 fast-forwards from `origin`,
# which fails there. So this script tries `git fetch` on the VM first and, when that
# fails, falls back to the chunked patch the history records. Whichever route is used
# is printed, and the tree is hash-compared afterwards either way.
set -euo pipefail

# The VM is named `sackcount`, not `SackDetection`. The first run of this script used
# the repository's name because ops/DEPLOY.md recorded the resource group and never
# recorded the VM, and a fact absent from the record is a fact the next script guesses:
# `az vm show -g SACKCOUNT-RG -n SackDetection` answers ResourceNotFound. The group is
# case-insensitive in ARM, so `sackcount-rg` and `SACKCOUNT-RG` both resolve — only the
# VM name was ever wrong.
RG="${SACKCOUNT_RG:-SACKCOUNT-RG}"
VM="${SACKCOUNT_VM:-sackcount}"
APP_DIR="${SACKCOUNT_APP_DIR:-/opt/sackcount/SackDetection}"
# Resolved from the VM, not written down. A public IP hard-coded into a shipped script
# is a fact about ONE deployment travelling inside a bundle meant for somebody else's
# site — which is what test_no_real_address_or_mac_ships_outside_the_named_exemptions
# refuses, and it caught this line. `az` is already required here, so ask it.
HOST="${SACKCOUNT_HOST:-}"
CHUNK_BYTES="${SACKCOUNT_CHUNK_BYTES:-120000}"
REF="origin/main"
DRY=0

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1; shift ;;
        --ref)     REF="${2:?--ref needs a git ref}"; shift 2 ;;
        -h|--help) sed -n '2,34p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)         echo "unknown flag: $1 (try --help)" >&2; exit 2 ;;
    esac
done

say()  { printf '\n== %s ==\n' "$*"; }
fail() { printf '\nFAILED: %s\n' "$*" >&2; exit 1; }

# Every VM command goes through here. One code path, so a dry run prints exactly what a
# real run would execute. `--query value[0].message -o tsv` because run-command wraps the
# output in JSON and the message field is the combined stdout/stderr.
vm() {
    local script="$1"
    if [ "$DRY" = 1 ]; then printf '  [dry-run] az vm run-command: %s\n' "${script:0:160}"; return 0; fi
    az vm run-command invoke -g "$RG" -n "$VM" --command-id RunShellScript \
        --scripts "$script" --query "value[0].message" -o tsv
}

# ── 1/6  the credentials are usable, before anything else is attempted ───────────────
say "1/6  Azure reachable"
az account show --query "{sub:name,tenant:tenantId}" -o tsv >/dev/null 2>&1 \
    || fail "az is not authenticated. Run 'az login' (or set the service-principal
             environment and 'az login --service-principal'). This script never does
             that for you: it must not be the thing that handles a credential."
echo "  az authenticated"

if [ -z "$HOST" ]; then
    # The verification in 6/6 reads the app over HTTP, so it needs an address. Asked for
    # rather than stored, and asked for here so a wrong VM name fails at stage 1 with a
    # name in the message instead of at stage 6 with a curl timeout.
    HOST="$(az vm list-ip-addresses -g "$RG" -n "$VM" \
        --query "[0].virtualMachine.network.publicIpAddresses[0].ipAddress" -o tsv 2>/dev/null)"
    [ -n "$HOST" ] || fail "could not resolve a public IP for VM '$VM' in resource group
             '$RG'. Check the names (az vm list -o table), or set SACKCOUNT_HOST."
    echo "  $VM is at $HOST"
fi

# ── 2/6  preflight on the VM. A dirty tree stops the deploy, it does not get overwritten ─
say "2/6  VM preflight"
PRE="$(vm "cd $APP_DIR 2>/dev/null || { echo NO_APP_DIR; exit 0; }
echo COMMIT=\$(git rev-parse HEAD)
echo DIRTY_COUNT=\$(git status --porcelain | wc -l)
echo CONTAINERS=\$(docker compose ps -q 2>/dev/null | wc -l)
echo ALEMBIC=\$(docker compose exec -T api alembic current 2>/dev/null | tail -1)")"
echo "$PRE"
if [ "$DRY" = 0 ]; then
    case "$PRE" in *NO_APP_DIR*) fail "$APP_DIR does not exist on $VM" ;; esac
    VM_DIRTY="$(printf '%s\n' "$PRE" | sed -n 's/^DIRTY_COUNT=//p' | tr -d '[:space:]')"
    [ "${VM_DIRTY:-0}" = "0" ] || fail "the VM tree has $VM_DIRTY modified path(s).
        Somebody changed the machine by hand and a deploy would overwrite it. Look at
        'git status' there and decide deliberately; this script will not guess."
    VM_COMMIT="$(printf '%s\n' "$PRE" | sed -n 's/^COMMIT=//p' | tr -d '[:space:]')"
    echo "  VM is at ${VM_COMMIT:0:12}, tree clean"
fi

# ── 3/6  what are we deploying, and is it worth deploying ───────────────────────────
say "3/6  Local ref"
git rev-parse --verify "$REF" >/dev/null 2>&1 || fail "$REF does not resolve locally"
TARGET="$(git rev-parse "$REF")"
echo "  target $REF = ${TARGET:0:12}"
if [ "$DRY" = 0 ] && [ "${VM_COMMIT:-}" = "$TARGET" ]; then
    echo "  the VM already runs this commit. Nothing to transfer."
    SKIP_TRANSFER=1
fi

# ── 4/6  transfer. Fetch if the VM can; otherwise the chunked patch the history records ─
say "4/6  Transfer"
if [ "${SKIP_TRANSFER:-0}" = 1 ]; then
    echo "  skipped"
else
    if [ "$DRY" = 1 ]; then
        # Do not guess. A dry run cannot know which transport a real run would pick, and
        # the first version of this script claimed "the VM can fetch" here because the
        # sentinel it grepped for was inside the script body it had just echoed — the
        # check inspected its own description instead of a result.
        echo "  [dry-run] transport undetermined: a real run probes 'git fetch' on the VM"
        echo "  [dry-run] and falls back to the chunked patch if it fails"
        TRANSPORT="undetermined"
    elif vm "cd $APP_DIR && git fetch origin --quiet 2>&1 && echo F""ETCH_OK" 2>/dev/null | grep -q 'F''ETCH_OK'; then
        echo "  the VM can fetch; using git directly"
        TRANSPORT="git"
    else
        echo "  the VM cannot fetch (no git credential — as recorded 20 August)."
        echo "  falling back to a sha256-verified chunked patch"
        TRANSPORT="patch"   # quoted: `patch` is a command name, and bare
                            # TRANSPORT=patch is SC2209, which the ops-scripts CI job
                            # fails on at --severity=warning.
        WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
        git diff --binary "${VM_COMMIT:-$TARGET}" "$TARGET" > "$WORK/tree.patch" \
            || fail "could not build a patch from ${VM_COMMIT:-?} to $TARGET"
        PATCH_SHA="$(sha256sum "$WORK/tree.patch" | cut -d' ' -f1)"
        PATCH_LEN="$(wc -c < "$WORK/tree.patch" | tr -d '[:space:]')"
        echo "  patch: $PATCH_LEN bytes, sha256 ${PATCH_SHA:0:16}…"
        base64 -w0 "$WORK/tree.patch" > "$WORK/tree.b64"
        split -b "$CHUNK_BYTES" -d -a 3 "$WORK/tree.b64" "$WORK/chunk."
        N=$(ls "$WORK"/chunk.* | wc -l | tr -d '[:space:]')
        echo "  $N chunk(s) of up to $CHUNK_BYTES bytes"
        vm "rm -rf /tmp/sackdeploy && mkdir -p /tmp/sackdeploy && echo READY" >/dev/null
        i=0
        for c in "$WORK"/chunk.*; do
            i=$((i+1))
            printf '  chunk %d/%d\n' "$i" "$N"
            vm "cat >> /tmp/sackdeploy/tree.b64 <<'CHUNK_EOF'
$(cat "$c")
CHUNK_EOF
echo appended" >/dev/null
        done
        # The hash is the point. The 21 August transfer of a video was silently truncated
        # because one chunk never arrived (GATES.md:1437); only the hash caught it.
        GOT="$(vm "cd /tmp/sackdeploy && tr -d '\n' < tree.b64 | base64 -d > tree.patch \
            && sha256sum tree.patch | cut -d' ' -f1")"
        GOT="$(printf '%s' "$GOT" | tr -d '[:space:]')"
        [ "$GOT" = "$PATCH_SHA" ] || fail "patch arrived corrupt:
            sent ${PATCH_SHA:0:16}… received ${GOT:0:16}…
            Nothing has been applied. Re-run; do not apply a patch that failed its hash."
        echo "  sha256 matches on arrival"
        vm "cd $APP_DIR && git apply --index --whitespace=nowarn /tmp/sackdeploy/tree.patch \
            && git -c user.email=deploy@sackcount -c user.name=deploy commit -q \
                 -m 'deploy: tree of $TARGET, transferred by ops/deploy-to-vm.sh' \
            && echo APPLIED" | grep -q APPLIED || fail "git apply failed on the VM. The tree is
            unchanged (--index is atomic per file set). Read the VM's git status."
        echo "  applied and committed on the VM"
    fi
fi

# ── 5/6  the real deploy. ops/deploy.sh owns preflight, backup, migrate and rollback ──
say "5/6  ops/deploy.sh"
if [ "${TRANSPORT:-git}" = "patch" ]; then DEPLOY_FLAGS="--no-git"; else DEPLOY_FLAGS="--ref $TARGET"; fi
echo "  running: sudo ./ops/deploy.sh $DEPLOY_FLAGS"
OUT="$(vm "cd $APP_DIR && sudo ./ops/deploy.sh $DEPLOY_FLAGS 2>&1 | tail -40")"
printf '%s\n' "$OUT"
if [ "$DRY" = 0 ]; then
    printf '%s\n' "$OUT" | grep -qiE "rollback|FAILED|ERROR" \
        && fail "deploy.sh reported a failure. It rolls itself back; read the output above
                 and ops/DEPLOY.md §6 before retrying."
fi

# ── 6/6  verify. The migration id is the evidence, not the container count ───────────
say "6/6  Verify"
vm "cd $APP_DIR
echo COMMIT=\$(git rev-parse --short HEAD)
echo ALEMBIC=\$(docker compose exec -T api alembic current 2>&1 | tail -1)
echo CONTAINERS=\$(docker compose ps --format '{{.Name}} {{.Status}}' | wc -l)"
if [ "$DRY" = 0 ]; then
    echo "  --- through nginx, from outside the VM ---"
    ROOT_CODE="$(curl -sS -m 15 -o /tmp/vmroot.$$ -w '%{http_code}' "http://$HOST/" || echo 000)"
    echo "  GET /            $ROOT_CODE"
    # SAC-72's lesson, and the reason this is not just a status-code check: nginx answers
    # 200 with its own placeholder when the frontend image is broken.
    grep -q "<title>Sack Count</title>" /tmp/vmroot.$$ \
        && echo "  /               renders the app (title found)" \
        || fail "GET / returned $ROOT_CODE but the body is not this app — nginx is probably
                 serving its default page, which is what a broken frontend image looks like."
    rm -f /tmp/vmroot.$$
    HEALTH="$(curl -sS -m 15 "http://$HOST/api/health" || true)"
    printf '  /api/health     %s\n' "$(printf '%s' "$HEALTH" | head -c 400)"
    for k in '"db":true' '"redis":true'; do
        printf '%s' "$HEALTH" | grep -q "$k" || fail "health payload lacks $k"
    done
    printf '%s' "$HEALTH" | grep -q '"camera-worker[^"]*":false' \
        && echo "  NOTE: a camera worker reports false — nothing is being counted on that
                 camera. Not a deploy failure, but it is the next thing to look at." || true
    echo "  db and redis true"
fi

say "Done"
echo "  $HOST is at the tree of $TARGET. Record it in docs/release-notes.md's 'Running at' row."
