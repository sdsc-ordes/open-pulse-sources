# Agent Operating Guide for open-pulse-sources

Operating contract for autonomous and semi-autonomous coding agents working
in this repository. Goal: safe, reproducible contributions with minimal
human back-and-forth.

## Workspace and branches

`AGENTS.md` is the agent guide; do not maintain tool-specific instruction copies.
This independent repository lives at `dev/open-pulse-sources` inside GME for
local development. Both checkouts use `feat/2026-11-refactor`, but their histories
and commits remain separate. The older `feat/extractor-service-boundary` branch
is a retained reference, not the current working branch.

Keep work local unless publication is explicitly requested. GME records the
tested sources commit/version in `config/services/sources.lock.json`. After
committing here, deliberately update that parent lock and run its pairing checks;
documentation-only commits also change the revision verified by setup. Never
copy this repository's code back into GME or add it to the parent's Git index.

From GME, `just sources-setup` fetches/verifies the pinned checkout,
`just sources-check` validates it offline, and `just sources-smoke` exercises
the built images over HTTP with temporary stores. Remote CI requires the pinned
commit to be published first; local setup does not push or publish anything.

## What this repo is

The **RAG source-index layer** of the Open Pulse ecosystem: ingest → DuckDB
→ embed → Qdrant pipelines for ~30 scholarly/code sources, a federated
cross-index search layer, and a FastAPI **retrieval and management API**
(`/v2/manifest`, `/v2/indices/*`, `/v2/retrieval/*`, `/v2/extractor/*`). It was split out of the
`git-metadata-extractor` (GME) monolith (2026-07-02, extracted at GME
commit `64f1d14`). The split record and its hardening backlog live in the
GME repository (`CHANGELOG.md` + `dev/split-rag-indices/`); skim them
before making structural changes here.

GME now consumes this repository as an HTTP service. It no longer installs
this package or opens index files. The local independent checkout may live at
`dev/open-pulse-sources` inside GME, ignored by the parent Git repository.
Keep commits and environments separate.

## Code map

```
open_pulse_sources/
  index/
    <name>/                    one package per index. Typical anatomy:
      config.py                yaml loader (config/index/<name>.yaml) + env overrides
      paths.py                 store paths under <INDEX_DATA_DIR>/<name>/
      ingest/                  upstream-API client + ingest pipeline
      storage/duckdb_store.py  canonical records + chunks ledger (+ schema.sql)
      embed/pipeline.py        chunk + RCP-embed + Qdrant upsert; collection names
      retrieval/               semantic search (vector + RCP rerank) + SQL reads
      _federated.py            adapter registration for the federated layer
    _federated/                cross-index search/entity/manifest/bootstrap
    _rcp/                      shared RCP embed/rerank clients
    _rete/                     remote .rete RDF graphs: catalog loader + guarded
                               SPARQL over HTTP range reads. Read-only, remote-only,
                               no store, no search adapter. Also ships a stdio
                               MCP server (mcp.py; its tools are also on /mcp/)
                               and a DOI-seed discoverer (discover.py,
                               registered as "rete").
    _shared/                   small shared helpers (doi, …)
    _snapshot.py               atomic .ro.duckdb snapshot publication
    _github_accounts_base/, _gitlab_base/, _huggingface_base/   family bases
  service/
    app.py                     FastAPI entrypoint (uvicorn …service.app:app, :8080)
    api.py                     /v2/manifest + /v2/indices/* routes (verbatim from GME)
                               plus /v2/rete/* (remote graph query surface)
    feedback.py                agent-submitted reports (definitions/bugs/data quality)
                               stored as append-only JSON under $FEEDBACK_DIR
    auth.py                    bearer API_TOKEN, fails closed
    api_models.py              request/response contracts (batch + query caps)
    retrieval.py               bounded provider search/hydration/lineage operations
    extractor.py               source facts and opt-in ensure-indexed submission
    snapshots.py               authenticated local Rete queries and observed identity
    snapshot_search.py         substring candidate selection + bounded hydration
    snapshot_runtime.py        shared execution, cache, queue limits and cancellation
    extractor_*.py             lookup, concept and indexing-job implementations
    indices/                   per-index ingest/search runners, job store, stats,
                               compact, reset
  retrieval/                   migrated retrieval providers, query embedding,
                               filtering, reranking, hydration and lineage
  mcp_server/                  curated read-only MCP catalog and FastMCP transport
                               mounted at /mcp/ in the existing service
  common/                      helpers copied from GME v2 (canonicalization,
                               ProviderCache, URL detection, ORCID stack).
                               GME keeps its own originals — do not assume sync.
  module/                      dependents scraper + EPFL Graph client

config/index/*.yaml            per-index config; resolved CWD-relative (known wart)
config/rete/catalog.json       remote .rete dataset list; hand-editable, reloaded on
                               mtime change ($RETE_CATALOG_PATH overrides)
config/seeds/<name>.txt        seed lists for the reingest driver ($SEEDS_DIR overrides)
scripts/                       reingest driver, monolith→split migration,
                               check_import_closure.py (import guard)
tests/index/, tests/service/   index and HTTP API tests; non-live by default
tests/retrieval/, tests/dependents/  migrated retrieval and scraper tests
tools/image/Dockerfile         service image  ·  tools/deploy/  compose stack
```

## Commands

The `justfile` is the source of truth. Prefer `just <recipe>`.

| Recipe | Purpose |
|---|---|
| `just install-dev` | `uv pip install -e ".[dev]"` |
| `just test` | non-live test suite (xdist) |
| `just serve` / `serve-dev` | management API on :8080 |
| `just <prefix>-{ingest,embed,search,query,status,serve}` | per-index CLIs (`openalex-*`, `orcid-*`, `hf-*`, `epfl-graph-*`, `swissubase-*`, `renku-*`, `index-infoscience-*`, …) |
| `just gme-search` / `gme-entity` / `gme-indices` | federated layer CLI |
| `just rete-{datasets,describe,examples,query}` | remote `.rete` graph CLI (no store, no credentials) |
| `just rete-mcp` | the `.rete` graph tools as a stdio MCP server (also on `/mcp/`) |
| `just gme-{discoverers,discover,hydrate}` | discover/hydrate CLI (`gme-hydrate` **writes** to stores) |
| `just docker-build` / `compose-up` / `compose-down` | image + standalone stack |
| `python scripts/check_import_closure.py` | every `open_pulse_sources.*` import resolves in-repo |

⚠ Known-stale recipes inherited from the monolith: `gh-*` and `zenodo-*`
target `index.github` / `index.zenodo`, which were renamed upstream to
`github_repos` / `zenodo_records` before the split. Fix or avoid.

## Configuration (env vars)

| Var | Default | Purpose |
|---|---|---|
| `API_TOKEN` | — | bearer auth for every route except `/` and `/health`. **Fails closed** (unset → 503). |
| `RCP_TOKEN` | — | RCP embeddings/rerank; required for embed pipelines and `/search`. Missing token currently surfaces as a raw 500 on search (known gap). |
| `INDEX_QDRANT_URL` | `http://qdrant:6333` (yaml) | Qdrant endpoint for every index |
| `INDEX_DATA_DIR` | `data/index` under the repo root | DuckDB store root. **Always set explicitly in containers/wheel installs** (`/app/data/index`) — the fallback resolves relative to the installed package (`site-packages/data` in a wheel). |
| `SELENIUM_REMOTE_URL` | unset | Selenium grid for SWISSUbase / ORCID-scraping ingest |
| `GME_GITHUB_TOKEN`, `HF_TOKEN`, `GITLAB_{EPFL,ETHZ,DATASCIENCE}_TOKEN`, `INFOSCIENCE_TOKEN`, `ORCID_CLIENT_ID/_SECRET`, `OPENALEX_MAILTO`, `ZENODO_TOKEN`, `DOCKERHUB_TOKEN`, `RENKULAB_TOKEN`, `EPFL_GRAPH_USERNAME/_PASSWORD` | unset | per-source ingest credentials. ⚠ GitLab tokens are per-instance — a generic `GITLAB_TOKEN` is **not** read; without one, public projects still ingest but the gitlab *users* indices silently seed zero rows. |
| `V2_PROVIDER_CACHE_{PATH,TTL_DAYS,ENABLED}` | `.cache/v2/providers.db`, 30, true | provider/job cache. Names inherited from GME; rename planned pre-1.0. |
| `RETE_CATALOG_PATH` | `config/rete/catalog.json` (CWD, then repo root) | remote `.rete` dataset catalog for `/v2/rete/*`. **Set explicitly in containers/wheel installs** — `config/` lives outside the package, so it does not ship in a wheel (same gap as the other runtime assets). A missing file degrades to an empty dataset list, not a startup failure. |
| `FEEDBACK_DIR` | `<system temp>/open-pulse-feedback` | where `/v2/feedback` writes agent-submitted reports (one append-only JSON per record). Set it to a durable path in deployments — the default is wiped with the temp dir. |

Rules: never print, log, or commit secrets. Never modify `.env` unless
explicitly asked. Fail fast naming the missing variable (never its value).

## Testing & CI

- `just test` runs the test suites with `-m 'not live_provider and not
  llm_integration'`. Live-provider and LLM tests are opt-in markers.
- `tests/service/conftest.py` seeds `API_TOKEN` for route tests; index
  tests need no credentials.
- CI (`.github/workflows/ci.yml`): locked install → import-closure guard →
  non-live suite → Docker build → in-container smoke (`/health`,
  fail-closed auth, authenticated `/v2/manifest`) → publish to
  `ghcr.io/<owner>/open-pulse-sources` (`latest` from main, `X.Y.Z` / `X.Y`
  from `v*` tags). The image steps run only for main and version tags; pull
  requests and develop run the tests. Ruff runs against the configured baseline, and a wheel
  package-data guard checks SQL assets. A full type-checking gate remains future work.
- GME's reusable `sources-contract.yml` also tests this exact commit against
  its HTTP client and separately built images. The production extractor must
  continue to import and run without this package or any index libraries.

## Cross-repo HTTP contract (GME)

1. Existing `/v2/manifest` and `/v2/indices/*` routes retain their public
   methods and response contracts. The new `/v2/retrieval/*` and
   `/v2/extractor/*` routes replace GME's former in-process index readers.
2. Retrieval owns query embedding, filtering, reranking, hydration, lineage
   and federated lookup. GME owns ontology mapping and graph validation.
   Never import GME from this service or expose arbitrary SQL/callable names.
3. New operation inputs are Pydantic-validated and bounded; every new route
   requires the existing bearer authentication. Sanitize backend exceptions.
4. Sources owns all index config and files. It is the only index writer;
   run one worker while job coordination and DuckDB locks are process-local.
   New ensure-indexed jobs share existing GitHub writer locks and shutdown
   drains jobs before closing retrieval resources.
5. Source responses identify the actual running service build. Missing
   metadata must never fabricate a snapshot. Software build identity is not
   an immutable export version for all upstream data.
6. Tests cover the HTTP boundary and migrated retrieval under `tests/service`,
   `tests/retrieval` and `tests/dependents`. Use fake/temporary stores, never
   live ingest/embed/reset. The Docker image uses the frozen dependency lock;
   the locked DuckDB version matters for existing migration SQL.

## Editing rules

MCP shares the existing service process, `API_TOKEN` bearer authentication and
provider lifecycle. Keep HTTP contracts and GME's current tools intact. Extend
the bounded Pydantic inputs and `ToolSpec` catalog rather than exposing arbitrary
callables; no ingest/reset/ensure-indexed tools belong in MCP. Source facts stay
here, while ontology/context/browser tools stay in GME. See
[docs/mcp.md](docs/mcp.md) for connection, catalog and extension instructions.

Scholarly Rete inventory lives in `config/scholar-snapshots.json`; the importer
and reviewed `scholar-upstream.json` keep original publisher/export metadata
separate from conversion versions and R2/HF object modification dates.
`service/scholar_snapshots.py` and `mcp_server/scholar_snapshots.py` share the
authenticated list/inspect/search/query operations. Select catalog IDs, never
caller-provided paths or URLs. Keep range-only reads, query parsing and process
limits. Successful record queries retain the complete `{data, service_version,
snapshots}` envelope in MCP so GME can record the Rete artifact and original
upstream export; discovery/inspection do not claim record use. Do not replace
unknown export dates with build/upload dates or silently equate differing mirrors.
See `docs/scholar-tools.md` and `docs/scholar-catalog.md`.

Qdrant preflight I/O belongs off the event loop. Cached retrieval providers opt
common RCP clients into `start()`/`aclose()` connection pools owned by the service
loop; standalone clients remain scoped for CLI calls across event loops. Preserve
both lifetimes and single-worker writer coordination. Reproduce synthetic read
concurrency with `python scripts/benchmark_concurrency.py`; limits and measured
results are documented in [docs/performance.md](docs/performance.md).

- Keep diffs minimal and scoped; preserve existing style and conventions.
- Do not rename or move public modules (see contract above) without an
  explicit request.
- SQL runtime assets ship through setuptools package-data and are checked in
  CI. For new asset types, extend packaging and its checks deliberately. Index
  YAML remains deployment configuration copied into the service image.
- Store schema changes must keep `storage/schema.sql`, the DuckDB store
  bootstrap, and existing on-disk stores compatible (or ship an explicit
  migration in `scripts/`).
- Destructive operations (reset, re-embed, store deletion) are
  operator-facing: never run them against non-temporary data in tests.

## Known gaps (do not re-discover)

Historical task briefs live in GME's `dev/split-rag-indices/`. Do not treat that
original backlog as current status: SQL package-data checks, baseline lint,
the HTTP boundary, paired-service tests and configuration ownership have been
implemented. Remaining release work includes publishing the tested revision
and selecting an immutable deployment image. Full type checking, snapshot
read-path coverage, migration hardening and stale recipes need a fresh code
audit before declaring them complete. Single-process writer coordination is
still required; do not increase workers to bypass this constraint.

## Reporting contract

Completion reports must include: files changed, behavior change, commands
run + key results, risks/follow-ups. No vague "done" — verifiable evidence.
