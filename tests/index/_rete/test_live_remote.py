"""Opt-in tests that actually read remote .rete files over HTTP ranges.

Run with::

    pytest tests/index/_rete/test_live_remote.py -m live_provider

Pinned to ``ror`` (30 MB, ~1.9M triples) so a live run stays cheap: the queries
here transfer single-digit MB. Nothing in this file touches a `query_cost=high`
dataset.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from open_pulse_sources.index._rete.catalog import load_catalog
from open_pulse_sources.index._rete.client import (
    clear_graph_cache,
    describe_dataset,
    run_sparql,
)

pytestmark = pytest.mark.live_provider

REPO_CATALOG = Path(__file__).resolve().parents[3] / "config" / "rete" / "catalog.json"
EPFL_ROR = "https://ror.org/02s376052"


@pytest.fixture(scope="module")
def ror_dataset():
    return load_catalog(REPO_CATALOG, force=True).get("ror")


@pytest.fixture(autouse=True)
def _drop_handles():
    yield
    clear_graph_cache()


def test_entity_lookup_is_cheap(ror_dataset) -> None:
    result = run_sparql(
        ror_dataset,
        f"SELECT ?p ?o WHERE {{ <{EPFL_ROR}> ?p ?o }} LIMIT 20",
    )
    assert result.row_count > 0
    values = {row["o"]["value"] for row in result.rows}
    assert any("Polytechnique" in v for v in values)
    # The whole point of range reads: a lookup must not pull the file.
    assert (result.bytes_fetched or 0) < 20_000_000


def test_ask_returns_a_boolean(ror_dataset) -> None:
    result = run_sparql(ror_dataset, f"ASK {{ <{EPFL_ROR}> ?p ?o }}")
    assert result.form == "ASK"
    assert result.boolean is True


def test_construct_returns_triples(ror_dataset) -> None:
    result = run_sparql(
        ror_dataset,
        f"CONSTRUCT {{ <{EPFL_ROR}> ?p ?o }} WHERE {{ <{EPFL_ROR}> ?p ?o }} LIMIT 5",
    )
    assert result.form == "CONSTRUCT"
    assert result.rows
    assert set(result.rows[0]) == {"subject", "predicate", "object"}


def test_describe_reads_the_embedded_card(ror_dataset) -> None:
    payload = describe_dataset(ror_dataset)
    assert payload["info"]["quads"] > 1_000_000
    assert "ROR" in (payload["card"]["title"] or "")
    assert payload["card"]["predicates"], "ror ships a full card"
    assert payload["examples"], "ror ships starter queries"


def test_catalog_sizes_match_the_live_files() -> None:
    """Guards against the catalog drifting from the bucket."""
    import rete_graph  # noqa: PLC0415

    catalog = load_catalog(REPO_CATALOG, force=True)
    for key in ("ror", "swissubase"):
        dataset = catalog.get(key)
        graph = rete_graph.open(dataset.url)
        assert graph.stats()["fileLength"] == dataset.size_bytes, key
        assert graph.info()["quads"] == dataset.quads, key
