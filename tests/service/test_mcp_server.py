"""MCP contracts with fake providers; no upstream requests or model calls."""

import asyncio
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from open_pulse_sources.mcp_server.server import create_mcp


def test_discovery_and_calls_share_bounded_retrieval_contract():
    calls = []

    class GitHub:
        async def search(self, **kwargs):
            calls.append(kwargs)
            return [{"repo_id": "example/project", "score": 0.9}]

    async def run():
        server = create_mcp(SimpleNamespace(retrieval_providers={"github": GitHub()}))
        async with Client(server) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            assert "search_github_rag" in tools
            assert "lineage_huggingface" in tools
            assert "fetch_infoscience_records" in tools
            assert not any("reset" in name or "ingest" in name for name in tools)
            schema = tools["search_github_rag"].inputSchema
            assert schema["properties"]["top_k"]["maximum"] == 200
            assert tools["search_github_rag"].annotations.readOnlyHint
            result = await client.call_tool("search_github_rag", {"query": "example"})
            assert result.structured_content["data"][0]["repo_id"] == "example/project"
            assert "service_version" in result.structured_content
            assert calls[-1]["top_k"] == 10
            before = len(calls)
            for arguments in (
                {"query": "x", "top_k": 201},
                {"query": "x", "surprise": True},
            ):
                with pytest.raises(ToolError):
                    await client.call_tool("search_github_rag", arguments)
            assert len(calls) == before

    asyncio.run(run())


def test_generic_search_uses_existing_index_runner(monkeypatch):
    from open_pulse_sources.service import api
    from open_pulse_sources.service.api_models import IndexSearchResponse

    async def search(payload, state):
        assert payload.query == "example"
        assert payload.top_k == 10
        return IndexSearchResponse(
            index_name="github_repos", query=payload.query, hits=[],
        )

    monkeypatch.setattr(api, "run_github_repos_search", search)

    async def run():
        async with Client(create_mcp(SimpleNamespace())) as client:
            result = await client.call_tool(
                "search_sources",
                {"index": "github_repos", "request": {"query": "example"}},
            )
            assert result.structured_content["data"]["status"] == "no_matches"
            with pytest.raises(ToolError):
                await client.call_tool(
                    "search_sources",
                    {"index": "../../reset", "request": {"query": "example"}},
                )
            manifest = await client.call_tool("list_sources", {})
            assert manifest.structured_content["data"]["status"] == "ok"
            assert manifest.structured_content["data"]["sources"]

    asyncio.run(run())


def test_backend_error_is_distinct_from_empty_result_and_sanitized():
    class Broken:
        async def search(self, **kwargs):
            raise RuntimeError("secret-token /private/index/path")

    async def run():
        server = create_mcp(SimpleNamespace(retrieval_providers={"github": Broken()}))
        async with Client(server) as client:
            with pytest.raises(ToolError) as error:
                await client.call_tool("search_github_rag", {"query": "example"})
            assert "secret-token" not in str(error.value)
            assert "/private/index" not in str(error.value)

    asyncio.run(run())


def test_concurrent_calls_share_http_provider_and_cleanup(monkeypatch):
    import httpx
    from fastapi import FastAPI

    from open_pulse_sources.service import retrieval

    monkeypatch.setenv("API_TOKEN", "test")
    calls = []
    closed = []

    class Provider:
        async def search(self, **kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0)
            return [{"ror_id": "example", "scope": kwargs["scope_mode"]}]

        async def aclose(self):
            closed.append(True)

    app = FastAPI()
    app.include_router(retrieval.router)
    app.state.retrieval_providers = {"ror": Provider()}
    arguments = {
        "query": "research",
        "top_k": 3,
        "scope_mode": "europe",
        "filters": {"country_code": "CH"},
        "rerank": False,
    }

    async def run():
        async with Client(create_mcp(app.state)) as mcp, httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test",
        ) as http:
            results = await asyncio.gather(
                mcp.call_tool("search_ror_rag", arguments),
                http.post(
                    "/v2/retrieval/ror/search",
                    json=arguments,
                    headers={"Authorization": "Bearer test"},
                ),
            )
            assert results[0].structured_content == results[1].json()
            assert calls == [arguments, arguments]
        await retrieval.close_retrieval_providers(app.state)
        assert closed == [True]
        assert not app.state.retrieval_providers

    asyncio.run(run())


def test_flat_grant_filters_and_lineage_need_no_model(monkeypatch):
    from open_pulse_sources.retrieval import huggingface_rag

    class Grants:
        def search(self, *, filters, text, sort, limit):
            assert filters.country == ["CH"]
            assert text is None
            assert sort == "start_date_desc"
            assert limit == 20
            return {"grants": [{"id": "one"}]}

    async def lineage(**kwargs):
        assert kwargs == {"repo_id": "owner/model", "depth": 3}
        return {"ancestors": [], "descendants": []}

    monkeypatch.setattr(huggingface_rag, "lineage", lineage)
    monkeypatch.delenv("RCP_API_KEY", raising=False)

    async def run():
        async with Client(
            create_mcp(SimpleNamespace(retrieval_providers={"snsf_grants": Grants()})),
        ) as client:
            result = await client.call_tool("search_snsf_grants", {"country": ["CH"]})
            assert result.structured_content["data"]["grants"][0]["id"] == "one"
            result = await client.call_tool(
                "lineage_huggingface", {"repo_id": "owner/model"},
            )
            assert result.structured_content["data"] == {
                "ancestors": [],
                "descendants": [],
            }

    asyncio.run(run())


def test_http_auth_and_rest_routes_remain_available(monkeypatch):
    from fastapi.testclient import TestClient

    from open_pulse_sources.service.app import app

    monkeypatch.setenv("API_TOKEN", "mcp-test-only")
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        headers = {"Accept": "application/json, text/event-stream"}
        assert client.post("/mcp/", json=request, headers=headers).status_code == 401
        headers["Authorization"] = "Bearer wrong"
        assert client.post("/mcp/", json=request, headers=headers).status_code == 401
        headers["Authorization"] = "Bearer mcp-test-only"
        result = client.post("/mcp/", json=request, headers=headers)
        assert result.status_code == 200
        assert result.json()["result"]["serverInfo"]["name"] == "Open Pulse Sources"
        monkeypatch.delenv("API_TOKEN")
        assert client.post("/mcp/", json=request, headers=headers).status_code in (
            401,
            503,
        )


def test_rete_tools_are_read_only_and_return_errors_as_data():
    async def run():
        async with Client(create_mcp(SimpleNamespace())) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            names = {"list_rete_datasets", "describe_rete_dataset",
                     "rete_starter_queries", "query_rete"}
            assert names <= set(tools)
            assert all(tools[name].annotations.readOnlyHint for name in names)
            listed = await client.call_tool("list_rete_datasets", {"group": "citations"})
            assert listed.structured_content["data"]["count"] > 0
            # Resolved from the catalog alone: no remote read happens.
            missing = await client.call_tool(
                "query_rete", {"dataset": "nope", "sparql": "ASK { ?s ?p ?o }"},
            )
            assert missing.structured_content["data"]["error"] == "unknown_dataset"
            with pytest.raises(ToolError):
                await client.call_tool("query_rete", {
                    "dataset": "ror", "sparql": "ASK { ?s ?p ?o }", "max_rows": 10_001,
                })

    asyncio.run(run())
