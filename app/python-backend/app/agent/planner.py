import inspect
import json
import logging
import re

from app.agent.gemini_client import generate_gemini_text
from app.agent.intent_router import classify_product_intent
from app.core.config import settings

logger = logging.getLogger(__name__)

ALLOWED_TASK_TYPES = {
    "audit_catalog",
    "improve_catalog",
    "inspect_product",
    "product_suggestions",
    "compare_products",
    "general_question",
    "unsupported",
}

ALLOWED_AUDIT_FIELDS = {
    "title",
    "description",
    "category",
    "product_type",
    "vendor",
    "tags",
    "images",
    "sku",
    "barcode",
    "price",
    "compare_at_price",
    "inventory",
    "weight",
    "shipping",
    "metafields",
    "seo_title",
    "seo_description",
}

AUDIT_FIELD_ALIASES = {
    "descriptionhtml": "description",
    "description_html": "description",
    "image": "images",
    "image_alt": "images",
    "image_alt_text": "images",
    "images_alt_text": "images",
    "alt_text": "images",
    "alt": "images",
    "meta_title": "seo_title",
    "meta_description": "seo_description",
    "producttype": "product_type",
}

AUDIT_STATUS_ALIASES = {
    "issue": "issue",
    "missing": "issue",
    "poor": "issue",
    "weak": "issue",
    "incomplete": "issue",
    "needs_improvement": "issue",
    "needs_attention": "issue",
    "ok": "ok",
    "good": "ok",
    "valid": "ok",
    "present": "ok",
}


def _coerce_raw_response_text(raw_response: object) -> str:
    """Safely coerce provider responses (str, dict, or SDK response object) to text."""
    if raw_response is None:
        return ""
    if isinstance(raw_response, bytes):
        return raw_response.decode("utf-8", errors="replace").strip()
    if isinstance(raw_response, dict):
        return json.dumps(raw_response, ensure_ascii=False)
    if not isinstance(raw_response, str) and hasattr(raw_response, "text"):
        return str(getattr(raw_response, "text") or "").strip()
    return str(raw_response).strip()


def _strip_code_fence_markers(text: str) -> list[str]:
    """Return candidate strings: full text plus any fenced code block bodies."""
    candidates: list[str] = []
    if "```" in text:
        parts = text.split("```")
        for idx in range(1, len(parts), 2):
            block = parts[idx].lstrip()
            if block.lower().startswith("json"):
                first_nl = block.find("\n")
                block = block[first_nl + 1:] if first_nl != -1 else block[4:]
            block = block.strip()
            if block:
                candidates.append(block)
    candidates.append(text)
    return candidates


def parse_planner_response(raw_text: str) -> dict:
    """Convert the planner model's response into a validated JSON object.

    Uses json.JSONDecoder.raw_decode to safely extract a balanced JSON object
    even when surrounded by Markdown code fences or explanatory prose, while
    rejecting empty, truncated, single-quoted, or trailing-comma payloads.
    """
    text = _coerce_raw_response_text(raw_text)
    if not text:
        raise ValueError("Agent planner returned an empty response instead of valid JSON.")

    decoder = json.JSONDecoder()
    last_decode_error: json.JSONDecodeError | None = None

    for candidate in _strip_code_fence_markers(text):
        stripped = candidate.lstrip()
        # First try direct full-string JSON parse when it starts with '[' or '{'
        if stripped.startswith("["):
            try:
                parsed_root = json.loads(stripped)
            except json.JSONDecodeError as exc:
                last_decode_error = exc
            else:
                if not isinstance(parsed_root, dict):
                    raise ValueError("Agent plan must be a JSON object.")
                return parsed_root

        # Scan for balanced JSON objects using raw_decode
        search_from = 0
        while True:
            idx = candidate.find("{", search_from)
            if idx == -1:
                break
            try:
                obj, _end_idx = decoder.raw_decode(candidate, idx)
                if isinstance(obj, dict):
                    return obj
                raise ValueError("Agent plan must be a JSON object.")
            except json.JSONDecodeError as exc:
                last_decode_error = exc
                search_from = idx + 1

    if last_decode_error is not None:
        raise ValueError(
            f"Agent planner returned invalid JSON ({last_decode_error.msg} at position {last_decode_error.pos})."
        ) from last_decode_error

    raise ValueError("Agent planner did not return valid JSON.")


def validate_planner_schema(plan: dict) -> dict:
    """Validate required properties, types, and catalog filters on a parsed plan."""
    if not isinstance(plan, dict):
        raise ValueError("Agent plan must be a JSON object.")

    task_type = plan.get("task_type")
    if not isinstance(task_type, str) or not task_type.strip():
        raise ValueError("Agent planner response is missing required field 'task_type'.")

    scope = plan.get("scope")
    if scope is not None and not isinstance(scope, str):
        raise ValueError("Agent planner field 'scope' must be a string.")

    product_names = plan.get("product_names") or []
    if not isinstance(product_names, list) or any(
        not isinstance(name, str) or not name.strip()
        for name in product_names
    ):
        raise ValueError("Agent planner returned invalid product names.")

    field_filters = plan.get("field_filters", {})
    if field_filters is None:
        field_filters = {}
    if not isinstance(field_filters, dict):
        raise ValueError("Agent planner returned invalid catalog filters.")

    normalized_filters: dict[str, str] = {}
    for raw_field, raw_status in field_filters.items():
        if not isinstance(raw_field, str) or not isinstance(raw_status, str):
            raise ValueError("Agent planner returned an unsupported catalog filter.")
        field_key = raw_field.strip().lower()
        status_key = raw_status.strip().lower()
        canonical_status = AUDIT_STATUS_ALIASES.get(status_key)
        if canonical_status is None:
            raise ValueError("Agent planner returned an unsupported catalog filter.")
        if field_key == "seo":
            normalized_filters["seo_title"] = canonical_status
            normalized_filters["seo_description"] = canonical_status
            continue
        canonical_field = AUDIT_FIELD_ALIASES.get(field_key, field_key)
        if canonical_field not in ALLOWED_AUDIT_FIELDS:
            raise ValueError("Agent planner returned an unsupported catalog filter.")
        normalized_filters[canonical_field] = canonical_status

    validated = dict(plan)
    validated["field_filters"] = normalized_filters
    return validated


async def _call_planner_model(prompt: str) -> str:
    """Invoke generate_gemini_text with json_mode=True when supported."""
    try:
        sig = inspect.signature(generate_gemini_text)
        params = sig.parameters
        supports_json_mode = (
            "json_mode" in params
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        )
    except (TypeError, ValueError):
        supports_json_mode = False

    from app.services.ai_usage_service import ai_usage_scope

    with ai_usage_scope(sub_feature="Planning"):
        if supports_json_mode:
            return await generate_gemini_text(prompt, json_mode=True)
        return await generate_gemini_text(prompt)


def _get_provider_diag() -> tuple[str, str]:
    try:
        from app.agent.ai_providers.provider_manager import get_provider_manager
        meta = getattr(get_provider_manager(), "last_provider_metadata", None) or {}
        return str(meta.get("provider") or "unknown"), str(meta.get("model") or "unknown")
    except Exception:
        return "unknown", "unknown"


def format_conversation_history_for_planner(
    conversation_history: list | None,
    max_messages: int | None = None,
    max_total_chars: int | None = None,
) -> list[dict]:
    """
    Format and compact conversation history for the LLM planner.

    - Removes duplicate consecutive messages.
    - Preserves message chronological ordering.
    - Compacts verbose agent outputs (raw dumps, extensive product lists).
    - Preserves root user instruction (first merchant message in thread)
      along with the sliding window of most recent turns.
    - Enforces configurable message count and character budgets safely.
    """
    if not conversation_history:
        return []

    limit_msgs = max_messages if max_messages is not None else getattr(settings, "PLANNER_MAX_HISTORY_MESSAGES", 20)
    limit_chars = max_total_chars if max_total_chars is not None else getattr(settings, "PLANNER_MAX_HISTORY_CHARS", 12000)

    cleaned = []
    prev_key = None
    for item in conversation_history:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        if role not in {"merchant", "agent"} or not content:
            continue

        # Deduplication of identical consecutive messages
        dedup_key = (role, content)
        if dedup_key == prev_key:
            continue
        prev_key = dedup_key

        # Compact verbose messages to avoid context bloat (limit to 3000 chars)
        if role == "agent" and len(content) > 3000:
            compacted = content[:1500] + "\n... [compacted for context] ...\n" + content[-1000:]
        elif len(content) > 3000:
            compacted = content[:3000]
        else:
            compacted = content

        cleaned.append({"role": role, "content": compacted})

    if not cleaned:
        return []

    # Keep the most recent limit_msgs messages in chronological order
    selected = cleaned[-limit_msgs:] if len(cleaned) > limit_msgs else list(cleaned)

    # Ensure total character budget (drop oldest first)
    total_chars = sum(len(m["content"]) for m in selected)
    while total_chars > limit_chars and len(selected) > 1:
        total_chars -= len(selected[0]["content"])
        selected.pop(0)

    return selected


async def understand_merchant_request(
    message: str,
    conversation_history: list | None = None,
    store_profile: dict | None = None,
    active_rules: list[str] | None = None,
) -> dict:
    """
    Understand a merchant's instruction and create an execution plan.

    This function only plans. It does not update Shopify.
    """

    message = (message or "").strip()

    if not message:
        raise ValueError("Please enter an instruction for the agent.")

    safe_history = format_conversation_history_for_planner(conversation_history)

    rules_text = ""
    rules_list = list(active_rules or [])
    if store_profile and isinstance(store_profile, dict):
        for r in store_profile.get("rules") or []:
            if r and r not in rules_list:
                rules_list.append(r)
    if rules_list:
        rules_text = "\nACTIVE STORE RULES & POLICIES (must be respected during planning):\n" + "\n".join(f"- {r}" for r in rules_list) + "\n"

    from app.agent.system_instructions import build_planner_instructions

    prompt = build_planner_instructions(
        safe_history=safe_history,
        message=message,
        rules_text=rules_text,
    )

    raw_response = await _call_planner_model(prompt)

    try:
        plan = validate_planner_schema(parse_planner_response(raw_response))
    except ValueError as first_exc:
        provider_name, model_name = _get_provider_diag()
        resp_len = len(_coerce_raw_response_text(raw_response))
        logger.warning(
            "Planner parse/validation failed | provider=%s model=%s stage=initial response_length=%d error_type=%s detail=%s retried=True",
            provider_name,
            model_name,
            resp_len,
            type(first_exc).__name__,
            str(first_exc),
        )
        correction_prompt = (
            "Your previous planner output was invalid.\n"
            f"Validation error: {first_exc}\n\n"
            "Return ONLY one valid RFC 8259 JSON object (double-quoted keys and strings, "
            "no trailing commas, no Markdown code fences, no surrounding prose) matching:\n"
            "{\n"
            '  "task_type": "audit_catalog | improve_catalog | inspect_product | product_suggestions | compare_products | general_question | unsupported",\n'
            '  "scope": "all_products | specific_product | selected_products | unknown",\n'
            '  "product_id": null,\n'
            '  "product_names": [],\n'
            '  "goals": ["..."],\n'
            '  "requires_research": false,\n'
            '  "requires_merchant_approval": false,\n'
            '  "field_filters": {},\n'
            '  "merchant_response": "..."\n'
            "}\n"
            f"Original merchant instruction: {message}"
        )
        retry_response = await _call_planner_model(correction_prompt)
        try:
            plan = validate_planner_schema(parse_planner_response(retry_response))
            logger.info(
                "Planner correction retry succeeded | provider=%s model=%s stage=retry outcome=valid",
                provider_name,
                model_name,
            )
        except ValueError as retry_exc:
            retry_len = len(_coerce_raw_response_text(retry_response))
            logger.warning(
                "Planner correction retry failed | provider=%s model=%s stage=retry response_length=%d error_type=%s detail=%s outcome=failed",
                provider_name,
                model_name,
                retry_len,
                type(retry_exc).__name__,
                str(retry_exc),
            )
            raise ValueError(
                f"{retry_exc} Please rephrase your request and try again."
            ) from retry_exc

    suggestion_intent = re.search(
        r"\b(show|generate|give|provide|list)\b.*"
        r"\b(suggestions|recommendations)\b|"
        r"\b(improvement suggestions|product suggestions)\b",
        message,
        re.IGNORECASE,
    )

    product_id_match = re.search(
        r"\bproduct\s*id\s*[:#]?\s*(\d{8,})\b",
        message,
        re.IGNORECASE,
    )

    if suggestion_intent and product_id_match:
        plan["task_type"] = "product_suggestions"
        plan["scope"] = "specific_product"
        plan["product_id"] = product_id_match.group(1)

    


    task_type = plan.get("task_type")

    if task_type not in ALLOWED_TASK_TYPES:
        task_type = "unsupported"

    scope = plan.get("scope")

    if task_type == "compare_products":
        scope = "selected_products"
    elif scope not in {"all_products", "specific_product", "unknown"}:
        scope = "unknown"

    goals = plan.get("goals", [])

    if not isinstance(goals, list):
        goals = []

    product_names = plan.get("product_names") or []
    if not isinstance(product_names, list) or any(
        not isinstance(name, str) or not name.strip()
        for name in product_names
    ):
        raise ValueError("Agent planner returned invalid product names.")
    product_names = list(dict.fromkeys(
        name.strip()[:200] for name in product_names
    ))[:10]

    normalized_filters = plan.get("field_filters") or {}

    intent_details = classify_product_intent(message)
    if intent_details.get("improvement_type") and intent_details.get("improvement_type") != "general":
        improvement_type = intent_details["improvement_type"]
        target_fields = intent_details.get("target_fields", [])
    else:
        improvement_type = plan.get("improvement_type") or intent_details.get("improvement_type", "general")
        target_fields = plan.get("target_fields") or intent_details.get("target_fields", [])

    return {
        "task_type": task_type,
        "scope": scope,
        "product_id": plan.get("product_id"),
        "product_names": product_names,
        "improvement_type": improvement_type,
        "target_fields": target_fields,
        "goals": [
            str(goal).strip()
            for goal in goals
            if str(goal).strip()
        ],
        "requires_research": task_type == "improve_catalog",
        "requires_merchant_approval": task_type == "improve_catalog",
        "field_filters": normalized_filters,
        "merchant_response": str(
            plan.get("merchant_response") or
            "I have understood your request and prepared a plan."
        ),
    }