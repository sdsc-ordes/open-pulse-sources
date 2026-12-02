"""Remote scholar tools expose the same operations and provenance as HTTP."""

from __future__ import annotations

from open_pulse_sources.mcp_server.spec import ToolSpec
from open_pulse_sources.service import scholar_snapshots as scholar


def scholar_snapshot_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name=name,
            description=description,
            input_model=model,
            handler=handler,
            tags={"scholar-snapshots"},
            returns_envelope=True,
        )
        for name, description, model, handler in (
            (
                "list_scholar_snapshots",
                "Discover cataloged Rete snapshots and original upstream metadata. Discovery does not query datasets.",
                scholar.ListInput,
                scholar.list_snapshots,
            ),
            (
                "inspect_scholar_snapshot",
                "Inspect a catalog entry and its remote embedded Dataset Card. Schema inspection is explicitly unsupported; metadata inspection does not assert dataset use.",
                scholar.InspectInput,
                scholar.inspect_snapshot,
            ),
            (
                "search_scholar_snapshot",
                "Search one cataloged snapshot by label prefix or full-text words. Returns bounded hits and observed artifact/upstream provenance. Capabilities depend on the artifact.",
                scholar.SearchInput,
                scholar.search_snapshot,
            ),
            (
                "query_scholar_snapshot",
                "Run bounded read-only SPARQL SELECT against one cataloged snapshot. SERVICE, FROM and updates are forbidden. Returns SPARQL JSON and observed artifact/upstream provenance.",
                scholar.QueryInput,
                scholar.query_snapshot,
            ),
        )
    ]
