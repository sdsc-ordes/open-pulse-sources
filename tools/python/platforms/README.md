# Deterministic Platform Ontology Tooling (`tools/python/platforms/`)

Reproducible upstream schema catalog, deterministic Turtle compilers, and schema-vs-wire
comparison tools for the 33 source-faithful platform ontologies registered in
`open_pulse_sources.common.platform_ontologies.PLATFORM_ONTOLOGIES`
(`https://openpulse.science/ontology/platforms/<name>#`).

## Files

| Path | Role |
|---|---|
| `schemas_registry.json` | HTTP-verified catalog (`212` upstream schema URLs + `173` `GET` probe endpoints across all `33` platforms): OpenAPI/Swagger specs, JSON Schemas, XSD/DTDs, GraphQL SDL, OWL/SHACL ontologies, Protobuf specs, and CSV header schemas |
| `fetch_schemas.py` | Offline CI validator (`--check` against `PLATFORM_ONTOLOGIES` and `platforms/<name>/`), inventory table (`--summary`), and SHA-256 deterministic downloader (`--fetch`) for upstream schemas |
| `sync_models.py` | Deterministically populates `platforms/<name>/models/` across all 33 platforms (`manifest.json`, uniform Draft 2020-12 `platform-model.schema.json` compiled from `<name>-combined.ttl`, and upstream/sliced/inferred schema artifacts) |
| `turtle_emitter.py` | Self-contained Intermediate Representation (`PlatformIR`), declarative alignment overlay merger (`apply_overlay`), and 4-file Turtle bundle emitter (`definitions`, `enumerations`, `shapes`, `combined`) |
| `from_openapi_schema.py` | **Method 1 (Published Schema Compiler):** deterministically compiles OpenAPI 3.0/3.1 endpoints, JSON Schemas (`$defs`/`definitions`), and upstream OWL/RDFS schemas into 4-file `.ttl` packages |
| `from_api_probes.py` | **Method 2 (Wire API Probe Compiler):** executes reproducible HTTP `GET` probe calls (or reads captured wire snapshots) and deterministically infers classes, nested `sh:node` shapes, verbatim properties, and `xsd:*` types |
| `configs/<platform>.json` | Reproducible endpoint routes, schema URLs, class aliases, and probe calls (`github`, `huggingface`, `infoscience`, `zenodo`) |
| `overlays/<platform>_overlay.json` | Declarative semantic alignment sidecar (`skos:exactMatch`, `skos:closeMatch`, `rdfs:subPropertyOf` to `pulse:` / `schema:`, plus `TRAP:` `skos:editorialNote`s) preserved across deterministic schema refreshes |
| `fixtures/infoscience/` | Captured verbatim DSpace-CRIS 7.6 `/server/api/discover/search/objects` HAL+JSON wire fixtures so Infoscience probe compilation runs offline without tripping EPFL's AWS WAF burst limit |
| `compare_multi_platforms.py` / `compare_methods.py` | Head-to-head Method 1 vs. Method 2 (+ optional `--ontology-root` baseline & `shacl-shacl.ttl`) evaluators |

## Usage

```bash
# 1. Verify the 33-platform schema & probe registry offline against PLATFORM_ONTOLOGIES
uv run python tools/python/platforms/fetch_schemas.py --check

# 2. Download & SHA-256 hash official upstream schemas for selected platforms
uv run python tools/python/platforms/fetch_schemas.py --fetch github huggingface zenodo ror openalex

# 3. Compile a 4-file platform ontology bundle deterministically from OpenAPI / JSON Schema (Method 1)
uv run python tools/python/platforms/from_openapi_schema.py \
  --config tools/python/platforms/configs/github.json \
  --overlay tools/python/platforms/overlays/github_overlay.json \
  --out-dir .cache/generated/github_openapi

# 4. Compile a 4-file platform ontology bundle deterministically from live HTTP GET probes (Method 2)
uv run python tools/python/platforms/from_api_probes.py \
  --config tools/python/platforms/configs/huggingface.json \
  --overlay tools/python/platforms/overlays/huggingface_overlay.json \
  --out-dir .cache/generated/huggingface_probes

# 5. Compare Method 1 vs. Method 2 across configured platforms
uv run python tools/python/platforms/compare_multi_platforms.py \
  --platforms github huggingface infoscience zenodo
```
