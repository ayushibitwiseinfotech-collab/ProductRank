"""Tests for async operation lifecycle, idempotency, monotonic status, and timeout recovery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.api.v1 import agent_chat_routes
from app.integrations.merchant_context import StoreContext
from app.repositories import workflow_state


class _MemTaskCol:
    def __init__(self):
        self.docs = []

    def _match(self, doc, query):
        for k, v in (query or {}).items():
            if doc.get(k) != v:
                return False
        return True

    def find_one(self, query=None):
        for d in self.docs:
            if self._match(d, query):
                return dict(d)
        return None

    def find(self, query=None):
        matched = [dict(d) for d in self.docs if self._match(d, query)]
        return _MemCursor(matched)

    def insert_one(self, doc):
        c = dict(doc)
        c["_id"] = f"65f0000000000000000000{len(self.docs) + 1:02d}"
        self.docs.append(c)
        return SimpleNamespace(inserted_id=c["_id"])

    def update_one(self, query, update, upsert=False):
        for idx, d in enumerate(self.docs):
            if self._match(d, query):
                if "$set" in update:
                    d.update(update["$set"])
                if "$inc" in update:
                    for k, v in update["$inc"].items():
                        d[k] = (d.get(k) or 0) + v
                self.docs[idx] = d
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)


class _MemCursor:
    def __init__(self, items):
        self.items = items

    def sort(self, *args, **kwargs):
        return self

    def limit(self, n):
        self.items = self.items[:n]
        return self

    def __iter__(self):
        return iter(self.items)


@pytest.fixture()
def op_client(monkeypatch):
    col = _MemTaskCol()
    monkeypatch.setattr(workflow_state, "task_collection", col)
    monkeypatch.setattr(workflow_state, "_parse_task_id", lambda tid: str(tid))

    app = FastAPI()
    app.include_router(agent_chat_routes.router, prefix="/api/v1")

    def _ctx():
        return StoreContext(
            application_id="app-1",
            shop_domain="ayusplash.myshopify.com",
            connection=None,
            shopify_client=None,
            store_profile={},
        )

    def _walk_deps(dependant):
        for dep in getattr(dependant, "dependencies", []):
            if callable(dep.call):
                app.dependency_overrides[dep.call] = _ctx
            _walk_deps(dep)

    for route in app.routes:
        if getattr(route, "dependant", None):
            _walk_deps(route.dependant)

    return TestClient(app), col


def test_async_message_idempotency_and_status_polling(op_client, monkeypatch):
    client, col = op_client
    call_count = 0

    async def fake_agent(msg, **kwargs):
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.02)
        return {
            "task_id": "task-audit-1",
            "conversation_id": kwargs.get("conversation_id") or "conv-1",
            "status": "completed",
            "result": {"task_type": "catalog_audit", "message": "Your Shopify catalog audit is complete."},
        }

    monkeypatch.setattr(agent_chat_routes, "validate_conversation", lambda *a, **kw: True)
    monkeypatch.setattr(agent_chat_routes, "create_conversation", lambda *a, **kw: "conv-1")
    monkeypatch.setattr(agent_chat_routes, "classify_message", lambda msg: "catalog_audit")
    monkeypatch.setattr(agent_chat_routes, "run_merchant_agent", fake_agent)

    # First async call
    r1 = client.post(
        "/api/v1/agent-chat/message",
        json={
            "message": "Audit my catalog",
            "conversation_id": "conv-1",
            "async_mode": True,
            "client_request_id": "req-audit-123",
        },
    )
    assert r1.status_code == 200
    op_id = r1.json()["operation_id"]

    # Retry with same client_request_id must return existing operation without calling agent again
    r2 = client.post(
        "/api/v1/agent-chat/message",
        json={
            "message": "Audit my catalog",
            "conversation_id": "conv-1",
            "async_mode": True,
            "client_request_id": "req-audit-123",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["operation_id"] == op_id
    assert call_count == 1

    # Poll operation status and list conversation operations (survives refresh)
    status_resp = client.get(f"/api/v1/agent-chat/operations/{op_id}")
    assert status_resp.status_code == 200
    assert status_resp.json()["operation_status"] in {"running", "completed"}

    conv_ops = client.get("/api/v1/agent-chat/conversations/conv-1/operations")
    assert conv_ops.status_code == 200
    assert len(conv_ops.json()["operations"]) == 1


def test_monotonic_operation_status_never_overwrites_verified_with_failed(op_client):
    _, col = op_client
    op = workflow_state.create_operation(
        conversation_id="conv-2",
        application_id="app-1",
        shop_domain="ayusplash.myshopify.com",
        request_type="proposal_approval",
        proposal_id="prop-1",
        client_request_id="confirm-prop-1",
        operation_status="running",
    )
    workflow_state.update_operation_status(
        op["operation_id"],
        application_id="app-1",
        shop_domain="ayusplash.myshopify.com",
        operation_status="completed",
        execution_status="applied",
        verification_status="verified",
    )
    # Stale failure update must be ignored
    after_stale = workflow_state.update_operation_status(
        op["operation_id"],
        application_id="app-1",
        shop_domain="ayusplash.myshopify.com",
        operation_status="failed",
        error_details="Stale timeout",
    )
    assert after_stale["operation_status"] == "completed"
    assert after_stale["verification_status"] == "verified"
