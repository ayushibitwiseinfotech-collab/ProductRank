"""Regression tests for ProviderManager fallback to local Ollama and short cooldown."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

import pytest

from app.agent.ai_providers.provider_config import ProviderConfig
from app.agent.ai_providers.provider_manager import ProviderManager


@pytest.fixture(autouse=True)
def _stub_ai_usage(monkeypatch):
    import app.services.ai_usage_service as ai_usage_service

    monkeypatch.setattr(ai_usage_service, "record_ai_usage", lambda *a, **kw: {})


def test_ollama_fallback_when_gemini_and_groq_in_cooldown():
    cfg = ProviderConfig(
        gemini_keys=["gem_key"],
        gemini_models=["gemini-2.5-flash"],
        groq_keys=["groq_key"],
        groq_models=["llama-3.3-70b-versatile"],
        ollama_base_url="http://localhost:11434",
        ollama_models=["qwen2.5:3b"],
        grok_keys=[],
        grok_models=[],
        cooldown_seconds=60,
        retry_delay_seconds=0.0,
        max_retries_per_request=0,
        request_timeout_seconds=10,
    )
    pm = ProviderManager(config=cfg)
    pm.health.mark_provider_unavailable("gemini", 60, scope="platform")
    pm.health.mark_provider_unavailable("groq", 60, scope="platform")

    pm.generators["ollama"] = lambda prompt, **kw: '{"ok": true}'
    res = pm.generate_text("Return JSON", json_mode=True)
    assert res == '{"ok": true}'


def test_ollama_uses_short_cooldown_on_transient_failure():
    cfg = ProviderConfig(
        gemini_keys=[],
        gemini_models=[],
        groq_keys=[],
        groq_models=[],
        ollama_base_url="http://localhost:11434",
        ollama_models=["qwen2.5:3b"],
        grok_keys=[],
        grok_models=[],
        cooldown_seconds=60,
        retry_delay_seconds=0.0,
        max_retries_per_request=0,
        request_timeout_seconds=10,
    )
    pm = ProviderManager(config=cfg)

    def _fail(*args, **kwargs):
        raise TimeoutError("transient timeout")

    pm.generators["ollama"] = _fail
    try:
        pm.generate_text("Return JSON", json_mode=True)
        assert False, "Expected ProviderGenerationError"
    except Exception:
        pass

    assert pm.health.provider_available("ollama", scope="platform") is False


def test_ollama_cooldown_expires_and_recovers(monkeypatch):
    import time
    import app.services.ai_usage_service as ai_usage_service
    from app.agent.ai_providers.provider_errors import ProviderGenerationError

    monkeypatch.setattr(ai_usage_service, "record_ai_usage", lambda *a, **kw: {})

    cfg = ProviderConfig(
        gemini_keys=[],
        gemini_models=[],
        groq_keys=[],
        groq_models=[],
        ollama_base_url="http://localhost:11434",
        ollama_models=["qwen2.5:3b"],
        grok_keys=[],
        grok_models=[],
        cooldown_seconds=5,
        retry_delay_seconds=0.0,
        max_retries_per_request=0,
        request_timeout_seconds=10,
    )
    pm = ProviderManager(config=cfg)

    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pm.health, "_clock", lambda: now[0])

    pm.generators["ollama"] = lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("down"))
    try:
        pm.generate_text("Return JSON", json_mode=True)
        assert False, "Expected ProviderGenerationError"
    except ProviderGenerationError:
        pass

    assert pm.health.provider_available("ollama", scope="platform") is False
    now[0] += 6.0
    assert pm.health.provider_available("ollama", scope="platform") is True

    pm.generators["ollama"] = lambda *a, **kw: '{"recovered": true}'
    assert pm.generate_text("Return JSON", json_mode=True) == '{"recovered": true}'
