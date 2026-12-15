"""Offline regression tests for `tools/python/platforms/` schema registry and Turtle compilers."""

from __future__ import annotations

import json
from pathlib import Path

from open_pulse_sources.common.platform_ontologies import PLATFORM_ONTOLOGIES
from tools.python.platforms.fetch_schemas import (
    REGISTRY_PATH,
    check_registry,
    load_registry,
)
from tools.python.platforms.from_api_probes import build_from_probes
from tools.python.platforms.from_openapi_schema import build_from_openapi

try:
    import rdflib
    from rdflib import OWL, RDF, RDFS, SKOS, Namespace, URIRef
except ImportError:  # pragma: no cover - minimal local venv fallback
    rdflib = None  # type: ignore[assignment]

PLATFORMS_TOOLS_DIR = REGISTRY_PATH.parent
REPO_ROOT = PLATFORMS_TOOLS_DIR.parents[2]
PLATFORMS_DIR = REPO_ROOT / "platforms"


def test_all_33_platform_packages_have_models_and_4_generated_ttls() -> None:
    assert PLATFORMS_DIR.is_dir()
    disk_slugs = sorted(
        p.name
        for p in PLATFORMS_DIR.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )
    assert disk_slugs == sorted(PLATFORM_ONTOLOGIES)

    for slug, ont in PLATFORM_ONTOLOGIES.items():
        pdir = PLATFORMS_DIR / slug
        assert pdir == REPO_ROOT / ont.ontology_repo_path
        for suffix in ("definitions", "enumerations", "shapes", "combined"):
            ttl = pdir / f"{slug}-{suffix}.ttl"
            assert ttl.is_file(), f"Missing {ttl}"
            assert b"\r\n" not in ttl.read_bytes(), f"CRLF in {ttl}"

        models_dir = REPO_ROOT / ont.models_repo_path
        assert models_dir.is_dir(), f"Missing models dir for {slug}"
        manifest = json.loads((models_dir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["platform"] == slug
        assert manifest["prefix"] == ont.prefix
        assert manifest["ontology_iri"] == ont.ontology_iri
        assert len(manifest["generated_ttl_files"]) == 4
        assert len(manifest["model_files"]) >= 2

        pmodel = json.loads(
            (models_dir / "platform-model.schema.json").read_text(encoding="utf-8"),
        )
        assert pmodel["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert pmodel["x-platform"] == slug
        assert pmodel["x-ontology-prefix"] == ont.prefix
        assert isinstance(pmodel["$defs"], dict)
        assert len(pmodel["$defs"]) >= 1

        for mf in manifest["model_files"]:
            mpath = models_dir / mf["file"]
            assert mpath.is_file(), f"Missing declared model file {mpath}"
            assert mpath.stat().st_size == mf["bytes"]


def test_schemas_registry_matches_all_33_platform_ontologies() -> None:
    ok, errors = check_registry()
    assert ok, f"Registry validation failed: {errors}"

    reg = load_registry()
    platforms = reg["platforms"]
    assert set(platforms) == set(PLATFORM_ONTOLOGIES)
    assert len(platforms) == 33

    total_schemas = sum(len(p["verified_schemas"]) for p in platforms.values())
    total_probes = sum(len(p["verified_probe_endpoints"]) for p in platforms.values())
    assert total_schemas >= 200
    assert total_probes >= 150


def test_no_machine_local_paths_in_tools_configs_or_registry() -> None:
    for path in sorted(PLATFORMS_TOOLS_DIR.rglob("*.json")):
        text = path.read_text(encoding="utf-8")
        assert ".tmp/" not in text, f"Scratch path leaked in {path}"
        assert "D:/" not in text, f"Local drive path leaked in {path}"
        assert "D:\\" not in text, f"Local drive path leaked in {path}"


def test_method1_openapi_compiler_emits_valid_4file_bundle(tmp_path: Path) -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Synthetic Hub API", "version": "1.2.0"},
        "paths": {
            "/repos/{id}": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Repo"},
                                },
                            },
                        },
                    },
                },
            },
        },
        "components": {
            "schemas": {
                "Repo": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer", "minimum": 0},
                        "name": {"type": "string"},
                        "visibility": {
                            "type": "string",
                            "enum": ["public", "private", "internal"],
                        },
                        "+1": {"type": "integer"},
                        "created_at": {"type": "string", "format": "date-time"},
                        "owner": {"$ref": "#/components/schemas/Owner"},
                    },
                },
                "Owner": {
                    "type": "object",
                    "properties": {
                        "login": {"type": "string"},
                    },
                },
            },
        },
    }
    spec_path = tmp_path / "openapi.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8", newline="\n")

    overlay = {
        "properties": {
            "name": {"exact_matches": ["schema:name"]},
            "id": {
                "editorial_notes": [
                    "TRAP: Numeric database ID, not global IRI.",
                ],
            },
        },
    }
    overlay_path = tmp_path / "overlay.json"
    overlay_path.write_text(json.dumps(overlay), encoding="utf-8", newline="\n")

    ns_iri = "https://openpulse.science/ontology/platforms/github#"
    config = {
        "platform": "github",
        "prefix": "gitHub",
        "ontology_iri": ns_iri,
        "title": "Test GitHub Platform Ontology",
        "abstract": "Synthetic OpenAPI test.",
        "openapi_url": str(spec_path),
        "openapi_endpoints": [
            {"method": "GET", "route": "/repos/{id}", "target_class": "Repository"},
        ],
    }
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8", newline="\n")

    out_dir = tmp_path / "out_m1"
    ir = build_from_openapi(
        config_path,
        out_dir,
        cache_dir=tmp_path / "cache",
        overlay_path=overlay_path,
    )
    assert ir.diagnostics["endpoints_compiled"] == 1
    assert ir.diagnostics["enumerations_count"] == 1

    for suffix in ("definitions", "enumerations", "shapes", "combined"):
        ttl_file = out_dir / f"github-{suffix}.ttl"
        assert ttl_file.is_file()
        assert b"\r\n" not in ttl_file.read_bytes()

    combined_text = (out_dir / "github-combined.ttl").read_text(encoding="utf-8")
    assert "gitHub:Repository" in combined_text
    assert "gitHub:VisibilityEnumeration" in combined_text
    assert f"<{ns_iri}+1>" in combined_text
    assert "skos:exactMatch schema:name" in combined_text
    assert "TRAP: Numeric database ID" in combined_text

    if rdflib is not None:
        sh_ns = Namespace("http://www.w3.org/ns/shacl#")
        schema_ns = Namespace("http://schema.org/")
        g = rdflib.Graph()
        g.parse(str(out_dir / "github-combined.ttl"), format="turtle")
        assert (URIRef(f"{ns_iri}Repository"), RDF.type, OWL.Class) in g
        assert (URIRef(f"{ns_iri}RepositoryShape"), RDF.type, sh_ns.NodeShape) in g
        assert (URIRef(f"{ns_iri}+1"), RDF.type, RDF.Property) in g
        assert (URIRef(f"{ns_iri}name"), SKOS.exactMatch, schema_ns.name) in g
        assert (
            URIRef(f"{ns_iri}VisibilityEnumeration"),
            RDFS.subClassOf,
            schema_ns.Enumeration,
        ) in g


def test_method2_probes_compiler_runs_offline_on_infoscience_fixtures(
    tmp_path: Path,
) -> None:
    config_path = PLATFORMS_TOOLS_DIR / "configs" / "infoscience.json"
    overlay_path = PLATFORMS_TOOLS_DIR / "overlays" / "infoscience_overlay.json"
    out_dir = tmp_path / "out_infoscience_m2"

    ir = build_from_probes(
        config_path,
        out_dir,
        cache_dir=tmp_path / "cache",
        overlay_path=overlay_path,
    )
    assert ir.diagnostics["probe_calls_executed"] == 3
    assert ir.diagnostics["properties_count"] >= 100

    ns_iri = PLATFORM_ONTOLOGIES["infoscience"].ontology_iri
    combined_text = (out_dir / "infoscience-combined.ttl").read_text(encoding="utf-8")
    assert "infoScience:DiscoverResponse" in combined_text
    assert "infoScience:MetadataValueShape" in combined_text
    assert f"<{ns_iri}dc.title>" in combined_text

    if rdflib is not None:
        sh_ns = Namespace("http://www.w3.org/ns/shacl#")
        g = rdflib.Graph()
        g.parse(str(out_dir / "infoscience-combined.ttl"), format="turtle")
        assert (URIRef(f"{ns_iri}DiscoverResponse"), RDF.type, OWL.Class) in g
        assert (URIRef(f"{ns_iri}Item"), RDF.type, OWL.Class) in g
        assert (URIRef(f"{ns_iri}MetadataValueShape"), RDF.type, sh_ns.NodeShape) in g
        assert (URIRef(f"{ns_iri}dc.title"), RDF.type, RDF.Property) in g
