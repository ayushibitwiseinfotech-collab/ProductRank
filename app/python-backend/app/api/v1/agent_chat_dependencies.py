"""
Dependencies and store context helpers for Agent Chat API.

Provides shared dependencies, store context resolution, and permission
verification for chat, rules, and memory endpoints.
"""

from app.integrations.auth import require_permission
from app.integrations.merchant_context import StoreContext, require_store_context

# Standard StoreContext dependencies with permission checks and legacy fallback
catalog_read_context = require_store_context("catalog:read", allow_legacy_fallback=True)
tasks_confirm_context = require_store_context("tasks:confirm", allow_legacy_fallback=True)
tasks_read_context = require_store_context("tasks:read", allow_legacy_fallback=True)
proposals_write_context = require_store_context("proposals:write", allow_legacy_fallback=True)

__all__ = [
    "StoreContext",
    "require_store_context",
    "require_permission",
    "catalog_read_context",
    "tasks_confirm_context",
    "tasks_read_context",
    "proposals_write_context",
]
