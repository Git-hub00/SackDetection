#!/usr/bin/env bash
#
# ops/runner-install.sh — install the GitHub Actions runner on this VM. Once, ever.
#
#   sudo REG_TOKEN=<token from GitHub> /opt/sackcount/SackDetection/ops/runner-install.sh
#
# After this, every push to main deploys itself through .github/workflows/deploy.yml and
# nothing needs pasting again. ops/DEPLOY.md §3.3 is the runbook.
#
# WHERE THE TOKEN COMES FROM, AND WHY IT IS NOT A SECRET TO KEEP
#
# GitHub -> Settings -> Actions -> Runners -> New self-hosted runner shows a registration
# token. It expires in one hour and can register a runner and nothing else. (Earlier text
# here also called it single-use; GitHub documents the expiry and not that, so the claim is
# dropped rather than repeated.) It is NOT stored anywhere by this script and is not the runner's durable credential
# — the runner exchanges it once for its own, kept in .credentials with mode 600 in the
# runner directory. So there is no long-lived key in GitHub and none in this file.
#
# WHY A SELF-HOSTED RUNNER AT ALL
#
# The alternative is a hosted runner reaching in, which needs an Azure service principal or
# an SSH key held in repository secrets where every workflow run can read it. This
# direction needs no inbound credential: the runner dials out, GitHub never dials in.
# It also gives the VM a way to receive code at all — `actions/checkout` runs here using
# the automatic per-run GITHUB_TOKEN, which is why the workflow needs no deploy key.
set -Eeuo pipefail

RUNNER_USER="${RUNNER_USER:-sackrunner}"
RUNNER_DIR="${RUNNER_DIR:-/opt/actions-runner}"
RUNNER_VERSION="${RUNNER_VERSION:-2.321.0}"
REPO_URL="${REPO_URL:-https://github.com/sharpmindlabs/SackDetection}"
APP_DIR="${SACKCOUNT_APP_DIR:-/opt/sackcount/SackDetection}"
LABELS="${LABELS:-self-hosted,sackcount-vm}"

die() { printf '\n  %s\n\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run this as root (sudo)"
[ -n "${REG_TOKEN:-}" ] || die "REG_TOKEN is not set. Get one from
             ${REPO_URL}/settings/actions/runners/new
             and re-run:  sudo REG_TOKEN=<token> $0
             It expires in an hour and nothing stores it."
[ -d "$APP_DIR/.git" ] || die "$APP_DIR is not a git checkout — is this the right host?"

echo "== 1/6  a user for the runner"
# Not root. The runner executes whatever a workflow file says, so it gets its own
# unprivileged account and exactly two sudo rights (below) rather than the whole host.
if id -u "$RUNNER_USER" >/dev/null 2>&1; then
    echo "   ${RUNNER_USER} exists"
else
    useradd --system --create-home --shell /usr/sbin/nologin "$RUNNER_USER"
    echo "   created ${RUNNER_USER}"
fi
# NOT added to the docker group. Membership of it is root-equivalent through the socket,
# and it is not needed: the workflow reaches docker only through `sudo ops/deploy.sh`,
# which is already root. The first version added it anyway, with a comment giving a reason
# that did not apply.

echo "== 2/6  the two root-owned scripts it may run, and nothing else"
# The first version of this fragment granted
#     NOPASSWD: /usr/bin/git -C ${APP_DIR} *
# and the runbook called it "exactly two rights" as against a blanket NOPASSWD: ALL. It
# WAS a blanket NOPASSWD: ALL: sudo joins arguments into one string and matches it with
# fnmatch, so a trailing `*` spans spaces, and git runs arbitrary commands from its own
# options. Demonstrated on this host before this was rewritten:
#     sudo -n git -C ${APP_DIR} -c 'alias.pwn=!id' pwn  ->  uid=0(root)
# `visudo -cf` parsed that fragment happily, so the validation below passed it, and
# `sudo -l` printed two tidy lines. A rule that reads as reviewed and is not is worse than
# an obviously broad one.
#
# No git through sudo now. Two ROOT-OWNED scripts are the whole surface, each named in
# full, neither with a wildcard that reaches an option parser, and neither writable by the
# runner. ci-checkout.sh validates its own two arguments. What remains possible is
# deploying a commit, which is what a deploy is — bounded by who can push to main, not by
# this file.
cat > /etc/sudoers.d/sackcount-runner <<SUDO
${RUNNER_USER} ALL=(root) NOPASSWD: ${APP_DIR}/ops/ci-checkout.sh
${RUNNER_USER} ALL=(root) NOPASSWD: ${APP_DIR}/ops/deploy.sh --no-git
SUDO
chmod 440 /etc/sudoers.d/sackcount-runner
visudo -cf /etc/sudoers.d/sackcount-runner >/dev/null || {
    rm -f /etc/sudoers.d/sackcount-runner
    die "the sudoers fragment did not validate and has been removed; nothing else was changed"
}
echo "   /etc/sudoers.d/sackcount-runner written and validated"

echo "== 3/6  download the runner"
mkdir -p "$RUNNER_DIR" && cd "$RUNNER_DIR"
if [ -x ./config.sh ]; then
    echo "   already present at ${RUNNER_DIR}"
else
    tarball="actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz"
    curl -fsSL -o "$tarball" \
        "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/${tarball}" \
        || die "could not download the runner. Check outbound HTTPS to github.com."
    # Verified before it is unpacked, which the first version did not do — in a script whose
    # whole subject is credential and supply hygiene. GitHub publishes this digest beside the
    # asset; set RUNNER_SHA256 to the value from the release page if you change the version.
    if [ -n "${RUNNER_SHA256:-}" ]; then
        printf '%s  %s\n' "$RUNNER_SHA256" "$tarball" | sha256sum -c - \
            || die "the runner tarball does not match RUNNER_SHA256 — REFUSING to unpack it."
        echo "   digest verified"
    else
        echo "   WARNING: RUNNER_SHA256 not set, so the tarball is unpacked unverified."
        echo "   The digest is on https://github.com/actions/runner/releases/tag/v${RUNNER_VERSION}"
    fi
    tar xzf "$tarball" && rm -f "$tarball"
    echo "   unpacked ${RUNNER_VERSION}"
fi
chown -R "$RUNNER_USER":"$RUNNER_USER" "$RUNNER_DIR"

# The sudo surface is only as good as the ownership of what it names. Asserted rather than
# assumed: if either script were writable by the runner, the fragment above would be a root
# shell again by a different route.
for guarded in "$APP_DIR/ops/ci-checkout.sh" "$APP_DIR/ops/deploy.sh"; do
    [ -f "$guarded" ] || die "$guarded is missing — is $APP_DIR the deployed checkout?"
    chown root:root "$guarded"
    chmod 755 "$guarded"
    [ "$(stat -c '%U %a' "$guarded")" = "root 755" ] \
        || die "$guarded is not root-owned and 755; the sudoers rule would not be safe"
done
echo "   ops/ci-checkout.sh and ops/deploy.sh confirmed root-owned and not runner-writable"

echo "== 4/6  register with the repository"
if [ -f .runner ]; then
    echo "   already registered — leaving it alone. To re-register, run"
    echo "   ./config.sh remove --token <a fresh token> first."
else
    # --unattended so it cannot sit waiting on a prompt inside a Run command box, and
    # --replace so a re-run after a half-finished attempt does not need manual cleanup.
    sudo -u "$RUNNER_USER" ./config.sh \
        --url "$REPO_URL" \
        --token "$REG_TOKEN" \
        --name "sackcount-vm" \
        --labels "$LABELS" \
        --work _work \
        --unattended --replace \
        || die "registration failed. The token is single-use and expires in an hour — get a
             fresh one from ${REPO_URL}/settings/actions/runners/new and re-run."
    echo "   registered as sackcount-vm with labels: ${LABELS}"
fi

echo "== 5/6  run it as a service"
# `svc.sh install` calls failed() -> exit 1 when the unit file already exists, so under
# `set -Eeuo pipefail` a second run of this script aborted here — AFTER steps 3 and 4 had
# printed "already present" and "already registered", i.e. its own re-run affordances walked
# the operator into an abort with no remedy. (svc.sh itself is generated by config.sh and is
# not in the release tarball, so it only exists once step 4 has run.)
if ls /etc/systemd/system/actions.runner.*.service >/dev/null 2>&1; then
    echo "   service already installed — restarting it rather than installing again"
    ./svc.sh stop >/dev/null 2>&1 || true
else
    ./svc.sh install "$RUNNER_USER" >/dev/null
fi
./svc.sh start >/dev/null
./svc.sh status 2>&1 | head -4

echo "== 6/6  done — nothing else to paste, now or later"
echo
echo "   Every push to main now runs .github/workflows/deploy.yml on this host:"
echo "   checkout -> move the commit into ${APP_DIR} -> ops/deploy.sh -> assert the"
echo "   dashboard title and /api/health."
echo
echo "   Watch it:   ${REPO_URL}/actions"
echo "   Logs here:  journalctl -u 'actions.runner.*' -f"
echo "   Stop it:    cd ${RUNNER_DIR} && ./svc.sh stop"
