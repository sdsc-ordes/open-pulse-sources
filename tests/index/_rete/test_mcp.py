"""MCP server over the rete surface, driven by a real in-process MCP client."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

pytest.importorskip("fastmcp", reason="fastmcp is an optional dependency")

from fastmcp import Client  # noqa: E402

from open_pulse_sources.index._rete.mcp import build_server  # noqa: E402

EXPECTED_TOOLS = {
    "list_rete_datasets",
    "describe_rete_dataset",
    "rete_starter_queries",
    "query_rete",
}


def _call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        async with Client(build_server()) as client:
            result = await client.call_tool(tool, args)
            return json.loads(result.content[0].text)

    return asyncio.run(_run())


def test_expected_tools_are_registered() -> None:
    async def _run() -> set[str]:
        async with Client(build_server()) as client:
            return {t.name for t in await client.list_tools()}

    assert asyncio.run(_run()) == EXPECTED_TOOLS


def test_every_tool_documents_itself() -> None:
    """Descriptions are the agent's only instructions — they must exist."""
    async def _run() -> list[tuple[str, str | None]]:
        async with Client(build_server()) as client:
            return [(t.name, t.description) for t in await client.list_tools()]

    for name, description in asyncio.run(_run()):
        assert description, f"{name} has no description"
        assert len(description) > 100, f"{name} description is too thin to guide an agent"


def test_query_tool_warns_about_scan_cost() -> None:
    """An agent that doesn't learn the cost model will scan a 60 GB file."""
    async def _run() -> str:
        async with Client(build_server()) as client:
            tools = {t.name: t for t in await client.list_tools()}
            return tools["query_rete"].description or ""

    description = asyncio.run(_run()).lower()
    assert "limit" in description
    assert "selective" in description


def test_catalog_resource_is_exposed() -> None:
    async def _run() -> dict[str, Any]:
        async with Client(build_server()) as client:
            resources = await client.list_resources()
            assert [str(r.uri) for r in resources] == ["rete://catalog"]
            content = await client.read_resource("rete://catalog")
            return json.loads(content[0].text)

    payload = asyncio.run(_run())
    assert payload["count"] > 0
    assert payload["catalog_path"].endswith("catalog.json")


def test_list_datasets_reports_the_catalog() -> None:
    payload = _call("list_rete_datasets", {})
    assert payload["count"] == len(payload["datasets"]) > 0
    keys = {d["key"] for d in payload["datasets"]}
    assert {"ror", "orcid", "crossref"} <= keys
    assert "open-pulse" not in keys


def test_list_datasets_group_filter() -> None:
    payload = _call("list_rete_datasets", {"group": "citations"})
    assert {d["key"] for d in payload["datasets"]} == {
        "crossref", "crossref-citations", "datacite", "opencitations"}


def test_list_datasets_cost_filter_excludes_the_giants() -> None:
    payload = _call("list_rete_datasets", {"max_query_cost": "low"})
    keys = {d["key"] for d in payload["datasets"]}
    assert "ror" in keys
    assert "orcid" not in keys


def test_bad_filter_returns_an_actionable_error() -> None:
    payload = _call("list_rete_datasets", {"max_query_cost": "cheapish"})
    assert payload["error"] == "invalid_filter"
    # Tell the agent what it may pass instead of just refusing.
    assert "low" in payload["valid_query_costs"]


def test_unknown_dataset_lists_alternatives() -> None:
    payload = _call("query_rete", {"dataset": "nope", "sparql": "ASK { ?s ?p ?o }"})
    assert payload["error"] == "unknown_dataset"
    assert "ror" in payload["available"]


def test_write_form_is_refused() -> None:
    payload = _call("query_rete", {
        "dataset": "ror", "sparql": "INSERT DATA { <http://a> <http://b> <http://c> }",
    })
    assert payload["error"] == "unsupported_query_form"


def test_costly_query_is_refused_with_a_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = _call("query_rete", {
        "dataset": "orcid", "sparql": "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }",
    })
    assert payload["error"] == "query_too_costly"
    assert "allow_full_scan" in payload["hint"]
    # The hint must steer toward selectivity, not toward the override.
    assert "LIMIT" in payload["hint"]


def test_describe_unknown_dataset_is_handled() -> None:
    payload = _call("describe_rete_dataset", {"dataset": "nope"})
    assert payload["error"] == "unknown_dataset"


def test_starter_queries_unknown_dataset_is_handled() -> None:
    payload = _call("rete_starter_queries", {"dataset": "nope"})
    assert payload["error"] == "unknown_dataset"


def test_query_errors_are_returned_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """An MCP tool must hand the agent a readable error, never blow up."""
    from open_pulse_sources.index._rete import mcp as rete_mcp  # noqa: PLC0415

    def _boom(*_a: Any, **_k: Any) -> Any:
        message = "range fetch failed: 503"
        raise RuntimeError(message)

    monkeypatch.setattr(rete_mcp, "run_sparql", _boom)
    payload = _call("query_rete", {
        "dataset": "ror", "sparql": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1",
    })
    assert payload["error"] == "upstream_error"
    assert "503" in payload["detail"]
