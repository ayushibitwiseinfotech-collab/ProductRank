"""Reliability tests for BulkJobService.process_next_batch()."""

import asyncio
import os
from types import SimpleNamespace

os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from bson import ObjectId
import pytest

from app.catalog_expansion.reliability.guards import IdempotencyGuard, compute_backoff_seconds
from app.services import bulk_job_service as bjs_mod
from app.services.bulk_job_service import BulkJobService


def run_coroutine(coro):
    """Drive a coroutine to completion without socket-bound event loops."""
    result = None
    while True:
        try:
            sub = coro.send(result)
            if hasattr(sub, "send"):
                result = run_coroutine(sub)
            else:
                result = sub
        except StopIteration as exc:
            return exc.value


class _FakeMongoCollection:
    def __init__(self):
        self.docs: list[dict] = []

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for k, v in query.items():
            if isinstance(v, dict):
                if "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        return False
                elif "$ne" in v:
                    if doc.get(k) == v["$ne"]:
                        return False
                else:
                    if doc.get(k) != v:
                        return False
            else:
                if doc.get(k) != v:
                    return False
        return True

    def insert_one(self, doc: dict):
        d = dict(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        self.docs.append(d)
        return SimpleNamespace(inserted_id=d["_id"])

    def find_one(self, query: dict):
        for d in self.docs:
            if self._matches(d, query):
                return dict(d)
        return None

    def update_one(self, query: dict, update: dict):
        matched = 0
        for d in self.docs:
            if self._matches(d, query):
                if "$set" in update:
                    d.update(update["$set"])
                matched += 1
                break
        return SimpleNamespace(matched_count=matched, modified_count=matched)


@pytest.fixture
def fake_collections(monkeypatch):
    jobs_col = _FakeMongoCollection()
    proposals_col = _FakeMongoCollection()
    sleep_calls: list[float] = []

    async def _fake_gather(*coros, return_exceptions=False):
        results = []
        for c in coros:
            results.append(await c)
        return results

    async def _fake_sleep(delay):
        sleep_calls.append(delay)

    monkeypatch.setattr(bjs_mod, "bulk_job_collection", jobs_col)
    monkeypatch.setattr(bjs_mod, "proposal_collection", proposals_col)
    monkeypatch.setattr(bjs_mod.asyncio, "gather", _fake_gather)
    monkeypatch.setattr(bjs_mod.asyncio, "sleep", _fake_sleep)
    return SimpleNamespace(jobs=jobs_col, proposals=proposals_col, sleep_calls=sleep_calls)


def _make_job(
    store: str = "ayusplash.myshopify.com",
    application_id: str = "app_1",
    product_ids: list[str] | None = None,
    batch_size: int = 10,
) -> dict:
    pids = product_ids or ["gid://shopify/Product/1"]
    return BulkJobService.create_or_resume_bulk_job(
        task_id=f"task_{ObjectId()}",
        conversation_id=f"conv_{ObjectId()}",
        store=store,
        application_id=application_id,
        improvement_type="seo",
        target_fields=["seo"],
        candidates=[{"product_id": pid, "product_title": f"Title {pid}"} for pid in pids],
        batch_size=batch_size,
    )


def _ok_proposal(
    product_id: str,
    proposals_col: _FakeMongoCollection | None = None,
    *,
    store: str = "ayusplash.myshopify.com",
    application_id: str = "app_1",
) -> dict:
    doc = {
        "product_id": product_id,
        "product_title": f"Title {product_id}",
        "store": store,
        "application_id": application_id,
        "improvement_type": "seo",
        "target_fields": ["seo"],
        "approval_status": "pending",
        "proposed_updates": {"seo": {"title": f"SEO {product_id}"}},
    }
    if proposals_col is not None:
        res = proposals_col.insert_one(doc)
        doc["proposal_id"] = str(res.inserted_id)
    else:
        doc["proposal_id"] = str(ObjectId())
    return doc


def test_concurrent_attempts_same_job_blocked_and_released(fake_collections):
    guard = IdempotencyGuard()
    job = _make_job(product_ids=["gid://shopify/Product/1"])

    class _PauseAwaitable:
        def __init__(self):
            self._done = False

        def __await__(self):
            if not self._done:
                self._done = True
                yield "paused"
            return None

    async def slow_creator(pid, **kwargs):
        await _PauseAwaitable()
        return _ok_proposal(pid, fake_collections.proposals)

    coro1 = BulkJobService.process_next_batch(
        job["job_id"],
        create_proposal_fn=slow_creator,
        guard=guard,
    )
    # Advance coro1 until it suspends inside slow_creator while holding the guard
    marker = coro1.send(None)
    assert marker == "paused"

    # Second concurrent attempt on the same job must be blocked
    res2 = run_coroutine(
        BulkJobService.process_next_batch(
            job["job_id"],
            create_proposal_fn=slow_creator,
            guard=guard,
        )
    )
    assert res2["started"] is False
    assert res2["reason"] == "duplicate_active_job"
    assert res2["batch_proposals"] == []

    # Resume first attempt to completion
    with pytest.raises(StopIteration) as exc_info:
        coro1.send(None)
    res1 = exc_info.value.value
    assert res1["started"] is True
    assert res1["counts"]["completed"] == 1

    # Guard is released after completion
    assert guard.acquire("ayusplash.myshopify.com", "app_1", "bulk_process_next_batch", job["job_id"]) is True
    guard.release("ayusplash.myshopify.com", "app_1", "bulk_process_next_batch", job["job_id"])


def test_different_stores_process_independently(fake_collections):
    guard = IdempotencyGuard()
    job_a = _make_job(store="store-a.myshopify.com", application_id="app_1", product_ids=["gid://shopify/Product/10"])
    job_b = _make_job(store="store-b.myshopify.com", application_id="app_1", product_ids=["gid://shopify/Product/20"])

    # Pre-acquire store-a's guard on job_a to simulate active processing on store-a
    assert guard.acquire("store-a.myshopify.com", "app_1", "bulk_process_next_batch", job_a["job_id"]) is True
    try:
        async def creator(pid, **kwargs):
            return _ok_proposal(pid, fake_collections.proposals)

        res_b = run_coroutine(
            BulkJobService.process_next_batch(
                job_b["job_id"],
                create_proposal_fn=creator,
                guard=guard,
            )
        )
        assert res_b["started"] is True
        assert res_b["counts"]["completed"] == 1
    finally:
        guard.release("store-a.myshopify.com", "app_1", "bulk_process_next_batch", job_a["job_id"])


def test_transient_failure_retries_with_backoff_and_succeeds(fake_collections):
    job = _make_job(product_ids=["gid://shopify/Product/1"])
    attempts = {"count": 0}

    async def flaky_creator(pid, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TimeoutError("HTTP 429 rate limit exceeded")
        return _ok_proposal(pid, fake_collections.proposals)

    res = run_coroutine(
        BulkJobService.process_next_batch(
            job["job_id"],
            create_proposal_fn=flaky_creator,
            max_transient_retries=2,
        )
    )
    assert res["started"] is True
    assert attempts["count"] == 2
    assert fake_collections.sleep_calls == [compute_backoff_seconds(0)]
    assert res["counts"]["completed"] == 1
    assert res["counts"]["failed"] == 0


def test_permanent_failure_does_not_retry_or_sleep(fake_collections):
    job = _make_job(product_ids=["gid://shopify/Product/1"])
    attempts = {"count": 0}

    async def perm_fail_creator(pid, **kwargs):
        attempts["count"] += 1
        raise ValueError("HTTP 403 missing_scope write_products")

    res = run_coroutine(
        BulkJobService.process_next_batch(
            job["job_id"],
            create_proposal_fn=perm_fail_creator,
            max_transient_retries=2,
        )
    )
    assert res["started"] is True
    assert attempts["count"] == 1
    assert fake_collections.sleep_calls == []
    assert res["counts"]["failed"] == 1
    assert res["batch_proposals"][0]["failure_classification"] == "permanent"
    assert res["batch_proposals"][0]["attempts"] == 1


def test_partial_batch_success_and_failure_preserves_both(fake_collections):
    job = _make_job(
        product_ids=[
            "gid://shopify/Product/1",
            "gid://shopify/Product/2",
            "gid://shopify/Product/3",
        ],
        batch_size=3,
    )

    async def mixed_creator(pid, **kwargs):
        if pid.endswith("/2"):
            raise PermissionError("401 Unauthorized")
        return _ok_proposal(pid, fake_collections.proposals)

    res = run_coroutine(
        BulkJobService.process_next_batch(
            job["job_id"],
            create_proposal_fn=mixed_creator,
        )
    )
    assert res["counts"]["completed"] == 2
    assert res["counts"]["failed"] == 1
    assert res["job"]["completed_product_ids"] == ["gid://shopify/Product/1", "gid://shopify/Product/3"]
    assert res["job"]["failed_product_ids"] == ["gid://shopify/Product/2"]
    assert res["job"]["status"] == "completed"


def test_retry_adopts_partially_persisted_pending_proposal_without_duplicate(fake_collections):
    job = _make_job(product_ids=["gid://shopify/Product/1"])
    attempts = {"count": 0}

    async def partial_persist_then_timeout(pid, **kwargs):
        attempts["count"] += 1
        # Simulate proposal persisted before transient error raised
        _ok_proposal(pid, fake_collections.proposals)
        raise TimeoutError("504 gateway timeout after insert")

    res = run_coroutine(
        BulkJobService.process_next_batch(
            job["job_id"],
            create_proposal_fn=partial_persist_then_timeout,
            max_transient_retries=1,
        )
    )
    assert attempts["count"] == 1
    assert res["counts"]["completed"] == 1
    assert len(fake_collections.proposals.docs) == 1
    assert fake_collections.sleep_calls == [compute_backoff_seconds(0)]


def test_interrupted_batch_recovery_no_duplicate_proposals_after_resume(fake_collections):
    job = _make_job(
        product_ids=["gid://shopify/Product/1", "gid://shopify/Product/2"],
        batch_size=2,
    )
    created_calls: list[str] = []

    async def interrupting_creator(pid, **kwargs):
        created_calls.append(pid)
        if pid.endswith("/1"):
            return _ok_proposal(pid, fake_collections.proposals)
        raise asyncio.CancelledError("worker interrupted")

    # First run is interrupted before bulk_job_collection.update_one advances current_index
    with pytest.raises(asyncio.CancelledError):
        run_coroutine(
            BulkJobService.process_next_batch(
                job["job_id"],
                create_proposal_fn=interrupting_creator,
            )
        )

    assert len(fake_collections.proposals.docs) == 1
    stored_job = fake_collections.jobs.find_one({"_id": ObjectId(job["job_id"])})
    assert stored_job["current_index"] == 0

    # Resume with healthy creator: Product/1 must be adopted from DB, only Product/2 created
    healthy_calls: list[str] = []

    async def healthy_creator(pid, **kwargs):
        healthy_calls.append(pid)
        return _ok_proposal(pid, fake_collections.proposals)

    resumed = run_coroutine(
        BulkJobService.process_next_batch(
            job["job_id"],
            create_proposal_fn=healthy_creator,
        )
    )
    assert resumed["started"] is True
    assert resumed["counts"]["completed"] == 2
    assert len(fake_collections.proposals.docs) == 2
    # Product/1 was adopted from DB on resume; only Product/2 was created
    assert healthy_calls == ["gid://shopify/Product/2"]


def test_guard_released_after_unhandled_exception_and_cancellation(fake_collections, monkeypatch):
    guard = IdempotencyGuard()
    job = _make_job(product_ids=["gid://shopify/Product/1"])

    async def boom_gather(*coros, return_exceptions=False):
        for c in coros:
            c.close()
        raise RuntimeError("unexpected db outage")

    monkeypatch.setattr(bjs_mod.asyncio, "gather", boom_gather)

    with pytest.raises(RuntimeError, match="unexpected db outage"):
        run_coroutine(
            BulkJobService.process_next_batch(
                job["job_id"],
                create_proposal_fn=lambda pid, **kw: None,
                guard=guard,
            )
        )

    # Guard must have been released in finally
    assert guard.acquire("ayusplash.myshopify.com", "app_1", "bulk_process_next_batch", job["job_id"]) is True
    guard.release("ayusplash.myshopify.com", "app_1", "bulk_process_next_batch", job["job_id"])

    # Now test cancellation propagation and guard release
    async def cancel_creator(pid, **kwargs):
        raise asyncio.CancelledError("cancelled by caller")

    async def seq_gather(*coros, return_exceptions=False):
        return [await c for c in coros]

    monkeypatch.setattr(bjs_mod.asyncio, "gather", seq_gather)

    with pytest.raises(asyncio.CancelledError):
        run_coroutine(
            BulkJobService.process_next_batch(
                job["job_id"],
                create_proposal_fn=cancel_creator,
                guard=guard,
            )
        )

    assert guard.acquire("ayusplash.myshopify.com", "app_1", "bulk_process_next_batch", job["job_id"]) is True
    guard.release("ayusplash.myshopify.com", "app_1", "bulk_process_next_batch", job["job_id"])
