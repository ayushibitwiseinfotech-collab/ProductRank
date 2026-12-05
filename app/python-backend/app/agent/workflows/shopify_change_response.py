"""Format merchant-facing details for Shopify changes verified by read-back."""


def _proposal_summary(task_result: dict, proposal_id: str) -> dict:
    return next(
        (
            item for item in task_result.get("proposals") or []
            if isinstance(item, dict)
            and str(item.get("proposal_id")) == str(proposal_id)
        ),
        {},
    )


def _previous_value(proposal: dict, field: str):
    current_values = proposal.get("current_values") or {}
    if field == "seo.title":
        return current_values.get("seo_title")
    if field == "seo.description":
        return current_values.get("seo_description")
    return current_values.get(field)


def _admin_location(product_title: str, field: str) -> str:
    product = f"Products → {product_title}"
    if field.startswith("seo."):
        return f"{product} → Search engine listing → Edit"
    if field == "descriptionHtml":
        return f"{product} → Description"
    if field == "productType":
        return f"{product} → Product organization → Product type"
    if field == "tags":
        return f"{product} → Product organization → Tags"
    if field == "title":
        return f"{product} → Title"
    return f"{product} → {field}"


def format_verified_shopify_changes(
    approval_result: dict,
    task_result: dict,
    proposal_id: str,
) -> str:
    """Report only fields confirmed by the fresh Shopify read-back."""
    proposal = _proposal_summary(task_result, proposal_id)
    product = (
        approval_result.get("product")
        or approval_result.get("updated_product")
        or {}
    )
    product_title = (
        product.get("title")
        or proposal.get("product_title")
        or task_result.get("current_product_title")
        or "Selected product"
    )
    product_id = (
        product.get("id")
        or proposal.get("product_id")
        or task_result.get("current_product_id")
        or "Unavailable"
    )
    field_results = approval_result.get("field_results") or {}
    verified_fields = [
        (field, result)
        for field, result in field_results.items()
        if isinstance(result, dict) and result.get("status") == "successful"
    ]

    lines = [
        f"Verified Shopify update for {product_title}.",
        f"Shopify product ID: {product_id}",
        f"Proposal ID: {proposal_id}",
    ]
    if not verified_fields:
        lines.append(
            "No changed fields are reported because no approved field has a "
            "successful read-back result."
        )
        return "\n".join(lines)

    lines.append("Fields changed and verified:")
    for field, result in verified_fields:
        old_value = _previous_value(proposal, field)
        new_value = result.get("actual")
        lines.extend([
            f"- {field}: {old_value if old_value is not None else 'Not set'}"
            f" → {new_value if new_value is not None else 'Not set'}",
            "  Verification: passed; Shopify returned the approved value.",
            f"  Shopify Admin: {_admin_location(product_title, field)}",
        ])
    return "\n".join(lines)


def format_proposal_status(status_result: dict) -> str:
    """Include Admin locations only for read-back-confirmed changes."""
    message = str(
        status_result.get("message") or "Proposal status is unavailable."
    )
    if status_result.get("shopify_changes_applied") is not True:
        return message

    product_title = status_result.get("product_title") or "Selected product"
    lines = [
        message,
        f"Shopify product ID: {status_result.get('product_id') or 'Unavailable'}",
        f"Proposal ID: {status_result.get('proposal_id') or 'Unavailable'}",
        "Verified fields and Shopify Admin locations:",
    ]
    comparisons = status_result.get("field_comparisons") or {}
    for field, result in comparisons.items():
        if not isinstance(result, dict) or result.get("matches_proposal") is not True:
            continue
        old_value = result.get("original")
        actual_value = result.get("actual")
        lines.extend([
            f"- {field}: {old_value if old_value is not None else 'Not set'}"
            f" → {actual_value if actual_value is not None else 'Not set'}",
            "  Verification: passed; Shopify returned the approved value.",
            f"  Shopify Admin: {_admin_location(product_title, field)}",
        ])
    return "\n".join(lines)
