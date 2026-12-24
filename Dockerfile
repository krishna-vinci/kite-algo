# ── Stage 1: Build ────────────────────────────────────────────
FROM python:3.14-slim AS builder

WORKDIR /app

# Build dependencies needed to compile numpy/numba/psycopg2 wheels
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt backend/constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

# Go owns the feed. Defer the Python SDK's optional ticker stack in this image.
COPY scripts/lazy_kite_ticker.py ./
RUN python lazy_kite_ticker.py

# ── Stage 2: Runtime ──────────────────────────────────────────
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Runtime system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    gdb \
    poppler-utils \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.14/site-packages /usr/local/lib/python3.14/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application code
COPY backend/ /app/backend/
COPY examples/hosted_platform/options_ready_made.py examples/hosted_platform/options_ready_made.schema.json /app/examples/hosted_platform/
COPY fundamentals/ /app/fundamentals/
# Indicator compute imports the SDK's TechnicalAnalysis directly
COPY sdk/python/kite_algo_worker/ /app/kite_algo_worker/

EXPOSE 8777

CMD ["sh", "-c", "alembic -c /app/backend/alembic.ini upgrade head && uvicorn backend.main:app --host 0.0.0.0 --port 8777"]
