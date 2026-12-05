"""
Focused test suite for Phase 1: Secure Shopify Merchant Connections.

Tests:
1. Token encryption and decryption (Fernet key validation, encrypt/decrypt roundtrip, corruption handling).
2. MongoDB repository queries and application isolation.
3. Domain validation and schemas (ensuring no tokens in responses).
4. Shopify HMAC verification and signed anti-CSRF state.
5. Shopify OAuth API routes (authorize, callback, list, get, disconnect).
6. Compatibility preservation for existing single-store client.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.api.v1.shopify_oauth import (
    generate_oauth_state,
    verify_oauth_state,
    verify_shopify_hmac,
)
from app.core.config import settings
from app.integrations.auth import authenticate_application
from app.main import app
from app.repositories import shopify_connections as repo
from app.schemas.shopify_connection import (
    ShopifyConnectionResponse,
    normalize_shop_domain,
)
from app.shopify import token_encryption


TEST_FERNET_KEY = Fernet.generate_key().decode()
TEST_CLIENT_SECRET = "test_shopify_client_secret_xyz123"


def _matches(doc: dict, query: dict) -> bool:
    for k, v in query.items():
        if doc.get(k) != v:
            return False
    return True


class FakeCursor:
    def __init__(self, documents):
        self.documents = list(documents)

    def sort(self, field, order=-1):
        self.documents.sort(
            key=lambda x: str(x.get(field, "")),
            reverse=(order == -1),
        )
        return self

    def limit(self, count):
        self.documents = self.documents[:count]
        return self

    def __iter__(self):
        return iter(self.documents)


class FakeMongoCollection:
    def __init__(self):
        self.documents = []

    def create_index(self, *args, **kwargs):
        pass

    def find_one(self, query, projection=None):
        for doc in self.documents:
            if _matches(doc, query):
                res = dict(doc)
                if projection and projection.get("_id") == 0:
                    res.pop("_id", None)
                if projection and projection.get("encrypted_access_token") == 0:
                    res.pop("encrypted_access_token", None)
                return res
        return None

    def find(self, query, projection=None):
        results = []
        for doc in self.documents:
            if _matches(doc, query):
                res = dict(doc)
                if projection and projection.get("_id") == 0:
                    res.pop("_id", None)
                if projection and projection.get("encrypted_access_token") == 0:
                    res.pop("encrypted_access_token", None)
                results.append(res)
        return FakeCursor(results)

    def find_one_and_update(self, query, update, upsert=False, return_document=True, projection=None):
        target = None
        for doc in self.documents:
            if _matches(doc, query):
                target = doc
                break

        if target is None:
            if not upsert:
                return None
            target = dict(query)
            target["_id"] = ObjectId()
            if "$setOnInsert" in update:
                target.update(update["$setOnInsert"])
            self.documents.append(target)

        if "$set" in update:
            target.update(update["$set"])

        res = dict(target)
        if projection and projection.get("_id") == 0:
            res.pop("_id", None)
        if projection and projection.get("encrypted_access_token") == 0:
            res.pop("encrypted_access_token", None)
        return res

    def update_one(self, query, update):
        for doc in self.documents:
            if _matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                return

    def update_many(self, query, update):
        for doc in self.documents:
            if _matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])


@pytest.fixture(autouse=True)
def configure_test_encryption_and_mongo(monkeypatch):
    """Set up test Fernet key, client secret, and mocked MongoDB collection."""
    # Mock settings
    monkeypatch.setattr(
        settings.SHOPIFY_TOKEN_ENCRYPTION_KEY,
        "get_secret_value",
        lambda: TEST_FERNET_KEY,
    )
    monkeypatch.setattr(
        settings.SHOPIFY_CLIENT_SECRET,
        "get_secret_value",
        lambda: TEST_CLIENT_SECRET,
    )
    monkeypatch.setattr(settings, "SHOPIFY_CLIENT_ID", "test_client_id_456")

    # Mock MongoDB collection
    fake_collection = FakeMongoCollection()
    monkeypatch.setattr(repo, "connection_collection", fake_collection)

    yield


@pytest.fixture
def auth_app_client():
    """TestClient with authenticated application dependency override."""
    test_app = {
        "application_id": "app-test-1",
        "name": "Integration Test App",
        "connection_types": ["rest"],
        "permissions": ["catalog:read"],
    }
    app.dependency_overrides[authenticate_application] = lambda: test_app
    client = TestClient(app)
    yield client
    app.dependency_overrides.pop(authenticate_application, None)


# -------------------------------------------------------------
# 1. TOKEN ENCRYPTION & DECRYPTION TESTS
# -------------------------------------------------------------

def test_token_encryption_roundtrip():
    """Verify encrypting and decrypting returns the original token."""
    raw_token = "shpat_abc1234567890def"
    encrypted = token_encryption.encrypt_token(raw_token, key=TEST_FERNET_KEY)

    assert encrypted != raw_token
    assert len(encrypted) > len(raw_token)

    decrypted = token_encryption.decrypt_token(encrypted, key=TEST_FERNET_KEY)
    assert decrypted == raw_token


def test_encryption_fails_with_invalid_or_missing_key():
    """Ensure invalid or missing encryption keys raise clear errors."""
    with pytest.raises(Exception):
        token_encryption.get_fernet(key="")

    with pytest.raises(Exception):
        token_encryption.get_fernet(key="invalid-short-key")


def test_decryption_fails_with_corrupted_ciphertext():
    """Corrupted ciphertexts must fail safely with RuntimeError."""
    raw_token = "shpat_test_token"
    encrypted = token_encryption.encrypt_token(raw_token, key=TEST_FERNET_KEY)
    corrupted = encrypted[:-5] + "XXXXX"

    with pytest.raises(RuntimeError) as exc_info:
        token_encryption.decrypt_token(corrupted, key=TEST_FERNET_KEY)
    assert "corrupted" in str(exc_info.value).casefold() or "invalid" in str(exc_info.value).casefold()


# -------------------------------------------------------------
# 2. DOMAIN VALIDATION TESTS
# -------------------------------------------------------------

@pytest.mark.parametrize(
    "valid_input, expected",
    [
        ("test-store.myshopify.com", "test-store.myshopify.com"),
        ("HTTPS://my-shop.myshopify.com/", "my-shop.myshopify.com"),
        ("  alpha-store.myshopify.com  ", "alpha-store.myshopify.com"),
    ],
)
def test_valid_domain_normalization(valid_input, expected):
    assert normalize_shop_domain(valid_input) == expected


@pytest.mark.parametrize(
    "invalid_input",
    [
        "",
        "not-a-domain",
        "store.myshopify.com/path",
        "store.example.com",
        "evil-store.myshopify.com.attacker.com",
        "store@domain.com",
    ],
)
def test_invalid_domain_rejection(invalid_input):
    with pytest.raises(ValueError):
        normalize_shop_domain(invalid_input)


# -------------------------------------------------------------
# 3. HMAC & STATE VERIFICATION TESTS
# -------------------------------------------------------------

def test_shopify_hmac_verification():
    """Verify standard Shopify HMAC signature calculation."""
    params = {
        "shop": "sample.myshopify.com",
        "timestamp": "1700000000",
        "code": "test_auth_code_123",
    }
    sorted_pairs = sorted(params.items(), key=lambda x: x[0])
    msg = "&".join(f"{k}={v}" for k, v in sorted_pairs)
    computed_hmac = hmac.new(
        TEST_CLIENT_SECRET.encode("utf-8"),
        msg.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    params_with_hmac = dict(params)
    params_with_hmac["hmac"] = computed_hmac

    assert verify_shopify_hmac(params_with_hmac, TEST_CLIENT_SECRET) is True

    # Tampered parameter must fail
    tampered = dict(params_with_hmac)
    tampered["code"] = "tampered_code"
    assert verify_shopify_hmac(tampered, TEST_CLIENT_SECRET) is False


def test_oauth_state_generation_and_verification():
    """Test signed state creation and anti-CSRF verification."""
    state = generate_oauth_state(
        application_id="app-1",
        shop_domain="sample.myshopify.com",
        merchant_id="merchant-99",
    )

    payload = verify_oauth_state(state)
    assert payload["app_id"] == "app-1"
    assert payload["shop"] == "sample.myshopify.com"
    assert payload["merchant_id"] == "merchant-99"

    # Tampered state signature
    tampered = state[:-4] + "ffff"
    with pytest.raises(Exception):
        verify_oauth_state(tampered)


# -------------------------------------------------------------
# 4. REPOSITORY & APPLICATION ISOLATION TESTS
# -------------------------------------------------------------

def test_repository_save_and_retrieve():
    """Verify saving a connection stores encrypted token and returns safe data."""
    raw_token = "shpat_sec_token_001"
    enc_token = token_encryption.encrypt_token(raw_token, key=TEST_FERNET_KEY)

    saved = repo.save_shopify_connection(
        application_id="app-1",
        shop_domain="store-one.myshopify.com",
        encrypted_access_token=enc_token,
        scopes=["read_products", "write_products"],
        merchant_id="m-123",
    )

    assert saved["application_id"] == "app-1"
    assert saved["shop_domain"] == "store-one.myshopify.com"
    assert saved["status"] == "active"
    assert "encrypted_access_token" not in saved
    assert "_id" not in saved

    # Decrypt access token on-demand
    retrieved_token = repo.get_decrypted_access_token("app-1", "store-one.myshopify.com")
    assert retrieved_token == raw_token


def test_repository_reconnect_updates_existing_store_record():
    shop = "greenroot-vaezy4pd.myshopify.com"
    repo.save_shopify_connection(
        application_id="app-1",
        shop_domain=shop,
        encrypted_access_token=token_encryption.encrypt_token(
            "shpat_old_connection_token",
            key=TEST_FERNET_KEY,
        ),
        scopes=["read_products"],
        merchant_id="merchant-1",
    )
    existing_document = repo.connection_collection.documents[0]
    original_id = existing_document["_id"]
    original_created_at = existing_document["created_at"]

    repo.save_shopify_connection(
        application_id="app-1",
        shop_domain=shop,
        encrypted_access_token=token_encryption.encrypt_token(
            "shpat_new_reconnected_token",
            key=TEST_FERNET_KEY,
        ),
        scopes=["read_products", "write_products"],
        merchant_id="merchant-1",
    )

    updated_record = repo.get_shopify_connection_record("app-1", shop)
    assert len(repo.connection_collection.documents) == 1
    assert repo.connection_collection.documents[0]["_id"] == original_id
    assert updated_record["created_at"] == original_created_at
    assert repo.get_decrypted_access_token("app-1", shop) == "shpat_new_reconnected_token"


def test_repository_application_isolation():
    """Ensure app-2 cannot retrieve or access app-1's connection."""
    raw_token = "shpat_sec_token_app1"
    enc_token = token_encryption.encrypt_token(raw_token, key=TEST_FERNET_KEY)

    repo.save_shopify_connection(
        application_id="app-1",
        shop_domain="isolated-store.myshopify.com",
        encrypted_access_token=enc_token,
        scopes=["read_products"],
    )

    # app-2 queries for the store
    conn_for_app2 = repo.get_shopify_connection("app-2", "isolated-store.myshopify.com")
    assert conn_for_app2 is None

    with pytest.raises(ValueError):
        repo.get_decrypted_access_token("app-2", "isolated-store.myshopify.com")

    # Listing connections for app-2 returns empty
    app2_list = repo.list_shopify_connections("app-2")
    assert len(app2_list) == 0

    # Listing connections for app-1 returns the store
    app1_list = repo.list_shopify_connections("app-1")
    assert len(app1_list) == 1
    assert app1_list[0]["shop_domain"] == "isolated-store.myshopify.com"


def test_repository_disconnect():
    """Verify disconnect marks connection status as disconnected."""
    raw_token = "shpat_disconnect_token"
    enc_token = token_encryption.encrypt_token(raw_token, key=TEST_FERNET_KEY)

    repo.save_shopify_connection(
        application_id="app-1",
        shop_domain="disc-store.myshopify.com",
        encrypted_access_token=enc_token,
        scopes=["read_products"],
    )

    disconnected = repo.disconnect_shopify_connection("app-1", "disc-store.myshopify.com")
    assert disconnected["status"] == "disconnected"

    # Attempting to retrieve token for disconnected store must fail
    with pytest.raises(RuntimeError) as exc_info:
        repo.get_decrypted_access_token("app-1", "disc-store.myshopify.com")
    assert "inactive" in str(exc_info.value).casefold()


# -------------------------------------------------------------
# 5. API ROUTE TESTS
# -------------------------------------------------------------

def test_api_authorize_endpoint(auth_app_client):
    """Test initiating Shopify authorization via API."""
    response = auth_app_client.post(
        "/api/v1/shopify/oauth/authorize",
        json={"shop": "merchant.myshopify.com"},
    )
    assert response.status_code == 200
    data = response.json()
    assert "authorization_url" in data
    assert "merchant.myshopify.com" in data["authorization_url"]
    assert "test_client_id_456" in data["authorization_url"]
    assert data["shop"] == "merchant.myshopify.com"
    assert "state" in data


def test_api_callback_endpoint_success(auth_app_client):
    """Test successful OAuth callback with simulated Shopify token exchange."""
    shop = "merchant.myshopify.com"
    state = generate_oauth_state(
        application_id="app-test-1",
        shop_domain=shop,
        merchant_id="m-456",
    )
    code = "mock_shopify_code_789"

    # Calculate HMAC
    params = {
        "shop": shop,
        "code": code,
        "state": state,
    }
    sorted_pairs = sorted(params.items(), key=lambda x: x[0])
    msg = "&".join(f"{k}={v}" for k, v in sorted_pairs)
    valid_hmac = hmac.new(
        TEST_CLIENT_SECRET.encode("utf-8"),
        msg.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "access_token": "shpat_offline_mocked_token",
        "scope": "read_products,write_products",
    }

    mock_verify = AsyncMock(return_value={
        "verified": True,
        "shop_domain": shop,
        "shop_name": "Merchant Store",
        "product_count": 5,
        "status": "active",
        "is_active_store": True,
    })

    with patch("httpx.AsyncClient.post", return_value=mock_resp), \
         patch("app.services.store_verification.verify_store_connection", mock_verify):
        response = auth_app_client.get(
            f"/api/v1/shopify/oauth/callback?shop={shop}&code={code}&state={state}&hmac={valid_hmac}"
        )

    assert response.status_code == 200
    res_data = response.json()
    assert res_data["success"] is True
    assert res_data["connection"]["shop_domain"] == shop
    assert res_data["connection"]["application_id"] == "app-test-1"
    assert "encrypted_access_token" not in res_data["connection"]

    # Verify token is encrypted in DB and decryptable
    decrypted = repo.get_decrypted_access_token("app-test-1", shop)
    assert decrypted == "shpat_offline_mocked_token"


def test_api_callback_invalid_hmac(auth_app_client):
    """Test callback rejection with invalid HMAC."""
    shop = "merchant.myshopify.com"
    state = generate_oauth_state(
        application_id="app-test-1",
        shop_domain=shop,
    )
    response = auth_app_client.get(
        f"/api/v1/shopify/oauth/callback?shop={shop}&code=abc&state={state}&hmac=invalid_hmac"
    )
    assert response.status_code == 400
    assert "signature verification failed" in response.json()["detail"].casefold()


def test_api_list_and_get_connections(auth_app_client):
    """Test retrieving connections via API without exposing tokens."""
    shop = "api-store.myshopify.com"
    enc_token = token_encryption.encrypt_token("shpat_123", key=TEST_FERNET_KEY)

    repo.save_shopify_connection(
        application_id="app-test-1",
        shop_domain=shop,
        encrypted_access_token=enc_token,
        scopes=["read_products"],
    )

    # List
    list_resp = auth_app_client.get("/api/v1/shopify/connections")
    assert list_resp.status_code == 200
    list_data = list_resp.json()
    assert list_data["count"] == 1
    assert list_data["connections"][0]["shop_domain"] == shop
    assert "encrypted_access_token" not in list_data["connections"][0]

    # Get single
    get_resp = auth_app_client.get(f"/api/v1/shopify/connections/{shop}")
    assert get_resp.status_code == 200
    get_data = get_resp.json()
    assert get_data["shop_domain"] == shop
    assert "encrypted_access_token" not in get_data


def test_api_disconnect_connection(auth_app_client):
    """Test disconnecting a connection via API."""
    shop = "disc-api-store.myshopify.com"
    enc_token = token_encryption.encrypt_token("shpat_456", key=TEST_FERNET_KEY)

    repo.save_shopify_connection(
        application_id="app-test-1",
        shop_domain=shop,
        encrypted_access_token=enc_token,
        scopes=["read_products"],
    )

    disc_resp = auth_app_client.post(f"/api/v1/shopify/connections/{shop}/disconnect")
    assert disc_resp.status_code == 200
    assert disc_resp.json()["status"] == "disconnected"


# -------------------------------------------------------------
# 6. EXISTING SINGLE-STORE COMPATIBILITY
# -------------------------------------------------------------

def test_existing_single_store_auth_manager_compatible():
    """Ensure existing ShopifyAuthManager class and interface are intact."""
    from app.shopify.auth import ShopifyAuthManager

    manager = ShopifyAuthManager(
        shop_domain="existing-store.myshopify.com",
        client_id="existing_client_id",
        client_secret="existing_client_secret",
    )
    assert manager.shop_domain == "existing-store.myshopify.com"
    assert manager.is_token_valid() is False
