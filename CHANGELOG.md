# Changelog

All notable changes to this project will be documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- **Non-locked installs produced an unimportable `pydantic_ai`.**
  `pydantic-ai-slim` declares `opentelemetry-api>=1.28.0` with no ceiling but
  imports `opentelemetry._events`, which OpenTelemetry removed in 1.44.0
  (1.43.0 still has it), so a fresh resolve installed a combination where
  `import pydantic_ai` raised `ModuleNotFoundError`. `uv.lock` happened to pin
  1.42.1, so CI and locked installs never hit it — only paths that resolve
  afresh did: the devcontainer's `postCreateCommand`, and `pip install` of this
  package, which is how GME consumes it. Constrained to
  `opentelemetry-api<1.44` in `[project].dependencies` so consumers inherit it;
  drop once pydantic-ai stops importing the private module.

### Changed

- The devcontainer provisions with `uv sync --frozen --extra dev` — the command
  CI runs — instead of resolving afresh with `uv pip install -e .[dev]`, so the
  dev environment and CI can no longer drift apart on a resolution.

### Added

- **Remote `.rete` RDF graph query surface** — read-only SPARQL against
  immutable remote graphs over HTTP range reads. No download, no triplestore,
  no local store:
  - `open_pulse_sources/index/_rete/` — hand-editable catalog loader, cached
    graph handles, and cost-guarded query execution. Registers no federated
    adapter and writes nothing.
  - `config/rete/catalog.json` — 26 datasets: 10 mirroring existing indices
    (ROR, ORCID, Zenodo, Infoscience, ETHZ RC, HuggingFace, SWISSUbase, EPFL
    Graph, …), 9 covering new ground (Crossref-adjacent SSH/CS/funding
    catalogues, `wikidata-ontology` for `op:discipline` QIDs), the
    Crossref/DataCite/OpenCitations citation backbone, and package/activity
    graphs. Re-read on mtime change; `$RETE_CATALOG_PATH` overrides.
  - `GET /v2/rete/datasets`, `GET /v2/rete/datasets/{key}`,
    `POST /v2/rete/query`, `DELETE /v2/rete/cache` — token-gated like the rest
    of `/v2`.
  - `just rete-{datasets,describe,examples,query}` CLI.
  - Cost guard: unbounded queries against `query_cost: "high"` datasets are
    refused without `allow_full_scan`, because a `COUNT(*)` over the 17.5 GB
    ORCID graph transfers 2.55 GB in 439 s while a selective lookup on the same
    file answers in under a second. Responses report `bytes_fetched` and
    `range_requests`.
  - Docs: `docs/rete-graphs.md`. New dependency: `rete-graph>=0.3.2`.
- **MCP endpoint over the rete surface** (`index/_rete/mcp.py`, FastMCP). Four
  tools — `list_rete_datasets`, `describe_rete_dataset`,
  `rete_starter_queries`, `query_rete` — plus a `rete://catalog` resource. Two
  transports: stdio (`just rete-mcp`, for Claude Code/Desktop) and HTTP,
  mounted by the service at `/mcp`. The mount is gated by the same `API_TOKEN`
  via raw-ASGI middleware (`service/mcp_mount.py`), because a mounted sub-app
  never reaches FastAPI's dependency graph and `BaseHTTPMiddleware` would break
  MCP's streaming transport. `RETE_MCP_ENABLED=false` skips the mount; a
  missing `fastmcp` degrades to "not mounted" rather than a startup failure.
  Tool descriptions carry the cost model so an agent doesn't scan a 60 GB file.
- **DOI-seed discoverer over the citation graphs** (`index/_rete/discover.py`),
  registered with the federated discover/hydrate layer as `rete`. Sources:
  `crossref-cites`, `crossref-cited-by`, `crossref-by-issn`,
  `datacite-references`, `datacite-cited-by` — all emitting `seed_type="doi"`,
  which the existing OpenAlex/Zenodo hydrators already consume. Adds a new
  source of ingest work with no new upstream API client, key, or rate limit;
  each query binds a subject or object and carries a LIMIT, costing 0.3–1.1 s
  and 1.6–5.2 MB against 52–60 GB files. Normalises the double-prefixed DOI
  IRIs DataCite actually contains.
- **`gme discover` / `gme hydrate` / `gme discoverers`** implemented in
  `index/_federated/cli.py`. `docs/discover-hydrate.md` had documented
  `discover`/`hydrate` since the split but no driver existed, so no discoverer
  was runnable from the CLI. Also corrected that doc where it described flags
  and output shapes that were never built (`--all` → `--refresh`; discoverer
  listing lives in the new `discoverers` subcommand, not `indices`).

## [0.1.2] — 2026-07-29

Consumer note: this is the first release git-metadata-extractor pins as a
declared dependency (GME `3.0.0`, `pyproject.toml` + the `gme-sources` image
tag together). `0.1.1` and earlier return a raw 500 for missing credentials.

### Fixed

- **Missing-credential errors surface as `503`, not a raw `500`.** Search and
  ingest routes let `require_rcp()`-style `ValueError`s escape unhandled; the
  app now maps the "Missing required environment variable" family to a clean
  503 naming the variable, while other `ValueError`s keep the default 500
  shape. Found in the GME live smoke tests (GME task brief 04).

### Changed

- Line endings normalized back to LF, enforced via `.gitattributes`.
- Ruff gate is green: typing modernized, the inherited debt explicitly
  baselined rather than silently ignored.
- CI workflow header documents the quality gates that actually run.

## [0.1.1] — 2026-07-14

### Fixed

- **Wheels now ship the 26 DuckDB `schema.sql` files** (setuptools
  package-data): non-editable installs — the GME image's git install, any
  `pip install` — can bootstrap every store (verified: 31/31 via
  `bootstrap_all()` from an isolated wheel install). Previously only
  editable/source-tree installs worked. Guarded in CI by the new
  `scripts/check_wheel_assets.py` step.

### Added

- `.devcontainer/` — dev shell + `ops-qdrant-dev` + `ops-selenium-dev` on
  the shared external `dev` network.

## [0.1.0] — 2026-07-14

### Added

- **Initial extraction from the `git-metadata-extractor` monolith**
  (@ `64f1d14`, 2026-07-02; the full phase record lives in the GME
  repository — `CHANGELOG.md` + `dev/split-rag-indices/`):
  - `open_pulse_sources/index/` — every RAG source index (ingest → DuckDB →
    embed → Qdrant) plus the federated cross-index layer.
  - `open_pulse_sources/service/` — the standalone management API
    (`/v2/manifest` + `/v2/indices/*` ingest/search/stats/compact/reset),
    route-compatible with what the monolith used to serve.
  - `open_pulse_sources/common/` — shared helpers (canonicalization,
    provider cache, URL detection, ORCID stack) copied from the monolith.
  - Tests (index + service suites), index docs, config (per-index yaml +
    seed lists under `config/seeds/`), ops scripts.
  - Docker image (`tools/image/Dockerfile`) and standalone compose stack
    (`tools/deploy/docker-compose.yml`).
  - CI (`.github/workflows/ci.yml`): non-live test suite, import-closure
    guard, image build + smoke + publish to GHCR.

### Known gaps (tracked in the parent repo, `dev/split-rag-indices/`)

- `INDEX_DATA_DIR` must be set explicitly in containers; the fallback is
  package-relative. *(Config `.yaml` files are still not packaged either —
  config-ownership decision pending, task brief 08.)*
- Some `justfile` recipes inherited from the monolith target renamed
  modules (`gh-*`, `zenodo-*`).
- `V2_*` cache env-var names are inherited; rename planned before 1.0.
