#!/usr/bin/env bash
#
# ops/vm-autodeploy-install.sh — one-time setup, run ON the VM, once.
#
#   sudo /opt/sackcount/SackDetection/ops/vm-autodeploy-install.sh
#
# After this and the one GitHub step it prints, a push to main reaches the VM by itself
# within a couple of minutes and nobody pastes anything again. ops/DEPLOY.md §3.2.
#
# What crosses a boundary, and what does not
# ──────────────────────────────────────────
# This script is meant to be pasted into the Azure Portal's Run command box, and Azure
# keeps those script bodies in the VM's command history indefinitely. So it contains no
# secret: the deploy key is *generated here*, the private half is written to
# /root/.ssh/ with mode 600 and never printed, and the only thing that comes back out
# is the public half, which is public. The rule is the 20 August release note's — "nothing
# worth stealing went into a script body; those are retained in Azure's logs" — and it is
# three weeks older than this script. It was broken once, on 7 September, by a PAT in a
# hand deploy's fetch URL, which now has to be rotated; both the deploy and that
# consequence are recorded in docs/release-notes.md. This script is built so the same
# mistake is not available to make.
#
# A read-only deploy key, not a PAT: it is scoped to this one repository, it cannot
# push, and revoking it is one click that breaks nothing else. A PAT carries the whole
# account.
set -Eeuo pipefail

APP_DIR="${SACKCOUNT_APP_DIR:-/opt/sackcount/SackDetection}"
BRANCH="${SACKCOUNT_AUTODEPLOY_BRANCH:-main}"
REPO="${SACKCOUNT_REPO:-git@github.com:sharpmindlabs/SackDetection.git}"
KEY="${SACKCOUNT_DEPLOY_KEY:-/root/.ssh/sackcount_deploy}"
INTERVAL="${SACKCOUNT_AUTODEPLOY_INTERVAL:-2min}"

die() { printf '\n  %s\n\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run this as root (sudo)"
cd "$APP_DIR"

echo "== 1/5  deploy key"
mkdir -p "$(dirname "$KEY")" && chmod 700 "$(dirname "$KEY")"
if [ -f "$KEY" ]; then
    echo "   reusing the key already at ${KEY} — regenerating would silently break the"
    echo "   deploy key already authorised on GitHub."
else
    ssh-keygen -t ed25519 -N '' -C "sackcount-vm-autodeploy" -f "$KEY" >/dev/null
    echo "   generated ${KEY}"
fi
chmod 600 "$KEY"

# Verified against GitHub's published fingerprint, not trusted on first use. Plain
# ssh-keyscan is TOFU: whatever answers on port 22 at install time gets pinned by the
# StrictHostKeyChecking=yes below, so an on-path attacker at that one moment owns the
# only channel production code arrives through, durably and silently. ssh-keyscan also
# exits 0 with no output in several failure cases, which would append nothing and leave
# every fetch failing in a way indistinguishable from "the deploy key is not authorised
# yet". Both are checked.
#
# From https://docs.github.com/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
GITHUB_ED25519_FPR="SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"
scanned="$(ssh-keyscan -t ed25519 github.com 2>/dev/null || true)"
[ -n "$scanned" ] || die "ssh-keyscan returned nothing for github.com — no host key to verify. Check outbound port 22 and run this again. The keypair at ${KEY} HAS been generated and is kept: re-running reuses it, so the public half you eventually authorise is the same one."
# EVERY line is verified, and at least one line MUST fingerprint. The `head -1` this
# replaced pinned whatever followed a good first line; the version after that skipped empty
# awk output with `continue`, which meant keyscan output that ssh-keygen could not
# fingerprint at all — a bare comment line, a truncated key, plain garbage — produced zero
# fingerprints, no mismatch, and so was APPENDED TO known_hosts AND REPORTED AS VERIFIED.
# Measured with a fake ssh-keyscan on PATH: `github.com this-is-not-a-key garbage` was
# accepted and pinned. A comment-only pin then fails every fetch under
# StrictHostKeyChecking=yes, indistinguishable from "the key is not authorised yet" — the
# exact confusion the note above says this check prevents.
bad=0
seen=0
while read -r fpr; do
    [ -n "$fpr" ] || continue
    seen=$((seen + 1))
    [ "$fpr" = "$GITHUB_ED25519_FPR" ] || { bad=1; got="$fpr"; }
done <<FPRS
$(printf '%s\n' "$scanned" | ssh-keygen -lf - 2>/dev/null | awk '{print $2}')
FPRS
if [ "$seen" -eq 0 ]; then
    die "github.com answered on port 22, but ssh-keygen could not read a host key out of the
             reply — so there is nothing to verify against GitHub's published fingerprint.
             REFUSING to pin it. What came back:
$(printf '%s\n' "$scanned" | sed 's/^/               /' | head -5)
             The keypair at ${KEY} HAS been generated and is kept; re-running reuses it."
fi
if [ "$bad" -ne 0 ]; then
    die "github.com presented ed25519 host key ${got:-<unreadable>}, not GitHub's published ${GITHUB_ED25519_FPR}.
             REFUSING to pin it. Either something is intercepting port 22 from this host, or
             GitHub rotated the key — check the fingerprints page before touching this."
fi
printf '%s\n' "$scanned" >> /root/.ssh/known_hosts
sort -u -o /root/.ssh/known_hosts /root/.ssh/known_hosts
echo "   github.com host key verified against the published fingerprint and pinned"

echo "== 2/5  point origin at ssh and use that key"
# add-or-set: `git remote set-url origin` on a checkout with no origin is
# `error: No such remote 'origin'` and rc 2, which under `set -Eeuo pipefail` aborts here
# — after the key has been generated and before it has been printed or the timer
# installed, i.e. in the one state that is hardest to recover from by re-running.
git remote add origin "$REPO" 2>/dev/null || git remote set-url origin "$REPO"
# On the repository, not in /root/.ssh/config: a global config entry would apply this
# key to every github.com connection made by root on this host, including any other
# checkout somebody adds later.
git config core.sshCommand "ssh -i ${KEY} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes"
git config --bool core.fileMode false

echo "== 3/5  put HEAD back on ${BRANCH}"
deployed="$(git rev-parse HEAD)"

# Fetched here, before the branch is set, for two reasons.
#
# `git branch --set-upstream-to` and the two `git config` lines below cannot on their own
# make `@{upstream}` resolve: that needs refs/remotes/origin/<branch> to exist, and only a
# fetch creates it. ops/deploy.sh:348's preflight tests exactly that, so without this the
# first deploy dies at preflight — and the old version of this script printed
# "tracking origin/main" regardless, which was a false statement about its own work.
#
# And the fetch is what tells us whether the deployed commit is on origin AT ALL. It very
# often is not: ops/deploy-to-vm.sh's patch transport — the route both August deploys took,
# because the VM holds no git credential — applies a diff and then makes a LOCAL commit
# the remote has never seen. Pinning main to that would leave
# `git merge-base --is-ancestor local remote` false forever, so the timer would refuse
# every run and blame a force-push that never happened. Reproduced before this was written.
if git fetch --quiet origin "$BRANCH" 2>/dev/null; then
    if ! git merge-base --is-ancestor "$deployed" "origin/${BRANCH}" 2>/dev/null; then
        cat >&2 <<WARNING

  The deployed commit $(git rev-parse --short "$deployed") is NOT on origin/${BRANCH}.
  This is what a patch-transport deploy leaves behind: ops/deploy-to-vm.sh applies a diff
  and commits it locally, so the commit exists only on this host.

  The timer is being installed, but it will REFUSE every run while this is true, because it
  cannot tell that state apart from somebody having rewound ${BRANCH}. Reconcile it once, by
  hand, when you are ready for the host to take origin's code wholesale:

      cd ${APP_DIR}
      git fetch origin ${BRANCH}
      git reset --hard origin/${BRANCH}
      sudo ./ops/deploy.sh

  That is a real deploy, which is why this script will not do it for you.

WARNING
    fi
else
    echo "   could not fetch origin/${BRANCH} yet — expected, until the deploy key at step 5"
    echo "   is authorised. The tracking ref appears on the first fetch that succeeds."
fi

# Pointed at the commit that is deployed right now, not at origin's tip: this script
# installs the mechanism, it does not deploy. The timer decides that.
git checkout -B "$BRANCH" "$deployed" --quiet
git config "branch.${BRANCH}.remote" origin
git config "branch.${BRANCH}.merge" "refs/heads/${BRANCH}"
if git rev-parse --abbrev-ref "${BRANCH}@{upstream}" >/dev/null 2>&1; then
    echo "   ${BRANCH} -> $(git rev-parse --short HEAD), tracking origin/${BRANCH}"
else
    echo "   ${BRANCH} -> $(git rev-parse --short HEAD); upstream configured but not yet"
    echo "   resolvable — refs/remotes/origin/${BRANCH} appears on the first successful fetch"
fi

echo "== 4/5  systemd timer"
cat > /etc/systemd/system/sackcount-autodeploy.service <<UNIT
[Unit]
Description=Deploy sackcount when ${BRANCH} moves
# Docker, because ops/deploy.sh is nothing but docker compose after its preflight.
After=docker.service network-online.target
Wants=docker.service

[Service]
Type=oneshot
WorkingDirectory=${APP_DIR}
ExecStart=${APP_DIR}/ops/vm-autodeploy.sh
# A build of five images, three third-party pulls (postgres:16, redis:7, minio/minio —
# mediamtx is behind --profile ingest) and migrations. The default 90s would SIGTERM a deploy
# midway through step 6/9 and leave the stack on mixed images.
TimeoutStartSec=45min
UNIT
cat > /etc/systemd/system/sackcount-autodeploy.timer <<UNIT
[Unit]
Description=Check ${BRANCH} for a new commit every ${INTERVAL}

[Timer]
# OnBootSec, so a VM that was off over a weekend of pushes catches up on its own
# rather than waiting for the first interval.
OnBootSec=3min
OnUnitActiveSec=${INTERVAL}
AccuracySec=30s
Unit=sackcount-autodeploy.service

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now sackcount-autodeploy.timer
systemctl list-timers sackcount-autodeploy.timer --no-pager | head -3

echo
echo "== 5/5  ONE step left, and it is on GitHub, not here"
echo
echo "   Open:  https://github.com/sharpmindlabs/SackDetection/settings/keys/new"
echo "   Title: sackcount VM auto-deploy"
echo "   Key:   paste the line below"
echo "   Allow write access: LEAVE IT UNCHECKED. This key only ever reads."
echo
cat "${KEY}.pub"
echo
echo "   The timer is already running and failing to fetch until that key is added."
echo "   Within ${INTERVAL} of adding it, the VM deploys ${BRANCH} by itself."
echo "   Watch it:  tail -f /data/logs/autodeploy.log"
echo "   Check it:  systemctl status sackcount-autodeploy.service"
