"""Bounded read-only remote Rete operations over the curated scholar catalog."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, StringConstraints
from pyparsing import Empty, ParseResults
from rdflib.plugins.sparql.parser import parseQuery
from rdflib.plugins.sparql.parserutils import CompValue

from open_pulse_sources.common.platform_ontologies import resolve_dataset_ontology
from open_pulse_sources.service.auth import verify_token
from open_pulse_sources.service.scholar_catalog import load_catalog
from open_pulse_sources.service.snapshots import StrictModel, envelope

router = APIRouter(
    prefix="/v2/scholar-snapshots",
    tags=["Scholar snapshots"],
    dependencies=[Depends(verify_token)],
)
CatalogId = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class ListInput(StrictModel):
    dataset: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = (
        None
    )
    limit: int = Field(default=20, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=1000)


class InspectInput(StrictModel):
    catalog_id: CatalogId
    include_card: bool = True
    include_schema: bool = False


class SearchInput(StrictModel):
    catalog_id: CatalogId
    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512),
    ]
    mode: Literal["prefix", "contains"] = "prefix"
    limit: int = Field(default=20, ge=1, le=100)


class QueryInput(StrictModel):
    catalog_id: CatalogId
    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000),
    ]
    max_rows: int = Field(default=50, ge=1, le=100)


def bounded_select(query: str, max_rows: int) -> str:
    """Parse syntax, disallow federation/datasets, cap the outer result exactly."""
    try:
        parsed = parseQuery(query)
        if parsed[1].name != "SelectQuery":
            raise ValueError("SELECT required")  # noqa: TRY301 - normalize parser failures below

        def visit(value):
            if isinstance(value, CompValue):
                if value.name in {"ServiceGraphPattern", "DatasetClause"}:
                    raise ValueError("Remote graph access is not supported")  # noqa: TRY301
                for child in value.values():
                    visit(child)
            elif isinstance(value, (list, tuple, ParseResults)):
                for child in value:
                    visit(child)

        visit(parsed)
        # Keep PREFIX/BASE declarations outside the subquery. original is the
        # parser's source location, so literals/comments cannot fake SELECT.
        from rdflib.plugins.sparql.parser import Prologue

        prologue_end = (
            Prologue
            + Empty().set_parse_action(lambda _text, location, _tokens: location)
        ).parse_string(query)[-1]
        prologue, select = query[:prologue_end], query[prologue_end:]
        return f"{prologue}\nSELECT * WHERE {{ {{ {select}\n }} }} LIMIT {max_rows}"
    except Exception as exc:
        raise HTTPException(
            422, "Only valid SELECT queries without SERVICE or FROM are supported",
        ) from exc


def _catalog():
    try:
        return load_catalog()
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Scholar catalog unavailable") from exc


def _entry(catalog_id):
    entry = next(
        (entry for entry in _catalog().entries if entry.id == catalog_id), None,
    )
    if entry is None:
        raise HTTPException(404, "Unknown scholar snapshot catalog_id")
    return entry


def _url(entry):
    # Location selection is deterministic. Mirrors are never silently retried
    # and their identities are never inferred from matching basenames.
    for location in entry.locations:
        if location.url and "differ" not in location.status.lower():
            url = str(location.url)
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or parsed.hostname not in {"data.graphplaza.com", "huggingface.co"}
                or parsed.username
                or parsed.password
                or parsed.port not in {None, 443}
            ):
                raise HTTPException(
                    503, "Scholar catalog contains an unsupported artifact origin",
                )
            return url
    raise HTTPException(501, "Snapshot has no supported catalog location")


async def remote_identity(url: str) -> dict[str, Any]:
    """Read a tiny range, never fall back to downloading a full artifact."""
    async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:  # noqa: SIM117
        async with client.stream(
            "GET", url, headers={"Range": "bytes=0-4095", "Accept-Encoding": "identity"},
        ) as response:
            if response.status_code != 206:
                raise HTTPException(503, "Snapshot host must support byte-range reads")
            content_range = response.headers.get("content-range", "")
            match = re.fullmatch(r"bytes 0-(\d+)/(\d+)", content_range)
            if not match or int(match[1]) > 4095:
                raise HTTPException(503, "Invalid snapshot range response")
            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                chunks.extend(chunk)
                if len(chunks) > 4096:
                    raise HTTPException(503, "Snapshot identity exceeds byte limit")
            if len(chunks) != int(match[1]) + 1:
                raise HTTPException(503, "Truncated snapshot identity")
            identity = {
                "etag": response.headers.get("etag"),
                "last_modified": response.headers.get("last-modified"),
                "content_length": int(match[2]),
                "header_sha256": hashlib.sha256(chunks).hexdigest(),
            }
            if not identity["etag"] and not identity["last_modified"]:
                raise HTTPException(503, "Snapshot host supplies no version validator")
            return identity


def snapshot_descriptor(entry, url, identity):
    digest = hashlib.sha256(
        json.dumps({"url": url, "identity": identity}, sort_keys=True).encode(),
    ).hexdigest()
    return {
        "source": entry.dataset.replace("-", "_"),
        "id": f"{entry.id}:{digest}",
        "version": digest,
        "catalog_id": entry.id,
        "rete": {
            "url": url,
            "format_version": entry.format_version,
            "engine": entry.engine,
            "identity": identity,
        },
        "upstream": [source.model_dump(mode="json") for source in entry.upstream],
    }


def enrich_descriptor(descriptor, card):
    """Use only explicit original-source fields; build dates stay on Rete."""
    if not isinstance(card, dict):
        return

    def text(key):
        value = card.get(key)
        return value if isinstance(value, str) and 0 < len(value) <= 2000 else None

    source = text("source")
    if source:
        try:
            parsed = urlsplit(source)
            if (
                parsed.scheme not in {"https", "http"}
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                source = None
        except ValueError:
            source = None
    if source:
        # A group-only placeholder records absent metadata, not a second
        # original dataset. Preserve every actual catalog assertion separately.
        descriptor["upstream"] = [
            original for original in descriptor["upstream"]
            if any(original.get(key) is not None for key in ("url", "title", "version", "date"))
        ]
        evidence = [
            {
                "source": descriptor["rete"]["url"],
                "field": f"card.{key}",
                "value": text(key),
            }
            for key in ("source", "title", "source_date", "source_version")
            if text(key)
        ]
        # Card source assertions are kept separately from catalog assertions;
        # neither overwrites the other or claims that storage mirrors coincide.
        descriptor["upstream"].append(
            {
                "id": source,
                "url": source,
                "title": text("title"),
                "date": text("source_date"),
                "version": text("source_version"),
                "evidence": evidence,
            },
        )
    build = card.get("build")
    recarded = build.get("recarded") if isinstance(build, dict) else None
    if isinstance(recarded, dict):
        if isinstance(recarded.get("by"), str):
            descriptor["rete"]["engine"] = recarded["by"]
        if isinstance(recarded.get("at"), str):
            descriptor["rete"]["built_at"] = recarded["at"]


class ScholarExecutor:
    """One process per operation; bounded queue, wall time, address space/output."""

    timeout_seconds = 30
    max_output_bytes = 2_000_000

    def __init__(self):
        self.semaphore = asyncio.Semaphore(2)

    async def run(self, args: list[str]):
        async with asyncio.timeout(self.timeout_seconds):
            async with self.semaphore:
                # Rete's cache budget excludes query hash/group tables. Apply a
                # process address-space limit as well, before exec, on Linux.
                launcher = "import os,resource,sys; resource.setrlimit(resource.RLIMIT_AS,(536870912,536870912)); os.execvp(sys.argv[1],sys.argv[1:])"
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    launcher,
                    os.environ.get("SCHOLAR_RETE_EXECUTABLE", "rete"),
                    *args,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env={**os.environ, "RETE_QUERY_BUDGET_MB": "128"},
                )
                try:
                    chunks = bytearray()
                    while chunk := await process.stdout.read(65536):
                        chunks.extend(chunk)
                        if len(chunks) > self.max_output_bytes:
                            raise HTTPException(
                                503, "Snapshot result exceeds byte limit",
                            )
                    await process.wait()
                    if process.returncode:
                        raise HTTPException(
                            501,
                            "Rete cannot execute this operation for this artifact or query",
                        )
                    return json.loads(chunks)
                finally:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()


async def _execute(entry, args, state, *, observed=True):
    url = _url(entry)
    executor = getattr(state, "scholar_executor", None)
    if executor is None:
        executor = state.scholar_executor = ScholarExecutor()
    try:
        async with asyncio.timeout(50):
            before = await remote_identity(url)
            card = None
            if observed:
                try:
                    card = await executor.run(["card-url", "--json", url])
                except HTTPException as exc:
                    if exc.status_code != 501:
                        raise
            data = await executor.run(args(url))
            if before != await remote_identity(url):
                raise HTTPException(503, "Snapshot changed during operation; retry")
    except TimeoutError as exc:
        raise HTTPException(504, "Scholar snapshot deadline exceeded") from exc
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            503, "Scholar snapshot unavailable or invalid result",
        ) from exc
    descriptor = snapshot_descriptor(entry, url, before)
    enrich_descriptor(descriptor, card if observed else data)
    return envelope(data, [descriptor] if observed else []), descriptor


def _ontology_fields(dataset: str) -> dict[str, str]:
    ont = resolve_dataset_ontology(dataset)
    if ont is None:
        return {}
    return {
        "ontology_iri": ont.ontology_iri,
        "ontology_prefix": ont.prefix,
    }


async def list_snapshots(payload: ListInput, state):
    catalog = await asyncio.to_thread(_catalog)
    groups = {}
    for entry in catalog.entries:
        group = groups.setdefault(
            entry.dataset,
            {
                "dataset": entry.dataset,
                "snapshot_count": 0,
                "preferred_count": 0,
                **_ontology_fields(entry.dataset),
            },
        )
        group["snapshot_count"] += 1
        group["preferred_count"] += int(entry.preferred)
    entries = [
        entry
        for entry in catalog.entries
        if payload.dataset is None or entry.dataset == payload.dataset
    ]
    return envelope(
        {
            "entries": [
                {
                    **entry.model_dump(
                        mode="json",
                        include={
                            "id",
                            "dataset",
                            "filename",
                            "title",
                            "version",
                            "format_version",
                            "preferred",
                            "size_label",
                            "triples_label",
                        },
                    ),
                    **_ontology_fields(entry.dataset),
                }
                for entry in entries[payload.offset : payload.offset + payload.limit]
            ],
            "total": len(entries),
            "datasets": list(groups.values()),
            "catalog_revision": catalog.source_html_sha256,
        },
        [],
    )


async def inspect_snapshot(payload: InspectInput, state):
    entry = await asyncio.to_thread(_entry, payload.catalog_id)
    if payload.include_schema:
        raise HTTPException(
            501,
            "Remote schema inspection is unsupported by Rete 0.7.5; inspect the card then use bounded SELECT",
        )
    data = {
        "catalog": entry.model_dump(mode="json"),
        **_ontology_fields(entry.dataset),
        "capabilities": {
            "card": True,
            "schema": False,
            "search": "artifact-dependent",
            "query": "read-only SELECT",
        },
    }
    if payload.include_card:
        result, identity = await _execute(
            entry, lambda url: ["card-url", "--json", url], state, observed=False,
        )
        data.update(card=result["data"], artifact=identity)
    return envelope(data, [])


async def search_snapshot(payload: SearchInput, state):
    entry = await asyncio.to_thread(_entry, payload.catalog_id)
    words = payload.query.split()
    if payload.mode == "contains" and any(word.startswith("-") for word in words):
        raise HTTPException(422, "Full-text terms may not start with a hyphen")

    def arguments(url):
        args = ["search-url", "--json", "--limit", str(payload.limit)]
        return args + (
            ["--contains", *words, "--", url]
            if payload.mode == "contains"
            else ["--", url, payload.query]
        )

    result, _ = await _execute(entry, arguments, state)
    if (
        not isinstance(result["data"], dict)
        or not isinstance(result["data"].get("matches"), list)
        or len(result["data"]["matches"]) > payload.limit
    ):
        raise HTTPException(503, "Invalid or oversized snapshot search result")
    return result


async def query_snapshot(payload: QueryInput, state):
    query = await asyncio.to_thread(bounded_select, payload.query, payload.max_rows)
    entry = await asyncio.to_thread(_entry, payload.catalog_id)
    result, _ = await _execute(
        entry,
        lambda url: ["sparql-url", "--json", "--memory-budget-mb", "128", url, query],
        state,
    )
    try:
        bindings = result["data"]["results"]["bindings"]
        if not isinstance(bindings, list) or len(bindings) > payload.max_rows:
            raise ValueError("row limit")  # noqa: TRY301 - normalize malformed results below
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "Invalid or oversized snapshot query result") from exc
    return result


@router.post("/list")
async def list_route(payload: ListInput, request: Request):
    return await list_snapshots(payload, request.app.state)


@router.post("/inspect")
async def inspect_route(payload: InspectInput, request: Request):
    return await inspect_snapshot(payload, request.app.state)


@router.post("/search")
async def search_route(payload: SearchInput, request: Request):
    return await search_snapshot(payload, request.app.state)


@router.post("/query")
async def query_route(payload: QueryInput, request: Request):
    return await query_snapshot(payload, request.app.state)
