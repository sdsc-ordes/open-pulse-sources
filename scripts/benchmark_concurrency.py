"""Offline HTTP/MCP concurrency benchmark with deterministic fake backend I/O.

Runs real routing, validation and provider code, with no credentials, index files,
upstream calls or sockets. Measures dispatch overhead and event-loop blocking;
not production Qdrant/model capacity. Run from the sources environment.
"""

# ruff: noqa: INP001 - standalone operator command

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import time

import httpx
from fastapi import FastAPI
from fastmcp import Client
from pydantic import BaseModel, Field

from open_pulse_sources.mcp_server.server import create_mcp
from open_pulse_sources.retrieval.github_rag import GitHubRagProvider
from open_pulse_sources.service.retrieval import router


class Measurement(BaseModel):
    transport: str
    concurrency: int
    requests: int
    elapsed_s: float
    requests_per_second: float
    p50_ms: float
    p95_ms: float
    max_event_loop_lag_ms: float


class Settings(BaseModel):
    requests: int = Field(default=32, ge=1, le=10000)
    concurrency: list[int] = Field(default=[1, 4, 8, 16], min_length=1, max_length=20)
    backend_delay_ms: int = Field(default=50, ge=0, le=1000)


def benchmark_app(delay: float):
    class Store:
        def __init__(self):
            self.client = self

        def collection_exists(self, collection):
            time.sleep(delay)
            return True

        def search(self, collection, *, query_vector, **kwargs):
            time.sleep(delay)
            return [{"id": str(int(query_vector[0])), "score": 1, "payload": {"repo_id": f"example/repo{int(query_vector[0])}"}}]

    class Embedder:
        async def embed_all(self, inputs):
            await asyncio.sleep(0)
            return [[float(inputs[0])]]

    app = FastAPI()
    app.include_router(router)
    app.state.retrieval_providers = {"github": GitHubRagProvider(store=Store(), embedder=Embedder())}
    return app


async def measure(call, *, transport, concurrency, requests):
    slots = asyncio.Semaphore(concurrency)
    latencies = []
    lag = []

    async def heartbeat():
        while True:
            started = time.perf_counter()
            await asyncio.sleep(0.005)
            lag.append(max(0, time.perf_counter() - started - 0.005))

    async def request(number):
        async with slots:
            started = time.perf_counter()
            data = await call({"query": str(number), "top_k": 1})
            assert data[0]["repo_id"] == f"example/repo{number}", "Concurrent response crossed requests"
            latencies.append(time.perf_counter() - started)

    pulse = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    started = time.perf_counter()
    try:
        await asyncio.gather(*(request(n) for n in range(requests)))
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
    elapsed = time.perf_counter() - started
    latencies.sort()
    return Measurement(
        transport=transport, concurrency=concurrency, requests=requests,
        elapsed_s=round(elapsed, 3), requests_per_second=round(requests / elapsed, 2),
        p50_ms=round(latencies[math.ceil(requests * 0.5) - 1] * 1000, 2),
        p95_ms=round(latencies[math.ceil(requests * 0.95) - 1] * 1000, 2),
        max_event_loop_lag_ms=round(max(lag, default=0) * 1000, 2),
    )


async def benchmark(settings):
    os.environ["API_TOKEN"] = "benchmark-only"  # Disposable process, fake backends only.
    app = benchmark_app(settings.backend_delay_ms / 1000)
    results = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://benchmark", headers={"Authorization": "Bearer benchmark-only"}) as http, Client(create_mcp(app.state)) as mcp:
        async def http_call(arguments):
            response = await http.post("/v2/retrieval/github/search", json=arguments)
            response.raise_for_status()
            return response.json()["data"]

        async def mcp_call(arguments):
            result = await mcp.call_tool("search_github_rag", arguments)
            return result.structured_content["data"]

        for transport, call in (("http", http_call), ("mcp", mcp_call)):
            await call({"query": "0", "top_k": 1})  # Exclude first-import cost.
            for concurrency in settings.concurrency:
                results.append(await measure(call, transport=transport, concurrency=concurrency, requests=settings.requests))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=32)
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 4, 8, 16])
    parser.add_argument("--backend-delay-ms", type=int, default=50)
    settings = Settings.model_validate(vars(parser.parse_args()))
    if any(value < 1 or value > 128 for value in settings.concurrency):
        parser.error("concurrency values must be between 1 and 128")
    results = asyncio.run(benchmark(settings))
    print(json.dumps({"synthetic": True, "settings": settings.model_dump(), "results": [row.model_dump() for row in results]}, indent=2))


if __name__ == "__main__":
    main()
