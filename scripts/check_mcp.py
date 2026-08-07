#!/usr/bin/env python
"""End-to-end check of the MCP endpoint, driven by pydantic-ai.

Runs in two layers, because they fail for different reasons and you want to
know which one broke:

**protocol** (default) — connects as a real MCP client, lists the tools and
resources, calls each one, and asserts the guards behave. No LLM, no model
credentials, no tokens burned. This is the layer that tells you whether the
server itself is healthy.

**agent** (``--agent``) — puts a real model in front of the same MCP server via
pydantic-ai and asks it a question, then reports which tools it actually
called. This is the layer that tells you whether the tool *descriptions* are
good enough for a model to pick the right tool unaided — something the
protocol layer cannot check.

The model runs on EPFL's RCP gateway (OpenAI-compatible), the same endpoint the
index pipelines already use for embeddings and reranking, authenticated with
``RCP_TOKEN``. No third-party model provider is involved.

Usage (from the repo root, inside the devcontainer or on the host)::

    python scripts/check_mcp.py                    # protocol checks, stdio
    python scripts/check_mcp.py --agent            # + a real model run
    python scripts/check_mcp.py --http http://localhost:8080/mcp/ \\
        --token "$API_TOKEN"                            # against a running service

Exit code is non-zero if any check fails, so it works as a smoke test in CI.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

# EPFL RCP inference gateway — OpenAI-compatible, same base_url the per-index
# configs use for embeddings/rerank (config/index/*.yaml).
RCP_BASE_URL = os.getenv("RCP_BASE_URL", "https://inference-rcp.epfl.ch/v1")
# Overridable because RCP's roster changes; `--model` wins over the env var.
DEFAULT_MODEL = os.getenv("RETE_MCP_CHECK_MODEL", "Qwen/Qwen3-235B-A22B-Instruct-2507")

RETE_TOOLS = {
    "list_rete_datasets",
    "describe_rete_dataset",
    "rete_starter_queries",
    "query_rete",
}

# The /v2 API's 76 routes collapse to these operations; `search` and `ingest`
# take the index as a parameter rather than being 57 near-identical tools.
API_TOOLS = {
    "list_indices",
    "search_index",
    "ingest_index",
    "get_ingest_job",
    "index_stats",
    "indices_freshness",
    "snsf_grants",
    "snsf_grant_facets",
    "compact_index",
    "submit_feedback",
    "list_feedback",
}

EXPECTED_TOOLS = RETE_TOOLS | API_TOOLS

# The service ships ~30 indices; a roster far below this means the manifest
# or the route table came back wrong, not merely that stores are empty.
MIN_SEARCHABLE = 25

EPFL_ROR = "https://ror.org/02s376052"


class Checks:
    """Tiny pass/fail recorder — keeps the output readable without pytest."""

    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def check(self, label: str, ok: bool, detail: str = "") -> bool:  # noqa: FBT001
        if ok:
            self.passed += 1
            print(f"  PASS  {label}" + (f"  ({detail})" if detail else ""))
        else:
            self.failed.append(label)
            print(f"  FAIL  {label}" + (f"  ({detail})" if detail else ""))
        return ok

    def summary(self) -> int:
        total = self.passed + len(self.failed)
        print(f"\n{self.passed}/{total} checks passed")
        for label in self.failed:
            print(f"  failed: {label}")
        return 1 if self.failed else 0


def _server_python(override: str | None = None) -> str:
    """Interpreter used to spawn the stdio MCP server.

    Defaults to the one running this script: anything that can import
    pydantic-ai to get here can also import the server. That sidesteps guessing
    between `.venv/bin/python` and `.venv/Scripts/python.exe` — a guess that
    goes wrong in the devcontainer, where the repo is bind-mounted and a
    host-built `.venv` may be for a different platform entirely.
    """
    return override or sys.executable


def _server_env() -> dict[str, str]:
    env = dict(os.environ)
    # The server resolves the catalog relative to CWD; make that explicit so the
    # check behaves the same from any directory.
    env.setdefault("RETE_CATALOG_PATH", str(REPO_ROOT / "config" / "rete" / "catalog.json"))
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def build_server(args: argparse.Namespace) -> Any:
    """An MCP client for the stdio server or the service's mounted HTTP endpoint.

    Handles both pydantic-ai generations. v1 exposes `MCPServerStdio` /
    `MCPServerStreamableHTTP`; v2 replaced them with a single `MCPToolset` over
    a FastMCP transport. Both are reachable from this repo — `uv.lock` pins v1,
    while the devcontainer's `uv pip install -e .[dev]` resolves v2 against the
    `pydantic-ai>=1.0.15` floor in pyproject. The method surface used below
    (`list_tools`, `direct_call_tool`, `list_resources`) is identical on both,
    so only construction differs.
    """
    token = args.token or os.getenv("API_TOKEN")
    if args.http and not token:
        message = "--http needs --token or API_TOKEN (the /mcp mount is token-gated)"
        raise SystemExit(message)

    try:  # pydantic-ai v1
        from pydantic_ai.mcp import (  # noqa: PLC0415
            MCPServerStdio,
            MCPServerStreamableHTTP,
        )
    except ImportError:  # pydantic-ai v2
        from fastmcp.client.transports import (  # noqa: PLC0415
            StdioTransport,
            StreamableHttpTransport,
        )
        from pydantic_ai.mcp import MCPToolset  # noqa: PLC0415

        transport = (
            StreamableHttpTransport(
                url=args.http, headers={"Authorization": f"Bearer {token}"},
            )
            if args.http
            else StdioTransport(
                command=_server_python(args.server_python),
                args=["-m", "open_pulse_sources.service.mcp_api"],
                env=_server_env(),
                cwd=str(REPO_ROOT),
            )
        )
        return MCPToolset(transport)

    if args.http:
        return MCPServerStreamableHTTP(
            url=args.http,
            headers={"Authorization": f"Bearer {token}"},
            timeout=args.timeout,
        )
    return MCPServerStdio(
        command=_server_python(args.server_python),
        args=["-m", "open_pulse_sources.service.mcp_api"],
        env=_server_env(),
        cwd=str(REPO_ROOT),
        timeout=args.timeout,
    )


def _payload(result: Any) -> dict[str, Any]:
    """MCP tool results arrive as text blocks holding JSON — unwrap to a dict."""
    if isinstance(result, dict):
        return result
    if isinstance(result, list) and result:
        first = result[0]
        text = getattr(first, "text", first)
        if isinstance(text, (dict, list)):
            return text if isinstance(text, dict) else {"items": text}
        return json.loads(text)
    if isinstance(result, str):
        return json.loads(result)
    text = getattr(result, "text", None)
    if text is not None:
        return json.loads(text)
    message = f"unexpected MCP result shape: {type(result).__name__}"
    raise TypeError(message)


async def run_protocol_checks(server: Any, checks: Checks) -> None:  # noqa: PLR0915
    """Exercise the MCP surface directly — no model in the loop."""
    print("\n=== protocol layer (no LLM) ===")

    tools = await server.list_tools()
    names = {t.name for t in tools}
    checks.check("the /v2 API operations are all advertised", names >= API_TOOLS,
                 f"{len(names)} tools")
    checks.check("the rete graph tools are advertised", names >= RETE_TOOLS)
    checks.check(
        "every tool carries a description",
        all((t.description or "").strip() for t in tools),
    )
    # Destructive maintenance must stay off unless explicitly enabled.
    checks.check(
        "destructive tools are withheld by default",
        "reset_all_indices" not in names or bool(os.getenv("OPS_MCP_ALLOW_DESTRUCTIVE")),
        detail="OPS_MCP_ALLOW_DESTRUCTIVE is set" if os.getenv(
            "OPS_MCP_ALLOW_DESTRUCTIVE") else "",
    )

    # --- the index surface --------------------------------------------------
    payload = _payload(await server.direct_call_tool("list_indices", {}))
    indices = payload.get("indices") or []
    checks.check("list_indices reports the store manifest", len(indices) > 0,
                 f"{len(indices)} indices")
    checks.check(
        "each index declares which operations it supports",
        all("searchable" in e and "ingestable" in e for e in indices),
    )

    payload = _payload(
        await server.direct_call_tool("search_index", {"index": "nope", "query": "x"}))
    checks.check("unknown index is refused with the roster",
                 payload.get("error") == "unknown_index"
                 and len(payload.get("searchable", [])) > MIN_SEARCHABLE)

    payload = _payload(
        await server.direct_call_tool("ingest_index", {"index": "zenodo_records"}))
    checks.check("ingest names the wire field when identifiers are missing",
                 payload.get("error") == "items_required"
                 and "ids" in str(payload.get("detail")))

    # --- feedback: the loop that lets an agent report a bad definition ------
    payload = _payload(await server.direct_call_tool(
        "submit_feedback", {"kind": "definition", "summary": "check: no reproduction"}))
    checks.check("feedback without a reproduction is refused",
                 payload.get("error") == "not_actionable")

    payload = _payload(await server.direct_call_tool("submit_feedback", {
        "kind": "definition",
        "summary": "check: automated self-test entry",
        "detail": "Written by scripts/check_mcp.py; safe to delete.",
        "subject": "check_mcp", "severity": "low",
        "observed": "n/a - self-test", "expected": "n/a - self-test",
        "reporter": "check_mcp.py",
    }))
    submitted_id = payload.get("id")
    checks.check("feedback with a reproduction is stored", bool(submitted_id),
                 payload.get("stored_at", payload.get("error", "")))

    payload = _payload(await server.direct_call_tool("list_feedback", {"limit": 5}))
    checks.check("feedback reads back",
                 any(i.get("id") == submitted_id for i in payload.get("items", [])),
                 f"{payload.get('count', 0)} record(s)")

    payload = _payload(await server.direct_call_tool("index_stats", {"index": "ror"}))
    checks.check("index_stats reaches the real route",
                 payload.get("provider") == "ror" or "error" in payload,
                 payload.get("error", "ok"))

    # --- list_rete_datasets -------------------------------------------------
    payload = _payload(await server.direct_call_tool("list_rete_datasets", {}))
    count = payload.get("count", 0)
    checks.check("list_rete_datasets returns the catalog", count > 0, f"{count} datasets")
    keys = {d["key"] for d in payload.get("datasets", [])}
    checks.check("catalog excludes open-pulse", "open-pulse" not in keys)

    payload = _payload(
        await server.direct_call_tool("list_rete_datasets", {"group": "citations"}))
    checks.check(
        "group filter works",
        {d["key"] for d in payload.get("datasets", [])}
        == {"crossref", "datacite", "opencitations"},
    )

    payload = _payload(
        await server.direct_call_tool(
            "list_rete_datasets", {"max_query_cost": "nonsense"}))
    checks.check("bad filter returns an actionable error",
                 payload.get("error") == "invalid_filter")

    # --- rete_starter_queries ----------------------------------------------
    payload = _payload(
        await server.direct_call_tool("rete_starter_queries", {"dataset": "ror"}))
    checks.check("starter queries come back", payload.get("count", 0) > 0,
                 f"{payload.get('count')} queries")

    # --- query_rete: the happy path ----------------------------------------
    started = time.time()
    payload = _payload(await server.direct_call_tool("query_rete", {
        "dataset": "ror",
        "sparql": (
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
            f"SELECT ?label WHERE {{ <{EPFL_ROR}> rdfs:label ?label }}"
        ),
        "max_rows": 5,
    }))
    rows = payload.get("rows") or []
    values = {r.get("label", {}).get("value", "") for r in rows}
    checks.check(
        "selective query on a remote graph returns the right answer",
        any("Polytechnique" in v for v in values),
        f"{time.time() - started:.1f}s, {payload.get('bytes_fetched', 0) / 1e6:.1f} MB",
    )

    # --- query_rete: the guards --------------------------------------------
    payload = _payload(await server.direct_call_tool("query_rete", {
        "dataset": "orcid",
        "sparql": "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }",
    }))
    checks.check("cost guard refuses an unbounded scan on a 17.5 GB graph",
                 payload.get("error") == "query_too_costly")
    checks.check("...and the hint steers toward selectivity, not the override",
                 "LIMIT" in (payload.get("hint") or ""))

    payload = _payload(await server.direct_call_tool("query_rete", {
        "dataset": "ror", "sparql": "INSERT DATA { <http://a> <http://b> <http://c> }",
    }))
    checks.check("write forms are rejected",
                 payload.get("error") == "unsupported_query_form")

    payload = _payload(await server.direct_call_tool("query_rete", {
        "dataset": "not-a-dataset", "sparql": "ASK { ?s ?p ?o }",
    }))
    checks.check("unknown dataset lists the alternatives",
                 payload.get("error") == "unknown_dataset"
                 and "ror" in payload.get("available", []))

    # --- resource -----------------------------------------------------------
    try:
        resources = await server.list_resources()
        uris = {str(r.uri) for r in resources}
        checks.check("catalog resource is exposed", "rete://catalog" in uris)
    except Exception as exc:  # noqa: BLE001 — resources are optional in MCP
        checks.check("catalog resource is exposed", ok=False,
                     detail=f"{type(exc).__name__}: {exc}")


async def run_agent_check(server: Any, checks: Checks, model_name: str) -> None:
    """Put a real model in front of the MCP server and see which tools it picks."""
    print(f"\n=== agent layer (RCP: {model_name}) ===")

    token = os.getenv("RCP_TOKEN")
    if not token:
        checks.check("RCP_TOKEN is set", ok=False, detail="export it or add it to .env")
        return

    from pydantic_ai import Agent  # noqa: PLC0415
    from pydantic_ai.messages import ToolCallPart  # noqa: PLC0415
    from pydantic_ai.models.openai import OpenAIChatModel  # noqa: PLC0415
    from pydantic_ai.providers.openai import OpenAIProvider  # noqa: PLC0415

    agent = Agent(
        OpenAIChatModel(
            model_name,
            provider=OpenAIProvider(base_url=RCP_BASE_URL, api_key=token),
        ),
        toolsets=[server],
        instructions=(
            "You answer questions about the Open Pulse source indices and the "
            "remote RDF graphs, using the tools provided. Call the tools rather "
            "than guessing. Keep answers to a sentence or two."
        ),
    )

    # Deliberately spans both halves of the surface: answering it needs an
    # index-side tool and a rete-side one, so a model that can only find one
    # group of tools fails this check.
    question = (
        "How many indices does this service expose, and how many remote rete "
        "datasets are in the 'core' group? Give both numbers."
    )
    started = time.time()
    try:
        async with agent:
            result = await agent.run(question)
    except Exception as exc:  # noqa: BLE001 — surfaced as a failed check
        checks.check("agent run completes", ok=False,
                     detail=f"{type(exc).__name__}: {str(exc)[:160]}")
        return

    elapsed = time.time() - started
    called = [
        part.tool_name
        for message in result.all_messages()
        for part in getattr(message, "parts", [])
        if isinstance(part, ToolCallPart)
    ]
    checks.check("agent run completes", ok=True, detail=f"{elapsed:.1f}s")
    checks.check(
        "the model chose an MCP tool on its own",
        bool(set(called) & EXPECTED_TOOLS),
        f"called: {', '.join(called) or 'nothing'}",
    )
    print(f"\n  question: {question}")
    print(f"  answer:   {str(result.output).strip()[:400]}")


async def main_async(args: argparse.Namespace) -> int:
    checks = Checks()
    transport = f"HTTP {args.http}" if args.http else "stdio"
    print(f"MCP check — transport: {transport}")

    server = build_server(args)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(server)
        await run_protocol_checks(server, checks)
        if args.agent:
            await run_agent_check(server, checks, args.model)
    return checks.summary()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the rete MCP endpoint with a real MCP client (pydantic-ai).",
    )
    parser.add_argument(
        "--agent", action="store_true",
        help="Also run a real model over the MCP server (needs RCP_TOKEN).",
    )
    parser.add_argument(
        "--model", default=DEFAULT_MODEL,
        help=f"RCP chat model for --agent (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--http", default=None, metavar="URL",
        help="Check the service's mounted endpoint instead of stdio, "
             "e.g. http://localhost:8080/mcp/",
    )
    parser.add_argument(
        "--token", default=None,
        help="Bearer token for --http (defaults to $API_TOKEN).",
    )
    parser.add_argument(
        "--server-python", default=None, metavar="PATH",
        help="Interpreter used to spawn the stdio MCP server "
             "(default: the one running this script).",
    )
    parser.add_argument(
        "--timeout", type=float, default=120.0,
        help="Per-request timeout in seconds (default: 120; RCP cold starts are slow).",
    )
    args = parser.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
