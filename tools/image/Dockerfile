FROM ghcr.io/astral-sh/uv:python3.12-bookworm

# Read-only snapshot queries; no Python/Rust dependency enters extraction clients.
COPY --from=ghcr.io/caviri/rete-cli:0.7.10 /usr/local/bin/rete /usr/local/bin/rete

ENV LC_ALL=C.UTF-8
ENV LANG=C.UTF-8

RUN useradd -ms /bin/bash -u 1000 non-root-user

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
# Cache the locked dependencies independently of frequent source-code edits.
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv sync --frozen --no-dev --no-install-project
COPY open_pulse_sources ./open_pulse_sources
# Deployment parameters: per-index yaml (config/index/) + seed identifier
# lists (config/seeds/, override with SEEDS_DIR). load_config() resolves
# yaml CWD-relative; deploy-specific values (Qdrant URL, tokens, scope)
# stay env-overridable.
COPY config ./config
# Operational scripts (reingest_indices.py, migrate_monolith_to_split.py, …).
COPY scripts ./scripts
# Use the tested dependency graph; unrestricted DuckDB upgrades can change SQL.
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv sync --frozen --no-dev --no-editable
ENV PATH="/app/.venv/bin:$PATH"

# Only this service opens the index DuckDB stores. Extraction clients use HTTP;
# do not mount these stores into their application containers.
RUN mkdir -p /app/data /app/.cache && chown non-root-user:non-root-user /app/data /app/.cache

USER non-root-user

ENV PYTHONPATH=/app
ENV WORKERS=1

EXPOSE 8080

# The index management API: /v2/manifest + /v2/indices/* (ingest / search /
# stats / compact / reset). /health is open; everything else needs API_TOKEN.
ENTRYPOINT ["sh", "-c", "uvicorn open_pulse_sources.service.app:app --host 0.0.0.0 --port 8080 --workers ${WORKERS}"]
