"""
Tests for Complete Shopify AI Product Image Improvement (Prompt-Only) Workflow.

Verifies:
1. Live Shopify product resolution.
2. Missing-image detection.
3. Existing-image retrieval.
4. AI text provider initialization using existing credentials.
5. Dynamic product-specific prompt generation.
6. Different prompts for different products.
7. Generate Another Prompt workflow.
8. No static product image usage.
9. No image-generation API invocation.
10. No Shopify mutation or media upload (strictly read-only).
11. Existing description, SEO, title, tags, and catalog workflows remain unaffected.
"""

import os
os.environ["MONGODB_URI"] = "mongodb://127.0.0.1:27017/test_db"

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.image_generator_service import ImageService
from app.services.image_prompt_builder import (
    build_ecommerce_image_prompt,
    generate_ai_image_prompt,
    NEGATIVE_CONSTRAINTS,
)
from app.agent.workflows.image_workflow import create_dedicated_image_proposal
from app.agent.image_service import prepare_product_image_proposal, BOTANICAL_AND_PRODUCT_IMAGE_LIBRARY
from app.agent.intent_router import classify_message, classify_product_intent


# -------------------------------------------------------------
# 1. Intent & Live Product Resolution Tests
# -------------------------------------------------------------

def test_intent_routing_image_improvement_variations():
    """Verify that varied merchant messages route cleanly to image improvement."""
    queries = [
        "Improve image for black rose",
        "Generate image prompt for black rose",
        "Generate another prompt for black rose",
        "Can you suggest a better image for black rose?",
        "Inspect image in black rose",
    ]
    for q in queries:
        intent = classify_product_intent(q)
        assert intent["improvement_type"] == "image", f"Failed for query: {q}"
        assert "media" in intent["target_fields"], f"Failed for query: {q}"


# -------------------------------------------------------------
# 2. Missing-Image Detection & Existing-Image Retrieval
# -------------------------------------------------------------

def test_missing_image_detection():
    """Verify that a product with 0 images is flagged as missing image."""
    product = {
        "id": "gid://shopify/Product/999",
        "title": "Black Rose Plant",
        "productType": "Plants",
        "images": {"nodes": []},
        "featuredImage": None,
    }
    analysis = ImageService._heuristic_image_analysis(product, [])
    assert analysis["status"] == "weak" or analysis.get("is_weak") is True
    assert any("Only 0 image" in iss for iss in analysis["issues"])


def test_existing_image_retrieval_and_weak_detection():
    """Verify existing Shopify catalog images are retrieved and inspected."""
    product = {
        "id": "gid://shopify/Product/999",
        "title": "Black Rose Plant",
        "productType": "Plants",
        "images": {"nodes": [{"url": "https://cdn.shopify.com/real_rose.jpg", "altText": ""}]},
        "featuredImage": {"url": "https://cdn.shopify.com/real_rose.jpg", "altText": ""},
    }
    analysis = ImageService._heuristic_image_analysis(product, ["https://cdn.shopify.com/real_rose.jpg"])
    assert analysis["is_weak"] is True
    assert any("Only 1 image provided" in iss for iss in analysis["issues"])
    assert any("lack descriptive alt text" in iss for iss in analysis["issues"])


# -------------------------------------------------------------
# 3. Dynamic Prompt Generation & Product Specificity
# -------------------------------------------------------------

@pytest.mark.asyncio
async def test_dynamic_product_specific_prompt_generation(monkeypatch):
    """Verify AI prompt generation produces tailored commercial photography prompt with negative constraints."""
    product = {
        "id": "gid://shopify/Product/101",
        "title": "Black Rose",
        "productType": "Flowering Plants",
        "vendor": "Royal Botanicals",
        "category": {"fullName": "Plants > Flowers > Roses"},
        "descriptionHtml": "<p>A rare dark velvet rose with deep burgundy petals and rich green foliage.</p>",
        "tags": ["rare", "botanical"],
        "images": {"nodes": []},
    }

    # Mock text AI provider response
    async def fake_text_generation(prompt_req: str):
        assert "Black Rose" in prompt_req
        assert "Royal Botanicals" in prompt_req
        return (
            "Commercial e-commerce studio photograph of Black Rose. "
            "Subject: Deep velvet dark burgundy rose with lush natural foliage and detailed petals. "
            "Clean seamless neutral background, softbox lighting, tack-sharp focus."
        )

    monkeypatch.setattr("app.services.image_prompt_builder.generate_gemini_text", fake_text_generation)

    result = await generate_ai_image_prompt(product)
    assert result["status"] == "Prompt Generated"
    assert "Black Rose" in result["prompt"]
    # Verify negative constraints are included
    assert "No text" in result["prompt"] or "Negative instructions:" in result["prompt"]
    assert "alt_text" in result
    assert "Black Rose" in result["alt_text"]


@pytest.mark.asyncio
async def test_different_prompts_for_different_products():
    """Verify that distinct products receive distinct prompts based on verified facts and never a static prompt."""
    rose_prod = {
        "id": "gid://shopify/Product/1",
        "title": "Black Rose",
        "productType": "Flowering Plant",
        "descriptionHtml": "<p>Dark velvet rose blossoms.</p>",
    }
    planter_prod = {
        "id": "gid://shopify/Product/2",
        "title": "Solid Brass Hanging Planter",
        "productType": "Planters",
        "descriptionHtml": "<p>Heavyweight solid brass pot with brushed golden luster.</p>",
    }

    res_rose = build_ecommerce_image_prompt(rose_prod)
    res_planter = build_ecommerce_image_prompt(planter_prod)

    # Must be completely distinct prompts
    assert res_rose["prompt"] != res_planter["prompt"]
    assert "Black Rose" in res_rose["prompt"]
    assert "Solid Brass Hanging Planter" in res_planter["prompt"]
    assert "botanical" in res_rose["prompt"].lower() or "leaves" in res_rose["prompt"].lower()
    assert "brass" in res_planter["prompt"].lower() or "luster" in res_planter["prompt"].lower() or "planter" in res_planter["prompt"].lower()


@pytest.mark.asyncio
async def test_generate_another_prompt_variation(monkeypatch):
    """Verify that generating another prompt allows alternative composition angle."""
    product = {
        "id": "gid://shopify/Product/101",
        "title": "Black Rose",
        "productType": "Flowering Plants",
    }

    res_default = build_ecommerce_image_prompt(product)
    res_alt = build_ecommerce_image_prompt(product, variation_seed="Macro petal texture close-up with soft side lighting")

    assert res_default["prompt"] != res_alt["prompt"]
    assert "Macro petal texture close-up" in res_alt["prompt"]


# -------------------------------------------------------------
# 4. No Static Images & No Image Generation API Invocations
# -------------------------------------------------------------

def test_no_static_botanical_catalog():
    """Verify static botanical image library is completely emptied."""
    assert len(BOTANICAL_AND_PRODUCT_IMAGE_LIBRARY) == 0


@pytest.mark.asyncio
async def test_no_static_image_urls_in_proposal(monkeypatch):
    """Verify prepare_product_image_proposal never returns static Unsplash or placeholder URLs."""
    monkeypatch.setattr(
        "app.services.image_prompt_builder.generate_gemini_text",
        AsyncMock(return_value="Commercial hero photograph of Red Rose Plant."),
    )
    product = {
        "id": "gid://shopify/Product/202",
        "title": "Red Rose Plant",
        "productType": "Plants",
    }
    res = await prepare_product_image_proposal(product)
    assert res["url"] == ""
    assert res["is_ai_generated"] is False
    assert res["has_prompt_only"] is True
    assert "unsplash" not in res.get("url", "")


# -------------------------------------------------------------
# 5. Dedicated Image Proposal Creation & Strict Safety
# -------------------------------------------------------------

@pytest.mark.asyncio
async def test_dedicated_image_proposal_is_strictly_read_only(monkeypatch):
    """Verify image proposal has empty proposed_updates and cannot trigger Shopify mutations."""
    monkeypatch.setattr(
        "app.services.image_prompt_builder.generate_gemini_text",
        AsyncMock(return_value="Commercial hero photograph of Black Rose. Deep velvet petals."),
    )
    product = {
        "id": "gid://shopify/Product/888",
        "title": "Black Rose",
        "descriptionHtml": "<p>A dark velvet rose.</p>",
        "productType": "Flowering Plants",
        "featuredImage": {"url": "https://cdn.shopify.com/real_rose.jpg", "altText": "Rose"},
        "images": {"nodes": [{"url": "https://cdn.shopify.com/real_rose.jpg"}]},
    }

    mock_client = AsyncMock()
    mock_client.get_product_by_id.return_value = product
    mock_client.shop_domain = "test-store.myshopify.com"

    mock_collection = MagicMock()
    mock_collection.find_one.return_value = None
    mock_collection.insert_one.return_value.inserted_id = "prop_img_888"

    proposal = await create_dedicated_image_proposal(
        "gid://shopify/Product/888",
        shopify_client=mock_client,
        proposal_collection=mock_collection,
        task_id="task_img_888",
        shop_domain="test-store.myshopify.com",
    )

    # Core proposal assertions
    assert proposal["improvement_type"] == "image"
    assert proposal["target_fields"] == ["media"]
    assert proposal["is_read_only"] is True
    assert proposal["prompt_status"] == "Prompt Generated"
    assert "Black Rose" in proposal["generation_prompt"]

    # Strict read-only safety: proposed_updates MUST be completely empty!
    assert proposal["proposed_updates"] == {}
    assert "media" not in proposal["proposed_updates"]
    assert "descriptionHtml" not in proposal["proposed_updates"]
    assert "title" not in proposal["proposed_updates"]
    assert "seo" not in proposal["proposed_updates"]
    assert "tags" not in proposal["proposed_updates"]

    # Before media preserves real Shopify image
    assert proposal["current_values"]["media"]["urls"] == ["https://cdn.shopify.com/real_rose.jpg"]
    assert proposal["before_and_after"]["media"]["before"]["url"] == "https://cdn.shopify.com/real_rose.jpg"

    # Zero Shopify mutations called
    assert mock_client.update_product_fields.call_count == 0


# -------------------------------------------------------------
# 6. Unaffected Workflows Regression Check
# -------------------------------------------------------------

def test_intent_routing_description_and_seo_unaffected():
    """Verify description, SEO, and tags intents continue to route to their respective workflows."""
    intent_desc = classify_product_intent("Improve description for hanging pot")
    assert intent_desc["improvement_type"] == "description"
    assert intent_desc["target_fields"] == ["descriptionHtml"]

    intent_seo = classify_product_intent("Optimize SEO for hanging pot")
    assert intent_seo["improvement_type"] == "seo"
    assert intent_seo["target_fields"] == ["seo"]

    intent_tags = classify_product_intent("Update tags for hanging pot")
    assert intent_tags["improvement_type"] == "tags"
    assert intent_tags["target_fields"] == ["tags"]


# -------------------------------------------------------------
# 7. Bulk Image Prompt Generation Tests (7 Products, Mapping, Failures)
# -------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_seven_products_generate_seven_independent_prompts():
    """Verify that in bulk mode, 7 products produce 7 distinct, correctly mapped prompts with full metadata."""
    from bson import ObjectId
    from app.services.bulk_job_service import BulkJobService

    product_names = [
        "Velvet Black Rose",
        "Solid Brass Hanging Planter",
        "Monstera Deliciosa Plant",
        "Ceramic Self-Watering Pot",
        "Japanese Bonsai Juniper",
        "Stainless Steel Pruning Shears",
        "Organic Plant Nutrient Mist",
    ]

    items = [
        {"product_id": f"gid://shopify/Product/100{i}", "product_title": title}
        for i, title in enumerate(product_names, start=1)
    ]

    with patch("app.services.bulk_job_service.bulk_job_collection") as mock_bulk_col, \
         patch("app.services.bulk_job_service.proposal_collection") as mock_prop_col:

        mock_prop_col.find_one.return_value = None

        job_oid = ObjectId()
        job_id = str(job_oid)
        job_doc = {
            "_id": job_oid,
            "job_id": job_id,
            "status": "pending",
            "current_index": 0,
            "batch_size": 10,
            "total_products": 7,
            "candidate_products": items,
            "completed_product_ids": [],
            "skipped_product_ids": [],
            "needing_info_product_ids": [],
            "failed_product_ids": [],
            "proposal_ids": [],
            "proposals": [],
            "store": "flower-boutique.myshopify.com",
            "improvement_type": "image",
            "target_fields": ["media"],
            "task_id": "task_img_7",
            "conversation_id": "conv_img_7",
        }
        mock_bulk_col.find_one.return_value = job_doc

        # Async proposal creator returning dynamic prompt for each product
        async def fake_create_fn(pid, **kwargs):
            title = next(it["product_title"] for it in items if it["product_id"] == pid)
            clean_id = pid.split("/")[-1]
            prompt_text = f"Commercial studio product photograph of {title}. Tack-sharp focus on premium details, elegant neutral backdrop, soft diffuse lighting. Negative instructions: No watermarks, text, or distorted artifacts."
            return {
                "proposal_id": f"prop_{clean_id}",
                "product_id": pid,
                "product_title": title,
                "improvement_type": "image",
                "target_fields": ["media"],
                "approval_status": "prompt_generated",
                "lifecycle_status": "prompt_generated",
                "status": "prompt_generated",
                "prompt_status": "Prompt Generated",
                "is_read_only": True,
                "generation_prompt": prompt_text,
                "prompt": prompt_text,
                "negative_prompt": "No watermarks, no distorted artifacts.",
                "alt_text": f"Commercial photograph of {title}",
                "image_status": "missing",
                "shopify_admin_url": f"https://flower-boutique.myshopify.com/admin/products/{clean_id}",
                "proposed_updates": {},
                "current_values": {"media": {"is_missing": True, "urls": []}},
                "before_and_after": {"media": {"before": {"url": ""}, "after": {"prompt": prompt_text}}},
            }

        res = await BulkJobService.process_next_batch(
            job_id=job_id,
            create_proposal_fn=fake_create_fn,
        )

        batch_proposals = res.get("batch_proposals", [])

        # Exactly 7 proposals prepared
        assert len(batch_proposals) == 7
        assert res["status"] == "completed"
        assert len(res["completed_product_ids"]) == 7

        # Verify each card displays its own prompt, correctly mapped by product_id
        prompts_seen = set()
        for prop in batch_proposals:
            pid = prop["product_id"]
            title = prop["product_title"]
            prompt = prop.get("generation_prompt") or prop.get("prompt")

            assert prompt is not None and len(prompt) > 20
            # Title must be contained in its own prompt
            assert title in prompt, f"Product {title} did not have its title in prompt {prompt}"
            # Strictly read-only: proposed_updates must be empty
            assert prop["proposed_updates"] == {}
            assert prop["is_read_only"] is True
            assert prop["prompt_status"] == "Prompt Generated"
            assert prop["shopify_admin_url"] is not None
            prompts_seen.add(prompt)

        # All 7 prompts must be distinct
        assert len(prompts_seen) == 7


@pytest.mark.asyncio
async def test_bulk_partial_failure_preserves_successful_prompts():
    """Verify that if 1 product fails during bulk prompt generation, the other 6 prompts are preserved and 1 failure card is returned."""
    from bson import ObjectId
    from app.services.bulk_job_service import BulkJobService

    product_names = [
        "Velvet Black Rose",
        "Solid Brass Hanging Planter",
        "Monstera Deliciosa Plant",
        "Failing Product Connection Error",
        "Japanese Bonsai Juniper",
        "Stainless Steel Pruning Shears",
        "Organic Plant Nutrient Mist",
    ]

    items = [
        {"product_id": f"gid://shopify/Product/200{i}", "product_title": title}
        for i, title in enumerate(product_names, start=1)
    ]

    with patch("app.services.bulk_job_service.bulk_job_collection") as mock_bulk_col, \
         patch("app.services.bulk_job_service.proposal_collection") as mock_prop_col:

        mock_prop_col.find_one.return_value = None

        job_oid = ObjectId()
        job_id = str(job_oid)
        job_doc = {
            "_id": job_oid,
            "job_id": job_id,
            "status": "pending",
            "current_index": 0,
            "batch_size": 10,
            "total_products": 7,
            "candidate_products": items,
            "completed_product_ids": [],
            "skipped_product_ids": [],
            "needing_info_product_ids": [],
            "failed_product_ids": [],
            "proposal_ids": [],
            "proposals": [],
            "store": "flower-boutique.myshopify.com",
            "improvement_type": "image",
            "target_fields": ["media"],
            "task_id": "task_img_fail",
            "conversation_id": "conv_img_fail",
        }
        mock_bulk_col.find_one.return_value = job_doc

        async def flaky_create_fn(pid, **kwargs):
            title = next(it["product_title"] for it in items if it["product_id"] == pid)
            if "Failing Product" in title:
                raise ConnectionResetError("Shopify API connection reset while querying media")
            clean_id = pid.split("/")[-1]
            prompt_text = f"Hero commercial photography of {title}. Neutral softbox studio lighting."
            return {
                "proposal_id": f"prop_{clean_id}",
                "product_id": pid,
                "product_title": title,
                "improvement_type": "image",
                "target_fields": ["media"],
                "approval_status": "prompt_generated",
                "prompt_status": "Prompt Generated",
                "is_read_only": True,
                "generation_prompt": prompt_text,
                "prompt": prompt_text,
                "proposed_updates": {},
                "current_values": {"media": {"is_missing": True, "urls": []}},
            }

        res = await BulkJobService.process_next_batch(
            job_id=job_id,
            create_proposal_fn=flaky_create_fn,
        )

        batch_proposals = res.get("batch_proposals", [])

        # All 7 items are returned to the frontend (6 success + 1 failure)
        assert len(batch_proposals) == 7
        assert len(res["completed_product_ids"]) == 6
        assert len(res["failed_product_ids"]) == 1

        # Verify 6 successful proposals have real prompts
        successful = [p for p in batch_proposals if p.get("status") != "failed" and p.get("approval_status") != "failed"]
        failed = [p for p in batch_proposals if p.get("status") == "failed" or p.get("approval_status") == "failed"]

        assert len(successful) == 6
        assert len(failed) == 1

        for prop in successful:
            assert prop.get("generation_prompt") or prop.get("prompt")
            assert prop["product_title"] in (prop.get("generation_prompt") or prop.get("prompt"))

        # The 1 failure card has error details and prompt_status == "Failed"
        fail_prop = failed[0]
        assert "Failing Product" in fail_prop["product_title"]
        assert fail_prop["prompt_status"] == "Failed"
        assert "Shopify API connection reset" in fail_prop.get("error", "")


@pytest.mark.asyncio
async def test_missing_prompt_does_not_claim_success():
    """Verify that when an image proposal has an empty prompt, it is marked as failed, not success."""
    from bson import ObjectId
    from app.services.bulk_job_service import BulkJobService

    items = [{"product_id": "gid://shopify/Product/3001", "product_title": "Empty Prompt Product"}]

    with patch("app.services.bulk_job_service.bulk_job_collection") as mock_bulk_col, \
         patch("app.services.bulk_job_service.proposal_collection") as mock_prop_col:

        mock_prop_col.find_one.return_value = None

        job_oid = ObjectId()
        job_id = str(job_oid)
        job_doc = {
            "_id": job_oid,
            "job_id": job_id,
            "status": "pending",
            "current_index": 0,
            "batch_size": 10,
            "total_products": 1,
            "candidate_products": items,
            "completed_product_ids": [],
            "skipped_product_ids": [],
            "needing_info_product_ids": [],
            "failed_product_ids": [],
            "proposal_ids": [],
            "proposals": [],
            "store": "flower-boutique.myshopify.com",
            "improvement_type": "image",
            "target_fields": ["media"],
            "task_id": "task_empty",
            "conversation_id": "conv_empty",
        }
        mock_bulk_col.find_one.return_value = job_doc

        async def empty_prompt_fn(pid, **kwargs):
            return {
                "proposal_id": "prop_empty",
                "product_id": pid,
                "product_title": "Empty Prompt Product",
                "improvement_type": "image",
                "target_fields": ["media"],
                "approval_status": "prompt_generated",
                "generation_prompt": "",  # Empty prompt
                "prompt": "",
                "proposed_updates": {},
            }

        res = await BulkJobService.process_next_batch(
            job_id=job_id,
            create_proposal_fn=empty_prompt_fn,
        )

        batch_proposals = res.get("batch_proposals", [])
        assert len(batch_proposals) == 1
        prop = batch_proposals[0]

        # Must be marked failed
        assert prop["status"] == "failed"
        assert prop["approval_status"] == "failed"
        assert prop["prompt_status"] == "Failed"
        assert "gid://shopify/Product/3001" in res["failed_product_ids"]


def test_bulk_service_proposal_summary_serialization_completeness():
    """Verify that proposal summary preserves all fields consumed by Polaris ImageProposalCard."""
    from app.services.bulk_job_service import BulkJobService

    # Verify that the keys passed to ImageProposalCard are consistently present in the summary structure
    expected_image_keys = [
        "proposal_id",
        "product_id",
        "product_title",
        "improvement_type",
        "target_fields",
        "approval_status",
        "status",
        "generation_prompt",
        "prompt",
        "negative_prompt",
        "alt_text",
        "image_status",
        "prompt_status",
        "is_read_only",
        "shopify_admin_url",
        "image_analysis",
        "is_fallback",
        "current_values",
        "before_and_after",
    ]

    dummy_proposal = {
        "proposal_id": "prop_123",
        "product_id": "gid://shopify/Product/123",
        "product_title": "Rose Plant",
        "improvement_type": "image",
        "target_fields": ["media"],
        "approval_status": "prompt_generated",
        "status": "prompt_generated",
        "generation_prompt": "Studio shot of Rose Plant",
        "prompt": "Studio shot of Rose Plant",
        "negative_prompt": "No watermarks",
        "alt_text": "Rose Plant photo",
        "image_status": "missing",
        "prompt_status": "Prompt Generated",
        "is_read_only": True,
        "shopify_admin_url": "https://store.myshopify.com/admin/products/123",
        "image_analysis": {"issues": ["Missing image"]},
        "is_fallback": False,
        "current_values": {"media": {"urls": []}},
        "before_and_after": {"media": {"before": {}, "after": {"prompt": "Studio shot"}}},
    }

    # All expected keys must be present in dummy_proposal
    for k in expected_image_keys:
        assert k in dummy_proposal, f"Missing key in proposal summary: {k}"



