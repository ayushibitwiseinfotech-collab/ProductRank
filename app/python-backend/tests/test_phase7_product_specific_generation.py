"""
Tests for product-specific image prompts and Shopify upload safety.

The current image workflow generates prompts only. It does not generate
local images or automatically upload generated images to Shopify.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.image_prompt_builder import build_ecommerce_image_prompt


class TestProductSpecificPromptConstruction:

    def test_black_rose_succulent_prompt(self):
        product = {
            "id": "gid://shopify/Product/15488486178921",
            "title": "Black Rose plant",
            "descriptionHtml": "<p>Stunning dark rosette succulent plant.</p>",
            "productType": "Plants",
            "tags": ["succulent", "aeonium", "indoor"],
        }

        result = build_ecommerce_image_prompt(product)
        prompt = result["prompt"].lower()

        assert (
            "aeonium" in prompt
            or "succulent" in prompt
            or "black rose" in prompt
        )
        assert "rosette" in prompt or "burgundy" in prompt
        assert "pink" not in prompt

    def test_pinkflower_plant_prompt(self):
        product = {
            "id": "gid://shopify/Product/15488486178922",
            "title": "Pinkflower plant",
            "descriptionHtml": (
                "<p>Beautiful flowering houseplant with bright pink blooms.</p>"
            ),
            "productType": "Flowering Plants",
            "tags": ["flowering", "pink", "indoor"],
        }

        result = build_ecommerce_image_prompt(product)
        prompt = result["prompt"].lower()

        assert "pink" in prompt
        assert (
            "flower" in prompt
            or "blossom" in prompt
            or "bloom" in prompt
        )
        assert "aeonium" not in prompt
        assert "black rose" not in prompt

    def test_ceramic_planter_prompt_has_no_invented_plants(self):
        product = {
            "id": "gid://shopify/Product/15488486178923",
            "title": "Ceramic planter",
            "descriptionHtml": (
                "<p>Handcrafted minimalist ceramic planter pot.</p>"
            ),
            "productType": "Home & Garden",
            "tags": ["planter", "pot", "ceramic"],
        }

        result = build_ecommerce_image_prompt(product)
        prompt = result["prompt"].lower()
        negative_prompt = result["negative_prompt"].lower()

        assert "ceramic planter" in prompt or "ceramic pot" in prompt
        assert (
            "empty ceramic" in prompt
            or "clean lines" in prompt
            or "craftsmanship" in prompt
        )
        assert (
            "live plants" in negative_prompt
            or "flowers" in negative_prompt
            or "soil" in negative_prompt
        )


class TestProposalExecutorUploadGuard:

    @pytest.mark.asyncio
    async def test_approve_rejects_mock_generated_image(self):
        from app.agent.proposals.executor import approve_description_proposal

        proposal_id = "507f1f77bcf86cd799439011"
        product_gid = "gid://shopify/Product/15488486178921"

        mock_proposal = {
            "_id": proposal_id,
            "proposal_id": proposal_id,
            "product_id": product_gid,
            "store": "test-store.myshopify.com",
            "approval_status": "pending",
            "lifecycle_status": "pending",
            "improvement_type": "image",
            "current_values": {"title": "Test Product"},
            "proposed_updates": {
                "media": {
                    "url": (
                        "/static/generated_images/test-store.myshopify.com/"
                        "15488486178921/mock.webp"
                    ),
                    "filename": "mock.webp",
                }
            },
            "generated_image": {
                "mock_mode": True,
                "engine": "mock-engine",
                "static_url": (
                    "/static/generated_images/test-store.myshopify.com/"
                    "15488486178921/mock.webp"
                ),
            },
        }

        mock_collection = MagicMock()
        mock_collection.find_one.return_value = mock_proposal
        mock_collection.update_one.return_value = MagicMock(modified_count=1)

        mock_shopify_client = MagicMock()
        mock_shopify_client.normalize_product_id = lambda pid: pid
        mock_shopify_client.get_product_by_id = AsyncMock(
            return_value={
                "id": product_gid,
                "title": "Test Product",
            }
        )

        with patch(
            "app.agent.proposals.executor._resolve_proposal_store",
            return_value="test-store.myshopify.com",
        ):
            with pytest.raises(ValueError) as exc_info:
                await approve_description_proposal(
                    proposal_id=proposal_id,
                    proposal_collection=mock_collection,
                    shopify_client=mock_shopify_client,
                    settings=MagicMock(),
                    shop_domain="test-store.myshopify.com",
                )

        assert (
            "Mock-generated preview images cannot be uploaded to Shopify"
            in str(exc_info.value)
        )

        mock_shopify_client.execute_graphql.assert_not_called()
