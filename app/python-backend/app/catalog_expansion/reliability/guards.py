"""Reliability guards for catalog_expansion workflows.

Reuses existing BulkJobService, ProviderManager, ShopifyClient, and audit_history
without introducing a separate job system or retry framework.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any


_TRANSIENT_MARKERS = (
    "timeout",
    "timed out",
    "rate limit",
    "too many requests",
    "429",
    "502",
    "503",
    "504",
    "temporarily_unavailable",
    "connection reset",
    "connection aborted",
)

_PERMANENT_MARKERS = (
    "400",
    "401",
    "403",
    "404",
    "422",
    "unauthorized",
    "forbidden",
    "missing_scope",
    "invalid",
    "not found",
)


def classify_failure(exc: BaseException | str) -> str:
    """Classify an exception or error message as 'transient' or 'permanent'."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "transient"
    if isinstance(exc, (ValueError, PermissionError, KeyError, TypeError)):
        return "permanent"

    msg = str(exc).lower()
    if any(marker in msg for marker in _TRANSIENT_MARKERS):
        return "transient"
    if any(marker in msg for marker in _PERMANENT_MARKERS):
        return "permanent"
    return "permanent"


def compute_backoff_seconds(attempt: int, *, base: float = 0.5, cap: float = 8.0) -> float:
    """Return bounded exponential backoff in seconds for a 0-based retry attempt."""
    if attempt < 0:
        return 0.0
    delay = base * (2 ** attempt)
    return min(float(delay), float(cap))


class IdempotencyGuard:
    """Thread-safe active-job guard keyed by (shop_domain, application_id, operation, target_id)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: set[tuple[str, str, str, str]] = set()

    @staticmethod
    def make_key(shop_domain: str, application_id: str, operation: str, target_id: str) -> tuple[str, str, str, str]:
        return (
            str(shop_domain or "").strip().lower(),
            str(application_id or "").strip(),
            str(operation or "").strip().lower(),
            str(target_id or "").strip(),
        )

    def acquire(self, shop_domain: str, application_id: str, operation: str, target_id: str) -> bool:
        key = self.make_key(shop_domain, application_id, operation, target_id)
        with self._lock:
            if key in self._active:
                return False
            self._active.add(key)
            return True

    def release(self, shop_domain: str, application_id: str, operation: str, target_id: str) -> None:
        key = self.make_key(shop_domain, application_id, operation, target_id)
        with self._lock:
            self._active.discard(key)


@dataclass
class BulkBatchTracker:
    """Tracks per-item outcomes and supports safe cancellation for bulk operations."""

    cancelled: bool = False
    succeeded: list[str] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def cancel(self) -> None:
        self.cancelled = True

    def record_success(self, item_id: str) -> None:
        self.succeeded.append(item_id)

    def record_failure(self, item_id: str, error: BaseException | str) -> None:
        self.failed.append({
            "item_id": item_id,
            "classification": classify_failure(error),
            "error": str(error),
        })

    def record_skip(self, item_id: str) -> None:
        self.skipped.append(item_id)

    def summary(self) -> dict[str, Any]:
        return {
            "cancelled": self.cancelled,
            "succeeded_count": len(self.succeeded),
            "failed_count": len(self.failed),
            "skipped_count": len(self.skipped),
            "succeeded": list(self.succeeded),
            "failed": list(self.failed),
            "skipped": list(self.skipped),
        }
