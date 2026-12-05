"""Provider settings with backwards-compatible legacy variable support."""

from dataclasses import dataclass
import os


def _split_values(value):
    if not value:
        return ()
    return tuple(item.strip() for item in value.replace("\n", ",").split(",") if item.strip())


def _setting(settings, name, default=None):
    value = getattr(settings, name, None)
    if value is None:
        value = os.getenv(name, default)
    return value


def _combined_values(primary, legacy):
    return tuple(dict.fromkeys((*_split_values(primary), *_split_values(legacy))))


@dataclass(frozen=True)
class ProviderConfig:
    gemini_keys: tuple[str, ...]
    gemini_models: tuple[str, ...]
    ollama_base_url: str
    ollama_models: tuple[str, ...]
    grok_keys: tuple[str, ...]
    grok_models: tuple[str, ...]
    cooldown_seconds: int
    retry_delay_seconds: float
    max_retries_per_request: int
    request_timeout_seconds: float = 30
    groq_keys: tuple[str, ...] = ()
    groq_models: tuple[str, ...] = ()
    discovery_timeout_seconds: float = 12

    @classmethod
    def from_settings(cls, settings):
        return cls(
            gemini_keys=_combined_values(_setting(settings, "GEMINI_API_KEYS"), _setting(settings, "GEMINI_API_KEY")),
            gemini_models=_combined_values(_setting(settings, "GEMINI_MODEL"), _setting(settings, "GEMINI_MODELS")),
            ollama_base_url=(_setting(settings, "OLLAMA_BASE_URL", "http://localhost:11434") or "http://localhost:11434").rstrip("/"),
            ollama_models=_split_values(_setting(settings, "OLLAMA_MODELS")),
            grok_keys=_combined_values(_setting(settings, "GROK_API_KEYS"), _setting(settings, "GROK_API_KEY")),
            grok_models=_split_values(_setting(settings, "GROK_MODELS")),
            groq_keys=_combined_values(_setting(settings, "GROQ_API_KEYS"), _setting(settings, "GROQ_API_KEY")),
            groq_models=_combined_values( _setting(settings, "GROQ_MODELS"),_setting(settings, "GROQ_MODEL"),),
            cooldown_seconds=min(3600, max(0, _setting(settings, "AI_PROVIDER_COOLDOWN_SECONDS", 60))),
            retry_delay_seconds=min(30, max(0, _setting(settings, "AI_RETRY_DELAY_SECONDS", 1))),
            max_retries_per_request=min(3, max(0, _setting(settings, "AI_MAX_RETRIES_PER_REQUEST", 1))),
            request_timeout_seconds=max(1, int(_setting(settings, "AI_REQUEST_TIMEOUT_SECONDS", 30))),
            discovery_timeout_seconds=max(1, _setting(settings, "AI_MODEL_DISCOVERY_TIMEOUT_SECONDS", 12)),
        )
