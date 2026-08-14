FROM python:3.11-slim

# ffmpeg/ffprobe: RTSP + file decode, clip cutting, upload validation (TDD §2)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Non-root service user (threat model surface 7)
RUN useradd --create-home --uid 10001 sackcount

WORKDIR /srv/backend
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir ".[onnx]"

USER sackcount
