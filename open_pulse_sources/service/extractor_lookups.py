"""Fixed, read-only source lookups; SQL and filesystem paths stay here."""
from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


@contextmanager
def _read_connection(path: Path) -> Iterator[Any]:
    import duckdb

    from open_pulse_sources.index._snapshot import snapshot_path_for

    snapshot = snapshot_path_for(path)
    selected = snapshot if snapshot.exists() else path
    if not selected.is_file():
        raise FileNotFoundError("Source index is unavailable")
    connection = duckdb.connect(str(selected), read_only=True)
    try:
        yield connection
    finally:
        connection.close()


def category_ancestors(category_ids: list[str], max_depth: int = 8) -> dict[str, Any]:
    from open_pulse_sources.index.epfl_graph.paths import get_epfl_graph_paths
    from open_pulse_sources.index.epfl_graph.storage.duckdb_store import EpflGraphStore

    if not category_ids:
        return {"categories": []}
    store = EpflGraphStore.open_readonly(get_epfl_graph_paths().duckdb_path)
    try:
        connection = store.connect()
        seen: dict[str, dict[str, Any]] = {}
        frontier = set(category_ids)
        for _ in range(max_depth):
            unseen = sorted(frontier - seen.keys())
            if not unseen:
                break
            rows = connection.execute(
                "SELECT category_id, wikidata_qid, parent_id FROM categories "
                "WHERE category_id IN ?", (unseen,),
            ).fetchall()
            frontier = set()
            for category_id, qid, parent in rows:
                seen[category_id] = {
                    "category_id": category_id, "wikidata_qid": qid, "parent_id": parent,
                }
                if isinstance(parent, str) and parent and parent not in seen:
                    frontier.add(parent)
        return {"categories": list(seen.values())}
    finally:
        store.close()


def infoscience_acronym(acronym: str, limit: int = 5) -> dict[str, Any]:
    from open_pulse_sources.common.canonicalization.infoscience import (
        infoscience_org_iri,
    )
    from open_pulse_sources.index.infoscience.paths import duckdb_path

    if not re.fullmatch(r"[A-Z][A-Z0-9_-]{2,15}", acronym.strip()):
        return {"records": []}
    with _read_connection(duckdb_path()) as connection:
        rows = connection.execute(
            "SELECT org_uuid, name, acronym, parent_org_uuid FROM organizations "
            "WHERE acronym = ? LIMIT ?", [acronym.strip(), limit],
        ).fetchall()
    records = []
    for org_id, name, code, parent in rows:
        records.append({
            "org_uuid": org_id, "name": name, "acronym": code,
            "parent_org_uuid": parent, "url": infoscience_org_iri(org_id),
        })
    return {"records": records}


def zenodo_community(query: str, limit: int = 5) -> dict[str, Any]:
    from open_pulse_sources.index.zenodo_communities.paths import duckdb_path

    query = query.strip().lstrip("@").strip()
    if not query:
        return {"records": []}
    with _read_connection(duckdb_path()) as connection:
        rows = connection.execute(
            """SELECT community_id, source_slug, parent_org, title, description, url
               FROM communities
               WHERE source_slug = ? OR LOWER(source_slug) = LOWER(?)
                  OR title ILIKE ? OR description ILIKE ?
               ORDER BY CASE WHEN source_slug = ? THEN 0 ELSE 1 END,
                        LENGTH(COALESCE(title, '')) ASC
               LIMIT ?""",
            [query, query, f"%{query}%", f"%{query}%", query, limit],
        ).fetchall()
        columns = [column[0] for column in connection.description]
    return {"records": [dict(zip(columns, row, strict=True)) for row in rows]}
