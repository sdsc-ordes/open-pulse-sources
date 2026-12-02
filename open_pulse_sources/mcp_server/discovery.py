"""Generic discovery/search adapters over the existing read-only HTTP handlers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Annotated

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import Field, JsonValue

from open_pulse_sources.mcp_server.spec import ToolSpec
from open_pulse_sources.service import api
from open_pulse_sources.service.api_models import IndexSearchRequest
from open_pulse_sources.service.retrieval import InputModel


class SearchRequest(IndexSearchRequest, InputModel):
    filter_payload: dict[str, JsonValue] | None = None
    target: Annotated[str, Field(max_length=100)] | None = None


class SearchInput(InputModel):
    index: str = Field(min_length=1, max_length=100, pattern=r"^[a-z][a-z0-9_]*$")
    request: SearchRequest


async def _list_sources(payload, state):
    return {
        "status": "ok",
        "sources": await api.get_manifest(_token="", sources=False),
        "hits": [],
        "metadata": {},
    }


async def _search_sources(payload, state):
    # Only exact, static search routes are eligible. Admin and ingest routes
    # cannot be addressed through this tool. HTTP auth already ran at MCP ingress.
    path = f"/v2/indices/{payload.index}/search"
    endpoint = next(
        (
            route.endpoint
            for route in api.router.routes
            if route.path == path and "POST" in route.methods
        ),
        None,
    )
    if endpoint is None:
        return {
            "status": "unsupported",
            "index_name": payload.index,
            "hits": [],
            "sources": [],
            "metadata": {},
        }
    request = Request({"type": "http", "app": SimpleNamespace(state=state)})
    result = await endpoint(payload=payload.request, request=request, _token="")
    if isinstance(result, JSONResponse):
        raise RuntimeError("Source index unavailable")
    return {
        "status": "ok" if result.hits else "no_matches",
        "index_name": result.index_name,
        "hits": [hit.model_dump(mode="json", exclude_none=True) for hit in result.hits],
        "sources": [],
        "metadata": result.extra or {},
    }


def discovery_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="list_sources",
            description="List source stores and entity types. Presence does not guarantee a configured search backend.",
            input_model=InputModel,
            handler=_list_sources,
            tags={"discovery"},
        ),
        ToolSpec(
            name="search_sources",
            description="Search one source store discovered with list_sources. Pass query, top_k and optional target/filter_payload inside request. Returns ok, no_matches or unsupported; backend failures are MCP errors.",
            input_model=SearchInput,
            handler=_search_sources,
            tags={"retrieval"},
        ),
    ]
