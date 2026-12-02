"""MCP server over the remote ``.rete`` query surface.

Exposes the same four operations as ``/v2/rete/*`` as MCP tools, so an agent can
explore and query the remote graphs directly. Built on
`FastMCP <https://github.com/jlowin/fastmcp>`_.

Two transports:

**stdio** — for local clients (Claude Code, Claude Desktop, any MCP client that
spawns a subprocess)::

    python -m open_pulse_sources.index._rete.mcp

.. code-block:: json

    {
      "mcpServers": {
        "open-pulse-rete": {
          "command": "python",
          "args": ["-m", "open_pulse_sources.index._rete.mcp"],
          "env": {"RETE_CATALOG_PATH": "/app/config/rete/catalog.json"}
        }
      }
    }

**HTTP** — the same four tools are part of the service's read-only MCP at
``/mcp/`` (``open_pulse_sources/mcp_server/rete.py``), behind the service's
bearer token. Both transports call the plain functions below.

Tool descriptions deliberately spell out the cost model. An agent that does not
know a ``.rete`` query is cheap when selective and ruinous when it scans will
reach for ``COUNT(*)`` on a 60 GB graph; the docstrings steer it away, and
:class:`QueryTooCostlyError` catches it when they don't.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from open_pulse_sources.index._rete.catalog import (
    QUERY_COSTS,
    UnknownDatasetError,
    load_catalog,
)
from open_pulse_sources.index._rete.client import (
    DEFAULT_MAX_ROWS,
    MAX_ROWS_CEILING,
    QueryTooCostlyError,
    UnsupportedQueryFormError,
    describe_dataset,
    run_sparql,
)

logger = logging.getLogger(__name__)

SERVER_NAME = "open-pulse-rete"

INSTRUCTIONS = """\
Query remote RDF graphs published as single-file `.rete` graphs, over HTTP range
reads. No download and no triplestore: you query multi-GB files in place.

Start with `list_rete_datasets` to see what is available, then
`describe_rete_dataset` to learn a graph's predicates and classes, then
`query_rete` to run SPARQL. `rete_starter_queries` returns working queries a
graph ships with — the fastest way to learn its shape.

Cost model, which matters more here than in a normal database: a query is cheap
when it is SELECTIVE (a bound subject, a bound object, a typed lookup, anything
with LIMIT) and expensive when it SCANS. A selective lookup on a 17.5 GB graph
answers in about a second; an unbounded `COUNT(*)` on the same graph takes ~7
minutes and transfers 2.5 GB. Always bind something and always use LIMIT.
Unbounded queries against datasets marked `query_cost: "high"` are refused
unless you explicitly pass allow_full_scan=true.
"""


def _dataset_or_error(key: str) -> Any:
    """Resolve ``key``, converting a miss into an agent-readable error dict."""
    try:
        return load_catalog().get(key)
    except UnknownDatasetError as exc:
        return {
            "error": "unknown_dataset",
            "detail": str(exc),
            "available": exc.available,
        }


# The four operations, as plain blocking functions. The stdio server below and
# the service's read-only MCP (``mcp_server/rete.py``) both call these, so the
# two transports cannot drift apart. Errors come back as data, never raised:
# an agent can act on ``{"error": ...}`` but not on a failed tool call.


def list_datasets(
    group: str | None = None,
    mirrors_index: str | None = None,
    max_query_cost: str | None = None,
) -> dict[str, Any]:
    """Catalog entries, optionally filtered. Reads a local file; no network."""
    catalog = load_catalog()
    try:
        selected = catalog.list(
            group=group,
            mirrors_index=mirrors_index,
            max_query_cost=max_query_cost,
        )
    except ValueError as exc:
        return {
            "error": "invalid_filter",
            "detail": str(exc),
            "valid_query_costs": list(QUERY_COSTS),
        }
    return {
        "count": len(selected),
        "datasets": [d.to_dict() for d in selected],
    }


def describe(dataset: str, include_examples: bool = True) -> dict[str, Any]:
    """Counts, card and optionally the starter queries of one graph."""
    resolved = _dataset_or_error(dataset)
    if isinstance(resolved, dict):
        return resolved
    try:
        return describe_dataset(resolved, include_examples=include_examples)
    except Exception as exc:
        return {"error": "upstream_error", "detail": str(exc)}


def starter_queries(dataset: str) -> dict[str, Any]:
    """The working SPARQL queries a graph ships inside itself."""
    resolved = _dataset_or_error(dataset)
    if isinstance(resolved, dict):
        return resolved
    try:
        payload = describe_dataset(resolved, include_examples=True)
    except Exception as exc:
        return {"error": "upstream_error", "detail": str(exc)}
    examples = payload.get("examples") or []
    return {"dataset": dataset, "count": len(examples), "queries": examples}


def query(
    dataset: str,
    sparql: str,
    max_rows: int = DEFAULT_MAX_ROWS,
    allow_full_scan: bool = False,
    reason: bool = False,
) -> dict[str, Any]:
    """Run one guarded read-only SPARQL query against one graph."""
    resolved = _dataset_or_error(dataset)
    if isinstance(resolved, dict):
        return resolved
    try:
        result = run_sparql(
            resolved,
            sparql,
            max_rows=min(max_rows, MAX_ROWS_CEILING),
            allow_full_scan=allow_full_scan,
            reason=reason,
        )
    except UnsupportedQueryFormError as exc:
        return {"error": "unsupported_query_form", "detail": str(exc)}
    except QueryTooCostlyError as exc:
        return {
            "error": "query_too_costly",
            "detail": str(exc),
            "hint": (
                "Bind a subject or object, or add LIMIT. Only set "
                "allow_full_scan=true if you accept transferring the file."
            ),
        }
    except ValueError as exc:
        return {"error": "invalid_query", "detail": str(exc)}
    except Exception as exc:
        return {"error": "upstream_error", "detail": str(exc)}
    return result.to_dict()


def catalog_json() -> str:
    """The full remote-graph catalog as JSON."""
    catalog = load_catalog()
    return json.dumps(
        {
            "count": len(catalog.enabled_keys()),
            "catalog_path": str(catalog.path),
            "docs": catalog.docs,
            "datasets": [d.to_dict() for d in catalog.list()],
        },
        indent=2,
        ensure_ascii=False,
    )


def build_server() -> Any:
    """Construct the stdio MCP server. Imported lazily so fastmcp stays optional.

    The tools are thin wrappers so their docstrings, which FastMCP turns into
    the tool descriptions, stay next to the signatures an agent sees. A caller
    can build independent server instances (the tests do, one per case).

    ``FBT`` is suppressed on the boolean parameters below: MCP tool arguments
    arrive as named JSON fields, never positionally, so the usual
    boolean-trap argument does not apply — and the flag names are what the
    agent sees in the schema.
    """
    from fastmcp import FastMCP

    mcp = FastMCP(name=SERVER_NAME, instructions=INSTRUCTIONS)

    @mcp.tool(tags={"rete", "discovery"})
    def list_rete_datasets(
        group: str | None = None,
        mirrors_index: str | None = None,
        max_query_cost: str | None = None,
    ) -> dict[str, Any]:
        """List the remote RDF graphs available to query.

        Cheap — reads a local catalog file, no network. Call this first.

        Args:
            group: Filter by group. `core` mirrors an index this service already
                maintains (ROR, ORCID, Zenodo, Infoscience, HuggingFace, …);
                `coverage` is ground with no local index; `citations` is the
                Crossref/DataCite/OpenCitations DOI backbone;
                `supply-chain` is package and repo-activity graphs.
            mirrors_index: Only graphs mirroring this local index, e.g. `orcid`.
            max_query_cost: Ceiling on cost — `low`, `medium`, `high` or
                `unknown`. Use `low` or `medium` when you want fast answers.

        Returns:
            `count` plus a `datasets` list. Each entry carries `key` (what you
            pass to the other tools), `title`, `quads`, `size_bytes`,
            `query_cost` and `has_card` (false means the graph ships no
            predicate/class inventory, so sample it with a LIMIT query instead).
        """
        return list_datasets(group, mirrors_index, max_query_cost)

    @mcp.tool(tags={"rete", "discovery"})
    def describe_rete_dataset(
        dataset: str,
        include_examples: bool = True,
    ) -> dict[str, Any]:
        """Inspect one graph: triple counts, vocabularies, predicates, classes.

        Reads only the file's header region, so it is cheap even for a 17.5 GB
        graph. This is how you learn which predicates and classes a graph uses
        before writing SPARQL against it.

        Args:
            dataset: Dataset key from `list_rete_datasets`.
            include_examples: Include the graph's embedded starter queries.

        Returns:
            `info` (quad/term counts), `card` (title, description, license,
            vocabularies, and the top predicates and classes with their
            frequencies) and optionally `examples`. Some graphs ship a thin card
            with no predicate list — for those, run
            `SELECT ?s ?p ?o WHERE { ?s ?p ?o } LIMIT 40` to sample the shape.
        """
        return describe(dataset, include_examples)

    @mcp.tool(tags={"rete", "discovery"})
    def rete_starter_queries(dataset: str) -> dict[str, Any]:
        """The working SPARQL queries a graph ships inside itself.

        The fastest way to learn a graph: these queries are authored against the
        real data, so they run as-is and show correct predicate IRIs. Copy one
        and adapt it rather than guessing at the vocabulary.

        Args:
            dataset: Dataset key from `list_rete_datasets`.

        Returns:
            `count` and a `queries` list of `{title, question, sparql}`. An empty
            list means the graph ships none — fall back to
            `describe_rete_dataset` or a LIMIT sample.
        """
        return starter_queries(dataset)

    @mcp.tool(tags={"rete", "query"})
    def query_rete(
        dataset: str,
        sparql: str,
        max_rows: int = DEFAULT_MAX_ROWS,
        allow_full_scan: bool = False,
        reason: bool = False,
    ) -> dict[str, Any]:
        """Run SPARQL against one remote graph.

        SELECT, ASK, CONSTRUCT and DESCRIBE only — these files are immutable, so
        there is nothing to update.

        **Write selective queries.** Bind a subject or object, or use a typed
        pattern, and always add LIMIT. A bound-subject lookup on the 17.5 GB
        ORCID graph returns in ~1 s; an unbounded aggregate over the same file
        takes ~7 minutes and pulls 2.5 GB. If you get a `query_too_costly`
        error, make the pattern more selective rather than setting
        allow_full_scan.

        Args:
            dataset: Dataset key from `list_rete_datasets`.
            sparql: The query. Declare PREFIXes explicitly — none are implied.
            max_rows: Cap on returned rows (max 10000). Caps the response, not
                the work; use LIMIT to bound the work.
            allow_full_scan: Permit an unbounded query against a `high` cost
                dataset. Leave false unless you have accepted the transfer cost.
            reason: Enable OWL 2 QL reasoning (subClassOf/subPropertyOf/
                domain/range) during evaluation.

        Returns:
            `rows` (one object per solution, variable -> `{kind, value,
            datatype?, lang?, python?}`) or `boolean` for ASK, plus `row_count`,
            `truncated`, `elapsed_seconds`, and `bytes_fetched` /
            `range_requests` so you can see what the pattern actually cost.
        """
        return query(dataset, sparql, max_rows, allow_full_scan, reason)

    @mcp.resource(
        "rete://catalog",
        name="rete dataset catalog",
        mime_type="application/json",
        tags={"rete"},
    )
    def catalog_resource() -> str:
        """The full remote-graph catalog as JSON."""
        return catalog_json()

    return mcp


def main() -> None:
    """stdio entry point: ``python -m open_pulse_sources.index._rete.mcp``."""
    logging.basicConfig(
        level=os.getenv("RETE_MCP_LOG_LEVEL", "WARNING").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # stdio transport speaks JSON-RPC on stdout — the banner would corrupt it.
    build_server().run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
