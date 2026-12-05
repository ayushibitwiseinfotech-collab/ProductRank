
import html
import math
import re

from app.agent_guides.rules import is_meaningless_or_gibberish
from app.core.config import settings


def clean_text(value: str) -> str:
    if not value:
        return ""

    value = html.unescape(str(value))
    value = re.sub(r"<[^>]*>", " ", value)
    value = re.sub(r"[\s\u00a0\u200b]+", " ", value)

    return value.strip()


def valid_positive_number(value) -> bool:
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
        return math.isfinite(number) and number > 0
    except (ValueError, TypeError):
        return False


def audit_product(product: dict) -> dict:
    issues = []
    fields = []

    def add_field(
        name: str,
        value,
        problem: str | None,
        action: str,
        affected_count: int | None = None,
    ):
        item = {
            "field": name,
            "value": value,
            "status": "issue" if problem else "ok",
            "issue": problem,
            "action": action if problem else None,
        }

        if affected_count is not None:
            item["affected_count"] = affected_count

        fields.append(item)

        if problem:
            issues.append({
                "field": name,
                "issue": problem,
                "action": action,
            })

    title = (product.get("title") or "").strip()
    description = clean_text(product.get("descriptionHtml"))
    vendor = (product.get("vendor") or "").strip()
    product_type = (product.get("productType") or "").strip()
    tags = product.get("tags") or []
    category = product.get("category") or {}
    seo = product.get("seo") or {}
    images = (product.get("images") or {}).get("nodes", [])
    variants = (product.get("variants") or {}).get("nodes", [])
    metafields = (product.get("metafields") or {}).get("nodes", [])

    # 1. Title
    is_title_empty = not title or not title.strip()
    is_title_weak = (
        not is_title_empty
        and (len(title) < 3 or title.lower() in {"product", "untitled", "new product"})
    )
    title_status = "missing" if is_title_empty else ("weak" if is_title_weak else "ok")
    title_problem = None
    if is_title_empty:
        title_problem = "Title is missing."
    elif is_title_weak:
        title_problem = "Title is unclear or generic."

    add_field(
        "title",
        title,
        title_problem,
        "Generate an improved title suggestion.",
    )

    # 2. Description
    has_desc = bool(description and len(description.split()) > 0)
    word_count = len(description.split()) if has_desc else 0
    is_desc_gib, desc_gib_reason = is_meaningless_or_gibberish(description)

    generic_phrases = [
        "best quality",
        "premium quality",
        "good product",
        "high quality product",
        "best product",
    ]

    is_weak = (
        not has_desc
        or is_desc_gib
        or word_count < settings.MIN_DESCRIPTION_WORDS
        or any(
            phrase in description.lower()
            for phrase in generic_phrases
        )
    )

    desc_status = "missing" if not has_desc else ("weak" if is_weak else "ok")
    desc_missing = not has_desc

    desc_problem = None
    desc_action = None
    if not has_desc:
        desc_problem = "Description is missing."
        desc_action = "Generate a factual customer-facing description."
    elif is_desc_gib:
        desc_problem = f"Description contains meaningless or gibberish content ({desc_gib_reason})."
        desc_action = "Replace gibberish with a factual customer-facing description."
    elif is_weak:
        desc_problem = (
            f"Description is weak or brief ({word_count} words; "
            f"minimum {settings.MIN_DESCRIPTION_WORDS} recommended)."
        )
        desc_action = "Expand and improve the description using verified product facts."

    add_field(
        "description",
        {
            "text": description,
            "word_count": word_count,
        },
        desc_problem,
        desc_action,
    )

    # 3. Shopify category
    category_name = category.get("fullName")

    add_field(
        "category",
        category_name,
        "Product category is missing." if not category_name else None,
        "Suggest a suitable Shopify product category.",
    )

    # 4. Product type
    add_field(
        "product_type",
        product_type,
        "Product type is missing." if not product_type else None,
        "Suggest a product type using verified product information.",
    )

    # 5. Vendor
    add_field(
        "vendor",
        vendor,
        "Vendor is missing." if not vendor else None,
        "Ask the merchant to provide the actual brand or vendor.",
    )

    # 6. Tags
    tag_count = len(tags)

    add_field(
        "tags",
        tags,
        "No product tags found." if tag_count == 0 else None,
        "Generate relevant tags using verified product facts.",
    )

    # 7. Images
    has_featured = bool((product.get("featuredImage") or {}).get("url"))
    image_count = len(images)
    has_images = (image_count > 0) or has_featured
    images_missing = not has_images

    missing_alt = sum(
        1 for image in images
        if not (image.get("altText") or "").strip()
    )

    image_problem = None

    if not has_images:
        image_problem = "Product has no images."
    elif missing_alt:
        image_problem = f"{missing_alt} image(s) have no alt text."

    add_field(
        "images",
        {
            "image_count": image_count,
            "missing_alt_text": missing_alt,
        },
        image_problem,
        "Recommend image upload or suggest factual image alt text.",
    )

    # 8. Variants, SKU and barcode
    missing_sku = sum(
        1 for variant in variants
        if not (variant.get("sku") or "").strip()
    )
    sku_counts: dict[str, int] = {}
    for variant in variants:
        sku = str(variant.get("sku") or "").strip().casefold()
        if sku:
            sku_counts[sku] = sku_counts.get(sku, 0) + 1
    duplicate_sku_variants = sum(
        count for count in sku_counts.values() if count > 1
    )
    sku_issue_count = missing_sku + duplicate_sku_variants
    sku_problems = []
    if missing_sku:
        sku_problems.append(f"{missing_sku} variant(s) have no SKU")
    if duplicate_sku_variants:
        sku_problems.append(
            f"{duplicate_sku_variants} variant(s) have duplicate SKUs"
        )

    missing_barcode = sum(
        1 for variant in variants
        if not (variant.get("barcode") or "").strip()
    )

    add_field(
        "sku",
        None if not variants else [
            variant.get("sku") for variant in variants
        ],
        f"{'; '.join(sku_problems)}." if sku_problems else None,
        "Suggest unique SKUs and check the whole store for collisions.",
        sku_issue_count,
    )
    fields[-1]["missing_count"] = missing_sku
    fields[-1]["duplicate_count"] = duplicate_sku_variants

    # Barcode is retained as product data but is not treated as
    # a product health or readiness issue.
    add_field(
        "barcode",
        None if not variants else [
            variant.get("barcode") for variant in variants
        ],
        None,
        "Ask for genuine barcodes. Never invent them.",
    )

    # 9. Price and compare-at price
    invalid_prices = sum(
        1 for variant in variants
        if not valid_positive_number(variant.get("price"))
    )

    add_field(
        "price",
        [variant.get("price") for variant in variants],
        (
            f"{invalid_prices} variant(s) have a missing or invalid price."
            if invalid_prices else None
        ),
        "Ask the merchant to provide the correct selling price.",
        invalid_prices,
    )

    invalid_compare_prices = sum(
        1 for variant in variants
        if (
            variant.get("compareAtPrice") is not None
            and (
                not valid_positive_number(variant.get("compareAtPrice"))
                or float(variant["compareAtPrice"])
                <= float(variant.get("price") or 0)
            )
        )
    )

    add_field(
        "compare_at_price",
        [variant.get("compareAtPrice") for variant in variants],
        (
            f"{invalid_compare_prices} variant(s) have an invalid compare-at price."
            if invalid_compare_prices else None
        ),
        "Review compare-at prices only if the product has a genuine higher reference price.",
        invalid_compare_prices,
    )

    # 10. Inventory tracking
    untracked = sum(
        1 for variant in variants
        if not (
            (variant.get("inventoryItem") or {}).get("tracked") is True
        )
    )

    add_field(
        "inventory",
        [
            {
                "variant": variant.get("title"),
                "tracked": (
                    variant.get("inventoryItem") or {}
                ).get("tracked"),
                "quantity": variant.get("inventoryQuantity"),
            }
            for variant in variants
        ],
        (
            f"{untracked} variant(s) are not inventory tracked."
            if untracked else None
        ),
        "Review inventory tracking and stock availability.",
        untracked,
    )

    # 11. Weight
    missing_weight = 0

    for variant in variants:
        inventory_item = variant.get("inventoryItem") or {}
        measurement = inventory_item.get("measurement") or {}
        weight = measurement.get("weight") or {}

        if (
            not valid_positive_number(weight.get("value"))
            or str(weight.get("unit") or "").upper()
            not in {"GRAMS", "KILOGRAMS", "OUNCES", "POUNDS"}
        ):
            missing_weight += 1

    add_field(
        "weight",
        [
            (
                (variant.get("inventoryItem") or {})
                .get("measurement") or {}
            ).get("weight")
            for variant in variants
        ],
        (
            f"{missing_weight} variant(s) have no valid weight."
            if missing_weight else None
        ),
        "Ask the merchant for the actual product weight.",
        missing_weight,
    )

    # 12. Shipping
    physical_variants = [
        variant for variant in variants
        if variant.get("requiresShipping") is True
    ]

    add_field(
        "shipping",
        {
            "physical_variant_count": len(physical_variants),
            "shipping_required": bool(physical_variants),
        },
        None,
        "Review shipping configuration.",
    )

    # 13. Metafields
    metafield_count = len(metafields)

    add_field(
        "metafields",
        [
            {
                "namespace": item.get("namespace"),
                "key": item.get("key"),
                "value": item.get("value"),
            }
            for item in metafields
        ],
        (
            "No product metafields found."
            if metafield_count == 0 else None
        ),
        "Suggest relevant product attributes after identifying the product type.",
    )

    # 14. SEO title
    seo_title = (seo.get("title") or "").strip()
    is_seo_title_gib, seo_title_gib_reason = is_meaningless_or_gibberish(seo_title)
    seo_title_issue = None
    if not seo_title:
        seo_title_issue = "SEO title is missing."
    elif is_seo_title_gib:
        seo_title_issue = f"SEO title is meaningless or gibberish ({seo_title_gib_reason})."
    elif len(seo_title) < 15:
        seo_title_issue = f"SEO title is very short ({len(seo_title)} chars)."
    elif len(seo_title) > 75:
        seo_title_issue = f"SEO title is too long and may be truncated ({len(seo_title)} chars)."

    add_field(
        "seo_title",
        seo_title,
        seo_title_issue,
        "Generate an SEO title using verified product facts.",
    )

    # 15. SEO description
    seo_description = (seo.get("description") or "").strip()
    is_seo_desc_gib, seo_desc_gib_reason = is_meaningless_or_gibberish(seo_description)
    seo_desc_issue = None
    if not seo_description:
        seo_desc_issue = "SEO description is missing."
    elif is_seo_desc_gib:
        seo_desc_issue = f"SEO description is meaningless or gibberish ({seo_desc_gib_reason})."
    elif len(seo_description) < 50:
        seo_desc_issue = f"SEO description is very short ({len(seo_description)} chars)."
    elif len(seo_description) > 165:
        seo_desc_issue = f"SEO description is too long and may be truncated ({len(seo_description)} chars)."

    add_field(
        "seo_description",
        seo_description,
        seo_desc_issue,
        "Generate an SEO description using verified product facts.",
    )

    readiness_score = (
        round(
            100 * sum(field["status"] == "ok" for field in fields) / len(fields)
        )
        if fields
        else 0
    )

    featured_img = product.get("featuredImage") or {}
    first_img = images[0] if images and isinstance(images[0], dict) else {}
    image_url = (
        (featured_img.get("url") if isinstance(featured_img, dict) else None)
        or first_img.get("url")
        or None
    )
    image_alt_text = (
        (featured_img.get("altText") if isinstance(featured_img, dict) else "")
        or first_img.get("altText")
        or ""
    )

    first_variant = variants[0] if variants and isinstance(variants[0], dict) else {}
    total_inventory = product.get("totalInventory")
    if total_inventory is None and variants:
        inv_vals = [
            v.get("inventoryQuantity")
            for v in variants
            if isinstance(v, dict) and isinstance(v.get("inventoryQuantity"), (int, float))
        ]
        if inv_vals:
            total_inventory = sum(inv_vals)

    safe_variants = [
        {
            "title": v.get("title") or "Default Title",
            "price": v.get("price"),
            "inventory_quantity": v.get("inventoryQuantity"),
            "available_for_sale": v.get("availableForSale"),
            "options": [
                {"name": o.get("name"), "value": o.get("value")}
                for o in (v.get("selectedOptions") or [])
                if isinstance(o, dict) and o.get("value")
            ],
        }
        for v in variants
        if isinstance(v, dict)
    ]

    return {
        "product_id": product.get("id"),
        "title": title,
        "handle": product.get("handle") or "",
        "status": product.get("status"),
        "price": first_variant.get("price"),
        "inventory": total_inventory,
        "variants": safe_variants,
        "image_url": image_url,
        "image_alt_text": str(image_alt_text or "").strip(),
        "readiness_score": readiness_score,
        "seo_title_status": "issue" if seo_title_issue else "ok",
        "seo_description_status": "issue" if seo_desc_issue else "ok",
        "issue_count": len(issues),
        "is_ready": len(issues) == 0,
        "has_title": not is_title_empty,
        "title_status": title_status,
        "title_missing": is_title_empty,
        "has_description": has_desc,
        "description_status": desc_status,
        "description_missing": desc_missing,
        "description_word_count": word_count,
        "has_images": has_images,
        "images_count": image_count,
        "images_missing": images_missing,
        "fields": fields,
        "issues": issues,
    }


def audit_products(products: list) -> dict:
    results = [
        audit_product(product)
        for product in products
    ]
    variants_by_sku: dict[str, dict[int, int]] = {}
    for product_index, product in enumerate(products):
        for variant in ((product.get("variants") or {}).get("nodes") or []):
            sku = str(variant.get("sku") or "").strip().casefold()
            if sku:
                product_counts = variants_by_sku.setdefault(sku, {})
                product_counts[product_index] = (
                    product_counts.get(product_index, 0) + 1
                )

    duplicates_by_product: dict[int, int] = {}
    for product_counts in variants_by_sku.values():
        if sum(product_counts.values()) > 1:
            for product_index, variant_count in product_counts.items():
                duplicates_by_product[product_index] = (
                    duplicates_by_product.get(product_index, 0) + variant_count
                )

    for product_index, duplicate_count in duplicates_by_product.items():
        result = results[product_index]
        sku_field = next(
            field for field in result["fields"] if field["field"] == "sku"
        )
        current_duplicate_count = int(sku_field.get("duplicate_count") or 0)
        if duplicate_count > current_duplicate_count:
            missing_count = int(sku_field.get("missing_count") or 0)
            sku_field["duplicate_count"] = duplicate_count
            sku_field["affected_count"] = missing_count + duplicate_count
            sku_field["status"] = "issue"
            sku_field["issue"] = (
                f"{missing_count} variant(s) have no SKU; "
                f"{duplicate_count} variant(s) share a SKU with another store variant."
                if missing_count
                else f"{duplicate_count} variant(s) share a SKU with another store variant."
            )
            if not any(issue["field"] == "sku" for issue in result["issues"]):
                result["issues"].append({
                    "field": "sku",
                    "issue": sku_field["issue"],
                    "action": sku_field.get("action"),
                })
            else:
                for issue in result["issues"]:
                    if issue["field"] == "sku":
                        issue["issue"] = sku_field["issue"]
                        break
            result["issue_count"] = len(result["issues"])
            result["is_ready"] = result["issue_count"] == 0
            result["readiness_score"] = round(
                100 * sum(field["status"] == "ok" for field in result["fields"])
                / len(result["fields"])
            ) if result["fields"] else 0

    return {
        "total_products": len(results),
        "ready_products": sum(
            1 for item in results if item["is_ready"]
        ),
        "products_with_issues": sum(
            1 for item in results if not item["is_ready"]
        ),
        "total_issues": sum(
            item["issue_count"] for item in results
        ),
        "results": results,
    }
