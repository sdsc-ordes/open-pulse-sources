"""Authenticated provider-shaped access to operator-owned, read-only Rete files."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from open_pulse_sources.service.auth import verify_token
from open_pulse_sources.service.scholar_catalog import UpstreamSource
from open_pulse_sources.service.snapshot_runtime import (
    ReteExecutor,
    SnapshotQueueFull,
    SnapshotQueueTimeout,
)

router = APIRouter(prefix="/v2/snapshots", tags=["Snapshot retrieval"], dependencies=[Depends(verify_token)])
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SearchInput(StrictModel):
    query: Text
    rows: int = Field(default=50, ge=1, le=100)
    start: int = Field(default=0, ge=0, le=10000)


class RorInput(StrictModel):
    ror_id: Annotated[str, StringConstraints(pattern=r"^(https://ror.org/)?0[a-z0-9]{6}[0-9]{2}$")]


class OrcidInput(StrictModel):
    orcid_id: Annotated[str, StringConstraints(pattern=r"^(https://orcid.org/)?[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]$")]


class RorSearchInput(StrictModel):
    query: Text
    top_k: int = Field(default=10, ge=1, le=100)
    scope_mode: Literal["worldwide", "switzerland", "europe", "epfl_ethz"] = "worldwide"
    filters: dict[str, str] | None = Field(default=None, max_length=1)
    rerank: bool = False


INPUTS = {"search": SearchInput, "ror_id": RorInput, "orcid_id": OrcidInput, "ror_search": RorSearchInput}


class QueryMapping(StrictModel):
    sparql: str = Field(min_length=1, max_length=32000)
    adapter: Literal["ror", "ror_rag", "orcid", "orcid_triples", "orcid_search", "infoscience_person", "infoscience_orgunit", "infoscience_publication"]
    input: Literal["search", "ror_id", "orcid_id", "ror_search"]
    single: bool = False
    query_mode: Literal["substring", "exact"] = "substring"
    followup_sparql: str | None = Field(default=None, min_length=1, max_length=32000)
    strategy: Literal["template", "bounded_hydration"] = "template"
    candidate_sparql: str | None = Field(default=None, min_length=1, max_length=32000)

    @model_validator(mode="after")
    def read_only_query(self):
        for template in (self.sparql, self.followup_sparql, self.candidate_sparql):
            if template:
                self._validate_template(template)
        if self.strategy == "bounded_hydration" and not self.candidate_sparql:
            raise ValueError("Bounded hydration requires a candidate query")
        return self

    @staticmethod
    def _validate_template(template: str) -> None:
        # Configuration is trusted, but reject accidental writes/federation.
        query = re.sub(r"(?im)^\s*PREFIX\s+\w*:\s*<[^>]+>\s*", "", template).lstrip()
        if not query.upper().startswith("SELECT ") or re.search(r"\b(SERVICE|LOAD|INSERT|DELETE|CLEAR|DROP|CREATE|MOVE|COPY|ADD)\b", query, re.IGNORECASE):
            raise ValueError("Snapshot mappings must be local SELECT queries")
        if not re.search(r"\bLIMIT\s+(?:\d+|\{\{rows\}\})", query, re.IGNORECASE):
            raise ValueError("Snapshot mappings require a bounded LIMIT")
        placeholders = set(re.findall(r"\{\{(\w+)\}\}", query))
        allowed = {"query", "query_anchor", "rows", "start", "ror_id", "orcid_id", "orcid_iri"}
        if placeholders - allowed:
            raise ValueError("Unknown query placeholder")


class SnapshotSource(StrictModel):
    path: str = Field(min_length=1)
    id: str = Field(min_length=1, max_length=256)
    version: str = Field(min_length=1, max_length=256)
    upstream: list[UpstreamSource] = Field(default_factory=list)
    max_concurrent: int = Field(default=1, ge=1, le=8)
    queries: dict[str, QueryMapping]

    @model_validator(mode="after")
    def local_file_only(self):
        if "://" in self.path or not self.path.endswith(".rete"):
            raise ValueError("Snapshot paths must name local .rete files")
        return self


class SnapshotRegistry(StrictModel):
    revision: str = Field(min_length=1, max_length=256)
    executable: str = "rete"
    timeout_seconds: float = Field(default=20, gt=0, le=120)
    max_concurrent: int = Field(default=2, ge=1, le=8)
    queue_timeout_seconds: float = Field(default=20, gt=0, le=120)
    max_queued: int = Field(default=32, ge=0, le=1024)
    cache_max_entries: int = Field(default=256, ge=0, le=10000)
    cache_max_bytes: int = Field(default=16_777_216, ge=0, le=268_435_456)
    cache_ttl_seconds: float = Field(default=300, gt=0, le=86400)
    memory_budget_mb: int = Field(default=256, ge=32, le=4096)
    max_output_bytes: int = Field(default=4_000_000, ge=1024, le=16_000_000)
    sources: dict[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=100)], SnapshotSource]


def load_registry() -> SnapshotRegistry:
    try:
        path = Path(os.environ.get("SNAPSHOT_REGISTRY_PATH", "config/snapshots.yaml"))
        return SnapshotRegistry.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise HTTPException(503, "Snapshot registry unavailable or invalid") from exc


def file_identity(source: SnapshotSource) -> dict[str, Any]:
    try:
        path = Path(source.path)
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            header = handle.read(4096)
            after = os.fstat(handle.fileno())
        current = path.stat()
        def signature(value):
            return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        if signature(stat) != signature(after) or signature(stat) != signature(current):
            return {"available": False}
        return {"available": True, "device": stat.st_dev, "inode": stat.st_ino, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns, "header_sha256": hashlib.sha256(header).hexdigest()}
    except OSError:
        return {"available": False}


def descriptor(name: str, source: SnapshotSource, identity: dict[str, Any]) -> dict[str, Any]:
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
    result: dict[str, Any] = {"source": name, "id": f"{source.id}:{digest}", "version": f"{source.version}+{digest}"}
    if source.upstream:
        result["upstream"] = [upstream.model_dump() for upstream in source.upstream]
    return result


def envelope(data: Any, snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        build = version("open-pulse-sources")
    except PackageNotFoundError:
        build = None
    return {"data": data, "service_version": build, "snapshots": snapshots}


@router.get("/manifest")
async def manifest() -> dict[str, Any]:
    registry = await asyncio.to_thread(load_registry)
    identities = {name: await asyncio.to_thread(file_identity, source) for name, source in registry.sources.items()}
    fingerprint = hashlib.sha256(json.dumps({"registry": registry.model_dump(), "files": identities}, sort_keys=True).encode()).hexdigest()
    sources = {name: {**descriptor(name, source, identities[name]), "available": identities[name]["available"], "methods": sorted(source.queries)} for name, source in registry.sources.items()}
    return envelope({"fingerprint": fingerprint, "sources": sources}, [descriptor(name, source, identities[name]) for name, source in registry.sources.items() if identities[name]["available"]])


def render_query(mapping: QueryMapping, values: dict[str, Any], template: str | None = None) -> str:
    args = {"rows": values.get("rows", values.get("top_k", 50)), "start": values.get("start", 0), **values}
    if "query" in args and mapping.query_mode == "substring":
        args["query"] = args["query"].casefold()
    if "ror_id" in args:
        args["ror_id"] = args["ror_id"].removeprefix("https://ror.org/")
    if "orcid_id" in args:
        args["orcid_id"] = args["orcid_id"].removeprefix("https://orcid.org/")
    # JSON string escapes are valid SPARQL short-string escapes, including
    # quotes, newlines and Unicode. Replacement never re-processes input.
    def replace(match):
        key = match.group(1)
        if key == "orcid_iri":
            # Revalidate at this boundary as render_query is independently callable.
            identifier = OrcidInput(orcid_id=args["orcid_id"]).orcid_id
            return f"<https://orcid.org/{identifier}>"
        return json.dumps(args[key], ensure_ascii=True)
    return re.sub(r"\{\{(\w+)\}\}", replace, template or mapping.sparql)



@router.post("/{provider}/{method}")
async def operation(provider: str, method: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    registry = await asyncio.to_thread(load_registry)
    source = registry.sources.get(provider)
    mapping = source.queries.get(method) if source else None
    if source is None or mapping is None:
        raise HTTPException(501, "Snapshot operation is not mapped")
    try:
        args = INPUTS[mapping.input].model_validate(payload).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, "Invalid snapshot operation arguments") from exc
    if mapping.input == "ror_search" and (args["scope_mode"] != "worldwide" or args["filters"] or args["rerank"]):
        raise HTTPException(501, "Snapshot search supports worldwide lexical search without filters or reranking")
    if mapping.query_mode == "exact" and re.search(r'[:*?"()]|\b(?:AND|OR|NOT)\b', args.get("query", "")):
        raise HTTPException(501, "Snapshot search supports exact names; structured search is not mapped")
    identity = await asyncio.to_thread(file_identity, source)
    if not identity["available"]:
        raise HTTPException(503, "Snapshot file unavailable")
    executor = getattr(request.app.state, "snapshot_executor", None)
    if executor is None:
        executor = ReteExecutor(registry.max_concurrent)
        request.app.state.snapshot_executor = executor
    # The observed identity and complete operator mapping/configuration isolate
    # cache entries across file replacement, template changes and deployments.
    normalized_args = dict(args)
    if mapping.query_mode == "substring" and "query" in normalized_args:
        normalized_args["query"] = normalized_args["query"].casefold()
    for field, prefix in (("ror_id", "https://ror.org/"), ("orcid_id", "https://orcid.org/")):
        if field in normalized_args:
            normalized_args[field] = normalized_args[field].removeprefix(prefix)
    key = hashlib.sha256(json.dumps({
        "runtime_version": 1, "registry": registry.model_dump(), "provider": provider,
        "method": method, "identity": identity, "args": normalized_args,
    }, sort_keys=True).encode()).hexdigest()

    async def execute():
        from open_pulse_sources.service.snapshot_search import execute_mapping
        rows = await execute_mapping(registry, source, mapping, args, executor)
        from open_pulse_sources.service.snapshot_adapters import adapt_rows
        data = adapt_rows(mapping.adapter, rows)
        if await asyncio.to_thread(file_identity, source) != identity:
            raise HTTPException(503, "Snapshot changed during query; retry against the new manifest")
        if mapping.single:
            if not data:
                raise HTTPException(404, "Snapshot record not found")
            data = data[0]
        return envelope(data, [descriptor(provider, source, identity)])

    try:
        result = await executor.shared(key, registry, execute)
    except SnapshotQueueFull as exc:
        raise HTTPException(503, "Snapshot query queue is full") from exc
    except SnapshotQueueTimeout as exc:
        raise HTTPException(504, "Snapshot queue deadline exceeded") from exc
    except TimeoutError as exc:
        raise HTTPException(504, "Snapshot execution deadline exceeded") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "Snapshot query unavailable or invalid result") from exc
    # Revalidate on hits as well as fresh queries; discovery is not record use.
    if await asyncio.to_thread(file_identity, source) != identity:
        raise HTTPException(503, "Snapshot changed during query; retry against the new manifest")
    return result
