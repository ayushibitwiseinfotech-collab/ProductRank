"""
Product image quality evaluator.

Classifies product photography coverage as:
- MISSING: zero images in the product media
- WEAK: only 1 or 2 images, or images missing alt text
- GOOD: multiple images (3+) providing adequate visual angles and alt descriptions
"""

from __future__ import annotations

from typing import Any

from app.agent_guides.rules import FieldQualityStatus, ProductGuidanceRule


class ImageEvaluator:
    """Evaluates product image quantity, variety, and alt text completeness."""

    @classmethod
    def evaluate(cls, product: dict[str, Any]) -> dict[str, Any]:
        images_node = (product.get("images") or {}).get("nodes", [])
        if not images_node and isinstance(product.get("images"), list):
            images_node = product.get("images")

        image_count = len(images_node)
        issues = []
        strengths = []

        if image_count == 0:
            return {
                "status": FieldQualityStatus.MISSING.value,
                "image_count": 0,
                "missing_alt_count": 0,
                "issues": ["Product has no images. Products without images convert poorly and fail catalog readiness."],
                "strengths": [],
                "needs_improvement": True,
            }

        # Alt text audit
        missing_alt = 0
        for idx, img in enumerate(images_node):
            alt = img.get("altText") if isinstance(img, dict) else None
            if not alt or not str(alt).strip():
                missing_alt += 1

        if image_count < ProductGuidanceRule.MIN_RECOMMENDED_IMAGES:
            issues.append(
                f"Product only has {image_count} image(s). E-commerce best practices recommend at least 3-5 images."
            )

        if missing_alt > 0:
            issues.append(
                f"{missing_alt} of {image_count} image(s) are missing descriptive alt text for accessibility and SEO."
            )

        if issues:
            return {
                "status": FieldQualityStatus.WEAK.value,
                "image_count": image_count,
                "missing_alt_count": missing_alt,
                "issues": issues,
                "strengths": strengths,
                "needs_improvement": True,
            }

        strengths.append(f"Strong image coverage ({image_count} images).")
        strengths.append("All images have descriptive alt text.")
        return {
            "status": FieldQualityStatus.GOOD.value,
            "image_count": image_count,
            "missing_alt_count": 0,
            "issues": [],
            "strengths": strengths,
            "needs_improvement": False,
        }
