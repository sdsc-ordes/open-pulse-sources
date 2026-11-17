# Snapshot performance

Snapshot latency depends on query shape, storage and the number of concurrent
readers. Start with the bounded defaults in `config/snapshots.yaml`; increase
capacity after measuring your files and workload. Run one service worker so the
process-local cache and execution limits coordinate all requests.

## What the service does

- ROR and Infoscience select matching IDs before hydrating their properties.
  The full substring condition is retained, with an implied selective fragment
  that helps Rete use its text index. Hydration rejects overflow instead of
  returning a silently incomplete record.
- Identical concurrent requests share one operation. Successful results are
  cached for 300 seconds, up to 256 entries and 16 MiB. Errors are not cached.
  File identity, mapping configuration and normalized arguments participate in
  the key. Cached responses retain snapshot and original-source provenance.
- Two Rete processes may run globally, with one each for ROR and ORCID and two
  for Infoscience. The generic per-source default remains one. Up to 32 subprocess
  requests may queue. Queue and execution each have a separate 20-second
  deadline; a multi-query operation can therefore take longer than 20 seconds.
  Cancelling one shared caller leaves other callers running; cancellation of
  the last caller or service shutdown kills and reaps outstanding processes.

These controls apply to the local `/v2/snapshots/*` backend. The remote scholar
catalog and generic MCP queries have their own execution path. Unsupported
snapshot operations remain explicit errors; faster execution does not add
missing records to an older export. See [snapshot configuration](snapshots.md)
for matching semantics, identity limitations and API contracts.

## Local measurements, 17 November 2026

Tests used Rete 0.7.5 in Linux Docker on a Windows host. They are operational
measurements, not a cold-disk or statistically repeated performance study.

On the same read-only Windows bind mount, Infoscience's
`git-metadata-extractor` search changed from a 20-second timeout to a completed
empty result in 2.31 seconds. `astropy` changed from 3.17 to 1.94 seconds and
`scipy` from 3.50 to 2.32 seconds. `DeepLabCut` was slightly slower (3.21 to
3.36 seconds), with the same three article IDs. The optimization is especially
useful for expensive multi-fragment misses, not a uniform speedup.

A separate storage test used the **unchanged old query mappings** and
SHA-256-identical copies of ROR and Infoscience. Each cell below has two runs;
both locations had warm OS caches after checksum verification.

| Query | Windows bind mount | Linux Docker volume |
| --- | --- | --- |
| ROR Lausanne | 0.29 / 0.24 s | 0.19 / 0.19 s |
| Infoscience DeepLabCut | 3.68 / 2.75 s | 1.86 / 1.72 s |
| Infoscience git-metadata-extractor | >25 / >25 s, timed out | 6.94 / 6.18 s, completed empty |

The optimized service was then exercised through its authenticated HTTP route
using eight distinct ROR/Infoscience requests, each submitted twice concurrently,
on the Linux volume. Each configuration had an empty result cache initially;
OS caches remained warm. The repeat batch used the populated result cache.

| Global / per-source slots | First 16 requests | Repeated 16 requests |
| --- | --- | --- |
| 2 / 1 | 3.87 s | 0.11 s |
| 4 / 2 | 2.30 s | 0.11 s |
| 8 / 4 | 2.04 s | 0.13 s |

All 96 responses succeeded, carried upstream lineage, and matched their cached
counterparts byte-for-byte after canonical JSON serialization. Each initial
batch coalesced eight duplicate callers; repeated batches launched no new Rete
processes. Increasing from four to eight slots saved only 0.26 seconds while
aggregate subprocess time rose from 4.36 to 6.58 seconds. Keep the conservative
2 / 1 limits for unknown workloads. For this small Linux-volume workload,
4 / 2 is a useful setting to evaluate; it has not been validated for the much
larger ORCID file or sustained production load.

A follow-up Gimie rule-based extraction kept the global limit at two and raised
only Infoscience from one to two. It completed in 132.2 seconds, compared with
149.2 seconds at one Infoscience slot and 145.4 seconds on the old implementation.
The person stage fell from 46.2 to 33.8 seconds. All three runs returned 50
entities, 242 triples and all three expected facts; canonical and substrate SHACL
and upstream lineage checks passed. The follow-up ran alone, while the first two
runs shared resources, so this does not isolate the setting's causal effect.
The shipped registry now uses two Infoscience slots, matching the old global
limit's possible parallelism, while leaving ROR and ORCID at one. Infoscience can
occupy both global slots temporarily; other sources may queue. Operators needing
stronger isolation can restore one Infoscience slot.

Artifacts are retained in the paired GME development checkout under
`data/benchmarks/snapshot-performance-20261117/` (`storage.json`,
`concurrency.json`); the same-mount query comparison is under
`.staging/snapshot-performance/query-strategy-results.json`.

## Deployment and tuning

On Docker Desktop, place frequently queried immutable snapshot files in a
Linux-backed Docker volume or Linux filesystem. Copy them once, verify full
checksums, and mount the destination read-only at `/snapshots`. Keep the
registry paths aligned with the copied filenames. Moving files changes their
observed identity, so treat this as a new observed snapshot descriptor even
when the bytes are identical. The service never copies or rewrites exports.

Use `SNAPSHOT_REGISTRY_PATH` to select an operator-owned YAML registry. To test
four global slots, set its top-level `max_concurrent: 4` and the relevant
`sources.<name>.max_concurrent: 2`; restart the service after changing global
capacity. Keep ORCID at one until measured. Container memory limits should
account for every concurrent process: `memory_budget_mb` bounds Rete's read
caches, not all query allocations.

Monitor queue and execution times separately in query logs (`queue_ms` and
`execution_ms`). A long queue suggests saturation; a long execution suggests
query or storage work. Do not increase concurrency to conceal an unindexed
scan. For a repeatable comparison, record registry revision, source identities,
storage location, requested rows, cache state, response IDs, error counts and
provenance alongside elapsed time.
