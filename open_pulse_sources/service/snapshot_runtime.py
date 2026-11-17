"""Process-local snapshot admission, successful result reuse and cancellation."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from open_pulse_sources.service.snapshots import SnapshotRegistry

logger = logging.getLogger(__name__)


class SnapshotQueueFull(ValueError):
    """Admission is bounded independently of subprocess output."""


class SnapshotQueueTimeout(TimeoutError):
    """A query never acquired execution capacity."""


class RuntimeStats(BaseModel):
    cache_hits: int = 0
    cache_misses: int = 0
    coalesced: int = 0
    queue_rejected: int = 0
    queue_timeouts: int = 0
    execution_timeouts: int = 0
    executions: int = 0
    queue_seconds: float = 0
    execution_seconds: float = 0


class CachedResult(BaseModel):
    expires: float
    payload: bytes


class SharedWork(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    task: asyncio.Task
    waiters: int = 0


async def _finish_cleanup(cleanup: Awaitable[Any]) -> None:
    """Finish resource cleanup even if a caller repeats its cancellation."""
    task = asyncio.ensure_future(cleanup)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError


class ReteExecutor:
    """One service-loop owner; queued source work never occupies a global slot."""

    def __init__(self, concurrency: int):
        self.concurrency = concurrency
        self.stats = RuntimeStats()
        self._condition = asyncio.Condition()
        self._active = 0
        self._sources: dict[str, int] = {}
        self._queued = 0
        self._cache: OrderedDict[str, CachedResult] = OrderedDict()
        self._cache_bytes = 0
        self._inflight: dict[str, SharedWork] = {}
        self._closed = False

    async def aclose(self) -> None:
        self._closed = True
        tasks = [work.task for work in self._inflight.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()
        self._cache.clear()
        self._cache_bytes = 0

    def _trim_cache(self, registry: SnapshotRegistry) -> None:
        now = time.monotonic()
        for key in list(self._cache):
            if self._cache[key].expires <= now:
                self._cache_bytes -= len(self._cache.pop(key).payload)
        while self._cache and (
            len(self._cache) > registry.cache_max_entries
            or self._cache_bytes > registry.cache_max_bytes
        ):
            _, entry = self._cache.popitem(last=False)
            self._cache_bytes -= len(entry.payload)

    async def shared(
        self,
        key: str,
        registry: SnapshotRegistry,
        execute: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Serialize successes once and deserialize per caller; failures never cache."""
        if self._closed:
            raise SnapshotQueueFull("Snapshot runtime is closed")
        self._trim_cache(registry)
        if entry := self._cache.get(key):
            self._cache.move_to_end(key)
            self.stats.cache_hits += 1
            logger.debug("snapshot cache=hit")
            return json.loads(entry.payload)
        work = self._inflight.get(key)
        if work is None:
            if len(self._inflight) >= self.concurrency + registry.max_queued:
                self.stats.queue_rejected += 1
                raise SnapshotQueueFull("Snapshot request queue is full")
            self.stats.cache_misses += 1

            async def run() -> bytes:
                payload = json.dumps(
                    await execute(), ensure_ascii=False, allow_nan=False,
                ).encode()
                if (
                    registry.cache_max_entries
                    and len(payload) <= registry.cache_max_bytes
                ):
                    self._cache[key] = CachedResult(
                        expires=time.monotonic() + registry.cache_ttl_seconds,
                        payload=payload,
                    )
                    self._cache_bytes += len(payload)
                    self._trim_cache(registry)
                return payload

            work = SharedWork(task=asyncio.create_task(run()))
            self._inflight[key] = work
        else:
            self.stats.coalesced += 1
            logger.debug("snapshot cache=coalesced")
        work.waiters += 1
        try:
            return json.loads(await asyncio.shield(work.task))
        finally:
            work.waiters -= 1
            if not work.waiters:
                self._inflight.pop(key, None)
                if not work.task.done():
                    work.task.cancel()
                # Last departing caller owns cleanup; shield shared work from any
                # individual caller while others still need it.
                await _finish_cleanup(asyncio.gather(work.task, return_exceptions=True))

    async def _acquire(self, registry: SnapshotRegistry, path: str) -> float:
        started = time.monotonic()
        source_limit = next(
            (
                source.max_concurrent
                for source in registry.sources.values()
                if source.path == path
            ),
            1,
        )
        async with self._condition:

            def available() -> bool:
                return (
                    self._active < self.concurrency
                    and self._sources.get(path, 0) < source_limit
                )

            if not available():
                if self._queued >= registry.max_queued:
                    self.stats.queue_rejected += 1
                    raise SnapshotQueueFull("Snapshot query queue is full")
                self._queued += 1
                try:
                    async with asyncio.timeout(registry.queue_timeout_seconds):
                        await self._condition.wait_for(available)
                except TimeoutError as exc:
                    self.stats.queue_timeouts += 1
                    raise SnapshotQueueTimeout(
                        "Snapshot queue deadline exceeded",
                    ) from exc
                finally:
                    self._queued -= 1
            self._active += 1
            self._sources[path] = self._sources.get(path, 0) + 1
        elapsed = time.monotonic() - started
        self.stats.queue_seconds += elapsed
        return elapsed

    async def query(
        self, registry: SnapshotRegistry, path: str, sparql: str,
    ) -> list[dict[str, str]]:
        queue_seconds = await self._acquire(registry, path)
        started = time.monotonic()
        self.stats.executions += 1
        try:
            async with asyncio.timeout(registry.timeout_seconds):
                return await self._process(registry, path, sparql)
        except TimeoutError:
            self.stats.execution_timeouts += 1
            raise
        finally:
            elapsed = time.monotonic() - started
            self.stats.execution_seconds += elapsed
            logger.info(
                "snapshot query queue_ms=%.3f execution_ms=%.3f",
                queue_seconds * 1000,
                elapsed * 1000,
            )
            async with self._condition:
                self._active -= 1
                self._sources[path] -= 1
                if not self._sources[path]:
                    del self._sources[path]
                self._condition.notify_all()

    async def _process(
        self, registry: SnapshotRegistry, path: str, sparql: str,
    ) -> list[dict[str, str]]:
        # Shield creation itself: cancellation can arrive after the OS spawned
        # the child but before asyncio handed its Process object to this task.
        spawn = asyncio.create_task(
            asyncio.create_subprocess_exec(
                registry.executable,
                "sparql",
                "--json",
                "--memory-budget-mb",
                str(registry.memory_budget_mb),
                path,
                sparql,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            ),
        )
        process = None
        try:
            process = await asyncio.shield(spawn)
            assert process.stdout is not None
            chunks = []
            length = 0
            while chunk := await process.stdout.read(65536):
                length += len(chunk)
                if length > registry.max_output_bytes:
                    raise ValueError("Snapshot output exceeds limit")
                chunks.append(chunk)
            await process.wait()
            if process.returncode:
                raise ValueError("Snapshot query failed")
            payload = json.loads(b"".join(chunks))
            bindings = payload["results"]["bindings"]
            if len(bindings) > 10000:
                raise ValueError("Snapshot result exceeds row limit")
            return [
                {key: value["value"] for key, value in row.items()} for row in bindings
            ]
        finally:

            async def reap() -> None:
                child = process if process is not None else await spawn
                if child.returncode is None:
                    try:
                        child.kill()
                    except ProcessLookupError:
                        pass
                # Drain the bounded pipe buffers after killing. Process.wait()
                # alone can stall if stdout's transport was paused at its limit.
                await child.communicate()

            await _finish_cleanup(reap())


async def close_snapshot_executor(state: Any) -> None:
    executor = getattr(state, "snapshot_executor", None)
    if executor is not None:
        await executor.aclose()
        del state.snapshot_executor
