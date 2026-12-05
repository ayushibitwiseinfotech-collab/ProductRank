
import pytest

from app.agent.ai_providers.provider_manager import ProviderManager
from app.agent.ai_providers.provider_config import ProviderConfig


@pytest.fixture(autouse=True)
def _stub_ai_usage(monkeypatch):
    import app.services.ai_usage_service as ai_usage_service

    monkeypatch.setattr(ai_usage_service, "record_ai_usage", lambda *a, **kw: {})


def create_config():
    return ProviderConfig(
        gemini_keys=("gemini-key",),
        gemini_models=("gemini-model",),
        groq_keys=("groq-key",),
        groq_models=("groq-model",),
        ollama_base_url="http://localhost:11434",
        ollama_models=("qwen2.5:3b",),
        grok_keys=("grok-key",),
        grok_models=("grok-model",),
        cooldown_seconds=60,
        retry_delay_seconds=0,
        max_retries_per_request=0,
        request_timeout_seconds=5,
        discovery_timeout_seconds=2,
    )


def test_gemini_failure_uses_groq():
    calls = []

    def gemini(prompt, **kwargs):
        calls.append("gemini")
        raise RuntimeError("quota exceeded")

    def groq(prompt, **kwargs):
        calls.append("groq")
        return "GROQ_SUCCESS"

    manager = ProviderManager(
        config=create_config(),
        generators={
            "gemini": gemini,
            "groq": groq,
            "ollama": lambda *a, **k: "OLLAMA_SUCCESS",
            "grok": lambda *a, **k: "GROK_SUCCESS",
        },
        discover_models=False,
        sleep=lambda _: None,
    )

    result = manager.generate_text("Test failover")

    assert result == "GROQ_SUCCESS"
    assert calls == ["gemini", "groq"]


def test_gemini_and_groq_failure_uses_ollama():
    calls = []

    def gemini(prompt, **kwargs):
        calls.append("gemini")
        raise RuntimeError("quota exceeded")

    def groq(prompt, **kwargs):
        calls.append("groq")
        raise RuntimeError("temporarily unavailable")

    def ollama(prompt, **kwargs):
        calls.append("ollama")
        return "OLLAMA_SUCCESS"

    manager = ProviderManager(
        config=create_config(),
        generators={
            "gemini": gemini,
            "groq": groq,
            "ollama": ollama,
            "grok": lambda *a, **k: "GROK_SUCCESS",
        },
        discover_models=False,
        sleep=lambda _: None,
    )

    result = manager.generate_text("Test failover")

    assert result == "OLLAMA_SUCCESS"
    assert calls == ["gemini", "groq", "ollama"]


def test_all_provider_failures_return_clear_error():
    def fail(prompt, **kwargs):
        raise RuntimeError("temporarily unavailable")

    manager = ProviderManager(
        config=create_config(),
        generators={
            "gemini": fail,
            "groq": fail,
            "ollama": fail,
            "grok": fail,
        },
        discover_models=False,
        sleep=lambda _: None,
    )

    try:
        manager.generate_text("Test all failures")
        assert False, "Expected ProviderGenerationError"
    except Exception as error:
        assert "AI generation failed" in str(error)


if __name__ == "__main__":
    test_gemini_failure_uses_groq()
    print("[PASS] Gemini -> Groq")

    test_gemini_and_groq_failure_uses_ollama()
    print("[PASS] Gemini -> Groq -> Ollama")

    test_all_provider_failures_return_clear_error()
    print("[PASS] All-provider failure handling")

    print("\nAll automatic failover tests passed.")
#cms:::python -m tests.test_07_automatic_ai_failover