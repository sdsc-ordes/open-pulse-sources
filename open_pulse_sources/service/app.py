"""FastAPI entrypoint for the open-pulse-sources index service.

Serve with::

    uvicorn open_pulse_sources.service.app:app --host 0.0.0.0 --port 8080

Auth mirrors the monolith: every route (except ``/`` and ``/health``)
requires ``Authorization: Bearer <API_TOKEN>`` and fails closed when
``API_TOKEN`` is unset.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from open_pulse_sources.mcp_server.server import create_mcp
from open_pulse_sources.service.api import router
from open_pulse_sources.service.extractor import (
    close_extractor_jobs,
)
from open_pulse_sources.service.extractor import (
    router as extractor_router,
)
from open_pulse_sources.service.retrieval import (
    close_retrieval_providers,
)
from open_pulse_sources.service.retrieval import (
    router as retrieval_router,
)
from open_pulse_sources.service.scholar_snapshots import (
    router as scholar_snapshots_router,
)
from open_pulse_sources.service.snapshot_runtime import close_snapshot_executor
from open_pulse_sources.service.snapshots import router as snapshots_router

try:
    _VERSION = package_version("open-pulse-sources")
except PackageNotFoundError:
    _VERSION = "unknown"

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        async with app.state.mcp_http.lifespan(app):
            yield
    finally:
        await close_snapshot_executor(app.state)
        await close_extractor_jobs(app.state)
        await close_retrieval_providers(app.state)


app = FastAPI(
    title="Open Pulse Sources",
    description=(
        "RAG source-index service: ingest / search / stats / compact / reset "
        "for every index, plus the federated store manifest. Extracted from "
        "git-metadata-extractor's /v2/indices surface — routes keep the /v2 "
        "prefix for drop-in compatibility. Also serves /v2/rete/* (SPARQL over "
        "remote .rete graphs) and a read-only MCP endpoint at /mcp/."
    ),
    version=_VERSION,
    lifespan=lifespan,
)
app.include_router(router)
app.include_router(extractor_router)
app.include_router(retrieval_router)
app.include_router(snapshots_router)
app.include_router(scholar_snapshots_router)
app.state.mcp = create_mcp(app.state)
app.state.mcp_http = app.state.mcp.http_app(path="/", stateless_http=True, json_response=True)
app.mount("/mcp", app.state.mcp_http)


@app.middleware("http")
async def source_version_header(request: Request, call_next):
    response = await call_next(request)
    if response.status_code < 400 and _VERSION != "unknown":
        response.headers["X-Open-Pulse-Sources-Version"] = _VERSION
    return response


@app.get("/health", tags=["Service"])
async def health() -> dict[str, str]:
    """Liveness probe (open, no auth)."""
    return {"status": "healthy", "service": "open-pulse-sources"}


@app.get("/", include_in_schema=False)
async def root() -> dict[str, str]:
    return {
        "service": "open-pulse-sources",
        "docs": "/docs",
        "health": "/health",
    }


@app.exception_handler(ValueError)
async def missing_env_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    """Map missing-credential config errors to a clean 503.

    Every index config raises ``ValueError("Missing required environment
    variable: <NAME>")`` when a required credential is absent
    (``require_rcp()`` and friends). Without this handler those surfaced as
    raw 500s on the search/ingest routes (found in the 2026-07-14 live
    smoke tests — GME task brief 04). Other ValueErrors keep the default
    500 shape.
    """
    if "Missing required environment variable" in str(exc):
        return JSONResponse(status_code=503, content={"detail": str(exc)})
    return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})
