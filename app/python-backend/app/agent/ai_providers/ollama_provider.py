"""Local Ollama text generation and installed-model discovery."""

import httpx


def list_models(*, base_url, timeout_seconds=10):
    response = httpx.get(f"{base_url}/api/tags", timeout=timeout_seconds)
    response.raise_for_status()
    payload = response.json()
    models = payload.get("models", []) if isinstance(payload, dict) else []
    return tuple(
        dict.fromkeys(
            item.get("name") or item.get("model")
            for item in models
            if isinstance(item, dict) and (item.get("name") or item.get("model"))
        )
    )


class _ProviderText(str):
    def __new__(cls, text, *, usage=None, model=None):
        obj = super().__new__(cls, text)
        obj.usage = usage
        obj.model = model
        return obj


def generate(prompt, *, base_url, model, timeout_seconds=30, json_mode=False):
    payload = {"model": model, "prompt": prompt, "stream": False}
    if json_mode:
        payload["format"] = "json"
    response = httpx.post(
        f"{base_url}/api/generate",
        json=payload,
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    result = response.json()
    if isinstance(result, dict) and result.get("error"):
        raise RuntimeError(str(result["error"]))
    text = result.get("response") if isinstance(result, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("Ollama returned an empty response.")
    ollama_usage = (
        {
            "prompt_tokens": result.get("prompt_eval_count"),
            "completion_tokens": result.get("eval_count"),
        }
        if isinstance(result, dict) and (result.get("prompt_eval_count") is not None or result.get("eval_count") is not None)
        else None
    )
    return _ProviderText(
        text.strip(),
        usage=ollama_usage,
        model=result.get("model") if isinstance(result, dict) else model,
    )
