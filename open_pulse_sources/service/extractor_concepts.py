"""EPFL Graph annotation owned by the sources service.

Migrated from the extractor's concept stage; no extraction or ontology state.
"""
from __future__ import annotations
import re
from typing import Any, Iterable
from pydantic import BaseModel, Field
BACKEND_EPFL_GRAPH = "epfl_graph"
DEFAULT_EPFL_MIN_SCORE = 0.0
DEFAULT_MAX_DISCIPLINES = 10
DEFAULT_DISCIPLINE_TOP_CONCEPTS = 6
DEFAULT_DISCIPLINE_TOP_N_PER_CONCEPT = 3
class ConceptTaggingResult(BaseModel):
    keywords: list[str] = Field(default_factory=list)
    concepts: list[dict[str, Any]] = Field(default_factory=list)
    disciplines: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    backend: str = ""


def _dedupe_keywords(keywords: Iterable[str], limit: int) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for raw in keywords:
        if not isinstance(raw, str):
            continue
        clean = raw.strip()
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(clean)
        if len(deduped) >= limit:
            break
    return deduped


def _dedupe_concepts(
    concepts: Iterable[dict[str, Any]], limit: int,
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for concept in concepts:
        if not isinstance(concept, dict):
            continue
        url = concept.get("wikipedia_url")
        label = concept.get("label")
        key = (url or label or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(concept)
        if len(deduped) >= limit:
            break
    return deduped


# Backend: EPFL Graph (graphai) ----------------------------------------------


def _epfl_concept_to_dict(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    label = (
        item.get("concept_name")
        or item.get("PageTitle")
        or item.get("page_title")
        or item.get("title")
        or item.get("label")
    )
    if not isinstance(label, str) or not label.strip():
        return None
    wikipedia_url = item.get("WikipediaURL") or item.get("wikipedia_url") or None
    if not wikipedia_url and label:
        wikipedia_url = (
            "https://en.wikipedia.org/wiki/" + label.strip().replace(" ", "_")
        )
    # `concept_id` from EPFL Graph is the Wikipedia page ID, not a Wikidata
    # QID; keep it as a typed reference so callers can disambiguate later.
    raw_concept_id = item.get("concept_id")
    concept_id: str | None = None
    if isinstance(raw_concept_id, (int, str)) and str(raw_concept_id).strip():
        concept_id = str(raw_concept_id).strip()
    wikidata_id = item.get("WikidataID") or item.get("wikidata_id") or None
    raw_score = (
        item.get("mixed_score")
        or item.get("MixedScore")
        or item.get("Score")
        or item.get("score")
    )
    try:
        score = float(raw_score) if raw_score is not None else None
    except (TypeError, ValueError):
        score = None
    return {
        "label": label.strip(),
        "wikipedia_url": wikipedia_url,
        "wikidata_id": wikidata_id,
        "concept_id": concept_id,
        "score": score,
        "source": BACKEND_EPFL_GRAPH,
    }


def _extract_via_epfl_graph(  # noqa: PLR0913, C901, PLR0912, PLR0915
    readme: str,
    *,
    max_concepts: int,
    max_keywords: int,
    min_score: float = DEFAULT_EPFL_MIN_SCORE,
    enrich_with_disciplines: bool = True,
    max_disciplines: int = DEFAULT_MAX_DISCIPLINES,
    discipline_top_concepts: int = DEFAULT_DISCIPLINE_TOP_CONCEPTS,
    discipline_top_n: int = DEFAULT_DISCIPLINE_TOP_N_PER_CONCEPT,
) -> ConceptTaggingResult:
    result = ConceptTaggingResult(backend=BACKEND_EPFL_GRAPH)
    try:
        from open_pulse_sources.module.epfl_graph import (  # noqa: PLC0415
            category_chain,
            category_graphsearch_url,
            category_wikipedia,
            concept_nearest_categories,
            extract_concepts_from_text,
            extract_keywords_from_text,
        )
    except Exception as exc:  # noqa: BLE001
        result.warnings.append("epfl_graph backend unavailable")
        return result

    cleaned = _strip_markdown(readme).strip()
    if not cleaned:
        result.warnings.append("epfl_graph: empty text after markdown stripping")
        return result

    try:
        raw_keywords = extract_keywords_from_text(cleaned) or []
    except Exception as exc:  # noqa: BLE001
        raw_keywords = []
        result.warnings.append("epfl_graph keyword extraction failed")

    try:
        raw_concepts = extract_concepts_from_text(cleaned) or []
    except Exception as exc:  # noqa: BLE001
        raw_concepts = []
        result.warnings.append("epfl_graph concept extraction failed")

    result.keywords = _dedupe_keywords(raw_keywords, max_keywords)
    converted: list[dict[str, Any]] = []
    for raw in raw_concepts:
        concept = _epfl_concept_to_dict(raw)
        if concept is None:
            continue
        score = concept.get("score")
        if isinstance(score, (int, float)) and score < min_score:
            continue
        converted.append(concept)
    result.concepts = _dedupe_concepts(converted, max_concepts)

    if enrich_with_disciplines and result.concepts:
        seen: set[str] = set()
        disciplines: list[dict[str, Any]] = []
        for concept in result.concepts[:discipline_top_concepts]:
            concept_id = concept.get("concept_id")
            if not concept_id:
                continue
            try:
                categories = concept_nearest_categories(
                    concept_id, top_n=discipline_top_n, strict=True,
                )
            except Exception as exc:  # noqa: BLE001
                result.warnings.append(
                    f"epfl_graph: discipline lookup failed for "
                    f"{concept.get('label', concept_id)}",
                )
                continue
            for category in categories:
                if not isinstance(category, dict):
                    continue
                category_id = category.get("category_id")
                if not isinstance(category_id, str) or not category_id:
                    continue
                if category_id in seen:
                    continue
                seen.add(category_id)
                chain_ids = category_chain(category_id, strict=True)
                chain = []
                for idx, cid in enumerate(chain_ids):
                    wiki = category_wikipedia(cid, strict=True)
                    chain.append(
                        {
                            "category_id": cid,
                            "label": wiki.get("name"),
                            "depth": idx,  # 0 = leaf, increases toward root
                            "wikipedia_url": wiki.get("wikipedia_url"),
                            "wikipedia_page_id": wiki.get("wikipedia_page_id"),
                        },
                    )
                leaf_wiki = chain[0] if chain else {}
                disciplines.append(
                    {
                        "category_id": category_id,
                        "label": leaf_wiki.get("label") or category_id,
                        "score": category.get("score"),
                        "rank": category.get("rank"),
                        "from_concept": concept.get("label"),
                        "source": BACKEND_EPFL_GRAPH,
                        "graphsearch_url": category_graphsearch_url(category_id),
                        "wikipedia_url": leaf_wiki.get("wikipedia_url"),
                        "wikipedia_page_id": leaf_wiki.get("wikipedia_page_id"),
                        "chain": chain,
                    },
                )
                if len(disciplines) >= max_disciplines:
                    break
            if len(disciplines) >= max_disciplines:
                break
        # Sort by score desc, then rank asc — EPFL Graph scores are not
        # bounded, so a simple max() across concepts already orders well.
        disciplines.sort(
            key=lambda item: (
                -(item.get("score") or 0.0),
                item.get("rank") or 0,
            ),
        )
        result.disciplines = disciplines
    return result


_CODE_FENCE_RE = re.compile(r"```.*?```", flags=re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`]+`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ATX_HEADER_RE = re.compile(r"^\s{0,3}#{1,6}\s+", flags=re.MULTILINE)
_SETEXT_HEADER_RE = re.compile(r"^[=\-]{3,}\s*$", flags=re.MULTILINE)
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)|(?<!_)_([^_\n]+)_(?!_)")
_BULLET_RE = re.compile(r"^\s*([*+\-]|\d+\.)\s+", flags=re.MULTILINE)
_BLOCKQUOTE_RE = re.compile(r"^\s*>\s?", flags=re.MULTILINE)
_HORIZONTAL_RULE_RE = re.compile(r"^\s*(?:[*\-_]\s*){3,}\s*$", flags=re.MULTILINE)


def _strip_markdown(text: str) -> str:
    text = _CODE_FENCE_RE.sub(" ", text)
    text = _IMAGE_RE.sub(" ", text)
    text = _LINK_RE.sub(r"\1", text)
    text = _INLINE_CODE_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = _ATX_HEADER_RE.sub("", text)
    text = _SETEXT_HEADER_RE.sub("", text)
    text = _HORIZONTAL_RULE_RE.sub("", text)
    text = _BULLET_RE.sub("", text)
    text = _BLOCKQUOTE_RE.sub("", text)
    text = _BOLD_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)
    return _ITALIC_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)


def _enrich_disciplines_with_related(
    disciplines: list[dict[str, Any]],
    *,
    top_disciplines: int,
    top_topics: int,
    top_n: int,
    warnings: list[str],
) -> None:
    """Stamp ``openalex_topics`` / ``publications`` / ``people`` / ``units``
    onto the top disciplines in-place via the OpenAlex API.

    Opt-in (gated by ``V2_CONCEPT_TAGGING_OPENALEX_RELATED_ENABLED``)
    because each enabled discipline triggers ~4 OpenAlex calls — cheap
    individually but worth keeping off the default path.
    """
    if not disciplines:
        return

    try:
        from open_pulse_sources.module.epfl_graph import (  # noqa: PLC0415
            category_nearest_openalex_topics,
            people_for_topics,
            publications_for_topics,
            units_for_topics,
        )
    except Exception as exc:  # noqa: BLE001
        warnings.append("concept_tagging: enrichment imports failed")
        return

    for discipline in disciplines[:top_disciplines]:
        category_id = discipline.get("category_id")
        if not isinstance(category_id, str) or not category_id:
            continue

        try:
            topics = category_nearest_openalex_topics(
                category_id, top_n=top_topics, strict=True,
            )
        except Exception as exc:  # noqa: BLE001
            topics = []
            warnings.append(
                f"concept_tagging: openalex topic lookup failed for "
                f"{category_id}",
            )
        if not topics:
            continue
        discipline["openalex_topics"] = topics
        topic_ids = [t["topic_id"] for t in topics if t.get("topic_id")]
        if not topic_ids:
            continue
        try:
            discipline["publications"] = publications_for_topics(
                topic_ids, top_n=top_n, strict=True,
            )
            discipline["people"] = people_for_topics(topic_ids, top_n=top_n, strict=True)
            discipline["units"] = units_for_topics(topic_ids, top_n=top_n, strict=True)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"concept_tagging: openalex enrichment failed for "
                f"{category_id}",
            )
