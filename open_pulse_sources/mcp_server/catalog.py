"""Curated source tools; HTTP and MCP execute the same bounded operations."""

from __future__ import annotations

from functools import partial

from pydantic import Field, create_model

from open_pulse_sources.mcp_server.spec import ToolSpec
from open_pulse_sources.service import extractor, retrieval

SEARCH_DESCRIPTIONS = {
    "github": "Find indexed GitHub repositories by topic, README content or metadata.",
    "infoscience": "Find EPFL publications, people, units or article chunks in Infoscience; fetch promising hits by ID.",
    "ethz_research_collection": "Find ETH Zurich publications, researchers, organizations or article chunks; fetch promising hits by ID.",
    "huggingface": "Find indexed Hugging Face models, datasets, spaces or organizations.",
    "openalex": "Find research works, authors, institutions, venues or topics in OpenAlex.",
    "ror": "Find research organizations in ROR, optionally restricted to a geographic scope.",
    "orcid": "Find researchers, employments or education records in the ORCID index.",
    "snsf": "Find Swiss National Science Foundation records within a funding scope.",
    "zenodo": "Find indexed Zenodo research deposits and communities; hydrate matching record IDs.",
    "swissubase": "Find research datasets indexed from SWISSUbase.",
    "renkulab": "Find RenkuLab projects, groups, users and data connectors.",
    "oamonitor": "Find Open Access Monitor journals, publications, publishers or organizations.",
    "epfl_graph": "Find EPFL research disciplines by semantic similarity to a topic.",
}


async def _retrieve(payload, state, *, provider, method):
    # HTTP preserves omitted provider defaults; MCP advertises explicit tool
    # defaults, which must reach the provider even when omitted by the caller.
    payload = retrieval.RETRIEVAL_INPUTS[provider, method].model_validate(
        payload.model_dump(),
    )
    result = await retrieval.execute_retrieval(provider, method, payload, state)
    return result.data


async def _grants(payload, state):
    arguments = payload.model_dump()
    search = {key: arguments.pop(key) for key in ("text", "sort", "limit")}
    request = retrieval.GrantsInput(filters=arguments, **search)
    return await _retrieve(request, state, provider="snsf_grants", method="search")


def retrieval_tools() -> list[ToolSpec]:
    tools = []
    for (provider, method), model in retrieval.RETRIEVAL_INPUTS.items():
        name = f"search_{provider}_rag"
        description = SEARCH_DESCRIPTIONS.get(provider, "Search source records.")
        handler = partial(_retrieve, provider=provider, method=method)
        if method == "search" and provider in SEARCH_DESCRIPTIONS:
            # The HTTP provider can choose its own default; GME's named tools use 10.
            model = create_model(
                f"MCP{model.__name__}",
                __base__=model,
                top_k=(int, Field(default=10, ge=1, le=200)),
            )
            description += " Search returns thin hits. Filters are allowlisted by the source; rerank may call the configured model."
        if provider == "epfl_graph":
            name = "search_epfl_graph_disciplines"
        elif method in {"fetch_records", "fetch_chunks"}:
            suffix = method.removeprefix("fetch_")
            name = f"fetch_{provider}_{suffix}"
            description = f"Fetch full {suffix} from {provider} using IDs returned by search; batch sizes are bounded."
        elif method == "lineage":
            name = "lineage_huggingface"
            description = "Walk indexed Hugging Face model ancestors and descendants. Uses stored lineage without embeddings or reranking."
        elif provider == "federated":
            name = (
                "search_federated_rag"
                if method == "search"
                else "lookup_entity_federated"
            )
            description = (
                "Search across selected source indices."
                if method == "search"
                else "Resolve an ORCID, ROR, DOI or repository identifier across selected source indices."
            )
        elif provider == "snsf_grants":
            name = "search_snsf_grants"
            description = "Search SNSF grants with structured funding, institution, person, date and output filters, plus optional free text."
            model = create_model(
                "MCPGrantsInput",
                __base__=retrieval.GrantFiltersInput,
                **{
                    key: (field.annotation, field)
                    for key, field in retrieval.GrantsInput.model_fields.items()
                    if key != "filters"
                },
            )
            handler = _grants
        tools.append(
            ToolSpec(
                name=name,
                description=description,
                input_model=model,
                handler=handler,
                tags={provider, "retrieval"},
            ),
        )
    return tools


async def _source_fact(payload, _state, *, operation):
    result = await operation(payload)
    return result["data"]


def source_fact_tools() -> list[ToolSpec]:
    operations = (
        (
            "get_category_ancestors",
            "Resolve indexed discipline ancestry.",
            extractor.CategoryRequest,
            extractor.category_ancestors,
        ),
        (
            "lookup_infoscience_acronym",
            "Find an EPFL organizational unit by its exact acronym.",
            extractor.AcronymRequest,
            extractor.infoscience_acronym,
        ),
        (
            "lookup_zenodo_community",
            "Find indexed Zenodo communities by name.",
            extractor.CommunityRequest,
            extractor.zenodo_community,
        ),
        (
            "annotate_epfl_concepts",
            "Annotate text with EPFL concepts and disciplines using the configured source backend.",
            extractor.ConceptsRequest,
            extractor.epfl_concepts,
        ),
        (
            "get_related_research",
            "Enrich discipline annotations with related OpenAlex research records.",
            extractor.RelatedRequest,
            extractor.epfl_related,
        ),
    )
    return [
        ToolSpec(
            name=name,
            description=description,
            input_model=model,
            handler=partial(_source_fact, operation=operation),
            tags={"source-facts"},
        )
        for name, description, model, operation in operations
    ]
