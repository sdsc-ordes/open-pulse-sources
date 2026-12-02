"""Remote ``.rete`` RDF graphs — read-only SPARQL over HTTP range reads.

`rete <https://caviri.github.io/rete>`_ packs an RDF graph into a single
immutable ``.rete`` file that a client can query *in place* over HTTP range
requests: no download, no triplestore, no server. Several of the published
graphs mirror indices this repo already maintains (ROR, ORCID, Zenodo,
Infoscience, the EPFL Graph, HuggingFace …), and several cover ground we have
no index for at all (Crossref, DataCite, OpenCitations, DBLP, CORDIS).

This package is deliberately **read-only and remote-only**. It does not
ingest, embed, snapshot, or write to DuckDB — it is a query surface, not an
index. Nothing here registers an adapter in ``index._federated``.

Layout::

    catalog.py   config/rete/catalog.json loader (hand-editable)
    client.py    cached graph handles + guarded SPARQL execution

The service exposes it at ``/v2/rete/*`` (see ``service/api.py``).
"""

from __future__ import annotations

from open_pulse_sources.index._rete.catalog import (
    ReteCatalog,
    ReteDataset,
    UnknownDatasetError,
    load_catalog,
)
from open_pulse_sources.index._rete.client import (
    QueryTooCostlyError,
    ReteQueryResult,
    UnsupportedQueryFormError,
    clear_graph_cache,
    describe_dataset,
    run_sparql,
)

__all__ = [
    "QueryTooCostlyError",
    "ReteCatalog",
    "ReteDataset",
    "ReteQueryResult",
    "UnknownDatasetError",
    "UnsupportedQueryFormError",
    "clear_graph_cache",
    "describe_dataset",
    "load_catalog",
    "run_sparql",
]
