"""
Product image gap analyzer.

Determines missing photography angles, lifestyle context, and accessibility gaps.
"""

from __future__ import annotations

from typing import Any

from app.agent_guides.image.evaluator import ImageEvaluator


class ImageAnalyzer:
    """Identifies visual merchandising gaps based on product category and image count."""

    @classmethod
    def analyze(cls, product: dict[str, Any]) -> dict[str, Any]:
        evaluation = ImageEvaluator.evaluate(product)
        image_count = evaluation.get("image_count", 0)
        product_type = product.get("productType") or ""
        title = product.get("title") or "Product"

        missing_angles = []

        if image_count == 0:
            missing_angles.extend([
                "Primary studio hero photograph (clean neutral background, centered).",
                "Context/lifestyle shot showing scale and everyday use.",
                "Detail/texture close-up highlighting material quality.",
            ])
        elif image_count == 1:
            missing_angles.extend([
                "Lifestyle or in-environment photograph demonstrating scale and real-world placement.",
                "Close-up detail shot highlighting craftsmanship, texture, or materials.",
                "Alternative angle (rear, side, or open view).",
            ])
        elif image_count == 2:
            missing_angles.extend([
                "Close-up detail or macro shot highlighting fine features and textures.",
                "Packaging or what's-included layout photograph.",
            ])

        return {
            "evaluation": evaluation,
            "title": title,
            "product_type": product_type,
            "missing_angles": missing_angles,
        }
