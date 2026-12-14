"""Method 2: Deterministic Live HTTP GET API Probe Payloads -> 4-file Platform Ontology Turtle compiler.

Executes reproducible HTTP GET calls against the upstream platform API (caching raw
wire JSON responses locally), introspects all observed JSON objects across sample
responses, and deterministically compiles:
  - <platform>-definitions.ttl
  - <platform>-enumerations.ttl
  - <platform>-shapes.ttl
  - <platform>-combined.ttl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from turtle_emitter import (
    ISO_DATETIME_PATTERN,
    ClassIR,
    PlatformIR,
    PropertyIR,
    ShapeFieldIR,
    ShapeIR,
    apply_overlay,
    pascal_case,
    write_platform_bundle,
)

ISO_DT_RE = re.compile(ISO_DATETIME_PATTERN)


def fetch_probe_payload(
    url: str,
    headers: dict[str, str],
    cache_dir: Path,
    *,
    use_gh_cli_for_github: bool = True,
    timeout: int = 30,
) -> Any:
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", url.split("://", 1)[-1])[:80]
    cached = cache_dir / f"{slug}__{key}.json"
    if cached.is_file():
        return json.loads(cached.read_text(encoding="utf-8"))

    if use_gh_cli_for_github and url.startswith("https://api.github.com/"):
        gh_bin = shutil.which("gh")
        endpoint = url[len("https://api.github.com/") :]
        if gh_bin is not None:
            proc = subprocess.run(  # noqa: S603
                [gh_bin, "api", endpoint],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                cached.write_text(
                    json.dumps(data, indent=2),
                    encoding="utf-8",
                    newline="\n",
                )
                return data

    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Unsupported probe URL scheme: {url!r}")
    req = urllib.request.Request(  # noqa: S310
        url,
        headers={
            "User-Agent": "open-pulse-platform-ontology-prober/1.0",
            **headers,
        },
    )
    raw = b""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                raw = resp.read()
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 502, 503, 504) and attempt == 0 and timeout >= 20:
                time.sleep(1.0)
                continue
            raise
    data = json.loads(raw.decode("utf-8"))
    cached.write_text(json.dumps(data, indent=2), encoding="utf-8", newline="\n")
    return data


def extract_records(payload: Any, extract_path: str | None) -> Any:
    if not extract_path or extract_path == "$":
        return payload
    cur = payload
    for part in extract_path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if idx < len(cur) else None
        else:
            return None
    return cur


def load_probe_source(
    probe: dict[str, Any],
    headers: dict[str, str],
    cache_dir: Path,
) -> Any:
    if "file" in probe:
        fpath = Path(probe["file"])
        if not fpath.is_absolute():
            fpath = THIS_DIR / fpath
        data = json.loads(fpath.read_text(encoding="utf-8"))
    else:
        has_fb = "fallback_url" in probe
        try:
            data = fetch_probe_payload(
                probe["url"], headers, cache_dir, timeout=6 if has_fb else 30,
            )
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            if has_fb and (
                not isinstance(exc, urllib.error.HTTPError)
                or exc.code in (429, 502, 503, 504)
            ):
                data = fetch_probe_payload(
                    probe["fallback_url"], headers, cache_dir, timeout=30,
                )
            else:
                raise
    extracted = extract_records(data, probe.get("extract_path"))
    max_items = probe.get("max_items")
    if isinstance(extracted, list) and isinstance(max_items, int):
        return extracted[:max_items]
    return extracted


@dataclass
class _FieldObs:
    seen_array: bool = False
    seen_scalar: bool = False
    seen_null: bool = False
    datatypes: list[str] = field(default_factory=list)
    seen_datetime_str: bool = False
    seen_plain_str: bool = False
    is_untyped_map: bool = False
    nested_objects: list[dict[str, Any]] = field(default_factory=list)


class ProbeIntrospector:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.inline_aliases: dict[str, str] = dict(config.get("inline_class_aliases", {}))
        self.map_containers: dict[str, str] = dict(config.get("map_container_value_classes", {}))
        self.ir = PlatformIR(
            platform=config["platform"],
            prefix=config["prefix"],
            ontology_iri=config["ontology_iri"],
            title=f"{config['title']} (Method 2: Live HTTP API Probes)",
            abstract=config["abstract"],
            see_also=list(config.get("see_also", [])),
        )
        self._class_samples: dict[str, list[dict[str, Any]]] = {}
        self._class_sources: dict[str, set[str]] = {}
        self._null_only_by_class: dict[str, list[str]] = {}

    def ingest_records(
        self,
        class_name: str,
        payload: Any,
        source_label: str,
        *,
        depth: int = 0,
    ) -> None:
        if depth > 6:
            return
        records = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
        dicts = [r for r in records if isinstance(r, dict)]
        if not dicts:
            return
        self._class_samples.setdefault(class_name, []).extend(dicts)
        self._class_sources.setdefault(class_name, set()).add(source_label)

        for rec in dicts:
            for k, v in rec.items():
                if k.startswith("@"):
                    continue
                map_val_cls = self.map_containers.get(f"{class_name}.{k}")
                if map_val_cls and isinstance(v, dict):
                    # Dynamic key-value map container (e.g. DSpace Item.metadata -> MetadataValue[])
                    for mk, mv in v.items():
                        if not mk.startswith("@"):
                            self._merge_property(
                                mk,
                                is_object=True,
                                datatypes=[],
                                range_class=map_val_cls,
                            )
                        items = mv if isinstance(mv, list) else [mv]
                        sub_dicts = [x for x in items if isinstance(x, dict) and x]
                        if sub_dicts:
                            self.ingest_records(
                                map_val_cls,
                                sub_dicts,
                                f"{class_name}.{k}[*]",
                                depth=depth + 1,
                            )
                    continue
                if isinstance(v, dict) and v:
                    nested_cls = self._nested_class_for(class_name, k)
                    self.ingest_records(nested_cls, v, f"{class_name}.{k}", depth=depth + 1)
                elif isinstance(v, list):
                    sub_dicts = [item for item in v if isinstance(item, dict) and item]
                    if sub_dicts:
                        nested_cls = self._nested_class_for(class_name, k)
                        self.ingest_records(
                            nested_cls,
                            sub_dicts,
                            f"{class_name}.{k}[]",
                            depth=depth + 1,
                        )

    def _nested_class_for(self, parent_class: str, prop_name: str) -> str:
        qualified = f"{parent_class}.{prop_name}"
        if qualified in self.inline_aliases:
            return self.inline_aliases[qualified]
        if prop_name in self.inline_aliases:
            return self.inline_aliases[prop_name]
        return pascal_case(f"{parent_class}_{prop_name}")

    def _observe_scalar(self, obs: _FieldObs, val: Any) -> None:
        if isinstance(val, bool):
            if "xsd:boolean" not in obs.datatypes:
                obs.datatypes.append("xsd:boolean")
        elif isinstance(val, int):
            if "xsd:integer" not in obs.datatypes:
                obs.datatypes.append("xsd:integer")
        elif isinstance(val, float):
            if "xsd:decimal" not in obs.datatypes:
                obs.datatypes.append("xsd:decimal")
        elif isinstance(val, str):
            if ISO_DT_RE.match(val):
                obs.seen_datetime_str = True
            else:
                obs.seen_plain_str = True
            if "xsd:string" not in obs.datatypes:
                obs.datatypes.append("xsd:string")

    def finalize(self, calls_made: int) -> PlatformIR:
        for class_name in sorted(self._class_samples):
            samples = self._class_samples[class_name]
            sources = sorted(self._class_sources.get(class_name, set()))
            field_obs: dict[str, _FieldObs] = {}
            for rec in samples:
                for k, v in rec.items():
                    if k.startswith("@"):
                        continue
                    obs = field_obs.setdefault(k, _FieldObs())
                    if v is None:
                        obs.seen_null = True
                    elif isinstance(v, list):
                        obs.seen_array = True
                        for item in v:
                            if isinstance(item, dict):
                                obs.nested_objects.append(item)
                            elif item is not None:
                                self._observe_scalar(obs, item)
                    elif isinstance(v, dict):
                        obs.seen_scalar = True
                        if f"{class_name}.{k}" in self.map_containers:
                            obs.is_untyped_map = True
                        else:
                            obs.nested_objects.append(v)
                    else:
                        obs.seen_scalar = True
                        self._observe_scalar(obs, v)

            if not field_obs:
                continue

            self.ir.classes[class_name] = ClassIR(
                name=class_name,
                label=f"{self.config.get('brand', self.config['platform'])} {class_name}",
                definition=(
                    f"{class_name} object inferred from {len(samples)} probed wire "
                    f"record(s) ({', '.join(sources[:3])})."
                ),
            )
            shape_name = f"{class_name}Shape"
            shape_ir = ShapeIR(
                name=shape_name,
                target_class=class_name,
                label=f"{class_name} Shape",
                comment=(
                    f"Open SHACL shape deterministically inferred from {len(samples)} "
                    f"HTTP GET wire sample(s)."
                ),
            )

            null_only: list[str] = []
            for fname, obs in sorted(field_obs.items()):
                max_count = None if obs.seen_array else 1
                is_dt = obs.seen_datetime_str and not obs.seen_plain_str and obs.datatypes == ["xsd:string"]
                dts = ["xsd:dateTime", "xsd:string"] if is_dt else list(obs.datatypes)
                non_empty_objs = [o for o in obs.nested_objects if o]
                if obs.is_untyped_map:
                    self._merge_property(fname, is_object=True, datatypes=[])
                    shape_ir.fields[fname] = ShapeFieldIR(
                        name=fname,
                        is_untyped_object=True,
                        max_count=max_count,
                    )
                elif non_empty_objs:
                    nested_cls = self._nested_class_for(class_name, fname)
                    nested_shape = f"{nested_cls}Shape"
                    self._merge_property(
                        fname,
                        is_object=True,
                        datatypes=[],
                        range_class=nested_cls,
                    )
                    shape_ir.fields[fname] = ShapeFieldIR(
                        name=fname,
                        nested_shape=nested_shape,
                        max_count=max_count,
                    )
                elif obs.nested_objects:
                    self._merge_property(fname, is_object=True, datatypes=[])
                    shape_ir.fields[fname] = ShapeFieldIR(
                        name=fname,
                        is_untyped_object=True,
                        max_count=max_count,
                    )
                elif dts:
                    self._merge_property(fname, is_object=False, datatypes=dts)
                    shape_ir.fields[fname] = ShapeFieldIR(
                        name=fname,
                        datatypes=dts,
                        is_datetime=is_dt,
                        max_count=max_count,
                    )
                else:
                    # Seen only as `null` or `[]` across every probed payload:
                    # JSON wire instances carry no static type for null!
                    null_only.append(fname)
                    self._merge_property(fname, is_object=False, datatypes=[])
                    shape_ir.fields[fname] = ShapeFieldIR(
                        name=fname,
                        datatypes=[],
                        max_count=max_count,
                    )
            if null_only:
                self._null_only_by_class[class_name] = null_only
            self.ir.shapes[shape_name] = shape_ir

        total_null_only = sum(len(v) for v in self._null_only_by_class.values())
        self.ir.diagnostics = {
            "method": "live_api_probes",
            "probe_calls_executed": calls_made,
            "classes_count": len(self.ir.classes),
            "shapes_count": len(self.ir.shapes),
            "properties_count": len(self.ir.properties),
            "enumerations_count": len(self.ir.enumerations),
            "null_only_fields_count": total_null_only,
            "null_only_fields_by_class": self._null_only_by_class,
        }
        return self.ir

    def _merge_property(
        self,
        prop_name: str,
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
                definition=f"Wire property '{prop_name}' observed in {self.config['platform']} HTTP API responses.",
                is_object=is_object,
                datatypes=list(datatypes),
                range_classes=[range_class] if range_class else [],
            )
            return
        if is_object:
            existing.is_object = True
        for dt in datatypes:
            if dt not in existing.datatypes:
                existing.datatypes.append(dt)
        if range_class and range_class not in existing.range_classes:
            existing.range_classes.append(range_class)


def build_from_probes(
    config_path: Path,
    out_dir: Path,
    *,
    cache_dir: Path,
    overlay_path: Path | None = None,
) -> PlatformIR:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    headers = dict(config.get("default_headers", {}))
    introspector = ProbeIntrospector(config)
    calls = 0
    for probe in config.get("probe_calls", []):
        payload = load_probe_source(probe, headers, cache_dir / "probes")
        label = probe.get("url") or probe.get("file", "local")
        introspector.ingest_records(
            probe["target_class"],
            payload,
            f"PROBE {label}",
        )
        calls += 1
    ir = introspector.finalize(calls)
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
    ir = build_from_probes(
        args.config,
        args.out_dir,
        cache_dir=args.cache_dir,
        overlay_path=args.overlay,
    )
    print(json.dumps(ir.diagnostics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
