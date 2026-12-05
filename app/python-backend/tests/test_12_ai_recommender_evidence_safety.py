
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.agent import recommender
from app.agent import evidence_validator


@pytest.fixture
def sample_product():
    return {
        "id": "gid://shopify/Product/123456",
        "title": "Patio Pink Rose Plant",
        "vendor": "GreenRoot",
        "productType": "Plant",
        "category": {"fullName": "Plants"},
        "tags": ["rose", "garden"],
        "descriptionHtml": "<p>A pink rose plant for gardens.</p>",
        "seo": {
            "title": "",
            "description": "",
        },
        "images": {
            "nodes": [
                {"altText": "Pink rose plant"},
                {"altText": None},
            ]
        },
        "variants": {
            "nodes": [
                {
                    "title": "Default",
                    "sku": "ROSE-001",
                    "barcode": "123456789",
                    "price": "12.00",
                    "compareAtPrice": None,
                    "requiresShipping": True,
                }
            ]
        },
    }


def valid_evidence():
    return {
        "validation_status": "review_required",
        "product_identity_match": True,
        "verified_facts": [
            {
                "fact": "The plant produces pink flowers.",
                "source_urls": ["https://example.com/rose"],
                "reason": "The inspected page describes pink flowers.",
            }
        ],
        "uncertain_facts": [],
        "missing_information": [],
        "conflicts": [],
        "approval_required": True,
    }


# ---------------------------------------------------------
# 1. Verified Shopify product facts
# ---------------------------------------------------------

def test_build_verified_product_facts_uses_shopify_data(sample_product):
    facts = recommender.build_verified_product_facts(sample_product)

    assert facts["id"] == sample_product["id"]
    assert facts["title"] == "Patio Pink Rose Plant"
    assert facts["vendor"] == "GreenRoot"
    assert facts["product_type"] == "Plant"
    assert facts["category"] == "Plants"
    assert facts["tags"] == ["rose", "garden"]
    assert facts["seo_title"] == ""
    assert facts["images"] == [
        {"alt_text": "Pink rose plant"},
        {"alt_text": None},
    ]
    assert facts["variants"][0]["sku"] == "ROSE-001"
    assert facts["variants"][0]["price"] == "12.00"


def test_build_verified_product_facts_handles_missing_fields():
    facts = recommender.build_verified_product_facts({
        "id": "gid://shopify/Product/1",
        "title": "Sample Product",
    })

    assert facts["id"] == "gid://shopify/Product/1"
    assert facts["title"] == "Sample Product"
    assert facts["tags"] == []
    assert facts["existing_description"] == ""
    assert facts["images"] == []
    assert facts["variants"] == []


# ---------------------------------------------------------
# 2. AI response parsing and customer-facing text cleanup
# ---------------------------------------------------------

def test_parse_ai_json_accepts_markdown_json():
    raw = '```json\n{"title_suggestion": "Better title"}\n```'

    result = recommender.parse_ai_json(raw)

    assert result == {"title_suggestion": "Better title"}


def test_parse_ai_json_rejects_invalid_json():
    with pytest.raises(ValueError, match="invalid JSON"):
        recommender.parse_ai_json('{"title_suggestion": }')


def test_parse_ai_json_rejects_non_object_response():
    with pytest.raises(
        ValueError,
        match="did not return valid JSON suggestions",
    ):
        recommender.parse_ai_json('["not", "an", "object"]')


def test_clean_description_removes_internal_sections():
    result = recommender.clean_description(
        "Improved description:\n"
        "A pink rose plant for gardens.\n"
        "Merchant information needed:\n"
        "Please confirm the plant height."
    )

    assert "A pink rose plant for gardens." in result
    assert "Merchant information needed" not in result
    assert "Please confirm" not in result


def test_text_to_html_removes_html_tags_and_escapes_text():
    result = recommender.text_to_html(
        '<script>alert("test")</script> Rose plant'
    )

    assert "<script>" not in result
    assert "</script>" not in result
    assert "&lt;script&gt;" not in result
    assert "&quot;test&quot;" in result
    assert result.startswith("<p>")
    assert result.endswith("</p>")


# ---------------------------------------------------------
# 3. Validated research claim filtering
# ---------------------------------------------------------

def test_safe_claims_require_validated_matching_evidence():
    evidence = valid_evidence()

    claims = recommender._get_safe_verified_claims(evidence)

    assert claims == ["The plant produces pink flowers."]


@pytest.mark.parametrize(
    "status,identity_match",
    [
        ("insufficient_evidence", True),
        ("review_required", False),
        ("shopify_data_only", True),
        ("not_provided", True),
    ],
)
def test_safe_claims_reject_unvalidated_evidence(
    status,
    identity_match,
):
    evidence = {
        "validation_status": status,
        "product_identity_match": identity_match,
        "verified_facts": [
            {
                "fact": "Unsupported claim.",
                "source_urls": ["https://example.com/product"],
            }
        ],
    }

    assert recommender._get_safe_verified_claims(evidence) == []


def test_safe_claims_reject_missing_fact_or_source_url():
    evidence = {
        "validation_status": "review_required",
        "product_identity_match": True,
        "verified_facts": [
            {
                "fact": "",
                "source_urls": ["https://example.com/product"],
            },
            {
                "fact": "Claim without source.",
                "source_urls": [],
            },
            {
                "fact": "Claim with invalid source type.",
                "source_urls": "https://example.com/product",
            },
            "Invalid fact structure",
        ],
    }

    assert recommender._get_safe_verified_claims(evidence) == []


def test_safe_claims_remove_duplicate_claims():
    evidence = {
        "validation_status": "review_required",
        "product_identity_match": True,
        "verified_facts": [
            {
                "fact": "Pink flowers.",
                "source_urls": ["https://example.com/one"],
            },
            {
                "fact": "Pink flowers.",
                "source_urls": ["https://example.com/two"],
            },
        ],
    }

    assert recommender._get_safe_verified_claims(evidence) == [
        "Pink flowers."
    ]


# ---------------------------------------------------------
# 4. Product suggestion generation
# ---------------------------------------------------------

def test_shopify_data_only_suggestions_use_gemini_without_research(
    monkeypatch,
    sample_product,
):
    ai_response = {
        "title_suggestion": "Patio Pink Rose Plant",
        "description_suggestion": "A pink rose plant for gardens.",
        "product_type_suggestion": "",
        "category_suggestion": "",
        "tags_suggestion": ["rose", "garden"],
        "seo_title_suggestion": "",
        "seo_description_suggestion": "",
        "image_alt_suggestions": [],
        "missing_information": [],
        "explanations": ["Uses existing Shopify information."],
    }

    generate = AsyncMock(
        return_value=json.dumps(ai_response)
    )
    monkeypatch.setattr(
        recommender,
        "generate_gemini_text",
        generate,
    )

    result = asyncio.run(
        recommender.generate_product_suggestions(
            sample_product,
            evidence={
                "validation_status": "shopify_data_only",
                "product_identity_match": True,
            },
        )
    )

    generate.assert_awaited_once()

    prompt = generate.await_args.args[0]
    assert (
        "external knowledge or claim that you researched this product"
        in prompt
    )
    assert "Never invent product facts" in prompt

    assert result["product_id"] == sample_product["id"]
    assert result["title_suggestion"] == "Patio Pink Rose Plant"
    assert result["tags_suggestion"] == ["rose", "garden"]


def test_shopify_data_only_invalid_ai_json_raises_clear_error(
    monkeypatch,
    sample_product,
):
    monkeypatch.setattr(
        recommender,
        "generate_gemini_text",
        AsyncMock(return_value="This is not JSON"),
    )

    with pytest.raises(ValueError, match="valid JSON"):
        asyncio.run(
            recommender.generate_product_suggestions(
                sample_product,
                evidence={
                    "validation_status": "shopify_data_only",
                },
            )
        )


def test_insufficient_evidence_does_not_add_research_claims(
    sample_product,
):
    evidence = {
        "validation_status": "insufficient_evidence",
        "product_identity_match": False,
        "verified_facts": [
            {
                "fact": "This plant grows to two metres.",
                "source_urls": ["https://example.com/plant"],
            }
        ],
        "missing_information": ["Confirm the mature plant height."],
    }

    result = asyncio.run(
        recommender.generate_product_suggestions(
            sample_product,
            evidence=evidence,
        )
    )

    assert "two metres" not in result["description_suggestion"]
    assert result["missing_information"] == [
        "Confirm the mature plant height."
    ]


def test_validated_research_claim_can_be_added_to_description(
    sample_product,
):
    evidence = valid_evidence()

    result = asyncio.run(
        recommender.generate_product_suggestions(
            sample_product,
            evidence=evidence,
        )
    )

    assert "A pink rose plant for gardens." in (
        result["description_suggestion"]
    )
    assert "The plant produces pink flowers." in (
        result["description_suggestion"]
    )
    assert result["seo_title_suggestion"] == "Patio Pink Rose Plant"
    assert result["seo_description_suggestion"]


def test_research_claim_already_in_description_is_not_duplicated(
    sample_product,
):
    sample_product["descriptionHtml"] = (
        "<p>The plant produces pink flowers.</p>"
    )

    result = asyncio.run(
        recommender.generate_product_suggestions(
            sample_product,
            evidence=valid_evidence(),
        )
    )

    assert "The plant produces pink flowers." not in (
        result["description_suggestion"]
    )


# ---------------------------------------------------------
# 5. Evidence validator source and identity safety
# ---------------------------------------------------------

def test_validator_rejects_missing_sources_without_calling_ai(
    monkeypatch,
):
    generate = AsyncMock()
    monkeypatch.setattr(
        evidence_validator,
        "generate_gemini_text",
        generate,
    )

    result = asyncio.run(
        evidence_validator.validate_research_evidence(
            {"title": "Sample Product"},
            {
                "sources": [],
                "research_summary": "Some research.",
            },
        )
    )

    generate.assert_not_awaited()

    assert result["validation_status"] == "insufficient_evidence"
    assert result["product_identity_match"] is False
    assert result["verified_facts"] == []
    assert result["approval_required"] is True


def test_validator_rejects_uninspected_source_without_calling_ai(
    monkeypatch,
):
    generate = AsyncMock()
    monkeypatch.setattr(
        evidence_validator,
        "generate_gemini_text",
        generate,
    )

    result = asyncio.run(
        evidence_validator.validate_research_evidence(
            {"title": "Sample Product"},
            {
                "research_summary": "Some research.",
                "sources": [
                    {
                        "url": "https://example.com/product",
                        "fetch_status": "failed",
                        "page_content": "Some page content.",
                    }
                ],
            },
        )
    )

    generate.assert_not_awaited()
    assert result["validation_status"] == "insufficient_evidence"


def test_validator_keeps_only_inspected_source_urls_and_matching_claims(
    monkeypatch,
):
    ai_response = {
        "product_identity_match": True,
        "verified_facts": [
            {
                "fact": "The product has pink flowers.",
                "source_urls": [
                    "https://example.com/product",
                    "https://fake.example/unsupported",
                ],
                "reason": "Supported by the inspected page.",
            },
            {
                "fact": "Unsupported source claim.",
                "source_urls": ["https://fake.example/unsupported"],
                "reason": "No inspected source supports this.",
            },
        ],
        "uncertain_facts": [],
        "missing_information": [],
        "conflicts": [],
        "overall_assessment": "Some claims are supported.",
    }

    monkeypatch.setattr(
        evidence_validator,
        "generate_gemini_text",
        AsyncMock(return_value=json.dumps(ai_response)),
    )

    result = asyncio.run(
        evidence_validator.validate_research_evidence(
            {"title": "Patio Pink Rose Plant"},
            {
                "research_summary": "Research about the product.",
                "sources": [
                    {
                        "url": "https://example.com/product",
                        "fetch_status": "inspected",
                        "page_content": "The product has pink flowers.",
                        "title": "Product page",
                    }
                ],
            },
        )
    )

    assert result["validation_status"] == "review_required"
    assert result["product_identity_match"] is True
    assert len(result["verified_facts"]) == 1
    assert result["verified_facts"][0]["fact"] == (
        "The product has pink flowers."
    )
    assert result["verified_facts"][0]["source_urls"] == [
        "https://example.com/product"
    ]


def test_validator_rejects_claims_when_product_identity_does_not_match(
    monkeypatch,
):
    ai_response = {
        "product_identity_match": False,
        "verified_facts": [
            {
                "fact": "This is a different product claim.",
                "source_urls": ["https://example.com/product"],
                "reason": "The product identity does not match.",
            }
        ],
        "uncertain_facts": [],
        "missing_information": [],
        "conflicts": [],
        "overall_assessment": "Product identity mismatch.",
    }

    monkeypatch.setattr(
        evidence_validator,
        "generate_gemini_text",
        AsyncMock(return_value=json.dumps(ai_response)),
    )

    result = asyncio.run(
        evidence_validator.validate_research_evidence(
            {"title": "Patio Pink Rose Plant"},
            {
                "research_summary": "Research about another rose.",
                "sources": [
                    {
                        "url": "https://example.com/product",
                        "fetch_status": "inspected",
                        "page_content": "Information about another product.",
                        "title": "Other product",
                    }
                ],
            },
        )
    )

    assert result["validation_status"] == "insufficient_evidence"
    assert result["product_identity_match"] is False
    assert result["verified_facts"] == []


def test_validator_handles_ai_failure_safely(monkeypatch):
    monkeypatch.setattr(
        evidence_validator,
        "generate_gemini_text",
        AsyncMock(side_effect=RuntimeError("AI unavailable")),
    )

    result = asyncio.run(
        evidence_validator.validate_research_evidence(
            {"title": "Sample Product"},
            {
                "research_summary": "Research summary.",
                "sources": [
                    {
                        "url": "https://example.com/product",
                        "fetch_status": "inspected",
                        "page_content": "Actual inspected page content.",
                        "title": "Product page",
                    }
                ],
            },
        )
    )

    assert result["validation_status"] == "insufficient_evidence"
    assert result["verified_facts"] == []
    assert result["approval_required"] is True


# ---------------------------------------------------------
# 6. Proposal preparation boundaries
# ---------------------------------------------------------

def test_prepare_proposal_contains_only_supported_update_fields(
    monkeypatch,
    sample_product,
):
    suggestions = {
        "description_suggestion": (
            "A pink rose plant for gardens."
        ),
        "seo_title_suggestion": "Patio Pink Rose Plant",
        "seo_description_suggestion": "A pink rose plant for gardens.",
        "missing_information": [],
        "explanations": ["Uses existing Shopify information."],
    }

    generate_suggestions = AsyncMock(return_value=suggestions)

    monkeypatch.setattr(
        recommender,
        "generate_product_suggestions",
        generate_suggestions,
    )

    proposal = asyncio.run(
        recommender.prepare_description_proposal(
            sample_product,
            evidence={
                "validation_status": "shopify_data_only",
                "product_identity_match": True,
                "verified_facts": [],
            },
        )
    )

    generate_suggestions.assert_awaited_once()

    assert proposal["product_id"] == sample_product["id"]
    assert proposal["approval_status"] == "pending"

    assert set(proposal["proposed_updates"].keys()) == {"seo"}

    assert proposal["proposed_updates"]["seo"].keys() == {
        "title",
        "description",
    }

    assert "price" not in proposal["proposed_updates"]
    assert "sku" not in proposal["proposed_updates"]
    assert "barcode" not in proposal["proposed_updates"]
    assert "inventory" not in proposal["proposed_updates"]


def test_prepare_proposal_does_not_create_empty_proposal(
    monkeypatch,
    sample_product,
):
    monkeypatch.setattr(
        recommender,
        "generate_product_suggestions",
        AsyncMock(return_value={
            "description_suggestion": "",
            "seo_title_suggestion": "",
            "seo_description_suggestion": "",
            "missing_information": [
                "Provide accurate product information."
            ],
            "explanations": [],
        }),
    )

    with pytest.raises(ValueError, match="No safe field changes"):
        asyncio.run(
            recommender.prepare_description_proposal(
                sample_product,
                evidence={
                    "validation_status": "insufficient_evidence",
                    "product_identity_match": False,
                },
            )
        )
