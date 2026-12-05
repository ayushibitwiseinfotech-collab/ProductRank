import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.catalog_expansion.reliability.guards import (
    BulkBatchTracker,
    IdempotencyGuard,
    classify_failure,
    compute_backoff_seconds,
)


def test_classify_failure_transient_vs_permanent():
    assert classify_failure(TimeoutError("request timed out")) == "transient"
    assert classify_failure(RuntimeError("HTTP 429 Too Many Requests")) == "transient"
    assert classify_failure(ValueError("invalid SKU")) == "permanent"
    assert classify_failure(RuntimeError("HTTP 401 Unauthorized")) == "permanent"


def test_compute_backoff_seconds_is_bounded():
    assert compute_backoff_seconds(0, base=0.5, cap=4.0) == 0.5
    assert compute_backoff_seconds(1, base=0.5, cap=4.0) == 1.0
    assert compute_backoff_seconds(5, base=0.5, cap=4.0) == 4.0


def test_idempotency_guard_prevents_duplicate_active_jobs_and_isolates_stores():
    guard = IdempotencyGuard()
    assert guard.acquire("ayusplash.myshopify.com", "app_1", "sku_audit", "batch_1") is True
    assert guard.acquire("ayusplash.myshopify.com", "app_1", "sku_audit", "batch_1") is False
    # Different store or application is isolated
    assert guard.acquire("other.myshopify.com", "app_1", "sku_audit", "batch_1") is True
    guard.release("ayusplash.myshopify.com", "app_1", "sku_audit", "batch_1")
    assert guard.acquire("ayusplash.myshopify.com", "app_1", "sku_audit", "batch_1") is True


def test_bulk_batch_tracker_preserves_partial_success_and_cancellation():
    tracker = BulkBatchTracker()
    tracker.record_success("prod_1")
    tracker.record_failure("prod_2", TimeoutError("504 gateway timeout"))
    tracker.cancel()
    tracker.record_skip("prod_3")

    summary = tracker.summary()
    assert summary["cancelled"] is True
    assert summary["succeeded_count"] == 1
    assert summary["failed_count"] == 1
    assert summary["skipped_count"] == 1
    assert summary["failed"][0]["classification"] == "transient"


def test_run_guarded_batch_retries_transient_once_and_does_not_retry_permanent():
    from app.catalog_expansion.reliability.bulk_runner import run_guarded_batch

    attempts = {"p1": 0, "p2": 0}

    def worker(item_id: str):
        attempts[item_id] += 1
        if item_id == "p1" and attempts[item_id] == 1:
            raise TimeoutError("transient 504")
        if item_id == "p2":
            raise ValueError("permanent invalid")

    res = run_guarded_batch(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_productrank_frontend",
        operation="sku_audit",
        batch_id="b1",
        items=["p1", "p2"],
        worker=worker,
        max_transient_retries=1,
    )
    assert res["started"] is True
    assert attempts["p1"] == 2
    assert attempts["p2"] == 1
    assert res["succeeded"] == ["p1"]
    assert res["failed_count"] == 1
    assert res["failed"][0]["item_id"] == "p2"
