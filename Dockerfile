# Self-hosted Salieri (docs/self-hosted.md). Build: docker compose build
FROM python:3.13-slim

# ffmpeg for MP3 encoding; FluidSynth for the expanded instrument bank.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libfluidsynth3 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# uv (pinned by the project's lockfile workflow)
COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY salieri ./salieri
COPY scripts ./scripts
RUN uv sync --frozen --no-dev

# Samples are fetched on first start into a volume (SHA256-verified), not baked into the image.
COPY docker/entrypoint.sh /usr/local/bin/salieri-entrypoint
RUN chmod +x /usr/local/bin/salieri-entrypoint

ENV SALIERI_HOST=0.0.0.0 SALIERI_PORT=8790
EXPOSE 8790
ENTRYPOINT ["salieri-entrypoint"]
CMD ["uv", "run", "--no-sync", "salieri-dev"]
