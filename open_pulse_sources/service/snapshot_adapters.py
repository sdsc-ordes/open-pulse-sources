"""Normalize Rete vocabulary rows to existing provider response contracts."""
from __future__ import annotations

from collections import defaultdict
from typing import Any


def values(rows: list[dict[str, str]], key: str) -> list[str]:
    return list(dict.fromkeys(row[key] for row in rows if row.get(key)))


def adapt_rows(adapter: str, rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    if adapter == "orcid_triples":
        return adapt_rows("orcid", orcid_triples(rows))
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        grouped[row["id"]].append(row)
    result = []
    for identifier, records in grouped.items():
        row = records[0]
        if adapter in {"ror", "ror_rag"}:
            types = [item.rsplit("#", 1)[-1] for item in values(records, "type") if not item.endswith("#Organization")]
            record = {
                "id": identifier, "ror_id": identifier, "name": row.get("name"),
                "names": [{"value": row["name"], "types": ["ror_display"]}] if row.get("name") else [],
                "country": {"country_code": row.get("country_code"), "country_name": row.get("country_name")},
                "country_code": row.get("country_code"), "types": types,
                "links": values(records, "website"), "aliases": values(records, "alias"), "acronyms": values(records, "acronym"),
                "relationships": [{"type": kind, "id": iri} for field, kind in (("parent", "Parent"), ("child", "Child")) for iri in values(records, field)],
            }
            if adapter == "ror_rag":
                record["scope_mode"] = "worldwide"
                record["snippet"] = row.get("name", "")
        elif adapter in {"orcid", "orcid_search"}:
            orcid_id = identifier.removeprefix("https://orcid.org/")
            if adapter == "orcid_search":
                record = {"orcid_id": orcid_id, "given_names": row.get("given"), "family_names": row.get("family"), "credit_name": row.get("name"), "other_names": [], "institution_names": values(records, "organization"), "emails": []}
            else:
                record = {"orcid_id": orcid_id, "name": row.get("name") or " ".join(filter(None, (row.get("given"), row.get("family")))), "employment": [], "education": [], "affiliations": values(records, "organization")}
                seen = set()
                for item in records:
                    if not item.get("organization") or item.get("affiliation") in seen:
                        continue
                    seen.add(item.get("affiliation"))
                    kind = item.get("affiliation_type", "").rsplit("#", 1)[-1].lower()
                    if kind in {"employment", "education"}:
                        record[kind].append({"organization": item["organization"], "department": item.get("department"), "role": item.get("role"), "start_date": item.get("start_year"), "end_date": item.get("end_year")})
        elif adapter == "infoscience_person":
            record = {"infosciencePersonIdentifier": row.get("uuid"), "name": row.get("name"), "orcid": row.get("orcid"), "affiliations": values(records, "organization"), "profileUrl": row.get("url", identifier)}
        elif adapter == "infoscience_orgunit":
            record = {"infoscienceOrgUnitIdentifier": row.get("uuid"), "name": row.get("name"), "parentOrganization": row.get("parent"), "url": row.get("url", identifier)}
        elif adapter == "infoscience_publication":
            record = {"infosciencePublicationIdentifier": row.get("uuid"), "title": row.get("title"), "authors": values(records, "author"), "publicationDate": row.get("date"), "doi": row.get("doi"), "url": row.get("url", identifier)}
        else:
            raise ValueError("Unknown snapshot response adapter")
        result.append(record)
    return result


def orcid_triples(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Flatten direct person and reverse-affiliation reads without a giant join."""
    vocab = "https://w3id.org/rete/orcid#"
    fields = {vocab + source: target for source, target in (("givenNames", "given"), ("familyName", "family"), ("organizationName", "organization"), ("roleTitle", "role"), ("startYear", "start_year"), ("endYear", "end_year"))}
    fields["http://www.w3.org/2000/01/rdf-schema#label"] = "name"
    fields["http://www.w3.org/1999/02/22-rdf-syntax-ns#type"] = "affiliation_type"
    people: dict[str, dict[str, str]] = {}
    affiliations: dict[tuple[str, str], dict[str, str]] = {}
    for row in rows:
        person = people.setdefault(row["id"], {"id": row["id"]})
        affiliation = row.get("affiliation")
        target = affiliations.setdefault((row["id"], affiliation), {"affiliation": affiliation}) if affiliation else person
        field = fields.get(row["p"])
        if field:
            target[field] = row["o"]
    return [{**person, **affiliation} for identifier, person in people.items() for affiliation in ([data for (owner, _), data in affiliations.items() if owner == identifier] or [{}])]
