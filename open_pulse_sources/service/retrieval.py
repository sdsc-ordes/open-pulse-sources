"""Authenticated retrieval contracts retaining the extractor's established semantics.

Only explicit operations are registered. All storage, embedding and ranking live
in source-owned adapters; callers cannot select module paths or store filenames.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import logging
from importlib.metadata import PackageNotFoundError, version
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    create_model,
    field_validator,
)

from open_pulse_sources.index._rcp._http_client import RCPHttpClient
from open_pulse_sources.service.auth import verify_token

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/v2/retrieval", tags=["Retrieval"], dependencies=[Depends(verify_token)],
)
Identifier = Annotated[str, Field(min_length=1, max_length=2048)]
Identifiers = Annotated[list[Identifier], Field(max_length=200)]
IndexNames = Annotated[
    list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=100)]],
    Field(max_length=50),
]
Filters = dict[str, JsonValue]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="after")
    @classmethod
    def bound_nested_values(cls, value):
        if isinstance(value, dict) and len(json.dumps(value)) > 32768:
            raise ValueError("filter payload exceeds 32768 characters")
        return value


class SearchInput(InputModel):
    query: str = Field(min_length=1, max_length=16000)
    top_k: int | None = Field(default=None, ge=1, le=200)
    filters: Filters | None = None
    rerank: bool = False


class RecordsInput(InputModel):
    ids: Identifiers


class ChunksInput(InputModel):
    article_uuid: Identifier
    max_chunks: int = Field(default=20, ge=1, le=200)


class LineageInput(InputModel):
    repo_id: Identifier
    depth: int = Field(default=3, ge=0, le=8)


class FederatedSearchInput(InputModel):
    query: str = Field(min_length=1, max_length=16000)
    indices: IndexNames | None = None
    entity_type: Annotated[str, Field(max_length=100)] | None = None
    top_k: int = Field(default=10, ge=1, le=200)
    top_k_per_index: int = Field(default=3, ge=1, le=100)
    filters: Filters | None = None


class LookupInput(InputModel):
    identifier: Identifier
    indices: IndexNames | None = None


class GrantFiltersInput(InputModel):
    funding_instrument: Identifiers | None = None
    research_institution: Identifiers | None = None
    state: Identifiers | None = None
    main_discipline: Identifiers | None = None
    main_field_of_research: Identifiers | None = None
    call_decision_year: Annotated[list[int], Field(max_length=200)] | None = None
    country: Identifiers | None = None
    person_number: int | None = None
    person_role: Annotated[str, Field(max_length=100)] | None = None
    has_output: Identifiers | None = None
    start_from: Annotated[str, Field(max_length=32)] | None = None
    start_to: Annotated[str, Field(max_length=32)] | None = None
    end_from: Annotated[str, Field(max_length=32)] | None = None
    end_to: Annotated[str, Field(max_length=32)] | None = None


class GrantsInput(InputModel):
    filters: GrantFiltersInput
    text: Annotated[str, Field(max_length=16000)] | None = None
    sort: Literal["start_date_desc", "start_date_asc", "amount_desc", "amount_asc"] = (
        "start_date_desc"
    )
    limit: int = Field(default=20, ge=1, le=200)


class RetrievalResponse(BaseModel):
    data: list[dict[str, JsonValue]] | dict[str, JsonValue]
    service_version: str | None = None


def service_version() -> str | None:
    try:
        return version("open-pulse-sources")
    except PackageNotFoundError:
        return None


async def _provider(state, name):
    providers = getattr(state, "retrieval_providers", None)
    if providers is None:
        providers = state.retrieval_providers = {}
    if name in providers:
        return providers[name]
    # Construction has no awaits, so a given event loop cannot duplicate a pool.
    module_name = "snsf_grants" if name == "snsf_grants" else f"{name}_rag"
    module = importlib.import_module(f"open_pulse_sources.retrieval.{module_name}")
    result = (
        module.SnsfGrantsProvider()
        if name == "snsf_grants"
        else module.build_default_provider()
    )
    if result is None:
        raise HTTPException(503, "Source retrieval is unavailable")
    try:
        for client in _rcp_clients(result):
            client.start()
    except Exception:
        await _close_provider_resources([result])
        raise
    providers[name] = result
    return result


def _rcp_clients(provider):
    # Specialized clients retain their providers' existing lifecycle.
    return tuple(
        client for client in (
            getattr(provider, "_embedder", None),
            getattr(provider, "_reranker", None),
        ) if isinstance(client, RCPHttpClient)
    )


async def close_retrieval_providers(state) -> None:
    """Called by the service lifespan; close every cached retrieval resource."""
    providers = getattr(state, "retrieval_providers", {})
    await _close_provider_resources(providers.values())
    providers.clear()


async def _close_provider_resources(providers) -> None:
    seen = set()
    for provider in providers:
        for resource in (
            provider,
            getattr(getattr(provider, "_store", None), "client", None),
            *_rcp_clients(provider),
        ):
            if resource is None or id(resource) in seen:
                continue
            seen.add(id(resource))
            close = getattr(resource, "aclose", None) or getattr(
                resource, "close", None,
            )
            if callable(close):
                try:
                    result = close()
                    if inspect.isawaitable(result):
                        await result
                except Exception:
                    logger.warning("Retrieval resource cleanup failed")


RETRIEVAL_INPUTS: dict[tuple[str, str], type[InputModel]] = {}


async def execute_retrieval(name: str, method: str, payload: InputModel, state) -> RetrievalResponse:
    async def run():
        args = payload.model_dump(exclude_unset=True)
        if name == "huggingface" and method == "lineage":
            from open_pulse_sources.retrieval.huggingface_rag import lineage

            return await lineage(**args)
        provider = await _provider(state, name)
        if args.get("top_k", "absent") is None:
            args.pop("top_k")
        if name == "snsf_grants":
            from open_pulse_sources.index.snsf.facet_query import GrantFilters

            args["filters"] = GrantFilters(**args["filters"])
            return await asyncio.to_thread(provider.search, **args)
        return await getattr(provider, method)(**args)

    try:
        data = await asyncio.wait_for(run(), timeout=120)
        if name == "federated" and isinstance(data, dict) and data.get("errors"):
            data = {
                **data,
                "errors": dict.fromkeys(
                    data["errors"], "Source retrieval unavailable",
                ),
            }
        return RetrievalResponse(
            data=jsonable_encoder(data), service_version=service_version(),
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(
            "Retrieval %s.%s unavailable (%s)", name, method, type(exc).__name__,
        )
        raise HTTPException(503, "Source retrieval is unavailable") from None



def _register(name, method, input_type):
    RETRIEVAL_INPUTS[name, method] = input_type

    async def endpoint(payload, request: Request):
        return await execute_retrieval(name, method, payload, request.app.state)

    endpoint.__annotations__["payload"] = input_type
    endpoint.__name__ = f"retrieve_{name}_{method}"
    router.add_api_route(
        f"/{name}/{method}",
        endpoint,
        methods=["POST"],
        response_model=RetrievalResponse,
    )


_scopes = {
    "ror": (
        "scope_mode",
        Literal["epfl_ethz", "switzerland", "europe", "worldwide"],
        "worldwide",
    ),
    "snsf": (
        "scope_mode",
        Literal["epfl", "ethz", "eth_domain", "switzerland"],
        "switzerland",
    ),
    "openalex": (
        "collection",
        Literal["works", "authors", "institutions", "sources", "topics", "concepts"],
        "works",
    ),
    "huggingface": (
        "collection",
        Literal["models", "datasets", "spaces", "orgs"],
        "models",
    ),
    "orcid": (
        "entity_type",
        Literal["persons", "employments", "educations"],
        "persons",
    ),
    "oamonitor": ("entity_type", Annotated[str, Field(max_length=100)], "journals"),
    "infoscience": (
        "collection",
        Literal["chunks", "articles", "persons", "organizations"],
        "chunks",
    ),
    "ethz_research_collection": (
        "collection",
        Literal["chunks", "articles", "persons", "organizations"],
        "chunks",
    ),
    "renkulab": (
        "entity_types",
        Annotated[
            list[Literal["projects", "groups", "users", "data_connectors"]],
            Field(max_length=4),
        ]
        | None,
        None,
    ),
}
for _name in ("epfl_graph", "github", "swissubase", "zenodo", *_scopes):
    _model = SearchInput
    if _name in _scopes:
        _field, _annotation, _default = _scopes[_name]
        _model = create_model(
            f"{_name.title()}SearchInput",
            __base__=SearchInput,
            **{_field: (_annotation, _default)},
        )
    _register(_name, "search", _model)
for _name in ("infoscience", "ethz_research_collection"):
    _register(_name, "fetch_chunks", ChunksInput)
    _register(
        _name,
        "fetch_records",
        create_model(
            f"{_name.title()}RecordsInput",
            __base__=RecordsInput,
            collection=(Literal["articles", "persons", "organizations"], ...),
        ),
    )
_register("zenodo", "fetch_records", RecordsInput)
_register(
    "oamonitor",
    "fetch_records",
    create_model(
        "OamonitorRecordsInput",
        __base__=RecordsInput,
        entity_type=(Annotated[str, Field(max_length=100)], ...),
    ),
)
_register("huggingface", "lineage", LineageInput)
_register("federated", "search", FederatedSearchInput)
_register("federated", "lookup", LookupInput)
_register("snsf_grants", "search", GrantsInput)
