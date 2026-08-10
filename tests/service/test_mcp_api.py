"""The MCP counterpart of /v2 — route coverage, shaping, and guard rails.

These run against the real FastAPI app in-process (that is how the tools work),
so they exercise auth and validation too. Nothing here reaches the network:
every route either reads a local store or fails closed, and the assertions are
about the MCP layer's own behaviour.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

pytest.importorskip("fastmcp", reason="fastmcp is an optional dependency")

from fastmcp import Client

from open_pulse_sources.service.mcp_api import (
    _build_registry,
    build_server,
)

TEST_API_TOKEN = "test-api-token"  # noqa: S105 — test fixture


def _call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        async with Client(build_server()) as client:
            result = await client.call_tool(tool, args)
            return json.loads(result.content[0].text)

    return asyncio.run(_run())


def _tool_names() -> set[str]:
    async def _run() -> set[str]:
        async with Client(build_server()) as client:
            return {t.name for t in await client.list_tools()}

    return asyncio.run(_run())


# --- the route registry is derived, not hardcoded --------------------------

def test_registry_is_derived_from_the_live_router() -> None:
    """Add an index to the API and it must appear here with no edit."""
    registry = _build_registry()
    # Every index with a /search route is offered for search.
    assert {"openalex", "orcid", "zenodo_records", "ror"} <= set(registry.searchable)
    assert len(registry.searchable) > 25
    assert len(registry.ingestable) > 20


def test_registry_learns_each_index_wire_field() -> None:
    """The ingest bodies disagree on what to call their identifier list."""
    registry = _build_registry()
    assert registry.ingestable["zenodo_records"].id_field == "ids"
    assert registry.ingestable["github_repos"].id_field == "repos"
    assert registry.ingestable["orcid"].id_field == "orcid_ids"
    assert registry.ingestable["huggingface_models"].id_field == "repo_ids"


def test_gitlab_is_crawl_style_not_identifier_style() -> None:
    """GitLab ingests take `limit`, not identifiers — the one exception."""
    registry = _build_registry()
    spec = registry.ingestable["gitlab_epfl_projects"]
    assert spec.id_field is None
    assert "limit" in spec.extra_fields
    assert "crawl-style" in registry.ingest_hint("gitlab_epfl_projects")


def test_feedback_tools_are_exposed() -> None:
    """The report-a-problem loop is part of the surface, not a side channel."""
    assert {"submit_feedback", "list_feedback", "get_feedback"} <= _tool_names()


def test_every_distinct_route_operation_has_a_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 1:1 property, asserted against the live route table.

    Collapses the per-index search/ingest routes to one operation each, then
    checks the tool count covers every remaining operation. Catches a route
    added to the API without an MCP counterpart.
    """
    import re  # noqa: PLC0415

    from open_pulse_sources.service.api import router  # noqa: PLC0415

    monkeypatch.setenv("OPS_MCP_ALLOW_DESTRUCTIVE", "1")
    operations = {
        (method, re.sub(r"/v2/indices/[^/{]+/", "/v2/indices/<name>/", route.path))
        for route in router.routes
        for method in (getattr(route, "methods", None) or ())
        if method not in ("HEAD", "OPTIONS")
    }
    assert len(_tool_names()) >= len(operations)


def test_submit_feedback_refuses_a_report_nobody_can_act_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    monkeypatch.setenv("FEEDBACK_DIR", str(tmp_path / "fb"))
    payload = _call("submit_feedback",
                    {"kind": "definition", "summary": "confusing"})
    assert payload["error"] == "not_actionable"
    assert "reproducible" in payload["detail"]


def test_submit_feedback_stores_and_reads_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    monkeypatch.setenv("FEEDBACK_DIR", str(tmp_path / "fb"))
    submitted = _call("submit_feedback", {
        "kind": "definition",
        "summary": "search_index top_k cap undocumented",
        "detail": "The description should name the 200 cap.",
        "subject": "search_index",
        "observed": "top_k=500 returned 200",
        "expected": "500, or an error naming the cap",
        "tool": "search_index",
        "reporter": "test-agent",
    })
    assert submitted["id"]
    assert submitted["recorded"]["source"] == "mcp"

    listed = _call("list_feedback", {})
    assert [i["id"] for i in listed["items"]] == [submitted["id"]]

    assert _call("list_feedback", {"kind": "bug"})["count"] == 0


def test_every_v2_operation_has_a_tool() -> None:
    """Coverage check: the 73 routes collapse to these operations."""
    names = _tool_names()
    assert {
        "list_indices",          # GET /v2/manifest
        "search_index",          # POST /v2/indices/<31 names>/search
        "ingest_index",          # POST /v2/indices/<26 names>/ingest
        "get_ingest_job",        # GET  /v2/indices/jobs/{job_id}
        "index_stats",           # GET  /v2/indices/{provider}/stats
        "indices_freshness",     # GET  /v2/indices/freshness
        "snsf_grants",           # GET  /v2/indices/snsf/grants
        "snsf_grant_facets",     # GET  /v2/indices/snsf/grants/facets
        "compact_index",         # POST /v2/indices/{provider}/compact
        "submit_feedback",       # POST /v2/feedback
        "list_feedback",         # GET  /v2/feedback
        "get_feedback",          # GET  /v2/feedback/{id}
        "clear_rete_cache",      # DELETE /v2/rete/cache
    } <= names


def test_rete_tools_are_mounted_with_their_own_descriptions() -> None:
    """The rete tools carry a hand-written cost model — mounting must keep it."""
    async def _run() -> str:
        async with Client(build_server()) as client:
            tools = {t.name: t for t in await client.list_tools()}
            assert {"list_rete_datasets", "query_rete"} <= set(tools)
            return tools["query_rete"].description or ""

    description = asyncio.run(_run()).lower()
    assert "selective" in description
    assert "limit" in description


# --- destructive tools are withheld by default -----------------------------

def test_destructive_tools_are_absent_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent holding 'wipe every index' is a hazard a description can't fix."""
    monkeypatch.delenv("OPS_MCP_ALLOW_DESTRUCTIVE", raising=False)
    names = _tool_names()
    assert "reset_index" not in names
    assert "reset_all_indices" not in names


@pytest.mark.parametrize("value", ["false", "0", "no", "off", ""])
def test_falsey_values_keep_destructive_tools_off(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv("OPS_MCP_ALLOW_DESTRUCTIVE", value)
    assert "reset_all_indices" not in _tool_names()


def test_destructive_tools_appear_when_enabled_and_are_flagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPS_MCP_ALLOW_DESTRUCTIVE", "1")

    async def _run() -> dict[str, Any]:
        async with Client(build_server()) as client:
            return {t.name: t.annotations for t in await client.list_tools()}

    annotations = asyncio.run(_run())
    assert {"reset_index", "reset_all_indices"} <= set(annotations)
    for name in ("reset_index", "reset_all_indices"):
        assert annotations[name] is not None, name
        assert annotations[name].destructiveHint is True, name


def test_read_only_tools_are_marked_read_only() -> None:
    async def _run() -> dict[str, Any]:
        async with Client(build_server()) as client:
            return {t.name: t.annotations for t in await client.list_tools()}

    annotations = asyncio.run(_run())
    for name in ("list_indices", "search_index", "index_stats", "indices_freshness"):
        assert annotations[name].readOnlyHint is True, name


# --- request shaping --------------------------------------------------------

@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setenv("API_TOKEN", TEST_API_TOKEN)
    # Point the store root at a per-test directory. `index_stats` and
    # `indices_freshness` open real DuckDB files, and under `pytest -n auto`
    # two workers touching the repo's `data/index/` fight over the same file
    # lock — which surfaces as an unrelated test getting the wrong 503 body.
    # Resolved per call (`paths._resolve_index_data_dir`), so this takes effect.
    monkeypatch.setenv("INDEX_DATA_DIR", str(tmp_path / "index"))


def test_unknown_search_index_is_refused_with_the_roster() -> None:
    payload = _call("search_index", {"index": "not-an-index", "query": "x"})
    assert payload["error"] == "unknown_index"
    assert "openalex" in payload["searchable"]


def test_unknown_ingest_index_is_refused_with_the_roster() -> None:
    payload = _call("ingest_index", {"index": "not-an-index", "items": ["x"]})
    assert payload["error"] == "unknown_index"
    assert "zenodo_records" in payload["ingestable"]


def test_identifier_ingest_requires_items() -> None:
    payload = _call("ingest_index", {"index": "zenodo_records"})
    assert payload["error"] == "items_required"
    # Name the wire field so the caller can fix it without reading the source.
    assert "ids" in payload["detail"]


def test_missing_api_token_is_reported_not_silently_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every /v2 route fails closed without API_TOKEN — say so plainly."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    payload = _call("index_stats", {"index": "ror"})
    assert payload["error"] == "auth_not_configured"
    assert "API_TOKEN" in payload["detail"]


# --- live in-process calls through the real app ----------------------------

def test_list_indices_merges_manifest_with_route_capabilities() -> None:
    payload = _call("list_indices", {})
    assert payload["count"] > 0
    by_name = {e["name"]: e for e in payload["indices"]}
    assert by_name["openalex"]["searchable"] is True
    assert by_name["openalex"]["ingestable"] is True
    # epfl_graph is dump-driven: searchable but no ingest route.
    assert by_name["epfl_graph"]["ingestable"] is False
    assert "not ingestable" in by_name["epfl_graph"]["ingest_expects"]


def test_index_stats_reaches_the_real_route() -> None:
    payload = _call("index_stats", {"index": "ror"})
    assert payload.get("provider") == "ror"


def test_indices_freshness_reaches_the_real_route() -> None:
    payload = _call("indices_freshness", {})
    assert "catalogs" in payload


def test_snsf_grants_returns_the_envelope() -> None:
    payload = _call("snsf_grants", {"q": "quantum", "limit": 2})
    assert "total" in payload
    assert "results" in payload
