"""Comprehensive tests for PRO-exclusive Universal AI Provider Manager."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.agent.ai_providers.universal_adapters import (
    calculate_usage_cost,
    extract_usage_and_model,
    sanitize_error_message,
    verify_provider_connection,
)
from app.api.v1.ai_provider_routes import (
    _read_store_context,
    _write_store_context,
    ai_manager_router,
)
from app.integrations.merchant_context import StoreContext
from app.services import ai_provider_service, ai_usage_service


class InMemoryCollection:
    def __init__(self):
        self.docs = []

    def _matches(self, doc, query):
        for k, v in (query or {}).items():
            if isinstance(v, dict):
                val = doc.get(k)
                if "$gte" in v and (val is None or val < v["$gte"]):
                    return False
                if "$lt" in v and (val is None or val >= v["$lt"]):
                    return False
            elif doc.get(k) != v:
                return False
        return True

    def find_one(self, query=None):
        for d in self.docs:
            if self._matches(d, query):
                return dict(d)
        return None

    def find(self, query=None):
        matched = [dict(d) for d in self.docs if self._matches(d, query)]
        return InMemoryCursor(matched)

    def insert_one(self, doc):
        copy = dict(doc)
        copy.setdefault("_id", f"id_{len(self.docs) + 1}")
        self.docs.append(copy)
        return SimpleNamespace(inserted_id=copy["_id"])

    def update_one(self, query, update, upsert=False):
        for idx, d in enumerate(self.docs):
            if self._matches(d, query):
                if "$set" in update:
                    d.update(update["$set"])
                self.docs[idx] = d
                return SimpleNamespace(matched_count=1)
        if upsert:
            new_doc = dict(query)
            if "$setOnInsert" in update:
                new_doc.update(update["$setOnInsert"])
            if "$set" in update:
                new_doc.update(update["$set"])
            self.docs.append(new_doc)
        return SimpleNamespace(matched_count=0)


class InMemoryCursor:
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


def _make_client(shop="ayusplash.myshopify.com", app_id="app-1"):
    app = FastAPI()
    app.include_router(ai_manager_router, prefix="/api/v1")

    def _override_ctx():
        return StoreContext(
            application_id=app_id,
            shop_domain=shop,
            connection=None,
            shopify_client=None,
            store_profile={},
        )

    app.dependency_overrides[_read_store_context] = _override_ctx
    app.dependency_overrides[_write_store_context] = _override_ctx

    return TestClient(app)


@pytest.fixture()
def isolated_dbs(monkeypatch):
    creds_col = InMemoryCollection()
    usage_col = InMemoryCollection()
    monkeypatch.setattr(ai_provider_service, "ai_credentials_collection", creds_col)
    monkeypatch.setattr(ai_usage_service, "ai_credentials_collection", creds_col)
    monkeypatch.setattr(ai_usage_service, "ai_usage_collection", usage_col)
    monkeypatch.setattr(ai_provider_service.settings, "SHOPIFY_CLIENT_SECRET", SimpleNamespace(get_secret_value=lambda: "test-secret-key-for-fernet-123456"))
    return creds_col, usage_col


def _billing_summary(plan_id="pro", status="ACTIVE", expired=False):
    end_dt = (
        datetime.now(timezone.utc) - timedelta(days=1)
        if expired
        else datetime.now(timezone.utc) + timedelta(days=20)
    )
    return {
        "plan": {
            "id": plan_id,
            "name": plan_id.capitalize(),
            "subscription_status": status,
            "current_period_end": end_dt.isoformat(),
        },
        "credits": {"allowance": 30000, "consumed": 100, "remaining": 29900},
        "byok": {"eligible": plan_id == "pro"},
    }


@pytest.mark.parametrize(
    "plan_id,status,expired,expected_eligible",
    [
        ("pro", "ACTIVE", False, True),
        ("growth", "ACTIVE", False, False),
        ("starter", "ACTIVE", False, False),
        ("free", "ACTIVE", False, False),
        ("pro", "CANCELLED", False, False),
        ("pro", "PENDING", False, False),
        ("pro", "ACTIVE", True, False),
    ],
)
def test_pro_subscription_access_control(isolated_dbs, plan_id, status, expired, expected_eligible):
    client = _make_client()
    with patch("app.services.billing_service.get_billing_summary", return_value=_billing_summary(plan_id, status, expired)):
        elig = client.get("/api/v1/agent/ai-manager/eligibility")
        assert elig.status_code == 200
        assert elig.json()["eligible"] is expected_eligible

        providers_resp = client.get("/api/v1/agent/ai-manager/providers")
        analytics_resp = client.get("/api/v1/agent/ai-manager/analytics")
        create_resp = client.post(
            "/api/v1/agent/ai-manager/providers",
            json={"provider_type": "openai", "api_key": "sk-test1234567890abcd", "verify_now": False},
        )
        if expected_eligible:
            assert providers_resp.status_code == 200
            assert analytics_resp.status_code == 200
            assert create_resp.status_code == 200
        else:
            assert providers_resp.status_code == 403
            assert analytics_resp.status_code == 403
            assert create_resp.status_code == 403


def test_provider_crud_encryption_masking_and_cross_shop_isolation(isolated_dbs):
    creds_col, usage_col = isolated_dbs
    client_a = _make_client(shop="ayusplash.myshopify.com", app_id="app-1")
    client_b = _make_client(shop="other-store.myshopify.com", app_id="app-1")
    raw_secret = "sk-live-super-secret-token-9x2a"

    with patch("app.services.billing_service.get_billing_summary", return_value=_billing_summary("pro", "ACTIVE")):
        # Add OpenAI provider without network call
        add_resp = client_a.post(
            "/api/v1/agent/ai-manager/providers",
            json={
                "provider_type": "openai",
                "api_key": raw_secret,
                "verify_now": False,
                "set_as_default": True,
            },
        )
        assert add_resp.status_code == 200
        prov = add_resp.json()["provider"]
        assert prov["masked_key"] == "sk-********************9x2a"
        assert raw_secret not in str(add_resp.json())

        # Verify encrypted at rest in DB
        stored_doc = creds_col.find_one({"application_id": "app-1", "shop_domain": "ayusplash.myshopify.com"})
        stored_prov = stored_doc["providers"][0]
        assert stored_prov["encrypted_api_key"] != raw_secret
        assert raw_secret not in str(stored_prov)
        assert ai_provider_service.decrypt_provider_key(stored_prov["encrypted_api_key"]) == raw_secret

        # Cross-shop isolation: shop B cannot see or delete shop A's provider
        b_list = client_b.get("/api/v1/agent/ai-manager/providers")
        assert b_list.status_code == 200
        assert b_list.json()["providers"] == []
        b_del = client_b.delete(f"/api/v1/agent/ai-manager/providers/{prov['provider_id']}")
        assert b_del.status_code == 404

        # Toggle disable & re-enable, set default, update key
        tog = client_a.post(f"/api/v1/agent/ai-manager/providers/{prov['provider_id']}/toggle", json={"enabled": False})
        assert tog.status_code == 200
        assert tog.json()["provider"]["enabled"] is False

        tog_on = client_a.post(f"/api/v1/agent/ai-manager/providers/{prov['provider_id']}/toggle", json={"enabled": True})
        assert tog_on.json()["provider"]["enabled"] is True

        # Record usage, then delete provider -> historical usage must remain
        ai_usage_service.record_ai_usage(
            application_id="app-1",
            shop_domain="ayusplash.myshopify.com",
            provider="openai",
            provider_id=prov["provider_id"],
            model="gpt-4o-mini",
            feature="Product SEO",
            request_id="req-keep-history-1",
            prompt_tokens=1000,
            completion_tokens=500,
            latency_ms=220,
            success=True,
        )
        del_resp = client_a.delete(f"/api/v1/agent/ai-manager/providers/{prov['provider_id']}")
        assert del_resp.status_code == 200

        analytics = client_a.get("/api/v1/agent/ai-manager/analytics?range=30d")
        assert analytics.status_code == 200
        assert analytics.json()["overview"]["total_requests"] == 1
        assert analytics.json()["overview"]["total_tokens"] == 1500


def test_usage_deduplication_missing_metadata_and_cost_calculation(isolated_dbs):
    _, usage_col = isolated_dbs

    # Duplicate request_id should not double-count
    ai_usage_service.record_ai_usage(
        application_id="app-1",
        shop_domain="ayusplash.myshopify.com",
        provider="gemini",
        model="gemini-2.5-flash",
        feature="Agent Chat",
        request_id="req-dup-1",
        prompt_tokens=2000,
        completion_tokens=1000,
        cached_input_tokens=500,
        latency_ms=150,
        success=True,
    )
    ai_usage_service.record_ai_usage(
        application_id="app-1",
        shop_domain="ayusplash.myshopify.com",
        provider="gemini",
        model="gemini-2.5-flash",
        feature="Agent Chat",
        request_id="req-dup-1",
        prompt_tokens=2000,
        completion_tokens=1000,
        latency_ms=150,
        success=True,
    )
    assert len(usage_col.docs) == 1

    # Missing usage & unknown model -> never fabricated
    ai_usage_service.record_ai_usage(
        application_id="app-1",
        shop_domain="ayusplash.myshopify.com",
        provider="custom",
        model="custom-unknown-model",
        feature="Collection SEO",
        request_id="req-failed-1",
        success=False,
        error_message="Connection failed with sk-secret1234567890",
        rate_limited=True,
    )
    failed_doc = usage_col.docs[1]
    assert failed_doc["usage_available"] is False
    assert failed_doc["total_tokens"] is None
    assert failed_doc["pricing_available"] is False
    assert failed_doc["total_estimated_cost"] is None
    assert "sk-secret1234567890" not in failed_doc["error_message"]

    analytics = ai_usage_service.get_universal_ai_analytics(
        application_id="app-1",
        shop_domain="ayusplash.myshopify.com",
        range_key="30d",
    )
    assert analytics["overview"]["total_requests"] == 2
    assert analytics["overview"]["input_tokens"] == 2000
    assert analytics["overview"]["output_tokens"] == 1000
    assert analytics["token_analytics"]["usage_unavailable_count"] == 1
    assert analytics["cost_analytics"]["pricing_available"] is True


def test_adapters_extract_usage_and_sanitize_errors():
    gem = extract_usage_and_model(
        "gemini",
        {
            "modelVersion": "gemini-2.5-flash",
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 80, "totalTokenCount": 200},
        },
    )
    assert gem["actual_model"] == "gemini-2.5-flash"
    assert gem["total_tokens"] == 200

    ant = extract_usage_and_model(
        "anthropic",
        {"model": "claude-3-5-sonnet-20241022", "usage": {"input_tokens": 50, "output_tokens": 25}},
    )
    assert ant["actual_model"] == "claude-3-5-sonnet-20241022"
    assert ant["total_tokens"] == 75

    unknown_cost = calculate_usage_cost(model="unlisted-model-v1", input_tokens=100, output_tokens=50)
    assert unknown_cost["pricing_available"] is False
    assert unknown_cost["total_estimated_cost"] is None

    bad_url_res = verify_provider_connection(provider_type="custom", api_key="sk-1234567890", base_url="ftp://invalid")
    assert bad_url_res["ok"] is False

    sanitized = sanitize_error_message("Error using key sk-abc123456789xyz", ["sk-abc123456789xyz"])
    assert "sk-abc123456789xyz" not in sanitized
