# MCP Endpoint

An MCP counterpart of the whole `/v2` API. Everything the HTTP API can do is
reachable from an MCP client: the federated store manifest, semantic search
across every searchable index, ingest for every ingestable one, job polling,
stats, freshness, SNSF faceted grant search, maintenance, and the remote
`.rete` graph surface ([`rete-graphs.md`](rete-graphs.md)).

## Two transports, one server

```bash
just mcp        # stdio — python -m open_pulse_sources.service.mcp_api
```

The service also mounts it at **`/mcp`**, behind the same `API_TOKEN` bearer
check as every other non-public route. Both transports serve the same server.

For Claude Code / Claude Desktop, `.mcp.json` at the repo root already points
at the stdio entry point. `API_TOKEN` must be in the environment — the tools
call the real routes, and those fail closed without it.

## Tools call the real routes

Each tool issues an **in-process ASGI request against the same FastAPI app**
that serves HTTP. It goes through the same auth dependency, the same Pydantic
validation, and returns the same payloads and status codes. There is no second
implementation that can drift from the API.

## Why 13 tools and not 76

The API has 76 routes, but only ~11 distinct operations:

| Routes | Reality |
|---|---|
| 31 × `POST /v2/indices/<name>/search` | one operation; one shared request contract |
| 26 × `POST /v2/indices/<name>/ingest` | one operation; per-index body field names |
| 19 others | genuinely distinct operations |

Exposing 57 near-identical tools would bury the real operations and wreck tool
selection — a model choosing between `search_openalex`, `search_orcid`,
`search_zenodo_records`… 31 times over is choosing badly. So the index is a
**parameter**:

| Tool | Covers |
|---|---|
| `list_indices` | `GET /v2/manifest`, annotated with per-index capabilities |
| `search_index` | all 31 search routes |
| `ingest_index` | all 26 ingest routes |
| `get_ingest_job` | `GET /v2/indices/jobs/{job_id}` |
| `index_stats` | `GET /v2/indices/{provider}/stats` |
| `indices_freshness` | `GET /v2/indices/freshness` |
| `snsf_grants`, `snsf_grant_facets` | the SNSF faceted-search routes |
| `compact_index` | `POST /v2/indices/{provider}/compact` |
| `reset_index`, `reset_all_indices` | the DELETE routes — **withheld by default**, see below |
| `list_rete_datasets`, `describe_rete_dataset`, `rete_starter_queries`, `query_rete` | `/v2/rete/*` |

Coverage is 1:1. The surface is not 57x redundant.

Plus resources: `openpulse://indices` (the annotated manifest) and
`rete://catalog`.

## The registry is derived, not hardcoded

Which indices are searchable, which are ingestable, and **what each ingest body
calls its identifier list** are all read off the live routes at import time.
The ingest bodies disagree — `ids`, `repos`, `logins`, `orgs`, `repo_ids`,
`slugs`, `orcid_ids`, `project_ids`, `study_ids`, `uuids`, `images`,
`arxiv_ids` — so `ingest_index` takes a uniform `items` list and maps it to the
right field:

```python
ingest_index(index="github_repos", items=["sdsc-ordes/open-pulse-sources"])
ingest_index(index="orcid",        items=["0000-0002-1825-0097"])
```

The GitLab family is the one exception: those ingests are crawl-style and take
`limit` instead of identifiers. `list_indices` reports which is which per
index, so a client never has to guess.

**Add an index to the API and it appears here with no edit to the MCP layer.**

## Destructive tools are off by default

`reset_index` and `reset_all_indices` are **not registered** unless
`OPS_MCP_ALLOW_DESTRUCTIVE` is set. An agent holding a "wipe every index" tool
is a hazard that no amount of description wording mitigates, and `reset-all`
destroys every store and vector collection in the deployment.

When enabled they carry MCP `destructiveHint` annotations so clients can gate
them. The HTTP routes are unaffected either way — this only controls what the
MCP surface offers.

Read-only tools are annotated `readOnlyHint`, so a cautious client can allow
them without prompting.

## Checking it

```bash
just mcp-check                  # protocol layer — no model, no model credentials
just mcp-check --agent          # + a real model over the same tools (needs RCP_TOKEN)
python scripts/check_mcp.py --http http://localhost:8080/mcp/ --token "$API_TOKEN"
```

Two layers, because they fail for different reasons. The **protocol layer**
lists tools and resources, calls them, and asserts the guards fire — that tells
you the server is healthy. The **agent layer** puts a real model in front and
reports which tools it chose, which is the only way to check whether the tool
*descriptions* are good enough for a model to pick correctly unaided. Exit code
is non-zero on failure, so it works as a CI smoke test.

The agent layer runs on **EPFL's RCP gateway** (`RCP_TOKEN`) — the same
OpenAI-compatible endpoint the index pipelines already use for embeddings and
reranking. No third-party model provider is involved. Default model
`Qwen/Qwen3-235B-A22B-Instruct-2507`; override with `--model` or
`$RETE_MCP_CHECK_MODEL`. RCP latency varies a lot under load — the same check
has taken 1.6 s and 10 minutes on identical input.

The script works on both pydantic-ai generations: v1 (`MCPServerStdio`, what
`uv.lock` pins) and v2 (`MCPToolset` over a FastMCP transport, what a fresh
`uv pip install -e .[dev]` resolves against the `pydantic-ai>=1.0.15` floor).

## Known limits

- **Search needs `RCP_TOKEN`** on the service — it embeds the query. Without
  it, `search_index` surfaces the route's error.
- **Searching an un-ingested index returns no hits, not an error.** Check
  `index_stats` before concluding a record is missing.
- **`ingest_index` returns a job id, not results.** The work runs in the
  background; poll `get_ingest_job`.
- **A mounted ASGI sub-app never sees FastAPI's `Depends`**, so `/mcp` is
  gated by raw-ASGI middleware in `service/mcp_mount.py` rather than the usual
  dependency. Same token, same fail-closed behaviour.
