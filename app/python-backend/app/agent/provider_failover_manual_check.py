"""Offline regression tests for the provider manager (no live API keys required)."""
import sys, types, unittest
from pathlib import Path

ROOT = Path(__file__).parent
for name in ("app", "app.agent", "app.agent.ai_providers", "app.core"):
    module = types.ModuleType(name)
    module.__path__ = [str(ROOT / "ai_providers")] if name == "app.agent.ai_providers" else []
    sys.modules[name] = module
# Provider SDKs are not needed by these mocked-manager tests.
google_module = types.ModuleType("google")
genai_module = types.ModuleType("google.genai")
genai_module.Client = object
types_module = types.ModuleType("google.genai.types")
genai_module.types = types_module
google_module.genai = genai_module
sys.modules.setdefault("google", google_module)
sys.modules["google.genai"] = genai_module
sys.modules["google.genai.types"] = types_module

config_module = types.ModuleType("app.core.config")
config_module.settings = types.SimpleNamespace()
sys.modules["app.core.config"] = config_module

from app.agent.ai_providers.provider_config import ProviderConfig
from app.agent.ai_providers.provider_manager import ProviderManager, PROVIDER_ORDER
from app.agent.ai_providers.provider_errors import classify_provider_error


def config(**overrides):
    values = dict(
        gemini_keys=("g-key",), gemini_models=("gemini-config",),
        ollama_base_url="http://localhost:11434", ollama_models=("local-model",),
        grok_keys=(), grok_models=(), groq_keys=("q-key",), groq_models=("groq-config",),
        cooldown_seconds=0, retry_delay_seconds=0, max_retries_per_request=0,
        request_timeout_seconds=1, discovery_timeout_seconds=1,
    )
    values.update(overrides)
    return ProviderConfig(**values)


class AutoFailoverTests(unittest.TestCase):
    def test_priority_is_gemini_groq_ollama_then_legacy_xai(self):
        self.assertEqual(PROVIDER_ORDER, ("gemini", "groq", "ollama", "grok"))

    def test_falls_back_from_gemini_to_groq(self):
        calls = []
        def gemini(prompt, **kwargs):
            calls.append("gemini")
            raise RuntimeError("quota exceeded")
        def groq(prompt, **kwargs):
            calls.append("groq")
            return "Groq fallback worked"
        manager = ProviderManager(config(), generators={"gemini": gemini, "groq": groq}, discover_models=False)
        self.assertEqual(manager.generate_text("test"), "Groq fallback worked")
        self.assertEqual(calls, ["gemini", "groq"])

    def test_rotates_to_next_groq_model_after_model_error(self):
        cfg = config(gemini_keys=(), gemini_models=(), groq_models=("bad-model", "good-model"), ollama_models=())
        calls = []
        def groq(prompt, **kwargs):
            calls.append(kwargs["model"])
            if kwargs["model"] == "bad-model":
                raise RuntimeError("model not found")
            return "ok"
        manager = ProviderManager(cfg, generators={"groq": groq}, discover_models=False)
        self.assertEqual(manager.generate_text("test"), "ok")
        self.assertEqual(calls, ["bad-model", "good-model"])

    def test_grounded_research_never_falls_back_to_groq(self):
        calls = []
        def gemini(prompt, **kwargs):
            calls.append(("gemini", kwargs.get("use_google_search")))
            raise RuntimeError("quota exceeded")
        def groq(prompt, **kwargs):
            calls.append(("groq", None))
            return "not grounded"
        manager = ProviderManager(config(ollama_models=()), generators={"gemini": gemini, "groq": groq}, discover_models=False)
        with self.assertRaises(Exception):
            manager.generate_gemini_research("research", use_google_search=True)
        self.assertEqual(calls, [("gemini", True)])

    def test_error_classification(self):
        class Response: status_code = 429
        class HttpError(Exception): response = Response()
        self.assertEqual(classify_provider_error(HttpError("rate limit")).category, "quota")
        self.assertEqual(classify_provider_error(RuntimeError("invalid api key")).category, "invalid_key")
        self.assertEqual(classify_provider_error(RuntimeError("model not found")).category, "model_not_found")


if __name__ == "__main__":
    unittest.main(verbosity=2)
