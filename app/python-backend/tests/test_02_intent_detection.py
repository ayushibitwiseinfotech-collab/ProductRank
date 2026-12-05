
import asyncio
import json

import pytest

from app.agent import planner
from app.agent.intent_router import classify_message, classify_product_intent


def make_gemini_response(
    task_type="audit_catalog",
    scope="all_products",
    product_id=None,
    goals=None,
    merchant_response="I understood your request.",
):
    """Build a valid planner response for mocked Gemini calls."""

    return json.dumps({
        "task_type": task_type,
        "scope": scope,
        "product_id": product_id,
        "goals": goals or ["Test goal"],
        "requires_research": False,
        "requires_merchant_approval": False,
        "merchant_response": merchant_response,
    })


def run_planner(message, monkeypatch, response, history=None):
    """Run the async planner without calling the real Gemini API."""

    async def fake_generate_gemini_text(prompt):
        return response

    monkeypatch.setattr(
        planner,
        "generate_gemini_text",
        fake_generate_gemini_text,
    )

    return asyncio.run(
        planner.understand_merchant_request(
            message,
            conversation_history=history,
        )
    )


# ---------------------------------------------------------
# 1. Planner response parsing
# ---------------------------------------------------------

def test_parse_valid_planner_json():
    raw = make_gemini_response()

    result = planner.parse_planner_response(raw)

    assert isinstance(result, dict)
    assert result["task_type"] == "audit_catalog"


def test_parse_json_inside_markdown_code_block():
    raw = (
        "```json\n"
        + make_gemini_response()
        + "\n```"
    )

    result = planner.parse_planner_response(raw)

    assert result["task_type"] == "audit_catalog"


def test_parse_invalid_json_raises_value_error():
    with pytest.raises(ValueError):
        planner.parse_planner_response('{"task_type": invalid}')


def test_parse_response_without_json_raises_value_error():
    with pytest.raises(ValueError):
        planner.parse_planner_response(
            "I cannot create a structured plan."
        )


def test_parse_non_object_json_raises_value_error():
    with pytest.raises(ValueError):
        planner.parse_planner_response("[1, 2, 3]")


# ---------------------------------------------------------
# 2. Empty merchant instruction
# ---------------------------------------------------------

def test_empty_instruction_is_rejected(monkeypatch):
    async def should_not_be_called(prompt):
        pytest.fail("Gemini should not be called for an empty message.")

    monkeypatch.setattr(
        planner,
        "generate_gemini_text",
        should_not_be_called,
    )

    with pytest.raises(
        ValueError,
        match="Please enter an instruction",
    ):
        asyncio.run(
            planner.understand_merchant_request("   ")
        )


# ---------------------------------------------------------
# 3. Supported task classification
# ---------------------------------------------------------

@pytest.mark.parametrize(
    "task_type",
    [
        "audit_catalog",
        "improve_catalog",
        "inspect_product",
        "product_suggestions",
        "general_question",
        "unsupported",
    ],
)
def test_supported_task_types_are_preserved(
    task_type,
    monkeypatch,
):
    response = make_gemini_response(
        task_type=task_type,
        scope="specific_product",
        product_id="12345678",
    )

    result = run_planner(
        "Please process this request.",
        monkeypatch,
        response,
    )

    assert result["task_type"] == task_type


def test_invalid_task_type_becomes_unsupported(monkeypatch):
    response = make_gemini_response(
        task_type="unknown_task",
    )

    result = run_planner(
        "Please process this request.",
        monkeypatch,
        response,
    )

    assert result["task_type"] == "unsupported"


# ---------------------------------------------------------
# 4. Approval and research requirements
# ---------------------------------------------------------

def test_improve_catalog_requires_research_and_approval(
    monkeypatch,
):
    response = make_gemini_response(
        task_type="improve_catalog",
    )

    result = run_planner(
        "Improve my product descriptions.",
        monkeypatch,
        response,
    )

    assert result["task_type"] == "improve_catalog"
    assert result["requires_research"] is True
    assert result["requires_merchant_approval"] is True


@pytest.mark.parametrize(
    "task_type",
    [
        "audit_catalog",
        "inspect_product",
        "product_suggestions",
        "general_question",
        "unsupported",
    ],
)
def test_read_only_and_non_improvement_tasks_do_not_require_approval(
    task_type,
    monkeypatch,
):
    response = make_gemini_response(
        task_type=task_type,
    )

    result = run_planner(
        "Please process this request.",
        monkeypatch,
        response,
    )

    assert result["requires_research"] is False
    assert result["requires_merchant_approval"] is False


# ---------------------------------------------------------
# 5. Product suggestions special handling
# ---------------------------------------------------------

def test_product_suggestions_with_product_id_are_classified_correctly(
    monkeypatch,
):
    response = make_gemini_response(
        task_type="audit_catalog",
        scope="all_products",
    )

    result = run_planner(
        "Show suggestions for product id 12345678",
        monkeypatch,
        response,
    )

    assert result["task_type"] == "product_suggestions"
    assert result["scope"] == "specific_product"
    assert result["product_id"] == "12345678"
    assert result["requires_research"] is False
    assert result["requires_merchant_approval"] is False


def test_product_suggestions_do_not_become_improve_catalog(
    monkeypatch,
):
    response = make_gemini_response(
        task_type="product_suggestions",
        scope="specific_product",
        product_id="12345678",
    )

    result = run_planner(
        "Show product suggestions.",
        monkeypatch,
        response,
    )

    assert result["task_type"] == "product_suggestions"
    assert result["requires_research"] is False
    assert result["requires_merchant_approval"] is False


def test_suggestions_without_product_id_do_not_invent_id(
    monkeypatch,
):
    response = make_gemini_response(
        task_type="product_suggestions",
        scope="specific_product",
        product_id=None,
    )

    result = run_planner(
        "Show product suggestions for my rose plant.",
        monkeypatch,
        response,
    )

    assert result["task_type"] == "product_suggestions"
    assert result["product_id"] is None


# ---------------------------------------------------------
# 6. Scope and product ID validation
# ---------------------------------------------------------

def test_invalid_scope_becomes_unknown(monkeypatch):
    response = make_gemini_response(
        task_type="audit_catalog",
        scope="every_product",
    )

    result = run_planner(
        "Audit my catalog.",
        monkeypatch,
        response,
    )

    assert result["scope"] == "unknown"


def test_product_id_is_not_invented_by_python_code(monkeypatch):
    response = make_gemini_response(
        task_type="inspect_product",
        scope="specific_product",
        product_id=None,
    )

    result = run_planner(
        "Inspect my rose plant.",
        monkeypatch,
        response,
    )

    assert result["product_id"] is None


# ---------------------------------------------------------
# 7. Goals and merchant response validation
# ---------------------------------------------------------

def test_non_list_goals_become_empty_list(monkeypatch):
    response = json.dumps({
        "task_type": "audit_catalog",
        "scope": "all_products",
        "product_id": None,
        "goals": "not a list",
        "merchant_response": "Audit plan ready.",
    })

    result = run_planner(
        "Audit my catalog.",
        monkeypatch,
        response,
    )

    assert result["goals"] == []


def test_goals_are_converted_to_clean_strings(monkeypatch):
    response = json.dumps({
        "task_type": "audit_catalog",
        "scope": "all_products",
        "product_id": None,
        "goals": ["  Check images  ", "", None, 123],
        "merchant_response": "Audit plan ready.",
    })

    result = run_planner(
        "Audit my catalog.",
        monkeypatch,
        response,
    )

    assert result["goals"] == [
        "Check images",
        "None",
        "123",
    ]


def test_missing_merchant_response_uses_default(monkeypatch):
    response = json.dumps({
        "task_type": "general_question",
        "scope": "unknown",
        "product_id": None,
        "goals": [],
    })

    result = run_planner(
        "What can this agent do?",
        monkeypatch,
        response,
    )

    assert result["merchant_response"] == (
        "I have understood your request and prepared a plan."
    )


# ---------------------------------------------------------
# 8. Conversation history handling
# ---------------------------------------------------------

def test_history_is_filtered_and_limited_in_prompt(monkeypatch):
    captured = {}

    async def fake_generate_gemini_text(prompt):
        captured["prompt"] = prompt
        return make_gemini_response(
            task_type="general_question",
            scope="unknown",
        )

    monkeypatch.setattr(
        planner,
        "generate_gemini_text",
        fake_generate_gemini_text,
    )

    history = [
        {"role": "merchant", "content": f"Message {i}"}
        for i in range(22)
    ]

    history.append({
        "role": "system",
        "content": "This role should be excluded.",
    })

    history.append("This is not a dictionary.")

    asyncio.run(
        planner.understand_merchant_request(
            "What can you do?",
            conversation_history=history,
        )
    )

    prompt = captured["prompt"]

    assert "Message 2" in prompt
    assert "Message 21" in prompt
    assert "Message 0" not in prompt
    assert "This role should be excluded." not in prompt
    assert "This is not a dictionary." not in prompt


def test_history_content_is_limited_to_3000_characters(monkeypatch):
    captured = {}

    async def fake_generate_gemini_text(prompt):
        captured["prompt"] = prompt
        return make_gemini_response(
            task_type="general_question",
            scope="unknown",
        )

    monkeypatch.setattr(
        planner,
        "generate_gemini_text",
        fake_generate_gemini_text,
    )

    history = [{
        "role": "merchant",
        "content": "A" * 4000,
    }]

    asyncio.run(
        planner.understand_merchant_request(
            "What can you do?",
            conversation_history=history,
        )
    )

    assert "A" * 3000 in captured["prompt"]
    assert "A" * 3001 not in captured["prompt"]


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Audit my catalog.", "catalog_audit"),
        ("How many products are in my Store?", "catalog_product_count"),
        ("Find products with missing descriptions.", "catalog_issue_filter"),
        ("Find products with missing images.", "catalog_issue_filter"),
        ("Show products with poor SEO.", "catalog_issue_filter"),
        ("Improve descriptions for products with low readiness scores.", "catalog_improvement"),
    ],
)
def test_requested_catalog_commands_have_deterministic_routes(message, expected):
    assert classify_message(message) == expected


def test_low_readiness_description_request_is_an_approved_improvement_intent():
    message = "Improve descriptions for products with low readiness scores."

    assert classify_message(message) == "catalog_improvement"
    assert classify_product_intent(message) == {
        "improvement_type": "description",
        "target_fields": ["descriptionHtml"],
        "action_type": "improve",
        "is_image_request": False,
    }


#python -m pytest tests/test_02_intent_detection.py -v