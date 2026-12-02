# Concurrent HTTP and MCP reads

The sources service accepts simultaneous HTTP and MCP requests in one process.
Keep `WORKERS=1`: DuckDB writers and indexing-job coordination still use
process-local locks. More workers against the same writable index files are not
a supported scaling strategy.

`0.2.0` (measured on its `0.2.0.dev2` build) improves two read-path bottlenecks:

- Qdrant collection checks in 11 retrieval providers run in worker threads.
  A slow existence check no longer blocks the service's event loop. Searches
  still check current availability; no stale collection-result cache is added.
- Cached retrieval providers reuse the common RCP embedding and reranking
  clients' HTTP connections. Each pooled client allows up to 20 connections,
  retaining up to 10 idle keep-alive connections. Requests beyond the pool limit
  wait according to the existing HTTPX timeout. Pools belong to the service loop
  and close on shutdown. Simultaneous first calls create one provider/pool.

Pooling is enabled explicitly for the common RCP clients in the cached
`/v2/retrieval/*` providers, also used by named MCP retrieval tools. Specialized
ROR/SNSF clients keep their existing behavior; Infoscience/ETHZ already manage
their own async clients. Standalone CLI clients and generic `/v2/indices/*/search`
implementations keep request-scoped clients so repeated `asyncio.run` calls from
different threads or loops remain safe.

Authentication, schemas, result ordering, filters and the existing 120-second
retrieval/MCP timeout are unchanged. Concurrent requests do not bypass source
rate limits. A cancelled caller cannot forcibly stop synchronous I/O already
running in a worker thread.

## Reproduce the dispatch benchmark

From the installed sources environment:

```bash
python scripts/benchmark_concurrency.py --requests 32 --concurrency 1 4 8 16 --backend-delay-ms 50
```

This uses real HTTP ASGI routing, MCP client/server dispatch, and the GitHub
retrieval provider with a fake Qdrant backend. Each request has a 50 ms collection
check and a 50 ms search. Embeddings are fake. No sockets, live services, index
files, credentials, ingestion or model calls are needed. The script sets a dummy
API token only in its own process, warms each transport, verifies each result's
identity, and reports throughput, p50/p95 latency and event-loop lag.

An illustrative Docker run on 2026-11-13 (32 requests per row):

| Transport | Concurrent requests | Before req/s | After req/s | Before p95 ms | After p95 ms |
|---|---:|---:|---:|---:|---:|
| HTTP | 1 | 9.73 | 9.72 | 103 | 103 |
| HTTP | 4 | 18.13 | 37.22 | 308 | 110 |
| HTTP | 8 | 18.20 | 70.80 | 717 | 117 |
| HTTP | 16 | 18.80 | 130.25 | 827 | 125 |
| MCP | 1 | 9.46 | 9.45 | 106 | 106 |
| MCP | 4 | 17.60 | 33.92 | 331 | 119 |
| MCP | 8 | 17.53 | 59.75 | 651 | 140 |
| MCP | 16 | 17.63 | 95.75 | 1097 | 177 |

These measurements isolate the collection-check fix. They do **not** measure
connection-pooling gains, production capacity, network latency or live model
throughput. The small sample is a reproducible comparison, not a latency SLO.
[Raw measurements](benchmarks/concurrency-2026-11-13.json) include all values.

Deterministic tests additionally hold backend calls open and verify that 2, 8
and 16 mixed HTTP/MCP requests enter concurrently while health remains responsive.
Pool tests cover reuse, result isolation, cancellation, initialization failure,
shutdown and standalone clients across event loops. The paired Docker smoke test
also issues eight calls through one MCP client over real HTTP, alongside four
HTTP lookups and a health request, using a temporary DuckDB index.

## Capacity limits and next measurements

Tune client-side parallelism against the actual Qdrant instance and model quota;
16-way concurrency passing local tests is not a production guarantee. The pool
limit is per client, not a global service admission limit. Federated searches can
multiply downstream calls. The service has no new bounded request queue in this
change, and cold provider construction can still briefly block the event loop.

The next useful deployment measurements are mixed-source p95 latency, upstream
429s, connection-pool waits, and event-loop lag during concurrent ingestion.
If these show saturation, add a shared read-admission budget and isolate more
blocking initialization/ingestion work. Separate read replicas require an
explicit read-only snapshot deployment before increasing process count.
