import pytest
from bson import ObjectId
from unittest.mock import Mock

from app.repositories import workflow_state


def test_delete_conversation_and_messages_with_store_isolation():
    """Verify that deleting a conversation removes the conversation and its messages, scoped to store."""
    shop_a = "shop-a.myshopify.com"
    shop_b = "shop-b.myshopify.com"

    conv_a_id = ObjectId()
    conv_b_id = ObjectId()

    msg_a1_id = ObjectId()
    msg_a2_id = ObjectId()
    msg_b1_id = ObjectId()

    task_a_id = ObjectId()

    conversations = [
        {"_id": conv_a_id, "store": shop_a, "application_id": "app-1"},
        {"_id": conv_b_id, "store": shop_b, "application_id": "app-1"},
    ]

    messages = [
        {"_id": msg_a1_id, "conversation_id": str(conv_a_id), "store": shop_a, "content": "Hello A1"},
        {"_id": msg_a2_id, "conversation_id": str(conv_a_id), "store": shop_a, "content": "Hello A2"},
        {"_id": msg_b1_id, "conversation_id": str(conv_b_id), "store": shop_b, "content": "Hello B1"},
    ]

    tasks = [
        {"_id": task_a_id, "conversation_id": str(conv_a_id), "store": shop_a, "status": "completed"}
    ]

    class MockCollection:
        def __init__(self, data):
            self.data = data

        def find_one(self, query, *args, **kwargs):
            for doc in self.data:
                match = True
                for k, v in query.items():
                    if doc.get(k) != v:
                        match = False
                        break
                if match:
                    return doc
            return None

        def delete_one(self, query):
            for i, doc in enumerate(self.data):
                match = True
                for k, v in query.items():
                    if doc.get(k) != v:
                        match = False
                        break
                if match:
                    self.data.pop(i)
                    m = Mock()
                    m.deleted_count = 1
                    return m
            m = Mock()
            m.deleted_count = 0
            return m

        def delete_many(self, query):
            init_len = len(self.data)
            self.data = [
                d for d in self.data
                if any(d.get(k) != v for k, v in query.items())
            ]
            m = Mock()
            m.deleted_count = init_len - len(self.data)
            return m

    orig_conv_col = workflow_state.conversation_collection
    orig_msg_col = workflow_state.message_collection
    orig_task_col = workflow_state.task_collection

    mock_convs = MockCollection(conversations)
    mock_msgs = MockCollection(messages)
    mock_tasks = MockCollection(tasks)

    workflow_state.conversation_collection = mock_convs
    workflow_state.message_collection = mock_msgs
    workflow_state.task_collection = mock_tasks

    try:
        # 1. Attempt cross-shop deletion (shop_b trying to delete shop_a's conversation) -> must fail
        with pytest.raises(ValueError, match="Conversation not found"):
            workflow_state.delete_conversation(
                conversation_id=str(conv_a_id),
                application_id="app-1",
                shop_domain=shop_b,
            )

        # 2. Attempt deletion with invalid ID -> must fail
        with pytest.raises(ValueError, match="Invalid conversation ID"):
            workflow_state.delete_conversation(
                conversation_id="invalid-id-123",
                application_id="app-1",
                shop_domain=shop_a,
            )

        # 3. Successful deletion by legitimate owner
        success = workflow_state.delete_conversation(
            conversation_id=str(conv_a_id),
            application_id="app-1",
            shop_domain=shop_a,
        )
        assert success is True

        # Verify conversation A is deleted, conversation B remains
        assert len(mock_convs.data) == 1
        assert mock_convs.data[0]["_id"] == conv_b_id

        # Verify messages for A are deleted, message B remains
        assert len(mock_msgs.data) == 1
        assert mock_msgs.data[0]["_id"] == msg_b1_id

        # Verify task is NOT deleted
        assert len(mock_tasks.data) == 1
        assert mock_tasks.data[0]["_id"] == task_a_id

    finally:
        workflow_state.conversation_collection = orig_conv_col
        workflow_state.message_collection = orig_msg_col
        workflow_state.task_collection = orig_task_col


def test_delete_individual_message_with_validation():
    """Verify deleting an individual message verifies conversation ownership."""
    shop_a = "shop-a.myshopify.com"
    shop_b = "shop-b.myshopify.com"

    conv_a_id = ObjectId()
    msg_a1_id = ObjectId()
    msg_a2_id = ObjectId()

    conversations = [
        {"_id": conv_a_id, "store": shop_a, "application_id": "app-1"},
    ]

    messages = [
        {"_id": msg_a1_id, "conversation_id": str(conv_a_id), "store": shop_a, "content": "M1"},
        {"_id": msg_a2_id, "conversation_id": str(conv_a_id), "store": shop_a, "content": "M2"},
    ]

    class MockCollection:
        def __init__(self, data):
            self.data = data

        def find_one(self, query, *args, **kwargs):
            for doc in self.data:
                match = True
                for k, v in query.items():
                    if doc.get(k) != v:
                        match = False
                        break
                if match:
                    return doc
            return None

        def delete_one(self, query):
            for i, doc in enumerate(self.data):
                match = True
                for k, v in query.items():
                    if doc.get(k) != v:
                        match = False
                        break
                if match:
                    self.data.pop(i)
                    m = Mock()
                    m.deleted_count = 1
                    return m
            m = Mock()
            m.deleted_count = 0
            return m

    orig_conv_col = workflow_state.conversation_collection
    orig_msg_col = workflow_state.message_collection

    mock_convs = MockCollection(conversations)
    mock_msgs = MockCollection(messages)

    workflow_state.conversation_collection = mock_convs
    workflow_state.message_collection = mock_msgs

    try:
        # Cross-shop deletion of message -> should fail because parent conversation check fails
        with pytest.raises(ValueError, match="Conversation not found"):
            workflow_state.delete_message(
                message_id=str(msg_a1_id),
                conversation_id=str(conv_a_id),
                application_id="app-1",
                shop_domain=shop_b,
            )

        # Successful deletion of message 1
        success = workflow_state.delete_message(
            message_id=str(msg_a1_id),
            conversation_id=str(conv_a_id),
            application_id="app-1",
            shop_domain=shop_a,
        )
        assert success is True

        # Verify only message 1 was deleted, message 2 and conversation remain
        assert len(mock_msgs.data) == 1
        assert mock_msgs.data[0]["_id"] == msg_a2_id
        assert len(mock_convs.data) == 1

    finally:
        workflow_state.conversation_collection = orig_conv_col
        workflow_state.message_collection = orig_msg_col
