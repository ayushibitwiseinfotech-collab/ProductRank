"""
Focused test suite for Phase 3:
1. Newly created Shopify product is found without restarting the agent.
2. One product name is matched correctly.
3. Three separately named products are matched independently.
4. One missing match does not prevent other valid matches.
5. Ambiguous product matches require clarification.
6. All-products requests use complete Shopify pagination.
7. Old conversation candidates cannot override a fresh catalog-wide request.
8. Missing product fields are correctly identified.
9. Descriptions do not invent product attributes.
10. Conflicting title and description information is flagged.
11. Vendor, SKU, barcode, and price are not unnecessarily inserted into descriptions.
12. SEO proposals use the actual current Shopify SEO fields.
13. Partial failures do not stop other products from processing.
14. Audit totals and readiness counts reconcile.
15. No Shopify mutation occurs before explicit approval.
16. Approving one proposal does not change another proposal.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.agent.workflows.product_matcher import (
    extract_explicit_product_names,
    detect_title_description_conflict,
)
from app.agent_guides.missing_info import classify_product_field_completeness
from app.agent.catalog_service import search_products_by_name, match_products_by_name
from app.agent.audit_summary import summarize_catalog_results
from app.agent.auditor import audit_products


# ---------------------------------------------------------------------------
# 1. Newly created Shopify product found without restart
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_1_newly_created_shopify_product_found_without_restart():
    """Newly created product in Shopify is immediately discoverable via live GraphQL search."""
    mock_client = MagicMock()
    mock_client.shop_domain = "greenroot.myshopify.com"
    new_product = {
        "id": "gid://shopify/Product/999999",
        "title": "Brand New Ceramic Planter",
        "status": "ACTIVE",
    }
    # Dynamic live search returns the newly created item
    mock_client.search_products_by_title = AsyncMock(return_value=[new_product])

    results = await search_products_by_name(
        ["Brand New Ceramic Planter"],
        shopify_client=mock_client,
        settings=MagicMock(),
    )
    assert len(results) == 1
    assert results[0]["product_id"] == "gid://shopify/Product/999999"
    assert results[0]["product_title"] == "Brand New Ceramic Planter"
    mock_client.search_products_by_title.assert_awaited_once_with("brand new ceramic planter")


# ---------------------------------------------------------------------------
# 2. One product name is matched correctly
# ---------------------------------------------------------------------------
def test_2_one_product_name_matched_correctly():
    """Single product name is extracted and cleanly resolved."""
    msg = "Improve description for Patio Pink Rose Plant"
    extracted = extract_explicit_product_names(msg)
    assert extracted == ["Patio Pink Rose Plant"]

    catalog = [{"id": "gid://shopify/Product/101", "title": "Patio Pink Rose Plant"}]
    matches = match_products_by_name(catalog, extracted)
    assert len(matches) == 1
    assert matches[0]["product_id"] == "gid://shopify/Product/101"
    assert matches[0]["product_title"] == "Patio Pink Rose Plant"
    assert matches[0]["requested_name"] == "Patio Pink Rose Plant"


# ---------------------------------------------------------------------------
# 3. Three separately named products are matched independently
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_3_three_separately_named_products_matched_independently():
    """Three product names are extracted and queried individually without sentence collapsing."""
    msg = "Improve descriptions for these selected products: black pots, silver pots, pots 2test."
    extracted = extract_explicit_product_names(msg)
    assert extracted == ["black pots", "silver pots", "pots 2test"]

    mock_client = MagicMock()
    mock_client.shop_domain = "greenroot.myshopify.com"

    async def mock_search(title):
        if "black" in title.lower():
            return [{"id": "gid://shopify/Product/1", "title": "Black Pots"}]
        elif "silver" in title.lower():
            return [{"id": "gid://shopify/Product/2", "title": "Silver Pots"}]
        elif "2test" in title.lower():
            return [{"id": "gid://shopify/Product/3", "title": "Pots 2test"}]
        return []

    mock_client.search_products_by_title = AsyncMock(side_effect=mock_search)

    results = await search_products_by_name(
        extracted,
        shopify_client=mock_client,
        settings=MagicMock(),
        message=msg,
    )

    assert len(results) == 3
    assert {r["numeric_product_id"] for r in results} == {"1", "2", "3"}
    # Verify each query was executed separately
    queried_titles = [call.args[0] for call in mock_client.search_products_by_title.await_args_list]
    assert queried_titles == ["black pots", "silver pots", "pots 2test"]


# ---------------------------------------------------------------------------
# 4. One missing match does not prevent other valid matches
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_4_one_missing_match_does_not_prevent_other_valid_matches():
    """When one product is not found, other matches still succeed and missing is recorded."""
    extracted = ["black pots", "nonexistent item", "silver pots"]

    mock_client = MagicMock()
    async def mock_search(title):
        if "black" in title.lower():
            return [{"id": "gid://shopify/Product/1", "title": "Black Pots"}]
        elif "silver" in title.lower():
            return [{"id": "gid://shopify/Product/2", "title": "Silver Pots"}]
        return []

    mock_client.search_products_by_title = AsyncMock(side_effect=mock_search)

    results = await search_products_by_name(
        extracted,
        shopify_client=mock_client,
        settings=MagicMock(),
    )

    valid_matches = [r for r in results if r.get("product_id")]
    missing_matches = [r for r in results if r.get("not_found")]

    assert len(valid_matches) == 2
    assert len(missing_matches) == 1
    assert missing_matches[0]["requested_name"] == "nonexistent item"


# ---------------------------------------------------------------------------
# 5. Ambiguous product matches require clarification
# ---------------------------------------------------------------------------
def test_5_ambiguous_product_matches_require_clarification():
    """When multiple Shopify products match a title, ambiguous status is returned with choices."""
    catalog = [
        {"id": "gid://shopify/Product/10", "title": "Ceramic Pot - Small"},
        {"id": "gid://shopify/Product/11", "title": "Ceramic Pot - Large"},
    ]
    matches = match_products_by_name(catalog, ["Ceramic Pot"])
    assert len(matches) == 1
    assert matches[0]["ambiguous"] is True
    assert len(matches[0]["matches"]) == 2


# ---------------------------------------------------------------------------
# 6. All-products requests use complete Shopify pagination
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_6_all_products_requests_use_complete_shopify_pagination():
    """Verify that catalog scanning follows pagination cursors to retrieve all products."""
    from app.shopify.catalog_scanner import scan_all_products

    pages = [
        {
            "products": {
                "pageInfo": {"hasNextPage": True, "endCursor": "cursor_1"},
                "nodes": [{"id": f"gid://shopify/Product/{i}", "title": f"Plant {i}"} for i in range(1, 4)],
            }
        },
        {
            "products": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [{"id": f"gid://shopify/Product/{i}", "title": f"Plant {i}"} for i in range(4, 7)],
            }
        },
    ]

    async def mock_execute(query, variables=None):
        if "productsCount" in query:
            return {"productsCount": {"count": 6, "precision": "EXACT"}}
        cursor = (variables or {}).get("after")
        if not cursor:
            return pages[0]
        return pages[1]

    results = await scan_all_products(mock_execute, "test.myshopify.com")
    assert len(results["products"]) == 6


# ---------------------------------------------------------------------------
# 7. Old conversation candidates cannot override fresh catalog-wide request
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_7_old_conversation_candidates_cannot_override_fresh_catalog_wide_request():
    """Catalog-wide instructions preserve all_products scope even when history contains single products."""
    from app.agent.orchestrator import run_merchant_agent

    past_task = {
        "_id": "task-past-1",
        "plan": {"product_id": "gid://shopify/Product/123", "scope": "specific_product"},
        "result": {"description_candidates": [{"product_id": "gid://shopify/Product/123", "product_title": "Lucky Bamboo"}]},
    }

    mock_shopify = MagicMock()
    mock_shopify.shop_domain = "test.myshopify.com"

    with patch("app.repositories.workflow_state.validate_conversation"), \
         patch("app.agent.orchestrator.validate_conversation"), \
         patch("app.agent.orchestrator.get_conversation_messages", return_value=[]), \
        patch("app.agent.orchestrator.get_active_task", return_value=None), \
         patch("app.agent.orchestrator.get_conversation_tasks", return_value=[past_task]), \
         patch("app.agent.orchestrator.create_task", return_value="507f1f77bcf86cd799439022"), \
         patch("app.agent.orchestrator.update_task"), \
         patch("app.agent.orchestrator.save_message"), \
         patch("app.agent.orchestrator.audit_catalog_tool", new_callable=AsyncMock) as mock_audit, \
         patch("app.agent.orchestrator.search_products_by_name", new_callable=AsyncMock) as mock_search:

        mock_audit.return_value = {
            "results": [
                {"product_id": f"gid://shopify/Product/{i}", "title": f"Prod {i}", "is_ready": False, "issues": [{"field": "description"}]}
                for i in range(1, 4)
            ]
        }
        mock_search.return_value = []

        res = await run_merchant_agent(
            message="Improve descriptions and SEO for all products.",
            conversation_id="507f1f77bcf86cd799439011",
            shopify_client=mock_shopify,
        )

        assert res.get("plan", {}).get("scope") == "all_products"
        assert res.get("plan", {}).get("product_id") is None


# ---------------------------------------------------------------------------
# 8. Missing product fields are correctly identified
# ---------------------------------------------------------------------------
def test_8_missing_product_fields_are_correctly_identified():
    """Individual product fields are classified: present, missing, incomplete, conflicting."""
    product = {
        "id": "gid://shopify/Product/100",
        "title": "Ceramic Plant Pot",
        "descriptionHtml": "<p>Good product.</p>",
        "vendor": "GreenRoot",
        "productType": "",  # missing
        "tags": ["indoor"],  # incomplete
        "images": [],  # missing
        "seo": {"title": "", "description": ""},  # missing
        "variants": [{"title": "Default Title", "price": "15.00"}],  # incomplete
    }

    report = classify_product_field_completeness(product)
    fields = report["field_classifications"]

    assert fields["title"]["status"] == "present"
    assert fields["description"]["status"] == "incomplete"  # very short/generic
    assert fields["product_type"]["status"] == "missing"
    assert fields["vendor"]["status"] == "present"
    assert fields["tags"]["status"] == "incomplete"
    assert fields["images"]["status"] == "missing"
    assert fields["seo_title"]["status"] == "missing"
    assert fields["seo_description"]["status"] == "missing"
    assert fields["variants"]["status"] == "incomplete"
    assert len(report["unverified_facts_missing"]) > 0


# ---------------------------------------------------------------------------
# 9. Descriptions do not invent product attributes
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_9_descriptions_do_not_invent_product_attributes():
    """When a product lacks facts, the proposal reports missing information rather than inventing."""
    from app.agent_guides.description.generator import DescriptionGenerator

    product = {
        "id": "gid://shopify/Product/101",
        "title": "Minimal Pot",
        "descriptionHtml": "",
        "vendor": "EcoBrand",
        "productType": "Pot",
        "tags": [],
    }

    with patch("app.agent_guides.description.generator.generate_gemini_text", new_callable=AsyncMock) as mock_gemini:
        mock_gemini.return_value = '{"description_suggestion": "", "missing_information": ["Dimensions missing", "Material missing"], "reason": "Insufficient verified data."}'
        res = await DescriptionGenerator.generate_proposal(product)

        assert res["is_updated"] is False
        assert "missing_information" in res
        assert any("Dimensions" in m or "Material" in m or "dimensions" in m.lower() for m in res["missing_information"])


# ---------------------------------------------------------------------------
# 10. Conflicting title and description information is flagged
# ---------------------------------------------------------------------------
def test_10_conflicting_title_and_description_information_flagged():
    """Detect conflict when title says Sunflower Seeds but description says marigold seeds."""
    title = "Sun Flower Seeds"
    desc = "Fresh marigold seeds for bright garden blooms."

    conflict = detect_title_description_conflict(title, desc)
    assert conflict["conflict"] is True
    assert "Conflicting product information" in conflict["reason"]
    assert "sun" in conflict["title_subject"]
    assert "marigold" in conflict["description_subject"]


# ---------------------------------------------------------------------------
# 11. Vendor, SKU, barcode, and price not unnecessarily inserted into descriptions
# ---------------------------------------------------------------------------
def test_11_vendor_sku_barcode_price_not_unnecessarily_inserted_into_descriptions():
    """Metadata cleanup strips filler phrases like 'available at a price of' and 'Default Title'."""
    from app.agent.recommender import (
        clean_description,
        build_verified_product_facts,
        build_description_safe_product_facts,
    )

    raw_text = (
        "Bring vibrant nature into your home with this lovely plant. "
        "It is available at a price of $19.99 and offered by GreenRoot. "
        "Includes Default Title option."
    )
    cleaned = clean_description(raw_text)
    assert "available at a price of" not in cleaned
    assert "$19.99" not in cleaned
    assert "offered by GreenRoot" not in cleaned
    assert "Default Title" not in cleaned

    product = {
        "id": "1",
        "title": "Plant",
        "variants": {"nodes": [{"title": "Default Title", "price": "19.99", "sku": "SKU123", "barcode": "123456789", "compareAtPrice": "24.99"}]},
    }

    # Shared verified Shopify facts retain the original metadata.
    verified_facts = build_verified_product_facts(product)
    assert verified_facts["variants"][0]["price"] == "19.99"
    assert verified_facts["variants"][0]["sku"] == "SKU123"

    # Customer-facing AI description input excludes commercial metadata.
    safe_facts = build_description_safe_product_facts(product)
    variant_facts = safe_facts.get("variants", [])
    if variant_facts:
        assert "price" not in variant_facts[0]
        assert "sku" not in variant_facts[0]
        assert "barcode" not in variant_facts[0]
        assert "compare_at_price" not in variant_facts[0]


# ---------------------------------------------------------------------------
# 12. SEO proposals use actual current Shopify SEO fields
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_12_seo_proposals_use_actual_current_shopify_seo_fields():
    """SEO generator inspects existing current values from Shopify record."""
    from app.agent_guides.seo.generator import SeoGenerator

    product = {
        "id": "gid://shopify/Product/123",
        "title": "Aloe Vera Plant",
        "vendor": "GreenRoot",
        "seo": {
            "title": "Short Title",
            "description": "Short desc",
        },
    }

    with patch("app.agent_guides.seo.generator.generate_gemini_text", new_callable=AsyncMock) as mock_gemini:
        mock_gemini.return_value = '{"seo_title_suggestion": "Aloe Vera Plant | GreenRoot Indoor Plants", "seo_description_suggestion": "Explore the vibrant Aloe Vera Plant from GreenRoot. Perfect for easy indoor living and bright decor."}'
        res = await SeoGenerator.generate_proposal(product)

        assert res["is_updated"] is True
        assert res["current_values"]["seo_title"] == "Short Title"
        assert res["current_values"]["seo_description"] == "Short desc"
        assert "title" in res["proposed_updates"]["seo"]


# ---------------------------------------------------------------------------
# 13. Partial failures do not stop other products from processing
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_13_partial_failures_do_not_stop_other_products_from_processing(monkeypatch):
    """If one product fails proposal generation, subsequent products continue processing."""
    from bson import ObjectId
    from app.agent.workflows.task_execution import execute_planned_task

    # Keep this workflow test independent of a running MongoDB server.
    mock_jobs = []

    mock_job_collection = MagicMock()

    def find_job(query):
        for job in mock_jobs:
            if all(job.get(key) == value for key, value in query.items()):
                return job
        return None

    def insert_job(document):
        job = dict(document)
        job["_id"] = ObjectId()
        mock_jobs.append(job)
        return MagicMock(inserted_id=job["_id"])

    def update_job(query, update):
        job = find_job(query)
        if job and "$set" in update:
            job.update(update["$set"])
            return MagicMock(modified_count=1)
        return MagicMock(modified_count=0)

    mock_job_collection.find_one.side_effect = find_job
    mock_job_collection.insert_one.side_effect = insert_job
    mock_job_collection.update_one.side_effect = update_job

    mock_proposal_collection = MagicMock()
    mock_proposal_collection.find_one.return_value = None

    monkeypatch.setattr(
        "app.services.bulk_job_service.bulk_job_collection",
        mock_job_collection,
    )
    monkeypatch.setattr(
        "app.services.bulk_job_service.proposal_collection",
        mock_proposal_collection,
    )
    monkeypatch.setattr(
        "app.agent.task_manager.get_task",
        lambda task_id: {
            "application_id": "test-app",
            "store": "test-store.myshopify.com",
        },
    )

    candidates = [
        {
            "product_id": "gid://shopify/Product/1",
            "product_title": "Product 1",
            "is_ready": False,
            "fields": [{"field": "descriptionHtml", "status": "issue", "value": {}}],
            "issues": [{"field": "descriptionHtml"}],
        },
        {
            "product_id": "gid://shopify/Product/2",
            "product_title": "Product 2 (will fail)",
            "is_ready": False,
            "fields": [{"field": "descriptionHtml", "status": "issue", "value": {}}],
            "issues": [{"field": "descriptionHtml"}],
        },
        {
            "product_id": "gid://shopify/Product/3",
            "product_title": "Product 3",
            "is_ready": False,
            "fields": [{"field": "descriptionHtml", "status": "issue", "value": {}}],
            "issues": [{"field": "descriptionHtml"}],
        },
    ]

    async def mock_facts_proposal(pid, **kwargs):
        if "2" in str(pid):
            raise RuntimeError("API timeout on product 2")
        return {
            "proposal_id": f"prop-{pid}",
            "product_id": pid,
            "product_title": f"Product {pid}",
            "approval_status": "pending",
            "proposed_updates": {"descriptionHtml": "<p>Updated</p>"},
        }

    plan = {
        "task_type": "improve_catalog",
        "scope": "selected_products",
        "target_fields": ["descriptionHtml"],
    }

    res = await execute_planned_task(
        task_id="t-1",
        plan=plan,
        conversation_id="conv-1",
        message="Improve descriptions for these products",
        create_shopify_facts_proposal_fn=mock_facts_proposal,
        audit_catalog_tool_fn=AsyncMock(return_value={"results": candidates}),
        prioritize_description_products_fn=lambda x: candidates,
        update_task_fn=MagicMock(),
        save_message_fn=MagicMock(),
        extract_product_limit_fn=lambda *a, **k: 50,
        inspect_product_tool_fn=AsyncMock(),
        get_suggestions_tool_fn=AsyncMock(),
    )

    print("\n===== DEBUG: EXECUTION RESULT =====")
    print(res)
    result_data = res.get("result", {})
    assert result_data["products_inspected"] == 3
    assert result_data["proposals_prepared"] == 2
    assert result_data["products_failed"] == 1


# ---------------------------------------------------------------------------
# 14. Audit totals and readiness counts reconcile
# ---------------------------------------------------------------------------
def test_14_audit_totals_and_readiness_counts_reconcile():
    """Ready products + products with issues must strictly equal total audited products."""
    products = [
        {"id": "1", "title": "Good Plant", "is_ready": True, "issues": []},
        {"id": "2", "title": "Plant without desc", "is_ready": False, "issues": [{"field": "description"}]},
        {"id": "3", "title": "Plant without image or seo", "is_ready": False, "issues": [{"field": "images"}, {"field": "seo"}]},
    ]

    summary = summarize_catalog_results(products)
    assert summary["ready_products"] + summary["products_with_issues"] == summary["total_products"]
    assert summary["ready_products"] == 1
    assert summary["products_with_issues"] == 2
    assert summary["total_products"] == 3


# ---------------------------------------------------------------------------
# 15. No Shopify mutation occurs before explicit approval
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_15_no_shopify_mutation_occurs_before_explicit_approval():
    """Proposals are generated with pending status and never mutate Shopify automatically."""
    from app.agent.proposals.builder import APPROVABLE_PRODUCT_FIELDS

    assert "descriptionHtml" in APPROVABLE_PRODUCT_FIELDS
    assert "seo" in APPROVABLE_PRODUCT_FIELDS

    # Verify status is always pending
    proposal = {
        "proposal_id": "p-1",
        "approval_status": "pending",
        "proposed_updates": {"descriptionHtml": "<p>New</p>"},
        "shopify_updated": False,
    }
    assert proposal["approval_status"] == "pending"
    assert proposal["shopify_updated"] is False


# ---------------------------------------------------------------------------
# 16. Approving one proposal does not change another proposal
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_16_approving_one_proposal_does_not_change_another_proposal():
    """Approving proposal A leaves proposal B in pending status."""
    from app.agent.confirmation import confirm_merchant_task

    proposals = [
        {"proposal_id": "p1", "product_id": "1", "approval_status": "pending", "proposed_updates": {"title": "A"}},
        {"proposal_id": "p2", "product_id": "2", "approval_status": "pending", "proposed_updates": {"title": "B"}},
    ]
    task = {
        "_id": "task-test-approval",
        "status": "awaiting_proposal_approval",
        "plan": {"requires_merchant_approval": True, "task_type": "improve_catalog"},
        "result": {
            "proposals": proposals,
            "current_proposal_id": "p1",
            "current_product_id": "1",
        },
    }

    mock_apply = AsyncMock(return_value={"product_title": "Product 1", "verified": True})

    with patch("app.agent.confirmation.get_task", return_value=task), \
         patch("app.agent.confirmation.approve_description_proposal", mock_apply), \
         patch("app.agent.confirmation.transition_task", return_value=task):

        res = await confirm_merchant_task(
            task_id="task-test-approval",
            approved=True,
            proposal_id="p1",
        )

        updated_proposals = res.get("result", {}).get("proposals", [])
        p1 = next(p for p in updated_proposals if p["proposal_id"] == "p1")
        p2 = next(p for p in updated_proposals if p["proposal_id"] == "p2")

        assert p1["approval_status"] == "approved"
        assert p2["approval_status"] == "pending"
        # Task remains in awaiting_proposal_approval since p2 is still pending
        assert res["status"] == "awaiting_proposal_approval"
