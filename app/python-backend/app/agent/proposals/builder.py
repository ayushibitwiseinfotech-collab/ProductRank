"""
Proposal builder module.

Responsibilities:
- Creation and preparation of product update proposals.
- External evidence-backed proposal creation (create_description_proposal).
- Shopify metadata-only proposal creation (create_shopify_facts_proposal).
- ProposalPreparationError carrying research and evidence context.
- APPROVABLE_PRODUCT_FIELDS whitelist definition.
"""

from __future__ import annotations

from copy import deepcopy
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.agent.auditor import audit_product
from app.schemas.shopify_connection import normalize_shop_domain

APPROVABLE_PRODUCT_FIELDS = frozenset({
    "title",
    "descriptionHtml",
    "productType",
    "tags",
    "seo",
    "media",
    "image_alt_text",
    "price",
    "sku",
    "weight",
})

REGISTERED_PROPOSAL_SCOPES = ["write_products"]

_WEIGHT_UNITS = {
    "g": ("GRAMS", "g"),
    "gram": ("GRAMS", "g"),
    "grams": ("GRAMS", "g"),
    "kg": ("KILOGRAMS", "kg"),
    "kilogram": ("KILOGRAMS", "kg"),
    "kilograms": ("KILOGRAMS", "kg"),
    "oz": ("OUNCES", "oz"),
    "ounce": ("OUNCES", "oz"),
    "ounces": ("OUNCES", "oz"),
    "lb": ("POUNDS", "lb"),
    "lbs": ("POUNDS", "lb"),
    "pound": ("POUNDS", "lb"),
    "pounds": ("POUNDS", "lb"),
}


def parse_merchant_weight(message: str) -> dict[str, str] | None:
    """Parse only a clearly stated positive measured weight and supported unit."""
    text = str(message or "").strip()
    if not text:
        return None

    number_pattern = r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))"
    unit_pattern = r"([A-Za-z]+)"
    measured = re.search(
        rf"\b(?:(?:actual\s+|measured\s+)?weight(?:\s+(?:is|measured\s+at))?|weighs?)\s*[:=]?\s*{number_pattern}\s*{unit_pattern}\b",
        text,
        re.IGNORECASE,
    )
    if measured is None:
        measured = re.fullmatch(
            rf"\s*(?:(?:it\s+is|it's|measured\s+at|actual\s+weight\s+is)\s+|.+?\s*[:=]\s*)?{number_pattern}\s*{unit_pattern}\b(?:\s+(?:for|on)\s+.+)?[.!]?\s*",
            text,
            re.IGNORECASE,
        )
    if measured is None:
        return None

    raw_value, raw_unit = measured.group(1), measured.group(2).casefold()
    unit_entry = _WEIGHT_UNITS.get(raw_unit)
    if not unit_entry:
        return {"error": f"'{raw_unit}' is not a supported Shopify weight unit."}
    try:
        numeric_value = Decimal(raw_value)
    except InvalidOperation:
        return {"error": "Weight must be a valid number greater than zero."}
    if not numeric_value.is_finite() or numeric_value <= 0:
        return {"error": "Weight must be a valid number greater than zero."}
    canonical_unit, display_unit = unit_entry
    return {
        "value": format(numeric_value, "f"),
        "unit": canonical_unit,
        "display": f"{format(numeric_value, 'f')} {display_unit}",
    }


def normalize_sku(value: str) -> str:
    """Normalize a deterministic SKU candidate and reject unusable values."""
    normalized = re.sub(r"[^A-Za-z0-9]+", "-", str(value or "").strip())
    normalized = re.sub(r"-{2,}", "-", normalized).strip("-_").upper()
    if not normalized or len(normalized) > 64:
        raise ValueError("The generated SKU is empty or longer than 64 characters.")
    if not re.fullmatch(r"[A-Z0-9]+(?:[-_][A-Z0-9]+)*", normalized):
        raise ValueError("The generated SKU contains unsupported characters.")
    return normalized


def _variant_id(value: Any) -> str:
    raw = str(value or "").strip()
    return f"gid://shopify/ProductVariant/{raw}" if raw.isdigit() else raw


def _variant_label(variant: dict[str, Any]) -> str:
    title = str(variant.get("title") or "").strip()
    if title.casefold() not in {"", "default title", "default"}:
        return title
    options = variant.get("selectedOptions") or []
    return ", ".join(
        str(option.get("value") or "").strip()
        for option in options
        if isinstance(option, dict) and option.get("value")
    ) or "Default"


def _sku_style(samples: list[str]) -> tuple[str, str, bool]:
    values = [str(value).strip() for value in samples if str(value or "").strip()]
    if len(values) < 3:
        return "-", "upper", False
    separator = max(("-", "_"), key=lambda item: sum(item in value for value in values))
    consistent_separator = sum(separator in value for value in values)
    if consistent_separator / len(values) < 0.75:
        return "-", "upper", False
    uppercase_count = sum(value == value.upper() for value in values)
    case = "upper" if uppercase_count / len(values) >= 0.75 else "lower"
    return separator, case, True


async def _build_sku_updates(
    product: dict[str, Any],
    shopify_client: Any,
) -> tuple[list[dict[str, Any]], str]:
    variants = (product.get("variants") or {}).get("nodes") or []
    find_by_sku = getattr(shopify_client, "find_variants_by_sku", None)
    if not callable(find_by_sku):
        raise RuntimeError("The Shopify client cannot verify SKU collisions.")

    samples_fn = getattr(shopify_client, "get_variant_sku_samples", None)
    samples = await samples_fn() if callable(samples_fn) else []
    separator, letter_case, convention_established = _sku_style(samples)
    product_title = str(product.get("title") or "").strip()
    updates = []
    reserved_candidates: set[str] = set()
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        variant_id = _variant_id(variant.get("id"))
        if not variant_id:
            continue
        current_sku = str(variant.get("sku") or "").strip()
        collision_matches = (
            await find_by_sku(current_sku) if current_sku else []
        )
        current_is_duplicate = any(
            _variant_id(match.get("id")) != variant_id
            for match in collision_matches
            if isinstance(match, dict)
        )
        if current_sku and not current_is_duplicate:
            continue

        slug_parts = [product_title]
        for detail in (product.get("vendor"), product.get("productType")):
            detail = str(detail or "").strip()
            if detail and detail.casefold() not in product_title.casefold():
                slug_parts.append(detail)
        slug_parts.append(_variant_label(variant))
        base = separator.join(
            re.sub(r"[^A-Za-z0-9]+", separator, part).strip("-_")
            for part in slug_parts
            if part and part.casefold() != "default"
        )
        if letter_case == "lower":
            base = base.lower()
        else:
            base = base.upper()
        available_sku = None
        for suffix in range(1, 101):
            suffix_part = f"{separator}{suffix}" if suffix > 1 else ""
            candidate = normalize_sku(f"{base[:64-len(suffix_part)]}{suffix_part}")
            if letter_case == "lower":
                candidate = candidate.lower()
            matches = await find_by_sku(candidate)
            if candidate.casefold() not in reserved_candidates and not any(
                isinstance(match, dict)
                and _variant_id(match.get("id")) != variant_id
                for match in matches
            ):
                available_sku = candidate
                reserved_candidates.add(candidate.casefold())
                break
        if available_sku is None:
            raise RuntimeError(
                f"Could not find a unique SKU for variant {variant_id}."
            )
        updates.append({
            "variant_id": variant_id,
            "variant_title": _variant_label(variant),
            "before_sku": current_sku,
            "after_sku": available_sku,
            "product_id": product.get("id"),
            "product_handle": product.get("handle") or "",
            "approval_status": "pending",
            "verification_status": "pending",
        })

    style_description = (
        f"Suggestion; follows the store's observed {separator!r} separator and {letter_case}case style."
        if convention_established
        else "Suggestion only: the store's SKU convention could not be established from the available samples."
    )
    return updates, style_description


def _select_weight_variants(
    variants: list[dict[str, Any]],
    message: str,
) -> list[dict[str, Any]]:
    if len(variants) == 1:
        return variants
    lowered_message = str(message or "").casefold()
    matching = [
        variant
        for variant in variants
        if _variant_label(variant).casefold() in lowered_message
    ]
    return matching


def build_proposal_field_assessments(
    product: dict[str, Any],
    audit: dict[str, Any] | None,
    proposal: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Build structured, transparent field-level assessments across all supported
    Shopify product sections without fabricating missing product data.
    Separates editable Shopify fields, recommendation-only fields, and read-only info.
    """
    proposed = proposal.get("proposed_updates") or {}
    current = proposal.get("current_values") or {}
    field_reasons = proposal.get("field_reasons") or {}
    audit_fields = {
        str(f.get("field", "")).lower(): f
        for f in ((audit or {}).get("fields") or [])
        if isinstance(f, dict)
    }

    seo_prop = proposed.get("seo") if isinstance(proposed.get("seo"), dict) else {}
    seo_curr = product.get("seo") if isinstance(product.get("seo"), dict) else {}
    images = (product.get("images") or {}).get("nodes") or []
    featured = product.get("featuredImage") or {}
    has_image = bool((featured.get("url") if isinstance(featured, dict) else None) or images)
    missing_alt = sum(1 for img in images if isinstance(img, dict) and not (img.get("altText") or "").strip())
    variants = (product.get("variants") or {}).get("nodes") or []
    total_inv = product.get("totalInventory")
    if total_inv is None and variants:
        inv_vals = [v.get("inventoryQuantity") for v in variants if isinstance(v, dict) and isinstance(v.get("inventoryQuantity"), (int, float))]
        if inv_vals:
            total_inv = sum(inv_vals)

    def _status_for(field_key: str, has_proposed: bool, audit_key: str) -> str:
        if has_proposed:
            return "needs_improvement"
        af = audit_fields.get(audit_key)
        if af and af.get("status") == "issue":
            return "recommended"
        return "no_change_required"

    sections = []

    # 1. Product Title (editable)
    curr_title = current.get("title", product.get("title") or "")
    prop_title = proposed.get("title")
    sections.append({
        "key": "title",
        "label": "Product Title",
        "category": "editable",
        "is_editable": True,
        "field_status": _status_for("title", bool(prop_title), "title"),
        "before": curr_title,
        "after": prop_title or "",
        "reason": field_reasons.get("title") or (audit_fields.get("title") or {}).get("issue") or "Product title is clear and meets storefront standards.",
    })

    # 2. Product Description (editable)
    curr_desc = current.get("descriptionHtml", product.get("descriptionHtml") or "")
    prop_desc = proposed.get("descriptionHtml")
    desc_issue = (audit_fields.get("description") or {}).get("issue")
    desc_status = _status_for("descriptionHtml", bool(prop_desc), "description")
    if not prop_desc and desc_issue and proposal.get("missing_information"):
        desc_status = "requires_additional_information"
    sections.append({
        "key": "descriptionHtml",
        "label": "Product Description",
        "category": "editable",
        "is_editable": True,
        "field_status": desc_status,
        "before": curr_desc,
        "after": prop_desc or "",
        "reason": field_reasons.get("descriptionHtml") or desc_issue or "Product description meets readiness standards.",
    })

    # 3. SEO Title (editable)
    curr_seo_title = current.get("seo_title", seo_curr.get("title") or "")
    prop_seo_title = seo_prop.get("title")
    sections.append({
        "key": "seo_title",
        "label": "SEO Title",
        "category": "editable",
        "is_editable": True,
        "field_status": _status_for("seo_title", bool(prop_seo_title), "seo_title"),
        "before": curr_seo_title,
        "after": prop_seo_title or "",
        "reason": field_reasons.get("seo_title") or field_reasons.get("seo") or (audit_fields.get("seo_title") or {}).get("issue") or "SEO title is within recommended length.",
    })

    # 4. Meta Description (editable)
    curr_seo_desc = current.get("seo_description", seo_curr.get("description") or "")
    prop_seo_desc = seo_prop.get("description")
    sections.append({
        "key": "seo_description",
        "label": "Meta Description",
        "category": "editable",
        "is_editable": True,
        "field_status": _status_for("seo_description", bool(prop_seo_desc), "seo_description"),
        "before": curr_seo_desc,
        "after": prop_seo_desc or "",
        "reason": field_reasons.get("seo_description") or field_reasons.get("seo") or (audit_fields.get("seo_description") or {}).get("issue") or "Meta description is within recommended length.",
    })

    # 5. Product Media Proposal
    # A generated media proposal is editable only when it contains a
    # generated image URL. Prompt-only output remains recommendation-only.
    current_media = current.get("media")
    if not isinstance(current_media, dict):
        current_media = {
            "url": featured.get("url") if isinstance(featured, dict) else "",
            "altText": featured.get("altText") if isinstance(featured, dict) else "",
        }
        if not current_media.get("url") and images:
            first_image = images[0] if isinstance(images[0], dict) else {}
            current_media = {
                "url": first_image.get("url") or "",
                "altText": first_image.get("altText") or "",
            }

    proposed_media = proposed.get("media")
    if not isinstance(proposed_media, dict):
        proposed_media = None

    media_before_after = (proposal.get("before_and_after") or {}).get("media") or {}
    media_prompt = (
        media_before_after.get("prompt")
        or proposal.get("generation_prompt")
        or proposal.get("prompt")
        or ""
    )
    media_is_editable = bool(proposed_media and proposed_media.get("url"))

    sections.append({
        "key": "media",
        "label": "Product Image",
        "category": "editable" if media_is_editable else "recommendation",
        "is_editable": media_is_editable,
        "field_status": (
            "needs_improvement" if media_is_editable
            else "recommended" if media_prompt
            else "no_change_required"
        ),
        "before": current_media,
        "after": proposed_media or (
            f"Image generation prompt: {media_prompt}" if media_prompt else ""
        ),
        "reason": (
            field_reasons.get("media")
            or "Review the generated image before approving a Shopify image change."
        ),
    })

    # 6. Product Images (recommendation-only)
    sections.append({
        "key": "images",
        "label": "Product Images",
        "category": "recommendation",
        "is_editable": False,
        "field_status": "recommended" if not has_image else "no_change_required",
        "before": f"{len(images)} image(s)" if has_image else "No images",
        "after": "",
        "reason": "Upload at least one high-resolution product image in Shopify Admin." if not has_image else f"{len(images)} product image(s) present.",
    })

    # 6. Image Alt Text (editable when image_alt_text updates are proposed)
    prop_alt_items = proposed.get("image_alt_text")
    if isinstance(prop_alt_items, list) and prop_alt_items:
        before_alts = " | ".join(
            str(item.get("before_alt") or "No existing value in Shopify") for item in prop_alt_items if isinstance(item, dict)
        )
        after_alts = " | ".join(
            str(item.get("after_alt") or "") for item in prop_alt_items if isinstance(item, dict)
        )
        sections.append({
            "key": "image_alt_text",
            "label": "Product Image Alt Text",
            "category": "editable",
            "is_editable": True,
            "field_status": "needs_improvement",
            "before": before_alts,
            "after": after_alts,
            "image_items": prop_alt_items,
            "reason": field_reasons.get("image_alt_text")
            or f"Generated descriptive, SEO-friendly alt text for {len(prop_alt_items)} product image(s).",
        })
    else:
        existing_alt_items = []
        for idx, img in enumerate(images or ([] if not featured else [featured]), start=1):
            if not isinstance(img, dict):
                continue
            existing_alt_items.append({
                "media_id": str(img.get("id") or "").strip(),
                "image_url": str(img.get("url") or "").strip(),
                "before_alt": str(img.get("altText") or "").strip(),
                "after_alt": str(img.get("altText") or "").strip(),
            })
        alt_summary = " | ".join(
            (item["before_alt"] or "No existing value in Shopify") for item in existing_alt_items
        ) if existing_alt_items else "No images"
        sections.append({
            "key": "image_alt_text",
            "label": "Product Image Alt Text",
            "category": "recommendation",
            "is_editable": False,
            "field_status": "recommended" if (has_image and missing_alt > 0) else ("requires_additional_information" if not has_image else "no_change_required"),
            "before": alt_summary if has_image else "No images",
            "after": alt_summary if (has_image and missing_alt == 0) else "",
            "image_items": existing_alt_items,
            "reason": f"Add descriptive alt text to {missing_alt} image(s) for accessibility and image SEO." if missing_alt else ("Upload product images first before adding alt text." if not has_image else "All image alt texts are populated."),
        })

    # 7. Product Tags (editable)
    curr_tags = current.get("tags", product.get("tags") or [])
    prop_tags = proposed.get("tags")
    sections.append({
        "key": "tags",
        "label": "Product Tags",
        "category": "editable",
        "is_editable": True,
        "field_status": _status_for("tags", bool(prop_tags), "tags"),
        "before": curr_tags,
        "after": prop_tags or [],
        "reason": field_reasons.get("tags") or (audit_fields.get("tags") or {}).get("issue") or "Product tags are configured.",
    })

    # 8. Product Organization (Product Type / Category / Vendor)
    curr_type = current.get("productType", product.get("productType") or "")
    prop_type = proposed.get("productType")
    vendor = product.get("vendor") or ""
    cat_name = ((product.get("category") or {}).get("fullName") if isinstance(product.get("category"), dict) else "") or ""
    org_summary = " | ".join(p for p in [f"Type: {curr_type}" if curr_type else "", f"Vendor: {vendor}" if vendor else "", f"Category: {cat_name}" if cat_name else ""] if p) or "Incomplete organization metadata"
    org_issue = (audit_fields.get("product_type") or {}).get("issue") or (audit_fields.get("category") or {}).get("issue")
    sections.append({
        "key": "productType",
        "label": "Product Organization",
        "category": "editable" if prop_type else "recommendation",
        "is_editable": bool(prop_type),
        "field_status": "needs_improvement" if prop_type else ("recommended" if org_issue else "no_change_required"),
        "before": org_summary,
        "after": prop_type or "",
        "reason": field_reasons.get("productType") or org_issue or "Product type, vendor, and category are set.",
    })

    # 9. Price (actual Shopify variant prices + currency; editable only when price updates are proposed)
    price_range = product.get("priceRangeV2") if isinstance(product.get("priceRangeV2"), dict) else {}
    min_price_obj = price_range.get("minVariantPrice") if isinstance(price_range.get("minVariantPrice"), dict) else {}
    currency_code = str(
        current.get("currency")
        or min_price_obj.get("currencyCode")
        or ""
    ).strip()

    def _fmt_variant_price(val: Any, curr: str) -> str:
        if val is None or str(val).strip() == "":
            return "Not set"
        try:
            num_str = f"{float(str(val).strip()):.2f}"
        except (TypeError, ValueError):
            num_str = str(val).strip()
        return f"{num_str} {curr}".strip() if curr else num_str

    variant_price_parts = []
    for v in variants:
        if not isinstance(v, dict):
            continue
        v_price = _fmt_variant_price(v.get("price"), currency_code)
        v_title = str(v.get("title") or "").strip()
        if len(variants) > 1 and v_title and v_title.lower() != "default title":
            variant_price_parts.append(f"{v_title}: {v_price}")
        else:
            variant_price_parts.append(v_price)

    before_price_display = (
        current.get("price")
        or (" | ".join(variant_price_parts) if variant_price_parts else "Not set")
    )
    prop_price = proposed.get("price")
    price_issue = (audit_fields.get("price") or {}).get("issue")

    if prop_price is not None:
        if isinstance(prop_price, dict):
            p_variants = prop_price.get("variants") or []
            p_curr = str(prop_price.get("currency") or currency_code or "").strip()
            after_price_display = prop_price.get("display") or " | ".join(
                (
                    f"{v.get('title')}: {_fmt_variant_price(v.get('after_price', v.get('price')), v.get('currency') or p_curr)}"
                    if len(p_variants) > 1 and v.get("title") and str(v.get("title")).lower() != "default title"
                    else _fmt_variant_price(v.get("after_price", v.get("price")), v.get("currency") or p_curr)
                )
                for v in p_variants
                if isinstance(v, dict)
            )
        elif isinstance(prop_price, list):
            after_price_display = " | ".join(
                (
                    f"{v.get('title')}: {_fmt_variant_price(v.get('after_price', v.get('price')), v.get('currency') or currency_code)}"
                    if len(prop_price) > 1 and v.get("title") and str(v.get("title")).lower() != "default title"
                    else _fmt_variant_price(v.get("after_price", v.get("price")), v.get("currency") or currency_code)
                )
                for v in prop_price
                if isinstance(v, dict)
            )
        else:
            after_price_display = _fmt_variant_price(prop_price, currency_code)

        sections.append({
            "key": "price",
            "label": "Product Price",
            "category": "editable",
            "is_editable": True,
            "field_status": "needs_improvement",
            "before": before_price_display,
            "after": after_price_display,
            "reason": field_reasons.get("price") or "Recommended variant price adjustment.",
        })
    else:
        sections.append({
            "key": "price",
            "label": "Product Price",
            "category": "read_only",
            "is_editable": False,
            "field_status": "recommended" if price_issue else "no_change_required",
            "before": before_price_display,
            "after": before_price_display if before_price_display != "Not set" else "",
            "reason": price_issue or "No changes recommended. Product pricing matches current Shopify variant pricing.",
        })

    sku_updates = proposed.get("sku")
    sku_issue = (audit_fields.get("sku") or {}).get("issue")
    if isinstance(sku_updates, list) and sku_updates:
        sections.append({
            "key": "sku",
            "label": "Variant SKU",
            "category": "editable",
            "is_editable": True,
            "field_status": "needs_improvement",
            "before": " | ".join(
                f"{item.get('variant_title') or 'Variant'}: {item.get('before_sku') or 'Empty SKU'}"
                for item in sku_updates if isinstance(item, dict)
            ),
            "after": " | ".join(
                f"{item.get('variant_title') or 'Variant'}: {item.get('after_sku') or ''}"
                for item in sku_updates if isinstance(item, dict)
            ),
            "variant_items": sku_updates,
            "reason": field_reasons.get("sku") or sku_issue or "Review the proposed unique variant SKU.",
        })
    else:
        sku_values = [
            f"{variant.get('title') or 'Variant'}: {str(variant.get('sku') or '').strip() or 'Empty SKU'}"
            for variant in variants if isinstance(variant, dict)
        ]
        sections.append({
            "key": "sku",
            "label": "Variant SKU",
            "category": "recommendation",
            "is_editable": False,
            "field_status": "recommended" if sku_issue else "no_change_required",
            "before": " | ".join(sku_values) or "No variants",
            "after": "",
            "reason": field_reasons.get("sku") or sku_issue or "Variant SKUs are present and unique.",
        })

    weight_updates = proposed.get("weight")
    weight_issue = (audit_fields.get("weight") or {}).get("issue")
    weight_values = []
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        weight = (
            ((variant.get("inventoryItem") or {}).get("measurement") or {})
            .get("weight")
        )
        if isinstance(weight, dict) and weight.get("value") is not None:
            weight_display = (
                f"{weight.get('value')} {str(weight.get('unit') or '').lower()}"
            ).strip()
        else:
            weight_display = "Not set"
        weight_values.append(
            f"{variant.get('title') or 'Variant'}: {weight_display}"
        )
    if isinstance(weight_updates, list) and weight_updates:
        sections.append({
            "key": "weight",
            "label": "Variant Weight",
            "category": "editable",
            "is_editable": True,
            "field_status": "needs_improvement",
            "before": " | ".join(
                f"{item.get('variant_title') or 'Variant'}: {item.get('before_display') or 'Not set'}"
                for item in weight_updates if isinstance(item, dict)
            ),
            "after": " | ".join(
                f"{item.get('variant_title') or 'Variant'}: {item.get('merchant_value') or item.get('after_display') or ''}"
                for item in weight_updates if isinstance(item, dict)
            ),
            "variant_items": weight_updates,
            "reason": field_reasons.get("weight") or "Merchant-provided measured weight; review before approving.",
        })
    else:
        awaiting_weight = any(
            "weight" in str(item).casefold()
            for item in (proposal.get("missing_information") or [])
        )
        sections.append({
            "key": "weight",
            "label": "Variant Weight",
            "category": "recommendation",
            "is_editable": False,
            "field_status": (
                "requires_additional_information"
                if awaiting_weight
                else "recommended" if weight_issue else "no_change_required"
            ),
            "before": " | ".join(weight_values) or "No variants",
            "after": "",
            "reason": field_reasons.get("weight")
            or (
                "Provide the actual measured weight and a Shopify-supported unit in chat. Weight is never estimated."
                if awaiting_weight
                else weight_issue or "Variant weights are valid."
            ),
        })

    # 10. Inventory & Variants
    if total_inv is not None:
        inv_warn = total_inv <= 5
        sections.append({
            "key": "inventory",
            "label": "Inventory",
            "category": "read_only",
            "is_editable": False,
            "field_status": "unsupported",
            "before": f"{total_inv} unit(s) available",
            "after": "",
            "reason": "Low inventory warning — restock in Shopify Admin. Inventory cannot be modified by quality proposals." if inv_warn else "Inventory levels are healthy (read-only).",
        })

    if variants:
        variant_labels = [
            str(v.get("title") or "Default Title")
            for v in variants[:5]
            if isinstance(v, dict)
        ]
        sections.append({
            "key": "variants",
            "label": "Product Variants",
            "category": "read_only",
            "is_editable": False,
            "field_status": "unsupported",
            "before": f"{len(variants)} variant(s): " + ", ".join(variant_labels),
            "after": "",
            "reason": "Variant configuration is read-only. SKU and measured weight corrections are handled separately.",
        })

    requested_fields = set(proposal.get("target_fields") or [])
    improvement_type = str(proposal.get("improvement_type") or "").lower()
    scoped_fields = {
        "tags": {"tags"},
        "title": {"title"},
        "description": {"descriptionHtml"},
        "seo_title": {"seo_title"},
        "seo_description": {"seo_description"},
        "seo": {"seo_title", "seo_description"},
        "description_and_seo": {"descriptionHtml", "seo_title", "seo_description"},
        "tags_and_type": {"tags", "productType"},
        "image_alt_text": {"image_alt_text", "images"},
        "product_quality": {"image_alt_text", "sku", "weight"},
        "combined": {"title", "descriptionHtml", "seo_title", "seo_description", "tags", "productType", "images", "image_alt_text", "price", "sku", "weight"},
        "image": {"media", "images", "image_alt_text"},
        "price": {"price"},
    }
    if requested_fields:
        visible_fields = set(requested_fields)
        if "seo" in visible_fields:
            visible_fields.update({"seo_title", "seo_description"})
        if "media" in visible_fields:
            visible_fields.update({"media", "images", "image_alt_text"})
    else:
        visible_fields = scoped_fields.get(improvement_type, set())

    if visible_fields:
        return [section for section in sections if section["key"] in visible_fields]
    return sections


class ProposalPreparationError(Exception):
    """Proposal error carrying the research/evidence already collected."""

    def __init__(self, message, *, research=None, evidence=None, product_title=None):
        super().__init__(message)
        self.research = research if isinstance(research, dict) else {}
        self.evidence = evidence if isinstance(evidence, dict) else {}
        self.product_title = product_title


async def create_description_proposal(
    product_id: str,
    *,
    shopify_client,
    proposal_collection,
    settings,
    build_verified_product_facts,
    research_product,
    validate_research_evidence,
    prepare_description_proposal,
    application_id: str | None = None,
    shop_domain: str | None = None,
    improvement_type: str | None = None,
    target_fields: list[str] | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """
    Research the exact Shopify product, validate available evidence,
    then prepare a proposal using only Shopify facts and accepted evidence.
    A research fallback is allowed, but it cannot contribute externally
    verified claims because the evidence validator rejects source-free reports.
    """
    product = await shopify_client.get_product_by_id(product_id)
    product_facts = build_verified_product_facts(product)

    research = {}
    evidence = {}
    try:
        research = await research_product(product_facts)
    except Exception as exc:
        research = {
            "research_status": "failed",
            "error_type": type(exc).__name__,
        }
        evidence = {
            "validation_status": "unavailable",
            "product_identity_match": False,
            "verified_facts": [],
            "uncertain_facts": [],
            "missing_information": [
                "External research was unavailable; use existing Shopify facts or provide more product details."
            ],
            "conflicts": [],
        }
    else:
        if not isinstance(research, dict):
            research = {
                "research_status": "invalid_response",
                "error_type": "InvalidResearchResponse",
            }
        try:
            evidence = await validate_research_evidence(
                product_facts=product_facts,
                research=research,
            )
        except Exception as exc:
            evidence = {
                "validation_status": "unavailable",
                "product_identity_match": False,
                "verified_facts": [],
                "uncertain_facts": [],
                "missing_information": [
                    "Research evidence could not be validated; no external claims will be used."
                ],
                "conflicts": [],
                "validation_error_type": type(exc).__name__,
            }
        if not isinstance(evidence, dict):
            evidence = {
                "validation_status": "unavailable",
                "product_identity_match": False,
                "verified_facts": [],
                "uncertain_facts": [],
                "missing_information": [
                    "Research returned an invalid evidence assessment; no external claims will be used."
                ],
                "conflicts": [],
            }

    has_verified_claims = bool(
        isinstance(evidence, dict)
        and evidence.get("validation_status") == "review_required"
        and evidence.get("product_identity_match") is True
        and evidence.get("verified_facts")
    )

    effective_evidence = evidence
    if not has_verified_claims:
        # Fall back gracefully to verified Shopify facts if external research yielded no verified claims
        effective_evidence = {
            "validation_status": "shopify_data_only",
            "product_identity_match": True,
            "verified_facts": [],
            "uncertain_facts": [],
            "missing_information": [
                *(evidence.get("missing_information") or []),
                "External research was unavailable or produced insufficient sources. Draft prepared using verified Shopify product data only.",
                "Additional product details (e.g. care instructions, dimensions, or materials) can be provided by the merchant to enrich this proposal.",
            ],
            "conflicts": [],
        }

    try:
        try:
            proposal = await prepare_description_proposal(
                product,
                evidence=effective_evidence,
                improvement_type=improvement_type,
                target_fields=target_fields,
                message=message,
            )
        except TypeError:
            proposal = await prepare_description_proposal(
                product,
                evidence=effective_evidence,
            )
    except ValueError as exc:
        seo = product.get("seo") or {}
        featured = product.get("featuredImage") or {}
        audit = audit_product(product)
        missing_notes = [
            *(effective_evidence.get("missing_information") or []),
            str(exc),
        ]
        return {
            "product_id": product["id"],
            "product_handle": product.get("handle") or "",
            "product_title": product.get("title"),
            "approval_status": "needs_information",
            "lifecycle_status": "needs_information",
            "improvement_type": improvement_type or "general",
            "target_fields": target_fields or [],
            "current_values": {
                "title": product.get("title") or "",
                "descriptionHtml": product.get("descriptionHtml") or "",
                "productType": product.get("productType") or "",
                "tags": product.get("tags") or [],
                "seo_title": seo.get("title") or "",
                "seo_description": seo.get("description") or "",
                "media": {
                    "url": featured.get("url") or "",
                    "altText": featured.get("altText") or "",
                },
            },
            "proposed_updates": {},
            "before_and_after": {},
            "missing_information": missing_notes,
            "explanations": [
                "No unsupported Shopify facts or unverified marketing claims were generated."
            ],
            "research_status": research.get("research_status", "failed" if research.get("error_type") else "completed"),
            "evidence_status": "shopify_data_only",
            "evidence": effective_evidence,
            "research": research,
            "audit": audit,
            "proposal_id": None,
        }

    proposal["research"] = research
    proposal["evidence"] = effective_evidence
    proposal["research_status"] = research.get(
        "research_status",
        "failed" if research.get("error_type") else "completed",
    )
    proposal["evidence_status"] = effective_evidence.get("validation_status")

    if not proposal.get("proposed_updates"):
        proposal["proposal_id"] = None
        if proposal.get("is_already_good"):
            proposal["approval_status"] = "already_good"
            proposal["lifecycle_status"] = "completed"
            proposal["verification_status"] = "not_required"
        else:
            proposal["approval_status"] = "needs_information"
            proposal["lifecycle_status"] = "needs_information"
            proposal["verification_status"] = "awaiting_information"
        return proposal

    resolved_store = (
        normalize_shop_domain(shop_domain)
        if shop_domain
        else (getattr(shopify_client, "shop_domain", None) or settings.SHOPIFY_STORE_DOMAIN)
    )

    # Check for existing pending proposal with identical proposed updates to prevent duplicates
    existing_pending = proposal_collection.find_one({
        "product_id": product["id"],
        "store": resolved_store,
        "approval_status": "pending",
    })
    if existing_pending and existing_pending.get("proposed_updates") == proposal.get("proposed_updates"):
        proposal["proposal_id"] = str(existing_pending["_id"])
        proposal["approval_status"] = "pending"
        proposal["lifecycle_status"] = "pending"
        proposal["verification_status"] = "pending"
        return proposal
    saved_proposal = {
        **proposal,
        "store": resolved_store,
        "application_id": application_id,
        "product_id": product["id"],
        "approval_status": proposal.get("approval_status", "pending"),
        "lifecycle_status": proposal.get("lifecycle_status", "pending"),
        "proposal_version": 1,
    }
    result = proposal_collection.insert_one(saved_proposal)
    proposal["proposal_id"] = str(result.inserted_id)
    return proposal


async def create_shopify_facts_proposal(
    product_id: str,
    *,
    shopify_client,
    proposal_collection,
    settings,
    prepare_description_proposal,
    task_id: str | None = None,
    conversation_id: str | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
    improvement_type: str | None = None,
    target_fields: list[str] | None = None,
    message: str | None = None,
    product_data: dict | None = None,
) -> dict[str, Any]:
    """Prepare safe metadata-only changes, grounding keyword fields in research."""
    # Reuse freshly retrieved product data within the same request only if it is a complete product record
    product = None
    if (
        isinstance(product_data, dict)
        and product_data.get("id")
        and "descriptionHtml" in product_data
        and "tags" in product_data
        and "seo" in product_data
    ):
        data_id = str(product_data.get("id")).rstrip("/").split("/")[-1]
        req_id = str(product_id).rstrip("/").split("/")[-1]
        if data_id == req_id:
            product = product_data

    if not product:
        product = await shopify_client.get_product_by_id(product_id)
    audit = audit_product(product)
    resolved_store = (
        normalize_shop_domain(shop_domain)
        if shop_domain
        else (getattr(shopify_client, "shop_domain", None) or settings.SHOPIFY_STORE_DOMAIN)
    )
    evidence = {
        "validation_status": "shopify_data_only",
        "product_identity_match": True,
        "verified_facts": [],
        "uncertain_facts": [],
        "missing_information": [],
        "conflicts": [],
    }
    research = {"research_status": "not_requested", "sources": []}
    research_source_indicator = "Shopify Product Facts"
    requested_fields = set(target_fields or [])
    if improvement_type in {
        "tags",
        "title",
        "seo",
        "seo_title",
        "seo_description",
        "description",
        "description_and_seo",
    } or requested_fields.intersection(
        {"tags", "title", "seo", "seo_title", "seo_description", "descriptionHtml"}
    ):
        try:
            from app.agent.research_service import (
                has_validated_external_research,
                research_product_evidence,
            )

            research_result = await research_product_evidence(
                product_id,
                shopify_client,
                shop_domain=shop_domain or resolved_store,
                application_id=application_id,
            )
            research = research_result.get("research") or {
                "research_status": "invalid_response",
                "sources": [],
            }
            if has_validated_external_research(research, research_result.get("evidence")):
                evidence = research_result["evidence"]
                research_source_indicator = research_result.get(
                    "research_source_indicator",
                    "Fresh Live Research",
                )
            else:
                research_source_indicator = "Shopify Product Facts"
        except Exception as exc:
            research = {
                "research_status": "failed",
                "research_timestamp": datetime.now(timezone.utc).isoformat(),
                "sources": [],
                "research_error_type": type(exc).__name__,
            }
            evidence["missing_information"] = [
                "External keyword research was unavailable; recommendations use verified Shopify product facts only."
            ]

    store_profile = None
    active_rules = None
    relevant_memories = None
    if application_id and resolved_store:
        try:
            from app.integrations.merchant_context import resolve_merchant_context
            ctx = resolve_merchant_context(
                application_id=application_id,
                shop_domain=resolved_store,
                query_text=message or product.get("title") or "",
            )
            store_profile = ctx.get("store_profile")
            active_rules = ctx.get("active_rules")
            relevant_memories = ctx.get("relevant_memories")
        except Exception:
            pass

    try:
        proposal = await prepare_description_proposal(
            product,
            evidence=evidence,
            research=research,
            store_profile=store_profile,
            active_rules=active_rules,
            relevant_memories=relevant_memories,
            improvement_type=improvement_type,
            target_fields=target_fields,
            message=message,
        )
    except TypeError:
        # Backward compatibility if prepare_description_proposal was monkeypatched with old signature
        proposal = await prepare_description_proposal(
            product,
            evidence=evidence,
        )
    except ValueError as exc:
        seo = product.get("seo") or {}
        featured = product.get("featuredImage") or {}
        return {
            "product_id": product["id"],
            "product_title": product.get("title"),
            "approval_status": "needs_information",
            "improvement_type": improvement_type or "general",
            "target_fields": target_fields or [],
            "current_values": {
                "title": product.get("title") or "",
                "descriptionHtml": product.get("descriptionHtml") or "",
                "productType": product.get("productType") or "",
                "tags": product.get("tags") or [],
                "seo_title": seo.get("title") or "",
                "seo_description": seo.get("description") or "",
                "media": {
                    "url": featured.get("url") or "",
                    "altText": featured.get("altText") or "",
                },
            },
            "proposed_updates": {},
            "missing_information": [str(exc)],
            "explanations": [
                "No external research was performed. No unsupported Shopify facts were generated."
            ],
            "research_status": "not_requested",
            "evidence_status": "shopify_data_only",
            "evidence": evidence,
            "audit": audit,
        }

    proposal["product_handle"] = product.get("handle") or ""
    requested_fields = set(target_fields or proposal.get("target_fields") or [])
    proposed_updates = proposal.setdefault("proposed_updates", {})
    current_values = proposal.setdefault("current_values", {})
    field_reasons = proposal.setdefault("field_reasons", {})
    missing_information = list(proposal.get("missing_information") or [])
    variants = (product.get("variants") or {}).get("nodes") or []
    current_values["sku"] = [
        {
            "variant_id": _variant_id(variant.get("id")),
            "variant_title": _variant_label(variant),
            "sku": str(variant.get("sku") or "").strip(),
        }
        for variant in variants if isinstance(variant, dict)
    ]
    current_values["weight"] = [
        {
            "variant_id": _variant_id(variant.get("id")),
            "variant_title": _variant_label(variant),
            "weight": (
                ((variant.get("inventoryItem") or {}).get("measurement") or {})
                .get("weight")
            ),
        }
        for variant in variants if isinstance(variant, dict)
    ]

    if "sku" in requested_fields:
        sku_updates, sku_style = await _build_sku_updates(product, shopify_client)
        if sku_updates:
            for item in sku_updates:
                item["product_id"] = product.get("id")
                item["product_handle"] = product.get("handle") or ""
            proposed_updates["sku"] = sku_updates
            field_reasons["sku"] = sku_style
        elif not (audit.get("fields") and any(
            field.get("field") == "sku" and field.get("status") == "issue"
            for field in audit.get("fields", [])
        )):
            field_reasons["sku"] = "Existing SKUs are present and unique; no SKU was changed."

    if "weight" in requested_fields:
        measured_weight = parse_merchant_weight(message or "")
        if measured_weight is None:
            missing_information.append(
                "Provide the actual measured variant weight and unit (g, kg, oz, or lb)."
            )
            field_reasons["weight"] = (
                "Awaiting the merchant's actual measured weight and unit. "
                "No AI estimate or volume-to-weight conversion was used."
            )
        elif measured_weight.get("error"):
            missing_information.append(measured_weight["error"])
            field_reasons["weight"] = (
                measured_weight["error"]
                + " Enter the actual measured weight in g, kg, oz, or lb."
            )
        else:
            selected_variants = _select_weight_variants(variants, message or "")
            if not selected_variants:
                missing_information.append(
                    "Specify which variant was measured, then provide its actual weight and unit."
                )
                field_reasons["weight"] = (
                    "This product has multiple variants. Identify the measured variant; "
                    "no weight was assigned to an ambiguous variant."
                )
            else:
                weight_updates = []
                for variant in selected_variants:
                    old_weight = (
                        ((variant.get("inventoryItem") or {}).get("measurement") or {})
                        .get("weight")
                    )
                    before_display = (
                        f"{old_weight.get('value')} {str(old_weight.get('unit') or '').lower()}"
                        if isinstance(old_weight, dict) and old_weight.get("value") is not None
                        else "Not set"
                    )
                    weight_updates.append({
                        "variant_id": _variant_id(variant.get("id")),
                        "variant_title": _variant_label(variant),
                        "before_weight": old_weight,
                        "before_display": before_display,
                        "after_weight": {
                            "value": measured_weight["value"],
                            "unit": measured_weight["unit"],
                        },
                        "merchant_value": measured_weight["display"],
                        "after_display": measured_weight["display"],
                        "product_id": product.get("id"),
                        "product_handle": product.get("handle") or "",
                        "approval_status": "pending",
                        "verification_status": "pending",
                    })
                proposed_updates["weight"] = weight_updates
                field_reasons["weight"] = (
                    "Weight supplied and measured by the merchant; no unit conversion or estimate was made."
                )

    for update_field in ("image_alt_text",):
        alt_items = proposed_updates.get(update_field)
        if isinstance(alt_items, list):
            for item in alt_items:
                if isinstance(item, dict):
                    item.update({
                        "product_id": product.get("id"),
                        "product_handle": product.get("handle") or "",
                        "approval_status": "pending",
                        "verification_status": "pending",
                    })

    proposal["current_values"] = current_values
    proposal["proposed_updates"] = proposed_updates
    proposal["field_reasons"] = field_reasons
    proposal["missing_information"] = list(dict.fromkeys(missing_information))
    for field in ("sku", "weight", "image_alt_text"):
        proposed = proposed_updates.get(field)
        if isinstance(proposed, list) and proposed:
            proposal.setdefault("before_and_after", {})[field] = {
                "before": [
                    item.get("before_sku", item.get("before_display", item.get("before_alt", "")))
                    for item in proposed if isinstance(item, dict)
                ],
                "after": [
                    item.get("after_sku", item.get("merchant_value", item.get("after_alt", "")))
                    for item in proposed if isinstance(item, dict)
                ],
            }

    proposal["research"] = {"research_status": "not_requested", "sources": []}
    if research.get("research_status") != "not_requested":
        proposal["research"] = research
    proposal["audit"] = audit
    proposal["field_assessments"] = build_proposal_field_assessments(product, audit, proposal)
    proposal["required_scopes"] = list(REGISTERED_PROPOSAL_SCOPES)
    if "image_alt_text" in (proposal.get("proposed_updates") or {}):
        proposal["required_scopes"].append("write_files")
    proposal["research_status"] = research.get("research_status", "not_requested")
    proposal["research_source_indicator"] = research_source_indicator
    proposal["evidence_status"] = evidence.get("validation_status", "shopify_data_only")
    proposal["evidence"] = {**evidence, **proposal.get("evidence", {})}
    proposal["evidence"]["validation_status"] = "shopify_data_only"

    if not proposal.get("proposed_updates"):
        proposal["proposal_id"] = None
        if proposal.get("is_already_good"):
            proposal["approval_status"] = "already_good"
            proposal["lifecycle_status"] = "completed"
            proposal["verification_status"] = "not_required"
        else:
            proposal["approval_status"] = "needs_information"
            proposal["lifecycle_status"] = "needs_information"
            proposal["verification_status"] = "awaiting_information"
        return proposal

    # Prevent duplicate pending proposals for same product, store & improvement type
    prod_id_str = str(product["id"])
    prod_num = prod_id_str.rstrip("/").split("/")[-1]
    prod_gid = f"gid://shopify/Product/{prod_num}"
    effective_imp_type = improvement_type or proposal.get("improvement_type") or "general"

    dup_filter = {
        "product_id": product["id"],
        "store": resolved_store,
        "application_id": application_id,
        "approval_status": "pending",
    }
    if effective_imp_type and effective_imp_type != "general":
        dup_filter["improvement_type"] = {"$in": [effective_imp_type, "general", None]}

    is_force_regen = bool(
        message and re.search(r"\b(regenerate|redo|force|rewrite)\b", message, re.IGNORECASE)
    )
    existing_pending = proposal_collection.find_one(dup_filter)
    if existing_pending is None and len({prod_id_str, prod_num, prod_gid}) > 1:
        existing_pending = proposal_collection.find_one({
            **dup_filter,
            "product_id": {"$in": list({prod_id_str, prod_num, prod_gid})},
        })
    quality_fields = {"image_alt_text", "sku", "weight"}
    existing_updates = (
        existing_pending.get("proposed_updates") or {}
        if isinstance(existing_pending, dict)
        else {}
    )
    new_updates = proposal.get("proposed_updates") or {}
    if (
        existing_pending
        and effective_imp_type == "product_quality"
        and set(existing_updates).issubset(quality_fields)
        and set(new_updates).issubset(quality_fields)
    ):
        merged_updates = deepcopy(existing_updates)
        merged_updates.update(deepcopy(new_updates))
        merged_current = deepcopy(existing_pending.get("current_values") or {})
        merged_current.update(deepcopy(proposal.get("current_values") or {}))
        merged_before_after = deepcopy(existing_pending.get("before_and_after") or {})
        merged_before_after.update(deepcopy(proposal.get("before_and_after") or {}))
        merged_reasons = deepcopy(existing_pending.get("field_reasons") or {})
        merged_reasons.update(deepcopy(proposal.get("field_reasons") or {}))
        proposal.update({
            "proposed_updates": merged_updates,
            "current_values": merged_current,
            "before_and_after": merged_before_after,
            "field_reasons": merged_reasons,
            "target_fields": sorted(merged_updates),
            "product_id": product["id"],
            "product_handle": product.get("handle") or "",
            "approval_status": "pending",
            "lifecycle_status": "pending",
            "verification_status": "pending",
            "proposal_id": str(existing_pending["_id"]),
            "field_assessments": build_proposal_field_assessments(
                product, audit, proposal
            ),
        })
        if task_id:
            proposal["task_id"] = task_id
        if conversation_id:
            proposal["conversation_id"] = conversation_id
        update_fields = {
            "proposed_updates": merged_updates,
            "current_values": merged_current,
            "before_and_after": merged_before_after,
            "field_reasons": merged_reasons,
            "field_assessments": proposal["field_assessments"],
            "target_fields": proposal["target_fields"],
            "audit": audit,
            "missing_information": proposal.get("missing_information") or [],
            "approval_status": "pending",
            "lifecycle_status": "pending",
            "verification_status": "pending",
            "updated_at": datetime.now(timezone.utc),
        }
        if task_id:
            update_fields["task_id"] = task_id
        if conversation_id:
            update_fields["conversation_id"] = conversation_id
        saved = proposal_collection.update_one(
            {
                "_id": existing_pending["_id"],
                "approval_status": "pending",
                "proposed_updates": existing_updates,
            },
            {"$set": update_fields},
        )
        if getattr(saved, "matched_count", 1) == 0:
            raise RuntimeError(
                "The pending product-quality proposal changed while adding the merchant's weight. "
                "Refresh it before review; no Shopify mutation was sent."
            )
        return proposal

    requested_scope_fields = set((proposal.get("proposed_updates") or {}).keys())
    existing_scope_fields = set(
        (existing_pending.get("proposed_updates") or {}).keys()
    ) if existing_pending else set()

    # Never reuse a pending proposal whose actual changes cover different fields.
    # A tags-only request must not inherit an older description/SEO proposal.
    if existing_pending and (
        existing_scope_fields == requested_scope_fields
        and (
            existing_pending.get("proposed_updates") == proposal.get("proposed_updates")
            or is_force_regen
        )
    ):
        proposal_id_str = str(existing_pending["_id"])
        persisted_updates = (
            deepcopy(proposal.get("proposed_updates") or {})
            if is_force_regen
            else deepcopy(existing_pending.get("proposed_updates") or {})
        )

        # Keep the persisted proposal and returned UI payload synchronized.
        proposal["proposed_updates"] = persisted_updates
        proposal["target_fields"] = sorted(persisted_updates)
        proposal["before_and_after"] = deepcopy(
            proposal.get("before_and_after")
            or existing_pending.get("before_and_after")
            or {}
        )
        proposal["current_values"] = deepcopy(
            proposal.get("current_values")
            or existing_pending.get("current_values")
            or {}
        )

        update_fields = {
            "approval_status": "pending",
            "lifecycle_status": "pending",
            "current_values": proposal["current_values"],
            "proposed_updates": persisted_updates,
            "before_and_after": proposal["before_and_after"],
            "target_fields": proposal["target_fields"],
            "field_assessments": proposal.get(
                "field_assessments",
                existing_pending.get("field_assessments", {}),
            ),
            "field_reasons": proposal.get(
                "field_reasons",
                existing_pending.get("field_reasons", {}),
            ),
            "audit": proposal.get("audit", existing_pending.get("audit", {})),
            "updated_at": datetime.now(timezone.utc),
        }
        if task_id:
            update_fields["task_id"] = task_id
        if conversation_id:
            update_fields["conversation_id"] = conversation_id

        saved = proposal_collection.update_one(
            {
                "_id": existing_pending["_id"],
                "application_id": application_id,
                "approval_status": "pending",
                "proposed_updates": existing_pending.get("proposed_updates") or {},
            },
            {"$set": update_fields},
        )
        matched = getattr(saved, 'matched_count', None)
        if isinstance(matched, int) and matched == 0:
            raise RuntimeError(
                "The pending proposal changed while it was being refreshed. "
                "Refresh the proposal before reviewing it; no Shopify mutation was sent."
            )

        proposal["proposal_id"] = proposal_id_str
        proposal["approval_status"] = "pending"
        proposal["lifecycle_status"] = "pending"
        proposal["task_id"] = task_id or existing_pending.get("task_id")
        proposal["conversation_id"] = conversation_id or existing_pending.get("conversation_id")
        return proposal

    proposal["store"] = resolved_store
    proposal["application_id"] = application_id
    proposal["product_id"] = product["id"]
    proposal["improvement_type"] = improvement_type or proposal.get("improvement_type") or "general"
    proposal["target_fields"] = sorted(
        (proposal.get("proposed_updates") or {}).keys()
    )
    proposal["approval_status"] = "pending"
    proposal["lifecycle_status"] = "pending"
    proposal["proposal_version"] = 1
    proposal["task_id"] = task_id
    proposal["conversation_id"] = conversation_id
    result = proposal_collection.insert_one(proposal)
    proposal["proposal_id"] = str(result.inserted_id)
    return proposal
