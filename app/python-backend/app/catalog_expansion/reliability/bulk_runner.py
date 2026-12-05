"""Reliability wrapper integrating catalog_expansion guards with BulkJobService."""

from __future__ import annotations

from typing import Any, Callable

from app.catalog_expansion.reliability.guards import (
    BulkBatchTracker,
    IdempotencyGuard,
    classify_failure,
    compute_backoff_seconds,
)


_DEFAULT_GUARD = IdempotencyGuard()


def run_guarded_batch(
    *,
    shop_domain: str,
    application_id: str,
    operation: str,
    batch_id: str,
    items: list[str],
    worker: Callable[[str], Any],
    guard: IdempotencyGuard | None = None,
    max_transient_retries: int = 1,
) -> dict[str, Any]:
    """Execute a batch with active-job idempotency, bounded transient retries, and partial-failure tracking."""
    active_guard = guard or _DEFAULT_GUARD
    if not active_guard.acquire(shop_domain, application_id, operation, batch_id):
        return {
            "started": False,
            "reason": "duplicate_active_job",
            "shop_domain": shop_domain,
            "application_id": application_id,
            "batch_id": batch_id,
        }

    tracker = BulkBatchTracker()
    try:
        for item_id in items:
            if tracker.cancelled:
                tracker.record_skip(item_id)
                continue

            attempt = 0
            while True:
                try:
                    worker(item_id)
                    tracker.record_success(item_id)
                    break
                except Exception as exc:
                    if classify_failure(exc) == "transient" and attempt < max_transient_retries:
                        attempt += 1
                        _ = compute_backoff_seconds(attempt - 1)
                        continue
                    tracker.record_failure(item_id, exc)
                    break
        return {"started": True, **tracker.summary()}
    finally:
        active_guard.release(shop_domain, application_id, operation, batch_id)
