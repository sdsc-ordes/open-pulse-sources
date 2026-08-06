"""CLI: `python -m open_pulse_sources.index._federated <subcommand>`.

Subcommands:
- `search QUERY`   — federated semantic search across registered indices
- `entity ID`      — cross-index entity lookup (slug, ORCID, ROR, DOI, URL, …)
- `indices`        — list registered adapters and their entity types
- `discoverers`    — list registered discoverers and the sources each accepts
- `discover`       — run a discoverer, emit Seeds as JSONL
- `hydrate`        — read Seeds as JSONL, dispatch to the matching hydrators
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

from open_pulse_sources.index._federated.entity import cross_index_lookup
from open_pulse_sources.index._federated.registry import REGISTRY, load_adapters
from open_pulse_sources.index._federated.search import federated_search

LOGGER = logging.getLogger(__name__)


def _emit_json(value: object) -> None:
    json.dump(value, sys.stdout, indent=2, ensure_ascii=False, default=str)
    sys.stdout.write("\n")


def _parse_kv(raw: list[str] | None) -> dict[str, Any] | None:
    if not raw:
        return None
    out: dict[str, Any] = {}
    for item in raw:
        if "=" not in item:
            message = f"--filter must be key=value, got {item!r}"
            raise SystemExit(message)
        key, value = item.split("=", 1)
        coerced: Any = int(value) if value.lstrip("-").isdigit() else value
        if key in out:
            existing = out[key]
            out[key] = [*existing, coerced] if isinstance(existing, list) else [existing, coerced]
        else:
            out[key] = coerced
    return out


def _parse_indices(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [p.strip() for p in raw.split(",") if p.strip()]


def _cmd_search(args: argparse.Namespace) -> int:
    result = federated_search(
        args.query,
        indices=_parse_indices(args.indices),
        entity_type=args.entity_type,
        top_k_per_index=args.top_k_per_index,
        top_k_overall=args.top_k,
        filters=_parse_kv(args.filter),
        rerank=args.rerank,
    )
    _emit_json(result)
    return 0


def _cmd_entity(args: argparse.Namespace) -> int:
    result = cross_index_lookup(
        args.identifier,
        indices=_parse_indices(args.indices),
    )
    _emit_json(result)
    return 0


def _cmd_indices(_: argparse.Namespace) -> int:
    load_adapters()
    _emit_json({
        name: {"entity_types": adapter.entity_types}
        for name, adapter in sorted(REGISTRY.items())
    })
    return 0


def _parse_opts(raw: list[str] | None) -> dict[str, Any]:
    """``--opt k=v`` pairs into a dict; repeats collapse into a list."""
    out: dict[str, Any] = {}
    for item in raw or []:
        if "=" not in item:
            message = f"--opt must be key=value, got {item!r}"
            raise SystemExit(message)
        key, value = item.split("=", 1)
        if key in out:
            existing = out[key]
            out[key] = [*existing, value] if isinstance(existing, list) else [existing, value]
        else:
            out[key] = value
    return out


def _cmd_discoverers(_: argparse.Namespace) -> int:
    from open_pulse_sources.index._federated.dh_registry import (  # noqa: PLC0415
        load_discoverers,
        load_hydrators,
    )

    _emit_json({
        "discoverers": {
            d.name: {"sources": sorted(d.accepted_sources)}
            for d in sorted(load_discoverers(), key=lambda d: d.name)
        },
        "hydrators": {
            h.name: {"seed_types": sorted(h.accepted_seed_types)}
            for h in sorted(load_hydrators(), key=lambda h: h.name)
        },
    })
    return 0


def _cmd_discover(args: argparse.Namespace) -> int:
    """Run every discoverer that accepts ``--source`` and emit Seeds as JSONL.

    Discoverers are selected by *discoverer* name, not module name — a
    discoverer may emit seeds consumed by a different index's hydrator, and
    some (e.g. ``rete``) live in a module whose name differs from theirs.
    """
    from open_pulse_sources.index._federated.dh_registry import (  # noqa: PLC0415
        load_discoverers,
    )

    wanted = _parse_indices(args.indices)
    available = load_discoverers()
    if wanted:
        available = [d for d in available if d.name in set(wanted)]
        if not available:
            LOGGER.error("no discoverer named any of %s", wanted)
            return 1

    selected = [d for d in available if args.source in d.accepted_sources]
    if not selected:
        LOGGER.error(
            "no discoverer accepts source %r. Available: %s",
            args.source,
            {d.name: sorted(d.accepted_sources) for d in available},
        )
        return 1

    opts = _parse_opts(args.opt)
    if args.limit is not None:
        opts.setdefault("limit", str(args.limit))

    out = open(args.out, "w", encoding="utf-8") if args.out else sys.stdout  # noqa: SIM115, PTH123
    count = 0
    try:
        for discoverer in selected:
            # Per-discoverer try so one bad --opt reports against the right
            # discoverer instead of failing the whole fan-out anonymously.
            try:
                for seed in discoverer.discover(args.source, **opts):
                    out.write(json.dumps(seed.to_jsonl_dict(), ensure_ascii=False) + "\n")
                    count += 1
            except ValueError as exc:  # noqa: PERF203 — one iteration per discoverer
                # A bad option is user error: the message is the whole point,
                # a traceback would just bury it.
                LOGGER.error("%s/%s: %s", discoverer.name, args.source, exc)  # noqa: TRY400
                return 2
    finally:
        if args.out:
            out.close()
    LOGGER.info("discover: wrote %d seed(s)%s", count, f" to {args.out}" if args.out else "")
    return 0


def _cmd_hydrate(args: argparse.Namespace) -> int:
    from open_pulse_sources.index._federated.dh_registry import (  # noqa: PLC0415
        dispatch_hydrate,
    )
    from open_pulse_sources.index._federated.protocols import Seed  # noqa: PLC0415

    handle = open(args.seeds, encoding="utf-8") if args.seeds != "-" else sys.stdin  # noqa: SIM115, PTH123
    try:
        seeds = []
        for line_no, line in enumerate(handle, start=1):
            text = line.strip()
            if not text:
                continue
            try:
                seeds.append(Seed.from_jsonl_dict(json.loads(text)))
            except (json.JSONDecodeError, KeyError) as exc:
                # Malformed input file: point at the line, not at our stack.
                LOGGER.error(  # noqa: TRY400
                    "%s:%d is not a Seed record: %s", args.seeds, line_no, exc,
                )
                return 2
    finally:
        if args.seeds != "-":
            handle.close()

    if not seeds:
        LOGGER.warning("hydrate: no seeds to process")
        _emit_json({})
        return 0

    summaries = dispatch_hydrate(
        seeds,
        only_unfetched=not args.refresh,
        only=_parse_indices(args.indices),
    )
    _emit_json({
        "seeds_read": len(seeds),
        "hydrators": {
            name: {
                "fetched": s.fetched,
                "in_scope": s.in_scope,
                "out_of_scope": s.out_of_scope,
                "skipped_existing": s.skipped_existing,
                "errors": s.errors,
                "extras": s.extras,
            }
            for name, s in sorted(summaries.items())
        },
    })
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="open_pulse_sources.index._federated",
        description="Federated search + cross-index entity lookup over the gme RAG indices",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_s = sub.add_parser("search", help="Federated semantic search across registered indices")
    p_s.add_argument("query")
    p_s.add_argument(
        "--indices",
        default="",
        help="Comma-separated subset of registered adapters (default: all). "
        "E.g. --indices huggingface,openalex",
    )
    p_s.add_argument(
        "--entity-type", default=None,
        help="Restrict to one entity type within each index (e.g. models, works, persons)",
    )
    p_s.add_argument("--top-k", type=int, default=20, help="overall hits returned")
    p_s.add_argument("--top-k-per-index", type=int, default=5, help="hits requested from each index")
    p_s.add_argument(
        "--filter", action="append",
        help="Payload filter key=value (repeatable). Forwarded to every adapter "
        "as-is; adapters ignore unknown keys.",
    )
    p_s.add_argument(
        "--rerank", action="store_true",
        help="Send the merged candidate pool through RCP's cross-encoder once "
        "for a globally-fair ordering. Costs one extra RCP call.",
    )
    p_s.set_defaults(func=_cmd_search)

    p_e = sub.add_parser("entity", help="Cross-index lookup for an identifier")
    p_e.add_argument("identifier", help="slug, URL, ORCID, ROR, DOI, UUID, …")
    p_e.add_argument("--indices", default="", help="Comma-separated subset of indices")
    p_e.set_defaults(func=_cmd_entity)

    p_i = sub.add_parser("indices", help="List registered adapters")
    p_i.set_defaults(func=_cmd_indices)

    p_dl = sub.add_parser(
        "discoverers", help="List registered discoverers/hydrators and what they accept",
    )
    p_dl.set_defaults(func=_cmd_discoverers)

    p_d = sub.add_parser("discover", help="Run a discoverer, emit Seeds as JSONL")
    p_d.add_argument(
        "--source", required=True,
        help="Source name, e.g. crossref-cited-by, datacite-references, "
        "datascience-ch. See `discoverers`.",
    )
    p_d.add_argument(
        "--indices", default="",
        help="Comma-separated discoverer names to restrict to (default: any that "
        "accepts --source)",
    )
    p_d.add_argument(
        "--opt", action="append",
        help="Source-specific option key=value (repeatable), e.g. "
        "--opt doi=10.1002/msj.21346",
    )
    p_d.add_argument(
        "--limit", type=int, default=None,
        help="Shorthand for --opt limit=N (per input identifier)",
    )
    p_d.add_argument("--out", default=None, help="Write JSONL here instead of stdout")
    p_d.set_defaults(func=_cmd_discover)

    p_h = sub.add_parser("hydrate", help="Read Seeds as JSONL, dispatch to hydrators")
    p_h.add_argument("seeds", help="JSONL file of Seed records, or '-' for stdin")
    p_h.add_argument(
        "--indices", default="",
        help="Comma-separated hydrator names to restrict to (default: all matching)",
    )
    p_h.add_argument(
        "--refresh", action="store_true",
        help="Re-fetch seeds already present in the target store "
        "(default: skip them)",
    )
    p_h.set_defaults(func=_cmd_hydrate)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
