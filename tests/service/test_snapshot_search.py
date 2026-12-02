"""Candidate selection must retain substring semantics and complete hydration."""
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from open_pulse_sources.service.snapshot_search import execute_mapping


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Executor:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.queries = []

    async def query(self, registry, path, query):
        self.queries.append(query)
        return next(self.responses)


def mapping(adapter="infoscience_publication"):
    return SimpleNamespace(
        strategy="bounded_hydration", adapter=adapter, query_mode="substring",
        candidate_sparql="SELECT ?id WHERE { ?id <urn:title> ?title FILTER(CONTAINS(LCASE(STR(?title)), {{query}})) } LIMIT {{rows}} OFFSET {{start}}",
        sparql="SELECT ?id WHERE { ?id ?p ?o } LIMIT {{rows}}", followup_sparql=None,
    )


@pytest.mark.anyio
async def test_selection_is_substring_paginated_then_hydrated_without_cartesian_products():
    executor = Executor(
        [{"id": "https://example.org/second"}],
        [{"id": "https://example.org/second", "title": "MyAstropy"},
         {"id": "https://example.org/second", "uuid": "second"},
         {"id": "https://example.org/second", "author": "A"},
         {"id": "https://example.org/second", "author": "B"}],
    )
    result = await execute_mapping(None, SimpleNamespace(path="/file.rete"), mapping(),
                                   {"query": "Astro", "rows": 1, "start": 1}, executor)
    from open_pulse_sources.service.snapshot_adapters import adapt_rows
    assert adapt_rows("infoscience_publication", result) == [{
        "infosciencePublicationIdentifier": "second", "title": "MyAstropy",
        "authors": ["A", "B"], "publicationDate": None, "doi": None,
        "url": "https://example.org/second",
    }]
    assert '"astro"' in executor.queries[0]
    assert "LIMIT 1 OFFSET 1" in executor.queries[0]
    assert "VALUES ?id { <https://example.org/second> }" in executor.queries[1]
    assert "LIMIT 10001" in executor.queries[1]
    assert "OPTIONAL" not in executor.queries[1]


@pytest.mark.anyio
async def test_empty_candidates_skip_hydration():
    executor = Executor([])
    assert await execute_mapping(None, SimpleNamespace(path="/file.rete"), mapping(),
                                 {"query": "missing", "rows": 5}, executor) == []
    assert len(executor.queries) == 1


@pytest.mark.anyio
async def test_hydration_overflow_is_failure_not_partial_results():
    executor = Executor([{"id": "urn:one"}], [{"id": "urn:one", "author": "A"}] * 10001)
    with pytest.raises(ValueError, match="row limit"):
        await execute_mapping(None, SimpleNamespace(path="/file.rete"), mapping(),
                              {"query": "one", "rows": 1}, executor)


@pytest.mark.anyio
@pytest.mark.parametrize("identifier", ["urn:bad> } UNION { ?s ?p ?o", "_:blank", "relative", "urn:bad\\escape"])
async def test_candidate_iris_are_validated_before_interpolation(identifier):
    executor = Executor([{"id": identifier}])
    with pytest.raises(ValueError, match="IRI"):
        await execute_mapping(None, SimpleNamespace(path="/file.rete"), mapping(),
                              {"query": "one", "rows": 1}, executor)
    assert len(executor.queries) == 1


@pytest.mark.anyio
async def test_failed_selection_is_not_an_empty_result():
    class FailedExecutor:
        async def query(self, *args):
            raise TimeoutError
    with pytest.raises(TimeoutError):
        await execute_mapping(None, SimpleNamespace(path="/file.rete"), mapping(),
                              {"query": "one", "rows": 1}, FailedExecutor())


@pytest.fixture(params=[False, True], ids=["indexless", "text-index"])
def small_snapshot(tmp_path, request):
    executable = shutil.which("rete")
    if not executable:
        pytest.skip("Rete CLI is optional outside the snapshot Docker image")
    needles = ["git-metadata-extractor", "Astro", "École-研究", 'a"quoted\\name', "---"]
    lines = []
    for number, needle in enumerate(needles):
        for suffix in ("a", "b"):
            subject = f"<urn:pub:{number}:{suffix}>"
            for predicate, value in [
                ("http://www.w3.org/1999/02/22-rdf-syntax-ns#type", "<https://w3id.org/rete/infoscience#Publication>"),
                ("https://w3id.org/rete/infoscience#title", json.dumps("prefix" + needle + "suffix")),
                ("https://w3id.org/rete/infoscience#uuid", json.dumps(str(number) + suffix)),
                ("http://purl.org/dc/terms/creator", '"A"'),
                ("http://purl.org/dc/terms/creator", '"B"'),
                ("https://w3id.org/rete/infoscience#hasAuthor", "<urn:author>"),
            ]:
                lines.append(f"{subject} <{predicate}> {value} .")
    lines.extend([
        '<urn:author> <https://w3id.org/rete/infoscience#title> "Linked Author" .',
        '<urn:noise> a <https://w3id.org/rete/infoscience#Publication> ; <https://w3id.org/rete/infoscience#title> "extractor without original phrase" .',
        '<https://ror.org/012345678> <https://w3id.org/rete/ror#name> "Canonical Institute" ; <https://w3id.org/rete/ror#alias> "École de Test" ; <https://w3id.org/rete/ror#acronym> "EPFL" .',
    ])
    source = tmp_path / "fixture.ttl"
    source.write_text("\n".join(lines), encoding="utf-8")
    output = tmp_path / "fixture.rete"
    # Fixed CLI arguments and pytest-owned temporary files; no caller input.
    subprocess.run([executable, "build", str(source), "-o", str(output), "--no-pyramid",  # noqa: S603
                    *(["--text-index"] if request.param else [])], check=True, capture_output=True, timeout=20)
    return output, needles


@pytest.mark.anyio
async def test_real_rete_substrings_escaping_indexless_fallback_and_pagination(small_snapshot):
    from open_pulse_sources.service.snapshot_adapters import adapt_rows
    from open_pulse_sources.service.snapshots import ReteExecutor, load_registry
    registry = load_registry()
    source = registry.sources["infoscience"].model_copy(update={"path": str(small_snapshot[0])})
    selected = source.queries["search_publications"]
    executor = ReteExecutor(1)
    try:
        for number, needle in enumerate(small_snapshot[1]):
            args = {"query": needle, "rows": 50, "start": 0}
            actual = await execute_mapping(registry, source, selected, args, executor)
            expected = await execute_mapping(registry, source, selected.model_copy(update={"strategy": "template"}), args, executor)
            assert adapt_rows(selected.adapter, actual) == adapt_rows(selected.adapter, expected)
            assert len(adapt_rows(selected.adapter, actual)) == 2
            assert set(adapt_rows(selected.adapter, actual)[0]["authors"]) == {"A", "B", "Linked Author"}
            page = await execute_mapping(registry, source, selected, {**args, "rows": 1, "start": 1}, executor)
            assert len(adapt_rows(selected.adapter, page)) == 1
            assert adapt_rows(selected.adapter, page)[0]["infosciencePublicationIdentifier"].startswith(str(number))
    finally:
        await executor.aclose()


@pytest.mark.anyio
async def test_real_rete_ror_alias_and_acronym_return_canonical_name(small_snapshot):
    from open_pulse_sources.service.snapshot_adapters import adapt_rows
    from open_pulse_sources.service.snapshots import ReteExecutor, load_registry
    registry = load_registry()
    source = registry.sources["ror"].model_copy(update={"path": str(small_snapshot[0])})
    selected = source.queries["search_organizations"]
    executor = ReteExecutor(1)
    try:
        for query in ["Canonical", "École", "EPFL"]:
            rows = await execute_mapping(registry, source, selected, {"query": query, "rows": 10, "start": 0}, executor)
            result = adapt_rows(selected.adapter, rows)
            assert len(result) == 1
            assert result[0]["name"] == "Canonical Institute"
            assert result[0]["acronyms"] == ["EPFL"]
            assert result[0]["aliases"] == ["École de Test"]
    finally:
        await executor.aclose()
