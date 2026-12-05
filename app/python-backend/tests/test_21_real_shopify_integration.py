"""
Real Shopify Two-Store Integration & Dynamic Behavior Verification.

Target stores:
1. GreenRoot: greenroot-vaezy4pd.myshopify.com (Connected and authorized)
2. Aura Jewellery: aura-jewllery.myshopify.com (Uninstalled / Password-protected)

Verifies:
1. Real store connection and product retrieval without fallback.
2. Real catalog audit on actual Shopify products.
3. Suggestion generation based on actual Shopify product facts.
4. Natural-language merchant guidelines dynamically influencing recommendations.
5. Persistent memory creation and relevance-based recall.
6. Unrelated memory exclusion.
7. Proposal preparation and absolute mutation safety (zero writes before explicit approval).
8. Accurate reporting of uninstalled store authentication failure without bypass.
9. Cross-store boundary isolation.
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
import urllib.error
import pytest

from app.agent.auditor import audit_product
from app.agent.memory_service import (
    retrieve_store_context_for_product,
)
from app.agent.recommender import (
    generate_product_suggestions,
    prepare_description_proposal,
)
from app.core.config import settings
from app.repositories import merchant_rules as rules_repo
from app.repositories import store_memory as memory_repo
from app.repositories.shopify_connections import (
    get_shopify_connection_record,
    save_shopify_connection,
)
from app.shopify.access import shopify_client as default_client
from app.shopify.auth import ShopifyAuthManager
from app.shopify.client import ShopifyClient
from app.shopify.client_factory import get_shopify_client_for_store, clear_client_cache
from app.shopify.token_encryption import encrypt_token

APP_ID = "app_fe133542b00d41e29b5eec11f64e75db"
SHOP_GREENROOT = "greenroot-vaezy4pd.myshopify.com"
SHOP_AURA = "aura-jewllery.myshopify.com"


# ---------------------------------------------------------------------------
# 1. Real Connection Verification
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason="Disabled: Greenroot is not an authorized ProductRank live-test store.")
async def test_real_greenroot_connection_and_product_retrieval():
    """Greenroot live Shopify access is intentionally disabled."""
    pytest.fail("Greenroot live Shopify access must not run.")


@pytest.mark.skip(reason="Disabled: Aura is not an authorized ProductRank live-test store.")
def test_real_aura_jewellery_connection_failure_exact_reason():
    """Aura live Shopify access is intentionally disabled."""
    pytest.fail("Aura live Shopify access must not run.")

    """
    Verify Aura Jewellery connection status.
    Must report exact Shopify rejection reason and NEVER bypass authentication or fall back.
    """
    url = f"https://{SHOP_AURA}/admin/oauth/access_token"
    payload = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": settings.SHOPIFY_CLIENT_ID,
        "client_secret": settings.SHOPIFY_CLIENT_SECRET.get_secret_value(),
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=15)

    err = exc_info.value
    assert err.code == 400
    err_body = json.loads(err.read().decode("utf-8"))
    assert err_body.get("error") == "app_not_installed"
    assert "not installed on this shop" in err_body.get("error_description", "").lower()

    # Verify no connection record exists in database
    conn = get_shopify_connection_record(APP_ID, SHOP_AURA)
    assert conn is None


# ---------------------------------------------------------------------------
# 2. Dynamic Agent Behavior on Real GreenRoot Catalog
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason="Disabled: use mocked Shopify products instead of Greenroot live catalog.")
async def test_dynamic_agent_behavior_on_real_greenroot_catalog():
    """Greenroot live catalog access is intentionally disabled."""
    pytest.fail("Greenroot live catalog access must not run.")


# ---------------------------------------------------------------------------
# 3. Cross-Store Memory & Rule Isolation
# ---------------------------------------------------------------------------

def test_cross_store_isolation_between_greenroot_and_aura():
    """Verify strict isolation between GreenRoot and Aura Jewellery."""
    # Create rule in GreenRoot
    rule_green = rules_repo.create_merchant_rule(
        APP_ID,
        SHOP_GREENROOT,
        "GreenRoot rule: Only use organic potting mix.",
    )
    # Create memory in GreenRoot
    mem_green = memory_repo.create_memory(
        APP_ID,
        SHOP_GREENROOT,
        title="GreenRoot preference",
        content="GreenRoot ships in biodegradable packaging.",
    )

    # 1. Aura Jewellery cannot view GreenRoot's rules
    aura_rules = rules_repo.list_merchant_rules(APP_ID, SHOP_AURA)
    assert not any(r["rule_id"] == rule_green["rule_id"] for r in aura_rules)

    # 2. Aura Jewellery cannot fetch GreenRoot's rule by ID
    assert rules_repo.get_merchant_rule(APP_ID, SHOP_AURA, rule_green["rule_id"]) is None

    # 3. Aura Jewellery cannot fetch GreenRoot's memory by ID
    assert memory_repo.get_memory(APP_ID, SHOP_AURA, mem_green["memory_id"]) is None

    # 4. Aura Jewellery relevance query never returns GreenRoot memory
    aura_mems = memory_repo.search_relevant_memories(APP_ID, SHOP_AURA, limit=10)
    assert not any(m["memory_id"] == mem_green["memory_id"] for m in aura_mems)
