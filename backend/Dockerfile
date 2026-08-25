FROM python:3.11-slim

# ffmpeg/ffprobe: RTSP + file decode, clip cutting, upload validation (TDD §2).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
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
# Install the app with the ONNX Runtime inference path — the trained V1 sack detector,
# run by onnxruntime. That is the whole inference stack: the counting model is the
# committed `.onnx`, bind-mounted from the host's ./models (see docker-compose), so no
# model weights are baked into the image.
#
# No torch, no ultralytics, no CLIP, no git: those were the dependencies of the V2 (YOLOE)
# open-vocabulary primary, removed entirely with V2 (SAC-115). The image no longer builds any
# torch wheel, so the CUDA-vs-CPU torch build-arg that used to live here is gone with it.
# (The training pipeline still uses torch/ultralytics, but it runs on a workstation, not in
# this runtime image; docker-compose.gpu.yml still reserves the on-site GPU and the CPU-only
# onnxruntime wheel simply does not use it, which is harmless.)
RUN pip install --no-cache-dir ".[onnx]"

USER sackcount
