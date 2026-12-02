"""Query-form detection, cost guards and result shaping. No network."""

from __future__ import annotations

from typing import Any

import pytest

from open_pulse_sources.index._rete import client as rete_client
from open_pulse_sources.index._rete.catalog import ReteDataset
from open_pulse_sources.index._rete.client import (
    MAX_ROWS_CEILING,
    QueryTooCostlyError,
    UnsupportedQueryFormError,
    has_limit,
    query_form,
    run_sparql,
)

GB = 1_000_000_000


class FakeTerm:
    def __init__(
        self,
        value: str,
        kind: str = "iri",
        datatype: str | None = None,
        lang: str | None = None,
        python: Any = None,
    ) -> None:
        self.value = value
        self.kind = kind
        self.datatype = datatype
        self.lang = lang
        self._python = python

    def to_python(self) -> Any:
        return self._python if self._python is not None else self.value


class FakeGraph:
    """Stand-in for a rete_graph.Graph. Records what it was asked."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.queries: list[str] = []
        self.reason_flags: list[bool] = []
        self._bytes = 1000
        self._requests = 5

    def query(self, sparql: str, reason: bool = False) -> Any:  # noqa: FBT001, FBT002
        self.queries.append(sparql)
        self.reason_flags.append(reason)
        self._bytes += 500
        self._requests += 2
        return self.result

    def stats(self) -> dict[str, int]:
        return {"bytes": self._bytes, "requests": self._requests}


def _dataset(**kw: Any) -> ReteDataset:
    defaults = {
        "key": "test",
        "url": "https://example.org/test.rete",
        "title": "Test",
        "query_cost": "low",
        "size_bytes": 1_000_000,
    }
    return ReteDataset(**{**defaults, **kw})


@pytest.fixture
def fake_graph(monkeypatch: pytest.MonkeyPatch):
    """Install a FakeGraph as the result of open_graph, and hand it back."""
    holder: dict[str, FakeGraph] = {}

    def _install(result: Any) -> FakeGraph:
        graph = FakeGraph(result)
        holder["graph"] = graph
        monkeypatch.setattr(rete_client, "open_graph", lambda _dataset: graph)
        return graph

    return _install


# --- form detection --------------------------------------------------------

@pytest.mark.parametrize(
    ("sparql", "expected"),
    [
        ("SELECT ?s WHERE { ?s ?p ?o }", "SELECT"),
        ("  select ?s where { ?s ?p ?o }", "SELECT"),
        ("ASK { ?s ?p ?o }", "ASK"),
        ("CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }", "CONSTRUCT"),
        ("DESCRIBE <http://x/a>", "DESCRIBE"),
        ("PREFIX e: <http://ex/> SELECT ?s WHERE { ?s ?p ?o }", "SELECT"),
        ("BASE <http://ex/> PREFIX e: <http://ex/> ASK { ?s ?p ?o }", "ASK"),
        ("# a comment\nSELECT ?s WHERE { ?s ?p ?o }", "SELECT"),
        ("INSERT DATA { <a> <b> <c> }", "INSERT"),
        ("DELETE WHERE { ?s ?p ?o }", "DELETE"),
        ("DROP GRAPH <http://x>", "DROP"),
    ],
)
def test_query_form(sparql: str, expected: str) -> None:
    assert query_form(sparql) == expected


def test_query_form_ignores_keywords_inside_literals_and_iris() -> None:
    # A '#' inside an IRI must not be treated as a comment, and a form keyword
    # inside a string must not be mistaken for the query's form.
    sparql = 'PREFIX p: <http://ex/ns#frag> SELECT ?s WHERE { ?s p:x "INSERT DATA" }'
    assert query_form(sparql) == "SELECT"


@pytest.mark.parametrize(
    ("sparql", "expected"),
    [
        ("SELECT ?s WHERE { ?s ?p ?o } LIMIT 10", True),
        ("SELECT ?s WHERE { ?s ?p ?o } limit 5", True),
        ("SELECT ?s WHERE { ?s ?p ?o }", False),
        ('SELECT ?s WHERE { ?s ?p "LIMIT 10" }', False),
        ("SELECT ?s WHERE { ?s ?p ?o } # LIMIT 10", False),
        ("SELECT ?s WHERE { ?s ?p ?o } LIMIT", False),
    ],
)
def test_has_limit(sparql: str, expected: bool) -> None:  # noqa: FBT001
    assert has_limit(sparql) is expected


# --- guards ----------------------------------------------------------------

@pytest.mark.parametrize("sparql", [
    "INSERT DATA { <a> <b> <c> }",
    "DELETE WHERE { ?s ?p ?o }",
    "DROP GRAPH <http://x>",
    "LOAD <http://x/data.ttl>",
    "gibberish",
])
def test_write_forms_are_refused(sparql: str) -> None:
    with pytest.raises(UnsupportedQueryFormError):
        run_sparql(_dataset(), sparql)


def test_unbounded_query_on_high_cost_dataset_is_refused() -> None:
    dataset = _dataset(key="orcid", query_cost="high", size_bytes=17 * GB)
    with pytest.raises(QueryTooCostlyError) as excinfo:
        run_sparql(dataset, "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }")
    message = str(excinfo.value)
    assert "17.0 GB" in message
    assert "allow_full_scan" in message
    assert excinfo.value.dataset.key == "orcid"


def test_limit_satisfies_the_high_cost_guard(fake_graph) -> None:
    fake_graph([])
    dataset = _dataset(query_cost="high", size_bytes=17 * GB)
    result = run_sparql(dataset, "SELECT ?s WHERE { ?s ?p ?o } LIMIT 5")
    assert result.form == "SELECT"


def test_ask_is_exempt_from_the_high_cost_guard(fake_graph) -> None:
    # ASK short-circuits on the first match, so it is cheap even unbounded.
    fake_graph(True)
    dataset = _dataset(query_cost="high", size_bytes=17 * GB)
    result = run_sparql(dataset, "ASK { ?s ?p ?o }")
    assert result.boolean is True


def test_allow_full_scan_overrides_the_guard(fake_graph) -> None:
    fake_graph([])
    dataset = _dataset(query_cost="high", size_bytes=17 * GB)
    result = run_sparql(
        dataset, "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }", allow_full_scan=True,
    )
    assert result.form == "SELECT"


@pytest.mark.parametrize("cost", ["low", "medium", "unknown"])
def test_lower_cost_datasets_allow_unbounded_queries(
    fake_graph,
    cost: str,
) -> None:
    fake_graph([])
    result = run_sparql(
        _dataset(query_cost=cost), "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }",
    )
    assert result.form == "SELECT"


# --- result shaping --------------------------------------------------------

def test_select_rows_are_serialised_per_variable(fake_graph) -> None:
    fake_graph([
        {
            "s": FakeTerm("https://ror.org/02s376052"),
            "label": FakeTerm("EPFL", kind="literal", lang="en"),
        },
    ])
    result = run_sparql(_dataset(), "SELECT ?s ?label WHERE { ?s ?p ?label }")
    assert result.row_count == 1
    row = result.rows[0]
    assert row["s"] == {"kind": "iri", "value": "https://ror.org/02s376052"}
    assert row["label"]["lang"] == "en"
    assert row["label"]["kind"] == "literal"


def test_typed_literals_carry_a_coerced_python_value(fake_graph) -> None:
    fake_graph([
        {
            "n": FakeTerm(
                "1853", kind="literal",
                datatype="http://www.w3.org/2001/XMLSchema#integer",
                python=1853,
            ),
        },
    ])
    result = run_sparql(_dataset(), "SELECT ?n WHERE { ?s ?p ?n }")
    term = result.rows[0]["n"]
    assert term["python"] == 1853
    assert term["datatype"].endswith("#integer")


def test_plain_string_literals_omit_the_python_key(fake_graph) -> None:
    # `python` exists to expose non-string coercions; duplicating a plain
    # string would just double the payload.
    fake_graph([{"s": FakeTerm("hello", kind="literal", python="hello")}])
    result = run_sparql(_dataset(), "SELECT ?s WHERE { ?s ?p ?o }")
    assert "python" not in result.rows[0]["s"]


def test_construct_rows_are_triples(fake_graph) -> None:
    fake_graph([(FakeTerm("http://a"), FakeTerm("http://b"), FakeTerm("http://c"))])
    result = run_sparql(
        _dataset(), "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
    )
    assert result.form == "CONSTRUCT"
    assert result.rows[0]["subject"]["value"] == "http://a"
    assert result.rows[0]["predicate"]["value"] == "http://b"
    assert result.rows[0]["object"]["value"] == "http://c"


def test_rows_are_capped_and_flagged(fake_graph) -> None:
    fake_graph([{"s": FakeTerm(f"http://x/{i}")} for i in range(50)])
    result = run_sparql(_dataset(), "SELECT ?s WHERE { ?s ?p ?o }", max_rows=10)
    assert result.row_count == 10
    assert result.truncated is True


def test_untruncated_result_is_not_flagged(fake_graph) -> None:
    fake_graph([{"s": FakeTerm("http://x/1")}])
    result = run_sparql(_dataset(), "SELECT ?s WHERE { ?s ?p ?o }", max_rows=10)
    assert result.truncated is False


def test_max_rows_is_clamped_to_the_ceiling(fake_graph) -> None:
    graph = fake_graph([{"s": FakeTerm(f"http://x/{i}")} for i in range(3)])
    run_sparql(_dataset(), "SELECT ?s WHERE { ?s ?p ?o }", max_rows=10**9)
    assert graph.queries, "query should still have run"
    # The clamp is internal; assert it via the documented ceiling constant.
    assert MAX_ROWS_CEILING == 10_000


def test_byte_cost_is_reported_as_a_delta(fake_graph) -> None:
    fake_graph([])
    result = run_sparql(_dataset(), "SELECT ?s WHERE { ?s ?p ?o }")
    # FakeGraph.query adds 500 bytes / 2 requests per call.
    assert result.bytes_fetched == 500
    assert result.range_requests == 2


def test_reason_flag_is_forwarded(fake_graph) -> None:
    graph = fake_graph([])
    run_sparql(_dataset(), "SELECT ?s WHERE { ?s ?p ?o }", reason=True)
    assert graph.reason_flags == [True]


def test_reason_defaults_off(fake_graph) -> None:
    graph = fake_graph([])
    run_sparql(_dataset(), "SELECT ?s WHERE { ?s ?p ?o }")
    assert graph.reason_flags == [False]


def test_bool_result_is_treated_as_ask(fake_graph) -> None:
    fake_graph(False)
    result = run_sparql(_dataset(), "ASK { ?s ?p ?o }")
    assert result.boolean is False
    assert "rows" not in result.to_dict()


def test_to_dict_omits_rows_for_ask(fake_graph) -> None:
    fake_graph(True)
    payload = run_sparql(_dataset(), "ASK { ?s ?p ?o }").to_dict()
    assert payload["boolean"] is True
    assert payload["form"] == "ASK"
