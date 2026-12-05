"""Filter existing product-readiness results by issue type."""


def _issues(product: dict) -> list[dict]:
    issues = product.get("issues") or []
    return [
        issue for issue in issues
        if isinstance(issue, dict)
    ] if isinstance(issues, list) else []


def _field_aliases(field_name: str) -> set[str]:
    aliases = {
        "description": {
            "description",
            "descriptionhtml",
            "description_html",
        },
    }
    normalized = str(field_name or "").casefold()

    for canonical_name, names in aliases.items():
        if normalized in names:
            return names

    return {normalized}


def _field_value(product: dict, field_name: str):
    aliases = _field_aliases(field_name)
    for field in product.get("fields") or []:
        if (
            isinstance(field, dict)
            and str(field.get("field") or "").casefold() in aliases
        ):
            return field.get("value")
    return None


def _field_issue(product: dict, field_name: str) -> str | None:
    aliases = _field_aliases(field_name)
    for field in product.get("fields") or []:
        if (
            isinstance(field, dict)
            and str(field.get("field") or "").casefold() in aliases
        ):
            return field.get("issue")
    return None


def matches_issue_filter(product: dict, issue_filter: str) -> bool:
    issues = _issues(product)
    issue_fields = {
        alias
        for issue in issues
        for alias in _field_aliases(str(issue.get("field") or ""))
    }

    if issue_filter == "ready":
        if product.get("is_ready") is False:
            return False
        if product.get("issue_count", 0) > 0 or bool(issues):
            return False
        return product.get("is_ready") is True or (
            len(issues) == 0 and int(product.get("issue_count") or 0) == 0
        )
    if issue_filter == "attention":
        return (
            product.get("is_ready") is False
            or product.get("issue_count", 0) > 0
            or bool(issues)
        )
    if issue_filter == "title":
        return "title" in issue_fields
    if issue_filter == "missing_title":
        raw_val = _field_value(product, "title")
        if isinstance(raw_val, dict):
            raw_val = raw_val.get("text")
        title_str = str(raw_val or "").strip() if raw_val is not None else str(product.get("title") or "").strip()
        is_missing = not title_str or product.get("title_missing") is True or product.get("title_status") == "missing"
        return is_missing and "title" in issue_fields
    if issue_filter == "weak_title":
        raw_val = _field_value(product, "title")
        if isinstance(raw_val, dict):
            raw_val = raw_val.get("text")
        title_str = str(raw_val or "").strip() if raw_val is not None else str(product.get("title") or "").strip()
        issue_text = str(_field_issue(product, "title") or "").lower()
        is_weak = bool(title_str) and (
            product.get("title_status") == "weak"
            or "unclear" in issue_text
            or "generic" in issue_text
        )
        return is_weak and "title" in issue_fields
    if issue_filter == "description":
        return "description" in issue_fields
    if issue_filter == "missing_description":
        if "description" not in issue_fields and product.get("has_description") is not False and product.get("description_status") != "missing":
            return False
        raw_val = _field_value(product, "description")
        if isinstance(raw_val, dict):
            raw_text = raw_val.get("text", "")
        else:
            raw_text = raw_val or product.get("descriptionHtml") or ""
        import re, html
        cleaned = re.sub(r"<[^>]*>", " ", html.unescape(str(raw_text or "")))
        cleaned = re.sub(r"[\s\u00a0\u200b]+", " ", cleaned).strip()
        issue_text = str(_field_issue(product, "description") or "").lower()
        is_missing = (
            not cleaned
            or product.get("has_description") is False
            or product.get("description_status") == "missing"
            or product.get("description_missing") is True
            or "description is missing" in issue_text
        )
        return is_missing and "description" in issue_fields
    if issue_filter == "weak_description":
        if "description" not in issue_fields:
            return False
        raw_val = _field_value(product, "description")
        if isinstance(raw_val, dict):
            raw_text = raw_val.get("text", "")
        else:
            raw_text = raw_val or product.get("descriptionHtml") or ""
        import re, html
        cleaned = re.sub(r"<[^>]*>", " ", html.unescape(str(raw_text or "")))
        cleaned = re.sub(r"[\s\u00a0\u200b]+", " ", cleaned).strip()
        issue_text = str(_field_issue(product, "description") or "").lower()
        is_missing = (
            not cleaned
            or product.get("has_description") is False
            or product.get("description_status") == "missing"
            or product.get("description_missing") is True
            or "description is missing" in issue_text
        )
        if is_missing:
            return False
        is_weak = (
            product.get("description_status") == "weak"
            or "weak" in issue_text
            or "brief" in issue_text
            or "short" in issue_text
            or "gibberish" in issue_text
            or "meaningless" in issue_text
            or "generic" in issue_text
        )
        return is_weak and "description" in issue_fields
    if issue_filter == "seo_title":
        return "seo_title" in issue_fields
    if issue_filter == "seo_description":
        return "seo_description" in issue_fields
    if issue_filter == "seo":
        return bool(issue_fields.intersection({"seo_title", "seo_description"}))
    if issue_filter == "low_inventory":
        inv = product.get("inventory")
        if isinstance(inv, (int, float)):
            return inv <= 5
        inv_val = _field_value(product, "inventory")
        if isinstance(inv_val, list):
            return any(
                isinstance(v, dict)
                and isinstance(v.get("quantity"), (int, float))
                and v["quantity"] <= 5
                for v in inv_val
            )
        return False
    if issue_filter == "images":
        value = _field_value(product, "images") or {}
        return (
            isinstance(value, dict)
            and value.get("image_count") == 0
            and "images" in issue_fields
        )
    if issue_filter == "image_alt_text":
        value = _field_value(product, "images") or {}
        return (
            isinstance(value, dict)
            and value.get("missing_alt_text", 0) > 0
        )
    if issue_filter == "tags":
        return "tags" in issue_fields
    if issue_filter == "weight":
        return "weight" in issue_fields

    if issue_filter == "all":
        return bool(
            issues
            or product.get("issue_count", 0) > 0
            or product.get("is_ready") is False
        )

    # Specific unknown/unmatched filters must never return all products
    return False


def to_issue_product(product: dict, issue_filter: str = "all") -> dict:
    issues = _issues(product)
    field_filters = {
        "title": {"title"},
        "missing_title": {"title"},
        "weak_title": {"title"},
        "description": {"description"},
        "missing_description": {"description"},
        "weak_description": {"description"},
        "seo": {"seo_title", "seo_description"},
        "images": {"images"},
        "image_alt_text": {"images"},
        "tags": {"tags"},
        "weight": {"weight"},
    }
    allowed_fields = field_filters.get(issue_filter)
    if allowed_fields is not None:
        allowed_aliases = {
            alias
            for field_name in allowed_fields
            for alias in _field_aliases(field_name)
        }
        issues = [
            issue for issue in issues
            if str(issue.get("field") or "").casefold() in allowed_aliases
        ]
    actions = list(dict.fromkeys(
        str(issue.get("action")).strip()
        for issue in issues
        if issue.get("action")
    ))
    product_id = str(product.get("product_id") or "")
    numeric_product_id = (
        product_id.rsplit("/", 1)[-1]
        if product_id
        else None
    )
    return {
        **product,
        "product_id": product_id or None,
        "product_gid": product_id or None,
        "numeric_product_id": numeric_product_id,
        "product_title": product.get("title") or "Untitled product",
        "issue_count": len(issues),
        "issue_fields": list(dict.fromkeys(
            str(issue.get("field"))
            for issue in issues
            if issue.get("field")
        )),
        "issues": issues,
        "recommended_actions": actions,
        "recommended_action": "; ".join(actions),
        "active_filter": issue_filter,
    }
