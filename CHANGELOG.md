# Changelog

All notable changes to this project will be documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.4.0] — 2026-12-04

Fills the EPFL Graph disciplines index without the EPFL network. The new
`ingest-rete` command loads the categories from the published `epfl-graph`
`.rete`, so a deployment outside EPFL no longer keeps an empty index, which
gave git-metadata-extractor no discipline for any repository. The HTTP API is
unchanged; git-metadata-extractor `4.3.0` pairs with this release. Existing
deployments should run `ingest-rete`, `enrich-wikidata`, `enrich-wikipedia`
and `embed` once if their index is empty.

### Added

- **The EPFL Graph index fills from the published `.rete`**
  (`python -m open_pulse_sources.index.epfl_graph ingest-rete`, `just
  epfl-graph-ingest-rete`). `ingest` walks graphai, which answers only inside
  the EPFL network, so a deployment outside it had an empty index and
  git-metadata-extractor found no discipline for any repository. The new
  command reads the 2,226 categories of the rete catalog's `epfl-graph` file
  (EPFL GraphOntology v1.0.1) by byte range, with the same slugs, depths,
  parents and reference pages, and needs no credentials; `--url` takes
  another file or a local path. Run `enrich-wikidata`, `enrich-wikipedia`
  and `embed` after it, as after `ingest`. Measured on 2026-12-03: 2,226
  categories, 2,225 Wikidata QIDs, 1,638 Wikipedia extracts and 2,179
  embedded points in about 3.5 minutes; on 27 repositories, the number with
  a discipline went from 0 to 14. Each category keeps one anchor concept,
  where graphai gives up to twelve.
- **`just epfl-graph-enrich-wikidata` and `just epfl-graph-enrich-wikipedia`**,
  which the EPFL Graph guide already named.

## [0.3.0] — 2026-12-02

The service release that git-metadata-extractor `4.1.0` pairs with. It adds a
read-only SPARQL surface over remote `.rete` graphs (`/v2/rete/*`, and four
tools on the existing read-only `/mcp/`), a DOI-seed discoverer over the
citation graphs, and `/v2/feedback`. It also moves to Rete 0.7.10 and to the
files the hosts serve today. Nothing in the HTTP API is removed; scholar
inventory file IDs follow the renamed files. Deployments that keep feedback
should set `FEEDBACK_DIR` to a durable path.

### Added

- **Remote `.rete` RDF graph query surface** — read-only SPARQL against
  immutable remote graphs over HTTP range reads. No download, no triplestore,
  no local store:
  - `open_pulse_sources/index/_rete/` — hand-editable catalog loader, cached
    graph handles, and cost-guarded query execution. Registers no federated
    adapter and writes nothing.
  - `config/rete/catalog.json` — 27 datasets: 10 mirroring existing indices
    (ROR, ORCID, Zenodo, Infoscience, ETHZ RC, HuggingFace, SWISSUbase, EPFL
    Graph, …), 9 covering new ground (Crossref-adjacent SSH/CS/funding
    catalogues, `wikidata-ontology` for `op:discipline` QIDs), the
    Crossref/DataCite/OpenCitations citation backbone, and package/activity
    graphs. Each entry pins one dated file on the host, with its size and
    quad count. Re-read on mtime change; `$RETE_CATALOG_PATH` overrides.
  - `GET /v2/rete/datasets`, `GET /v2/rete/datasets/{key}`,
    `POST /v2/rete/query`, `DELETE /v2/rete/cache` — token-gated like the rest
    of `/v2`.
  - `just rete-{datasets,describe,examples,query}` CLI.
  - Cost guard: unbounded queries against `query_cost: "high"` datasets are
    refused without `allow_full_scan`, because a `COUNT(*)` over the 17.5 GB
    ORCID graph transfers 2.55 GB in 439 s while a selective lookup on the same
    file answers in under a second. Responses report `bytes_fetched` and
    `range_requests`.
  - Docs: `docs/rete-graphs.md`. New dependency: `rete-graph>=0.7.10`: the
    catalog's files are format `0x08`, which readers before 0.7.0 cannot
    open.

- **The `.rete` tools on the read-only MCP.** `list_rete_datasets`,
  `describe_rete_dataset`, `rete_starter_queries` and `query_rete` join the
  service's read-only MCP at `/mcp/` (`mcp_server/rete.py`), behind its bearer
  token, and run as a stdio server with a `rete://catalog` resource
  (`just rete-mcp`, `index/_rete/mcp.py`) for local clients. Both call the same
  functions, return errors as data an agent can act on, and describe the cost
  model so an agent does not scan a 60 GB file.

- **Agent feedback.** `POST /v2/feedback` and `GET /v2/feedback` store and list
  reports on bad definitions, results or data quality, one append-only JSON file
  per report under `$FEEDBACK_DIR`. The default is the system temp directory;
  set a durable path in deployments.

- **DOI-seed discoverer over the citation graphs** (`index/_rete/discover.py`),
  registered with the federated discover/hydrate layer as `rete`. Sources:
  `crossref-cites` and `crossref-cited-by` (over `crossref-citations`),
  `crossref-by-issn`, `datacite-references`, `datacite-cited-by` — all emitting `seed_type="doi"`,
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

### Changed

- **Rete 0.7.10 throughout.** The service image's CLI moves from
  `rete-cli:0.7.5` to `rete-cli:0.7.10`, and the `rete-graph` floor to
  `>=0.7.10`. Every command and flag the snapshot and scholar tools call is
  unchanged; the tests that need the pinned binary pass against it.
- **The remote catalog reads the format `0x08` files.** `crossref`,
  `datacite` and `opencitations` point at `crossref-2026-03.rete`,
  `datacite-2023-2025.rete` and `opencitations-meta-v9.2.1.rete`: the same
  statements as the files they replace, re-encoded with full Dataset Cards,
  so every catalog entry now ships predicate/class inventories and starter
  queries. The live checks run about five times faster against them.

- **Images are published only from `main` and version tags.** CI used to build,
  smoke-test and push an image for every push to any branch, tagged with the
  branch name and `sha-<commit>`. Now `main` publishes `latest`, a `vX.Y.Z` tag
  publishes `X.Y.Z` and `X.Y`, and other branches run the tests through their
  pull request (or on `develop`) and publish nothing. A version tag no longer
  moves `latest`, and images are pushed without a provenance attestation, so a
  publish adds one package version instead of three. Pin deployments to
  `X.Y.Z` or a digest.

- The devcontainer provisions with `uv sync --frozen --extra dev` — the command
  CI runs — instead of resolving afresh with `uv pip install -e .[dev]`, so the
  dev environment and CI can no longer drift apart on a resolution.

### Fixed

- **The scholar snapshot inventory points at files that exist.** The
  2026-11-16 listing named 120 files; since then the mirrors moved to dated
  or versioned names (`orcid-2025-10-01.rete`, `epfl-graph-v1.0.1.rete`,
  `crossref-citations-2026-03.rete`) and dropped the undated aliases and the
  Hugging Face-only copies, so the scholar catalog tools offered files that
  answered 404. `config/scholar-snapshots.json` is re-imported from the
  2026-12-02 listing (82 files in the same 31 groups, every URL checked), and
  the upstream evidence of the three renamed files follows them.

- **Non-locked installs produced an unimportable `pydantic_ai`.**
  `pydantic-ai-slim` declares `opentelemetry-api>=1.28.0` with no ceiling but
  imports `opentelemetry._events`, which OpenTelemetry removed in 1.44.0
  (1.43.0 still has it), so a fresh resolve installed a combination where
  `import pydantic_ai` raised `ModuleNotFoundError`. `uv.lock` happened to pin
  1.42.1, so CI and locked installs never hit it — only paths that resolve
  afresh did: the devcontainer's `postCreateCommand` and any `pip install` of
  this package. Constrained to
  `opentelemetry-api<1.44` in `[project].dependencies` so consumers inherit it;
  drop once pydantic-ai stops importing the private module.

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
