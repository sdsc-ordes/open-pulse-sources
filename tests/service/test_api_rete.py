"""/v2/rete/* — dataset listing, live describe and guarded SPARQL over HTTP.

No network: the client layer is stubbed so these run in the default
(non-live) suite. Live reads are covered by
``tests/index/_rete/test_live_remote.py`` under the ``live_provider`` marker.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from open_pulse_sources.service.api import router as v2_router

TEST_API_TOKEN = "test-api-token"  # noqa: S105 — test fixture
_AUTH = {"Authorization": f"Bearer {TEST_API_TOKEN}"}

HTTP_OK = 200
HTTP_BAD_REQUEST = 400
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_UNPROCESSABLE = 422
HTTP_GATEWAY_TIMEOUT = 504


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(v2_router)
    return app


def _call(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    auth: bool = True,
) -> tuple[int, Any]:
    async def _run() -> tuple[int, Any]:
        transport = ASGITransport(app=_app())
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers=_AUTH if auth else {},
        ) as client:
            response = await client.request(method, path, json=json_body)
        body = None
        if response.headers.get("content-type", "").startswith("application/json"):
            body = response.json()
        return response.status_code, body

    return asyncio.run(_run())


def _get(path: str, *, auth: bool = True) -> tuple[int, Any]:
    return _call("GET", path, auth=auth)


def _post(path: str, body: dict[str, Any], *, auth: bool = True) -> tuple[int, Any]:
    return _call("POST", path, json_body=body, auth=auth)


# --- GET /v2/rete/datasets -------------------------------------------------

def test_lists_the_shipped_catalog() -> None:
    status, body = _get("/v2/rete/datasets")
    assert status == HTTP_OK
    assert body["count"] == len(body["datasets"]) > 0
    assert body["catalog_path"].endswith("catalog.json")
    assert body["warnings"] == []
    keys = {d["key"] for d in body["datasets"]}
    assert {"ror", "orcid", "zenodo-records", "crossref"} <= keys
    assert "open-pulse" not in keys


def test_every_entry_carries_the_fields_a_client_needs() -> None:
    _, body = _get("/v2/rete/datasets")
    for dataset in body["datasets"]:
        assert {"key", "title", "url", "group", "query_cost", "has_card"} <= dataset.keys()


def test_group_filter() -> None:
    _, body = _get("/v2/rete/datasets?group=core")
    assert body["count"] > 0
    for dataset in body["datasets"]:
        assert dataset["group"] == "core"
        assert dataset["mirrors_index"]


def test_mirrors_index_filter() -> None:
    _, body = _get("/v2/rete/datasets?mirrors_index=zenodo_records")
    keys = {d["key"] for d in body["datasets"]}
    assert "zenodo-records" in keys
    assert "ror" not in keys


def test_max_query_cost_filter_excludes_the_giants() -> None:
    _, body = _get("/v2/rete/datasets?max_query_cost=low")
    keys = {d["key"] for d in body["datasets"]}
    assert "ror" in keys
    assert "orcid" not in keys
    for dataset in body["datasets"]:
        assert dataset["query_cost"] == "low"


def test_bogus_filter_is_rejected() -> None:
    status, body = _get("/v2/rete/datasets?max_query_cost=nonsense")
    assert status == HTTP_BAD_REQUEST
    assert body["code"] == "invalid_filter"


def test_listing_requires_auth() -> None:
    status, _ = _get("/v2/rete/datasets", auth=False)
    assert status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN)


# --- POST /v2/rete/query ---------------------------------------------------

class _FakeResult:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def to_dict(self) -> dict[str, Any]:
        return self._payload


@pytest.fixture
def stub_query(monkeypatch: pytest.MonkeyPatch):
    """Replace run_sparql so route behaviour is tested without the network."""
    calls: list[dict[str, Any]] = []

    def _install(result: Any = None, raises: Exception | None = None) -> list[dict]:
        from open_pulse_sources.index._rete import (
            client as rete_client,
        )

        def _fake(dataset, sparql, **kwargs):
            calls.append({"dataset": dataset.key, "sparql": sparql, **kwargs})
            if raises is not None:
                raise raises
            return result

        monkeypatch.setattr(rete_client, "run_sparql", _fake)
        # api.py imports run_sparql from the package, so patch there too.
        import open_pulse_sources.index._rete as rete_pkg  # noqa: PLC0415

        monkeypatch.setattr(rete_pkg, "run_sparql", _fake)
        return calls

    return _install


_OK_PAYLOAD = {
    "dataset": "ror",
    "form": "SELECT",
    "row_count": 1,
    "truncated": False,
    "elapsed_seconds": 0.12,
    "rows": [{"s": {"kind": "iri", "value": "https://ror.org/02s376052"}}],
    "bytes_fetched": 812_345,
    "range_requests": 3,
}


def test_query_returns_rows_and_byte_cost(stub_query) -> None:
    stub_query(result=_FakeResult(_OK_PAYLOAD))
    status, body = _post(
        "/v2/rete/query",
        {"dataset": "ror", "sparql": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"},
    )
    assert status == HTTP_OK
    assert body["form"] == "SELECT"
    assert body["rows"][0]["s"]["value"].endswith("02s376052")
    # Byte cost is echoed so callers can see what a pattern actually cost.
    assert body["bytes_fetched"] == 812_345
    assert body["range_requests"] == 3


def test_query_forwards_options_to_the_client(stub_query) -> None:
    calls = stub_query(result=_FakeResult(_OK_PAYLOAD))
    _post(
        "/v2/rete/query",
        {
            "dataset": "ror",
            "sparql": "SELECT ?s WHERE { ?s ?p ?o }",
            "max_rows": 25,
            "allow_full_scan": True,
            "reason": True,
        },
    )
    assert calls[0]["max_rows"] == 25
    assert calls[0]["allow_full_scan"] is True
    assert calls[0]["reason"] is True


def test_query_defaults_are_conservative(stub_query) -> None:
    calls = stub_query(result=_FakeResult(_OK_PAYLOAD))
    _post("/v2/rete/query", {"dataset": "ror", "sparql": "SELECT ?s WHERE { ?s ?p ?o }"})
    assert calls[0]["allow_full_scan"] is False
    assert calls[0]["reason"] is False
    assert calls[0]["max_rows"] == 1000


def test_unknown_dataset_is_404_with_the_available_list() -> None:
    status, body = _post(
        "/v2/rete/query",
        {"dataset": "not-a-dataset", "sparql": "SELECT ?s WHERE { ?s ?p ?o }"},
    )
    assert status == HTTP_NOT_FOUND
    assert body["code"] == "unknown_dataset"
    assert "ror" in body["available"]


def test_write_form_is_rejected(stub_query) -> None:
    from open_pulse_sources.index._rete import (
        UnsupportedQueryFormError,
    )

    stub_query(raises=UnsupportedQueryFormError("unsupported query form 'INSERT'"))
    status, body = _post(
        "/v2/rete/query",
        {"dataset": "ror", "sparql": "INSERT DATA { <a> <b> <c> }"},
    )
    assert status == HTTP_BAD_REQUEST
    assert body["code"] == "unsupported_query_form"


def test_costly_query_is_refused_with_a_usable_hint(stub_query) -> None:
    from open_pulse_sources.index._rete import (  # noqa: PLC0415
        QueryTooCostlyError,
        load_catalog,
    )

    orcid = load_catalog().get("orcid")
    stub_query(raises=QueryTooCostlyError(orcid))
    status, body = _post(
        "/v2/rete/query",
        {"dataset": "orcid", "sparql": "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"},
    )
    assert status == HTTP_BAD_REQUEST
    assert body["code"] == "query_too_costly"
    assert body["query_cost"] == "high"
    assert "allow_full_scan" in body["hint"]


def test_malformed_sparql_is_400(stub_query) -> None:
    stub_query(raises=ValueError("parse error: error at 1:8"))
    status, body = _post(
        "/v2/rete/query", {"dataset": "ror", "sparql": "SELECT ?s WHERE {"},
    )
    assert status == HTTP_BAD_REQUEST
    assert body["code"] == "invalid_query"


def test_upstream_failure_is_502(stub_query) -> None:
    stub_query(raises=RuntimeError("range fetch failed: 503"))
    status, body = _post(
        "/v2/rete/query", {"dataset": "ror", "sparql": "SELECT ?s WHERE { ?s ?p ?o }"},
    )
    assert status == 502
    assert body["code"] == "upstream_error"


def test_timeout_is_504(monkeypatch: pytest.MonkeyPatch) -> None:
    import open_pulse_sources.index._rete as rete_pkg  # noqa: PLC0415
    from open_pulse_sources.index._rete import client as rete_client  # noqa: PLC0415

    def _slow(dataset, sparql, **kwargs):  # noqa: ARG001
        import time  # noqa: PLC0415

        time.sleep(2)

    monkeypatch.setattr(rete_client, "run_sparql", _slow)
    monkeypatch.setattr(rete_pkg, "run_sparql", _slow)
    status, body = _post(
        "/v2/rete/query",
        {
            "dataset": "ror",
            "sparql": "SELECT ?s WHERE { ?s ?p ?o }",
            "timeout_seconds": 0.05,
        },
    )
    assert status == HTTP_GATEWAY_TIMEOUT
    assert body["code"] == "timeout"


def test_query_requires_auth() -> None:
    status, _ = _post(
        "/v2/rete/query",
        {"dataset": "ror", "sparql": "SELECT ?s WHERE { ?s ?p ?o }"},
        auth=False,
    )
    assert status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN)


@pytest.mark.parametrize("body", [
    {"sparql": "SELECT ?s WHERE { ?s ?p ?o }"},          # no dataset
    {"dataset": "ror"},                                   # no sparql
    {"dataset": "ror", "sparql": ""},                     # empty sparql
    {"dataset": "", "sparql": "SELECT ?s WHERE {}"},      # empty dataset
    {"dataset": "ror", "sparql": "SELECT 1", "max_rows": 0},
    {"dataset": "ror", "sparql": "SELECT 1", "max_rows": 10_001},
    {"dataset": "ror", "sparql": "SELECT 1", "timeout_seconds": 0},
    {"dataset": "ror", "sparql": "SELECT 1", "timeout_seconds": 601},
    {"dataset": "ror", "sparql": "SELECT 1", "unexpected": True},
])
def test_request_validation(body: dict[str, Any]) -> None:
    status, _ = _post("/v2/rete/query", body)
    assert status == HTTP_UNPROCESSABLE


def test_oversized_sparql_is_rejected() -> None:
    status, _ = _post(
        "/v2/rete/query",
        {"dataset": "ror", "sparql": "SELECT ?s WHERE { ?s ?p ?o } #" + "x" * 20_000},
    )
    assert status == HTTP_UNPROCESSABLE


# --- GET /v2/rete/datasets/{key} + DELETE /v2/rete/cache ------------------

def test_describe_unknown_dataset_is_404() -> None:
    status, body = _get("/v2/rete/datasets/nope")
    assert status == HTTP_NOT_FOUND
    assert body["code"] == "unknown_dataset"


def test_describe_returns_card(monkeypatch: pytest.MonkeyPatch) -> None:
    import open_pulse_sources.index._rete as rete_pkg  # noqa: PLC0415
    from open_pulse_sources.index._rete import client as rete_client  # noqa: PLC0415

    payload = {
        "key": "ror",
        "url": "https://data.graphplaza.com/ror/ror.rete",
        "info": {"quads": 1_875_022},
        "card": {"title": "ROR", "predicates": [["<http://x>", 5]]},
        "examples": [{"title": "t", "question": "q", "sparql": "ASK {}"}],
    }
    monkeypatch.setattr(rete_client, "describe_dataset", lambda *a, **k: payload)
    monkeypatch.setattr(rete_pkg, "describe_dataset", lambda *a, **k: payload)

    status, body = _get("/v2/rete/datasets/ror")
    assert status == HTTP_OK
    assert body["card"]["title"] == "ROR"
    assert body["info"]["quads"] == 1_875_022


def test_cache_clear_reports_a_count() -> None:
    status, body = _call("DELETE", "/v2/rete/cache")
    assert status == HTTP_OK
    assert isinstance(body["cleared"], int)


def test_cache_clear_requires_auth() -> None:
    status, _ = _call("DELETE", "/v2/rete/cache", auth=False)
    assert status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN)
