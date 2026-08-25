FROM python:3.11-slim

# ffmpeg/ffprobe: RTSP + file decode, clip cutting, upload validation (TDD §2).
# git: pip needs it to install the CLIP text-prompt encoder from its git URL below.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg git \
    && rm -rf /var/lib/apt/lists/*

# Non-root service user (threat model surface 7)
RUN useradd --create-home --uid 10001 sackcount

WORKDIR /srv/backend
COPY pyproject.toml ./
COPY app ./app
# The migrations, and the ini that tells alembic where they live.
#
# Without these the image starts perfectly and `docker compose exec api alembic
# upgrade head` — step 5 of the setup guide, the step that creates every table —
# fails with "No 'script_location' key found in configuration", because alembic
# is looking for an alembic.ini that was never copied in. Nothing about the
# running stack says the database is empty, so the failure reads as a typo in the
# command rather than as a missing file in the image.
COPY alembic.ini ./
COPY alembic ./alembic
# torch/torchvision FIRST and PINNED, so Ultralytics (pulled by `[v2]`) finds them already
# satisfied and NEVER drags its own default build. Default is the CPU wheel index, because the
# default `pip install torch` pulls, on ANY Linux (both amd64 and arm64), the CUDA-13 build:
# gigabytes of NVIDIA libraries (nvidia-cuda-runtime, nvidia-cudnn-cu13, nvidia-nccl-cu13, ...)
# that the CPU-only VM and a developer Mac cannot use — and on an Apple-Silicon `docker build`
# it is that transfer that times out. The CPU index serves only CPU wheels, so CUDA cannot be
# pulled from it. Not a downgrade: CPU vs GPU changes SPEED, not results, so accuracy is
# identical (SAC-105).
#
# GPU path preserved, not removed: the on-site GPU server (docker-compose.gpu.yml) builds with
#   --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cu130
# to get the CUDA build; YoloEDetector then auto-selects the reserved GPU. Versions are pinned
# for reproducibility and to stay inside Ultralytics' tested torch range.
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir --index-url "${TORCH_INDEX_URL}" \
        torch==2.13.0 torchvision==0.28.0
# `[v2]` pulls Ultralytics for the YOLOE V2 detector (SAC-101); `[onnx]` keeps onnxruntime for
# the V1 fallback. torch/torchvision are already present (CPU, above), so this step adds no
# CUDA. The V2 weights themselves are NOT baked in — they are bind-mounted from the host's
# ./models (see docker-compose), populated by ops/get-yoloe.sh, exactly as the .onnx detectors.
RUN pip install --no-cache-dir ".[onnx,v2]"

# The CLIP text-prompt encoder, WITHOUT which V2 never runs (SAC-111). YOLOE turns a prompt
# ("sack") into a vector with a CLIP text model, and Ultralytics imports `clip` lazily. When it
# is missing, Ultralytics tries to `pip install git+https://github.com/ultralytics/CLIP.git` AT
# RUNTIME — which needs git AND network, neither of which a deployed/air-gapped worker has, so
# `set_classes` raises `ModuleNotFoundError: No module named 'clip'`, `build_counting_detector`
# catches it, and every worker silently falls back to the V1 ONNX detector (health then reports
# `model_fallback_active: true`). The `[v2]` extra above installs only ultralytics, so clip was
# never present. Installing it HERE, at build time, is the fix: V2 loads with no network at
# runtime. Pinned to a commit for a reproducible image, exactly the fork Ultralytics itself
# requests. (Only the `clip` PACKAGE was missing — the MobileCLIP torchscript weight
# `mobileclip2_b.ts` is a separate file fetched by ops/get-yoloe.sh and symlinked by
# ensure_text_encoder_local; this checkpoint's text model needs the `clip` module to tokenise,
# not the separate `mobileclip` package.)
RUN pip install --no-cache-dir \
    "git+https://github.com/ultralytics/CLIP.git@68dce32140994dfcb645a1320c4ebdc034fc19fd"

# A writable spot for Ultralytics' runtime scratch (its config + the MobileCLIP text encoder
# symlink the V2 detector places so set_classes never reaches the network). The models bind
# mount is read-only, and $HOME/.config/Ultralytics must be writable by the service user.
ENV YOLO_CONFIG_DIR=/tmp/ultralytics
RUN mkdir -p /srv/backend/weights /tmp/ultralytics \
    && chown -R 10001:10001 /srv/backend/weights /tmp/ultralytics

USER sackcount
