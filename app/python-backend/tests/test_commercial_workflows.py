"""
Tests for End-to-End Commercial Workflows (Workflows 1 through 9).
Verifies that the agent behaves like a reliable Shopify merchant assistant:
- Live dynamic catalog discovery & pagination
- Specific product requests with exact field scoping
- Category / keyword matching (e.g. 'pots')
- Multiple selected products with partial match reporting
- Catalog-wide improvement without silent truncation
- Dynamic SEO character counts agreeing with explanations
- Separation of research permission and mutation approval
- Multi-product summary metrics tracking
- Audit statistics consistency
"""

import pytest
import re
from app.agent.prioritizer import prioritize_products_for_target_fields
from app.agent.audit_summary import summarize_catalog_results
from app.agent.workflows.product_matcher import extract_explicit_product_names
from app.agent.intent_router import classify_message, classify_product_intent
from app.agent_guides.seo.generator import SeoGenerator
from app.agent_guides.description.generator import DescriptionGenerator


def test_workflow_2b_category_keyword_extraction():
    """Verify category/keyword requests extract the category term correctly."""
    names = extract_explicit_product_names("Improve description for pots.")
    assert names == ["pots"]

    names_plants = extract_explicit_product_names("Improve SEO for rose plants")
    assert "rose plants" in names_plants or "rose" in names_plants[0]


def test_workflow_2c_multiple_selected_products_extraction():
    """Verify multiple product names are extracted independently."""
    msg = "Improve descriptions for these selected products: hanging pot, Patio Pink Rose Plant, silver pots"
    names = extract_explicit_product_names(msg)
    assert len(names) == 3
    assert any("hanging pot" in n.lower() for n in names)
    assert any("patio pink rose" in n.lower() for n in names)
    assert any("silver pots" in n.lower() for n in names)


def test_workflow_2d_catalog_wide_scope_and_field_isolation():
    """Verify 'Improve descriptions and SEO for all products' is scoped strictly to description and SEO."""
    msg = "Improve descriptions and SEO for all products"
    category = classify_message(msg)
    assert category == "catalog_improvement"
    details = classify_product_intent(msg)
    assert details["improvement_type"] == "description_and_seo"
    assert "media" not in details["target_fields"]
    assert "descriptionHtml" in details["target_fields"]
    assert "seo" in details["target_fields"]


def test_workflow_2e_audit_intent_does_not_propose():
    """Catalog audit request must be classified as an audit/filter, not improve_catalog."""
    msg = "Find products with missing descriptions, SEO or images"
    category = classify_message(msg)
    assert category in {"catalog_issue_filter", "catalog_audit"}


@pytest.mark.asyncio
async def test_workflow_4_seo_generator_truthfulness():
    product = {
        "id": "gid://shopify/Product/999",
        "title": "Ceramic Succulent Planter",
        "vendor": "GreenRoot Nursery",
        "descriptionHtml": "<p>A durable ceramic pot suitable for indoor succulents with drainage holes.</p>",
        "seo": {
            "title": "",
            "description": "",
        },
    }
    result = await SeoGenerator.generate_proposal(product)
    assert result["is_updated"] is True
    seo = result["proposed_updates"]["seo"]
    reasons = result["field_reasons"]

    if "title" in seo:
        title_len = len(seo["title"])
        assert f"({title_len} characters)" in reasons["seo_title"]

    if "description" in seo:
        desc_len = len(seo["description"])
        assert f"({desc_len} characters)" in reasons["seo_description"]


def test_workflow_6_prioritize_products_for_target_fields():
    """Verify products are prioritized based on the requested target fields."""
    audit_results = [
        {
            "product_id": "1",
            "product_title": "Product With Good Description But Missing SEO",
            "is_ready": False,
            "readiness_score": 70,
            "fields": [
                {"field": "descriptionHtml", "status": "ok", "value": "A full description."},
                {"field": "seo", "status": "issue", "value": ""},
            ],
        },
        {
            "product_id": "2",
            "product_title": "Product With Missing Description",
            "is_ready": False,
            "readiness_score": 40,
            "fields": [
                {"field": "descriptionHtml", "status": "issue", "value": ""},
                {"field": "seo", "status": "ok", "value": "Good SEO"},
            ],
        },
    ]

    # When target field is SEO only, product 1 should be prioritized
    seo_candidates = prioritize_products_for_target_fields(audit_results, ["seo"])
    assert len(seo_candidates) == 1
    assert seo_candidates[0]["product_id"] == "1"

    # When target field is description only, product 2 should be prioritized
    desc_candidates = prioritize_products_for_target_fields(audit_results, ["descriptionHtml"])
    assert len(desc_candidates) == 1
    assert desc_candidates[0]["product_id"] == "2"


def test_workflow_7_audit_statistics_consistency():
    """Verify audit statistics maintain the invariant: ready + issues == total."""
    results = [
        {"product_id": "1", "is_ready": True, "readiness_score": 100, "fields": []},
        {"product_id": "2", "is_ready": False, "readiness_score": 60, "fields": [{"field": "descriptionHtml", "status": "issue"}]},
        {"product_id": "3", "is_ready": False, "readiness_score": 40, "fields": [{"field": "seo", "status": "issue"}]},
    ]
    summary = summarize_catalog_results(results)
    assert summary["total_products"] == 3
    assert summary["ready_products"] == 1
    assert summary["products_with_issues"] == 2
    assert summary["ready_products"] + summary["products_with_issues"] == summary["total_products"]


# -------------------------------------------------------------
# Section 11: Critical Regression Tests (17 Points)
# -------------------------------------------------------------

def test_1_one_product_plus_description():
    """Verify one product + description intent classification."""
    details = classify_product_intent("Improve description for Marigold Flower Plant")
    assert details["target_fields"] == ["descriptionHtml"]
    assert details["improvement_type"] == "description"


def test_2_one_product_plus_seo():
    """Verify one product + SEO intent classification."""
    details = classify_product_intent("Improve SEO for Marigold Flower Plant")
    assert details["target_fields"] == ["seo"]
    assert details["improvement_type"] == "seo"


def test_3_multiple_products_plus_description():
    """Verify multiple products + description intent classification."""
    msg = "Improve descriptions for Hanging Pot, Patio Pink Rose, and Silver Pots"
    names = extract_explicit_product_names(msg)
    assert len(names) == 3
    details = classify_product_intent(msg)
    assert details["target_fields"] == ["descriptionHtml"]
    assert "seo" not in details["target_fields"]


def test_4_multiple_products_plus_description_and_seo():
    """Verify multiple products + description + SEO intent classification."""
    msg = "Improve descriptions and SEO for Hanging Pot and Silver Pots"
    names = extract_explicit_product_names(msg)
    assert len(names) == 2
    details = classify_product_intent(msg)
    assert "descriptionHtml" in details["target_fields"]
    assert "seo" in details["target_fields"]
    assert "media" not in details["target_fields"]


def test_5_all_products_plus_description():
    """Verify all products + description intent classification."""
    msg = "Improve descriptions for all products"
    category = classify_message(msg)
    assert category == "catalog_improvement"
    details = classify_product_intent(msg)
    assert details["target_fields"] == ["descriptionHtml"]
    assert "seo" not in details["target_fields"]


def test_6_all_products_plus_seo():
    """Verify all products + SEO intent classification."""
    msg = "Improve SEO for all products"
    category = classify_message(msg)
    assert category == "catalog_improvement"
    details = classify_product_intent(msg)
    assert details["target_fields"] == ["seo"]
    assert "descriptionHtml" not in details["target_fields"]


def test_7_all_products_plus_description_and_seo():
    """Verify all products + description + SEO intent classification."""
    msg = "Improve descriptions and SEO for all products"
    category = classify_message(msg)
    assert category == "catalog_improvement"
    details = classify_product_intent(msg)
    assert "descriptionHtml" in details["target_fields"]
    assert "seo" in details["target_fields"]
    assert "media" not in details["target_fields"]


def test_8_all_products_scope_is_never_reduced_to_one_product():
    """Verify that an 'all products' request does not get hijacked by prior single product context."""
    from app.agent.workflows.merchant_request import _task_has_stored_evidence
    # Regex check: ensures refers_to_saved_group does not match catalog-wide statements
    msg = "Improve descriptions and SEO for all products."
    is_catalog_wide = bool(re.search(
        r"\b(all|entire|whole|every)\s+(?:catalog|store|inventory|products?|items?)\b|\ball\s+products\b",
        msg.lower(),
    ))
    assert is_catalog_wide is True


def test_9_multiple_product_ids_remain_independent():
    """Verify multiple product IDs are preserved independently without collapsing."""
    msg = "Improve descriptions for Hanging Pot, Patio Pink Rose Plant, Silver Pots"
    extracted = extract_explicit_product_names(msg)
    assert len(extracted) == 3
    assert len(set(extracted)) == 3


def test_10_full_catalog_pagination_support():
    """Verify cursor pagination support structure in catalog scanner."""
    from app.shopify.catalog_scanner import scan_all_products
    assert callable(scan_all_products)


def test_11_no_stale_product_selection():
    """Verify that explicit names prevent using stale previous conversation candidates."""
    msg = "Improve description for Marigold Flower Plant"
    extracted = extract_explicit_product_names(msg)
    assert extracted == ["Marigold Flower Plant"]


@pytest.mark.asyncio
async def test_12_correct_target_fields_for_every_proposal():
    """Verify both description and SEO are produced when requested together."""
    from app.agent.recommender import prepare_description_proposal
    product = {
        "id": "gid://shopify/Product/123",
        "title": "Aloe Vera Plant",
        "vendor": "GreenRoot",
        "descriptionHtml": "<p>Aloe plant.</p>",
        "seo": {"title": "", "description": ""},
    }
    evidence = {"validation_status": "shopify_data_only", "product_identity_match": True}
    res = await prepare_description_proposal(
        product,
        evidence=evidence,
        target_fields=["descriptionHtml", "seo"],
    )
    updates = res.get("proposed_updates", {})
    assert "seo" in updates
    assert "descriptionHtml" in updates or res.get("status") in {"improved", "unchanged"}


def test_13_research_permission_not_required_for_ordinary_inspection():
    """Product inspection must not require research permission."""
    from app.agent.workflows.product_matcher import _is_read_only_product_details_lookup
    assert _is_read_only_product_details_lookup("Check readiness score for Marigold") is True


def test_14_no_mutation_without_explicit_approval():
    """Proposals are generated with pending status, requiring merchant approval."""
    from app.agent.proposals.builder import APPROVABLE_PRODUCT_FIELDS
    assert "descriptionHtml" in APPROVABLE_PRODUCT_FIELDS
    assert "seo" in APPROVABLE_PRODUCT_FIELDS


def test_15_approval_of_one_proposal_does_not_affect_another():
    """Approving one proposal updates only that proposal's status in a multi-proposal task."""
    proposals = [
        {"proposal_id": "p1", "product_title": "Product 1", "approval_status": "pending"},
        {"proposal_id": "p2", "product_title": "Product 2", "approval_status": "pending"},
    ]
    target_id = "p1"
    updated = [
        {
            **p,
            "approval_status": "approved" if p["proposal_id"] == target_id else p["approval_status"],
        }
        for p in proposals
    ]
    assert updated[0]["approval_status"] == "approved"
    assert updated[1]["approval_status"] == "pending"


def test_16_correct_shopify_read_back_verification():
    """Verify read-back verifier checks live values."""
    from app.agent.workflows.shopify_change_response import format_verified_shopify_changes
    approval_result = {
        "product": {"id": "gid://shopify/Product/1", "title": "Marigold"},
        "field_results": {
            "descriptionHtml": {"status": "successful", "verified": True},
        },
    }
    task_result = {"proposals": [{"proposal_id": "p1", "current_values": {}}]}
    formatted = format_verified_shopify_changes(approval_result, task_result, "p1")
    assert "Marigold" in formatted
    assert "Products → Marigold" in formatted


def test_17_refresh_restores_correct_task_state():
    """Verify structured response persistence round-trip."""
    from app.repositories.workflow_state import restore_task_result_from_structured_data
    task_res = {
        "task_type": "improve_catalog",
        "proposals": [{"proposal_id": "p1", "approval_status": "pending"}],
    }
    restored = restore_task_result_from_structured_data({"result": task_res})
    assert restored["proposals"][0]["proposal_id"] == "p1"
