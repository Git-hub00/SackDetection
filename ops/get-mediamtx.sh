#!/usr/bin/env bash
# Fetch the MediaMTX binary used by the live-stream tests into ops/bin (untracked).
#
# tests/test_live_stream_lag.py needs a REAL RTSP server. The SAC-44 defect — a live
# camera analysed from a backlog that grew without bound until the server closed the
# session — lived in the interaction between our read cadence and a real server's
# bounded per-reader queue. No fake capture can show that, so the test that catches it
# needs a server, and the binary is 30 MB and platform-specific, which is why it is
# fetched rather than committed.
#
# The version matches the one docker-compose.yml runs, so the test exercises the same
# server as production rather than a different one that happens to be newer.
set -euo pipefail

VERSION="v1.9.3"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
dest="$here/bin"

case "$(uname -m)" in
    x86_64 | amd64) arch=amd64 ;;
    aarch64 | arm64) arch=arm64 ;;
    *) echo "unsupported architecture $(uname -m)" >&2; exit 1 ;;
esac

case "$(uname -s)" in
    Linux) os=linux ;;
    Darwin) os=darwin ;;
    *) echo "unsupported OS $(uname -s)" >&2; exit 1 ;;
esac

url="https://github.com/bluenviron/mediamtx/releases/download/${VERSION}/mediamtx_${VERSION}_${os}_${arch}.tar.gz"
mkdir -p "$dest"
echo "fetching $url"
curl -fsSL "$url" | tar xz -C "$dest" mediamtx
chmod +x "$dest/mediamtx"
"$dest/mediamtx" --version 2>/dev/null || true
echo "installed $dest/mediamtx"
echo
echo "Run the live-stream tests with:"
echo "  cd backend && MEDIAMTX_BIN=$dest/mediamtx python -m pytest tests/test_live_stream_lag.py -m slow"
