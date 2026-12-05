"""Generate images using Cloudflare Workers AI."""

import html
import re
from typing import Any

import httpx

from app.core.config import settings

from .config import (
    MODEL,
    REQUEST_TIMEOUT_SECONDS,
    MAX_PROMPT_LENGTH,
)


def _clean_product_text(value: Any, max_len: int = 200) -> str:
    """Strip HTML tags and normalize whitespace for prompt grounding."""
    if not value:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 3].rstrip() + "..."
    return text


def build_product_image_prompt(
    user_prompt: str,
    product: dict[str, Any] | None = None,
) -> str:
    """Ground an image-generation prompt in the selected Shopify product.

    Preserves the merchant's requested background and visual instructions
    while ensuring the selected product is the unambiguous subject.
    """
    clean_user_prompt = (user_prompt or "").strip()
    if not isinstance(product, dict):
        return clean_user_prompt

    title = _clean_product_text(product.get("title"), max_len=140)
    if not title:
        return clean_user_prompt

    details: list[str] = []
    product_type = _clean_product_text(product.get("productType"), max_len=80)
    if product_type:
        details.append(f"category: {product_type}")

    category = product.get("category")
    if isinstance(category, dict):
        cat_name = _clean_product_text(category.get("fullName"), max_len=100)
        if cat_name and cat_name.lower() != product_type.lower():
            details.append(f"taxonomy: {cat_name}")

    vendor = _clean_product_text(product.get("vendor"), max_len=80)
    if vendor:
        details.append(f"brand: {vendor}")

    raw_tags = product.get("tags") or []
    if isinstance(raw_tags, list) and raw_tags:
        clean_tags = [
            _clean_product_text(tag, max_len=40)
            for tag in raw_tags[:5]
            if _clean_product_text(tag, max_len=40)
        ]
        if clean_tags:
            details.append(f"attributes: {', '.join(clean_tags)}")

    description = _clean_product_text(product.get("descriptionHtml"), max_len=200)
    if description:
        details.append(f"description: {description}")

    subject_line = f'Commercial product photograph of "{title}".'
    if details:
        subject_line += f" Product details: {'; '.join(details)}."

    instructions = (
        f" Subject must accurately depict {title} and never substitute unrelated objects."
    )
    if clean_user_prompt:
        combined = f"{subject_line} Visual and background instructions: {clean_user_prompt}.{instructions}"
    else:
        combined = f"{subject_line} Clean, unique studio background.{instructions}"

    if len(combined) > MAX_PROMPT_LENGTH:
        combined = combined[: MAX_PROMPT_LENGTH - 3].rstrip() + "..."

    return combined


async def generate_image_free(prompt: str) -> str:
    """
    Generate an image using Cloudflare Workers AI.

    Returns the Base64-encoded image.
    Does not use paid image-generation providers as a fallback.
    """

    prompt = (prompt or "").strip()

    if not prompt:
        raise ValueError("Please provide an image-generation prompt.")

    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(
            f"Image prompt must not exceed {MAX_PROMPT_LENGTH} characters."
        )

    account_id = settings.CLOUDFLARE_ACCOUNT_ID.strip()
    api_token = settings.CLOUDFLARE_API_TOKEN.get_secret_value()

    if not account_id or not api_token:
        raise ValueError(
            "Cloudflare credentials are missing. "
            "Check CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in .env."
        )

    url = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account_id}/ai/run/{MODEL}"
    )

    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }

    payload = {
        "prompt": prompt,
        "steps": 4,
    }

    try:
        async with httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT_SECONDS
        ) as client:
            response = await client.post(
                url,
                headers=headers,
                json=payload,
            )

    except httpx.TimeoutException:
        raise RuntimeError(
            "Cloudflare image generation timed out. Please try again."
        ) from None

    except httpx.RequestError:
        raise RuntimeError(
            "Could not connect to Cloudflare image generation. "
            "Check your internet connection and try again."
        ) from None

    if response.status_code == 429:
        raise RuntimeError(
            "Cloudflare image-generation rate limit reached. "
            "Please try again later."
        )

    if response.status_code in (401, 403):
        raise RuntimeError(
            "Cloudflare rejected the API credentials or permissions. "
            "Check your Cloudflare API token permissions."
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Cloudflare image generation failed (HTTP {response.status_code})."
        )

    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(
            "Cloudflare returned an unexpected response format."
        ) from None

    if not isinstance(data, dict) or not data.get("success"):
        raise RuntimeError(
            "Cloudflare could not generate the image. "
            "Check your Workers AI account and usage limits."
        )

    result = data.get("result")

    if not isinstance(result, dict):
        raise RuntimeError(
            "Cloudflare response did not contain an image result."
        )

    image = result.get("image")

    if not isinstance(image, str) or not image.strip():
        raise RuntimeError("Cloudflare returned an empty image.")

    return image
