# Sources MCP

The existing sources service exposes a curated, read-only Model Context
Protocol (MCP) catalog at `http://localhost:8080/mcp/`. FastMCP 2.13.0.2 serves
Streamable HTTP inside the same FastAPI application and process as the `/v2`
API. No additional service or port is needed.

MCP arrived in `0.2.0`; `0.1.2` does not serve it. GME's existing agent tools
and HTTP adapters remain available and unchanged. GME can adopt MCP later
without moving index code into the extractor.

## Start and connect

Install the sources environment and configure `API_TOKEN` through the existing
environment setup. Start the usual service from the sources checkout:

```bash
just serve
# Equivalent in the activated environment (also works on Windows):
python -m uvicorn open_pulse_sources.service.app:app --host 0.0.0.0 --port 8080
```

Use one of these commands, or the existing Docker deployment; MCP starts with
the application. Keep **one worker** because index writers and job locks remain
process-local. See the [README](../README.md#docker--compose) for Docker setup.

MCP requires `Authorization: Bearer <API_TOKEN>`, using the same server token as
the HTTP API. Missing configuration or an invalid token denies access. This is
static bearer authentication for internal clients, not an OAuth login flow.
Clients must support sending the configured bearer header.

The following example uses the installed FastMCP client. Set the client's
`API_TOKEN` environment variable to the server's token; no token belongs in the
script. `SOURCES_MCP_URL` is an optional client-side override in this example.

```python
import asyncio
import os

from fastmcp import Client


async def main():
    url = os.environ.get("SOURCES_MCP_URL", "http://localhost:8080/mcp/")
    async with Client(url, auth=os.environ["API_TOKEN"]) as client:
        tools = await client.list_tools()
        print([tool.name for tool in tools])

        result = await client.call_tool("list_sources", {})
        envelope = result.structured_content
        print(envelope["service_version"])
        print(envelope["data"])


asyncio.run(main())
```

Successful tool calls return MCP `structuredContent` with
`{"data": ..., "service_version": ...}`; FastMCP exposes it as
`result.structured_content`. `data` preserves the operation's source-result
shape. The version identifies the running service software, not an immutable
snapshot of upstream records. Unavailable version metadata is `null`.

## Tools and availability

The catalog currently contains 44 tools. Use MCP `tools/list` (or
`client.list_tools()`) for exact input schemas, bounds and defaults.

- **Discovery:** `list_sources` lists source stores and entity types;
  `search_sources` searches an existing index route using
  `{"index": "github_repos", "request": {"query": "protein folding"}}`.
  It reports `ok`, `no_matches` or `unsupported`; backend failures are MCP
  errors. A listed store does not establish that its backend is configured.
- **Indexed retrieval:** `search_<provider>_rag` for GitHub, Infoscience,
  ETHZ Research Collection, Hugging Face, OpenAlex, ROR, ORCID, SNSF, Zenodo,
  SWISSUbase, RenkuLab and OA Monitor; `search_epfl_graph_disciplines` for
  discipline search. Search yields thin hits; use advertised `fetch_*_records`
  and `fetch_*_chunks` tools to hydrate supported sources. Named provider
  searches default to `top_k=10`, bounded at 200. Schema fields retain source
  scopes, collections, filters and reranking controls.
- **Cross-source and relationships:** `search_federated_rag`,
  `lookup_entity_federated`, `lineage_huggingface`, and `search_snsf_grants`.
- **Direct source lookups:** `fetch_github_repository`,
  `get_github_organization_metadata`, `query_dependencies`, `get_orcid_record`,
  `query_orcid`, `search_ror_organizations`, `search_infoscience_person`,
  `search_infoscience_orgunit`, `search_infoscience_publications`, and
  `search_organization_identity`. `query_orcid` tries indexed search first and
  falls back to the live API; pagination uses live search.
- **Source facts:** `get_category_ancestors`, `lookup_infoscience_acronym`,
  `lookup_zenodo_community`, `annotate_epfl_concepts`, and
  `get_related_research`.
- **Remote `.rete` graphs:** `list_rete_datasets`, `describe_rete_dataset`,
  `rete_starter_queries` and `query_rete`, the MCP side of `/v2/rete/*`.
  Queries are read-only SPARQL over HTTP range reads and cost-guarded: an
  unbounded query on a high-cost graph is refused unless `allow_full_scan` is
  set. Errors come back as `{error, detail}` data so an agent can fix the
  query. See [remote `.rete` graphs](rete-graphs.md); `just rete-mcp` serves
  the same tools over stdio.

Source-tool names are retained where possible, but these tools return source
facts. In particular, `fetch_github_repository` reads GitHub REST metadata,
README, releases or curated auxiliary files. Its `content` is bounded to
12,000 characters with a `truncated` flag; metadata is not GME's gimie-derived
JSON-LD output.

MCP delegates to source-owned retrieval and providers. It does not create or
embed indices independently. Existing DuckDB/Qdrant contents, source scopes,
model configuration and credentials determine which lookups work. Semantic
search/reranking may call the configured embedding/model backend and require
`RCP_TOKEN`; direct lookups may need source credentials such as
`GME_GITHUB_TOKEN`. Configure these on the sources service, as for HTTP.
Tool registration alone does not imply that an index is populated or an
upstream service is available.

Calls validate bounded Pydantic inputs and have a 120-second handler timeout.
Invalid arguments and backend failures produce sanitized MCP errors. Treat an
unavailable lookup separately from an empty result, and inspect operation-level
status/error fields where present.

Multiple calls can run concurrently on one client connection. See
[concurrent-read performance](performance.md) for connection pooling, measured
dispatch improvements, the offline benchmark and deployment limits.

MCP exposes no ingest, reset, compact or ensure-indexed job submission. These
remain explicit HTTP/operator actions. Context and ontology tools, repository
corpus grep, graph-neighbor queries, email hashing, and generic web/browser
tools remain in GME; they are outside the sources MCP catalog.

## Add a source tool

1. Define a bounded Pydantic input model; reject unknown fields and constrain
   strings, enums, batch sizes and limits. Reuse an existing HTTP input model
   when the contracts match.
2. Implement an async `handler(payload, state)` returning source data. Reuse
   the source-owned operation/provider instead of duplicating its retrieval,
   embedding or filtering logic. Never import GME or accept arbitrary SQL,
   callable names or unrestricted fetch URLs.
3. Add a `ToolSpec(name=..., description=..., input_model=..., handler=...,
   tags=...)` to the appropriate catalog builder in `mcp_server/catalog.py`,
   `direct.py` or `discovery.py`. `server.py` registers these builders and adds
   the response envelope, validation, timeout and sanitized error handling.
4. Reuse application-state providers. Register new cached resources for the
   existing `close_retrieval_providers` shutdown path; the application drains
   extractor jobs before closing shared providers. Do not start a second
   provider lifecycle solely for MCP.
5. Add fake-provider tests under `tests/service/` for discovery, schema bounds,
   result shape and failure handling. Preserve HTTP contracts and verify auth
   through the mounted `/mcp/` endpoint. Tests must not ingest, embed, reset
   real indices or call live providers.

Run the focused contracts from the sources environment:

```bash
python -m pytest tests/service/test_mcp_server.py tests/service/test_mcp_direct.py
python scripts/check_import_closure.py
```
# Scholar snapshots

The MCP catalog also provides `list_scholar_snapshots`,
`inspect_scholar_snapshot`, `search_scholar_snapshot` and
`query_scholar_snapshot`. They share authenticated HTTP operations and return
observed Rete artifact plus original-source provenance. See
[scholar snapshot tools](scholar-tools.md) for inputs, limits and capabilities.
