"""Loader for ``config/rete/catalog.json`` — the hand-editable dataset list.

The catalog is plain JSON on purpose: adding a remote graph should be a
one-line edit and a service restart, not a code change. Only ``key`` and
``url`` are required; everything else is display/planning metadata that the
API echoes back.

Resolution order for the catalog path:

1. ``$RETE_CATALOG_PATH`` if set,
2. ``config/rete/catalog.json`` relative to the process CWD (matches how
   ``config/index/<name>.yaml`` is resolved — the same known wart),
3. ``config/rete/catalog.json`` relative to the repo root inferred from this
   file, which is what makes it work from an editable install.

Note the same packaging gap called out in ``AGENTS.md``: ``config/`` lives
outside the package, so a wheel install must set ``RETE_CATALOG_PATH``
explicitly (as containers already do for ``INDEX_DATA_DIR``).

The file is re-read when its mtime changes, so an operator can edit the
catalog and see it reflected without bouncing the service.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ENV_CATALOG_PATH = "RETE_CATALOG_PATH"
_DEFAULT_RELATIVE = Path("config") / "rete" / "catalog.json"

#: Groups understood by the API's ``?group=`` filter. Free-form in the file —
#: an unknown group is passed through untouched rather than rejected.
KNOWN_GROUPS = ("core", "coverage", "citations", "supply-chain")

#: Cost buckets, cheapest first. Derived from file size at catalog-build time.
QUERY_COSTS = ("low", "medium", "high", "unknown")


class UnknownDatasetError(KeyError):
    """Raised when a dataset key is absent from (or disabled in) the catalog."""

    def __init__(self, key: str, available: list[str]) -> None:
        self.key = key
        self.available = available
        super().__init__(key)

    def __str__(self) -> str:
        return f"unknown rete dataset {self.key!r}"


@dataclass(frozen=True, slots=True)
class ReteDataset:
    """One remote ``.rete`` graph."""

    key: str
    url: str
    title: str
    group: str = "coverage"
    enabled: bool = True
    query_cost: str = "unknown"
    size_bytes: int | None = None
    quads: int | None = None
    terms: int | None = None
    has_card: bool = False
    mirrors_index: str | None = None
    note: str | None = None
    description: str | None = None
    license: str | None = None
    ontology_iri: str | None = None
    ontology_prefix: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ReteDataset:
        key = str(raw.get("key") or "").strip()
        url = str(raw.get("url") or "").strip()
        if not key:
            message = "catalog entry is missing 'key'"
            raise ValueError(message)
        if not url:
            message = f"catalog entry {key!r} is missing 'url'"
            raise ValueError(message)
        return cls(
            key=key,
            url=url,
            title=str(raw.get("title") or key),
            group=str(raw.get("group") or "coverage"),
            enabled=bool(raw.get("enabled", True)),
            query_cost=str(raw.get("query_cost") or "unknown"),
            size_bytes=raw.get("size_bytes"),
            quads=raw.get("quads"),
            terms=raw.get("terms"),
            has_card=bool(raw.get("has_card", False)),
            mirrors_index=raw.get("mirrors_index"),
            note=raw.get("note"),
            description=raw.get("description"),
            license=raw.get("license"),
            ontology_iri=raw.get("ontology_iri"),
            ontology_prefix=raw.get("ontology_prefix"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Wire shape for the API. Drops ``None``s to keep responses tight."""
        out: dict[str, Any] = {
            "key": self.key,
            "title": self.title,
            "url": self.url,
            "group": self.group,
            "query_cost": self.query_cost,
            "has_card": self.has_card,
        }
        for name in (
            "size_bytes",
            "quads",
            "terms",
            "mirrors_index",
            "note",
            "description",
            "license",
            "ontology_iri",
            "ontology_prefix",
        ):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        return out


@dataclass(frozen=True, slots=True)
class ReteCatalog:
    """An immutable snapshot of the catalog file."""

    datasets: dict[str, ReteDataset]
    path: Path
    docs: str | None = None
    default_base_url: str | None = None
    skipped: tuple[str, ...] = field(default_factory=tuple)
    """Entries the loader rejected, as ``"<key or index>: <reason>"`` strings.
    Surfaced by the API so a typo in the file is visible rather than silent."""

    def get(self, key: str) -> ReteDataset:
        dataset = self.datasets.get(key)
        if dataset is None or not dataset.enabled:
            raise UnknownDatasetError(key, sorted(self.enabled_keys()))
        return dataset

    def enabled_keys(self) -> list[str]:
        return [k for k, d in self.datasets.items() if d.enabled]

    def list(
        self,
        *,
        group: str | None = None,
        mirrors_index: str | None = None,
        max_query_cost: str | None = None,
        include_disabled: bool = False,
    ) -> list[ReteDataset]:
        """Filtered dataset list, catalog order preserved."""
        if max_query_cost is not None and max_query_cost not in QUERY_COSTS:
            message = (
                f"max_query_cost must be one of {QUERY_COSTS}, got {max_query_cost!r}"
            )
            raise ValueError(message)
        ceiling = (
            QUERY_COSTS.index(max_query_cost) if max_query_cost is not None else None
        )
        out = []
        for dataset in self.datasets.values():
            if not dataset.enabled and not include_disabled:
                continue
            if group is not None and dataset.group != group:
                continue
            if mirrors_index is not None and dataset.mirrors_index != mirrors_index:
                continue
            if ceiling is not None:
                cost = dataset.query_cost
                # "unknown" sorts last in QUERY_COSTS but must not pass a
                # numeric ceiling — an unmeasured file could be anything.
                if cost not in QUERY_COSTS or QUERY_COSTS.index(cost) > ceiling:
                    continue
            out.append(dataset)
        return out


def resolve_catalog_path() -> Path:
    """Where the catalog is expected to live. See module docstring."""
    override = os.getenv(_ENV_CATALOG_PATH)
    if override:
        return Path(override).expanduser()
    cwd_candidate = Path.cwd() / _DEFAULT_RELATIVE
    if cwd_candidate.is_file():
        return cwd_candidate
    # open_pulse_sources/index/_rete/catalog.py -> repo root is 4 parents up
    return Path(__file__).resolve().parents[3] / _DEFAULT_RELATIVE


_lock = threading.Lock()
_cached: ReteCatalog | None = None
_cached_stamp: tuple[str, int, int] | None = None


def _stamp(path: Path) -> tuple[str, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _parse(payload: dict[str, Any], path: Path) -> ReteCatalog:
    if not isinstance(payload, dict):
        message = f"{path}: top level must be an object"
        raise TypeError(message)
    raw_datasets = payload.get("datasets")
    if not isinstance(raw_datasets, list):
        message = f"{path}: 'datasets' must be a list"
        raise TypeError(message)
    datasets: dict[str, ReteDataset] = {}
    skipped: list[str] = []
    for position, raw in enumerate(raw_datasets):
        if not isinstance(raw, dict):
            skipped.append(f"#{position}: not an object")
            continue
        try:
            dataset = ReteDataset.from_dict(raw)
        except ValueError as exc:
            skipped.append(f"#{position}: {exc}")
            continue
        if dataset.key in datasets:
            skipped.append(f"{dataset.key}: duplicate key, keeping the first")
            continue
        datasets[dataset.key] = dataset
    for note in skipped:
        logger.warning("rete catalog %s: skipped entry %s", path, note)
    return ReteCatalog(
        datasets=datasets,
        path=path,
        docs=payload.get("docs"),
        default_base_url=payload.get("default_base_url"),
        skipped=tuple(skipped),
    )


def load_catalog(path: Path | str | None = None, *, force: bool = False) -> ReteCatalog:
    """Load (and memoise) the catalog.

    Re-reads whenever the file's mtime or size changes so hand edits take
    effect without a restart. ``force=True`` bypasses the cache entirely.
    A missing file yields an empty catalog rather than raising — the service
    should start and report "no datasets", not fail closed on an optional
    feature.
    """
    global _cached, _cached_stamp

    target = Path(path).expanduser() if path is not None else resolve_catalog_path()
    stamp = _stamp(target)

    with _lock:
        if not force and _cached is not None and stamp == _cached_stamp:
            return _cached

        if stamp is None:
            logger.warning(
                "rete catalog not found at %s — set %s to point at it",
                target, _ENV_CATALOG_PATH,
            )
            catalog = ReteCatalog(datasets={}, path=target)
        else:
            # A broken catalog must not take the service down with it: every
            # failure mode degrades to an empty list carrying the reason, which
            # the API surfaces in `warnings`.
            try:
                payload = json.loads(target.read_text(encoding="utf-8"))
                catalog = _parse(payload, target)
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                logger.exception("rete catalog %s is unreadable", target)
                catalog = ReteCatalog(
                    datasets={}, path=target, skipped=(f"file unreadable: {exc}",),
                )

        _cached, _cached_stamp = catalog, stamp
        return catalog
