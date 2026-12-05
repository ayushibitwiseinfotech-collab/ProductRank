"""
Comprehensive Regression Tests for:
- Undo snapshots, conflict detection, and approval-gated restoration
- Product tag analysis & optimization
- Reusable live product research & store isolation
- Proposal history display status accuracy
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

from bson import ObjectId
import pytest

from app.agent.research_service import research_product_evidence
from app.agent.tag_optimizer import analyze_and_recommend_tags
from app.api.v1.agent_chat_routes import _serialize_proposal_summary
from app.repositories.product_research import save_product_research
from app.repositories.undo_snapshots import (
    create_undo_snapshot,
    mark_undo_restoration_result,
    prepare_undo_restoration_proposal,
    preview_undo_restoration,
)


class InMemoryCollection:
    def __init__(self, docs=None):
        self.data = list(docs or [])

    def _matches(self, doc, query):
        for k, v in query.items():
            actual = doc.get(k)

            if isinstance(v, dict) and "$nin" in v:
                if actual in v["$nin"]:
                    return False
            elif actual != v:
                return False

        return True

    def find_one(self, query, *args, **kwargs):
        sort = kwargs.get("sort")
        matches = [d for d in self.data if self._matches(d, query)]
        if sort and matches:
            field, direction = sort[0]
            matches.sort(key=lambda x: x.get(field) or 0, reverse=(direction < 0))
        return matches[0] if matches else None

    def find(self, query=None, *args, **kwargs):
        query = query or {}
        matched = [d for d in self.data if self._matches(d, query)]

        class Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, field, direction=-1):
                self._items.sort(key=lambda x: x.get(field) or 0, reverse=(direction < 0))
                return self

            def limit(self, n):
                self._items = self._items[:n]
                return self

            def __iter__(self):
                return iter(self._items)

        return Cursor(matched)

    def insert_one(self, doc):
        new_doc = dict(doc)
        if "_id" not in new_doc:
            new_doc["_id"] = ObjectId()
        self.data.append(new_doc)
        res = Mock()
        res.inserted_id = new_doc["_id"]
        return res

    def update_one(self, flt, upd):
        for doc in self.data:
            if self._matches(doc, flt):
                if "$set" in upd:
                    doc.update(upd["$set"])
                if "$push" in upd:
                    for k, v in upd["$push"].items():
                        doc.setdefault(k, []).append(v)
                res = Mock()
                res.matched_count = 1
                res.modified_count = 1
                return res

        res = Mock()
        res.matched_count = 0
        res.modified_count = 0
        return res


def test_failed_verification_cannot_create_undo_snapshot():
    col = InMemoryCollection()
    with pytest.raises(ValueError, match="verified Shopify updates"):
        create_undo_snapshot(
            shop_domain="store-a.myshopify.com",
            application_id="app-1",
            product_id="gid://shopify/Product/100",
            product_title="Citrus Soda",
            original_values={"seo_title": "Old"},
            proposed_values={"seo": {"title": "New"}},
            applied_values={"seo": {"title": "New"}},
            proposal_id="prop-1",
            verification_status="verification_failed",
            snapshot_col=col,
        )
    assert len(col.data) == 0


@pytest.mark.asyncio
async def test_undo_snapshot_lifecycle_conflict_detection_and_store_isolation():
    snap_col = InMemoryCollection()
    prop_col = InMemoryCollection()

    # 1. Create immutable snapshot #1
    snap1 = create_undo_snapshot(
        shop_domain="store-a.myshopify.com",
        application_id="app-1",
        product_id="gid://shopify/Product/15403642847467",
        product_title="Premium Citrus Soda Glass Bottle",
        product_handle="premium-citrus-soda-glass-bottle",
        original_values={
            "descriptionHtml": "<p>Original desc</p>",
            "seo_title": "Original SEO",
            "seo_description": "Original meta",
        },
        proposed_values={
            "descriptionHtml": "<p>Updated desc</p>",
            "seo": {"title": "Updated SEO", "description": "Updated meta"},
        },
        applied_values={
            "descriptionHtml": "<p>Updated desc</p>",
            "seo": {"title": "Updated SEO", "description": "Updated meta"},
        },
        proposal_id="prop-1",
        snapshot_col=snap_col,
    )

    # 2. Second successive update creates a separate snapshot without overwriting snap1
    snap2 = create_undo_snapshot(
        shop_domain="store-a.myshopify.com",
        application_id="app-1",
        product_id="gid://shopify/Product/15403642847467",
        product_title="Premium Citrus Soda Glass Bottle",
        original_values={"seo_title": "Updated SEO"},
        proposed_values={"seo": {"title": "Third SEO"}},
        applied_values={"seo": {"title": "Third SEO"}},
        proposal_id="prop-2",
        snapshot_col=snap_col,
    )
    assert snap1["snapshot_id"] != snap2["snapshot_id"]
    assert snap_col.data[0]["original_values"]["seo_title"] == "Original SEO"

    # 3. Store B cannot preview Store A's snapshot
    client_live = Mock()
    client_live.get_product_by_id = AsyncMock(
        return_value={
            "id": "gid://shopify/Product/15403642847467",
            "title": "Premium Citrus Soda Glass Bottle",
            "handle": "premium-citrus-soda-glass-bottle",
            "descriptionHtml": "<p>Updated desc</p>",
            "seo": {"title": "Updated SEO", "description": "Updated meta"},
        }
    )
    with pytest.raises(ValueError, match="not found"):
        await preview_undo_restoration(
            snap1["snapshot_id"],
            shopify_client=client_live,
            shop_domain="store-b.myshopify.com",
            application_id="app-1",
            snapshot_col=snap_col,
        )

    # 4. Preview returns exact Previous Details vs Current Details with no conflict
    preview = await preview_undo_restoration(
        snap1["snapshot_id"],
        shopify_client=client_live,
        shop_domain="store-a.myshopify.com",
        application_id="app-1",
        snapshot_col=snap_col,
    )
    assert preview["conflict_detected"] is False
    assert preview["previous_details"]["seo_title"] == "Original SEO"
    assert preview["current_details"]["seo_title"] == "Updated SEO"

    # 5. Prepare restoration proposal (never mutates Shopify directly)
    restoration = await prepare_undo_restoration_proposal(
        snap1["snapshot_id"],
        shopify_client=client_live,
        shop_domain="store-a.myshopify.com",
        application_id="app-1",
        snapshot_col=snap_col,
        prop_col=prop_col,
    )
    created_prop = restoration["proposal"]
    assert created_prop["approval_status"] == "pending"
    assert created_prop["is_restoration"] is True
    assert created_prop["proposed_updates"]["seo"]["title"] == "Original SEO"
    assert "price" not in created_prop["proposed_updates"]
    assert "variants" not in created_prop["proposed_updates"]

    # 6. Duplicate Undo request is prevented while awaiting_approval
    with pytest.raises(ValueError, match="already pending or in progress"):
        await prepare_undo_restoration_proposal(
            snap1["snapshot_id"],
            shopify_client=client_live,
            shop_domain="store-a.myshopify.com",
            application_id="app-1",
            snapshot_col=snap_col,
            prop_col=prop_col,
        )

    # 7. External Shopify change blocks automatic restoration
    mark_undo_restoration_result(
        snap2["snapshot_id"],
        restoration_proposal_id="none",
        status="available_to_undo",
        shop_domain="store-a.myshopify.com",
        application_id="app-1",
        snapshot_col=snap_col,
    )
    client_changed = Mock()
    client_changed.get_product_by_id = AsyncMock(
        return_value={
            "id": "gid://shopify/Product/15403642847467",
            "title": "Premium Citrus Soda Glass Bottle",
            "seo": {"title": "External Manual Edit", "description": "Updated meta"},
        }
    )
    with pytest.raises(ValueError, match="Restoration blocked"):
        await prepare_undo_restoration_proposal(
            snap2["snapshot_id"],
            shopify_client=client_changed,
            shop_domain="store-a.myshopify.com",
            application_id="app-1",
            snapshot_col=snap_col,
            prop_col=prop_col,
        )


def test_tag_optimizer_detects_duplicates_irrelevant_and_recommends_grounded_tags():
    prod = {
        "id": "gid://shopify/Product/15403642847467",
        "title": "Premium Citrus Soda Glass Bottle",
        "vendor": "AyuSplash",
        "productType": "Soft Drink",
        "category": {"fullName": "Food > Beverages > Uncategorized"},
        "descriptionHtml": "<p>Refreshing citrus soda in a 300 ml glass bottle.</p>",
        "tags": ["soda", "Soda", "test", "best"],
    }
    res = analyze_and_recommend_tags(prod)
    assert "Soda" in res["duplicates"]
    assert "test" in res["tags_to_remove"]
    assert "best" in res["tags_to_remove"]
    assert "soft drink" in res["tags_to_add"]
    assert "ayusplash" not in res["tags_to_add"]
    assert "ayusplash" not in res["recommended_tags"]
    assert "uncategorized" not in res["tags_to_add"]
    assert "uncategorized" not in res["recommended_tags"]
    assert "citrus" in res["tags_to_add"]


@pytest.mark.asyncio
async def test_live_research_persistence_reuse_freshness_and_store_isolation():
    res_col = InMemoryCollection()
    client = Mock()
    client.shop_domain = "store-a.myshopify.com"
    client.get_product_by_id = AsyncMock(
        return_value={
            "id": "gid://shopify/Product/15403642847467",
            "title": "Premium Citrus Soda Glass Bottle",
            "handle": "premium-citrus-soda-glass-bottle",
            "vendor": "AyuSplash",
            "productType": "Soft Drink",
            "descriptionHtml": "<p>Citrus soda beverage.</p>",
            "tags": ["soda"],
        }
    )

    fake_research = {
        "research_status": "completed",
        "summary": "Citrus sparkling soft drink category terminology.",
        "sources": [{
            "title": "Official Brand",
            "url": "https://example.com/ayusplash",
            "fetch_status": "inspected",
            "page_content": "AyuSplash Premium Citrus Soda 300 ml glass bottle.",
        }],
    }
    fake_evidence = {"validation_status": "verified_match", "missing_information": []}

    with patch("app.agent.research_service.research_product", new=AsyncMock(return_value=fake_research)) as mock_live, \
         patch("app.agent.research_service.validate_research_evidence", new=AsyncMock(return_value=fake_evidence)):
        first = await research_product_evidence(
            "15403642847467",
            client,
            shop_domain="store-a.myshopify.com",
            application_id="app-1",
            research_col=res_col,
        )
        assert first["research_source_indicator"] == "Fresh Live Research"
        assert mock_live.await_count == 1
        assert len(res_col.data) == 1

        # Second call reuses fresh saved research without calling live research again
        second = await research_product_evidence(
            "15403642847467",
            client,
            shop_domain="store-a.myshopify.com",
            application_id="app-1",
            research_col=res_col,
        )
        assert second["research_source_indicator"] == "Reused Saved Research"
        assert mock_live.await_count == 1

        # Store B cannot reuse Store A's saved research
        third = await research_product_evidence(
            "15403642847467",
            client,
            shop_domain="store-b.myshopify.com",
            application_id="app-1",
            research_col=res_col,
        )
        assert third["research_source_indicator"] == "Fresh Live Research"
        assert mock_live.await_count == 2

        # Outdated (>24h) research triggers fresh refresh
        res_col.data[0]["research_timestamp"] = datetime.now(timezone.utc) - timedelta(hours=30)
        fourth = await research_product_evidence(
            "15403642847467",
            client,
            shop_domain="store-a.myshopify.com",
            application_id="app-1",
            research_col=res_col,
        )
        assert fourth["research_source_indicator"] == "Fresh Live Research"
        assert mock_live.await_count == 3


def test_proposal_history_display_statuses_remain_separate():
    assert _serialize_proposal_summary({"approval_status": "pending"})["display_status"] == "Pending Approval"
    assert _serialize_proposal_summary({"approval_status": "approved", "lifecycle_status": "approved"})["display_status"] == "Approved"
    assert _serialize_proposal_summary({"approval_status": "approved", "lifecycle_status": "verified"})["display_status"] == "Applied and Verified"
    assert _serialize_proposal_summary({"approval_status": "verification_failed"})["display_status"] == "Failed"
    assert _serialize_proposal_summary({"approval_status": "rejected"})["display_status"] == "Rejected"
    assert _serialize_proposal_summary({"approval_status": "approved", "restoration_status": "restored_and_verified"})["display_status"] == "Restored and Verified"


@pytest.mark.asyncio
async def test_uninspected_or_fallback_research_not_marked_live_or_saved():
    res_col = InMemoryCollection()
    client = Mock()
    client.shop_domain = "store-a.myshopify.com"
    client.get_product_by_id = AsyncMock(
        return_value={
            "id": "gid://shopify/Product/15403642847467",
            "title": "Premium Citrus Soda Glass Bottle",
            "handle": "premium-citrus-soda-glass-bottle",
            "vendor": "AyuSplash",
            "productType": "Soft Drink",
            "descriptionHtml": "<p>Citrus soda beverage.</p>",
            "tags": ["soda"],
        }
    )

    uninspected_research = {
        "research_status": "completed",
        "research_summary": "Summary without fetched page content.",
        "sources": [{"title": "Unfetched", "url": "https://example.com/unfetched"}],
    }
    insufficient_evidence = {"validation_status": "insufficient_evidence", "missing_information": ["No inspected pages."]}

    with patch("app.agent.research_service.research_product", new=AsyncMock(return_value=uninspected_research)), \
         patch("app.agent.research_service.validate_research_evidence", new=AsyncMock(return_value=insufficient_evidence)):
        out = await research_product_evidence(
            "15403642847467",
            client,
            shop_domain="store-a.myshopify.com",
            application_id="app-1",
            research_col=res_col,
        )
        assert out["research_source_indicator"] == "Shopify Product Facts"
        assert out["research_record"] is None
        assert len(res_col.data) == 0


def test_tag_optimizer_ignores_unverified_research_keywords_and_uses_validated_ones():
    prod = {
        "id": "gid://shopify/Product/15403642847467",
        "title": "Premium Citrus Soda Glass Bottle",
        "vendor": "AyuSplash",
        "productType": "Soft Drink",
        "descriptionHtml": "<p>Refreshing sparkling beverage in a 300 ml glass bottle.</p>",
        "tags": ["soda"],
    }
    unverified_research = {
        "research_status": "fallback_no_external_research",
        "keywords": ["sparkling", "ayusplash"],
        "sources": [],
    }
    res_unverified = analyze_and_recommend_tags(prod, research=unverified_research, evidence=None)
    assert "sparkling" not in res_unverified["tags_to_add"]
    assert "ayusplash" not in res_unverified["tags_to_add"]

    validated_research = {
        "research_status": "completed",
        "keywords": [
            {
                "phrase": "sparkling",
                "keyword_type": "related",
                "search_intent": "category_discovery",
                "source_urls": ["https://example.com/soda"],
            },
            {
                "phrase": "ayusplash",
                "keyword_type": "related",
                "source_urls": ["https://example.com/soda"],
            },
            {
                "phrase": "uncategorized",
                "keyword_type": "related",
                "source_urls": ["https://example.com/soda"],
            },
        ],
        "sources": [{
            "title": "Official",
            "url": "https://example.com/soda",
            "fetch_status": "inspected",
            "page_content": "Sparkling citrus beverage and AyuSplash uncategorized.",
        }],
    }
    validated_evidence = {
        "validation_status": "review_required",
        "product_identity_match": True,
        "verified_facts": [{"fact": "Sparkling citrus beverage.", "source_urls": ["https://example.com/soda"]}],
    }
    res_verified = analyze_and_recommend_tags(prod, research=validated_research, evidence=validated_evidence)
    assert "sparkling" in res_verified["tags_to_add"]
    assert "ayusplash" not in res_verified["tags_to_add"]
    assert "uncategorized" not in res_verified["tags_to_add"]


def test_intent_routing_supports_seo_title_seo_description_and_price():
    from app.agent.intent_router import classify_product_intent

    st = classify_product_intent("Improve SEO title for Sparkling Lime Cooler")
    assert st["improvement_type"] == "seo_title"
    assert st["target_fields"] == ["seo_title"]

    sd = classify_product_intent("Improve meta description for Sparkling Lime Cooler")
    assert sd["improvement_type"] == "seo_description"
    assert sd["target_fields"] == ["seo_description"]

    pr = classify_product_intent("Inspect price for Sparkling Lime Cooler")
    assert pr["improvement_type"] == "price"
    assert pr["target_fields"] == ["price"]
    assert pr["action_type"] == "inspect"


def test_tag_optimizer_returns_per_tag_details_with_relevance_and_intent():
    prod = {
        "id": "gid://shopify/Product/15403642847467",
        "title": "Sparkling Lime Cooler",
        "vendor": "AyuSplash",
        "productType": "Soft Drink",
        "descriptionHtml": "<p>Refreshing sparkling lime beverage.</p>",
        "tags": ["lime"],
    }
    res = analyze_and_recommend_tags(prod)
    assert res["tags_to_add"]
    assert len(res["tag_details"]) == len(res["tags_to_add"])
    first = res["tag_details"][0]
    assert set(first.keys()) >= {"tag", "relevance", "search_intent", "research_evidence", "reason"}


def test_tag_research_keywords_require_inspected_source_and_product_relevance():
    product = {
        "id": "gid://shopify/Product/42",
        "title": "Sparkling Lime Cooler",
        "productType": "Soft Drink",
        "descriptionHtml": "<p>A sparkling lime beverage.</p>",
        "tags": ["lime", "sparkling drink", "refreshment"],
    }
    research = {
        "research_status": "completed",
        "research_timestamp": "2026-11-30T09:00:00+00:00",
        "sources": [{
            "title": "Citrus Beverage Catalog",
            "url": "https://example.com/citrus",
            "fetch_status": "inspected",
            "page_content": "Sparkling lime beverage and lime soda. Trending search phrase.",
        }],
        "keywords": [
            {
                "phrase": "sparkling lime beverage",
                "keyword_type": "trending",
                "search_intent": "commercial",
                "evidence": "Sparkling lime beverage",
                "source_urls": ["https://example.com/citrus"],
            },
            {
                "phrase": "unrelated kitchen appliance",
                "keyword_type": "related",
                "source_urls": ["https://example.com/citrus"],
            },
            {
                "phrase": "lime beverage",
                "keyword_type": "related",
                "source_urls": ["https://example.com/not-inspected"],
            },
        ],
        "metrics": {"search_volume": "12000"},
    }
    evidence = {
        "validation_status": "verified_match",
        "product_identity_match": True,
        "verified_facts": [{"fact": "Sparkling lime beverage"}],
    }

    result = analyze_and_recommend_tags(product, research=research, evidence=evidence)

    assert "sparkling lime beverage" in result["tags_to_add"]
    assert "unrelated kitchen appliance" not in result["tags_to_add"]
    assert "lime beverage" not in result["tags_to_add"]
    details = next(item for item in result["tag_details"] if item["tag"] == "sparkling lime beverage")
    assert details["search_intent"] == "commercial"
    assert details["research_sources"] == [{
        "title": "Citrus Beverage Catalog",
        "url": "https://example.com/citrus",
    }]
    assert result["research_timestamp"] == research["research_timestamp"]
    assert result["keyword_metrics"]["search_volume"] == "unavailable"


def test_selected_tag_recommendation_is_scoped_and_keeps_existing_tags():
    product = {
        "id": "gid://shopify/Product/43",
        "title": "Sparkling Lime Cooler",
        "productType": "Soft Drink",
        "descriptionHtml": "<p>A sparkling lime beverage.</p>",
        "tags": ["Lime", "Sparkling Drink", "Refreshment"],
    }

    result = analyze_and_recommend_tags(product, selected_tags=["soft drink"])

    assert result["tags_to_add"] == ["soft drink"]
    assert result["tags_to_remove"] == []
    assert result["recommended_tags"] == [
        "Lime",
        "Sparkling Drink",
        "Refreshment",
        "soft drink",
    ]

    with pytest.raises(ValueError, match="no longer in the current recommendations"):
        analyze_and_recommend_tags(product, selected_tags=["unrelated tag"])


def test_product_tag_intent_and_proposal_sections_exclude_unrequested_fields():
    from app.agent.intent_router import classify_product_intent
    from app.agent.proposals.builder import build_proposal_field_assessments

    intent = classify_product_intent("Improve tags for Sparkling Lime Cooler")
    assert intent["improvement_type"] == "tags"
    assert intent["target_fields"] == ["tags"]

    sections = build_proposal_field_assessments(
        {
            "title": "Sparkling Lime Cooler",
            "tags": ["lime"],
            "variants": {"nodes": []},
            "images": {"nodes": []},
        },
        {"fields": [{"field": "title", "status": "issue"}]},
        {
            "improvement_type": "tags",
            "target_fields": ["tags"],
            "current_values": {"title": "Sparkling Lime Cooler", "tags": ["lime"]},
            "proposed_updates": {"tags": ["lime", "soft drink"]},
            "field_reasons": {"tags": "Supported by tag research."},
        },
    )

    assert [section["key"] for section in sections] == ["tags"]


@pytest.mark.asyncio
async def test_research_product_pricing_falls_back_gracefully_without_inventing_prices():
    from app.agent.researcher import research_product_pricing

    with patch("app.agent.researcher._generate_with_retry", side_effect=RuntimeError("quota")):
        out = await research_product_pricing({"title": "Sparkling Lime Cooler", "price": "4.99"})
    assert out["research_status"] == "fallback_no_external_research"
    assert out["competitor_price_range"] == "unavailable"
    assert out["suggested_price_range"] == "unavailable"
    assert out["sources"] == []
