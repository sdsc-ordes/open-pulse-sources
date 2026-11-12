import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_retrieval_router_auth_bounds_and_contract(monkeypatch):
    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)
    calls = []

    class Provider:
        async def search(self, **kwargs):
            calls.append(kwargs)
            return [
                {"ror_id": "example", "score": 0.9, "scope_mode": kwargs["scope_mode"]},
            ]

    app.state.retrieval_providers = {"ror": Provider()}
    with TestClient(app) as client:
        assert (
            client.post("/v2/retrieval/ror/search", json={"query": "q"}).status_code
            == 401
        )
        headers = {"Authorization": "Bearer test"}
        assert (
            client.post(
                "/v2/retrieval/ror/search",
                headers=headers,
                json={"query": "q", "top_k": 201},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/v2/retrieval/ror/search",
                headers=headers,
                json={"query": "q", "scope_mode": "nope"},
            ).status_code
            == 422
        )
        response = client.post(
            "/v2/retrieval/ror/search",
            headers=headers,
            json={
                "query": "q",
                "scope_mode": "europe",
                "rerank": False,
                "filters": {"country_code": "CH"},
            },
        )
        assert response.status_code == 200
        assert response.json()["data"] == [
            {"ror_id": "example", "score": 0.9, "scope_mode": "europe"},
        ]
        assert calls == [
            {
                "query": "q",
                "scope_mode": "europe",
                "rerank": False,
                "filters": {"country_code": "CH"},
            },
        ]


def test_unavailable_provider_does_not_expose_errors(monkeypatch):
    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)

    class Provider:
        async def search(self, **kwargs):
            raise RuntimeError("credential=secret")

    app.state.retrieval_providers = {"ror": Provider()}
    with TestClient(app) as client:
        response = client.post(
            "/v2/retrieval/ror/search",
            headers={"Authorization": "Bearer test"},
            json={"query": "q"},
        )
    assert response.status_code == 503
    assert "secret" not in response.text


def test_partial_federated_errors_are_sanitized(monkeypatch):
    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)

    class Provider:
        async def search(self, **kwargs):
            return {
                "hits": [{"id": "one"}],
                "by_index": {},
                "errors": {"ror": "Bearer secret"},
            }

    app.state.retrieval_providers = {"federated": Provider()}
    with TestClient(app) as client:
        response = client.post(
            "/v2/retrieval/federated/search",
            headers={"Authorization": "Bearer test"},
            json={"query": "q"},
        )
    assert response.status_code == 200
    assert response.json()["data"]["hits"] == [{"id": "one"}]
    assert "secret" not in response.text


def test_hydrated_dates_are_serialized_as_iso_values(monkeypatch):
    from datetime import datetime, timezone

    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)

    class Provider:
        async def lookup(self, **kwargs):
            return {
                "records": [{"updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}],
                "by_index": {},
                "errors": {},
            }

    app.state.retrieval_providers = {"federated": Provider()}
    with TestClient(app) as client:
        response = client.post(
            "/v2/retrieval/federated/lookup",
            headers={"Authorization": "Bearer test"},
            json={"identifier": "x"},
        )
    assert response.status_code == 200
    assert (
        response.json()["data"]["records"][0]["updated_at"]
        == "2026-01-01T00:00:00+00:00"
    )


def test_route_executes_migrated_search_projection_and_filtering(monkeypatch):
    from open_pulse_sources.retrieval.github_rag import GitHubRagProvider
    from open_pulse_sources.service.retrieval import router
    from tests.retrieval.test_rag_single_collection_provider import (
        _FakeEmbedder,
        _FakeStore,
    )

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)
    store = _FakeStore()
    app.state.retrieval_providers = {
        "github": GitHubRagProvider(store=store, embedder=_FakeEmbedder()),
    }
    with TestClient(app) as client:
        response = client.post(
            "/v2/retrieval/github/search",
            headers={"Authorization": "Bearer test"},
            json={
                "query": "q",
                "top_k": 1,
                "filters": {"owner": {"$eq": "octocat"}, "invented": "ignored"},
                "rerank": False,
            },
        )
    assert response.status_code == 200
    hit = response.json()["data"][0]
    assert hit["repo_id"] == "octocat/Hello-World"
    assert "not_a_thin_key" not in hit
    assert store.calls == [
        {
            "collection": "github_repos",
            "top_k": 1,
            "filter_payload": {"owner": "octocat"},
        },
    ]


@pytest.mark.parametrize(
    ("provider", "method", "body"),
    [
        ("infoscience", "fetch_chunks", {"article_uuid": "a", "max_chunks": 201}),
        ("zenodo", "fetch_records", {"ids": ["x"] * 201}),
        ("huggingface", "lineage", {"repo_id": "a/b", "depth": 9}),
        ("federated", "lookup", {"identifier": "x", "indices": ["../reset"]}),
        ("snsf_grants", "search", {"filters": {}, "limit": 201}),
    ],
)
def test_operation_limits_reject_before_provider_construction(
    monkeypatch, provider, method, body,
):
    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post(
            f"/v2/retrieval/{provider}/{method}",
            headers={"Authorization": "Bearer test"},
            json=body,
        )
    assert response.status_code == 422
    assert not hasattr(app.state, "retrieval_providers")


@pytest.mark.parametrize("entity_types", [["data_connectors"], ["projects", "groups", "users", "data_connectors"]])
def test_renkulab_accepts_actual_entity_selections(monkeypatch, entity_types):
    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)
    calls = []

    class Provider:
        async def search(self, **kwargs):
            calls.append(kwargs)
            return [{"id": "one", "entity_type": "data_connectors"}]

    app.state.retrieval_providers = {"renkulab": Provider()}
    with TestClient(app) as client:
        response = client.post("/v2/retrieval/renkulab/search", headers={"Authorization": "Bearer test"}, json={"query": "q", "entity_types": entity_types, "filters": {"visibility": "public"}})
    assert response.status_code == 200
    assert calls == [{"query": "q", "entity_types": entity_types, "filters": {"visibility": "public"}}]


@pytest.mark.parametrize("entity", ["bogus", "datasets", "workflows"])
def test_renkulab_rejects_unsupported_entity_selections(monkeypatch, entity):
    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post("/v2/retrieval/renkulab/search", headers={"Authorization": "Bearer test"}, json={"query": "q", "entity_types": [entity]})
    assert response.status_code == 422
    assert not hasattr(app.state, "retrieval_providers")


def test_lineage_does_not_construct_semantic_backend(monkeypatch):
    from open_pulse_sources.retrieval import huggingface_rag
    from open_pulse_sources.service.retrieval import router

    monkeypatch.setenv("API_TOKEN", "test")
    monkeypatch.delenv("RCP_TOKEN", raising=False)

    def forbidden():
        raise RuntimeError("Lineage must not construct embedding or vector clients")

    async def lineage(repo_id, *, depth):
        assert repo_id == "owner/model"
        assert depth == 2
        return {"root": repo_id, "ancestors": {"level_1": [{"repo_id": "owner/base"}]}, "descendants": {}, "edges": [], "depth": depth}

    monkeypatch.setattr(huggingface_rag, "build_default_provider", forbidden)
    monkeypatch.setattr(huggingface_rag, "lineage", lineage)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post("/v2/retrieval/huggingface/lineage", headers={"Authorization": "Bearer test"}, json={"repo_id": "owner/model", "depth": 2})
    assert response.status_code == 200
    assert response.json()["data"]["ancestors"] == {"level_1": [{"repo_id": "owner/base"}]}
    assert not hasattr(app.state, "retrieval_providers")
