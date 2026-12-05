"""Universal AI Provider Adapters, Model Detection, and Transparent Pricing.

Provides a provider-independent interface for:
- Google Gemini
- OpenAI
- Anthropic Claude
- OpenRouter
- Groq
- Mistral AI
- Custom OpenAI-compatible API endpoints

All operations remain backend-controlled, never log or return API keys,
and never fabricate model names, token counts, or provider balances.
"""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlparse

import httpx

SUPPORTED_PROVIDERS: dict[str, dict[str, Any]] = {
    "gemini": {
        "provider_type": "gemini",
        "display_name": "Google Gemini",
        "requires_base_url": False,
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta",
        "supports_balance_check": False,
    },
    "openai": {
        "provider_type": "openai",
        "display_name": "OpenAI",
        "requires_base_url": False,
        "default_base_url": "https://api.openai.com/v1",
        "supports_balance_check": False,
    },
    "anthropic": {
        "provider_type": "anthropic",
        "display_name": "Anthropic Claude",
        "requires_base_url": False,
        "default_base_url": "https://api.anthropic.com/v1",
        "supports_balance_check": False,
    },
    "openrouter": {
        "provider_type": "openrouter",
        "display_name": "OpenRouter",
        "requires_base_url": False,
        "default_base_url": "https://openrouter.ai/api/v1",
        "supports_balance_check": True,
    },
    "groq": {
        "provider_type": "groq",
        "display_name": "Groq",
        "requires_base_url": False,
        "default_base_url": "https://api.groq.com/openai/v1",
        "supports_balance_check": False,
    },
    "mistral": {
        "provider_type": "mistral",
        "display_name": "Mistral AI",
        "requires_base_url": False,
        "default_base_url": "https://api.mistral.ai/v1",
        "supports_balance_check": False,
    },
    "custom": {
        "provider_type": "custom",
        "display_name": "Custom OpenAI-Compatible Provider",
        "requires_base_url": True,
        "default_base_url": "",
        "supports_balance_check": False,
    },
}

# Verified public pricing metadata (USD per 1M tokens) with effective dates.
# If a model is not matched here, pricing_available is marked False rather than fabricated.
MODEL_PRICING_CATALOG: list[dict[str, Any]] = [
    {
        "pattern": r"^gemini-2\.5-flash",
        "input_per_1m": 0.15,
        "output_per_1m": 0.60,
        "cached_input_per_1m": 0.0375,
        "effective_date": "2025-04-01",
    },
    {
        "pattern": r"^gemini-2\.5-pro",
        "input_per_1m": 1.25,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 0.31,
        "effective_date": "2025-04-01",
    },
    {
        "pattern": r"^gemini-2\.0-flash",
        "input_per_1m": 0.10,
        "output_per_1m": 0.40,
        "cached_input_per_1m": 0.025,
        "effective_date": "2025-02-01",
    },
    {
        "pattern": r"^gpt-4o-mini",
        "input_per_1m": 0.15,
        "output_per_1m": 0.60,
        "cached_input_per_1m": 0.075,
        "effective_date": "2024-07-18",
    },
    {
        "pattern": r"^gpt-4o",
        "input_per_1m": 2.50,
        "output_per_1m": 10.00,
        "cached_input_per_1m": 1.25,
        "effective_date": "2024-08-06",
    },
    {
        "pattern": r"^gpt-4\.1-mini",
        "input_per_1m": 0.40,
        "output_per_1m": 1.60,
        "cached_input_per_1m": 0.10,
        "effective_date": "2025-04-14",
    },
    {
        "pattern": r"^claude-3-5-haiku|^claude-3\.5-haiku",
        "input_per_1m": 0.80,
        "output_per_1m": 4.00,
        "cached_input_per_1m": 0.08,
        "effective_date": "2024-11-01",
    },
    {
        "pattern": r"^claude-3-5-sonnet|^claude-3-7-sonnet|^claude-sonnet-4",
        "input_per_1m": 3.00,
        "output_per_1m": 15.00,
        "cached_input_per_1m": 0.30,
        "effective_date": "2025-02-24",
    },
    {
        "pattern": r"^llama-3\.3-70b",
        "input_per_1m": 0.59,
        "output_per_1m": 0.79,
        "cached_input_per_1m": None,
        "effective_date": "2024-12-06",
    },
    {
        "pattern": r"^llama-3\.1-8b",
        "input_per_1m": 0.05,
        "output_per_1m": 0.08,
        "cached_input_per_1m": None,
        "effective_date": "2024-08-01",
    },
    {
        "pattern": r"^mistral-small",
        "input_per_1m": 0.10,
        "output_per_1m": 0.30,
        "cached_input_per_1m": None,
        "effective_date": "2025-01-30",
    },
    {
        "pattern": r"^mistral-large",
        "input_per_1m": 2.00,
        "output_per_1m": 6.00,
        "cached_input_per_1m": None,
        "effective_date": "2024-11-18",
    },
]


def sanitize_error_message(message: str | None, secrets: list[str] | None = None) -> str:
    """Strip any API key substrings or bearer tokens from error messages."""
    text = str(message or "").strip()
    if not text:
        return "Provider connection failed."
    for secret in secrets or []:
        if secret and len(secret) >= 6:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(sk-[A-Za-z0-9_\-]{6,}|AIza[A-Za-z0-9_\-]{6,}|gsk_[A-Za-z0-9_\-]{6,})", "[REDACTED]", text)
    return text[:300]


def validate_custom_base_url(base_url: str | None) -> str:
    """Validate and normalize a custom OpenAI-compatible base URL."""
    raw = str(base_url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("Custom provider base URL must be a valid http:// or https:// URL.")
    return raw


def lookup_model_pricing(model: str | None) -> dict[str, Any] | None:
    """Find verified pricing metadata for a model identifier, or None if unavailable."""
    if not model or not isinstance(model, str):
        return None
    normalized = model.strip().lower().split("/")[-1]
    for entry in MODEL_PRICING_CATALOG:
        if re.search(entry["pattern"], normalized):
            return entry
    return None


def calculate_usage_cost(
    *,
    model: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None = None,
) -> dict[str, Any]:
    """Compute estimated token costs only when both usage and pricing metadata exist."""
    pricing = lookup_model_pricing(model)
    if not pricing or (input_tokens is None and output_tokens is None):
        return {
            "pricing_available": False,
            "input_cost": None,
            "output_cost": None,
            "cached_cost": None,
            "total_estimated_cost": None,
            "effective_date": pricing["effective_date"] if pricing else None,
            "currency": "USD",
        }

    in_tok = max(0, int(input_tokens or 0))
    out_tok = max(0, int(output_tokens or 0))
    cached_tok = max(0, int(cached_input_tokens or 0))
    billable_in = max(0, in_tok - cached_tok) if cached_tok and pricing.get("cached_input_per_1m") is not None else in_tok

    in_cost = (billable_in / 1_000_000.0) * pricing["input_per_1m"]
    out_cost = (out_tok / 1_000_000.0) * pricing["output_per_1m"]
    cached_cost = (
        (cached_tok / 1_000_000.0) * pricing["cached_input_per_1m"]
        if cached_tok and pricing.get("cached_input_per_1m") is not None
        else None
    )
    total_cost = in_cost + out_cost + (cached_cost or 0.0)

    return {
        "pricing_available": True,
        "input_cost": round(in_cost, 6),
        "output_cost": round(out_cost, 6),
        "cached_cost": round(cached_cost, 6) if cached_cost is not None else None,
        "total_estimated_cost": round(total_cost, 6),
        "effective_date": pricing["effective_date"],
        "currency": "USD",
    }


def extract_usage_and_model(provider_type: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    """Extract actual model and token usage from provider API response metadata."""
    data = payload or {}
    p = str(provider_type or "").lower()

    if p == "gemini":
        model = data.get("modelVersion") or data.get("model")
        meta = data.get("usageMetadata") or {}
        in_tok = meta.get("promptTokenCount")
        out_tok = meta.get("candidatesTokenCount")
        cached_tok = meta.get("cachedContentTokenCount")
        tot_tok = meta.get("totalTokenCount")
        if tot_tok is None and in_tok is not None and out_tok is not None:
            tot_tok = int(in_tok) + int(out_tok)
    elif p == "anthropic":
        model = data.get("model")
        usage = data.get("usage") or {}
        in_tok = usage.get("input_tokens")
        out_tok = usage.get("output_tokens")
        cached_tok = usage.get("cache_read_input_tokens")
        tot_tok = (int(in_tok) + int(out_tok)) if (in_tok is not None and out_tok is not None) else None
    else:
        # OpenAI, OpenRouter, Groq, Mistral, Custom OpenAI-compatible
        model = data.get("model")
        usage = data.get("usage") or {}
        in_tok = usage.get("prompt_tokens", usage.get("input_tokens"))
        out_tok = usage.get("completion_tokens", usage.get("output_tokens"))
        details = usage.get("prompt_tokens_details") or {}
        cached_tok = details.get("cached_tokens")
        tot_tok = usage.get("total_tokens")
        if tot_tok is None and in_tok is not None and out_tok is not None:
            tot_tok = int(in_tok) + int(out_tok)

    usage_available = in_tok is not None or out_tok is not None or tot_tok is not None
    return {
        "actual_model": str(model).strip() if model else None,
        "input_tokens": int(in_tok) if in_tok is not None else None,
        "output_tokens": int(out_tok) if out_tok is not None else None,
        "cached_input_tokens": int(cached_tok) if cached_tok is not None else None,
        "total_tokens": int(tot_tok) if tot_tok is not None else None,
        "usage_available": usage_available,
    }


def _pick_detected_model(models: list[str], provider_type: str) -> str | None:
    if not models:
        return None
    if provider_type == "gemini":
        text_models = [
            m for m in models
            if not any(part in m.lower() for part in ("tts", "embedding", "imagen", "veo", "aqa", "robotics", "computer-use"))
        ]
        candidates = text_models or models
        for preferred in (
            "gemini-3.5-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.8-flash",
            "gemini-2.5-flash",
            "gemini-3.8-flash",
            "gemini-2.0-flash",
        ):
            for m in candidates:
                if m.lower() == preferred:
                    return m
        for m in candidates:
            if "flash" in m.lower() and "gemini" in m.lower():
                return m
        return candidates[0]
    if provider_type == "openai":
        for m in models:
            if m.startswith("gpt-4o-mini") or m.startswith("gpt-4o"):
                return m
    if provider_type == "anthropic":
        for m in models:
            if "claude" in m.lower():
                return m
    return models[0]


def verify_provider_connection(
    *,
    provider_type: str,
    api_key: str,
    base_url: str | None = None,
    timeout_seconds: float = 12.0,
) -> dict[str, Any]:
    """Perform a read-only provider verification and model discovery call.

    Never mutates Shopify or external state and never exposes the API key.
    """
    p_type = str(provider_type or "").strip().lower()
    if p_type not in SUPPORTED_PROVIDERS:
        return {
            "ok": False,
            "detected_model": None,
            "available_models": [],
            "provider_balance": None,
            "rate_limited": False,
            "latency_ms": 0,
            "error": f"Unsupported provider type: {p_type}",
        }

    key = str(api_key or "").strip()
    if not key:
        return {
            "ok": False,
            "detected_model": None,
            "available_models": [],
            "provider_balance": None,
            "rate_limited": False,
            "latency_ms": 0,
            "error": "API key is required.",
        }

    meta = SUPPORTED_PROVIDERS[p_type]
    try:
        resolved_base = (
            validate_custom_base_url(base_url) if p_type == "custom" else meta["default_base_url"]
        )
    except ValueError as exc:
        return {
            "ok": False,
            "detected_model": None,
            "available_models": [],
            "provider_balance": None,
            "rate_limited": False,
            "latency_ms": 0,
            "error": str(exc),
        }

    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            if p_type == "gemini":
                resp = client.get(
                    f"{resolved_base}/models",
                    headers={"x-goog-api-key": key},
                )
            elif p_type == "anthropic":
                resp = client.get(
                    f"{resolved_base}/models",
                    headers={
                        "x-api-key": key,
                        "anthropic-version": "2023-06-01",
                    },
                )
            else:
                resp = client.get(
                    f"{resolved_base}/models",
                    headers={"Authorization": f"Bearer {key}"},
                )

            latency_ms = int((time.perf_counter() - started) * 1000)

            if resp.status_code == 429:
                return {
                    "ok": False,
                    "detected_model": None,
                    "available_models": [],
                    "provider_balance": None,
                    "rate_limited": True,
                    "latency_ms": latency_ms,
                    "error": "Provider rate limit reached during verification (HTTP 429).",
                }

            if resp.status_code in {401, 403}:
                return {
                    "ok": False,
                    "detected_model": None,
                    "available_models": [],
                    "provider_balance": None,
                    "rate_limited": False,
                    "latency_ms": latency_ms,
                    "error": f"Authentication rejected by {meta['display_name']} (HTTP {resp.status_code}).",
                }

            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "detected_model": None,
                    "available_models": [],
                    "provider_balance": None,
                    "rate_limited": False,
                    "latency_ms": latency_ms,
                    "error": sanitize_error_message(
                        f"{meta['display_name']} returned HTTP {resp.status_code}.",
                        [key],
                    ),
                }

            body = resp.json() if resp.content else {}
            models: list[str] = []
            if p_type == "gemini":
                for item in body.get("models") or []:
                    name = str(item.get("name") or "").replace("models/", "").strip()
                    methods = item.get("supportedGenerationMethods") or []
                    lowered = name.lower()
                    if (
                        name
                        and (not methods or "generateContent" in methods)
                        and not any(part in lowered for part in ("tts", "embedding", "imagen", "veo", "aqa", "robotics", "computer-use"))
                    ):
                        models.append(name)
            else:
                for item in body.get("data") or body.get("models") or []:
                    if isinstance(item, dict) and item.get("id"):
                        models.append(str(item["id"]).strip())
                    elif isinstance(item, str):
                        models.append(item.strip())

            provider_balance = None
            if p_type == "openrouter":
                try:
                    bal_resp = client.get(
                        f"{resolved_base}/auth/key",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                    if bal_resp.status_code == 200:
                        bal_data = (bal_resp.json() or {}).get("data") or {}
                        limit_rem = bal_data.get("limit_remaining")
                        if limit_rem is not None:
                            provider_balance = float(limit_rem)
                except Exception:
                    provider_balance = None

            return {
                "ok": True,
                "detected_model": _pick_detected_model(models, p_type),
                "available_models": models[:25],
                "provider_balance": provider_balance,
                "rate_limited": False,
                "latency_ms": latency_ms,
                "error": None,
            }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": False,
            "detected_model": None,
            "available_models": [],
            "provider_balance": None,
            "rate_limited": False,
            "latency_ms": latency_ms,
            "error": sanitize_error_message(str(exc), [key]),
        }
