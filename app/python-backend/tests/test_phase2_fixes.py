"""
Focused tests for Phase 2: Correct Existing Behavior.

Verifies:
1. Missing SEO returns only SEO-affected products.
2. Missing tags returns only tag-affected products.
3. Missing images returns only image-affected products.
4. Missing titles returns only products with missing titles (and weak titles separately).
5. Unmatched filters never return all products.
6. Intent router correctly routes all individual product actions.
7. Image actions do not invoke description generation.
8. Description actions do not invoke image generation.
9. Existing approval, mutation whitelist, and protected-field restrictions remain intact.
"""

import pytest
from unittest.mock import AsyncMock, patch

from app.agent.auditor import audit_product
from app.agent.catalog.issue_analyzer import matches_issue_filter, to_issue_product
from app.agent.catalog.issue_report import issue_filter_from_message, build_issue_report
from app.agent.intent_router import classify_product_intent, classify_message
from app.agent.prioritizer import prioritize_products_for_target_fields
from app.agent.recommender import prepare_description_proposal
from app.shopify.mutations import (
    APPROVABLE_PRODUCT_FIELDS,
    validate_and_build_product_input,
)


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_catalog_audits():
    """Sample audited products with distinct, isolated issues."""
    p_good = {
        "product_id": "gid://shopify/Product/1",
        "title": "Ceramic Pot",
        "is_ready": True,
        "issue_count": 0,
        "has_title": True,
        "title_status": "ok",
        "title_missing": False,
        "has_description": True,
        "description_status": "ok",
        "has_images": True,
        "fields": [
            {"field": "title", "status": "ok", "value": "Ceramic Pot"},
            {"field": "description", "status": "ok", "value": {"text": "A great ceramic pot.", "word_count": 50}},
            {"field": "seo", "status": "ok", "value": {"title": "Ceramic Pot", "description": "High quality pot"}},
            {"field": "tags", "status": "ok", "value": ["home", "garden"]},
            {"field": "images", "status": "ok", "value": {"image_count": 2, "missing_alt_text": 0}},
        ],
        "issues": [],
    }

    p_missing_title = {
        "product_id": "gid://shopify/Product/2",
        "title": "",
        "is_ready": False,
        "issue_count": 1,
        "has_title": False,
        "title_status": "missing",
        "title_missing": True,
        "has_description": True,
        "description_status": "ok",
        "has_images": True,
        "fields": [
            {"field": "title", "status": "issue", "value": "", "issue": "Title is missing."},
            {"field": "description", "status": "ok", "value": {"text": "A full description.", "word_count": 50}},
            {"field": "seo", "status": "ok", "value": {"title": "SEO Title", "description": "SEO Description"}},
            {"field": "tags", "status": "ok", "value": ["home"]},
            {"field": "images", "status": "ok", "value": {"image_count": 1, "missing_alt_text": 0}},
        ],
        "issues": [{"field": "title", "issue": "Title is missing."}],
    }

    p_weak_title = {
        "product_id": "gid://shopify/Product/3",
        "title": "Product",
        "is_ready": False,
        "issue_count": 1,
        "has_title": True,
        "title_status": "weak",
        "title_missing": False,
        "has_description": True,
        "description_status": "ok",
        "has_images": True,
        "fields": [
            {"field": "title", "status": "issue", "value": "Product", "issue": "Title is unclear or generic."},
            {"field": "description", "status": "ok", "value": {"text": "A full description.", "word_count": 50}},
            {"field": "seo", "status": "ok", "value": {"title": "SEO Title", "description": "SEO Description"}},
            {"field": "tags", "status": "ok", "value": ["home"]},
            {"field": "images", "status": "ok", "value": {"image_count": 1, "missing_alt_text": 0}},
        ],
        "issues": [{"field": "title", "issue": "Title is unclear or generic."}],
    }

    p_missing_desc = {
        "product_id": "gid://shopify/Product/4",
        "title": "Terracotta Planter",
        "is_ready": False,
        "issue_count": 1,
        "has_title": True,
        "title_status": "ok",
        "title_missing": False,
        "has_description": False,
        "description_status": "missing",
        "has_images": True,
        "fields": [
            {"field": "title", "status": "ok", "value": "Terracotta Planter"},
            {"field": "description", "status": "issue", "value": {"text": "", "word_count": 0}, "issue": "Description is missing."},
            {"field": "seo", "status": "ok", "value": {"title": "Terracotta Planter", "description": "Durable planter"}},
            {"field": "tags", "status": "ok", "value": ["garden"]},
            {"field": "images", "status": "ok", "value": {"image_count": 1, "missing_alt_text": 0}},
        ],
        "issues": [{"field": "description", "issue": "Description is missing."}],
    }

    p_missing_seo = {
        "product_id": "gid://shopify/Product/5",
        "title": "Bonsai Tree",
        "is_ready": False,
        "issue_count": 1,
        "has_title": True,
        "title_status": "ok",
        "title_missing": False,
        "has_description": True,
        "description_status": "ok",
        "has_images": True,
        "fields": [
            {"field": "title", "status": "ok", "value": "Bonsai Tree"},
            {"field": "description", "status": "ok", "value": {"text": "Indoor bonsai.", "word_count": 45}},
            {"field": "seo_title", "status": "issue", "value": "", "issue": "SEO title is missing."},
            {"field": "tags", "status": "ok", "value": ["plant"]},
            {"field": "images", "status": "ok", "value": {"image_count": 1, "missing_alt_text": 0}},
        ],
        "issues": [{"field": "seo_title", "issue": "SEO title is missing."}],
    }

    p_missing_tags = {
        "product_id": "gid://shopify/Product/6",
        "title": "Metal Watering Can",
        "is_ready": False,
        "issue_count": 1,
        "has_title": True,
        "title_status": "ok",
        "title_missing": False,
        "has_description": True,
        "description_status": "ok",
        "has_images": True,
        "fields": [
            {"field": "title", "status": "ok", "value": "Metal Watering Can"},
            {"field": "description", "status": "ok", "value": {"text": "Stainless can.", "word_count": 40}},
            {"field": "seo", "status": "ok", "value": {"title": "Can", "description": "Watering can"}},
            {"field": "tags", "status": "issue", "value": [], "issue": "No product tags found."},
            {"field": "images", "status": "ok", "value": {"image_count": 1, "missing_alt_text": 0}},
        ],
        "issues": [{"field": "tags", "issue": "No product tags found."}],
    }

    p_missing_images = {
        "product_id": "gid://shopify/Product/7",
        "title": "Glass Terrarium",
        "is_ready": False,
        "issue_count": 1,
        "has_title": True,
        "title_status": "ok",
        "title_missing": False,
        "has_description": True,
        "description_status": "ok",
        "has_images": False,
        "images_missing": True,
        "fields": [
            {"field": "title", "status": "ok", "value": "Glass Terrarium"},
            {"field": "description", "status": "ok", "value": {"text": "Geometric glass.", "word_count": 50}},
            {"field": "seo", "status": "ok", "value": {"title": "Terrarium", "description": "Glass terrarium"}},
            {"field": "tags", "status": "ok", "value": ["decor"]},
            {"field": "images", "status": "issue", "value": {"image_count": 0, "missing_alt_text": 0}, "issue": "Product has no images."},
        ],
        "issues": [{"field": "images", "issue": "Product has no images."}],
    }

    return [
        p_good,
        p_missing_title,
        p_weak_title,
        p_missing_desc,
        p_missing_seo,
        p_missing_tags,
        p_missing_images,
    ]


# ---------------------------------------------------------------------------
# 1. Deterministic Filtering Tests
# ---------------------------------------------------------------------------

def test_missing_seo_returns_only_seo_affected_products(sample_catalog_audits):
    """Verify that filtering for SEO returns only products with SEO issues."""
    matched = [p for p in sample_catalog_audits if matches_issue_filter(p, "seo")]
    assert len(matched) == 1
    assert matched[0]["product_id"] == "gid://shopify/Product/5"
    assert matched[0]["title"] == "Bonsai Tree"


def test_missing_tags_returns_only_tag_affected_products(sample_catalog_audits):
    """Verify that filtering for tags returns only products with tag issues."""
    matched = [p for p in sample_catalog_audits if matches_issue_filter(p, "tags")]
    assert len(matched) == 1
    assert matched[0]["product_id"] == "gid://shopify/Product/6"
    assert matched[0]["title"] == "Metal Watering Can"


def test_missing_images_returns_only_image_affected_products(sample_catalog_audits):
    """Verify that filtering for images returns only products missing images."""
    matched = [p for p in sample_catalog_audits if matches_issue_filter(p, "images")]
    assert len(matched) == 1
    assert matched[0]["product_id"] == "gid://shopify/Product/7"
    assert matched[0]["title"] == "Glass Terrarium"


def test_missing_titles_returns_only_products_with_missing_titles(sample_catalog_audits):
    """Verify that filtering for missing_title returns only products with empty/missing titles."""
    matched = [p for p in sample_catalog_audits if matches_issue_filter(p, "missing_title")]
    assert len(matched) == 1
    assert matched[0]["product_id"] == "gid://shopify/Product/2"

    # Weak titles should be classified separately
    matched_weak = [p for p in sample_catalog_audits if matches_issue_filter(p, "weak_title")]
    assert len(matched_weak) == 1
    assert matched_weak[0]["product_id"] == "gid://shopify/Product/3"
    assert matched_weak[0]["title"] == "Product"

    # Title filter catches both
    matched_all_title = [p for p in sample_catalog_audits if matches_issue_filter(p, "title")]
    assert len(matched_all_title) == 2
    assert {p["product_id"] for p in matched_all_title} == {"gid://shopify/Product/2", "gid://shopify/Product/3"}


def test_unmatched_filter_never_returns_all_products(sample_catalog_audits):
    """Never return all products when a specific issue filter has no matches."""
    # When no product has weight issues:
    matched_weight = [p for p in sample_catalog_audits if matches_issue_filter(p, "weight")]
    assert matched_weight == []

    # When given an unrecognized filter:
    matched_unknown = [p for p in sample_catalog_audits if matches_issue_filter(p, "nonexistent_field")]
    assert matched_unknown == []


def test_issue_filter_from_message_parses_title_correctly():
    """Verify message parsing for title queries."""
    assert issue_filter_from_message("show products with missing titles") == "missing_title"
    assert issue_filter_from_message("which products have no title") == "missing_title"
    assert issue_filter_from_message("products with weak titles") == "weak_title"
    assert issue_filter_from_message("products with title issues") == "title"
    assert issue_filter_from_message("find products with missing SEO") == "seo"
    assert issue_filter_from_message("find products with missing tags") == "tags"
    assert issue_filter_from_message("find products without images") == "images"


# ---------------------------------------------------------------------------
# 2. Product Action Intent Classification Tests
# ---------------------------------------------------------------------------

def test_intent_routing_for_all_individual_actions():
    """Verify that every individual product action routes to its specific target fields."""
    # 1. Description only
    desc_intent = classify_product_intent("Improve description for Terracotta Planter")
    assert desc_intent["improvement_type"] == "description"
    assert desc_intent["target_fields"] == ["descriptionHtml"]
    assert desc_intent["is_image_request"] is False

    # 2. SEO only
    seo_intent = classify_product_intent("Improve SEO for Bonsai Tree")
    assert seo_intent["improvement_type"] == "seo"
    assert seo_intent["target_fields"] == ["seo"]
    assert seo_intent["is_image_request"] is False

    # 3. Title only
    title_intent = classify_product_intent("Improve title for Glass Terrarium")
    assert title_intent["improvement_type"] == "title"
    assert title_intent["target_fields"] == ["title"]
    assert title_intent["is_image_request"] is False

    # 4. Tags only
    tags_intent = classify_product_intent("Improve tags for Metal Watering Can")
    assert tags_intent["improvement_type"] == "tags"
    assert tags_intent["target_fields"] == ["tags"]
    assert tags_intent["is_image_request"] is False

    # 5. Image only
    img_intent = classify_product_intent("Improve image for Ceramic Pot")
    assert img_intent["improvement_type"] == "image"
    assert img_intent["target_fields"] == ["media"]
    assert img_intent["is_image_request"] is True

    # 6. All issues
    all_intent = classify_product_intent("Improve all issues for Ceramic Pot")
    assert all_intent["improvement_type"] == "combined"
    assert "descriptionHtml" in all_intent["target_fields"]
    assert "seo" in all_intent["target_fields"]
    assert "title" in all_intent["target_fields"]
    assert "tags" in all_intent["target_fields"]
    assert "media" in all_intent["target_fields"]


# ---------------------------------------------------------------------------
# 3. Action Workflow Isolation Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_image_action_does_not_invoke_description_generation():
    """Clicking Improve Image must never call description generation."""
    product = {
        "id": "gid://shopify/Product/100",
        "title": "Hanging Ceramic Planter",
        "productType": "Planter",
        "descriptionHtml": "<p>A small hanging ceramic pot.</p>",
        "seo": {"title": "Hanging Planter", "description": "Planter"},
        "tags": ["garden"],
        "images": {"nodes": []},
    }

    with patch("app.agent.recommender.generate_product_suggestions", new_callable=AsyncMock) as mock_gen_sugg:
        proposal = await prepare_description_proposal(
            product,
            improvement_type="image",
            target_fields=["media"],
            message="Improve image for Hanging Ceramic Planter",
        )

        # generate_product_suggestions must NOT be called when only media is targeted
        mock_gen_sugg.assert_not_called()

        # Prompt-only image proposals must never propose Shopify mutations.
        assert proposal["proposed_updates"] == {}
        assert proposal["is_read_only"] is True
        assert proposal["target_fields"] == ["media"]
        assert proposal["generation_prompt"]
        assert "hanging ceramic planter" in proposal["generation_prompt"].lower()
        assert "descriptionHtml" not in proposal["proposed_updates"]
        assert "seo" not in proposal["proposed_updates"]
        assert "title" not in proposal["proposed_updates"]


@pytest.mark.asyncio
async def test_description_action_does_not_invoke_image_generation():
    """Clicking Improve Description must never call image generation or propose media."""
    product = {
        "id": "gid://shopify/Product/101",
        "title": "Indoor Fern",
        "productType": "Live Plant",
        "descriptionHtml": "<p>Fern.</p>",
        "seo": {"title": "Fern", "description": "Fern"},
        "tags": ["indoor"],
        "images": {"nodes": []},
    }

    fake_suggestions = {
        "title_suggestion": "",
        "description_suggestion": "A lush, vibrant indoor fern with delicate fronds suitable for shaded living rooms.",
        "product_type_suggestion": "",
        "category_suggestion": "",
        "tags_suggestion": [],
        "seo_title_suggestion": "",
        "seo_description_suggestion": "",
        "image_alt_suggestions": [],
        "missing_information": [],
        "explanations": [],
    }

    with patch("app.agent.recommender.generate_product_suggestions", new_callable=AsyncMock, return_value=fake_suggestions):
        with patch("app.agent.image_service.prepare_product_image_proposal", new_callable=AsyncMock) as mock_img:
            proposal = await prepare_description_proposal(
                product,
                improvement_type="description",
                target_fields=["descriptionHtml"],
                message="Improve description for Indoor Fern",
            )

            # Image service must NOT be called
            mock_img.assert_not_called()

            # Proposal must only update descriptionHtml
            assert "descriptionHtml" in proposal["proposed_updates"]
            assert "media" not in proposal["proposed_updates"]
            assert "seo" not in proposal["proposed_updates"]


@pytest.mark.asyncio
async def test_image_action_returns_scene_suggestions_without_claiming_generation():
    """Image action returns prompt and scene suggestions, clearly marked as concept only."""
    product = {
        "id": "gid://shopify/Product/102",
        "title": "Handmade Macrame Plant Hanger",
        "productType": "Plant Hanger",
        "vendor": "ArtisanCraft",
        "descriptionHtml": "<p>100% cotton macrame cord plant hanger.</p>",
        "images": {"nodes": []},
    }

    proposal = await prepare_description_proposal(
        product,
        improvement_type="image",
        target_fields=["media"],
        message="Improve image for Handmade Macrame Plant Hanger",
    )

    # Prompt-only proposal: no Shopify media mutation is proposed.
    assert proposal["proposed_updates"] == {}
    assert proposal["is_read_only"] is True
    assert proposal["target_fields"] == ["media"]
    assert proposal["prompt_status"] == "Prompt Generated"
    assert "handmade macrame plant hanger" in proposal["generation_prompt"].lower()

    # Reason must clearly state no actual image was generated.
    reason = proposal["field_reasons"]["media"]
    assert "prompt generated" in reason.lower()
    assert "external image generation tool" in reason.lower()
    assert "upload to Shopify manually" in reason


# ---------------------------------------------------------------------------
# 4. Mutation Whitelist & Safety Tests
# ---------------------------------------------------------------------------

def test_protected_fields_cannot_be_mutated():
    """Ensure price, SKU, barcode, and inventory are blocked by whitelist validation."""
    with pytest.raises(ValueError, match="Unsupported product fields"):
        validate_and_build_product_input("gid://shopify/Product/1", {"price": "19.99"})

    with pytest.raises(ValueError, match="Unsupported product fields"):
        validate_and_build_product_input("gid://shopify/Product/1", {"sku": "SKU-123"})

    with pytest.raises(ValueError, match="Unsupported product fields"):
        validate_and_build_product_input("gid://shopify/Product/1", {"barcode": "1234567890"})

    with pytest.raises(ValueError, match="Unsupported product fields"):
        validate_and_build_product_input("gid://shopify/Product/1", {"inventory": 50})


def test_approved_fields_are_accepted():
    """Verify approvable fields are accepted."""
    inp = validate_and_build_product_input(
        "gid://shopify/Product/1",
        {
            "title": "New Title",
            "descriptionHtml": "<p>New Desc</p>",
            "tags": ["tag1", "tag2"],
            "seo": {"title": "SEO", "description": "SEO Desc"},
        },
    )
    assert inp["id"] == "gid://shopify/Product/1"
    assert inp["title"] == "New Title"
    assert inp["descriptionHtml"] == "<p>New Desc</p>"
    assert inp["tags"] == ["tag1", "tag2"]
    assert inp["seo"]["title"] == "SEO"



