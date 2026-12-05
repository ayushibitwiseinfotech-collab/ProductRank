"""
Product-specific image suggestion service.

Provides dynamic, product-matched image prompts for Shopify products:
- AI-powered commercial e-commerce image generation prompt crafting.
- Purely prompt-based: no automatic image generation or uploads.
- No static or hardcoded botanical image catalogs.
- Preserves all real images fetched from Shopify catalog.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.services.image_prompt_builder import (
    build_ecommerce_image_prompt,
    generate_ai_image_prompt,
)

logger = logging.getLogger(__name__)

# Legacy catalog emptied: No hardcoded/sample/botanical catalogs are used.
BOTANICAL_AND_PRODUCT_IMAGE_LIBRARY: list[dict[str, Any]] = []


async def prepare_product_image_proposal(
    product: dict[str, Any],
    message: str | None = None,
    verified_facts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Generate a product-specific AI image prompt proposal based strictly on verified Shopify data.

    Returns dict with:
    - url: "" (or merchant-provided URL if explicitly supplied in message)
    - altText: descriptive, non-inventive alt text
    - reason: transparent explanation of the prompt-generation workflow
    - is_ai_generated: False (prompt is generated, image itself is not generated)
    - has_prompt_only: True
    - concept_only: True
    - generation_prompt: the complete high-converting e-commerce prompt text
    """
    prod_title = product.get("title") or "Product"
    ptype = product.get("productType") or ""
    vendor = product.get("vendor") or ""
    cat_name = ((product.get("category") or {}).get("fullName") or "")
    slug = re.sub(r"[^a-z0-9]+", "-", prod_title.lower()).strip("-")

    # 1. Check if merchant explicitly provided an image URL in their instruction
    url_match = re.search(
        r"https?://[^\s'\"<>]+\.(?:jpg|jpeg|png|webp|gif)",
        message or "",
        re.IGNORECASE,
    )
    if url_match:
        url = url_match.group(0)
        return {
            "url": url,
            "altText": f"Product photography of {prod_title}",
            "reason": "Merchant-provided image URL to add to Shopify product media.",
            "is_ai_generated": False,
            "has_prompt_only": False,
            "concept_only": False,
            "species_matched": prod_title,
            "generation_prompt": "",
        }

    # 2. Dynamic AI prompt generation strictly from verified Shopify facts
    try:
        prompt_data = await generate_ai_image_prompt(
            product,
            merchant_preferences=message,
        )
    except Exception as exc:
        logger.info("AI prompt generation encountered %s. Using deterministic facts prompt builder.", exc)
        prompt_data = build_ecommerce_image_prompt(
            product,
            merchant_preferences=message,
        )

    prompt = prompt_data["prompt"]
    alt_text = prompt_data["alt_text"]

    existing_images = (product.get("images") or {}).get("nodes", [])
    featured_img = (product.get("featuredImage") or {}).get("url")
    ref_image_url = featured_img or (existing_images[0].get("url") if existing_images else "")

    if ref_image_url:
        ref_note = (
            f"Existing product image ({ref_image_url}) used as visual reference to preserve "
            f"authentic product appearance, proportions, and features."
        )
    else:
        ref_note = (
            "No existing product image found in Shopify record; concept generated purely from "
            "verified catalog facts and product identity."
        )

    main_scene = (
        f"Commercial hero studio product shot of {prod_title}"
        + (f" by {vendor}" if vendor else "")
        + f". Centered composition against a neutral studio background with soft diffuse lighting."
    )
    detail_scene = (
        f"Macro detail close-up shot of {prod_title}, focusing on authentic surface texture, "
        f"materials, fine craftsmanship, and build quality under clean directional lighting."
    )
    lifestyle_scene = (
        f"In-context setting showing {prod_title} naturally situated in an authentic "
        + ("modern home and garden environment" if "plant" in ptype.lower() or "plant" in prod_title.lower() else "contemporary commercial setting")
        + " with soft ambient daylight."
    )

    main_generation_prompt = prompt if prod_title in prompt else f"Commercial hero studio product photograph of {prod_title}. {prompt}"

    concepts = {
        "main": {
            "title": "Main Studio Product Shot",
            "scene_description": main_scene,
            "generation_prompt": main_generation_prompt,
            "avoid_list": ["text", "watermarks", "logos", "clutter"],
            "suggested_filename": f"{slug}-main.jpg",
        },
        "detail": {
            "title": "Detail & Texture Shot",
            "scene_description": detail_scene,
            "generation_prompt": f"Macro detail close-up commercial photograph of {prod_title}, {ptype}, authentic tactile details, 100mm macro lens",
            "avoid_list": ["distorted micro-textures", "artificial plastic sheen"],
            "suggested_filename": f"{slug}-detail.jpg",
        },
        "lifestyle": {
            "title": "In-Context Lifestyle Shot",
            "scene_description": lifestyle_scene,
            "generation_prompt": f"Editorial lifestyle photograph of {prod_title} in modern interior setting, ambient daylight",
            "avoid_list": ["cluttered background", "competing hero products"],
            "suggested_filename": f"{slug}-lifestyle.jpg",
        },
    }

    reason = (
        f"Professional e-commerce commercial photography prompt generated for {prod_title} using verified Shopify data. "
        "Notice: An actual image has NOT been generated or uploaded; copy the generated prompt to create the image "
        "using your preferred external image generation tool and upload to Shopify manually."
    )

    return {
        "url": "",
        "altText": alt_text,
        "generation_prompt": prompt,
        "prompt": prompt,
        "negative_prompt": prompt_data.get("negative_prompt", ""),
        "reference_image_url": ref_image_url or None,
        "reference_note": ref_note,
        "concepts": concepts,
        "scene_suggestion": main_scene,
        "reason": reason,
        "is_ai_generated": False,
        "has_prompt_only": True,
        "concept_only": True,
        "recommendation_only": True,
        "species_matched": prod_title,
    }
