"""Runtime regressions use real short-lived subprocesses, never provider APIs."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from open_pulse_sources.service.snapshots import (
    ReteExecutor,
    SnapshotRegistry,
    operation,
)


def fixture_runtime(tmp_path, monkeypatch, *, delay=0.08, **settings):
    snapshot = tmp_path / "fixture.rete"
    snapshot.write_bytes(b"fixture-identity")
    launches = tmp_path / "launches"
    script = tmp_path / "rete-fixture"
    script.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
with open({str(launches)!r}, 'a') as f: f.write(str(os.getpid())+'\\n')
time.sleep({delay})
print('{{"results":{{"bindings":[]}}}}')
""")
    script.chmod(0o755)
    config = {
        "revision": "one",
        "executable": str(script),
        "sources": {
            "ror": {
                "path": str(snapshot),
                "id": "ror",
                "version": "export",
                "queries": {
                    "search": {
                        "sparql": "SELECT ?id WHERE {{ ?id <urn:name> {{query}} }} LIMIT {{rows}}",
                        "adapter": "ror",
                        "input": "search",
                    },
                },
            },
        },
        **settings,
    }
    config_path = tmp_path / "registry.json"

    def save():
        config_path.write_text(json.dumps(config))

    save()
    monkeypatch.setenv("SNAPSHOT_REGISTRY_PATH", str(config_path))
    state = SimpleNamespace()
    request = Request({"type": "http", "app": SimpleNamespace(state=state)})

    async def call(query="EPFL"):
        return await operation("ror", "search", {"query": query}, request)

    return call, snapshot, launches, config, save, state


def test_duplicates_share_success_and_cache_retains_evidence(tmp_path, monkeypatch):
    call, _, launches, _, _, _ = fixture_runtime(tmp_path, monkeypatch)

    async def run():
        responses = await asyncio.gather(*(call() for _ in range(6)))
        original = responses[0]["snapshots"][0]["id"]
        responses[0]["snapshots"][0]["id"] = "caller mutation"
        warm = await call("epfl")
        assert warm["snapshots"][0]["id"] == original
        assert all(r["data"] == [] for r in responses)
        assert len(launches.read_text().splitlines()) == 1

    asyncio.run(run())


def test_identity_and_config_revision_invalidate_success(tmp_path, monkeypatch):
    call, snapshot, launches, config, save, _ = fixture_runtime(tmp_path, monkeypatch)

    async def run():
        first = await call()
        await call()
        snapshot.write_bytes(b"changed-identity")
        second = await call()
        assert first["snapshots"] != second["snapshots"]
        config["revision"] = "two"
        save()
        await call()
        config["sources"]["ror"]["queries"]["search"]["sparql"] += " OFFSET 0"
        save()
        await call()
        assert len(launches.read_text().splitlines()) == 4

    asyncio.run(run())


def test_cancelled_waiter_does_not_cancel_remaining_waiter(tmp_path, monkeypatch):
    call, _, launches, _, _, _ = fixture_runtime(tmp_path, monkeypatch, delay=0.2)

    async def run():
        first = asyncio.create_task(call())
        second = asyncio.create_task(call())
        while not launches.exists():
            await asyncio.sleep(0.005)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await second)["data"] == []
        assert len(launches.read_text().splitlines()) == 1

    asyncio.run(run())


def test_last_cancelled_waiter_reaps_process(tmp_path, monkeypatch):
    call, _, launches, _, _, _ = fixture_runtime(tmp_path, monkeypatch, delay=30)

    async def run():
        task = asyncio.create_task(call())
        while not launches.exists():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(ProcessLookupError):
            os.kill(int(launches.read_text()), 0)

    asyncio.run(run())


def test_change_during_query_is_failure_and_never_cached(tmp_path, monkeypatch):
    call, snapshot, launches, _, _, _ = fixture_runtime(
        tmp_path, monkeypatch, delay=0.2,
    )

    async def run():
        task = asyncio.create_task(call())
        while not launches.exists():
            await asyncio.sleep(0.005)
        snapshot.write_bytes(b"replaced during execution")
        with pytest.raises(HTTPException) as error:
            await task
        assert error.value.status_code == 503
        assert (await call())["data"] == []
        assert len(launches.read_text().splitlines()) == 2

    asyncio.run(run())


def test_execution_errors_not_cached_as_empty(tmp_path, monkeypatch):
    call, _, launches, config, _, _ = fixture_runtime(tmp_path, monkeypatch)
    from pathlib import Path

    script = Path(config["executable"])
    original = script.read_text()
    script.write_text(original.replace("print(", "sys.exit(2)\nprint("))

    async def run():
        with pytest.raises(HTTPException) as error:
            await call()
        assert error.value.status_code == 503
        script.write_text(original)
        assert (await call())["data"] == []
        assert len(launches.read_text().splitlines()) == 2

    asyncio.run(run())


def test_queue_wait_has_separate_deadline_from_execution(tmp_path, monkeypatch):
    _, _, _, config, _, _ = fixture_runtime(
        tmp_path,
        monkeypatch,
        delay=0.12,
        max_concurrent=1,
        timeout_seconds=0.2,
        queue_timeout_seconds=1,
    )
    registry = SnapshotRegistry.model_validate(config)

    async def run():
        executor = ReteExecutor(1)
        assert await asyncio.gather(
            *(
                executor.query(registry, "fixture.rete", f"SELECT * {{}} LIMIT {i}")
                for i in range(3)
            ),
        ) == [[], [], []]

    asyncio.run(run())


def test_slow_source_queue_does_not_hold_global_slots(tmp_path, monkeypatch):
    _, _, launches, config, _, _ = fixture_runtime(tmp_path, monkeypatch, delay=0.15)
    registry = SnapshotRegistry.model_validate(config)

    async def run():
        executor = ReteExecutor(2)
        slow = [
            asyncio.create_task(
                executor.query(registry, "slow.rete", f"SELECT * {{}} LIMIT {i}"),
            )
            for i in range(3)
        ]
        while not launches.exists():
            await asyncio.sleep(0.005)
        fast = asyncio.create_task(
            executor.query(registry, "fast.rete", "SELECT * {} LIMIT 1"),
        )
        await fast
        assert not slow[-1].done()
        await asyncio.gather(*slow)

    asyncio.run(run())


def test_saturation_and_queue_timeout_are_distinct(tmp_path, monkeypatch):
    _, _, launches, config, _, _ = fixture_runtime(
        tmp_path,
        monkeypatch,
        delay=0.3,
        max_concurrent=1,
        max_queued=1,
        queue_timeout_seconds=0.04,
    )
    registry = SnapshotRegistry.model_validate(config)

    async def run():
        executor = ReteExecutor(1)
        active = asyncio.create_task(
            executor.query(registry, "a.rete", "SELECT * {} LIMIT 1"),
        )
        while not launches.exists():
            await asyncio.sleep(0.005)
        queued = asyncio.create_task(
            executor.query(registry, "a.rete", "SELECT * {} LIMIT 2"),
        )
        await asyncio.sleep(0.005)
        with pytest.raises(ValueError, match=r"queue.*full"):
            await executor.query(registry, "b.rete", "SELECT * {} LIMIT 3")
        with pytest.raises(TimeoutError, match="queue"):
            await queued
        await active

    asyncio.run(run())


@pytest.mark.parametrize(
    "settings",
    [{"cache_max_entries": 1}, {"cache_max_bytes": 1}, {"cache_ttl_seconds": 0.01}],
)
def test_cache_eviction_expiry_and_bytes_are_bounded(tmp_path, monkeypatch, settings):
    call, _, launches, _, _, _ = fixture_runtime(
        tmp_path, monkeypatch, delay=0.02, **settings,
    )

    async def run():
        await call("first")
        await call("second")
        await asyncio.sleep(0.02)
        await call("first")
        assert len(launches.read_text().splitlines()) == 3

    asyncio.run(run())


def test_cache_hit_preserves_upstream_and_revalidates_missing_file(
    tmp_path, monkeypatch,
):
    call, snapshot, launches, config, save, state = fixture_runtime(
        tmp_path, monkeypatch,
    )
    config["sources"]["ror"]["upstream"] = [
        {
            "id": "https://example.org/export",
            "date": "2025-01-01",
            "evidence": [
                {"source": "operator", "field": "export_date", "value": "2025-01-01"},
            ],
        },
    ]
    save()

    async def run():
        first = await call()
        warm = await call()
        assert warm == first
        assert warm["snapshots"][0]["upstream"][0]["date"] == "2025-01-01"
        assert state.snapshot_executor.stats.cache_hits == 1
        snapshot.unlink()
        with pytest.raises(HTTPException) as error:
            await call()
        assert error.value.status_code == 503
        assert len(launches.read_text().splitlines()) == 1

    asyncio.run(run())


def test_shutdown_reaps_shared_processes(tmp_path, monkeypatch):
    from open_pulse_sources.service.snapshot_runtime import close_snapshot_executor

    call, _, launches, _, _, state = fixture_runtime(tmp_path, monkeypatch, delay=30)

    async def run():
        task = asyncio.create_task(call())
        while not launches.exists():
            await asyncio.sleep(0.005)
        await close_snapshot_executor(state)
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(ProcessLookupError):
            os.kill(int(launches.read_text()), 0)

    asyncio.run(run())


def test_executor_reaps_when_output_exceeds_paused_pipe_limit(tmp_path, monkeypatch):
    from pathlib import Path

    _, _, _, config, _, _ = fixture_runtime(tmp_path, monkeypatch)
    Path(config["executable"]).write_text(
        f'#!{sys.executable}\nprint("x" * 10000000)\n',
    )
    config["max_output_bytes"] = 1024
    registry = SnapshotRegistry.model_validate(config)

    async def run():
        with pytest.raises(ValueError, match="output exceeds"):
            async with asyncio.timeout(2):
                await ReteExecutor(1).query(
                    registry, "fixture.rete", "SELECT * {} LIMIT 1",
                )

    asyncio.run(run())


def test_repeated_cancellation_waits_for_spawn_and_reap(tmp_path, monkeypatch):
    _, _, _, config, _, _ = fixture_runtime(tmp_path, monkeypatch, delay=30)
    registry = SnapshotRegistry.model_validate(config)
    real_spawn = asyncio.create_subprocess_exec

    async def run():
        spawned = asyncio.Event()
        release = asyncio.Event()
        children = []

        async def delayed_spawn(*args, **kwargs):
            child = await real_spawn(*args, **kwargs)
            children.append(child)
            spawned.set()
            await release.wait()
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)
        task = asyncio.create_task(ReteExecutor(1).query(registry, "fixture.rete", "SELECT * {} LIMIT 1"))
        await spawned.wait()
        task.cancel()
        await asyncio.sleep(.01)
        task.cancel()
        await asyncio.sleep(.01)
        try:
            assert not task.done(), "caller must await child cleanup despite repeated cancellation"
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(.02)
        with pytest.raises(ProcessLookupError):
            os.kill(children[0].pid, 0)

    asyncio.run(run())
