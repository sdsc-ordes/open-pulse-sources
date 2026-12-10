"""Thin wrapper around the `pyalex` package.

`pyalex` already handles polite-pool email injection, cursor pagination,
filter chaining, `select=` projections, and retry/backoff. This module's
only job is to apply our config to it once at import time and expose a
small set of typed iterators.
"""

from __future__ import annotations

import logging
from itertools import islice
from typing import TYPE_CHECKING, Any

import pyalex
from pyalex import Authors, Concepts, Institutions, Sources, Topics, Works

from open_pulse_sources.index.openalex.config import OpenAlexIndexConfig

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

LOGGER = logging.getLogger(__name__)

_CONFIGURED = False


def configure_pyalex(config: OpenAlexIndexConfig) -> None:
    """Apply our config to the pyalex global. Idempotent."""
    global _CONFIGURED
    config.require_ingest()
    pyalex.config.email = config.openalex.mailto
    pyalex.config.api_key = None
    pyalex.config.max_retries = 5
    pyalex.config.retry_backoff_factor = 0.5
    pyalex.config.retry_http_codes = [429, 500, 502, 503, 504]
    _CONFIGURED = True
    LOGGER.info("pyalex configured (mailto=%s)", config.openalex.mailto)


def _ensure_configured(config: OpenAlexIndexConfig) -> None:
    if not _CONFIGURED:
        configure_pyalex(config)


def batched(iterable: Any, size: int) -> Iterator[list]:
    """Yield successive `size`-sized chunks from `iterable`."""
    it = iter(iterable)
    while True:
        chunk = list(islice(it, size))
        if not chunk:
            return
        yield chunk


def _paginate(
    query: Any,
    *,
    per_page: int,
    limit: int | None,
) -> Iterator[dict[str, Any]]:
    yielded = 0
    pages = query.paginate(per_page=per_page, n_max=limit, method="cursor")
    for page in pages:
        for item in page:
            yield item
            yielded += 1
            if limit is not None and yielded >= limit:
                return


def fetch_work(
    *,
    config: OpenAlexIndexConfig,
    work_id: str,
) -> dict[str, Any] | None:
    """Fetch a single Work by OpenAlex id (``W…``), URL, or DOI.

    Returns the raw Work dict, or ``None`` when OpenAlex has no match.
    Network/HTTP failures are bubbled up to the caller so the route can
    surface them as a job error rather than silently swallow.
    """
    _ensure_configured(config)
    candidate = (work_id or "").strip()
    if not candidate:
        return None
    # pyalex's __getitem__ accepts an OpenAlex id, a full URL, or a DOI
    # (with or without the `https://doi.org/` prefix) and resolves all of
    # them to the same /works/{id} endpoint.
    try:
        result = Works()[candidate]
    except Exception as exc:
        message = str(exc).lower()
        if "404" in message or "not found" in message:
            return None
        raise
    if isinstance(result, dict):
        return result
    return None


def _apply_select(query: Any, select_fields: Sequence[str] | None) -> Any:
    if select_fields:
        return query.select(",".join(select_fields))
    return query


def iter_works(
    *,
    config: OpenAlexIndexConfig,
    filters: dict[str, Any],
    limit: int | None = None,
    extra_search: str | None = None,
    select_fields: Sequence[str] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield Work dicts matching the given filter dict.

    By default ``select_fields=None`` omits server-side ``select=`` projection
    so bulk crawls persist the complete unprojected OpenAlex wire JSON in
    ``works.raw`` (matching :func:`fetch_work`).

    ``extra_search`` runs OpenAlex's ``default.search`` (title + abstract) on top
    of the filter. For ``fulltext.search``, embed it inside ``filters`` as
    ``{"fulltext": {"search": "..."}}``.
    """
    _ensure_configured(config)
    query = _apply_select(Works().filter(**filters), select_fields)
    if extra_search:
        query = query.search(extra_search)
    yield from _paginate(query, per_page=config.openalex.per_page, limit=limit)


def iter_authors(
    *,
    config: OpenAlexIndexConfig,
    filters: dict[str, Any],
    limit: int | None = None,
    select_fields: Sequence[str] | None = None,
) -> Iterator[dict[str, Any]]:
    _ensure_configured(config)
    query = _apply_select(Authors().filter(**filters), select_fields)
    yield from _paginate(query, per_page=config.openalex.per_page, limit=limit)


def iter_institutions(
    *,
    config: OpenAlexIndexConfig,
    filters: dict[str, Any],
    limit: int | None = None,
    select_fields: Sequence[str] | None = None,
) -> Iterator[dict[str, Any]]:
    _ensure_configured(config)
    query = _apply_select(Institutions().filter(**filters), select_fields)
    yield from _paginate(query, per_page=config.openalex.per_page, limit=limit)


def iter_sources(
    *,
    config: OpenAlexIndexConfig,
    filters: dict[str, Any],
    limit: int | None = None,
    select_fields: Sequence[str] | None = None,
) -> Iterator[dict[str, Any]]:
    _ensure_configured(config)
    query = _apply_select(Sources().filter(**filters), select_fields)
    yield from _paginate(query, per_page=config.openalex.per_page, limit=limit)


def iter_topics(
    *,
    config: OpenAlexIndexConfig,
    filters: dict[str, Any] | None = None,
    limit: int | None = None,
    select_fields: Sequence[str] | None = None,
) -> Iterator[dict[str, Any]]:
    _ensure_configured(config)
    query = Topics()
    if filters:
        query = query.filter(**filters)
    query = _apply_select(query, select_fields)
    yield from _paginate(query, per_page=config.openalex.per_page, limit=limit)


def iter_concepts(
    *,
    config: OpenAlexIndexConfig,
    filters: dict[str, Any] | None = None,
    limit: int | None = None,
    select_fields: Sequence[str] | None = None,
) -> Iterator[dict[str, Any]]:
    _ensure_configured(config)
    query = Concepts()
    if filters:
        query = query.filter(**filters)
    query = _apply_select(query, select_fields)
    yield from _paginate(query, per_page=config.openalex.per_page, limit=limit)
