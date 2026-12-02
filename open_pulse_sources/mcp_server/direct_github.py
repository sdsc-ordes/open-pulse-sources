"""Fixed-endpoint GitHub REST reader with GME's independent SBOM parser.

Repository metadata deliberately uses REST, not gimie extraction. The SBOM
parser and curated auxiliary filename rules retain GME source lookup semantics.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any
from urllib.parse import quote

import requests


def _first_non_empty_string(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, list):
            for item in value:
                normalized = _first_non_empty_string(item)
                if normalized:
                    return normalized
        if isinstance(value, dict):
            for key in ("@value", "value", "name", "@id", "id", "url"):
                nested = _first_non_empty_string(value.get(key))
                if nested:
                    return nested
    return None


def _parse_purl(purl: str) -> dict[str, str | None] | None:
    """Parse a Package URL (purl) into ecosystem/name/version.

    Spec: https://github.com/package-url/purl-spec. We only need a thin
    extractor — the SPDX SBOM uses purl as the canonical reference and we
    care about the three fields the LLM will reason over. Returns ``None``
    when the input is not a valid purl.

    Handles npm-style scoped names where the namespace contains an ``@``
    (e.g. ``pkg:npm/@scope/name@1.0.0``) by splitting on the LAST ``@``.
    """
    if not isinstance(purl, str) or not purl.startswith("pkg:"):
        return None
    body = purl[4:].split("?", 1)[0].split("#", 1)[0]
    if "/" not in body:
        return None
    ecosystem, rest = body.split("/", 1)
    ecosystem = ecosystem.strip().lower() or None
    if not ecosystem or not rest:
        return None
    if "@" in rest:
        name, version = rest.rsplit("@", 1)
        version = version.strip() or None
    else:
        name, version = rest, None
    name = name.strip() or None
    if not name:
        return None
    return {"ecosystem": ecosystem, "name": name, "version": version}


def _normalize_sbom(spdx_payload: Any) -> list[dict[str, Any]]:
    """Reduce a GitHub SPDX SBOM payload to a flat dependency list.

    GitHub returns ``{"sbom": {"packages": [...]}}``. Each package's
    ``externalRefs`` may include a ``purl`` reference; that's the canonical
    source of ecosystem/name/version. The first package in the SBOM is the
    repository itself — skipped via the missing-purl check (the root has no
    purl) rather than positional indexing, which is fragile.
    """
    if not isinstance(spdx_payload, dict):
        return []
    sbom = spdx_payload.get("sbom") if "sbom" in spdx_payload else spdx_payload
    if not isinstance(sbom, dict):
        return []
    packages = sbom.get("packages")
    if not isinstance(packages, list):
        return []

    dependencies: list[dict[str, Any]] = []
    for package in packages:
        if not isinstance(package, dict):
            continue
        external_refs = package.get("externalRefs")
        if not isinstance(external_refs, list):
            continue
        purl_value: str | None = None
        for ref in external_refs:
            if not isinstance(ref, dict):
                continue
            if str(ref.get("referenceType", "")).lower() != "purl":
                continue
            locator = ref.get("referenceLocator")
            if isinstance(locator, str) and locator.strip():
                purl_value = locator.strip()
                break
        if purl_value is None:
            continue
        parsed = _parse_purl(purl_value)
        if parsed is None:
            continue
        spdx_id = package.get("SPDXID")
        dependencies.append(
            {
                "name": parsed["name"],
                "ecosystem": parsed["ecosystem"],
                "version": parsed["version"]
                or _first_non_empty_string(package.get("versionInfo")),
                "spdxId": spdx_id if isinstance(spdx_id, str) else None,
            },
        )
    return dependencies


_AUX_FILE_PATTERNS: frozenset[str] = frozenset(
    {
        # Author / maintainer / contributor lists
        "authors",
        "authors.md",
        "authors.rst",
        "authors.txt",
        "contributors",
        "contributors.md",
        "contributors.txt",
        "maintainers",
        "maintainers.md",
        "maintainers.yml",
        "maintainers.yaml",
        "owners",
        "owners.yaml",
        "owners.yml",
        # Citation / bibliographic self-description
        "citation",
        "citation.cff",
        "citation.md",
        "citation.bib",
        "publications.md",
        "papers.md",
        # Apache-style attribution / acknowledgments
        "notice",
        "notice.md",
        "notice.txt",
        "notice.yml",
        "notice.yaml",
        "acknowledgments.md",
        "acknowledgements.md",
        # Governance / contribution / security / funding
        "contributing.md",
        "code_of_conduct.md",
        "governance.md",
        "security.md",
        "funding.md",
        # Language / ecosystem manifests with author / contributor fields
        "pyproject.toml",
        "setup.cfg",
        "setup.py",
        "package.json",
        "cargo.toml",
        "composer.json",
        "go.mod",
        "package.swift",
        "project.toml",
        "pom.xml",
        "description",  # R package manifest (Author / Maintainer fields)
        # Research-software & public-sector metadata standards
        ".zenodo.json",
        "codemeta.json",
        "publiccode.yml",
        "publiccode.yaml",
        # Some projects spell it "CONTRIBUTION.md" instead of CONTRIBUTING.md.
        "contribution.md",
    },
)

_AUX_FILE_SUFFIXES: tuple[str, ...] = (
    ".gemspec",
    ".podspec",
)

_AUX_DOTGITHUB_FILE_PATTERNS: frozenset[str] = frozenset(
    {
        "codeowners",
        "funding.yml",
        "funding.yaml",
    },
)


class DirectGitHubProvider:
    """Read public/provider source facts; no clone, extraction or arbitrary URL."""

    def __init__(self):
        self._session = requests.Session()
        self._session.headers.update({"Accept": "application/vnd.github+json"})
        # A service may provide the same comma-separated setting as ingest.
        # Direct interactive lookups use its first token and fail on rate limits.
        token = os.getenv("GME_GITHUB_TOKEN", "").split(",", 1)[0].strip()
        if token:
            self._session.headers["Authorization"] = f"Bearer {token}"

    def close(self):
        self._session.close()

    def _get(self, path, *, params=None, optional=False):
        # Callers only generate fixed REST paths from validated handles. Never
        # dereference a download_url or other URL returned in upstream data.
        with self._session.get(
            f"https://api.github.com{path}",
            params=params,
            timeout=20,
            allow_redirects=False,
            stream=True,
        ) as response:
            if optional and response.status_code in {403, 404}:
                return None
            if response.status_code != 200:
                raise RuntimeError("GitHub source lookup failed")
            chunks, size = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                size += len(chunk)
                if size > 4_000_000:
                    raise ValueError("GitHub source response exceeds size limit")
                chunks.append(chunk)
            return json.loads(b"".join(chunks))

    def get_repository(self, full_name):
        return self._get(f"/repos/{full_name}")

    def get_repository_readme(self, full_name):
        return self._decode(self._get(f"/repos/{full_name}/readme", optional=True))

    @staticmethod
    def _decode(payload):
        if not isinstance(payload, dict) or payload.get("encoding") != "base64":
            return ""
        content = payload.get("content")
        if not isinstance(content, str):
            return ""
        return base64.b64decode(content).decode("utf-8", errors="replace")[:50000]

    def get_repository_releases(self, full_name):
        records = self._get(
            f"/repos/{full_name}/releases", params={"per_page": 100}, optional=True,
        )
        if not isinstance(records, list):
            return []
        fields = (
            "tag_name",
            "name",
            "published_at",
            "created_at",
            "html_url",
            "tarball_url",
            "zipball_url",
        )
        assets_fields = (
            "name",
            "browser_download_url",
            "content_type",
            "size",
            "download_count",
        )
        return [
            {
                **{field: release.get(field) for field in fields},
                "draft": bool(release.get("draft")),
                "prerelease": bool(release.get("prerelease")),
                "assets": [
                    {field: asset.get(field) for field in assets_fields}
                    for asset in (release.get("assets") or [])
                    if isinstance(asset, dict)
                ],
            }
            for release in records[:100]
            if isinstance(release, dict)
        ]

    def get_repository_sbom(self, full_name):
        return _normalize_sbom(
            self._get(f"/repos/{full_name}/dependency-graph/sbom", optional=True),
        )

    def get_repository_aux_files(self, full_name):
        result = {}
        for directory, patterns in (
            ("", _AUX_FILE_PATTERNS),
            (".github", _AUX_DOTGITHUB_FILE_PATTERNS),
        ):
            records = self._get(
                f"/repos/{full_name}/contents/{directory}", optional=True,
            )
            if not isinstance(records, list):
                continue
            for record in records[:1000]:
                name = record.get("name") if isinstance(record, dict) else None
                if (
                    not isinstance(name, str)
                    or "/" in name
                    or "\\" in name
                    or record.get("type") != "file"
                ):
                    continue
                if name.lower() not in patterns and (
                    directory or not name.lower().endswith(_AUX_FILE_SUFFIXES)
                ):
                    continue
                if len(result) >= 50:
                    return result
                path = f"{directory}/{name}" if directory else name
                content = self._decode(
                    self._get(
                        f"/repos/{full_name}/contents/{quote(path)}", optional=True,
                    ),
                )
                if content:
                    result[path] = content
        return result

    def get_organization(self, login):
        record = self._get(f"/orgs/{login}")
        if not isinstance(record, dict):
            return record
        for field, endpoint, key in (
            ("public_members", "public_members", "login"),
            ("repositories", "repos", "name"),
            ("teams", "teams", "name"),
        ):
            values = self._get(
                f"/orgs/{login}/{endpoint}", params={"per_page": 20}, optional=True,
            )
            record[field] = (
                [
                    value[key]
                    for value in values[:20]
                    if isinstance(value, dict) and isinstance(value.get(key), str)
                ]
                if isinstance(values, list)
                else []
            )
        return record
