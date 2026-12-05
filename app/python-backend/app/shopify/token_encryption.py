"""
Token encryption service for Shopify merchant access tokens.

Responsibilities:
- Encrypt Shopify access tokens before MongoDB storage.
- Decrypt tokens only inside trusted backend code when required.
- Use cryptography Fernet symmetric encryption.
- Read key from application settings (SHOPIFY_TOKEN_ENCRYPTION_KEY).
- Validate key configuration and fail safely if missing or invalid.
- Never log plaintext tokens or encryption keys.
"""

from __future__ import annotations

import base64
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


def _resolve_key(key: str | bytes | None = None) -> bytes:
    """
    Resolve and validate a Fernet encryption key.

    Returns the validated 32 url-safe base64-encoded key bytes.
    Raises ValueError or RuntimeError if missing or invalid.
    """
    if key is None:
        secret_val = settings.SHOPIFY_TOKEN_ENCRYPTION_KEY.get_secret_value()
        if not secret_val or not secret_val.strip():
            raise RuntimeError(
                "Shopify token encryption key is not configured. "
                "Set SHOPIFY_TOKEN_ENCRYPTION_KEY in .env."
            )
        raw_key = secret_val.strip().encode("utf-8")
    elif isinstance(key, str):
        if not key.strip():
            raise ValueError("Encryption key cannot be empty.")
        raw_key = key.strip().encode("utf-8")
    elif isinstance(key, bytes):
        if not key.strip():
            raise ValueError("Encryption key cannot be empty.")
        raw_key = key.strip()
    else:
        raise TypeError("Encryption key must be a string or bytes.")

    try:
        decoded = base64.urlsafe_b64decode(raw_key)
        if len(decoded) != 32:
            raise ValueError(
                f"Fernet key must be 32 url-safe base64-encoded bytes (got {len(decoded)} bytes)."
            )
        # Test constructing Fernet to ensure full validity
        Fernet(raw_key)
    except Exception as exc:
        raise ValueError(
            "Invalid SHOPIFY_TOKEN_ENCRYPTION_KEY. Ensure it is a valid 32-byte "
            "url-safe base64-encoded key generated via Fernet.generate_key()."
        ) from exc

    return raw_key


def get_fernet(key: str | bytes | None = None) -> Fernet:
    """Return an initialized Fernet cipher instance."""
    valid_key_bytes = _resolve_key(key)
    return Fernet(valid_key_bytes)


def is_encryption_configured(key: str | bytes | None = None) -> bool:
    """Check whether token encryption is configured with a valid key."""
    try:
        _resolve_key(key)
        return True
    except Exception:
        return False


def encrypt_token(plain_token: str, key: str | bytes | None = None) -> str:
    """
    Encrypt a plaintext Shopify access token.

    Never logs or leaks the token value.
    """
    if not isinstance(plain_token, str) or not plain_token.strip():
        raise ValueError("Cannot encrypt an empty or non-string access token.")

    fernet = get_fernet(key)
    token_bytes = plain_token.strip().encode("utf-8")
    encrypted_bytes = fernet.encrypt(token_bytes)
    return encrypted_bytes.decode("utf-8")


def decrypt_token(encrypted_token: str, key: str | bytes | None = None) -> str:
    """
    Decrypt an encrypted Shopify access token.

    Decrypted tokens must remain inside backend memory and never be logged.
    """
    if not isinstance(encrypted_token, str) or not encrypted_token.strip():
        raise ValueError("Cannot decrypt an empty or non-string ciphertext.")

    fernet = get_fernet(key)
    try:
        decrypted_bytes = fernet.decrypt(encrypted_token.strip().encode("utf-8"))
        return decrypted_bytes.decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError(
            "Failed to decrypt Shopify access token: invalid token or corrupted ciphertext."
        ) from exc
