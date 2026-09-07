#!/usr/bin/env bash
#
# ops/ci-checkout.sh — move one commit from a CI workspace into the deployed checkout.
#
#   sudo /opt/sackcount/SackDetection/ops/ci-checkout.sh <workspace> <sha>
#
# Called only by .github/workflows/deploy.yml. ops/DEPLOY.md §3.3.
#
# THIS FILE EXISTS BECAUSE OF A ROOT ESCALATION, AND THAT IS WORTH READING
#
# The first version of §3.3 gave the runner user this sudoers rule:
#
#     sackrunner ALL=(root) NOPASSWD: /usr/bin/git -C /opt/sackcount/SackDetection *
#
# and the runbook called it "exactly two NOPASSWD rights", contrasting it with a blanket
# NOPASSWD: ALL. It WAS a blanket NOPASSWD: ALL. sudo matches arguments as one
# space-joined string through fnmatch, so a trailing `*` spans spaces, and git runs
# arbitrary commands from its own options:
#
#     sudo -n git -C /opt/sackcount/SackDetection -c 'alias.pwn=!id' pwn
#     uid=0(root) gid=0(root) groups=0(root)
#
# `visudo -cf` parses that fragment happily, so the installer's own validation passed it,
# and `sudo -l` prints two tidy-looking lines. A rule that reads as reviewed and is not is
# worse than an obviously broad one.
#
# So: no git through sudo at all. Two root-OWNED scripts are the whole sudo surface, each
# named in full with no wildcard reaching an option parser, and neither writable by the
# runner. What the runner can still do is deploy a commit — that is what a deploy is, and
# it is bounded by who can push to main rather than by this file.
set -Eeuo pipefail

APP_DIR="${SACKCOUNT_APP_DIR:-/opt/sackcount/SackDetection}"

die() { printf 'ci-checkout: %s\n' "$*" >&2; exit 1; }

[ "$#" -eq 2 ] || die "usage: $0 <workspace> <sha>"
workspace="$1"
sha="$2"

# Validated, not trusted. These are the only two inputs and both come from a workflow file,
# which anyone who can push can edit — so a sha must be a sha and a workspace must be a
# git repository, checked here where the check cannot be edited by the same push.
case "$sha" in
    *[!0-9a-f]* | "") die "'$sha' is not a 40-character lowercase sha" ;;
esac
[ "${#sha}" -eq 40 ] || die "'$sha' is not a 40-character lowercase sha"
[ -d "$workspace/.git" ] || die "'$workspace' is not a git checkout"
[ -d "$APP_DIR/.git" ] || die "$APP_DIR is not a git checkout"

# --untracked-files=no, matching ops/deploy.sh:470 rather than being stricter than the
# script it hands over to: a stray file somebody left in the checkout is not a reason to
# refuse every deploy, and the first version of this gate used bare --porcelain and did.
if [ -n "$(git -C "$APP_DIR" status --porcelain --untracked-files=no)" ]; then
    die "$APP_DIR has uncommitted changes to tracked files. Somebody is working on the
             host; refusing to overwrite them. Sort the tree out and re-run the job."
fi

# Recorded and printed BEFORE the tree moves, because ops/deploy.sh --no-git cannot do it:
# it takes PREV_SHA from HEAD, which by then is the commit being deployed, and its own
# header says so — "no --ref is offered: --no-git deployed the tree as it stood, so this
# script does not know which commit preceded it". So the commit to go back to is captured
# here, in the job log and in a file on the host, or a failed deploy leaves nothing naming
# it.
previous="$(git -C "$APP_DIR" rev-parse HEAD)"
printf 'previous commit (roll back to this): %s\n' "$previous"
printf '%s\n' "$previous" > "$APP_DIR/.ci-previous-commit"

git -C "$APP_DIR" fetch --no-tags "$workspace" "$sha"
git -C "$APP_DIR" checkout --quiet --detach "$sha"
printf 'deployed checkout now at %s\n' "$(git -C "$APP_DIR" rev-parse --short HEAD)"
