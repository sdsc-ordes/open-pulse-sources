"""Service ownership must reuse RCP transports without changing CLI lifetimes."""
# ruff: noqa: SLF001

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from open_pulse_sources.index._rcp.embed_client import RCPEmbeddingClient
from open_pulse_sources.index._rcp.reranker_client import RCPRerankerClient
from open_pulse_sources.service import retrieval

TEST_TOKEN = "test-only"


@pytest.fixture
def config():
    return SimpleNamespace(
        require_rcp=lambda: None,
        rcp=SimpleNamespace(
            base_url="https://rcp.invalid", token=TEST_TOKEN, batch_size=2,
            timeout_seconds=12, embedding_model="embed", reranker_model="rank",
        ),
    )


@pytest.fixture
def clients(monkeypatch):
    created = []
    original = httpx.AsyncClient

    async def respond(request):
        await asyncio.sleep(0)
        payload = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer test-only"
        if request.url.path == "/embeddings":
            return httpx.Response(200, json={
                "data": [{"embedding": [float(text)]} for text in payload["input"]],
            })
        return httpx.Response(200, json={
            "results": [{"index": 0, "relevance_score": float(payload["query"])}],
        })

    def create(**kwargs):
        client = original(transport=httpx.MockTransport(respond), **kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", create)
    return created


async def request(client, value="1"):
    if isinstance(client, RCPEmbeddingClient):
        return await client.embed_all([value])
    return await client.rerank(value, ["document"])


@pytest.mark.parametrize("client_type", [RCPEmbeddingClient, RCPRerankerClient])
def test_concurrent_pool_reuse_and_explicit_close(config, clients, client_type):
    client = client_type(config)

    async def run():
        async def call(value):
            client.start()
            return await request(client, str(value))

        results = await asyncio.gather(*(call(value) for value in range(1, 9)))
        expected = (
            [[[float(value)]] for value in range(1, 9)]
            if client_type is RCPEmbeddingClient else
            [[{"index": 0, "relevance_score": float(value)}] for value in range(1, 9)]
        )
        assert results == expected
        assert len(clients) == 1
        assert not clients[0].is_closed
        await asyncio.gather(client.aclose(), client.aclose())
        assert clients[0].is_closed
        with pytest.raises(RuntimeError, match="closed"):
            await request(client)

    asyncio.run(run())


@pytest.mark.parametrize("client_type", [RCPEmbeddingClient, RCPRerankerClient])
def test_standalone_clients_remain_scoped_across_event_loops(config, clients, client_type):
    client = client_type(config)
    first = asyncio.run(request(client))
    second = asyncio.run(request(client))
    assert first == second
    assert len(clients) == 2
    assert all(client.is_closed for client in clients)


@pytest.mark.parametrize("client_type", [RCPEmbeddingClient, RCPRerankerClient])
def test_failed_and_cancelled_requests_leave_shared_pool_usable(config, monkeypatch, client_type):
    original = httpx.AsyncClient
    entered = asyncio.Event()
    created = []

    async def respond(request):
        payload = json.loads(request.content)
        value = payload.get("query") or payload["input"][0]
        if value == "cancel":
            entered.set()
            await asyncio.Event().wait()
        if value == "fail":
            raise httpx.ConnectError("synthetic failure", request=request)
        return httpx.Response(200, json={
            "data": [{"embedding": [1.0]}],
            "results": [{"index": 0, "relevance_score": 1.0}],
        })

    def create(**kwargs):
        client = original(transport=httpx.MockTransport(respond), **kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", create)

    async def run():
        client = client_type(config)
        client.start()
        with pytest.raises(httpx.ConnectError):
            await request(client, "fail")
        cancelled = asyncio.create_task(request(client, "cancel"))
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert await request(client)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        assert await request(client)
        assert len(created) == 1
        assert not created[0].is_closed
        await client.aclose()
        assert created[0].is_closed

    asyncio.run(run())


def test_service_first_calls_publish_one_provider_and_close_both_pools(config, clients, monkeypatch):
    built = []

    def build():
        provider = SimpleNamespace(
            _embedder=RCPEmbeddingClient(config), _reranker=RCPRerankerClient(config),
        )
        built.append(provider)
        return provider

    monkeypatch.setattr(retrieval.importlib, "import_module", lambda _name: SimpleNamespace(build_default_provider=build))
    state = SimpleNamespace()

    async def run():
        providers = await asyncio.gather(*(retrieval._provider(state, "ror") for _ in range(8)))
        assert len(built) == 1
        assert all(provider is built[0] for provider in providers)
        await asyncio.gather(*(request(provider._embedder) for provider in providers))
        await request(providers[0]._reranker)
        assert len(clients) == 2
        assert all(not client.is_closed for client in clients)
        await retrieval.close_retrieval_providers(state)
        await retrieval.close_retrieval_providers(state)
        assert all(client.is_closed for client in clients)
        assert not state.retrieval_providers

    asyncio.run(run())


def test_service_pool_initialization_failure_closes_partial_provider(config, clients, monkeypatch):
    class BrokenReranker(RCPRerankerClient):
        def start(self):
            raise RuntimeError("synthetic initialization failure")

    provider = SimpleNamespace(
        _embedder=RCPEmbeddingClient(config), _reranker=BrokenReranker(config),
    )
    monkeypatch.setattr(retrieval.importlib, "import_module", lambda _name: SimpleNamespace(build_default_provider=lambda: provider))
    state = SimpleNamespace()

    async def run():
        with pytest.raises(RuntimeError, match="initialization failure"):
            await retrieval._provider(state, "ror")
        assert not state.retrieval_providers
        assert len(clients) == 1
        assert clients[0].is_closed

    asyncio.run(run())


def test_pool_rejects_cross_loop_use(config, clients):
    client = RCPEmbeddingClient(config)

    async def start():
        client.start()
        return await request(client)

    owner = asyncio.new_event_loop()
    try:
        assert owner.run_until_complete(start()) == [[1.0]]
        with pytest.raises(RuntimeError, match="event loop"):
            asyncio.run(request(client))
    finally:
        owner.run_until_complete(client.aclose())
        owner.close()


def test_pool_cleanup_finishes_once_even_if_waiter_is_cancelled(config, monkeypatch):
    original = httpx.AsyncClient
    entered = asyncio.Event()
    release = asyncio.Event()
    closes = []

    class SlowCloseTransport(httpx.MockTransport):
        async def aclose(self):
            closes.append(True)
            entered.set()
            await release.wait()
            await super().aclose()

    def create(**kwargs):
        limits = kwargs["limits"]
        assert 0 < limits.max_keepalive_connections <= limits.max_connections < 100
        return original(
            transport=SlowCloseTransport(lambda _request: httpx.Response(200)), **kwargs,
        )

    monkeypatch.setattr(httpx, "AsyncClient", create)

    async def run():
        client = RCPEmbeddingClient(config)
        client.start()
        close = asyncio.create_task(client.aclose())
        await asyncio.wait_for(entered.wait(), timeout=1)
        close.cancel()
        with pytest.raises(asyncio.CancelledError):
            await close
        release.set()
        await client.aclose()
        assert closes == [True]
        with pytest.raises(RuntimeError, match="closed"):
            client.start()

    asyncio.run(run())
