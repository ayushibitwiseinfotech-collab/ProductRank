"""
SEO gap analyzer.

Extracts verified keywords from title, vendor, tags, and category to formulate targeted SEO metadata.
"""

from __future__ import annotations

from typing import Any

from app.agent_guides.seo.evaluator import SeoEvaluator


class SeoAnalyzer:
    """Analyzes search engine optimization opportunities using verified product data."""

    @classmethod
    def analyze(cls, product: dict[str, Any]) -> dict[str, Any]:
        evaluation = SeoEvaluator.evaluate(product)
        title = product.get("title") or ""
        vendor = product.get("vendor") or ""
        product_type = product.get("productType") or ""
        tags = [t for t in (product.get("tags") or []) if isinstance(t, str)]

        keywords = [title]
        if vendor and vendor.lower() not in title.lower():
            keywords.append(vendor)
        if product_type and product_type.lower() not in title.lower():
            keywords.append(product_type)

        return {
            "evaluation": evaluation,
            "target_keywords": keywords,
            "available_tags": tags[:6],
            "brand": vendor,
        }
