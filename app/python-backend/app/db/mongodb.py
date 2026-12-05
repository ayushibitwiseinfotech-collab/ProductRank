
import os
import sys

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from app.core.config import settings

# Connect to MongoDB Atlas (fallback to local in testing/sandbox)
is_test_env = (
    "PYTEST_CURRENT_TEST" in os.environ
    or "pytest" in sys.modules
    or "test" in str(os.environ.get("ENVIRONMENT", "")).lower()
)
mongodb_uri = os.environ.get("MONGODB_URI") or settings.MONGODB_URI
if is_test_env and "mongodb+srv" in mongodb_uri:
    mongodb_uri = "mongodb://127.0.0.1:27017/shopify_agent_platform"

# Atlas SRV + TLS handshakes commonly exceed 300ms; use 5000ms outside unit tests.
mongo_timeout_ms = 300 if is_test_env else 5000

try:
    mongo_client = MongoClient(
        mongodb_uri,
        serverSelectionTimeoutMS=mongo_timeout_ms,
        connectTimeoutMS=mongo_timeout_ms,
        socketTimeoutMS=20000,
        timeoutMS=25000,
    )
except Exception:
    mongo_client = MongoClient(
        "mongodb://127.0.0.1:27017/shopify_agent_platform",
        serverSelectionTimeoutMS=mongo_timeout_ms,
        connectTimeoutMS=mongo_timeout_ms,
        socketTimeoutMS=20000,
        timeoutMS=25000,
    )

# Select database
database = mongo_client[settings.MONGODB_DATABASE]

# Consolidated audit and Undo history.
# Keep the old variable names as aliases for existing imports.
audit_history_collection = database["audit_history"]
audit_collection = audit_history_collection
undo_snapshot_collection = audit_history_collection

# Other collections used by the agent
proposal_collection = database["description_proposals"]
image_proposal_collection = database["image_proposals"]
shopify_connection_collection = database["shopify_connections"]
store_profile_collection = database["store_profiles"]
merchant_rule_collection = database["merchant_rules"]
store_memory_collection = database["store_memories"]
ai_usage_collection = database["ai_usage_records"]
ai_credentials_collection = database["ai_merchant_credentials"]
product_research_collection = database["product_research"]


def init_db_indexes():
    """Initialize all MongoDB indexes across application and connection repositories safely."""
    try:
        if not check_mongodb():
            return False
        from app.repositories.application_registry import ensure_application_indexes
        from app.repositories.shopify_connections import ensure_shopify_connection_indexes
        from app.repositories.store_profiles import ensure_store_profile_indexes
        from app.repositories.merchant_rules import ensure_merchant_rule_indexes
        from app.repositories.store_memory import ensure_store_memory_indexes
        from app.repositories.workflow_state import ensure_workflow_state_indexes
        from app.repositories.image_proposals import ensure_image_proposal_indexes
        from app.services.bulk_job_service import _ensure_bulk_job_indexes

        index_tasks = [
            ensure_application_indexes,
            ensure_shopify_connection_indexes,
            ensure_store_profile_indexes,
            ensure_merchant_rule_indexes,
            ensure_store_memory_indexes,
            ensure_workflow_state_indexes,
            ensure_image_proposal_indexes,
            _ensure_bulk_job_indexes,
        ]
        for task in index_tasks:
            try:
                task()
            except Exception:
                pass

        try:
            proposal_collection.create_index([("store", 1), ("approval_status", 1), ("product_id", 1)])
            proposal_collection.create_index([("store", 1), ("approval_status", 1), ("updated_at", -1)])
            proposal_collection.create_index("task_id")
            proposal_collection.create_index("conversation_id")
        except Exception:
            pass

        try:
            audit_collection.create_index(
                [("store", 1), ("created_at", -1)]
            )
            audit_collection.create_index(
                [("record_type", 1), ("store", 1), ("created_at", -1)]
            )
            audit_collection.create_index(
                [("record_type", 1), ("proposal_id", 1)]
            )
            audit_collection.create_index(
                [("record_type", 1), ("store", 1), ("results.product_id", 1)]
            )
            audit_collection.create_index(
                [("record_type", 1), ("store", 1), ("products.id", 1)]
            )
            audit_collection.create_index(
                [("record_type", 1), ("store", 1), ("application_id", 1), ("created_at", -1)]
            )
        except Exception:
            pass

        try:
            ai_usage_collection.create_index(
                [("application_id", 1), ("shop_domain", 1), ("created_at", -1)]
            )
            ai_usage_collection.create_index(
                [("application_id", 1), ("shop_domain", 1), ("conversation_id", 1), ("created_at", -1)]
            )
            ai_usage_collection.create_index(
                [("application_id", 1), ("shop_domain", 1), ("request_id", 1)],
                unique=True,
                sparse=True,
            )
            ai_usage_collection.create_index(
                [("application_id", 1), ("shop_domain", 1), ("provider", 1), ("feature", 1)]
            )
            ai_credentials_collection.create_index(
                [("application_id", 1), ("shop_domain", 1)]
            )
        except Exception:
            pass

        return True
    except Exception:
        return False


def check_mongodb():
    """Check whether MongoDB is reachable."""
    try:
        mongo_client.admin.command("ping")
        return True
    except PyMongoError:
        return False


def close_mongodb():
    """Close the MongoDB connection."""
    mongo_client.close()
