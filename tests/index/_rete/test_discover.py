"""Seed discovery from remote citation graphs. No network — run_sparql stubbed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from open_pulse_sources.index._federated.protocols import IndexDiscoverer, Seed
from open_pulse_sources.index._rete import discover as rete_discover
from open_pulse_sources.index._rete.discover import DISCOVERER, _normalise_doi

EPFL_DOI = "10.1001/.391"


def _rows(*values: str) -> list[dict[str, Any]]:
    return [{"doi": {"kind": "iri", "value": v}} for v in values]


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.bytes_fetched = 1234
        self.range_requests = 3


@pytest.fixture
def stub_sparql(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """Stub run_sparql; hand back the list of (dataset_key, sparql) calls."""
    calls: list[tuple[str, str]] = []

    def _install(rows_by_call: list[list[dict[str, Any]]] | list[dict[str, Any]]):  # noqa: ANN202
        queue = list(rows_by_call)

        def _fake(dataset, sparql, **_kw):  # noqa: ANN001, ANN202
            calls.append((dataset.key, sparql))
            if queue and isinstance(queue[0], list):
                return _FakeResult(queue.pop(0))
            return _FakeResult(queue)  # type: ignore[arg-type]

        monkeypatch.setattr(rete_discover, "run_sparql", _fake)
        return calls

    return _install


# --- DOI normalisation -----------------------------------------------------

@pytest.mark.parametrize(("raw", "expected"), [
    ("10.1001/.391", "https://doi.org/10.1001/.391"),
    ("https://doi.org/10.1001/.391", "https://doi.org/10.1001/.391"),
    ("https://dx.doi.org/10.1001/.391", "https://doi.org/10.1001/.391"),
    ("doi:10.1001/.391", "https://doi.org/10.1001/.391"),
    ("https://doi.org/10.1001/.391/", "https://doi.org/10.1001/.391"),
    ("10.1001/ABC", "https://doi.org/10.1001/abc"),
    # DataCite really does contain these — one strip is not enough.
    ("https://doi.org/https://doi.org/10.1002/x", "https://doi.org/10.1002/x"),
    ("https://doi.org/https://doi.org/https://doi.org/10.1002/x",
     "https://doi.org/10.1002/x"),
])
def test_normalise_doi_accepts_every_shape(raw: str, expected: str) -> None:
    assert _normalise_doi(raw) == expected


@pytest.mark.parametrize("raw", [
    None, "", "   ", "not-a-doi", "http://example.org/thing",
    "10.1/tooshort", "10.1234", "10.1234/",
])
def test_normalise_doi_rejects_non_dois(raw: str | None) -> None:
    assert _normalise_doi(raw) is None


# --- protocol conformance --------------------------------------------------

def test_satisfies_the_discoverer_protocol() -> None:
    assert isinstance(DISCOVERER, IndexDiscoverer)
    assert DISCOVERER.name == "rete"


def test_federated_module_registers_the_discoverer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_rete/_federated.py` registers on import.

    Reloaded against a fresh registry rather than asserting on the ambient one:
    registration is an import-time side effect, so if an earlier test swapped
    ``DISCOVERERS`` for a throwaway dict while this module was first imported,
    ``sys.modules`` caching means it never registers again. That fragility is
    shared by every discoverer in the repo; this test is written not to depend
    on suite ordering.
    """
    import importlib  # noqa: PLC0415

    from open_pulse_sources.index._federated import dh_registry  # noqa: PLC0415

    monkeypatch.setattr(dh_registry, "DISCOVERERS", {})
    importlib.reload(
        importlib.import_module("open_pulse_sources.index._rete._federated"),
    )
    assert "rete" in dh_registry.DISCOVERERS
    assert dh_registry.DISCOVERERS["rete"] is DISCOVERER


def test_rete_is_in_the_candidate_load_list() -> None:
    """Without this, `load_discoverers()` never imports the registration module."""
    from open_pulse_sources.index._federated import dh_registry  # noqa: PLC0415

    assert "_rete" in dh_registry._CANDIDATES  # noqa: SLF001


def test_exposes_the_documented_sources() -> None:
    assert set(DISCOVERER.accepted_sources) == {
        "crossref-cites",
        "crossref-cited-by",
        "crossref-by-issn",
        "datacite-references",
        "datacite-cited-by",
    }


def test_unknown_source_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown source"):
        list(DISCOVERER.discover("nope", doi=EPFL_DOI))


# --- seed emission ---------------------------------------------------------

def test_crossref_cited_by_emits_canonical_doi_seeds(stub_sparql) -> None:  # noqa: ANN001
    stub_sparql(_rows("https://doi.org/10.1002/msj.21346", "10.1111/bjh.14777"))
    seeds = list(DISCOVERER.discover("crossref-cited-by", doi=EPFL_DOI))
    assert [s.id for s in seeds] == [
        "https://doi.org/10.1002/msj.21346",
        "https://doi.org/10.1111/bjh.14777",
    ]
    for seed in seeds:
        assert isinstance(seed, Seed)
        assert seed.seed_type == "doi"
        assert seed.source == "rete:crossref-cited-by"
        assert seed.hint["rete_dataset"] == "crossref-citations"
        assert seed.hint["from_doi"] == f"https://doi.org/{EPFL_DOI}"


def test_citation_direction_is_correct_per_source(stub_sparql) -> None:  # noqa: ANN001
    """cr:cites runs citing -> cited, so the two directions bind opposite ends."""
    calls = stub_sparql([])
    list(DISCOVERER.discover("crossref-cites", doi=EPFL_DOI))
    outbound = calls[-1][1]
    list(DISCOVERER.discover("crossref-cited-by", doi=EPFL_DOI))
    inbound = calls[-1][1]

    assert f"<https://doi.org/{EPFL_DOI}> cr:cites ?doi" in outbound
    assert f"?doi cr:cites <https://doi.org/{EPFL_DOI}>" in inbound


def test_datacite_sources_hit_the_datacite_dataset(stub_sparql) -> None:  # noqa: ANN001
    calls = stub_sparql([])
    list(DISCOVERER.discover("datacite-references", doi=EPFL_DOI))
    assert calls[-1][0] == "datacite"
    assert "dct:references" in calls[-1][1]

    list(DISCOVERER.discover("datacite-cited-by", doi=EPFL_DOI))
    assert "dct:isReferencedBy" in calls[-1][1]


def test_every_query_carries_a_limit(stub_sparql) -> None:  # noqa: ANN001
    """These are all `query_cost: high` graphs — an unbounded query is refused."""
    calls = stub_sparql([])
    for source in ("crossref-cites", "crossref-cited-by",
                   "datacite-references", "datacite-cited-by"):
        list(DISCOVERER.discover(source, doi=EPFL_DOI))
        assert "LIMIT" in calls[-1][1], source
    list(DISCOVERER.discover("crossref-by-issn", issn="0003-9926"))
    assert "LIMIT" in calls[-1][1]


def test_self_reference_is_not_emitted(stub_sparql) -> None:  # noqa: ANN001
    stub_sparql(_rows(f"https://doi.org/{EPFL_DOI}", "10.1111/bjh.14777"))
    seeds = list(DISCOVERER.discover("crossref-cited-by", doi=EPFL_DOI))
    assert [s.id for s in seeds] == ["https://doi.org/10.1111/bjh.14777"]


def test_duplicates_collapse_including_double_prefixed(stub_sparql) -> None:  # noqa: ANN001
    stub_sparql(_rows(
        "https://doi.org/10.1002/x",
        "https://doi.org/https://doi.org/10.1002/x",   # same DOI, mangled IRI
        "10.1002/X",                                   # same DOI, different case
    ))
    seeds = list(DISCOVERER.discover("datacite-cited-by", doi=EPFL_DOI))
    assert [s.id for s in seeds] == ["https://doi.org/10.1002/x"]


def test_junk_rows_are_dropped_not_emitted(stub_sparql) -> None:  # noqa: ANN001
    stub_sparql(_rows("not-a-doi", "", "10.1111/bjh.14777"))
    seeds = list(DISCOVERER.discover("crossref-cites", doi=EPFL_DOI))
    assert [s.id for s in seeds] == ["https://doi.org/10.1111/bjh.14777"]


def test_multiple_input_dois_are_expanded(stub_sparql) -> None:  # noqa: ANN001
    calls = stub_sparql([_rows("10.1000/a"), _rows("10.2000/b")])
    seeds = list(DISCOVERER.discover(
        "crossref-cites", doi="10.1001/.391,10.1001/.399"))
    assert len(calls) == 2
    assert {s.id for s in seeds} == {
        "https://doi.org/10.1000/a", "https://doi.org/10.2000/b"}


def test_repeated_opt_values_are_accepted(stub_sparql) -> None:  # noqa: ANN001
    # The CLI collapses repeated `--opt doi=` into a list.
    calls = stub_sparql([_rows("10.1000/a"), _rows("10.2000/b")])
    list(DISCOVERER.discover("crossref-cites", doi=["10.1001/.391", "10.1001/.399"]))
    assert len(calls) == 2


def test_dois_file_is_read_with_comments_stripped(
    stub_sparql,  # noqa: ANN001
    tmp_path: Path,
) -> None:
    path = tmp_path / "dois.txt"
    path.write_text(
        "# a comment\n10.1001/.391\n\n10.1001/.399  # trailing\n",
        encoding="utf-8",
    )
    calls = stub_sparql([_rows("10.1000/a"), _rows("10.2000/b")])
    seeds = list(DISCOVERER.discover("crossref-cites", dois_file=str(path)))
    assert len(calls) == 2
    assert {s.id for s in seeds} == {
        "https://doi.org/10.1000/a", "https://doi.org/10.2000/b"}


def test_missing_dois_file_is_an_error() -> None:
    with pytest.raises(ValueError, match="dois_file not found"):
        list(DISCOVERER.discover("crossref-cites", dois_file="/no/such/file"))


def test_doi_sources_require_a_doi() -> None:
    with pytest.raises(ValueError, match="needs at least one DOI"):
        list(DISCOVERER.discover("crossref-cites"))


def test_all_inputs_unparseable_is_an_error() -> None:
    with pytest.raises(ValueError, match="no usable DOIs"):
        list(DISCOVERER.discover("crossref-cites", doi="garbage,also-garbage"))


def test_by_issn_requires_an_issn() -> None:
    with pytest.raises(ValueError, match="needs --opt issn"):
        list(DISCOVERER.discover("crossref-by-issn"))


def test_by_issn_year_filter_is_applied(stub_sparql) -> None:  # noqa: ANN001
    calls = stub_sparql([])
    list(DISCOVERER.discover("crossref-by-issn", issn="0003-9926", year="2006"))
    sparql = calls[-1][1]
    assert 'cr:issn "0003-9926"' in sparql
    assert 'FILTER(STR(?year) = "2006")' in sparql


def test_by_issn_without_year_omits_the_filter(stub_sparql) -> None:  # noqa: ANN001
    calls = stub_sparql([])
    list(DISCOVERER.discover("crossref-by-issn", issn="0003-9926"))
    assert "FILTER" not in calls[-1][1]


def test_by_issn_seeds_carry_venue_provenance(stub_sparql) -> None:  # noqa: ANN001
    stub_sparql(_rows("10.1001/.391"))
    seeds = list(DISCOVERER.discover(
        "crossref-by-issn", issn="0003-9926", year="2006"))
    assert seeds[0].hint == {
        "rete_dataset": "crossref", "issn": "0003-9926", "year": "2006"}


def test_limit_opt_reaches_the_query(stub_sparql) -> None:  # noqa: ANN001
    calls = stub_sparql([])
    list(DISCOVERER.discover("crossref-cites", doi=EPFL_DOI, limit="7"))
    assert "LIMIT 7" in calls[-1][1]


def test_bogus_limit_falls_back_to_the_default(stub_sparql) -> None:  # noqa: ANN001
    calls = stub_sparql([])
    list(DISCOVERER.discover("crossref-cites", doi=EPFL_DOI, limit="abc"))
    assert f"LIMIT {rete_discover.DEFAULT_LIMIT}" in calls[-1][1]


def test_dataset_override(stub_sparql) -> None:  # noqa: ANN001
    calls = stub_sparql([])
    list(DISCOVERER.discover("crossref-cites", doi=EPFL_DOI, dataset="opencitations"))
    assert calls[-1][0] == "opencitations"


def test_seeds_round_trip_through_jsonl(stub_sparql) -> None:  # noqa: ANN001
    stub_sparql(_rows("10.1111/bjh.14777"))
    seed = next(iter(DISCOVERER.discover("crossref-cites", doi=EPFL_DOI)))
    assert Seed.from_jsonl_dict(seed.to_jsonl_dict()) == seed
