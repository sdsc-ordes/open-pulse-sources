"""Source candidate normalization copied independently from GME source tools.

No ontology mapping or extraction context is involved.
"""

from __future__ import annotations

from typing import Any

from open_pulse_sources.common.canonicalization.string_utils import normalize_string

MAX_LIST_ITEMS = 20


def _coerce_string_list(value: Any, *, max_items: int = MAX_LIST_ITEMS) -> list[str]:
    if not isinstance(value, list):
        return []
    output: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        normalized = item.strip()
        if not normalized:
            continue
        output.append(normalized)
        if len(output) >= max_items:
            break
    return output


def shape_organization_profile(
    org_name: str,
    organization: dict[str, Any],
) -> dict[str, Any]:
    login = organization.get("login")
    if not isinstance(login, str) or not login.strip():
        login = org_name

    html_url = organization.get("html_url")
    if not isinstance(html_url, str) or not html_url.strip():
        html_url = f"https://github.com/{login}"

    return {
        "login": login,
        "name": organization.get("name"),
        "description": organization.get("description"),
        "html_url": html_url,
        "type": organization.get("type"),
        "followers": organization.get("followers"),
        "public_repos": organization.get("public_repos"),
        "location": organization.get("location"),
        "blog": organization.get("blog"),
        "email": organization.get("email"),
        "company": organization.get("company"),
        "created_at": organization.get("created_at"),
        "updated_at": organization.get("updated_at"),
        "public_members": _coerce_string_list(organization.get("public_members")),
        "repositories": _coerce_string_list(organization.get("repositories")),
        "teams": _coerce_string_list(organization.get("teams")),
    }


MAX_QUERY_EXPANSIONS_PER_PROVIDER = 3
MAX_PROVIDER_CANDIDATES = 12
MAX_LINKED_CANDIDATES = 10
ORGANIZATION_NAME_EQUIVALENCE_TOKENS: dict[str, str] = {
    "centre": "center",
    "centres": "centers",
}


def _normalize_org_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = normalize_string(value)
    if not normalized:
        return None
    normalized_tokens = [
        ORGANIZATION_NAME_EQUIVALENCE_TOKENS.get(token, token)
        for token in normalized.split()
    ]
    canonical_name = " ".join(normalized_tokens)
    return canonical_name or None


def _dedupe_candidates(
    candidates: list[dict[str, Any]],
    *,
    key_fields: tuple[str, ...],
) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        marker = ""
        for field in key_fields:
            value = candidate.get(field)
            if isinstance(value, str) and value:
                marker = f"{field}:{value}"
                break
        if not marker:
            name_key = _normalize_org_name(candidate.get("name")) or repr(
                sorted(candidate.items()),
            )
            marker = f"name:{name_key}"
        if marker in seen:
            continue
        seen.add(marker)
        deduped.append(candidate)
    return deduped


def _candidate_query_seeds(
    candidate: dict[str, Any], *, include_aliases: bool,
) -> list[str]:
    seeds: list[str] = []
    for key in ("name", "acronym", "parentOrganization"):
        value = candidate.get(key)
        if isinstance(value, str) and value:
            seeds.append(value)
    if include_aliases:
        aliases = candidate.get("aliases")
        if isinstance(aliases, list):
            seeds.extend(alias for alias in aliases if isinstance(alias, str) and alias)
        acronyms = candidate.get("acronyms")
        if isinstance(acronyms, list):
            seeds.extend(
                acronym for acronym in acronyms if isinstance(acronym, str) and acronym
            )
    return seeds


def _linked_candidates(
    ror_candidates: list[dict[str, Any]],
    infoscience_candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    linked: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for ror_candidate in ror_candidates:
        ror_name = ror_candidate.get("name")
        ror_name_key = _normalize_org_name(ror_name)
        ror_id = ror_candidate.get("id")
        if not isinstance(ror_name_key, str):
            continue
        for infoscience_candidate in infoscience_candidates:
            infoscience_name = infoscience_candidate.get("name")
            infoscience_name_key = _normalize_org_name(infoscience_name)
            infoscience_id = infoscience_candidate.get("infoscienceOrgUnitIdentifier")
            if not isinstance(infoscience_name_key, str):
                continue
            if ror_name_key != infoscience_name_key:
                continue
            if not isinstance(ror_id, str) or not isinstance(infoscience_id, str):
                continue
            pair_key = (ror_id, infoscience_id)
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            linked.append(
                {
                    "match_reason": "normalized_name_match",
                    "normalized_name": ror_name_key,
                    "ror_id": ror_id,
                    "ror_name": ror_name,
                    "infoscience_orgunit_identifier": infoscience_id,
                    "infoscience_name": infoscience_name,
                },
            )
    return linked


def search_organization_identity(
    query: str, ror_provider, infoscience_provider,
) -> dict[str, Any]:
    """Search both ROR and Infoscience and return candidate sets plus linked matches."""

    normalized_query = query.strip()
    if not normalized_query:
        return {
            "query": "",
            "ror_candidates": [],
            "infoscience_candidates": [],
            "linked_candidates": [],
            "expanded_queries": {
                "ror": [],
                "infoscience": [],
            },
        }

    ror_candidates = list(ror_provider.search_organizations(normalized_query))
    infoscience_candidates = list(infoscience_provider.search_orgunit(normalized_query))

    expanded_ror_queries: list[str] = []
    expanded_infoscience_queries: list[str] = []

    for ror_candidate in ror_candidates[:MAX_QUERY_EXPANSIONS_PER_PROVIDER]:
        for seed in _candidate_query_seeds(ror_candidate, include_aliases=True):
            if seed == normalized_query or seed in expanded_infoscience_queries:
                continue
            expanded_infoscience_queries.append(seed)
            infoscience_candidates.extend(infoscience_provider.search_orgunit(seed))
            if len(expanded_infoscience_queries) >= MAX_QUERY_EXPANSIONS_PER_PROVIDER:
                break
        if len(expanded_infoscience_queries) >= MAX_QUERY_EXPANSIONS_PER_PROVIDER:
            break

    for infoscience_candidate in infoscience_candidates[
        :MAX_QUERY_EXPANSIONS_PER_PROVIDER
    ]:
        for seed in _candidate_query_seeds(
            infoscience_candidate, include_aliases=False,
        ):
            if seed == normalized_query or seed in expanded_ror_queries:
                continue
            expanded_ror_queries.append(seed)
            ror_candidates.extend(ror_provider.search_organizations(seed))
            if len(expanded_ror_queries) >= MAX_QUERY_EXPANSIONS_PER_PROVIDER:
                break
        if len(expanded_ror_queries) >= MAX_QUERY_EXPANSIONS_PER_PROVIDER:
            break

    deduped_ror = _dedupe_candidates(ror_candidates, key_fields=("id",))
    deduped_infoscience = _dedupe_candidates(
        infoscience_candidates,
        key_fields=("infoscienceOrgUnitIdentifier", "id"),
    )
    linked = _linked_candidates(deduped_ror, deduped_infoscience)

    return {
        "query": normalized_query,
        "ror_candidates": deduped_ror[:MAX_PROVIDER_CANDIDATES],
        "infoscience_candidates": deduped_infoscience[:MAX_PROVIDER_CANDIDATES],
        "linked_candidates": linked[:MAX_LINKED_CANDIDATES],
        "expanded_queries": {
            "ror": expanded_ror_queries,
            "infoscience": expanded_infoscience_queries,
        },
    }
