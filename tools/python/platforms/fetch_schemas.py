"""Validate, inspect, and deterministically fetch upstream schemas for all 33 Open Pulse platforms.

Reads `tools/python/platforms/schemas_registry.json` — the HTTP-verified catalog of official
OpenAPI/Swagger specs, JSON Schemas, XSD/DTDs, OWL/SHACL ontologies, Protobuf definitions,
CSV header schemas, and reproducible wire probe endpoints across every platform registered
in `open_pulse_sources.common.platform_ontologies.PLATFORM_ONTOLOGIES`.

Usage:
    uv run python tools/python/platforms/fetch_schemas.py --check
    uv run python tools/python/platforms/fetch_schemas.py --summary
    uv run python tools/python/platforms/fetch_schemas.py --fetch github huggingface zenodo
    uv run python tools/python/platforms/fetch_schemas.py --fetch --all --out-dir .cache/platform-schemas
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from open_pulse_sources.common.platform_ontologies import PLATFORM_ONTOLOGIES

REGISTRY_PATH = THIS_DIR / "schemas_registry.json"
DEFAULT_PLATFORMS_DIR = REPO_ROOT / "platforms"
PREFIX_RE = re.compile(
    r"^@prefix\s+([\w-]+):\s*<(https://openpulse\.science/ontology/platforms/[^>]+#)>\s*\.\s*$",
    re.MULTILINE,
)


def load_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def check_registry(
    path: Path = REGISTRY_PATH,
    *,
    platforms_dir: Path | None = DEFAULT_PLATFORMS_DIR,
) -> tuple[bool, list[str]]:
    errors: list[str] = []
    if not path.is_file():
        return False, [f"Missing registry file: {path}"]
    reg = load_registry(path)
    platforms_map = reg.get("platforms", {})

    expected_slugs = sorted(PLATFORM_ONTOLOGIES)
    reg_keys = sorted(platforms_map)
    if expected_slugs != reg_keys:
        missing = sorted(set(expected_slugs) - set(reg_keys))
        extra = sorted(set(reg_keys) - set(expected_slugs))
        errors.append(f"Platform set mismatch: missing={missing}, extra={extra}")

    seen_prefixes: set[str] = set()
    for slug in expected_slugs:
        entry = platforms_map.get(slug)
        if not isinstance(entry, dict):
            continue
        expected = PLATFORM_ONTOLOGIES[slug]
        if entry.get("prefix") != expected.prefix:
            errors.append(
                f"{slug}: registry prefix {entry.get('prefix')!r} != "
                f"PLATFORM_ONTOLOGIES {expected.prefix!r}",
            )
        if entry.get("ontology_iri") != expected.ontology_iri:
            errors.append(
                f"{slug}: registry ontology_iri {entry.get('ontology_iri')!r} != "
                f"PLATFORM_ONTOLOGIES {expected.ontology_iri!r}",
            )
        if expected.prefix in seen_prefixes:
            errors.append(f"{slug}: duplicate prefix {expected.prefix!r}")
        seen_prefixes.add(expected.prefix)

        if platforms_dir is not None and platforms_dir.is_dir():
            pdir = platforms_dir / slug
            for suffix in ("definitions", "enumerations", "shapes", "combined"):
                ttl_file = pdir / f"{slug}-{suffix}.ttl"
                if not ttl_file.is_file():
                    errors.append(f"{slug}: missing TTL file {ttl_file}")
            defs_ttl = pdir / f"{slug}-definitions.ttl"
            if defs_ttl.is_file():
                match = PREFIX_RE.search(defs_ttl.read_text(encoding="utf-8"))
                if not match:
                    errors.append(f"{slug}: failed to parse platform @prefix in {defs_ttl.name}")
                elif (match.group(1), match.group(2)) != (expected.prefix, expected.ontology_iri):
                    errors.append(
                        f"{slug}: TTL @prefix {(match.group(1), match.group(2))!r} != "
                        f"{(expected.prefix, expected.ontology_iri)!r}",
                    )
            models_dir = pdir / "models"
            for req_model in ("manifest.json", "platform-model.schema.json"):
                if not (models_dir / req_model).is_file():
                    errors.append(f"{slug}: missing model file {models_dir / req_model}")

        schemas = entry.get("verified_schemas", [])
        probes = entry.get("verified_probe_endpoints", [])
        if not schemas and not probes:
            errors.append(
                f"{slug}: neither verified_schemas nor verified_probe_endpoints declared",
            )
        for item in [*schemas, *probes]:
            url = item.get("url", "")
            if not url.startswith(("http://", "https://")):
                errors.append(f"{slug}: non-HTTP URL {url!r}")

    return not errors, errors


def print_summary(reg: dict[str, Any]) -> None:
    platforms = reg["platforms"]
    print(
        f"{'Platform':26s} {'Prefix':24s} {'Strategy':22s} {'Schemas':>7s} {'Probes':>7s}",
    )
    print("-" * 92)
    total_schemas = 0
    total_probes = 0
    for slug in sorted(platforms):
        entry = platforms[slug]
        sc = len(entry.get("verified_schemas", []))
        pc = len(entry.get("verified_probe_endpoints", []))
        total_schemas += sc
        total_probes += pc
        print(
            f"{slug:26s} {entry['prefix'] + ':':24s} "
            f"{entry['primary_schema_strategy']:22s} {sc:7d} {pc:7d}",
        )
    print("-" * 92)
    print(
        f"Total: {len(platforms)} platforms | {total_schemas} verified upstream schema URLs | "
        f"{total_probes} verified probe endpoints",
    )


def fetch_platform_schemas(
    reg: dict[str, Any],
    slugs: list[str],
    out_dir: Path,
) -> int:
    platforms = reg["platforms"]
    manifest_out: dict[str, list[dict[str, Any]]] = {}
    failures = 0
    for slug in slugs:
        entry = platforms[slug]
        dest_dir = out_dir / slug
        dest_dir.mkdir(parents=True, exist_ok=True)
        fetched_items: list[dict[str, Any]] = []
        for idx, schema in enumerate(entry.get("verified_schemas", []), start=1):
            url = schema["url"]
            if not url.startswith(("http://", "https://")):
                raise ValueError(f"Unsupported schema URL scheme: {url!r}")
            fname = re.sub(r"[^A-Za-z0-9._-]+", "_", url.rstrip("/").rsplit("/", 1)[-1])
            if not fname or len(fname) > 80:
                fname = f"schema_{idx}.dat"
            target = dest_dir / f"{idx:02d}_{fname}"
            req = urllib.request.Request(  # noqa: S310
                url,
                headers={"User-Agent": "open-pulse-sources-schema-fetcher/1.0"},
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                    body = (
                        resp.read(65536)
                        if "csv" in schema.get("format", "").lower()
                        else resp.read()
                    )
                target.write_bytes(body)
                digest = hashlib.sha256(body).hexdigest()
                fetched_items.append(
                    {
                        "url": url,
                        "kind": schema.get("kind"),
                        "format": schema.get("format"),
                        "file": target.name,
                        "bytes": len(body),
                        "sha256": digest,
                    },
                )
                print(f"  [OK] {slug}/{target.name} ({len(body)} B, sha256={digest[:12]})")
            except Exception as exc:
                failures += 1
                print(f"  [ERR] {slug} {url}: {exc}", file=sys.stderr)
        manifest_out[slug] = fetched_items

    (out_dir / "fetched_manifest.json").write_text(
        json.dumps(manifest_out, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate schemas_registry.json against all 33 registered Open Pulse platform ontologies",
    )
    parser.add_argument(
        "--platforms-dir",
        type=Path,
        default=DEFAULT_PLATFORMS_DIR,
        help="Path to platforms/ directory containing <name>/models/ and <name>-*.ttl",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print tabular summary of all 33 platforms, strategies, schemas, and probes",
    )
    parser.add_argument(
        "--fetch",
        nargs="*",
        metavar="PLATFORM",
        help="Download verified upstream schemas for the named platform(s) (or pass --all)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="With --fetch: download verified schemas for all 33 platforms",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / ".cache" / "platform-schemas",
        help="Destination directory for --fetch",
    )
    args = parser.parse_args(argv)

    ok, errors = check_registry(platforms_dir=args.platforms_dir)
    if args.check:
        if not ok:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        reg = load_registry()
        print_summary(reg)
        print("Registry check PASSED.")
        return 0

    if not ok:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    reg = load_registry()
    if args.summary or (args.fetch is None and not args.all):
        print_summary(reg)
        return 0

    slugs = sorted(reg["platforms"]) if args.all else list(args.fetch or [])
    unknown = [s for s in slugs if s not in reg["platforms"]]
    if unknown:
        print(f"Unknown platform(s): {unknown}", file=sys.stderr)
        return 1
    return fetch_platform_schemas(reg, slugs, args.out_dir)


if __name__ == "__main__":
    raise SystemExit(main())
