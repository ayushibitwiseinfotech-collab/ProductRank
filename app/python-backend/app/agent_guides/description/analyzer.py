"""
Description gap analyzer.

Analyzes product fields to identify specific informational omissions
and gathers verified facts for drafting.
"""

from __future__ import annotations

from typing import Any

from app.agent_guides.description.evaluator import DescriptionEvaluator


class DescriptionAnalyzer:
    """Analyzes gaps in existing product descriptions against verified product attributes."""

    @classmethod
    def analyze(
        cls,
        product: dict[str, Any],
        *,
        evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        evaluation = DescriptionEvaluator.evaluate(product, evidence=evidence)
        title = product.get("title") or ""
        vendor = product.get("vendor") or ""
        product_type = product.get("productType") or ""
        tags = product.get("tags") or []
        category = (product.get("category") or {}).get("fullName") or ""

        gaps = []
        verified_context = []

        if title:
            verified_context.append(f"Product: {title}")
        if vendor:
            verified_context.append(f"Brand/Vendor: {vendor}")
        if product_type:
            verified_context.append(f"Type: {product_type}")
        if category:
            verified_context.append(f"Category: {category}")
        if tags:
            verified_context.append(f"Tags: {', '.join(str(t) for t in tags[:8])}")

        # Gap identification based on product context
        desc_lower = evaluation.get("raw_text", "").lower()

        if product_type and product_type.lower() not in desc_lower:
            gaps.append(f"Does not mention product type ({product_type}).")

        if vendor and vendor.lower() not in desc_lower:
            gaps.append(f"Does not mention brand/vendor ({vendor}).")

        # General e-commerce completeness gaps
        if not any(k in desc_lower for k in ["features", "includes", "made of", "suitable", "care", "dimensions", "size", "specifications", "material"]):
            gaps.append("Lacks customer-facing feature and utility details.")

        return {
            "evaluation": evaluation,
            "gaps": gaps,
            "verified_context": verified_context,
            "can_improve_from_verified_facts": bool(title or product_type or vendor),
        }
