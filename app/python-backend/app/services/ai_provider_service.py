"""PRO-Exclusive Universal AI Provider Manager & Encrypted Credential Service.

All provider configurations are strictly scoped by (application_id, shop_domain),
encrypted at rest with Fernet, masked in all responses, and gated by verified
active PRO subscription checks.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import logging
from typing import Any
import uuid

from app.agent.ai_providers.universal_adapters import (
    SUPPORTED_PROVIDERS,
    sanitize_error_message,
    validate_custom_base_url,
    verify_provider_connection,
)
from app.core.config import settings
from app.db.mongodb import ai_credentials_collection
from app.schemas.shopify_connection import normalize_shop_domain
from app.shopify.token_encryption import decrypt_token, encrypt_token, is_encryption_configured

logger = logging.getLogger(__name__)


def _normalize_scope(shop_domain: str | None, application_id: str | None) -> tuple[str, str]:
    app_id = str(application_id or settings.DEFAULT_APPLICATION_ID).strip()
    if shop_domain:
        try:
            norm_shop = normalize_shop_domain(shop_domain)
        except Exception:
            norm_shop = str(shop_domain).strip().lower()
    else:
        norm_shop = str(getattr(settings, "SHOPIFY_STORE_DOMAIN", "") or "global").strip().lower()
    return app_id, norm_shop


def _resolve_fernet_key() -> str | None:
    if is_encryption_configured():
        return None
    secret = settings.SHOPIFY_CLIENT_SECRET.get_secret_value().strip()
    if not secret:
        raise RuntimeError(
            "Encryption secret is not configured. Set SHOPIFY_TOKEN_ENCRYPTION_KEY."
        )
    digest = hashlib.sha256(f"productrank-byok:{secret}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("utf-8")


def encrypt_provider_key(plain_key: str) -> str:
    return encrypt_token(plain_key, key=_resolve_fernet_key())


def decrypt_provider_key(ciphertext: str) -> str:
    return decrypt_token(ciphertext, key=_resolve_fernet_key())


def mask_api_key(key: str | None) -> str:
    """Mask an API key for UI display (e.g. sk-********************9x2a)."""
    if not key or not isinstance(key, str):
        return ""
    stripped = key.strip()
    if len(stripped) <= 8:
        return "••••••••"
    prefix = stripped[:3]
    suffix = stripped[-4:]
    return f"{prefix}{'*' * 20}{suffix}"


def _parse_iso_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def verify_pro_eligibility(
    *,
    shop_domain: str | None,
    application_id: str | None,
    include_billing_summary: bool = True,
) -> dict[str, Any]:
    """Verify against backend billing truth that the store has an active PRO plan."""
    if include_billing_summary:
        from app.services.billing_service import get_billing_summary

        summary = get_billing_summary(
            shop_domain=shop_domain,
            application_id=application_id,
        )
    else:
        # Lightweight path: avoids get_billing_summary -> get_byok_status recursion
        from app.services.billing_service import BILLING_PLANS, renew_credits_if_due

        billing = renew_credits_if_due(shop_domain, application_id)
        _pid = str(billing.get("plan_id") or "free")
        summary = {
            "plan": {
                **BILLING_PLANS.get(_pid, BILLING_PLANS["free"]),
                "subscription_status": billing.get("subscription_status") or "ACTIVE",
                "current_period_end": billing.get("current_period_end"),
            },
            "byok": {"eligible": _pid == "pro"},
        }
    plan = summary.get("plan") or {}
    byok = summary.get("byok") or {}
    plan_id = str(plan.get("id") or "free").lower()
    plan_name = str(plan.get("name") or "Free")
    status = str(plan.get("subscription_status") or "").upper()
    period_end = _parse_iso_dt(plan.get("current_period_end"))
    now = datetime.now(timezone.utc)
    is_expired = bool(period_end and period_end < now)

    eligible = (
        plan_id == "pro"
        and status == "ACTIVE"
        and bool(byok.get("eligible"))
        and not is_expired
    )

    if eligible:
        reason = "Active PRO subscription verified."
    elif is_expired:
        reason = "Your PRO subscription period has expired. Please renew on Billing & Plans."
    elif plan_id == "pro" and status != "ACTIVE":
        reason = f"Your PRO subscription status is {status or 'UNVERIFIED'}. Active verification is required."
    else:
        reason = "Universal AI Provider Manager is available exclusively on the PRO plan."

    return {
        "eligible": eligible,
        "plan_id": plan_id,
        "plan_name": plan_name,
        "subscription_status": status or "UNVERIFIED",
        "expired": is_expired,
        "reason": reason,
        "billing_summary": summary,
    }


def _get_scope_doc(application_id: str, shop_domain: str) -> dict[str, Any]:
    doc = ai_credentials_collection.find_one(
        {"application_id": application_id, "shop_domain": shop_domain}
    )
    return doc or {}


def _sanitize_provider_record(p: dict[str, Any]) -> dict[str, Any]:
    """Return a frontend-safe provider view without encrypted or plaintext keys."""
    p_type = str(p.get("provider_type") or "custom").lower()
    meta = SUPPORTED_PROVIDERS.get(p_type, SUPPORTED_PROVIDERS["custom"])
    return {
        "provider_id": p.get("provider_id"),
        "provider_type": p_type,
        "provider_name": meta["display_name"],
        "display_name": p.get("display_name") or meta["display_name"],
        "base_url": p.get("base_url") or "",
        "masked_key": p.get("masked_key") or "",
        "enabled": bool(p.get("enabled", True)),
        "is_default": bool(p.get("is_default", False)),
        "detected_model": p.get("detected_model"),
        "available_models": list(p.get("available_models") or []),
        "validation_status": p.get("validation_status") or "unverified",
        "last_verified_at": p.get("last_verified_at"),
        "last_error": p.get("last_error"),
        "last_latency_ms": p.get("last_latency_ms"),
        "rate_limited": bool(p.get("rate_limited", False)),
        "provider_balance": p.get("provider_balance"),
        "supports_balance_check": bool(meta.get("supports_balance_check", False)),
        "created_at": p.get("created_at"),
        "updated_at": p.get("updated_at"),
    }


def _save_providers_list(
    *,
    application_id: str,
    shop_domain: str,
    providers: list[dict[str, Any]],
) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    ai_credentials_collection.update_one(
        {"application_id": application_id, "shop_domain": shop_domain},
        {
            "$set": {
                "application_id": application_id,
                "shop_domain": shop_domain,
                "providers": providers,
                "updated_at": now_iso,
            },
            "$setOnInsert": {"created_at": now_iso},
        },
        upsert=True,
    )


def list_merchant_providers(
    *,
    shop_domain: str | None,
    application_id: str | None,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    doc = _get_scope_doc(app_id, norm_shop)
    raw_providers = list(doc.get("providers") or [])
    sanitized = [_sanitize_provider_record(p) for p in raw_providers]
    default_provider = next((p for p in sanitized if p["is_default"] and p["enabled"]), None)
    return {
        "providers": sanitized,
        "default_provider_id": default_provider["provider_id"] if default_provider else None,
        "supported_providers": list(SUPPORTED_PROVIDERS.values()),
    }


def add_merchant_provider(
    *,
    shop_domain: str | None,
    application_id: str | None,
    provider_type: str,
    api_key: str,
    display_name: str | None = None,
    base_url: str | None = None,
    verify_now: bool = True,
    set_as_default: bool = False,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    p_type = str(provider_type or "").strip().lower()
    if p_type not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider_type}")

    clean_key = str(api_key or "").strip()
    if not clean_key or clean_key.startswith("••") or "****" in clean_key:
        raise ValueError("Please enter a valid API key.")

    resolved_base = validate_custom_base_url(base_url) if p_type == "custom" else ""
    meta = SUPPORTED_PROVIDERS[p_type]
    resolved_name = str(display_name or "").strip() or meta["display_name"]

    verification = (
        verify_provider_connection(
            provider_type=p_type,
            api_key=clean_key,
            base_url=resolved_base or None,
        )
        if verify_now
        else {
            "ok": False,
            "detected_model": None,
            "available_models": [],
            "provider_balance": None,
            "rate_limited": False,
            "latency_ms": None,
            "error": None,
        }
    )

    now_iso = datetime.now(timezone.utc).isoformat()
    doc = _get_scope_doc(app_id, norm_shop)
    providers = list(doc.get("providers") or [])
    if set_as_default:
        for existing in providers:
            existing["is_default"] = False

    record = {
        "provider_id": f"prov_{uuid.uuid4().hex[:12]}",
        "provider_type": p_type,
        "display_name": resolved_name,
        "base_url": resolved_base,
        "encrypted_api_key": encrypt_provider_key(clean_key),
        "masked_key": mask_api_key(clean_key),
        "enabled": True,
        "is_default": bool(set_as_default),
        "detected_model": verification.get("detected_model"),
        "available_models": verification.get("available_models") or [],
        "validation_status": "verified" if verification.get("ok") else ("failed" if verify_now else "unverified"),
        "last_verified_at": now_iso if verify_now else None,
        "last_error": None if verification.get("ok") else verification.get("error"),
        "last_latency_ms": verification.get("latency_ms"),
        "rate_limited": bool(verification.get("rate_limited")),
        "provider_balance": verification.get("provider_balance"),
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    providers.append(record)
    _save_providers_list(application_id=app_id, shop_domain=norm_shop, providers=providers)
    return {
        "provider": _sanitize_provider_record(record),
        "verification": verification,
    }


def update_merchant_provider(
    *,
    shop_domain: str | None,
    application_id: str | None,
    provider_id: str,
    api_key: str | None = None,
    display_name: str | None = None,
    base_url: str | None = None,
    verify_now: bool = True,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    doc = _get_scope_doc(app_id, norm_shop)
    providers = list(doc.get("providers") or [])
    target = next((p for p in providers if p.get("provider_id") == provider_id), None)
    if not target:
        raise KeyError("Provider not found for this store.")

    p_type = str(target.get("provider_type") or "custom").lower()
    if display_name is not None and str(display_name).strip():
        target["display_name"] = str(display_name).strip()
    if p_type == "custom" and base_url is not None:
        target["base_url"] = validate_custom_base_url(base_url)

    plain_key: str | None = None
    if api_key is not None and str(api_key).strip():
        clean_key = str(api_key).strip()
        if clean_key.startswith("••") or "****" in clean_key:
            raise ValueError("Please enter a new unmasked API key to update.")
        target["encrypted_api_key"] = encrypt_provider_key(clean_key)
        target["masked_key"] = mask_api_key(clean_key)
        plain_key = clean_key

    now_iso = datetime.now(timezone.utc).isoformat()
    verification = None
    if verify_now:
        key_to_test = plain_key or decrypt_provider_key(target["encrypted_api_key"])
        verification = verify_provider_connection(
            provider_type=p_type,
            api_key=key_to_test,
            base_url=target.get("base_url") or None,
        )
        target["detected_model"] = verification.get("detected_model") or target.get("detected_model")
        target["available_models"] = verification.get("available_models") or target.get("available_models") or []
        target["validation_status"] = "verified" if verification.get("ok") else "failed"
        target["last_verified_at"] = now_iso
        target["last_error"] = None if verification.get("ok") else verification.get("error")
        target["last_latency_ms"] = verification.get("latency_ms")
        target["rate_limited"] = bool(verification.get("rate_limited"))
        target["provider_balance"] = verification.get("provider_balance")

    target["updated_at"] = now_iso
    _save_providers_list(application_id=app_id, shop_domain=norm_shop, providers=providers)
    return {
        "provider": _sanitize_provider_record(target),
        "verification": verification,
    }


def verify_saved_provider(
    *,
    shop_domain: str | None,
    application_id: str | None,
    provider_id: str,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    doc = _get_scope_doc(app_id, norm_shop)
    providers = list(doc.get("providers") or [])
    target = next((p for p in providers if p.get("provider_id") == provider_id), None)
    if not target:
        raise KeyError("Provider not found for this store.")

    plain_key = decrypt_provider_key(target["encrypted_api_key"])
    verification = verify_provider_connection(
        provider_type=target.get("provider_type") or "custom",
        api_key=plain_key,
        base_url=target.get("base_url") or None,
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    target["detected_model"] = verification.get("detected_model") or target.get("detected_model")
    target["available_models"] = verification.get("available_models") or target.get("available_models") or []
    target["validation_status"] = "verified" if verification.get("ok") else "failed"
    target["last_verified_at"] = now_iso
    target["last_error"] = None if verification.get("ok") else sanitize_error_message(verification.get("error"), [plain_key])
    target["last_latency_ms"] = verification.get("latency_ms")
    target["rate_limited"] = bool(verification.get("rate_limited"))
    target["provider_balance"] = verification.get("provider_balance")
    target["updated_at"] = now_iso
    _save_providers_list(application_id=app_id, shop_domain=norm_shop, providers=providers)
    return {
        "provider": _sanitize_provider_record(target),
        "verification": verification,
    }


def toggle_merchant_provider(
    *,
    shop_domain: str | None,
    application_id: str | None,
    provider_id: str,
    enabled: bool,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    doc = _get_scope_doc(app_id, norm_shop)
    providers = list(doc.get("providers") or [])
    target = next((p for p in providers if p.get("provider_id") == provider_id), None)
    if not target:
        raise KeyError("Provider not found for this store.")
    target["enabled"] = bool(enabled)
    if not enabled and target.get("is_default"):
        target["is_default"] = False
    target["updated_at"] = datetime.now(timezone.utc).isoformat()
    _save_providers_list(application_id=app_id, shop_domain=norm_shop, providers=providers)
    return {"provider": _sanitize_provider_record(target)}


def set_default_merchant_provider(
    *,
    shop_domain: str | None,
    application_id: str | None,
    provider_id: str,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    doc = _get_scope_doc(app_id, norm_shop)
    providers = list(doc.get("providers") or [])
    target = next((p for p in providers if p.get("provider_id") == provider_id), None)
    if not target:
        raise KeyError("Provider not found for this store.")
    if not target.get("enabled", True):
        raise ValueError("Enable this provider before setting it as default.")
    now_iso = datetime.now(timezone.utc).isoformat()
    for p in providers:
        p["is_default"] = p.get("provider_id") == provider_id
        p["updated_at"] = now_iso
    _save_providers_list(application_id=app_id, shop_domain=norm_shop, providers=providers)
    return {"provider": _sanitize_provider_record(target)}


def delete_merchant_provider(
    *,
    shop_domain: str | None,
    application_id: str | None,
    provider_id: str,
) -> dict[str, Any]:
    """Delete provider configuration while preserving all historical usage records."""
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    doc = _get_scope_doc(app_id, norm_shop)
    providers = list(doc.get("providers") or [])
    remaining = [p for p in providers if p.get("provider_id") != provider_id]
    if len(remaining) == len(providers):
        raise KeyError("Provider not found for this store.")
    _save_providers_list(application_id=app_id, shop_domain=norm_shop, providers=remaining)
    return {"deleted": True, "provider_id": provider_id}


def get_cost_settings(
    *,
    shop_domain: str | None,
    application_id: str | None,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    doc = _get_scope_doc(app_id, norm_shop)
    settings_doc = doc.get("cost_settings") or {}
    return {
        "purchase_amount": settings_doc.get("purchase_amount"),
        "currency": settings_doc.get("currency") or "USD",
        "purchase_type": settings_doc.get("purchase_type") or "pay_as_you_go",
        "budget_limit": settings_doc.get("budget_limit"),
        "alert_threshold_pct": settings_doc.get("alert_threshold_pct"),
        "updated_at": settings_doc.get("updated_at"),
    }


def save_cost_settings(
    *,
    shop_domain: str | None,
    application_id: str | None,
    purchase_amount: float | None = None,
    currency: str = "USD",
    purchase_type: str = "pay_as_you_go",
    budget_limit: float | None = None,
    alert_threshold_pct: float | None = None,
) -> dict[str, Any]:
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    p_type = str(purchase_type or "pay_as_you_go").strip().lower()
    if p_type not in {"prepaid", "pay_as_you_go"}:
        raise ValueError("purchase_type must be 'prepaid' or 'pay_as_you_go'.")

    if purchase_amount is not None and float(purchase_amount) < 0:
        raise ValueError("purchase_amount cannot be negative.")
    if budget_limit is not None and float(budget_limit) < 0:
        raise ValueError("budget_limit cannot be negative.")
    if alert_threshold_pct is not None and not (0 <= float(alert_threshold_pct) <= 100):
        raise ValueError("alert_threshold_pct must be between 0 and 100.")

    now_iso = datetime.now(timezone.utc).isoformat()
    clean = {
        "purchase_amount": round(float(purchase_amount), 2) if purchase_amount is not None else None,
        "currency": str(currency or "USD").strip().upper()[:10],
        "purchase_type": p_type,
        "budget_limit": round(float(budget_limit), 2) if budget_limit is not None else None,
        "alert_threshold_pct": round(float(alert_threshold_pct), 1) if alert_threshold_pct is not None else None,
        "updated_at": now_iso,
    }
    ai_credentials_collection.update_one(
        {"application_id": app_id, "shop_domain": norm_shop},
        {
            "$set": {
                "application_id": app_id,
                "shop_domain": norm_shop,
                "cost_settings": clean,
                "updated_at": now_iso,
            },
            "$setOnInsert": {"created_at": now_iso},
        },
        upsert=True,
    )
    return clean


def _select_preferred_merchant_gemini_record(
    providers: list[dict[str, Any]],
    *,
    verified_only: bool = True,
) -> dict[str, Any] | None:
    """Pick the enabled merchant Gemini BYOK record, preferring default then verified/recent."""
    candidates = [
        p
        for p in providers
        if isinstance(p, dict)
        and str(p.get("provider_type") or "").strip().lower() == "gemini"
        and bool(p.get("enabled", True))
        and p.get("api_key_encrypted")
        and (not verified_only or str(p.get("last_verification_status") or "").lower() == "success")
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda p: (
            bool(p.get("is_default", False)),
            str(p.get("last_verification_status") or "").lower() == "success",
            str(p.get("last_verified_at") or p.get("updated_at") or ""),
        ),
        reverse=True,
    )
    return candidates[0]


def resolve_active_merchant_gemini_credential(
    *,
    shop_domain: str | None,
    application_id: str | None,
    verified_only: bool = True,
) -> dict[str, Any] | None:
    """
    Resolve and decrypt the active PRO-verified merchant Gemini BYOK credential for backend execution.

    Never expose or return the returned `api_key` to HTTP responses or logs.
    """
    if not shop_domain:
        return None
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    eligibility = verify_pro_eligibility(shop_domain=norm_shop, application_id=app_id, include_billing_summary=False)
    if not eligibility.get("eligible"):
        return None

    doc = _get_scope_doc(app_id, norm_shop)
    record = _select_preferred_merchant_gemini_record(
        list(doc.get("providers") or []),
        verified_only=verified_only,
    )
    if not record:
        return None

    try:
        plain_key = str(decrypt_provider_key(str(record["api_key_encrypted"])) or "").strip()
    except Exception as exc:
        logger.warning(
            "Could not decrypt merchant Gemini credential %s for %s: %s",
            record.get("provider_id"),
            norm_shop,
            type(exc).__name__,
        )
        return None

    if not plain_key:
        return None

    return {
        "provider_id": record.get("provider_id"),
        "display_name": record.get("display_name") or "Google Gemini",
        "provider_type": "gemini",
        "credential_source": "merchant",
        "api_key": plain_key,
        "masked_key": record.get("masked_key") or mask_api_key(plain_key),
        "detected_model": record.get("detected_model"),
        "available_models": list(record.get("available_models") or []),
        "is_default": bool(record.get("is_default", False)),
        "last_verification_status": record.get("last_verification_status"),
        "last_verified_at": record.get("last_verified_at"),
    }


def get_merchant_gemini_overview(
    *,
    shop_domain: str | None,
    application_id: str | None,
) -> dict[str, Any] | None:
    """Return sanitized merchant Gemini BYOK metadata (never decrypted keys) scoped to a store."""
    if not shop_domain:
        return None
    app_id, norm_shop = _normalize_scope(shop_domain, application_id)
    eligibility = verify_pro_eligibility(shop_domain=norm_shop, application_id=app_id, include_billing_summary=False)
    doc = _get_scope_doc(app_id, norm_shop)
    record = _select_preferred_merchant_gemini_record(
        list(doc.get("providers") or []),
        verified_only=False,
    )
    if not record:
        return None

    sanitized = _sanitize_provider_record(record)
    sanitized["eligible"] = bool(eligibility.get("eligible"))
    sanitized["active"] = bool(
        eligibility.get("eligible")
        and sanitized.get("enabled")
        and str(sanitized.get("last_verification_status") or "").lower() == "success"
    )
    sanitized["credential_source"] = "merchant"
    return sanitized
