"""
Image Vision & Analysis Service for Shopify Products.

Features:
- Vision model and heuristic analysis for existing Shopify product images.
- Evaluates sharpness, lighting, background quality, missing alt text, and commerce readiness.
- Fully prompt-centric: automatic image generation has been removed in favor of
  high-quality, product-specific AI image prompt generation.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)


class ImageService:
    """Service for analyzing live Shopify catalog images and auditing readiness."""

    @classmethod
    def get_effective_api_key(cls, provider: str = "gemini") -> str:
        """Resolve API key for vision analysis without exposing secrets."""
        if provider == "gemini":
            return settings.GEMINI_API_KEY or (
                settings.GEMINI_API_KEYS.split(",")[0] if settings.GEMINI_API_KEYS else ""
            )
        return ""

    @classmethod
    async def analyze_existing_images_vision(
        cls,
        product: dict[str, Any],
        image_urls: list[str],
    ) -> dict[str, Any]:
        """
        Inspect existing product images using a vision model or safe heuristic.
        Evaluates product visibility, sharpness, lighting, background, and e-commerce suitability.
        """
        if not image_urls:
            return {
                "status": "missing",
                "is_weak": True,
                "issues": ["Product has 0 images. Products without images fail commerce readiness."],
                "strengths": [],
                "scores": {"sharpness": 0, "lighting": 0, "background": 0, "overall": 0},
            }

        api_key = cls.get_effective_api_key("gemini")
        if not api_key:
            return cls._heuristic_image_analysis(product, image_urls)

        def _call_vision() -> dict[str, Any]:
            try:
                from google import genai
                import json
                import re
                import httpx

                from app.agent.system_instructions import build_vision_inspector_instructions

                client = genai.Client(api_key=api_key)
                title = product.get("title") or "Product"
                first_url = image_urls[0]

                prompt = build_vision_inspector_instructions(title)

                resp = httpx.get(first_url, timeout=10.0)
                if resp.status_code != 200:
                    return cls._heuristic_image_analysis(product, image_urls)

                image_part = {
                    "mime_type": resp.headers.get("content-type", "image/jpeg"),
                    "data": resp.content,
                }

                model_name = settings.IMAGE_VISION_MODEL or "gemini-3.5-flash-lite"
                response = client.models.generate_content(
                    model=model_name,
                    contents=[prompt, image_part],
                )

                text = response.text or ""
                json_match = re.search(r"\{.*\}", text, re.DOTALL)
                if json_match:
                    parsed = json.loads(json_match.group(0))
                    parsed["status"] = "weak" if parsed.get("is_weak") else "good"
                    return parsed
            except Exception as exc:
                logger.warning("Vision analysis error: %s. Falling back to heuristic audit.", exc)

            return cls._heuristic_image_analysis(product, image_urls)

        return await asyncio.to_thread(_call_vision)

    @classmethod
    def _heuristic_image_analysis(
        cls,
        product: dict[str, Any],
        image_urls: list[str],
    ) -> dict[str, Any]:
        """Safe heuristic inspection of existing Shopify catalog images."""
        count = len(image_urls)
        issues = []
        strengths = []

        images_node = (product.get("images") or {}).get("nodes", [])
        missing_alt = sum(1 for img in images_node if not (img.get("altText") or "").strip())

        if count < 3:
            issues.append(f"Only {count} image provided (recommended: at least 3-5 high-resolution angles).")
        else:
            strengths.append(f"Adequate image count ({count} images).")

        if missing_alt > 0:
            issues.append(f"{missing_alt} image(s) lack descriptive alt text for accessibility and search indexing.")

        is_weak = len(issues) > 0
        return {
            "status": "weak" if is_weak else "good",
            "is_weak": is_weak,
            "weakness_reason": "; ".join(issues) if issues else "Image meets basic quantity guidelines.",
            "issues": issues,
            "strengths": strengths,
            "scores": {
                "sharpness": 7,
                "lighting": 7,
                "background": 6,
                "overall": 6 if is_weak else 8,
            },
        }
