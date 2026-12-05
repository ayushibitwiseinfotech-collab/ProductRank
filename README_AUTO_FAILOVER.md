# AI provider auto-failover upgrade

This folder is designed to be placed at `app/agent/ai_providers/` in the Shopify Commerce Readiness Agent backend.

## Provider priority

1. Gemini (configured keys and models, plus discovered generate-content models)
2. Groq Cloud (configured Groq keys/models, plus discovered active general text models)
3. Ollama (configured models plus models already installed locally)
4. xAI Grok (optional legacy fallback using the existing `GROK_*` settings)

Groq Cloud and xAI Grok are separate services. `GROQ_API_KEY` must never be used as `GROK_API_KEY`.

## Environment variables

```env
# Gemini
GEMINI_API_KEY=...
GEMINI_API_KEYS=...
GEMINI_MODEL=...
GEMINI_MODELS=...

# Groq Cloud (from https://console.groq.com/keys)
GROQ_API_KEY=...
GROQ_API_KEYS=...
GROQ_MODELS=

# Local Ollama
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODELS=

# Optional legacy xAI Grok
GROK_API_KEY=...
GROK_API_KEYS=...
GROK_MODELS=...

# Reliability tuning
AI_PROVIDER_COOLDOWN_SECONDS=60
AI_RETRY_DELAY_SECONDS=1
AI_MAX_RETRIES_PER_REQUEST=1
AI_REQUEST_TIMEOUT_SECONDS=30
AI_MODEL_DISCOVERY_TIMEOUT_SECONDS=12
```

Comma-separate multiple keys or model IDs. Keep secrets in your local `.env`; never commit or share it.

## Automatic discovery

Model discovery is best-effort and cached for five minutes. Configured models are tried first; newly discovered models are appended. Groq's model list is filtered to avoid obvious audio, moderation/guard and embedding-only model IDs. Ollama discovery only lists models already installed on the local Ollama server; it does not download models.

## Research grounding boundary

`generate_gemini_research(..., use_google_search=True)` remains Gemini-only. Groq and Ollama text generation are not Google Search-grounded and must not be represented as sourced research. If Gemini grounding is unavailable, this method reports a failure rather than silently returning an ungrounded answer.

## Limits

Failover can move to another configured provider/model when a request fails. It cannot remove account-wide or organization-wide quotas. Multiple keys do not guarantee more total quota and should only be used in accordance with each provider's terms. Retry counts and cooldowns are bounded to avoid long request stalls.

## Integration notes

`ProviderConfig.from_settings()` reads new `GROQ_API_KEY`, `GROQ_API_KEYS`, and `GROQ_MODELS` settings with `getattr` defaults, so existing settings classes that do not yet define those attributes remain import-compatible. Add the variables to your actual settings model if you want validation/type support. Preserve the existing public methods `generate_text()`, `generate_gemini_research()`, `get_provider_manager()`, and `reset_provider_manager()`.
