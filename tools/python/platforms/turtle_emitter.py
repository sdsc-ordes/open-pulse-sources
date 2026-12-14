"""Deterministic Intermediate Representation (IR) and 4-file Turtle emitter for platform ontologies.

Shared by:
  - Method 1 (`from_openapi_schema.py`): compiles OpenAPI 3.x / JSON Schema specifications.
  - Method 2 (`from_api_probes.py`): compiles live HTTP GET wire JSON probe payloads.

Optionally merges a declarative semantic alignment overlay (`overlays/<platform>_overlay.json`)
carrying `pulse:`/`schema:` `skos:*Match` links and `TRAP:` `skos:editorialNote`s that cannot
be inferred from upstream wire structure alone.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_COMBINED_PREFIX_RE = re.compile(r"^@prefix\s+([\w-]*):\s*<([^>]*)>\s*\.\s*$")


def platform_source_files(platform_name: str) -> list[str]:
    """Ordered split Turtle files for one platform ontology package."""
    return [
        f"{platform_name}-definitions.ttl",
        f"{platform_name}-enumerations.ttl",
        f"{platform_name}-shapes.ttl",
    ]


def _split_prefixes(text: str) -> tuple[list[tuple[str, str, str]], str]:
    lines = text.splitlines()
    prefixes: list[tuple[str, str, str]] = []
    rest_start = 0
    for idx, line in enumerate(lines):
        if line.startswith("@prefix"):
            match = _COMBINED_PREFIX_RE.match(line)
            if not match:
                raise ValueError(f"Malformed @prefix line: {line!r}")
            prefixes.append((match.group(1), match.group(2), line))
            rest_start = idx + 1
        elif line.strip() == "":
            continue
        else:
            break
    rest = "\n".join(lines[rest_start:]).strip("\n")
    return prefixes, rest


def combine_platform_files(base_dir: Path, source_files: list[str]) -> str:
    """Combine split platform Turtle files while deduplicating @prefix declarations."""
    seen: dict[str, tuple[str, str]] = {}
    bodies: list[str] = []
    for name in source_files:
        text = (base_dir / name).read_text(encoding="utf-8")
        prefixes, body = _split_prefixes(text)
        for prefix_name, uri, raw_line in prefixes:
            if prefix_name in seen and seen[prefix_name][0] != uri:
                raise ValueError(
                    f"Conflicting @prefix '{prefix_name}:' in {base_dir / name}: "
                    f"<{uri}> vs <{seen[prefix_name][0]}>.",
                )
            if prefix_name not in seen:
                seen[prefix_name] = (uri, raw_line)
        if body:
            bodies.append(body)
    prefix_lines = [raw_line for _, raw_line in seen.values()]
    return "\n".join(prefix_lines) + "\n\n" + "\n\n".join(bodies) + "\n"

STANDARD_PREFIXES: tuple[tuple[str, str], ...] = (
    ("rdf", "http://www.w3.org/1999/02/22-rdf-syntax-ns#"),
    ("rdfs", "http://www.w3.org/2000/01/rdf-schema#"),
    ("owl", "http://www.w3.org/2002/07/owl#"),
    ("xsd", "http://www.w3.org/2001/XMLSchema#"),
    ("sh", "http://www.w3.org/ns/shacl#"),
    ("skos", "http://www.w3.org/2004/02/skos/core#"),
    ("dct", "http://purl.org/dc/terms/"),
    ("schema", "http://schema.org/"),
    ("org", "http://www.w3.org/ns/org#"),
    ("prov", "http://www.w3.org/ns/prov#"),
    ("pulse", "https://open-pulse.epfl.ch/ontology#"),
)

ISO_DATETIME_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
ISO_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


@dataclass
class ClassIR:
    name: str
    label: str
    definition: str
    subclass_of: list[str] = field(default_factory=list)
    exact_matches: list[str] = field(default_factory=list)


@dataclass
class PropertyIR:
    name: str
    label: str
    definition: str
    is_object: bool = False
    datatypes: list[str] = field(default_factory=list)
    range_classes: list[str] = field(default_factory=list)
    exact_matches: list[str] = field(default_factory=list)
    close_matches: list[str] = field(default_factory=list)
    subproperty_of: list[str] = field(default_factory=list)
    editorial_notes: list[str] = field(default_factory=list)


@dataclass
class EnumMemberIR:
    local_id: str
    notation: str
    definition: str
    exact_matches: list[str] = field(default_factory=list)


@dataclass
class EnumIR:
    name: str
    label: str
    definition: str
    members: list[EnumMemberIR] = field(default_factory=list)
    exact_matches: list[str] = field(default_factory=list)


@dataclass
class ShapeFieldIR:
    name: str
    datatypes: list[str] = field(default_factory=list)
    is_datetime: bool = False
    nested_shape: str | None = None
    is_untyped_object: bool = False
    in_values: list[str] = field(default_factory=list)
    max_count: int | None = 1
    min_inclusive: int | None = None
    pattern: str | None = None


@dataclass
class ShapeIR:
    name: str
    target_class: str
    label: str
    comment: str
    fields: dict[str, ShapeFieldIR] = field(default_factory=dict)


@dataclass
class PlatformIR:
    platform: str
    prefix: str
    ontology_iri: str
    title: str
    abstract: str
    version: str = "v3.1.0-develop"
    see_also: list[str] = field(default_factory=list)
    classes: dict[str, ClassIR] = field(default_factory=dict)
    properties: dict[str, PropertyIR] = field(default_factory=dict)
    enumerations: dict[str, EnumIR] = field(default_factory=dict)
    shapes: dict[str, ShapeIR] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)


def pascal_case(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", " ", raw).strip()
    if not cleaned:
        return "Resource"
    parts = cleaned.split()
    out = "".join(p[:1].upper() + p[1:] for p in parts)
    return f"Item{out}" if out[0].isdigit() else out


def safe_local_token(raw: str) -> str:
    tok = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")
    if not tok:
        return "val"
    return f"v_{tok}" if tok[0].isdigit() else tok


_PN_LOCAL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def term_ref(ir: PlatformIR, local_name: str) -> str:
    """Serialize as `prefix:local` when valid Turtle PN_LOCAL, else full `<IRI>` (e.g. `+1`, `-1`)."""
    if _PN_LOCAL_RE.match(local_name):
        return f"{ir.prefix}:{local_name}"
    return f"<{ir.ontology_iri}{local_name}>"


def ttl_str(text: str) -> str:
    clean = " ".join(str(text).replace("\r", " ").replace("\n", " ").split())
    escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def apply_overlay(ir: PlatformIR, overlay_path: Path) -> None:
    """Deterministically layer curated pulse:/schema: alignments and TRAP notes onto an IR."""
    payload = json.loads(overlay_path.read_text(encoding="utf-8"))

    for cls_name, spec in payload.get("classes", {}).items():
        if cls_name not in ir.classes:
            continue
        cls = ir.classes[cls_name]
        for sc in spec.get("subclass_of", []):
            if sc not in cls.subclass_of:
                cls.subclass_of.append(sc)
        for em in spec.get("exact_matches", []):
            if em not in cls.exact_matches:
                cls.exact_matches.append(em)

    for prop_name, spec in payload.get("properties", {}).items():
        if prop_name not in ir.properties:
            if not spec.get("add_if_missing", False):
                continue
            ir.properties[prop_name] = PropertyIR(
                name=prop_name,
                label=prop_name,
                definition=spec.get("definition", f"Upstream property '{prop_name}'."),
                is_object=bool(spec.get("is_object", False)),
                datatypes=list(spec.get("datatypes", ["xsd:string"])),
            )
        prop = ir.properties[prop_name]
        for em in spec.get("exact_matches", []):
            if em not in prop.exact_matches:
                prop.exact_matches.append(em)
        for cm in spec.get("close_matches", []):
            if cm not in prop.close_matches:
                prop.close_matches.append(cm)
        for sp in spec.get("subproperty_of", []):
            if sp not in prop.subproperty_of:
                prop.subproperty_of.append(sp)
        for note in spec.get("editorial_notes", []):
            if note not in prop.editorial_notes:
                prop.editorial_notes.append(note)

    for enum_name, spec in payload.get("enumerations", {}).items():
        if enum_name not in ir.enumerations:
            continue
        enum = ir.enumerations[enum_name]
        for em in spec.get("exact_matches", []):
            if em not in enum.exact_matches:
                enum.exact_matches.append(em)
        member_map = spec.get("members", {})
        for member in enum.members:
            for target in member_map.get(member.notation, []):
                if target not in member.exact_matches:
                    member.exact_matches.append(target)


def _prefix_header(ir: PlatformIR, needed: tuple[str, ...]) -> list[str]:
    lines = [f"@prefix {ir.prefix}: <{ir.ontology_iri}> ."]
    for pfx, uri in STANDARD_PREFIXES:
        if pfx in needed:
            lines.append(f"@prefix {pfx}: <{uri}> .")
    return lines


def render_definitions(ir: PlatformIR) -> str:
    lines = _prefix_header(
        ir,
        ("rdf", "rdfs", "owl", "xsd", "skos", "dct", "schema", "org", "prov", "pulse"),
    )
    lines.append("")
    see_also = ", ".join(f"<{u}>" for u in [*ir.see_also, "https://open-pulse.epfl.ch/ontology#"])
    lines.extend(
        [
            f"<{ir.ontology_iri}> a owl:Ontology ;",
            f"    dct:title {ttl_str(ir.title)} ;",
            f"    dct:abstract {ttl_str(ir.abstract)} ;",
            "    dct:license <https://spdx.org/licenses/CC-BY-4.0.html> ;",
            f"    rdfs:seeAlso {see_also} ;",
            f"    owl:versionInfo {ttl_str(ir.version)}^^xsd:string .",
            "",
        ],
    )

    for cls_name in sorted(ir.classes):
        cls = ir.classes[cls_name]
        stmts = [
            f"{term_ref(ir, cls.name)} a rdfs:Class, owl:Class",
            f"    skos:prefLabel {ttl_str(cls.label)}@en",
            f"    skos:definition {ttl_str(cls.definition)}@en",
        ]
        if cls.subclass_of:
            stmts.append(f"    rdfs:subClassOf {', '.join(cls.subclass_of)}")
        if cls.exact_matches:
            stmts.append(f"    skos:exactMatch {', '.join(cls.exact_matches)}")
        lines.append(" ;\n".join(stmts) + " .\n")

    for prop_name in sorted(ir.properties):
        prop = ir.properties[prop_name]
        owl_kind = "owl:ObjectProperty" if prop.is_object else "owl:DatatypeProperty"
        stmts = [
            f"{term_ref(ir, prop.name)} a rdf:Property, {owl_kind}",
            f"    skos:prefLabel {ttl_str(prop.label)}@en",
            f"    skos:definition {ttl_str(prop.definition)}@en",
        ]
        if not prop.is_object and len(prop.datatypes) == 1:
            stmts.append(f"    rdfs:range {prop.datatypes[0]}")
        elif prop.is_object and len(prop.range_classes) == 1:
            rc = prop.range_classes[0]
            target_ref = rc if ":" in rc else term_ref(ir, rc)
            stmts.append(f"    rdfs:range {target_ref}")
        if prop.subproperty_of:
            stmts.append(f"    rdfs:subPropertyOf {', '.join(prop.subproperty_of)}")
        if prop.exact_matches:
            stmts.append(f"    skos:exactMatch {', '.join(prop.exact_matches)}")
        if prop.close_matches:
            stmts.append(f"    skos:closeMatch {', '.join(prop.close_matches)}")
        for note in prop.editorial_notes:
            stmts.append(f"    skos:editorialNote {ttl_str(note)}@en")
        lines.append(" ;\n".join(stmts) + " .\n")

    return "\n".join(lines).rstrip() + "\n"


def render_enumerations(ir: PlatformIR) -> str:
    lines = _prefix_header(
        ir,
        ("rdf", "rdfs", "owl", "skos", "schema", "pulse"),
    )
    lines.append("")
    if not ir.enumerations:
        lines.append("# No fixed wire enumerations discovered for this platform.\n")
        return "\n".join(lines)

    for enum_name in sorted(ir.enumerations):
        enum = ir.enumerations[enum_name]
        stmts = [
            f"{ir.prefix}:{enum.name} a rdfs:Class, owl:Class",
            "    rdfs:subClassOf schema:Enumeration",
            f"    skos:prefLabel {ttl_str(enum.label)}@en",
            f"    skos:definition {ttl_str(enum.definition)}@en",
        ]
        if enum.exact_matches:
            stmts.append(f"    skos:exactMatch {', '.join(enum.exact_matches)}")
        lines.append(" ;\n".join(stmts) + " .\n")

        for member in enum.members:
            m_stmts = [
                f"{ir.prefix}:{member.local_id} a {ir.prefix}:{enum.name}, skos:Concept",
                f"    skos:prefLabel {ttl_str(member.notation)}@en",
                f"    skos:notation {ttl_str(member.notation)}",
                f"    skos:definition {ttl_str(member.definition)}@en",
            ]
            if member.exact_matches:
                m_stmts.append(f"    skos:exactMatch {', '.join(member.exact_matches)}")
            lines.append(" ;\n".join(m_stmts) + " .\n")

    return "\n".join(lines).rstrip() + "\n"


def _render_shape_field(ir: PlatformIR, sfield: ShapeFieldIR) -> str:
    parts = [
        f"sh:path {term_ref(ir, sfield.name)}",
        f"sh:name {ttl_str(sfield.name)}",
    ]
    if sfield.nested_shape:
        parts.append("sh:nodeKind sh:BlankNodeOrIRI")
        parts.append(f"sh:node {term_ref(ir, sfield.nested_shape)}")
    elif sfield.is_untyped_object:
        parts.append("sh:nodeKind sh:BlankNodeOrIRI")
    elif sfield.is_datetime:
        parts.append(
            "sh:or ( [ sh:datatype xsd:dateTime ] "
            f"[ sh:datatype xsd:string ; sh:pattern {ttl_str(ISO_DATETIME_PATTERN)} ] )",
        )
    elif len(sfield.datatypes) == 1:
        parts.append(f"sh:datatype {sfield.datatypes[0]}")
    elif len(sfield.datatypes) > 1:
        branches = " ".join(f"[ sh:datatype {dt} ]" for dt in sfield.datatypes)
        parts.append(f"sh:or ( {branches} )")

    if sfield.in_values:
        in_list = " ".join(ttl_str(v) for v in sfield.in_values)
        parts.append(f"sh:in ( {in_list} )")
    if sfield.min_inclusive is not None:
        parts.append(f"sh:minInclusive {sfield.min_inclusive}")
    if sfield.pattern and not sfield.is_datetime:
        parts.append(f"sh:pattern {ttl_str(sfield.pattern)}")
    if sfield.max_count is not None:
        parts.append(f"sh:maxCount {sfield.max_count}")

    return "    sh:property [ " + " ; ".join(parts) + " ]"


def render_shapes(ir: PlatformIR) -> str:
    lines = _prefix_header(ir, ("rdf", "rdfs", "xsd", "sh"))
    lines.append("")
    for shape_name in sorted(ir.shapes):
        shape = ir.shapes[shape_name]
        if not shape.fields:
            continue
        stmts = [
            f"{term_ref(ir, shape.name)}",
            "    a sh:NodeShape",
            f"    sh:targetClass {term_ref(ir, shape.target_class)}",
            "    sh:closed false",
            f"    rdfs:label {ttl_str(shape.label)}@en",
            f"    rdfs:comment {ttl_str(shape.comment)}@en",
        ]
        for fname in sorted(shape.fields):
            stmts.append(_render_shape_field(ir, shape.fields[fname]))
        lines.append(" ;\n".join(stmts) + " .\n")
    return "\n".join(lines).rstrip() + "\n"


def write_platform_bundle(ir: PlatformIR, out_dir: Path) -> dict[str, Path]:
    """Write the 4-file Turtle bundle (`definitions`, `enumerations`, `shapes`, `combined`)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    defs_path = out_dir / f"{ir.platform}-definitions.ttl"
    enums_path = out_dir / f"{ir.platform}-enumerations.ttl"
    shapes_path = out_dir / f"{ir.platform}-shapes.ttl"
    combined_path = out_dir / f"{ir.platform}-combined.ttl"

    defs_path.write_text(render_definitions(ir), encoding="utf-8", newline="\n")
    enums_path.write_text(render_enumerations(ir), encoding="utf-8", newline="\n")
    shapes_path.write_text(render_shapes(ir), encoding="utf-8", newline="\n")

    combined_text = combine_platform_files(out_dir, platform_source_files(ir.platform))
    combined_path.write_text(combined_text, encoding="utf-8", newline="\n")
    return {
        "definitions": defs_path,
        "enumerations": enums_path,
        "shapes": shapes_path,
        "combined": combined_path,
    }
