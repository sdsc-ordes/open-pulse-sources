# Remote scholar snapshot tools

The sources service exposes every artifact in the imported [scholar catalog](scholar-catalog.md)
through four read-only operations. The service selects the exact catalog URL;
callers cannot supply URLs, local paths, executable names, or query mappings.
Rete CLI 0.7.10 reads remote byte ranges. Existing direct providers and local
`/v2/snapshots/*` mappings remain available.

| MCP tool | Authenticated HTTP POST | Input |
| --- | --- | --- |
| `list_scholar_snapshots` | `/v2/scholar-snapshots/list` | `dataset` optional, `limit` 1–200 (20), `offset` 0–1000 (0) |
| `inspect_scholar_snapshot` | `/v2/scholar-snapshots/inspect` | `catalog_id`, `include_card` (true), `include_schema` (false) |
| `search_scholar_snapshot` | `/v2/scholar-snapshots/search` | `catalog_id`, `query` (1–512 characters), `mode` prefix/contains, `limit` 1–100 (20) |
| `query_scholar_snapshot` | `/v2/scholar-snapshots/query` | `catalog_id`, `query` (1–16000 characters), `max_rows` 1–100 (50) |

Both transports use the same input models and operations. HTTP requires the
existing `API_TOKEN` bearer token; MCP uses the service's existing authenticated
transport. No model, embedding, ingestion or upload operation runs here.

Discovery returns counts for all 31 dataset groups and a thin, paginated list
of file IDs, titles, declared versions, formats and sizes. Full locations and
upstream evidence are returned by inspection.

Discover catalog IDs first, inspect a promising Dataset Card, then search or
issue a SELECT using that card's predicates. For example:

```json
{"catalog_id":"c4dt/c4dt-2026-07-20.rete","query":"SELECT ?s ?p ?o WHERE { ?s ?p ?o }","max_rows":2}
```

SPARQL is parsed with RDFLib and must be a SELECT. Updates, SERVICE and FROM
clauses are rejected structurally, including nested expressions; those words in
literals or predicate IRIs remain legal. An outer SELECT caps returned rows.
Results retain standard SPARQL JSON term types and datatype/language information.
Search supports a label prefix or an AND of literal words. Prefixes are passed
after the CLI option delimiter; contains terms beginning with a hyphen are
rejected. Rete 0.7.10 has no `schema-url`; `include_schema=true` returns 501.
Missing text indexes, unsupported old formats or unsupported query features
also return an explicit 501, never an empty successful result or live fallback.

Execution has two subprocess slots, a 30-second process/queue deadline, a
50-second operation deadline, a 128 MiB Rete cache budget, a 512 MiB Linux
process address-space ceiling, a 2 MB output ceiling, and a result row cap.
Timeout, cancellation and output overflow kill and reap the child. Run the
service in the provided Linux container: the process ceiling uses `RLIMIT_AS`.
Remote identity reads request only the first 4096 bytes, reject a full 200
response, and require a server ETag or Last-Modified validator. Only the
catalog's HTTPS GraphPlaza and Hugging Face origins are accepted. No implicit
mirror retry occurs, especially for files marked as differing.

Every response is `{data, service_version, snapshots}`. Discovery and card
inspection return an empty `snapshots` array: metadata inspection is not evidence
that entity records were queried. Inspection's `data.artifact` reports the
observed metadata separately. Successful search/query responses contain one
descriptor with `source`, `catalog_id`, `id`, and `version`. The last two include
a fingerprint of the exact artifact URL, ETag, Last-Modified, content length and
4096-byte header digest. These are observed remote validators, not a claim that
the entire artifact was cryptographically hashed. Identity is rechecked after
each operation; changed objects fail closed.

`rete` records the artifact URL, format, engine, observed identity and, where the
card explicitly provides it, `built_at`. `upstream` records original publisher
URL, explicit `source_date`/`source_version` and field-level evidence from the
catalog or Dataset Card. Rete build dates and mirror modification dates never
become original export dates. Unknown upstream fields stay null. The card is
read before each search/query when supported; absent cards retain catalog
evidence without inventing original metadata. Catalog and card assertions stay
separate, including conflicting assertions.

The service does not bulk-preflight 120 remote files. Extraction clients must
not treat a catalog revision or service version as an immutable dataset version,
nor reuse completed extraction caches without revalidating observed artifacts.

Tests use fake remote responses by default. An opt-in Docker smoke against the
427 KB C4DT artifact checks authenticated HTTP and MCP parity for remote card,
search and bounded SPARQL, including both provenance layers:

```sh
SCHOLAR_LIVE_SMOKE=1 python -m pytest tests/service/test_scholar_live.py -q
```
