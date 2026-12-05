"""
Product photography recommender.

Provides professional merchandising photography recommendations to merchants.
Does NOT generate or upload synthetic images.
"""

from __future__ import annotations

from typing import Any

from app.agent_guides.image.analyzer import ImageAnalyzer
from app.agent_guides.rules import FieldQualityStatus


class ImageRecommender:
    """Produces actionable photography recommendations for merchants to improve conversion."""

    @classmethod
    def format_guidance(cls, product: dict[str, Any]) -> str:
        title = product.get("title") or "the product"
        product_type = product.get("productType") or ""
        type_str = f" ({product_type})" if product_type else ""

        lines = [
            f"### Photography Guidance for {title}{type_str}",
            "",
            "**Recommended Product Image:**",
            "- **Subject Visibility:** Frame the complete product prominently within the image, ensuring edges are not cut off and the item occupies 75–85% of the frame.",
            "- **Composition:** Use a clean, centered hero angle showing the primary front perspective, key identifying features, and natural proportions.",
            "- **Clean Background:** Neutral, light or pure white studio background to eliminate visual distraction and enhance contrast.",
            "- **Soft Natural Lighting:** Diffused, even daylight or softbox lighting to reveal accurate textures and true colors without harsh specular highlights or heavy shadows.",
            "- **Details Needing Merchant Confirmation:** Verify true-to-life color representation, accurate finish/texture (matte, gloss, metallic), and ensure scale reference if applicable.",
            "",
            "**Suggested Image Set:**",
            "- **Main Product Image:** Complete hero shot featuring the entire product centered against a clean, neutral background.",
            "- **Secondary Image:** Macro or close-up detail shot showcasing texture, craftsmanship, botanical details, materials, or distinctive design elements.",
            "- **Additional Image:** Lifestyle or contextual shot illustrating the product in its real-world environment (e.g. styled home setting, office, or garden) to demonstrate practical scale and usage.",
            "",
            "💡 *Note: I deliver merchandising and photography guidance to help you capture high-converting store visuals. No synthetic images are generated or uploaded to your Shopify store.*",
        ]
        return "\n".join(lines)

    @classmethod
    def recommend(cls, product: dict[str, Any]) -> dict[str, Any]:
        analysis = ImageAnalyzer.analyze(product)
        eval_res = analysis["evaluation"]
        title = analysis["title"]
        product_type = analysis["product_type"]
        missing_angles = analysis["missing_angles"]
        guidance_text = cls.format_guidance(product)

        if not eval_res["needs_improvement"]:
            return {
                "field": "media",
                "status": FieldQualityStatus.GOOD.value,
                "needs_improvement": False,
                "recommendations": [],
                "reason": f"Product has strong image coverage ({eval_res['image_count']} images with complete alt text).",
                "guidance_text": guidance_text,
            }

        recommendations = []

        # 1. Photography recommendations
        for angle in missing_angles:
            recommendations.append({
                "type": "add_photograph",
                "recommendation": angle,
                "purpose": "Improves conversion by resolving customer uncertainty about product scale and detail.",
            })

        # 2. Alt text recommendations
        if eval_res.get("missing_alt_count", 0) > 0:
            recommendations.append({
                "type": "add_alt_text",
                "recommendation": f"Add descriptive alt text for {eval_res['missing_alt_count']} image(s), e.g. '{title} - {product_type or 'retail product'} view'.",
                "purpose": "Improves screen-reader accessibility and boosts Google Image SEO ranking.",
            })

        return {
            "field": "media",
            "status": eval_res["status"],
            "needs_improvement": True,
            "image_count": eval_res["image_count"],
            "missing_alt_count": eval_res.get("missing_alt_count", 0),
            "recommendations": recommendations,
            "guidance_text": guidance_text,
            "summary": (
                f"Recommended adding {len(missing_angles)} photographic angle(s) "
                f"and updating {eval_res.get('missing_alt_count', 0)} image alt text description(s)."
            ),
        }
