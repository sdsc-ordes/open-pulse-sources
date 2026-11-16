# Communities Index

A small DuckDB-backed index that enumerates the **Zenodo communities**
belonging to a set of parent organisations (EPFL, ETH Zürich, CERN,
CERN openlab). It is the lookup table that lets the
[Zenodo index](zenodo-index.md) attribute each record to a parent
organisation. Lives at `open_pulse_sources/index/zenodo_communities/`.

## Why it exists

Zenodo records carry community slugs, but a slug like `epfl-chili` or
`cernopenlab` means nothing on its own. The communities index resolves
each slug to a `parent_org`, so:

- `zenodo ingest --scope cern` knows *which* community slugs to crawl
- every persisted Zenodo record can be stamped with `community_ids` and
  `primary_community_id`
- the federated layer can answer "which communities belong to EPFL?"

## Architecture

A single DuckDB file at
`data/index/zenodo_communities/duckdb/zenodo_communities.duckdb` with one table,
`communities`. There is no embedding / Qdrant layer — this is a plain
metadata index, queried by exact slug or `parent_org`.

```
config/index/zenodo_communities.yaml
        │  parents: epfl / ethz / cern / cern_openlab
        ▼
┌─ Build ───────────────────────────────────────────────────────────────┐
│  1. hardcoded_slugs   → GET /api/communities/<slug>   (curator-vetted) │
│  2. discovery_queries → GET /api/communities?q=<kw>   (auto-discovery) │
│        └─ affiliation_check_regex filters fuzzy false-positives        │
│  3. upsert into DuckDB, deduplicated by community_id                   │
└──────┬─────────────────────────────────────────────────────────────────┘
       ▼
   communities (community_id PK, parent_org, source_slug, title, …)
```

## Config

`config/index/zenodo_communities.yaml` lists one block per parent org:

```yaml
parents:
  cern:
    label: "CERN"
    discovery_queries:
      - "CERN"
      - "ATLAS Collaboration"
    # Applied to title+description of *discovered* hits only — hardcoded
    # slugs bypass it. Zenodo's `?q=` is fuzzy ("CERN" also matches
    # CERMN / CERTH / CERIC), so this regex drops false-positives.
    affiliation_check_regex: "\\b(CERN|LHCb|Large Hadron Collider|cern\\.ch)\\b"
    hardcoded_slugs:
      - cerneducation
      - cernsciencegateway
```

- **`hardcoded_slugs`** — known-good slugs, fetched directly. Always
  kept (curator-vetted).
- **`discovery_queries`** — `?q=<keyword>` searches that pick up
  newly-created communities without editing the file.
- **`affiliation_check_regex`** — optional. Filters discovered hits
  whose title/description does not actually mention the institution.

## CLI

```bash
python -m open_pulse_sources.index.zenodo_communities.cli build              # full build (hardcoded + discovery)
python -m open_pulse_sources.index.zenodo_communities.cli build --no-discovery   # hardcoded slugs only
python -m open_pulse_sources.index.zenodo_communities.cli stats              # row counts per parent_org
```

`build` is idempotent — communities are upserted by `community_id`
(`https://zenodo.org/communities/<slug>`), so overlap between hardcoded and discovered slugs is
harmless.

### Bootstrap and coverage

Run from the sources checkout so the default config resolves. Set
`INDEX_DATA_DIR` explicitly to the index root mounted by the service (for
example, `/app/data/index` in a container). The CLI creates the database;
starting the retrieval service does not fetch community metadata. A missing
index makes `/v2/extractor/zenodo-community` return 503. An empty database is
not evidence that the source is ready.

For a first build or refresh, point `INDEX_DATA_DIR` at a separate staging
root and run `build` followed by `stats`. Check the logs for HTTP failures,
verify the expected curated slugs and parent counts, then close the writer
and validate the database with a read-only connection. Publish the validated
file atomically into the service's index root. Preserve an existing database
and any `.ro.duckdb` snapshot before replacement; retrieval prefers a snapshot
when present, so an old snapshot must not silently mask a refreshed database.
Never build directly into a read-only service mount.

The default config scopes discovery to EPFL, ETH Zurich, CERN and CERN
openlab. Each discovery query is bounded to five pages of 50 results; failed
curated lookups can fall back to two search pages. No embeddings, Qdrant,
record downloads or credentials are needed. This is a configured community
catalog, **not an exhaustive index of all Zenodo communities**. The build
summary counts upserts per parent, which can overlap; `stats` reports the
actual distinct stored rows. Record missing slugs, upstream failures and
query limits alongside a bootstrap's coverage report.

## Schema

```sql
communities (
    community_id       TEXT PRIMARY KEY,   -- e.g. https://zenodo.org/communities/epfl-chili
    source             TEXT NOT NULL,      -- "zenodo_records"
    source_slug        TEXT NOT NULL,      -- the bare Zenodo slug
    parent_org         TEXT,               -- epfl | ethz | cern | cern_openlab
    title              TEXT,
    description        TEXT,               -- HTML-stripped
    url                TEXT,
    visibility         TEXT,
    created_at         TIMESTAMP,
    updated_at         TIMESTAMP,
    curator_names      JSON,
    member_count       INTEGER,
    record_count       INTEGER,
    keywords           JSON,
    raw                JSON,               -- full Zenodo API payload
    ingested_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
)
```

## Federated layer

`open_pulse_sources/index/_federated/adapters/zenodo_communities.py` registers a
DuckDB-backed adapter so the communities index participates in the
cross-index federated fan-out (registered as `zenodo_communities` in
`open_pulse_sources/index/_federated/registry.py`).
