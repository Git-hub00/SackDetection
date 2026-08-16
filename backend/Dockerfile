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
RUN pip install --no-cache-dir ".[onnx]"

USER sackcount
