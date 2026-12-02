"""Bounded source lookups retaining GME's source-tool names and payloads.

These tools return source facts, never extraction/ontology entities. GitHub
repository metadata comes directly from REST rather than GME's gimie bridge.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Annotated, Literal
from urllib.parse import urlparse

import requests
from pydantic import BaseModel, ConfigDict, Field, field_validator

from open_pulse_sources.mcp_server.spec import ToolSpec


class DirectInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class QueryInput(DirectInput):
    query: str = Field(min_length=1, max_length=2000)


class RepositoryInput(DirectInput):
    full_name: str = Field(min_length=3, max_length=200)

    @field_validator("full_name")
    @classmethod
    def repository_handle(cls, value):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value) or any(
            part in {".", ".."} for part in value.split("/")
        ):
            raise ValueError("Expected a GitHub owner/repository handle")
        return value


class RepositorySectionInput(RepositoryInput):
    section: Literal["metadata", "readme", "releases", "aux_files"] = "metadata"


class DependenciesInput(RepositoryInput):
    ecosystem: Annotated[str, Field(max_length=100)] | None = None
    name_contains: Annotated[str, Field(max_length=200)] | None = None
    limit: int = Field(default=50, ge=1, le=500)


def _organization_login(value):
    candidate = value.removeprefix("@")
    if "://" in candidate:
        parsed = urlparse(candidate)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.netloc.lower() not in {"github.com", "www.github.com"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Expected a GitHub organization login or URL")
        candidate = parsed.path.strip("/")
    login = candidate.split("/", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}", login):
        raise ValueError("Expected a GitHub organization login")
    return login


class OrganizationInput(DirectInput):
    org_name: str = Field(min_length=1, max_length=300)

    @field_validator("org_name")
    @classmethod
    def github_organization(cls, value):
        _organization_login(value)
        return value


class OrcidInput(DirectInput):
    orcid_id: str = Field(min_length=19, max_length=50)

    @field_validator("orcid_id")
    @classmethod
    def valid_orcid(cls, value):
        from open_pulse_sources.common.providers.orcid_provider import RealORCIDProvider

        return RealORCIDProvider._normalize_orcid(value)  # noqa: SLF001 - reuse provider checksum validation


class OrcidSearchInput(QueryInput):
    rows: int = Field(default=50, ge=1, le=200)
    start: int = Field(default=0, ge=0, le=10000)


def _provider(state, name):
    providers = getattr(state, "retrieval_providers", None)
    if providers is None:
        providers = state.retrieval_providers = {}
    key = f"direct_{name}"
    if key not in providers:
        if name == "github":
            from open_pulse_sources.mcp_server.direct_github import DirectGitHubProvider

            provider = DirectGitHubProvider()
        elif name == "ror":
            from open_pulse_sources.common.providers.ror_provider import RealRORProvider

            # Construct the session on the event loop before worker threads
            # can race the provider's lazy session initializer.
            provider = RealRORProvider(session=requests.Session())
        elif name == "orcid":
            from open_pulse_sources.common.providers.orcid_provider import (
                RealORCIDProvider,
            )

            provider = RealORCIDProvider(session=requests.Session())
        elif name == "orcid_rag":
            from open_pulse_sources.retrieval.orcid_rag import build_default_provider

            provider = build_default_provider()
        elif name == "infoscience":
            from open_pulse_sources.common.providers.infoscience_provider import (
                RealInfoscienceProvider,
            )

            provider = RealInfoscienceProvider()
        else:
            raise ValueError("Unknown direct source")
        providers[key] = provider
    return providers[key]


async def _repository(payload, state):
    methods = {
        "metadata": "get_repository",
        "readme": "get_repository_readme",
        "releases": "get_repository_releases",
        "aux_files": "get_repository_aux_files",
    }
    data = await asyncio.to_thread(
        getattr(_provider(state, "github"), methods[payload.section]),
        payload.full_name,
    )
    content = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return {
        "source_url": f"https://github.com/{payload.full_name}",
        "section": payload.section,
        "content": content[:12000],
        "truncated": len(content) > 12000,
    }


async def _organization(payload, state):
    from open_pulse_sources.mcp_server.direct_organization import (
        shape_organization_profile,
    )

    login = _organization_login(payload.org_name)
    result = {
        "query": payload.org_name,
        "normalized_org_name": login,
        "organization": None,
    }
    try:
        data = await asyncio.to_thread(
            _provider(state, "github").get_organization, login,
        )
    except Exception:
        return {**result, "error": "source_lookup_failed"}
    if not isinstance(data, dict):
        return {**result, "error": "invalid_provider_payload"}
    return {**result, "organization": shape_organization_profile(login, data)}


async def _dependencies(payload, state):
    entries = await asyncio.to_thread(
        _provider(state, "github").get_repository_sbom, payload.full_name,
    )
    ecosystem = (payload.ecosystem or "").lower()
    name = (payload.name_contains or "").lower()
    result = []
    for entry in entries or []:
        if ecosystem and str(entry.get("ecosystem", "")).lower() != ecosystem:
            continue
        if name and name not in str(entry.get("name", "")).lower():
            continue
        result.append(dict(entry))
        if len(result) >= payload.limit:
            break
    return result


async def _orcid_record(payload, state):
    record = await asyncio.to_thread(
        _provider(state, "orcid").get_person_by_orcid, payload.orcid_id,
    )
    return {
        "orcid_id": record.get("orcid_id"),
        "name": record.get("name"),
        "employment": record.get("employment", []),
        "education": record.get("education", []),
        "affiliations": record.get("affiliations", []),
    }


async def _query_orcid(payload, state):
    if payload.start == 0:
        try:
            rag = _provider(state, "orcid_rag")
            hits = (
                await rag.search(
                    payload.query,
                    entity_type="persons",
                    top_k=max(payload.rows, 25),
                    rerank=True,
                )
                if rag is not None
                else []
            )
        except Exception:
            hits = []
        if hits:
            return [
                {
                    "orcid_id": hit.get("orcid_id"),
                    "given_names": [hit["given_name"]] if hit.get("given_name") else [],
                    "family_names": [hit["family_name"]]
                    if hit.get("family_name")
                    else [],
                    "credit_name": hit.get("display_name"),
                    "other_names": [],
                    "institution_names": [],
                    "emails": [],
                    "source": "rag",
                }
                for hit in hits[: payload.rows]
            ]
    hits = await asyncio.to_thread(
        _provider(state, "orcid").search_persons,
        payload.query,
        rows=payload.rows,
        start=payload.start,
    )
    return [{**hit, "source": "orcid_api"} for hit in hits]


def _search_handler(provider_name, method, fields=None, list_fields=()):
    async def handler(payload, state):
        results = await asyncio.to_thread(
            getattr(_provider(state, provider_name), method), payload.query,
        )
        if fields is None:
            return results
        return [
            {
                field: record.get(field, [] if field in list_fields else None)
                for field in fields
            }
            for record in results
            if isinstance(record, dict)
        ]

    return handler


async def _organization_identity(payload, state):
    from open_pulse_sources.mcp_server.direct_organization import (
        search_organization_identity,
    )

    return await asyncio.to_thread(
        search_organization_identity,
        payload.query,
        _provider(state, "ror"),
        _provider(state, "infoscience"),
    )


def direct_tools() -> list[ToolSpec]:
    """Explicit read-only catalog; no SQL, arbitrary URLs, or ontology tools."""
    definitions = [
        (
            "fetch_github_repository",
            RepositorySectionInput,
            _repository,
            "github",
            (
                "Read GitHub repository REST metadata, README, releases or curated citation/config files by owner/repo. "
                "Returns source_url, section, bounded content and truncated. Metadata is upstream REST, without gimie/ontology extraction."
            ),
        ),
        (
            "get_github_organization_metadata",
            OrganizationInput,
            _organization,
            "github",
            "Read a GitHub organization profile by login, @handle, GitHub URL or owner/repo.",
        ),
        (
            "query_dependencies",
            DependenciesInput,
            _dependencies,
            "github",
            "Read GitHub SPDX dependency packages; filter by ecosystem and name. Returns name, ecosystem, version and spdxId.",
        ),
        (
            "get_orcid_record",
            OrcidInput,
            _orcid_record,
            "orcid",
            "Read an ORCID profile, including name, employment, education and affiliations.",
        ),
        (
            "query_orcid",
            OrcidSearchInput,
            _query_orcid,
            "orcid",
            "Find ORCID people by name; indexed semantic search first, live expanded search fallback. Pagination uses live search.",
        ),
        (
            "search_ror_organizations",
            QueryInput,
            _search_handler("ror", "search_organizations"),
            "ror",
            "Search the live ROR registry by organization name or acronym.",
        ),
        (
            "search_infoscience_person",
            QueryInput,
            _search_handler(
                "infoscience",
                "search_person",
                (
                    "infosciencePersonIdentifier",
                    "name",
                    "orcid",
                    "affiliations",
                    "profileUrl",
                    "score",
                ),
                ("affiliations",),
            ),
            "infoscience",
            "Search live Infoscience person records, returning identifiers, names, ORCID and affiliations.",
        ),
        (
            "search_infoscience_orgunit",
            QueryInput,
            _search_handler("infoscience", "search_orgunit"),
            "infoscience",
            "Search live Infoscience organization units, with identifiers, names and parent hints.",
        ),
        (
            "search_infoscience_publications",
            QueryInput,
            _search_handler(
                "infoscience",
                "search_publications",
                (
                    "infosciencePublicationIdentifier",
                    "title",
                    "authors",
                    "publicationDate",
                    "doi",
                    "url",
                    "sourceOrganization",
                ),
                ("authors",),
            ),
            "infoscience",
            "Search live Infoscience publications, returning identifiers, titles, authors, dates, DOI and URL.",
        ),
        (
            "search_organization_identity",
            QueryInput,
            _organization_identity,
            "organization",
            "Search ROR and Infoscience with bounded query expansion; report candidates and normalized-name matches.",
        ),
    ]
    return [
        ToolSpec(
            name=name,
            input_model=model,
            handler=handler,
            description=description,
            tags={"direct", "read", source},
        )
        for name, model, handler, source, description in definitions
    ]
