
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from bson import ObjectId
from pymongo import ReturnDocument

import app.repositories.workflow_state as ws


@pytest.fixture
def mock_db(monkeypatch):
    tasks = MagicMock()
    messages = MagicMock()
    conversations = MagicMock()

    monkeypatch.setattr(ws, "task_collection", tasks)
    monkeypatch.setattr(ws, "message_collection", messages)
    monkeypatch.setattr(ws, "conversation_collection", conversations)

    return {
        "tasks": tasks,
        "messages": messages,
        "conversations": conversations,
    }


@pytest.fixture
def valid_ids():
    return {
        "conversation": str(ObjectId()),
        "task": str(ObjectId()),
    }


def test_current_time_is_utc():
    result = ws.current_time()

    assert isinstance(result, datetime)
    assert result.tzinfo == timezone.utc


def test_parse_task_id_accepts_valid_object_id(valid_ids):
    result = ws._parse_task_id(valid_ids["task"])

    assert isinstance(result, ObjectId)


@pytest.mark.parametrize("invalid_id", ["invalid", "", None, "123"])
def test_parse_task_id_rejects_invalid_ids(invalid_id):
    with pytest.raises(ValueError, match="Invalid agent task ID"):
        ws._parse_task_id(invalid_id)


def test_task_scope_includes_current_store_and_legacy_tasks(valid_ids):
    object_id = ObjectId(valid_ids["task"])

    query = ws._task_scope_query(object_id)

    assert query["_id"] == object_id
    assert {"store": ws.settings.SHOPIFY_STORE_DOMAIN} in query["$or"]
    assert {"store": {"$exists": False}} in query["$or"]


def test_create_conversation_saves_store_and_timestamps(mock_db):
    inserted_id = ObjectId()
    mock_db["conversations"].insert_one.return_value.inserted_id = inserted_id

    result = ws.create_conversation()

    assert result == str(inserted_id)

    document = mock_db["conversations"].insert_one.call_args.args[0]

    assert document["store"] == ws.settings.SHOPIFY_STORE_DOMAIN
    assert isinstance(document["created_at"], datetime)
    assert document["created_at"] == document["updated_at"]


def test_validate_conversation_rejects_invalid_id(mock_db):
    with pytest.raises(ValueError, match="Invalid conversation ID"):
        ws.validate_conversation("not-an-object-id")


def test_validate_conversation_rejects_missing_or_wrong_store(mock_db, valid_ids):
    mock_db["conversations"].find_one.return_value = None

    with pytest.raises(ValueError, match="Conversation not found"):
        ws.validate_conversation(valid_ids["conversation"])

    query = mock_db["conversations"].find_one.call_args.args[0]

    assert query["_id"] == ObjectId(valid_ids["conversation"])
    assert query["store"] == ws.settings.SHOPIFY_STORE_DOMAIN


def test_create_task_creates_conversation_when_missing(mock_db, monkeypatch):
    conversation_id = str(ObjectId())
    task_id = ObjectId()

    monkeypatch.setattr(ws, "create_conversation", lambda: conversation_id)
    mock_db["tasks"].insert_one.return_value.inserted_id = task_id

    result = ws.create_task(
        merchant_message="Audit my catalog",
        plan={"task_type": "catalog_audit"},
    )

    assert result == str(task_id)

    document = mock_db["tasks"].insert_one.call_args.args[0]

    assert document["merchant_message"] == "Audit my catalog"
    assert document["plan"]["task_type"] == "catalog_audit"
    assert document["conversation_id"] == conversation_id
    assert document["store"] == ws.settings.SHOPIFY_STORE_DOMAIN
    assert document["status"] == "planning"
    assert document["result"] is None
    assert document["version"] == 1

    mock_db["conversations"].update_one.assert_called_once()


def test_create_task_validates_existing_conversation(mock_db, valid_ids):
    mock_db["conversations"].find_one.return_value = {
        "_id": ObjectId(valid_ids["conversation"]),
        "store": ws.settings.SHOPIFY_STORE_DOMAIN,
    }
    mock_db["tasks"].insert_one.return_value.inserted_id = ObjectId()

    ws.create_task(
        merchant_message="Inspect product",
        plan={"task_type": "product_inspection"},
        conversation_id=valid_ids["conversation"],
    )

    mock_db["conversations"].find_one.assert_called_once()
    mock_db["tasks"].insert_one.assert_called_once()


def test_create_task_rejects_unknown_conversation(mock_db, valid_ids):
    mock_db["conversations"].find_one.return_value = None

    with pytest.raises(ValueError, match="Conversation not found"):
        ws.create_task(
            merchant_message="Inspect product",
            plan={},
            conversation_id=valid_ids["conversation"],
        )

    mock_db["tasks"].insert_one.assert_not_called()


def test_get_task_uses_store_scoped_query(mock_db, valid_ids):
    expected_task = {"_id": ObjectId(valid_ids["task"])}
    mock_db["tasks"].find_one.return_value = expected_task

    result = ws.get_task(valid_ids["task"])

    assert result == expected_task

    query = mock_db["tasks"].find_one.call_args.args[0]
    assert query == ws._task_scope_query(ObjectId(valid_ids["task"]))


def test_update_task_increments_version_and_updates_status(mock_db, valid_ids):
    ws.update_task(
        valid_ids["task"],
        status="completed",
        result={"message": "Audit completed"},
    )

    query, update = mock_db["tasks"].update_one.call_args.args

    assert query == ws._task_scope_query(ObjectId(valid_ids["task"]))
    assert update["$set"]["status"] == "completed"
    assert update["$set"]["result"] == {"message": "Audit completed"}
    assert update["$inc"]["version"] == 1


def test_update_task_does_not_overwrite_result_when_none(mock_db, valid_ids):
    ws.update_task(valid_ids["task"], status="running")

    update = mock_db["tasks"].update_one.call_args.args[1]

    assert update["$set"]["status"] == "running"
    assert "result" not in update["$set"]


def test_transition_task_rejects_empty_expected_status(mock_db, valid_ids):
    with pytest.raises(ValueError, match="At least one expected task status"):
        ws.transition_task(
            valid_ids["task"],
            expected_status=[],
            new_status="completed",
        )

    mock_db["tasks"].find_one_and_update.assert_not_called()


@pytest.mark.parametrize(
    "protected_field",
    [
        "_id",
        "status",
        "store",
        "conversation_id",
        "created_at",
        "updated_at",
        "version",
    ],
)
def test_transition_task_rejects_protected_fields(
    mock_db, valid_ids, protected_field
):
    with pytest.raises(ValueError, match="Cannot update protected task field"):
        ws.transition_task(
            valid_ids["task"],
            expected_status="planning",
            new_status="completed",
            extra_fields={protected_field: "attempted-change"},
        )

    mock_db["tasks"].find_one_and_update.assert_not_called()


def test_transition_task_performs_atomic_status_change(mock_db, valid_ids):
    updated_task = {
        "_id": ObjectId(valid_ids["task"]),
        "status": "completed",
        "version": 2,
    }
    mock_db["tasks"].find_one_and_update.return_value = updated_task

    result = ws.transition_task(
        valid_ids["task"],
        expected_status="planning",
        new_status="completed",
        result={"message": "Finished"},
        extra_fields={"task_type": "catalog_audit"},
    )

    assert result == updated_task

    query, update = mock_db["tasks"].find_one_and_update.call_args.args

    assert query["$and"][0] == ws._task_scope_query(
        ObjectId(valid_ids["task"])
    )
    assert query["$and"][1]["status"]["$in"] == ["planning"]

    assert update["$set"]["status"] == "completed"
    assert update["$set"]["result"] == {"message": "Finished"}
    assert update["$set"]["task_type"] == "catalog_audit"
    assert update["$inc"]["version"] == 1

    assert (
        mock_db["tasks"].find_one_and_update.call_args.kwargs[
            "return_document"
        ]
        == ReturnDocument.AFTER
    )


def test_transition_task_supports_multiple_expected_statuses(
    mock_db, valid_ids
):
    ws.transition_task(
        valid_ids["task"],
        expected_status=["planning", "running"],
        new_status="awaiting_confirmation",
    )

    query = mock_db["tasks"].find_one_and_update.call_args.args[0]

    assert query["$and"][1]["status"]["$in"] == [
        "planning",
        "running",
    ]


def test_transition_task_returns_none_when_status_has_changed(
    mock_db, valid_ids
):
    mock_db["tasks"].find_one_and_update.return_value = None

    result = ws.transition_task(
        valid_ids["task"],
        expected_status="planning",
        new_status="completed",
    )

    assert result is None


def test_get_active_task_filters_active_statuses(mock_db, valid_ids):
    mock_db["conversations"].find_one.return_value = {
        "_id": ObjectId(valid_ids["conversation"]),
        "store": ws.settings.SHOPIFY_STORE_DOMAIN,
    }

    ws.get_active_task(valid_ids["conversation"])

    query = mock_db["tasks"].find_one.call_args.args[0]

    assert query["conversation_id"] == valid_ids["conversation"]
    assert query["store"] == ws.settings.SHOPIFY_STORE_DOMAIN
    assert query["status"]["$in"] == list(ws.ACTIVE_TASK_STATUSES)


def test_save_message_links_to_task_conversation(mock_db, valid_ids):
    task = {
        "conversation_id": valid_ids["conversation"],
    }
    mock_db["tasks"].find_one.return_value = task
    mock_db["conversations"].find_one.return_value = {
        "_id": ObjectId(valid_ids["conversation"]),
        "store": ws.settings.SHOPIFY_STORE_DOMAIN,
    }

    ws.save_message(
        task_id=valid_ids["task"],
        role="assistant",
        content="Catalog audit completed",
    )

    document = mock_db["messages"].insert_one.call_args.args[0]

    assert document["task_id"] == valid_ids["task"]
    assert document["role"] == "assistant"
    assert document["content"] == "Catalog audit completed"
    assert document["conversation_id"] == valid_ids["conversation"]
    assert document["store"] == ws.settings.SHOPIFY_STORE_DOMAIN


def test_save_message_accepts_explicit_conversation_id(
    mock_db, valid_ids
):
    mock_db["tasks"].find_one.return_value = None
    mock_db["conversations"].find_one.return_value = {
        "_id": ObjectId(valid_ids["conversation"]),
        "store": ws.settings.SHOPIFY_STORE_DOMAIN,
    }

    ws.save_message(
        task_id="legacy-task-id",
        role="user",
        content="Show product issues",
        conversation_id=valid_ids["conversation"],
    )

    document = mock_db["messages"].insert_one.call_args.args[0]

    assert document["conversation_id"] == valid_ids["conversation"]
    assert document["task_id"] == "legacy-task-id"


def test_save_message_does_not_link_unknown_task_without_conversation(
    mock_db,
):
    mock_db["tasks"].find_one.return_value = None

    ws.save_message(
        task_id="legacy-task-id",
        role="user",
        content="Hello",
    )

    document = mock_db["messages"].insert_one.call_args.args[0]

    assert "conversation_id" not in document
    assert document["task_id"] == "legacy-task-id"


def test_get_conversation_messages_returns_chronological_order(
    mock_db, valid_ids
):
    older = {
        "_id": ObjectId(),
        "role": "user",
        "content": "First message",
    }
    newer = {
        "_id": ObjectId(),
        "role": "assistant",
        "content": "Second message",
    }

    cursor = MagicMock()
    cursor.sort.return_value = cursor
    cursor.limit.return_value = [newer, older]

    mock_db["messages"].find.return_value = cursor
    mock_db["conversations"].find_one.return_value = {
        "_id": ObjectId(valid_ids["conversation"]),
        "store": ws.settings.SHOPIFY_STORE_DOMAIN,
    }

    result = ws.get_conversation_messages(
        valid_ids["conversation"]
    )

    assert [item["content"] for item in result] == [
        "First message",
        "Second message",
    ]
    assert all("id" in item for item in result)
    assert all("_id" not in item for item in result)


def test_get_conversation_messages_clamps_limit(
    mock_db, valid_ids
):
    cursor = MagicMock()
    cursor.sort.return_value = cursor
    cursor.limit.return_value = []

    mock_db["messages"].find.return_value = cursor
    mock_db["conversations"].find_one.return_value = {
        "_id": ObjectId(valid_ids["conversation"]),
        "store": ws.settings.SHOPIFY_STORE_DOMAIN,
    }

    ws.get_conversation_messages(
        valid_ids["conversation"],
        limit=500,
    )

    assert cursor.limit.call_args.args[0] == 100
@pytest.mark.parametrize("invalid_id", [None, "", "invalid", 123])
def test_validate_conversation_rejects_invalid_ids(mock_db, invalid_id):
    with pytest.raises(ValueError, match="Invalid conversation ID"):
        ws.validate_conversation(invalid_id)

    mock_db["conversations"].find_one.assert_not_called()