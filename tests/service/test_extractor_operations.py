"""Source auxiliary contract checks using fake backends and temporary stores."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from open_pulse_sources.service import extractor as api
from open_pulse_sources.service import extractor_ingest as ingest
from open_pulse_sources.service import extractor_lookups as lookups
from open_pulse_sources.service.api_models import IndexIngestJob, IndexIngestJobStatus


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client


HEADERS = {"Authorization": "Bearer test-api-token"}


@pytest.mark.parametrize("operation,payload", [
    ("category-ancestors", {"category_ids": []}),
    ("infoscience-acronym", {"acronym": "ABC"}),
    ("zenodo-community", {"query": "lab"}),
    ("epfl-concepts", {"readme": "text"}),
    ("epfl-related", {"disciplines": []}),
    ("ensure-indexed", {"index": "github_users", "target": "alice"}),
])
def test_auth_every_operation(client, operation, payload):
    assert client.post(f"/v2/extractor/{operation}", json=payload).status_code == 401


@pytest.mark.parametrize("operation,payload", [
    ("category-ancestors", {"category_ids": ["x"] * 201}),
    ("category-ancestors", {"category_ids": [], "max_depth": 9}),
    ("category-ancestors", {"category_ids": [], "sql": "SELECT 1"}),
    ("infoscience-acronym", {"acronym": "ABC", "limit": 6}),
    ("zenodo-community", {"query": "x" * 513}),
    ("epfl-concepts", {"readme": "x" * 64001}),
    ("epfl-concepts", {"readme": "x", "related_top_n": 21}),
    ("epfl-related", {"disciplines": [{"category_id": "x", "text": "a" * 100001}]}),
    ("ensure-indexed", {"index": "github_users", "target": "https://elsewhere/x"}),
    ("ensure-indexed", {"index": "github_repos", "target": "owner/repo", "callable": "delete"}),
])
def test_bounds_and_closed_contract(client, operation, payload):
    response = client.post(f"/v2/extractor/{operation}", json=payload, headers=HEADERS)
    assert response.status_code == 422


def test_no_match_distinct_from_unavailable(client, monkeypatch):
    monkeypatch.setattr(lookups, "infoscience_acronym", lambda **kw: {"records": []})
    response = client.post("/v2/extractor/infoscience-acronym", json={"acronym": "ABC"}, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["data"] == {"records": []}
    assert "service_version" in response.json()
    def failed(**kw):
        raise OSError("backend detail must remain private")
    monkeypatch.setattr(lookups, "infoscience_acronym", failed)
    response = client.post("/v2/extractor/infoscience-acronym", json={"acronym": "ABC"}, headers=HEADERS)
    assert response.status_code == 503
    assert "private" not in response.text


def test_lookups_parameterized_and_ordered(tmp_path, monkeypatch):
    from open_pulse_sources.index.infoscience import paths as inf_paths
    from open_pulse_sources.index.zenodo_communities import paths as zen_paths
    path = tmp_path / "index.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute("CREATE TABLE organizations(org_uuid VARCHAR, name VARCHAR, acronym VARCHAR, parent_org_uuid VARCHAR)")
    connection.execute("INSERT INTO organizations VALUES ('12345678-1234-4234-8234-123456789012','Lab','ABC',NULL),('other','Other','ABCX',NULL)")
    connection.execute("CREATE TABLE communities(community_id VARCHAR,source_slug VARCHAR,parent_org VARCHAR,title VARCHAR,description VARCHAR,url VARCHAR)")
    connection.execute("INSERT INTO communities VALUES ('1','lab',NULL,'Longest title','x','u'),('2','other',NULL,'Lab','x','v')")
    connection.close()
    monkeypatch.setattr(inf_paths, "duckdb_path", lambda: path)
    monkeypatch.setattr(zen_paths, "duckdb_path", lambda: path)
    hits = lookups.infoscience_acronym("ABC")["records"]
    assert [hit["org_uuid"] for hit in hits] == ["12345678-1234-4234-8234-123456789012"]
    assert hits[0]["url"] == "https://infoscience.epfl.ch/entities/orgunit/12345678-1234-4234-8234-123456789012"
    assert [hit["community_id"] for hit in lookups.zenodo_community("@lab")["records"]] == ["1", "2"]
    assert lookups.zenodo_community("' OR 1=1 --")["records"] == []
    assert lookups.infoscience_acronym("ABC'")["records"] == []


def test_category_chain_depth_and_cycles(tmp_path, monkeypatch):
    from open_pulse_sources.index.epfl_graph import paths
    path = tmp_path / "categories.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute("CREATE TABLE categories(category_id VARCHAR,wikidata_qid VARCHAR,parent_id VARCHAR)")
    connection.executemany("INSERT INTO categories VALUES (?,?,?)", [(str(n), f"Q{n}", str(n+1)) for n in range(12)])
    connection.close()
    monkeypatch.setattr(paths, "get_epfl_graph_paths", lambda: SimpleNamespace(duckdb_path=path))
    assert len(lookups.category_ancestors(["0"])["categories"]) == 8
    assert len(lookups.category_ancestors(["0", "0"], max_depth=2)["categories"]) == 2
    assert lookups.category_ancestors(["missing"])["categories"] == []


class Jobs:
    def __init__(self):
        self.jobs = {}
    def get(self, key):
        return self.jobs.get(key)
    def set(self, job):
        self.jobs[job.job_id] = job


@pytest.mark.parametrize("index,target", [("github_repos", "alice/repo"), ("github_users", "alice"), ("github_organizations", "lab")])
@pytest.mark.parametrize("exists,skip,embed,expected_ingest,expected_embed", [
    (True, True, True, False, False),
    (False, True, False, True, False),
    (False, True, True, True, True),
    (True, False, True, True, True),
])
def test_ensure_skip_and_embed_semantics(monkeypatch, index, target, exists, skip, embed, expected_ingest, expected_embed):
    calls = []
    store = SimpleNamespace(fetch=lambda target: {} if exists else None)
    def do_ingest(*args, **kwargs):
        calls.append("ingest")
        return {"target": target, "outcome": "ingested"}
    def do_embed(**kwargs):
        calls.append("embed")
        return {"count": 1}
    monkeypatch.setattr(ingest, "_backend", lambda index: (lambda state: (None, store, None), do_ingest, "fetch", do_embed))
    async def embed_step(**kwargs):
        return {"ok": True, "result": kwargs["embed_call"]()}
    async def noop(**kwargs):
        return {}
    monkeypatch.setattr(ingest, "run_embed_step", embed_step)
    monkeypatch.setattr(ingest, "_maybe_checkpoint", noop)
    monkeypatch.setattr(ingest, "_maybe_snapshot", noop)
    jobs = Jobs()
    jobs.set(IndexIngestJob(job_id="j", index_name=index, status=IndexIngestJobStatus.PENDING, request={}, submitted_at=datetime.now(timezone.utc)))
    payload = api.EnsureIndexedRequest(index=index, target=target, skip_existing=skip, embed=embed)
    asyncio.run(ingest.run_ensure_indexed(payload=payload, app_state=SimpleNamespace(), job_store=jobs, job_id="j"))
    assert ("ingest" in calls) == expected_ingest
    assert ("embed" in calls) == expected_embed
    assert jobs.get("j").status == IndexIngestJobStatus.COMPLETED


def test_concepts_preserve_extraction_and_enrichment(client, monkeypatch):
    from open_pulse_sources.module import epfl_graph
    monkeypatch.setattr(epfl_graph, "extract_keywords_from_text", lambda text: ["Graph", "graph", "models"])
    monkeypatch.setattr(epfl_graph, "extract_concepts_from_text", lambda text: [
        {"concept_name": "Graph theory", "concept_id": 42, "mixed_score": 0.9},
        {"concept_name": "Noise", "mixed_score": 0.1},
    ])
    monkeypatch.setattr(epfl_graph, "concept_nearest_categories", lambda *a, **kw: [{"category_id": "math", "score": 0.8, "rank": 1}])
    monkeypatch.setattr(epfl_graph, "category_chain", lambda category, **kw: [category, "science"])
    monkeypatch.setattr(epfl_graph, "category_wikipedia", lambda category, **kw: {"name": category, "wikipedia_url": "https://example.test/" + category})
    monkeypatch.setattr(epfl_graph, "category_graphsearch_url", lambda category: "https://example.test/" + category)
    monkeypatch.setattr(epfl_graph, "category_nearest_openalex_topics", lambda *a, **kw: [{"topic_id": "T1"}])
    for name in ("publications_for_topics", "people_for_topics", "units_for_topics"):
        monkeypatch.setattr(epfl_graph, name, lambda *a, **kw: [{"id": "record"}])
    response = client.post("/v2/extractor/epfl-concepts", headers=HEADERS, json={"readme": "# Graph theory", "min_score": 0.5, "enable_related_openalex": True})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["keywords"] == ["Graph", "models"]
    assert len(data["concepts"]) == 1
    assert data["concepts"][0]["concept_id"] == "42"
    assert data["disciplines"][0]["chain"][1]["depth"] == 1
    assert data["disciplines"][0]["openalex_topics"] == [{"topic_id": "T1"}]
    assert data["disciplines"][0]["publications"] == [{"id": "record"}]


def test_ensure_acceptance_is_not_completion(client, monkeypatch):
    from open_pulse_sources.service import api as indices_api
    jobs = Jobs()
    monkeypatch.setattr(indices_api, "_resolve_index_ingest_job_store", lambda request: jobs)
    async def background(**kwargs):
        pass
    monkeypatch.setattr(api, "run_ensure_indexed", background)
    response = client.post("/v2/extractor/ensure-indexed", headers=HEADERS, json={
        "index": "github_repos", "target": "owner/repo", "embed": True,
    })
    assert response.status_code == 202
    data = response.json()["data"]
    assert data["status"] == "pending"
    assert data["status_url"] == f"/v2/indices/jobs/{data['job_id']}"
    assert jobs.get(data["job_id"]).request["skip_existing"] is True


def test_unavailable_ingest_resources_mark_job_failed(monkeypatch):
    monkeypatch.setattr(ingest, "_backend", lambda index: (lambda state: None, None, "fetch", None))
    jobs = Jobs()
    jobs.set(IndexIngestJob(job_id="j", index_name="github_users", status=IndexIngestJobStatus.PENDING, request={}, submitted_at=datetime.now(timezone.utc)))
    payload = api.EnsureIndexedRequest(index="github_users", target="alice")
    asyncio.run(ingest.run_ensure_indexed(payload=payload, app_state=SimpleNamespace(), job_store=jobs, job_id="j"))
    assert jobs.get("j").status == IndexIngestJobStatus.FAILED
    assert jobs.get("j").error


def test_ensure_and_management_jobs_share_writer_lock():
    from open_pulse_sources.service.indices._writer_lock import writer_lock, serialized_writer
    events = []
    state = SimpleNamespace()
    @serialized_writer("github_users")
    async def management_job(*, app_state):
        events.append("management")
    async def exercise():
        async with writer_lock(state, "github_users"):
            task = asyncio.create_task(management_job(app_state=state))
            await asyncio.sleep(0)
            assert events == []
        await task
    asyncio.run(exercise())
    assert events == ["management"]


def test_partial_concept_failure_is_explicit(client, monkeypatch):
    from open_pulse_sources.module import epfl_graph
    def unavailable(*args, **kwargs):
        raise RuntimeError("unavailable")
    monkeypatch.setattr(epfl_graph, "extract_keywords_from_text", unavailable)
    monkeypatch.setattr(epfl_graph, "extract_concepts_from_text", lambda *a: [])
    response = client.post("/v2/extractor/epfl-concepts", headers=HEADERS, json={"readme": "text"})
    assert response.status_code == 200
    assert response.json()["data"]["warnings"]


def test_shutdown_drains_jobs_without_cancelling_writer():
    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()
        completed = []
        async def job():
            started.set()
            await release.wait()
            completed.append("persisted")
        task = asyncio.create_task(job())
        state = SimpleNamespace(_v2_job_tasks={task})
        await started.wait()
        closing = asyncio.create_task(api.close_extractor_jobs(state))
        await asyncio.sleep(0)
        assert not closing.done()
        assert not task.cancelled()
        release.set()
        await closing
        assert completed == ["persisted"]
        assert state._v2_job_tasks == set()
    asyncio.run(exercise())


def test_missing_auth_configuration_fails_closed(client, monkeypatch):
    monkeypatch.delenv("API_TOKEN")
    response = client.post("/v2/extractor/category-ancestors", json={"category_ids": []}, headers=HEADERS)
    assert response.status_code == 503


@pytest.mark.parametrize("failure", ["connection", "http", "json", "shape"])
def test_epfl_related_reports_underlying_http_failure(client, monkeypatch, failure):
    import requests
    from open_pulse_sources.module.epfl_graph import ontology
    monkeypatch.setattr(ontology, "_OPENALEX_TOPICS_CACHE", {})
    monkeypatch.setattr(ontology, "_bearer_headers", lambda info: ("https://example.test", {}))
    def get(*args, **kwargs):
        if failure == "connection":
            raise requests.ConnectionError("private upstream URL and token")
        def status():
            if failure == "http":
                raise requests.HTTPError("private upstream URL and token")
        def payload():
            if failure == "json":
                raise ValueError("private upstream body")
            return {} if failure == "shape" else []
        return SimpleNamespace(raise_for_status=status, json=payload)
    monkeypatch.setattr(ontology.requests, "get", get)
    response = client.post("/v2/extractor/epfl-related", headers=HEADERS, json={"disciplines": [{"category_id": "math"}]})
    assert response.status_code == 200
    assert response.json()["data"]["warnings"]
    assert "private" not in response.text
    assert ontology._OPENALEX_TOPICS_CACHE == {}


def test_epfl_related_legitimate_empty_is_not_failure(client, monkeypatch):
    from open_pulse_sources.module.epfl_graph import ontology
    monkeypatch.setattr(ontology, "_OPENALEX_TOPICS_CACHE", {})
    monkeypatch.setattr(ontology, "_bearer_headers", lambda info: ("https://example.test", {}))
    monkeypatch.setattr(ontology.requests, "get", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None, json=lambda: []))
    response = client.post("/v2/extractor/epfl-related", headers=HEADERS, json={"disciplines": [{"category_id": "math"}]})
    assert response.status_code == 200
    assert response.json()["data"]["warnings"] == []


def test_epfl_related_reports_pyalex_failure(client, monkeypatch):
    from open_pulse_sources.module.epfl_graph import ontology, openalex_related
    monkeypatch.setattr(ontology, "_OPENALEX_TOPICS_CACHE", {})
    monkeypatch.setattr(ontology, "_bearer_headers", lambda info: ("https://example.test", {}))
    monkeypatch.setattr(ontology.requests, "get", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None, json=lambda: [{"topic_id": "T1"}]))
    class BrokenQuery:
        def filter(self, **kw): return self
        def sort(self, **kw): return self
        def select(self, *args): return self
        def get(self, **kw): raise RuntimeError("private upstream URL")
    monkeypatch.setattr(openalex_related, "Works", BrokenQuery)
    monkeypatch.setattr(openalex_related, "Authors", BrokenQuery)
    monkeypatch.setattr(openalex_related, "Institutions", BrokenQuery)
    response = client.post("/v2/extractor/epfl-related", headers=HEADERS, json={"disciplines": [{"category_id": "math"}]})
    assert response.status_code == 200
    assert response.json()["data"]["warnings"]
    assert "private" not in response.text
    assert openalex_related.publications_for_topics(["T1"]) == []


@pytest.mark.parametrize("name,args,empty", [
    ("concept_nearest_categories", ("42",), []),
    ("ontology_tree", (), {}),
    ("category_info", ("math",), {}),
    ("category_nearest_openalex_topics", ("math",), []),
])
def test_ontology_strict_mode_preserves_legacy_empty_fallback(monkeypatch, name, args, empty):
    import requests
    from open_pulse_sources.module.epfl_graph import ontology
    monkeypatch.setattr(ontology, "_TREE_CACHE", None)
    monkeypatch.setattr(ontology, "_CATEGORY_INFO_CACHE", {})
    monkeypatch.setattr(ontology, "_OPENALEX_TOPICS_CACHE", {})
    monkeypatch.setattr(ontology, "_bearer_headers", lambda info: ("https://example.test", {}))
    def unavailable(*a, **kw):
        raise requests.ConnectionError("private URL")
    monkeypatch.setattr(ontology.requests, "get", unavailable)
    monkeypatch.setattr(ontology.requests, "post", unavailable)
    function = getattr(ontology, name)
    assert function(*args) == empty
    # A legacy failed lookup must not cache its empty fallback and hide a
    # later strict caller's failure.
    with pytest.raises(RuntimeError, match="unavailable") as error:
        function(*args, strict=True)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("entity,name", [
    ("Works", "publications_for_topics"),
    ("Authors", "people_for_topics"),
    ("Institutions", "units_for_topics"),
])
def test_openalex_related_strict_failure_and_empty_results(monkeypatch, entity, name):
    from open_pulse_sources.module.epfl_graph import openalex_related
    failing = True
    class Query:
        def filter(self, **kw): return self
        def sort(self, **kw): return self
        def select(self, *args): return self
        def get(self, **kw):
            if failing:
                raise RuntimeError("private URL")
            return []
    monkeypatch.setattr(openalex_related, entity, Query)
    function = getattr(openalex_related, name)
    assert function(["T1"]) == []
    with pytest.raises(RuntimeError, match="unavailable") as error:
        function(["T1"], strict=True)
    assert "private" not in str(error.value)
    failing = False
    assert function(["T1"], strict=True) == []
