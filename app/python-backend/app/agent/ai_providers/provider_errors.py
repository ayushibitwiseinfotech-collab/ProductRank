"""Typed errors and safe provider failure classification."""

from dataclasses import dataclass
import json


@dataclass(frozen=True)
class ClassifiedProviderError:
    category: str
    retryable: bool


class ProviderGenerationError(RuntimeError):
    def __init__(self, failures):
        self.failures = tuple(failures)
        self.quota_exhausted = bool(self.failures) and all(
            failure.get("category") in ("quota_exhausted", "quota")
            for failure in self.failures
        )
        summary = "; ".join(
            f"{failure['provider']}: {failure['category']}"
            for failure in self.failures
        )
        super().__init__(
            "AI generation failed for all configured providers"
            + (f" ({summary})." if summary else ".")
        )


def _extract_error_text(error) -> str:
    parts = [str(error)]
    for attr in ("message", "status", "details", "response_json", "args"):
        val = getattr(error, attr, None)
        if val is not None:
            try:
                parts.append(json.dumps(val, default=str))
            except Exception:
                parts.append(str(val))
    response = getattr(error, "response", None)
    if response is not None:
        resp_text = getattr(response, "text", None)
        if isinstance(resp_text, str) and resp_text:
            parts.append(resp_text[:1500])
    return " ".join(parts).lower()


def classify_provider_error(error):
    response = getattr(error, "response", None)
    status_code = (
        getattr(response, "status_code", None)
        or getattr(error, "code", None)
        or getattr(error, "status_code", None)
    )
    text = _extract_error_text(error)

    if status_code in (401, 403) or any(
        marker in text
        for marker in (
            "invalid api key",
            "api_key_invalid",
            "api key not valid",
            "unauthorized",
            "authentication",
            "permission_denied",
            "permission denied",
        )
    ):
        return ClassifiedProviderError("invalid_key", False)

    if (
        (
            status_code in (400, 404)
            and any(
                marker in text
                for marker in (
                    "model",
                    "decommissioned",
                    "unsupported_model",
                    "no longer available",
                    "not supported for generatecontent",
                )
            )
        )
        or status_code == 404
        or any(
            marker in text
            for marker in (
                "model not found",
                "unknown model",
                "not_found",
                "model was not found",
                "is not supported for generatecontent",
                "no longer available to new users",
            )
        )
    ):
        return ClassifiedProviderError("model_not_found", False)

    is_explicit_rate_window = any(
        marker in text
        for marker in (
            "per minute",
            "per_minute",
            "requests per minute",
            "requestsperminute",
            "tokens per minute",
            "tokensperminute",
            "requests per second",
            "tokens per second",
            "rpm",
            "tpm",
            "rate limit",
            "rate_limit",
            "rate-limit",
            "too many requests",
            "concurrent requests",
        )
    )
    is_daily_or_billing_quota = any(
        marker in text
        for marker in (
            "exceeded your current quota",
            "check your plan and billing details",
            "insufficient_quota",
            "quota_exhausted",
            "free_tier_requests",
            "free_tier",
            "requestsperday",
            "per day",
            "per_day",
            "daily",
            "billing account",
            "spending limit",
        )
    )
    is_confirmed_quota = is_daily_or_billing_quota or (
        not is_explicit_rate_window
        and any(
            marker in text
            for marker in (
                "quota exceeded",
                "quota failure",
                "quota_failure",
                "quotafailure",
                "quota metric",
                "quota_metric",
            )
        )
    )
    if is_confirmed_quota:
        return ClassifiedProviderError("quota_exhausted", False)

    if is_explicit_rate_window or status_code == 429 or "resource_exhausted" in text:
        return ClassifiedProviderError("rate_limited", True)

    if (
        status_code in (408, 425)
        or (isinstance(status_code, int) and status_code >= 500)
        or any(
            marker in text
            for marker in (
                "timeout",
                "timed out",
                "deadline_exceeded",
                "deadline expired",
                "connection refused",
                "connection error",
                "unavailable",
                "temporarily unavailable",
                "503",
                "504",
            )
        )
    ):
        return ClassifiedProviderError("temporarily_unavailable", True)
    return ClassifiedProviderError("request_failed", False)
