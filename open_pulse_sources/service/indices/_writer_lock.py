"""Serialize jobs sharing a cached DuckDB writer within a service worker."""
from __future__ import annotations

import asyncio
from functools import wraps
from typing import Any


def writer_lock(app_state: Any, index: str) -> asyncio.Lock:
    locks = getattr(app_state, "_index_writer_locks", None)
    if locks is None:
        locks = {}
        app_state._index_writer_locks = locks  # noqa: SLF001 — this module owns the slot
    if index not in locks:
        locks[index] = asyncio.Lock()
    return locks[index]


def serialized_writer(index: str):
    def decorate(function):
        @wraps(function)
        async def wrapped(*args, **kwargs):
            async with writer_lock(kwargs["app_state"], index):
                return await function(*args, **kwargs)
        return wrapped
    return decorate
