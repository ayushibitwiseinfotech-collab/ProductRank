"""
Regression tests for Title Assessment, Title-Only Proposal Generation,
and Proposal Approval/Execution/Verification Status Separation.
"""

from unittest.mock import AsyncMock, patch

import pytest

from app.agent.intent_router import classify_product_intent
from app.agent.recommender import prepare_description_proposal
from app.agent_guides.title.evaluator import TitleEvaluator


def _sample_product(title: str, *, description: str = "<p>Fresh Orange juice made from ripe oranges.</p>", vendor: str = "AyuSplash"):
    return {
        "id": "gid://shopify/Product/999001",
        "title": title,
        "descriptionHtml": description,
        "vendor": vendor,
        "productType": "Orange Juice",
        "tags": ["juice", "beverage", "orange"],
        "seo": {"title": "AyuSplash Orange Juice", "description": "Refreshing orange juice by AyuSplash."},
        "images": {"nodes": [{"url": "https://cdn.example.com/orange.jpg", "altText": "Orange juice bottle"}]},
    }


def test_random_title_is_flagged_for_improvement():
    prod = _sample_product("djfhdfjcdnfdskrjg")
    res = TitleEvaluator.evaluate(prod)
    assert res["needs_improvement"] is True
    assert res["is_meaningless"] is True
    assert res["status"] == "weak"


def test_meaningful_title_passes_assessment():
    prod = _sample_product("AyuSplash Orange Juice")
    res = TitleEvaluator.evaluate(prod)
    assert res["needs_improvement"] is False
    assert res["is_meaningless"] is False
    assert res["status"] == "good"


@pytest.mark.asyncio
async def test_improve_title_generates_title_only_proposal_for_random_title():
    prod = _sample_product("djfhdfjcdnfdskrjg")

    with patch("app.agent_guides.title.suggester.generate_gemini_text", new=AsyncMock(return_value="")):
        proposal = await prepare_description_proposal(
            prod,
            evidence={"validation_status": "shopify_data_only", "missing_information": []},
            message="Improve title for djfhdfjcdnfdskrjg",
            target_fields=["title"],
            improvement_type="title",
        )

    assert proposal.get("status") != "already_good"
    assert list(proposal["proposed_updates"].keys()) == ["title"]
    assert proposal["proposed_updates"]["title"] == "AyuSplash Orange Juice"
    assert "descriptionHtml" not in proposal["proposed_updates"]
    assert "seo" not in proposal["proposed_updates"]
    assert "tags" not in proposal["proposed_updates"]
    assert "media" not in proposal["proposed_updates"]
    assert "productType" not in proposal["proposed_updates"]
    # Proposal generation does not imply approval or verification
    assert proposal.get("approval_status") in {None, "pending", "awaiting_proposal_approval"}
    assert proposal.get("verified") is not True


@pytest.mark.asyncio
async def test_good_title_legitimately_returns_no_changes():
    prod = _sample_product("AyuSplash Orange Juice")

    proposal = await prepare_description_proposal(
        prod,
        evidence={"validation_status": "shopify_data_only", "missing_information": []},
        message="Improve title for AyuSplash Orange Juice",
        target_fields=["title"],
        improvement_type="title",
    )

    assert proposal["status"] == "already_good"
    assert proposal["approval_status"] == "already_good"
    assert proposal["lifecycle_status"] == "no_change_required"
    assert proposal["proposed_updates"] == {}


@pytest.mark.asyncio
async def test_full_proper_not_only_title_overrides_stale_title_target_fields():
    intent = classify_product_intent(
        "I want this product AyuSplash Orange Juice full proper, not only title."
    )
    assert intent["improvement_type"] == "combined"
    assert "descriptionHtml" in intent["target_fields"]
    assert "seo" in intent["target_fields"]

    # Product has good title ("AyuSplash Orange Juice") but missing description & SEO
    prod = {
        "id": "gid://shopify/Product/999002",
        "title": "AyuSplash Orange Juice",
        "descriptionHtml": "",
        "vendor": "AyuSplash",
        "productType": "Orange Juice",
        "tags": ["juice", "beverage", "orange"],
        "seo": {"title": "", "description": ""},
        "images": {"nodes": [{"url": "https://cdn.example.com/orange.jpg", "altText": "Orange juice"}]},
    }

    with patch(
        "app.agent.recommender.generate_product_suggestions",
        new=AsyncMock(
            return_value={
                "description_suggestion": "<p>Refreshing AyuSplash Orange Juice for daily enjoyment.</p>",
                "seo_title_suggestion": "AyuSplash Orange Juice",
                "seo_description_suggestion": "Shop AyuSplash Orange Juice, a refreshing beverage choice for your daily routine.",
                "tags_suggestion": [],
                "explanations": ["Added missing description and SEO metadata."],
                "missing_information": [],
            }
        ),
    ):
        proposal = await prepare_description_proposal(
            prod,
            evidence={"validation_status": "shopify_data_only", "missing_information": []},
            message="I want this product AyuSplash Orange Juice full proper, not only title.",
            # Simulate stale Title button selection
            target_fields=["title"],
        )

    assert proposal.get("status") != "already_good"
    assert "descriptionHtml" in proposal["proposed_updates"]
    assert "seo" in proposal["proposed_updates"]
    # Good title should remain untouched
    assert "title" not in proposal["proposed_updates"]
    assessment_keys = [a["key"] for a in proposal["field_assessments"]]
    assert assessment_keys == ["title", "descriptionHtml", "seo_title", "seo_description"]
    assert proposal["field_assessments"][0]["field_status"] == "no_change_required"
    assert proposal["field_assessments"][1]["field_status"] == "needs_improvement"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt",
    [
        "i want this product AyuSplash Orange Juice ready",
        "Make this product ready.",
        "Make this product full proper.",
        "Not only title.",
    ],
)
async def test_full_optimization_prompts_evaluate_all_four_fields(prompt):
    intent = classify_product_intent(prompt)
    assert intent["improvement_type"] == "combined"
    assert "title" in intent["target_fields"]
    assert "descriptionHtml" in intent["target_fields"]
    assert "seo" in intent["target_fields"]

    prod = {
        "id": "gid://shopify/Product/999003",
        "title": "AyuSplash Orange Juice",
        "descriptionHtml": "",
        "vendor": "AyuSplash",
        "productType": "Orange Juice",
        "tags": ["juice", "beverage", "orange"],
        "seo": {"title": "", "description": ""},
        "images": {"nodes": [{"url": "https://cdn.example.com/orange.jpg", "altText": "Orange juice"}]},
    }

    with patch(
        "app.agent.recommender.generate_product_suggestions",
        new=AsyncMock(
            return_value={
                "description_suggestion": "<p>Refreshing AyuSplash Orange Juice.</p>",
                "seo_title_suggestion": "AyuSplash Orange Juice",
                "seo_description_suggestion": "Shop AyuSplash Orange Juice for refreshing citrus flavor.",
                "tags_suggestion": [],
                "explanations": ["Added missing description and SEO metadata."],
                "missing_information": [],
            }
        ),
    ):
        proposal = await prepare_description_proposal(
            prod,
            evidence={"validation_status": "shopify_data_only", "missing_information": []},
            message=prompt,
            target_fields=intent["target_fields"],
            improvement_type=intent["improvement_type"],
        )

    assert [a["key"] for a in proposal["field_assessments"]] == [
        "title",
        "descriptionHtml",
        "seo_title",
        "seo_description",
    ]
    assert proposal["field_assessments"][0]["field_status"] == "no_change_required"
    assert proposal["field_assessments"][1]["field_status"] == "needs_improvement"
    assert proposal["field_assessments"][2]["field_status"] == "needs_improvement"
    assert proposal["field_assessments"][3]["field_status"] == "needs_improvement"
    assert "media" not in proposal["proposed_updates"]
    assert proposal["generation_prompt"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt",
    [
        "Fix all issues for AyuSplash Orange Juice",
        "Make this product complete",
    ],
)
async def test_fix_all_and_complete_do_not_invoke_image_generation(prompt):
    intent = classify_product_intent(prompt)
    assert intent["improvement_type"] == "combined"
    assert intent["is_image_request"] is False
    assert "media" not in intent["target_fields"]

    prod = {
        "id": "gid://shopify/Product/999004",
        "title": "AyuSplash Orange Juice",
        "descriptionHtml": "",
        "vendor": "AyuSplash",
        "productType": "Orange Juice",
        "tags": ["juice", "beverage", "orange"],
        "seo": {"title": "", "description": ""},
        "images": {"nodes": []},
    }

    with patch(
        "app.agent.recommender.generate_product_suggestions",
        new=AsyncMock(
            return_value={
                "description_suggestion": "<p>Refreshing AyuSplash Orange Juice.</p>",
                "seo_title_suggestion": "AyuSplash Orange Juice",
                "seo_description_suggestion": "Shop AyuSplash Orange Juice for refreshing citrus flavor.",
                "tags_suggestion": [],
                "explanations": ["Added missing description and SEO metadata."],
                "missing_information": [],
            }
        ),
    ), patch(
        "app.agent.image_service.prepare_product_image_proposal",
        new=AsyncMock(side_effect=AssertionError("Image generation must not be called")),
    ):
        proposal = await prepare_description_proposal(
            prod,
            evidence={"validation_status": "shopify_data_only", "missing_information": []},
            message=prompt,
            target_fields=intent["target_fields"],
            improvement_type=intent["improvement_type"],
        )

    assert "media" not in proposal["proposed_updates"]
    assert proposal["generation_prompt"] == ""
    assert [a["key"] for a in proposal["field_assessments"]] == [
        "title",
        "descriptionHtml",
        "seo_title",
        "seo_description",
    ]


def test_explicit_image_request_still_routes_to_image_workflow():
    intent = classify_product_intent("Generate product image for AyuSplash Orange Juice")
    assert intent["improvement_type"] == "image"
    assert intent["is_image_request"] is True
    assert intent["target_fields"] == ["media"]
