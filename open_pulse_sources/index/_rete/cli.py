"""CLI for the remote ``.rete`` query surface — the service routes without the service.

Useful for checking a catalog edit or a SPARQL pattern before wiring it into
anything::

    python -m open_pulse_sources.index._rete datasets
    python -m open_pulse_sources.index._rete datasets --group core
    python -m open_pulse_sources.index._rete describe ror
    python -m open_pulse_sources.index._rete query ror "SELECT ?s WHERE { ?s ?p ?o } LIMIT 5"
    python -m open_pulse_sources.index._rete examples zenodo-records
"""

from __future__ import annotations

import json
import sys

import click

from open_pulse_sources.index._rete.catalog import (
    QUERY_COSTS,
    UnknownDatasetError,
    load_catalog,
)
from open_pulse_sources.index._rete.client import (
    QueryTooCostlyError,
    UnsupportedQueryFormError,
    describe_dataset,
    run_sparql,
)


def _resolve(key: str):
    try:
        return load_catalog().get(key)
    except UnknownDatasetError as exc:
        click.echo(f"unknown dataset {key!r}", err=True)
        click.echo(f"available: {', '.join(exc.available)}", err=True)
        raise SystemExit(2) from exc


@click.group()
def cli() -> None:
    """Query remote .rete RDF graphs listed in config/rete/catalog.json."""


@cli.command("datasets")
@click.option("--group", default=None, help="core | coverage | citations | supply-chain")
@click.option("--mirrors-index", default=None, help="Only graphs mirroring this index.")
@click.option(
    "--max-query-cost", default=None, type=click.Choice(QUERY_COSTS),
    help="Ceiling on query cost.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of a table.")
def datasets_cmd(
    group: str | None,
    mirrors_index: str | None,
    max_query_cost: str | None,
    as_json: bool,  # noqa: FBT001
) -> None:
    """List the catalog."""
    catalog = load_catalog()
    selected = catalog.list(
        group=group, mirrors_index=mirrors_index, max_query_cost=max_query_cost,
    )
    if as_json:
        click.echo(json.dumps([d.to_dict() for d in selected], indent=2))
        return

    click.echo(f"catalog: {catalog.path}")
    for warning in catalog.skipped:
        click.echo(f"  ! {warning}", err=True)
    click.echo(
        f"{'key':<26} {'group':<13} {'cost':<7} {'size':>9} {'quads':>15}  title",
    )
    for d in selected:
        size = f"{(d.size_bytes or 0) / 1e6:.0f} MB" if d.size_bytes else "-"
        click.echo(
            f"{d.key:<26} {d.group:<13} {d.query_cost:<7} {size:>9} "
            f"{(d.quads or 0):>15,}  {d.title[:44]}",
        )
    click.echo(f"\n{len(selected)} dataset(s)")


@cli.command("describe")
@click.argument("key")
@click.option("--no-examples", is_flag=True, help="Skip the embedded starter queries.")
def describe_cmd(key: str, no_examples: bool) -> None:  # noqa: FBT001
    """Header counts + embedded Dataset Card for KEY."""
    payload = describe_dataset(_resolve(key), include_examples=not no_examples)
    click.echo(json.dumps(payload, indent=2, ensure_ascii=False))


@cli.command("examples")
@click.argument("key")
def examples_cmd(key: str) -> None:
    """List the starter SPARQL queries a graph ships with."""
    payload = describe_dataset(_resolve(key), include_examples=True)
    for i, example in enumerate(payload.get("examples") or []):
        click.echo(f"[{i}] {example.get('title')} — {example.get('question')}")


@cli.command("query")
@click.argument("key")
@click.argument("sparql")
@click.option("--max-rows", default=20, show_default=True)
@click.option(
    "--allow-full-scan", is_flag=True,
    help="Permit an unbounded query against a high-cost dataset.",
)
@click.option("--reason", is_flag=True, help="Enable OWL 2 QL reasoning.")
@click.option("--json", "as_json", is_flag=True, help="Emit the full JSON envelope.")
def query_cmd(  # noqa: PLR0913
    key: str,
    sparql: str,
    max_rows: int,
    allow_full_scan: bool,  # noqa: FBT001
    reason: bool,  # noqa: FBT001
    as_json: bool,  # noqa: FBT001
) -> None:
    """Run SPARQL against KEY."""
    dataset = _resolve(key)
    try:
        result = run_sparql(
            dataset, sparql,
            max_rows=max_rows,
            allow_full_scan=allow_full_scan,
            reason=reason,
        )
    except (UnsupportedQueryFormError, QueryTooCostlyError) as exc:
        click.echo(str(exc), err=True)
        raise SystemExit(2) from exc
    except ValueError as exc:
        click.echo(f"invalid query: {exc}", err=True)
        raise SystemExit(2) from exc

    if as_json:
        click.echo(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return

    if result.boolean is not None:
        click.echo(f"ASK -> {result.boolean}")
    else:
        for row in result.rows:
            if "subject" in row and "predicate" in row:
                click.echo(
                    f"{row['subject']['value']}  {row['predicate']['value']}  "
                    f"{row['object']['value']}",
                )
            else:
                click.echo(
                    "  ".join(
                        f"{name}={term.get('value')}" for name, term in row.items()
                    ),
                )
    suffix = " (truncated)" if result.truncated else ""
    click.echo(
        f"\n{result.row_count} row(s){suffix} in {result.elapsed_seconds:.2f}s · "
        f"{(result.bytes_fetched or 0) / 1e6:.1f} MB over "
        f"{result.range_requests or 0} range request(s)",
        err=True,
    )


def main() -> None:
    cli(standalone_mode=True)


if __name__ == "__main__":
    sys.exit(main())
