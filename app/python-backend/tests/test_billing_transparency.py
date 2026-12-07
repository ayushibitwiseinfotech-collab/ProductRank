"""Tests for Billing & Plans Credit, Token Usage, Spending Breakdown, and Enforcement."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.db import mongodb
from app.services import ai_usage_service, billing_service


class _InMemoryCol:
    def __init__(self):
        self.docs = []

    def _match(self, doc, query):
        for k, v in (query or {}).items():
            parts = k.split(".")
            cur = doc
            for p in parts:
                cur = cur.get(p) if isinstance(cur, dict) else None
            if isinstance(v, dict):
                if "$in" in v and cur not in v["$in"]:
                    return False
                if "$gte" in v and (cur is None or cur < v["$gte"]):
                    return False
                if "$lt" in v and (cur is None or cur >= v["$lt"]):
                    return False
                if "$ne" in v and cur == v["$ne"]:
                    return False
            elif cur != v:
                return False
        return True

    def find_one(self, query=None):
        for d in self.docs:
            if self._match(d, query):
                return dict(d)
        return None

    def find(self, query=None, projection=None):
        matched = [dict(d) for d in self.docs if self._match(d, query)]
        return _InMemoryCursor(matched)

    def insert_one(self, doc):
        c = dict(doc)
        c.setdefault("_id", f"id_{len(self.docs) + 1}")
        self.docs.append(c)
        return SimpleNamespace(inserted_id=c["_id"])

    def update_one(self, query, update, upsert=False):
        for idx, d in enumerate(self.docs):
            if self._match(d, query):
                for k, v in (update.get("$set") or {}).items():
                    self._set_path(d, k, v)
                for k, v in (update.get("$inc") or {}).items():
                    cur = self._get_path(d, k) or 0
                    self._set_path(d, k, cur + v)
                for k, v in (update.get("$push") or {}).items():
                    arr = self._get_path(d, k)
                    if isinstance(arr, list):
                        arr.append(v)
                self.docs[idx] = d
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            new_doc = {}
            for k, v in (query or {}).items():
                if not isinstance(v, dict):
                    self._set_path(new_doc, k, v)
            for k, v in (update.get("$setOnInsert") or {}).items():
                self._set_path(new_doc, k, v)
            for k, v in (update.get("$set") or {}).items():
                self._set_path(new_doc, k, v)
            self.docs.append(new_doc)
            return SimpleNamespace(matched_count=0, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    def _get_path(self, d, path):
        cur = d
        for p in path.split("."):
            if not isinstance(cur, dict):
                return None
            cur = cur.get(p)
        return cur

    def _set_path(self, d, path, val):
        parts = path.split(".")
        cur = d
        for p in parts[:-1]:
            if p not in cur or not isinstance(cur[p], dict):
                cur[p] = {}
            cur = cur[p]
        cur[parts[-1]] = val


class _InMemoryCursor:
    def __init__(self, items):
        self.items = items

    def sort(self, key, direction=-1):
        self.items.sort(key=lambda d: d.get(key) or datetime.min.replace(tzinfo=timezone.utc), reverse=(direction == -1))
        return self

    def limit(self, n):
        self.items = self.items[:n]
        return self

    def __iter__(self):
        return iter(self.items)


@pytest.fixture()
def billing_env(monkeypatch):
    profile_col = _InMemoryCol()
    usage_col = _InMemoryCol()
    creds_col = _InMemoryCol()
    monkeypatch.setattr(billing_service, "store_profile_collection", profile_col)
    monkeypatch.setattr(mongodb, "ai_usage_collection", usage_col)
    monkeypatch.setattr(ai_usage_service, "ai_usage_collection", usage_col)
    monkeypatch.setattr(ai_usage_service, "ai_credentials_collection", creds_col)
    monkeypatch.setattr("app.services.ai_provider_service.ai_credentials_collection", creds_col)
    return profile_col, usage_col, creds_col


def test_plan_allowances_low_credit_warning_and_exhaustion_enforcement(billing_env):
    summary = billing_service.get_billing_summary(shop_domain="ayusplash.myshopify.com", application_id="app1")
    assert summary["plan"]["id"] == "free"
    assert summary["credits"]["allowance"] == 200
    assert summary["credits"]["alert_state"] == "ok"

    # Consume 165 -> 35 remaining (17.5% <= 20% threshold) -> low warning
    billing_service.consume_credits(shop_domain="ayusplash.myshopify.com", application_id="app1", cost=165, request_id="r1")
    low_sum = billing_service.get_billing_summary(shop_domain="ayusplash.myshopify.com", application_id="app1")
    assert low_sum["credits"]["remaining"] == 35
    assert low_sum["credits"]["alert_state"] == "low"

    # Consume remaining 35 -> 0 remaining -> exhausted & enforcement rejects further operations
    billing_service.consume_credits(shop_domain="ayusplash.myshopify.com", application_id="app1", cost=35, request_id="r2")
    ex_sum = billing_service.get_billing_summary(shop_domain="ayusplash.myshopify.com", application_id="app1")
    assert ex_sum["credits"]["remaining"] == 0
    assert ex_sum["credits"]["alert_state"] == "exhausted"

    with pytest.raises(billing_service.InsufficientCreditsError):
        billing_service.require_available_credits(shop_domain="ayusplash.myshopify.com", application_id="app1", cost=8)


def test_transparency_separates_platform_byok_and_preserves_history_across_reset(billing_env):
    profile_col, usage_col, _ = billing_env
    billing_service.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
        active_subscriptions=[
            {
                "id": "gid://shopify/AppSubscription/123",
                "name": "ProductRank AI - Pro",
                "status": "ACTIVE",
                "lineItems": [{"plan": {"pricingDetails": {"price": {"amount": "90.0"}}}}],
            }
        ],
    )

    ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        provider="gemini",
        model="gemini-2.5-flash",
        feature="Product SEO",
        request_id="req-plat-1",
        prompt_tokens=4000,
        completion_tokens=1000,
        credits_consumed=22,
        credential_source="platform",
        success=True,
    )
    ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        provider="gemini",
        model="gemini-2.5-flash",
        feature="Agent Chat",
        request_id="req-byok-1",
        prompt_tokens=2000,
        completion_tokens=500,
        credits_consumed=8,
        credential_source="merchant",
        success=True,
    )
    # Image generation without token metadata -> not fabricated
    ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        provider="cloudflare",
        model=None,
        feature="Image Generation",
        request_id="req-img-1",
        credits_consumed=10,
        success=False,
    )

    trans = billing_service.get_billing_transparency_summary(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
        range_key="all",
    )
    assert trans["plan"]["id"] == "pro"
    assert trans["credits"]["allowance"] == 30000
    assert trans["token_consumption"]["total_input_tokens"] == 6000
    assert trans["token_consumption"]["total_output_tokens"] == 1500
    assert trans["token_consumption"]["total_tokens"] == 7500
    assert trans["token_consumption"]["total_requests"] == 3
    assert trans["token_consumption"]["successful_requests"] == 2
    assert trans["token_consumption"]["failed_requests"] == 1
    assert trans["token_consumption"]["usage_unavailable_count"] == 1

    # Spending separation: $90 subscription != provider cost != fake $50 balance
    sb = trans["spending_breakdown"]
    assert sb["subscription_price_usd"] == 90.0
    assert sb["platform_ai_cost_usd"] > 0
    assert sb["byok_ai_cost_usd"] > 0
    assert sb["purchased_api_credits"] is None

    # Monthly reset preserves historical usage records
    future_time = datetime.now(timezone.utc) + timedelta(days=35)
    billing_service.renew_credits_if_due("ayusplash.myshopify.com", "app1", now=future_time)
    assert len(usage_col.docs) == 3


def test_conversation_usage_aggregation_excludes_transcripts(billing_env, monkeypatch):
    from app.repositories import workflow_state

    conv_col = _InMemoryCol()
    msg_col = _InMemoryCol()
    now = datetime.now(timezone.utc)
    conv_col.insert_one({
        "_id": "conv-abc",
        "store": "ayusplash.myshopify.com",
        "application_id": "app1",
        "created_at": now - timedelta(minutes=10),
        "updated_at": now,
    })
    msg_col.insert_one({"conversation_id": "conv-abc", "role": "merchant", "content": "Private secret text", "store": "ayusplash.myshopify.com", "created_at": now})
    msg_col.insert_one({"conversation_id": "conv-abc", "role": "agent", "content": "Private agent text", "store": "ayusplash.myshopify.com", "created_at": now})

    monkeypatch.setattr(workflow_state, "conversation_collection", conv_col)
    monkeypatch.setattr(workflow_state, "message_collection", msg_col)

    ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        conversation_id="conv-abc",
        provider="gemini",
        model="gemini-2.5-flash",
        feature="Agent Chat",
        request_id="conv-req-1",
        prompt_tokens=500,
        completion_tokens=200,
        credits_consumed=8,
        success=True,
    )

    conv_summary = billing_service.get_conversation_usage_summary(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
    )
    assert conv_summary["summary"]["total_conversations"] == 1
    assert conv_summary["summary"]["active_conversations"] == 1
    assert conv_summary["summary"]["total_merchant_messages"] == 1
    assert conv_summary["summary"]["total_ai_responses"] == 1
    assert conv_summary["summary"]["total_tokens"] == 700
    assert conv_summary["summary"]["total_credits_consumed"] == 8
    row = conv_summary["conversations"][0]
    assert row["conversation_id"] == "conv-abc"
    assert row["status"] == "Active"
    assert "Private secret text" not in str(conv_summary)


def test_provider_manager_captures_tokens_and_deducts_credits_once_per_request(billing_env, monkeypatch):
    from app.agent.ai_providers.provider_config import ProviderConfig
    from app.agent.ai_providers.provider_manager import ProviderManager
    from app.repositories import workflow_state

    billing_service.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
        active_subscriptions=[
            {
                "id": "gid://shopify/AppSubscription/999",
                "name": "ProductRank AI - Pro",
                "status": "ACTIVE",
                "lineItems": [{"plan": {"pricingDetails": {"price": {"amount": "90.0"}}}}],
            }
        ],
    )

    conv_col = _InMemoryCol()
    msg_col = _InMemoryCol()
    now = datetime.now(timezone.utc)
    conv_col.insert_one({
        "_id": "conv-live-1",
        "store": "ayusplash.myshopify.com",
        "application_id": "app1",
        "created_at": now,
        "updated_at": now,
    })
    msg_col.insert_one({"conversation_id": "conv-live-1", "role": "merchant", "content": "Hello", "store": "ayusplash.myshopify.com", "created_at": now})
    msg_col.insert_one({"conversation_id": "conv-live-1", "role": "agent", "content": "Hi!", "store": "ayusplash.myshopify.com", "created_at": now})
    monkeypatch.setattr(workflow_state, "conversation_collection", conv_col)
    monkeypatch.setattr(workflow_state, "message_collection", msg_col)

    fake_response = SimpleNamespace(
        text="Optimized title suggestion",
        model_version="gemini-2.5-flash",
        usage_metadata=SimpleNamespace(
            prompt_token_count=120,
            candidates_token_count=45,
            total_token_count=165,
            cached_content_token_count=None,
        ),
    )

    calls = {"count": 0}

    def fake_gemini_gen(prompt, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise TimeoutError("transient timeout")
        return fake_response

    cfg = ProviderConfig(
        gemini_keys=("test-key",),
        gemini_models=("gemini-2.5-flash",),
        groq_keys=(),
        groq_models=(),
        grok_keys=(),
        grok_models=(),
        ollama_models=(),
        ollama_base_url="",
        max_retries_per_request=1,
        retry_delay_seconds=0,
        cooldown_seconds=0,
    )
    pm = ProviderManager(config=cfg, generators={"gemini": fake_gemini_gen}, discover_models=False)

    with ai_usage_service.ai_usage_scope(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        conversation_id="conv-live-1",
        feature="Agent Chat",
    ):
        text = pm.generate_text("Improve product title")

    assert text == "Optimized title suggestion"
    assert calls["count"] == 2  # retried once on transient timeout

    summary_after = billing_service.get_billing_summary(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
    )
    # Deducted exactly once (8 credits for normal_answer), NOT twice on retry
    assert summary_after["credits"]["remaining"] == 30000 - 8

    conv_summary = billing_service.get_conversation_usage_summary(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
    )
    assert conv_summary["summary"]["usage_available"] is True
    assert conv_summary["summary"]["total_input_tokens"] == 120
    assert conv_summary["summary"]["total_output_tokens"] == 45
    assert conv_summary["summary"]["total_tokens"] == 165
    assert conv_summary["summary"]["total_credits_consumed"] == 8
    assert conv_summary["summary"]["pricing_available"] is True
    assert conv_summary["summary"]["estimated_ai_cost_usd"] > 0


def test_missing_provider_usage_returns_none_not_zero(billing_env, monkeypatch):
    from app.repositories import workflow_state

    conv_col = _InMemoryCol()
    msg_col = _InMemoryCol()
    now = datetime.now(timezone.utc)
    conv_col.insert_one({
        "_id": "conv-noum",
        "store": "ayusplash.myshopify.com",
        "application_id": "app1",
        "created_at": now,
        "updated_at": now,
    })
    monkeypatch.setattr(workflow_state, "conversation_collection", conv_col)
    monkeypatch.setattr(workflow_state, "message_collection", msg_col)

    conv_summary = billing_service.get_conversation_usage_summary(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
    )
    assert conv_summary["summary"]["usage_available"] is False
    assert conv_summary["summary"]["total_input_tokens"] is None
    assert conv_summary["summary"]["total_output_tokens"] is None
    assert conv_summary["summary"]["total_tokens"] is None


def test_sync_verified_subscription_failure_analysis_and_date_filters(billing_env):
    # 1. sync_verified_subscription must return verified Pro summary (never None)
    synced = billing_service.sync_verified_subscription(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
        active_subscriptions=[
            {
                "id": "gid://shopify/AppSubscription/888",
                "name": "ProductRank AI - Pro",
                "status": "ACTIVE",
                "currentPeriodEnd": "2027-01-02T00:00:00+00:00",
                "lineItems": [{"plan": {"pricingDetails": {"price": {"amount": "90.0"}}}}],
            }
        ],
    )
    assert synced is not None
    assert synced["plan"]["id"] == "pro"
    assert synced["credits"]["allowance"] == 30000
    assert synced["credits"]["remaining"] == 30000
    assert synced["last_updated"]

    # 2. Record successful + failed AI usage across categories & dates
    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(days=1)

    ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        feature="Agent Chat",
        provider="gemini",
        model="gemini-2.5-flash",
        prompt_tokens=200,
        completion_tokens=100,
        success=True,
        credits_consumed=8,
    )
    ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        feature="Agent Chat",
        provider="gemini",
        model="gemini-2.5-pro",
        success=False,
        error_category="model_not_found",
        error_message="404 NOT_FOUND models/gemini-2.5-pro",
        credits_consumed=0,
    )
    ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        feature="Product Optimization",
        provider="gemini",
        model="gemini-2.5-flash",
        success=False,
        error_category="quota",
        error_message="429 RESOURCE_EXHAUSTED",
        credits_consumed=0,
    )
    # Insert an older record (yesterday) for date-range filtering check
    old_rec = ai_usage_service.record_ai_usage(
        application_id="app1",
        shop_domain="ayusplash.myshopify.com",
        feature="Product Optimization",
        provider="groq",
        model="llama-3.3-70b",
        prompt_tokens=50,
        completion_tokens=25,
        success=True,
        credits_consumed=12,
    )
    # Adjust created_at on old_rec in the in-memory collection
    for doc in billing_env[1].docs:
        if doc.get("_id") == old_rec.get("_id"):
            doc["created_at"] = yesterday

    # 3. Verify failure analysis, token metadata separation, and zero credit charge on failures
    today_res = billing_service.get_billing_transparency_summary(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
        range_key="today",
    )
    assert today_res["token_consumption"]["total_requests"] == 4
    assert today_res["token_consumption"]["successful_requests"] == 2
    assert today_res["token_consumption"]["failed_requests"] == 2
    assert today_res["token_consumption"]["successful_without_usage_count"] == 0
    assert today_res["token_consumption"]["failed_without_usage_count"] == 2
    assert today_res["failure_analysis"]["failed_credits_charged"] == 0
    cats = {c["category"]: c for c in today_res["failure_analysis"]["categories"]}
    assert cats["model_not_found"]["failed_requests"] == 1
    assert cats["quota_exhausted"]["failed_requests"] == 1

    # 4. Verify date-range resolver boundaries and shop isolation
    s_dt, e_dt, _, _ = ai_usage_service.resolve_date_range("today", tz_offset_minutes=-330)
    assert s_dt is not None and e_dt is not None and e_dt >= s_dt
    y_s, y_e, _, _ = ai_usage_service.resolve_date_range("yesterday", tz_offset_minutes=-330)
    assert y_s < y_e == s_dt
    c_s, c_e, _, _ = ai_usage_service.resolve_date_range("custom", start_date="2026-12-01", end_date="2026-12-07")
    assert c_s < c_e
    week_res = billing_service.get_billing_transparency_summary(
        shop_domain="ayusplash.myshopify.com",
        application_id="app1",
        range_key="7d",
    )
    assert week_res["token_consumption"]["total_requests"] == 4
    other_shop = billing_service.get_billing_transparency_summary(
        shop_domain="other-shop.myshopify.com",
        application_id="app1",
        range_key="7d",
    )
    assert other_shop["token_consumption"]["total_requests"] == 0
