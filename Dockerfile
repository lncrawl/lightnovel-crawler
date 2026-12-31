FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

RUN apt-get update -yq && \
    apt-get install -yq --no-install-recommends \
    build-essential \
    git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra lsp

#------------------------------------------------
# Runtime
#------------------------------------------------
FROM python:3.14-slim-trixie

RUN apt-get update -yq && \
    apt-get install -yq --no-install-recommends ca-certificates tini libjemalloc2 && \
    apt-get autoremove -yq && \
    rm -rf /var/lib/apt/lists/*

# Gives memory back after a big job with libjemalloc
RUN ln -s /usr/lib/*-linux-gnu/libjemalloc.so.2 /usr/local/lib/libjemalloc.so.2
ENV LD_PRELOAD=/usr/local/lib/libjemalloc.so.2 \
    MALLOC_CONF=background_thread:true \
    PYTHONMALLOC=malloc \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    LNCRAWL_DATA_PATH=/data \
    TZ=UTC

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv

COPY pyproject.toml uv.lock ./
COPY lncrawl ./lncrawl

ENTRYPOINT ["/usr/bin/tini", "--", "/app/.venv/bin/python", "-m", "lncrawl"]
