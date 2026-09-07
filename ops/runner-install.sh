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
# token. It is single-use and expires in one hour; it registers a runner and can do nothing
# else. It is NOT stored anywhere by this script and is not the runner's durable credential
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
             It is single-use and expires in an hour; nothing stores it."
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
# docker, because ops/deploy.sh is docker compose after its preflight.
getent group docker >/dev/null 2>&1 && usermod -aG docker "$RUNNER_USER"

echo "== 2/6  the two commands it may run as root, and no others"
# Scoped deliberately. NOPASSWD on everything would make a workflow file a root shell on
# the production host, and a workflow file is editable by anyone who can push.
cat > /etc/sudoers.d/sackcount-runner <<SUDO
${RUNNER_USER} ALL=(root) NOPASSWD: ${APP_DIR}/ops/deploy.sh
${RUNNER_USER} ALL=(root) NOPASSWD: /usr/bin/git -C ${APP_DIR} *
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
    tar xzf "$tarball" && rm -f "$tarball"
    echo "   unpacked ${RUNNER_VERSION}"
fi
chown -R "$RUNNER_USER":"$RUNNER_USER" "$RUNNER_DIR"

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
./svc.sh install "$RUNNER_USER" >/dev/null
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
