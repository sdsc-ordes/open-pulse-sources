"""Substring-safe indexed selection followed by bounded property hydration.

Rete's SPARQL CONTAINS pushdown verifies its text-index candidates itself and
falls back to a scan when no covering index exists. Its whole-word search CLI
is deliberately not used: it cannot preserve this API's substring matching.
"""
from __future__ import annotations

import re
from typing import Any

_I = "https://w3id.org/rete/infoscience#"
_R = "https://w3id.org/rete/ror#"
_FIELDS = {
    "infoscience_publication": {
        _I + "title": "title", _I + "uuid": "uuid", _I + "dateIssued": "date",
        _I + "doi": "doi", _I + "uri": "url", "http://purl.org/dc/terms/creator": "author",
    },
    "infoscience_person": {
        _I + "title": "name", _I + "uuid": "uuid", _I + "orcid": "orcid",
        _I + "affiliationName": "organization", _I + "uri": "url",
    },
    "infoscience_orgunit": {
        _I + "title": "name", _I + "uuid": "uuid", _I + "parentOrg": "parent", _I + "uri": "url",
    },
    "ror": {
        _R + "name": "name", _R + "countryCode": "country_code", _R + "countryName": "country_name",
        _R + "website": "website", _R + "alias": "alias", _R + "acronym": "acronym",
        _R + "hasParent": "parent", _R + "hasChild": "child",
        "http://www.w3.org/1999/02/22-rdf-syntax-ns#type": "type",
    },
}
_FIELDS["ror_rag"] = _FIELDS["ror"]
_MULTI = {"author", "organization", "website", "alias", "acronym", "parent", "child", "type"}
_ROW_LIMIT = 10000


def query_anchor(query: str) -> str:
    """An implied substring predicate helps Rete retain a selective index seed.

    A common piece of a multi-token needle can make Rete decline its index
    pushdown. A separate longer piece still seeds the full filter. Never replace
    the full filter, tokenize into AND word matches, or cap index candidates.
    """
    query = query.casefold()
    return max(re.findall(r"[^\W_]+", query), key=len, default=query)


def _iri(identifier: str) -> str:
    # These values come from the dataset, not the caller; still validate before
    # embedding them in SPARQL. Reject blank/relative nodes and IRIREF delimiters.
    if not isinstance(identifier, str) or not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", identifier) or re.search(r'[\x00-\x20<>"{}|^`\\]', identifier):
        raise ValueError("Invalid snapshot candidate IRI")
    return f"<{identifier}>"


def _hydrate_query(adapter: str, identifiers: list[str]) -> str:
    fields = _FIELDS[adapter]
    branches = [f"{{ ?id <{predicate}> ?{field} }}" for predicate, field in fields.items()]
    if adapter == "infoscience_publication":
        branches.append(f"{{ ?id <{_I}hasAuthor> ?person . ?person <{_I}title> ?author }}")
    variables = " ".join("?" + field for field in dict.fromkeys(fields.values()))
    return (f"SELECT ?id {variables} WHERE {{ VALUES ?id {{ {' '.join(_iri(i) for i in identifiers)} }} "
            f"{{ {' UNION '.join(branches)} }} }} LIMIT {_ROW_LIMIT + 1}")


async def execute_mapping(registry: Any, source: Any, mapping: Any, args: dict[str, Any], executor: Any) -> list[dict[str, str]]:
    from open_pulse_sources.service.snapshots import render_query

    if mapping.strategy == "template":
        rows = await executor.query(registry, source.path, render_query(mapping, args))
        if mapping.followup_sparql and rows:
            rows.extend(await executor.query(registry, source.path, render_query(mapping, args, mapping.followup_sparql)))
        return rows

    if mapping.adapter not in _FIELDS or not mapping.candidate_sparql:
        raise ValueError("Unsupported snapshot hydration mapping")
    candidates = await executor.query(registry, source.path, render_query(
        mapping, {**args, "query_anchor": query_anchor(args["query"])}, mapping.candidate_sparql,
    ))
    identifiers = list(dict.fromkeys(row["id"] for row in candidates))
    if len(candidates) > args.get("rows", args.get("top_k", 50)):
        raise ValueError("Snapshot candidate result exceeds row limit")
    if not identifiers:
        return []
    rows = await executor.query(registry, source.path, _hydrate_query(mapping.adapter, identifiers))
    if len(rows) > _ROW_LIMIT:
        raise ValueError("Snapshot hydration exceeds row limit")
    # Adapters take scalar fields from their first row and collect repeated
    # fields across rows. Populate that first row without multiplying properties.
    grouped: dict[str, list[dict[str, str]]] = {identifier: [] for identifier in identifiers}
    scalar: dict[str, dict[str, str]] = {identifier: {"id": identifier} for identifier in identifiers}
    for row in rows:
        identifier = row["id"]
        if identifier not in grouped:
            raise ValueError("Unexpected snapshot hydration subject")
        grouped[identifier].append(row)
        for field, value in row.items():
            if field not in _MULTI or (mapping.adapter == "infoscience_orgunit" and field == "parent"):
                scalar[identifier].setdefault(field, value)
    if any(not grouped[identifier] for identifier in identifiers):
        raise ValueError("Snapshot candidate missing from hydration")
    return [row for identifier in identifiers for row in [scalar[identifier], *grouped[identifier]]]
