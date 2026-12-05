import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.shopify.client import ShopifyClient


def _run(coro):
    """Drive a coroutine without creating a socket-bound event loop."""
    result = None
    while True:
        try:
            coro.send(result)
            result = None
        except StopIteration as exc:
            return exc.value


class _FakeAuth:
    def __init__(self):
        self.tokens = ["tok_1", "tok_2"]
        self.invalidated = []

    async def get_access_token(self):
        return self.tokens[0]

    async def invalidate(self, token):
        self.invalidated.append(token)
        if len(self.tokens) > 1:
            self.tokens.pop(0)


def test_shopify_client_reuses_http_client_and_closes_cleanly(monkeypatch):
    created_clients = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.is_closed = False
            self.calls = 0
            created_clients.append(self)

        async def post(self, url, headers=None, json=None):
            self.calls += 1
            return httpx.Response(200, json={"data": {"ok": True}})

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    client = ShopifyClient(shop_domain="ayusplash.myshopify.com", auth=_FakeAuth())

    async def _exercise():
        r1 = await client.graphql("query { shop { name } }")
        r2 = await client.graphql("query { shop { id } }")
        assert r1["ok"] is True
        assert r2["ok"] is True
        assert len(created_clients) == 1
        assert created_clients[0].calls == 2
        await client.aclose()
        assert created_clients[0].is_closed is True

    _run(_exercise())


def test_shopify_client_401_invalidates_and_retries_once(monkeypatch):
    auth = _FakeAuth()
    seen_tokens = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.is_closed = False

        async def post(self, url, headers=None, json=None):
            tok = (headers or {}).get("X-Shopify-Access-Token")
            seen_tokens.append(tok)
            if tok == "tok_1":
                return httpx.Response(401, json={"errors": "Unauthorized"})
            return httpx.Response(200, json={"data": {"shop": {"name": "AyuSplash"}}})

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    client = ShopifyClient(shop_domain="ayusplash.myshopify.com", auth=auth)

    async def _exercise():
        res = await client.graphql("query { shop { name } }")
        assert res["shop"]["name"] == "AyuSplash"
        assert auth.invalidated == ["tok_1"]
        assert seen_tokens == ["tok_1", "tok_2"]
        await client.aclose()

    _run(_exercise())
