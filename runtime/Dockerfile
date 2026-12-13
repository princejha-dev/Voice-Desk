# syntax=docker/dockerfile:1
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app

WORKDIR /app

# Install system dependencies required by audio/LiveKit plugins
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libsndfile1 \
    ffmpeg \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create non-privileged user required by LiveKit Cloud builds
ARG UID=10001
RUN adduser \
    --disabled-password \
    --gecos "" \
    --home "/app" \
    --shell "/sbin/nologin" \
    --uid "${UID}" \
    appuser

# Install runtime dependencies first for Docker layer caching
COPY requirements.txt ./runtime/requirements.txt
RUN pip install --no-cache-dir -r runtime/requirements.txt

# Copy runtime package contents into /app/runtime
COPY --chown=appuser:appuser . ./runtime/

USER appuser

# Pre-download any plugin assets if applicable
RUN python runtime/entrypoint.py download-files || true

CMD ["python", "runtime/entrypoint.py", "start"]
