"""
SEO metadata evaluator.

Evaluates seo.title and seo.description separately according to search engine best practices.
Classifies both fields across 6 quality tiers:
MISSING, WEAK, ACCEPTABLE, GOOD, EXCELLENT, NEEDS_MORE_FACTS.
"""

from __future__ import annotations

import re
from typing import Any

from app.agent_guides.rules import FieldQualityStatus, ProductGuidanceRule, is_meaningless_or_gibberish


class SeoEvaluator:
    """Evaluates Shopify SEO title and meta description quality independently."""

    @classmethod
    def evaluate(cls, product: dict[str, Any]) -> dict[str, Any]:
        seo = product.get("seo") or {}
        seo_title = (seo.get("title") or "").strip()
        seo_desc = (seo.get("description") or "").strip()
        product_title = (product.get("title") or "").strip()

        # Evaluate SEO Title
        title_issues = []
        title_strengths = []
        if not seo_title:
            title_status = FieldQualityStatus.MISSING.value
            title_issues.append("SEO title is missing (Shopify will fall back to the raw product title).")
        else:
            is_title_gib, gib_title_reason = is_meaningless_or_gibberish(seo_title)
            if is_title_gib:
                title_status = FieldQualityStatus.WEAK.value
                title_issues.append(f"SEO title contains meaningless or gibberish content: {gib_title_reason}")
            elif len(seo_title) < 15:
                title_status = FieldQualityStatus.WEAK.value
                title_issues.append(f"SEO title is very short ({len(seo_title)} chars; ideal is 30-60 chars).")
            elif len(seo_title) > 75:
                title_status = FieldQualityStatus.WEAK.value
                title_issues.append(f"SEO title will be truncated by search engines ({len(seo_title)} chars; limit to 60-70 chars).")
            elif len(seo_title) < ProductGuidanceRule.MIN_SEO_TITLE_LENGTH or len(seo_title) > ProductGuidanceRule.MAX_SEO_TITLE_LENGTH:
                title_status = FieldQualityStatus.ACCEPTABLE.value
                title_strengths.append(f"Acceptable length ({len(seo_title)} chars).")
                title_issues.append("Could be further optimized between 30 and 60 characters for best SERP display.")
            else:
                title_lower = seo_title.lower()
                prod_title_words = [w.lower() for w in re.findall(r"\b\w+\b", product_title) if len(w) > 2]
                relevant = any(w in title_lower for w in prod_title_words) if prod_title_words else True
                if relevant and len(seo_title) >= 35:
                    title_status = FieldQualityStatus.EXCELLENT.value
                    title_strengths.append(f"Highly optimized SEO title ({len(seo_title)} chars) matching product context.")
                else:
                    title_status = FieldQualityStatus.GOOD.value
                    title_strengths.append(f"Optimal SEO title length ({len(seo_title)} chars).")

        # Evaluate SEO Description
        desc_issues = []
        desc_strengths = []
        if not seo_desc:
            desc_status = FieldQualityStatus.MISSING.value
            desc_issues.append("SEO meta description is missing.")
        else:
            is_desc_gib, gib_desc_reason = is_meaningless_or_gibberish(seo_desc)
            if is_desc_gib:
                desc_status = FieldQualityStatus.WEAK.value
                desc_issues.append(f"SEO meta description contains meaningless or gibberish content: {gib_desc_reason}")
            elif len(seo_desc) < 50:
                desc_status = FieldQualityStatus.WEAK.value
                desc_issues.append(f"SEO meta description is too brief ({len(seo_desc)} chars; ideal is 120-155 chars).")
            elif len(seo_desc) > 165:
                desc_status = FieldQualityStatus.WEAK.value
                desc_issues.append(f"SEO meta description will be truncated in search results ({len(seo_desc)} chars; recommended under 160 chars).")
            elif len(seo_desc) < ProductGuidanceRule.MIN_SEO_DESCRIPTION_LENGTH or len(seo_desc) > ProductGuidanceRule.MAX_SEO_DESCRIPTION_LENGTH:
                desc_status = FieldQualityStatus.ACCEPTABLE.value
                desc_strengths.append(f"Acceptable length ({len(seo_desc)} chars).")
                desc_issues.append("Could be refined to 120-155 characters for optimal snippet display.")
            else:
                if len(seo_desc) >= 120:
                    desc_status = FieldQualityStatus.EXCELLENT.value
                    desc_strengths.append(f"Excellent SEO meta description ({len(seo_desc)} chars) within ideal search snippet length.")
                else:
                    desc_status = FieldQualityStatus.GOOD.value
                    desc_strengths.append(f"Optimal SEO meta description length ({len(seo_desc)} chars).")

        title_is_good = title_status in {FieldQualityStatus.GOOD.value, FieldQualityStatus.EXCELLENT.value}
        desc_is_good = desc_status in {FieldQualityStatus.GOOD.value, FieldQualityStatus.EXCELLENT.value}

        title_needs_improvement = not title_is_good
        desc_needs_improvement = not desc_is_good
        overall_needs_improvement = title_needs_improvement or desc_needs_improvement
        is_already_good = title_is_good and desc_is_good

        return {
            "title_evaluation": {
                "status": title_status,
                "current_value": seo_title,
                "length": len(seo_title),
                "issues": title_issues,
                "strengths": title_strengths,
                "needs_improvement": title_needs_improvement,
                "is_already_good": title_is_good,
            },
            "description_evaluation": {
                "status": desc_status,
                "current_value": seo_desc,
                "length": len(seo_desc),
                "issues": desc_issues,
                "strengths": desc_strengths,
                "needs_improvement": desc_needs_improvement,
                "is_already_good": desc_is_good,
            },
            "title_needs_improvement": title_needs_improvement,
            "description_needs_improvement": desc_needs_improvement,
            "needs_improvement": overall_needs_improvement,
            "is_already_good": is_already_good,
        }
