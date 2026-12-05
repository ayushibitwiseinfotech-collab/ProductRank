import pytest
from app.agent.catalog.issue_report import issue_filter_from_message, build_issue_report
from app.agent.catalog.issue_analyzer import matches_issue_filter, to_issue_product
from app.agent.audit_summary import summarize_catalog_results

def test_issue_filter_from_message_categorization():
    # Missing description queries
    missing_queries = [
        "Find products with missing descriptions.",
        "Show products without descriptions.",
        "Which products have empty descriptions?",
        "Find products where the description is missing.",
        "List products with no description.",
        "Find products where the description is miss",
        "miss description",
        "missing descrption",
    ]
    for q in missing_queries:
        assert issue_filter_from_message(q) == "missing_description", f"Failed for query: {q}"

    # Weak description queries
    weak_queries = [
        "Find products with weak descriptions.",
        "Show me products that have weak descriptions.",
        "Which products have weak descriptions?",
        "Find products where the description is weak.",
        "List products with poor descriptions.",
        "Show products with low-quality descriptions.",
        "weak descripton",
    ]
    for q in weak_queries:
        assert issue_filter_from_message(q) == "weak_description", f"Failed for query: {q}"

    # Combined description queries
    combined_queries = [
        "Find products with description issues.",
        "Show products with description problems.",
    ]
    for q in combined_queries:
        assert issue_filter_from_message(q) == "description", f"Failed for query: {q}"

    # SEO queries
    seo_queries = [
        "Find products with SEO issues.",
        "Find products where the SEO is weak.",
        "weak seo",
    ]
    for q in seo_queries:
        assert issue_filter_from_message(q) == "seo", f"Failed for query: {q}"

    # Image queries
    assert issue_filter_from_message("Find products with missing images.") == "images"
    # Tag queries
    assert issue_filter_from_message("Find products with missing tags.") == "tags"
    assert issue_filter_from_message("missing tage") == "tags"


def test_matches_issue_filter_distinguishes_missing_vs_weak():
    empty_desc_prod = {
        "product_id": "gid://shopify/Product/1",
        "title": "Empty Desc Product",
        "has_description": False,
        "description_status": "missing",
        "fields": [{"field": "description", "value": {"text": ""}, "issue": "Description is missing."}],
        "issues": [{"field": "description", "issue": "Description is missing.", "action": "Generate description"}],
    }

    weak_desc_prod = {
        "product_id": "gid://shopify/Product/2",
        "title": "Weak Desc Product",
        "has_description": True,
        "description_status": "weak",
        "fields": [{"field": "description", "value": {"text": "A good plant"}, "issue": "Description is weak or brief (3 words; minimum 30 recommended)."}],
        "issues": [{"field": "description", "issue": "Description is weak or brief (3 words; minimum 30 recommended).", "action": "Expand description"}],
    }

    seo_issue_prod = {
        "product_id": "gid://shopify/Product/3",
        "title": "SEO Issue Product",
        "has_description": True,
        "description_status": "ok",
        "fields": [{"field": "seo_title", "value": "", "issue": "SEO title missing."}],
        "issues": [{"field": "seo_title", "issue": "SEO title missing.", "action": "Generate SEO title"}],
    }

    # Empty desc product checks
    assert matches_issue_filter(empty_desc_prod, "missing_description") is True
    assert matches_issue_filter(empty_desc_prod, "weak_description") is False
    assert matches_issue_filter(empty_desc_prod, "description") is True
    assert matches_issue_filter(empty_desc_prod, "seo") is False

    # Weak desc product checks
    assert matches_issue_filter(weak_desc_prod, "missing_description") is False
    assert matches_issue_filter(weak_desc_prod, "weak_description") is True
    assert matches_issue_filter(weak_desc_prod, "description") is True
    assert matches_issue_filter(weak_desc_prod, "seo") is False

    # SEO product checks
    assert matches_issue_filter(seo_issue_prod, "missing_description") is False
    assert matches_issue_filter(seo_issue_prod, "weak_description") is False
    assert matches_issue_filter(seo_issue_prod, "description") is False
    assert matches_issue_filter(seo_issue_prod, "seo") is True


def test_build_issue_report_counts_and_messages():
    audit_report = {
        "scanned_count": 64,
        "total_count": 64,
        "scan_complete": True,
        "results": [
            {
                "product_id": f"gid://shopify/Product/{i}",
                "title": f"Product {i}",
                "has_description": False if i <= 10 else True,
                "description_status": "missing" if i <= 10 else ("weak" if 11 <= i <= 18 else "ok"),
                "readiness_score": 40.0 if i <= 18 else 85.0,
                "fields": [
                    {
                        "field": "description",
                        "value": {"text": "" if i <= 10 else ("Short" if i <= 18 else "Long proper description")},
                        "issue": "Description is missing." if i <= 10 else ("Description is weak or brief" if i <= 18 else None),
                    }
                ],
                "issues": [
                    {"field": "description", "issue": "Description is missing." if i <= 10 else "Description is weak or brief"}
                ] if i <= 18 else [],
            }
            for i in range(1, 65)
        ]
    }

    # Missing description test
    rep_missing = build_issue_report(audit_report, "catalog_issue_filter", "Find products with missing descriptions.")
    assert rep_missing["message"] == "I found 10 products with missing descriptions out of 64 products inspected."
    assert len(rep_missing["audit_results"]) == 10
    assert rep_missing["issue_filter"] == "missing_description"
    assert rep_missing["filterField"] == "missing_description"

    # Weak description test
    rep_weak = build_issue_report(audit_report, "catalog_issue_filter", "Find products with weak descriptions.")
    assert rep_weak["message"] == "I found 8 products with weak descriptions out of 64 products inspected."
    assert len(rep_weak["audit_results"]) == 8
    assert rep_weak["issue_filter"] == "weak_description"

    # Description issues test (combined)
    rep_desc = build_issue_report(audit_report, "catalog_issue_filter", "Show products with description issues.")
    assert rep_desc["message"] == "I found 18 products with description issues out of 64 products inspected."
    assert len(rep_desc["audit_results"]) == 18
    assert rep_desc["issue_filter"] == "description"
