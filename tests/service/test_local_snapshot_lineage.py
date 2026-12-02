"""Local snapshot responses retain original source evidence without remote identity claims."""
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from open_pulse_sources.service.app import app
from open_pulse_sources.service.snapshots import ReteExecutor, SnapshotRegistry

AUTH = {"Authorization": "Bearer test-api-token"}


def test_local_manifest_and_query_share_upstream_with_unknown_export_date(tmp_path, monkeypatch):
    snapshot = tmp_path / "local.rete"
    snapshot.write_bytes(b"fixture-local-rete")
    upstream = [{
        "id": "original-api", "title": "Original API", "url": "https://original.example/api",
        "version": None, "date": None,
        "evidence": [{"source": "SOURCES.md", "field": "source", "value": "Original API harvest"}],
    }]
    config = {"revision": "test-lineage", "sources": {"ror": {
        "path": str(snapshot), "id": "local-file", "version": "operator-local-export",
        "upstream": upstream,
        "queries": {"search_organizations": {
            "sparql": "SELECT ?id ?name WHERE { ?id <urn:name> ?name } LIMIT {{rows}}",
            "adapter": "ror", "input": "search",
        }},
    }}}
    registry = tmp_path / "snapshots.yaml"
    registry.write_text(yaml.safe_dump(config))
    monkeypatch.setenv("SNAPSHOT_REGISTRY_PATH", str(registry))

    async def query(self, registry, path, sparql):
        return [{"id": "https://ror.org/02s376052", "name": "EPFL"}]

    monkeypatch.setattr(ReteExecutor, "query", query)
    client = TestClient(app)
    manifest = client.get("/v2/snapshots/manifest", headers=AUTH)
    assert manifest.status_code == 200
    result = client.post("/v2/snapshots/ror/search_organizations", headers=AUTH, json={"query": "EPFL"})
    assert result.status_code == 200
    assert result.json()["data"][0]["name"] == "EPFL"
    descriptor = result.json()["snapshots"][0]
    assert descriptor == manifest.json()["snapshots"][0]
    assert descriptor["upstream"] == upstream
    assert manifest.json()["data"]["sources"]["ror"]["upstream"] == upstream
    assert "catalog_id" not in descriptor
    assert "url" not in descriptor
    assert descriptor["version"].startswith("operator-local-export+")


def test_shipped_local_sources_keep_original_exports_separate_from_local_identity():
    registry = SnapshotRegistry.model_validate(yaml.safe_load(Path("config/snapshots.yaml").read_text()))
    ror = registry.sources["ror"]
    assert ror.upstream[0].url == "https://doi.org/10.5281/zenodo.13965926"
    assert ror.upstream[0].date == "2024-10-21"
    orcid = registry.sources["orcid"]
    assert orcid.upstream[0].url == "https://doi.org/10.23640/07243.30375589.v1"
    assert orcid.upstream[0].date == "2025-10-01"
    infoscience = registry.sources["infoscience"]
    assert infoscience.upstream[0].url == "https://infoscience.epfl.ch"
    assert infoscience.upstream[0].date is None
    assert infoscience.upstream[0].version is None
    assert infoscience.id == "epfl-infoscience-local"
    assert infoscience.version == "operator-local-export"


def test_legacy_local_registry_does_not_fabricate_upstream():
    from open_pulse_sources.service.snapshots import SnapshotSource, descriptor

    source = SnapshotSource(path="local.rete", id="local", version="operator-local-export", queries={})
    assert set(descriptor("ror", source, {"available": True})) == {"source", "id", "version"}
