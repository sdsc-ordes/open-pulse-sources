"""The HTML inventory is evidence, not an authority for invented export dates."""
from __future__ import annotations

import hashlib

import pytest

HTML = b"""<p class="lede">Listed 2026-11-16.</p>
<details id="example"><summary><b>example</b></summary>
<table><thead><tr><th>File</th><th>Format</th><th>Version / snapshot</th>
<th>Triples</th><th>Size</th><th>Engine</th><th>R2</th><th>Hugging Face</th></tr></thead>
<tbody><tr><td><span class="mono">current.rete</span><span class="cat">catalog</span>
<div class="dim mono">example/</div><div class="dim">Original Dataset release 2025</div></td>
<td>0x08</td><td>rebuild 2026-10; export 2025</td><td>1.2 M</td><td>3 GB</td><td>convert 0.7.3</td>
<td><a href="https://data.graphplaza.com/example/current.rete">download</a><span class="dim">2026-11-01</span></td>
<td><a href="https://huggingface.co/current.rete">download</a><span class="dim">2026-11-02</span><span class="st warn">differs</span></td></tr>
<tr><td><span class="mono">old.rete</span><div class="dim mono">example/</div><div class="dim">no Dataset Card</div></td>
<td>0x05</td><td></td><td></td><td>2 GB</td><td></td><td><span class="dim">deleted</span></td>
<td><a href="https://huggingface.co/old.rete">download</a><span class="dim">2026-08-08</span><span class="st">HF only</span></td></tr></tbody></table>
<table><thead><tr><th>Where</th><th>Folder</th><th>Files</th><th>Size</th><th>File types</th><th>Newest</th><th>Link</th></tr></thead>
<tbody><tr><td><span>HF</span> upstream sources</td><td>sources/example/2025/</td><td>15</td><td>8 GB</td>
<td>JSON 15</td><td>2026-09-01</td><td><a href="https://huggingface.co/tree/sources/example/2025">browse</a></td></tr></tbody></table></details>"""


def test_import_preserves_all_files_mirror_evidence_and_unknown_upstream_dates():
    from open_pulse_sources.service.scholar_catalog import import_catalog_html

    catalog = import_catalog_html(HTML, source_document="inventory.html")
    assert catalog.source_html_sha256 == hashlib.sha256(HTML).hexdigest()
    assert catalog.listed_date == "2026-11-16"
    current, old = catalog.entries
    assert current.id == "example/current.rete"
    assert current.catalog
    assert current.preferred
    assert current.version == "rebuild 2026-10; export 2025"
    assert current.engine == "convert 0.7.3"
    assert current.locations[0].last_modified == "2026-11-01"
    assert current.locations[1].status == "differs"
    assert old.locations[0].url is None
    assert old.locations[0].status == "deleted"
    assert old.locations[1].status == "HF only"
    assert old.version is None
    assert not old.preferred
    assert old.title is None
    assert current.upstream[0].date is None
    assert current.upstream[0].title is None
    assert current.upstream[0].version is None
    assert current.upstream[0].url is None
    assert current.upstream[0].evidence[0].value == "Original Dataset release 2025"
    assert catalog.folders[0].kind == "upstream sources"
    assert catalog.folders[0].newest == "2026-09-01"
    assert catalog.folders[0].url == "https://huggingface.co/tree/sources/example/2025"


def test_rejects_duplicate_file_identity_and_malformed_rows():
    from open_pulse_sources.service.scholar_catalog import import_catalog_html

    with pytest.raises(ValueError, match="Duplicate"):
        import_catalog_html(HTML + HTML)
    with pytest.raises(ValueError, match="columns"):
        import_catalog_html(HTML.replace(b"<td>0x05</td>", b""))


def test_identical_filenames_in_archives_remain_distinct():
    from open_pulse_sources.service.scholar_catalog import import_catalog_html

    archive = HTML.replace(b"example/</div>", b"example/archive/20261001/</div>")
    catalog = import_catalog_html(HTML + archive)
    assert len(catalog.entries) == 4
    assert catalog.entries[2].id == "example/archive/20261001/current.rete"
    assert catalog.entries[2].dataset == "example"


def test_upstream_enrichment_requires_per_file_evidence_and_retains_snapshot_version():
    from open_pulse_sources.service.scholar_catalog import import_catalog_html

    upstream = {"example/current.rete": [{
        "id": "original-export", "title": "Original dataset", "url": "https://example.org/export",
        "version": "2025 public file", "date": None,
        "evidence": [{"source": "card.json", "field": "source", "value": "https://example.org/export"}],
    }]}
    catalog = import_catalog_html(HTML, upstream=upstream)
    assert catalog.entries[0].upstream[0].version == "2025 public file"
    assert catalog.entries[0].version == "rebuild 2026-10; export 2025"
    assert catalog.entries[1].upstream[0].version is None
    with pytest.raises(ValueError, match="Unknown"):
        import_catalog_html(HTML, upstream={"wrong/file.rete": upstream["example/current.rete"]})
    upstream["example/current.rete"][0]["evidence"] = []
    with pytest.raises(ValueError, match="evidence"):
        import_catalog_html(HTML, upstream=upstream)


def test_bundled_catalog_keeps_entire_inventory_and_does_not_promote_object_dates():
    from open_pulse_sources.service.scholar_catalog import load_catalog

    catalog = load_catalog()
    assert len(catalog.entries) == 82
    assert len({entry.dataset for entry in catalog.entries}) == 31
    assert len({entry.id for entry in catalog.entries}) == 82
    by_id = {entry.id: entry for entry in catalog.entries}
    orcid = by_id["orcid/orcid-2025-10-01.rete"]
    assert orcid.version == "2025-10-01"
    assert orcid.locations[0].last_modified == "2026-11-21"
    assert orcid.upstream[0].date == "2025-10-01"
    assert orcid.upstream[0].date != orcid.locations[0].last_modified
    hf = by_id["hugging-face/hugging-face.rete"]
    assert hf.locations[1].status == "mirrored"
    assert hf.artifact_url == "https://data.graphplaza.com/hugging-face/hugging-face.rete"
    assert any(folder.kind == "upstream sources" for folder in catalog.folders)


def test_original_exports_are_distinct_from_conversion_and_storage_metadata():
    from open_pulse_sources.service.scholar_catalog import load_catalog

    entries = {entry.id: entry for entry in load_catalog().entries}
    ror = entries["ror/ror-v1.54.rete"]
    assert ror.upstream[0].date == "2024-10-21"
    assert ror.upstream[0].version == "v1.54"
    assert ror.locations[0].last_modified == "2026-11-13"
    assert entries["orcid/orcid-2025-10-01.rete"].upstream[0].date == "2025-10-01"
    datacite = entries["datacite/datacite.rete"]
    assert {source.version for source in datacite.upstream} == {"2023", "2024", "2025", "May 2025"}
    assert len(datacite.upstream) == 5
    assert len(entries["hugging-face/hugging-face.rete"].upstream) == 2


def test_load_catalog_uses_operator_selected_file(monkeypatch, tmp_path):
    from open_pulse_sources.service.scholar_catalog import (
        import_catalog_html,
        load_catalog,
    )

    selected = tmp_path / "catalog.json"
    selected.write_text(import_catalog_html(HTML).model_dump_json())
    monkeypatch.setenv("SOURCES_SCHOLAR_CATALOG", str(selected))
    assert len(load_catalog().entries) == 2


@pytest.mark.parametrize(("host", "url"), [
    ("R2", "http://data.graphplaza.com/ror/ror.rete"),
    ("R2", "https://example.org/ror.rete"),
    ("R2", "https://huggingface.co/ror.rete"),
    ("HF", "https://data.graphplaza.com/ror.rete"),
    ("R2", "https://data.graphplaza.com.evil.example/ror.rete"),
    ("HF", "https://user:password@huggingface.co/ror.rete"),
    ("R2", "https://data.graphplaza.com:8443/ror.rete"),
    ("R2", "https://data.graphplaza.com/ror.rete?download=1"),
    ("R2", "https://data.graphplaza.com/ror.rete#card"),
    ("R2", "https://data.graphplaza.com/ror.rete?"),
    ("R2", "https://data.graphplaza.com/ror.parquet"),
    ("R2", "https://data.graphplaza.com/ror.rete\n"),
])
def test_mirror_locations_reject_non_catalog_urls(host, url):
    from open_pulse_sources.service.scholar_catalog import SnapshotLocation

    with pytest.raises(ValueError, match="snapshot mirror URL"):
        SnapshotLocation(host=host, url=url, status="available")
