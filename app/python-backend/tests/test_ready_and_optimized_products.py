"""
Regression tests for Ready Products and Optimized Products classification:
1. All products pass -> all returned as ready.
2. Some products pass -> only passing products returned.
3. No products pass -> 0 ready products returned with clear explanation.
4. Duplicate product rows from pagination do not inflate counts.
5. Optimized Products counts only unique products with verified optimizations.
"""

from app.agent.catalog.issue_report import build_issue_report
from app.agent.product_intelligence import build_catalog_intelligence


def _make_product(pid: str, title: str, *, is_ready: bool, issues: list | None = None):
    issues = issues or []
    return {
        "product_id": pid,
        "title": title,
        "product_title": title,
        "status": "ACTIVE",
        "is_ready": is_ready,
        "issue_count": len(issues),
        "issues": issues,
        "readiness_score": 100 if is_ready else 55,
        "fields": [],
    }


def test_ready_products_all_pass():
    results = [
        _make_product("1", "Organic Tea", is_ready=True),
        _make_product("2", "Matcha Powder", is_ready=True),
    ]
    report = build_issue_report(
        {"results": results, "scanned_count": 2, "total_count": 2, "scan_complete": True},
        "catalog_issue_list",
        "Show ready products",
    )
    assert report["product_count"] == 2
    assert len(report["candidates"]) == 2
    assert "2 ready products" in report["message"]


def test_ready_products_partial_pass():
    results = [
        _make_product("1", "Organic Tea", is_ready=True),
        _make_product("2", "Orange Juice", is_ready=False, issues=[{"field": "description", "issue": "Missing description"}]),
    ]
    report = build_issue_report(
        {"results": results, "scanned_count": 2, "total_count": 2, "scan_complete": True},
        "catalog_issue_list",
        "Show ready products",
    )
    assert report["product_count"] == 1
    assert [p["product_id"] for p in report["candidates"]] == ["1"]


def test_ready_products_none_pass_with_clear_explanation():
    results = [
        _make_product("1", "Product A", is_ready=False, issues=[{"field": "seo_title", "issue": "Missing SEO title"}]),
        _make_product("2", "Product B", is_ready=False, issues=[{"field": "description", "issue": "Missing description"}]),
    ]
    report = build_issue_report(
        {"results": results, "scanned_count": 2, "total_count": 2, "scan_complete": True},
        "catalog_issue_list",
        "Show ready products",
    )
    assert report["product_count"] == 0
    assert report["candidates"] == []
    assert "0 ready products" in report["message"]
    assert "commerce-readiness issue" in report["message"]


def test_pagination_deduplication_prevents_double_counting():
    p1 = _make_product("101", "Product 101", is_ready=True)
    p2 = _make_product("102", "Product 102", is_ready=False, issues=[{"field": "tags", "issue": "Missing tags"}])
    report = build_issue_report(
        {"results": [p1, p1, p2], "scanned_count": 2, "total_count": 2, "scan_complete": True},
        "catalog_issue_list",
        "Show ready products",
    )
    assert report["product_count"] == 1
    assert len(report["candidates"]) == 1


def test_optimized_products_counts_only_verified_unique_products():
    audit_results = [
        _make_product("1", "Product 1", is_ready=True),
        _make_product("2", "Product 2", is_ready=False, issues=[{"field": "description", "issue": "Missing"}]),
        _make_product("3", "Product 3", is_ready=False, issues=[{"field": "seo_title", "issue": "Missing"}]),
    ]
    proposals = [
        # Product 1 has 2 verified proposals -> counts as 1 unique optimized product
        {"product_id": "1", "lifecycle_status": "verified", "approval_status": "approved", "shopify_updated": True},
        {"product_id": "1", "lifecycle_status": "verified", "approval_status": "approved", "shopify_updated": True},
        # Product 2 only has pending / rejected proposals -> must NOT count
        {"product_id": "2", "lifecycle_status": "pending", "approval_status": "pending", "shopify_updated": False},
        {"product_id": "2", "lifecycle_status": "rejected", "approval_status": "rejected", "shopify_updated": False},
    ]
    intel = build_catalog_intelligence(audit_results, proposals)
    assert intel["summary"]["total_products"] == 3
    assert intel["summary"]["ready_products"] == 1
    assert intel["summary"]["optimized_products"] == 1
