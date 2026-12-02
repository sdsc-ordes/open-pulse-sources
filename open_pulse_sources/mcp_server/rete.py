"""Remote ``.rete`` graph tools on the read-only MCP, beside ``/v2/rete/*``.

The same four operations as the stdio server in ``index/_rete/mcp.py``, which
owns their behaviour: these specs only adapt them to the service's tool
contract. Every operation reads; queries are SELECT/ASK/CONSTRUCT/DESCRIBE over
immutable files and are cost-guarded. Errors come back as data (``{"error":
...}``) so an agent can correct a query. The module imports the Rete code only
when a tool runs, so a deployment without ``rete-graph`` keeps the other tools.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from open_pulse_sources.mcp_server.spec import ToolSpec

DatasetKey = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListInput(_Input):
    group: Annotated[str, StringConstraints(max_length=50)] | None = None
    mirrors_index: Annotated[str, StringConstraints(max_length=100)] | None = None
    max_query_cost: Literal["low", "medium", "high", "unknown"] | None = None


class DatasetInput(_Input):
    dataset: DatasetKey


class DescribeInput(DatasetInput):
    include_examples: bool = True


class QueryInput(DatasetInput):
    sparql: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000),
    ]
    max_rows: int = Field(default=1000, ge=1, le=10_000)
    allow_full_scan: bool = False
    reason: bool = False


def _operations() -> Any:
    from open_pulse_sources.index._rete import mcp as operations

    return operations


async def _list(payload: ListInput, _state: Any) -> dict[str, Any]:
    return await asyncio.to_thread(_operations().list_datasets, **payload.model_dump())


async def _describe(payload: DescribeInput, _state: Any) -> dict[str, Any]:
    return await asyncio.to_thread(_operations().describe, **payload.model_dump())


async def _starters(payload: DatasetInput, _state: Any) -> dict[str, Any]:
    return await asyncio.to_thread(_operations().starter_queries, payload.dataset)


async def _query(payload: QueryInput, _state: Any) -> dict[str, Any]:
    return await asyncio.to_thread(_operations().query, **payload.model_dump())


def rete_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="list_rete_datasets",
            description=(
                "List the remote RDF graphs (.rete files) available to query, "
                "with their size and query cost. Reads a local catalog, no "
                "network; call this first. Filter by group (core, coverage, "
                "citations, supply-chain), by the local index a graph mirrors, "
                "or by maximum query cost."
            ),
            input_model=ListInput,
            handler=_list,
            tags={"rete", "discovery"},
        ),
        ToolSpec(
            name="describe_rete_dataset",
            description=(
                "Inspect one remote graph: quad and term counts, vocabularies, "
                "top predicates and classes, and optionally its starter "
                "queries. Reads only the file header, so it is cheap even for "
                "multi-GB graphs; use it before writing SPARQL."
            ),
            input_model=DescribeInput,
            handler=_describe,
            tags={"rete", "discovery"},
        ),
        ToolSpec(
            name="rete_starter_queries",
            description=(
                "The working SPARQL queries a remote graph ships inside itself, "
                "as {title, question, sparql}. The fastest way to learn its "
                "vocabulary: adapt one rather than guessing predicate IRIs."
            ),
            input_model=DatasetInput,
            handler=_starters,
            tags={"rete", "discovery"},
        ),
        ToolSpec(
            name="query_rete",
            description=(
                "Run read-only SPARQL (SELECT, ASK, CONSTRUCT, DESCRIBE) against "
                "one remote graph over HTTP range reads. Write selective "
                "queries: bind a subject or object and always use LIMIT. A "
                "bound lookup on a 17.5 GB graph takes about a second; an "
                "unbounded aggregate takes minutes and gigabytes, and is "
                "refused on high-cost graphs unless allow_full_scan is true. "
                "Returns rows, bytes_fetched and range_requests; errors come "
                "back as {error, detail}."
            ),
            input_model=QueryInput,
            handler=_query,
            tags={"rete", "query"},
        ),
    ]
