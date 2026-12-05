
import hashlib
import hmac
import secrets
import uuid
from app.repositories.application_registry import (
    create_application,
    create_application_credential,
    list_application_credentials,
    revoke_application_credential,
)

def generate_application_id() -> str:
    """Generate a unique external application ID."""
    return f"app_{uuid.uuid4().hex}"


def generate_api_credentials() -> dict:
    """Generate an API key and its storage hash."""
    key_id = secrets.token_hex(8)
    secret = secrets.token_urlsafe(32)
    api_key = f"cra_{key_id}_{secret}"

    key_hash = hash_api_key(api_key)

    return {
        "key_id": key_id,
        "api_key": api_key,
        "key_hash": key_hash,
    }


def hash_api_key(api_key: str) -> str:
    """Return the SHA-256 hash of an API key."""
    return hashlib.sha256(
        api_key.encode("utf-8")
    ).hexdigest()


def verify_api_key(api_key: str, stored_hash: str) -> bool:
    """Safely compare an API key against its stored hash."""
    if not api_key or not stored_hash:
        return False

    supplied_hash = hash_api_key(api_key)

    return hmac.compare_digest(
        supplied_hash,
        stored_hash,
    )


def register_application(application_data: dict) -> dict:
    """
    Register an external application in MongoDB.

    The plaintext API key is returned once and is never
    passed to the MongoDB repository.
    """
    application_id = generate_application_id()
    credentials = generate_api_credentials()

    application = {
        "application_id": application_id,
        "name": application_data["name"],
        "description": application_data.get("description", ""),
        "connection_types": application_data["connection_types"],
        "permissions": application_data["permissions"],
    }

    credential = {
        "key_id": credentials["key_id"],
        "key_hash": credentials["key_hash"],
    }

    saved_application = create_application(
        application,
        credential,
    )

    return {
        "application_id": saved_application["application_id"],
        "name": saved_application["name"],
        "description": saved_application["description"],
        "connection_types": saved_application["connection_types"],
        "permissions": saved_application["permissions"],
        "api_key": credentials["api_key"],
        "status": saved_application["status"],
    }

def rotate_application_api_key(application_id: str) -> dict:
    """
    Generate a replacement API key and revoke previous active keys.

    The new plaintext API key is returned only once.
    """
    credentials = generate_api_credentials()

    # Store the replacement credential first.
    create_application_credential(
        application_id,
        {
            "key_id": credentials["key_id"],
            "key_hash": credentials["key_hash"],
        },
    )

    # Revoke previously active credentials.
    existing_credentials = list_application_credentials(
        application_id
    )

    revoked_count = 0

    for credential in existing_credentials:
        if (
            credential["key_id"] != credentials["key_id"]
            and credential["status"] == "active"
        ):
            if revoke_application_credential(
                application_id,
                credential["key_id"],
            ):
                revoked_count += 1

    return {
        "application_id": application_id,
        "key_id": credentials["key_id"],
        "api_key": credentials["api_key"],
        "status": "active",
        "previous_keys_revoked": revoked_count,
    }
