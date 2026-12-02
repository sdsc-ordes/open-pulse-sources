#!/usr/bin/env python3
"""Import a local scholarly HTML inventory; never downloads or modifies its input."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from open_pulse_sources.service.scholar_catalog import import_catalog_html


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    parser.add_argument("--output", type=Path, default=Path("config/scholar-snapshots.json"))
    parser.add_argument("--upstream", type=Path, help="Evidence-backed original exports keyed by dataset/filename")
    args = parser.parse_args()
    if args.output.resolve() == args.html.resolve():
        parser.error("Output must not overwrite the source HTML")
    original = json.loads(args.upstream.read_text(encoding="utf-8")) if args.upstream else None
    catalog = import_catalog_html(args.html.read_bytes(), source_document=args.html.name, upstream=original)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(catalog.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Imported {len(catalog.entries)} files in {len({e.dataset for e in catalog.entries})} datasets; "
          f"{len(catalog.folders)} supplementary folders")


if __name__ == "__main__":
    main()
