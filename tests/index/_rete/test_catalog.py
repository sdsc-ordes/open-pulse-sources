"""config/rete/catalog.json loading, filtering and hand-edit reload."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from open_pulse_sources.index._rete.catalog import (
    ReteDataset,
    UnknownDatasetError,
    load_catalog,
    resolve_catalog_path,
)

REPO_CATALOG = Path(__file__).resolve().parents[3] / "config" / "rete" / "catalog.json"


def _write(path: Path, datasets: list[dict]) -> Path:
    path.write_text(
        json.dumps({"$schema_version": 1, "datasets": datasets}),
        encoding="utf-8",
    )
    return path


def test_loads_the_shipped_catalog() -> None:
    catalog = load_catalog(REPO_CATALOG, force=True)
    assert catalog.datasets, "shipped catalog should not be empty"
    assert not catalog.skipped, f"shipped catalog has bad entries: {catalog.skipped}"
    for key, dataset in catalog.datasets.items():
        assert dataset.key == key
        assert dataset.url.startswith("https://"), key
        assert dataset.url.endswith(".rete"), key
        assert dataset.query_cost in ("low", "medium", "high", "unknown"), key


def test_shipped_catalog_excludes_open_pulse() -> None:
    # The open-pulse graph is the GME's own output; it is deliberately not a
    # remote source for this service.
    catalog = load_catalog(REPO_CATALOG, force=True)
    assert "open-pulse" not in catalog.datasets


def test_shipped_catalog_core_entries_name_a_real_index() -> None:
    from open_pulse_sources.index._federated.registry import (
        load_adapters,
    )

    catalog = load_catalog(REPO_CATALOG, force=True)
    known = {a.name for a in load_adapters()} | {"huggingface"}
    for dataset in catalog.list(group="core"):
        assert dataset.mirrors_index, f"{dataset.key} is core but names no index"
        assert dataset.mirrors_index in known, (
            f"{dataset.key} mirrors_index={dataset.mirrors_index!r} "
            f"is not a registered index"
        )


def test_missing_file_yields_empty_catalog(tmp_path: Path) -> None:
    catalog = load_catalog(tmp_path / "nope.json", force=True)
    assert catalog.datasets == {}
    assert catalog.enabled_keys() == []


def test_malformed_json_is_reported_not_raised(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text("{not json", encoding="utf-8")
    catalog = load_catalog(path, force=True)
    assert catalog.datasets == {}
    assert catalog.skipped and "unreadable" in catalog.skipped[0]


@pytest.mark.parametrize("payload", [
    '{"datasets": {"ror": {}}}',   # datasets is an object, not a list
    '{"datasets": "ror"}',         # datasets is a string
    "{}",                          # no datasets key at all
    "[]",                          # top level is a list
    '"just a string"',             # top level is a scalar
])
def test_structurally_wrong_catalog_degrades_instead_of_raising(
    tmp_path: Path,
    payload: str,
) -> None:
    """A broken catalog must not take the service down."""
    path = tmp_path / "catalog.json"
    path.write_text(payload, encoding="utf-8")
    catalog = load_catalog(path, force=True)
    assert catalog.datasets == {}
    assert catalog.skipped


def test_entries_missing_key_or_url_are_skipped(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "catalog.json",
        [
            {"key": "good", "url": "https://example.org/g.rete"},
            {"url": "https://example.org/nokey.rete"},
            {"key": "nourl"},
            "not-an-object",
        ],
    )
    catalog = load_catalog(path, force=True)
    assert set(catalog.datasets) == {"good"}
    assert len(catalog.skipped) == 3


def test_duplicate_keys_keep_the_first(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "catalog.json",
        [
            {"key": "dup", "url": "https://example.org/first.rete"},
            {"key": "dup", "url": "https://example.org/second.rete"},
        ],
    )
    catalog = load_catalog(path, force=True)
    assert catalog.datasets["dup"].url.endswith("first.rete")
    assert any("duplicate" in s for s in catalog.skipped)


def test_disabled_entries_are_hidden_and_unqueryable(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "catalog.json",
        [
            {"key": "on", "url": "https://example.org/on.rete"},
            {"key": "off", "url": "https://example.org/off.rete", "enabled": False},
        ],
    )
    catalog = load_catalog(path, force=True)
    assert catalog.enabled_keys() == ["on"]
    assert [d.key for d in catalog.list()] == ["on"]
    assert {d.key for d in catalog.list(include_disabled=True)} == {"on", "off"}
    with pytest.raises(UnknownDatasetError):
        catalog.get("off")


def test_unknown_key_lists_available(tmp_path: Path) -> None:
    path = _write(tmp_path / "catalog.json", [{"key": "a", "url": "https://x/a.rete"}])
    catalog = load_catalog(path, force=True)
    with pytest.raises(UnknownDatasetError) as excinfo:
        catalog.get("b")
    assert excinfo.value.available == ["a"]


def test_group_and_mirrors_filters(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "catalog.json",
        [
            {"key": "a", "url": "https://x/a.rete", "group": "core",
             "mirrors_index": "ror"},
            {"key": "b", "url": "https://x/b.rete", "group": "coverage"},
        ],
    )
    catalog = load_catalog(path, force=True)
    assert [d.key for d in catalog.list(group="core")] == ["a"]
    assert [d.key for d in catalog.list(group="coverage")] == ["b"]
    assert [d.key for d in catalog.list(mirrors_index="ror")] == ["a"]
    assert catalog.list(mirrors_index="orcid") == []


def test_max_query_cost_is_a_ceiling(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "catalog.json",
        [
            {"key": "cheap", "url": "https://x/c.rete", "query_cost": "low"},
            {"key": "mid", "url": "https://x/m.rete", "query_cost": "medium"},
            {"key": "dear", "url": "https://x/d.rete", "query_cost": "high"},
            {"key": "mystery", "url": "https://x/u.rete", "query_cost": "unknown"},
        ],
    )
    catalog = load_catalog(path, force=True)
    assert [d.key for d in catalog.list(max_query_cost="low")] == ["cheap"]
    assert [d.key for d in catalog.list(max_query_cost="medium")] == ["cheap", "mid"]
    # "unknown" must not slip under a numeric ceiling — an unmeasured file
    # could be any size.
    assert "mystery" not in {d.key for d in catalog.list(max_query_cost="high")}


def test_rejects_bogus_max_query_cost(tmp_path: Path) -> None:
    path = _write(tmp_path / "catalog.json", [{"key": "a", "url": "https://x/a.rete"}])
    catalog = load_catalog(path, force=True)
    with pytest.raises(ValueError, match="max_query_cost"):
        catalog.list(max_query_cost="cheapish")


def test_hand_edit_is_picked_up_without_force(tmp_path: Path) -> None:
    """An operator editing the file must not have to restart the service."""
    path = _write(tmp_path / "catalog.json", [{"key": "a", "url": "https://x/a.rete"}])
    assert set(load_catalog(path).datasets) == {"a"}

    _write(
        path,
        [
            {"key": "a", "url": "https://x/a.rete"},
            {"key": "b", "url": "https://x/b.rete"},
        ],
    )
    # Bump mtime explicitly: a same-second rewrite can otherwise land on an
    # identical stamp on coarse-resolution filesystems.
    stat = path.stat()
    import os

    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    assert set(load_catalog(path).datasets) == {"a", "b"}


def test_to_dict_drops_absent_optionals() -> None:
    dataset = ReteDataset(key="k", url="https://x/k.rete", title="K")
    payload = dataset.to_dict()
    assert payload["key"] == "k"
    assert "mirrors_index" not in payload
    assert "size_bytes" not in payload


def test_env_override_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.json"
    monkeypatch.setenv("RETE_CATALOG_PATH", str(target))
    assert resolve_catalog_path() == target


def test_default_path_resolves_to_the_repo_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RETE_CATALOG_PATH", raising=False)
    monkeypatch.chdir(Path(__file__).resolve().parents[3])
    assert resolve_catalog_path() == REPO_CATALOG
