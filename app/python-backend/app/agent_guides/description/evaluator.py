"""
Description quality evaluator.

Classifies descriptions as:
- MISSING: completely empty or only HTML wrapper tags
- WEAK: under word threshold (<20 words), single-line generic copy, or gibberish/placeholder
- ACCEPTABLE: concise (20-34 words) covering basic info, but can be enriched
- GOOD: comprehensive, informative, customer-ready description (35-64 words)
- EXCELLENT: structured, feature-rich, high-impact copy (65+ words)
- NEEDS_MORE_FACTS: lacks facts to safely generate or expand
- UNVERIFIED: contains claims conflicting with verified facts
"""

from __future__ import annotations

import html
import re
from typing import Any

from app.agent_guides.rules import FieldQualityStatus, ProductGuidanceRule, is_meaningless_or_gibberish


class DescriptionEvaluator:
    """Evaluates the readiness and quality of a Shopify product description."""

    @staticmethod
    def extract_text(raw_html: str | None) -> str:
        """Strip HTML tags and unescape text."""
        if not raw_html:
            return ""
        text = html.unescape(str(raw_html))
        text = re.sub(r"<[^>]*>", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def evaluate(
        cls,
        product: dict[str, Any],
        *,
        evidence: dict[str, Any] | None = None,
        min_words: int = ProductGuidanceRule.MIN_DESCRIPTION_WORDS,
    ) -> dict[str, Any]:
        raw_html = product.get("descriptionHtml") or product.get("body_html") or ""
        clean_text = cls.extract_text(raw_html)
        words = re.findall(r"\b\w+\b", clean_text)
        word_count = len(words)

        issues = []
        strengths = []

        # 1. Check Missing
        if not clean_text or word_count == 0:
            tags = product.get("tags") or []
            ptype = product.get("productType") or ""
            vendor = product.get("vendor") or ""
            has_minimal_facts = bool(tags or ptype or (vendor and vendor.lower() not in {"unknown", "default", "vendor"}))
            if not has_minimal_facts and (evidence and evidence.get("missing_information")):
                status = FieldQualityStatus.NEEDS_MORE_FACTS.value
                issues.append("Product description is missing and product lacks attributes to safely generate one without facts.")
            else:
                status = FieldQualityStatus.MISSING.value
                issues.append("Product description is missing.")

            return {
                "status": status,
                "word_count": 0,
                "needs_improvement": True,
                "is_already_good": False,
                "issues": issues,
                "strengths": [],
                "raw_text": "",
            }

        # 2. Check Meaningless or Gibberish
        is_gib, gib_reason = is_meaningless_or_gibberish(clean_text)
        if is_gib:
            issues.append(f"Description contains meaningless or gibberish content: {gib_reason}")
            return {
                "status": FieldQualityStatus.WEAK.value,
                "word_count": word_count,
                "needs_improvement": True,
                "is_already_good": False,
                "issues": issues,
                "strengths": [],
                "raw_text": clean_text,
            }

        # 3. Check Unverified Evidence Conflicts
        if evidence and isinstance(evidence, dict):
            conflicts = evidence.get("conflicts") or []
            if conflicts:
                issues.append(f"Description contains unverified or conflicting claims: {', '.join(str(c) for c in conflicts)}")
                return {
                    "status": FieldQualityStatus.UNVERIFIED.value,
                    "word_count": word_count,
                    "needs_improvement": True,
                    "is_already_good": False,
                    "issues": issues,
                    "strengths": strengths,
                    "raw_text": clean_text,
                }

        # 4. Check Weaknesses
        sentences = [s.strip() for s in re.split(r"[.!?]+", clean_text) if s.strip()]

        if word_count < 20 or (len(sentences) <= 1 and word_count < 25):
            issues.append(f"Description is very brief ({word_count} words; recommended at least {min_words} words).")
            return {
                "status": FieldQualityStatus.WEAK.value,
                "word_count": word_count,
                "needs_improvement": True,
                "is_already_good": False,
                "issues": issues,
                "strengths": strengths,
                "raw_text": clean_text,
            }

        if word_count < min_words:
            strengths.append(f"Concise description ({word_count} words) covering product basics.")
            issues.append(f"Description meets basic needs but could be enriched (recommended {min_words}+ words).")
            return {
                "status": FieldQualityStatus.ACCEPTABLE.value,
                "word_count": word_count,
                "needs_improvement": True,
                "is_already_good": False,
                "issues": issues,
                "strengths": strengths,
                "raw_text": clean_text,
            }

        # 5. GOOD or EXCELLENT
        strengths.append(f"Well-sized description ({word_count} words).")
        if len(sentences) >= 2:
            strengths.append(f"Good structure with {len(sentences)} distinct sentences.")

        if word_count >= 65 and len(sentences) >= 3:
            strengths.append("Comprehensive coverage of features and benefits.")
            status = FieldQualityStatus.EXCELLENT.value
        else:
            status = FieldQualityStatus.GOOD.value

        return {
            "status": status,
            "word_count": word_count,
            "needs_improvement": False,
            "is_already_good": True,
            "issues": [],
            "strengths": strengths,
            "raw_text": clean_text,
        }
