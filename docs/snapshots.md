# Read-only scholarly snapshots

`GET /v2/snapshots/manifest` and `POST /v2/snapshots/{provider}/{method}`
use the existing `API_TOKEN` bearer authentication. These routes read Rete files;
they never ingest data, start a Rete server, open an update journal, or fall back
to live providers. Existing retrieval/indexing routes keep their behavior.

The service image includes the Rete CLI from `ghcr.io/caviri/rete-cli:0.7.10`.
No Rete Python package is required. Mount snapshots read-only into this service,
not into GME. `config/snapshots.yaml` is a Pydantic-validated registry containing
file locations, export versions, SELECT templates, and response adapters. Set
`SNAPSHOT_REGISTRY_PATH` to use another complete registry. Relative paths resolve
against the service working directory; absolute mount paths are recommended.

The supplied registry expects:

| Source | File | Operations |
| --- | --- | --- |
| ROR | `/snapshots/ror-v1.54.rete` | `get_organization`, `search_organizations`, RAG-compatible `search` |
| ORCID | `/snapshots/orcid__orcid-2025-10-01.rete` | `get_person_by_orcid`, `search_persons` |
| Infoscience | `/snapshots/epfl-infoscience.rete` | `search_person`, `search_orgunit`, `search_publications` |

POST bodies are existing provider keyword arguments, for example
`{"ror_id":"02s376052"}`, `{"orcid_id":"0000-0002-1825-0097"}` or
`{"query":"DeepLabCut","rows":10,"start":0}`. Search rows are limited to 100,
offsets to 10,000, and queries to 512 characters. Unknown fields are rejected.
ROR RAG `search` accepts `query` and `top_k`; only worldwide lexical search
without filters or reranking is currently mapped. ROR searches case-insensitive
substrings in names, aliases and acronyms, returning the canonical display name.
Infoscience searches case-insensitive substrings in the source title. ORCID searches an exact,
case-sensitive full name: this export has no full-text/label index. Solr-style
structured ORCID queries are explicitly unsupported. Missing ORCID email,
department, and alternate-name data are not inferred.

Successful responses use `{"data":...,"service_version":...,"snapshots":[...]}`.
Each snapshot descriptor contains `source`, `id`, and `version`. Its version is
the operator-configured export version plus a digest of file size, nanosecond
mtime/ctime, device/inode and the SHA-256 of the first 4 KiB. This identifies locally observed file
state without hashing multi-gigabyte exports; it is **not** a full-file content
checksum. Update the configured version whenever replacing an export, even if
file metadata is deliberately preserved. The Infoscience default version is an
explicit local-export placeholder; replace it with the export revision/date.

The manifest `data` contains `fingerprint` and a `sources` mapping. Its fingerprint
includes the complete registry and file identities, including missing-file state.
Source entries list supported methods, availability and the same descriptor
returned by queries. Missing files produce no successful snapshot assertion.
Queries compare file identity before and after execution and reject a changed
snapshot so clients can refresh their manifest and cache identity.

Unmapped operations/search capabilities return 501, invalid inputs 422, absent
individual records 404, missing/invalid backend configuration or files 503, and
query deadlines 504. Errors do not expose operator file paths or backend stderr.
An empty successful search means a completed query found no matches.

Execution uses `asyncio.create_subprocess_exec` with an argument vector, never a
shell. User values are escaped SPARQL literals; ORCID IRIs are derived only after
identifier validation. Templates must be bounded local SELECTs. The default
20-second execution deadline applies to each subprocess; queue admission has a
separate 20-second deadline. At most two processes execute globally, with one per
source by default; the shipped Infoscience mapping allows two. At most 32 queries
can queue. A deadline, the final shared caller's
cancellation, or shutdown kills and reaps the process; one caller cancelling
does not interrupt other callers sharing its result. Stdout is capped at 4 MB
and results at 10,000 bindings. The configured
256 MiB `--memory-budget-mb` bounds Rete's read caches, **not all join/operator
allocations**; use container memory limits for an overall process limit. ORCID
hydration uses two direct indexed reads to avoid an expensive optional join.

ROR and Infoscience use `strategy: bounded_hydration`: `candidate_sparql` selects
distinct matching IDs with the requested `LIMIT`/`OFFSET`, then one bounded query
hydrates only those IDs. Property branches use `UNION` rather than multiplying
independent multivalued properties through optional joins. Both direct creator
literals and linked Infoscience author names are retained. Hydration requests
10,001 rows as an overflow sentinel and rejects more than 10,000; it never returns
an apparently complete, truncated record. No intermediate top-k candidate list
is used before the full title/name predicate is evaluated. Pagination has no
guaranteed ordering, as with the earlier mappings.

The candidate query retains its original full `CONTAINS` expression and adds a
logically implied substring filter on the longest alphanumeric fragment. In Rete
0.7.5, one common fragment can make a multi-fragment needle exceed the text
index's token-expansion bound; the separate selective fragment still provides a
usable seed. Rete rechecks the full expression, preserving substring semantics,
Unicode and punctuation. The `rete search --contains` CLI is deliberately not
used: its whole-word semantics would lose substring matches. Native SPARQL uses
the file's text index only when it covers the queried predicates; missing or
inapplicable indexes fall back to the same bounded SELECT scan. A scan deadline
is an explicit failure, never a successful empty response. Existing files do not
need rebuilding. The original `sparql` mappings remain available with
`strategy: template` for comparison and operator rollback.

Completed results are reused within the source service, with defaults of 256
entries, 16 MiB total and a 300-second TTL. Identical requests share execution.
Cache identity includes the observed file and the complete mapping configuration;
responses keep the source snapshot envelope. Failures are not cached as empty
searches. Registry fields `cache_max_entries`, `cache_max_bytes`,
`cache_ttl_seconds`, `queue_timeout_seconds`, `max_queued`, global
`max_concurrent` and per-source `max_concurrent` control these bounds.
The global concurrency ceiling is initialized when the executor starts; restart
the service after changing it. Query logs separate `queue_ms` and `execution_ms`.

MCP remains unchanged: snapshot reads currently use the authenticated HTTP
surface. Additional schemas can be mapped in the YAML registry and normalized
through the bounded response adapters; unsupported sources must not be routed to
live services by a strict snapshot client.

`tests/service/test_snapshots.py` covers authentication, strict arguments,
fingerprint/descriptor freshness, errors, escaping, provider normalization,
timeouts/cancellation, output limits and process concurrency. With `rete` on PATH
it also builds temporary RDF fixtures and verifies the real CLI and linked
publication-author mappings. Existing snapshots are never modified by tests.
`tests/service/test_snapshot_search.py` additionally checks indexed and indexless
fixtures, substring/escaping semantics, pagination, ROR aliases/acronyms and
hydration overflow. `tests/service/test_snapshot_runtime.py` checks request
sharing, cache eviction, cancellation and resource limits.

See [performance measurements and tuning](snapshot-performance.md) for the
storage comparison, concurrency measurements and deployment guidance.
