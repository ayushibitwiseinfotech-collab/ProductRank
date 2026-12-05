"""Build count and filtered product-list responses from fresh audit results."""

import re

from app.agent.audit_summary import summarize_catalog_results
from app.agent.catalog.catalog_summary import build_catalog_summary
from app.agent.catalog.issue_analyzer import (
    matches_issue_filter,
    to_issue_product,
)
from app.agent.intent_router import normalize_message


_FILTER_LABELS = {
    "all": "products with issues",
    "catalog": "products in the catalog",
    "ready": "ready products",
    "attention": "products needing attention",
    "title": "products with title issues",
    "missing_title": "products with missing titles",
    "weak_title": "products with weak or unclear titles",
    "description": "products with description issues",
    "missing_description": "products with missing descriptions",
    "weak_description": "products with weak descriptions",
    "seo": "products with SEO issues",
    "seo_title": "products with missing or weak SEO titles",
    "seo_description": "products with missing or weak meta descriptions",
    "low_inventory": "products with low inventory",
    "images": "products missing images",
    "image_alt_text": "products with missing image alt text",
    "tags": "products missing tags",
    "weight": "products with invalid or missing weights",
}


def issue_filter_from_message(message: str) -> str:
    value = normalize_message(message)
    if re.search(r"\b(?:low|out of|no|zero)\s+inventory\b|\blow\s+stock\b", value):
        return "low_inventory"
    if re.search(r"\balt[\s-]*text\b", value):
        return "image_alt_text"
    if re.search(r"\bseo\s+titles?\b|\bmeta\s+titles?\b", value):
        return "seo_title"
    if re.search(r"\bmeta\s*descriptions?\b|\bseo\s+descriptions?\b", value):
        return "seo_description"
    if re.search(r"\bseo\b", value):
        return "seo"
    if re.search(r"\b(?:missing|empty|no|without)\s+descriptions?\b|\bdescriptions?\s+(?:is\s+)?(?:missing|empty|miss)\b|\bmiss\s+descriptions?\b", value):
        return "missing_description"
    if re.search(r"\b(?:weak|poor|low[- ]quality|brief|short|incomplete)\s+descriptions?\b|\bdescriptions?\s+(?:is\s+)?(?:weak|poor|low[- ]quality|brief|short)\b", value):
        return "weak_description"
    if re.search(r"\bdescriptions?\b", value):
        return "description"
    if re.search(r"\bimages?\b|\bphotos?\b", value):
        return "images"
    if re.search(r"\btags?\b", value):
        return "tags"
    if re.search(r"\bweights?\b", value):
        return "weight"
    if re.search(r"\b(?:missing|empty|no|without)\s+titles?\b|\btitles?\s+(?:is\s+)?(?:missing|empty)\b", value):
        return "missing_title"
    if re.search(r"\b(?:weak|generic|unclear|short)\s+titles?\b|\btitles?\s+(?:is\s+)?(?:weak|unclear|generic|short)\b", value):
        return "weak_title"
    if re.search(r"\btitles?\b", value) and not re.search(r"\b(?:product\s+titles?|product\s+names?|display|show\s+only)\b", value):
        return "title"
    if re.search(r"\bready\b", value) and not re.search(
        r"\b(?:issues?|attention|not ready|needing)\b",
        value,
    ):
        return "ready"
    if re.search(r"\b(?:attention|not ready|low readiness|poor readiness|low score|readiness)\b", value):
        return "attention"
    return "all"


def _worst_limit(message: str) -> int:
    match = re.search(r"\b(?:worst|top)\s+(\d{1,3})\b", message or "", re.I)
    return max(1, int(match.group(1))) if match else 10


def build_issue_report(
    audit_report: dict,
    intent: str,
    message: str,
) -> dict:
    raw_results = audit_report.get("results") or []
    seen_pids: set[str] = set()
    audit_results: list[dict] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("product_id") or "").strip()
        if pid:
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
        audit_results.append(item)

    issue_filter = issue_filter_from_message(message)
    if intent == "catalog_product_count":
        issue_filter = "catalog"
        selected = list(audit_results)
    else:
        selected = [
            product
            for product in audit_results
            if matches_issue_filter(product, issue_filter)
        ]

    is_worst_list = bool(re.search(r"\b(?:worst|top)\b", message or "", re.I))
    if is_worst_list:
        selected.sort(key=lambda product: (
            -int(product.get("issue_count") or 0),
            int(product.get("readiness_score") or 0),
            str(product.get("product_id") or ""),
        ))
        selected = selected[:_worst_limit(message)]

    scan_metadata = {
        key: audit_report.get(key)
        for key in (
            "scanned_count",
            "total_count",
            "total_count_precision",
            "pages_fetched",
            "progress_percent",
            "pagination_complete",
            "scan_complete",
            "scan_error",
            "scan_error_type",
            "scan_warnings",
        )
    }
    summary = build_catalog_summary(audit_results, scan_metadata)
    matching_summary = summarize_catalog_results(selected)
    filter_label = _FILTER_LABELS.get(issue_filter, _FILTER_LABELS["all"])
    scanned_count = summary["scanned_count"]
    singular_filter_label = filter_label.replace("products", "product")

    if summary["scan_complete"]:
        coverage = (
            f"The complete scan inspected {scanned_count} products"
            + (
                f" out of {summary['total_count']}."
                if summary["total_count"] is not None
                else "."
            )
        )
    else:
        coverage = (
            f"This is a partial scan: {scanned_count} products were inspected"
            + (
                f" out of {summary['total_count']}."
                if summary["total_count"] is not None
                else "; the total catalog count is unavailable."
            )
            + " Results cover only the products inspected."
        )
        if summary["scan_error"]:
            coverage += f" Scan detail: {summary['scan_error']}"

    count_label = (
        singular_filter_label
        if len(selected) == 1
        else filter_label
    )
    product_count = len(selected)
    if intent == "catalog_product_count":
        if summary["scan_complete"]:
            product_count = summary["scanned_count"]
            message_text = f"Your catalog contains {product_count} products. {coverage}"
        elif summary["total_count"] is not None:
            product_count = summary["total_count"]
            qualifier = (
                ""
                if str(summary["total_count_precision"]).casefold() == "exact"
                else "approximately "
            )
            message_text = (
                f"Shopify reports {qualifier}{product_count} products in your "
                f"catalog. {coverage}"
            )
        else:
            product_count = None
            message_text = (
                f"I inspected {summary['scanned_count']} products, but could "
                f"not verify the total catalog count. {coverage}"
            )
    else:
        if not selected:
            if issue_filter == "ready":
                message_text = (
                    f"I found 0 ready products out of {scanned_count} products inspected. "
                    f"All {scanned_count} inspected products currently have at least one commerce-readiness issue."
                )
            else:
                message_text = f"I found no {filter_label} out of {scanned_count} products inspected."
        else:
            message_text = f"I found {len(selected)} {count_label} out of {scanned_count} products inspected."
    if intent not in {"catalog_issue_count", "catalog_product_count"}:
        if is_worst_list:
            if len(selected) == 1:
                message_text = (
                    f"Here is the worst product by issue count. {coverage}"
                )
            else:
                message_text = (
                    f"Here are the {len(selected)} worst products by issue "
                    f"count. {coverage}"
                )
        elif not selected:
            if issue_filter == "ready":
                message_text = (
                    f"I found 0 ready products out of {scanned_count} products inspected. "
                    f"All {scanned_count} inspected products currently have at least one commerce-readiness issue."
                )
            else:
                message_text = (
                    f"I found no {filter_label} out of {scanned_count} products inspected."
                )

    is_names_only = bool(
        re.search(
            r"\b(?:show\s+only\s+(?:product\s+)?(?:names?|titles?)|"
            r"display\s+(?:product\s+)?(?:titles?|names?)\s+only|"
            r"list\s+(?:only\s+)?(?:product\s+)?(?:names?|titles?)|"
            r"hide\s+(?:all\s+)?details|"
            r"only\s+show\s+(?:product\s+)?(?:titles?|names?))\b",
            message or "",
            re.I,
        )
    )

    result = {
        "task_type": intent,
        "title": filter_label.replace("products", "Products"),
        "display_mode": "names_only" if is_names_only else "detailed",
        "message": message_text,
        "issue_filter": issue_filter,
        "filterField": issue_filter,
        "product_count": product_count,
        "matching_count": len(selected),
        "total_selected": len(selected),
        "total_inspected": scanned_count,
        "catalog_summary": summary,
        "audit_summary": summary,
        "matching_summary": matching_summary,
        "scanned_count": summary["scanned_count"],
        "total_count": summary["total_count"],
        "pages_fetched": summary["pages_fetched"],
        "progress_percent": summary["progress_percent"],
        "pagination_complete": summary["pagination_complete"],
        "scan_complete": summary["scan_complete"],
        "scan_status": summary["scan_status"],
        "scan_error": summary["scan_error"],
        "scan_error_type": summary["scan_error_type"],
        "scan_warnings": summary["scan_warnings"],
        "shopify_updated": False,
        "approval_required": False,
    }
    if intent not in {"catalog_issue_count", "catalog_product_count"}:
        products_out = [
            to_issue_product(product, issue_filter)
            for product in selected
        ]
        result["audit_results"] = products_out
        result["candidates"] = products_out
    return result
