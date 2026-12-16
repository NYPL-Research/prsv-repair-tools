# One image for the whole repair-tools package. Every Poetry script is on
# PATH, so the tool to run is the first argument:
#   docker run --rm -v /mnt/storage:/data repair-tools:0.1.0 join_audio -p /data/<pkg>

# ---- build stage: resolve deps from poetry.lock ----
FROM python:3.12.8-slim-bookworm AS build
ENV POETRY_VERSION=2.5.1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=true
RUN pip install --no-cache-dir "poetry==$POETRY_VERSION"
WORKDIR /app
COPY pyproject.toml poetry.lock README.md ./
RUN poetry install --only main --no-root
COPY repair_tools ./repair_tools
RUN poetry install --only main

# ---- runtime stage ----
FROM python:3.12.8-slim-bookworm
# ffmpeg/ffprobe: join_audio and other media tools read and write through them
# rsync: move_dd_collection copies bags with it
# flac: transcode_media encodes WAV to FLAC with the reference encoder
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg rsync flac \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TZ=America/New_York
# Run as nobody:nogroup (65534) to match the NFS share's existing ownership
# (squashed). Override with --user UID:GID if the share moves to a service account.
USER 65534:65534
WORKDIR /data
CMD ["join_audio", "--help"]
