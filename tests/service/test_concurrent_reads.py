"""HTTP and MCP reads overlap without blocking health or crossing results."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi import FastAPI
from fastmcp import Client

from open_pulse_sources.mcp_server.server import create_mcp
from open_pulse_sources.retrieval.github_rag import GitHubRagProvider
from open_pulse_sources.service.retrieval import router


@pytest.mark.parametrize("concurrency", [2, 8, 16])
def test_mixed_transports_overlap_and_health_stays_responsive(monkeypatch, concurrency):
    monkeypatch.setenv("API_TOKEN", "concurrency-test")

    async def run():
        loop = asyncio.get_running_loop()
        # This barrier tests overlapping reads, not the host CPU-dependent
        # default executor size. asyncio.run shuts this executor down afterward.
        loop.set_default_executor(ThreadPoolExecutor(max_workers=concurrency))
        entered = asyncio.Queue()
        release = threading.Event()

        class Store:
            client = None

            def collection_exists(self, collection):
                loop.call_soon_threadsafe(entered.put_nowait, threading.get_ident())
                if not release.wait(10):
                    raise RuntimeError("Test event loop was blocked")
                return True

            def search(self, collection, *, query_vector, **kwargs):
                number = int(query_vector[0])
                return [{"id": str(number), "score": 1, "payload": {"repo_id": f"example/{number}"}}]

        class Embedder:
            async def embed_all(self, inputs):
                await asyncio.sleep(0)
                return [[float(inputs[0])]]

        store = Store()
        store.client = store
        app = FastAPI()
        app.include_router(router)
        app.state.retrieval_providers = {"github": GitHubRagProvider(store=store, embedder=Embedder())}

        @app.get("/health")
        async def health():
            return {"status": "healthy"}

        async with Client(create_mcp(app.state)) as mcp, httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", headers={"Authorization": "Bearer concurrency-test"}) as http:
            async def call(number):
                arguments = {"query": str(number)}
                if number % 2:
                    result = await mcp.call_tool("search_github_rag", arguments)
                    return result.structured_content["data"]
                result = await http.post("/v2/retrieval/github/search", json=arguments)
                result.raise_for_status()
                return result.json()["data"]

            tasks = [asyncio.create_task(call(n)) for n in range(concurrency)]
            try:
                for _ in tasks:
                    thread = await asyncio.wait_for(entered.get(), timeout=5)
                    assert thread != threading.get_ident()
                response = await http.get("/health")
                assert response.status_code == 200
                assert not any(task.done() for task in tasks)
            finally:
                release.set()
                results = await asyncio.gather(*tasks)
            assert [result[0]["repo_id"] for result in results] == [f"example/{n}" for n in range(concurrency)]

    asyncio.run(run())
