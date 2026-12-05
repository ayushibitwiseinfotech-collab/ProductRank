
from datetime import datetime, timezone

from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from app.db.mongodb import database


# Dedicated collections for external application registration.
application_collection = database["connected_applications"]
credential_collection = database["application_credentials"]


def current_time():
    """Return the current UTC time."""
    return datetime.now(timezone.utc)


def ensure_application_indexes():
    """
    Create indexes required by the application registry.

    Call this during application startup after MongoDB is available.
    """
    application_collection.create_index(
        [("application_id", ASCENDING)],
        unique=True,
        name="unique_application_id",
    )

    application_collection.create_index(
        [("status", ASCENDING)],
        name="application_status",
    )

    credential_collection.create_index(
        [("key_id", ASCENDING)],
        unique=True,
        name="unique_credential_key_id",
    )

    credential_collection.create_index(
        [("application_id", ASCENDING)],
        name="credential_application_id",
    )


def create_application(application: dict, credential: dict):
    """
    Create an application and its credential record.

    The credential must contain a key ID and a hashed API key.
    The plaintext API key must never be passed to this repository.
    """
    now = current_time()

    application_document = {
        "application_id": application["application_id"],
        "name": application["name"],
        "description": application.get("description", ""),
        "connection_types": application["connection_types"],
        "permissions": application["permissions"],
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }

    credential_document = {
        "key_id": credential["key_id"],
        "application_id": application["application_id"],
        "key_hash": credential["key_hash"],
        "status": "active",
        "created_at": now,
        "revoked_at": None,
    }

    inserted_application_id = None

    try:
        result = application_collection.insert_one(
            application_document
        )
        inserted_application_id = result.inserted_id

        credential_collection.insert_one(
            credential_document
        )

    except Exception:
        # Avoid leaving an application without its initial credential.
        if inserted_application_id is not None:
            application_collection.delete_one(
                {"_id": inserted_application_id}
            )
        raise

    return application_document


def get_application(application_id: str):
    """Find an application by its public application ID."""
    return application_collection.find_one(
        {"application_id": application_id},
        {"_id": 0},
    )


def list_applications(limit: int = 100):
    """Return registered applications without credential data."""
    safe_limit = max(1, min(int(limit), 500))

    return list(
        application_collection.find(
            {},
            {"_id": 0},
        )
        .sort("created_at", -1)
        .limit(safe_limit)
    )


def update_application_status(
    application_id: str,
    status: str,
):
    """Activate or deactivate an application."""
    if status not in {"active", "inactive"}:
        raise ValueError("Invalid application status.")

    application = application_collection.find_one_and_update(
        {"application_id": application_id},
        {
            "$set": {
                "status": status,
                "updated_at": current_time(),
            }
        },
        return_document=True,
        projection={"_id": 0},
    )

    if not application:
        return None

    if status == "inactive":
        credential_collection.update_many(
            {"application_id": application_id},
            {
                "$set": {
                    "status": "inactive",
                    "revoked_at": current_time(),
                }
            },
        )

    return application
def get_credential_by_key_id(key_id: str):
    """Find an active credential by its key ID."""
    return credential_collection.find_one(
        {
            "key_id": key_id,
            "status": "active",
        },
        {"_id": 0},
    )


def get_active_application(application_id: str):
    """Find an active registered application."""
    return application_collection.find_one(
        {
            "application_id": application_id,
            "status": "active",
        },
        {"_id": 0},
    )

def create_application_credential(application_id: str, credential: dict):
    """Store a newly generated credential for an existing application."""
    application = get_active_application(application_id)

    if not application:
        raise ValueError("Application not found or inactive.")

    credential_document = {
        "key_id": credential["key_id"],
        "application_id": application_id,
        "key_hash": credential["key_hash"],
        "status": "active",
        "created_at": current_time(),
        "revoked_at": None,
    }

    credential_collection.insert_one(credential_document)

    return {
        "key_id": credential_document["key_id"],
        "application_id": application_id,
        "status": "active",
    }


def revoke_application_credentials(application_id: str):
    """Revoke all active credentials belonging to an application."""
    result = credential_collection.update_many(
        {
            "application_id": application_id,
            "status": "active",
        },
        {
            "$set": {
                "status": "revoked",
                "revoked_at": current_time(),
            }
        },
    )

    return result.modified_count


def revoke_application_credential(application_id: str, key_id: str):
    """Revoke one active credential belonging to an application."""
    result = credential_collection.update_one(
        {
            "application_id": application_id,
            "key_id": key_id,
            "status": "active",
        },
        {
            "$set": {
                "status": "revoked",
                "revoked_at": current_time(),
            }
        },
    )

    return result.modified_count == 1


def list_application_credentials(application_id: str):
    """List credentials without exposing their hashes."""
    return list(
        credential_collection.find(
            {"application_id": application_id},
            {
                "_id": 0,
                "key_id": 1,
                "application_id": 1,
                "status": 1,
                "created_at": 1,
                "revoked_at": 1,
            },
        ).sort("created_at", -1)
    )


def add_application_permission(application_id: str, permission: str):
    """Add one permission without overwriting existing permissions."""
    if permission != "images:write":
        raise ValueError("Only the images:write permission can be granted here.")

    return application_collection.find_one_and_update(
        {
            "application_id": application_id,
            "status": "active",
        },
        {
            "$addToSet": {"permissions": permission},
            "$set": {"updated_at": current_time()},
        },
        return_document=True,
        projection={"_id": 0},
    )
