"""
Product title suggester.

Suggests improvements to the Shopify product title ONLY when justified.
Target field: title.
"""

from __future__ import annotations

import html
import re
from typing import Any

from app.agent.gemini_client import generate_gemini_text
from app.agent.recommender import parse_ai_json
from app.agent_guides.rules import FieldQualityStatus
from app.agent_guides.title.analyzer import TitleAnalyzer


def _strip_html(raw: str) -> str:
    cleaned = re.sub(r"<[^>]*>", " ", html.unescape(raw or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def _build_grounded_fallback_title(product: dict[str, Any], current_title: str) -> str | None:
    """
    Construct a conservative, factual title from verified Shopify product fields
    (vendor, productType, descriptionHtml, tags) without inventing attributes.
    """
    vendor = (product.get("vendor") or "").strip()
    product_type = (product.get("productType") or "").strip()
    desc_text = _strip_html(product.get("descriptionHtml") or "")
    tags = [str(t).strip() for t in (product.get("tags") or []) if str(t).strip()]

    # Try extracting a concise product subject from description if productType is generic/empty
    subject = ""
    if desc_text:
        # Match patterns like "fresh Orange juice", "organic Green Tea", or leading noun phrase
        m = re.search(
            r"\b(?:is\s+(?:a|an|our)\s+|fresh\s+|pure\s+|organic\s+)?([A-Z]?[a-z]+(?:\s+[A-Za-z]+){0,2})\b",
            desc_text,
        )
        # Prefer productType or tag if it appears in description, else first meaningful 2-3 words
        for candidate in ([product_type] if product_type else []) + tags:
            if candidate and candidate.lower() in desc_text.lower():
                subject = candidate.title()
                break
        if not subject and product_type:
            subject = product_type.title()
        if not subject:
            # Extract non-stopword tokens from description (max 3 words)
            stopwords = {
                "this", "that", "these", "those", "with", "from", "your", "our",
                "the", "and", "for", "made", "fresh", "pure", "best", "good", "is", "are", "a", "an",
            }
            words = [
                w for w in re.findall(r"[A-Za-z]+", desc_text)
                if w.lower() not in stopwords and w.lower() != vendor.lower()
            ]
            if words:
                subject = " ".join(words[:2]).title()
    elif product_type:
        subject = product_type.title()
    elif tags:
        subject = tags[0].title()

    if not subject and not vendor:
        return None

    parts = []
    if vendor and vendor.lower() not in (subject or "").lower():
        parts.append(vendor)
    if subject:
        parts.append(subject)

    candidate_title = " ".join(parts).strip()
    if not candidate_title or candidate_title.lower() == (current_title or "").strip().lower():
        return None
    return candidate_title[:100]


class TitleSuggester:
    """Generates suggested title improvements adhering to retail formatting standards."""

    @classmethod
    async def suggest_proposal(
        cls,
        product: dict[str, Any],
        *,
        evidence: dict[str, Any] | None = None,
        store_profile: dict[str, Any] | None = None,
        active_rules: list[str] | None = None,
        research_keywords: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        analysis = TitleAnalyzer.analyze(product)
        eval_res = analysis["evaluation"]
        current_title = eval_res.get("current_value", "")
        is_meaningless = bool(eval_res.get("is_meaningless"))

        # Do not force changes to titles that are already good
        if not eval_res["needs_improvement"]:
            return {
                "field": "title",
                "status": FieldQualityStatus.GOOD.value,
                "current_value": current_title,
                "proposed_value": None,
                "reason": "Existing product title is well-formatted and meets retail standards.",
                "is_updated": False,
            }

        # Handle simple casing fixes deterministically ONLY when the title is meaningful
        if not is_meaningless and (current_title.isupper() or current_title.islower()):
            title_cased = current_title.title()
            for w in ["S", "M", "L", "XL", "XXL", "LED", "USB", "HD", "4K"]:
                title_cased = re.sub(rf"\b{w}\b", w, title_cased, flags=re.IGNORECASE)

            if title_cased != current_title:
                return {
                    "field": "title",
                    "status": eval_res["status"],
                    "current_value": current_title,
                    "proposed_value": title_cased,
                    "reason": "Normalized title casing to standard Title Case for catalog consistency.",
                    "is_updated": True,
                }

        # Use AI with verified product data
        vendor = product.get("vendor") or ""
        product_type = product.get("productType") or ""
        desc_text = _strip_html(product.get("descriptionHtml") or "")
        from app.agent.recommender import validate_seo_and_title_fields
        from app.agent.system_instructions import build_title_instructions

        extra_context = {}
        if desc_text:
            extra_context["product_description"] = desc_text[:400]
        if product.get("tags"):
            extra_context["tags"] = product.get("tags")
        if store_profile and isinstance(store_profile, dict):
            for k in ("brand_voice", "business_type", "niche"):
                if store_profile.get(k):
                    extra_context[k] = store_profile.get(k)
        if active_rules:
            extra_context["merchant_guidelines"] = active_rules
        if research_keywords:
            extra_context["researched_keywords"] = research_keywords[:6]

        prompt = build_title_instructions(
            current_title=current_title,
            vendor=vendor,
            product_type=product_type,
            issues=eval_res.get("issues"),
            extra_context=extra_context or None,
        )
        raw = await generate_gemini_text(prompt)
        try:
            result = parse_ai_json(raw)
        except Exception:
            result = {}

        validated = validate_seo_and_title_fields(
            product,
            proposed_title=result.get("title_suggestion"),
        )
        suggested = validated.get("title") or ""
        reason = result.get("reason") or ""

        # If AI failed or returned nothing for a meaningless/missing title, use deterministic grounded fallback
        if (not suggested or suggested == current_title) and (is_meaningless or not current_title):
            fallback = _build_grounded_fallback_title(product, current_title)
            if fallback:
                suggested = fallback
                reason = (
                    "The current title does not meaningfully identify the product. "
                    "The proposed title uses the available product and vendor information "
                    "to provide a clear, descriptive product name."
                )

        if suggested and suggested != current_title:
            return {
                "field": "title",
                "status": eval_res["status"],
                "current_value": current_title,
                "proposed_value": suggested,
                "reason": reason or "Polished product title to follow e-commerce catalog standards.",
                "is_updated": True,
            }

        return {
            "field": "title",
            "status": eval_res["status"],
            "current_value": current_title,
            "proposed_value": None,
            "reason": "Existing title retained; no safe improvement justified.",
            "is_updated": False,
        }
