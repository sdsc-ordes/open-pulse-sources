"""Method 1: Deterministic OpenAPI 3.x / JSON Schema -> 4-file Platform Ontology Turtle compiler.

Compiles upstream OpenAPI / JSON Schema specifications directly into:
  - <platform>-definitions.ttl
  - <platform>-enumerations.ttl
  - <platform>-shapes.ttl
  - <platform>-combined.ttl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from turtle_emitter import (
    ClassIR,
    EnumIR,
    EnumMemberIR,
    PlatformIR,
    PropertyIR,
    ShapeFieldIR,
    ShapeIR,
    apply_overlay,
    pascal_case,
    safe_local_token,
    write_platform_bundle,
)


def fetch_or_load_json(source: str, cache_dir: Path) -> dict[str, Any]:
    if source.startswith(("http://", "https://")):
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:8]
        base = source.rstrip("/").rsplit("/", 1)[-1] or "schema.json"
        cached = cache_dir / f"{digest}_{base}"
        if not cached.is_file():
            req = urllib.request.Request(  # noqa: S310
                source,
                headers={"User-Agent": "open-pulse-platform-ontology-compiler/1.0"},
            )
            with urllib.request.urlopen(req, timeout=90) as resp:  # noqa: S310
                cached.write_bytes(resp.read())
        return json.loads(cached.read_text(encoding="utf-8"))
    return json.loads(Path(source).read_text(encoding="utf-8"))


class OpenAPICompiler:
    def __init__(self, spec: dict[str, Any], config: dict[str, Any]) -> None:
        self.spec = spec
        self.config = config
        self.components: dict[str, dict[str, Any]] = (
            spec.get("components", {}).get("schemas", {})
            or spec.get("$defs", {})
            or spec.get("definitions", {})
        )
        self.aliases: dict[str, str] = dict(config.get("schema_class_aliases", {}))
        self.inline_aliases: dict[str, str] = dict(config.get("inline_class_aliases", {}))
        self.ir = PlatformIR(
            platform=config["platform"],
            prefix=config["prefix"],
            ontology_iri=config["ontology_iri"],
            title=f"{config['title']} (Method 1: OpenAPI Schema)",
            abstract=config["abstract"],
            see_also=list(config.get("see_also", [])),
        )
        self._compiled_classes: set[str] = set()
        self._enum_by_values: dict[tuple[str, ...], str] = {}

    def resolve_ref(self, ref: str) -> tuple[str, dict[str, Any]]:
        key = ref.rsplit("/", 1)[-1]
        return key, self.components.get(key, {})

    def canonical_class_name(self, schema_key: str) -> str:
        if schema_key in self.aliases:
            return self.aliases[schema_key]
        stripped = schema_key.removeprefix("nullable-")
        if stripped in self.aliases:
            return self.aliases[stripped]
        return pascal_case(stripped)

    def unwrap_schema(self, schema: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
        """Resolve `$ref` and collapse nullable `anyOf`/`oneOf`/`allOf` wrappers."""
        if "$ref" in schema:
            key, target = self.resolve_ref(schema["$ref"])
            return key, target

        branches: list[dict[str, Any]] = []
        ref_keys: list[str] = []
        for keyword in ("allOf", "oneOf", "anyOf"):
            for sub in schema.get(keyword, []):
                if not isinstance(sub, dict):
                    continue
                if sub.get("type") == "null":
                    continue
                if "$ref" in sub:
                    rk, rt = self.resolve_ref(sub["$ref"])
                    if rt.get("type") == "null":
                        continue
                    ref_keys.append(rk)
                    branches.append(rt)
                else:
                    branches.append(sub)

        if len(ref_keys) == 1 and len(branches) == 1 and not schema.get("properties"):
            return ref_keys[0], branches[0]

        if branches:
            merged: dict[str, Any] = {
                "type": schema.get("type"),
                "description": schema.get("description", ""),
                "properties": dict(schema.get("properties", {})),
            }
            types: list[str] = []
            enums: list[str] = []
            formats: list[str] = []
            for br in branches:
                _, unwrapped = self.unwrap_schema(br)
                if isinstance(unwrapped.get("properties"), dict):
                    for pk, pv in unwrapped["properties"].items():
                        merged["properties"].setdefault(pk, pv)
                    merged["type"] = "object"
                btype = unwrapped.get("type")
                if isinstance(btype, list):
                    types.extend(t for t in btype if t != "null")
                elif isinstance(btype, str) and btype != "null":
                    types.append(btype)
                if unwrapped.get("format"):
                    formats.append(unwrapped["format"])
                if isinstance(unwrapped.get("enum"), list):
                    enums.extend(str(v) for v in unwrapped["enum"] if v is not None)
                if not merged["description"] and unwrapped.get("description"):
                    merged["description"] = unwrapped["description"]
            if not merged["type"] and types:
                uniq = list(dict.fromkeys(types))
                merged["type"] = uniq[0] if len(uniq) == 1 else uniq
            if formats and "format" not in merged:
                merged["format"] = formats[0]
            if enums and "enum" not in merged:
                merged["enum"] = list(dict.fromkeys(enums))
            return None, merged

        return None, schema

    def _register_enum(self, prop_name: str, values: list[str], description: str) -> str:
        clean_vals = list(dict.fromkeys(str(v) for v in values if v is not None and str(v) != ""))
        sig = tuple(clean_vals)
        if sig in self._enum_by_values:
            return self._enum_by_values[sig]
        base = pascal_case(prop_name)
        enum_name = f"{base}Enumeration"
        idx = 2
        while enum_name in self.ir.enumerations:
            enum_name = f"{base}{idx}Enumeration"
            idx += 1
        members = [
            EnumMemberIR(
                local_id=safe_local_token(f"{prop_name}_{val}"),
                notation=val,
                definition=f"Wire value '{val}' for {self.ir.prefix}:{prop_name}.",
            )
            for val in clean_vals
        ]
        self.ir.enumerations[enum_name] = EnumIR(
            name=enum_name,
            label=f"{self.config['platform'].title()} {base} Enumeration",
            definition=description or f"Allowed wire values for {self.ir.prefix}:{prop_name}.",
            members=members,
        )
        self._enum_by_values[sig] = enum_name
        return enum_name

    def _ensure_property(
        self,
        prop_name: str,
        description: str,
        *,
        is_object: bool,
        datatypes: list[str],
        range_class: str | None = None,
    ) -> None:
        existing = self.ir.properties.get(prop_name)
        if existing is None:
            self.ir.properties[prop_name] = PropertyIR(
                name=prop_name,
                label=prop_name,
                definition=description or f"Wire property '{prop_name}' in {self.config['platform']} API.",
                is_object=is_object,
                datatypes=list(datatypes),
                range_classes=[range_class] if range_class else [],
            )
            return
        if description and existing.definition.startswith("Wire property '"):
            existing.definition = description
        if is_object:
            existing.is_object = True
        for dt in datatypes:
            if dt not in existing.datatypes:
                existing.datatypes.append(dt)
        if range_class and range_class not in existing.range_classes:
            existing.range_classes.append(range_class)

    def _scalar_types(self, prop_schema: dict[str, Any]) -> tuple[list[str], bool]:
        raw_type = prop_schema.get("type")
        types = (
            [t for t in raw_type if t != "null"]
            if isinstance(raw_type, list)
            else ([raw_type] if isinstance(raw_type, str) and raw_type != "null" else [])
        )
        fmt = prop_schema.get("format", "")
        if fmt == "date-time":
            return ["xsd:dateTime", "xsd:string"], True
        if fmt == "date":
            return ["xsd:string"], False
        dts: list[str] = []
        for t in types:
            if t == "string":
                dts.append("xsd:string")
            elif t == "integer":
                dts.append("xsd:integer")
            elif t == "number":
                dts.append("xsd:decimal")
            elif t == "boolean":
                dts.append("xsd:boolean")
        return list(dict.fromkeys(dts)), False

    def compile_object_class(
        self,
        class_name: str,
        schema: dict[str, Any],
        source_note: str,
    ) -> str:
        shape_name = f"{class_name}Shape"
        props = schema.get("properties", {})
        if not isinstance(props, dict) or not props:
            return shape_name

        if class_name not in self.ir.classes:
            desc = schema.get("description") or f"{class_name} resource ({source_note})."
            self.ir.classes[class_name] = ClassIR(
                name=class_name,
                label=f"{self.config.get('brand', self.config['platform'])} {class_name}",
                definition=desc,
            )
        if shape_name not in self.ir.shapes:
            self.ir.shapes[shape_name] = ShapeIR(
                name=shape_name,
                target_class=class_name,
                label=f"{class_name} Shape",
                comment=f"Open SHACL shape deterministically compiled from OpenAPI ({source_note}).",
            )

        guard_key = f"{class_name}:{len(props)}:{','.join(sorted(props)[:5])}"
        if guard_key in self._compiled_classes:
            return shape_name
        self._compiled_classes.add(guard_key)

        shape_ir = self.ir.shapes[shape_name]
        for prop_name, raw_prop in sorted(props.items()):
            if not isinstance(raw_prop, dict):
                continue
            sfield = self._compile_property(class_name, prop_name, raw_prop)
            if prop_name not in shape_ir.fields:
                shape_ir.fields[prop_name] = sfield
        return shape_name

    def _compile_property(
        self,
        parent_class: str,
        prop_name: str,
        raw_prop: dict[str, Any],
    ) -> ShapeFieldIR:
        ref_key, prop_schema = self.unwrap_schema(raw_prop)
        desc = raw_prop.get("description") or prop_schema.get("description") or ""

        is_array = prop_schema.get("type") == "array" or (
            isinstance(prop_schema.get("type"), list) and "array" in prop_schema["type"]
        )
        max_count = None if is_array else 1

        target_schema = prop_schema
        if is_array:
            items = prop_schema.get("items", {})
            ref_key, target_schema = (
                self.unwrap_schema(items) if isinstance(items, dict) else (None, {})
            )

        nested_props = target_schema.get("properties")
        is_obj = (
            target_schema.get("type") == "object"
            or (isinstance(target_schema.get("type"), list) and "object" in target_schema["type"])
            or bool(nested_props)
        )

        if is_obj:
            if isinstance(nested_props, dict) and nested_props:
                inline_key = f"{parent_class}.{prop_name}"
                if ref_key:
                    nested_cls = self.canonical_class_name(ref_key)
                elif inline_key in self.inline_aliases:
                    nested_cls = self.inline_aliases[inline_key]
                else:
                    nested_cls = pascal_case(f"{parent_class}_{prop_name}")
                nested_shape = self.compile_object_class(
                    nested_cls,
                    target_schema,
                    ref_key or inline_key,
                )
                self._ensure_property(
                    prop_name,
                    desc,
                    is_object=True,
                    datatypes=[],
                    range_class=nested_cls,
                )
                return ShapeFieldIR(
                    name=prop_name,
                    nested_shape=nested_shape,
                    max_count=max_count,
                )

            self._ensure_property(prop_name, desc, is_object=True, datatypes=[])
            return ShapeFieldIR(
                name=prop_name,
                is_untyped_object=True,
                max_count=max_count,
            )

        dts, is_dt = self._scalar_types(target_schema)
        raw_enum = target_schema.get("enum")
        in_values: list[str] = []
        if isinstance(raw_enum, list):
            str_vals = [str(v) for v in raw_enum if isinstance(v, str) and v != ""]
            if str_vals and ("xsd:string" in dts or not dts):
                dts = dts or ["xsd:string"]
                in_values = list(dict.fromkeys(str_vals))
                self._register_enum(prop_name, in_values, desc)

        self._ensure_property(prop_name, desc, is_object=False, datatypes=dts)
        min_inc = target_schema.get("minimum") if dts == ["xsd:integer"] else None
        return ShapeFieldIR(
            name=prop_name,
            datatypes=dts,
            is_datetime=is_dt,
            in_values=in_values,
            max_count=max_count,
            min_inclusive=int(min_inc) if isinstance(min_inc, int) else None,
        )

    def compile_json_schemas(self, cache_dir: Path) -> int:
        compiled = 0
        for entry in self.config.get("json_schemas", []):
            doc = fetch_or_load_json(entry["source"], cache_dir)
            saved_components = self.components
            merged_defs: dict[str, dict[str, Any]] = {}
            for dep_src in entry.get("defs_sources", []):
                dep_doc = fetch_or_load_json(dep_src, cache_dir)
                merged_defs.update(
                    dep_doc.get("components", {}).get("schemas", {})
                    or dep_doc.get("$defs", {})
                    or dep_doc.get("definitions", {}),
                )
            merged_defs.update(
                doc.get("components", {}).get("schemas", {})
                or doc.get("$defs", {})
                or doc.get("definitions", {}),
            )
            self.components = merged_defs
            try:
                def_key = entry.get("def_key")
                target_schema = self.components[def_key] if def_key else doc
                _, unwrapped = self.unwrap_schema(target_schema)
                self.compile_object_class(
                    entry["target_class"],
                    unwrapped,
                    entry.get("label", entry["source"]),
                )
                compiled += 1
            finally:
                self.components = saved_components
        return compiled

    def compile_rdf_schemas(self, cache_dir: Path) -> int:
        entries = self.config.get("rdf_schemas", [])
        if not entries:
            return 0
        import rdflib
        from rdflib import OWL, RDF, RDFS, SKOS, URIRef

        compiled = 0
        for entry in entries:
            src = entry["source"]
            src_ns = entry["source_namespace"]
            g = rdflib.Graph()
            if src.startswith(("http://", "https://")):
                cache_dir.mkdir(parents=True, exist_ok=True)
                fname = src.rstrip("/").rsplit("/", 1)[-1] or "upstream.ttl"
                cached = cache_dir / fname
                if not cached.is_file():
                    req = urllib.request.Request(  # noqa: S310
                        src,
                        headers={"User-Agent": "open-pulse-platform-ontology-compiler/1.0"},
                    )
                    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                        cached.write_bytes(resp.read())
                g.parse(str(cached), format="turtle")
            else:
                g.parse(str(Path(src)), format="turtle")

            cls_subjects = set(g.subjects(RDF.type, OWL.Class)) | set(
                g.subjects(RDF.type, RDFS.Class),
            )
            for c_uri in sorted(cls_subjects, key=str):
                if not isinstance(c_uri, URIRef) or not str(c_uri).startswith(src_ns):
                    continue
                cname = pascal_case(str(c_uri)[len(src_ns) :])
                lbl = str(
                    g.value(c_uri, SKOS.prefLabel)
                    or g.value(c_uri, RDFS.label)
                    or cname,
                )
                desc = str(
                    g.value(c_uri, SKOS.definition)
                    or g.value(c_uri, RDFS.comment)
                    or f"{cname} class from upstream RDF schema.",
                )
                self.ir.classes.setdefault(
                    cname,
                    ClassIR(name=cname, label=lbl, definition=desc),
                )
                sname = f"{cname}Shape"
                self.ir.shapes.setdefault(
                    sname,
                    ShapeIR(
                        name=sname,
                        target_class=cname,
                        label=f"{cname} Shape",
                        comment=f"Compiled from upstream RDF class {cname}.",
                    ),
                )

            prop_subjects = (
                set(g.subjects(RDF.type, RDF.Property))
                | set(g.subjects(RDF.type, OWL.DatatypeProperty))
                | set(g.subjects(RDF.type, OWL.ObjectProperty))
            )
            fallback_shape = self.ir.shapes.get(
                f"{entry.get('default_domain_class', 'Entity')}Shape",
            )
            if fallback_shape is None and entry.get("default_domain_class"):
                dc = entry["default_domain_class"]
                self.ir.classes.setdefault(
                    dc,
                    ClassIR(
                        name=dc,
                        label=dc,
                        definition=f"Default domain container class {dc}.",
                    ),
                )
                fallback_shape = ShapeIR(
                    name=f"{dc}Shape",
                    target_class=dc,
                    label=f"{dc} Shape",
                    comment=f"Container shape for {dc} properties without explicit rdfs:domain.",
                )
                self.ir.shapes[fallback_shape.name] = fallback_shape

            for p_uri in sorted(prop_subjects, key=str):
                if not isinstance(p_uri, URIRef) or not str(p_uri).startswith(src_ns):
                    continue
                pname = str(p_uri)[len(src_ns) :]
                is_obj = (p_uri, RDF.type, OWL.ObjectProperty) in g
                rng = g.value(p_uri, RDFS.range)
                dts: list[str] = []
                nested_shape: str | None = None
                range_cls: str | None = None
                if isinstance(rng, URIRef):
                    rs = str(rng)
                    if rs.startswith("http://www.w3.org/2001/XMLSchema#"):
                        dts = [f"xsd:{rs.rsplit('#', 1)[-1]}"]
                    elif rs.startswith(src_ns):
                        is_obj = True
                        range_cls = pascal_case(rs[len(src_ns) :])
                        if f"{range_cls}Shape" in self.ir.shapes:
                            nested_shape = f"{range_cls}Shape"
                desc = str(
                    g.value(p_uri, SKOS.definition)
                    or g.value(p_uri, RDFS.comment)
                    or f"Property '{pname}' from upstream RDF schema.",
                )
                self._ensure_property(
                    pname,
                    desc,
                    is_object=is_obj,
                    datatypes=dts or ([] if is_obj else ["xsd:string"]),
                    range_class=range_cls,
                )
                domains = [
                    pascal_case(str(d)[len(src_ns) :])
                    for d in g.objects(p_uri, RDFS.domain)
                    if isinstance(d, URIRef) and str(d).startswith(src_ns)
                ]
                target_shapes = [
                    self.ir.shapes[f"{d}Shape"]
                    for d in domains
                    if f"{d}Shape" in self.ir.shapes
                ] or ([fallback_shape] if fallback_shape is not None else [])
                for tshape in target_shapes:
                    tshape.fields.setdefault(
                        pname,
                        ShapeFieldIR(
                            name=pname,
                            datatypes=dts or ([] if is_obj else ["xsd:string"]),
                            nested_shape=nested_shape,
                            is_untyped_object=bool(is_obj and not nested_shape),
                            max_count=None,
                        ),
                    )
            compiled += 1
        return compiled

    def compile_all(self, cache_dir: Path) -> PlatformIR:
        paths = self.spec.get("paths", {})
        compiled_endpoints = 0
        for ep in self.config.get("openapi_endpoints", []):
            method = ep["method"].lower()
            route = ep["route"]
            class_name = ep["target_class"]
            op = paths.get(route, {}).get(method)
            if not op:
                raise KeyError(f"Endpoint {method.upper()} {route} not found in OpenAPI paths")
            resp_200 = op["responses"]["200"]["content"]["application/json"]["schema"]
            ref_key, unwrapped = self.unwrap_schema(resp_200)
            if unwrapped.get("type") == "array" and isinstance(unwrapped.get("items"), dict):
                ref_key, unwrapped = self.unwrap_schema(unwrapped["items"])
            self.compile_object_class(
                class_name,
                unwrapped,
                f"{method.upper()} {route}" + (f" -> {ref_key}" if ref_key else ""),
            )
            compiled_endpoints += 1

        json_schemas_compiled = self.compile_json_schemas(cache_dir)
        rdf_schemas_compiled = self.compile_rdf_schemas(cache_dir)
        # Prune any empty NodeShapes so shacl-shacl.ttl never warns on 0-property shapes
        self.ir.shapes = {k: v for k, v in self.ir.shapes.items() if v.fields}

        self.ir.diagnostics = {
            "method": "published_schema",
            "openapi_version": self.spec.get("info", {}).get("version"),
            "endpoints_compiled": compiled_endpoints,
            "json_schemas_compiled": json_schemas_compiled,
            "rdf_schemas_compiled": rdf_schemas_compiled,
            "classes_count": len(self.ir.classes),
            "shapes_count": len(self.ir.shapes),
            "properties_count": len(self.ir.properties),
            "enumerations_count": len(self.ir.enumerations),
        }
        return self.ir


def build_from_openapi(
    config_path: Path,
    out_dir: Path,
    *,
    cache_dir: Path,
    overlay_path: Path | None = None,
) -> PlatformIR:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    openapi_url = config.get("openapi_url")
    spec = fetch_or_load_json(openapi_url, cache_dir) if openapi_url else {}
    compiler = OpenAPICompiler(spec, config)
    ir = compiler.compile_all(cache_dir)
    if overlay_path is not None and overlay_path.is_file():
        apply_overlay(ir, overlay_path)
    write_platform_bundle(ir, out_dir)
    return ir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/platforms"))
    parser.add_argument("--overlay", type=Path, default=None)
    args = parser.parse_args(argv)
    ir = build_from_openapi(
        args.config,
        args.out_dir,
        cache_dir=args.cache_dir,
        overlay_path=args.overlay,
    )
    print(json.dumps(ir.diagnostics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
