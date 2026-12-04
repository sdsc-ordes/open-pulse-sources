"""The EPFL Graph categories load from the published .rete as graphai's do."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from open_pulse_sources.index.epfl_graph.cli import build_parser
from open_pulse_sources.index.epfl_graph.ingest import from_rete
from open_pulse_sources.index.epfl_graph.ingest.from_rete import (
    CATEGORY_QUERY,
    DEFAULT_RETE_URL,
    NODE_PREFIX,
    catalog_rete_url,
    category_records,
    ingest_from_rete,
)
from open_pulse_sources.index.epfl_graph.storage.duckdb_store import EpflGraphStore


class Term:
    def __init__(self, value):
        self.value = value


def node(slug):
    return Term(NODE_PREFIX + slug)


def row(slug, name, depth, parent=None, anchor=None, anchor_name=None, wiki=None):
    values = {"c": node(slug), "name": Term(name), "depth": Term(str(depth))}
    if parent:
        values["parent"] = node(parent)
    if anchor:
        values["anchor"] = node(anchor)
    if anchor_name:
        values["anchorName"] = Term(anchor_name)
    if wiki:
        values["wiki"] = Term(wiki)
    return values


ROWS = [
    row("academic-disciplines", "Academic discipline", 0, parent="root", anchor="14924067",
        anchor_name="Academic discipline", wiki="https://en.wikipedia.org/wiki/Academic_discipline"),
    row("applied-sciences", "Applied sciences", 1, parent="academic-disciplines", anchor="33764165",
        anchor_name="Outline of applied science"),
    # An optional join repeating a category must not make a second record.
    row("applied-sciences", "Applied sciences", 1, parent="academic-disciplines", anchor="999",
        anchor_name="Other page"),
    row("topics-in-x", "Topics in X", 2, parent="applied-sciences", anchor="not-a-page-id"),
]


class FakeGraph:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    def query(self, sparql):
        self.queries.append(sparql)
        return iter(self.rows)


def config_for(tmp_path):
    return SimpleNamespace(paths=SimpleNamespace(duckdb_path=tmp_path / "epfl_graph.duckdb"))


def test_records_follow_the_graph_tree():
    records = {row["category_id"]: (row, raw, concepts)
               for row, raw, concepts in category_records(ROWS, source="snap.rete")}

    assert sorted(records) == ["academic-disciplines", "applied-sciences", "topics-in-x"]
    top, raw, concepts = records["academic-disciplines"]
    # The synthetic root is not a category: the top discipline has no parent.
    assert top["parent_id"] is None
    assert top["depth"] == 0
    assert top["n_children"] == 1
    assert top["wikipedia_page_id"] == "14924067"
    assert top["wikipedia_url"] == "https://en.wikipedia.org/wiki/Academic_discipline"
    assert top["embedding_text"] == "Academic discipline"
    assert top["graphsearch_url"].endswith("/academic-disciplines")
    assert raw == {"source": "snap.rete", "category_iri": NODE_PREFIX + "academic-disciplines"}
    assert concepts == [{"id": "14924067", "name": "Academic discipline"}]

    applied = records["applied-sciences"][0]
    assert applied["parent_id"] == "academic-disciplines"
    assert applied["wikipedia_page_id"] == "33764165"  # first row wins
    assert applied["embedding_text"] == "Applied sciences. Anchor concepts: Outline of applied science"

    topic = records["topics-in-x"][0]
    assert topic["wikipedia_page_id"] is None  # only a numeric anchor is a page id
    assert topic["wikipedia_url"] is None
    assert topic["n_children"] == 0


def test_ingest_writes_the_categories(tmp_path):
    graph = FakeGraph(ROWS)
    opened = []

    def open_graph(url):
        opened.append(url)
        return graph

    written = ingest_from_rete(config_for(tmp_path), url="local.rete", open_graph=open_graph)

    assert written == 3
    assert opened == ["local.rete"]
    assert graph.queries == [CATEGORY_QUERY]
    store = EpflGraphStore.open_readonly(tmp_path / "epfl_graph.duckdb")
    try:
        assert store.count_categories() == 3
        assert store.count_concepts() == 3
        rows = store.connect().execute(
            "SELECT category_id, parent_id, depth FROM categories ORDER BY category_id",
        ).fetchall()
    finally:
        store.close()
    assert rows == [
        ("academic-disciplines", None, 0),
        ("applied-sciences", "academic-disciplines", 1),
        ("topics-in-x", "applied-sciences", 2),
    ]

    # Re-running upserts rather than duplicating.
    assert ingest_from_rete(config_for(tmp_path), url="local.rete", open_graph=open_graph) == 3
    store = EpflGraphStore.open_readonly(tmp_path / "epfl_graph.duckdb")
    try:
        assert store.count_categories() == 3
    finally:
        store.close()


def test_ingest_limit_and_empty_graph(tmp_path):
    assert ingest_from_rete(config_for(tmp_path), url="g.rete", limit=1, open_graph=lambda _: FakeGraph(ROWS)) == 1
    with pytest.raises(RuntimeError, match="No epfl:Category"):
        ingest_from_rete(config_for(tmp_path), url="g.rete", open_graph=lambda _: FakeGraph([]))


def test_default_file_is_the_catalog_entry(tmp_path, monkeypatch):
    # The shipped catalog pins the file the fallback names.
    assert catalog_rete_url() == DEFAULT_RETE_URL
    opened = []
    monkeypatch.setattr(from_rete, "catalog_rete_url", lambda: "https://host/epfl-graph-v9.rete")
    ingest_from_rete(config_for(tmp_path), open_graph=lambda url: opened.append(url) or FakeGraph(ROWS))
    assert opened == ["https://host/epfl-graph-v9.rete"]


def test_unreadable_catalog_falls_back_to_the_pinned_file(monkeypatch):
    monkeypatch.setenv("RETE_CATALOG_PATH", "/nonexistent/catalog.json")
    assert catalog_rete_url() == DEFAULT_RETE_URL


def test_cli_ingest_rete_arguments():
    args = build_parser().parse_args(["ingest-rete"])
    assert args.url is None
    assert args.limit is None
    assert build_parser().parse_args(["ingest-rete", "--url", "/data/g.rete"]).url == "/data/g.rete"
