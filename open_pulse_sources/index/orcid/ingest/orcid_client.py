"""Build a `RealORCIDProvider` configured for the indexer.

We reuse the production-grade ORCID provider already maintained at
`src/v2/ingest/providers/orcid_provider.py` rather than reinventing
record fetch + expanded-search.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import requests

from open_pulse_sources.common.providers.orcid_provider import RealORCIDProvider
from open_pulse_sources.common.providers.rate_limiter import RateLimiter

if TYPE_CHECKING:
    from open_pulse_sources.common.providers.base import ORCIDRecord, ORCIDSearchHit
    from open_pulse_sources.index.orcid.config import OrcidIndexConfig

LOGGER = logging.getLogger(__name__)


def _fetch_orcid_access_token(config: OrcidIndexConfig) -> str | None:
    """Index-side wrapper around the shared OAuth helper.

    Reads credentials + endpoint from `OrcidApiConfig` and delegates to
    `open_pulse_sources.common.providers.orcid_oauth.fetch_access_token`. Returns None
    when credentials are absent or the OAuth POST fails.
    """
    from open_pulse_sources.common.providers.orcid_oauth import fetch_access_token

    return fetch_access_token(
        client_id=config.orcid.client_id,
        client_secret=config.orcid.client_secret,
        token_url=config.orcid.oauth_token_url,
        scope=config.orcid.oauth_scope,
        timeout_seconds=config.orcid.timeout_seconds,
    )


def build_orcid_provider(config: OrcidIndexConfig) -> RealORCIDProvider:
    """Construct an ORCID provider wired to this indexer's config."""
    limiter = RateLimiter(
        max_retries=config.orcid.max_retries,
        base_delay_seconds=config.orcid.base_delay_seconds,
        max_delay_seconds=config.orcid.max_delay_seconds,
    )
    session: requests.Session | None = None
    headers: dict[str, str] = {}
    if config.orcid.user_agent:
        headers["User-Agent"] = config.orcid.user_agent
    access_token = _fetch_orcid_access_token(config)
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    if headers:
        session = requests.Session()
        session.headers.update(headers)
    return RealORCIDProvider(
        base_url=config.orcid.base_url,
        timeout=config.orcid.timeout_seconds,
        rate_limiter=limiter,
        session=session,
    )


class OrcidIndexClient:
    """Thin index-facing wrapper around :class:`RealORCIDProvider`.

    Exposes both projected ``ORCIDRecord`` fetches and the verbatim ORCID v3.0
    ``/record`` wire payload via :meth:`get_raw_record`.
    """

    def __init__(
        self,
        config: OrcidIndexConfig | None = None,
        *,
        provider: RealORCIDProvider | None = None,
    ) -> None:
        if provider is None:
            if config is None:
                msg = "OrcidIndexClient requires either `config` or `provider`"
                raise ValueError(msg)
            provider = build_orcid_provider(config)
        self._provider = provider

    @property
    def provider(self) -> RealORCIDProvider:
        return self._provider

    def get_person_by_orcid(self, orcid_id: str) -> ORCIDRecord:
        return self._provider.get_person_by_orcid(orcid_id)

    def get_raw_record(self, orcid_id: str) -> dict[str, Any] | None:
        return self._provider.get_raw_record(orcid_id)

    def search_persons(
        self,
        query: str,
        *,
        rows: int = 50,
        start: int = 0,
    ) -> list[ORCIDSearchHit]:
        return self._provider.search_persons(query, rows=rows, start=start)

    def close(self) -> None:
        self._provider.close()
