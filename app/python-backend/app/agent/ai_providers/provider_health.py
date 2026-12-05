"""Thread-safe provider and key cooldown tracking."""

import hashlib
import threading
import time


class ProviderHealth:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._provider_cooldowns = {}
        self._provider_reasons = {}
        self._key_cooldowns = {}
        self._model_cooldowns = {}

    @staticmethod
    def _key_id(key):
        return hashlib.sha256(str(key or "").encode("utf-8")).hexdigest()

    @staticmethod
    def _scope_id(scope):
        clean = str(scope or "").strip().lower()
        return clean or "platform"

    def provider_available(self, provider, scope=None):
        s_id = self._scope_id(scope)
        with self._lock:
            now = self._clock()
            expires_at = self._provider_cooldowns.get((s_id, provider), 0)
            if expires_at <= now:
                self._provider_cooldowns.pop((s_id, provider), None)
                self._provider_reasons.pop((s_id, provider), None)
                return True
            return False

    def provider_cooldown_reason(self, provider, scope=None):
        s_id = self._scope_id(scope)
        with self._lock:
            now = self._clock()
            expires_at = self._provider_cooldowns.get((s_id, provider), 0)
            if expires_at <= now:
                self._provider_cooldowns.pop((s_id, provider), None)
                self._provider_reasons.pop((s_id, provider), None)
                return None
            return self._provider_reasons.get((s_id, provider))

    def key_available(self, provider, key, scope=None):
        s_id = self._scope_id(scope)
        with self._lock:
            return self._key_cooldowns.get(
                (s_id, provider, self._key_id(key)), 0
            ) <= self._clock()

    def model_available(self, provider, model, scope=None, api_key=None):
        s_id = self._scope_id(scope)
        k_id = self._key_id(api_key) if api_key else ""
        with self._lock:
            return self._model_cooldowns.get((s_id, provider, k_id, model), 0) <= self._clock()

    def mark_provider_unavailable(self, provider, cooldown_seconds, scope=None, reason=None):
        s_id = self._scope_id(scope)
        with self._lock:
            self._provider_cooldowns[(s_id, provider)] = (
                self._clock() + max(0, cooldown_seconds)
            )
            if reason is not None:
                self._provider_reasons[(s_id, provider)] = str(reason)

    def mark_key_unavailable(self, provider, key, cooldown_seconds, scope=None):
        s_id = self._scope_id(scope)
        with self._lock:
            self._key_cooldowns[(s_id, provider, self._key_id(key))] = (
                self._clock() + max(0, cooldown_seconds)
            )

    def mark_model_unavailable(self, provider, model, cooldown_seconds, scope=None, api_key=None):
        s_id = self._scope_id(scope)
        k_id = self._key_id(api_key) if api_key else ""
        with self._lock:
            self._model_cooldowns[(s_id, provider, k_id, model)] = (
                self._clock() + max(0, cooldown_seconds)
            )

    def mark_provider_healthy(self, provider, scope=None):
        s_id = self._scope_id(scope)
        with self._lock:
            self._provider_cooldowns.pop((s_id, provider), None)
            self._provider_reasons.pop((s_id, provider), None)

    def mark_key_healthy(self, provider, key, scope=None):
        s_id = self._scope_id(scope)
        with self._lock:
            self._key_cooldowns.pop((s_id, provider, self._key_id(key)), None)

    def mark_model_healthy(self, provider, model, scope=None, api_key=None):
        s_id = self._scope_id(scope)
        k_id = self._key_id(api_key) if api_key else ""
        with self._lock:
            self._model_cooldowns.pop((s_id, provider, k_id, model), None)
