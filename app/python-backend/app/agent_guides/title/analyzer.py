"""
Product title gap analyzer.

Identifies specific formatting issues, casing corrections, and missing brand context.
"""

from __future__ import annotations

from typing import Any

from app.agent_guides.title.evaluator import TitleEvaluator


class TitleAnalyzer:
    """Analyzes title structural improvements and formatting fixes."""

    @classmethod
    def analyze(cls, product: dict[str, Any]) -> dict[str, Any]:
        evaluation = TitleEvaluator.evaluate(product)
        vendor = product.get("vendor") or ""
        product_type = product.get("productType") or ""
        current_title = evaluation.get("current_value", "")

        opportunities = []
        if evaluation["needs_improvement"]:
            for issue in evaluation.get("issues", []):
                opportunities.append(issue)

        return {
            "evaluation": evaluation,
            "opportunities": opportunities,
            "vendor": vendor,
            "product_type": product_type,
            "current_title": current_title,
        }
