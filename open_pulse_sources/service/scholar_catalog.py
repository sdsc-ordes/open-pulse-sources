"""Typed, reproducible scholarly snapshot inventory; never fetches remote data.

Object modification dates, Rete versions and original export dates are distinct.
An inventory's source folders are storage locations, not original publishers.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel, ConfigDict, Field, model_validator


class CatalogModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class MetadataEvidence(CatalogModel):
    source: str = Field(min_length=1)
    field: str = Field(min_length=1)
    value: str = Field(min_length=1)


class UpstreamSource(CatalogModel):
    """An original dataset/export, independent of its converted Rete artifact."""

    id: str = Field(min_length=1)
    title: str | None = None
    url: str | None = None
    version: str | None = None
    date: str | None = None
    evidence: list[MetadataEvidence] = Field(min_length=1)


class SnapshotLocation(CatalogModel):
    host: Literal["R2", "HF"]
    url: str | None = None
    status: str
    last_modified: str | None = None

    @model_validator(mode="after")
    def declared_mirror_url(self):
        if self.url is None:
            return self
        expected_host = {"R2": "data.graphplaza.com", "HF": "huggingface.co"}[self.host]
        message = "Invalid snapshot mirror URL: require the declared HTTPS host and a plain .rete path"
        try:
            parsed = urlsplit(self.url)
        except ValueError as exc:
            raise ValueError(message) from exc
        if (
            parsed.scheme != "https"
            or parsed.netloc != expected_host
            or not parsed.path.endswith(".rete")
            or any(character.isspace() or ord(character) < 32 for character in self.url)
            or "?" in self.url
            or "#" in self.url
        ):
            raise ValueError(message)
        return self


class SnapshotCatalogEntry(CatalogModel):
    id: str
    dataset: str
    filename: str
    folder: str
    title: str | None = None
    description: str | None = None
    version: str | None = None
    format_version: str | None = None
    engine: str | None = None
    triples_label: str | None = None
    size_label: str | None = None
    catalog: bool
    preferred: bool
    locations: list[SnapshotLocation]
    upstream: list[UpstreamSource] = Field(min_length=1)

    @property
    def artifact_url(self) -> str | None:
        """First declared available URL; mirrors marked different are not substitutes."""
        return next((location.url for location in self.locations
                     if location.url and "differ" not in location.status.lower()), None)


class SnapshotCatalogFolder(CatalogModel):
    dataset: str
    host: Literal["R2", "HF"]
    kind: str
    folder: str
    file_count: int
    size_label: str | None = None
    file_types: str | None = None
    newest: str | None = None
    url: str | None = None


class SnapshotCatalog(CatalogModel):
    schema_version: Literal[1] = 1
    source_document: str
    source_html_sha256: str
    listed_date: str | None = None
    entries: list[SnapshotCatalogEntry]
    folders: list[SnapshotCatalogFolder]

    @model_validator(mode="after")
    def unique_entries(self):
        ids = [entry.id for entry in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate catalog file identity")
        if not ids:
            raise ValueError("Catalog contains no .rete files")
        return self


def load_catalog(path: str | Path | None = None) -> SnapshotCatalog:
    """Load deployment configuration; no network or mutable freshness inference."""
    selected = path or os.environ.get("SOURCES_SCHOLAR_CATALOG")
    if selected is None:
        selected = Path(__file__).resolve().parents[2] / "config" / "scholar-snapshots.json"
    return SnapshotCatalog.model_validate_json(Path(selected).read_bytes())


def _text(node: Tag | None) -> str | None:
    return node.get_text(" ", strip=True) or None if node else None


def _location(cell: Tag, host: Literal["R2", "HF"]) -> SnapshotLocation:
    link = cell.find("a", href=True)
    status = _text(cell.select_one(".st"))
    date = next((text for span in cell.select("span.dim")
                 if (text := _text(span)) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text)), None)
    return SnapshotLocation(host=host, url=str(link["href"]) if link else None,
                            status=status or ("available" if link else _text(cell) or "unknown"),
                            last_modified=date)


def import_catalog_html(
    document: bytes,
    *,
    source_document: str = "scholar-links.html",
    upstream: dict[str, list[dict[str, Any]]] | None = None,
) -> SnapshotCatalog:
    """Import full detail tables, including old files absent from the summary.

    Optional enrichment is keyed by exact file identity and must cite evidence.
    It cannot promote mirror last-modified timestamps into original release dates.
    """
    soup = BeautifulSoup(document.decode("utf-8"), "html.parser")
    listed = re.search(r"Listed\s+(\d{4}-\d{2}-\d{2})", _text(soup.select_one(".lede")) or "")
    entries: list[SnapshotCatalogEntry] = []
    folders: list[SnapshotCatalogFolder] = []
    for detail in soup.select("details[id]"):
        dataset = str(detail["id"])
        for table in detail.find_all("table"):
            headers = [_text(header) for header in table.select("thead th")]
            if not headers or headers[0] not in {"File", "Where"}:
                continue
            for row in table.select("tbody tr"):
                cells = row.find_all("td", recursive=False)
                expected = 8 if headers[0] == "File" else 7
                if len(cells) != expected:
                    raise ValueError(f"Unexpected {dataset} table columns: {len(cells)} (expected {expected})")
                if headers[0] == "Where":
                    where = _text(cells[0]) or ""
                    host, kind = where.split(" ", 1)
                    link = cells[6].find("a", href=True)
                    folders.append(SnapshotCatalogFolder(
                        dataset=dataset, host=host, kind=kind, folder=_text(cells[1]) or "",
                        file_count=int((_text(cells[2]) or "0").replace(",", "")),
                        size_label=_text(cells[3]), file_types=_text(cells[4]), newest=_text(cells[5]),
                        url=str(link["href"]) if link else None,
                    ))
                    continue
                filename = _text(cells[0].select_one("span.mono"))
                if not filename or not filename.endswith(".rete"):
                    raise ValueError(f"Missing .rete filename in {dataset}")
                folder = _text(cells[0].select_one("div.mono")) or ""
                description = next((_text(div) for div in cells[0].find_all("div")
                                    if "mono" not in div.get("class", [])), None)
                title = None if description == "no Dataset Card" else description
                file_id = f"{folder.rstrip('/')}/{filename}" if folder else f"{dataset}/{filename}"
                catalog = cells[0].select_one(".cat") is not None
                evidence = MetadataEvidence(source=f"{source_document}#{dataset}", field="dataset_card_title",
                                            value=description or f"Dataset group: {dataset}")
                original = (upstream or {}).get(file_id)
                entries.append(SnapshotCatalogEntry(
                    id=file_id, dataset=dataset, filename=filename, folder=folder,
                    title=title, description=description, version=_text(cells[2]), format_version=_text(cells[1]),
                    engine=_text(cells[5]), triples_label=_text(cells[3]), size_label=_text(cells[4]),
                    catalog=catalog, preferred=catalog,
                    locations=[_location(cells[6], "R2"), _location(cells[7], "HF")],
                    upstream=[UpstreamSource.model_validate(value) for value in original] if original is not None
                    else [UpstreamSource(id=dataset, evidence=[evidence])],
                ))
    unknown = set(upstream or {}) - {entry.id for entry in entries}
    if unknown:
        raise ValueError(f"Unknown upstream enrichment file identities: {sorted(unknown)}")
    return SnapshotCatalog(source_document=source_document, source_html_sha256=hashlib.sha256(document).hexdigest(),
                           listed_date=listed.group(1) if listed else None, entries=entries, folders=folders)
