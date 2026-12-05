"""Official xAI Chat Completions API integration."""

import httpx


API_URL = "https://api.x.ai/v1/chat/completions"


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
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    response = httpx.post(
        API_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json=payload,
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    result = response.json()
    try:
        text = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("xAI returned a malformed completion response.") from exc
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("xAI returned an empty response.")
    return _ProviderText(
        text.strip(),
        usage=result.get("usage") if isinstance(result, dict) else None,
        model=result.get("model") if isinstance(result, dict) else model,
    )
