"""Mount the rete MCP server into the FastAPI service, token-gated.

A mounted ASGI sub-app never sees FastAPI's dependency graph, so
``Depends(verify_token)`` cannot protect it — the check has to happen in ASGI
middleware. :class:`BearerTokenMiddleware` reimplements ``auth.verify_token``'s
contract at that layer: same ``API_TOKEN`` env var, same constant-time compare,
same fail-closed 503 when the variable is unset.

It is deliberately **raw ASGI** rather than Starlette's ``BaseHTTPMiddleware``,
which buffers the response body and breaks MCP's streamable-HTTP/SSE transport.

Disable the mount with ``RETE_MCP_ENABLED=false``. A missing ``fastmcp`` install
degrades to "not mounted" rather than a startup failure.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

MCP_MOUNT_PATH = "/mcp"
_FALSEY = {"false", "0", "no", "off"}


class BearerTokenMiddleware:
    """Enforce ``Authorization: Bearer $API_TOKEN`` on a mounted ASGI app."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            # Lifespan and anything non-HTTP passes straight through; there is
            # no request to authenticate.
            await self.app(scope, receive, send)
            return

        expected = os.getenv("API_TOKEN")
        if not expected:
            await self._reject(
                send, 503, "Auth not configured: API_TOKEN is unset",
            )
            return

        presented = self._bearer(scope)
        if presented is None:
            await self._reject(send, 401, "Missing bearer token", bearer=True)
            return
        if not hmac.compare_digest(presented, expected):
            await self._reject(send, 401, "Invalid bearer token", bearer=True)
            return

        await self.app(scope, receive, send)

    @staticmethod
    def _bearer(scope: dict) -> str | None:
        for raw_name, raw_value in scope.get("headers") or []:
            if raw_name.lower() != b"authorization":
                continue
            try:
                value = raw_value.decode("latin-1")
            except UnicodeDecodeError:
                return None
            scheme, _, token = value.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                return None
            return token.strip()
        return None

    @staticmethod
    async def _reject(
        send: Any,
        status: int,
        detail: str,
        *,
        bearer: bool = False,
    ) -> None:
        body = json.dumps({"detail": detail}).encode()
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ]
        if bearer:
            headers.append((b"www-authenticate", b"Bearer"))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def build_mcp_app() -> Any | None:
    """The MCP ASGI app to mount, or ``None`` if unavailable/disabled.

    Returns an app whose ``lifespan`` the parent FastAPI app must adopt —
    FastMCP's session manager is started there.
    """
    if os.getenv("RETE_MCP_ENABLED", "true").strip().lower() in _FALSEY:
        logger.info("mcp: disabled via RETE_MCP_ENABLED")
        return None
    try:
        from starlette.middleware import Middleware  # noqa: PLC0415

        # The full /v2 counterpart — it mounts the rete tools itself.
        from open_pulse_sources.service.mcp_api import build_server  # noqa: PLC0415
    except ImportError as exc:
        logger.warning("mcp: not mounted (%s)", exc)
        return None

    try:
        return build_server().http_app(
            path="/",
            middleware=[Middleware(BearerTokenMiddleware)],
        )
    except Exception:
        logger.exception("mcp: failed to build server; not mounting")
        return None
