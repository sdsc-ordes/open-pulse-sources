"""FastMCP transport over source-owned operations, with shared bearer auth."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.security import HTTPAuthorizationCredentials
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.tools.tool import Tool, ToolResult
from pydantic import BaseModel, Field, JsonValue, ValidationError

from open_pulse_sources.mcp_server.catalog import retrieval_tools, source_fact_tools
from open_pulse_sources.mcp_server.direct import direct_tools
from open_pulse_sources.mcp_server.discovery import discovery_tools
from open_pulse_sources.mcp_server.rete import rete_tools
from open_pulse_sources.mcp_server.scholar_snapshots import scholar_snapshot_tools
from open_pulse_sources.mcp_server.spec import ToolSpec
from open_pulse_sources.service.auth import verify_token
from open_pulse_sources.service.retrieval import service_version


class SourcesTokenVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            verify_token(
                HTTPAuthorizationCredentials(scheme="Bearer", credentials=token),
            )
        except HTTPException:
            return None
        return AccessToken(
            token=token, client_id="sources-mcp", scopes=["sources:read"],
        )


class SourceToolResponse(BaseModel):
    data: JsonValue
    service_version: str | None


class SnapshotToolResponse(SourceToolResponse):
    snapshots: list[dict[str, JsonValue]]


class SourceTool(Tool):
    spec: ToolSpec = Field(exclude=True)
    state: Any = Field(exclude=True)

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            payload = self.spec.input_model.model_validate(arguments)
        except ValidationError:
            raise ToolError(
                "Invalid source tool arguments; consult the tool input schema",
            ) from None
        try:
            data = await asyncio.wait_for(
                self.spec.handler(payload, self.state), timeout=120,
            )
            response = (
                SnapshotToolResponse.model_validate(jsonable_encoder(data))
                if self.spec.returns_envelope else SourceToolResponse(
                    data=jsonable_encoder(data), service_version=service_version(),
                )
            )
            return ToolResult(structured_content=response.model_dump(mode="json"))
        except HTTPException as exc:
            if self.spec.returns_envelope:
                raise ToolError(str(exc.detail)) from None
            raise ToolError("Source lookup unavailable") from None
        except Exception:
            # Do not disclose upstream URLs, credentials or index filesystem paths.
            raise ToolError("Source lookup unavailable") from None


def create_mcp(state) -> FastMCP:
    server = FastMCP(
        "Open Pulse Sources",
        version=service_version(),
        instructions="Search source records, then fetch promising identifiers. Results contain data and the sources service build. Availability depends on configured indices and upstream credentials.",
        auth=SourcesTokenVerifier(required_scopes=["sources:read"]),
        mask_error_details=True,
    )
    for spec in [
        *retrieval_tools(),
        *source_fact_tools(),
        *discovery_tools(),
        *direct_tools(),
        *scholar_snapshot_tools(),
        *rete_tools(),
    ]:
        server.add_tool(
            SourceTool(
                name=spec.name,
                description=spec.description,
                parameters=spec.input_model.model_json_schema(),
                output_schema=(SnapshotToolResponse if spec.returns_envelope else SourceToolResponse).model_json_schema(),
                annotations={
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": True,
                },
                tags=spec.tags,
                spec=spec,
                state=state,
            ),
        )
    return server
