"""Authenticated, bounded source operations used by extraction clients."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from typing import Annotated, Any, Generic, Literal, TypeVar
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from open_pulse_sources.service import extractor_lookups as lookups
from open_pulse_sources.service.auth import verify_token
from open_pulse_sources.service.extractor_concepts import (
    ConceptTaggingResult,
    _enrich_disciplines_with_related,
    _extract_via_epfl_graph,
)
from open_pulse_sources.service.extractor_ingest import run_ensure_indexed

router = APIRouter(prefix="/v2/extractor", tags=["Extractor operations"], dependencies=[Depends(verify_token)])
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
ShortQuery = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class BoundedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class CategoryRequest(BoundedRequest):
    category_ids: list[Identifier] = Field(max_length=200)
    max_depth: int = Field(default=8, ge=1, le=8)


class AcronymRequest(BoundedRequest):
    acronym: ShortQuery
    limit: int = Field(default=5, ge=1, le=5)


class CommunityRequest(BoundedRequest):
    query: ShortQuery
    limit: int = Field(default=5, ge=1, le=5)


class RelatedOptions(BoundedRequest):
    related_top_disciplines: int = Field(default=3, ge=1, le=10)
    related_top_topics: int = Field(default=3, ge=1, le=10)
    related_top_n: int = Field(default=5, ge=1, le=20)


class ConceptsRequest(RelatedOptions):
    readme: str = Field(min_length=1, max_length=64000)
    max_concepts: int = Field(default=25, ge=1, le=100)
    max_keywords: int = Field(default=25, ge=1, le=100)
    min_score: float = 0.0
    enrich_with_disciplines: bool = True
    max_disciplines: int = Field(default=10, ge=1, le=25)
    discipline_top_concepts: int = Field(default=6, ge=1, le=25)
    discipline_top_n: int = Field(default=3, ge=1, le=10)
    enable_related_openalex: bool = False


class RelatedRequest(RelatedOptions):
    disciplines: list[dict[str, Any]] = Field(max_length=25)

    @model_validator(mode="after")
    def bounded_disciplines(self):
        if len(json.dumps(self.disciplines)) > 100_000:
            raise ValueError("Discipline annotation payload is too large")
        for discipline in self.disciplines:
            category = discipline.get("category_id")
            if category is not None and (not isinstance(category, str) or len(category) > 256):
                raise ValueError("Invalid category_id")
        return self


class EnsureIndexedRequest(BoundedRequest):
    index: Literal["github_repos", "github_users", "github_organizations"]
    target: Identifier
    skip_existing: bool = True
    embed: bool = False

    @model_validator(mode="after")
    def valid_target(self):
        login = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
        pattern = login + r"/[A-Za-z0-9_.-]{1,100}" if self.index == "github_repos" else login
        if not re.fullmatch(pattern, self.target):
            raise ValueError("Expected a GitHub owner/repository or account login")
        return self


class CategoryRow(BaseModel):
    category_id: str
    wikidata_qid: str | None
    parent_id: str | None


class CategoriesData(BaseModel):
    categories: list[CategoryRow] = Field(max_length=1600)


class InfoscienceRecord(BaseModel):
    org_uuid: str
    name: str | None
    acronym: str | None
    parent_org_uuid: str | None
    url: str | None


class InfoscienceData(BaseModel):
    records: list[InfoscienceRecord] = Field(max_length=5)


class CommunityRecord(BaseModel):
    community_id: str
    source_slug: str | None
    parent_org: str | None
    title: str | None
    description: str | None
    url: str | None


class CommunitiesData(BaseModel):
    records: list[CommunityRecord] = Field(max_length=5)


class RelatedData(BaseModel):
    disciplines: list[dict[str, Any]]
    warnings: list[str]


Data = TypeVar("Data")


class OperationResponse(BaseModel, Generic[Data]):
    data: Data
    service_version: str | None


def service_version() -> str | None:
    try:
        return version("open-pulse-sources")
    except PackageNotFoundError:
        return None


async def _call(function, **kwargs):
    try:
        return await asyncio.to_thread(function, **kwargs)
    except Exception as exc:
        # Source failures are distinguishable from successful empty matches.
        # Do not expose upstream request URLs, filesystem paths or credentials.
        raise HTTPException(503, "Source operation unavailable") from exc


@router.post("/category-ancestors", response_model=OperationResponse[CategoriesData])
async def category_ancestors(payload: CategoryRequest):
    data = await _call(lookups.category_ancestors, **payload.model_dump())
    return {"data": data, "service_version": service_version()}


@router.post("/infoscience-acronym", response_model=OperationResponse[InfoscienceData])
async def infoscience_acronym(payload: AcronymRequest):
    data = await _call(lookups.infoscience_acronym, **payload.model_dump())
    return {"data": data, "service_version": service_version()}


@router.post("/zenodo-community", response_model=OperationResponse[CommunitiesData])
async def zenodo_community(payload: CommunityRequest):
    data = await _call(lookups.zenodo_community, **payload.model_dump())
    return {"data": data, "service_version": service_version()}


def _enrich(disciplines, payload):
    warnings: list[str] = []
    _enrich_disciplines_with_related(
        disciplines, top_disciplines=payload.related_top_disciplines,
        top_topics=payload.related_top_topics, top_n=payload.related_top_n,
        warnings=warnings,
    )
    return {"disciplines": disciplines, "warnings": warnings}


@router.post("/epfl-concepts", response_model=OperationResponse[ConceptTaggingResult])
async def epfl_concepts(payload: ConceptsRequest):
    kwargs = payload.model_dump(exclude={
        "related_top_disciplines", "related_top_topics", "related_top_n", "enable_related_openalex",
    })
    data = await _call(_extract_via_epfl_graph, **kwargs)
    if payload.enable_related_openalex and data.disciplines:
        enriched = await _call(_enrich, disciplines=data.disciplines, payload=payload)
        data.warnings.extend(enriched["warnings"])
    return {"data": data, "service_version": service_version()}


@router.post("/epfl-related", response_model=OperationResponse[RelatedData])
async def epfl_related(payload: RelatedRequest):
    data = await _call(_enrich, disciplines=payload.disciplines, payload=payload)
    return {"data": data, "service_version": service_version()}


class AcceptedData(BaseModel):
    job_id: str
    status: Literal["pending"]
    status_url: str


@router.post("/ensure-indexed", status_code=202, response_model=OperationResponse[AcceptedData])
async def ensure_indexed(payload: EnsureIndexedRequest, request: Request):
    from open_pulse_sources.service.api import (
        _resolve_index_ingest_job_store,
        _track_background_task,
    )
    from open_pulse_sources.service.api_models import (
        IndexIngestJob,
        IndexIngestJobStatus,
    )

    job_store = _resolve_index_ingest_job_store(request)
    if job_store is None:
        raise HTTPException(503, "Index ingest job store unavailable")
    job_id = str(uuid4())
    job_store.set(IndexIngestJob(
        job_id=job_id, index_name=payload.index, status=IndexIngestJobStatus.PENDING,
        request=payload.model_dump(), submitted_at=datetime.now(timezone.utc),
    ))
    task = asyncio.create_task(run_ensure_indexed(
        payload=payload, app_state=request.app.state, job_store=job_store, job_id=job_id,
    ))
    _track_background_task(request, task)
    return {"data": {
        "job_id": job_id, "status": "pending", "status_url": f"/v2/indices/jobs/{job_id}",
    }, "service_version": service_version()}


async def close_extractor_jobs(app_state: Any) -> None:
    """Drain accepted jobs before closing cached service resources.

    Management and ensure-indexed jobs share the tracked task set. Do not
    cancel their worker-thread writes: cancellation cannot stop DuckDB or
    upstream I/O already running in a thread, and releasing its writer lock
    early could let another job use the same connection concurrently.
    """
    tasks = getattr(app_state, "_v2_job_tasks", None)
    while tasks:
        pending = tuple(tasks)
        await asyncio.gather(*pending, return_exceptions=True)
        # Done callbacks normally remove these; explicit cleanup also handles
        # callers which populated the task set without the tracking helper.
        tasks.difference_update(task for task in pending if task.done())
