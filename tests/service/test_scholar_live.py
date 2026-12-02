"""Opt-in tiny remote smoke; never fetches a complete large snapshot."""

import asyncio
import json
import os

import httpx
import pytest
from fastapi import FastAPI
from fastmcp import Client

from open_pulse_sources.mcp_server.server import create_mcp
from open_pulse_sources.service import scholar_snapshots as scholar


@pytest.mark.live_provider
@pytest.mark.skipif(
    os.environ.get("SCHOLAR_LIVE_SMOKE") != "1", reason="explicit remote smoke opt-in",
)
def test_c4dt_remote_card_search_query_http_mcp():
    app = FastAPI()
    app.include_router(scholar.router)
    catalog_id = "c4dt/c4dt-2026-07-20.rete"

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test",
        ) as http, Client(create_mcp(app.state)) as mcp:
            for operation, arguments in (
                ("inspect", {"catalog_id": catalog_id}),
                ("search", {"catalog_id": catalog_id, "query": "a", "limit": 2}),
                (
                    "query",
                    {
                        "catalog_id": catalog_id,
                        "query": "SELECT ?s ?p ?o WHERE {?s ?p ?o}",
                        "max_rows": 2,
                    },
                ),
            ):
                response = await http.post(
                    f"/v2/scholar-snapshots/{operation}",
                    json=arguments,
                    headers={"Authorization": "Bearer test-api-token"},
                )
                assert response.status_code == 200, response.text
                result = await mcp.call_tool(f"{operation}_scholar_snapshot", arguments)
                assert result.structured_content == response.json()
                payload = response.json()
                if operation == "inspect":
                    assert payload["snapshots"] == []
                else:
                    descriptor = payload["snapshots"][0]
                    assert (
                        descriptor["upstream"][-1]["url"]
                        == "https://github.com/c4dt/showcase_v2"
                    )
                    assert descriptor["upstream"][-1]["date"] == "2026-07-20"
                    assert descriptor["rete"]["identity"]["content_length"] < 500_000
                    print(
                        json.dumps(
                            {"operation": operation, "descriptor": descriptor},
                            sort_keys=True,
                        ),
                    )

    asyncio.run(run())
