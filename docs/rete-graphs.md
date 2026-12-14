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
| `citations` | `crossref`, `crossref-citations`, `datacite`, `opencitations` | the DOI/citation backbone under OpenAlex and Zenodo |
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
  "mirrors_index": "ror",
  "ontology_iri": "https://openpulse.science/ontology/platforms/ror#",
  "ontology_prefix": "ror"
}
```

Each shipped entry in `config/rete/catalog.json` declares `ontology_iri` and
`ontology_prefix` pointing to its source-faithful Open Pulse platform ontology
(see [`platform-ontologies.md`](platform-ontologies.md)), which `GET
/v2/rete/datasets` echoes in every `ReteDatasetSummary`.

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

The four rete tools — `list_rete_datasets`, `describe_rete_dataset`,
`rete_starter_queries`, `query_rete` — are part of the service's read-only MCP
at `/mcp/` (`mcp_server/rete.py`), behind the same bearer token. For local
clients, `just rete-mcp` runs them as a stdio server, with a `rete://catalog`
resource; the repository's `.mcp.json` registers it. Both transports call the
same functions in `index/_rete/mcp.py`. See [`mcp.md`](mcp.md) for the other
tool groups.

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
| `crossref-cites` | DOIs each input DOI cites (`crossref-citations`) | `doi` |
| `crossref-cited-by` | DOIs citing each input DOI (`crossref-citations`) | `doi` |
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
- **Every catalog graph ships a full card** (predicate/class inventories and
  starter queries) now that the catalog points at the format `0x08` files; the
  catalog's `has_card` flag says so per entry, for graphs added later.
- **The catalog pins file versions.** The host publishes dated files
  (`ror-v1.54.rete`, `figshare-2026-07-25.rete`) and retires the undated
  aliases, so each `url` names one version and its `size_bytes` / `quads`
  describe that file. `test_live_remote.py` (`-m live_provider`) checks a
  sample against the live headers; refresh the entries when moving to a
  newer file. `crossref`, `datacite` and `opencitations` point at the `0x08`
  re-encodings (`crossref-2026-03`, `datacite-2023-2025`,
  `opencitations-meta-v9.2.1`), which hold the same statements as the older
  files they replace. Crossref's March 2026 release split the citation edges into
  `crossref-citations`, which the `crossref-cites` / `crossref-cited-by`
  discoverers read; `crossref` keeps the work metadata (`crossref-by-issn`).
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
