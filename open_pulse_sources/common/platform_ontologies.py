"""Immutable registry of the 33 Open Pulse source-faithful platform ontologies.

Maps each upstream platform slug (matching ``platforms/<platform>/`` inside
``open-pulse-sources``) to its canonical camelCase RDF prefix,
``https://openpulse.science/ontology/platforms/<platform>#`` namespace IRI,
and local ``platforms/<platform>/models`` + Turtle bundle paths, plus
deterministic resolvers from federated index store names and ``.rete`` /
scholar-snapshot dataset keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

PLATFORM_ONTOLOGY_BASE_IRI = "https://openpulse.science/ontology/platforms"


@dataclass(frozen=True, slots=True)
class PlatformOntology:
    """Descriptor for one source-faithful platform ontology and data model package."""

    platform: str
    prefix: str
    ontology_iri: str
    ontology_repo_path: str
    models_repo_path: str = ""


def _entry(platform: str, prefix: str) -> PlatformOntology:
    return PlatformOntology(
        platform=platform,
        prefix=prefix,
        ontology_iri=f"{PLATFORM_ONTOLOGY_BASE_IRI}/{platform}#",
        ontology_repo_path=f"platforms/{platform}",
        models_repo_path=f"platforms/{platform}/models",
    )


_REGISTRY_ITEMS: tuple[PlatformOntology, ...] = (
    _entry("biosyslit", "biosyslit"),
    _entry("c4dt", "c4dt"),
    _entry("cordis", "cordis"),
    _entry("crossref", "crossRef"),
    _entry("datacite", "dataCite"),
    _entry("dblp", "dblp"),
    _entry("deps-dev", "depsDev"),
    _entry("dockerhub", "dockerHub"),
    _entry("ecosyste-ms", "ecosysteMs"),
    _entry("enac-it4research", "enacIt4research"),
    _entry("epfl-graph", "epflGraph"),
    _entry("ethz-research-collection", "ethzResearchCollection"),
    _entry("figshare", "figshare"),
    _entry("gharchive", "ghArchive"),
    _entry("github", "gitHub"),
    _entry("gitlab", "gitLab"),
    _entry("gotriple", "goTriple"),
    _entry("huggingface", "huggingFace"),
    _entry("imaging-plaza", "imagingPlaza"),
    _entry("infoscience", "infoScience"),
    _entry("oamonitor", "oaMonitor"),
    _entry("openaire", "openAire"),
    _entry("openalex", "openAlex"),
    _entry("opencitations", "openCitations"),
    _entry("orcid", "orcid"),
    _entry("orkg", "orkg"),
    _entry("oss-github-benchmark", "ossGithubBenchmark"),
    _entry("renkulab", "renkuLab"),
    _entry("ror", "ror"),
    _entry("snsf", "snsf"),
    _entry("swissubase", "swissUbase"),
    _entry("wikidata-ontology", "wikidataOntology"),
    _entry("zenodo", "zenodo"),
)

PLATFORM_ONTOLOGIES: Mapping[str, PlatformOntology] = MappingProxyType(
    {item.platform: item for item in _REGISTRY_ITEMS},
)

# Explicit mapping for all 31 DuckDB / Qdrant index store names.
_STORE_TO_PLATFORM: Mapping[str, str] = MappingProxyType(
    {
        "dockerhub": "dockerhub",
        "epfl_graph": "epfl-graph",
        "ethz_research_collection": "ethz-research-collection",
        "github_organizations": "github",
        "github_repos": "github",
        "github_users": "github",
        "gitlab_datascience_groups": "gitlab",
        "gitlab_datascience_projects": "gitlab",
        "gitlab_datascience_users": "gitlab",
        "gitlab_epfl_groups": "gitlab",
        "gitlab_epfl_projects": "gitlab",
        "gitlab_epfl_users": "gitlab",
        "gitlab_ethz_groups": "gitlab",
        "gitlab_ethz_projects": "gitlab",
        "gitlab_ethz_users": "gitlab",
        "huggingface_datasets": "huggingface",
        "huggingface_models": "huggingface",
        "huggingface_organizations": "huggingface",
        "huggingface_papers": "huggingface",
        "huggingface_spaces": "huggingface",
        "huggingface_users": "huggingface",
        "infoscience": "infoscience",
        "oamonitor": "oamonitor",
        "openalex": "openalex",
        "orcid": "orcid",
        "renkulab": "renkulab",
        "ror": "ror",
        "snsf": "snsf",
        "swissubase": "swissubase",
        "zenodo_communities": "zenodo",
        "zenodo_records": "zenodo",
    },
)

_STORE_FAMILY_PREFIXES: tuple[tuple[str, str], ...] = (
    ("github_", "github"),
    ("gitlab_", "gitlab"),
    ("huggingface_", "huggingface"),
    ("zenodo_", "zenodo"),
)

# Explicit aliases for `.rete` catalog keys and `scholar-snapshots.json` dataset slugs.
_DATASET_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "crossref-citations": "crossref",
        "deps-dev-cargo": "deps-dev",
        "deps-dev-npm-0": "deps-dev",
        "deps-dev-npm-1": "deps-dev",
        "deps-dev-pypi": "deps-dev",
        "digital-sustainability-oss-github-benchmark": "oss-github-benchmark",
        "ecosyste-ms-papers": "ecosyste-ms",
        "ecosyste-ms-science": "ecosyste-ms",
        "ecosyste-ms-services": "ecosyste-ms",
        "epfl-enac-it4research": "enac-it4research",
        "epfl-infoscience": "infoscience",
        "epfl_graph": "epfl-graph",
        "ethz_research_collection": "ethz-research-collection",
        "gharchive-2026-06": "gharchive",
        "github-archive": "gharchive",
        "go-triple": "gotriple",
        "graphontology": "epfl-graph",
        "hugging-face": "huggingface",
        "hugging_face": "huggingface",
        "openalex-astrocytes": "openalex",
        "opencitations-index": "opencitations",
        "opencitations-meta": "opencitations",
        "semopenalex": "openalex",
        "zenodo-communities": "zenodo",
        "zenodo-records": "zenodo",
    },
)

_DATASET_PREFIXES: tuple[tuple[str, str], ...] = (
    ("crossref-", "crossref"),
    ("deps-dev-", "deps-dev"),
    ("ecosyste-ms-", "ecosyste-ms"),
    ("gharchive-", "gharchive"),
    ("opencitations-", "opencitations"),
)


def get_platform_ontology(platform: str) -> PlatformOntology | None:
    """Return the ``PlatformOntology`` for an exact canonical platform slug."""
    if not isinstance(platform, str):
        return None
    return PLATFORM_ONTOLOGIES.get(platform.strip())


def resolve_store_ontology(store_name: str) -> PlatformOntology | None:
    """Resolve an index store name (e.g. ``github_repos``, ``epfl_graph``) to its platform ontology.

    Returns ``None`` for unknown / synthetic test store names (such as ``"bare_store"``).
    """
    if not isinstance(store_name, str):
        return None
    cleaned = store_name.strip()
    if not cleaned:
        return None
    platform = _STORE_TO_PLATFORM.get(cleaned)
    if platform is not None:
        return PLATFORM_ONTOLOGIES[platform]
    for prefix, family_platform in _STORE_FAMILY_PREFIXES:
        if cleaned.startswith(prefix):
            return PLATFORM_ONTOLOGIES[family_platform]
    return None


def resolve_dataset_ontology(dataset_key: str) -> PlatformOntology | None:
    """Resolve a ``.rete`` catalog key or scholar-snapshot ``dataset`` slug to its platform ontology.

    Returns ``None`` for non-platform graphs (e.g. ``"open-pulse"``, ``"scholar"``)
    or unknown keys.
    """
    if not isinstance(dataset_key, str):
        return None
    cleaned = dataset_key.strip().lower()
    if not cleaned:
        return None
    if cleaned in PLATFORM_ONTOLOGIES:
        return PLATFORM_ONTOLOGIES[cleaned]
    if cleaned in _DATASET_ALIASES:
        return PLATFORM_ONTOLOGIES[_DATASET_ALIASES[cleaned]]
    hyphenated = cleaned.replace("_", "-")
    if hyphenated in PLATFORM_ONTOLOGIES:
        return PLATFORM_ONTOLOGIES[hyphenated]
    if hyphenated in _DATASET_ALIASES:
        return PLATFORM_ONTOLOGIES[_DATASET_ALIASES[hyphenated]]
    for prefix, target_platform in _DATASET_PREFIXES:
        if hyphenated.startswith(prefix):
            return PLATFORM_ONTOLOGIES[target_platform]
    return None


__all__ = [
    "PLATFORM_ONTOLOGIES",
    "PLATFORM_ONTOLOGY_BASE_IRI",
    "PlatformOntology",
    "get_platform_ontology",
    "resolve_dataset_ontology",
    "resolve_store_ontology",
]
