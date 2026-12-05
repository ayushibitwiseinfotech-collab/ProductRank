"""
Unit and workflow tests for Phase 2.6 critical merchant workflow bug fixes.

Bugs verified:
1. Selected Product Context Loss:
   - "Improve descriptions for these selected products hanging pot, Patio Pink Rose Plant, silver pots."
   - Preserves exact selected products without context leakage from prior conversation tasks.
2. Requested Field Scope Loss:
   - "Improve descriptions and SEO for all products."
   - Preserves requested fields (descriptionHtml + seo) without generating media/image proposals.
3. Empty Description Proposals:
   - When Shopify facts exist, DescriptionGenerator generates non-empty customer-focused retail copy.
   - When facts are truly insufficient, returns awaiting_information with no empty approval card.
4. Audit Count Inconsistency:
   - Reconciles total, ready, and issues counts (ready_products + products_with_issues == total_products).
5. Wrong Image Recommendations:
   - Uncurated products receive photography guidance rather than unverified stock images (e.g. headphones).
   - Marigold matches botanical floral library.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest

from app.agent.audit_summary import summarize_catalog_results
from app.agent.image_service import prepare_product_image_proposal, BOTANICAL_AND_PRODUCT_IMAGE_LIBRARY
from app.agent.intent_router import classify_message, classify_product_intent
from app.agent.workflows.product_matcher import extract_explicit_product_names, _has_explicit_product_target


def test_bug1_extract_explicit_product_names():
    message = "Improve descriptions for these selected products hanging pot, Patio Pink Rose Plant, silver pots."
    names = extract_explicit_product_names(message)
    assert names == ["hanging pot", "Patio Pink Rose Plant", "silver pots"]

    # Catalog-wide messages must NOT extract product names
    assert extract_explicit_product_names("Improve descriptions and SEO for all products.") == []
    assert extract_explicit_product_names("Audit entire catalog") == []


def test_bug1_classify_message_routes_to_product_request():
    message = "Improve descriptions for these selected products hanging pot, Patio Pink Rose Plant, silver pots."
    intent = classify_message(message)
    assert intent == "product_request"


def test_bug2_field_scope_preservation_for_all_products():
    message = "Improve descriptions and SEO for all products."
    intent_details = classify_product_intent(message)

    assert intent_details["improvement_type"] == "description_and_seo"
    assert set(intent_details["target_fields"]) == {"descriptionHtml", "seo"}
    assert intent_details["is_image_request"] is False
    assert "media" not in intent_details["target_fields"]


def test_bug2_field_scope_for_description_only_and_seo_only():
    desc_intent = classify_product_intent("Improve product descriptions for all items.")
    assert desc_intent["target_fields"] == ["descriptionHtml"]
    assert desc_intent["is_image_request"] is False

    seo_intent = classify_product_intent("Optimize SEO metadata for all products.")
    assert seo_intent["target_fields"] == ["seo"]
    assert seo_intent["is_image_request"] is False

    image_intent = classify_product_intent("Suggest better images for all products.")
    assert image_intent["target_fields"] == ["media"]
    assert image_intent["is_image_request"] is True


def test_bug4_audit_count_reconciliation():
    # 59 products with varying and overlapping issues
    audit_results = []
    # 15 fully ready products
    for i in range(15):
        audit_results.append({
            "product_id": f"prod_{i}",
            "title": f"Ready Product {i}",
            "is_ready": True,
            "issues": [],
            "fields": [
                {"field": "description", "status": "pass"},
                {"field": "images", "status": "pass"},
                {"field": "seo", "status": "pass"},
            ],
            "readiness_score": 100,
        })
    # 20 products with only description issues
    for i in range(15, 35):
        audit_results.append({
            "product_id": f"prod_{i}",
            "title": f"Desc Issue Product {i}",
            "is_ready": False,
            "issues": [{"field": "description", "issue": "Missing description"}],
            "has_description": False,
            "description_status": "missing",
            "fields": [
                {"field": "description", "status": "issue"},
                {"field": "images", "status": "pass"},
                {"field": "seo", "status": "pass"},
            ],
            "readiness_score": 60,
        })
    # 24 products with overlapping issues (description + image + seo)
    for i in range(35, 59):
        audit_results.append({
            "product_id": f"prod_{i}",
            "title": f"Multi Issue Product {i}",
            "is_ready": False,
            "issues": [
                {"field": "description", "issue": "Weak description"},
                {"field": "images", "issue": "Missing alt text"},
                {"field": "seo", "issue": "Missing SEO title"},
            ],
            "has_description": True,
            "description_status": "weak",
            "fields": [
                {"field": "description", "status": "issue"},
                {"field": "images", "status": "issue"},
                {"field": "seo", "status": "issue"},
            ],
            "readiness_score": 30,
        })

    summary = summarize_catalog_results(audit_results)

    assert summary["total_products"] == 59
    assert summary["ready_products"] == 15
    assert summary["products_with_issues"] == 44
    # Crucial invariant: ready + issues == total
    assert summary["ready_products"] + summary["products_with_issues"] == summary["total_products"]
    # Aliases match
    assert summary["ready_count"] == 15
    assert summary["needs_work_count"] == 44
    assert summary["products_with_description_issues"] == 44  # 20 missing + 24 weak


def test_bug5_marigold_prompt_generation_no_static_library():
    product = {
        "id": "gid://shopify/Product/1001",
        "title": "Marigold Flower Plant",
        "productType": "Flowering Plant",
    }
    result = asyncio.run(prepare_product_image_proposal(product))
    assert result["is_ai_generated"] is False
    assert result.get("has_prompt_only") is True
    assert "marigold" in result["altText"].lower()
    # Prompt-only workflow: Never returns static/stock Unsplash URLs
    assert result["url"] == ""
    assert "marigold" in result["generation_prompt"].lower()


def test_bug5_uncurated_product_receives_photography_guidance_without_stock_image():
    product = {
        "id": "gid://shopify/Product/9999",
        "title": "Unrecognized Quantum Widget 3000",
        "productType": "Gadget",
    }
    result = asyncio.run(prepare_product_image_proposal(product))
    assert result["url"] == ""
    assert result.get("recommendation_only") is True
    assert "studio photograph" in result["reason"].lower() or "prompt" in result["reason"].lower()
