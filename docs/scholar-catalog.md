# Scholarly snapshot catalog

`config/scholar-snapshots.json` preserves the supplied `scholar-links.html`
inventory listed on 2026-12-02: **31 dataset groups, 82 Rete files, and 201
supplementary folders**. The HTML SHA-256 identifies the inventory evidence.
It replaces the 2026-11-16 listing (120 files): since then the mirrors renamed
files to dated or versioned names and dropped the undated aliases and the
Hugging Face-only copies, so 44 of the old entries no longer resolved.
Importing does not download datasets, check live availability, or modify the HTML.

The stable file ID is its inventory folder plus filename, including archive
directories. Dataset group IDs remain independent: the OpenAIRE group, for
example, includes artifacts under `openaire-2021/`. Multiple versions and shards
remain selectable; the summary table alone would omit archived files.

`catalog` records the supplied playground catalog marker. `preferred` currently
uses that same explicit marker; neither claims that a file is the latest upstream
release. R2 and HF locations retain their individual availability labels and
object modification dates. A different HF copy is preserved as such, not asserted
to be an interchangeable mirror. `artifact_url` selects the first declared
available URL, excluding copies explicitly marked different.

## Original data and Rete artifacts

Each entry separates the Rete artifact's stated version, format and conversion
engine from `upstream`, a list of original dataset/export descriptors. Descriptor
fields are `id`, `title`, `url`, `version`, `date`, and `evidence`. Each evidence
record carries `source`, `field`, and the original assertion in `value`.

Unknown original versions, dates and URLs remain null. A mirror upload date is
never an original export date. A filename date or the mixed HTML version label is
not automatically promoted into upstream provenance. The `date` meaning is
defined by its cited assertion: ORCID records are as of 2025-10-01 (published
2025-10-20), whereas ROR v1.54 is the 2024-10-21 dump. Conversion engine releases
describe the Rete build, not the original publisher's release.

`config/scholar-upstream.json` supplies reviewed enrichment for 24 specific
artifacts from 16 dataset groups. It preserves excerpts and SHA-256 identities of
local Rete repository metadata examined read-only. DataCite names five original
exports; Hugging Face names the separately sourced Hub Stats and public API
layers. This is evidence-backed enrichment, not a claim that every archived file
uses its dataset group's current export. The other 96 artifacts retain the
available HTML card title as evidence, with explicit null original metadata,
including the original title. A converted graph's title is not automatically
the original publisher's dataset title. A card inspection
at query time may supply additional evidence.

Supplementary folders keep upstream archive storage, N-Quads exports, published
companions, backups, and RAG embeddings separate. An HF `sources/` folder is an
archive storage location; it is not substituted for an original publisher URL.

## Reproduce

Run inside the sources development container, with the supplied HTML mounted
read-only and this checkout as the working directory:

```sh
PYTHONPATH=. python scripts/import_scholar_catalog.py /input/scholar-links.html \
  --upstream config/scholar-upstream.json \
  --output config/scholar-snapshots.json
python -m pytest tests/service/test_scholar_catalog.py -q --no-cov
```

The importer fails on duplicate artifact identities, malformed detail rows, or
enrichment for unknown files. It emits deterministic JSON without an import-time
timestamp. Deployments may select an alternative validated catalog with
`SOURCES_SCHOLAR_CATALOG`; the default is `config/scholar-snapshots.json` relative
to the installed service project root.
