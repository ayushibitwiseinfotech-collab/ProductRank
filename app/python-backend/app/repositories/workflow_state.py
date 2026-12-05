from datetime import datetime, timezone
import logging

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from app.core.config import settings
from app.db.mongodb import database
from app.agent.workflows.state import ACTIVE_TASK_STATUSES
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

task_collection = database["agent_tasks"]
message_collection = database["agent_messages"]
conversation_collection = database["agent_conversations"]
proposal_collection = database["description_proposals"]


def ensure_workflow_state_indexes():
    """Create indexes required by conversation, message, and task workflows."""
    try:
        conversation_collection.create_index(
            [("store", ASCENDING), ("updated_at", DESCENDING)],
            name="conv_store_updated_at_idx",
        )
        conversation_collection.create_index(
            [("application_id", ASCENDING), ("store", ASCENDING), ("updated_at", DESCENDING)],
            name="conv_app_store_updated_at_idx",
        )
        message_collection.create_index(
            [("conversation_id", ASCENDING), ("created_at", DESCENDING)],
            name="msg_conv_created_at_idx",
        )
        message_collection.create_index(
            [("conversation_id", ASCENDING), ("role", ASCENDING), ("created_at", ASCENDING)],
            name="msg_conv_role_created_at_idx",
        )
        message_collection.create_index(
            [("store", ASCENDING), ("conversation_id", ASCENDING), ("created_at", DESCENDING)],
            name="msg_store_conv_created_at_idx",
        )
        message_collection.create_index(
            [
                ("application_id", ASCENDING),
                ("store", ASCENDING),
                ("conversation_id", ASCENDING),
                ("created_at", DESCENDING),
                ("_id", DESCENDING),
            ],
            name="msg_app_store_conv_created_at_idx",
        )
        task_collection.create_index(
            [("conversation_id", ASCENDING), ("updated_at", DESCENDING)],
            name="task_conv_updated_at_idx",
        )
        task_collection.create_index(
            [("store", ASCENDING), ("status", ASCENDING)],
            name="task_store_status_idx",
        )
        task_collection.create_index(
            [("record_type", ASCENDING), ("client_request_id", ASCENDING), ("store", ASCENDING)],
            name="op_client_request_id_idx",
        )
    except Exception as exc:
        logger.warning("Could not create workflow state indexes: %s", exc)


def _resolve_shop(shop_domain: str | None) -> str | None:
    if not shop_domain:
        return None
    try:
        return normalize_shop_domain(shop_domain)
    except ValueError:
        return str(shop_domain).strip().lower()


def _task_scope_query(object_id, application_id=None, shop_domain=None):
    """
    Enforce task isolation by (application_id, store).

    When shop_domain is provided, strictly matches that store.
    When shop_domain is omitted, preserves legacy fallback to settings.SHOPIFY_STORE_DOMAIN.
    """
    norm_shop = _resolve_shop(shop_domain)
    if norm_shop:
        query = {
            "_id": object_id,
            "store": norm_shop,
        }
    else:
        query = {
            "_id": object_id,
            "$or": [
                {"store": settings.SHOPIFY_STORE_DOMAIN},
                {"store": {"$exists": False}},
            ],
        }

    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    return query


def _conversation_scope_query(object_id, application_id=None, shop_domain=None):
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN
    query = {
        "_id": object_id,
        "store": store,
    }

    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    return query


def current_time():
    return datetime.now(timezone.utc)


def _parse_task_id(task_id: str):
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("Invalid agent task ID.")

    try:
        return ObjectId(task_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid agent task ID.") from exc


def create_conversation(
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> str:
    """Create a persistent merchant conversation scoped to (application_id, store)."""
    now = current_time()
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    document = {
        "store": store,
        "created_at": now,
        "updated_at": now,
    }

    if application_id is not None:
        document["application_id"] = str(application_id).strip()

    result = conversation_collection.insert_one(document)

    return str(result.inserted_id)


def validate_conversation(
    conversation_id: str,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ValueError("Invalid conversation ID.")

    try:
        object_id = ObjectId(conversation_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid conversation ID.") from exc

    conversation = conversation_collection.find_one(
        _conversation_scope_query(object_id, application_id, shop_domain)
    )

    if not conversation:
        raise ValueError("Conversation not found.")

    return conversation


def delete_conversation(
    conversation_id: str,
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> bool:
    """
    Delete a conversation and its messages.
    Strictly verifies ownership and scope before deletion.
    Does NOT delete related tasks or proposals.
    """
    conversation = validate_conversation(conversation_id, application_id, shop_domain)
    c_oid = conversation["_id"]
    cid_str = str(c_oid)

    # Delete all messages belonging to this conversation
    message_collection.delete_many({"conversation_id": cid_str})

    # Delete the conversation itself
    res = conversation_collection.delete_one({"_id": c_oid})
    return res.deleted_count > 0


def delete_all_conversations(application_id=None, shop_domain=None, keep_latest_audit=True) -> dict:
    """Delete all conversations and messages for this store/application only.
    Keeps the newest audit_catalog message so the dashboard summary survives.
    Does NOT delete tasks or proposals."""
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN
    query = {"store": store}
    if application_id is not None:
        query["application_id"] = str(application_id).strip()
    conv_oids = [d["_id"] for d in conversation_collection.find(query, {"_id": 1})]
    if not conv_oids:
        return {"conversations_deleted": 0, "messages_deleted": 0, "audit_messages_kept": 0}
    conv_ids = [str(o) for o in conv_oids]
    msg_filter = {"conversation_id": {"$in": conv_ids}}
    kept = 0
    if keep_latest_audit:
        latest = message_collection.find_one(
            {**msg_filter, "role": "agent", "data.task_type": "audit_catalog"},
            {"_id": 1},
            sort=[("created_at", -1)],
        )
        if latest:
            msg_filter["_id"] = {"$ne": latest["_id"]}
            kept = 1
    msgs = message_collection.delete_many(msg_filter)
    convs = conversation_collection.delete_many({"_id": {"$in": conv_oids}})
    return {
        "conversations_deleted": convs.deleted_count,
        "messages_deleted": msgs.deleted_count,
        "audit_messages_kept": kept,
    }


def delete_message(
    message_id: str,
    conversation_id: str | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> bool:
    """
    Delete an individual message.
    Verifies message ownership through its parent conversation.
    Does NOT delete related tasks or proposals.
    """
    if not isinstance(message_id, str) or not message_id.strip():
        raise ValueError("Invalid message ID.")

    try:
        m_oid = ObjectId(message_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid message ID.") from exc

    msg_doc = message_collection.find_one({"_id": m_oid})
    if not msg_doc:
        raise ValueError("Message not found.")

    parent_cid = msg_doc.get("conversation_id")
    if not parent_cid:
        raise ValueError("Message has no associated conversation.")

    if conversation_id and str(conversation_id).strip() != str(parent_cid).strip():
        raise ValueError("Message does not belong to specified conversation.")

    # Validate ownership of parent conversation
    validate_conversation(parent_cid, application_id, shop_domain)

    res = message_collection.delete_one({"_id": m_oid})
    return res.deleted_count > 0



def get_conversation_messages(
    conversation_id: str,
    limit: int | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
    before_id: str | None = None,
    skip: int = 0,
    include_full_audit: bool = False,
):
    """Return recent messages in chronological order, strictly scoped by store, with pagination support."""
    validate_conversation(conversation_id, application_id, shop_domain)

    effective_limit = settings.CONVERSATION_HISTORY_LIMIT if limit is None else limit
    safe_limit = max(1, min(int(effective_limit), 100))
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    message_query = {
        "conversation_id": conversation_id,
        "store": store,
    }

    if application_id is not None:
        message_query["application_id"] = str(application_id).strip()

    if before_id:
        try:
            message_query["_id"] = {"$lt": ObjectId(before_id)}
        except (InvalidId, TypeError):
            pass

    projection = (
        {
            "_id": 1,
            "role": 1,
            "content": 1,
            "created_at": 1,
            "task_id": 1,
            "data": 1,
        }
        if include_full_audit
        else {
            "data.audit_results": 0,
            "data.result.audit_results": 0,
            "data.candidates": 0,
            "data.result.candidates": 0,
        }
    )

    cursor = (
        message_collection.find(
            message_query,
            projection,
        )
        .sort([
            ("created_at", -1),
            ("_id", -1),
        ])
    )

    if skip > 0:
        cursor = cursor.skip(skip)

    messages = list(cursor.limit(safe_limit))

    messages.reverse()

    # Pre-collect task IDs needing recovery (agent messages only; never attach task results to merchant messages)
    needed_task_ids = set()
    for message in messages:
        if not message.get("data") and message.get("task_id") and message.get("role") != "merchant":
            try:
                needed_task_ids.add(ObjectId(message["task_id"]))
            except Exception:
                pass

    tasks_by_id = {}
    task_proj = (
        {"result": 1, "status": 1}
        if include_full_audit
        else {"result.audit_results": 0, "result.candidates": 0}
    )
    if needed_task_ids:
        try:
            for t in task_collection.find(
                {"_id": {"$in": list(needed_task_ids)}},
                task_proj,
            ):
                tasks_by_id[str(t["_id"])] = t
        except Exception:
            pass

    # Collect proposal IDs needing enrichment
    needed_prop_ids = set()
    for message in messages:
        message["id"] = str(message.pop("_id"))
        data = message.get("data")

        # If an agent message has no structured data but has a task_id, recover result from task.
        # Never attach task results onto merchant messages to prevent duplicate audit rendering.
        if not data and message.get("task_id") and message.get("role") != "merchant":
            task_id_str = str(message["task_id"])
            task_doc = tasks_by_id.get(task_id_str)
            if not task_doc:
                try:
                    task_doc = task_collection.find_one(
                        {"_id": ObjectId(message["task_id"])},
                        {"result": 1, "status": 1},
                    )
                except Exception:
                    pass
            if task_doc and task_doc.get("result"):
                data = task_doc["result"]
                message["data"] = data
                if task_doc.get("status") and not message.get("status"):
                    message["status"] = task_doc["status"]

        if isinstance(data, dict):
            props = data.get("proposals")
            if isinstance(props, list):
                for p in props:
                    if isinstance(p, dict) and p.get("proposal_id"):
                        try:
                            needed_prop_ids.add(ObjectId(p["proposal_id"]))
                        except Exception:
                            pass

    props_by_id = {}
    if needed_prop_ids:
        try:
            for p in proposal_collection.find({"_id": {"$in": list(needed_prop_ids)}}):
                props_by_id[str(p["_id"])] = p
        except Exception:
            pass

    # Batch-fetch existing undo snapshots for verified proposals without undo_snapshot_id
    needed_undo_prop_ids = [
        pid
        for pid, pdoc in props_by_id.items()
        if (
            str(pdoc.get("lifecycle_status") or "").lower() == "verified"
            or pdoc.get("verified") is True
        )
        and not pdoc.get("is_restoration")
        and not pdoc.get("undo_snapshot_id")
    ]
    undo_snaps_by_prop_id = {}
    if needed_undo_prop_ids:
        try:
            from app.db.mongodb import audit_history_collection
            for snap_doc in audit_history_collection.find({
                "record_type": "product_undo",
                "proposal_id": {"$in": needed_undo_prop_ids},
            }):
                p_ref = str(snap_doc.get("proposal_id") or "")
                if p_ref and p_ref not in undo_snaps_by_prop_id:
                    undo_snaps_by_prop_id[p_ref] = snap_doc
        except Exception:
            pass

    for message in messages:
        data = message.get("data")
        if isinstance(data, dict):
            props = data.get("proposals")
            if isinstance(props, list):
                updated_props = []
                for p in props:
                    if isinstance(p, dict) and p.get("proposal_id"):
                        prop_id_str = str(p["proposal_id"])
                        prop_doc = props_by_id.get(prop_id_str)
                        if not prop_doc:
                            try:
                                prop_doc = proposal_collection.find_one({"_id": ObjectId(p["proposal_id"])})
                            except Exception:
                                pass
                        if prop_doc:
                            p_copy = dict(p)
                            p_copy["approval_status"] = prop_doc.get("approval_status", p.get("approval_status"))
                            p_copy["lifecycle_status"] = prop_doc.get("lifecycle_status", p.get("lifecycle_status"))
                            p_copy["status"] = prop_doc.get("lifecycle_status") or prop_doc.get("approval_status")
                            if "verified" in prop_doc:
                                p_copy["verified"] = prop_doc["verified"]
                            if "is_restoration" in prop_doc:
                                p_copy["is_restoration"] = prop_doc["is_restoration"]
                            undo_snapshot_id = prop_doc.get("undo_snapshot_id") or p.get("undo_snapshot_id")
                            restoration_status = prop_doc.get("restoration_status") or p.get("restoration_status")
                            is_verified = (
                                str(prop_doc.get("lifecycle_status") or "").lower() == "verified"
                                or prop_doc.get("verified") is True
                            )
                            if is_verified and not prop_doc.get("is_restoration") and not undo_snapshot_id:
                                try:
                                    from app.repositories.undo_snapshots import create_undo_snapshot
                                    existing_snap = undo_snaps_by_prop_id.get(prop_id_str)
                                    if existing_snap:
                                        undo_snapshot_id = str(existing_snap["_id"])
                                        restoration_status = existing_snap.get("restoration_status") or restoration_status
                                    elif prop_doc.get("current_values") and prop_doc.get("proposed_updates"):
                                        snap = create_undo_snapshot(
                                            shop_domain=prop_doc.get("store") or store,
                                            application_id=prop_doc.get("application_id"),
                                            product_id=str(prop_doc.get("product_id") or ""),
                                            product_title=prop_doc.get("product_title") or "",
                                            product_handle=prop_doc.get("product_handle") or "",
                                            original_values=prop_doc.get("current_values") or {},
                                            proposed_values=prop_doc.get("proposed_updates") or {},
                                            applied_values=prop_doc.get("proposed_updates") or {},
                                            proposal_id=prop_id_str,
                                            approval_reference=prop_id_str,
                                            verification_status="verified",
                                        )
                                        undo_snapshot_id = snap.get("snapshot_id")
                                        restoration_status = snap.get("restoration_status") or "available_to_undo"
                                    if undo_snapshot_id:
                                        proposal_collection.update_one(
                                            {"_id": prop_doc["_id"]},
                                            {"$set": {"undo_snapshot_id": undo_snapshot_id}},
                                        )
                                except Exception:
                                    pass
                            if undo_snapshot_id:
                                p_copy["undo_snapshot_id"] = str(undo_snapshot_id)
                            if restoration_status:
                                p_copy["restoration_status"] = restoration_status
                            updated_props.append(p_copy)
                            continue
                    updated_props.append(p)
                data["proposals"] = updated_props
            # Attach result after proposal enrichment so frontend sees latest Undo metadata
            result_obj = data.get("result") if "result" in data else data
            if not include_full_audit and isinstance(result_obj, dict):
                had_audit_keys = (
                    "audit_results" in result_obj
                    or "candidates" in result_obj
                    or result_obj.get("task_type") in {"audit_catalog", "catalog_audit", "continue_audit"}
                    or bool(result_obj.get("audit_summary"))
                    or bool(result_obj.get("catalog_summary"))
                )
                if "audit_results" in result_obj:
                    result_obj = dict(result_obj)
                    result_obj.pop("audit_results", None)
                if "candidates" in result_obj:
                    result_obj = dict(result_obj)
                    result_obj.pop("candidates", None)
                if had_audit_keys:
                    result_obj = dict(result_obj)
                    result_obj["has_audit_details"] = True
                    result_obj["audit_detail_ref"] = {
                        "conversation_id": conversation_id,
                        "message_id": message["id"],
                    }
            message["result"] = result_obj

    return messages


def get_conversation_message_audit_details(
    conversation_id: str,
    message_id: str,
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
    page: int = 1,
    limit: int = 20,
) -> dict:
    """Retrieve paginated full audit details for a single persisted message with strict store isolation."""
    validate_conversation(conversation_id, application_id, shop_domain)

    if not isinstance(message_id, str) or not message_id.strip():
        raise ValueError("Invalid message ID.")
    try:
        m_oid = ObjectId(message_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid message ID.") from exc

    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN
    query: dict = {
        "_id": m_oid,
        "conversation_id": conversation_id,
        "store": store,
    }
    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    msg_doc = message_collection.find_one(query)
    if not msg_doc:
        raise ValueError("Message not found.")

    data = msg_doc.get("data")
    if not data and msg_doc.get("task_id"):
        try:
            task_doc = task_collection.find_one(
                {"_id": ObjectId(msg_doc["task_id"])},
                {"result": 1, "status": 1},
            )
            if task_doc and isinstance(task_doc.get("result"), dict):
                data = task_doc["result"]
        except Exception:
            pass

    result_obj = (
        data.get("result")
        if isinstance(data, dict) and isinstance(data.get("result"), dict)
        else (data if isinstance(data, dict) else {})
    )
    raw_items = result_obj.get("audit_results")
    if not isinstance(raw_items, list):
        raw_items = result_obj.get("candidates")
    if not isinstance(raw_items, list):
        raw_items = []

    safe_limit = max(1, min(int(limit or 20), 100))
    safe_page = max(1, int(page or 1))
    total = len(raw_items)
    total_pages = max(1, (total + safe_limit - 1) // safe_limit)
    start = (safe_page - 1) * safe_limit
    page_items = raw_items[start : start + safe_limit]

    return {
        "conversation_id": conversation_id,
        "message_id": str(msg_doc["_id"]),
        "task_type": result_obj.get("task_type"),
        "title": result_obj.get("title") or "Audit Results",
        "display_mode": result_obj.get("display_mode"),
        "issue_filter": result_obj.get("issue_filter") or result_obj.get("filterField"),
        "scan_complete": result_obj.get("scan_complete"),
        "audit_summary": result_obj.get("audit_summary"),
        "catalog_summary": result_obj.get("catalog_summary"),
        "items": page_items,
        "total": total,
        "page": safe_page,
        "limit": safe_limit,
        "total_pages": total_pages,
        "has_more": safe_page < total_pages,
    }


def restore_task_result_from_structured_data(data: dict) -> dict:
    """Helper to unwrap and normalize structured task result from message data."""
    if not isinstance(data, dict):
        return {}
    return data.get("result") if "result" in data else data


def list_conversations(
    limit: int = 20,
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> list[dict]:
    """Return recent conversations for a store, with preview title from first merchant message."""
    safe_limit = max(1, min(int(limit), 50))
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    query = {"store": store}
    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    convs = list(
        conversation_collection.find(query)
        .sort([("updated_at", -1), ("_id", -1)])
        .limit(safe_limit)
    )

    cids = [str(c["_id"]) for c in convs]
    titles_by_cid = {}
    if cids:
        if hasattr(message_collection, "aggregate"):
            try:
                pipeline = [
                    {"$match": {"conversation_id": {"$in": cids}, "role": "merchant"}},
                    {"$sort": {"created_at": 1}},
                    {"$group": {"_id": "$conversation_id", "first_content": {"$first": "$content"}}},
                ]
                for item in message_collection.aggregate(pipeline):
                    first_content = item.get("first_content") or ""
                    titles_by_cid[item["_id"]] = first_content[:35]
            except Exception:
                pass

        missing_cids = [cid for cid in cids if cid not in titles_by_cid]
        for cid in missing_cids:
            try:
                msg = message_collection.find_one(
                    {"conversation_id": cid, "role": "merchant"},
                    sort=[("created_at", 1)],
                )
                if msg:
                    titles_by_cid[cid] = msg.get("content", "")[:35]
            except Exception:
                pass

    results = []
    for c in convs:
        cid = str(c["_id"])
        title = titles_by_cid.get(cid) or f"Chat {cid[:8]}"
        results.append({
            "id": cid,
            "title": title,
            "created_at": c.get("created_at"),
            "updated_at": c.get("updated_at"),
            "store": c.get("store"),
        })
    return results


def list_tasks(
    limit: int = 20,
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> list[dict]:
    """Return recent tasks for a store with their associated conversation context."""
    safe_limit = max(1, min(int(limit), 50))
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    query = {"store": store}
    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    tasks = list(
        task_collection.find(query)
        .sort([("created_at", -1), ("_id", -1)])
        .limit(safe_limit)
    )

    results = []
    for t in tasks:
        tid = str(t["_id"])
        res = t.get("result") or {}
        results.append({
            "taskId": tid,
            "conversationId": t.get("conversation_id"),
            "type": res.get("task_type") or t.get("task_type") or "Agent Task",
            "status": t.get("status", "completed"),
            "title": (res.get("message") or t.get("message") or "Task")[:32],
            "timestamp": t.get("created_at"),
            "store": t.get("store"),
        })
    return results


def create_task(
    merchant_message: str | None = None,
    plan: dict | None = None,
    conversation_id: str | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
    status: str = "planning",
    result: dict | None = None,
    **kwargs,
) -> str:
    """Save a new merchant task, linked to its conversation and scoped to store."""
    if merchant_message is None:
        merchant_message = kwargs.pop("message", "") or ""
    if plan is None:
        plan = kwargs.pop("plan", {}) or {}
    if conversation_id is None:
        conversation_id = kwargs.pop("conversation_id", None)

    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    if conversation_id is None:
        try:
            conversation_id = create_conversation(
                application_id=application_id,
                shop_domain=shop_domain,
            )
        except TypeError:
            try:
                conversation_id = create_conversation(application_id=application_id)
            except TypeError:
                conversation_id = create_conversation()
    else:
        try:
            validate_conversation(
                conversation_id,
                application_id=application_id,
                shop_domain=shop_domain,
            )
        except TypeError:
            try:
                validate_conversation(conversation_id, application_id=application_id)
            except TypeError:
                validate_conversation(conversation_id)

    now = current_time()

    document = {
        "merchant_message": merchant_message,
        "plan": plan,
        "conversation_id": conversation_id,
        "store": store,
        "status": status,
        "result": result,
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }

    if application_id is not None:
        document["application_id"] = str(application_id).strip()

    result = task_collection.insert_one(document)

    conversation_collection.update_one(
        _conversation_scope_query(
            ObjectId(conversation_id),
            application_id=application_id,
            shop_domain=shop_domain,
        ),
        {
            "$set": {
                "updated_at": now,
            }
        },
    )

    return str(result.inserted_id)


def update_task(
    task_id: str,
    status: str,
    result=None,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """
    Task update enforcing (application_id, store) scoping.
    """
    object_id = _parse_task_id(task_id)

    update = {
        "status": status,
        "updated_at": current_time(),
    }

    if result is not None:
        update["result"] = result

    task_collection.update_one(
        _task_scope_query(object_id, application_id, shop_domain),
        {
            "$set": update,
            "$inc": {"version": 1},
        },
    )


def get_task(
    task_id: str,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """Retrieve an existing agent task enforcing (application_id, store) scoping."""
    object_id = _parse_task_id(task_id)

    return task_collection.find_one(
        _task_scope_query(object_id, application_id, shop_domain)
    )


_TERMINAL_VERIFIED_STATUSES = {"completed", "awaiting_approval"}


def _serialize_operation(doc: dict | None) -> dict | None:
    if not doc or not isinstance(doc, dict):
        return None
    op_id = str(doc.get("_id") or doc.get("operation_id") or "")
    out = {
        "operation_id": op_id,
        "task_id": doc.get("linked_task_id") or op_id,
        "client_request_id": doc.get("client_request_id"),
        "conversation_id": doc.get("conversation_id"),
        "shop_domain": doc.get("store") or doc.get("shop_domain"),
        "application_id": doc.get("application_id"),
        "request_type": doc.get("request_type") or doc.get("task_type") or "chat",
        "product_ids": list(doc.get("product_ids") or []),
        "proposal_id": doc.get("proposal_id"),
        "operation_status": doc.get("operation_status") or doc.get("status") or "running",
        "status": doc.get("operation_status") or doc.get("status") or "running",
        "execution_status": doc.get("execution_status"),
        "verification_status": doc.get("verification_status"),
        "progress": doc.get("progress"),
        "error_details": doc.get("error_details"),
        "result_reference": doc.get("result_reference"),
        "result": doc.get("result"),
    }
    for dt_field in ("started_at", "updated_at", "completed_at", "created_at"):
        val = doc.get(dt_field)
        out[dt_field] = val.isoformat() if hasattr(val, "isoformat") else val
    return out


def find_operation_by_client_request_id(
    client_request_id: str | None,
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> dict | None:
    clean_id = str(client_request_id or "").strip()
    if not clean_id:
        return None
    norm_shop = _resolve_shop(shop_domain) or settings.SHOPIFY_STORE_DOMAIN
    query: dict = {
        "record_type": "agent_operation",
        "client_request_id": clean_id,
        "store": norm_shop,
    }
    if application_id is not None:
        query["application_id"] = str(application_id).strip()
    doc = task_collection.find_one(query)
    return _serialize_operation(doc)


def create_operation(
    *,
    conversation_id: str | None,
    application_id: str | None,
    shop_domain: str | None,
    request_type: str = "chat",
    product_ids: list[str] | None = None,
    proposal_id: str | None = None,
    client_request_id: str | None = None,
    operation_status: str = "queued",
) -> dict:
    if client_request_id:
        existing = find_operation_by_client_request_id(
            client_request_id,
            application_id=application_id,
            shop_domain=shop_domain,
        )
        if existing:
            return existing

    norm_shop = _resolve_shop(shop_domain) or settings.SHOPIFY_STORE_DOMAIN
    now = current_time()
    doc = {
        "record_type": "agent_operation",
        "conversation_id": conversation_id,
        "store": norm_shop,
        "application_id": str(application_id or settings.DEFAULT_APPLICATION_ID).strip(),
        "request_type": request_type,
        "product_ids": list(product_ids or []),
        "proposal_id": proposal_id,
        "client_request_id": str(client_request_id).strip() if client_request_id else None,
        "operation_status": operation_status,
        "status": operation_status,
        "execution_status": None,
        "verification_status": None,
        "progress": None,
        "error_details": None,
        "result_reference": None,
        "result": None,
        "started_at": now,
        "created_at": now,
        "updated_at": now,
        "completed_at": None,
        "version": 1,
    }
    res = task_collection.insert_one(doc)
    doc["_id"] = res.inserted_id
    return _serialize_operation(doc) or {}


def update_operation_status(
    operation_id: str,
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
    operation_status: str | None = None,
    execution_status: str | None = None,
    verification_status: str | None = None,
    progress: dict | None = None,
    error_details: str | None = None,
    result_reference: dict | None = None,
    result: dict | None = None,
    linked_task_id: str | None = None,
    proposal_id: str | None = None,
) -> dict | None:
    object_id = _parse_task_id(operation_id)
    scope = _task_scope_query(object_id, application_id, shop_domain)
    existing = task_collection.find_one(scope)
    if not existing:
        return None

    # Monotonic guard: never overwrite a completed & verified operation with failed
    curr_op_status = str(existing.get("operation_status") or "").lower()
    curr_ver_status = str(existing.get("verification_status") or "").lower()
    if (
        curr_op_status in _TERMINAL_VERIFIED_STATUSES
        and curr_ver_status == "verified"
        and operation_status == "failed"
    ):
        return _serialize_operation(existing)

    now = current_time()
    updates: dict = {"updated_at": now}
    if operation_status is not None:
        updates["operation_status"] = operation_status
        updates["status"] = operation_status
        if operation_status in {"completed", "awaiting_approval", "failed", "cancelled"}:
            updates["completed_at"] = now
    if execution_status is not None:
        updates["execution_status"] = execution_status
    if verification_status is not None:
        updates["verification_status"] = verification_status
    if progress is not None:
        updates["progress"] = progress
    if error_details is not None:
        updates["error_details"] = error_details
    if result_reference is not None:
        updates["result_reference"] = result_reference
    if result is not None:
        updates["result"] = result
    if linked_task_id is not None:
        updates["linked_task_id"] = linked_task_id
    if proposal_id is not None:
        updates["proposal_id"] = proposal_id

    task_collection.update_one(
        scope,
        {"$set": updates, "$inc": {"version": 1}},
    )
    return _serialize_operation(task_collection.find_one(scope))


STALE_OPERATION_TIMEOUT_SECONDS = 180


def _reconcile_stale_operation(doc: dict | None) -> dict | None:
    """Mark operations stuck in queued/running beyond timeout as failed so UI never hangs."""
    if not isinstance(doc, dict):
        return doc
    status_val = str(doc.get("operation_status") or doc.get("status") or "").lower()
    if status_val not in {"queued", "running"}:
        return doc
    ts = doc.get("updated_at") or doc.get("created_at")
    if not isinstance(ts, datetime):
        return doc
    cmp_ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    now = current_time()
    if (now - cmp_ts).total_seconds() < (720 if str(doc.get("request_type") or "") == "proposal_approval" else STALE_OPERATION_TIMEOUT_SECONDS):
        return doc

    msg = "The operation timed out or was interrupted before completing. You can safely retry."
    updates = {
        "operation_status": "failed",
        "status": "failed",
        "execution_status": doc.get("execution_status") or "failed",
        "error_details": doc.get("error_details") or msg,
        "updated_at": now,
        "completed_at": now,
    }
    try:
        if doc.get("_id") is not None:
            task_collection.update_one(
                {"_id": doc["_id"], "operation_status": {"$in": ["queued", "running"]}},
                {"$set": updates, "$inc": {"version": 1}},
            )
    except Exception:
        pass
    return {**doc, **updates}


def get_operation_status(
    operation_id: str,
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> dict | None:
    object_id = _parse_task_id(operation_id)
    doc = task_collection.find_one(
        _task_scope_query(object_id, application_id, shop_domain)
    )
    doc = _reconcile_stale_operation(doc)
    return _serialize_operation(doc)


def list_conversation_operations(
    conversation_id: str,
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
    limit: int = 10,
) -> list[dict]:
    norm_shop = _resolve_shop(shop_domain) or settings.SHOPIFY_STORE_DOMAIN
    query: dict = {
        "record_type": "agent_operation",
        "conversation_id": str(conversation_id),
        "store": norm_shop,
    }
    if application_id is not None:
        query["application_id"] = str(application_id).strip()
    docs = list(
        task_collection.find(query)
        .sort([("updated_at", -1), ("_id", -1)])
        .limit(max(1, min(int(limit), 50)))
    )
    return [op for d in docs if (op := _serialize_operation(_reconcile_stale_operation(d)))]


def get_latest_task(
    conversation_id: str,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """Return the latest task in this conversation scoped to store."""
    validate_conversation(conversation_id, application_id, shop_domain)
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    query = {
        "conversation_id": conversation_id,
        "store": store,
    }

    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    return task_collection.find_one(
        query,
        sort=[
            ("updated_at", -1),
            ("created_at", -1),
            ("_id", -1),
        ],
    )


def get_conversation_tasks(
    conversation_id: str,
    limit: int = 100,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """Return persisted tasks for a conversation scoped to store."""
    validate_conversation(conversation_id, application_id, shop_domain)

    safe_limit = max(1, min(int(limit), 500))
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    query = {
        "conversation_id": conversation_id,
        "store": store,
    }

    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    tasks = list(
        task_collection.find(query)
        .sort([
            ("updated_at", -1),
            ("created_at", -1),
            ("_id", -1),
        ])
        .limit(safe_limit)
    )

    return tasks


def get_active_task(
    conversation_id: str,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """Return the most recently updated active task scoped to store."""
    validate_conversation(conversation_id, application_id, shop_domain)
    norm_shop = _resolve_shop(shop_domain)
    store = norm_shop if norm_shop else settings.SHOPIFY_STORE_DOMAIN

    query = {
        "conversation_id": conversation_id,
        "store": store,
        "status": {
            "$in": list(ACTIVE_TASK_STATUSES),
        },
    }

    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    return task_collection.find_one(
        query,
        sort=[
            ("updated_at", -1),
            ("created_at", -1),
        ],
    )


def transition_task(
    task_id: str,
    expected_status,
    new_status: str,
    result=None,
    extra_fields: dict | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """
    Atomically change a task only if it is still in an expected state
    and belongs to the authenticated (application_id, store).
    """
    object_id = _parse_task_id(task_id)

    if isinstance(expected_status, str):
        allowed_statuses = [expected_status]
    else:
        allowed_statuses = list(expected_status or [])

    if not allowed_statuses:
        raise ValueError("At least one expected task status is required.")

    update_fields = {
        "status": new_status,
        "updated_at": current_time(),
    }

    if result is not None:
        update_fields["result"] = result

    if extra_fields:
        protected_fields = {
            "_id",
            "status",
            "store",
            "application_id",
            "conversation_id",
            "created_at",
            "updated_at",
            "version",
        }

        for key, value in extra_fields.items():
            if key in protected_fields:
                raise ValueError(
                    f"Cannot update protected task field: {key}"
                )

            update_fields[key] = value

    query = {
        "$and": [
            _task_scope_query(object_id, application_id, shop_domain),
            {
                "status": {
                    "$in": allowed_statuses,
                }
            },
        ]
    }

    return task_collection.find_one_and_update(
        query,
        {
            "$set": update_fields,
            "$inc": {"version": 1},
        },
        return_document=ReturnDocument.AFTER,
    )


def save_message(
    task_id: str | None,
    role: str,
    content: str,
    conversation_id: str | None = None,
    data: dict | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """Save a message with its task, conversation, store and application ownership."""
    task = None
    norm_shop = _resolve_shop(shop_domain)

    if task_id:
        try:
            task = task_collection.find_one(
                _task_scope_query(
                    ObjectId(task_id),
                    application_id,
                    shop_domain,
                )
            )
        except (InvalidId, TypeError):
            pass

    resolved_conversation_id = (
        conversation_id
        or (task or {}).get("conversation_id")
    )

    resolved_store = (
        norm_shop
        or (task or {}).get("store")
        or settings.SHOPIFY_STORE_DOMAIN
    )

    document = {
        "task_id": task_id,
        "role": role,
        "content": content,
        "store": resolved_store,
        "created_at": current_time(),
    }

    if application_id is not None:
        document["application_id"] = str(application_id).strip()

    if resolved_conversation_id:
        validate_conversation(
            resolved_conversation_id,
            application_id=application_id,
            shop_domain=resolved_store,
        )
        document["conversation_id"] = resolved_conversation_id

    if data is not None:
        document["data"] = data

    message_collection.insert_one(document)
