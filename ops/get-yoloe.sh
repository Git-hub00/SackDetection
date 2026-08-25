#!/usr/bin/env bash
# Fetch the YOLOE V2 weights and its MobileCLIP text encoder into models/.
#
# WHY THIS SCRIPT EXISTS
#   The V2 primary is `models/yoloe-26m-seg.pt` (68 MB, SAC-113); the former primary
#   `models/yoloe-26x-seg.pt` (164 MB) is kept so a revert is a one-line config change. Both
#   need a text encoder `models/mobileclip2_b.ts` (243 MB) to turn prompts like "sack" into
#   vectors.
#   Both are far over GitHub's 100 MB per-file limit, so — unlike the .onnx detectors,
#   which ARE committed — these two are NOT in git (see .gitignore). A fresh clone has
#   neither; this script downloads them from the official Ultralytics release assets so a
#   fresh checkout can run V2. The backend Docker image runs it at build time.
#
#   Ultralytics' OWN downloader (attempt_download_asset) is used by set_classes() at first
#   run, but it does not honour the outbound proxy some deployments sit behind, so it can
#   silently fail and leave the app falling back to V1. Fetching the files here with curl —
#   which does honour the proxy — and placing mobileclip2_b.ts where ultralytics resolves
#   it (the model dir) means set_classes() finds it locally and never reaches for the network.
#
# WHAT IS VERIFIED
#   Each file is checked to be a real archive (both are ZIP-format: the .pt is a torch
#   archive, the .ts a TorchScript archive — both start with the ZIP magic "PK\x03\x04")
#   and not an HTML error page, and to be over a sane minimum size. A file that is already
#   present and valid is left alone, so re-running is cheap and safe.
#
#   NOT verified here: that the checkpoint is the exact official build byte-for-byte — there
#   is no published checksum in the release to compare against. The URL is the official
#   Ultralytics assets release and the archive is structurally validated; that is the
#   guarantee this script can honestly make.

set -euo pipefail

# The official Ultralytics release the YOLOE-26 family ships in (docs: 8.4.0+).
BASE="https://github.com/ultralytics/assets/releases/download/v8.4.0"
MODELS_DIR="${MODELS_DIR:-$(cd "$(dirname "$0")/.." && pwd)/models}"

# name | minimum bytes we will accept as "not a stub / error page"
FILES=(
  # SAC-113: 26m is the ACTIVE V2 primary (config/config.yaml points here). 26x is KEPT so
  # a revert is a one-line config change, not a re-download. 26m is ~68 MB, so its accept
  # floor is lower than 26x's 100 MB.
  "yoloe-26m-seg.pt|50000000"
  "yoloe-26x-seg.pt|100000000"
  "mobileclip2_b.ts|100000000"
)

mkdir -p "$MODELS_DIR"

is_zip_archive() {
  # torch .pt and torchscript .ts are both ZIP archives: first four bytes are "PK\x03\x04".
  local magic
  magic="$(od -A n -t x1 -N 4 "$1" 2>/dev/null | tr -d ' \n')"
  [ "$magic" = "504b0304" ]
}

valid_file() {
  local path="$1" min="$2"
  [ -f "$path" ] || return 1
  local size
  size="$(wc -c <"$path" | tr -d ' ')"
  [ "$size" -ge "$min" ] || return 1
  is_zip_archive "$path" || return 1
  return 0
}

for entry in "${FILES[@]}"; do
  name="${entry%%|*}"
  min="${entry##*|}"
  dest="$MODELS_DIR/$name"

  if valid_file "$dest" "$min"; then
    echo "ok    $name already present and valid ($(wc -c <"$dest" | tr -d ' ') bytes)"
    continue
  fi

  echo "get   $name  <-  $BASE/$name"
  tmp="$dest.part"
  # -f: fail on HTTP errors rather than saving the error body; -L: follow redirects.
  curl -fL --connect-timeout 20 --max-time 900 "$BASE/$name" -o "$tmp"

  if ! valid_file "$tmp" "$min"; then
    echo "FAIL  $name downloaded but did not validate (size/magic). First bytes:" >&2
    od -A n -t x1 -N 16 "$tmp" >&2 || true
    rm -f "$tmp"
    echo "      The V2 model could not be fetched. The app will run on the V1 fallback." >&2
    exit 1
  fi
  mv -f "$tmp" "$dest"
  echo "done  $name  ($(wc -c <"$dest" | tr -d ' ') bytes)"
done

echo "YOLOE V2 weights are in $MODELS_DIR:"
ls -lh "$MODELS_DIR/yoloe-26m-seg.pt" "$MODELS_DIR/yoloe-26x-seg.pt" "$MODELS_DIR/mobileclip2_b.ts"
