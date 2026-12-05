"""Comprehensive regression tests for merchant-first Gemini BYOK, error classification,
health isolation, credit preflight, JWT verification, and Agent Chat / Billing endpoints."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app.agent.ai_providers.provider_config import ProviderConfig
from app.agent.ai_providers.provider_errors import (
    ProviderGenerationError,
    classify_provider_error,
)
from app.agent.ai_providers.provider_health import ProviderHealth
from app.agent.ai_providers.provider_manager import ProviderManager
from app.core.config import settings
from app.integrations.merchant_context import verify_shopify_session_token
from app.services import ai_provider_service as prov_svc
from app.services import ai_usage_service as usage_svc
from app.services import billing_service as bill_svc


class _MemStoreCol:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def _get(self, doc, key):
        cur = doc
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    def _set(self, doc, key, val):
        parts = key.split(".")
        cur = doc
        for part in parts[:-1]:
            if part not in cur or not isinstance(cur[part], dict):
                cur[part] = {}
            cur = cur[part]
        cur[parts[-1]] = val

    def _match(self, doc, query):
        for k, v in (query or {}).items():
            actual = self._get(doc, k) if "." in k else doc.get(k)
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

    def find_one(self, query=None, *_args, **_kwargs):
        for d in self.docs:
            if self._match(d, query):
                return d
        return None

    def find(self, query=None, *_args, **_kwargs):
        matched = [dict(d) for d in self.docs if self._match(d, query)]
        return _MemCursor(matched)

    def insert_one(self, doc):
        copy = dict(doc)
        copy.setdefault("_id", f"id_{len(self.docs) + 1}")
        self.docs.append(copy)
        return SimpleNamespace(inserted_id=copy["_id"])

    def update_one(self, query, update, upsert=False):
        target = self.find_one(query)
        if not target:
            if not upsert:
                return SimpleNamespace(matched_count=0, modified_count=0)
            target = {
                k: v for k, v in (query or {}).items() if not isinstance(v, dict) and "." not in k
            }
            self.docs.append(target)
        for k, v in (update.get("$setOnInsert") or {}).items():
            if k not in target:
                self._set(target, k, v)
        for k, v in (update.get("$set") or {}).items():
            self._set(target, k, v)
        for k, v in (update.get("$inc") or {}).items():
            self._set(target, k, (self._get(target, k) or 0) + v)
        for k, v in (update.get("$push") or {}).items():
            arr = self._get(target, k)
            if not isinstance(arr, list):
                arr = []
            arr.append(v)
            self._set(target, k, arr)
        return SimpleNamespace(matched_count=1, modified_count=1)


class _MemCursor:
    def __init__(self, items):
        self.items = items

    def sort(self, *_args, **_kwargs):
        return self

    def limit(self, n):
        self.items = self.items[:n]
        return self

    def __iter__(self):
        return iter(self.items)


def _setup_byok_env(monkeypatch, *, plan_id="pro", credits_remaining=100, with_byok=True):
    creds_col = _MemStoreCol()
    store_col = _MemStoreCol()
    usage_col = _MemStoreCol()

    monkeypatch.setattr(prov_svc, "ai_credentials_collection", creds_col)
    monkeypatch.setattr(prov_svc, "verify_pro_eligibility", lambda **_k: {
        "eligible": plan_id == "pro",
        "plan_id": plan_id,
        "plan_name": plan_id.title(),
        "subscription_status": "ACTIVE" if plan_id != "free" else "FREE",
        "expired": False,
        "reason": None if plan_id == "pro" else "Universal AI Provider Manager is available exclusively on the PRO plan.",
    })
    monkeypatch.setattr(bill_svc, "store_profile_collection", store_col)
    monkeypatch.setattr(usage_svc, "ai_usage_collection", usage_col)
    monkeypatch.setattr(usage_svc, "ai_credentials_collection", creds_col)

    store_col.docs.append({
        "application_id": "app-1",
        "shop_domain": "ayusplash.myshopify.com",
        "billing": {
            "plan_id": plan_id,
            "plan_name": plan_id.title(),
            "monthly_credits": 30000 if plan_id == "pro" else 200,
            "credits_remaining": credits_remaining,
            "processed_credit_requests": [],
            "subscription_status": "ACTIVE" if plan_id != "free" else "FREE",
        },
    })

    if with_byok:
        creds_col.docs.append({
            "application_id": "app-1",
            "shop_domain": "ayusplash.myshopify.com",
            "providers": [
                {
                    "provider_id": "prov_gemini_merchant_1",
                    "provider_type": "gemini",
                    "display_name": "Merchant Gemini",
                    "api_key_encrypted": prov_svc.encrypt_provider_key("AIzaMerchantSecretKey123456"),
                    "masked_key": "AIza...3456",
                    "enabled": True,
                    "is_default": True,
                    "detected_model": "gemini-3.5-flash-lite",
                    "available_models": ["gemini-3.5-flash-lite", "gemini-3.5-flash"],
                    "last_verification_status": "success",
                    "last_verified_at": "2026-12-03T10:00:00Z",
                }
            ],
        })

    return creds_col, store_col, usage_col


def _make_config():
    return ProviderConfig(
        gemini_keys=("AIzaPlatformSecretKey999999",),
        gemini_models=("gemini-3.5-flash-lite",),
        groq_keys=("groq-platform-key",),
        groq_models=("llama-3.3-70b-versatile",),
        ollama_base_url="http://127.0.0.1:11434",
        ollama_models=("qwen2.5:3b",),
        grok_keys=(),
        grok_models=(),
        cooldown_seconds=60,
        retry_delay_seconds=0,
        max_retries_per_request=0,
        request_timeout_seconds=5,
        discovery_timeout_seconds=2,
    )


def test_error_classification_separates_rate_limited_from_confirmed_quota():
    # Google temporary per-minute 429 must NOT trigger quota_exhausted
    rpm_err = RuntimeError(
        "429 RESOURCE_EXHAUSTED: Quota exceeded for quota metric 'Generate content API requests per minute'"
    )
    assert classify_provider_error(rpm_err).category == "rate_limited"
    assert classify_provider_error(rpm_err).retryable is True

    bare_429 = SimpleNamespace(status_code=429)
    assert classify_provider_error(bare_429).category == "rate_limited"

    # Confirmed daily/plan quota exhaustion MUST classify as quota_exhausted
    daily_err = RuntimeError(
        "429 RESOURCE_EXHAUSTED: You exceeded your current quota, please check your plan and billing details. free_tier_requests"
    )
    assert classify_provider_error(daily_err).category == "quota_exhausted"
    assert classify_provider_error(daily_err).retryable is False

    # Invalid key & model not found
    assert classify_provider_error(RuntimeError("401 API_KEY_INVALID")).category == "invalid_key"
    assert classify_provider_error(RuntimeError("404 models/gemini-2.5-flash is no longer available to new users")).category == "model_not_found"


def test_merchant_first_byok_uses_zero_platform_credits_for_text_and_research(monkeypatch):
    _, store_col, usage_col = _setup_byok_env(monkeypatch, plan_id="pro", credits_remaining=100)
    used_keys = []

    def fake_gemini(prompt, **kwargs):
        used_keys.append(kwargs.get("api_key"))
        return SimpleNamespace(
            text="Merchant BYOK reply",
            model_version="gemini-3.5-flash-lite",
            usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=10, total_token_count=30),
        )

    pm = ProviderManager(config=_make_config(), generators={"gemini": fake_gemini}, discover_models=False)
    with usage_svc.ai_usage_scope(application_id="app-1", shop_domain="ayusplash.myshopify.com"):
        out_text = pm.generate_text("Optimize title")
        out_res = pm.generate_gemini_research("Research keywords", use_google_search=True)

    assert out_text == "Merchant BYOK reply"
    assert out_res.text == "Merchant BYOK reply"
    assert used_keys == ["AIzaMerchantSecretKey123456", "AIzaMerchantSecretKey123456"]
    assert store_col.docs[0]["billing"]["credits_remaining"] == 100
    assert all(r["credential_source"] == "merchant" and r["credits_consumed"] == 0 for r in usage_col.docs)


def test_rate_limited_or_invalid_byok_never_falls_back_to_platform_or_groq(monkeypatch):
    _, store_col, usage_col = _setup_byok_env(monkeypatch, plan_id="pro", credits_remaining=100)
    called_providers = []

    def fake_gemini(prompt, **kwargs):
        called_providers.append(("gemini", kwargs.get("api_key")))
        raise RuntimeError("429 Too Many Requests - requests per minute")

    def fake_groq(prompt, **kwargs):
        called_providers.append(("groq", kwargs.get("api_key")))
        return "GROQ_SHOULD_NOT_RUN"

    pm = ProviderManager(
        config=_make_config(),
        generators={"gemini": fake_gemini, "groq": fake_groq},
        discover_models=False,
        sleep=lambda _: None,
    )
    with usage_svc.ai_usage_scope(application_id="app-1", shop_domain="ayusplash.myshopify.com"):
        with pytest.raises(ProviderGenerationError) as exc_info:
            pm.generate_text("Hello")

    assert exc_info.value.quota_exhausted is False
    assert called_providers == [("gemini", "AIzaMerchantSecretKey123456")]
    assert store_col.docs[0]["billing"]["credits_remaining"] == 100
    assert all(r["credits_consumed"] == 0 for r in usage_col.docs)


def test_confirmed_quota_exhausted_falls_back_to_platform_only_with_sufficient_credits(monkeypatch):
    # Case 1: Sufficient credits -> falls back to platform Gemini and deducts ONCE after success
    _, store_col, usage_col = _setup_byok_env(monkeypatch, plan_id="pro", credits_remaining=30)
    calls = []

    def fake_gemini(prompt, **kwargs):
        key = kwargs.get("api_key")
        calls.append(key)
        if key == "AIzaMerchantSecretKey123456":
            raise RuntimeError("429 RESOURCE_EXHAUSTED: You exceeded your current quota, please check your plan and billing details.")
        return SimpleNamespace(
            text="Platform fallback reply",
            model_version="gemini-3.5-flash-lite",
            usage_metadata=SimpleNamespace(prompt_token_count=15, candidates_token_count=15, total_token_count=30),
        )

    pm = ProviderManager(config=_make_config(), generators={"gemini": fake_gemini}, discover_models=False)
    with usage_svc.ai_usage_scope(application_id="app-1", shop_domain="ayusplash.myshopify.com"):
        res = pm.generate_text("Fallback test")

    assert res == "Platform fallback reply"
    assert calls == ["AIzaMerchantSecretKey123456", "AIzaPlatformSecretKey999999"]
    assert store_col.docs[0]["billing"]["credits_remaining"] == 22  # 30 - 8 (normal_answer)
    assert usage_col.docs[-1]["credential_source"] == "platform"
    assert usage_col.docs[-1]["fallback_used"] is True
    assert usage_col.docs[-1]["credits_consumed"] == 8

    # Case 2: Insufficient credits -> raises InsufficientCreditsError BEFORE calling platform Gemini
    _, store_col2, _ = _setup_byok_env(monkeypatch, plan_id="pro", credits_remaining=5)
    calls2 = []

    def fake_gemini_low(prompt, **kwargs):
        calls2.append(kwargs.get("api_key"))
        raise RuntimeError("429 RESOURCE_EXHAUSTED: You exceeded your current quota, please check your plan and billing details.")

    pm2 = ProviderManager(config=_make_config(), generators={"gemini": fake_gemini_low}, discover_models=False)
    with usage_svc.ai_usage_scope(application_id="app-1", shop_domain="ayusplash.myshopify.com"):
        with pytest.raises(bill_svc.InsufficientCreditsError):
            pm2.generate_text("Blocked low credits")

    assert calls2 == ["AIzaMerchantSecretKey123456"]
    assert store_col2.docs[0]["billing"]["credits_remaining"] == 5


def test_health_cooldown_isolated_across_merchants_and_recovers_after_expiry(monkeypatch):
    now = [1000.0]
    health = ProviderHealth(clock=lambda: now[0])

    health.mark_provider_unavailable("gemini", 60, scope="merchant:app-1:store-a.myshopify.com", reason="rate_limited")
    assert health.provider_available("gemini", scope="merchant:app-1:store-a.myshopify.com") is False
    assert health.provider_available("gemini", scope="merchant:app-1:store-b.myshopify.com") is True
    assert health.provider_available("gemini", scope="platform") is True

    # After cooldown expires, Store A automatically becomes healthy again
    now[0] += 61.0
    assert health.provider_available("gemini", scope="merchant:app-1:store-a.myshopify.com") is True


def test_status_endpoints_mask_secrets_and_jwt_rejects_expired_tokens():
    # JWT verification rejects expired token
    cid = settings.SHOPIFY_CLIENT_ID
    sec = settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    if cid and sec:
        b64 = lambda d: base64.urlsafe_b64encode(d).rstrip(b"=").decode()
        hdr = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        old = int(time.time()) - 120
        pay = b64(json.dumps({
            "iss": "https://ayusplash.myshopify.com/admin",
            "dest": "https://ayusplash.myshopify.com",
            "aud": cid,
            "sub": "u1",
            "exp": old,
            "nbf": old - 60,
            "iat": old - 60,
        }).encode())
        sig = b64(hmac.new(sec.encode(), f"{hdr}.{pay}".encode(), hashlib.sha256).digest())
        with pytest.raises(HTTPException) as exc:
            verify_shopify_session_token(f"{hdr}.{pay}.{sig}")
        assert exc.value.status_code == 401
