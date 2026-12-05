import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.agent.auditor import audit_product  # noqa: E402
from app.agent.product_intelligence import (  # noqa: E402
    build_catalog_intelligence,
    classify_product_health_category,
)


def _make_healthy_audit(idx: int, *, with_minor_barcode_issue: bool = False) -> dict:
    issues = []
    if with_minor_barcode_issue:
        issues.append({"field": "barcode", "issue": "1 variant(s) have no barcode."})
    return {
        "product_id": str(1000 + idx),
        "product_title": f"Healthy Product {idx}",
        "handle": f"healthy-product-{idx}",
        "status": "ACTIVE",
        "price": "24.00",
        "inventory": 25,
        "readiness_score": 92,
        "is_ready": not with_minor_barcode_issue,
        "description_missing": False,
        "images_missing": False,
        "seo_title_status": "ok",
        "seo_description_status": "ok",
        "issues": issues,
    }


def _make_warning_audit(idx: int) -> dict:
    return {
        "product_id": str(2000 + idx),
        "product_title": f"Warning Product {idx}",
        "handle": f"warning-product-{idx}",
        "status": "ACTIVE",
        "price": "19.00",
        "inventory": 15,
        "readiness_score": 68,
        "is_ready": False,
        "description_missing": False,
        "images_missing": False,
        "seo_title_status": "issue",
        "seo_description_status": "ok",
        "issues": [{"field": "seo_title", "issue": "SEO title is missing."}],
    }


def _make_critical_audit(idx: int) -> dict:
    return {
        "product_id": str(3000 + idx),
        "product_title": f"Critical Product {idx}",
        "handle": f"critical-product-{idx}",
        "status": "ACTIVE",
        "price": "14.00",
        "inventory": 10,
        "readiness_score": 32,
        "is_ready": False,
        "description_missing": True,
        "images_missing": False,
        "seo_title_status": "issue",
        "seo_description_status": "issue",
        "issues": [
            {"field": "description", "issue": "Product description is missing."},
            {"field": "seo_title", "issue": "SEO title is missing."},
            {"field": "seo_description", "issue": "Meta description is missing."},
        ],
    }


def test_scenario_a_100_products_10_43_47_split():
    rows = (
        [_make_critical_audit(i) for i in range(10)]
        + [_make_warning_audit(i) for i in range(43)]
        + [_make_healthy_audit(i) for i in range(47)]
    )
    result = build_catalog_intelligence(rows)
    summary = result["summary"]

    assert summary["total_audited"] == 100
    assert summary["total_products"] == 100
    assert summary["critical_products"] == 10
    assert summary["warning_products"] == 43
    assert summary["healthy_products"] == 47
    assert (
        summary["critical_products"]
        + summary["warning_products"]
        + summary["healthy_products"]
        == summary["total_audited"]
    )
    assert summary["catalog_status"] == "Critical"
    assert "10 critical" in summary["recommended_action"]
    assert "43 warning" in summary["recommended_action"]


def test_scenario_b_100_healthy_products():
    rows = [_make_healthy_audit(i) for i in range(100)]
    result = build_catalog_intelligence(rows)
    summary = result["summary"]

    assert summary["total_audited"] == 100
    assert summary["critical_products"] == 0
    assert summary["warning_products"] == 0
    assert summary["healthy_products"] == 100
    assert summary["catalog_status"] == "Healthy"
    assert "healthy" in summary["recommended_action"].lower()


def test_scenario_c_20_30_50_with_minor_non_core_issues():
    rows = (
        [_make_critical_audit(i) for i in range(20)]
        + [_make_warning_audit(i) for i in range(30)]
        + [_make_healthy_audit(i, with_minor_barcode_issue=True) for i in range(50)]
    )
    result = build_catalog_intelligence(rows)
    summary = result["summary"]

    assert summary["total_audited"] == 100
    assert summary["critical_products"] == 20
    assert summary["warning_products"] == 30
    assert summary["healthy_products"] == 50


def test_scenario_d_single_product_three_issues_and_duplicates_counted_once():
    single = _make_critical_audit(1)
    duplicate = dict(single)
    result = build_catalog_intelligence([single, duplicate])
    summary = result["summary"]

    assert summary["total_audited"] == 1
    assert summary["critical_products"] == 1
    assert summary["warning_products"] == 0
    assert summary["healthy_products"] == 0
    assert len(result["products"]) == 1
    assert result["products"][0]["health_category"] == "critical"


def test_scenario_e_verified_shopify_update_recalculates_health_to_healthy():
    before_product = {
        "id": "gid://shopify/Product/9901",
        "title": "Premium Citrus Soda Glass Bottle",
        "handle": "premium-citrus-soda-glass-bottle",
        "status": "ACTIVE",
        "descriptionHtml": "",
        "seo": {"title": "", "description": ""},
        "vendor": "AyuSplash",
        "productType": "Beverages",
        "category": {"id": "gid://shopify/TaxonomyCategory/fb-1", "name": "Soda"},
        "tags": ["citrus", "soda"],
        "metafields": {"nodes": [{"namespace": "custom", "key": "flavor", "value": "Citrus"}]},
        "featuredImage": {"url": "https://cdn.shopify.com/citrus.jpg"},
        "images": {"nodes": [{"url": "https://cdn.shopify.com/citrus.jpg", "altText": "Citrus Soda Bottle"}]},
        "variants": {
            "nodes": [
                {
                    "price": "7.50",
                    "inventoryQuantity": 50,
                    "sku": "CIT-01",
                    "barcode": "123456",
                    "inventoryItem": {"tracked": True},
                    "weight": 250,
                }
            ]
        },
    }
    before_audit = audit_product(before_product)
    before_intel = build_catalog_intelligence([before_audit])
    assert before_intel["summary"]["critical_products"] == 1
    assert before_intel["summary"]["healthy_products"] == 0

    after_product = {
        **before_product,
        "descriptionHtml": (
            "<p>Crafted with real sun-ripened citrus juice and crisp sparkling water in a recyclable "
            "250ml glass bottle. Refreshing, balanced, and lightly carbonated for everyday enjoyment, "
            "chilled lunches, social gatherings, and mindful refreshment without artificial preservatives "
            "or heavy syrups.</p>"
        ),
        "seo": {
            "title": "Premium Citrus Soda Glass Bottle | AyuSplash Craft Drink",
            "description": (
                "Enjoy AyuSplash Premium Citrus Soda in a 250ml glass bottle. "
                "Crisp sparkling citrus flavor made with natural ingredients."
            ),
        },
    }
    after_audit = audit_product(after_product)
    after_intel = build_catalog_intelligence([after_audit])

    assert after_intel["summary"]["total_audited"] == 1
    assert after_intel["summary"]["critical_products"] == 0
    assert after_intel["summary"]["warning_products"] == 0
    assert after_intel["summary"]["healthy_products"] == 1
    assert after_intel["products"][0]["health_category"] == "healthy"
    assert (
        after_intel["summary"]["average_health_score"]
        > before_intel["summary"]["average_health_score"]
    )




def test_auditor_fields_produce_weighted_health_score_not_readiness_score():
    # Mirrors the normalized fields returned by audit_product().
    # A missing barcode affects audit completeness, not core product health.
    row = {
        "product_id": "9001",
        "title": "Premium Citrus Sparkling Juice",
        "product_title": "Premium Citrus Sparkling Juice",
        "handle": "premium-citrus-sparkling-juice",
        "status": "ACTIVE",
        "readiness_score": 55,
        "is_ready": False,
        "image_url": "https://cdn.shopify.com/citrus.jpg",
        "image_alt_text": "Premium Citrus Sparkling Juice bottle",
        "description_missing": False,
        "images_missing": False,
        "seo_title_status": "ok",
        "seo_description_status": "ok",
        "issues": [
            {"field": "barcode", "issue": "Barcode is missing."}
        ],
        "fields": [
            {"field": "title", "value": "Premium Citrus Sparkling Juice", "status": "ok"},
            {
                "field": "description",
                "value": {
                    "text": " ".join(["Fresh citrus sparkling juice"] * 55),
                    "word_count": 55,
                },
                "status": "ok",
            },
            {"field": "category", "value": "Beverages", "status": "ok"},
            {"field": "product_type", "value": "Juice", "status": "ok"},
            {"field": "tags", "value": ["citrus", "juice"], "status": "ok"},
            {
                "field": "seo_title",
                "value": "Premium Citrus Sparkling Juice | AyuSplash",
                "status": "ok",
            },
            {
                "field": "seo_description",
                "value": "Enjoy refreshing premium citrus sparkling juice from AyuSplash. " * 2,
                "status": "ok",
            },
        ],
    }

    result = build_catalog_intelligence([row])
    summary = result["summary"]
    product = result["products"][0]

    assert product["readiness_score"] == 55
    assert product["health_score"] == 100
    assert product["health_category"] == "healthy"
    assert summary["healthy_products"] == 1
    assert summary["warning_products"] == 0
    assert summary["critical_products"] == 0


def test_minor_non_core_issue_does_not_force_warning():
    row = _make_healthy_audit(999, with_minor_barcode_issue=True)

    assert row["is_ready"] is False

    result = build_catalog_intelligence([row])
    product = result["products"][0]

    assert product["health_category"] == "healthy"
    assert result["summary"]["healthy_products"] == 1
    assert result["summary"]["warning_products"] == 0

def test_scenario_f_unevaluated_products_never_classified_healthy():
    rows = [
        {"product_id": "5001", "title": "Errored Product", "evaluation_error": True},
        {"product_id": "5002", "title": "Missing Score Product"},
        {"product_id": "5003", "title": "Explicit Unevaluated", "unevaluated": True, "readiness_score": 95},
    ]
    result = build_catalog_intelligence(rows)
    summary = result["summary"]

    assert summary["total_audited"] == 0
    assert summary["healthy_products"] == 0
    assert summary["unevaluated_products"] == 3
    assert summary["catalog_status"] == "No Audit Data"
    assert classify_product_health_category(95, [], {"unevaluated": True}) == "unevaluated"
