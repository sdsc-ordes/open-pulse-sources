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
from open_pulse_sources.index._rete.discover import DISCOVERER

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


# --- discoverer against the live citation graphs ---------------------------
# Pins the predicate IRIs and the direction of each citation relation. If
# upstream re-models a graph, these fail rather than silently emitting nothing.

# A DOI known to be cited within crossref (and to cite others).
CITED_DOI = "10.1001/.391"
CITING_DOI = "10.1002/msj.21346"
# DataCite records are directional: these two are not interchangeable.
# Has outbound dct:references; has no inbound citations.
DATACITE_CITING_DOI = "10.1001/amaguidesnewsletters.2022.janfeb01"
# Has inbound dct:isReferencedBy, including a double-prefixed IRI.
DATACITE_CITED_DOI = "10.15125/bath-00977"
ARCHIVES_INTERNAL_MEDICINE_ISSN = "0003-9926"


def test_crossref_cited_by_finds_real_citations() -> None:
    seeds = list(DISCOVERER.discover(
        "crossref-cited-by", doi=CITED_DOI, limit=10))
    assert seeds, "10.1001/.391 is cited in crossref"
    assert all(s.seed_type == "doi" for s in seeds)
    assert all(s.id.startswith("https://doi.org/10.") for s in seeds)
    assert f"https://doi.org/{CITING_DOI}" in {s.id for s in seeds}


def test_crossref_cites_finds_outbound_references() -> None:
    # It names 99 references; the edge under test need not be among the first ten.
    seeds = list(DISCOVERER.discover("crossref-cites", doi=CITING_DOI, limit=100))
    assert seeds, "10.1002/msj.21346 cites other works"
    assert f"https://doi.org/{CITED_DOI}" in {s.id for s in seeds}


def test_crossref_by_issn_pulls_a_venue() -> None:
    seeds = list(DISCOVERER.discover(
        "crossref-by-issn",
        issn=ARCHIVES_INTERNAL_MEDICINE_ISSN,
        year="2006",
        limit=10,
    ))
    assert seeds
    for seed in seeds:
        assert seed.hint["issn"] == ARCHIVES_INTERNAL_MEDICINE_ISSN
        assert seed.hint["year"] == "2006"


def test_datacite_references_finds_outbound() -> None:
    seeds = list(DISCOVERER.discover(
        "datacite-references", doi=DATACITE_CITING_DOI, limit=10))
    assert seeds
    assert all(s.hint["rete_dataset"] == "datacite" for s in seeds)
    assert all(s.id.startswith("https://doi.org/10.") for s in seeds)


def test_datacite_cited_by_normalises_double_prefixed_iris() -> None:
    """DataCite carries `https://doi.org/https://doi.org/10.…` values."""
    seeds = list(DISCOVERER.discover(
        "datacite-cited-by", doi=DATACITE_CITED_DOI, limit=10))
    assert seeds
    for seed in seeds:
        assert seed.id.count("https://doi.org/") == 1, seed.id
    # This record's raw rows include the same DOI twice, differing only by that
    # mangling — normalisation must collapse them.
    assert len({s.id for s in seeds}) == len(seeds)
