import test from "node:test";
import assert from "node:assert/strict";
import {
  BILLING_PLANS,
  buildEmbeddedBillingReturnUrl,
  cancelShopifySubscription,
  createSignedBackendSessionToken,
  createShopifySubscription,
  fetchSubscriptionStatusByChargeId,
  matchVerifiedPlanFromSubscriptions,
  syncBillingWithBackend,
} from "../billing.server.js";

test("plan catalog matches exact prices and credit limits", () => {
  assert.equal(BILLING_PLANS.free.monthlyPriceUsd, 0);
  assert.equal(BILLING_PLANS.free.monthlyCredits, 200);
  assert.equal(BILLING_PLANS.starter.monthlyPriceUsd, 40);
  assert.equal(BILLING_PLANS.starter.monthlyCredits, 10000);
  assert.equal(BILLING_PLANS.growth.monthlyPriceUsd, 60);
  assert.equal(BILLING_PLANS.growth.monthlyCredits, 18000);
  assert.equal(BILLING_PLANS.pro.monthlyPriceUsd, 90);
  assert.equal(BILLING_PLANS.pro.monthlyCredits, 30000);
  assert.equal(BILLING_PLANS.pro.byokEligible, true);
});

test("createShopifySubscription sends 30-day recurring GraphQL mutation and prevents duplicates", async () => {
  const calls = [];
  const admin = {
    graphql: async (query, options) => {
      calls.push({ query, options });
      if (query.includes("ActiveAppSubscriptions")) {
        return {
          json: async () => ({
            data: { currentAppInstallation: { activeSubscriptions: [] } },
          }),
        };
      }
      return {
        json: async () => ({
          data: {
            appSubscriptionCreate: {
              appSubscription: {
                id: "gid://shopify/AppSubscription/123",
                name: "ProductRank AI - Growth",
                status: "PENDING",
                test: true,
              },
              confirmationUrl: "https://ayusplash.myshopify.com/admin/charges/confirm",
              userErrors: [],
            },
          },
        }),
      };
    },
  };

  const res = await createShopifySubscription(admin, {
    planId: "growth",
    returnUrl: "https://example.com/app/billing",
    test: true,
  });

  assert.equal(res.alreadyActive, false);
  assert.equal(
    res.confirmationUrl,
    "https://ayusplash.myshopify.com/admin/charges/confirm"
  );
  const createCall = calls.find((c) => c.query.includes("AppSubscriptionCreate"));
  assert.equal(createCall.options.variables.name, "ProductRank AI - Growth");
  assert.equal(
    createCall.options.variables.lineItems[0].plan.appRecurringPricingDetails.interval,
    "EVERY_30_DAYS"
  );
  assert.equal(
    createCall.options.variables.lineItems[0].plan.appRecurringPricingDetails.price.amount,
    60
  );
});

test("matchVerifiedPlanFromSubscriptions ignores pending or price-mismatched subscriptions", () => {
  const res = matchVerifiedPlanFromSubscriptions([
    {
      id: "gid://shopify/AppSubscription/1",
      name: "ProductRank AI - Pro",
      status: "PENDING",
      lineItems: [{ plan: { pricingDetails: { price: { amount: "90.0" } } } }],
    },
    {
      id: "gid://shopify/AppSubscription/2",
      name: "ProductRank AI - Starter",
      status: "ACTIVE",
      lineItems: [{ plan: { pricingDetails: { price: { amount: "5.0" } } } }],
    },
  ]);
  assert.equal(res.plan.id, "free");
  assert.equal(res.subscription, null);
});

test("cancelShopifySubscription calls appSubscriptionCancel", async () => {
  const admin = {
    graphql: async () => ({
      json: async () => ({
        data: {
          appSubscriptionCancel: {
            appSubscription: {
              id: "gid://shopify/AppSubscription/123",
              status: "CANCELLED",
            },
            userErrors: [],
          },
        },
      }),
    }),
  };

  const cancelled = await cancelShopifySubscription(
    admin,
    "gid://shopify/AppSubscription/123"
  );
  assert.equal(cancelled.status, "CANCELLED");
});

test("createSignedBackendSessionToken and syncBillingWithBackend attach HS256 Bearer JWT", async () => {
  const token = createSignedBackendSessionToken("ayusplash.myshopify.com", {
    clientId: "test_client_id",
    clientSecret: "test_client_secret",
  });
  assert.ok(token);
  const parts = token.split(".");
  assert.equal(parts.length, 3);
  const payload = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8"));
  assert.equal(payload.dest, "https://ayusplash.myshopify.com");
  assert.equal(payload.iss, "https://ayusplash.myshopify.com/admin");
  assert.equal(payload.aud, "test_client_id");

  const origFetch = globalThis.fetch;
  const origKey = process.env.SHOPIFY_API_KEY;
  const origSecret = process.env.SHOPIFY_API_SECRET;
  let capturedHeaders = null;

  process.env.SHOPIFY_API_KEY = "test_client_id";
  process.env.SHOPIFY_API_SECRET = "test_client_secret";
  globalThis.fetch = async (_url, opts) => {
    capturedHeaders = opts.headers;
    return {
      ok: true,
      json: async () => ({ plan: { id: "free" } }),
    };
  };

  try {
    await syncBillingWithBackend({
      shop: "ayusplash.myshopify.com",
      activeSubscriptions: [],
    });
    assert.equal(capturedHeaders["X-Shop-Domain"], "ayusplash.myshopify.com");
    assert.ok(String(capturedHeaders.Authorization || "").startsWith("Bearer "));
  } finally {
    globalThis.fetch = origFetch;
    if (origKey === undefined) delete process.env.SHOPIFY_API_KEY;
    else process.env.SHOPIFY_API_KEY = origKey;
    if (origSecret === undefined) delete process.env.SHOPIFY_API_SECRET;
    else process.env.SHOPIFY_API_SECRET = origSecret;
  }
});

test("buildEmbeddedBillingReturnUrl targets Shopify Admin embedded app route without tunnel host", () => {
  const url = buildEmbeddedBillingReturnUrl({
    shop: "ayusplash.myshopify.com",
    apiKey: "adaf32dbc1aef3e11ff3767a0e92f511",
    requestUrl: "https://papua-rock-suffering-baghdad.trycloudflare.com/app/billing",
  });
  assert.equal(
    url,
    "https://admin.shopify.com/store/ayusplash/apps/adaf32dbc1aef3e11ff3767a0e92f511/app/billing"
  );
  assert.ok(!url.includes("trycloudflare.com"));
});

test("fetchSubscriptionStatusByChargeId handles declined, pending, invalid, and unknown charge_ids", async () => {
  const invalid = await fetchSubscriptionStatusByChargeId({}, "not-a-number");
  assert.equal(invalid.valid, false);
  assert.equal(invalid.status, "INVALID");

  const declined = await fetchSubscriptionStatusByChargeId(
    {
      graphql: async () => ({
        json: async () => ({
          data: { node: { id: "gid://shopify/AppSubscription/76069601515", status: "DECLINED" } },
        }),
      }),
    },
    "76069601515"
  );
  assert.equal(declined.valid, true);
  assert.equal(declined.status, "DECLINED");

  const pending = await fetchSubscriptionStatusByChargeId(
    {
      graphql: async () => ({
        json: async () => ({
          data: { node: { id: "gid://shopify/AppSubscription/76069601516", status: "PENDING" } },
        }),
      }),
    },
    "76069601516"
  );
  assert.equal(pending.valid, true);
  assert.equal(pending.status, "PENDING");

  const unknown = await fetchSubscriptionStatusByChargeId(
    {
      graphql: async () => ({
        json: async () => ({ data: { node: null } }),
      }),
    },
    "999999999"
  );
  assert.equal(unknown.valid, false);
  assert.equal(unknown.status, "NOT_FOUND");
});
