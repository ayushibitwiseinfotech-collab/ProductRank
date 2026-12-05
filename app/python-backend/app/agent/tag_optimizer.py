"""
Product Tag Analysis & Optimization Module.

Analyzes existing Shopify product tags for:
- Missing relevant tags
- Duplicate tags (case-insensitive)
- Irrelevant / placeholder / overly broad tags
- Poorly formatted tags
Recommends grounded tags from verified Shopify attributes and optional research keywords
without inventing ingredients, certifications, or health claims.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any


_PLACEHOLDER_OR_IRRELEVANT = {
    "test", "sample", "temp", "draft", "misc", "other", "item", "product", "stuff", "asdf", "none", "na", "n/a",
    "uncategorized",
}

_OVERLY_BROAD = {"good", "best", "nice", "new", "sale", "hot", "top", "quality", "buy"}


def _strip_html(raw: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", html.unescape(raw or ""))).strip()


def _selected_tags_from_message(message: str | None) -> list[str] | None:
    marker = "PRODUCTRANK_SELECTED_TAGS="
    if not isinstance(message, str) or marker not in message:
        return None

    encoded = message.split(marker, 1)[1].splitlines()[0].strip()
    try:
        selected = json.loads(encoded)
    except json.JSONDecodeError as exc:
        raise ValueError("Selected tag values were invalid. Refresh tag research and try again.") from exc

    if not isinstance(selected, list) or any(
        not isinstance(tag, str) or not tag.strip() for tag in selected
    ):
        raise ValueError("Selected tag values must be a list of non-empty strings.")
    return list(dict.fromkeys(tag.strip() for tag in selected))


def analyze_and_recommend_tags(
    product: dict[str, Any],
    *,
    research: dict[str, Any] | None = None,
    evidence: dict[str, Any] | None = None,
    selected_tags: list[str] | None = None,
) -> dict[str, Any]:
    """
    Analyze existing tags and build grounded tag recommendations for merchant approval.
    """
    raw_tags = [str(t).strip() for t in (product.get("tags") or []) if str(t).strip()]
    title = (product.get("title") or "").strip()
    vendor = (product.get("vendor") or "").strip()
    product_type = (product.get("productType") or "").strip()
    cat_obj = product.get("category")
    category_name = (
        cat_obj.get("fullName") or cat_obj.get("name")
        if isinstance(cat_obj, dict)
        else str(cat_obj or "")
    ).strip()
    desc_text = _strip_html(product.get("descriptionHtml") or "")

    seen_lower: dict[str, str] = {}
    duplicates: list[str] = []
    irrelevant_or_poor: list[dict[str, str]] = []

    for tag in raw_tags:
        norm = re.sub(r"\s+", " ", tag).strip()
        key = norm.casefold()
        if key in seen_lower:
            duplicates.append(norm)
            continue
        seen_lower[key] = norm

        if key in _PLACEHOLDER_OR_IRRELEVANT:
            irrelevant_or_poor.append({"tag": norm, "reason": "Placeholder or non-descriptive tag."})
        elif key in _OVERLY_BROAD:
            irrelevant_or_poor.append({"tag": norm, "reason": "Overly broad promotional tag with low search specificity."})
        elif len(norm) <= 1 or not re.search(r"[a-zA-Z0-9]", norm):
            irrelevant_or_poor.append({"tag": norm, "reason": "Poorly formatted or single-character tag."})
        elif norm != tag:
            irrelevant_or_poor.append({"tag": tag, "reason": "Contains irregular whitespace formatting."})

    # Build grounded candidate tags from verified product facts
    candidates: list[tuple[str, str]] = []
    research_details: dict[str, dict[str, Any]] = {}
    if product_type:
        candidates.append((product_type.lower(), f"Matches verified product type '{product_type}'."))
    if category_name:
        leaf_cat = category_name.split(">")[-1].strip()
        if leaf_cat and len(leaf_cat) > 2:
            candidates.append((leaf_cat.lower(), f"Matches Shopify category '{leaf_cat}'."))

    # Meaningful multi-word or single-word phrases from title & description (no fabricated claims)
    stopwords = {
        "the", "and", "for", "with", "from", "your", "our", "this", "that", "into",
        "premium", "bottle", "pack", "glass", "item", "product", "made", "ideal",
    }
    title_words = [
        w.lower() for w in re.findall(r"[A-Za-z0-9]+", title)
        if len(w) >= 3 and w.lower() not in stopwords
    ]
    if len(title_words) >= 2:
        phrase = " ".join(title_words[:2])
        candidates.append((phrase, f"Key search phrase derived from product title '{title}'."))
    for w in title_words[:3]:
        candidates.append((w, f"Product keyword from verified title '{title}'."))

    # Optional research keywords ONLY when external research was inspected & validated
    from app.agent.research_service import has_validated_external_research

    if has_validated_external_research(research, evidence):
        verified_facts_text = " ".join(
            str(item.get("fact") or "")
            for item in (evidence or {}).get("verified_facts") or []
            if isinstance(item, dict)
        ).lower()
        facts_corpus = f"{title} {product_type} {category_name} {desc_text} {verified_facts_text}".lower()
        vendor_lower = vendor.lower()
        inspected_sources = {
            str(source.get("url") or "").strip(): source
            for source in (research or {}).get("sources") or []
            if isinstance(source, dict)
            and source.get("fetch_status") == "inspected"
            and str(source.get("page_content") or "").strip()
        }
        fact_terms = {
            word for word in re.findall(r"[a-z0-9]+", facts_corpus)
            if len(word) >= 3 and word not in {"the", "and", "for", "with", "from"}
        }
        for keyword in (research or {}).get("keywords") or []:
            if not isinstance(keyword, dict):
                continue
            kw_clean = re.sub(r"\s+", " ", str(keyword.get("phrase") or "")).strip().lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9\s-]{1,78}", kw_clean):
                continue
            source_urls = [
                str(url).strip()
                for url in keyword.get("source_urls") or []
                if isinstance(url, str) and str(url).strip() in inspected_sources
            ]
            phrase_terms = {
                word for word in re.findall(r"[a-z0-9]+", kw_clean)
                if len(word) >= 3
            }
            if (
                not kw_clean
                or len(kw_clean) < 3
                or kw_clean == vendor_lower
                or not source_urls
                or not (phrase_terms & fact_terms)
            ):
                continue

            source = next(
                (
                    inspected_sources[url]
                    for url in source_urls
                    if kw_clean in re.sub(
                        r"\s+", " ", str(inspected_sources[url].get("page_content") or "").lower()
                    )
                ),
                None,
            )
            if not source:
                continue
            source_title = str(source.get("title") or "Research source")
            source_text = re.sub(
                r"\s+",
                " ",
                str(source.get("page_content") or "").lower(),
            )
            relevance = (
                "high" if kw_clean in facts_corpus
                else "medium" if len(phrase_terms & fact_terms) >= 2
                else "low"
            )
            keyword_type = str(keyword.get("keyword_type") or "related").lower()
            if keyword_type not in {"related", "long_tail", "high_intent", "competitor", "seasonal", "trending"}:
                keyword_type = "related"
            if keyword_type == "trending" and not re.search(
                r"\b(trending|popular|rising|search interest|searches)\b",
                source_text,
            ):
                keyword_type = "related"
            search_intent = str(keyword.get("search_intent") or "category_discovery").lower()
            if search_intent not in {"informational", "commercial", "transactional", "navigational", "category_discovery"}:
                search_intent = "category_discovery"
            candidates.append((
                kw_clean,
                f"Observed in {source_title}; related to verified product attributes.",
            ))
            research_details[kw_clean] = {
                "relevance": relevance,
                "search_intent": search_intent,
                "keyword_type": keyword_type,
                "research_evidence": str(keyword.get("evidence") or "").strip()
                or f"Phrase observed in {source_title}.",
                "research_sources": [{"title": source_title, "url": source_urls[0]}],
            }

    tags_to_add: list[str] = []
    reasons: dict[str, str] = {}
    existing_keys = set(seen_lower.keys())

    for cand, reason in candidates:
        if cand in _PLACEHOLDER_OR_IRRELEVANT or cand in _OVERLY_BROAD:
            continue
        if cand not in existing_keys and cand not in reasons:
            tags_to_add.append(cand)
            reasons[cand] = reason
        if len(tags_to_add) >= 6:
            break

    if selected_tags is not None:
        selected_keys = {str(tag).strip().casefold() for tag in selected_tags}
        available_keys = {tag.casefold() for tag in tags_to_add}
        if not selected_keys.issubset(available_keys):
            raise ValueError(
                "One or more selected tags are no longer in the current recommendations. "
                "Refresh tag research and select again."
            )
        tags_to_add = [tag for tag in tags_to_add if tag.casefold() in selected_keys]
        reasons = {tag: reasons[tag] for tag in tags_to_add if tag in reasons}

    tags_to_remove = (
        []
        if selected_tags is not None
        else list(dict.fromkeys(duplicates + [item["tag"] for item in irrelevant_or_poor]))
    )
    for item in irrelevant_or_poor:
        reasons[item["tag"]] = item["reason"]
    for dup in duplicates:
        reasons[dup] = "Duplicate tag."

    # Exclude poor existing tags while preserving the first valid occurrence
    # of case-insensitive duplicates.
    poor_tag_keys = {
        item["tag"].casefold() for item in irrelevant_or_poor
    }
    recommended_tags = (
        list(dict.fromkeys(raw_tags))
        if selected_tags is not None
        else [
            tag for key, tag in seen_lower.items()
            if key not in poor_tag_keys
        ]
    )
    recommended_keys = {tag.casefold() for tag in recommended_tags}
    for tag in tags_to_add:
        if tag.casefold() not in recommended_keys:
            recommended_tags.append(tag)
            recommended_keys.add(tag.casefold())

    # Preserve existing non-duplicate tags unless removal is explicitly approved
    has_validated_research = has_validated_external_research(research, evidence)
    tag_details = [
        {
            "tag": t,
            "relevance": research_details.get(t, {}).get(
                "relevance",
                "high" if (product_type and t == product_type.lower()) or " " in t else "medium",
            ),
            "search_intent": research_details.get(t, {}).get(
                "search_intent",
                "category_discovery" if (product_type and t == product_type.lower()) else "product_attribute",
            ),
            "keyword_type": research_details.get(t, {}).get("keyword_type", "related"),
            "research_evidence": research_details.get(t, {}).get(
                "research_evidence",
                "Supported by inspected external research and Shopify product facts."
                if has_validated_research
                else "Derived from verified Shopify product attributes.",
            ),
            "research_sources": research_details.get(t, {}).get("research_sources", []),
            "reason": reasons.get(t, "Grounded product search keyword."),
        }
        for t in tags_to_add
    ]

    return {
        "product_id": product.get("id"),
        "product_title": title,
        "existing_tags": raw_tags,
        "recommended_tags": recommended_tags,
        "tags_to_add": tags_to_add,
        "tags_to_remove": tags_to_remove,
        "duplicates": duplicates,
        "issues": irrelevant_or_poor,
        "reasons": reasons,
        "tag_details": tag_details,
        "proposed_tags": recommended_tags,
        "research_timestamp": (research or {}).get("research_timestamp"),
        "research_sources": [
            {
                "title": source.get("title"),
                "url": source.get("url"),
                "fetch_status": source.get("fetch_status"),
            }
            for source in (research or {}).get("sources") or []
            if isinstance(source, dict) and source.get("fetch_status") == "inspected"
        ] if has_validated_research else [],
        "keyword_metrics": {
            "search_volume": "unavailable",
            "keyword_difficulty": "unavailable",
            "trend_statistics": "unavailable",
            "competitor_rankings": "unavailable",
        },
    }
