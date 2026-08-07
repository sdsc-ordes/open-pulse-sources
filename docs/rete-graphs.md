# Remote `.rete` Graphs

A **fourth mode of access**, alongside the three in
[`rag-indices.md`](rag-indices.md) (SQL over DuckDB, semantic search over
Qdrant, federated search across both): **SPARQL against remote RDF graphs we
do not host.**

[rete](https://caviri.github.io/rete) packs an RDF graph into a single
immutable `.rete` file that a client queries *in place* over HTTP range
requests. Put the file on a URL and you get real SPARQL — SELECT, ASK,
CONSTRUCT, DESCRIBE, joins, property paths, aggregates — with no download, no
triplestore, and no server.

This is **read-only and remote-only**: `index/_rete/` has no DuckDB store, no
embedding pipeline, no Qdrant collection, and registers no adapter in
`index/_federated/`. It holds nothing. Enabling or disabling a dataset is an
edit to `config/rete/catalog.json`.

## Why it matters here

Ten of the published graphs mirror indices this repo already maintains, and
several cover ground we have no index for at all:

| Group | Datasets | What it is |
|---|---|---|
| `core` | `ror`, `swissubase`, `oss-github-benchmark`, `ethz-research-collection`, `hugging-face`, `epfl-infoscience`, `biosyslit`, `zenodo-records`, `epfl-graph`, `orcid` | mirrors an existing index — a second, independent view of the same source |
| `coverage` | `imaging-plaza`, `enac-it4research`, `c4dt`, `orkg`, `figshare`, `cordis`, `gotriple`, `dblp`, `wikidata-ontology` | no equivalent index today |
| `citations` | `crossref`, `datacite`, `opencitations` | the DOI/citation backbone under OpenAlex and Zenodo |
| `supply-chain` | `deps-dev-{pypi,npm-0,cargo}`, `gharchive-2026-06` | package dependency graphs + GitHub event activity |

`wikidata-ontology` is worth calling out: the Open-Pulse ontology stamps
`op:discipline` as Wikidata QIDs, and that graph is what resolves them to
labels.

## Cost model — the one thing to understand

A `.rete` query is cheap when it is **selective** and expensive when it
**scans**. Measured against `data.graphplaza.com`:

| operation | `orcid` (17.5 GB, 1.3 B quads) | `zenodo-records` (2.1 GB) |
|---|---|---|
| open + header read | 7.3 s, 32.7 MB | 4.3 s, 10.0 MB |
| `LIMIT 5` pattern scan | 0.9 s | 0.7 s |
| typed lookup (`?s a <Class>`) | ~1 s | 1.0 s, 16 MB |
| **`COUNT(*)` full scan** | **439 s, 2.55 GB** | 40 s, 334 MB |

Selective queries touch a handful of blocks. Aggregates touch every block and
pay for the whole file over the network.

Two consequences, both enforced in `index/_rete/client.py`:

1. **Handles are cached** per URL (`_MAX_CACHED_GRAPHS = 8`). Re-opening would
   otherwise dominate latency. `.rete` files are immutable, so a cached handle
   can never go stale.
2. **Unbounded queries against `query_cost: "high"` datasets are refused**
   unless the caller passes `allow_full_scan`. `ASK` is exempt — it
   short-circuits on the first match.

Every query response reports `bytes_fetched` and `range_requests`, so the cost
of a pattern is observable rather than guessed at.

## The catalog

`config/rete/catalog.json` is hand-editable and re-read when its mtime
changes — no restart needed. Only `key` and `url` are required:

```json
{
  "key": "ror",
  "url": "https://data.graphplaza.com/ror/ror.rete",
  "group": "core",
  "enabled": true,
  "query_cost": "low",
  "size_bytes": 30052795,
  "quads": 1875022,
  "mirrors_index": "ror"
}
```

Set `"enabled": false` to hide a dataset without deleting the entry.
`$RETE_CATALOG_PATH` overrides the location — **required for wheel/container
installs**, since `config/` lives outside the package (the same packaging gap
as the other runtime assets). A missing or malformed catalog degrades to an
empty dataset list carrying the reason in `warnings`; it never fails startup.

## CLI

```bash
just rete-datasets                       # the catalog as a table
just rete-datasets --group core           # only graphs mirroring an index
just rete-datasets --max-query-cost low   # only the cheap ones
just rete-describe ror                    # header counts + embedded Dataset Card
just rete-examples zenodo-records          # the starter queries a graph ships with
just rete-query ror 'PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> \
  SELECT ?label WHERE { <https://ror.org/02s376052> rdfs:label ?label }'
```

## API

| Route | Purpose |
|---|---|
| `GET /v2/rete/datasets` | the catalog; filters `?group=`, `?mirrors_index=`, `?max_query_cost=`, `?include_disabled=` |
| `GET /v2/rete/datasets/{key}` | live header counts + embedded Dataset Card (header read only) |
| `POST /v2/rete/query` | SPARQL against one graph |
| `DELETE /v2/rete/cache` | drop cached handles (memory reclaim, not correctness) |

```bash
curl -s -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -X POST http://localhost:8080/v2/rete/query -d '{
    "dataset": "ror",
    "sparql": "SELECT ?p ?o WHERE { <https://ror.org/02s376052> ?p ?o } LIMIT 10"
  }'
```

Status codes: `404` unknown dataset (with the available list), `400`
unsupported query form / malformed SPARQL / refused as too costly (each with a
`code` field), `504` timeout, `502` upstream range-read failure, `503`
`rete-graph` not installed.

## MCP endpoint

The same four operations are exposed as MCP tools, so an agent can explore and
query the remote graphs directly: `list_rete_datasets`,
`describe_rete_dataset`, `rete_starter_queries`, `query_rete`, plus a
`rete://catalog` resource.

**stdio** — for Claude Code, Claude Desktop, or any client that spawns a
subprocess:

```bash
just rete-mcp        # python -m open_pulse_sources.index._rete.mcp
```

```json
{
  "mcpServers": {
    "open-pulse-rete": {
      "command": "python",
      "args": ["-m", "open_pulse_sources.index._rete.mcp"],
      "env": {"RETE_CATALOG_PATH": "/app/config/rete/catalog.json"}
    }
  }
}
```

**HTTP** — the service mounts it at `/mcp`, behind the same `API_TOKEN` bearer
check as every other non-public route. Because a mounted ASGI sub-app never
reaches FastAPI's dependency graph, the check lives in
`service/mcp_mount.BearerTokenMiddleware` — raw ASGI, not
`BaseHTTPMiddleware`, which would buffer the body and break MCP's
streamable-HTTP transport. Set `RETE_MCP_ENABLED=false` to skip the mount; a
missing `fastmcp` install also degrades to "not mounted" rather than a startup
failure.

### Checking it

`scripts/check_rete_mcp.py` drives the endpoint as a real MCP client via
pydantic-ai, in two layers that fail for different reasons:

```bash
python scripts/check_rete_mcp.py                       # protocol only — no model, no credentials
python scripts/check_rete_mcp.py --agent               # + a real model over the same tools
python scripts/check_rete_mcp.py --http http://localhost:8080/mcp/ --token "$API_TOKEN"
```

The **protocol layer** lists tools and resources, calls each one, and asserts
the guards fire — it tells you whether the server is healthy. The **agent
layer** puts a model in front of the same server and reports which tools it
chose, which is the only way to check whether the tool *descriptions* are good
enough for a model to pick correctly unaided. Exit code is non-zero on failure,
so it works as a CI smoke test.

The agent layer runs on **EPFL's RCP gateway** (`RCP_TOKEN`) — the same
OpenAI-compatible endpoint the index pipelines already use for embeddings and
reranking. No third-party model provider is involved. Override the model with
`--model` or `$RETE_MCP_CHECK_MODEL`; the default is
`Qwen/Qwen3-235B-A22B-Instruct-2507`, chosen because it calls tools reliably
through RCP.

The script works on both pydantic-ai generations: v1 (`MCPServerStdio`, what
`uv.lock` pins) and v2 (`MCPToolset` over a FastMCP transport, what the
devcontainer's `uv pip install -e .[dev]` resolves against the
`pydantic-ai>=1.0.15` floor). The method surface it uses is identical on both.

The tool descriptions deliberately teach the cost model above. An agent that
doesn't know a `.rete` query is cheap when selective and ruinous when it scans
will reach for `COUNT(*)` on a 60 GB graph — and the same guard that protects
the HTTP route catches it, returning `query_too_costly` with a hint that steers
toward selectivity rather than toward the override.

## Seed discovery: citation graphs as a source of work

`index/_rete/discover.py` registers a `rete` discoverer with the federated
discover/hydrate layer. Every source emits `seed_type="doi"`, which the
existing OpenAlex and Zenodo hydrators already consume — so this adds a new
*source* of work with **no new upstream API client, API key, or rate limit**.

| Source | What it yields | Required opt |
|---|---|---|
| `crossref-cites` | DOIs each input DOI cites | `doi` |
| `crossref-cited-by` | DOIs citing each input DOI | `doi` |
| `crossref-by-issn` | every DOI in a journal | `issn` (+ optional `year`) |
| `datacite-references` | outbound refs — the dataset/software side | `doi` |
| `datacite-cited-by` | DOIs referencing each input DOI | `doi` |

All accept `limit` (per input DOI, default 100) and `dataset` to point at a
different catalogue entry. Input DOIs come from `doi` (comma-separated or
repeated) or `dois_file` (one per line, `#` comments allowed).

```bash
# expand the citation graph one hop from a DOI
just gme-discover crossref-cited-by --opt doi=10.1001/.391 --limit 50 \
  --out seeds.jsonl

# pull a venue's 2006 back catalogue
just gme-discover crossref-by-issn --opt issn=0003-9926 --opt year=2006

# then hydrate through the normal per-index path
just gme-hydrate seeds.jsonl
```

Two details that matter:

- **Direction is not symmetric.** `cr:cites` runs citing → cited, so
  `crossref-cites` binds the subject and `crossref-cited-by` binds the object.
  A DataCite record with inbound citations often has no outbound references.
- **DOIs get normalised hard.** DataCite contains double-prefixed IRIs
  (`https://doi.org/https://doi.org/10.…`), mixed case, and the occasional
  non-DOI string in a reference slot. `_normalise_doi` strips repeatedly,
  lowercases, validates against `10.\d{4,9}/…`, and drops what doesn't match —
  so those three collapse to one seed rather than three.

Every query carries a `LIMIT`, which is what lets these run against
`query_cost: "high"` datasets without tripping the guard.

## Known limits

- **No full-text search.** `text_search()` needs a build-time text index that
  most published graphs lack; it returns 0 results on them. `prefix_search()`
  (label autocomplete) does work. Rete **complements** the Qdrant/RCP semantic
  layer — it does not replace it.
- **Card richness varies.** `ror`, `zenodo-records`, `epfl-infoscience` and the
  small graphs ship full cards with predicate/class inventories and ~20 starter
  queries. `orcid`, `epfl-graph`, `crossref`, `datacite` ship thin ones — the
  catalog's `has_card` flag records which.
- **Timeouts abandon, they don't cancel.** `asyncio.wait_for` stops waiting;
  the worker thread runs to completion. The cost guard exists precisely so
  runaway scans are refused before they start.
- **`urllib` gets HTTP 403** from the bucket (User-Agent filtering). The client
  uses its own reader; anything else fetching these URLs should use
  httpx/curl.

## Tests

`tests/index/_rete/` and `tests/service/test_api_rete.py` run in the default
non-live suite (network stubbed). Live reads are in
`tests/index/_rete/test_live_remote.py` behind the `live_provider` marker,
pinned to small datasets:

```bash
pytest tests/index/_rete/test_live_remote.py -m live_provider
```

That file also asserts the catalog's recorded `size_bytes`/`quads` still match
the live files, which is how catalog drift gets caught.
