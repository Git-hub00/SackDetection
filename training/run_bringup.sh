#!/usr/bin/env bash
# Train the bring-up detector, resuming automatically if a previous run was cut off.
#
#   training/run_bringup.sh [epochs]
#
# CPU training takes hours, and a host that reboots, an OOM, or a container being
# reclaimed part-way through is normal rather than exceptional. Ultralytics writes
# `last.pt` after every epoch, so this script starts from that checkpoint whenever
# one exists and from the pretrained weights otherwise. Re-running it after any
# interruption is therefore always the right move and never loses completed epochs.
#
# It does NOT certify anything. `training/evaluate.py` decides whether a model
# clears NFR-204, and it refuses to certify synthetic data however good the numbers.
set -euo pipefail

cd "$(dirname "$0")/.."

EPOCHS="${1:-18}"
DATA="${DATA:-training/dataset/synth/data.yaml}"
RUN_DIR="training/runs/sack-detector"
LAST="$RUN_DIR/weights/last.pt"
LOG="training/runs/train.log"

mkdir -p "$RUN_DIR" training/artifacts

if [[ -f "$LAST" ]]; then
  START="$LAST"
  echo "resuming from $LAST ($EPOCHS more epochs)"
else
  START="${WEIGHTS:-yolo11n.pt}"
  echo "starting from $START ($EPOCHS epochs)"
fi

# setsid so the run survives the shell that launched it.
setsid nohup python3 training/finetune.py \
  --data "$DATA" \
  --weights "$START" \
  --epochs "$EPOCHS" \
  --imgsz "${IMGSZ:-512}" \
  --batch "${BATCH:-16}" \
  --workers "${WORKERS:-4}" \
  --project training/runs \
  --name sack-detector \
  >>"$LOG" 2>&1 &

echo "pid $! · log $LOG"
echo "progress:  tr '\\r' '\\n' < $LOG | grep -E 'all +[0-9]+' | tail"
