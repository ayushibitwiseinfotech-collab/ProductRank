
"""Automatic Gemini → Groq → Ollama → optional xAI failover."""

import itertools
import logging
import time
import uuid

logger = logging.getLogger(__name__)

from app.agent.ai_providers import (
    gemini_provider,
    grok_provider,
    groq_provider,
    ollama_provider,
)
from app.agent.ai_providers.provider_config import ProviderConfig
from app.agent.ai_providers.provider_errors import (
    ProviderGenerationError,
    classify_provider_error,
)
from app.agent.ai_providers.provider_health import ProviderHealth
from app.core.config import settings


PROVIDER_ORDER = ("gemini", "groq", "ollama", "grok")


def _extract_provider_usage(provider: str, res, fallback_model: str | None) -> dict:
    """Extract real token usage and actual model identifier from provider SDK responses."""
    actual_model = fallback_model
    prompt_tokens = None
    completion_tokens = None
    total_tokens = None
    cached_tokens = None

    if res is None:
        return {
            "actual_model": actual_model,
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "cached_input_tokens": None,
        }

    # Handle streaming chunk sequence by inspecting the final chunk with metadata
    target = res
    if isinstance(res, (list, tuple)) and res:
        for chunk in reversed(res):
            if getattr(chunk, "usage_metadata", None) is not None or getattr(chunk, "usage", None) is not None:
                target = chunk
                break

    if provider == "gemini":
        actual_model = getattr(target, "model_version", None) or getattr(target, "model", None) or fallback_model
        meta = getattr(target, "usage_metadata", None)
        if meta is not None:
            if isinstance(meta, dict):
                prompt_tokens = meta.get("prompt_token_count", meta.get("promptTokenCount"))
                completion_tokens = meta.get("candidates_token_count", meta.get("candidatesTokenCount"))
                total_tokens = meta.get("total_token_count", meta.get("totalTokenCount"))
                cached_tokens = meta.get("cached_content_token_count", meta.get("cachedContentTokenCount"))
            else:
                prompt_tokens = getattr(meta, "prompt_token_count", None)
                completion_tokens = getattr(meta, "candidates_token_count", None)
                total_tokens = getattr(meta, "total_token_count", None)
                cached_tokens = getattr(meta, "cached_content_token_count", None)
    else:
        actual_model = getattr(target, "model", None) or fallback_model
        usage = getattr(target, "usage", None)
        if isinstance(usage, dict):
            prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
            completion_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
            total_tokens = usage.get("total_tokens")
            details = usage.get("prompt_tokens_details") or {}
            if isinstance(details, dict):
                cached_tokens = details.get("cached_tokens")

    if total_tokens is None and (prompt_tokens is not None or completion_tokens is not None):
        total_tokens = int(prompt_tokens or 0) + int(completion_tokens or 0)

    return {
        "actual_model": str(actual_model).strip() if actual_model else None,
        "prompt_tokens": int(prompt_tokens) if prompt_tokens is not None else None,
        "completion_tokens": int(completion_tokens) if completion_tokens is not None else None,
        "total_tokens": int(total_tokens) if total_tokens is not None else None,
        "cached_input_tokens": int(cached_tokens) if cached_tokens is not None else None,
    }


class ProviderManager:
    def __init__(
        self,
        config=None,
        *,
        health=None,
        sleep=time.sleep,
        clock=time.monotonic,
        generators=None,
        discover_models=False,
    ):
        self.config = config or ProviderConfig.from_settings(settings)
        self.health = health or ProviderHealth(clock=clock)
        self.sleep = sleep
        self.discover_models = discover_models

        self.generators = generators or {
            "gemini": gemini_provider.generate,
            "groq": groq_provider.generate,
            "ollama": ollama_provider.generate,
            "grok": grok_provider.generate,
        }

        self._model_cache = {}
        self._model_cache_ttl_seconds = 300

    @staticmethod
    def _build_health_scope(application_id: str | None, shop_domain: str | None) -> str:
        if shop_domain:
            app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
            return f"merchant:{app_id}:{str(shop_domain).strip().lower()}"
        return "platform"

    def _resolve_usage_scope(self) -> tuple[str | None, str | None, str]:
        try:
            from app.services.ai_usage_service import get_ai_usage_context
            ctx = get_ai_usage_context()
        except Exception:
            ctx = {}
        app_id = ctx.get("application_id")
        shop_domain = ctx.get("shop_domain")
        return app_id, shop_domain, self._build_health_scope(app_id, shop_domain)

    @staticmethod
    def _resolve_merchant_gemini_byok(
        application_id: str | None,
        shop_domain: str | None,
    ) -> dict | None:
        if not shop_domain:
            return None
        try:
            from app.services.ai_provider_service import resolve_active_merchant_gemini_credential
            return resolve_active_merchant_gemini_credential(
                shop_domain=shop_domain,
                application_id=application_id,
                verified_only=True,
            )
        except Exception as exc:
            logger.warning("Merchant Gemini BYOK lookup failed (%s): %s", shop_domain, type(exc).__name__)
            return None

    def _merchant_gemini_combinations(
        self,
        cred: dict,
        *,
        include_available_models: bool = True,
    ) -> tuple[dict, ...]:
        api_key = cred.get("api_key")
        if not api_key:
            return ()
        candidates: list[str] = []
        detected = str(cred.get("detected_model") or "").strip()
        if detected:
            candidates.append(detected)
        if include_available_models:
            for m in cred.get("available_models") or []:
                m_str = str(m or "").strip()
                if not m_str:
                    continue
                low = m_str.lower()
                if any(part in low for part in ("tts", "embedding", "imagen", "veo", "aqa", "robotics", "computer-use")):
                    continue
                if "gemini-3.5" in low or "gemini-3.8" in low or "flash" in low:
                    candidates.append(m_str)
        for m in self.config.gemini_models:
            m_str = str(m or "").strip()
            if m_str:
                candidates.append(m_str)
        if not candidates:
            candidates.append("gemini-3.5-flash-lite")

        deduped = tuple(dict.fromkeys(candidates))
        return tuple(
            {
                "api_key": api_key,
                "model": model,
                "credential_source": "merchant",
                "provider_id": cred.get("provider_id"),
            }
            for model in deduped
        )

    @staticmethod
    def _ensure_platform_credits(
        *,
        application_id: str | None,
        shop_domain: str | None,
        use_google_search: bool = False,
    ) -> int:
        if not shop_domain:
            return 0
        from app.services.billing_service import (
            CREDIT_COSTS,
            InsufficientCreditsError,
            require_available_credits,
        )

        cost = (
            CREDIT_COSTS["search_answer"]
            if use_google_search
            else CREDIT_COSTS["normal_answer"]
        )
        try:
            require_available_credits(
                shop_domain=shop_domain,
                application_id=application_id,
                cost=cost,
            )
            return cost
        except InsufficientCreditsError:
            raise
        except Exception as exc:
            # Allow offline unit tests that mock only ai_usage_collection to run without MongoDB
            from pymongo.errors import PyMongoError
            if isinstance(exc, PyMongoError):
                logger.warning("Credit precheck skipped (MongoDB unavailable): %s", type(exc).__name__)
                return 0
            raise

    def _run_merchant_gemini_byok(
        self,
        prompt,
        *,
        cred: dict,
        store_scope: str,
        use_google_search: bool = False,
        json_mode: bool = False,
    ):
        """
        Attempt merchant-owned Gemini BYOK first.

        Returns (result, allow_platform_fallback, failures).
        - If merchant BYOK succeeds: returns (result, False, []).
        - If confirmed quota exhaustion occurs: returns (None, True, failures).
        - For any non-quota failure (rate_limited, invalid_key, model_not_found, unavailable):
          raises ProviderGenerationError so platform credits and other providers are never used.
        """
        provider = "gemini"
        provider_id = cred.get("provider_id")

        if not self.health.provider_available(provider, scope=store_scope):
            reason = self.health.provider_cooldown_reason(provider, scope=store_scope) or "cooldown"
            failure = {
                "provider": provider,
                "category": reason,
                "credential_source": "merchant",
                "provider_id": provider_id,
            }
            if reason in ("quota_exhausted", "quota"):
                return (None, True, [failure])
            raise ProviderGenerationError([failure])

        combinations = self._merchant_gemini_combinations(
            cred,
            include_available_models=(not use_google_search),
        )
        failures = []
        attempted = False

        for combination in combinations:
            key = combination.get("api_key")
            model_name = combination.get("model")

            if key and not self.health.key_available(provider, key, scope=store_scope):
                continue
            if model_name and not self.health.model_available(
                provider, model_name, scope=store_scope, api_key=key
            ):
                continue

            attempted = True
            result, failure = self._try_combination(
                provider,
                prompt,
                combination,
                use_google_search=use_google_search,
                json_mode=json_mode,
                credential_source="merchant",
                provider_id=provider_id,
                credit_cost=0,
            )

            if failure is None:
                self.health.mark_provider_healthy(provider, scope=store_scope)
                if key:
                    self.health.mark_key_healthy(provider, key, scope=store_scope)
                if model_name:
                    self.health.mark_model_healthy(provider, model_name, scope=store_scope, api_key=key)
                self.last_provider_metadata = {
                    "provider": provider,
                    "model": model_name or "default",
                    "credential_source": "merchant",
                    "provider_id": provider_id,
                }
                return (result, False, [])

            failure_entry = {
                **failure,
                "credential_source": "merchant",
                "provider_id": provider_id,
            }
            failures.append(failure_entry)

            if key and failure["category"] == "invalid_key":
                self.health.mark_key_unavailable(
                    provider, key, self.config.cooldown_seconds, scope=store_scope
                )
            if model_name and failure["category"] in ("quota_exhausted", "quota", "model_not_found"):
                self.health.mark_model_unavailable(
                    provider, model_name, self.config.cooldown_seconds, scope=store_scope, api_key=key
                )

        if not attempted and not failures:
            failures.append({
                "provider": provider,
                "category": "cooldown",
                "credential_source": "merchant",
                "provider_id": provider_id,
            })

        error = ProviderGenerationError(failures)
        if error.quota_exhausted:
            self.health.mark_provider_unavailable(
                provider,
                self.config.cooldown_seconds,
                scope=store_scope,
                reason="quota_exhausted",
            )
            return (None, True, failures)

        cooldown_reason = failures[-1]["category"] if failures else "request_failed"
        self.health.mark_provider_unavailable(
            provider,
            self.config.cooldown_seconds,
            scope=store_scope,
            reason=cooldown_reason,
        )
        raise error

    def _configured_combinations(self, provider):
        if provider == "gemini":
            return tuple(
                {"api_key": key, "model": model}
                for key, model in itertools.product(
                    self.config.gemini_keys,
                    self.config.gemini_models,
                )
            )

        if provider == "groq":
            return tuple(
                {"api_key": key, "model": model}
                for key, model in itertools.product(
                    self.config.groq_keys,
                    self.config.groq_models,
                )
            )

        if provider == "ollama":
            return tuple(
                {"model": model}
                for model in self.config.ollama_models
            )

        return tuple(
            {"api_key": key, "model": model}
            for key, model in itertools.product(
                self.config.grok_keys,
                self.config.grok_models,
            )
        )

    def _discover_combinations(self, provider):
        if not self.discover_models:
            return ()

        cached = self._model_cache.get(provider)
        now = time.monotonic()

        if cached and now - cached[0] < self._model_cache_ttl_seconds:
            return cached[1]

        try:
            if provider == "gemini":
                found = []

                for key in self.config.gemini_keys:
                    if not self.health.key_available(provider, key):
                        continue

                    try:
                        models = gemini_provider.list_models(
                            api_key=key,
                            timeout_seconds=self.config.discovery_timeout_seconds,
                        )

                        found.extend(
                            {"api_key": key, "model": model}
                            for model in models
                        )
                    except Exception:
                        continue

                result = tuple(found)
                self._model_cache[provider] = (now, result)
                return result

            if provider == "groq":
                found = []

                for key in self.config.groq_keys:
                    if not self.health.key_available(provider, key):
                        continue

                    try:
                        models = groq_provider.list_models(
                            api_key=key,
                            timeout_seconds=self.config.discovery_timeout_seconds,
                        )

                        found.extend(
                            {"api_key": key, "model": model}
                            for model in models
                        )
                    except Exception:
                        continue

                result = tuple(found)
                self._model_cache[provider] = (now, result)
                return result

            if provider == "ollama":
                result = tuple(
                    {"model": model}
                    for model in ollama_provider.list_models(
                        base_url=self.config.ollama_base_url,
                        timeout_seconds=self.config.discovery_timeout_seconds,
                    )
                )

                self._model_cache[provider] = (now, result)
                return result

        except Exception:
            # Discovery is best-effort.
            # Configured model IDs remain usable.
            self._model_cache[provider] = (now, ())
            return ()

        return ()

    def _combinations(self, provider):
        configured = self._configured_combinations(provider)
        discovered = self._discover_combinations(provider)

        # Prefer configured ordering, then append discovered models.
        seen = set()
        result = []

        for item in (*configured, *discovered):
            identity = (item.get("api_key"), item["model"])

            if identity not in seen:
                seen.add(identity)
                result.append(item)

        return tuple(result)

    def generate_text(self, prompt, *, json_mode: bool = False):
        app_id, shop_domain, store_scope = self._resolve_usage_scope()
        merchant_cred = self._resolve_merchant_gemini_byok(app_id, shop_domain)

        fallback_used = False
        fallback_from_provider_id = None
        fallback_reason = None
        allowed_providers = PROVIDER_ORDER

        if merchant_cred:
            byok_result, allow_platform_fallback, byok_failures = self._run_merchant_gemini_byok(
                prompt,
                cred=merchant_cred,
                store_scope=store_scope,
                use_google_search=False,
                json_mode=json_mode,
            )
            if byok_result is not None:
                return byok_result.text.strip()
            if not allow_platform_fallback:
                raise ProviderGenerationError(byok_failures)
            fallback_used = True
            fallback_from_provider_id = merchant_cred.get("provider_id")
            fallback_reason = "quota_exhausted"
            allowed_providers = ("gemini",)

        required_credits = self._ensure_platform_credits(
            application_id=app_id,
            shop_domain=shop_domain,
            use_google_search=False,
        )

        failures = []
        platform_scope = "platform"

        for provider in allowed_providers:
            if not self.health.provider_available(provider, scope=platform_scope):
                failures.append(
                    {"provider": provider, "category": "cooldown"}
                )
                continue

            # Normal text generation supports configured and discovered models.
            combinations = self._combinations(provider)

            if not combinations:
                failures.append(
                    {"provider": provider, "category": "unconfigured"}
                )
                continue

            attempted = False

            for combination in combinations:
                key = combination.get("api_key")
                model_name = combination.get("model")

                if key and not self.health.key_available(provider, key, scope=platform_scope):
                    continue

                if model_name and hasattr(self.health, "model_available") and not self.health.model_available(
                    provider, model_name, scope=platform_scope, api_key=key
                ):
                    continue

                attempted = True

                result, failure = self._try_combination(
                    provider,
                    prompt,
                    combination,
                    json_mode=json_mode,
                    credential_source="platform",
                    credit_cost=required_credits,
                    fallback_used=fallback_used,
                    fallback_from_provider_id=fallback_from_provider_id,
                    fallback_reason=fallback_reason,
                )

                if failure is None:
                    self.health.mark_provider_healthy(provider, scope=platform_scope)

                    if key:
                        self.health.mark_key_healthy(provider, key, scope=platform_scope)

                    if model_name and hasattr(self.health, "mark_model_healthy"):
                        self.health.mark_model_healthy(provider, model_name, scope=platform_scope, api_key=key)

                    self.last_provider_metadata = {
                        "provider": provider,
                        "model": model_name or "default",
                        "credential_source": "platform",
                        "fallback_used": fallback_used,
                    }

                    return (
                        result.text.strip()
                        if provider == "gemini"
                        else result
                    )

                failures.append(failure)

                if key and failure["category"] == "invalid_key":
                    self.health.mark_key_unavailable(
                        provider,
                        key,
                        self.config.cooldown_seconds,
                        scope=platform_scope,
                    )

                if model_name and failure["category"] in ("quota_exhausted", "quota", "model_not_found") and hasattr(self.health, "mark_model_unavailable"):
                    self.health.mark_model_unavailable(
                        provider,
                        model_name,
                        self.config.cooldown_seconds,
                        scope=platform_scope,
                        api_key=key,
                    )

            if attempted:
                cooldown_ttl = (
                    min(self.config.cooldown_seconds, 5)
                    if provider == "ollama"
                    else self.config.cooldown_seconds
                )
                self.health.mark_provider_unavailable(
                    provider,
                    cooldown_ttl,
                    scope=platform_scope,
                )

        raise ProviderGenerationError(failures)

    def generate_gemini_research(self, prompt, *, use_google_search):
        """
        Grounded research stays Gemini-only.

        Merchant-owned PRO Gemini BYOK is always attempted first; platform Gemini
        fallback occurs only on confirmed quota exhaustion and sufficient credits.
        """
        app_id, shop_domain, store_scope = self._resolve_usage_scope()
        merchant_cred = self._resolve_merchant_gemini_byok(app_id, shop_domain)

        fallback_used = False
        fallback_from_provider_id = None
        fallback_reason = None

        if merchant_cred:
            byok_result, allow_platform_fallback, byok_failures = self._run_merchant_gemini_byok(
                prompt,
                cred=merchant_cred,
                store_scope=store_scope,
                use_google_search=use_google_search,
                json_mode=False,
            )
            if byok_result is not None:
                return byok_result
            if not allow_platform_fallback:
                raise ProviderGenerationError(byok_failures)
            fallback_used = True
            fallback_from_provider_id = merchant_cred.get("provider_id")
            fallback_reason = "quota_exhausted"

        required_credits = self._ensure_platform_credits(
            application_id=app_id,
            shop_domain=shop_domain,
            use_google_search=use_google_search,
        )

        provider = "gemini"
        platform_scope = "platform"

        if not self.health.provider_available(provider, scope=platform_scope):
            raise ProviderGenerationError(
                [{"provider": provider, "category": "cooldown"}]
            )

        # Grounded research uses configured Gemini combinations only.
        combinations = self._configured_combinations(provider)

        if not combinations:
            raise ProviderGenerationError(
                [{"provider": provider, "category": "unconfigured"}]
            )

        failures = []
        attempted = False

        for combination in combinations:
            key = combination.get("api_key")
            model_name = combination.get("model")

            if key and not self.health.key_available(provider, key, scope=platform_scope):
                continue

            if model_name and hasattr(self.health, "model_available") and not self.health.model_available(
                provider, model_name, scope=platform_scope, api_key=key
            ):
                continue

            attempted = True

            result, failure = self._try_combination(
                provider,
                prompt,
                combination,
                use_google_search=use_google_search,
                credential_source="platform",
                credit_cost=required_credits,
                fallback_used=fallback_used,
                fallback_from_provider_id=fallback_from_provider_id,
                fallback_reason=fallback_reason,
            )

            if failure is None:
                self.health.mark_provider_healthy(provider, scope=platform_scope)

                if key:
                    self.health.mark_key_healthy(provider, key, scope=platform_scope)

                if model_name and hasattr(self.health, "mark_model_healthy"):
                    self.health.mark_model_healthy(provider, model_name, scope=platform_scope, api_key=key)

                self.last_provider_metadata = {
                    "provider": provider,
                    "model": model_name or "default",
                    "credential_source": "platform",
                    "fallback_used": fallback_used,
                }

                return result

            failures.append(failure)

            if key and failure["category"] == "invalid_key":
                self.health.mark_key_unavailable(
                    provider,
                    key,
                    self.config.cooldown_seconds,
                    scope=platform_scope,
                )

            if model_name and failure["category"] in ("quota_exhausted", "quota", "model_not_found") and hasattr(self.health, "mark_model_unavailable"):
                self.health.mark_model_unavailable(
                    provider,
                    model_name,
                    self.config.cooldown_seconds,
                    scope=platform_scope,
                    api_key=key,
                )

        if not attempted and not failures:
            failures.append(
                {"provider": provider, "category": "cooldown"}
            )

        error = ProviderGenerationError(failures)

        if not error.quota_exhausted:
            self.health.mark_provider_unavailable(
                provider,
                self.config.cooldown_seconds,
                scope=platform_scope,
            )

        raise error

    def _try_combination(
        self,
        provider,
        prompt,
        combination,
        *,
        use_google_search=False,
        json_mode=False,
        credential_source: str = "platform",
        provider_id: str | None = None,
        credit_cost: int | None = None,
        fallback_used: bool = False,
        fallback_from_provider_id: str | None = None,
        fallback_reason: str | None = None,
    ):
        kwargs = {
            k: v
            for k, v in combination.items()
            if k not in ("credential_source", "provider_id")
        }
        kwargs["timeout_seconds"] = self.config.request_timeout_seconds

        if provider == "ollama":
            kwargs["base_url"] = self.config.ollama_base_url

        if provider == "gemini":
            kwargs["use_google_search"] = use_google_search

        if json_mode:
            kwargs["json_mode"] = True

        retries = self.config.max_retries_per_request
        attempt_request_id = f"ai_{uuid.uuid4().hex[:16]}"
        resolved_source = combination.get("credential_source") or credential_source or "platform"
        resolved_provider_id = combination.get("provider_id") or provider_id
        from app.services.billing_service import InsufficientCreditsError

        while True:
            t0 = time.perf_counter()
            try:
                try:
                    res = self.generators[provider](prompt, **kwargs)
                except TypeError:
                    if "json_mode" in kwargs:
                        fallback_kwargs = dict(kwargs)
                        fallback_kwargs.pop("json_mode", None)
                        res = self.generators[provider](prompt, **fallback_kwargs)
                    else:
                        raise
                latency_ms = int((time.perf_counter() - t0) * 1000)
                try:
                    from app.services.ai_usage_service import get_ai_usage_context, record_ai_usage
                    from app.services.billing_service import (
                        CREDIT_COSTS,
                        InsufficientCreditsError,
                        consume_credits,
                    )

                    meta = _extract_provider_usage(provider, res, combination.get("model"))
                    ctx = get_ai_usage_context()
                    credits_used = None
                    billing_period_start = ctx.get("billing_period_start")

                    if resolved_source in {"platform", "merchant"} and ctx.get("shop_domain"):
                        effective_cost = (
                            credit_cost
                            if credit_cost is not None
                            else (
                                CREDIT_COSTS["search_answer"]
                                if use_google_search
                                else CREDIT_COSTS["normal_answer"]
                            )
                        )
                        if effective_cost > 0:
                            try:
                                billing_after = consume_credits(
                                    shop_domain=ctx.get("shop_domain"),
                                    application_id=ctx.get("application_id"),
                                    cost=effective_cost,
                                    request_id=attempt_request_id,
                                )
                                credits_used = effective_cost
                                if isinstance(billing_after, dict):
                                    billing_period_start = (
                                        (billing_after.get("credits") or {}).get("billing_period_start")
                                        or billing_period_start
                                    )
                            except InsufficientCreditsError:
                                record_ai_usage(
                                    provider=provider,
                                    provider_id=resolved_provider_id,
                                    model=meta["actual_model"] or combination.get("model", "default"),
                                    request_id=attempt_request_id,
                                    prompt_tokens=meta["prompt_tokens"],
                                    completion_tokens=meta["completion_tokens"],
                                    total_tokens=meta.get("total_tokens"),
                                    cached_input_tokens=meta["cached_input_tokens"],
                                    latency_ms=latency_ms,
                                    success=False,
                                    error_category="insufficient_credits",
                                    error_message="Insufficient monthly AI credits remaining.",
                                    credential_source=resolved_source,
                                    credits_consumed=0,
                                    billing_period_start=billing_period_start,
                                    fallback_used=fallback_used,
                                    fallback_from_provider_id=fallback_from_provider_id,
                                    fallback_reason=fallback_reason,
                                )
                                raise
                            except Exception as credit_exc:
                                from pymongo.errors import PyMongoError
                                if isinstance(credit_exc, PyMongoError):
                                    logger.warning(
                                        "Credit deduction skipped (MongoDB unavailable) for %s: %s",
                                        ctx.get("shop_domain"),
                                        type(credit_exc).__name__,
                                    )
                                    credits_used = 0
                                else:
                                    raise
                        else:
                            credits_used = 0

                    record_ai_usage(
                        provider=provider,
                        provider_id=resolved_provider_id,
                        model=meta["actual_model"] or combination.get("model", "default"),
                        request_id=attempt_request_id,
                        prompt_tokens=meta["prompt_tokens"],
                        completion_tokens=meta["completion_tokens"],
                        total_tokens=meta.get("total_tokens"),
                        cached_input_tokens=meta["cached_input_tokens"],
                        latency_ms=latency_ms,
                        success=True,
                        credential_source=resolved_source,
                        credits_consumed=credits_used,
                        billing_period_start=billing_period_start,
                        fallback_used=fallback_used,
                        fallback_from_provider_id=fallback_from_provider_id,
                        fallback_reason=fallback_reason,
                    )
                except InsufficientCreditsError:
                    raise
                except Exception as usage_exc:
                    logger.warning("Failed to record AI provider usage: %s", usage_exc)
                return (
                    res,
                    None,
                )

            except InsufficientCreditsError:
                raise
            except Exception as exc:
                latency_ms = int((time.perf_counter() - t0) * 1000)
                classified = classify_provider_error(exc)

                if not classified.retryable or retries <= 0:
                    try:
                        from app.services.ai_usage_service import record_ai_usage
                        record_ai_usage(
                            provider=provider,
                            provider_id=resolved_provider_id,
                            model=combination.get("model", "default"),
                            request_id=attempt_request_id,
                            latency_ms=latency_ms,
                            success=False,
                            credits_consumed=0,
                            credential_source=resolved_source,
                            error_category=classified.category,
                            error_message=str(exc),
                            rate_limited=(classified.category in ("rate_limited", "quota_exhausted", "quota")),
                            fallback_used=fallback_used,
                            fallback_from_provider_id=fallback_from_provider_id,
                            fallback_reason=fallback_reason,
                        )
                    except Exception as usage_exc:
                        logger.warning("Failed to record failed AI provider usage: %s", usage_exc)
                    return (
                        None,
                        {
                            "provider": provider,
                            "category": classified.category,
                        },
                    )

                retries -= 1

                if self.config.retry_delay_seconds:
                    self.sleep(self.config.retry_delay_seconds)


_default_manager = None


def get_provider_manager():
    global _default_manager

    if _default_manager is None:
        _default_manager = ProviderManager()

    return _default_manager


def reset_provider_manager():
    global _default_manager
    _default_manager = None
