
from datetime import datetime, timezone
from bson import ObjectId
import pytest

from app.repositories import workflow_state as state


class FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class FakeCursor:
    def __init__(self, documents):
        self.documents = list(documents)

    def sort(self, key, direction=None):
        sort_fields = key if isinstance(key, list) else [(key, direction)]

        for field, order in reversed(sort_fields):
            self.documents.sort(
                key=lambda item: item.get(field),
                reverse=(order == -1),
            )

        return self

    def limit(self, count):
        self.documents = self.documents[:count]
        return self

    def __iter__(self):
        return iter(self.documents)


class FakeCollection:
    def __init__(self):
        self.documents = []

    def insert_one(self, document):
        saved = dict(document)
        saved["_id"] = ObjectId()
        self.documents.append(saved)
        return FakeInsertResult(saved["_id"])

    def find_one(self, query, *args, **kwargs):
        matching = [
            dict(document)
            for document in self.documents
            if matches(document, query)
        ]

        sort_fields = kwargs.get("sort")

        if sort_fields:
            for field, order in reversed(sort_fields):
                matching.sort(
                    key=lambda item: item.get(field),
                    reverse=(order == -1),
                )

        return matching[0] if matching else None

    def find(self, query, *args, **kwargs):
        return FakeCursor([
            dict(document)
            for document in self.documents
            if matches(document, query)
        ])

    def update_one(self, query, update):
        for document in self.documents:
            if matches(document, query):
                document.update(update.get("$set", {}))

                for key, value in update.get("$inc", {}).items():
                    document[key] = document.get(key, 0) + value

                return

    def find_one_and_update(
        self,
        query,
        update,
        return_document=None,
    ):
        for document in self.documents:
            if matches(document, query):
                document.update(update.get("$set", {}))

                for key, value in update.get("$inc", {}).items():
                    document[key] = document.get(key, 0) + value

                return dict(document)

        return None

def matches(document, query):
    if not query:
        return True

    for key, expected in query.items():
        if key == "$or":
            if not any(matches(document, item) for item in expected):
                return False
        elif key == "$and":
            if not all(matches(document, item) for item in expected):
                return False
        elif isinstance(expected, dict):
            if "$exists" in expected:
                exists = key in document
                if exists != expected["$exists"]:
                    return False
            elif "$in" in expected:
                if document.get(key) not in expected["$in"]:
                    return False
            else:
                if document.get(key) != expected:
                    return False
        elif document.get(key) != expected:
            return False

    return True


@pytest.fixture
def fake_database(monkeypatch):
    conversations = FakeCollection()
    messages = FakeCollection()
    tasks = FakeCollection()

    monkeypatch.setattr(
        state,
        "conversation_collection",
        conversations,
    )
    monkeypatch.setattr(
        state,
        "message_collection",
        messages,
    )
    monkeypatch.setattr(
        state,
        "task_collection",
        tasks,
    )

    return {
        "conversations": conversations,
        "messages": messages,
        "tasks": tasks,
    }


def create_test_conversation():
    return state.create_conversation()


def create_test_task(conversation_id, message="Inspect Hanging Pot"):
    return state.create_task(
        merchant_message=message,
        plan={"task_type": "inspect_product"},
        conversation_id=conversation_id,
    )


# ---------------------------------------------------------
# 1. Conversation creation and validation
# ---------------------------------------------------------

def test_create_conversation_returns_string_id(fake_database):
    conversation_id = create_test_conversation()

    assert isinstance(conversation_id, str)
    assert ObjectId.is_valid(conversation_id)


def test_created_conversation_is_saved(fake_database):
    conversation_id = create_test_conversation()

    conversation = state.validate_conversation(conversation_id)

    assert conversation is not None
    assert str(conversation["_id"]) == conversation_id


def test_invalid_conversation_id_is_rejected(fake_database):
    with pytest.raises(ValueError, match="Invalid conversation ID"):
        state.validate_conversation("invalid-id")


def test_missing_conversation_is_rejected(fake_database):
    missing_id = str(ObjectId())

    with pytest.raises(ValueError, match="Conversation not found"):
        state.validate_conversation(missing_id)


# ---------------------------------------------------------
# 2. Task creation and conversation association
# ---------------------------------------------------------

def test_create_task_links_to_existing_conversation(fake_database):
    conversation_id = create_test_conversation()

    task_id = create_test_task(conversation_id)

    task = state.get_task(task_id)

    assert task is not None
    assert task["conversation_id"] == conversation_id
    assert task["merchant_message"] == "Inspect Hanging Pot"
    assert task["status"] == "planning"


def test_create_task_without_conversation_creates_one(fake_database):
    task_id = state.create_task(
        merchant_message="Audit my catalog",
        plan={"task_type": "audit_catalog"},
    )

    task = state.get_task(task_id)

    assert task is not None
    assert task["conversation_id"]
    assert state.validate_conversation(task["conversation_id"])


def test_create_task_rejects_invalid_conversation(fake_database):
    with pytest.raises(ValueError, match="Invalid conversation ID"):
        state.create_task(
            merchant_message="Inspect product",
            plan={"task_type": "inspect_product"},
            conversation_id="not-a-valid-id",
        )


# ---------------------------------------------------------
# 3. Message persistence and history
# ---------------------------------------------------------

def test_save_message_preserves_task_and_conversation_ids(
    fake_database,
):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    state.save_message(
        task_id=task_id,
        role="merchant",
        content="Find Hanging Pot",
    )

    messages = state.get_conversation_messages(conversation_id)

    assert len(messages) == 1
    assert messages[0]["task_id"] == task_id
    assert messages[0]["role"] == "merchant"
    assert messages[0]["content"] == "Find Hanging Pot"


def test_save_agent_response(fake_database):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    state.save_message(
        task_id=task_id,
        role="agent",
        content="I found Hanging Pot.",
    )

    messages = state.get_conversation_messages(conversation_id)

    assert len(messages) == 1
    assert messages[0]["role"] == "agent"
    assert messages[0]["content"] == "I found Hanging Pot."


def test_messages_are_returned_in_chronological_order(fake_database):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    state.save_message(task_id, "merchant", "First message")
    state.save_message(task_id, "agent", "Second message")
    state.save_message(task_id, "merchant", "Third message")

    messages = state.get_conversation_messages(conversation_id)

    assert [message["content"] for message in messages] == [
        "First message",
        "Second message",
        "Third message",
    ]


def test_message_history_respects_limit(fake_database):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    for index in range(5):
        state.save_message(
            task_id,
            "merchant",
            f"Message {index}",
        )

    messages = state.get_conversation_messages(
        conversation_id,
        limit=2,
    )

    assert len(messages) == 2
    assert [item["content"] for item in messages] == [
        "Message 3",
        "Message 4",
    ]


def test_messages_from_another_conversation_are_not_returned(
    fake_database,
):
    conversation_one = create_test_conversation()
    conversation_two = create_test_conversation()

    task_one = create_test_task(conversation_one, "Hanging Pot")
    task_two = create_test_task(conversation_two, "Silver Pots")

    state.save_message(task_one, "merchant", "Find Hanging Pot")
    state.save_message(task_two, "merchant", "Find Silver Pots")

    messages = state.get_conversation_messages(conversation_one)

    assert len(messages) == 1
    assert messages[0]["content"] == "Find Hanging Pot"


def test_explicit_conversation_id_is_used_when_saving_message(
    fake_database,
):
    conversation_one = create_test_conversation()
    conversation_two = create_test_conversation()

    task_id = create_test_task(conversation_one)

    state.save_message(
        task_id=task_id,
        role="merchant",
        content="Message in second conversation",
        conversation_id=conversation_two,
    )

    messages = state.get_conversation_messages(conversation_two)

    assert len(messages) == 1
    assert messages[0]["content"] == "Message in second conversation"


# ---------------------------------------------------------
# 4. Task retrieval and context
# ---------------------------------------------------------

def test_get_latest_task_returns_task_from_same_conversation(
    fake_database,
):
    conversation_id = create_test_conversation()

    first_task = create_test_task(
        conversation_id,
        "Find Hanging Pot",
    )
    second_task = create_test_task(
        conversation_id,
        "Find Silver Pots",
    )

    latest = state.get_latest_task(conversation_id)

    assert latest is not None
    assert str(latest["_id"]) == second_task
    assert str(latest["_id"]) != first_task


def test_get_conversation_tasks_returns_only_matching_tasks(
    fake_database,
):
    conversation_one = create_test_conversation()
    conversation_two = create_test_conversation()

    create_test_task(conversation_one, "Hanging Pot")
    create_test_task(conversation_one, "Silver Pots")
    create_test_task(conversation_two, "Rose Plant")

    tasks = state.get_conversation_tasks(conversation_one)

    assert len(tasks) == 2
    assert all(
        task["conversation_id"] == conversation_one
        for task in tasks
    )


def test_get_task_rejects_invalid_task_id(fake_database):
    with pytest.raises(ValueError, match="Invalid agent task ID"):
        state.get_task("invalid-task-id")


def test_get_task_returns_none_for_missing_valid_id(fake_database):
    task = state.get_task(str(ObjectId()))

    assert task is None


# ---------------------------------------------------------
# 5. Task updates and active task retrieval
# ---------------------------------------------------------

def test_update_task_changes_status(fake_database):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    state.update_task(
        task_id,
        status="completed",
        result={"message": "Task completed"},
    )

    task = state.get_task(task_id)

    assert task["status"] == "completed"
    assert task["result"]["message"] == "Task completed"
    assert task["version"] == 2


def test_transition_task_changes_expected_status(fake_database):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    updated = state.transition_task(
        task_id=task_id,
        expected_status="planning",
        new_status="awaiting_confirmation",
    )

    assert updated is not None
    assert updated["status"] == "awaiting_confirmation"
    assert updated["version"] == 2


def test_transition_task_rejects_unexpected_status(fake_database):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    updated = state.transition_task(
        task_id=task_id,
        expected_status="completed",
        new_status="awaiting_confirmation",
    )

    assert updated is None

    task = state.get_task(task_id)
    assert task["status"] == "planning"


def test_transition_task_rejects_protected_field_changes(
    fake_database,
):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    with pytest.raises(
        ValueError,
        match="Cannot update protected task field",
    ):
        state.transition_task(
            task_id=task_id,
            expected_status="planning",
            new_status="completed",
            extra_fields={"conversation_id": str(ObjectId())},
        )


def test_transition_task_requires_expected_status(fake_database):
    conversation_id = create_test_conversation()
    task_id = create_test_task(conversation_id)

    with pytest.raises(
        ValueError,
        match="At least one expected task status",
    ):
        state.transition_task(
            task_id=task_id,
            expected_status=[],
            new_status="completed",
        )


def test_active_task_is_scoped_to_conversation(fake_database):
    conversation_one = create_test_conversation()
    conversation_two = create_test_conversation()

    task_one = create_test_task(conversation_one)
    task_two = create_test_task(conversation_two)

    state.update_task(task_one, "awaiting_confirmation")
    state.update_task(task_two, "awaiting_confirmation")

    active = state.get_active_task(conversation_one)

    assert active is not None
    assert str(active["_id"]) == task_one
    assert str(active["_id"]) != task_two



#python -m pytest tests/test_03_conversation_context.py -v