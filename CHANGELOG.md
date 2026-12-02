# Changelog

All notable changes to this project will be documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- **Images are published only from `main` and version tags.** CI used to build,
  smoke-test and push an image for every push to any branch, tagged with the
  branch name and `sha-<commit>`. Now `main` publishes `latest`, a `vX.Y.Z` tag
  publishes `X.Y.Z` and `X.Y`, and other branches run the tests through their
  pull request (or on `develop`) and publish nothing. A version tag no longer
  moves `latest`, and images are pushed without a provenance attestation, so a
  publish adds one package version instead of three. Pin deployments to
  `X.Y.Z` or a digest.

## [0.2.0] — 2026-12-02

The service release that git-metadata-extractor `4.0.0` pairs with. GME no
longer installs this package: it calls this service over authenticated HTTP
(`SOURCES_API_URL` + `SOURCES_API_TOKEN` on the extractor, `API_TOKEN` here),
and only this service mounts the index volume. Keep one worker.

### Added

- **Extractor operations over HTTP.** `/v2/retrieval/*` serves per-provider
  search and hydration with their lineage, and `/v2/extractor/*` the bounded
  source facts GME used to compute in-process: `category-ancestors`,
  `infoscience-acronym`, `zenodo-community`, `epfl-concepts`, `epfl-related`,
  and opt-in `ensure-indexed` jobs (202), which share locks with the GitHub
  ingest jobs. Successful responses name the running service build for
  extraction provenance. (`3b66de7`)
- **Read-only MCP at `/mcp/`** on the same port, process and bearer token, with
  the source retrieval and lookup tools (FastMCP 2.13.0.2). (`5fa6b0a`)
- **Read-only Rete snapshot retrieval.** `GET /v2/snapshots/manifest` and
  `POST /v2/snapshots/{provider}/{method}` read the Rete files listed in
  `config/snapshots.yaml` (`SNAPSHOT_REGISTRY_PATH` for another registry). They
  never ingest, start a Rete server or fall back to live providers. The image
  ships the Rete CLI. (`12246f6`)
- **Scholarly snapshot catalog with upstream lineage.**
  `/v2/scholar-snapshots/list`, `/inspect`, `/search` and `/query`, also over
  MCP, cover the imported inventory in `config/scholar-snapshots.json` (31
  dataset groups, 120 Rete files; `SOURCES_SCHOLAR_CATALOG` overrides it).
  Query results carry both the Rete file identity and the upstream export
  metadata. (`95d31a4`)
- **Bounded snapshot queries.** Each SPARQL query is parsed and checked before
  it runs, with a memory budget (`RETE_QUERY_BUDGET_MB`). Identical concurrent
  queries share one cached execution. (`a00bb3d`)

### Changed

- **Concurrent reads stay off the event loop.** Qdrant collection checks run
  in worker threads, and cached retrieval providers reuse the RCP embedding and
  reranking connection pools. (`a812bb2`)
- **Infoscience concurrency** is tuned from live benchmark evidence. (`5b5a68d`)
- **New dependencies:** `fastmcp==2.13.0.2` and `rdflib>=6.3.2,<8`. rdflib is
  used only for the SPARQL parser; the range admits the extractor's pinned
  `rdflib==6.3.2`, so both packages install into GME's contract-test
  environment. (`95d31a4`, `e5c6ae9`)
- Docs: Zenodo community bootstrap and its bounded coverage (`0de3862`); the
  agent guide is refreshed (`ffe9be3`).

### Fixed

- **GitHub dependents pages parse again.** The parser asked BeautifulSoup for
  `lxml`, which was never installed, so every call raised `FeatureNotFound`;
  it now uses the standard library's `html.parser`. (`dc094c3`)
- **The CI lint gate is green**, so the test suite and image jobs run on this
  release again. (`8e8e686`)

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
