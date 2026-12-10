"""HF Hub REST client wrapper, shared by the five per-entity modules.

Functionally identical to the legacy
``open_pulse_sources.index.huggingface.ingest.hf_client.HFClient`` — just relocated
to the base module so each entity index can import it without
depending on the catch-all module that H7 will tear down.

Accepts any config with ``config.huggingface.{api_base, token}``,
which matches both the new ``HFEntityIndexConfigBase`` and the
legacy ``HuggingFaceIndexConfig`` (during the migration).
"""

from __future__ import annotations

import copy
import logging
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, get_args

from huggingface_hub import HfApi
from huggingface_hub.hf_api import (
    DatasetInfo,
    ModelInfo,
    Organization,
    SpaceInfo,
    User,
)
from huggingface_hub.utils import (
    EntryNotFoundError,
    GatedRepoError,
    HfHubHTTPError,
    RepositoryNotFoundError,
    get_session,
    hf_raise_for_status,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

LOGGER = logging.getLogger(__name__)

# Files we never want to download even when full_cards is True.
WEIGHT_PATTERNS: tuple[str, ...] = (
    "*.bin",
    "*.safetensors",
    "*.pt",
    "*.ckpt",
    "*.gguf",
    "*.onnx",
    "*.h5",
    "*.msgpack",
    "*.tflite",
    "*.pkl",
    "*.npz",
)

CARD_PATTERNS: tuple[str, ...] = (
    "README.md",
    "README",
    "*.json",
    "*.yaml",
    "*.yml",
    "*.md",
)

README_FILENAME_FALLBACKS: tuple[str, ...] = ("README.md", "README", "Readme.md")


def build_expand_properties(
    desired: Sequence[str],
    literal_type: Any = None,
) -> tuple[str, ...]:
    """Filter ``desired`` expand keys against ``huggingface_hub``'s ``Literal`` union.

    Preserves ``desired`` ordering and appends any extra keys supported by the
    installed ``huggingface_hub`` version, while dropping keys unsupported by an
    older client library so ``HfApi`` never rejects an unknown ``expand[]`` field.
    """
    supported = get_args(literal_type) if literal_type is not None else ()
    if not supported:
        return tuple(dict.fromkeys(desired))
    supported_set = set(supported)
    ordered = [key for key in desired if key in supported_set]
    for key in supported:
        if key not in ordered:
            ordered.append(key)
    return tuple(ordered)


def _json_safe(value: Any) -> Any:
    """Recursively coerce an arbitrary Python object into JSON-serialisable primitives."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            return _json_safe(value.to_dict())
        except Exception:
            return str(value)
    if hasattr(value, "__dict__"):
        return {
            str(k): _json_safe(v)
            for k, v in vars(value).items()
            if not str(k).startswith("_")
        }
    return str(value)


def extract_raw_wire(
    info: Any,
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the verbatim upstream HTTP JSON wire dict for an HF entity.

    1. When ``info`` carries ``_raw_wire`` (attached by :class:`HFClient` before
       ``ModelInfo(**wire)`` / ``DatasetInfo(**wire)`` / ``SpaceInfo(**wire)`` /
       ``Organization(**wire)`` / ``User(**wire)`` pops keys), returns a shallow
       copy of that unmutated wire dict.
    2. When ``info`` is already a ``dict``, returns a JSON-safe copy of it.
    3. When ``info`` is a ``SimpleNamespace`` or fake test stand-in, serialises
       its public attributes cleanly to a JSON-safe dict merged over ``fallback``.
    """
    raw_wire = getattr(info, "_raw_wire", None)
    if isinstance(raw_wire, dict):
        return dict(raw_wire)
    if isinstance(info, dict):
        if info:
            return _json_safe(dict(info))
        return _json_safe(dict(fallback or {}))
    base: dict[str, Any] = _json_safe(dict(fallback or {}))
    if hasattr(info, "__dict__"):
        public_attrs = {
            str(k): _json_safe(v)
            for k, v in vars(info).items()
            if not str(k).startswith("_")
        }
        base.update(public_attrs)
    return base


def _is_unpatched_hf_api_method(api: Any, method_name: str) -> bool:
    """Return True only when ``api`` is a real ``HfApi`` with its original method."""
    if not isinstance(api, HfApi):
        return False
    if method_name in getattr(api, "__dict__", {}):
        return False
    bound = getattr(api, method_name, None)
    cls_method = getattr(HfApi, method_name, None)
    return getattr(bound, "__func__", None) is cls_method


class HFClient:
    """Lifecycle + auth + thin HfApi wrapper.

    All methods are synchronous — ``huggingface_hub`` is a sync client
    and we don't gain much from forcing it through asyncio.to_thread
    for the read-mostly metadata workload at our scale.
    """

    def __init__(self, config: Any) -> None:
        self._config = config
        self._api = HfApi(
            endpoint=config.huggingface.api_base,
            token=config.huggingface.token,
        )

    @property
    def api(self) -> HfApi:
        return self._api

    @property
    def token(self) -> str | None:
        return self._config.huggingface.token

    def _endpoint(self) -> str:
        endpoint = getattr(self._api, "endpoint", None) or self._config.huggingface.api_base
        return str(endpoint).rstrip("/")

    # ---- Listing ---------------------------------------------------------
    _STUB_EXPAND: tuple[str, ...] = ("lastModified", "sha")

    def list_models(self, author: str, *, limit: int | None = None) -> Iterable[Any]:
        try:
            return self._api.list_models(
                author=author, limit=limit, expand=list(self._STUB_EXPAND),
            )
        except HfHubHTTPError as exc:
            LOGGER.warning("list_models(%s) failed: %s", author, exc)
            return []

    def list_datasets(self, author: str, *, limit: int | None = None) -> Iterable[Any]:
        try:
            return self._api.list_datasets(
                author=author, limit=limit, expand=list(self._STUB_EXPAND),
            )
        except HfHubHTTPError as exc:
            LOGGER.warning("list_datasets(%s) failed: %s", author, exc)
            return []

    def list_spaces(self, author: str, *, limit: int | None = None) -> Iterable[Any]:
        try:
            return self._api.list_spaces(
                author=author, limit=limit, expand=list(self._STUB_EXPAND),
            )
        except HfHubHTTPError as exc:
            LOGGER.warning("list_spaces(%s) failed: %s", author, exc)
            return []

    def search_models(self, term: str, *, limit: int | None = None) -> Iterable[Any]:
        try:
            return self._api.list_models(search=term, limit=limit, full=False)
        except HfHubHTTPError as exc:
            LOGGER.warning("search_models(%s) failed: %s", term, exc)
            return []

    def search_datasets(self, term: str, *, limit: int | None = None) -> Iterable[Any]:
        try:
            return self._api.list_datasets(search=term, limit=limit, full=False)
        except HfHubHTTPError as exc:
            LOGGER.warning("search_datasets(%s) failed: %s", term, exc)
            return []

    # ---- Namespace overview ----------------------------------------------

    def organization_overview(self, slug: str) -> Any:
        """Fetch an organization overview, preserving verbatim wire JSON on ``_raw_wire``."""
        if not _is_unpatched_hf_api_method(self._api, "get_organization_overview"):
            return self._api.get_organization_overview(slug)
        headers = self._api._build_hf_headers(token=self.token)  # noqa: SLF001
        response = get_session().get(
            f"{self._endpoint()}/api/organizations/{slug}/overview",
            headers=headers,
        )
        hf_raise_for_status(response)
        wire = response.json()
        overview = Organization(**copy.deepcopy(wire))
        overview._raw_wire = wire  # noqa: SLF001
        return overview

    def user_overview(self, slug: str) -> Any:
        """Fetch a user overview, preserving verbatim wire JSON on ``_raw_wire``."""
        if not _is_unpatched_hf_api_method(self._api, "get_user_overview"):
            return self._api.get_user_overview(slug)
        headers = self._api._build_hf_headers(token=self.token)  # noqa: SLF001
        response = get_session().get(
            f"{self._endpoint()}/api/users/{slug}/overview",
            headers=headers,
        )
        hf_raise_for_status(response)
        wire = response.json()
        overview = User(**copy.deepcopy(wire))
        overview._raw_wire = wire  # noqa: SLF001
        return overview

    def namespace_overview(self, slug: str) -> tuple[str, Any] | None:
        """Return ``(kind, overview)`` for a namespace, or None if it
        doesn't exist. Tries the org endpoint first, falls back to the
        user endpoint on 404. ``kind`` is ``'org'`` or ``'user'``."""
        try:
            return ("org", self.organization_overview(slug))
        except HfHubHTTPError as org_exc:
            if getattr(getattr(org_exc, "response", None), "status_code", None) != 404:
                LOGGER.warning(
                    "organization_overview(%s) HTTP error: %s", slug, org_exc,
                )
        try:
            return ("user", self.user_overview(slug))
        except HfHubHTTPError as user_exc:
            if getattr(getattr(user_exc, "response", None), "status_code", None) != 404:
                LOGGER.warning("user_overview(%s) HTTP error: %s", slug, user_exc)
        return None

    # ---- Per-repo info ---------------------------------------------------

    def model_info(self, repo_id: str, *, expand: tuple[str, ...]) -> Any | None:
        return self._safe_info("model", repo_id, expand=expand)

    def dataset_info(self, repo_id: str, *, expand: tuple[str, ...]) -> Any | None:
        return self._safe_info("dataset", repo_id, expand=expand)

    def space_info(self, repo_id: str, *, expand: tuple[str, ...]) -> Any | None:
        return self._safe_info("space", repo_id, expand=expand)

    def _safe_info(
        self,
        kind: str,
        repo_id: str,
        *,
        expand: tuple[str, ...],
    ) -> Any | None:
        method_name, plural, cls = {
            "model": ("model_info", "models", ModelInfo),
            "dataset": ("dataset_info", "datasets", DatasetInfo),
            "space": ("space_info", "spaces", SpaceInfo),
        }[kind]
        try:
            if not _is_unpatched_hf_api_method(self._api, method_name):
                method = getattr(self._api, method_name)
                return method(repo_id=repo_id, expand=list(expand))
            headers = self._api._build_hf_headers(token=self.token)  # noqa: SLF001
            params: dict[str, Any] = {}
            if expand:
                params["expand"] = list(expand)
            response = get_session().get(
                f"{self._endpoint()}/api/{plural}/{repo_id}",
                headers=headers,
                params=params,
            )
            hf_raise_for_status(response)
            wire = response.json()
            info = cls(**copy.deepcopy(wire))
            info._raw_wire = wire
            return info
        except (RepositoryNotFoundError, GatedRepoError) as exc:
            LOGGER.info("skipping %s %s: %s", kind, repo_id, exc.__class__.__name__)
            return None
        except HfHubHTTPError as exc:
            LOGGER.warning("%s_info(%s) HTTP error: %s", kind, repo_id, exc)
            return None

    # ---- README fetching --------------------------------------------------

    def fetch_readme(self, repo_id: str, *, repo_type: str) -> str | None:
        """Return the README markdown for a repo, or None if absent.

        Tries common aliases (``README.md``, ``README``, ``Readme.md``).
        Returns None on any HF error so the ingest can continue with
        the metadata it already has.
        """
        for filename in README_FILENAME_FALLBACKS:
            try:
                from huggingface_hub import hf_hub_download
                local_path = hf_hub_download(
                    repo_id=repo_id,
                    filename=filename,
                    repo_type=repo_type,
                    token=self._config.huggingface.token,
                    endpoint=self._config.huggingface.api_base,
                )
                with open(local_path, encoding="utf-8") as fh:
                    return fh.read()
            except EntryNotFoundError:
                continue
            except (RepositoryNotFoundError, GatedRepoError):
                return None
            except HfHubHTTPError as exc:
                LOGGER.warning(
                    "fetch_readme(%s, %s) HTTP error: %s",
                    repo_id,
                    filename,
                    exc,
                )
                return None
        return None

    def snapshot_card_files(self, repo_id: str, *, repo_type: str, local_dir) -> None:
        """Pull all card-adjacent files (README/JSON/YAML/MD) into
        ``local_dir``. Used only when ``huggingface.full_cards`` is True.
        Always ignores weight patterns."""
        try:
            from huggingface_hub import snapshot_download
            snapshot_download(
                repo_id=repo_id,
                repo_type=repo_type,
                allow_patterns=list(CARD_PATTERNS),
                ignore_patterns=list(WEIGHT_PATTERNS),
                local_dir=str(local_dir),
                token=self._config.huggingface.token,
                endpoint=self._config.huggingface.api_base,
            )
        except (RepositoryNotFoundError, GatedRepoError):
            return
        except HfHubHTTPError as exc:
            LOGGER.warning("snapshot_card_files(%s) HTTP error: %s", repo_id, exc)
