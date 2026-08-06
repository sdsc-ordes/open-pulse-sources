"""FastAPI entrypoint for the open-pulse-sources index service.

Serve with::

    uvicorn open_pulse_sources.service.app:app --host 0.0.0.0 --port 8080

Auth mirrors the monolith: every route (except ``/`` and ``/health``)
requires ``Authorization: Bearer <API_TOKEN>`` and fails closed when
``API_TOKEN`` is unset.
"""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from open_pulse_sources.service.api import router
from open_pulse_sources.service.mcp_mount import MCP_MOUNT_PATH, build_mcp_app

try:
    _VERSION = package_version("open-pulse-sources")
except PackageNotFoundError:
    _VERSION = "unknown"

# Built before the FastAPI app because the parent has to adopt the sub-app's
# lifespan — that is where FastMCP starts its session manager. None when
# fastmcp is absent or RETE_MCP_ENABLED is false.
_mcp_app = build_mcp_app()

app = FastAPI(
    title="Open Pulse Sources",
    description=(
        "RAG source-index service: ingest / search / stats / compact / reset "
        "for every index, plus the federated store manifest. Extracted from "
        "git-metadata-extractor's /v2/indices surface — routes keep the /v2 "
        "prefix for drop-in compatibility. Also serves /v2/rete/* (SPARQL over "
        "remote .rete graphs) and an MCP endpoint at /mcp."
    ),
    version=_VERSION,
    lifespan=getattr(_mcp_app, "lifespan", None),
)
app.include_router(router)

if _mcp_app is not None:
    # Token-gated inside the sub-app by BearerTokenMiddleware: a mounted ASGI
    # app never reaches FastAPI's dependency graph.
    app.mount(MCP_MOUNT_PATH, _mcp_app)


@app.get("/health", tags=["Service"])
async def health() -> dict[str, str]:
    """Liveness probe (open, no auth)."""
    return {"status": "healthy", "service": "open-pulse-sources"}


@app.get("/", include_in_schema=False)
async def root() -> dict[str, str]:
    payload = {
        "service": "open-pulse-sources",
        "docs": "/docs",
        "health": "/health",
    }
    if _mcp_app is not None:
        payload["mcp"] = MCP_MOUNT_PATH
    return payload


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
