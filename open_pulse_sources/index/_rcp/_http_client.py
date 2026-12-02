"""Explicit, event-loop-owned pooling for long-lived RCP clients."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx


class RCPHttpClient:
    """Use scoped transports unless a service explicitly calls ``start``.

    A started client belongs to one event loop. Its owner must drain requests
    before ``aclose``; standalone clients can instead span ``asyncio.run`` calls.
    """

    def __init__(self) -> None:
        self._http_pool: httpx.AsyncClient | None = None
        self._http_loop: asyncio.AbstractEventLoop | None = None
        self._http_close_task: asyncio.Task[None] | None = None
        self._http_closed = False

    def _check_http_loop(self) -> None:
        if self._http_loop is not None and self._http_loop is not asyncio.get_running_loop():
            raise RuntimeError("RCP pool must be used and closed on its owning event loop")

    def start(self) -> None:
        """Enable a bounded reusable pool on the current loop, once, without I/O.

        No await separates construction from publication, so concurrent first
        service calls cannot create duplicate pools on the same event loop.
        """
        if self._http_closed:
            raise RuntimeError("RCP client is closed")
        self._check_http_loop()
        if self._http_pool is None:
            loop = asyncio.get_running_loop()
            self._http_pool = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
            self._http_loop = loop

    @asynccontextmanager
    async def _http_client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._http_closed:
            raise RuntimeError("RCP client is closed")
        self._check_http_loop()
        if self._http_pool is not None:
            yield self._http_pool
        else:
            async with httpx.AsyncClient() as client:
                yield client

    async def aclose(self) -> None:
        """Close once; cancellation of a waiter does not interrupt pool cleanup."""
        self._check_http_loop()
        self._http_closed = True
        if self._http_pool is not None:
            if self._http_close_task is None:
                self._http_close_task = asyncio.create_task(self._http_pool.aclose())
            await asyncio.shield(self._http_close_task)
