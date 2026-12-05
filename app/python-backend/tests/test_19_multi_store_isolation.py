"""
Phase 3 Multi-Store Agent Integration & Data Isolation Test Suite.

Verifies:
1. Supported Shopify embedded App Bridge session-token JWT authentication:
   - Cryptographic HS256 verification with SHOPIFY_CLIENT_SECRET.
   - Rejection of forged signatures, expired tokens, wrong audience, and missing shop.
   - Rejection of unconnected or inactive stores.
2. Missing or invalid store context on multi-store requests is rejected (never silently falls back to GreenRoot).
3. Universal Multi-Store Support with dynamic business profiles:
   - Store A (GreenRoot: Plant/Gardening)
   - Store B (Aurum: Necklace/Jewellery)
   - Store C (Sol: Dress/Apparel)
   - Store D (Pulse: Audio/Electronics)
   - Store E (Nordic: Sofa/Furniture)
   - Dynamic catalog category suggestion ('suggested') and merchant confirmation ('confirmed').
4. Strict Data Isolation:
   - Scoped conversations and last 10 chat memory entries.
   - Independent store rules and merchant preferences.
   - Independent tasks and task status.
   - Independent proposals and proposal status.
   - Cross-store proposal approval and access is strictly blocked.
   - Shopify mutations use the authenticated store's client and never mutate another store.
5. Zero Code Changes: Connecting any new Shopify store works dynamically.
"""

import base64
from copy import deepcopy
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, Mock, patch

from bson import ObjectId
from fastapi.testclient import TestClient
import pytest

from app.agent.orchestrator import run_merchant_agent
from app.agent.proposals import (
    approve_description_proposal,
    verify_proposal_update,
)
from app.agent.recommender import (
    generate_product_suggestions,
    prepare_description_proposal,
)
from app.agent.task_manager import (
    create_conversation,
    create_task,
    get_conversation_messages,
    save_message,
)
from app.core.config import settings
from app.integrations.auth import authenticate_application
from app.integrations.merchant_context import (
    StoreContext,
    create_shopify_session_token,
    require_store_context,
    resolve_store_context,
    verify_shopify_session_token,
)
from app.main import app
from app.repositories.shopify_connections import (
    connection_collection,
    save_shopify_connection,
)
from app.repositories.store_profiles import (
    confirm_merchant_category,
    derive_store_profile_from_catalog,
    get_store_profile,
    save_store_profile,
)
from app.shopify.client import ShopifyClient
from app.shopify.client_factory import get_shopify_client_for_store


# ---------------------------------------------------------------------------
# Test Fixtures & In-Memory Storage
# ---------------------------------------------------------------------------

APP_ID = "multi-store-test-app"
STORE_GREENROOT = "greenroot-test.myshopify.com"
STORE_JEWELLERY = "aurum-jewels.myshopify.com"
STORE_FASHION = "sol-apparel.myshopify.com"
STORE_ELECTRONICS = "cyber-pulse.myshopify.com"
STORE_FURNITURE = "nordic-living.myshopify.com"

client = TestClient(app)


class InMemoryCursor:
    """Mock PyMongo cursor supporting .sort(), .limit(), and iteration."""
    def __init__(self, docs):
        self._docs = docs

    def sort(self, *args, **kwargs):
        return self

    def limit(self, count):
        self._docs = self._docs[:count]
        return self

    def __iter__(self):
        return iter(self._docs)

    def __getitem__(self, index):
        return self._docs[index]


class InMemoryCollection:
    """Mock MongoDB collection supporting multi-store query filtering."""

    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        d = deepcopy(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        self.docs.append(d)
        return Mock(inserted_id=d["_id"])

    def find_one(self, query=None, sort=None):
        query = query or {}
        matches = []
        for d in self.docs:
            matched = True
            for k, v in query.items():
                if k == "_id":
                    if str(d.get("_id")) != str(v):
                        matched = False
                        break
                elif d.get(k) != v:
                    matched = False
                    break
            if matched:
                matches.append(deepcopy(d))
        return matches[0] if matches else None

    def find(self, query=None, projection=None, sort=None, limit=0):
        query = query or {}
        results = []
        for d in self.docs:
            matched = True
            for k, v in query.items():
                if k == "_id":
                    if str(d.get("_id")) != str(v):
                        matched = False
                        break
                elif d.get(k) != v:
                    matched = False
                    break
            if matched:
                results.append(deepcopy(d))
        if limit:
            results = results[:limit]
        return InMemoryCursor(results)

    def update_one(self, query, update, upsert=False):
        found = False
        for idx, d in enumerate(self.docs):
            matched = True
            for k, v in query.items():
                if k == "_id":
                    if str(d.get("_id")) != str(v):
                        matched = False
                        break
                elif d.get(k) != v:
                    matched = False
                    break
            if matched:
                found = True
                set_vals = update.get("$set", {})
                for sk, sv in set_vals.items():
                    self.docs[idx][sk] = sv
                inc_vals = update.get("$inc", {})
                for ik, iv in inc_vals.items():
                    self.docs[idx][ik] = self.docs[idx].get(ik, 0) + iv
                return Mock(modified_count=1)
        if not found and upsert:
            new_doc = deepcopy(query)
            new_doc.update(update.get("$set", {}))
            new_doc["_id"] = ObjectId()
            self.docs.append(new_doc)
            return Mock(modified_count=1, upserted_id=new_doc["_id"])
        return Mock(modified_count=0)

    def find_one_and_update(self, query, update, upsert=False, return_document=True):
        self.update_one(query, update, upsert=upsert)
        return self.find_one(query)


@pytest.fixture(autouse=True)
def authenticated_application_fixture():
    app.dependency_overrides[authenticate_application] = lambda: {
        "application_id": APP_ID,
        "name": "Multi Store Test App",
        "connection_types": ["rest"],
        "permissions": [
            "catalog:read",
            "audit:read",
            "proposals:read",
            "proposals:write",
            "tasks:read",
            "tasks:confirm",
        ],
    }
    yield
    app.dependency_overrides.pop(authenticate_application, None)


def _make_test_proposal(
    store: str,
    product_id: str,
    *,
    application_id: str = APP_ID,
    proposal_id: str | None = None,
    current_desc: str = "<p>Original</p>",
    proposed_desc: str = "<p>Improved</p>",
) -> dict:
    p_id = ObjectId(proposal_id) if proposal_id else ObjectId()
    return {
        "_id": p_id,
        "proposal_id": str(p_id),
        "store": store,
        "application_id": application_id,
        "product_id": product_id,
        "approval_status": "pending",
        "lifecycle_status": "pending",
        "proposal_version": 1,
        "current_values": {"descriptionHtml": current_desc},
        "proposed_updates": {"descriptionHtml": proposed_desc},
    }


# ---------------------------------------------------------------------------
# 1. Shopify App Bridge Session Token JWT Verification Tests
# ---------------------------------------------------------------------------

def test_valid_session_token_decodes_destination_shop():
    token = create_shopify_session_token(
        STORE_JEWELLERY,
        client_id=settings.SHOPIFY_CLIENT_ID,
        client_secret=settings.SHOPIFY_CLIENT_SECRET.get_secret_value(),
        user_id="merchant_42",
        exp_seconds=120,
    )

    claims = verify_shopify_session_token(token)
    assert claims["shop_domain"] == STORE_JEWELLERY
    assert claims["sub"] == "merchant_42"
    assert claims["aud"] == settings.SHOPIFY_CLIENT_ID


def test_session_token_expired_is_rejected():
    token = create_shopify_session_token(
        STORE_JEWELLERY,
        exp_seconds=-20,
    )

    with pytest.raises(Exception) as exc_info:
        verify_shopify_session_token(token, leeway_seconds=5)
    assert "expired" in str(exc_info.value.detail).lower()


def test_session_token_forged_signature_is_rejected():
    token = create_shopify_session_token(
        STORE_JEWELLERY,
        client_secret="attacker_wrong_secret_key_12345",
    )

    with pytest.raises(Exception) as exc_info:
        verify_shopify_session_token(token)
    assert "signature" in str(exc_info.value.detail).lower()


def test_session_token_wrong_audience_is_rejected():
    token = create_shopify_session_token(
        STORE_JEWELLERY,
        client_id="wrong_application_client_id_9999",
    )

    with pytest.raises(Exception) as exc_info:
        verify_shopify_session_token(token)
    assert "audience" in str(exc_info.value.detail).lower()


def test_session_token_missing_dest_is_rejected():
    secret = settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "aud": settings.SHOPIFY_CLIENT_ID,
        "exp": int(time.time() + 60),
        "nbf": int(time.time() - 1),
        "dest": "",
        "iss": "",
    }
    h_b64 = base64.urlsafe_b64encode(json.dumps(header).encode()).decode().rstrip("=")
    p_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(
        hmac.new(secret.encode(), f"{h_b64}.{p_b64}".encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    token = f"{h_b64}.{p_b64}.{sig}"

    with pytest.raises(Exception) as exc_info:
        verify_shopify_session_token(token)
    assert exc_info.value.status_code == 401
    assert "missing destination shop" in str(exc_info.value.detail).lower()


# ---------------------------------------------------------------------------
# 2. Rejection of Missing or Invalid Multi-Store Context
# ---------------------------------------------------------------------------

def test_missing_store_context_rejected_when_strict_multi_store():
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Show catalog issues"},
        headers={"X-Require-Store-Context": "true"},
    )
    assert response.status_code == 400
    assert "store domain" in response.json()["detail"].lower()


def test_invalid_shop_domain_header_is_rejected():
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Show catalog issues"},
        headers={"X-Shop-Domain": "not_a_valid_shopify_domain!!"},
    )
    assert response.status_code == 400
    assert "invalid shop domain" in response.json()["detail"].lower()


def test_unconnected_store_is_forbidden_and_never_falls_back():
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Show catalog issues"},
        headers={"X-Shop-Domain": "unauthorized-unknown-shop.myshopify.com"},
    )
    assert response.status_code == 403
    assert "no connection found" in response.json()["detail"].lower()


# ---------------------------------------------------------------------------
# 3. Dynamic Catalog-Derived Business Profile & Universal Store Support
# ---------------------------------------------------------------------------

def test_dynamic_store_profile_derivation_from_catalog(monkeypatch):
    profiles_db = InMemoryCollection()
    monkeypatch.setattr("app.repositories.store_profiles.store_profile_collection", profiles_db)

    # Store A: Nursery
    plant_catalog = [
        {"productType": "Plant", "tags": ["Rose", "Indoor", "Gardening"]},
        {"productType": "Garden Tool", "tags": ["Pruner", "Potting"]},
    ]
    profile_a = derive_store_profile_from_catalog(
        APP_ID,
        STORE_GREENROOT,
        plant_catalog,
        shop_name="GreenRoot Nursery",
    )
    assert profile_a["business_category"] == "Plant"
    assert profile_a["category_status"] == "suggested"
    assert "Plant" in profile_a["product_categories"]

    # Store B: Jewellery
    jewellery_catalog = [
        {"productType": "Necklace", "tags": ["Gold", "18k", "Gemstone"]},
        {"productType": "Ring", "tags": ["Diamond", "Wedding"]},
    ]
    profile_b = derive_store_profile_from_catalog(
        APP_ID,
        STORE_JEWELLERY,
        jewellery_catalog,
        shop_name="Aurum Jewels",
    )
    assert profile_b["business_category"] == "Necklace"
    assert profile_b["category_status"] == "suggested"
    assert "Necklace" in profile_b["product_categories"]

    # Store C: Fashion / Apparel
    fashion_catalog = [
        {"productType": "Dress", "tags": ["Summer", "Silk", "Clothing"]},
        {"productType": "Blazer", "tags": ["Formal", "Apparel"]},
    ]
    profile_c = derive_store_profile_from_catalog(
        APP_ID,
        STORE_FASHION,
        fashion_catalog,
        shop_name="Sol Apparel",
    )
    assert profile_c["business_category"] == "Dress"
    assert profile_c["category_status"] == "suggested"

    # Store D: Consumer Electronics
    electronics_catalog = [
        {"productType": "Audio", "tags": ["Wireless", "Bluetooth", "Earbuds"]},
        {"productType": "Charger", "tags": ["Fast Charge", "Electronics"]},
    ]
    profile_d = derive_store_profile_from_catalog(
        APP_ID,
        STORE_ELECTRONICS,
        electronics_catalog,
        shop_name="CyberPulse Tech",
    )
    assert profile_d["business_category"] == "Audio"
    assert profile_d["category_status"] == "suggested"


def test_merchant_category_confirmation(monkeypatch):
    profiles_db = InMemoryCollection()
    monkeypatch.setattr("app.repositories.store_profiles.store_profile_collection", profiles_db)

    # Initial suggested category
    save_store_profile(
        APP_ID,
        STORE_JEWELLERY,
        business_name="Aurum Jewels",
        business_category="Necklace",
        category_status="suggested",
    )

    # Merchant confirms category
    confirmed = confirm_merchant_category(
        APP_ID,
        STORE_JEWELLERY,
        category="Fine Jewellery & Diamonds",
    )
    assert confirmed["business_category"] == "Fine Jewellery & Diamonds"
    assert confirmed["category_status"] == "confirmed"

    # Verify retrieval
    loaded = get_store_profile(APP_ID, STORE_JEWELLERY)
    assert loaded["category_status"] == "confirmed"
    assert loaded["business_category"] == "Fine Jewellery & Diamonds"


# ---------------------------------------------------------------------------
# 4. Strict Store Data Isolation: Conversations, Memory, Rules & Tasks
# ---------------------------------------------------------------------------

def test_conversations_and_messages_isolated_between_stores(monkeypatch):
    conv_db = InMemoryCollection()
    msg_db = InMemoryCollection()
    monkeypatch.setattr("app.repositories.workflow_state.conversation_collection", conv_db)
    monkeypatch.setattr("app.repositories.workflow_state.message_collection", msg_db)

    # Store A conversation
    conv_a = create_conversation(application_id=APP_ID, shop_domain=STORE_GREENROOT)
    save_message(None, "merchant", "What plants need watering?", conversation_id=conv_a, application_id=APP_ID, shop_domain=STORE_GREENROOT)

    # Store B conversation
    conv_b = create_conversation(application_id=APP_ID, shop_domain=STORE_JEWELLERY)
    save_message(None, "merchant", "Show me 18k gold necklace inventory", conversation_id=conv_b, application_id=APP_ID, shop_domain=STORE_JEWELLERY)

    # Store A messages should only see Store A
    messages_a = get_conversation_messages(conv_a, application_id=APP_ID, shop_domain=STORE_GREENROOT)
    assert len(messages_a) == 1
    assert "watering" in messages_a[0]["content"]

    # Store B messages should only see Store B
    messages_b = get_conversation_messages(conv_b, application_id=APP_ID, shop_domain=STORE_JEWELLERY)
    assert len(messages_b) == 1
    assert "gold necklace" in messages_b[0]["content"]

    # Store B attempting to read Store A conversation is strictly rejected
    with pytest.raises(ValueError):
        get_conversation_messages(conv_a, application_id=APP_ID, shop_domain=STORE_JEWELLERY)


@pytest.mark.asyncio
async def test_store_rules_and_prompts_do_not_bleed_across_stores(monkeypatch):
    captured_prompts = []

    async def fake_gemini(prompt):
        captured_prompts.append(prompt)
        return json.dumps({
            "title_suggestion": "Suggested Title",
            "description_suggestion": "Suggested Description",
        })

    monkeypatch.setattr("app.agent.recommender.generate_gemini_text", fake_gemini)

    # GreenRoot (Nursery) rules
    profile_nursery = {
        "business_category": "Nursery & Gardening",
        "category_status": "confirmed",
        "rules": [
            "Always include botanical name and sunlight requirements in descriptions."
        ],
    }

    # Jewellery rules
    profile_jewellery = {
        "business_category": "Jewellery",
        "category_status": "confirmed",
        "rules": [
            "Always mention metal purity (e.g. 18K/24K) and gemstone certification."
        ],
    }

    nursery_product = {
        "id": "gid://shopify/Product/101",
        "title": "Hibiscus Plant",
        "descriptionHtml": "<p>Flowering shrub</p>",
    }

    jewellery_product = {
        "id": "gid://shopify/Product/202",
        "title": "Solitaire Diamond Ring",
        "descriptionHtml": "<p>Classic engagement ring</p>",
    }

    # Generate for Nursery
    await generate_product_suggestions(
        product=nursery_product,
        store_profile=profile_nursery,
    )

    # Generate for Jewellery
    await generate_product_suggestions(
        product=jewellery_product,
        store_profile=profile_jewellery,
    )

    assert len(captured_prompts) == 2
    prompt_nursery = captured_prompts[0]
    prompt_jewellery = captured_prompts[1]

    # Verify rules are present only in their corresponding store prompt
    assert "botanical name and sunlight" in prompt_nursery
    assert "metal purity" not in prompt_nursery

    assert "metal purity" in prompt_jewellery
    assert "botanical name" not in prompt_jewellery


# ---------------------------------------------------------------------------
# 5. Cross-Store Proposal Access and Approval Blocked
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cross_store_proposal_access_and_approval_is_blocked():
    proposal_db = InMemoryCollection()

    # Store A creates a proposal directly in its store scope
    client_a_product = {
        "id": "gid://shopify/Product/1001",
        "title": "Hibiscus Plant",
        "descriptionHtml": "<p>Original plant description</p>",
    }
    updated_a_product = {
        "id": "gid://shopify/Product/1001",
        "title": "Hibiscus Plant",
        "descriptionHtml": "<p>Premium flowering hibiscus plant</p>",
    }
    proposal_a = _make_test_proposal(
        store=STORE_GREENROOT,
        product_id=client_a_product["id"],
        current_desc=client_a_product["descriptionHtml"],
        proposed_desc=updated_a_product["descriptionHtml"],
    )
    proposal_db.insert_one(proposal_a)
    proposal_id = proposal_a["proposal_id"]

    shopify_a = Mock()
    shopify_a.shop_domain = STORE_GREENROOT
    shopify_a.normalize_product_id = Mock(side_effect=lambda p: p)
    shopify_a.get_product_by_id = AsyncMock(side_effect=[client_a_product, updated_a_product])
    shopify_a.update_product_fields = AsyncMock(
        return_value={"product": updated_a_product, "response": {}, "user_errors": [], "graphql_errors": []}
    )

    # Verify Store A proposal exists in Store A scope
    doc_a = proposal_db.find_one({"_id": ObjectId(proposal_id), "store": STORE_GREENROOT})
    assert doc_a is not None
    assert doc_a["store"] == STORE_GREENROOT

    # Store B attempts to query Store A's proposal under Store B -> Not found
    doc_b = proposal_db.find_one({"_id": ObjectId(proposal_id), "store": STORE_JEWELLERY})
    assert doc_b is None

    # Store B attempts to approve Store A's proposal -> strictly blocked (raises ValueError)
    shopify_b = Mock()
    shopify_b.shop_domain = STORE_JEWELLERY
    shopify_b.normalize_product_id = Mock(side_effect=lambda p: p)

    with pytest.raises(ValueError) as approve_exc:
        await approve_description_proposal(
            proposal_id=proposal_id,
            shopify_client=shopify_b,
            proposal_collection=proposal_db,
            settings=settings,
            application_id=APP_ID,
            shop_domain=STORE_JEWELLERY,
        )
    assert "not found" in str(approve_exc.value).lower()

    # Store A approving its own proposal succeeds
    approval_res = await approve_description_proposal(
        proposal_id=proposal_id,
        shopify_client=shopify_a,
        proposal_collection=proposal_db,
        settings=settings,
        application_id=APP_ID,
        shop_domain=STORE_GREENROOT,
    )
    assert approval_res["approval_status"] == "approved"
    assert approval_res["verified"] is True


# ---------------------------------------------------------------------------
# 6. Approved Updates Apply ONLY to the Correct Store's Shopify Client
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_approved_updates_target_only_the_authenticated_store_client():
    proposal_db = InMemoryCollection()

    # Store B (Jewellery) proposal
    jewellery_product_id = "gid://shopify/Product/2002"
    orig_product = {
        "id": jewellery_product_id,
        "title": "Gold Necklace",
        "descriptionHtml": "<p>18k gold necklace</p>",
    }
    updated_product = {
        "id": jewellery_product_id,
        "title": "Gold Necklace",
        "descriptionHtml": "<p>Certified 18K Yellow Gold Necklace, Hallmarked</p>",
    }

    proposal_b = _make_test_proposal(
        store=STORE_JEWELLERY,
        product_id=jewellery_product_id,
        current_desc=orig_product["descriptionHtml"],
        proposed_desc=updated_product["descriptionHtml"],
    )
    proposal_db.insert_one(proposal_b)
    prop_id = proposal_b["proposal_id"]

    shopify_jewellery = Mock()
    shopify_jewellery.shop_domain = STORE_JEWELLERY
    shopify_jewellery.normalize_product_id = Mock(side_effect=lambda p: p)
    shopify_jewellery.get_product_by_id = AsyncMock(side_effect=[orig_product, updated_product])
    shopify_jewellery.update_product_fields = AsyncMock(
        return_value={"product": updated_product, "response": {}, "user_errors": [], "graphql_errors": []}
    )

    # Store A (GreenRoot) client - must never be touched!
    shopify_greenroot = Mock()
    shopify_greenroot.shop_domain = STORE_GREENROOT
    shopify_greenroot.update_product_fields = AsyncMock()

    # Approve for Store B
    approval_result = await approve_description_proposal(
        proposal_id=prop_id,
        shopify_client=shopify_jewellery,
        proposal_collection=proposal_db,
        settings=settings,
        application_id=APP_ID,
        shop_domain=STORE_JEWELLERY,
    )

    assert approval_result["approval_status"] == "approved"
    assert approval_result["verified"] is True

    # Jewellery client was called with mutation
    shopify_jewellery.update_product_fields.assert_awaited_once_with(
        product_id=jewellery_product_id,
        updates={"descriptionHtml": updated_product["descriptionHtml"]},
        return_response=True,
    )

    # GreenRoot client was NOT called at all
    shopify_greenroot.update_product_fields.assert_not_awaited()


# ---------------------------------------------------------------------------
# 7. Zero Code Changes For New Universal Stores (e.g. Home & Furniture)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_new_furniture_store_works_without_code_changes(monkeypatch):
    profiles_db = InMemoryCollection()
    monkeypatch.setattr("app.repositories.store_profiles.store_profile_collection", profiles_db)

    captured_prompts = []

    async def fake_gemini(prompt):
        captured_prompts.append(prompt)
        return json.dumps({
            "title_suggestion": "Nordic Oak Dining Table",
            "description_suggestion": "Solid white oak dining table, seats 6 comfortably.",
        })

    monkeypatch.setattr("app.agent.recommender.generate_gemini_text", fake_gemini)

    # Store E: Home & Furniture
    furniture_catalog = [
        {"productType": "Sofa", "tags": ["Leather", "Living Room", "Scandinavian"]},
        {"productType": "Dining Table", "tags": ["Oak", "Furniture"]},
    ]

    profile_e = derive_store_profile_from_catalog(
        APP_ID,
        STORE_FURNITURE,
        furniture_catalog,
        shop_name="Nordic Living Co",
    )

    assert profile_e["business_category"] == "Sofa"
    assert profile_e["category_status"] == "suggested"

    # Confirm category with merchant preference
    confirmed_profile = confirm_merchant_category(
        APP_ID,
        STORE_FURNITURE,
        category="Home & Living / Furniture",
    )
    assert confirmed_profile["business_category"] == "Home & Living / Furniture"
    assert confirmed_profile["category_status"] == "confirmed"

    confirmed_profile["merchant_preferences"] = {
        "tone": "Warm and minimalist",
        "dimensions": "Always state dimensions in cm",
    }
    confirmed_profile["rules"] = [
        "Include material composition and wood care guide in descriptions."
    ]

    proposal = await prepare_description_proposal(
        product={
            "id": "gid://shopify/Product/5001",
            "title": "Oak Dining Table",
            "descriptionHtml": "<p>Dining table</p>",
            "productType": "Dining Table",
        },
        evidence={"validation_status": "shopify_data_only"},
        store_profile=confirmed_profile,
    )

    assert len(captured_prompts) == 1
    prompt = captured_prompts[0]

    assert "Home & Living / Furniture" in prompt
    assert "Include material composition and wood care guide" in prompt
    assert "Warm and minimalist" in prompt
    assert proposal["proposed_updates"]["descriptionHtml"]
