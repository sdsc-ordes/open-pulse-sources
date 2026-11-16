"""Read-only scholar snapshot boundary and provenance tests."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from open_pulse_sources.service import scholar_snapshots as scholar


@pytest.mark.parametrize(
    "query",
    [
        'SELECT ?s WHERE { ?s ?p "SERVICE INSERT FROM" }',
        "PREFIX x: <http://example.org/> SELECT ?s WHERE { ?s x:delete ?o } LIMIT 2",
    ],
)
def test_select_parser_bounds_without_rejecting_literals(query):
    bounded = scholar.bounded_select(query, 10)
    assert bounded.endswith("LIMIT 10")
    from rdflib.plugins.sparql.parser import parseQuery

    assert parseQuery(bounded)[1].name == "SelectQuery"


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * WHERE { SERVICE <https://example.org/> { ?s ?p ?o } }",
        "SELECT * FROM <https://example.org/> WHERE { ?s ?p ?o }",
        "INSERT DATA { <urn:s> <urn:p> <urn:o> }",
        "ASK { ?s ?p ?o }",
        "SELECT * WHERE { ?s ?p ?o } LIMIT 1; DROP ALL",
        "SELECT * WHERE { { SELECT * FROM <urn:remote> WHERE { ?s ?p ?o } } }",
    ],
)
def test_rejects_network_and_non_select_queries(query):
    with pytest.raises(HTTPException) as error:
        scholar.bounded_select(query, 10)
    assert error.value.status_code == 422


def test_catalog_discovery_is_not_dataset_observation():
    result = asyncio.run(scholar.list_snapshots(scholar.ListInput(), SimpleNamespace()))
    assert result["snapshots"] == []
    assert result["data"]["total"] == 120
    assert len(result["data"]["entries"]) == 20
    assert len(result["data"]["datasets"]) == 31
    assert "locations" not in result["data"]["entries"][0]


def test_schema_capability_explicitly_unsupported():
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            scholar.inspect_snapshot(
                scholar.InspectInput(
                    catalog_id="c4dt/c4dt-2026-07-20.rete", include_schema=True,
                ),
                SimpleNamespace(),
            ),
        )
    assert error.value.status_code == 501


def test_card_original_source_metadata_never_uses_build_date():
    entry = scholar._entry("c4dt/c4dt-2026-07-20.rete")  # noqa: SLF001 - boundary unit test
    descriptor = scholar.snapshot_descriptor(entry, entry.artifact_url, {"etag": "abc"})
    scholar.enrich_descriptor(
        descriptor,
        {
            "source": "https://github.com/c4dt/showcase_v2",
            "source_date": "2026-07-20",
            "title": "C4DT Showcase",
            "build": {"recarded": {"at": "2026-11-13", "by": "rete-cli 0.7.3"}},
        },
    )
    original = descriptor["upstream"][-1]
    assert original["url"] == "https://github.com/c4dt/showcase_v2"
    assert original["date"] == "2026-07-20"
    assert original["version"] is None
    assert descriptor["rete"]["engine"] == "rete-cli 0.7.3"


def test_card_replaces_only_wholly_unknown_upstream_placeholder():
    unknown = {"id": "unknown-dataset", "url": None, "title": None, "version": None, "date": None, "evidence": []}
    declared = [{**unknown, "id": f"declared-{index}", "url": f"https://example.org/input-{index}"} for index in range(5)]
    descriptor = {"rete": {"url": "https://data.graphplaza.com/example/file.rete"}, "upstream": [unknown, *declared]}
    scholar.enrich_descriptor(descriptor, {"source": "https://example.org/original"})
    assert len(descriptor["upstream"]) == 6
    assert descriptor["upstream"][:5] == declared
    assert descriptor["upstream"][-1]["url"] == "https://example.org/original"
    assert all(source["id"] != "unknown-dataset" for source in descriptor["upstream"])


def test_changed_file_rejects_results(monkeypatch):
    identities = iter([{"etag": "one"}, {"etag": "two"}])

    async def identity(url):
        return next(identities)

    class Executor:
        async def run(self, args):
            return {"source": "https://example.org", "results": {"bindings": []}}

    monkeypatch.setattr(scholar, "remote_identity", identity)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            scholar.query_snapshot(
                scholar.QueryInput(
                    catalog_id="c4dt/c4dt-2026-07-20.rete",
                    query="SELECT * WHERE {?s ?p ?o}",
                ),
                SimpleNamespace(scholar_executor=Executor()),
            ),
        )
    assert error.value.status_code == 503
    assert "changed" in error.value.detail


def test_http_mcp_share_envelope_and_auth(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from fastmcp import Client

    from open_pulse_sources.mcp_server.server import create_mcp

    async def identity(url):
        return {"etag": "one", "content_length": 10, "header_sha256": "abcd"}

    class Executor:
        async def run(self, args):
            if args[0] == "card-url":
                return {
                    "source": "https://github.com/c4dt/showcase_v2",
                    "source_date": "2026-07-20",
                }
            return {
                "head": {"vars": ["s"]},
                "results": {"bindings": [{"s": {"type": "uri", "value": "urn:test"}}]},
            }

    monkeypatch.setattr(scholar, "remote_identity", identity)
    app = FastAPI()
    app.include_router(scholar.router)
    app.state.scholar_executor = Executor()
    payload = {
        "catalog_id": "c4dt/c4dt-2026-07-20.rete",
        "query": "SELECT * WHERE {?s ?p ?o}",
        "max_rows": 1,
    }

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test",
        ) as http, Client(create_mcp(app.state)) as mcp:
            assert (
                await http.post("/v2/scholar-snapshots/query", json=payload)
            ).status_code in {401, 403}
            response = await http.post(
                "/v2/scholar-snapshots/query",
                json=payload,
                headers={"Authorization": "Bearer test-api-token"},
            )
            assert response.status_code == 200
            result = await mcp.call_tool("query_scholar_snapshot", payload)
            assert result.structured_content == response.json()
            descriptor = response.json()["snapshots"][0]
            assert descriptor["source"] == "c4dt"
            assert descriptor["upstream"][-1]["date"] == "2026-07-20"
            invalid = await http.post(
                "/v2/scholar-snapshots/query",
                json={**payload, "url": "https://example.org"},
                headers={"Authorization": "Bearer test-api-token"},
            )
            assert invalid.status_code == 422

    asyncio.run(run())


def test_refuses_full_download_response(monkeypatch):
    import httpx

    original = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, content=b"not-a-range"),
    )
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs),
    )
    with pytest.raises(HTTPException) as error:
        asyncio.run(scholar.remote_identity("https://example.org/test.rete"))
    assert "byte-range" in error.value.detail


def test_executor_kills_process_on_output_limit(monkeypatch):
    class Stream:
        async def read(self, size):
            return b"x" * 100

    class Process:
        returncode = None
        stdout = Stream()
        killed = False

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            return self.returncode

    process = Process()

    async def spawn(*args, **kwargs):
        assert "RLIMIT_AS" in args[2]
        assert kwargs["env"]["RETE_QUERY_BUDGET_MB"] == "128"
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    executor = scholar.ScholarExecutor()
    executor.max_output_bytes = 50
    with pytest.raises(HTTPException):
        asyncio.run(
            executor.run(["card-url", "--json", "https://example.org/file.rete"]),
        )
    assert process.killed


def test_executor_kills_process_on_deadline(monkeypatch):
    class Stream:
        async def read(self, size):
            await asyncio.sleep(10)

    class Process:
        returncode = None
        stdout = Stream()
        killed = False

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            return self.returncode

    process = Process()

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    executor = scholar.ScholarExecutor()
    executor.timeout_seconds = 0.01
    with pytest.raises(TimeoutError):
        asyncio.run(
            executor.run(["card-url", "--json", "https://example.org/file.rete"]),
        )
    assert process.killed


def test_catalog_cannot_name_untrusted_origin():
    entry = scholar._entry("c4dt/c4dt-2026-07-20.rete").model_copy(deep=True)  # noqa: SLF001
    entry.locations[0].url = "http://127.0.0.1/private.rete"
    with pytest.raises(HTTPException) as error:
        scholar._url(entry)  # noqa: SLF001 - origin boundary unit test
    assert error.value.status_code == 503


def test_search_terms_cannot_become_cli_options(monkeypatch):
    seen = []

    async def identity(url):
        return {"etag": "one"}

    class Executor:
        async def run(self, args):
            seen.append(args)
            return {"matches": []}

    monkeypatch.setattr(scholar, "remote_identity", identity)
    state = SimpleNamespace(scholar_executor=Executor())
    arguments = {"catalog_id": "c4dt/c4dt-2026-07-20.rete", "query": "--help"}
    asyncio.run(scholar.search_snapshot(scholar.SearchInput(**arguments), state))
    assert seen[-1][-3] == "--"
    assert seen[-1][-1] == "--help"
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            scholar.search_snapshot(
                scholar.SearchInput(**arguments, mode="contains"), state,
            ),
        )
    assert error.value.status_code == 422
