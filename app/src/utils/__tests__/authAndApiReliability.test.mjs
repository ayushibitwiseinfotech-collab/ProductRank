import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { apiClient, apiClientBlob, getBaseUrl } from "../../api/client.js";

const ROOT = process.cwd();

test("getBaseUrl is exported from client.js and shared by utils/api.js without hardcoded tunnels", () => {
  const clientSrc = fs.readFileSync(path.join(ROOT, "app", "src", "api", "client.js"), "utf8");
  const utilsApiSrc = fs.readFileSync(path.join(ROOT, "app", "src", "utils", "api.js"), "utf8");

  assert.match(clientSrc, /export function getBaseUrl\(\)/);
  assert.match(utilsApiSrc, /import\s+\{\s*getBaseUrl\s*\}\s+from\s+['"]\.\.\/api\/client['"]/);
  assert.doesNotMatch(clientSrc, /trycloudflare\.com/);
  assert.doesNotMatch(utilsApiSrc, /trycloudflare\.com/);
  assert.equal(typeof getBaseUrl(), "string");
});

test("apiClient fetches fresh App Bridge idToken per request, injects X-Shop-Domain, and never caches tokens", async () => {
  const clientSrc = fs.readFileSync(path.join(ROOT, "app", "src", "api", "client.js"), "utf8");
  assert.doesNotMatch(clientSrc, /_cachedSessionToken/);
  assert.doesNotMatch(clientSrc, /SESSION_TOKEN_CACHE_TTL_MS/);

  let tokenSeq = 0;
  const seenHeaders = [];
  const origWindow = globalThis.window;
  const origFetch = globalThis.fetch;

  globalThis.window = {
    location: { origin: "https://example.ngrok.io", search: "" },
    shopify: {
      config: { shop: "ayusplash.myshopify.com" },
      idToken: async () => `fresh-jwt-${++tokenSeq}`,
    },
  };
  globalThis.fetch = async (_url, init) => {
    seenHeaders.push(init.headers);
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };

  try {
    await apiClient("/agent-chat/conversations", { method: "GET" });
    await apiClient("/agent-chat/rules", { method: "GET" });
    assert.equal(seenHeaders[0].Authorization, "Bearer fresh-jwt-1");
    assert.equal(seenHeaders[1].Authorization, "Bearer fresh-jwt-2");
    assert.equal(seenHeaders[0]["X-Shop-Domain"], "ayusplash.myshopify.com");
  } finally {
    globalThis.window = origWindow;
    globalThis.fetch = origFetch;
  }
});

test("apiClient retries safe GET once on 401 with fresh token and NEVER auto-retries POST mutations on 401", async () => {
  let tokenSeq = 0;
  let getAttempts = 0;
  let postAttempts = 0;
  const origWindow = globalThis.window;
  const origFetch = globalThis.fetch;

  globalThis.window = {
    location: { origin: "https://example.ngrok.io", search: "?shop=ayusplash.myshopify.com" },
    shopify: {
      idToken: async () => `jwt-${++tokenSeq}`,
    },
  };

  globalThis.fetch = async (url, init) => {
    if (init.method === "GET") {
      getAttempts += 1;
      if (getAttempts === 1) {
        return new Response(JSON.stringify({ detail: "Shopify session token has expired." }), {
          status: 401,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ conversations: [] }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    postAttempts += 1;
    return new Response(JSON.stringify({ detail: "Shopify session token has expired." }), {
      status: 401,
      headers: { "content-type": "application/json" },
    });
  };

  try {
    const res = await apiClient("/agent-chat/conversations", { method: "GET" });
    assert.deepEqual(res, { conversations: [] });
    assert.equal(getAttempts, 2);

    await assert.rejects(
      () => apiClient("/agent-chat/confirm", { method: "POST", body: { approved: true } }),
      (err) => err.status === 401 && err.isAuthError === true
    );
    assert.equal(postAttempts, 1, "POST Shopify mutation must never be retried automatically on 401");

    // Verify apiClientBlob also works cleanly
    const blobFetchPrev = globalThis.fetch;
    let blobCalls = 0;
    globalThis.fetch = async () => {
      blobCalls += 1;
      if (blobCalls === 1) {
        return new Response(JSON.stringify({ detail: "Expired" }), {
          status: 401,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(new Blob(["img"], { type: "image/png" }), { status: 200 });
    };
    const blob = await apiClientBlob("/agent-chat/generated-images/507f1f77bcf86cd799439011");
    assert.equal(blobCalls, 2);
    assert.ok(blob);
    globalThis.fetch = blobFetchPrev;
  } finally {
    globalThis.window = origWindow;
    globalThis.fetch = origFetch;
  }
});

test("apiClient classifies internal timeouts vs external AbortSignal cancellations accurately", async () => {
  const origWindow = globalThis.window;
  const origFetch = globalThis.fetch;
  globalThis.window = {
    location: { origin: "https://example.ngrok.io", search: "?shop=ayusplash.myshopify.com" },
    shopify: { idToken: async () => "jwt-1" },
  };
  globalThis.fetch = async (_url, init) =>
    new Promise((_resolve, reject) => {
      init.signal.addEventListener("abort", () => {
        const err = new Error("Aborted");
        err.name = "AbortError";
        reject(err);
      });
    });

  try {
    await assert.rejects(
      () => apiClient("/agent-chat/conversations", { timeoutMs: 25 }),
      (err) => err.isTimeout === true && !err.isCancelled
    );

    const ext = new AbortController();
    setTimeout(() => ext.abort(), 15);
    await assert.rejects(
      () => apiClient("/agent-chat/conversations", { timeoutMs: 5000, signal: ext.signal }),
      (err) => err.isCancelled === true && err.name === "AbortError"
    );
  } finally {
    globalThis.window = origWindow;
    globalThis.fetch = origFetch;
  }
});
