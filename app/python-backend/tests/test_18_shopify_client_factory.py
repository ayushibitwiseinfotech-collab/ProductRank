"""
Test suite for Phase 2: Store-Specific Shopify Client Factory.

Tests:
1. Correct client creation for Store A.
2. Correct client creation for Store B.
3. Correct application/store connection lookup.
4. Missing connection rejection.
5. Disconnected connection rejection.
6. Cross-application connection rejection.
7. Token decryption and injection.
8. No token exposure in public results.
9. Existing single-store ShopifyClient compatibility.
10. Existing GraphQL behaviour remains compatible.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from bson import ObjectId
import pytest
from cryptography.fernet import Fernet

from app.core.config import settings
from app.repositories import shopify_connections as repo
from app.shopify.auth import MerchantTokenAuthProvider, ShopifyAuthManager
from app.shopify.client import ShopifyClient
from app.shopify.client_factory import (
    clear_client_cache,
    evict_store_client,
    get_shopify_client_for_store,
)
from app.shopify import token_encryption


TEST_FERNET_KEY = Fernet.generate_key().decode()

TOKEN_STORE_A = "shpat_store_a_secret_access_token_111"
TOKEN_STORE_B = "shpat_store_b_secret_access_token_222"
TOKEN_STORE_C = "shpat_store_c_secret_access_token_333"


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


@pytest.fixture(autouse=True)
def setup_test_environment(monkeypatch):
    """Set up test Fernet key, mocked MongoDB collection, and clear client cache."""
    clear_client_cache()

    monkeypatch.setattr(
        settings.SHOPIFY_TOKEN_ENCRYPTION_KEY,
        "get_secret_value",
        lambda: TEST_FERNET_KEY,
    )
    monkeypatch.setattr(
        settings.SHOPIFY_CLIENT_SECRET,
        "get_secret_value",
        lambda: "test_secret_abc",
    )
    monkeypatch.setattr(settings, "SHOPIFY_CLIENT_ID", "test_client_id")
    monkeypatch.setattr(settings, "SHOPIFY_API_VERSION", "2026-07")

    fake_collection = FakeMongoCollection()
    monkeypatch.setattr(repo, "connection_collection", fake_collection)

    # Seed connections
    enc_token_a = token_encryption.encrypt_token(TOKEN_STORE_A, key=TEST_FERNET_KEY)
    enc_token_b = token_encryption.encrypt_token(TOKEN_STORE_B, key=TEST_FERNET_KEY)
    enc_token_c = token_encryption.encrypt_token(TOKEN_STORE_C, key=TEST_FERNET_KEY)

    # App 1 has Store A and Store B
    repo.save_shopify_connection(
        application_id="app-1",
        shop_domain="store-a.myshopify.com",
        encrypted_access_token=enc_token_a,
        scopes=["read_products", "write_products"],
        merchant_id="merchant-a",
    )
    repo.save_shopify_connection(
        application_id="app-1",
        shop_domain="store-b.myshopify.com",
        encrypted_access_token=enc_token_b,
        scopes=["read_products"],
        merchant_id="merchant-b",
    )

    # App 2 has Store C
    repo.save_shopify_connection(
        application_id="app-2",
        shop_domain="store-c.myshopify.com",
        encrypted_access_token=enc_token_c,
        scopes=["read_products"],
        merchant_id="merchant-c",
    )

    yield

    clear_client_cache()


# -------------------------------------------------------------
# 1. Store A Client Creation
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_correct_client_creation_for_store_a():
    """Verify that a client generated for Store A uses Store A credentials."""
    client = get_shopify_client_for_store("app-1", "store-a.myshopify.com")

    assert isinstance(client, ShopifyClient)
    assert client.shop_domain == "store-a.myshopify.com"
    assert "store-a.myshopify.com" in client.url

    token = await client.auth.get_access_token()
    assert token == TOKEN_STORE_A


# -------------------------------------------------------------
# 2. Store B Client Creation
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_correct_client_creation_for_store_b():
    """Verify that a client generated for Store B uses Store B credentials."""
    client = get_shopify_client_for_store("app-1", "store-b.myshopify.com")

    assert isinstance(client, ShopifyClient)
    assert client.shop_domain == "store-b.myshopify.com"
    assert "store-b.myshopify.com" in client.url

    token = await client.auth.get_access_token()
    assert token == TOKEN_STORE_B
    assert token != TOKEN_STORE_A


# -------------------------------------------------------------
# 3. Correct Application/Store Connection Lookup
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_application_store_lookup_normalization():
    """Verify store domains with protocols, slashes or whitespace resolve to the correct connection."""
    client = get_shopify_client_for_store("app-1", "  HTTPS://store-a.myshopify.com/  ")

    assert client.shop_domain == "store-a.myshopify.com"
    token = await client.auth.get_access_token()
    assert token == TOKEN_STORE_A


# -------------------------------------------------------------
# 4. Missing Connection Rejection
# -------------------------------------------------------------
def test_missing_connection_rejection():
    """Verify attempting to generate a client for an unconnected store fails with clear error."""
    with pytest.raises(ValueError) as exc_info:
        get_shopify_client_for_store("app-1", "non-existent.myshopify.com")

    assert "No connection found" in str(exc_info.value)


# -------------------------------------------------------------
# 5. Disconnected Connection Rejection
# -------------------------------------------------------------
def test_disconnected_connection_rejection():
    """Verify that disconnected store connections cannot generate a client."""
    repo.disconnect_shopify_connection("app-1", "store-a.myshopify.com")

    with pytest.raises(RuntimeError) as exc_info:
        get_shopify_client_for_store("app-1", "store-a.myshopify.com")

    assert "disconnected" in str(exc_info.value).casefold()


# -------------------------------------------------------------
# 6. Cross-Application Connection Rejection
# -------------------------------------------------------------
def test_cross_application_connection_rejection():
    """Ensure App 1 cannot generate a client for App 2's store, and vice versa."""
    # App 1 cannot access App 2's Store C
    with pytest.raises(ValueError) as exc_1:
        get_shopify_client_for_store("app-1", "store-c.myshopify.com")
    assert "app-1" in str(exc_1.value)

    # App 2 cannot access App 1's Store A
    with pytest.raises(ValueError) as exc_2:
        get_shopify_client_for_store("app-2", "store-a.myshopify.com")
    assert "app-2" in str(exc_2.value)


# -------------------------------------------------------------
# 7. Token Decryption and Injection
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_token_decryption_and_injection():
    """Verify that the token stored in MongoDB is ciphertext and correctly decrypted upon injection."""
    record = repo.get_shopify_connection_record("app-1", "store-a.myshopify.com")
    stored_enc_token = record["encrypted_access_token"]

    # Verify database holds ciphertext
    assert stored_enc_token != TOKEN_STORE_A
    assert len(stored_enc_token) > len(TOKEN_STORE_A)

    # Verify injected client receives decrypted plaintext token
    client = get_shopify_client_for_store("app-1", "store-a.myshopify.com")
    assert isinstance(client.auth, MerchantTokenAuthProvider)
    injected_token = await client.auth.get_access_token()
    assert injected_token == TOKEN_STORE_A


# -------------------------------------------------------------
# 8. No Token Exposure in Public Results
# -------------------------------------------------------------
def test_no_token_exposure_in_public_results():
    """Ensure access tokens are never exposed in public queries, client __repr__, or logs."""
    safe_conn = repo.get_shopify_connection("app-1", "store-a.myshopify.com")
    assert "encrypted_access_token" not in safe_conn
    assert "access_token" not in safe_conn
    assert TOKEN_STORE_A not in str(safe_conn)

    client = get_shopify_client_for_store("app-1", "store-a.myshopify.com")
    auth_repr = repr(client.auth)
    assert TOKEN_STORE_A not in auth_repr
    assert "***" in auth_repr


# -------------------------------------------------------------
# 9. Existing Single-Store ShopifyClient Compatibility
# -------------------------------------------------------------
def test_existing_single_store_shopify_client_compatibility():
    """Verify ShopifyClient(shop_domain) without auth arguments still uses ShopifyAuthManager."""
    client = ShopifyClient("single-store.myshopify.com")

    assert client.shop_domain == "single-store.myshopify.com"
    assert isinstance(client.auth, ShopifyAuthManager)
    assert client.auth.client_id == "test_client_id"

    # Also verify backward compatibility export in app.shopify.access
    from app.shopify.access import shopify_client, get_shopify_client_for_store as factory_fn
    assert callable(factory_fn)
    assert shopify_client is not None


# -------------------------------------------------------------
# 10. Existing GraphQL Behaviour Remains Compatible
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_existing_graphql_behaviour_compatible():
    """Verify GraphQL method formats requests and injects the store-specific token."""
    client_a = get_shopify_client_for_store("app-1", "store-a.myshopify.com")
    client_b = get_shopify_client_for_store("app-1", "store-b.myshopify.com")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "shop": {
                "name": "Store A Mock",
                "myshopifyDomain": "store-a.myshopify.com",
            }
        }
    }

    mock_post = AsyncMock(return_value=mock_resp)

    with patch("httpx.AsyncClient.post", mock_post):
        res = await client_a.graphql("query { shop { name } }")
        assert res["shop"]["name"] == "Store A Mock"

        # Check that post was called with Store A token and URL
        call_args = mock_post.call_args
        called_url = call_args[0][0]
        called_headers = call_args[1]["headers"]
        assert "store-a.myshopify.com" in called_url
        assert called_headers["X-Shopify-Access-Token"] == TOKEN_STORE_A

    mock_resp_b = MagicMock()
    mock_resp_b.status_code = 200
    mock_resp_b.json.return_value = {
        "data": {
            "shop": {
                "name": "Store B Mock",
                "myshopifyDomain": "store-b.myshopify.com",
            }
        }
    }
    mock_post_b = AsyncMock(return_value=mock_resp_b)

    with patch("httpx.AsyncClient.post", mock_post_b):
        res_b = await client_b.graphql("query { shop { name } }")
        assert res_b["shop"]["name"] == "Store B Mock"

        call_args_b = mock_post_b.call_args
        called_url_b = call_args_b[0][0]
        called_headers_b = call_args_b[1]["headers"]
        assert "store-b.myshopify.com" in called_url_b
        assert called_headers_b["X-Shopify-Access-Token"] == TOKEN_STORE_B
