# Open Pulse Platform Data Models & Source-Faithful Ontologies (`platforms/`)

This directory holds the **upstream machine-readable data models** and the
**4-file generated RDF/SHACL Turtle bundles** for all 33 platforms registered in
`open_pulse_sources.common.platform_ontologies.PLATFORM_ONTOLOGIES` under the
`https://openpulse.science/ontology/platforms/<name>#` namespace.

## Package Anatomy (`platforms/<name>/`)

Every platform `<name>` follows an identical layout:

```text
platforms/<name>/
  models/
    manifest.json                  # SHA-256 digests + upstream URL provenance for all models & TTLs
    platform-model.schema.json     # Uniform JSON Schema (Draft 2020-12) compiled from <name>-combined.ttl
    01_<upstream-schema>.*         # Official upstream OpenAPI / Swagger / JSON Schema / XSD / DTD / Proto / CSV headers
  <name>-definitions.ttl           # OWL classes, verbatim wire properties, pulse:/schema: alignments & TRAP notes
  <name>-enumerations.ttl          # Closed vocabulary enumerations and skos:notation wire values
  <name>-shapes.ttl                # Open SHACL NodeShapes validating zero-translation JSON-LD (@vocab) wire payloads
  <name>-combined.ttl              # Deterministic combined single-file Turtle bundle
```

## Regenerating & Validating

All deterministic fetching, slicing, JSON Schema compilation, and Turtle
compilers live under `tools/python/platforms/`:

```bash
# 1. Validate all 33 platform packages (models/ + 4 .ttl files + schemas_registry.json)
uv run python tools/python/platforms/fetch_schemas.py --check

# 2. Refresh platforms/<name>/models/ from upstream schemas and <name>-combined.ttl
uv run python tools/python/platforms/sync_models.py

# 3. Deterministically compile a 4-file Turtle bundle from OpenAPI / JSON Schema (Method 1)
uv run python tools/python/platforms/from_openapi_schema.py \
  --config tools/python/platforms/configs/github.json \
  --overlay tools/python/platforms/overlays/github_overlay.json \
  --out-dir .cache/generated/github_m1

# 4. Deterministically compile a 4-file Turtle bundle from HTTP GET wire probes (Method 2)
uv run python tools/python/platforms/from_api_probes.py \
  --config tools/python/platforms/configs/huggingface.json \
  --overlay tools/python/platforms/overlays/huggingface_overlay.json \
  --out-dir .cache/generated/huggingface_m2
```
