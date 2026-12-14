"""Populate and verify `platforms/<name>/models/` across all 33 Open Pulse platforms.

For every registered platform under `platforms/<name>/`:
  1. Downloads (or slices when >1.5 MB) the official upstream machine-readable
     schemas from `tools/python/platforms/schemas_registry.json` into
     `platforms/<name>/models/` (extracting header-only `.header.csv` schemas for
     bulk CSV datasets, domain-scoped OpenAPI 3.x `$ref`-closure slices for giant
     monolithic specs like GitHub/GitLab/ORKG, and probe-inferred JSON Schema for
     probe-only platforms like OA Monitor).
  2. Deterministically compiles `platforms/<name>/models/platform-model.schema.json`
     (JSON Schema Draft 2020-12) from `platforms/<name>/<name>-combined.ttl` so
     every platform exposes a uniform JSON Schema data model alongside its native
     upstream schema format.
  3. Writes `platforms/<name>/models/manifest.json` recording SHA-256 digests and
     upstream provenance for all model files and the 4 generated `.ttl` files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import rdflib
import yaml
from rdflib import OWL, RDF, RDFS, SKOS, Namespace, URIRef

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[2]
PLATFORMS_DIR = REPO_ROOT / "platforms"
REGISTRY_PATH = THIS_DIR / "schemas_registry.json"

SH = Namespace("http://www.w3.org/ns/shacl#")
SCHEMA = Namespace("http://schema.org/")
DCT = Namespace("http://purl.org/dc/terms/")
XSD_NS = "http://www.w3.org/2001/XMLSchema#"

MAX_RAW_SCHEMA_BYTES = 1_500_000

# Duplicate / secondary huge specs skipped when a primary spec is already vendored.
SKIP_DUPLICATE_URLS: set[str] = {
    "https://raw.githubusercontent.com/github/rest-api-description/main/descriptions-next/api.github.com/api.github.com.json",
    "https://raw.githubusercontent.com/octokit/graphql-schema/main/schema.json",
    "https://raw.githubusercontent.com/octokit/graphql-schema/main/schema.graphql",
    "https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/api/openapi/openapi_v2.yaml",
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalize_lf_if_text(raw: bytes) -> bytes:
    if b"\x00" in raw[:4096]:
        return raw
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def _http_get(url: str, *, max_bytes: int | None = None, timeout: int = 90) -> bytes:
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Unsupported URL scheme: {url!r}")
    headers = {"User-Agent": "open-pulse-sources-model-sync/1.0"}
    if max_bytes is not None:
        headers["Range"] = f"bytes=0-{max_bytes - 1}"
    req = urllib.request.Request(url, headers=headers)  # noqa: S310
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read(max_bytes) if max_bytes is not None else resp.read()


def _collect_openapi_refs(node: Any, out: set[tuple[str, str]]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/"):
            parts = ref.split("/")
            if len(parts) >= 4:
                out.add((parts[2], parts[3]))
        for val in node.values():
            _collect_openapi_refs(val, out)
    elif isinstance(node, list):
        for item in node:
            _collect_openapi_refs(item, out)


def _select_openapi_paths(slug: str, paths: dict[str, Any]) -> dict[str, Any]:
    selected: dict[str, Any] = {}
    if slug == "github":
        exact = {
            "/repos/{owner}/{repo}",
            "/repos/{owner}/{repo}/contributors",
            "/repos/{owner}/{repo}/languages",
            "/repos/{owner}/{repo}/releases",
            "/repos/{owner}/{repo}/tags",
            "/repos/{owner}/{repo}/topics",
            "/repos/{owner}/{repo}/community/profile",
            "/users/{username}",
            "/users/{username}/social_accounts",
            "/orgs/{org}",
        }
        for route in sorted(paths):
            if route in exact:
                op = paths[route]
                selected[route] = {"get": op["get"]} if "get" in op else op
    elif slug == "gitlab":
        prefixes = (
            "/api/v4/projects",
            "/projects",
            "/api/v4/groups",
            "/groups",
            "/api/v4/users",
            "/users",
        )
        for route in sorted(paths):
            if route.startswith(prefixes) and route.count("/") <= 5:
                op = paths[route]
                if isinstance(op, dict) and "get" in op:
                    selected[route] = {"get": op["get"]}
    elif slug == "orkg":
        prefixes = (
            "/api/papers",
            "/api/resources",
            "/api/statements",
            "/api/predicates",
            "/api/classes",
            "/api/comparisons",
            "/api/observatories",
            "/api/organizations",
            "/api/contributors",
            "/api/research-fields",
        )
        for route in sorted(paths):
            if route.startswith(prefixes) and route.count("/") <= 4:
                op = paths[route]
                if isinstance(op, dict) and "get" in op:
                    selected[route] = {"get": op["get"]}
    else:
        for route in sorted(paths)[:40]:
            op = paths[route]
            if isinstance(op, dict) and "get" in op:
                selected[route] = {"get": op["get"]}
    return selected


def _slice_large_openapi(slug: str, raw: bytes, url: str) -> bytes:
    text = raw.decode("utf-8")
    if url.endswith((".yaml", ".yml")):
        spec = yaml.safe_load(text)
    else:
        spec = json.loads(text)

    paths = spec.get("paths") or {}
    kept_paths = _select_openapi_paths(slug, paths)
    components_src = spec.get("components") or {}

    queue: set[tuple[str, str]] = set()
    _collect_openapi_refs(kept_paths, queue)
    seen: set[tuple[str, str]] = set()
    kept_components: dict[str, dict[str, Any]] = {}

    while queue:
        section, key = queue.pop()
        if (section, key) in seen:
            continue
        seen.add((section, key))
        sec_map = components_src.get(section)
        if isinstance(sec_map, dict) and key in sec_map:
            target_obj = sec_map[key]
            kept_components.setdefault(section, {})[key] = target_obj
            new_refs: set[tuple[str, str]] = set()
            _collect_openapi_refs(target_obj, new_refs)
            queue.update(new_refs - seen)

    sliced = {
        "openapi": spec.get("openapi", "3.0.3"),
        "info": spec.get("info", {}),
        "x-openpulse-slice": {
            "source_url": url,
            "upstream_bytes": len(raw),
            "upstream_sha256": _sha256(raw),
            "kept_paths_count": len(kept_paths),
            "kept_component_schemas_count": len(kept_components.get("schemas", {})),
        },
        "paths": kept_paths,
        "components": {
            sec: dict(sorted(items.items()))
            for sec, items in sorted(kept_components.items())
        },
    }
    return (json.dumps(sliced, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _extract_csv_header(raw_chunk: bytes) -> bytes:
    text = raw_chunk.decode("utf-8-sig", errors="replace")
    first_line = text.splitlines()[0].strip() if text.splitlines() else ""
    return (first_line + "\n").encode("utf-8")


def _infer_json_schema_from_value(val: Any) -> dict[str, Any]:
    if val is None:
        return {}
    if isinstance(val, bool):
        return {"type": "boolean"}
    if isinstance(val, int):
        return {"type": "integer"}
    if isinstance(val, float):
        return {"type": "number"}
    if isinstance(val, str):
        return {"type": "string"}
    if isinstance(val, list):
        non_null = [x for x in val if x is not None]
        item_schema = _infer_json_schema_from_value(non_null[0]) if non_null else {}
        return {"type": "array", "items": item_schema}
    if isinstance(val, dict):
        props = {
            k: _infer_json_schema_from_value(v)
            for k, v in sorted(val.items())
        }
        return {"type": "object", "properties": props, "additionalProperties": True}
    return {}


def _build_probe_inferred_schema(slug: str, entry: dict[str, Any]) -> bytes:
    defs: dict[str, Any] = {}
    for probe in entry.get("verified_probe_endpoints", []):
        if probe.get("http_status", 200) != 200:
            continue
        url = probe["url"]
        name = probe.get("name", "item")
        try:
            raw = _http_get(url, timeout=30)
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            continue
        sample = None
        if isinstance(payload, list) and payload:
            sample = payload[0]
        elif isinstance(payload, dict):
            docs = payload.get("docs") or payload.get("data") or payload.get("results")
            sample = docs[0] if isinstance(docs, list) and docs else payload
        if isinstance(sample, dict):
            defs[name] = _infer_json_schema_from_value(sample)

    schema_doc = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://openpulse.science/ontology/platforms/{slug}/inferred-wire.schema.json",
        "title": f"{slug} Inferred Wire JSON Schema",
        "description": (
            f"Deterministically inferred from verified public GET probe endpoints for {slug} "
            "(platform publishes no official upstream machine-readable schema)."
        ),
        "$defs": defs,
    }
    return (json.dumps(schema_doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _xsd_to_json_type(xsd_local: str) -> dict[str, Any]:
    if xsd_local in ("integer", "int", "long", "nonNegativeInteger", "positiveInteger"):
        return {"type": "integer"}
    if xsd_local in ("decimal", "double", "float"):
        return {"type": "number"}
    if xsd_local == "boolean":
        return {"type": "boolean"}
    if xsd_local == "dateTime":
        return {"type": "string", "format": "date-time"}
    if xsd_local == "date":
        return {"type": "string", "format": "date"}
    if xsd_local == "anyURI":
        return {"type": "string", "format": "uri"}
    return {"type": "string"}


def compile_platform_model_json_schema(
    slug: str,
    prefix: str,
    ns_iri: str,
    combined_ttl: Path,
) -> bytes:
    """Deterministically compile `platform-model.schema.json` from `<slug>-combined.ttl`."""
    g = rdflib.Graph()
    g.parse(str(combined_ttl), format="turtle")

    ont_uri = URIRef(ns_iri.rstrip("#"))
    title = str(
        g.value(ont_uri, DCT.title)
        or g.value(URIRef(ns_iri), DCT.title)
        or f"Open Pulse Platform Data Model — {slug}",
    )
    abstract = str(
        g.value(ont_uri, DCT.abstract)
        or g.value(ont_uri, RDFS.comment)
        or f"Source-faithful JSON Schema model corresponding to {ns_iri}.",
    )

    shape_by_target: dict[str, URIRef] = {}
    shape_target_class: dict[URIRef, str] = {}
    for s_uri in g.subjects(RDF.type, SH.NodeShape):
        if not isinstance(s_uri, URIRef) or not str(s_uri).startswith(ns_iri):
            continue
        t_cls = g.value(s_uri, SH.targetClass)
        if isinstance(t_cls, URIRef) and str(t_cls).startswith(ns_iri):
            cname = str(t_cls)[len(ns_iri) :]
            shape_by_target[cname] = s_uri
            shape_target_class[s_uri] = cname

    defs: dict[str, Any] = {}

    # 1. Closed Enumerations
    enum_classes = sorted(
        (
            str(s)[len(ns_iri) :]
            for s in g.subjects(RDFS.subClassOf, SCHEMA.Enumeration)
            if isinstance(s, URIRef) and str(s).startswith(ns_iri)
        ),
    )
    for ename in enum_classes:
        e_uri = URIRef(f"{ns_iri}{ename}")
        notations = sorted(
            {
                str(g.value(member, SKOS.notation) or str(member)[len(ns_iri) :])
                for member in g.subjects(RDF.type, e_uri)
                if isinstance(member, URIRef)
            },
        )
        edef: dict[str, Any] = {
            "type": "string",
            "title": str(g.value(e_uri, SKOS.prefLabel) or g.value(e_uri, RDFS.label) or ename),
        }
        edesc = g.value(e_uri, SKOS.definition) or g.value(e_uri, RDFS.comment)
        if edesc:
            edef["description"] = str(edesc)
        if notations:
            edef["enum"] = notations
        defs[ename] = edef

    # 2. Domain / Entity Classes + SHACL Property Shapes
    all_classes = sorted(
        {
            str(s)[len(ns_iri) :]
            for s in (set(g.subjects(RDF.type, OWL.Class)) | set(g.subjects(RDF.type, RDFS.Class)))
            if isinstance(s, URIRef)
            and str(s).startswith(ns_iri)
            and (s, RDFS.subClassOf, SCHEMA.Enumeration) not in g
        },
    )
    for cname in all_classes:
        c_uri = URIRef(f"{ns_iri}{cname}")
        c_title = str(g.value(c_uri, SKOS.prefLabel) or g.value(c_uri, RDFS.label) or cname)
        c_desc = g.value(c_uri, SKOS.definition) or g.value(c_uri, RDFS.comment)
        props_out: dict[str, Any] = {}
        required_fields: list[str] = []

        shape_uri = shape_by_target.get(cname)
        if shape_uri is not None:
            prop_nodes = list(g.objects(shape_uri, SH.property))
            for pnode in prop_nodes:
                path = g.value(pnode, SH.path)
                if not isinstance(path, URIRef) or not str(path).startswith(ns_iri):
                    continue
                wire_key = str(g.value(pnode, SH.name) or str(path)[len(ns_iri) :])

                dt = g.value(pnode, SH.datatype)
                nested = g.value(pnode, SH.node)
                cls_constraint = g.value(pnode, SH["class"])
                in_head = g.value(pnode, SH["in"])

                base_schema: dict[str, Any]
                if isinstance(nested, URIRef) and nested in shape_target_class:
                    base_schema = {"$ref": f"#/$defs/{shape_target_class[nested]}"}
                elif isinstance(cls_constraint, URIRef) and str(cls_constraint).startswith(ns_iri):
                    ref_cls = str(cls_constraint)[len(ns_iri) :]
                    base_schema = {"$ref": f"#/$defs/{ref_cls}"}
                elif isinstance(dt, URIRef) and str(dt).startswith(XSD_NS):
                    base_schema = _xsd_to_json_type(str(dt)[len(XSD_NS) :])
                else:
                    rng = g.value(path, RDFS.range)
                    if isinstance(rng, URIRef) and str(rng).startswith(XSD_NS):
                        base_schema = _xsd_to_json_type(str(rng)[len(XSD_NS) :])
                    elif isinstance(rng, URIRef) and str(rng).startswith(ns_iri):
                        base_schema = {"$ref": f"#/$defs/{str(rng)[len(ns_iri):]}"}
                    elif (path, RDF.type, OWL.ObjectProperty) in g:
                        base_schema = {"type": "object", "additionalProperties": True}
                    else:
                        base_schema = {}

                if in_head is not None:
                    items_list = [str(v) for v in rdflib.collection.Collection(g, in_head)]
                    if items_list:
                        base_schema = {"type": "string", "enum": items_list}

                max_c = g.value(pnode, SH.maxCount)
                min_c = g.value(pnode, SH.minCount)
                if min_c is not None and int(str(min_c)) >= 1:
                    required_fields.append(wire_key)

                if max_c is not None and int(str(max_c)) == 1:
                    field_schema = dict(base_schema)
                elif base_schema:
                    field_schema = {
                        "anyOf": [
                            base_schema,
                            {"type": "array", "items": base_schema},
                        ],
                    }
                else:
                    field_schema = {}

                p_desc = (
                    g.value(pnode, SH.description)
                    or g.value(path, SKOS.definition)
                    or g.value(path, RDFS.comment)
                )
                trap_notes = [
                    str(note)
                    for note in g.objects(path, SKOS.editorialNote)
                    if "TRAP:" in str(note)
                ]
                desc_parts = [str(p_desc)] if p_desc else []
                desc_parts.extend(trap_notes)
                if desc_parts:
                    field_schema["description"] = " | ".join(desc_parts)

                props_out[wire_key] = field_schema

        cdef: dict[str, Any] = {
            "type": "object",
            "title": c_title,
            "additionalProperties": True,
            "properties": dict(sorted(props_out.items())),
        }
        if c_desc:
            cdef["description"] = str(c_desc)
        if required_fields:
            cdef["required"] = sorted(set(required_fields))
        defs[cname] = cdef

    doc = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://openpulse.science/ontology/platforms/{slug}/platform-model.schema.json",
        "title": title,
        "description": abstract,
        "x-platform": slug,
        "x-ontology-prefix": prefix,
        "x-ontology-iri": ns_iri,
        "$defs": defs,
    }
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _safe_filename(idx: int, url: str, kind: str, *, sliced: bool = False, csv_header: bool = False) -> str:
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", tail).strip("_")
    if not base or base in ("api", "api-docs", "swagger-docs", "v1"):
        ext = ".yaml" if "yaml" in kind.lower() else ".json"
        base = f"{base or 'openapi'}{ext}"
    if "." not in base:
        if "xsd" in kind.lower() or "xml" in kind.lower():
            base += ".xsd"
        elif "ttl" in kind.lower() or "rdf" in kind.lower() or "owl" in kind.lower():
            base += ".ttl"
        else:
            base += ".json"
    if sliced:
        stem, _, _ = base.rpartition(".")
        base = f"{stem or base}.slice.json"
    elif csv_header:
        stem = base[:-4] if base.lower().endswith(".csv") else base
        base = f"{stem}.header.csv"
    return f"{idx:02d}_{base[:72]}"


def sync_one_platform(slug: str, entry: dict[str, Any]) -> dict[str, Any]:
    plat_dir = PLATFORMS_DIR / slug
    models_dir = plat_dir / "models"
    models_dir.mkdir(parents=True, exist_ok=True)

    # Clean old model files before regenerating deterministically
    for existing in models_dir.iterdir():
        if existing.is_file():
            existing.unlink()

    prefix = entry["prefix"]
    ns_iri = entry["ontology_iri"]
    combined_ttl = plat_dir / f"{slug}-combined.ttl"

    model_files: list[dict[str, Any]] = []
    external_large_schemas: list[dict[str, Any]] = []

    # 1. Compile uniform platform-model.schema.json from the platform's combined TTL
    pmodel_bytes = compile_platform_model_json_schema(slug, prefix, ns_iri, combined_ttl)
    pmodel_path = models_dir / "platform-model.schema.json"
    pmodel_path.write_bytes(pmodel_bytes)
    model_files.append(
        {
            "file": pmodel_path.name,
            "kind": "platform-json-schema",
            "format": "application/schema+json (draft 2020-12)",
            "source": f"{slug}-combined.ttl",
            "bytes": len(pmodel_bytes),
            "sha256": _sha256(pmodel_bytes),
            "sliced": False,
        },
    )

    # 2. Fetch or slice upstream schemas
    schemas = entry.get("verified_schemas", [])
    file_idx = 0
    for sc in schemas:
        url = sc["url"]
        kind = sc.get("kind", "schema")
        fmt = sc.get("format", "")
        reported_size = sc.get("size_bytes") or 0

        if "croissant" in kind.lower():
            continue
        if url in SKIP_DUPLICATE_URLS or (
            slug == "gharchive" and "rest-api-description" in url
        ):
            external_large_schemas.append(
                {
                    "url": url,
                    "kind": kind,
                    "format": fmt,
                    "reported_bytes": reported_size,
                    "reason": "companion_large_spec_referenced_by_url",
                },
            )
            continue

        is_csv = "csv" in kind.lower() or "csv" in fmt.lower()
        file_idx += 1
        if is_csv:
            chunk = _http_get(url, max_bytes=16384)
            out_bytes = _extract_csv_header(chunk)
            fname = _safe_filename(file_idx, url, kind, csv_header=True)
            (models_dir / fname).write_bytes(out_bytes)
            model_files.append(
                {
                    "file": fname,
                    "kind": "csv-header-schema",
                    "format": "text/csv (header row)",
                    "source_url": url,
                    "bytes": len(out_bytes),
                    "sha256": _sha256(out_bytes),
                    "sliced": True,
                },
            )
            continue

        raw = _http_get(url)
        is_openapi = "openapi" in kind.lower() or "swagger" in kind.lower()
        if len(raw) > MAX_RAW_SCHEMA_BYTES and is_openapi:
            out_bytes = _slice_large_openapi(slug, raw, url)
            fname = _safe_filename(file_idx, url, kind, sliced=True)
            (models_dir / fname).write_bytes(out_bytes)
            model_files.append(
                {
                    "file": fname,
                    "kind": kind,
                    "format": "openapi-3.x-domain-slice-json",
                    "source_url": url,
                    "upstream_bytes": len(raw),
                    "upstream_sha256": _sha256(raw),
                    "bytes": len(out_bytes),
                    "sha256": _sha256(out_bytes),
                    "sliced": True,
                },
            )
        elif len(raw) > MAX_RAW_SCHEMA_BYTES:
            external_large_schemas.append(
                {
                    "url": url,
                    "kind": kind,
                    "format": fmt,
                    "upstream_bytes": len(raw),
                    "upstream_sha256": _sha256(raw),
                    "reason": "exceeds_1.5mb_git_threshold",
                },
            )
            file_idx -= 1
        else:
            out_bytes = _normalize_lf_if_text(raw)
            fname = _safe_filename(file_idx, url, kind)
            (models_dir / fname).write_bytes(out_bytes)
            model_files.append(
                {
                    "file": fname,
                    "kind": kind,
                    "format": fmt,
                    "source_url": url,
                    "bytes": len(out_bytes),
                    "sha256": _sha256(out_bytes),
                    "sliced": False,
                },
            )

    # 3. Probe-only platform fallback (e.g., oamonitor)
    if not schemas:
        inferred_bytes = _build_probe_inferred_schema(slug, entry)
        fname = f"01_{slug}_wire.inferred.schema.json"
        (models_dir / fname).write_bytes(inferred_bytes)
        model_files.append(
            {
                "file": fname,
                "kind": "probe-inferred-json-schema",
                "format": "application/schema+json (draft 2020-12)",
                "source_url": entry["verified_probe_endpoints"][0]["url"],
                "bytes": len(inferred_bytes),
                "sha256": _sha256(inferred_bytes),
                "sliced": False,
            },
        )

    ttl_entries = []
    for suffix in ("definitions", "enumerations", "shapes", "combined"):
        tpath = plat_dir / f"{slug}-{suffix}.ttl"
        tb = tpath.read_bytes()
        ttl_entries.append(
            {
                "file": f"../{tpath.name}",
                "role": suffix,
                "bytes": len(tb),
                "sha256": _sha256(tb),
            },
        )

    manifest = {
        "platform": slug,
        "prefix": prefix,
        "ontology_iri": ns_iri,
        "primary_schema_strategy": entry["primary_schema_strategy"],
        "generated_ttl_files": ttl_entries,
        "model_files": model_files,
        "external_large_schemas": external_large_schemas,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    (models_dir / "manifest.json").write_bytes(manifest_bytes)
    total_bytes = sum(m["bytes"] for m in model_files) + len(manifest_bytes)
    return {
        "platform": slug,
        "files_count": len(model_files) + 1,
        "bytes": total_bytes,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platforms",
        nargs="*",
        default=None,
        help="Optional subset of platform slugs (defaults to all 33)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Parallel worker count across platforms",
    )
    args = parser.parse_args(argv)

    reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    platforms_map = reg["platforms"]
    slugs = args.platforms or sorted(platforms_map)

    summaries: list[dict[str, Any]] = []
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {
            pool.submit(sync_one_platform, slug, platforms_map[slug]): slug
            for slug in slugs
        }
        for fut in as_completed(futs):
            slug = futs[fut]
            try:
                res = fut.result()
                summaries.append(res)
                print(
                    f"  [OK] {slug:26s} -> {res['files_count']:2d} model files "
                    f"({res['bytes'] / 1024:7.1f} KiB)",
                )
            except Exception as exc:
                failures.append(f"{slug}: {exc}")
                print(f"  [ERR] {slug}: {exc}", file=sys.stderr)

    total_b = sum(s["bytes"] for s in summaries)
    total_f = sum(s["files_count"] for s in summaries)
    print(
        f"\nSynced {len(summaries)}/{len(slugs)} platforms: "
        f"{total_f} files ({total_b / 1024 / 1024:.2f} MiB total).",
    )
    if failures:
        for f in failures:
            print("FAILURE:", f, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
