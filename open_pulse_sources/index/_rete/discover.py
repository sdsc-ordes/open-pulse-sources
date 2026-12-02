"""Seed discovery from remote ``.rete`` citation graphs.

Implements :class:`open_pulse_sources.index._federated.protocols.IndexDiscoverer`.
Every source here emits ``seed_type="doi"``, which the existing OpenAlex and
Zenodo hydrators already consume — so this adds a new *source* of work without
adding a new upstream API client, an API key, or a rate limit to respect.

The graphs are queried in place over HTTP range reads. Measured against
`data.graphplaza.com`, each of these queries costs 0.3-1.1 s and 1.6-5.2 MB
against files of 52-60 GB, because every one binds either a subject or an
object. That selectivity is not incidental — see
:mod:`open_pulse_sources.index._rete.client` for what happens without it.

Sources
-------

``crossref-cites``
    Outbound references: the DOIs each input DOI cites, from the
    ``crossref-citations`` graph. Requires ``doi``.
``crossref-cited-by``
    Inbound citations: the DOIs citing each input DOI, from the
    ``crossref-citations`` graph. Requires ``doi``.
``crossref-by-issn``
    Every DOI published in a journal, by ISSN. Requires ``issn``; optional
    ``year``. The way to pull a venue's back catalogue.
``datacite-references``
    Outbound references from DataCite — the dataset/software side of the
    citation graph. Requires ``doi``.
``datacite-cited-by``
    Which DOIs reference each input DOI, per DataCite. Requires ``doi``.

All sources accept ``limit`` (per input DOI, default 100) and ``dataset`` to
point at a different catalogue entry.

Input DOIs come from ``doi`` (comma-separated or repeated ``--opt doi=``) or
``dois_file`` (one per line, ``#`` comments allowed).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Iterator

from open_pulse_sources.index._federated.protocols import Seed
from open_pulse_sources.index._rete.catalog import load_catalog
from open_pulse_sources.index._rete.client import run_sparql
from open_pulse_sources.index._shared.doi import doi_iri, parse_doi

LOGGER = logging.getLogger(__name__)

DEFAULT_LIMIT = 100

#: Guards against emitting junk as if it were a DOI. DataCite in particular
#: carries double-prefixed IRIs (`https://doi.org/https://doi.org/10.…`) and
#: the occasional non-DOI string in a reference slot.
_DOI_BODY_RE = re.compile(r"^10\.\d{4,9}/\S+$")

CROSSREF_PREFIX = "https://w3id.org/rete/crossref#"
DATACITE_PREFIX = "https://w3id.org/rete/datacite#"


def _normalise_doi(raw: str | None) -> str | None:
    """Canonical ``https://doi.org/<doi>`` form, or ``None`` if it isn't a DOI.

    Strips repeatedly: the remote graphs contain double-prefixed IRIs, so one
    pass through :func:`parse_doi` is not enough.
    """
    if not raw:
        return None
    body = str(raw).strip()
    for _ in range(4):
        stripped = parse_doi(body)
        if not stripped or stripped == body:
            break
        body = stripped
    if not body:
        return None
    body = body.rstrip("/").lower()
    if not _DOI_BODY_RE.match(body):
        return None
    return doi_iri(body)


def _as_list(value: Any) -> list[str]:
    """Accept a scalar, a comma-separated string, or a list of either."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    out: list[str] = []
    for item in items:
        out.extend(part.strip() for part in str(item).split(",") if part.strip())
    return out


def _input_dois(opts: dict[str, Any], source: str) -> list[str]:
    """Collect + canonicalise the DOIs a source was asked to expand from."""
    raw = _as_list(opts.get("doi"))
    dois_file = opts.get("dois_file")
    if dois_file:
        path = Path(str(dois_file)).expanduser()
        if not path.is_file():
            message = f"{source}: dois_file not found: {path}"
            raise ValueError(message)
        for line in path.read_text(encoding="utf-8").splitlines():
            candidate = line.split("#", 1)[0].strip()
            if candidate:
                raw.append(candidate)
    if not raw:
        message = (
            f"{source}: needs at least one DOI — pass --opt doi=10.xxxx/yyy "
            f"(repeatable or comma-separated) or --opt dois_file=path"
        )
        raise ValueError(message)

    seen: dict[str, None] = {}
    for candidate in raw:
        normalised = _normalise_doi(candidate)
        if normalised is None:
            LOGGER.warning("%s: skipping unparseable DOI %r", source, candidate)
            continue
        seen.setdefault(normalised, None)
    if not seen:
        message = f"{source}: no usable DOIs among {len(raw)} input(s)"
        raise ValueError(message)
    return list(seen)


def _limit(opts: dict[str, Any]) -> int:
    try:
        return max(1, int(opts.get("limit", DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return DEFAULT_LIMIT


def _resolve(dataset_key: str, opts: dict[str, Any]) -> Any:
    return load_catalog().get(str(opts.get("dataset") or dataset_key))


def _emit_dois(
    *,
    dataset_key: str,
    opts: dict[str, Any],
    source: str,
    query_for: Any,
    variable: str = "doi",
) -> Iterator[Seed]:
    """Run ``query_for(doi)`` per input DOI and yield deduplicated DOI seeds."""
    dataset = _resolve(dataset_key, opts)
    limit = _limit(opts)
    emitted: set[str] = set()
    for origin in _input_dois(opts, source):
        result = run_sparql(dataset, query_for(origin, limit), max_rows=limit)
        found = 0
        for row in result.rows:
            normalised = _normalise_doi((row.get(variable) or {}).get("value"))
            # Never seed the DOI we started from, and never repeat one.
            if normalised is None or normalised == origin or normalised in emitted:
                continue
            emitted.add(normalised)
            found += 1
            yield Seed(
                id=normalised,
                seed_type="doi",
                source=f"rete:{source}",
                hint={"rete_dataset": dataset.key, "from_doi": origin},
            )
        LOGGER.info(
            "%s: %s -> %d new DOI seed(s) (%.1f MB, %d range requests)",
            source, origin, found,
            (result.bytes_fetched or 0) / 1e6, result.range_requests or 0,
        )
    LOGGER.info("%s: emitted %d DOI seed(s) total", source, len(emitted))


def _from_crossref_cites(**opts: Any) -> Iterator[Seed]:
    def query(origin: str, limit: int) -> str:
        return (
            f"PREFIX cr: <{CROSSREF_PREFIX}>\n"
            f"SELECT ?doi WHERE {{ <{origin}> cr:cites ?doi }} LIMIT {limit}"
        )

    return _emit_dois(
        dataset_key="crossref-citations", opts=opts, source="crossref-cites", query_for=query,
    )


def _from_crossref_cited_by(**opts: Any) -> Iterator[Seed]:
    def query(origin: str, limit: int) -> str:
        # cr:cites runs citing -> cited, so the inbound direction binds the object.
        return (
            f"PREFIX cr: <{CROSSREF_PREFIX}>\n"
            f"SELECT ?doi WHERE {{ ?doi cr:cites <{origin}> }} LIMIT {limit}"
        )

    return _emit_dois(
        dataset_key="crossref-citations", opts=opts, source="crossref-cited-by", query_for=query,
    )


def _from_crossref_by_issn(**opts: Any) -> Iterator[Seed]:
    issns = _as_list(opts.get("issn"))
    if not issns:
        message = "crossref-by-issn: needs --opt issn=0003-9926"
        raise ValueError(message)
    year = opts.get("year")
    dataset = _resolve("crossref", opts)
    limit = _limit(opts)

    emitted: set[str] = set()
    for issn in issns:
        if year:
            # Compared as a string: issuedYear is a plain literal in this graph.
            clause = (
                f'  ?doi cr:issn "{issn}" ; cr:issuedYear ?year .\n'
                f'  FILTER(STR(?year) = "{year}")\n'
            )
        else:
            clause = f'  ?doi cr:issn "{issn}" .\n'
        sparql = (
            f"PREFIX cr: <{CROSSREF_PREFIX}>\n"
            f"SELECT ?doi WHERE {{\n{clause}}} LIMIT {limit}"
        )
        result = run_sparql(dataset, sparql, max_rows=limit)
        found = 0
        for row in result.rows:
            normalised = _normalise_doi((row.get("doi") or {}).get("value"))
            if normalised is None or normalised in emitted:
                continue
            emitted.add(normalised)
            found += 1
            hint: dict[str, Any] = {"rete_dataset": dataset.key, "issn": issn}
            if year:
                hint["year"] = str(year)
            yield Seed(
                id=normalised,
                seed_type="doi",
                source="rete:crossref-by-issn",
                hint=hint,
            )
        LOGGER.info(
            "crossref-by-issn: %s%s -> %d DOI seed(s) (%.1f MB)",
            issn, f" year={year}" if year else "", found,
            (result.bytes_fetched or 0) / 1e6,
        )


def _from_datacite_references(**opts: Any) -> Iterator[Seed]:
    def query(origin: str, limit: int) -> str:
        return (
            f"PREFIX dct: <{DATACITE_PREFIX}>\n"
            f"SELECT ?doi WHERE {{ <{origin}> dct:references ?doi }} LIMIT {limit}"
        )

    return _emit_dois(
        dataset_key="datacite", opts=opts,
        source="datacite-references", query_for=query,
    )


def _from_datacite_cited_by(**opts: Any) -> Iterator[Seed]:
    def query(origin: str, limit: int) -> str:
        return (
            f"PREFIX dct: <{DATACITE_PREFIX}>\n"
            f"SELECT ?doi WHERE {{ <{origin}> dct:isReferencedBy ?doi }} "
            f"LIMIT {limit}"
        )

    return _emit_dois(
        dataset_key="datacite", opts=opts,
        source="datacite-cited-by", query_for=query,
    )


_DISPATCH = {
    "crossref-cites": _from_crossref_cites,
    "crossref-cited-by": _from_crossref_cited_by,
    "crossref-by-issn": _from_crossref_by_issn,
    "datacite-references": _from_datacite_references,
    "datacite-cited-by": _from_datacite_cited_by,
}


class ReteDiscoverer:
    """Discoverer over remote ``.rete`` citation graphs. See module docstring."""

    name = "rete"
    accepted_sources = tuple(_DISPATCH)

    def discover(self, source: str, **opts: Any) -> Iterator[Seed]:
        if source not in _DISPATCH:
            message = (
                f"rete: unknown source {source!r}. "
                f"Accepted: {sorted(self.accepted_sources)}"
            )
            raise ValueError(message)
        return _DISPATCH[source](**opts)


#: Public symbol: registered at import time from `_rete/_federated.py`.
DISCOVERER = ReteDiscoverer()


__all__ = ["DISCOVERER", "ReteDiscoverer"]
