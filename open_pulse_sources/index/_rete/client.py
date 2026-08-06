"""Cached graph handles + guarded SPARQL execution against remote ``.rete`` files.

Two things make this more than a thin wrapper around ``rete_graph.open``:

**Handle caching.** Opening a remote graph reads its header and dictionary —
measured at 2.0 s / 2.6 MB for ROR (30 MB) and 7.3 s / 32.7 MB for ORCID
(17.5 GB). Re-opening per request would dominate latency, so handles are
cached per URL and reused. Handles are read-only and immutable, and the
underlying ``.rete`` files are immutable by design, so a cached handle can
never go stale.

**Cost guards.** A ``.rete`` query is only cheap when it is *selective*.
Measured on ORCID: a ``LIMIT 5`` pattern scan takes 0.9 s, while an unbounded
``COUNT(*)`` takes 439 s and transfers 2.55 GB. Selective queries touch a
handful of blocks; aggregates touch every block and pay for the whole file.
So an unbounded query against a ``query_cost="high"`` dataset is refused
unless the caller explicitly opts in with ``allow_full_scan=True``.

Everything here is synchronous and blocking. Callers on the event loop must
dispatch to a worker thread (the service routes do).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from open_pulse_sources.index._rete.catalog import ReteDataset

logger = logging.getLogger(__name__)

#: How many open graph handles to keep. Each holds a modest byte cache plus
#: the graph's term dictionary, so this is bounded deliberately.
_MAX_CACHED_GRAPHS = 8

#: Hard ceiling on rows returned in one response, regardless of what the
#: caller asks for. Mirrors the spirit of ``_MAX_INGEST_BATCH`` in api_models.
MAX_ROWS_CEILING = 10_000

#: Default row cap when the caller does not specify one.
DEFAULT_MAX_ROWS = 1_000

#: Query forms this surface will execute. ``.rete`` files are immutable, so
#: SPARQL Update has nothing to act on — but rejecting it explicitly keeps a
#: mangled request from reaching the engine at all.
_READ_FORMS = ("SELECT", "ASK", "CONSTRUCT", "DESCRIBE")

_COMMENT_RE = re.compile(r"#[^\n]*")
_PROLOGUE_RE = re.compile(
    r"^\s*(?:(?:PREFIX\s+[^\s:]*:\s*<[^>]*>)|(?:BASE\s*<[^>]*>))\s*",
    re.IGNORECASE,
)
_STRING_RE = re.compile(r'"""(?:.|\n)*?"""|\'\'\'(?:.|\n)*?\'\'\'|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
_IRI_RE = re.compile(r"<[^>]*>")
_LIMIT_RE = re.compile(r"\bLIMIT\s+\d+", re.IGNORECASE)


class UnsupportedQueryFormError(ValueError):
    """The query is not a SELECT / ASK / CONSTRUCT / DESCRIBE."""


class QueryTooCostlyError(RuntimeError):
    """An unbounded query was aimed at a dataset where that means a full scan.

    Carries the guidance the caller needs to fix it, not just a refusal.
    """

    def __init__(self, dataset: ReteDataset) -> None:
        self.dataset = dataset
        size_gb = (dataset.size_bytes or 0) / 1_000_000_000
        super().__init__(
            f"{dataset.key!r} is a {size_gb:.1f} GB remote graph "
            f"(query_cost={dataset.query_cost}); an unbounded query would scan "
            f"the whole file over HTTP. Add a LIMIT, make the pattern more "
            f"selective, or set allow_full_scan=true to accept the cost.",
        )


def _strip_literals(sparql: str) -> str:
    """Blank out comments, quoted strings and IRIs so keyword scans are safe.

    Order matters: strings first (a ``#`` or ``<`` inside a literal must not be
    read as syntax), then IRIs (which can legally contain ``#``), then comments.
    """
    without_strings = _STRING_RE.sub('""', sparql)
    without_iris = _IRI_RE.sub("<>", without_strings)
    return _COMMENT_RE.sub("", without_iris)


def query_form(sparql: str) -> str:
    """The query's form keyword, uppercased, or ``""`` if unrecognised."""
    body = _strip_literals(sparql).strip()
    # Peel PREFIX / BASE declarations off the front until a form keyword shows.
    while True:
        trimmed = _PROLOGUE_RE.sub("", body, count=1)
        if trimmed == body:
            break
        body = trimmed
    match = re.match(r"\s*([A-Za-z]+)", body)
    return match.group(1).upper() if match else ""


def has_limit(sparql: str) -> bool:
    """Whether the query carries an explicit ``LIMIT n``."""
    return bool(_LIMIT_RE.search(_strip_literals(sparql)))


def _term_to_dict(term: Any) -> dict[str, Any]:
    """JSON-safe rendering of a ``rete_graph.Term``.

    Keeps the raw ``value`` (so IRIs round-trip into follow-up queries) and adds
    ``python`` — the XSD-coerced value — for typed literals, which is what
    callers actually want to sort or sum on.
    """
    out: dict[str, Any] = {
        "kind": getattr(term, "kind", None),
        "value": getattr(term, "value", None),
    }
    datatype = getattr(term, "datatype", None)
    if datatype:
        out["datatype"] = datatype
    lang = getattr(term, "lang", None)
    if lang:
        out["lang"] = lang
    if out["kind"] == "literal":
        try:
            coerced = term.to_python()
        except Exception:  # noqa: BLE001 — a bad literal must not fail the row
            coerced = None
        if coerced is not None and not isinstance(coerced, str):
            out["python"] = coerced
    return out


@dataclass
class ReteQueryResult:
    """Outcome of one SPARQL execution, with the byte cost it incurred."""

    dataset: str
    form: str
    rows: list[Any] = field(default_factory=list)
    boolean: bool | None = None
    row_count: int = 0
    truncated: bool = False
    elapsed_seconds: float = 0.0
    bytes_fetched: int | None = None
    range_requests: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "dataset": self.dataset,
            "form": self.form,
            "row_count": self.row_count,
            "truncated": self.truncated,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
        }
        if self.boolean is not None:
            out["boolean"] = self.boolean
        else:
            out["rows"] = self.rows
        if self.bytes_fetched is not None:
            out["bytes_fetched"] = self.bytes_fetched
        if self.range_requests is not None:
            out["range_requests"] = self.range_requests
        return out


_graph_lock = threading.Lock()
_graphs: OrderedDict[str, Any] = OrderedDict()


def open_graph(dataset: ReteDataset) -> Any:
    """Return a cached handle for ``dataset``, opening it on first use."""
    with _graph_lock:
        cached = _graphs.get(dataset.url)
        if cached is not None:
            _graphs.move_to_end(dataset.url)
            return cached

    # Opened outside the lock: a cold ORCID open takes ~7 s and must not block
    # every other dataset's requests. A concurrent duplicate open is possible
    # and harmless — last writer wins, the loser is garbage collected.
    import rete_graph  # noqa: PLC0415 — heavy optional dep, imported on use

    started = time.monotonic()
    graph = rete_graph.open(dataset.url)
    logger.info(
        "rete: opened %s (%s) in %.2fs",
        dataset.key, dataset.url, time.monotonic() - started,
    )

    with _graph_lock:
        _graphs[dataset.url] = graph
        _graphs.move_to_end(dataset.url)
        while len(_graphs) > _MAX_CACHED_GRAPHS:
            evicted, _ = _graphs.popitem(last=False)
            logger.debug("rete: evicted cached graph %s", evicted)
    return graph


def clear_graph_cache() -> int:
    """Drop every cached handle. Returns how many were dropped."""
    with _graph_lock:
        count = len(_graphs)
        _graphs.clear()
    return count


def _graph_stats(graph: Any) -> tuple[int | None, int | None]:
    try:
        stats = graph.stats() or {}
    except Exception:  # noqa: BLE001 — stats are diagnostics, never fatal
        return (None, None)
    return (stats.get("bytes"), stats.get("requests"))


def run_sparql(
    dataset: ReteDataset,
    sparql: str,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    allow_full_scan: bool = False,
    reason: bool = False,
) -> ReteQueryResult:
    """Execute ``sparql`` against ``dataset`` and return capped results.

    Raises :class:`UnsupportedQueryFormError` for non-read queries and
    :class:`QueryTooCostlyError` when an unbounded query targets a ``high``
    cost dataset without ``allow_full_scan``.

    ``max_rows`` caps the *response*, not the work: the engine has already
    evaluated the query by the time rows are truncated. Use ``LIMIT`` in the
    query itself to bound the work.
    """
    form = query_form(sparql)
    if form not in _READ_FORMS:
        message = (
            f"unsupported query form {form or '(unrecognised)'!r}; "
            f"expected one of {', '.join(_READ_FORMS)}"
        )
        raise UnsupportedQueryFormError(message)

    # ASK short-circuits on the first match, so it is cheap even unbounded.
    if (
        dataset.query_cost == "high"
        and form != "ASK"
        and not has_limit(sparql)
        and not allow_full_scan
    ):
        raise QueryTooCostlyError(dataset)

    effective_cap = max(1, min(max_rows, MAX_ROWS_CEILING))
    graph = open_graph(dataset)

    bytes_before, requests_before = _graph_stats(graph)
    started = time.monotonic()
    raw = graph.query(sparql, reason=True) if reason else graph.query(sparql)
    elapsed = time.monotonic() - started
    bytes_after, requests_after = _graph_stats(graph)

    result = ReteQueryResult(dataset=dataset.key, form=form, elapsed_seconds=elapsed)
    if bytes_after is not None and bytes_before is not None:
        result.bytes_fetched = max(0, bytes_after - bytes_before)
    if requests_after is not None and requests_before is not None:
        result.range_requests = max(0, requests_after - requests_before)

    if form == "ASK" or isinstance(raw, bool):
        result.boolean = bool(raw)
        result.row_count = 1
        return result

    rows = list(raw or [])
    result.truncated = len(rows) > effective_cap
    kept = rows[:effective_cap]
    if form in ("CONSTRUCT", "DESCRIBE"):
        result.rows = [
            {
                "subject": _term_to_dict(triple[0]),
                "predicate": _term_to_dict(triple[1]),
                "object": _term_to_dict(triple[2]),
            }
            for triple in kept
        ]
    else:
        result.rows = [
            {name: _term_to_dict(term) for name, term in row.items()} for row in kept
        ]
    result.row_count = len(result.rows)
    return result


def describe_dataset(dataset: ReteDataset, *, include_examples: bool = True) -> dict[str, Any]:
    """Live header + embedded Dataset Card for ``dataset``.

    Reads only the file's header region, so this is cheap even for a 17.5 GB
    graph. Card richness varies: ROR, Zenodo and Infoscience ship full cards
    (predicates, classes, vocabularies, starter queries) while ORCID, Crossref
    and the EPFL Graph ship thin ones — hence ``has_card`` in the catalog.
    """
    graph = open_graph(dataset)
    out: dict[str, Any] = {"key": dataset.key, "url": dataset.url}

    try:
        out["info"] = graph.info()
    except Exception as exc:  # noqa: BLE001
        out["info_error"] = str(exc)

    try:
        card = graph.card() or {}
    except Exception as exc:  # noqa: BLE001
        card = {}
        out["card_error"] = str(exc)

    if card:
        # Predicate/class lists can run to hundreds of entries; the head is
        # what makes a graph explorable, the tail is noise over the wire.
        out["card"] = {
            "title": card.get("title"),
            "description": card.get("description"),
            "source": card.get("source"),
            "license": card.get("license"),
            "triple_count": card.get("triple_count"),
            "term_count": card.get("term_count"),
            "vocabularies": card.get("vocabularies"),
            "languages": card.get("languages"),
            "predicates": (card.get("predicates") or [])[:40],
            "classes": (card.get("classes") or [])[:40],
        }

    if include_examples:
        try:
            examples = graph.examples() or []
        except Exception as exc:  # noqa: BLE001
            out["examples_error"] = str(exc)
        else:
            out["examples"] = [
                {
                    "title": example.get("title"),
                    "question": example.get("question"),
                    "sparql": example.get("sparql"),
                }
                for example in examples
            ]

    bytes_fetched, requests = _graph_stats(graph)
    if bytes_fetched is not None:
        out["bytes_fetched_total"] = bytes_fetched
    if requests is not None:
        out["range_requests_total"] = requests
    return out
