
from pathlib import Path
import re


APP_SRC = Path(__file__).resolve().parents[2] / "src"

CLIENT_FILE = APP_SRC / "api" / "client.js"
API_FILE = APP_SRC / "utils" / "api.js"
AGENT_CHAT_HOOK_FILE = APP_SRC / "hooks" / "useAgentChat.js"
PROPOSAL_SERVICE_FILE = APP_SRC / "utils" / "proposalService.js"


def read_client():
    assert CLIENT_FILE.exists(), "Frontend API client file is missing."
    return CLIENT_FILE.read_text(encoding="utf-8")


def read_api():
    assert API_FILE.exists(), "Frontend API service file is missing."
    return API_FILE.read_text(encoding="utf-8")


def read_hook():
    assert AGENT_CHAT_HOOK_FILE.exists(), "Frontend useAgentChat hook is missing."
    return AGENT_CHAT_HOOK_FILE.read_text(encoding="utf-8")


def read_proposal_service():
    assert PROPOSAL_SERVICE_FILE.exists(), "Frontend proposalService.js is missing."
    return PROPOSAL_SERVICE_FILE.read_text(encoding="utf-8")


def test_frontend_uses_vite_api_url():
    source = read_client()

    assert "VITE_API_URL" in source
    assert "/api/v1" in source


def test_frontend_does_not_hardcode_localhost():
    source = read_api()

    assert "http://localhost:8000" not in source
    assert "http://127.0.0.1:8000" not in source


def test_chat_api_uses_correct_backend_route():
    source = read_api()

    assert "sendAgentMessage" in source
    assert "'/agent-chat/message'" in source


def test_chat_payload_contains_message_and_conversation_id():
    source = read_api()

    assert re.search(
        r"message\s*,\s*conversation_id:\s*validConvId",
        source,
    )


def test_confirmation_api_uses_correct_route():
    source = read_api()

    assert "confirmAgentTask" in source
    assert "'/agent-chat/confirm'" in source


def test_confirmation_payload_contains_task_and_decision():
    source = read_api()

    assert re.search(
        r"payload\.task_id\s*=\s*taskId",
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
    source = read_hook()

    assert "setIsLoading" in source
    assert "isLoading" in source


def test_frontend_has_error_handling():
    api_source = read_api()
    hook_source = read_hook()

    assert "friendlyMessage" in api_source
    assert "catch" in hook_source


def test_frontend_restores_conversation_history():
    source = read_hook()

    assert "getConversationMessages" in source
    assert "productrank_active_conv" in source
    assert "sessionStorage" in source


def test_frontend_persists_conversation_id():
    source = read_hook()

    assert "productrank_active_conv" in source
    assert "sessionStorage.setItem" in source


def test_frontend_supports_proposal_approval():
    source = read_proposal_service()

    assert "approveDescriptionProposal" in source
    assert "rejectDescriptionProposal" in source


def test_frontend_supports_task_confirmation():
    source = read_hook()

    assert "confirmAgentTask" in source
