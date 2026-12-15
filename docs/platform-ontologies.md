# Source-Faithful Platform Ontologies & Verbatim `raw` Wire Fidelity

Every upstream platform and scholarly `.rete` graph indexed or served by
`open-pulse-sources` aligns to a standalone, source-faithful **Open Pulse
Platform Ontology & Data Model** package in `platforms/<platform>/` (`models/`
plus the 4 generated `.ttl` files) under the namespace pattern:

```text
https://openpulse.science/ontology/platforms/<platform>#
```

Platform ontologies mirror **verbatim upstream wire keys** (`snake_case`,
`camelCase`, or `kebab-case`) while using collision-free **camelCase RDF
prefixes** (`gitHub:`, `huggingFace:`, `openAlex:`, `dataCite:`, `infoScience:`,
etc.) so raw JSON payloads validate directly via JSON-LD `@vocab` with zero key
renaming:

```json
{
  "@context": {
    "@vocab": "https://openpulse.science/ontology/platforms/huggingface#"
  },
  "@id": "https://huggingface.co/google/flan-t5-base",
  "@type": "Model"
}
```

---

## 1. Registry of All 33 Platform Ontologies

`open_pulse_sources/common/platform_ontologies.py` is the single immutable
registry (`PLATFORM_ONTOLOGIES`) and provides `resolve_store_ontology(store_name)`
and `resolve_dataset_ontology(dataset_key)`.

| Platform (`platform`) | Prefix (`prefix`) | Namespace IRI (`ontology_iri`) | Package Path (`platforms/`) | Index Stores / Catalog Keys |
|---|---|---|---|---|
| `biosyslit` | `biosyslit` | `https://openpulse.science/ontology/platforms/biosyslit#` | `platforms/biosyslit` | `.rete`: `biosyslit` |
| `c4dt` | `c4dt` | `https://openpulse.science/ontology/platforms/c4dt#` | `platforms/c4dt` | `.rete`: `c4dt` |
| `cordis` | `cordis` | `https://openpulse.science/ontology/platforms/cordis#` | `platforms/cordis` | `.rete`: `cordis` |
| `crossref` | `crossRef` | `https://openpulse.science/ontology/platforms/crossref#` | `platforms/crossref` | `.rete`: `crossref`, `crossref-citations` |
| `datacite` | `dataCite` | `https://openpulse.science/ontology/platforms/datacite#` | `platforms/datacite` | `.rete`: `datacite` |
| `dblp` | `dblp` | `https://openpulse.science/ontology/platforms/dblp#` | `platforms/dblp` | `.rete`: `dblp` |
| `deps-dev` | `depsDev` | `https://openpulse.science/ontology/platforms/deps-dev#` | `platforms/deps-dev` | `.rete`: `deps-dev`, `deps-dev-{cargo,pypi,npm-0}` |
| `dockerhub` | `dockerHub` | `https://openpulse.science/ontology/platforms/dockerhub#` | `platforms/dockerhub` | store: `dockerhub` |
| `ecosyste-ms` | `ecosysteMs` | `https://openpulse.science/ontology/platforms/ecosyste-ms#` | `platforms/ecosyste-ms` | `.rete`: `ecosyste-ms`, `ecosyste-ms-{science,papers,services}` |
| `enac-it4research` | `enacIt4research` | `https://openpulse.science/ontology/platforms/enac-it4research#` | `platforms/enac-it4research` | `.rete`: `enac-it4research`, `epfl-enac-it4research` |
| `epfl-graph` | `epflGraph` | `https://openpulse.science/ontology/platforms/epfl-graph#` | `platforms/epfl-graph` | store: `epfl_graph`; `.rete`: `epfl-graph`, `graphontology` |
| `ethz-research-collection` | `ethzResearchCollection` | `https://openpulse.science/ontology/platforms/ethz-research-collection#` | `platforms/ethz-research-collection` | store: `ethz_research_collection`; `.rete`: `ethz-research-collection` |
| `figshare` | `figshare` | `https://openpulse.science/ontology/platforms/figshare#` | `platforms/figshare` | `.rete`: `figshare` |
| `gharchive` | `ghArchive` | `https://openpulse.science/ontology/platforms/gharchive#` | `platforms/gharchive` | `.rete`: `gharchive`, `gharchive-2026-06`, `github-archive` |
| `github` | `gitHub` | `https://openpulse.science/ontology/platforms/github#` | `platforms/github` | stores: `github_{repos,users,organizations}` |
| `gitlab` | `gitLab` | `https://openpulse.science/ontology/platforms/gitlab#` | `platforms/gitlab` | stores: `gitlab_{epfl,ethz,datascience}_{projects,groups,users}` |
| `gotriple` | `goTriple` | `https://openpulse.science/ontology/platforms/gotriple#` | `platforms/gotriple` | `.rete`: `gotriple`, `go-triple` |
| `huggingface` | `huggingFace` | `https://openpulse.science/ontology/platforms/huggingface#` | `platforms/huggingface` | stores: `huggingface_{models,datasets,spaces,users,organizations,papers}`; `.rete`: `hugging-face` |
| `imaging-plaza` | `imagingPlaza` | `https://openpulse.science/ontology/platforms/imaging-plaza#` | `platforms/imaging-plaza` | `.rete`: `imaging-plaza` |
| `infoscience` | `infoScience` | `https://openpulse.science/ontology/platforms/infoscience#` | `platforms/infoscience` | store: `infoscience`; `.rete`: `epfl-infoscience` |
| `oamonitor` | `oaMonitor` | `https://openpulse.science/ontology/platforms/oamonitor#` | `platforms/oamonitor` | store: `oamonitor` |
| `openaire` | `openAire` | `https://openpulse.science/ontology/platforms/openaire#` | `platforms/openaire` | `.rete`: `openaire` |
| `openalex` | `openAlex` | `https://openpulse.science/ontology/platforms/openalex#` | `platforms/openalex` | store: `openalex`; `.rete`: `openalex`, `semopenalex`, `openalex-astrocytes` |
| `opencitations` | `openCitations` | `https://openpulse.science/ontology/platforms/opencitations#` | `platforms/opencitations` | `.rete`: `opencitations`, `opencitations-{meta,index}` |
| `orcid` | `orcid` | `https://openpulse.science/ontology/platforms/orcid#` | `platforms/orcid` | store: `orcid`; `.rete`: `orcid` |
| `orkg` | `orkg` | `https://openpulse.science/ontology/platforms/orkg#` | `platforms/orkg` | `.rete`: `orkg` |
| `oss-github-benchmark` | `ossGithubBenchmark` | `https://openpulse.science/ontology/platforms/oss-github-benchmark#` | `platforms/oss-github-benchmark` | `.rete`: `oss-github-benchmark`, `digital-sustainability-oss-github-benchmark` |
| `renkulab` | `renkuLab` | `https://openpulse.science/ontology/platforms/renkulab#` | `platforms/renkulab` | store: `renkulab` |
| `ror` | `ror` | `https://openpulse.science/ontology/platforms/ror#` | `platforms/ror` | store: `ror`; `.rete`: `ror` |
| `snsf` | `snsf` | `https://openpulse.science/ontology/platforms/snsf#` | `platforms/snsf` | store: `snsf` |
| `swissubase` | `swissUbase` | `https://openpulse.science/ontology/platforms/swissubase#` | `platforms/swissubase` | store: `swissubase`; `.rete`: `swissubase` |
| `wikidata-ontology` | `wikidataOntology` | `https://openpulse.science/ontology/platforms/wikidata-ontology#` | `platforms/wikidata-ontology` | `.rete`: `wikidata-ontology` |
| `zenodo` | `zenodo` | `https://openpulse.science/ontology/platforms/zenodo#` | `platforms/zenodo` | stores: `zenodo_{records,communities}`; `.rete`: `zenodo-records` |

---

## 2. HTTP Discovery Surfaces

The index, `.rete`, and scholar-catalog discovery endpoints surface
`ontology_iri` and `ontology_prefix` so consumers never guess namespaces from
store filenames or dataset slugs:

1. **`GET /v2/manifest`** (`open_pulse_sources/index/_federated/manifest.py`):
   Every registered store entry carries `ontology_platform`, `ontology_prefix`,
   and `ontology_iri` whenever `adapter.platform_ontology` or
   `resolve_store_ontology(adapter.name)` resolves (synthetic test adapters
   with unknown names omit those optional keys).
2. **`GET /v2/rete/datasets`** (`config/rete/catalog.json` +
   `open_pulse_sources/index/_rete/catalog.py`):
   Each catalog entry declares `"ontology_iri"` and `"ontology_prefix"`, echoed
   through `ReteDataset.to_dict()` and `ReteDatasetSummary`.
3. **`POST /v2/scholar-snapshots/list` & `POST /v2/scholar-snapshots/inspect`**
   (`open_pulse_sources/service/scholar_snapshots.py`):
   Snapshot summary items, per-dataset group summaries, and `inspect` responses
   include `ontology_iri` and `ontology_prefix` resolved from `entry.dataset`
   (non-platform synthetic entries such as `open-pulse` or `scholar` omit them).

> **Note:** `GET /v2/snapshots/manifest` intentionally retains its strict
> `SnapshotDescriptor` + `{available, methods}` schema without extra keys so
> strict `extra="forbid"` extractor clients continue validating local snapshot
> manifests unchanged.

---

## 3. Verbatim `raw` JSON Wire-Fidelity Contract

Across every DuckDB index store, the `raw` `JSON` column preserves the
**complete, unmutated upstream wire payload** as received from the source API or
data dump, separate from normalized SQL projection columns:

- **Hugging Face (`huggingface_{models,datasets,spaces,users,organizations,papers}`)**:
  `HFClient` requests the full upstream `expand[]` property set supported by the
  installed `huggingface_hub` client (`siblings`, `baseModels`, `config`,
  `safetensors`, `gguf`, `transformersInfo`, `spaces`, `models`, `datasets`,
  `disabled`, `private`, `subdomain`, `trendingScore`, `usedStorage`,
  `resourceGroup`, etc.) and captures the unmutated HTTP JSON dict on
  `info._raw_wire` before `ModelInfo` / `DatasetInfo` / `SpaceInfo` /
  `Organization` / `User` mutates its input kwargs via `.pop()`.
- **OpenAlex (`openalex`)**:
  `iter_works`, `iter_authors`, `iter_institutions`, `iter_sources`,
  `iter_topics`, and `iter_concepts` default to `select_fields=None` (no
  server-side `select=` projection), persisting full OpenAlex entities in
  `*.raw` matching `fetch_work()`.
- **ORCID (`orcid`)**:
  `RealORCIDProvider.get_raw_record` (`OrcidIndexClient.get_raw_record`) fetches
  and caches `GET /{orcid}/record`, persisting the full hyphenated ORCID v3.0
  JSON document in `persons.raw` (falling back to `dict(record)` only for
  stub/fake test providers).
- **Zenodo (`zenodo_records`, `zenodo_communities`)**:
  `records.raw` stores the full Zenodo record JSON, `communities.raw` stores the
  full community JSON, and `creators.raw` stores the verbatim upstream
  `metadata.creators[i]` object (`name`, `affiliation`, `orcid`, `gnd`, `type`).
- **RenkuLab (`renkulab`)**:
  `projects.raw`, `groups.raw`, `users.raw`, and `data_connectors.raw` store the
  full Renku v2 API payloads. Member discovery (`ensure_user_from_member` /
  `preserve_raw=True`) inserts missing user stubs without clobbering an existing
  user profile's `users.raw` with a membership `{role}` object.
- **SWISSUbase (`swissubase`)**:
  `studies` retains `raw_overview`, `raw_main`, and `raw_dynamic_blocks` plus a
  unified `studies.raw` JSON column containing
  `{"overview": overview, "main": main, "dynamic_blocks": dynamic_blocks}`
  (migrated idempotently in `bootstrap()`).
- **ROR (`ror`)**:
  `records` retains `records.record` for existing readers and populates
  `records.raw` identically (adding and backfilling `raw = record` idempotently
  in `bootstrap()`).
- **GitHub, GitLab, Infoscience, ETHZ Research Collection, SNSF, Docker Hub, OA Monitor**:
  Continue storing verbatim REST / OAI-PMH / CSV-row JSON payloads in `raw`.

---

## 4. Platform Data Models, Generated TTLs & Deterministic Compilers (`platforms/` & `tools/python/platforms/`)

`platforms/<name>/` houses both the upstream machine-readable data models
(`platforms/<name>/models/`) and the 4 generated RDF/SHACL Turtle files
(`<name>-{definitions,enumerations,shapes,combined}.ttl`) for all 33 registered
platforms. `tools/python/platforms/` contains the deterministic schema catalog,
model synchronizer, and Turtle compilers:

- `schemas_registry.json` & `fetch_schemas.py`: HTTP-verified catalog of `212`
  official upstream schema URLs (OpenAPI 3.x / Swagger 2.0, JSON Schema, XSD/DTD,
  GraphQL SDL, OWL/SHACL, Protobuf, CSV header schemas) and `173` reproducible
  `GET` probe endpoints, validated offline against `platforms/` via
  `uv run python tools/python/platforms/fetch_schemas.py --check`.
- `sync_models.py`: deterministically populates `platforms/<name>/models/` with
  each platform's upstream schema artifacts, a uniform Draft 2020-12
  `platform-model.schema.json`, and SHA-256 `manifest.json`.
- `from_openapi_schema.py` (**Method 1**): deterministic compiler from published
  OpenAPI / JSON Schema / RDF specifications into 4-file platform `.ttl` bundles.
- `from_api_probes.py` (**Method 2**): deterministic compiler from live or
  captured HTTP `GET` wire JSON payloads into 4-file platform `.ttl` bundles.
- `turtle_emitter.py`, `configs/*.json`, `overlays/*_overlay.json`, and
  `compare_multi_platforms.py`: shared IR, declarative `pulse:`/`schema:`
  alignment & `TRAP:` overlay sidecars, and schema-vs-wire discrepancy evaluator.
