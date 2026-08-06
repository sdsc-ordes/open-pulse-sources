"""The /mcp mount and its ASGI bearer check.

A mounted ASGI sub-app never reaches FastAPI's dependency graph, so the token
check lives in middleware. These tests pin that it behaves like
``auth.verify_token``: fail closed on unset API_TOKEN, 401 on missing/wrong
token, pass through on a match.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette

from open_pulse_sources.service.mcp_mount import (
    MCP_MOUNT_PATH,
    BearerTokenMiddleware,
    build_mcp_app,
)

TEST_API_TOKEN = "test-api-token"  # noqa: S105 — test fixture

HTTP_OK = 200
HTTP_UNAUTHORIZED = 401
HTTP_SERVICE_UNAVAILABLE = 503


async def _sentinel(scope: dict, receive: Any, send: Any) -> None:  # noqa: ANN401, ARG001
    """Minimal ASGI app standing in for the real MCP server."""
    body = b'{"reached": true}'
    await send({
        "type": "http.response.start",
        "status": HTTP_OK,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
    })
    await send({"type": "http.response.body", "body": body})


def _request(headers: dict[str, str] | None = None) -> tuple[int, Any]:
    app = BearerTokenMiddleware(_sentinel)

    async def _run() -> tuple[int, Any]:
        transport = ASGITransport(app=app)  # type: ignore[arg-type]
        async with AsyncClient(
            transport=transport, base_url="http://testserver", headers=headers or {},
        ) as client:
            response = await client.post("/", json={})
        body = None
        if response.headers.get("content-type", "").startswith("application/json"):
            body = response.json()
        return response.status_code, body

    return asyncio.run(_run())


@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_TOKEN", TEST_API_TOKEN)


def test_valid_token_passes_through() -> None:
    status, body = _request({"Authorization": f"Bearer {TEST_API_TOKEN}"})
    assert status == HTTP_OK
    assert body == {"reached": True}


def test_missing_header_is_401() -> None:
    status, body = _request()
    assert status == HTTP_UNAUTHORIZED
    assert "Missing bearer token" in body["detail"]


def test_wrong_token_is_401() -> None:
    status, body = _request({"Authorization": "Bearer nope"})
    assert status == HTTP_UNAUTHORIZED
    assert "Invalid bearer token" in body["detail"]


@pytest.mark.parametrize("header", [
    "nope",                              # no scheme
    "Basic dXNlcjpwYXNz",                # wrong scheme
    f"Token {TEST_API_TOKEN}",           # right secret, wrong scheme
    "Bearer ",                           # empty credential
])
def test_malformed_authorization_is_401(header: str) -> None:
    status, _ = _request({"Authorization": header})
    assert status == HTTP_UNAUTHORIZED


def test_scheme_is_case_insensitive() -> None:
    status, _ = _request({"Authorization": f"bearer {TEST_API_TOKEN}"})
    assert status == HTTP_OK


def test_fails_closed_when_api_token_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("API_TOKEN", raising=False)
    status, body = _request({"Authorization": "Bearer anything"})
    assert status == HTTP_SERVICE_UNAVAILABLE
    assert "API_TOKEN is unset" in body["detail"]


def test_non_http_scopes_pass_through() -> None:
    """Lifespan must not be authenticated — there is no request to check."""
    seen: list[str] = []

    async def _inner(scope: dict, receive: Any, send: Any) -> None:  # noqa: ANN401, ARG001
        seen.append(scope["type"])

    asyncio.run(BearerTokenMiddleware(_inner)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


# --- the mount itself ------------------------------------------------------

def test_build_mcp_app_returns_a_mountable_app() -> None:
    app = build_mcp_app()
    assert app is not None
    # The parent FastAPI app adopts this lifespan; without it FastMCP's session
    # manager never starts.
    assert hasattr(app, "lifespan")


def test_build_mcp_app_respects_the_disable_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RETE_MCP_ENABLED", "false")
    assert build_mcp_app() is None


def test_missing_fastmcp_degrades_to_not_mounted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No fastmcp must mean 'no /mcp', not a dead service."""
    import builtins  # noqa: PLC0415

    real_import = builtins.__import__

    def _fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "open_pulse_sources.index._rete.mcp" or name == "fastmcp":
            message = "No module named 'fastmcp'"
            raise ImportError(message)
        return real_import(name, *args, **kwargs)

    monkeypatch.setenv("RETE_MCP_ENABLED", "true")
    monkeypatch.setattr(builtins, "__import__", _fake_import)
    assert build_mcp_app() is None


def test_mounts_under_the_documented_path() -> None:
    assert MCP_MOUNT_PATH == "/mcp"

    mcp_app = build_mcp_app()
    assert mcp_app is not None
    parent = Starlette(lifespan=mcp_app.lifespan)
    parent.mount(MCP_MOUNT_PATH, mcp_app)
    paths = [getattr(r, "path", None) for r in parent.routes]
    assert MCP_MOUNT_PATH in paths


def test_service_app_advertises_the_mcp_endpoint() -> None:
    from open_pulse_sources.service.app import app  # noqa: PLC0415

    mounted = [
        getattr(r, "path", None) for r in app.routes
        if getattr(r, "path", None) == MCP_MOUNT_PATH
    ]
    assert mounted == [MCP_MOUNT_PATH]
