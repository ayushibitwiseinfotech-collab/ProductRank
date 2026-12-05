"""
Product Intelligence Center service.

Provides deterministic Product Health Scoring (0-100), Smart Priority ranking,
Smart Recommendations, and Improvement Tracking backed by live Shopify product
data and verified MongoDB proposal history.
"""

from __future__ import annotations

import html
import re
from typing import Any


def _strip_html(value: str | None) -> str:
    if not value:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]*>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def extract_product_image(product: dict[str, Any]) -> tuple[str | None, str]:
    """Extract primary image URL and alt text from a Shopify product record."""
    if not isinstance(product, dict):
        return None, ""
    featured = product.get("featuredImage") or {}
    img_nodes = (product.get("images") or {}).get("nodes") or []
    first_img = img_nodes[0] if img_nodes and isinstance(img_nodes[0], dict) else {}
    media_nodes = (product.get("media") or {}).get("nodes") or []
    first_media = (
        (media_nodes[0].get("image") or {})
        if media_nodes and isinstance(media_nodes[0], dict)
        else {}
    )
    url = (
        product.get("image_url")
        or (featured.get("url") if isinstance(featured, dict) else None)
        or first_img.get("url")
        or first_media.get("url")
        or None
    )
    alt = (
        product.get("image_alt_text")
        or (featured.get("altText") if isinstance(featured, dict) else "")
        or first_img.get("altText")
        or first_media.get("altText")
        or ""
    )
    return url, str(alt or "").strip()


def calculate_product_health_score(product: dict[str, Any], readiness: dict[str, Any] | None = None) -> int:
    """
    Deterministic 0-100 Product Health Score based on live Shopify product signals:
    - Title quality (15 pts)
    - Description presence & depth (25 pts)
    - SEO title (15 pts)
    - SEO meta description (15 pts)
    - Image availability & alt text (15 pts)
    - Tags, product type & category completeness (15 pts)
    """
    if isinstance(readiness, dict) and isinstance(readiness.get("readiness_score"), (int, float)):
        base_readiness = float(readiness["readiness_score"])
    else:
        base_readiness = None

    # Actual auditor results store normalized Shopify values in "fields".
    # Reconstruct the same inputs used by the existing weighted score formula.
    audit_fields = {
        str(item.get("field") or "").strip().lower(): item.get("value")
        for item in (product.get("fields") or [])
        if isinstance(item, dict)
    }

    title = str(
        product.get("title")
        or product.get("product_title")
        or audit_fields.get("title")
        or ""
    ).strip()

    description_value = (
        product.get("descriptionHtml")
        or product.get("description")
    )
    if not description_value and "description" in audit_fields:
        description_value = audit_fields.get("description")
        if isinstance(description_value, dict):
            description_value = description_value.get("text") or ""

    desc_text = _strip_html(description_value or "")
    word_count = len(desc_text.split()) if desc_text else 0

    seo = product.get("seo") or {}
    seo_title_value = (
        seo.get("title") if isinstance(seo, dict) else ""
    ) or audit_fields.get("seo_title") or ""
    seo_desc_value = (
        seo.get("description") if isinstance(seo, dict) else ""
    ) or audit_fields.get("seo_description") or ""

    seo_title = str(seo_title_value).strip()
    seo_desc = str(seo_desc_value).strip()

    image_url, image_alt = extract_product_image(product)

    tags = (
        product.get("tags")
        if product.get("tags") is not None
        else audit_fields.get("tags")
    ) or []

    product_type = str(
        product.get("productType")
        or audit_fields.get("product_type")
        or ""
    ).strip()

    category = product.get("category") or {}
    if isinstance(category, dict):
        category_value = category.get("fullName") or category.get("name") or ""
    else:
        category_value = category or ""

    category_name = str(
        category_value or audit_fields.get("category") or ""
    ).strip()

    score = 0
    # Title (15)
    if len(title) >= 10:
        score += 15
    elif len(title) >= 3:
        score += 10

    # Description (25)
    if word_count >= 50:
        score += 25
    elif word_count >= 20:
        score += 18
    elif word_count > 0:
        score += 10

    # SEO title (15)
    if 20 <= len(seo_title) <= 70:
        score += 15
    elif seo_title:
        score += 10

    # SEO description (15)
    if 50 <= len(seo_desc) <= 165:
        score += 15
    elif seo_desc:
        score += 10

    # Image & alt text (15)
    if image_url:
        score += 10
        if image_alt:
            score += 5

    # Tags, type, category (15)
    if isinstance(tags, list) and len(tags) >= 2:
        score += 5
    elif isinstance(tags, list) and len(tags) == 1:
        score += 3
    if product_type:
        score += 5
    if category_name:
        score += 5

    computed = max(0, min(100, int(round(score))))
    if base_readiness is not None and not any([title, desc_text, seo_title, seo_desc, image_url]):
        return max(0, min(100, int(round(base_readiness))))
    return computed


def build_smart_recommendations(issues: list[dict[str, Any]] | list[str]) -> list[dict[str, Any]]:
    """Generate prioritized, actionable recommendations from detected audit issues."""
    recommendations: list[dict[str, Any]] = []
    seen: set[str] = set()

    for idx, item in enumerate(issues or []):
        if isinstance(item, dict):
            field = str(item.get("field") or "general").strip().lower()
            issue_text = str(item.get("issue") or "").strip()
            action_text = str(item.get("action") or "").strip()
        else:
            field = "general"
            issue_text = str(item).strip()
            action_text = ""

        if not issue_text and not action_text:
            continue

        priority = "high" if field in {"description", "descriptionhtml", "images", "seo_title", "seo_description", "title"} else "medium"
        if "missing" in issue_text.lower() or "no " in issue_text.lower():
            priority = "critical" if field in {"description", "descriptionhtml", "images"} else "high"

        label = action_text or issue_text
        if field in {"description", "descriptionhtml"} and "missing" in issue_text.lower():
            label = "Add a missing product description."
        elif field == "seo_title":
            label = "Improve the SEO title."
        elif field == "seo_description":
            label = "Add a relevant meta description."
        elif field in {"images", "image"}:
            label = "Review product image quality or add product images."
        elif field == "tags":
            label = "Add relevant product tags for discoverability."

        key = f"{field}:{label.lower()}"
        if key in seen:
            continue
        seen.add(key)

        recommendations.append({
            "order": len(recommendations) + 1,
            "field": field,
            "priority": priority,
            "issue": issue_text,
            "recommendation": label,
        })

    priority_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    recommendations.sort(key=lambda r: (priority_rank.get(r["priority"], 4), r["order"]))
    for idx, rec in enumerate(recommendations, start=1):
        rec["order"] = idx
    return recommendations


def determine_smart_priority(health_score: int, issues: list[Any]) -> str:
    """Determine priority tier from health score and issue severity."""
    issue_count = len(issues or [])
    has_critical_missing = any(
        isinstance(i, dict)
        and str(i.get("field") or "").lower() in {"description", "descriptionhtml", "images"}
        and ("missing" in str(i.get("issue") or "").lower() or "no " in str(i.get("issue") or "").lower())
        for i in (issues or [])
    )
    if health_score < 45 or (has_critical_missing and issue_count >= 3):
        return "critical"
    if health_score < 65 or issue_count >= 2:
        return "high"
    if health_score < 85 or issue_count >= 1:
        return "medium"
    return "low"


_CORE_QUALITY_FIELDS = {
    "title",
    "description",
    "descriptionhtml",
    "seo_title",
    "seo_description",
    "images",
    "price",
}


def classify_product_health_category(
    health_score: int | None,
    issues: list[Any],
    row: dict[str, Any] | None = None,
) -> str:
    """
    Classify a unique product into one mutually exclusive health category:
    'critical', 'warning', 'healthy', or 'unevaluated'.
    """
    if not isinstance(row, dict) or row.get("evaluation_error") or row.get("unevaluated") or health_score is None:
        return "unevaluated"

    normalized_issues = [i for i in (issues or []) if isinstance(i, dict)]
    issue_fields = {str(i.get("field") or "").lower() for i in normalized_issues}
    core_issue_count = sum(1 for i in normalized_issues if str(i.get("field") or "").lower() in _CORE_QUALITY_FIELDS)

    has_missing_description = bool(row.get("description_missing")) or any(
        str(i.get("field") or "").lower() in {"description", "descriptionhtml"}
        and ("missing" in str(i.get("issue") or "").lower() or "empty" in str(i.get("issue") or "").lower())
        for i in normalized_issues
    )
    has_missing_images = bool(row.get("images_missing")) or any(
        str(i.get("field") or "").lower() == "images"
        and ("no images" in str(i.get("issue") or "").lower() or "missing" in str(i.get("issue") or "").lower())
        for i in normalized_issues
    )

    if (
        health_score < 50
        or has_missing_description
        or has_missing_images
        or core_issue_count >= 3
    ):
        return "critical"

    has_core_issue = (
        bool(issue_fields & _CORE_QUALITY_FIELDS)
        or row.get("seo_title_status") == "issue"
        or row.get("seo_description_status") == "issue"
    )
    if health_score < 80 or has_core_issue:
        return "warning"

    return "healthy"


def summarize_improvement_tracking(
    product_id: str,
    latest_health_score: int,
    issues: list[Any],
    proposals: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Track verified improvements for a product.
    Only proposals that actually succeeded in Shopify (lifecycle_status == 'verified')
    are counted as completed improvements.
    """
    clean_id = str(product_id or "").rstrip("/").split("/")[-1]
    matching_proposals = [
        p for p in (proposals or [])
        if isinstance(p, dict)
        and str(p.get("product_id") or "").rstrip("/").split("/")[-1] == clean_id
    ]

    completed_improvements: list[dict[str, Any]] = []
    for p in matching_proposals:
        is_verified = (
            p.get("lifecycle_status") == "verified"
            or p.get("verified") is True
        )
        if not is_verified:
            continue
        fields = list((p.get("approved_fields") or p.get("proposed_updates") or {}).keys())
        completed_improvements.append({
            "proposal_id": str(p.get("proposal_id") or p.get("_id") or ""),
            "fields": fields,
            "verified_at": p.get("verified_at") or p.get("applied_at") or p.get("updated_at"),
        })

    # Estimate original score only if verified improvements exist; otherwise original == latest
    original_score = latest_health_score
    if completed_improvements:
        # Conservative baseline delta based on verified fields updated
        improved_fields = {f for item in completed_improvements for f in item.get("fields", [])}
        delta = min(len(improved_fields) * 12, max(0, latest_health_score - 15))
        original_score = max(0, latest_health_score - delta)

    remaining_issues = [
        (i.get("issue") if isinstance(i, dict) else str(i))
        for i in (issues or [])
        if (i.get("issue") if isinstance(i, dict) else str(i))
    ]

    return {
        "original_health_score": original_score,
        "latest_health_score": latest_health_score,
        "score_delta": latest_health_score - original_score,
        "completed_improvements": completed_improvements,
        "completed_count": len(completed_improvements),
        "remaining_issues": remaining_issues,
        "remaining_issue_count": len(remaining_issues),
    }


def build_product_details_payload(
    product: dict[str, Any],
    readiness: dict[str, Any],
    proposals: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build complete structured payload for the Product View Details modal."""
    gid = str(product.get("id") or readiness.get("product_id") or "")
    numeric_id = gid.rstrip("/").split("/")[-1] if "/" in gid else gid
    image_url, image_alt = extract_product_image(product)
    seo = product.get("seo") or {}
    variants = (product.get("variants") or {}).get("nodes") or []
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

    issues = readiness.get("issues") or []
    health_score = calculate_product_health_score(product, readiness)
    recommendations = build_smart_recommendations(issues)
    tracking = summarize_improvement_tracking(numeric_id, health_score, issues, proposals)

    return {
        "product_id": numeric_id,
        "product_gid": gid or (f"gid://shopify/Product/{numeric_id}" if numeric_id else ""),
        "title": product.get("title") or readiness.get("title") or "Untitled Product",
        "handle": product.get("handle") or "",
        "status": product.get("status") or "",
        "vendor": product.get("vendor") or "",
        "product_type": product.get("productType") or "",
        "category": ((product.get("category") or {}).get("fullName") if isinstance(product.get("category"), dict) else "") or "",
        "tags": product.get("tags") or [],
        "description_html": product.get("descriptionHtml") or "",
        "description_text": _strip_html(product.get("descriptionHtml") or ""),
        "seo_title": (seo.get("title") if isinstance(seo, dict) else "") or "",
        "seo_description": (seo.get("description") if isinstance(seo, dict) else "") or "",
        "price": first_variant.get("price"),
        "compare_at_price": first_variant.get("compareAtPrice"),
        "sku": first_variant.get("sku") or "",
        "inventory": total_inventory,
        "variants": readiness.get("variants") or [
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
        ],
        "image_url": image_url,
        "image_alt_text": image_alt,
        "readiness_score": readiness.get("readiness_score", health_score),
        "health_score": health_score,
        "is_ready": bool(readiness.get("is_ready", health_score >= 80)),
        "issues": issues,
        "recommendations": recommendations,
        "improvement_tracking": tracking,
    }


def build_catalog_intelligence(
    audit_results: list[dict[str, Any]],
    proposals: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build catalog-wide Product Intelligence Center summary and prioritized product list."""
    items: list[dict[str, Any]] = []
    priority_counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    health_counts = {"critical": 0, "warning": 0, "healthy": 0, "unevaluated": 0}
    seen_product_keys: set[str] = set()
    total_health = 0
    total_completed = 0
    active_products = 0
    draft_products = 0
    archived_products = 0
    missing_descriptions = 0
    missing_seo_titles = 0
    missing_meta_descriptions = 0
    missing_images = 0
    low_inventory = 0

    for idx, row in enumerate(audit_results or []):
        if not isinstance(row, dict):
            health_counts["unevaluated"] += 1
            continue

        raw_id = row.get("product_id") or row.get("product_gid") or row.get("id") or ""
        pid = str(raw_id).rstrip("/").split("/")[-1]
        dedup_key = pid or str(row.get("handle") or f"__anon_{idx}")
        if dedup_key in seen_product_keys:
            continue
        seen_product_keys.add(dedup_key)

        if row.get("evaluation_error") or row.get("unevaluated"):
            health_counts["unevaluated"] += 1
            continue

        has_score = row.get("readiness_score") is not None or (
            row.get("descriptionHtml") is not None or row.get("seo") is not None
        )
        if not has_score:
            health_counts["unevaluated"] += 1
            continue

        issues = row.get("issues") or []
        readiness_score = int(round(float(row.get("readiness_score") or 0)))
        has_auditor_fields = isinstance(row.get("fields"), list) and bool(row.get("fields"))
        has_raw_shopify_fields = (
            row.get("descriptionHtml") is not None
            or row.get("seo") is not None
        )

        health_score = calculate_product_health_score(row, row) if (
            has_auditor_fields or has_raw_shopify_fields
        ) else readiness_score
        priority = determine_smart_priority(health_score, issues)
        health_category = classify_product_health_category(health_score, issues, row)
        if health_category == "unevaluated":
            health_counts["unevaluated"] += 1
            continue

        priority_counts[priority] = priority_counts.get(priority, 0) + 1
        health_counts[health_category] = health_counts.get(health_category, 0) + 1
        recommendations = build_smart_recommendations(issues)
        tracking = summarize_improvement_tracking(pid, health_score, issues, proposals)
        total_health += health_score
        total_completed += tracking["completed_count"]

        status_val = str(row.get("status") or "").upper()
        if status_val == "ACTIVE":
            active_products += 1
        elif status_val == "DRAFT":
            draft_products += 1
        elif status_val == "ARCHIVED":
            archived_products += 1

        issue_fields = {str(i.get("field") or "").lower() for i in issues if isinstance(i, dict)}
        if row.get("description_missing") or "description" in issue_fields:
            missing_descriptions += 1
        if row.get("seo_title_status") == "issue" or "seo_title" in issue_fields:
            missing_seo_titles += 1
        if row.get("seo_description_status") == "issue" or "seo_description" in issue_fields:
            missing_meta_descriptions += 1
        if row.get("images_missing") or "images" in issue_fields:
            missing_images += 1
        inv = row.get("inventory")
        if isinstance(inv, (int, float)) and inv <= 5:
            low_inventory += 1

        image_url, image_alt = extract_product_image(row)
        items.append({
            "product_id": pid,
            "product_gid": row.get("product_gid") or (f"gid://shopify/Product/{pid}" if pid else ""),
            "title": row.get("product_title") or row.get("title") or "Untitled Product",
            "handle": row.get("handle") or "",
            "status": row.get("status") or "",
            "price": row.get("price"),
            "inventory": inv,
            "variants": row.get("variants") or [],
            "fields": row.get("fields") or [],
            "image_url": image_url,
            "image_alt_text": image_alt,
            "health_score": health_score,
            "readiness_score": readiness_score,
            "priority": priority,
            "health_category": health_category,
            "issue_count": len(issues),
            "issues": issues,
            "recommendations": recommendations,
            "improvement_tracking": tracking,
        })

    priority_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    items.sort(key=lambda x: (priority_order.get(x["priority"], 4), x["health_score"], -x["issue_count"]))

    total_products = len(items)
    critical_products = health_counts["critical"]
    warning_products = health_counts["warning"]
    healthy_products = health_counts["healthy"]
    unevaluated_products = health_counts["unevaluated"]

    avg_health = int(round(total_health / total_products)) if total_products else 0
    needing_attention = critical_products + warning_products
    ready_products = healthy_products
    optimized_products = sum(
        1
        for i in items
        if (i.get("improvement_tracking") or {}).get("completed_count", 0) > 0
    )

    if total_products == 0:
        catalog_status = "No Audit Data"
        recommended_action = "Run an audit to evaluate your Shopify catalog health."
    elif critical_products > 0 and warning_products > 0:
        catalog_status = "Critical"
        recommended_action = (
            f"Fix {critical_products} critical product(s) and review "
            f"{warning_products} warning product(s)."
        )
    elif critical_products > 0:
        catalog_status = "Critical"
        recommended_action = (
            f"Fix {critical_products} critical product(s) with missing or incomplete content."
        )
    elif warning_products > 0:
        catalog_status = "Warning"
        recommended_action = (
            f"Review {warning_products} warning product(s) with SEO or content improvement opportunities."
        )
    else:
        catalog_status = "Healthy"
        recommended_action = "All audited products are healthy. Run periodic audits after adding new products."

    return {
        "summary": {
            "total_products": total_products,
            "total_audited": total_products,
            "critical_products": critical_products,
            "warning_products": warning_products,
            "healthy_products": healthy_products,
            "unevaluated_products": unevaluated_products,
            "health_counts": health_counts,
            "catalog_status": catalog_status,
            "recommended_action": recommended_action,
            "ready_products": ready_products,
            "optimized_products": optimized_products,
            "average_health_score": avg_health,
            "priority_counts": priority_counts,
            "completed_improvements": total_completed,
            "products_needing_attention": needing_attention,
            "active_products": active_products,
            "draft_products": draft_products,
            "archived_products": archived_products,
            "missing_descriptions": missing_descriptions,
            "missing_seo_titles": missing_seo_titles,
            "missing_meta_descriptions": missing_meta_descriptions,
            "missing_images": missing_images,
            "low_inventory": low_inventory,
        },
        "products": items,
    }
