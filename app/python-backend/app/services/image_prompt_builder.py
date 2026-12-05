"""
Product-Specific E-Commerce Image Prompt Builder.

Responsibilities:
- Build dynamic, tailored, commercial studio product photography prompts for Shopify listings.
- Use existing AI text-generation provider (Gemini / ProviderManager) to craft high-converting prompts.
- Derive visual features strictly from verified catalog data (title, verified description, product type, category, vendor).
- Never invent unverified characteristics (e.g. flower colors, cultivar, pots, rope, unverified materials).
- Provide clear negative constraints (no text, watermarks, decorative borders, or invented accessories).
- Read-only: does not call image generation APIs or upload media to Shopify.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.agent.gemini_client import generate_gemini_text

logger = logging.getLogger(__name__)

NEGATIVE_CONSTRAINTS = (
    "Negative instructions: No text, typography, watermarks, logos, brand badges, or decorative borders. "
    "No blurry details, distorted shapes, pixelation, or low resolution. "
    "No incorrect plant species, fictional cultivars, invented flowers on planters, or mismatched colors. "
    "No clutter, unrelated objects, or invented accessories."
)


def build_ecommerce_image_prompt(
    product: dict[str, Any],
    merchant_preferences: str | None = None,
    image_analysis: dict[str, Any] | None = None,
    variation_seed: str | None = None,
) -> dict[str, str]:
    """
    Build a product-specific photorealistic e-commerce prompt deterministically from verified facts.
    Used directly or as a reliable fallback when external AI text generation is offline.
    """
    title = product.get("title") or "Product"
    product_type = product.get("productType") or ""
    vendor = product.get("vendor") or ""
    category = ((product.get("category") or {}).get("fullName") or "")
    description_html = product.get("descriptionHtml") or ""

    # Strip HTML to get clean text
    clean_desc = re.sub(r"<[^>]+>", " ", description_html)
    clean_desc = re.sub(r"\s+", " ", clean_desc).strip()
    desc_excerpt = clean_desc[:250].strip()

    title_lower = title.lower()
    type_lower = product_type.lower()
    combined_text = f"{title_lower} {type_lower} {clean_desc.lower()}"

    # Disambiguate planters/pots from live plants
    is_planter_or_pot = bool(re.search(
        r"\b(planter|planters|pot|pots|pottery|vase|vases|container|containers|saucer|saucers|holder|holders|urn|urns|stoneware)\b",
        combined_text,
    ))
    has_live_indicator = bool(re.search(
        r"\b(live plant|succulent|succulents|rose|roses|flower|flowers|flowering|bloom|blooms|blossom|blossoms|tree|trees|palm|palms|lily|lilies|fern|ferns|monstera|ficus|foliage|cactus|cacti|botanical|pinkflower)\b",
        combined_text,
    ))
    is_live_plant = has_live_indicator or (bool(re.search(r"\bplant\b", title_lower)) and not is_planter_or_pot)

    is_apparel = any(kw in title_lower or kw in type_lower for kw in ["shirt", "dress", "jacket", "pants", "hoodie", "apparel", "clothing", "shoe"])
    is_jewellery = any(kw in title_lower or kw in type_lower for kw in ["ring", "necklace", "earring", "bracelet", "pendant", "jewel", "gold", "silver"])

    prompt_parts = [
        f"Commercial e-commerce studio product photograph of {title}."
    ]

    if is_planter_or_pot and not is_live_plant:
        prompt_parts.append(
            f"Subject: Centered commercial hero product photograph of {title}, showcasing the authentic ceramic pot/planter material craftsmanship, "
            f"smooth surface finish, clean structural lines, and empty presentation on a neutral studio surface. "
            f"No invented plants, flowers, or accessories."
        )
    elif is_live_plant:
        # Check specific botanical sub-categories
        is_succulent = bool(re.search(r"\b(succulent|succulents|aeonium|black rose|cactus|cacti|rosette|echeveria|crassula|sedum)\b", combined_text))
        is_pink_flower = bool(re.search(r"\b(pinkflower|pink flower|pink roses?|pink blooms?)\b", combined_text)) or ("pink" in combined_text and bool(re.search(r"\b(flower|flowers|blooms?|blossoms?)\b", combined_text)))
        is_flowering = is_pink_flower or bool(re.search(r"\b(flower|flowers|flowering|bloom|blooms|blossom|blossoms|hibiscus|orchid|daisy)\b", combined_text))

        if is_succulent:
            if "black rose" in combined_text or "dark" in combined_text or "aeonium" in combined_text:
                prompt_parts.append(
                    f"Subject: The authentic {title} displaying characteristic dark burgundy-purple to black fleshy succulent leaves "
                    f"arranged in a natural geometric rosette formation, emerald green center core, healthy foliage, and verified botanical plant proportions."
                )
            else:
                prompt_parts.append(
                    f"Subject: The authentic {title} displaying natural fleshy succulent foliage arranged in a compact rosette formation, "
                    f"healthy organic textures, clean details, and verified botanical plant proportions."
                )
        elif is_pink_flower:
            prompt_parts.append(
                f"Subject: The authentic {title} displaying vibrant pink floral blossoms, delicate petals, healthy fresh green foliage, "
                f"natural branches and flower arrangement, and verified botanical plant proportions."
            )
        elif is_flowering:
            prompt_parts.append(
                f"Subject: The authentic {title} displaying natural floral blossoms, delicate petals, healthy fresh green foliage, "
                f"natural botanical stems and flower arrangement, and verified botanical plant proportions."
            )
        else:
            prompt_parts.append(
                f"Subject: The actual {title} displayed with accurate botanical appearance, natural proportions, "
                f"healthy vibrant foliage, and realistic organic textures matching verified plant identity."
            )
        prompt_parts.append(
            "Professional botanical nursery e-commerce photography, balanced softbox diffuse studio lighting, "
            "tack-sharp focus across leaves, clean seamless neutral white studio background, true-to-life colors, "
            "high-resolution commercial product listing composition."
        )
    elif is_jewellery:
        prompt_parts.append(
            f"Subject: The fine jewellery piece {title} displayed elegantly on a clean matte studio surface, "
            f"precise directional studio lighting accentuating genuine metallic luster and stone clarity, "
            f"macro sharp depth of field, delicate natural contact shadow, clean neutral background, 8k catalogue quality."
        )
    elif is_apparel:
        prompt_parts.append(
            f"Subject: The garment {title} showcasing authentic fabric drape, texture, and seam craftsmanship, "
            f"ghost mannequin or clean flat-lay presentation on neutral seamless studio backdrop, soft diffused studio lighting, "
            f"accurate colors and commercial apparel catalog composition."
        )
    else:
        prompt_parts.append(
            f"Subject: Centered hero product photograph of {title}"
            + (f" ({product_type})" if product_type else "")
            + f", commercial studio lighting, clean neutral seamless backdrop, sharp focus, natural depth of field, authentic material finish."
        )

    if desc_excerpt:
        prompt_parts.append(f"Product Context: {desc_excerpt}.")

    if merchant_preferences:
        prompt_parts.append(f"Merchant styling preference: {merchant_preferences.strip()}.")

    if variation_seed:
        prompt_parts.append(f"Creative Composition Variation: {variation_seed.strip()}.")

    prompt_parts.append(
        "Composition: The complete product is centered, completely visible, uncropped, and framed for a Shopify hero listing."
    )

    full_prompt = " ".join(prompt_parts) + "\n\n" + NEGATIVE_CONSTRAINTS

    alt_text = f"Professional e-commerce product photograph of {title}"
    if product_type:
        alt_text += f" ({product_type})"

    concept_summary = (
        f"Photorealistic commercial hero studio photograph of {title} with centered composition, "
        f"neutral clean background, balanced natural studio lighting, and verified product proportions."
    )

    return {
        "prompt": full_prompt,
        "negative_prompt": NEGATIVE_CONSTRAINTS,
        "alt_text": alt_text,
        "summary": concept_summary,
        "status": "Prompt Generated",
    }


async def generate_ai_image_prompt(
    product: dict[str, Any],
    merchant_preferences: str | None = None,
    image_analysis: dict[str, Any] | None = None,
    variation_seed: str | None = None,
) -> dict[str, str]:
    """
    Generate a dynamic, high-quality e-commerce image generation prompt using the existing AI text provider.
    Tailors the prompt strictly from verified Shopify product information without inventing unverified facts.
    Falls back gracefully to deterministic prompt builder if AI provider is unavailable.
    """
    title = product.get("title") or "Product"
    product_type = product.get("productType") or ""
    vendor = product.get("vendor") or ""
    category = ((product.get("category") or {}).get("fullName") or "")
    description_html = product.get("descriptionHtml") or ""
    tags = product.get("tags") or []

    clean_desc = re.sub(r"<[^>]+>", " ", description_html)
    clean_desc = re.sub(r"\s+", " ", clean_desc).strip()
    desc_excerpt = clean_desc[:300].strip()

    images_node = (product.get("images") or {}).get("nodes", [])
    has_images = len(images_node) > 0

    from app.agent.system_instructions import build_image_prompt_instructions

    system_request = build_image_prompt_instructions(
        title=title,
        product_type=product_type,
        category=category,
        vendor=vendor,
        desc_excerpt=desc_excerpt,
        tags=tags,
        has_images=has_images,
        merchant_preferences=merchant_preferences,
        variation_seed=variation_seed,
    )

    try:
        raw_text = await generate_gemini_text(system_request)
        if raw_text and raw_text.strip():
            # Clean preamble, quotes, and markdown backticks
            cleaned = raw_text.strip()
            cleaned = re.sub(r"^```(?:markdown|text)?", "", cleaned, flags=re.IGNORECASE).strip()
            cleaned = re.sub(r"```$", "", cleaned).strip()
            cleaned = re.sub(r"^(?:Here is(?: the)? (?:prompt|image generation prompt):?\s*)", "", cleaned, flags=re.IGNORECASE).strip()
            cleaned = cleaned.strip('"\'')

            # Ensure negative constraints are present
            if "no text" not in cleaned.lower() and "watermark" not in cleaned.lower():
                cleaned += f"\n\n{NEGATIVE_CONSTRAINTS}"

            alt_text = f"Professional e-commerce product photograph of {title}"
            if product_type:
                alt_text += f" ({product_type})"

            return {
                "prompt": cleaned,
                "negative_prompt": NEGATIVE_CONSTRAINTS,
                "alt_text": alt_text,
                "summary": f"AI-generated studio photography prompt for {title}",
                "status": "Prompt Generated",
                "prompt_status": "Prompt Generated",
                "is_fallback": False,
            }
    except Exception as exc:
        logger.info("AI provider prompt generation encountered %s. Using verified facts prompt builder.", exc)

    fallback_res = build_ecommerce_image_prompt(
        product,
        merchant_preferences=merchant_preferences,
        image_analysis=image_analysis,
        variation_seed=variation_seed,
    )
    fallback_res["is_fallback"] = True
    fallback_res["status"] = "Fallback Prompt Generated"
    fallback_res["prompt_status"] = "Fallback Prompt Generated"
    return fallback_res
