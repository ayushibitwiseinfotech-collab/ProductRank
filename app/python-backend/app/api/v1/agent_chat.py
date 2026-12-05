"""
Agent Chat API — Compatibility Facade and Router Aggregator.

This module preserves the original public API, router mount point, and import
paths for app.api.v1.agent_chat. Responsibilities have been modularized into:
  - agent_chat_routes.py: HTTP endpoint definitions and routing
  - agent_chat_dependencies.py: Store context dependencies and authorization
  - agent_chat_helpers.py: Invocation wrapping, message persistence, and issue workflows

All public routes, helper functions, and monkeypatchable targets remain accessible
at this module level for 100% backward compatibility with tests and callers.
"""

import logging
from fastapi import APIRouter, Depends, HTTPException
from pymongo.errors import PyMongoError

# Re-export business logic targets for caller and test monkeypatch compatibility
from app.agent.catalog.issue_report import build_issue_report
from app.agent.confirmation import confirm_merchant_task
from app.agent.intent_router import classify_message
from app.agent.orchestrator import run_merchant_agent
from app.agent.service import research_product_evidence
from app.agent.task_manager import (
    create_conversation,
    create_task,
    get_conversation_messages,
    save_message,
    update_task,
    validate_conversation,
)
from app.agent.tools import audit_catalog_tool
from app.shopify.client import ShopifyClient, ShopifyProductScanError
from app.schemas.agent import (
    AgentConfirmationRequest,
    AgentMessageRequest,
    ResearchTestRequest,
)

# Re-export dependencies
from app.api.v1.agent_chat_dependencies import (
    StoreContext,
    catalog_read_context,
    proposals_write_context,
    require_permission,
    require_store_context,
    tasks_confirm_context,
    tasks_read_context,
)

# Re-export helpers
from app.api.v1.agent_chat_helpers import (
    _answer_catalog_issue_request,
    _call,
    _call_async,
    _save_simple_chat_message,
    get_chat_symbol,
)

# Re-export routes and router
from app.api.v1.agent_chat_routes import (
    confirm_agent_task,
    create_guideline,
    delete_guideline,
    delete_store_memory,
    get_guideline,
    get_relevant_memories,
    get_single_memory,
    list_guidelines,
    list_store_memories,
    read_conversation_messages,
    record_store_memory,
    router,
    send_agent_message,
    test_product_research,
    toggle_guideline_status,
    update_guideline,
    update_store_memory,
)

logger = logging.getLogger(__name__)

__all__ = [
    # Router
    "router",
    # Route endpoints
    "send_agent_message",
    "confirm_agent_task",
    "test_product_research",
    "read_conversation_messages",
    "create_guideline",
    "list_guidelines",
    "get_guideline",
    "update_guideline",
    "delete_guideline",
    "toggle_guideline_status",
    "record_store_memory",
    "list_store_memories",
    "get_relevant_memories",
    "get_single_memory",
    "update_store_memory",
    "delete_store_memory",
    # Helpers
    "_call",
    "_call_async",
    "_save_simple_chat_message",
    "_answer_catalog_issue_request",
    "get_chat_symbol",
    # Dependencies
    "StoreContext",
    "require_store_context",
    "require_permission",
    "catalog_read_context",
    "tasks_confirm_context",
    "tasks_read_context",
    "proposals_write_context",
    # Workflow & task targets (monkeypatch targets for test compatibility)
    "build_issue_report",
    "confirm_merchant_task",
    "classify_message",
    "run_merchant_agent",
    "research_product_evidence",
    "create_conversation",
    "create_task",
    "get_conversation_messages",
    "save_message",
    "update_task",
    "validate_conversation",
    "audit_catalog_tool",
    # Client & error classes
    "ShopifyClient",
    "ShopifyProductScanError",
    # Request schemas
    "AgentConfirmationRequest",
    "AgentMessageRequest",
    "ResearchTestRequest",
    # Shared objects
    "logger",
]
