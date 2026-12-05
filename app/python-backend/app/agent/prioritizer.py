def get_description_field(product_audit: dict):
    """Find the description field in an audit result."""

    for field in product_audit.get("fields", []):
        if field.get("field") in {"description", "descriptionHtml", "description_html"}:
            return field

    return None


def prioritize_description_products(audit_results: list) -> list:
    """
    Select products with description problems.

    This function does not generate content or update Shopify.
    """

    candidates = []

    for product in audit_results:
        description_field = get_description_field(product)

        if not description_field:
            continue

        if description_field.get("status") != "issue":
            continue

        description_value = description_field.get("value") or {}

        if isinstance(description_value, dict):
            word_count = description_value.get("word_count", 0)
        else:
            word_count = 0

        word_count = word_count if isinstance(word_count, int) else 0

        if word_count == 0:
            priority = "high"
            reason = "Product description is empty."

        elif word_count < 15:
            priority = "high"
            reason = (
                f"Product description is very short "
                f"({word_count} words)."
            )

        elif word_count < 35:
            priority = "medium"
            reason = (
                f"Product description is short "
                f"({word_count} words)."
            )

        else:
            priority = "medium"
            reason = (
                "Product description contains generic or weak wording."
            )

        candidates.append({
            "product_id": product.get("product_id"),
            "product_title": (
                product.get("title")
                or product.get("product_title")
                or product.get("name")
                or "Untitled product"
            ),
            "description_word_count": word_count,
            "priority": priority,
            "reason": reason,
            "audit_issue": description_field.get("issue"),
            "product": product.get("product"),
        })

    priority_order = {
        "high": 0,
        "medium": 1,
        "low": 2,
    }

    candidates.sort(
        key=lambda item: (
            priority_order.get(item["priority"], 3),
            item["description_word_count"],
        )
    )

    return candidates


def prioritize_products_for_target_fields(
    audit_results: list,
    target_fields: list[str] | None = None,
) -> list:
    """
    Select products with problems in the requested target fields.
    If target_fields is empty or contains both description and SEO,
    products with issues in any requested field are prioritized.
    """
    if not target_fields or set(target_fields) in [{"descriptionHtml"}, {"description"}]:
        return prioritize_description_products(audit_results)

    requested = set(target_fields)
    candidates = []

    for product in audit_results:
        if not isinstance(product, dict) or not product.get("product_id"):
            continue

        issues = product.get("issues") or []
        fields = {
            f.get("field"): f
            for f in product.get("fields", [])
            if isinstance(f, dict)
        }

        matched_issue = False
        reasons = []

        if "title" in requested:
            title_field = fields.get("title")
            if title_field and title_field.get("status") == "issue":
                matched_issue = True
                reasons.append(title_field.get("issue") or "Title needs improvement.")
            elif product.get("title_missing") is True or product.get("title_status") in {"missing", "weak"}:
                matched_issue = True
                reasons.append("Title is missing or unclear.")

        if "descriptionHtml" in requested:
            desc_field = fields.get("description") or fields.get("descriptionHtml")
            if desc_field and desc_field.get("status") == "issue":
                matched_issue = True
                reasons.append(desc_field.get("issue") or "Description needs improvement.")
            elif product.get("has_description") is False or product.get("description_status") in {"missing", "weak"}:
                matched_issue = True
                reasons.append("Description is missing or weak.")

        if "seo" in requested:
            seo_field = fields.get("seo") or fields.get("seo_title") or fields.get("seo_description")
            if seo_field and seo_field.get("status") == "issue":
                matched_issue = True
                reasons.append(seo_field.get("issue") or "SEO metadata needs improvement.")
            elif any("seo" in str(iss.get("field", "")).lower() for iss in issues if isinstance(iss, dict)):
                matched_issue = True
                reasons.append("SEO metadata is missing or incomplete.")

        if "media" in requested:
            img_field = fields.get("images") or fields.get("image") or fields.get("media")
            if img_field and img_field.get("status") == "issue":
                matched_issue = True
                reasons.append(img_field.get("issue") or "Media needs improvement.")
            elif product.get("has_images") is False or product.get("images_missing") is True:
                matched_issue = True
                reasons.append("Product has no images.")

        if "tags" in requested and "productType" not in requested:
            tag_field = fields.get("tags")
            if tag_field and tag_field.get("status") == "issue":
                matched_issue = True
                reasons.append(tag_field.get("issue") or "Tags need improvement.")
            elif not product.get("tags"):
                matched_issue = True
                reasons.append("No product tags found.")
        elif "productType" in requested and "tags" not in requested:
            ptype_field = fields.get("product_type") or fields.get("productType")
            if ptype_field and ptype_field.get("status") == "issue":
                matched_issue = True
                reasons.append(ptype_field.get("issue") or "Product type needs improvement.")
            elif not product.get("productType"):
                matched_issue = True
                reasons.append("Product type is missing.")
        elif "tags" in requested or "productType" in requested:
            tag_field = fields.get("tags") or fields.get("productType") or fields.get("product_type")
            if tag_field and tag_field.get("status") == "issue":
                matched_issue = True
                reasons.append(tag_field.get("issue") or "Tags or product type need improvement.")

        if matched_issue:
            candidates.append({
                "product_id": product.get("product_id"),
                "product_title": (
                    product.get("title")
                    or product.get("product_title")
                    or product.get("name")
                    or "Untitled product"
                ),
                "priority": "high" if any("missing" in r.lower() or "empty" in r.lower() for r in reasons) else "medium",
                "reason": "; ".join(reasons) or "Product has readiness issues in requested fields.",
                "audit": product,
                "product": product.get("product"),
            })

    priority_order = {"high": 0, "medium": 1, "low": 2}
    candidates.sort(key=lambda item: priority_order.get(item.get("priority", "medium"), 3))
    return candidates