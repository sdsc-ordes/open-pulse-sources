"""Load the EPFL Graph categories from the published ``.rete`` snapshot.

``ingest`` walks graphai's live ontology API, which answers only inside the
EPFL network. The rete catalog publishes the same ontology (EPFL
GraphOntology v1.0.1, Zenodo 10.5281/zenodo.20306788, Apache-2.0) as an RDF
graph whose category nodes end in the same slugs, so this loader fills the
same ``categories`` and ``category_concepts`` rows without credentials.
Run ``enrich-wikidata``, ``enrich-wikipedia`` and ``embed`` after it, exactly
as after ``ingest``.

What the snapshot does not carry: graphai's top-N anchor concepts per
category. Each category keeps its one anchor page as its only concept, so
the embedding text relies on the Wikipedia extract ``enrich-wikipedia`` adds.
The tree's synthetic root is not a category, so top-level categories get no
parent, as they have none to walk to.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import TYPE_CHECKING, Any, Callable

from open_pulse_sources.index._rete.catalog import load_catalog
from open_pulse_sources.index.epfl_graph.storage.duckdb_store import EpflGraphStore
from open_pulse_sources.module.epfl_graph.ontology import GRAPHSEARCH_CATEGORY_URL

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from open_pulse_sources.index.epfl_graph.config import EpflGraphIndexConfig

LOGGER = logging.getLogger(__name__)

#: The rete catalog key of the EPFL Graph, and its file when the catalog is unreadable.
CATALOG_KEY = "epfl-graph"
DEFAULT_RETE_URL = "https://data.graphplaza.com/epfl-graph/epfl-graph-v1.0.1.rete"
NODE_PREFIX = "https://w3id.org/rete/epflgraph/n/"
CATEGORY_QUERY = """PREFIX epfl: <https://w3id.org/rete/epflgraph#>
SELECT ?c ?name ?depth ?parent ?wiki ?anchor ?anchorName WHERE {
  ?c a epfl:Category ; epfl:name ?name ; epfl:depth ?depth .
  OPTIONAL { ?c epfl:broader ?parent }
  OPTIONAL { ?c epfl:referencePageUrl ?wiki }
  OPTIONAL { ?c epfl:anchorPage ?anchor . OPTIONAL { ?anchor epfl:name ?anchorName } }
}"""


def _value(term: Any) -> str | None:
    value = getattr(term, "value", term)
    return str(value) if value is not None else None


def _local(term: Any) -> str | None:
    value = _value(term)
    if value is None:
        return None
    return value.removeprefix(NODE_PREFIX)


def category_records(
    rows: Iterable[Mapping[str, Any]], *, source: str,
) -> list[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]]:
    """``(row, raw, concepts)`` per category, in category-id order.

    Optional joins can repeat a category; the first row wins, so a category
    appears once whatever the graph's fan-out.
    """
    by_id: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        category_id = _local(row["c"])
        if category_id:
            by_id.setdefault(category_id, row)
    children = Counter(_local(row.get("parent")) for row in by_id.values())
    records = []
    for category_id, row in sorted(by_id.items()):
        parent = _local(row.get("parent"))
        name = _value(row["name"])
        anchor = _local(row.get("anchor"))
        anchor_name = _value(row.get("anchorName"))
        concepts = [{"id": anchor, "name": anchor_name}] if anchor else []
        text = name if not anchor_name or anchor_name == name else f"{name}. Anchor concepts: {anchor_name}"
        records.append((
            {
                "category_id": category_id,
                "name": name,
                "depth": int(_value(row["depth"])),
                "parent_id": parent if parent in by_id else None,
                "wikipedia_page_id": anchor if anchor and anchor.isdigit() else None,
                "wikipedia_url": _value(row.get("wiki")),
                "graphsearch_url": GRAPHSEARCH_CATEGORY_URL + category_id,
                "n_concepts": len(concepts),
                "n_children": children.get(category_id, 0),
                "embedding_text": text,
            },
            {"source": source, "category_iri": NODE_PREFIX + category_id},
            concepts,
        ))
    return records


def catalog_rete_url() -> str:
    """The ``epfl-graph`` file the rete catalog pins (config/rete/catalog.json)."""
    try:
        return load_catalog().get(CATALOG_KEY).url
    except (OSError, KeyError, ValueError) as exc:
        LOGGER.warning("epfl_graph: rete catalog unreadable (%s); using %s", exc, DEFAULT_RETE_URL)
        return DEFAULT_RETE_URL


def _open_rete(url: str) -> Any:
    import rete_graph  # optional at import time, like index/_rete

    return rete_graph.open(url)


def ingest_from_rete(
    config: EpflGraphIndexConfig,
    *,
    url: str | None = None,
    limit: int | None = None,
    open_graph: Callable[[str], Any] = _open_rete,
) -> int:
    """Upsert every category in the ``.rete`` at ``url``; return the count.

    ``url`` is an HTTP(S) URL read by byte range or a local ``.rete`` path;
    the default is the catalog's ``epfl-graph`` file. Re-running upserts on
    ``category_id``, as ``ingest`` does.
    """
    url = url or catalog_rete_url()
    LOGGER.info("epfl_graph: reading categories from %s", url)
    rows = list(open_graph(url).query(CATEGORY_QUERY))
    records = category_records(rows, source=url)
    if not records:
        message = f"No epfl:Category nodes found in {url}"
        raise RuntimeError(message)
    if limit is not None:
        records = records[:limit]
    store = EpflGraphStore.open(config.paths.duckdb_path)
    try:
        for row, raw, concepts in records:
            store.upsert_category(row, raw, concepts)
    finally:
        store.close()
    LOGGER.info("epfl_graph: %d categories upserted from the snapshot", len(records))
    return len(records)
