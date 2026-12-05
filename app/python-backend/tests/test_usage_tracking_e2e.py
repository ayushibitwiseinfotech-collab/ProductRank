"""End-to-end tests for centralized AI usage tracking, Gemini metadata extraction, and failure preservation."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.agent.ai_providers.provider_config import ProviderConfig
from app.agent.ai_providers.provider_manager import ProviderManager
from app.agent.ai_providers.universal_adapters import _pick_detected_model
from app.services import ai_usage_service


class _MemCol:
    def __init__(self):
        self.docs = []

    def _match(self, doc, query):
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
            if self._match(d, query):
                return dict(d)
        return None

    def find(self, query=None):
        matched = [dict(d) for d in self.docs if self._match(d, query)]
        return _MemCursor(matched)

    def insert_one(self, doc):
        c = dict(doc)
        c.setdefault("_id", f"id_{len(self.docs) + 1}")
        self.docs.append(c)
        return SimpleNamespace(inserted_id=c["_id"])


class _MemCursor:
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
def usage_db(monkeypatch):
    col = _MemCol()
    monkeypatch.setattr(ai_usage_service, "ai_usage_collection", col)
    return col


def test_gemini_model_discovery_excludes_tts_and_embedding_models():
    picked = _pick_detected_model(
        ["gemini-2.5-flash-preview-tts", "gemini-embedding-001", "gemini-2.5-flash", "gemini-2.5-pro"],
        "gemini",
    )
    assert picked == "gemini-2.5-flash"


def test_provider_manager_extracts_gemini_metadata_and_scopes_by_store(usage_db):
    def fake_gemini(prompt, **kwargs):
        return SimpleNamespace(
            text='{"intent": "catalog_audit"}',
            model_version="gemini-2.5-flash",
            usage_metadata=SimpleNamespace(
                prompt_token_count=320,
                candidates_token_count=85,
                cached_content_token_count=40,
                total_token_count=405,
            ),
        )

    cfg = ProviderConfig(
        gemini_keys=("AIzaFakeKey123",),
        gemini_models=("gemini-2.5-flash",),
        groq_keys=(),
        groq_models=(),
        grok_keys=(),
        grok_models=(),
        ollama_base_url="http://127.0.0.1:11434",
        ollama_models=(),
        max_retries_per_request=0,
        cooldown_seconds=60,
        retry_delay_seconds=0,
    )
    pm = ProviderManager(config=cfg, generators={"gemini": fake_gemini}, discover_models=False)

    with ai_usage_service.ai_usage_scope(
        application_id="app-ayusplash",
        shop_domain="ayusplash.myshopify.com",
        conversation_id="conv-101",
        feature="Agent Chat",
        sub_feature="Catalog Audit",
    ):
        text = pm.generate_text("Audit my catalog", json_mode=True)

    assert "catalog_audit" in text
    assert len(usage_db.docs) == 1
    doc = usage_db.docs[0]
    assert doc["application_id"] == "app-ayusplash"
    assert doc["shop_domain"] == "ayusplash.myshopify.com"
    assert doc["conversation_id"] == "conv-101"
    assert doc["feature"] == "Agent Chat"
    assert doc["sub_feature"] == "Catalog Audit"
    assert doc["actual_model"] == "gemini-2.5-flash"
    assert doc["prompt_tokens"] == 320
    assert doc["completion_tokens"] == 85
    assert doc["cached_input_tokens"] == 40
    assert doc["total_tokens"] == 405
    assert doc["usage_available"] is True
    assert doc["usage_source"] == "provider_metadata"
    assert doc["pricing_available"] is True
    assert doc["total_estimated_cost"] > 0

    # Analytics for ayusplash.myshopify.com surfaces the real request, model, and Last Successful Request
    analytics = ai_usage_service.get_universal_ai_analytics(
        application_id="app-ayusplash",
        shop_domain="ayusplash.myshopify.com",
        range_key="today",
        tz_offset_minutes=-330,
    )
    assert analytics["overview"]["input_tokens"] == 320
    assert analytics["overview"]["output_tokens"] == 85
    assert analytics["overview"]["total_tokens"] == 405
    assert analytics["overview"]["total_requests"] == 1
    assert analytics["overview"]["latest_actual_model"] == "gemini-2.5-flash"
    assert analytics["overview"]["latest_successful_request_at"] is not None

    # Cross-shop isolation: another store sees 0
    other = ai_usage_service.get_universal_ai_analytics(
        application_id="app-ayusplash",
        shop_domain="other-store.myshopify.com",
        range_key="all",
    )
    assert other["overview"]["total_requests"] == 0


def test_streaming_chunks_and_missing_metadata_without_fabrication(usage_db):
    def fake_streaming_gemini(prompt, **kwargs):
        return [
            SimpleNamespace(text="Hello ", usage_metadata=None),
            SimpleNamespace(
                text="world",
                model_version="gemini-2.5-flash",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=100,
                    candidates_token_count=20,
                    cached_content_token_count=None,
                ),
            ),
        ]

    # Direct _try_combination test with streaming chunk list
    cfg = ProviderConfig(
        gemini_keys=("AIzaFakeKey123",),
        gemini_models=("gemini-2.5-flash",),
        groq_keys=(),
        groq_models=(),
        grok_keys=(),
        grok_models=(),
        ollama_base_url="http://127.0.0.1:11434",
        ollama_models=(),
        max_retries_per_request=0,
        cooldown_seconds=60,
        retry_delay_seconds=0,
    )
    pm = ProviderManager(config=cfg, generators={"gemini": fake_streaming_gemini}, discover_models=False)

    with ai_usage_service.ai_usage_scope(
        application_id="app-ayusplash",
        shop_domain="ayusplash.myshopify.com",
        feature="Product Optimization",
        sub_feature="Product Description Generation",
    ):
        res, err = pm._try_combination("gemini", "Generate description", {"api_key": "k", "model": "gemini-2.5-flash"})

    assert err is None
    assert len(usage_db.docs) == 1
    assert usage_db.docs[0]["total_tokens"] == 120

    # Missing usage metadata -> usage_available=False, never fabricated
    def fake_no_meta(prompt, **kwargs):
        return SimpleNamespace(text="Plain reply without metadata", usage_metadata=None)

    pm2 = ProviderManager(config=cfg, generators={"gemini": fake_no_meta}, discover_models=False)
    with ai_usage_service.ai_usage_scope(
        application_id="app-ayusplash",
        shop_domain="ayusplash.myshopify.com",
        feature="Product Optimization",
        sub_feature="Tag Research",
    ):
        pm2.generate_text("Generate tags")

    assert len(usage_db.docs) == 2
    no_meta_doc = usage_db.docs[1]
    assert no_meta_doc["usage_available"] is False
    assert no_meta_doc["usage_source"] == "unavailable"
    assert no_meta_doc["total_tokens"] is None
