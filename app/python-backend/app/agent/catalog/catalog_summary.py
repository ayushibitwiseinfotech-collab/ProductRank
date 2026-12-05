"""Catalog readiness summaries with explicit live-scan coverage."""

from app.agent.audit_summary import summarize_catalog_results


def build_catalog_summary(audit_results: list[dict], scan_metadata: dict) -> dict:
    summary = summarize_catalog_results(audit_results)
    scanned_count = scan_metadata.get(
        "scanned_count",
        summary["total_products"],
    )
    total_count = scan_metadata.get("total_count")
    scan_complete = scan_metadata.get("scan_complete") is True

    return {
        **summary,
        "scanned_count": scanned_count,
        "total_count": total_count,
        "total_count_precision": scan_metadata.get(
            "total_count_precision",
            "UNKNOWN",
        ),
        "pages_fetched": scan_metadata.get("pages_fetched", 0),
        "progress_percent": scan_metadata.get("progress_percent"),
        "pagination_complete": (
            scan_metadata.get("pagination_complete") is True
        ),
        "scan_complete": scan_complete,
        "scan_status": "complete" if scan_complete else "partial",
        "scan_error": scan_metadata.get("scan_error"),
        "scan_error_type": scan_metadata.get("scan_error_type"),
        "scan_warnings": scan_metadata.get("scan_warnings", []),
    }
