"""MCP counterpart of the whole ``/v2`` API.

Every capability the HTTP API exposes is reachable here: the federated store
manifest, semantic search across all ~31 searchable indices, ingest for all ~26
ingestable ones, job polling, stats, freshness, SNSF faceted grant search,
maintenance, and the remote ``.rete`` graph surface.

**Fidelity: tools call the real routes.** Each tool issues an in-process ASGI
request against the same FastAPI app that serves HTTP, so it goes through the
same auth dependency, the same Pydantic validation, and returns the same
payloads and status codes. There is no second implementation to drift.

**Shape: one tool per operation, not per route.** The API has 73 routes, but
only 18 distinct operations — ``/v2/indices/<name>/search`` is 31 separate
routes with one shared request contract, and ``/ingest`` is another 26. Exposing
those as 57 near-identical tools would bury the real operations and wreck tool
selection, so the index is a *parameter* instead. Coverage is 1:1; the surface
is not 57x redundant.

The route registry is **derived from the app at import time** — which indices
are searchable, which are ingestable, and what each ingest body calls its
identifier list are all read off the live routes. Add an index to the API and
this server picks it up with no edit here.

Destructive maintenance (``reset``, ``reset-all``) is **not registered unless
``OPS_MCP_ALLOW_DESTRUCTIVE`` is set** — an agent holding a "wipe every index"
tool is a hazard that a tool description cannot mitigate.

Transports, both serving this same server:

* stdio — ``python -m open_pulse_sources.service.mcp_api``
* HTTP — mounted by the service at ``/mcp`` (see ``mcp_mount.py``)
"""

from __future__ import annotations

import logging
import os
import re
import typing
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

logger = logging.getLogger(__name__)

SERVER_NAME = "open-pulse-sources"

_FALSEY = {"false", "0", "no", "off", ""}

INSTRUCTIONS = """\
Query and operate the Open Pulse source indices: ~30 scholarly, code and
research-software catalogues (OpenAlex, ORCID, Zenodo, ROR, Infoscience, ETHZ
Research Collection, HuggingFace, GitHub, GitLab, SNSF, SWISSUbase, RenkuLab,
DockerHub, the EPFL Graph), a federated layer over them, and a set of remote
RDF graphs queryable with SPARQL.

Start with `list_indices` — it reports every store, which operations it
supports, and what its ingest call expects. Then:

- `search_index` for semantic search within one index (vector + rerank).
- `index_stats` / `indices_freshness` to see what is loaded and how stale.
- `ingest_index` to pull records in; it returns a job id you poll with
  `get_ingest_job`.
- `snsf_grants` / `snsf_grant_facets` for faceted SQL search over SNSF grants.
- The `*_rete_*` tools for SPARQL over remote RDF graphs — see their own
  descriptions, which carry a cost model that matters.

Searching an index that has not been ingested returns no hits rather than an
error, so check `index_stats` before concluding something is missing.

If one of these tools misleads you — a description that is wrong or ambiguous,
a parameter that does not mean what it says, an impossible result, or data that
looks broken — report it with `submit_feedback` instead of only working around
it. Include what you did, what happened, and what you expected. `list_feedback`
shows what has already been reported.
"""


@dataclass(frozen=True)
class IngestSpec:
    """How one index's ingest route wants its request body shaped."""

    index: str
    model: str
    id_field: str | None
    """Name of the identifier-list field, e.g. `ids` / `repos` / `orcid_ids`.
    None for crawl-style ingests that take no identifiers (the GitLab family)."""
    extra_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class RouteRegistry:
    """What the live app actually exposes, read off its routes."""

    searchable: tuple[str, ...] = ()
    ingestable: dict[str, IngestSpec] = field(default_factory=dict)

    def ingest_hint(self, index: str) -> str:
        spec = self.ingestable.get(index)
        if spec is None:
            return "not ingestable via the API"
        if spec.id_field is None:
            return "crawl-style: takes `limit`, no identifiers"
        return f"expects a list of identifiers (wire field `{spec.id_field}`)"


_SEARCH_RE = re.compile(r"^/v2/indices/(?P<name>[^/{]+)/search$")
_INGEST_RE = re.compile(r"^/v2/indices/(?P<name>[^/{]+)/ingest$")


def _build_registry(routes: Any = None) -> RouteRegistry:
    """Derive the index roster from the ``/v2`` routes.

    Reads the *router* rather than the assembled app: ``service.app`` imports
    ``mcp_mount``, which imports this module, so touching the app at build time
    would close an import cycle. The router carries the same routes with their
    ``/v2`` prefix already applied.

    Deriving the roster rather than hardcoding it means an index added to the
    API is exposed here automatically, and one removed stops being offered.
    """
    searchable: list[str] = []
    ingestable: dict[str, IngestSpec] = {}

    if routes is None:
        from open_pulse_sources.service.api import router  # noqa: PLC0415

        routes = router.routes

    for route in routes:
        path = getattr(route, "path", "")
        if (match := _SEARCH_RE.match(path)) is not None:
            searchable.append(match.group("name"))
            continue
        match = _INGEST_RE.match(path)
        if match is None:
            continue
        name = match.group("name")
        model = None
        try:
            hints = typing.get_type_hints(route.endpoint)
            model = next(
                (
                    value
                    for value in hints.values()
                    if isinstance(value, type) and issubclass(value, BaseModel)
                ),
                None,
            )
        except Exception:  # noqa: BLE001 — a bad hint must not break the server
            logger.debug("mcp: could not resolve ingest body for %s", name)
        if model is None:
            ingestable[name] = IngestSpec(index=name, model="?", id_field=None)
            continue
        id_field = next(
            (
                fname
                for fname, info in model.model_fields.items()
                if "list" in str(info.annotation).lower()
            ),
            None,
        )
        ingestable[name] = IngestSpec(
            index=name,
            model=model.__name__,
            id_field=id_field,
            extra_fields=tuple(f for f in model.model_fields if f != id_field),
        )

    return RouteRegistry(searchable=tuple(sorted(searchable)), ingestable=ingestable)


def _destructive_enabled() -> bool:
    return os.getenv("OPS_MCP_ALLOW_DESTRUCTIVE", "").strip().lower() not in _FALSEY


class _ApiCaller:
    """Issues in-process ASGI requests against the service's own FastAPI app.

    The app is resolved on first use, not at construction: this module is
    imported *while* ``service.app`` is still being defined (the app mounts the
    MCP server), so an eager import would be circular. By the time a tool runs,
    the app is fully assembled.
    """

    def __init__(self, app: Any = None, timeout: float = 300.0) -> None:
        self._app = app
        self._timeout = timeout

    def _resolve_app(self) -> Any:
        if self._app is None:
            from open_pulse_sources.service.app import app  # noqa: PLC0415

            self._app = app
        return self._app

    async def call(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        import httpx  # noqa: PLC0415

        token = os.getenv("API_TOKEN")
        if not token:
            return {
                "error": "auth_not_configured",
                "detail": (
                    "API_TOKEN is unset; every /v2 route fails closed with 503. "
                    "Set it in the service environment."
                ),
            }

        transport = httpx.ASGITransport(app=self._resolve_app())
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://mcp.internal",
            headers={"Authorization": f"Bearer {token}"},
            timeout=self._timeout,
        ) as client:
            try:
                response = await client.request(
                    method, path, json=json_body, params=_clean_params(params),
                )
            except Exception as exc:  # noqa: BLE001 — surfaced to the agent
                return {"error": "request_failed", "detail": f"{type(exc).__name__}: {exc}"}

        return _unwrap(response, method, path)


def _clean_params(params: dict[str, Any] | None) -> dict[str, Any] | None:
    """Drop unset query params so FastAPI applies its own defaults."""
    if not params:
        return None
    return {k: v for k, v in params.items() if v is not None}


def _unwrap(response: Any, method: str, path: str) -> dict[str, Any]:
    """Normalise an HTTP response into an agent-readable dict."""
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        payload = {"raw": response.text[:2000]}

    if response.status_code >= 400:  # noqa: PLR2004 — HTTP client-error boundary
        detail = payload.get("detail") if isinstance(payload, dict) else payload
        return {
            "error": f"http_{response.status_code}",
            "detail": detail,
            "route": f"{method} {path}",
        }
    if isinstance(payload, list):
        return {"count": len(payload), "items": payload}
    return payload


def build_server(app: Any = None) -> Any:  # noqa: C901, PLR0915
    """Construct the full-API MCP server.

    ``app`` is resolved lazily from ``service.app`` when a tool first runs;
    pass one explicitly to point the tools at a different app (the tests do).
    """
    from fastmcp import FastMCP  # noqa: PLC0415

    registry = _build_registry(getattr(app, "routes", None))
    api = _ApiCaller(app)
    mcp = FastMCP(name=SERVER_NAME, instructions=INSTRUCTIONS)

    read_only = {"readOnlyHint": True, "destructiveHint": False}

    # --- discovery ---------------------------------------------------------

    @mcp.tool(tags={"indices", "discovery"}, annotations=read_only)
    async def list_indices(sources_only: bool = False) -> dict[str, Any]:  # noqa: FBT001, FBT002 — named MCP arg
        """List every index, with the operations each one supports.

        Call this first. It merges the federated store manifest with the live
        route table, so you learn both what exists and what you can do to it.

        Args:
            sources_only: Only stores that surface as Hub "Sources" tiles
                (vector-backed plus allowlisted DuckDB-only ones).

        Returns:
            `count` and `indices`, each entry carrying the manifest fields
            (`name`, `duckdb`, `entity_types`, `backend`, `id_shape`) plus
            `searchable`, `ingestable`, and `ingest_expects` — a plain-language
            note on what `ingest_index` wants for that index.
        """
        payload = await api.call(
            "GET", "/v2/manifest", params={"sources": sources_only},
        )
        if "error" in payload:
            return payload
        entries = payload.get("items", [])
        for entry in entries:
            name = entry.get("name")
            entry["searchable"] = name in registry.searchable
            entry["ingestable"] = name in registry.ingestable
            entry["ingest_expects"] = registry.ingest_hint(name)
        return {"count": len(entries), "indices": entries}

    # --- search ------------------------------------------------------------

    @mcp.tool(tags={"indices", "search"}, annotations=read_only)
    async def search_index(  # noqa: PLR0913 — mirrors IndexSearchRequest's fields
        index: str,
        query: str,
        top_k: int = 10,
        target: str | None = None,
        candidate_k: int | None = None,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Semantic search within one index (vector search, then rerank).

        Covers every searchable index behind one call — `index` selects which.
        Run `list_indices` if you are unsure of the name or whether it is
        searchable.

        Args:
            index: Index name, e.g. `openalex`, `orcid`, `zenodo_records`,
                `github_repos`, `huggingface_models`, `infoscience`.
            query: Free-text query, matched on meaning rather than keywords.
            top_k: Maximum hits to return (1-200).
            target: Entity type for multi-entity indices — e.g. huggingface:
                `model`/`dataset`/`space`/`org`; openalex: `works`/`authors`/
                `institutions`/`sources`/`topics`/`concepts`;
                ethz_research_collection: `chunks`/`articles`/`persons`/
                `organizations`. Leave unset for the index's default.
            candidate_k: Vector candidates to retrieve before reranking.
                Indices that do not rerank ignore it.
            filters: Optional metadata filter. Shape is index-specific —
                Qdrant-style for most, ChromaDB-style `where` for
                ethz_research_collection.

        Returns:
            `hits`, each with `id`, `vector_score`, `rerank_score` and a
            `payload`. An empty result usually means the index has not been
            ingested yet — check `index_stats`. Requires `RCP_TOKEN` on the
            service for embeddings; without it search fails.
        """
        if index not in registry.searchable:
            return {
                "error": "unknown_index",
                "detail": f"{index!r} has no search route",
                "searchable": list(registry.searchable),
            }
        body: dict[str, Any] = {"query": query, "top_k": top_k}
        if target is not None:
            body["target"] = target
        if candidate_k is not None:
            body["candidate_k"] = candidate_k
        if filters is not None:
            body["filter_payload"] = filters
        return await api.call("POST", f"/v2/indices/{index}/search", json_body=body)

    # --- stats / freshness -------------------------------------------------

    @mcp.tool(tags={"indices", "status"}, annotations=read_only)
    async def index_stats(index: str) -> dict[str, Any]:
        """Row counts and freshness for one index, without contending for locks.

        The cheap way to answer "is this index populated, and how current is
        it" before searching or re-ingesting.

        Args:
            index: Index name from `list_indices`.
        """
        return await api.call("GET", f"/v2/indices/{index}/stats")

    @mcp.tool(tags={"indices", "status"}, annotations=read_only)
    async def indices_freshness() -> dict[str, Any]:
        """Staleness overview across every catalogue at once.

        Use this to find which indices are lagging; follow up with
        `index_stats` for detail on one.
        """
        return await api.call("GET", "/v2/indices/freshness")

    # --- ingest ------------------------------------------------------------

    @mcp.tool(tags={"indices", "ingest"},
              annotations={"readOnlyHint": False, "destructiveHint": False})
    async def ingest_index(
        index: str,
        items: list[str] | None = None,
        limit: int | None = None,
        refresh: bool = False,  # noqa: FBT001, FBT002 — named MCP arg
    ) -> dict[str, Any]:
        """Pull records into an index. Returns a job id — this runs async.

        Covers every ingestable index behind one call. Each index names its
        identifier list differently on the wire (`ids`, `repos`, `orcid_ids`,
        `repo_ids`, `study_ids`, …); pass them all as `items` and this maps to
        the right field. `list_indices` reports what each one expects.

        Args:
            index: Index name from `list_indices`.
            items: Identifiers to ingest — Zenodo record ids or DOIs, GitHub
                `owner/name` repos, bare GitHub logins, ORCID ids, HuggingFace
                `namespace/name` repo_ids, arXiv ids, ROR ids, and so on.
                Required for identifier-driven indices.
            limit: For the crawl-style GitLab indices, which take no
                identifiers — how many entities to walk.
            refresh: Re-fetch records already present locally. Only some
                indices accept it; ignored elsewhere.

        Returns:
            `202` with `job_id` and `status_url`. Poll `get_ingest_job` — the
            work continues in the background and this call does not wait.
        """
        spec = registry.ingestable.get(index)
        if spec is None:
            return {
                "error": "unknown_index",
                "detail": f"{index!r} has no ingest route",
                "ingestable": sorted(registry.ingestable),
            }
        body: dict[str, Any] = {}
        if spec.id_field is not None:
            if not items:
                return {
                    "error": "items_required",
                    "detail": (
                        f"{index!r} ingests by identifier; pass items "
                        f"(wire field {spec.id_field!r})"
                    ),
                }
            body[spec.id_field] = items
        elif limit is not None:
            body["limit"] = limit
        if refresh and "refresh" in spec.extra_fields:
            body["refresh"] = True
        return await api.call("POST", f"/v2/indices/{index}/ingest", json_body=body)

    @mcp.tool(tags={"indices", "ingest"}, annotations=read_only)
    async def get_ingest_job(job_id: str) -> dict[str, Any]:
        """Poll an ingest job started by `ingest_index`.

        Args:
            job_id: The `job_id` returned by `ingest_index`.

        Returns:
            `status` (`pending`/`running`/`completed`/`failed`), plus `summary`
            counts when finished or `error` when it failed.
        """
        return await api.call("GET", f"/v2/indices/jobs/{job_id}")

    # --- SNSF faceted search ------------------------------------------------

    @mcp.tool(tags={"indices", "search", "snsf"}, annotations=read_only)
    async def snsf_grants(  # noqa: PLR0913 — mirrors the route's filter surface
        q: str | None = None,
        institution: list[str] | None = None,
        scheme: list[str] | None = None,
        discipline: list[str] | None = None,
        country: list[str] | None = None,
        call_year: list[int] | None = None,
        status: list[str] | None = None,
        start_from: str | None = None,
        start_to: str | None = None,
        sort: str = "start_date_desc",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Faceted SQL search over SNSF grants — exact filters, not semantic.

        Distinct from `search_index`: this filters structured grant fields and
        returns flat rows, so use it when the question is "which grants match
        these criteria" rather than "what is this about".

        Args:
            q: Free-text filter applied on top of the structured ones.
            institution: Research institution names (repeatable).
            scheme: Funding instruments.
            discipline: Main disciplines.
            country: Country codes.
            call_year: Call decision years.
            status: Grant states.
            start_from: Earliest start date, ISO `YYYY-MM-DD`.
            start_to: Latest start date, ISO `YYYY-MM-DD`.
            sort: Ordering, default `start_date_desc`.
            limit: Page size.
            offset: Page offset.

        Returns:
            `total` and `results`. An empty result with `total: 0` also means
            "store missing or unreadable" — check `index_stats("snsf")`.
        """
        return await api.call("GET", "/v2/indices/snsf/grants", params={
            "q": q, "institution": institution, "scheme": scheme,
            "discipline": discipline, "country": country, "call_year": call_year,
            "status": status, "start_from": start_from, "start_to": start_to,
            "sort": sort, "limit": limit, "offset": offset,
        })

    @mcp.tool(tags={"indices", "search", "snsf"}, annotations=read_only)
    async def snsf_grant_facets(
        q: str | None = None,
        institution: list[str] | None = None,
        scheme: list[str] | None = None,
        discipline: list[str] | None = None,
        country: list[str] | None = None,
    ) -> dict[str, Any]:
        """Value→count breakdowns for the SNSF grant facets.

        Uses excluded-self semantics: each facet's counts ignore that facet's
        own filter, which is what makes it usable to build a filter UI or to
        decide which filter to narrow next.

        Args: same filter fields as `snsf_grants`.

        Returns:
            `{facet_name: [{"value": ..., "count": ...}]}`.
        """
        return await api.call("GET", "/v2/indices/snsf/grants/facets", params={
            "q": q, "institution": institution, "scheme": scheme,
            "discipline": discipline, "country": country,
        })

    # --- feedback -----------------------------------------------------------

    @mcp.tool(tags={"feedback"},
              annotations={"readOnlyHint": False, "destructiveHint": False})
    async def submit_feedback(  # noqa: PLR0913 — mirrors FeedbackRequest's fields
        kind: str,
        summary: str,
        detail: str = "",
        severity: str = "medium",
        subject: str | None = None,
        observed: str | None = None,
        expected: str | None = None,
        steps: list[str] | None = None,
        tool: str | None = None,
        arguments: dict[str, Any] | None = None,
        reproducible: bool = True,  # noqa: FBT001, FBT002 — named MCP arg
        reporter: str | None = None,
    ) -> dict[str, Any]:
        """Report a problem with these tools, their definitions, or their data.

        You are the first thing to notice when a tool description is wrong or
        ambiguous, a parameter does not mean what it says, a call returns
        something impossible, or the data itself looks broken. File it here
        rather than working around it silently — the workaround helps this one
        task, the report fixes it for everyone.

        Also use it when you needed something this surface cannot express;
        `missing_capability` reports are how the API learns what is missing.

        **Give a reproduction.** For `definition`, `bug` and `data_quality`,
        `observed` and `expected` are required unless you set
        `reproducible=false`. Include the exact `tool` and `arguments` you used
        — verbatim, not paraphrased, or nobody can act on it.

        Args:
            kind: `definition` (a description is wrong/unclear), `bug` (error or
                impossible result), `data_quality` (the data looks wrong),
                `missing_capability` (the surface cannot express what you
                needed), or `other`.
            summary: One line naming the problem.
            detail: The full explanation — what is wrong, and what it should say
                or do instead.
            severity: `low`, `medium` or `high`.
            subject: What this is about — a tool name, index name, dataset key
                or route. Makes reports groupable.
            observed: What actually happened.
            expected: What should have happened, and why you expected it.
            steps: Ordered actions to reproduce. One entry is fine for a single
                call.
            tool: The tool or route involved, e.g. `search_index`.
            arguments: The exact arguments you passed, verbatim.
            reproducible: Set false when it genuinely cannot be reproduced —
                that is a valid report, and better than omitting the detail.
            reporter: Who is reporting (your agent or model name).

        Returns:
            `id` and `stored_at`, or an `error` explaining what the report still
            needs to be actionable.
        """
        from open_pulse_sources.service import feedback as store  # noqa: PLC0415

        reproduction = None
        if observed or expected:
            reproduction = store.Reproduction(
                observed=observed or "",
                expected=expected or "",
                steps=list(steps or []),
                tool=tool,
                arguments=arguments,
            )
        try:
            record = store.submit(
                kind=kind,
                summary=summary,
                detail=detail,
                source="mcp",
                severity=severity,
                subject=subject,
                reproducible=reproducible,
                reproduction=reproduction,
                reporter=reporter,
            )
        except store.FeedbackError as exc:
            return {"error": "not_actionable", "detail": str(exc)}
        except OSError as exc:
            return {"error": "store_unavailable", "detail": str(exc)}
        return {
            "id": record.id,
            "created_at": record.created_at,
            "stored_at": str(store.feedback_dir()),
            "recorded": record.to_dict(),
        }

    @mcp.tool(tags={"feedback"}, annotations=read_only)
    async def list_feedback(
        kind: str | None = None,
        severity: str | None = None,
        subject: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Read back what has already been reported, newest first.

        Check here before filing — a problem someone already reported does not
        need a second record, and reading the existing one may tell you the
        intended behaviour.

        Args:
            kind: Filter by kind.
            severity: Filter by severity.
            subject: Exact-match filter on the reported subject.
            limit: Maximum records to return.
        """
        from open_pulse_sources.service import feedback as store  # noqa: PLC0415

        records = store.query(
            kind=kind, severity=severity, subject=subject, limit=limit,
        )
        return {
            "count": len(records),
            "stored_at": str(store.feedback_dir()),
            "items": [r.to_dict() for r in records],
        }

    @mcp.tool(tags={"feedback"}, annotations=read_only)
    async def get_feedback(feedback_id: str) -> dict[str, Any]:
        """Fetch one stored feedback record by id.

        Args:
            feedback_id: The `id` returned by `submit_feedback`.
        """
        from open_pulse_sources.service import feedback as store  # noqa: PLC0415

        record = store.get(feedback_id)
        if record is None:
            return {"error": "not_found", "detail": f"no record {feedback_id!r}"}
        return record.to_dict()

    # --- maintenance --------------------------------------------------------

    @mcp.tool(tags={"indices", "maintenance"},
              annotations={"readOnlyHint": False, "destructiveHint": False,
                           "idempotentHint": True})
    async def compact_index(index: str) -> dict[str, Any]:
        """Compact an index's DuckDB store, reclaiming space.

        Non-destructive: no records are dropped. It does take a write lock, so
        do not run it while an ingest is in flight.

        Args:
            index: Index name from `list_indices`.
        """
        return await api.call("POST", f"/v2/indices/{index}/compact")

    @mcp.tool(tags={"rete", "maintenance"},
              annotations={"readOnlyHint": False, "destructiveHint": False,
                           "idempotentHint": True})
    async def clear_rete_cache() -> dict[str, Any]:
        """Drop cached remote-graph handles, freeing their memory.

        Not destructive and not needed for correctness: `.rete` files are
        immutable, so a cached handle can never go stale. Use it to reclaim
        memory, or to force a re-read after a catalog URL changed.

        Returns:
            `cleared` — how many handles were dropped.
        """
        return await api.call("DELETE", "/v2/rete/cache")

    if _destructive_enabled():
        destructive = {"readOnlyHint": False, "destructiveHint": True}

        @mcp.tool(tags={"indices", "maintenance", "destructive"},
                  annotations=destructive)
        async def reset_index(
            index: str,
            wipe_qdrant: bool = True,  # noqa: FBT001, FBT002 — named MCP arg
            wipe_cache: bool = False,  # noqa: FBT001, FBT002 — named MCP arg
        ) -> dict[str, Any]:
            """DESTRUCTIVE. Delete one index's local store and vectors.

            Irreversible: the DuckDB store is deleted and the Qdrant
            collections dropped. Re-ingest is the only way back. Confirm with
            the user before calling this.

            Args:
                index: Index name from `list_indices`.
                wipe_qdrant: Also drop the index's Qdrant collections.
                wipe_cache: Also clear its provider cache.
            """
            return await api.call("DELETE", f"/v2/indices/{index}/reset", params={
                "wipe_qdrant": wipe_qdrant, "wipe_cache": wipe_cache,
            })

        @mcp.tool(tags={"indices", "maintenance", "destructive"},
                  annotations=destructive)
        async def reset_all_indices(
            wipe_qdrant: bool = True,  # noqa: FBT001, FBT002 — named MCP arg
            wipe_cache: bool = False,  # noqa: FBT001, FBT002 — named MCP arg
        ) -> dict[str, Any]:
            """DESTRUCTIVE. Wipe EVERY index in one call.

            This is the full-re-ingest operator tool, not routine cleanup. It
            destroys every local store and vector collection in the deployment.
            Do not call it without explicit confirmation naming this action.

            Args:
                wipe_qdrant: Also drop every Qdrant collection.
                wipe_cache: Also clear provider caches.
            """
            return await api.call("DELETE", "/v2/indices/reset-all", params={
                "wipe_qdrant": wipe_qdrant, "wipe_cache": wipe_cache,
            })
    else:
        logger.info(
            "mcp: destructive tools withheld (set OPS_MCP_ALLOW_DESTRUCTIVE to enable)",
        )

    # --- resources ----------------------------------------------------------

    @mcp.resource(
        "openpulse://indices",
        name="index manifest",
        mime_type="application/json",
        tags={"indices"},
    )
    async def indices_resource() -> str:
        import json  # noqa: PLC0415 — kept local; the resource is rarely read

        return json.dumps(await list_indices.fn(), indent=2, ensure_ascii=False)

    # --- the remote .rete graph surface -------------------------------------
    # Mounted rather than reimplemented: those four tools carry hand-written
    # descriptions teaching the range-read cost model, which an auto-generated
    # wrapper would lose.
    try:
        from open_pulse_sources.index._rete.mcp import (  # noqa: PLC0415
            build_server as build_rete,
        )

        mcp.mount(build_rete())
    except Exception:
        logger.exception("mcp: rete tools unavailable; continuing without them")

    return mcp


def http_app(path: str = "/") -> Any:
    """ASGI app for mounting into the FastAPI service."""
    return build_server().http_app(path=path)


def main() -> None:
    """stdio entry point: ``python -m open_pulse_sources.service.mcp_api``."""
    logging.basicConfig(
        level=os.getenv("OPS_MCP_LOG_LEVEL", "WARNING").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    build_server().run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
