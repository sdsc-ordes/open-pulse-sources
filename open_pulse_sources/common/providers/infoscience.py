"""
Independent Infoscience source-query client, copied from GME

Provides async functions to query EPFL's Infoscience repository (DSpace 7.6)
for publications, authors, labs, and organizational units.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

from open_pulse_sources.common.providers.infoscience_models import (
    InfoscienceAuthor,
    InfoscienceOrgUnit,
    InfosciencePublication,
    InfoscienceSearchResult,
)

logger = logging.getLogger(__name__)

# Configuration
INFOSCIENCE_BASE_URL = "https://infoscience.epfl.ch/server/api"
DEFAULT_MAX_RESULTS = 10
REQUEST_TIMEOUT = 30

# Authentication token (optional, for protected endpoints)
INFOSCIENCE_TOKEN = os.getenv("INFOSCIENCE_TOKEN")


async def _make_api_request(
    endpoint: str,
    params: dict[str, Any] | None = None,
    timeout: int = REQUEST_TIMEOUT,
    use_auth: bool = False,
) -> dict[str, Any]:
    """
    Make an async HTTP request to the Infoscience API.

    Args:
        endpoint: API endpoint path (relative to base URL)
        params: Query parameters
        timeout: Request timeout in seconds
        use_auth: Whether to include authentication token if available

    Returns:
        JSON response as a dictionary. Transport and malformed-response errors
        raise a sanitized exception so callers can distinguish outages from
        successful searches with no matches.
    """
    url = f"{INFOSCIENCE_BASE_URL}{endpoint}"

    # Prepare headers
    headers = {}
    if use_auth and INFOSCIENCE_TOKEN:
        headers["Authorization"] = f"Bearer {INFOSCIENCE_TOKEN}"
        logger.debug("Using authentication token for request")

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            logger.debug(f"Making API request to {url} with params {params}")
            response = await client.get(url, params=params, headers=headers)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError):
        raise RuntimeError("Infoscience source lookup failed") from None
    if not isinstance(payload, dict):
        raise RuntimeError("Infoscience source lookup failed")
    return payload


def _parse_metadata(metadata: dict[str, Any], field: str) -> str | None:
    """
    Extract a single metadata field value from DSpace metadata structure.

    Args:
        metadata: Metadata dictionary
        field: Field name (e.g., 'dc.title')

    Returns:
        First value of the field or None
    """
    values = metadata.get(field, [])
    if values and isinstance(values, list) and len(values) > 0:
        return values[0].get("value")
    return None


def _parse_metadata_list(metadata: dict[str, Any], field: str) -> list[str]:
    """
    Extract multiple metadata field values from DSpace metadata structure.

    Args:
        metadata: Metadata dictionary
        field: Field name (e.g., 'dc.contributor.author')

    Returns:
        List of values
    """
    values = metadata.get(field, [])
    if isinstance(values, list):
        return [v.get("value") for v in values if v.get("value")]
    return []


def _parse_metadata_list_with_authority(
    metadata: dict[str, Any],
    field: str,
) -> list[tuple[str, str | None]]:
    """Extract metadata values paired with their DSpace `authority` UUIDs.

    DSpace stores authority-controlled fields as ``[{"value": ..., "authority": ...}, ...]``.
    For ``dc.contributor.author``, the ``authority`` is the Infoscience person UUID
    when the author is EPFL-affiliated (and ``None``/empty for external authors).

    Returns:
        List of ``(value, authority_or_none)`` tuples in the original order. Skips
        entries whose ``value`` is missing or empty.
    """
    values = metadata.get(field, [])
    out: list[tuple[str, str | None]] = []
    if not isinstance(values, list):
        return out
    for item in values:
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        if not isinstance(value, str) or not value:
            continue
        authority = item.get("authority")
        # DSpace uses confidence=-1 to mean "not authority-controlled"; treat
        # any non-string or empty authority as None to keep the contract simple.
        if not isinstance(authority, str) or not authority.strip():
            authority = None
        out.append((value, authority))
    return out


def _parse_publication(item: dict[str, Any]) -> InfosciencePublication:
    """
    Parse a DSpace item into an InfosciencePublication model.

    Args:
        item: DSpace item dictionary

    Returns:
        InfosciencePublication instance
    """
    metadata = item.get("metadata", {})
    uuid = item.get("uuid")
    handle = item.get("handle")

    # Build URL - use normalized format
    url = None
    if uuid:
        # Use normalized entity URL format
        url = f"https://infoscience.epfl.ch/entities/publication/{uuid}"
    elif handle:
        url = f"https://infoscience.epfl.ch/record/{handle}"

    # Extract repository URL from relations or identifiers
    repository_url = None
    relations = _parse_metadata_list(metadata, "dc.relation.uri")
    for rel in relations:
        if "github.com" in rel.lower() or "gitlab" in rel.lower():
            repository_url = rel
            break

    author_pairs = _parse_metadata_list_with_authority(
        metadata, "dc.contributor.author",
    )
    author_names = [name for name, _ in author_pairs]
    author_authorities = [authority for _, authority in author_pairs]

    return InfosciencePublication(
        uuid=uuid,
        title=_parse_metadata(metadata, "dc.title") or "Untitled",
        authors=author_names,
        author_authorities=author_authorities,
        abstract=_parse_metadata(metadata, "dc.description.abstract"),
        doi=_parse_metadata(metadata, "dc.identifier.doi"),
        publication_date=_parse_metadata(metadata, "dc.date.issued"),
        publication_type=_parse_metadata(metadata, "dc.type"),
        url=url,
        repository_url=repository_url,
        lab=_parse_metadata(metadata, "dc.contributor.affiliation"),
        subjects=_parse_metadata_list(metadata, "dc.subject"),
    )


def _parse_author(item: dict[str, Any]) -> InfoscienceAuthor | None:
    """
    Parse a DSpace person entity into an InfoscienceAuthor model.

    Args:
        item: DSpace person item dictionary

    Returns:
        InfoscienceAuthor instance or None if parsing fails
    """
    metadata = item.get("metadata", {})
    uuid = item.get("uuid")
    handle = item.get("handle")

    # Get name - person entities typically use eperson.firstname + eperson.lastname
    # or dc.title for the full name
    name = _parse_metadata(metadata, "dc.title")
    if not name:
        # Try combining first and last name
        first_name = _parse_metadata(metadata, "eperson.firstname")
        last_name = _parse_metadata(metadata, "eperson.lastname")
        if first_name and last_name:
            name = f"{first_name} {last_name}"
        elif first_name:
            name = first_name
        elif last_name:
            name = last_name

    if not name:
        logger.warning(f"Could not extract name from person item with UUID {uuid}")
        return None

    # Build URL - use normalized format
    url = None
    if uuid:
        # Use normalized entity URL format
        url = f"https://infoscience.epfl.ch/entities/person/{uuid}"
    elif handle:
        url = f"https://infoscience.epfl.ch/record/{handle}"

    # Extract email, ORCID, and affiliation
    email = _parse_metadata(metadata, "eperson.email")
    orcid = _parse_metadata(metadata, "person.identifier.orcid")
    affiliation = _parse_metadata(metadata, "person.affiliation.name")

    # Log what we found for debugging
    logger.debug(
        f"Parsed author '{name}' - UUID: {uuid}, Email: {email}, ORCID: {orcid}, Affiliation: {affiliation}",
    )

    return InfoscienceAuthor(
        uuid=uuid,
        name=name,
        email=email,
        orcid=orcid,
        affiliation=affiliation,
        profile_url=url,  # Fixed: use profile_url instead of url
    )


def _parse_lab(item: dict[str, Any]) -> InfoscienceOrgUnit | None:
    """
    Parse a DSpace organizational unit entity into an InfoscienceOrgUnit model.

    Args:
        item: DSpace orgunit item dictionary

    Returns:
        InfoscienceOrgUnit instance or None if parsing fails
    """
    metadata = item.get("metadata", {})
    uuid = item.get("uuid")
    handle = item.get("handle")

    # Get name - orgunit entities typically use dc.title or organization.legalName
    name = _parse_metadata(metadata, "dc.title")
    if not name:
        name = _parse_metadata(metadata, "organization.legalName")
    if not name:
        name = _parse_metadata(metadata, "organization.name")

    if not name:
        logger.warning(f"Could not extract name from orgunit item with UUID {uuid}")
        return None

    # Build URL - use normalized format
    url = None
    if uuid:
        # Use normalized entity URL format
        url = f"https://infoscience.epfl.ch/entities/orgunit/{uuid}"
    elif handle:
        url = f"https://infoscience.epfl.ch/record/{handle}"

    return InfoscienceOrgUnit(
        uuid=uuid,
        name=name,
        description=_parse_metadata(metadata, "dc.description")
        or _parse_metadata(metadata, "dc.description.abstract"),
        url=url,
        parent_organization=_parse_metadata(
            metadata,
            "organization.parentOrganization",
        ),
    )


async def search_publications(
    query: str,
    max_results: int = DEFAULT_MAX_RESULTS,
    search_field: str | None = None,
) -> InfoscienceSearchResult:
    """
    Search for publications in Infoscience.

    Args:
        query: Search query (can be title, DOI, keywords, etc.)
        max_results: Maximum number of results to return
        search_field: Specific field to search (e.g., 'dc.title', 'dc.identifier.doi')
                     If None, performs a general search

    Returns:
        InfoscienceSearchResult with publications
    """
    # Build query string based on field
    if search_field:
        query_str = f"{search_field}:{query}"
    else:
        # General search - try multiple fields
        query_str = query

    params = {
        "query": query_str,
        "size": max_results,
        "configuration": "researchoutputs",
    }

    response = await _make_api_request("/discover/search/objects", params=params)

    if not response:
        logger.warning(f"No response from publication search for query: {query}")
        return InfoscienceSearchResult(
            total_results=0,
            page=1,
            results_per_page=max_results,
        )

    # Parse response
    search_result = response.get("_embedded", {}).get("searchResult", {})
    page_info = search_result.get("page", {})
    total_results = page_info.get("totalElements", 0)

    # Parse publications
    publications = []
    objects = search_result.get("_embedded", {}).get("objects", [])

    for obj in objects:
        try:
            item = obj.get("_embedded", {}).get("indexableObject", {})
            if item:
                pub = _parse_publication(item)
                publications.append(pub)
        except Exception as e:
            logger.warning(f"Error parsing publication item: {e}")
            continue

    logger.info(f"Found {len(publications)} publications for query: {query}")

    return InfoscienceSearchResult(
        total_results=total_results,
        page=1,
        results_per_page=max_results,
        publications=publications,
    )


async def search_authors(
    name: str,
    max_results: int = DEFAULT_MAX_RESULTS,
) -> InfoscienceSearchResult:
    """
    Search for authors/researchers in Infoscience.

    Uses the /discover/search/objects endpoint with configuration=person
    to search the person index directly, just like the web UI.

    Args:
        name: Author name to search for
        max_results: Maximum number of results to return

    Returns:
        InfoscienceSearchResult with authors
    """
    authors = []
    total_results = 0

    # First, try searching the person configuration (like the web UI)
    logger.info(f"Searching for person profiles: {name}")
    person_params = {
        "query": name,
        "size": max_results,
        "configuration": "person",
    }

    person_response = await _make_api_request(
        "/discover/search/objects",
        params=person_params,
    )

    if person_response:
        search_result = person_response.get("_embedded", {}).get("searchResult", {})
        page_info = search_result.get("page", {})
        total_results = page_info.get("totalElements", 0)

        if total_results > 0:
            logger.info(f"Found {total_results} person profiles for: {name}")
            objects = search_result.get("_embedded", {}).get("objects", [])

            for obj in objects:
                try:
                    item = obj.get("_embedded", {}).get("indexableObject", {})
                    if item:
                        author = _parse_author(item)
                        if author:
                            authors.append(author)
                except Exception as e:
                    logger.warning(f"Error parsing person item: {e}")
                    continue

            logger.info(f"Found {len(authors)} authors for name: {name}")
            return InfoscienceSearchResult(
                total_results=total_results,
                page=1,
                results_per_page=max_results,
                authors=authors,
            )

    # Fallback: Search publications by author name and extract authors
    logger.info(f"No person profiles found, searching publications by author: {name}")
    pub_params = {
        "query": f"dc.contributor.author:{name}",
        "size": max_results,
        "configuration": "researchoutputs",
    }

    pub_response = await _make_api_request(
        "/discover/search/objects",
        params=pub_params,
    )

    if pub_response:
        search_result = pub_response.get("_embedded", {}).get("searchResult", {})
        page_info = search_result.get("page", {})
        total_results = page_info.get("totalElements", 0)

        # Extract unique authors from publications
        author_names = set()
        objects = search_result.get("_embedded", {}).get("objects", [])

        for obj in objects:
            try:
                item = obj.get("_embedded", {}).get("indexableObject", {})
                metadata = item.get("metadata", {})
                pub_authors = _parse_metadata_list(metadata, "dc.contributor.author")

                # Find authors matching the search name
                for author_name in pub_authors:
                    if (
                        name.lower() in author_name.lower()
                        and author_name not in author_names
                    ):
                        author_names.add(author_name)
                        authors.append(
                            InfoscienceAuthor(
                                name=author_name,
                            ),
                        )
            except Exception as e:
                logger.warning(f"Error extracting authors from publication: {e}")
                continue

    logger.info(f"Found {len(authors)} authors for name: {name}")

    return InfoscienceSearchResult(
        total_results=total_results,
        page=1,
        results_per_page=max_results,
        authors=authors,
    )


async def search_labs(
    name: str,
    max_results: int = DEFAULT_MAX_RESULTS,
) -> InfoscienceSearchResult:
    """
    Search for labs and organizational units in Infoscience.

    First tries searching with configuration=orgunit (like the web UI for organizational units),
    then falls back to searching publications and extracting lab information from metadata.

    Args:
        name: Lab or organization name to search for
        max_results: Maximum number of results to return

    Returns:
        InfoscienceSearchResult with labs
    """
    labs = []
    lab_names_seen = set()
    total_results = 0

    # First, try searching the orgunit configuration (like the web UI)
    logger.info(f"Searching for organizational units: {name}")
    orgunit_params = {
        "query": name,
        "size": max_results,
        "configuration": "orgunit",
    }

    orgunit_response = await _make_api_request(
        "/discover/search/objects",
        params=orgunit_params,
    )

    if orgunit_response:
        search_result = orgunit_response.get("_embedded", {}).get("searchResult", {})
        page_info = search_result.get("page", {})
        total_results = page_info.get("totalElements", 0)

        if total_results > 0:
            logger.info(f"Found {total_results} organizational units for: {name}")
            objects = search_result.get("_embedded", {}).get("objects", [])

            for obj in objects:
                try:
                    item = obj.get("_embedded", {}).get("indexableObject", {})
                    if item:
                        lab = _parse_lab(item)
                        if lab:
                            labs.append(lab)
                            lab_names_seen.add(lab.name)
                except Exception as e:
                    logger.warning(f"Error parsing orgunit item: {e}")
                    continue

            logger.info(f"Found {len(labs)} labs for name: {name}")
            return InfoscienceSearchResult(
                total_results=total_results,
                page=1,
                results_per_page=max_results,
                labs=labs,
            )

    # Fallback: Search publications and extract lab information from metadata
    logger.info(
        f"No organizational units found, searching publications for lab info: {name}",
    )
    params = {
        "query": name,
        "size": max_results,
        "configuration": "researchoutputs",
    }

    response = await _make_api_request("/discover/search/objects", params=params)

    if response:
        search_result = response.get("_embedded", {}).get("searchResult", {})
        page_info = search_result.get("page", {})
        total_results = page_info.get("totalElements", 0)

        objects = search_result.get("_embedded", {}).get("objects", [])

        # Extract labs from publications
        for obj in objects:
            try:
                item = obj.get("_embedded", {}).get("indexableObject", {})
                metadata = item.get("metadata", {})

                # Try to find lab information in various metadata fields
                lab_info = _parse_metadata(metadata, "dc.contributor.lab")
                if not lab_info:
                    lab_info = _parse_metadata(metadata, "dc.contributor.unit")
                if not lab_info:
                    lab_info = _parse_metadata(metadata, "dc.contributor.affiliation")

                # If we found lab info and it matches the search query
                if (
                    lab_info
                    and name.lower() in lab_info.lower()
                    and lab_info not in lab_names_seen
                ):
                    lab_names_seen.add(lab_info)

                    # Get publication title for context
                    pub_title = _parse_metadata(metadata, "dc.title")
                    description = f"Lab identified from publication: {pub_title[:100] if pub_title else 'N/A'}..."

                    lab = InfoscienceOrgUnit(
                        name=lab_info,
                        description=description,
                    )
                    labs.append(lab)

                    if len(labs) >= max_results:
                        break

            except Exception as e:
                logger.warning(f"Error extracting lab from publication: {e}")
                continue

    logger.info(f"Found {len(labs)} labs/organizations for name: {name}")

    return InfoscienceSearchResult(
        total_results=total_results,
        page=1,
        results_per_page=max_results,
        labs=labs,
    )
