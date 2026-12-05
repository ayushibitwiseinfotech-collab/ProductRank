import pytest
from app.agent.intent_router import classify_message, classify_product_intent
from app.agent.workflows.product_matcher import (
    _has_explicit_product_target,
    extract_explicit_product_names,
)
from app.agent.planner import understand_merchant_request


def test_all_issues_report_only_routing():
    """Verify that 'Inspect all issues for <Product>' is report-only (action_type: inspect)."""
    msg = "Inspect all issues for Golden Money Plant"
    intent = classify_message(msg)
    prod_intent = classify_product_intent(msg)

    assert intent == "product_request"
    assert prod_intent["action_type"] == "inspect"
    assert prod_intent["improvement_type"] == "product_issues"
    assert prod_intent["target_fields"] == []


def test_improve_all_issues_routing():
    """Verify that 'Improve all issues for <Product>' triggers an all-issues mutation proposal."""
    msg = "Improve all issues for Golden Money Plant"
    intent = classify_message(msg)
    prod_intent = classify_product_intent(msg)

    assert intent == "product_request"
    assert prod_intent["action_type"] == "improve"
    assert prod_intent["improvement_type"] == "combined"
    assert set(prod_intent["target_fields"]) == {"descriptionHtml", "seo", "tags", "title", "productType", "media"}


def test_individual_field_specific_routing():
    """Verify individual product buttons trigger only their specific field."""
    field_cases = [
        ("Improve description for Golden Money Plant", "description", ["descriptionHtml"]),
        ("Improve SEO for Golden Money Plant", "seo", ["seo"]),
        ("Improve image for Golden Money Plant", "image", ["media"]),
        ("Improve title for Golden Money Plant", "title", ["title"]),
        ("Improve tags for Golden Money Plant", "tags", ["tags"]),
    ]

    for msg, expected_type, expected_fields in field_cases:
        intent = classify_message(msg)
        prod_intent = classify_product_intent(msg)
        assert intent == "product_request", f"Failed intent for: {msg}"
        assert prod_intent["action_type"] == "improve", f"Failed action_type for: {msg}"
        assert prod_intent["improvement_type"] == expected_type, f"Failed improvement_type for: {msg}"
        assert prod_intent["target_fields"] == expected_fields, f"Failed target_fields for: {msg}"


def test_bulk_field_specific_commands_routing():
    """Verify that dynamic bulk buttons preserve the active search filter scope."""
    bulk_cases = [
        ("Improve descriptions for all 45 products with description issues.", "description", ["descriptionHtml"]),
        ("Improve SEO for all 48 products with SEO issues.", "seo", ["seo"]),
        ("Improve tags for all 17 products with missing tags.", "tags", ["tags"]),
        ("Improve images for all 9 products with missing images.", "image", ["media"]),
        ("Improve titles for all 10 products with title issues.", "title", ["title"]),
    ]

    for msg, expected_type, expected_fields in bulk_cases:
        intent = classify_message(msg)
        prod_intent = classify_product_intent(msg)

        assert intent == "catalog_improvement", f"Expected catalog_improvement for '{msg}', got '{intent}'"
        assert prod_intent["action_type"] == "improve", f"Failed action_type for: {msg}"
        assert prod_intent["improvement_type"] == expected_type, f"Failed improvement_type for: {msg}"
        assert prod_intent["target_fields"] == expected_fields, f"Failed target_fields for: {msg}"


def test_bulk_all_issues_command_routing():
    """Verify separate bulk all-issues action inspects all fields for incomplete products."""
    msg = "Improve all issues for all incomplete products"
    intent = classify_message(msg)
    prod_intent = classify_product_intent(msg)

    assert intent == "catalog_improvement"
    assert prod_intent["action_type"] == "improve"
    assert prod_intent["improvement_type"] == "combined"
    assert set(prod_intent["target_fields"]) == {"descriptionHtml", "seo", "tags", "title", "productType", "media"}


def test_product_matcher_does_not_treat_bulk_filters_as_product_names():
    """Bulk action commands with filter clauses must never be extracted as product names."""
    bulk_prompts = [
        "Improve descriptions for all 45 products with description issues.",
        "Improve SEO for all 48 products with SEO issues.",
        "Improve tags for all 17 products with missing tags.",
        "Improve images for all 9 products with missing images.",
        "Improve titles for all 10 products with title issues.",
    ]

    for prompt in bulk_prompts:
        assert extract_explicit_product_names(prompt) == [], f"Should not extract product name from: {prompt}"
        assert not _has_explicit_product_target(prompt), f"Should not have explicit product target: {prompt}"


@pytest.mark.asyncio
async def test_planner_preserves_description_only_intent():
    """The planner must never silently convert a description-only bulk request into an all-fields request."""
    msg = "Improve descriptions for all 45 products with description issues."
    plan = await understand_merchant_request(msg)

    assert plan["task_type"] == "improve_catalog"
    assert plan["improvement_type"] == "description"
    assert plan["target_fields"] == ["descriptionHtml"]
