"""Comprehensive regression tests for intent detection, product intelligence, rules, and error handling."""

import httpx
import pytest

from app.agent.intent_router import classify_message, classify_product_intent
from app.agent.proposals.builder import (
    REGISTERED_PROPOSAL_SCOPES,
    build_proposal_field_assessments,
)
from app.agent.workflows.product_matcher import _product_search_text, extract_explicit_product_names
from app.agent.product_intelligence import (
    calculate_product_health_score,
    build_smart_recommendations,
    determine_smart_priority,
    summarize_improvement_tracking,
    build_catalog_intelligence,
    build_product_details_payload,
)
from app.main import app


# ---------------------------------------------------------------------------
# 1. Intent Classification & Entity Extraction Regression Tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "message,expected_intent",
    [
        ("Inspect one product", "inspect_single_product_prompt"),
        ("Inspect a product", "inspect_single_product_prompt"),
        ("Inspect multiple products with issues", "catalog_issue_list"),
        ("Inspect all products in my catalog", "catalog_audit"),
        ("Continue audit analysis", "continue_audit"),
        ("Continue audit", "continue_audit"),
        ("Find products with missing descriptions", "catalog_issue_filter"),
    ],
)
def test_intent_classification_edge_cases(message, expected_intent):
    assert classify_message(message) == expected_intent


def test_entity_extraction_excludes_scope_and_control_words():
    for msg in [
        "Inspect one product",
        "Inspect multiple products with issues",
        "Inspect all products in my catalog",
        "Continue audit analysis",
    ]:
        assert _product_search_text(msg) == ""
        assert extract_explicit_product_names(msg) == []

    # Legitimate product names and meaningful search terms must be preserved
    assert _product_search_text("Inspect Aloe Vera Plant") == "aloe vera plant"
    assert _product_search_text("Find Ceramic Flower Pot") == "ceramic flower pot"


# ---------------------------------------------------------------------------
# 2. Product Intelligence Center Unit Tests
# ---------------------------------------------------------------------------

def test_product_health_score_and_recommendations():
    weak_product = {
        "id": "gid://shopify/Product/111222333",
        "title": "Fresh Strawberry Juice",
        "descriptionHtml": "",
        "seo": {"title": "", "description": ""},
        "images": {"nodes": []},
        "tags": [],
        "productType": "",
    }
    score = calculate_product_health_score(weak_product)
    assert 0 <= score < 40

    issues = [
        {"field": "description", "issue": "Description is missing.", "action": "Add a missing product description."},
        {"field": "seo_title", "issue": "SEO title is missing.", "action": "Improve the SEO title."},
        {"field": "seo_description", "issue": "SEO description is missing.", "action": "Add a relevant meta description."},
        {"field": "images", "issue": "Product has no images.", "action": "Review product image quality."},
    ]
    recs = build_smart_recommendations(issues)
    assert len(recs) == 4
    assert recs[0]["priority"] == "critical"
    assert determine_smart_priority(score, issues) == "critical"


def test_improvement_tracking_only_counts_verified_proposals():
    proposals = [
        {
            "proposal_id": "p1",
            "product_id": "gid://shopify/Product/111222333",
            "approval_status": "pending",
            "lifecycle_status": "pending",
            "proposed_updates": {"descriptionHtml": "<p>Test</p>"},
        },
        {
            "proposal_id": "p2",
            "product_id": "gid://shopify/Product/111222333",
            "approval_status": "approved",
            "lifecycle_status": "verified",
            "verified": True,
            "approved_fields": {"seo": {"title": "Fresh Juice"}},
        },
    ]
    tracking = summarize_improvement_tracking("111222333", 72, [{"field": "description", "issue": "Description is missing."}], proposals)
    assert tracking["completed_count"] == 1
    assert tracking["latest_health_score"] == 72
    assert tracking["original_health_score"] < 72
    assert tracking["remaining_issue_count"] == 1


def test_catalog_intelligence_prioritization():
    rows = [
        {"product_id": "1", "title": "Good Item", "readiness_score": 95, "issues": []},
        {
            "product_id": "2",
            "title": "Critical Item",
            "readiness_score": 25,
            "issues": [
                {"field": "description", "issue": "Description is missing."},
                {"field": "images", "issue": "Product has no images."},
                {"field": "seo_title", "issue": "SEO title is missing."},
            ],
        },
    ]
    intel = build_catalog_intelligence(rows, [])
    assert intel["summary"]["total_products"] == 2
    assert intel["products"][0]["product_id"] == "2"
    assert intel["products"][0]["priority"] == "critical"


def test_product_details_payload_structure():
    product = {
        "id": "gid://shopify/Product/999",
        "title": "Aloe Vera Plant",
        "handle": "aloe-vera-plant",
        "status": "ACTIVE",
        "vendor": "Greenhouse",
        "productType": "Plants",
        "tags": ["indoor", "succulent"],
        "descriptionHtml": "<p>Easy care indoor plant.</p>",
        "seo": {"title": "Aloe Vera", "description": "Indoor succulent"},
        "featuredImage": {"url": "https://cdn.shopify.com/aloe.jpg", "altText": "Aloe Vera"},
        "variants": {"nodes": [{"price": "19.99", "inventoryQuantity": 12, "sku": "ALOE-1"}]},
    }
    readiness = {"readiness_score": 82, "is_ready": True, "issues": []}
    payload = build_product_details_payload(product, readiness, [])
    assert payload["product_id"] == "999"
    assert payload["title"] == "Aloe Vera Plant"
    assert payload["price"] == "19.99"
    assert payload["inventory"] == 12
    assert payload["image_url"] == "https://cdn.shopify.com/aloe.jpg"


# ---------------------------------------------------------------------------
# 3. API Endpoint Tests (Intent Routing, Details, Intelligence, Errors)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_agent_chat_inspect_one_and_continue_audit_no_shopify_search(monkeypatch):
    from app.api.v1 import agent_chat, agent_chat_routes

    for mod in (agent_chat_routes, agent_chat):
        monkeypatch.setattr(mod, "validate_conversation", lambda *a, **k: True, raising=False)
        monkeypatch.setattr(mod, "create_conversation", lambda *a, **k: "conv_test_1", raising=False)
        monkeypatch.setattr(mod, "_save_simple_chat_message", lambda *a, **k: None, raising=False)

    from app.agent import task_manager
    monkeypatch.setattr(task_manager, "get_conversation_tasks", lambda *a, **k: [])

    from app.api.v1.agent_chat_dependencies import StoreContext
    app.dependency_overrides.clear()

    async def fake_ctx():
        return StoreContext(
            application_id="app_1",
            shop_domain="test-store.myshopify.com",
            shopify_client=None,
            store_profile=None,
            connection=None,
        )

    # Override the exact require_store_context dependency callable used by both endpoints
    def _override_deps_in_routes(routes):
        for route in routes or []:
            nested_original = getattr(getattr(route, "original_router", None), "routes", None)
            if nested_original:
                _override_deps_in_routes(nested_original)
            nested_routes = getattr(route, "routes", None)
            if nested_routes:
                _override_deps_in_routes(nested_routes)

            path = getattr(route, "path", "") or ""
            if path.endswith("/agent-chat/message") or path.endswith("/agent-chat/products/{product_id}/details"):
                dependant = getattr(route, "dependant", None)
                stack = list(getattr(dependant, "dependencies", None) or [])
                while stack:
                    dep = stack.pop()
                    call = getattr(dep, "call", None)
                    qualname = getattr(call, "__qualname__", "") if call else ""
                    if call and "require_store_context" in qualname:
                        app.dependency_overrides[call] = fake_ctx
                    stack.extend(getattr(dep, "dependencies", None) or [])

    _override_deps_in_routes(app.routes)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res1 = await client.post("/api/v1/agent-chat/message", json={"message": "Inspect one product"})
            assert res1.status_code == 200
            body1 = res1.json()
            assert body1["result"]["task_type"] == "inspect_single_product_prompt"
            assert "which product" in body1["result"]["message"].lower()

            res2 = await client.post(
                "/api/v1/agent-chat/message",
                json={"message": "Continue audit analysis", "conversation_id": "conv_test_1"},
            )
            assert res2.status_code == 200
            body2 = res2.json()
            assert body2["result"]["task_type"] == "continue_audit"
            assert "no previous catalog audit" in body2["result"]["message"].lower()

            # Missing shopify client on /details returns 503 with clear message (not raw 500)
            res3 = await client.get("/api/v1/agent-chat/products/12345/details")
            assert res3.status_code == 503
            assert "unavailable" in res3.json()["detail"].lower()
    finally:
        app.dependency_overrides.clear()


def test_improve_product_intent_and_field_assessments():
    parsed = classify_product_intent("Improve this product Orange juice")
    assert parsed["action_type"] == "improve"
    for expected_field in ("descriptionHtml", "seo", "tags", "title", "media"):
        assert expected_field in parsed["target_fields"]

    product = {
        "id": "gid://shopify/Product/777",
        "title": "Orange Juice",
        "descriptionHtml": "",
        "productType": "Beverages",
        "vendor": "FreshCo",
        "tags": [],
        "seo": {"title": "", "description": ""},
        "images": {"nodes": []},
        "variants": {"nodes": [{"inventoryQuantity": 3}]},
    }
    audit = {
        "fields": [
            {"field": "title", "status": "ok"},
            {"field": "description", "status": "issue", "issue": "Description is missing."},
            {"field": "seo_title", "status": "issue", "issue": "SEO title is missing."},
            {"field": "seo_description", "status": "issue", "issue": "SEO description is missing."},
            {"field": "tags", "status": "issue", "issue": "No product tags found."},
            {"field": "product_type", "status": "ok"},
        ]
    }
    proposal = {
        "current_values": {"title": "Orange Juice", "descriptionHtml": "", "seo_title": "", "seo_description": "", "tags": []},
        "proposed_updates": {
            "descriptionHtml": "<p>Refreshing Orange Juice.</p>",
            "seo": {"title": "Orange Juice | FreshCo", "description": "Freshly bottled Orange Juice."},
            "tags": ["Beverages", "FreshCo"],
        },
        "field_reasons": {"descriptionHtml": "Added grounded description.", "seo": "Added SEO metadata."},
    }
    assessments = build_proposal_field_assessments(product, audit, proposal)
    by_key = {a["key"]: a for a in assessments}

    assert by_key["descriptionHtml"]["field_status"] == "needs_improvement"
    assert by_key["descriptionHtml"]["is_editable"] is True
    assert by_key["seo_title"]["field_status"] == "needs_improvement"
    assert by_key["seo_description"]["field_status"] == "needs_improvement"
    assert by_key["images"]["field_status"] == "recommended"
    assert by_key["images"]["is_editable"] is False
    assert by_key["inventory"]["field_status"] == "unsupported"
    assert by_key["inventory"]["is_editable"] is False
    assert REGISTERED_PROPOSAL_SCOPES == ["write_products"]


def test_low_inventory_and_seo_title_filters_and_intelligence_stats():
    from app.agent.catalog.issue_report import issue_filter_from_message
    from app.agent.catalog.issue_analyzer import matches_issue_filter

    assert classify_message("Show products with low inventory") == "catalog_issue_filter"
    assert classify_message("Find products with missing SEO titles") == "catalog_issue_filter"
    assert issue_filter_from_message("Show products with low inventory") == "low_inventory"
    assert issue_filter_from_message("Find products with missing SEO titles") == "seo_title"

    low_inv_prod = {
        "product_id": "10",
        "title": "Aloe",
        "status": "ACTIVE",
        "price": "12.00",
        "inventory": 2,
        "readiness_score": 80,
        "issues": [{"field": "seo_title", "issue": "SEO title is missing."}],
    }
    healthy_prod = {
        "product_id": "11",
        "title": "Fern",
        "status": "DRAFT",
        "price": "18.00",
        "inventory": 40,
        "readiness_score": 95,
        "issues": [],
    }
    assert matches_issue_filter(low_inv_prod, "low_inventory") is True
    assert matches_issue_filter(healthy_prod, "low_inventory") is False
    assert matches_issue_filter(low_inv_prod, "seo_title") is True

    intel = build_catalog_intelligence([low_inv_prod, healthy_prod], [])
    s = intel["summary"]
    assert s["total_products"] == 2
    assert s["optimized_products"] == 0
    assert s["active_products"] == 1
    assert s["draft_products"] == 1
    assert s["missing_seo_titles"] == 1
    assert s["low_inventory"] == 1


def test_exact_product_selection_never_substitutes_stale_candidate():
    from app.agent.workflows.product_selection import referenced_selected_candidate
    from app.agent.auditor import audit_product

    stale_candidates = [
        {
            "product_id": "gid://shopify/Product/15538517803243",
            "product_title": "apple juice",
        }
    ]
    # Fresh explicit product request with a different ID must NOT be hijacked by stale apple juice candidate
    matched, candidate = referenced_selected_candidate(
        "Inspect product Classic Coca Cola Soda (product ID 15403641602283)",
        stale_candidates,
    )
    assert matched is False
    assert candidate is None

    # Exact ID match inside candidates still works
    matched_exact, candidate_exact = referenced_selected_candidate(
        "15538517803243",
        stale_candidates,
    )
    assert matched_exact is True
    assert candidate_exact["product_title"] == "apple juice"

    # Variants and images extracted safely without exposing variant IDs
    coca_cola = {
        "id": "gid://shopify/Product/15403641602283",
        "title": "Classic Coca Cola Soda",
        "handle": "classic-coca-cola-soda",
        "status": "ACTIVE",
        "featuredImage": {"url": "https://cdn.shopify.com/coke.jpg", "altText": "Coke"},
        "images": {"nodes": [{"id": "img1", "url": "https://cdn.shopify.com/coke.jpg", "altText": "Coke"}]},
        "variants": {
            "nodes": [
                {
                    "id": "gid://shopify/ProductVariant/9991",
                    "title": "250 ml",
                    "price": "1.99",
                    "inventoryQuantity": 50,
                    "availableForSale": True,
                    "selectedOptions": [{"name": "Size", "value": "250 ml"}],
                },
                {
                    "id": "gid://shopify/ProductVariant/9992",
                    "title": "500 ml",
                    "price": "2.99",
                    "inventoryQuantity": 20,
                    "availableForSale": True,
                    "selectedOptions": [{"name": "Size", "value": "500 ml"}],
                },
            ]
        },
    }
    audited = audit_product(coca_cola)
    assert audited["image_url"] == "https://cdn.shopify.com/coke.jpg"
    assert len(audited["variants"]) == 2
    assert audited["variants"][0]["title"] == "250 ml"
    assert audited["variants"][0]["price"] == "1.99"
    assert "id" not in audited["variants"][0]


def test_individual_optimization_modes_and_price_assessment():
    seo_only = classify_product_intent("Improve SEO for Lemon-Lime Sparkling Soda")
    assert seo_only["improvement_type"] == "seo"
    assert seo_only["target_fields"] == ["seo"]

    desc_only = classify_product_intent("Improve description for Lemon-Lime Sparkling Soda")
    assert desc_only["improvement_type"] == "description"
    assert desc_only["target_fields"] == ["descriptionHtml"]

    title_only = classify_product_intent("Improve title for Lemon-Lime Sparkling Soda")
    assert title_only["improvement_type"] == "title"
    assert title_only["target_fields"] == ["title"]

    image_only = classify_product_intent("Improve image for Lemon-Lime Sparkling Soda")
    assert image_only["improvement_type"] == "image"
    assert image_only["target_fields"] == ["media"]

    tags_only = classify_product_intent("Improve tags for Lemon-Lime Sparkling Soda")
    assert tags_only["improvement_type"] == "tags"
    assert tags_only["target_fields"] == ["tags"]

    price_only = classify_product_intent("Inspect price for Lemon-Lime Sparkling Soda")
    assert price_only["improvement_type"] == "price"
    assert price_only["target_fields"] == ["price"]
    assert price_only["action_type"] == "inspect"

    all_issues = classify_product_intent("Fix all issues for Lemon-Lime Sparkling Soda")
    assert all_issues["improvement_type"] == "combined"
    assert set(all_issues["target_fields"]) == {"descriptionHtml", "seo", "tags", "title", "media", "productType"}


def test_whitelist_and_post_mutation_verification_protection():
    from app.agent.proposals.builder import APPROVABLE_PRODUCT_FIELDS
    from app.agent.proposals.verifier import _compare_approved_fields

    # Price, inventory, and variants must never be in approvable mutation whitelist
    for protected in ("price", "inventory", "variants"):
        assert protected not in APPROVABLE_PRODUCT_FIELDS

    # Post-mutation verification detects when Shopify did not apply the approved update
    field_results = _compare_approved_fields(
        {"id": "gid://shopify/Product/777", "seo": {"title": "Old Unchanged Title", "description": ""}},
        {"seo": {"title": "Expected SEO Title"}},
    )
    assert field_results["seo.title"]["status"] == "failed"
    assert field_results["seo.title"]["expected"] == "Expected SEO Title"


def test_approved_but_unverified_proposal_is_not_counted_as_optimized():
    proposals = [
        {
            "product_id": "123",
            "approval_status": "approved",
            "shopify_updated": True,
            "lifecycle_status": "approved",
            "verified": False,
        }
    ]

    tracking = summarize_improvement_tracking(
        "123",
        80,
        [],
        proposals,
    )

    assert tracking["completed_count"] == 0
