"""
Tests for Intent Routing, Image Improvement Workflows, Media GraphQL API,
and Multi-Store AI Credentials & Usage Tracking.
"""

import os
os.environ["MONGODB_URI"] = "mongodb://127.0.0.1:27017/test_db"

import pytest
from unittest.mock import MagicMock

from app.agent.intent_router import classify_product_intent
from app.shopify.mutations import (
    APPROVABLE_PRODUCT_FIELDS,
    validate_and_build_product_input,
    create_product_media,
    delete_product_media,
    reorder_product_media,
    update_product_fields,
)
from app.agent.proposals.verifier import _compare_approved_fields, _proposal_matches_shopify_product
from app.agent.recommender import prepare_description_proposal
from app.services.ai_usage_service import (
    estimate_tokens,
    mask_key,
    record_ai_usage,
    get_ai_usage_summary,
    get_provider_status,
)


def run_coroutine(coro):
    """Drive coroutine to completion without socket-bound event loops."""
    result = None
    while True:
        try:
            sub = coro.send(result)
            if hasattr(sub, "send"):
                result = run_coroutine(sub)
            else:
                result = sub
        except StopIteration as exc:
            return exc.value


# -------------------------------------------------------------
# 1. Product Request Intent Classification Tests
# -------------------------------------------------------------

def test_intent_image_change_hanging_pot():
    """Ensure 'Can you change the image in hanging pot?' routes to image improvement."""
    intent = classify_product_intent("Can you change the image in hanging pot?")
    assert intent["improvement_type"] == "image"
    assert "media" in intent["target_fields"]
    assert intent["action_type"] == "improve"
    assert intent["is_image_request"] is True


def test_intent_image_inspection():
    """Ensure 'Inspect the image in hanging pot' routes to image inspection."""
    intent = classify_product_intent("Inspect the image in hanging pot")
    assert intent["improvement_type"] == "image"
    assert "media" in intent["target_fields"]
    assert intent["action_type"] == "inspect"
    assert intent["is_image_request"] is True


def test_intent_description_improvement():
    """Ensure description requests route to description improvement."""
    intent = classify_product_intent("Improve description for hanging pot")
    assert intent["improvement_type"] == "description"
    assert intent["target_fields"] == ["descriptionHtml"]
    assert intent["action_type"] == "improve"


def test_intent_seo_improvement():
    """Ensure SEO requests route to SEO improvement."""
    intent = classify_product_intent("Optimize SEO and meta tags for ceramic vase")
    assert intent["improvement_type"] == "seo"
    assert intent["target_fields"] == ["seo"]
    assert intent["action_type"] == "improve"


def test_intent_tags_and_type_improvement():
    """Ensure tags and product type requests route to tags_and_type."""
    intent = classify_product_intent("Update the tags and category for hanging pot")
    assert intent["improvement_type"] == "tags_and_type"
    assert "tags" in intent["target_fields"]
    assert intent["action_type"] == "improve"


def test_intent_combined_improvement():
    """Ensure 'Improve everything on hanging pot' routes to combined workflow without unrequested media generation."""
    intent = classify_product_intent("Improve everything on Premier Protein Shake Strawberry 325ml")
    assert intent["improvement_type"] == "combined"
    assert "descriptionHtml" in intent["target_fields"]
    assert "seo" in intent["target_fields"]
    assert "media" not in intent["target_fields"]
    assert intent["is_image_request"] is False
    assert "seo" in intent["target_fields"]
    assert intent["action_type"] == "improve"


def test_intent_general_suggestions():
    """Ensure general readiness suggestions are distinguished from mutation."""
    intent = classify_product_intent("Give me suggestions for hanging pot")
    assert intent["improvement_type"] == "general_suggestions"
    assert intent["action_type"] == "suggest"


# -------------------------------------------------------------
# 2. Media Mutations & Whitelist Tests
# -------------------------------------------------------------

def test_approvable_product_fields_includes_media():
    """APPROVABLE_PRODUCT_FIELDS must include 'media' alongside standard fields."""
    assert "media" in APPROVABLE_PRODUCT_FIELDS
    assert "title" in APPROVABLE_PRODUCT_FIELDS
    assert "descriptionHtml" in APPROVABLE_PRODUCT_FIELDS
    assert "productType" in APPROVABLE_PRODUCT_FIELDS
    assert "tags" in APPROVABLE_PRODUCT_FIELDS
    assert "seo" in APPROVABLE_PRODUCT_FIELDS


def test_validate_and_build_product_input_validates_media():
    """validate_and_build_product_input validates media URL and allows media in updates."""
    updates = {
        "media": {
            "url": "https://example.com/hanging-pot.jpg",
            "altText": "Ceramic hanging pot",
        }
    }
    input_dict = validate_and_build_product_input("gid://shopify/Product/123", updates)
    assert input_dict["id"] == "gid://shopify/Product/123"


def test_validate_and_build_product_input_rejects_invalid_media_url():
    """validate_and_build_product_input raises ValueError if media URL is invalid."""
    with pytest.raises(ValueError, match="Invalid media URL"):
        validate_and_build_product_input("gid://shopify/Product/123", {"media": {"altText": "no url"}})


def test_create_product_media_mutation():
    """create_product_media sends productCreateMedia GraphQL mutation with CreateMediaInput."""
    recorded_calls = []

    async def fake_graphql(query, variables, include_response=False):
        recorded_calls.append({"query": query, "variables": variables})
        return {
            "productCreateMedia": {
                "media": [
                    {
                        "id": "gid://shopify/MediaImage/456",
                        "alt": "Ceramic hanging pot",
                        "status": "READY",
                        "image": {
                            "url": "https://example.com/hanging-pot.jpg",
                            "altText": "Ceramic hanging pot",
                        },
                    }
                ],
                "mediaUserErrors": [],
                "product": {"id": "gid://shopify/Product/123", "title": "Hanging Pot"},
            }
        }

    result = run_coroutine(create_product_media(
        graphql_fn=fake_graphql,
        normalize_id_fn=lambda x: f"gid://shopify/Product/{x}",
        product_id="123",
        media={"url": "https://example.com/hanging-pot.jpg", "altText": "Ceramic hanging pot"},
    ))

    assert len(recorded_calls) == 1
    call = recorded_calls[0]
    assert "productCreateMedia" in call["query"]
    assert call["variables"]["productId"] == "gid://shopify/Product/123"
    assert call["variables"]["media"][0]["originalSource"] == "https://example.com/hanging-pot.jpg"
    assert call["variables"]["media"][0]["mediaContentType"] == "IMAGE"


# -------------------------------------------------------------
# 3. Image Proposal Generation & Strict Field Isolation Tests
# -------------------------------------------------------------

def test_image_proposal_only_targets_media(monkeypatch):
    """When merchant asks for image improvement, proposal must contain ONLY media, NOT descriptionHtml."""
    product = {
        "id": "gid://shopify/Product/101",
        "title": "Ceramic Hanging Pot",
        "descriptionHtml": "<p>Original description</p>",
        "productType": "Planters",
        "tags": ["indoor", "pots"],
        "seo": {"title": "Ceramic Hanging Pot", "description": "Original SEO"},
        "featuredImage": {"url": "https://example.com/old.jpg", "altText": "Old image"},
        "images": {"nodes": [{"url": "https://example.com/old.jpg", "altText": "Old image"}]},
    }

    # Mock suggestions to return text
    async def fake_generate_suggestions(prod, **kwargs):
        return {
            "title_suggestion": "Ceramic Hanging Pot",
            "description_suggestion": "New improved description",
            "seo_title_suggestion": "New SEO Title",
            "seo_description_suggestion": "New SEO Desc",
            "missing_information": [],
            "explanations": ["Safe proposal"],
        }

    monkeypatch.setattr("app.agent.recommender.generate_product_suggestions", fake_generate_suggestions)

    proposal = run_coroutine(prepare_description_proposal(
        product,
        evidence={"validation_status": "shopify_data_only"},
        improvement_type="image",
        message="Can you change the image in hanging pot?",
    ))

    assert proposal["improvement_type"] == "image"
    assert "media" in proposal["target_fields"]
    assert "descriptionHtml" not in proposal["proposed_updates"], "Image proposal MUST NOT create description proposal!"
    assert "seo" not in proposal["proposed_updates"]
    assert "media" in proposal["field_reasons"]
    assert "media" in proposal["before_and_after"]
    assert proposal["before_and_after"]["media"]["before"]["url"] == "https://example.com/old.jpg"
    assert proposal.get("generation_prompt") or proposal.get("prompt")
    # Prompt-only safety: no mutations proposed
    assert proposal["proposed_updates"] == {}


def test_description_proposal_only_targets_description(monkeypatch):
    """When merchant asks for description improvement, proposal must contain ONLY descriptionHtml."""
    product = {
        "id": "gid://shopify/Product/101",
        "title": "Ceramic Hanging Pot",
        "descriptionHtml": "<p>Original description</p>",
        "seo": {"title": "Old SEO", "description": "Old SEO Desc"},
    }

    async def fake_generate_suggestions(prod, **kwargs):
        return {
            "title_suggestion": "Ceramic Hanging Pot",
            "description_suggestion": "New grounded description copy",
            "seo_title_suggestion": "New SEO",
            "seo_description_suggestion": "New SEO Desc",
            "missing_information": [],
            "explanations": ["Safe proposal"],
        }

    monkeypatch.setattr("app.agent.recommender.generate_product_suggestions", fake_generate_suggestions)

    proposal = run_coroutine(prepare_description_proposal(
        product,
        evidence={"validation_status": "shopify_data_only"},
        improvement_type="description",
    ))

    assert proposal["improvement_type"] == "description"
    assert "descriptionHtml" in proposal["proposed_updates"]
    assert "media" not in proposal["proposed_updates"]
    assert "seo" not in proposal["proposed_updates"]


def test_description_proposal_for_sgt_never_substitutes_seo(monkeypatch):
    """When merchant asks 'Improve description for sgt', proposal must NEVER create an SEO proposal."""
    product = {
        "id": "gid://shopify/Product/15392827637865",
        "title": "Grand Duke of Tuscany",
        "descriptionHtml": "<p>Original description</p>",
        "seo": {"title": "", "description": ""},
    }

    async def fake_empty_external_research(prod, **kwargs):
        return {
            "title_suggestion": "Grand Duke of Tuscany",
            "description_suggestion": "",
            "seo_title_suggestion": "Grand Duke of Tuscany",
            "seo_description_suggestion": "",
            "missing_information": ["Provide features"],
            "explanations": ["No claims verified"],
        }

    monkeypatch.setattr("app.agent.recommender.generate_product_suggestions", fake_empty_external_research)

    # Calling prepare_description_proposal directly will either raise ValueError
    # (no safe changes) or return a proposal without seo
    try:
        proposal = run_coroutine(prepare_description_proposal(
            product,
            evidence={"validation_status": "unsupported"},
            improvement_type="description",
            message="Improve description for sgt",
        ))
        assert "seo" not in proposal.get("proposed_updates", {}), "Description request MUST NOT produce an SEO title!"
    except ValueError as exc:
        # Expected behavior: Agent refuses to invent facts and does NOT fall back to an SEO title
        assert "No safe field changes" in str(exc)


# -------------------------------------------------------------
# 4. Read-Back Verification for Media Tests
# -------------------------------------------------------------

def test_read_back_verification_matches_media():
    """_proposal_matches_shopify_product returns True when media alt matches live Shopify product."""
    product = {
        "id": "gid://shopify/Product/123",
        "title": "Hanging Pot",
        "featuredImage": {
            "url": "https://cdn.shopify.com/files/hanging-pot-live.jpg",
            "altText": "Handcrafted ceramic hanging pot with drainage",
        },
        "images": {
            "nodes": [
                {
                    "id": "gid://shopify/ProductImage/789",
                    "url": "https://cdn.shopify.com/files/hanging-pot-live.jpg",
                    "altText": "Handcrafted ceramic hanging pot with drainage",
                }
            ]
        },
    }

    updates = {
        "media": {
            "url": "https://example.com/proposed.jpg",
            "altText": "Handcrafted ceramic hanging pot with drainage",
        }
    }

    matches, mismatch = _proposal_matches_shopify_product(product, updates)
    assert matches is True
    assert mismatch is None


def test_read_back_verification_fails_on_media_mismatch():
    """_proposal_matches_shopify_product returns False when media alt and URL do not match."""
    product = {
        "id": "gid://shopify/Product/123",
        "title": "Hanging Pot",
        "featuredImage": None,
        "images": {"nodes": []},
    }

    updates = {
        "media": {
            "url": "https://example.com/proposed.jpg",
            "altText": "Brand new pot photo",
        }
    }

    matches, mismatch = _proposal_matches_shopify_product(product, updates)
    assert matches is False
    assert "media" in mismatch


# -------------------------------------------------------------
# 5. AI Credentials & Usage Management Tests
# -------------------------------------------------------------

def test_mask_key():
    """mask_key safely masks sensitive API keys."""
    assert mask_key("AIzaSyD-1234567890abcdef") == "AIza...cdef"
    assert mask_key("short") == "••••••••"
    assert mask_key(None) == ""


def test_estimate_tokens():
    """estimate_tokens calculates ~1 token per 4 chars."""
    text = "Hello world this is a test prompt for commerce agent"
    tokens = estimate_tokens(text)
    assert tokens == len(text) // 4


def test_record_and_summarize_ai_usage(monkeypatch):
    """Test AI usage tracking: records cloud vs local tokens separately."""
    fake_records = []
    mock_collection = MagicMock()
    mock_collection.insert_one.side_effect = lambda doc: fake_records.append(doc)
    mock_collection.find.return_value.sort.return_value.limit.return_value = fake_records

    monkeypatch.setattr("app.services.ai_usage_service.ai_usage_collection", mock_collection)

    # Record cloud usage (Gemini)
    record_ai_usage(
        application_id="app_test",
        shop_domain="greenroot.myshopify.com",
        provider="gemini",
        prompt="Generate description",
        completion="<p>Beautiful product</p>",
    )

    # Record local usage (Ollama)
    record_ai_usage(
        application_id="app_test",
        shop_domain="greenroot.myshopify.com",
        provider="ollama",
        prompt="Check readability",
        completion="Readability is high",
    )

    # Check aggregation
    summary = get_ai_usage_summary(application_id="app_test")
    assert summary["total_requests"] == 2
    assert summary["cloud_requests"] == 1
    assert summary["local_requests"] == 1
    assert summary["cloud_tokens"] > 0
    assert summary["local_tokens"] > 0
    assert "gemini" in summary["by_provider"]
    assert "ollama" in summary["by_provider"]
    assert summary["by_provider"]["ollama"]["is_local"] is True
    assert summary["by_provider"]["ollama"]["cost_usd"] == 0.0  # Ollama is free!


def test_get_provider_status_shows_all_four_providers(monkeypatch):
    """get_provider_status reports Gemini, Groq, Ollama, and Grok."""
    mock_creds_col = MagicMock()
    mock_creds_col.find_one.return_value = None
    monkeypatch.setattr("app.services.ai_usage_service.ai_credentials_collection", mock_creds_col)

    status = get_provider_status()
    provider_ids = [p["id"] for p in status]
    assert "gemini" in provider_ids
    assert "groq" in provider_ids
    assert "ollama" in provider_ids
    assert "grok" in provider_ids


def test_distinct_product_specific_images_for_plants():
    """Verify distinct, product-specific image prompts for Red Rose, ZZ Plant, Aloe Vera, and Areca Palm."""
    plants = [
        {"id": "gid://shopify/Product/1", "title": "Red Rose Plant", "descriptionHtml": "<p>Rose</p>"},
        {"id": "gid://shopify/Product/2", "title": "ZZ Plant", "descriptionHtml": "<p>ZZ</p>"},
        {"id": "gid://shopify/Product/3", "title": "Aloe Vera Plant", "descriptionHtml": "<p>Aloe</p>"},
        {"id": "gid://shopify/Product/4", "title": "Areca Palm - Small", "descriptionHtml": "<p>Palm</p>"},
    ]

    seen_prompts = set()
    for prod in plants:
        proposal = run_coroutine(prepare_description_proposal(
            prod,
            evidence={"validation_status": "shopify_data_only"},
            improvement_type="image",
            message="Suggest a better image",
        ))
        prompt = proposal.get("generation_prompt") or proposal.get("prompt")
        assert prompt, f"Missing prompt for {prod['title']}"
        assert prod["title"].lower() in prompt.lower(), f"Prompt must be specific to {prod['title']}"
        assert prompt not in seen_prompts, f"Duplicate prompt returned for {prod['title']}!"
        seen_prompts.add(prompt)
        # Verify read-only safety: zero mutations
        assert proposal.get("proposed_updates") == {}

# -------------------------------------------------------------
# Generated Image Upload Undo: Exact Shopify Media Deletion
# -------------------------------------------------------------

def test_delete_product_media_verifies_exact_product_and_media():
    product_gid = "gid://shopify/Product/123"
    media_gid = "gid://shopify/MediaImage/456"
    calls = []

    async def fake_graphql(query, variables, include_response=False):
        calls.append({"query": query, "variables": variables})

        if len(calls) == 1:
            return {
                "data": {
                    "product": {
                        "id": product_gid,
                        "media": {
                            "edges": [
                                {"node": {"id": media_gid}},
                            ]
                        },
                    }
                }
            }

        return {
            "data": {
                "productDeleteMedia": {
                    "deletedMediaIds": [media_gid],
                    "userErrors": [],
                }
            }
        }

    result = run_coroutine(delete_product_media(
        graphql_fn=fake_graphql,
        normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
        product_id="123",
        media_id=media_gid,
    ))

    assert len(calls) == 2
    assert "product(id:" in calls[0]["query"]
    assert calls[0]["variables"]["productId"] == product_gid

    assert "productDeleteMedia" in calls[1]["query"]
    assert calls[1]["variables"] == {
        "productId": product_gid,
        "mediaIds": [media_gid],
    }

    assert result["product_id"] == product_gid
    assert result["media_id"] == media_gid
    assert result["deleted_media_ids"] == [media_gid]
    assert result["user_errors"] == []
    assert result["graphql_errors"] == []


def test_delete_product_media_blocks_media_from_another_product():
    calls = []

    async def fake_graphql(query, variables, include_response=False):
        calls.append(query)
        return {
            "data": {
                "product": {
                    "id": "gid://shopify/Product/123",
                    "media": {
                        "edges": [
                            {
                                "node": {
                                    "id": "gid://shopify/MediaImage/999"
                                }
                            }
                        ]
                    },
                }
            }
        }

    with pytest.raises(RuntimeError, match="MEDIA_OWNERSHIP_MISMATCH"):
        run_coroutine(delete_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id="gid://shopify/MediaImage/456",
        ))

    assert len(calls) == 1
    assert "productDeleteMedia" not in calls[0]


def test_delete_product_media_blocks_missing_media():
    calls = []

    async def fake_graphql(query, variables, include_response=False):
        calls.append(query)
        return {
            "data": {
                "product": {
                    "id": "gid://shopify/Product/123",
                    "media": {"edges": []},
                }
            }
        }

    with pytest.raises(RuntimeError, match="MEDIA_OWNERSHIP_MISMATCH"):
        run_coroutine(delete_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id="gid://shopify/MediaImage/456",
        ))

    assert len(calls) == 1
    assert "productDeleteMedia" not in calls[0]


def test_delete_product_media_blocks_graphql_lookup_errors():
    calls = []

    async def fake_graphql(query, variables, include_response=False):
        calls.append(query)
        return {
            "errors": [{"message": "Shopify lookup unavailable"}],
            "data": None,
        }

    with pytest.raises(RuntimeError, match="ownership lookup"):
        run_coroutine(delete_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id="gid://shopify/MediaImage/456",
        ))

    assert len(calls) == 1
    assert "productDeleteMedia" not in calls[0]


def test_delete_product_media_returns_shopify_user_errors():
    product_gid = "gid://shopify/Product/123"
    media_gid = "gid://shopify/MediaImage/456"
    calls = []

    async def fake_graphql(query, variables, include_response=False):
        calls.append(query)

        if len(calls) == 1:
            return {
                "data": {
                    "product": {
                        "id": product_gid,
                        "media": {
                            "edges": [{"node": {"id": media_gid}}],
                        },
                    }
                }
            }

        return {
            "data": {
                "productDeleteMedia": {
                    "deletedMediaIds": [],
                    "userErrors": [
                        {
                            "field": ["mediaIds"],
                            "message": "Media cannot be deleted.",
                        }
                    ],
                }
            }
        }

    result = run_coroutine(delete_product_media(
        graphql_fn=fake_graphql,
        normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
        product_id="123",
        media_id=media_gid,
    ))

    assert len(calls) == 2
    assert result["deleted_media_ids"] == []
    assert result["user_errors"][0]["message"] == "Media cannot be deleted."


def test_delete_product_media_rejects_invalid_media_id():
    async def fake_graphql(query, variables, include_response=False):
        raise AssertionError("GraphQL must not be called for an invalid media ID.")

    with pytest.raises(ValueError, match="Invalid Shopify media ID"):
        run_coroutine(delete_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id="not-a-shopify-media-id",
        ))



# -------------------------------------------------------------
# Shopify Product Media Reorder: Main Image Verification
# -------------------------------------------------------------

def test_reorder_product_media_waits_for_job_and_verifies_first():
    product_gid = "gid://shopify/Product/123"
    generated_media_gid = "gid://shopify/MediaImage/456"
    existing_media_gid = "gid://shopify/MediaImage/999"
    job_gid = "gid://shopify/Job/789"

    calls = []
    job_checks = 0

    async def fake_graphql(query, variables, include_response=False):
        nonlocal job_checks
        calls.append({
            "query": query,
            "variables": variables,
            "include_response": include_response,
        })

        if "productReorderMedia" in query:
            return {
                "data": {
                    "productReorderMedia": {
                        "job": {"id": job_gid},
                        "mediaUserErrors": [],
                        "userErrors": [],
                    }
                }
            }

        if "CheckProductMediaReorderJob" in query:
            job_checks += 1
            return {
                "data": {
                    "node": {
                        "id": job_gid,
                        "done": job_checks >= 2,
                    }
                }
            }

        if "VerifyReorderedProductMedia" in query:
            return {
                "data": {
                    "product": {
                        "id": product_gid,
                        "media": {
                            "edges": [
                                {"node": {"id": generated_media_gid}},
                                {"node": {"id": existing_media_gid}},
                            ]
                        },
                    }
                }
            }

        raise AssertionError("Unexpected GraphQL operation.")

    result = run_coroutine(reorder_product_media(
        graphql_fn=fake_graphql,
        normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
        product_id="123",
        media_id=generated_media_gid,
        poll_interval_seconds=0,
    ))

    assert len(calls) == 4
    assert job_checks == 2

    assert "productReorderMedia" in calls[0]["query"]
    assert calls[0]["variables"] == {
        "id": product_gid,
        "moves": [
            {
                "id": generated_media_gid,
                "newPosition": "0",
            }
        ],
    }

    assert calls[0]["include_response"] is True
    assert calls[1]["variables"] == {"id": job_gid}
    assert calls[2]["variables"] == {"id": job_gid}
    assert calls[3]["variables"] == {"productId": product_gid}

    assert result == {
        "product_id": product_gid,
        "media_id": generated_media_gid,
        "job_id": job_gid,
        "verified_first": True,
    }


def test_reorder_product_media_rejects_invalid_media_id():
    async def fake_graphql(query, variables, include_response=False):
        raise AssertionError("GraphQL must not be called for an invalid media ID.")

    with pytest.raises(ValueError, match="Invalid Shopify media ID"):
        run_coroutine(reorder_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id="not-a-shopify-media-id",
        ))


def test_reorder_product_media_rejects_shopify_media_user_errors():
    async def fake_graphql(query, variables, include_response=False):
        return {
            "data": {
                "productReorderMedia": {
                    "job": None,
                    "mediaUserErrors": [
                        {"message": "Media does not belong to this product."}
                    ],
                    "userErrors": [],
                }
            }
        }

    with pytest.raises(RuntimeError, match="Shopify rejected the media reorder"):
        run_coroutine(reorder_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id="gid://shopify/MediaImage/456",
        ))


def test_reorder_product_media_fails_if_generated_image_is_not_first():
    product_gid = "gid://shopify/Product/123"
    generated_media_gid = "gid://shopify/MediaImage/456"
    job_gid = "gid://shopify/Job/789"

    async def fake_graphql(query, variables, include_response=False):
        if "productReorderMedia" in query:
            return {
                "data": {
                    "productReorderMedia": {
                        "job": {"id": job_gid},
                        "mediaUserErrors": [],
                        "userErrors": [],
                    }
                }
            }

        if "CheckProductMediaReorderJob" in query:
            return {
                "data": {
                    "node": {"id": job_gid, "done": True}
                }
            }

        if "VerifyReorderedProductMedia" in query:
            return {
                "data": {
                    "product": {
                        "id": product_gid,
                        "media": {
                            "edges": [
                                {"node": {"id": "gid://shopify/MediaImage/999"}},
                                {"node": {"id": generated_media_gid}},
                            ]
                        },
                    }
                }
            }

        raise AssertionError("Unexpected GraphQL operation.")

    with pytest.raises(RuntimeError, match="uploaded image is not first"):
        run_coroutine(reorder_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id=generated_media_gid,
            poll_interval_seconds=0,
        ))


def test_reorder_product_media_rejects_wrong_product_during_verification():
    job_gid = "gid://shopify/Job/789"

    async def fake_graphql(query, variables, include_response=False):
        if "productReorderMedia" in query:
            return {
                "data": {
                    "productReorderMedia": {
                        "job": {"id": job_gid},
                        "mediaUserErrors": [],
                        "userErrors": [],
                    }
                }
            }

        if "CheckProductMediaReorderJob" in query:
            return {
                "data": {
                    "node": {"id": job_gid, "done": True}
                }
            }

        if "VerifyReorderedProductMedia" in query:
            return {
                "data": {
                    "product": {
                        "id": "gid://shopify/Product/999",
                        "media": {
                            "edges": [
                                {"node": {"id": "gid://shopify/MediaImage/456"}}
                            ]
                        },
                    }
                }
            }

        raise AssertionError("Unexpected GraphQL operation.")

    with pytest.raises(RuntimeError, match="exact Shopify product"):
        run_coroutine(reorder_product_media(
            graphql_fn=fake_graphql,
            normalize_id_fn=lambda value: f"gid://shopify/Product/{value}",
            product_id="123",
            media_id="gid://shopify/MediaImage/456",
            poll_interval_seconds=0,
        ))
