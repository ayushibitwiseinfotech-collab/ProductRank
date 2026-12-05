
from pathlib import Path
import re


PROJECT_ROOT = Path(__file__).resolve().parents[1]

API_FILE = (
    PROJECT_ROOT
    / "frontend"
    / "src"
    / "services"
    / "api.js"
)

APP_FILE = (
    PROJECT_ROOT
    / "frontend"
    / "src"
    / "App.jsx"
)


def read_api():
    assert API_FILE.exists(), "Frontend API service file is missing."
    return API_FILE.read_text(encoding="utf-8")


def read_app():
    assert APP_FILE.exists(), "Frontend App.jsx is missing."
    return APP_FILE.read_text(encoding="utf-8")


def test_frontend_uses_vite_api_url():
    source = read_api()

    assert "VITE_API_URL" in source
    assert "/api/v1" in source


def test_frontend_does_not_hardcode_localhost():
    source = read_api()

    assert "http://localhost:8000" not in source
    assert "http://127.0.0.1:8000" not in source


def test_chat_api_uses_correct_backend_route():
    source = read_api()

    assert "sendAgentMessage" in source
    assert "post('/agent-chat/message'" in source


def test_chat_payload_contains_message_and_conversation_id():
    source = read_api()

    assert re.search(
        r"message\s*,\s*conversation_id:\s*conversationId",
        source,
    )


def test_confirmation_api_uses_correct_route():
    source = read_api()

    assert "confirmAgentTask" in source
    assert "post('/agent-chat/confirm'" in source


def test_confirmation_payload_contains_task_and_decision():
    source = read_api()

    assert re.search(
        r"task_id:\s*taskId",
        source,
    )
    assert re.search(
        r"approved",
        source,
    )


def test_history_api_uses_correct_route():
    source = read_api()

    assert "getConversationMessages" in source
    assert "/agent-chat/conversations/" in source
    assert "/messages" in source


def test_product_proposal_api_functions_exist():
    source = read_api()

    required_functions = [
        "createDescriptionProposal",
        "getDescriptionProposal",
        "approveDescriptionProposal",
        "rejectDescriptionProposal",
        "verifyDescriptionProposal",
    ]

    for function_name in required_functions:
        assert function_name in source


def test_frontend_has_loading_state():
    source = read_app()

    assert "setLoading" in source
    assert "loading" in source


def test_frontend_has_error_handling():
    source = read_app()

    assert "getFriendlyErrorMessage" in source
    assert "catch" in source


def test_frontend_restores_conversation_history():
    source = read_app()

    assert "getConversationMessages" in source
    assert "CONVERSATION_STORAGE_KEY" in source
    assert "localStorage" in source


def test_frontend_persists_conversation_id():
    source = read_app()

    assert "shopify-agent-conversation-id" in source
    assert "localStorage.setItem" in source


def test_frontend_supports_proposal_approval():
    source = read_app()

    assert "approveDescriptionProposal" in source
    assert "rejectDescriptionProposal" in source


def test_frontend_supports_task_confirmation():
    source = read_app()

    assert "confirmAgentTask" in source
