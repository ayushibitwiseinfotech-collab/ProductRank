"""
Focused tests for Centralized System Instructions, Intent Routing,
Bulk Workflow Stabilization, SEO/Title Validation, Audit Cache Invalidation,
MongoDB Indexes, Image Prompt History, and AI Provider Failover.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from bson import ObjectId

from app.agent import planner, recommender, system_instructions
from app.agent.ai_providers.provider_config import ProviderConfig
from app.agent.ai_providers.provider_manager import ProviderManager
from app.agent.auditor import audit_product
from app.agent.intent_router import classify_message, classify_product_intent
from app.agent.proposals.executor import approve_description_proposal
from app.agent.proposals.verifier import invalidate_audit_cache_for_product
from app.agent.workflows.image_workflow import create_dedicated_image_proposal
from app.agent.workflows.merchant_request import run_merchant_request
from app.agent.workflows.proposal_approval import handle_pending_proposal
from app.agent_guides.seo.generator import SeoGenerator
from app.services.bulk_job_service import BulkJobService


# ---------------------------------------------------------------------------
# 1. Centralized System Instructions
# ---------------------------------------------------------------------------

def test_central_system_instructions_defines_identity_and_behaviour():
    assert "intelligent Shopify Product Growth Agent" in system_instructions.AGENT_IDENTITY
    for num in range(1, 11):
        assert f"{num}." in system_instructions.AGENT_BEHAVIOUR_RULES

    planner_prompt = system_instructions.build_planner_instructions([], "Audit my catalog")
    desc_prompt = system_instructions.build_description_instructions({"title": "Jade Plant"})
    seo_prompt = system_instructions.build_seo_instructions({"product_title": "Jade Plant"})
    title_prompt = system_instructions.build_title_instructions("jade plant", "GreenRoot", "Plant", [])
    research_prompt = system_instructions.build_research_instructions({"title": "Jade Plant"})
    val_prompt = system_instructions.build_evidence_validator_instructions(
        {"title": "Jade Plant"}, "summary", [], []
    )
    img_prompt = system_instructions.build_image_prompt_instructions(
        title="Jade Plant", product_type="Plant", category="Plants",
        vendor="GreenRoot", desc_excerpt="", tags=[], has_images=False,
    )
    vision_prompt = system_instructions.build_vision_inspector_instructions("Jade Plant")

    for prompt_text in (
        planner_prompt, desc_prompt, seo_prompt, title_prompt,
        research_prompt, val_prompt, img_prompt, vision_prompt,
    ):
        assert system_instructions.AGENT_IDENTITY in prompt_text


# ---------------------------------------------------------------------------
# 2-8, 11-12. Intent Routing & Workflow Dispatch
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "message, expected_intent",
    [
        ("Audit my catalog.", "catalog_audit"),
        ("How many products are in my store?", "catalog_product_count"),
        ("Show products with missing descriptions.", "catalog_issue_filter"),
        ("Show products with description issues.", "catalog_issue_filter"),
        ("Show me products with missing images.", "catalog_issue_filter"),
        ("Improve descriptions for all products with missing descriptions.", "catalog_improvement"),
        ("Improve descriptions for the 3 products with missing descriptions.", "catalog_improvement"),
        ("Improve SEO for all products with missing SEO.", "catalog_improvement"),
        ("Show pending proposals.", "pending_proposals_question"),
        ("What changes have already been approved?", "proposal_status_question"),
        ("What approved changes have been applied?", "proposal_status_question"),
    ],
)
def test_intent_routing_distinguishes_all_core_requests(message, expected_intent):
    assert classify_message(message) == expected_intent


def test_individual_product_description_and_seo_intent():
    msg = "Improve descriptions and SEO for Jade Plant."
    assert classify_message(msg) == "product_request"
    parsed = classify_product_intent(msg)
    assert parsed["action_type"] == "improve"
    assert parsed["improvement_type"] == "description_and_seo"
    assert parsed["target_fields"] == ["descriptionHtml", "seo"]


@pytest.mark.asyncio
async def test_approved_changes_question_does_not_search_shopify_and_lists_approved():
    saved_messages = []
    fake_prop_coll = MagicMock()
    approved_doc = {
        "_id": ObjectId(),
        "product_id": "gid://shopify/Product/101",
        "product_title": "Jade Plant - Small",
        "store": "demo-shop.myshopify.com",
        "application_id": "app_1",
        "approval_status": "approved",
        "verification_status": "verified",
        "proposed_updates": {"descriptionHtml": "<p>Natural succulent plant.</p>"},
        "target_fields": ["descriptionHtml"],
    }

    def find_side_effect(query):
        cursor = MagicMock()
        if "approved" in str(query):
            cursor.sort.return_value = cursor
            cursor.limit.return_value = [approved_doc]
        else:
            cursor.sort.return_value = cursor
            cursor.limit.return_value = []
        cursor.__iter__.return_value = iter(cursor.limit.return_value)
        return cursor

    fake_prop_coll.find.side_effect = find_side_effect
    search_spy = AsyncMock()

    res = await run_merchant_request(
        "What changes have already been approved?",
        conversation_id="conv_1",
        application_id="app_1",
        shop_domain="demo-shop.myshopify.com",
        proposal_collection=fake_prop_coll,
        validate_conversation_fn=lambda cid: None,
        classify_message_fn=classify_message,
        save_message_fn=lambda *a, **kw: saved_messages.append((a, kw)),
        create_conversation_fn=lambda: "conv_1",
        extract_product_limit_fn=lambda *a, **kw: 10,
        answer_catalog_suggestions_fn=AsyncMock(),
        is_selected_products_proposal_request_fn=lambda m: False,
        get_latest_task_fn=lambda cid: None,
        get_conversation_tasks_fn=lambda cid, limit=100: [],
        get_proposal_status_fn=AsyncMock(),
        get_proposal_details_fn=lambda *a, **kw: {},
        selected_candidates_from_suggestion_task_fn=lambda t: [],
        start_selected_products_proposal_workflow_fn=AsyncMock(),
        get_active_task_fn=lambda cid: None,
        task_result_fn=lambda t: (t or {}).get("result") or {},
        handle_active_task_fn=AsyncMock(),
        get_conversation_messages_fn=lambda cid, limit=10: [],
        understand_merchant_request_fn=AsyncMock(),
        normalize_message_fn=lambda m: m.lower().strip(),
        create_task_fn=lambda *a, **kw: "task_1",
        supersede_stale_research_task_fn=lambda *a: None,
        update_task_fn=lambda *a, **kw: None,
        audit_catalog_tool_fn=AsyncMock(),
        prioritize_description_products_fn=lambda r: r,
        inspect_product_tool_fn=AsyncMock(),
        get_suggestions_tool_fn=AsyncMock(),
        search_products_by_name_fn=search_spy,
        transition_task_fn=lambda *a, **kw: None,
        create_shopify_facts_proposal_fn=AsyncMock(),
    )

    search_spy.assert_not_called()
    assert res["status"] == "approved"
    assert res["result"]["task_type"] == "approved_changes_status"
    assert res["result"]["approved_count"] == 1
    assert "Jade Plant - Small" in res["result"]["message"]


@pytest.mark.asyncio
async def test_pending_proposals_question_returns_scoped_pending_without_missing_evidence_error():
    fake_prop_coll = MagicMock()
    pending_doc = {
        "_id": ObjectId(),
        "product_id": "gid://shopify/Product/202",
        "product_title": "Monstera Deliciosa",
        "store": "demo-shop.myshopify.com",
        "application_id": "app_1",
        "task_id": "task_bulk_1",
        "approval_status": "pending",
        "proposed_updates": {"descriptionHtml": "<p>Monstera overview.</p>"},
        "target_fields": ["descriptionHtml"],
    }

    def find_side_effect(query):
        cursor = MagicMock()
        is_pending_q = "pending" in str(query)
        rows = [pending_doc] if is_pending_q else []
        cursor.sort.return_value = cursor
        cursor.limit.return_value = rows
        cursor.__iter__.return_value = iter(rows)
        return cursor

    fake_prop_coll.find.side_effect = find_side_effect

    res = await run_merchant_request(
        "Show pending proposals",
        conversation_id="conv_2",
        application_id="app_1",
        shop_domain="demo-shop.myshopify.com",
        proposal_collection=fake_prop_coll,
        validate_conversation_fn=lambda cid: None,
        classify_message_fn=classify_message,
        save_message_fn=lambda *a, **kw: None,
        create_conversation_fn=lambda: "conv_2",
        extract_product_limit_fn=lambda *a, **kw: 10,
        answer_catalog_suggestions_fn=AsyncMock(),
        is_selected_products_proposal_request_fn=lambda m: False,
        get_latest_task_fn=lambda cid: None,
        get_conversation_tasks_fn=lambda cid, limit=100: [],
        get_proposal_status_fn=AsyncMock(),
        get_proposal_details_fn=lambda *a, **kw: {},
        selected_candidates_from_suggestion_task_fn=lambda t: [],
        start_selected_products_proposal_workflow_fn=AsyncMock(),
        get_active_task_fn=lambda cid: None,
        task_result_fn=lambda t: (t or {}).get("result") or {},
        handle_active_task_fn=AsyncMock(),
        get_conversation_messages_fn=lambda cid, limit=10: [],
        understand_merchant_request_fn=AsyncMock(),
        normalize_message_fn=lambda m: m.lower().strip(),
        create_task_fn=lambda *a, **kw: "task_2",
        supersede_stale_research_task_fn=lambda *a: None,
        update_task_fn=lambda *a, **kw: None,
        audit_catalog_tool_fn=AsyncMock(),
        prioritize_description_products_fn=lambda r: r,
        inspect_product_tool_fn=AsyncMock(),
        get_suggestions_tool_fn=AsyncMock(),
        search_products_by_name_fn=AsyncMock(),
        transition_task_fn=lambda *a, **kw: None,
        create_shopify_facts_proposal_fn=AsyncMock(),
    )

    assert res["status"] == "awaiting_proposal_approval"
    assert res["result"]["task_type"] == "pending_proposals"
    assert len(res["result"]["proposals"]) == 1
    assert "Monstera Deliciosa" in res["result"]["message"]
    assert "no saved research" not in res["result"]["message"].lower()


# ---------------------------------------------------------------------------
# 5 & 9 & 10. Description/SEO Validation, Bulk Partial Failure & Approval
# ---------------------------------------------------------------------------

def test_seo_and_title_validation_enforces_bounds_and_strips_claims():
    product = {
        "id": "gid://shopify/Product/301",
        "title": "Fiddle Leaf Fig Plant",
        "vendor": "GreenRoot",
        "productType": "Indoor Plant",
        "tags": ["foliage", "ficus"],
        "descriptionHtml": "<p>Fiddle Leaf Fig Plant in nursery pot.</p>",
    }
    validated = recommender.validate_seo_and_title_fields(
        product,
        seo_title="Fiddle Leaf Fig Plant | GreenRoot Nursery Botanicals & Indoor Foliage Collection Express",
        seo_description="Luxury guaranteed to bring beautiful blooms! Discover Fiddle Leaf Fig Plant from GreenRoot for bright indoor spaces and modern botanical decor.",
        proposed_title="TBD",
    )
    assert validated["seo_title"] is not None
    assert len(validated["seo_title"]) <= 70
    assert "luxury" not in validated["seo_description"].lower()
    assert "beautiful blooms" not in validated["seo_description"].lower()
    assert validated["title"] is None


@pytest.mark.asyncio
async def test_seo_generator_uses_category_metafields_profile_and_context(monkeypatch):
    captured = {}

    async def fake_ai(prompt):
        captured["prompt"] = prompt
        return '{"seo_title_suggestion": "Snake Plant Laurentii | GreenRoot", "seo_description_suggestion": "Shop Snake Plant Laurentii from GreenRoot with verified nursery plant details and botanical indoor collection info.", "primary_keyword": "snake plant", "related_keywords": ["indoor plant", "greenroot", "sansevieria"], "suggested_handle": "snake-plant-laurentii"}'

    monkeypatch.setattr("app.agent_guides.seo.generator.generate_gemini_text", fake_ai)
    product = {
        "id": "gid://shopify/Product/302",
        "title": "Snake Plant Laurentii",
        "vendor": "GreenRoot",
        "productType": "Indoor Plant",
        "category": {"fullName": "Home & Garden > Plants"},
        "descriptionHtml": "<p>Upright architectural foliage.</p>",
        "tags": ["indoor", "foliage"],
        "seo": {"title": "", "description": ""},
        "metafields": {"nodes": [{"namespace": "custom", "key": "pot_diameter", "value": "6 inch"}]},
    }
    res = await SeoGenerator.generate_proposal(
        product,
        store_profile={"brand_voice": "Warm botanical specialist"},
        active_rules=["Never invent watering schedules"],
        message="Improve SEO for all products with missing SEO",
    )
    assert "6 inch" in captured["prompt"]
    assert "Home & Garden > Plants" in captured["prompt"]
    assert "Warm botanical specialist" in captured["prompt"]
    assert "Never invent watering schedules" in captured["prompt"]
    assert res["is_updated"] is True
    assert res["proposed_updates"]["seo"]["title"] == "Snake Plant Laurentii | GreenRoot"


@pytest.mark.asyncio
async def test_bulk_approve_handles_verification_failure_without_marking_approved():
    store = "demo-shop.myshopify.com"
    p1_id = str(ObjectId())
    p2_id = str(ObjectId())
    proposals = [
        {
            "_id": ObjectId(p1_id),
            "product_id": "gid://shopify/Product/1",
            "product_title": "Valid Plant",
            "store": store,
            "approval_status": "pending",
            "proposed_updates": {"descriptionHtml": "<p>Updated</p>"},
        },
        {
            "_id": ObjectId(p2_id),
            "product_id": "gid://shopify/Product/2",
            "product_title": "Mismatch Plant",
            "store": store,
            "approval_status": "pending",
            "proposed_updates": {"descriptionHtml": "<p>Updated 2</p>"},
        },
    ]

    async def fake_approve(prop_id, **kwargs):
        if prop_id == p1_id:
            return {"approval_status": "approved", "verified": True, "idempotent": False}
        return {
            "approval_status": "verification_failed",
            "verified": False,
            "detail": "Read-back mismatch on descriptionHtml",
        }

    with patch("app.services.bulk_job_service.proposal_collection") as mock_prop_col, \
         patch("app.agent.confirmation.get_shopify_client_for_store", return_value=MagicMock()):
        mock_prop_col.find.return_value = proposals
        result = await BulkJobService.bulk_approve_eligible(
            proposal_ids=[p1_id, p2_id],
            shop_domain=store,
            application_id="app_1",
            approve_fn=fake_approve,
        )

    assert result["approved_count"] == 1
    assert result["failed_count"] == 1
    assert result["applied_count"] == 1
    assert result["verified_count"] == 1
    assert result["approved_proposals"][0]["proposal_id"] == p1_id
    assert result["failed_proposals"][0]["proposal_id"] == p2_id
    assert "mismatch" in result["failed_proposals"][0]["error"].lower()


@pytest.mark.asyncio
async def test_handle_pending_proposal_chat_bulk_approve_passes_context_and_marks_failed():
    p1_id = str(ObjectId())
    p2_id = str(ObjectId())
    active_task = {
        "_id": ObjectId(),
        "status": "awaiting_proposal_approval",
        "application_id": "app_1",
        "store": "demo-shop.myshopify.com",
        "result": {
            "proposals": [
                {"proposal_id": p1_id, "product_id": "gid://shopify/Product/1", "product_title": "Plant A", "approval_status": "pending"},
                {"proposal_id": p2_id, "product_id": "gid://shopify/Product/2", "product_title": "Plant B", "approval_status": "pending"},
            ]
        },
    }
    captured = {}

    async def fake_bulk_approve(**kwargs):
        captured.update(kwargs)
        return {
            "approved_count": 1,
            "failed_count": 1,
            "approved_proposals": [{"proposal_id": p1_id, "product_title": "Plant A", "status": "approved", "verified": True}],
            "failed_proposals": [{"proposal_id": p2_id, "product_title": "Plant B", "status": "failed", "error": "Product not found"}],
        }

    fake_client = MagicMock()
    with patch("app.services.bulk_job_service.BulkJobService.bulk_approve_eligible", side_effect=fake_bulk_approve):
        res = await handle_pending_proposal(
            "Approve all proposals",
            "conv_3",
            active_task,
            approve_fn=AsyncMock(),
            reject_fn=Mock(),
            verify_fn=AsyncMock(),
            transition_fn=lambda **kw: kw,
            get_task_fn=lambda tid: active_task,
            save_response_fn=lambda tid, cid, msg, status, data: {"task_id": tid, "status": status, "result": data, "response": msg},
            task_result_fn=lambda t: t["result"],
            is_approve_fn=lambda m: True,
            is_reject_fn=lambda m: False,
            update_decision_fn=Mock(),
            application_id="app_1",
            shop_domain="demo-shop.myshopify.com",
            shopify_client=fake_client,
        )

    assert captured["shopify_client"] is fake_client
    assert captured["shop_domain"] == "demo-shop.myshopify.com"
    assert captured["application_id"] == "app_1"
    props_by_id = {p["proposal_id"]: p for p in res["result"]["proposals"]}
    assert props_by_id[p1_id]["approval_status"] == "approved"
    assert props_by_id[p2_id]["approval_status"] == "failed"
    assert props_by_id[p2_id]["verified"] is False


# ---------------------------------------------------------------------------
# 13 & 14. Read-Back Verification & Audit Cache Invalidation
# ---------------------------------------------------------------------------

def test_audit_cache_invalidation_updates_results_by_product_id():
    store = "demo-shop.myshopify.com"
    prod_id = "gid://shopify/Product/77"
    saved_product = {
        "id": prod_id,
        "title": "Ceramic Vase",
        "vendor": "EarthCraft",
        "productType": "Decor",
        "descriptionHtml": "<p>" + " ".join(["crafted"] * 45) + "</p>",
        "tags": ["ceramic", "decor", "home"],
        "seo": {"title": "Ceramic Vase | EarthCraft", "description": "Explore Ceramic Vase handcrafted for home decor and minimalist shelf styling."},
        "images": {"nodes": [{"url": "https://cdn.shopify.com/vase.jpg", "altText": "Ceramic vase"}]},
        "variants": {"nodes": [{"title": "Default Title", "sku": "CV-1", "price": "25.00"}]},
    }
    mock_audit_coll = MagicMock()
    old_doc = {
        "_id": ObjectId(),
        "store": store,
        "results": [
            {"product_id": prod_id, "title": "Ceramic Vase", "is_ready": False, "issues": [{"field": "description", "issue": "Description is missing."}], "fields": []}
        ],
    }

    def update_many_side_effect(query, update, array_filters=None):
        if "results.product_id" in query:
            old_doc["results"][0] = update["$set"]["results.$[elem]"]
            old_doc["stale"] = update["$set"]["stale"]

    mock_audit_coll.update_many.side_effect = update_many_side_effect
    mock_audit_coll.find.return_value = [old_doc]

    with patch("app.db.mongodb.audit_collection", mock_audit_coll):
        invalidate_audit_cache_for_product(saved_product, store)

    assert old_doc["results"][0]["product_id"] == prod_id
    assert old_doc["results"][0]["has_description"] is True
    assert mock_audit_coll.update_one.called


# ---------------------------------------------------------------------------
# 15 & 16. AI Provider Fallback, Startup MongoDB Indexes & Image History
# ---------------------------------------------------------------------------

def test_ai_provider_failover_switches_cleanly_without_quota_calls():
    called = []

    def fail_gemini(prompt, **kwargs):
        called.append("gemini")
        raise RuntimeError("429 quota exceeded")

    def ok_groq(prompt, **kwargs):
        called.append("groq")
        return '{"ok": true}'

    cfg = ProviderConfig(
        gemini_keys=("k1",),
        gemini_models=("gemini-2.5-flash",),
        groq_keys=("g1",),
        groq_models=("llama-3.1-8b-instant",),
        ollama_base_url="http://localhost:11434",
        ollama_models=(),
        grok_keys=(),
        grok_models=(),
        cooldown_seconds=60,
        retry_delay_seconds=0,
        max_retries_per_request=0,
    )
    manager = ProviderManager(
        config=cfg,
        sleep=lambda _s: None,
        discover_models=False,
        generators={
            "gemini": fail_gemini,
            "groq": ok_groq,
            "ollama": lambda *a, **kw: "",
            "grok": lambda *a, **kw: "",
        },
    )

    result = manager.generate_text("hello")

    assert result == '{"ok": true}'
    assert called == ["gemini", "groq"]


def test_init_db_indexes_safely_initializes_all_collections():
    from app.db import mongodb

    with patch.object(mongodb, "check_mongodb", return_value=True), \
         patch.object(mongodb, "proposal_collection") as mock_prop_coll, \
         patch.object(mongodb, "audit_collection") as mock_audit_coll, \
         patch("app.repositories.application_registry.ensure_application_indexes") as m1, \
         patch("app.repositories.shopify_connections.ensure_shopify_connection_indexes") as m2, \
         patch("app.repositories.store_profiles.ensure_store_profile_indexes") as m3, \
         patch("app.repositories.merchant_rules.ensure_merchant_rule_indexes") as m4, \
         patch("app.repositories.store_memory.ensure_store_memory_indexes") as m5, \
         patch("app.repositories.workflow_state.ensure_workflow_state_indexes") as m6, \
         patch("app.repositories.image_proposals.ensure_image_proposal_indexes") as m7, \
         patch("app.services.bulk_job_service._ensure_bulk_job_indexes") as m8:
        ok = mongodb.init_db_indexes()

    assert ok is True
    for fn in (m1, m2, m3, m4, m5, m6, m7, m8):
        fn.assert_called_once()
    assert mock_prop_coll.create_index.called
    assert mock_audit_coll.create_index.called


@pytest.mark.asyncio
async def test_image_prompt_persistence_preserves_previous_history():
    product = {
        "id": "gid://shopify/Product/888",
        "title": "Boston Fern Plant",
        "productType": "Plant",
        "vendor": "GreenRoot",
        "images": {"nodes": []},
    }
    stored_docs = {}

    class FakeColl:
        def find_one(self, q):
            return stored_docs.get((q["product_id"], q["store"]))

        def insert_one(self, doc):
            oid = ObjectId()
            stored_docs[(doc["product_id"], doc["store"])] = {"_id": oid, **doc}
            return Mock(inserted_id=oid)

        def update_one(self, q, upd):
            for k, v in stored_docs.items():
                if v["_id"] == q["_id"]:
                    stored_docs[k] = {"_id": v["_id"], **upd["$set"]}
            return Mock(modified_count=1)

    fake_coll = FakeColl()

    with patch("app.agent.workflows.image_workflow.generate_ai_image_prompt", side_effect=[
        {"prompt": "Prompt v1 studio botanical shot", "negative_prompt": "no text", "alt_text": "Boston Fern"},
        {"prompt": "Prompt v2 sunlit greenhouse shot", "negative_prompt": "no watermark", "alt_text": "Boston Fern"},
    ]):
        first = await create_dedicated_image_proposal(
            product["id"],
            shopify_client=None,
            proposal_collection=fake_coll,
            shop_domain="demo-shop.myshopify.com",
            task_id="t1",
            conversation_id="c1",
            product_data=product,
        )
        second = await create_dedicated_image_proposal(
            product["id"],
            shopify_client=None,
            proposal_collection=fake_coll,
            shop_domain="demo-shop.myshopify.com",
            task_id="t2",
            conversation_id="c1",
            product_data=product,
        )

    assert first["proposal_version"] == 1
    assert len(first["prompt_history"]) == 1
    assert second["proposal_version"] == 2
    assert len(second["prompt_history"]) == 2
    assert second["prompt_history"][0]["prompt"] == "Prompt v1 studio botanical shot"
    assert second["prompt_history"][1]["prompt"] == "Prompt v2 sunlit greenhouse shot"
