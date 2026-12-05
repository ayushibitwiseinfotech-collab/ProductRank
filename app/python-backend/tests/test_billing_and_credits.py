"""Tests for Shopify Billing plans, subscription sync, atomic credits, and Pro BYOK."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from fastapi import HTTPException
import pytest

from app.api.v1 import routes as api_routes
from app.services import ai_usage_service as usage_mod
from app.services import billing_service as bs_mod


class _FakeStoreProfileCol:
    def __init__(self):
        self.docs = []

    def _get_nested(self, doc, dotted):
        cur = doc
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    def _set_nested(self, doc, dotted, val):
        parts = dotted.split(".")
        cur = doc
        for part in parts[:-1]:
            if part not in cur or not isinstance(cur[part], dict):
                cur[part] = {}
            cur = cur[part]
        cur[parts[-1]] = val

    def _match(self, doc, query):
        for k, v in query.items():
            actual = self._get_nested(doc, k) if "." in k else doc.get(k)
            if isinstance(v, dict):
                if "$gte" in v and (actual is None or actual < v["$gte"]):
                    return False
                if "$ne" in v:
                    if isinstance(actual, list):
                        if v["$ne"] in actual:
                            return False
                    elif actual == v["$ne"]:
                        return False
            elif actual != v:
                return False
        return True

    def find_one(self, query):
        for d in self.docs:
            if self._match(d, query):
                return d
        return None

    def update_one(self, query, update, upsert=False):
        target = self.find_one(query)
        if not target:
            if not upsert:
                return SimpleNamespace(matched_count=0, modified_count=0)
            target = {}
            for k, v in query.items():
                if not isinstance(v, dict) and "." not in k:
                    target[k] = v
            self.docs.append(target)

        for k, v in (update.get("$setOnInsert") or {}).items():
            if k not in target:
                self._set_nested(target, k, v)
        for k, v in (update.get("$set") or {}).items():
            self._set_nested(target, k, v)
        for k, v in (update.get("$inc") or {}).items():
            cur = self._get_nested(target, k) or 0
            self._set_nested(target, k, cur + v)
        for k, v in (update.get("$push") or {}).items():
            cur = self._get_nested(target, k)
            if not isinstance(cur, list):
                cur = []
            cur.append(v)
            self._set_nested(target, k, cur)
        for k, v in (update.get("$addToSet") or {}).items():
            cur = self._get_nested(target, k)
            if not isinstance(cur, list):
                cur = []
            if v not in cur:
                cur.append(v)
            self._set_nested(target, k, cur)
        return SimpleNamespace(matched_count=1, modified_count=1)


def test_plan_configuration_and_unverified_stays_free(monkeypatch):
    col = _FakeStoreProfileCol()
    monkeypatch.setattr(bs_mod, "store_profile_collection", col)

    assert bs_mod.BILLING_PLANS["free"]["monthly_price_usd"] == 0.0
    assert bs_mod.BILLING_PLANS["free"]["monthly_credits"] == 200
    assert bs_mod.BILLING_PLANS["starter"]["monthly_price_usd"] == 40.0
    assert bs_mod.BILLING_PLANS["starter"]["monthly_credits"] == 10000
    assert bs_mod.BILLING_PLANS["growth"]["monthly_price_usd"] == 60.0
    assert bs_mod.BILLING_PLANS["growth"]["monthly_credits"] == 18000
    assert bs_mod.BILLING_PLANS["pro"]["monthly_price_usd"] == 90.0
    assert bs_mod.BILLING_PLANS["pro"]["monthly_credits"] == 30000
    assert bs_mod.CREDIT_COSTS == {"normal_answer": 8, "search_answer": 22}

    # Pending or price-tampered subscription must NOT activate paid credits
    summary = bs_mod.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        active_subscriptions=[
            {
                "id": "gid://shopify/AppSubscription/1",
                "name": "ProductRank AI - Pro",
                "status": "PENDING",
                "lineItems": [{"plan": {"pricingDetails": {"price": {"amount": "90.0"}}}}],
            },
            {
                "id": "gid://shopify/AppSubscription/2",
                "name": "ProductRank AI - Starter",
                "status": "ACTIVE",
                "lineItems": [{"plan": {"pricingDetails": {"price": {"amount": "1.0"}}}}],
            },
        ],
    )
    assert summary["plan"]["id"] == "free"
    assert summary["credits"]["allowance"] == 200


def test_verified_subscription_webhook_idempotency_and_cancellation(monkeypatch):
    col = _FakeStoreProfileCol()
    monkeypatch.setattr(bs_mod, "store_profile_collection", col)

    growth_sub = {
        "id": "gid://shopify/AppSubscription/100",
        "name": "ProductRank AI - Growth",
        "status": "ACTIVE",
        "test": True,
        "currentPeriodEnd": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "lineItems": [{"plan": {"pricingDetails": {"price": {"amount": "60.0", "currencyCode": "USD"}}}}],
    }

    s1 = bs_mod.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        active_subscriptions=[growth_sub],
        webhook_event_id="wh_1",
    )
    assert s1["plan"]["id"] == "growth"
    assert s1["credits"]["allowance"] == 18000
    assert s1["credits"]["remaining"] == 18000

    # Consume 22 credits (search answer)
    after_consume = bs_mod.consume_credits(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        cost=22,
        request_id="req_1",
    )
    assert after_consume["credits"]["consumed"] == 22
    assert after_consume["credits"]["remaining"] == 17978

    # Duplicate webhook event ID must not reset or alter remaining credits
    dup = bs_mod.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        active_subscriptions=[growth_sub],
        webhook_event_id="wh_1",
    )
    assert dup["credits"]["remaining"] == 17978

    # Duplicate request_id must not deduct twice
    dup_req = bs_mod.consume_credits(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        cost=22,
        request_id="req_1",
    )
    assert dup_req["credits"]["remaining"] == 17978

    # Cancellation / no active subscription reverts to Free (200 credits)
    cancelled = bs_mod.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        active_subscriptions=[],
    )
    assert cancelled["plan"]["id"] == "free"
    assert cancelled["credits"]["allowance"] == 200
    assert cancelled["credits"]["remaining"] == 200


def test_insufficient_credits_and_period_renewal_reset(monkeypatch):
    col = _FakeStoreProfileCol()
    monkeypatch.setattr(bs_mod, "store_profile_collection", col)

    bs_mod.consume_credits(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        cost=195,
        request_id="req_a",
    )
    with pytest.raises(bs_mod.InsufficientCreditsError):
        bs_mod.consume_credits(
            shop_domain="ayusplash.myshopify.com",
            application_id="app_1",
            cost=8,
            request_id="req_b",
        )

    # Advance past next_reset_at -> credits renew to full allowance
    future = datetime.now(timezone.utc) + timedelta(days=31)
    renewed = bs_mod.renew_credits_if_due(
        "ayusplash.myshopify.com",
        "app_1",
        now=future,
    )
    assert renewed["credits_remaining"] == 200


def test_pro_byok_eligibility_and_masked_key(monkeypatch):
    col = _FakeStoreProfileCol()
    monkeypatch.setattr(bs_mod, "store_profile_collection", col)
    monkeypatch.setattr(
        usage_mod,
        "get_provider_status",
        lambda application_id=None: [
            {"id": "gemini", "credential_source": "merchant", "masked_key": "AIza...9999"}
        ],
    )

    ctx = SimpleNamespace(shop_domain="ayusplash.myshopify.com", application_id="app_1")

    # Non-Pro rejected when attempting to save custom Gemini key
    with pytest.raises(HTTPException) as exc_info:
        import asyncio
        asyncio.run(
            api_routes.save_ai_credentials_endpoint(
                {"gemini_key": "AIzaSyFakeSecretKey12345"},
                context=ctx,
            )
        )
    assert exc_info.value.status_code == 403

    # Activate verified Pro plan -> BYOK eligible and key stays masked
    pro_summary = bs_mod.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        active_subscriptions=[
            {
                "id": "gid://shopify/AppSubscription/999",
                "name": "ProductRank AI - Pro",
                "status": "ACTIVE",
                "lineItems": [{"plan": {"pricingDetails": {"price": {"amount": "90.0"}}}}],
            }
        ],
    )
    assert pro_summary["byok"]["eligible"] is True
    assert pro_summary["byok"]["configured"] is True
    assert pro_summary["byok"]["masked_key"] == "AIza...9999"
    assert "FakeSecret" not in str(pro_summary)


def test_billing_sync_auth_and_permission_enforcement(monkeypatch):
    from fastapi.testclient import TestClient
    from app.integrations import merchant_context as mc_mod
    from app.main import app as fastapi_app
    from app.repositories import application_registry as app_reg_mod

    col = _FakeStoreProfileCol()
    monkeypatch.setattr(bs_mod, "store_profile_collection", col)

    monkeypatch.setattr(
        mc_mod,
        "connection_collection",
        SimpleNamespace(
            find_one=lambda q: (
                {"shop_domain": "ayusplash.myshopify.com", "application_id": "app_productrank_frontend", "status": "active"}
                if q.get("shop_domain") == "ayusplash.myshopify.com"
                else None
            )
        ),
    )
    monkeypatch.setattr(
        app_reg_mod,
        "get_active_application",
        lambda app_id: {
            "application_id": "app_productrank_frontend",
            "name": "ProductRank Frontend",
            "permissions": [
                "catalog:read",
                "audit:read",
                "tasks:read",
                "tasks:confirm",
                "proposals:write",
                "rules:write",
                "images:write",
                "proposals:read",
            ],
            "connection_types": ["shopify"],
        },
    )
    monkeypatch.setattr(mc_mod, "get_shopify_client_for_store", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(mc_mod, "get_store_profile", lambda *a, **k: {})

    client = TestClient(fastapi_app)
    valid_token = mc_mod.create_shopify_session_token("ayusplash.myshopify.com")

    # 1. Valid authenticated billing sync -> 200
    ok_res = client.post(
        "/api/v1/billing/sync",
        headers={"Authorization": f"Bearer {valid_token}", "X-Shop-Domain": "ayusplash.myshopify.com"},
        json={"active_subscriptions": []},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["plan"]["id"] == "free"

    # 2. Missing authorization (even with X-Shop-Domain) -> 401
    missing_res = client.post(
        "/api/v1/billing/sync",
        headers={"X-Shop-Domain": "ayusplash.myshopify.com"},
        json={"active_subscriptions": []},
    )
    assert missing_res.status_code == 401

    # 3. Invalid signature -> 401
    parts = valid_token.split(".")
    bad_sig_token = f"{parts[0]}.{parts[1]}.invalidsignature"
    bad_sig_res = client.post(
        "/api/v1/billing/sync",
        headers={"Authorization": f"Bearer {bad_sig_token}"},
        json={"active_subscriptions": []},
    )
    assert bad_sig_res.status_code == 401

    # 4. Expired token -> 401
    expired_token = mc_mod.create_shopify_session_token("ayusplash.myshopify.com", exp_seconds=-60)
    expired_res = client.post(
        "/api/v1/billing/sync",
        headers={"Authorization": f"Bearer {expired_token}"},
        json={"active_subscriptions": []},
    )
    assert expired_res.status_code == 401

    # 5. Wrong / unauthorized store -> 403
    wrong_shop_token = mc_mod.create_shopify_session_token("other-store.myshopify.com")
    wrong_shop_res = client.post(
        "/api/v1/billing/sync",
        headers={"Authorization": f"Bearer {wrong_shop_token}"},
        json={"active_subscriptions": []},
    )
    assert wrong_shop_res.status_code == 403

    # 6. Application missing required permission -> 403
    monkeypatch.setattr(
        app_reg_mod,
        "get_active_application",
        lambda app_id: {
            "application_id": "app_productrank_frontend",
            "name": "Limited",
            "permissions": ["tasks:read"],
            "connection_types": ["shopify"],
        },
    )
    no_perm_res = client.post(
        "/api/v1/billing/sync",
        headers={"Authorization": f"Bearer {valid_token}"},
        json={"active_subscriptions": []},
    )
    assert no_perm_res.status_code == 403
