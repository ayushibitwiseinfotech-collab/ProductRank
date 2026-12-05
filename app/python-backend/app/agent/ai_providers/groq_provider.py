"""Groq Cloud API text generation and model discovery.

Groq is separate from xAI Grok. Uses Groq's OpenAI-compatible API.
"""

import httpx

API_BASE_URL = "https://api.groq.com/openai/v1"


def list_models(*, api_key, timeout_seconds=15):
    response = httpx.get(
        f"{API_BASE_URL}/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    payload = response.json()
    models = payload.get("data", []) if isinstance(payload, dict) else []
    discovered = []
    for item in models:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        if not model_id or item.get("active") is False:
            continue
        lowered = model_id.lower()
        # These are not general-purpose text chat models.
        if any(part in lowered for part in ("whisper", "guard", "embedding", "tts", "speech")):
            continue
        discovered.append(model_id)
    return tuple(dict.fromkeys(discovered))


class _ProviderText(str):
    def __new__(cls, text, *, usage=None, model=None):
        obj = super().__new__(cls, text)
        obj.usage = usage
        obj.model = model
        return obj


def generate(prompt, *, api_key, model, timeout_seconds=30, json_mode=False):
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    response = httpx.post(
        f"{API_BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json=payload,
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    result = response.json()
    try:
        text = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("Groq returned a malformed completion response.") from exc
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("Groq returned an empty response.")
    return _ProviderText(
        text.strip(),
        usage=result.get("usage") if isinstance(result, dict) else None,
        model=result.get("model") if isinstance(result, dict) else model,
    )
