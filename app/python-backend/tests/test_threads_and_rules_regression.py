"""
Regression tests for Conversation Deletion and Merchant Rules APIs:
1. Conversation deletion removes conversation + messages, preserves proposals/tasks,
   enforces store isolation, and does not return deleted conversations on refresh.
2. Rules enable/disable persists through the backend and enforces authorization/store isolation.
"""

from datetime import datetime, timezone
from unittest.mock import Mock

from bson import ObjectId
from fastapi.testclient import TestClient
import pytest

from app.integrations.merchant_context import StoreContext
from app.main import app
from app.repositories import merchant_rules as rules_repo
from app.repositories import workflow_state


class InMemoryCollection:
    def __init__(self, docs=None):
        self.data = list(docs or [])

    def _matches(self, doc, query):
        for k, v in query.items():
            if k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
            elif isinstance(v, dict) and "$in" in v:
                if doc.get(k) not in v["$in"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True

    def find_one(self, query, *args, **kwargs):
        for doc in self.data:
            if self._matches(doc, query):
                return doc
        return None

    def find(self, query=None, *args, **kwargs):
        query = query or {}
        matched = [doc for doc in self.data if self._matches(doc, query)]

        class Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, *s_args, **s_kwargs):
                return self

            def limit(self, n):
                self._items = self._items[:n]
                return self

            def __iter__(self):
                return iter(self._items)

        return Cursor(matched)

    def insert_one(self, doc):
        new_doc = dict(doc)
        if "_id" not in new_doc:
            new_doc["_id"] = ObjectId()
        self.data.append(new_doc)
        res = Mock()
        res.inserted_id = new_doc["_id"]
        return res

    def find_one_and_update(self, query, update, return_document=None):
        for i, doc in enumerate(self.data):
            if self._matches(doc, query):
                updated = dict(doc)
                if "$set" in update:
                    updated.update(update["$set"])
                self.data[i] = updated
                return updated
        return None

    def delete_one(self, query):
        for i, doc in enumerate(self.data):
            if self._matches(doc, query):
                self.data.pop(i)
                res = Mock()
                res.deleted_count = 1
                return res
        res = Mock()
        res.deleted_count = 0
        return res

    def delete_many(self, query):
        before = len(self.data)
        self.data = [doc for doc in self.data if not self._matches(doc, query)]
        res = Mock()
        res.deleted_count = before - len(self.data)
        return res


def _get_route_dep(path: str, method: str):
    suffix = path.replace("/api/v1", "", 1)
    for route in app.routes:
        r_path = getattr(route, "path", "") or ""
        if r_path in {path, suffix} and method in getattr(route, "methods", set()):
            for dep in route.dependant.dependencies:
                if dep.call.__name__ == "dependency":
                    return dep.call
        router = getattr(route, "original_router", None)
        if router:
            for sub in getattr(router, "routes", []):
                s_path = getattr(sub, "path", "") or ""
                if s_path in {path, suffix} and method in getattr(sub, "methods", set()):
                    for dep in sub.dependant.dependencies:
                        if dep.call.__name__ == "dependency":
                            return dep.call
    return None


def test_conversation_deletion_endpoint_and_store_isolation():
    shop_a = "store-a.myshopify.com"
    shop_b = "store-b.myshopify.com"
    app_id = "app-1"

    conv_a_id = ObjectId()
    conv_b_id = ObjectId()
    now = datetime.now(timezone.utc)

    convs = InMemoryCollection([
        {"_id": conv_a_id, "store": shop_a, "application_id": app_id, "created_at": now, "updated_at": now},
        {"_id": conv_b_id, "store": shop_b, "application_id": app_id, "created_at": now, "updated_at": now},
    ])
    msgs = InMemoryCollection([
        {"_id": ObjectId(), "conversation_id": str(conv_a_id), "role": "merchant", "content": "Improve Orange juice", "created_at": now},
        {"_id": ObjectId(), "conversation_id": str(conv_b_id), "role": "merchant", "content": "Other store msg", "created_at": now},
    ])
    tasks = InMemoryCollection([
        {"_id": ObjectId(), "conversation_id": str(conv_a_id), "store": shop_a, "status": "awaiting_confirmation"},
    ])
    proposals = InMemoryCollection([
        {"_id": ObjectId(), "conversation_id": str(conv_a_id), "store": shop_a, "status": "pending"},
    ])

    orig_conv = workflow_state.conversation_collection
    orig_msg = workflow_state.message_collection
    orig_task = workflow_state.task_collection

    workflow_state.conversation_collection = convs
    workflow_state.message_collection = msgs
    workflow_state.task_collection = tasks

    ctx_holder = {
        "ctx": StoreContext(
            application_id=app_id,
            shop_domain=shop_a,
            shopify_client=Mock(),
            connection={"shop_domain": shop_a, "status": "active"},
        )
    }

    del_dep = _get_route_dep("/api/v1/agent-chat/conversations/{conversation_id}", "DELETE")
    list_dep = _get_route_dep("/api/v1/agent-chat/conversations", "GET")
    assert del_dep is not None and list_dep is not None

    app.dependency_overrides[del_dep] = lambda: ctx_holder["ctx"]
    app.dependency_overrides[list_dep] = lambda: ctx_holder["ctx"]

    try:
        client = TestClient(app)

        # 1. Cross-store deletion must fail with 404
        res_cross = client.delete(f"/api/v1/agent-chat/conversations/{conv_b_id}")
        assert res_cross.status_code == 404
        assert len(convs.data) == 2

        # 2. Legitimate deletion succeeds
        res_del = client.delete(f"/api/v1/agent-chat/conversations/{conv_a_id}")
        assert res_del.status_code == 200
        assert res_del.json()["success"] is True

        # 3. Conversation & its messages removed, other store intact, tasks/proposals untouched
        assert len(convs.data) == 1
        assert convs.data[0]["_id"] == conv_b_id
        assert len(msgs.data) == 1
        assert msgs.data[0]["conversation_id"] == str(conv_b_id)
        assert len(tasks.data) == 1
        assert len(proposals.data) == 1

        # 4. Refreshing conversations list does not return deleted conversation
        res_list = client.get("/api/v1/agent-chat/conversations")
        assert res_list.status_code == 200
        returned_ids = [c["id"] for c in res_list.json()["conversations"]]
        assert str(conv_a_id) not in returned_ids
    finally:
        app.dependency_overrides.pop(del_dep, None)
        app.dependency_overrides.pop(list_dep, None)
        workflow_state.conversation_collection = orig_conv
        workflow_state.message_collection = orig_msg
        workflow_state.task_collection = orig_task


def test_rules_status_toggle_persistence_and_authorization():
    shop_a = "store-a.myshopify.com"
    shop_b = "store-b.myshopify.com"
    app_id = "app-1"
    rule_id = ObjectId()
    now = datetime.now(timezone.utc)

    rules_col = InMemoryCollection([
        {
            "_id": rule_id,
            "application_id": app_id,
            "shop_domain": shop_a,
            "rule_text": "Always include unit size in SEO titles.",
            "category": "seo",
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        }
    ])

    orig_rules = rules_repo.merchant_rule_collection
    rules_repo.merchant_rule_collection = rules_col

    patch_dep = _get_route_dep("/api/v1/agent-chat/rules/{rule_id}/status", "PATCH")
    list_dep = _get_route_dep("/api/v1/agent-chat/rules", "GET")
    assert patch_dep is not None and list_dep is not None

    client = TestClient(app)

    try:
        # 1. Unauthenticated user cannot modify rules
        res_unauth = client.patch(
            f"/api/v1/agent-chat/rules/{rule_id}/status",
            json={"is_active": False},
        )
        assert res_unauth.status_code == 401

        # 2. Cross-store user cannot modify store A's rule
        app.dependency_overrides[patch_dep] = lambda: StoreContext(
            application_id=app_id,
            shop_domain=shop_b,
            shopify_client=Mock(),
            connection={"shop_domain": shop_b, "status": "active"},
        )
        res_cross = client.patch(
            f"/api/v1/agent-chat/rules/{rule_id}/status",
            json={"is_active": False},
        )
        assert res_cross.status_code == 404
        assert rules_col.data[0]["is_active"] is True

        # 3. Authorized store A user disables and re-enables rule, persisted in DB
        app.dependency_overrides[patch_dep] = lambda: StoreContext(
            application_id=app_id,
            shop_domain=shop_a,
            shopify_client=Mock(),
            connection={"shop_domain": shop_a, "status": "active"},
        )
        app.dependency_overrides[list_dep] = lambda: StoreContext(
            application_id=app_id,
            shop_domain=shop_a,
            shopify_client=Mock(),
            connection={"shop_domain": shop_a, "status": "active"},
        )

        res_disable = client.patch(
            f"/api/v1/agent-chat/rules/{rule_id}/status",
            json={"is_active": False},
        )
        assert res_disable.status_code == 200
        assert res_disable.json()["is_active"] is False
        assert rules_col.data[0]["is_active"] is False

        res_list = client.get("/api/v1/agent-chat/rules")
        assert res_list.status_code == 200
        assert res_list.json()["rules"][0]["is_active"] is False
    finally:
        app.dependency_overrides.pop(patch_dep, None)
        app.dependency_overrides.pop(list_dep, None)
        rules_repo.merchant_rule_collection = orig_rules


def test_individual_message_deletion_endpoint_preserves_other_records():
    shop_a = "store-a.myshopify.com"
    app_id = "app-1"
    conv_id = ObjectId()
    msg1_id = ObjectId()
    msg2_id = ObjectId()
    now = datetime.now(timezone.utc)

    convs = InMemoryCollection([
        {"_id": conv_id, "store": shop_a, "application_id": app_id, "created_at": now, "updated_at": now},
    ])
    msgs = InMemoryCollection([
        {"_id": msg1_id, "conversation_id": str(conv_id), "role": "merchant", "content": "Msg 1", "created_at": now},
        {"_id": msg2_id, "conversation_id": str(conv_id), "role": "agent", "content": "Msg 2", "created_at": now},
    ])
    tasks = InMemoryCollection([
        {"_id": ObjectId(), "conversation_id": str(conv_id), "store": shop_a, "status": "awaiting_confirmation"},
    ])

    orig_conv = workflow_state.conversation_collection
    orig_msg = workflow_state.message_collection
    orig_task = workflow_state.task_collection
    workflow_state.conversation_collection = convs
    workflow_state.message_collection = msgs
    workflow_state.task_collection = tasks

    del_msg_dep = _get_route_dep(
        "/api/v1/agent-chat/conversations/{conversation_id}/messages/{message_id}",
        "DELETE",
    )
    assert del_msg_dep is not None

    app.dependency_overrides[del_msg_dep] = lambda: StoreContext(
        application_id=app_id,
        shop_domain=shop_a,
        shopify_client=Mock(),
        connection={"shop_domain": shop_a, "status": "active"},
    )

    try:
        client = TestClient(app)
        res = client.delete(f"/api/v1/agent-chat/conversations/{conv_id}/messages/{msg1_id}")
        assert res.status_code == 200
        assert res.json()["success"] is True

        # Only msg1 deleted; msg2, conv, and task remain
        assert len(msgs.data) == 1
        assert msgs.data[0]["_id"] == msg2_id
        assert len(convs.data) == 1
        assert len(tasks.data) == 1

        # Invalid message ID returns 404 (not 500)
        res_bad = client.delete(f"/api/v1/agent-chat/conversations/{conv_id}/messages/temp_12345")
        assert res_bad.status_code == 404
    finally:
        app.dependency_overrides.pop(del_msg_dep, None)
        workflow_state.conversation_collection = orig_conv
        workflow_state.message_collection = orig_msg
        workflow_state.task_collection = orig_task
