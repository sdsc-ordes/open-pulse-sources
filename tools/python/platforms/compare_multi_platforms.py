"""Multi-platform deterministic comparison (Method 1 Schema vs. Method 2 HTTP Probes vs. optional Curated Baseline).

Supports any configured platform under `tools/python/platforms/configs/<slug>.json`
(currently `github`, `huggingface`, `infoscience`, `zenodo`).

Usage:
    uv run python tools/python/platforms/compare_multi_platforms.py --platforms huggingface infoscience zenodo
    uv run python tools/python/platforms/compare_multi_platforms.py --platforms github --ontology-root /path/to/open-pulse-ontology
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import rdflib
from rdflib import OWL, RDF, RDFS, Namespace, URIRef

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[2]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from from_api_probes import build_from_probes, load_probe_source
from from_openapi_schema import build_from_openapi

SH = Namespace("http://www.w3.org/ns/shacl#")
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")
SCHEMA = Namespace("http://schema.org/")


def _get_shacl_validator() -> Any | None:
    try:
        from pyshacl import validate
    except ImportError:
        return None
    return validate


def _strip_nulls_and_at_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_nulls_and_at_keys(v)
            for k, v in value.items()
            if v is not None and not k.startswith("@")
        }
    if isinstance(value, list):
        return [_strip_nulls_and_at_keys(v) for v in value if v is not None]
    return value


def evaluate_platform_bundle(
    label: str,
    ns_iri: str,
    combined_ttl: Path,
    shsh_graph: rdflib.Graph | None,
    probe_samples: list[tuple[str, str, dict[str, Any]]],
) -> dict[str, Any]:
    g = rdflib.Graph()
    g.parse(str(combined_ttl), format="turtle")
    validate_fn = _get_shacl_validator()

    shacl_shacl_conforms: bool | None = None
    warnings_count = 0
    res_txt = ""
    if validate_fn is not None and shsh_graph is not None:
        conforms, res_g, res_txt = validate_fn(data_graph=g, shacl_graph=shsh_graph)
        warnings = list(res_g.subjects(SH.resultSeverity, SH.Warning))
        warnings_count = len(warnings)
        shacl_shacl_conforms = bool(conforms and not warnings)

    classes = {
        str(s)[len(ns_iri) :]
        for s in (set(g.subjects(RDF.type, OWL.Class)) | set(g.subjects(RDF.type, RDFS.Class)))
        if isinstance(s, URIRef)
        and str(s).startswith(ns_iri)
        and (s, RDFS.subClassOf, SCHEMA.Enumeration) not in g
    }
    props = {
        str(s)[len(ns_iri) :]
        for s in g.subjects(RDF.type, RDF.Property)
        if isinstance(s, URIRef) and str(s).startswith(ns_iri)
    }
    typed_props = {
        str(s)[len(ns_iri) :]
        for s in g.subjects(RDF.type, RDF.Property)
        if isinstance(s, URIRef)
        and str(s).startswith(ns_iri)
        and ((s, RDFS.range, None) in g or (s, RDF.type, OWL.ObjectProperty) in g)
    }
    shapes = {
        str(s)[len(ns_iri) :]
        for s in g.subjects(RDF.type, SH.NodeShape)
        if isinstance(s, URIRef) and str(s).startswith(ns_iri)
    }
    enums = {
        str(s)[len(ns_iri) :]
        for s in g.subjects(RDFS.subClassOf, SCHEMA.Enumeration)
        if isinstance(s, URIRef) and str(s).startswith(ns_iri)
    }
    alignments = {
        s
        for s in props
        for pred in (SKOS.exactMatch, SKOS.closeMatch, RDFS.subPropertyOf)
        if (URIRef(f"{ns_iri}{s}"), pred, None) in g
    }
    traps = [
        (str(s)[len(ns_iri) :], str(o))
        for s, o in g.subject_objects(SKOS.editorialNote)
        if isinstance(s, URIRef) and str(s).startswith(ns_iri) and "TRAP:" in str(o)
    ]

    declared_prop_uris = {URIRef(f"{ns_iri}{p}") for p in props}
    observed_wire_keys: set[str] = set()
    undeclared_wire_keys: set[str] = set()
    payload_passes = 0
    payload_failures: list[str] = []
    total_payload_triples = 0

    for sample_name, target_cls, rec in probe_samples:
        doc = {
            "@context": {"@vocab": ns_iri},
            "@id": f"urn:test:{sample_name}",
            "@type": target_cls,
            **_strip_nulls_and_at_keys(rec),
        }
        dg = rdflib.Graph()
        dg.parse(data=json.dumps(doc), format="json-ld")
        total_payload_triples += len(dg)
        for _, pred, _ in dg:
            if pred != RDF.type and str(pred).startswith(ns_iri):
                key = str(pred)[len(ns_iri) :]
                observed_wire_keys.add(key)
                if pred not in declared_prop_uris:
                    undeclared_wire_keys.add(key)
        if validate_fn is not None:
            p_ok, _, p_txt = validate_fn(data_graph=dg, shacl_graph=g, max_validation_depth=32)
            if p_ok:
                payload_passes += 1
            else:
                payload_failures.append(f"{sample_name}: {p_txt.strip()[:260]}")

    covered_live = len(observed_wire_keys - undeclared_wire_keys)
    return {
        "label": label,
        "triples": len(g),
        "shacl_available": validate_fn is not None,
        "shacl_shacl_conforms": shacl_shacl_conforms,
        "shacl_shacl_warnings": warnings_count,
        "shacl_shacl_report": res_txt[:500] if shacl_shacl_conforms is False else "",
        "classes_count": len(classes),
        "shapes_count": len(shapes),
        "properties_count": len(props),
        "typed_properties_count": len(typed_props),
        "enumerations_count": len(enums),
        "aligned_properties_count": len(alignments),
        "traps_count": len(traps),
        "live_payloads_passed": (
            f"{payload_passes}/{len(probe_samples)}" if validate_fn is not None else "skipped"
        ),
        "live_payload_triples": total_payload_triples,
        "live_payload_failures": payload_failures,
        "live_wire_keys_covered": f"{covered_live}/{len(observed_wire_keys)}",
        "live_wire_keys_covered_num": covered_live,
        "live_wire_keys_total_num": len(observed_wire_keys),
        "undeclared_live_wire_keys_count": len(undeclared_wire_keys),
        "undeclared_live_wire_keys_sample": sorted(undeclared_wire_keys)[:20],
        "classes": sorted(classes),
        "properties": sorted(props),
        "enumerations": sorted(enums),
    }


def run_one_platform(
    slug: str,
    work_dir: Path,
    shsh: rdflib.Graph | None,
    ontology_root: Path | None,
) -> dict[str, Any]:
    config_path = THIS_DIR / "configs" / f"{slug}.json"
    overlay_path = THIS_DIR / "overlays" / f"{slug}_overlay.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    ns_iri = config["ontology_iri"]
    cache_dir = work_dir / "cache" / slug

    m1_dir = work_dir / slug / "method1_schema_overlay"
    m2_dir = work_dir / slug / "method2_probes_overlay"

    print(f"\n=== [{slug.upper()}] Compiling Method 1 (Published Schema) + Overlay ===")
    ir_m1 = build_from_openapi(
        config_path,
        m1_dir,
        cache_dir=cache_dir,
        overlay_path=overlay_path,
    )

    print(f"=== [{slug.upper()}] Compiling Method 2 (Wire API Probes) + Overlay ===")
    ir_m2 = build_from_probes(
        config_path,
        m2_dir,
        cache_dir=cache_dir,
        overlay_path=overlay_path,
    )

    headers = dict(config.get("default_headers", {}))
    probe_samples: list[tuple[str, str, dict[str, Any]]] = []
    for probe in config["probe_calls"]:
        extracted = load_probe_source(probe, headers, cache_dir / "probes")
        rec = extracted[0] if isinstance(extracted, list) and extracted else extracted
        if isinstance(rec, dict):
            probe_samples.append((probe["name"], probe["target_class"], rec))

    evaluations = [
        evaluate_platform_bundle(
            "Method 1: Schema + Overlay",
            ns_iri,
            m1_dir / f"{slug}-combined.ttl",
            shsh,
            probe_samples,
        ),
        evaluate_platform_bundle(
            "Method 2: Probes + Overlay",
            ns_iri,
            m2_dir / f"{slug}-combined.ttl",
            shsh,
            probe_samples,
        ),
    ]

    p1 = set(evaluations[0].pop("properties"))
    p2 = set(evaluations[1].pop("properties"))
    p3: set[str] = set()

    curated_ttl = (
        ontology_root / "src" / "platforms" / slug / f"{slug}-combined.ttl"
        if ontology_root is not None
        else REPO_ROOT / "platforms" / slug / f"{slug}-combined.ttl"
    )
    if curated_ttl is not None and curated_ttl.is_file():
        ev_pr = evaluate_platform_bundle(
            "Curated Baseline",
            ns_iri,
            curated_ttl,
            shsh,
            probe_samples,
        )
        p3 = set(ev_pr.pop("properties"))
        evaluations.append(ev_pr)

    diffs: dict[str, Any] = {
        "only_in_method1_schema": sorted(p1 - p2)[:25],
        "only_in_method1_schema_count": len(p1 - p2),
        "only_in_method2_probes": sorted(p2 - p1)[:25],
        "only_in_method2_probes_count": len(p2 - p1),
    }
    if p3:
        diffs["in_method2_but_missing_in_curated"] = sorted(p2 - p3)[:25]
        diffs["in_method2_but_missing_in_curated_count"] = len(p2 - p3)

    return {
        "platform": slug,
        "prefix": config["prefix"],
        "ontology_iri": ns_iri,
        "method1_diagnostics": ir_m1.diagnostics,
        "method2_diagnostics": ir_m2.diagnostics,
        "union_properties_count": len(p1 | p2 | p3),
        "evaluations": evaluations,
        "diffs": diffs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platforms",
        nargs="+",
        default=["huggingface", "infoscience", "zenodo"],
        help="Configured platform slug(s) under configs/<slug>.json",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=REPO_ROOT / ".cache" / "platform-comparisons",
        help="Working directory for cached schemas/probes and compiled TTL bundles",
    )
    parser.add_argument(
        "--ontology-root",
        type=Path,
        default=(
            Path(os.environ["OPEN_PULSE_ONTOLOGY_ROOT"])
            if os.environ.get("OPEN_PULSE_ONTOLOGY_ROOT")
            else None
        ),
        help="Optional open-pulse-ontology checkout root for shacl-shacl.ttl and curated baselines",
    )
    args = parser.parse_args(argv)

    shsh: rdflib.Graph | None = None
    if args.ontology_root is not None:
        shsh_path = args.ontology_root / "src" / "quality-checks" / "shacl-shacl.ttl"
        if shsh_path.is_file():
            shsh = rdflib.Graph()
            shsh.parse(str(shsh_path), format="turtle")

    results = {}
    for slug in args.platforms:
        results[slug] = run_one_platform(slug, args.work_dir, shsh, args.ontology_root)

    args.work_dir.mkdir(parents=True, exist_ok=True)
    out_path = args.work_dir / "comparison_report.json"
    out_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"\nWrote comparison report to {out_path}")
    for slug, rep in results.items():
        print(
            f"\n--- {slug.upper()} ({rep['prefix']}:) "
            f"[union props={rep['union_properties_count']}] ---",
        )
        for ev in rep["evaluations"]:
            print(
                f"  {ev['label']:28s} | shacl-shacl={ev['shacl_shacl_conforms']} | "
                f"props={ev['properties_count']:3d} (typed={ev['typed_properties_count']:3d}) | "
                f"shapes={ev['shapes_count']:2d} | enums={ev['enumerations_count']:2d} | "
                f"live_conforms={ev['live_payloads_passed']} | "
                f"live_keys={ev['live_wire_keys_covered']}",
            )
            if ev["live_payload_failures"]:
                print("    ! payload failures:", ev["live_payload_failures"])
            if ev["shacl_shacl_conforms"] is False:
                print("    ! shacl-shacl failure:", ev["shacl_shacl_report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
