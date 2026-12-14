"""Unit tests for the 33 Open Pulse platform ontologies registry & HTTP surfaces."""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest
import yaml

from open_pulse_sources.common.platform_ontologies import (
    PLATFORM_ONTOLOGIES,
    PLATFORM_ONTOLOGY_BASE_IRI,
    PlatformOntology,
    get_platform_ontology,
    resolve_dataset_ontology,
    resolve_store_ontology,
)
from open_pulse_sources.index._federated.manifest import (
    build_manifest,
    manifest_entry,
)
from open_pulse_sources.index._rete.catalog import ReteDataset, load_catalog
from open_pulse_sources.service.api_models import IndexName, ReteDatasetSummary

EXPECTED_33_PLATFORMS: dict[str, str] = {
    "biosyslit": "biosyslit",
    "c4dt": "c4dt",
    "cordis": "cordis",
    "crossref": "crossRef",
    "datacite": "dataCite",
    "dblp": "dblp",
    "deps-dev": "depsDev",
    "dockerhub": "dockerHub",
    "ecosyste-ms": "ecosysteMs",
    "enac-it4research": "enacIt4research",
    "epfl-graph": "epflGraph",
    "ethz-research-collection": "ethzResearchCollection",
    "figshare": "figshare",
    "gharchive": "ghArchive",
    "github": "gitHub",
    "gitlab": "gitLab",
    "gotriple": "goTriple",
    "huggingface": "huggingFace",
    "imaging-plaza": "imagingPlaza",
    "infoscience": "infoScience",
    "oamonitor": "oaMonitor",
    "openaire": "openAire",
    "openalex": "openAlex",
    "opencitations": "openCitations",
    "orcid": "orcid",
    "orkg": "orkg",
    "oss-github-benchmark": "ossGithubBenchmark",
    "renkulab": "renkuLab",
    "ror": "ror",
    "snsf": "snsf",
    "swissubase": "swissUbase",
    "wikidata-ontology": "wikidataOntology",
    "zenodo": "zenodo",
}


def test_registry_contains_exact_33_platforms_with_unique_prefixes() -> None:
    assert len(PLATFORM_ONTOLOGIES) == 33
    assert {
        platform: item.prefix for platform, item in PLATFORM_ONTOLOGIES.items()
    } == EXPECTED_33_PLATFORMS
    prefixes = [item.prefix for item in PLATFORM_ONTOLOGIES.values()]
    assert len(prefixes) == len(set(prefixes)), "platform RDF prefixes must not collide"
    for platform, item in PLATFORM_ONTOLOGIES.items():
        assert isinstance(item, PlatformOntology)
        assert item.platform == platform
        assert item.ontology_iri == f"{PLATFORM_ONTOLOGY_BASE_IRI}/{platform}#"
        assert item.ontology_repo_path == f"platforms/{platform}"
        assert item.models_repo_path == f"platforms/{platform}/models"
        assert get_platform_ontology(platform) == item


def test_registry_and_entries_are_immutable() -> None:
    with pytest.raises(TypeError):
        PLATFORM_ONTOLOGIES["custom"] = PlatformOntology(  # type: ignore[index]
            platform="custom",
            prefix="custom",
            ontology_iri="https://example.org#",
            ontology_repo_path="platforms/custom",
            models_repo_path="platforms/custom/models",
        )
    github = PLATFORM_ONTOLOGIES["github"]
    with pytest.raises(FrozenInstanceError):
        github.prefix = "gh"  # type: ignore[misc]


def test_resolve_store_ontology_covers_all_31_index_stores() -> None:
    all_store_names = list(get_args(IndexName))
    assert len(all_store_names) == 31
    for store_name in all_store_names:
        ont = resolve_store_ontology(store_name)
        assert ont is not None, f"store {store_name!r} failed to resolve to a platform ontology"
        assert ont.ontology_iri.startswith("https://openpulse.science/ontology/platforms/")
        assert ont.ontology_iri.endswith("#")

    assert resolve_store_ontology("github_repos") == PLATFORM_ONTOLOGIES["github"]
    assert resolve_store_ontology("gitlab_epfl_projects") == PLATFORM_ONTOLOGIES["gitlab"]
    assert resolve_store_ontology("huggingface_models") == PLATFORM_ONTOLOGIES["huggingface"]
    assert resolve_store_ontology("zenodo_communities") == PLATFORM_ONTOLOGIES["zenodo"]
    assert resolve_store_ontology("ethz_research_collection") == PLATFORM_ONTOLOGIES["ethz-research-collection"]
    assert resolve_store_ontology("epfl_graph") == PLATFORM_ONTOLOGIES["epfl-graph"]
    assert resolve_store_ontology("oamonitor") == PLATFORM_ONTOLOGIES["oamonitor"]

    # Dummy test store names return None so synthetic manifest tests stay untouched.
    assert resolve_store_ontology("bare_store") is None
    assert resolve_store_ontology("duck_store") is None
    assert resolve_store_ontology("") is None


@pytest.mark.parametrize(
    ("alias", "expected_platform"),
    [
        ("hugging-face", "huggingface"),
        ("ecosyste-ms-science", "ecosyste-ms"),
        ("ecosyste-ms-papers", "ecosyste-ms"),
        ("ecosyste-ms-services", "ecosyste-ms"),
        ("epfl-enac-it4research", "enac-it4research"),
        ("epfl-infoscience", "infoscience"),
        ("graphontology", "epfl-graph"),
        ("epfl_graph", "epfl-graph"),
        ("go-triple", "gotriple"),
        ("github-archive", "gharchive"),
        ("gharchive-2026-06", "gharchive"),
        ("digital-sustainability-oss-github-benchmark", "oss-github-benchmark"),
        ("semopenalex", "openalex"),
        ("openalex-astrocytes", "openalex"),
        ("crossref-citations", "crossref"),
        ("deps-dev-cargo", "deps-dev"),
        ("deps-dev-pypi", "deps-dev"),
        ("deps-dev-npm-0", "deps-dev"),
        ("opencitations-meta", "opencitations"),
        ("opencitations-index", "opencitations"),
        ("zenodo-records", "zenodo"),
    ],
)
def test_resolve_dataset_ontology_aliases(alias: str, expected_platform: str) -> None:
    ont = resolve_dataset_ontology(alias)
    assert ont == PLATFORM_ONTOLOGIES[expected_platform]


def test_resolve_dataset_ontology_returns_none_for_non_platform_graphs() -> None:
    assert resolve_dataset_ontology("open-pulse") is None
    assert resolve_dataset_ontology("scholar") is None
    assert resolve_dataset_ontology("unknown-synthetic-graph") is None
    assert resolve_dataset_ontology("") is None


def test_federated_manifest_exposes_ontology_fields_only_for_known_platforms() -> None:
    class _Bare:
        name = "bare_store"
        entity_types = ["thing"]

    bare_entry = manifest_entry(_Bare())  # type: ignore[arg-type]
    assert "ontology_iri" not in bare_entry
    assert "ontology_prefix" not in bare_entry
    assert "ontology_platform" not in bare_entry

    entries = build_manifest()
    assert entries
    for entry in entries:
        assert entry["ontology_iri"].startswith(f"{PLATFORM_ONTOLOGY_BASE_IRI}/")
        assert entry["ontology_iri"].endswith("#")
        assert entry["ontology_prefix"] == PLATFORM_ONTOLOGIES[entry["ontology_platform"]].prefix


def test_shipped_rete_catalog_exposes_ontology_metadata() -> None:
    repo_catalog = Path(__file__).resolve().parents[2] / "config" / "rete" / "catalog.json"
    catalog = load_catalog(repo_catalog, force=True)
    assert catalog.datasets
    for key, dataset in catalog.datasets.items():
        expected = resolve_dataset_ontology(key)
        assert expected is not None, f"rete catalog key {key!r} has no platform ontology"
        assert dataset.ontology_iri == expected.ontology_iri
        assert dataset.ontology_prefix == expected.prefix
        wire = dataset.to_dict()
        assert wire["ontology_iri"] == expected.ontology_iri
        assert wire["ontology_prefix"] == expected.prefix
        summary = ReteDatasetSummary.model_validate(wire)
        assert summary.ontology_iri == expected.ontology_iri
        assert summary.ontology_prefix == expected.prefix

    # Bare ReteDataset still omits optional ontology fields when None.
    bare = ReteDataset(key="custom", url="https://example.org/c.rete", title="Custom")
    assert "ontology_iri" not in bare.to_dict()
    assert "ontology_prefix" not in bare.to_dict()


def test_scholar_snapshots_list_and_inspect_expose_ontology_metadata() -> None:
    from open_pulse_sources.service import scholar_snapshots as scholar

    listed = asyncio.run(
        scholar.list_snapshots(scholar.ListInput(dataset="crossref"), SimpleNamespace()),
    )
    assert listed["data"]["entries"]
    for item in listed["data"]["entries"]:
        assert item["ontology_iri"] == "https://openpulse.science/ontology/platforms/crossref#"
        assert item["ontology_prefix"] == "crossRef"

    groups_by_dataset = {g["dataset"]: g for g in listed["data"]["datasets"]}
    assert groups_by_dataset["hugging-face"]["ontology_prefix"] == "huggingFace"
    assert groups_by_dataset["epfl-infoscience"]["ontology_prefix"] == "infoScience"
    assert "ontology_iri" not in groups_by_dataset["open-pulse"]
    assert "ontology_iri" not in groups_by_dataset["scholar"]

    inspected = asyncio.run(
        scholar.inspect_snapshot(
            scholar.InspectInput(
                catalog_id="c4dt/c4dt-2026-07-20.rete",
                include_card=False,
            ),
            SimpleNamespace(),
        ),
    )
    assert inspected["data"]["ontology_iri"] == "https://openpulse.science/ontology/platforms/c4dt#"
    assert inspected["data"]["ontology_prefix"] == "c4dt"


def test_snapshots_manifest_preserves_strict_client_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /v2/snapshots/manifest stays strict for extra='forbid' client models."""
    from open_pulse_sources.service import snapshots

    rete_file = tmp_path / "infoscience.rete"
    rete_file.write_bytes(b"rete-header")
    cfg = {
        "revision": "rev-1",
        "sources": {
            "infoscience": {
                "path": str(rete_file),
                "id": "epfl-infoscience-local",
                "version": "2026-07",
                "queries": {
                    "search_publications": {
                        "sparql": "SELECT ?id WHERE { ?id <urn:p> {{query}} } LIMIT {{rows}}",
                        "adapter": "infoscience_publication",
                        "input": "search",
                    },
                },
            },
        },
    }
    reg_path = tmp_path / "snapshots.yaml"
    reg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setenv("SNAPSHOT_REGISTRY_PATH", str(reg_path))
    monkeypatch.setattr(
        snapshots,
        "file_identity",
        lambda _source: {"available": True, "size": 11, "header_sha256": "abc"},
    )

    result = asyncio.run(snapshots.manifest())
    assert set(result["data"]) == {"fingerprint", "sources"}
    src_entry = result["data"]["sources"]["infoscience"]
    assert set(src_entry) <= {
        "source",
        "id",
        "version",
        "catalog_id",
        "rete",
        "upstream",
        "available",
        "methods",
    }
    assert "ontology_iri" not in result["snapshots"][0]
    assert "ontology_prefix" not in result["snapshots"][0]
