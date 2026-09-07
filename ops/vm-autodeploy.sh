#!/usr/bin/env bash
#
# ops/vm-autodeploy.sh — runs ON the VM, on a timer. Deploys main when main moves.
#
#   sudo /opt/sackcount/SackDetection/ops/vm-autodeploy.sh
#
# Installed by ops/vm-autodeploy-install.sh, which also writes the systemd timer that
# calls it. ops/DEPLOY.md §3.2 is the runbook.
#
# Why the VM pulls instead of CI pushing
# ──────────────────────────────────────
# A CI job that deploys needs a credential that can reach production — an Azure service
# principal or an SSH key — held in GitHub where every workflow run can see it. This
# direction needs no inbound credential at all: the only secret is a read-only deploy
# key that is generated on the VM and never leaves it. Nothing outside the VM can start
# a deploy, so nothing outside the VM has to be trusted with one. And it does not depend
# on CI, which is CURRENTLY DOWN on this repository: every run since 7 September dies in
# about four seconds with 404 logs. Not that it never works — run 454 on main passed in 680
# seconds on 6 September, the day before this was written, and 148 runs have completed on
# main. That is the argument: a deploy step in Actions is available exactly when Actions is,
# and both outages this project has had were in Actions. (Older prose in
# docs/github-completeness.md says CI "has never executed". True when written, not now.)
#
# What it deliberately does not do
# ────────────────────────────────
#   It does not gate on CI. Two reasons, and the second is the honest one. First,
#   ops/deploy.sh health-gates through nginx on the PAYLOAD of both /api/health and / —
#   the latter added for this, because its check was status-code-only and nginx answers
#   200 with its own placeholder when the frontend image has no bundle in it, so an
#   unattended deploy could have logged "healthy" over a dead dashboard — and rolls back
#   on failure, exit 1 meaning the stack is healthy again on the old version, so a bad
#   commit costs a rollback and not an outage. Second, asking GitHub whether a commit is
#   green would need an API token on the VM, and CI is down as of 7 September: a gate on it
#   would mean nothing deploys at all until somebody fixes Actions. When CI is healthy the
#   gate is worth having — it is a token and a `gh api` call here, not a redesign — and it
#   must then branch on 10 vs 1-4 in the exit codes below.
#
#   It does not force. ops/deploy.sh step 5/9 fast-forwards or refuses, so a force-push
#   that rewinds main is not deployed unattended — reverting production silently is
#   worse than not deploying. That is a person's call and this script leaves it to them.
#
#   It does not touch a dirty checkout. The VM's tree is production; an uncommitted edit
#   there is somebody halfway through debugging, and discarding it to make a deploy fit
#   is the wrong trade.
#
#   It says nothing when there is nothing to do, and says a refusal ONCE. A timer that
#   logs every two minutes fills the disk it is logging to, and this one shares /data
#   with the video. Every refusal below persists until a person acts, so repeating it
#   720 times a day buries the message rather than delivering it — the log gets the
#   first occurrence and each change; stderr, which is per-run and goes to the journal,
#   gets every run so `systemctl status` always says why this one did nothing. This
#   was written after running the script against the state the VM will actually be in
#   between the install and the deploy key being authorised, where `git fetch` fails
#   for as long as that takes.
#
# Exit codes:
#   0     nothing to do, or deployed and healthy
#   10    THIS SCRIPT refused before running a deploy — see the log for which condition
#   1-4   passed straight through from ops/deploy.sh, whose header documents each one
#   other also passed straight through: ops/deploy.sh documents 0-4 but is not stopped
#         from returning anything else, and this wrapper does not translate what it does
#         not recognise
#
# 10 rather than 1, because 1 already means something specific and much worse in
# ops/deploy.sh's contract: "deploy failed, rollback ran, the stack is healthy again on
# the OLD version". The refusals below are the codes this wrapper emits most often, and
# exiting 1 on them tells `systemctl status` — and anything that ever branches on the
# code — that production was rolled back when nothing was attempted at all.
#
# Not covered by 10: a `set -e` abort in this script before the deploy — an unreadable
# $APP_DIR, an unopenable $LOCK — still exits 1, and is indistinguishable on the code
# alone from ops/deploy.sh's 1. The log distinguishes them; the code cannot.
set -Eeuo pipefail

BRANCH="${SACKCOUNT_AUTODEPLOY_BRANCH:-main}"
APP_DIR="${SACKCOUNT_APP_DIR:-/opt/sackcount/SackDetection}"
LOG="${SACKCOUNT_AUTODEPLOY_LOG:-/data/logs/autodeploy.log}"
LOCK="${SACKCOUNT_AUTODEPLOY_LOCK:-/run/sackcount-autodeploy.lock}"

# Written, not printed: systemd's journal is where a timer's output goes by default and
# nobody reads a journal for a deploy that happened three weeks ago. The log is the
# record; stderr is for the run happening now.
# `|| true` on the tee, and stderr written separately, because this runs under
# `set -Eeuo pipefail`: a failing `tee` fails the pipeline, `say` returns non-zero and the
# script exits — before ops/deploy.sh, reporting a refusal that never happened. The states
# that break the log are exactly the ones worth reporting: /data full, or $LOG a directory.
# Measured: with $LOG pointing at a directory the old form exited 1 after printing
# "deploying ...", and a deploy.sh exit of 2 would have been lost.
say() {
    local line; line="$(date -Is)  $*"
    printf '%s\n' "$line" >&2
    printf '%s\n' "$line" >> "$LOG" 2>/dev/null || printf '%s  (could not write %s)\n' "$(date -Is)" "$LOG" >&2
}

# Every refusal below is a condition that PERSISTS until a person acts on it, so a timer
# firing every two minutes would write the same line 720 times a day. The one that made
# this necessary is the gap between running vm-autodeploy-install.sh and the deploy key
# being authorised on GitHub: `git fetch` fails for as long as that takes, and logging it
# each time buries the message it is trying to deliver. So a refusal is logged when it
# CHANGES, and the last one is remembered across runs. Always printed to stderr, which is
# per-run and goes to the journal, so `systemctl status` still shows why this run did
# nothing.
STATE="${SACKCOUNT_AUTODEPLOY_STATE:-/var/lib/misc/sackcount-autodeploy.last}"
REFUSED=10
refuse() {
    local msg="REFUSING: $*"
    if [ "$(cat "$STATE" 2>/dev/null || true)" = "$msg" ]; then
        printf '%s  %s (unchanged since the last run; not logged again)\n' "$(date -Is)" "$msg" >&2
    else
        say "$msg"
        mkdir -p "$(dirname "$STATE")" 2>/dev/null || true
        printf '%s' "$msg" > "$STATE" 2>/dev/null || true
    fi
    exit "$REFUSED"
}
# Called on the two paths that mean the host is fine — nothing to do, and about to deploy —
# so a condition that comes back after resolving is reported again rather than swallowed.
# Deliberately NOT called before a refusal: doing so deletes the state that refusal is about
# to compare against, which is how it logged on every run.
clear_refusal() { rm -f "$STATE" 2>/dev/null || true; }

mkdir -p "$(dirname "$LOG")" 2>/dev/null || true

# $LOG is proved writable HERE, once, rather than at each use. Not defensiveness: the
# deploy is invoked as `./ops/deploy.sh >>"$LOG" 2>&1`, and if that redirection fails bash
# returns 1 WITHOUT RUNNING THE SCRIPT — which the case block below then reports as
# "DEPLOY FAILED, rolled back; the stack is healthy on the OLD version". That is a lie
# about production, told by the log-writing code, in exactly the condition the log exists
# to survive: /data full, or somebody leaving a directory at that path. Measured before
# this was written — the trace showed rc=1 and ops/deploy.sh never invoked.
if ! (printf '' >> "$LOG") 2>/dev/null; then
    printf '%s  WARNING cannot write %s — this run logs to stderr only, and the journal is\n' "$(date -Is)" "$LOG" >&2
    printf '%s  WARNING the whole record of it. Check disk space on the volume holding it.\n' "$(date -Is)" >&2
    LOG=/dev/null
fi

# One at a time. deploy.sh has its own lock and exits 4 when it is held, but the fetch
# and the decision in front of it are not covered by that lock: two timers firing
# together would both see a new commit, one would win the deploy lock, and the loser
# would log a failure for a deploy that in fact succeeded.
exec 9>"$LOCK"
flock -n 9 || exit 0

cd "$APP_DIR"

# STAND DOWN while §3.3's pipeline owns deploys. Not politeness — necessity. A pipeline
# deploy leaves the checkout DETACHED at the deployed commit, and the first check below
# refuses a detached HEAD. So without this the timer refused on every single firing after
# the first pipeline deploy, exit 10, with a systemd unit permanently in failure and a
# message telling the operator to undo the pipeline's own state. Reproduced in review; the
# claim that the two were "safe together" was wrong in both mechanism and outcome.
#
# The handover is the runner service's existence, because that is what makes the pipeline
# real: to fall back to this timer when Actions is down, stop the runner
# (`cd /opt/actions-runner && ./svc.sh stop`) and this starts acting on the next firing.
if [ -n "$(ls /etc/systemd/system/actions.runner.*.service 2>/dev/null)" ]; then
    printf '%s  standing down: the GitHub Actions runner is installed, so .github/workflows/deploy.yml owns deploys (ops/DEPLOY.md §3.3). Stop the runner to hand back to this timer.\n' "$(date -Is)" >&2
    clear_refusal
    exit 0
fi

# Detached HEAD has no @{upstream}, so deploy.sh step 5/9 cannot fast-forward and dies
# at preflight. The VM was left detached by the 7 September hand deploy's
# `git checkout FETCH_HEAD` (recorded in docs/release-notes.md's third-hand-deploy note),
# which is exactly how this arises — so name it rather than let the deploy fail with a
# message about upstreams.
current="$(git symbolic-ref --quiet --short HEAD || true)"
if [ -z "$current" ]; then
    refuse "HEAD is detached at $(git rev-parse --short HEAD). Put it back on ${BRANCH} (git checkout ${BRANCH} && git branch --set-upstream-to origin/${BRANCH}) — a detached checkout cannot fast-forward."
fi
if [ "$current" != "$BRANCH" ]; then
    refuse "on branch ${current}, not ${BRANCH}. Somebody is working here; auto-deploy stays out of the way."
fi
if ! git diff --quiet || ! git diff --cached --quiet; then
    refuse "the checkout has uncommitted changes. Auto-deploy will not discard them."
fi

git fetch --quiet origin "$BRANCH" \
    || refuse "git fetch origin ${BRANCH} failed — nothing changed on the host. If the deploy key is not authorised on GitHub yet, this is expected until it is (ops/DEPLOY.md §3.2)."

local_sha="$(git rev-parse HEAD)"
remote_sha="$(git rev-parse "origin/${BRANCH}")"
if [ "$local_sha" = "$remote_sha" ]; then
    clear_refusal
    exit 0
fi

# A fast-forward check of our own, before handing over. deploy.sh refuses a non-ff too,
# but it refuses at step 5/9 — after the pg_dump in step 4/9. Refusing here costs
# nothing and leaves no half-done deploy to explain.
if ! git merge-base --is-ancestor "$local_sha" "$remote_sha"; then
    # TWO causes, and nothing on this host separates them. Either ${BRANCH} was rewound on
    # origin, or this checkout carries a commit origin has never seen — which is what
    # ops/deploy-to-vm.sh's patch transport leaves behind, since it applies a diff and
    # commits it locally because the VM holds no git credential.
    #
    # `git branch -r --contains` looked like the discriminator and is not: a fetch updates
    # the remote-tracking ref, so after a force-push the DISCARDED commit is also on no
    # remote branch. Reproduced in review. Using it named the wrong cause in the rewind
    # case and, worse, handed the operator `git reset --hard origin/${BRANCH}` for it —
    # instructions to revert production, in the one case ops/DEPLOY.md §3.2 reserves for a
    # person. So this states both causes, gives the command for telling them apart, and
    # recommends nothing. A wrapper that cannot know which it is should not be choosing.
    refuse "origin/${BRANCH} (${remote_sha:0:12}) is not a descendant of the deployed commit (${local_sha:0:12}), so it cannot fast-forward. TWO things look like this and this host cannot tell them apart: either ${BRANCH} was rewound on origin, or this checkout carries a local-only commit left by a patch-transport deploy. Find out which: 'git log --oneline -5 ${local_sha}' here, and the branch history on GitHub. If it is a local-only deploy commit, 'git reset --hard origin/${BRANCH}' followed by a deploy is the reconciliation. If ${BRANCH} really was rewound, that is a decision and not a fix. ops/DEPLOY.md §3.2."
fi

# Every refusal is behind us and the host is in a good state, so a remembered refusal is
# cleared HERE — not on the nothing-to-do path above, where the first two versions of this
# call put it. Above the last refusal it deleted the state that refusal was about to compare
# against, so that one logged every run; on the nothing-to-do path only, it was never
# reached by a run that deployed, so a condition that resolved and came back was SILENTLY
# SWALLOWED — the opposite failure, and one the comment then claimed was impossible.
# Measured both times. This is the only position that satisfies both.
clear_refusal

say "deploying ${local_sha:0:12} -> ${remote_sha:0:12} ($(git rev-list --count "${local_sha}..${remote_sha}") commit(s))"
rc=0
./ops/deploy.sh >>"$LOG" 2>&1 || rc=$?
case "$rc" in
    0) say "deployed $(git rev-parse --short HEAD) — healthy" ;;
    1) say "DEPLOY FAILED, rolled back; the stack is healthy on the OLD version. See ${LOG}" ;;
    2) say "DEPLOY FAILED and the rollback did not restore health — A PERSON IS NEEDED. See ${LOG}" ;;
    3) say "preflight failed; nothing was changed. See ${LOG}" ;;
    4) say "another deploy is already running; leaving it alone" ;;
    *) say "ops/deploy.sh exited ${rc}. See ${LOG}" ;;
esac
exit "$rc"
