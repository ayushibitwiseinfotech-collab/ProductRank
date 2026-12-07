import crypto from "node:crypto";

/**
 * Server-side Shopify Billing API (GraphQL) & Backend Sync Helper.
 *
 * - All plan prices, names, and credit limits are validated server-side.
 * - Never activates a paid plan from URL params or client-submitted plan names.
 * - Preserves BILLING_TEST environment flag.
 */

export const BILLING_PLANS = {
  free: {
    id: "free",
    name: "Free",
    shopifyName: null,
    monthlyPriceUsd: 0,
    monthlyCredits: 200,
    geminiKeyLabel: "Platform key",
    byokEligible: false,
    recommended: false,
    features: [
      "200 monthly AI credits",
      "Platform-managed Gemini key",
      "Product & Collection SEO previews",
    ],
  },
  starter: {
    id: "starter",
    name: "Starter",
    shopifyName: "ProductRank AI - Starter",
    monthlyPriceUsd: 40,
    monthlyCredits: 10000,
    geminiKeyLabel: "Platform key",
    byokEligible: false,
    recommended: false,
    features: [
      "10,000 monthly AI credits",
      "Platform-managed Gemini key",
      "Bulk catalog & collection optimization",
    ],
  },
  growth: {
    id: "growth",
    name: "Growth",
    shopifyName: "ProductRank AI - Growth",
    monthlyPriceUsd: 60,
    monthlyCredits: 18000,
    geminiKeyLabel: "Platform key",
    byokEligible: false,
    recommended: true,
    features: [
      "18,000 monthly AI credits",
      "Platform-managed Gemini key",
      "High-volume store SEO & image workflows",
    ],
  },
  pro: {
    id: "pro",
    name: "Pro",
    shopifyName: "ProductRank AI - Pro",
    monthlyPriceUsd: 90,
    monthlyCredits: 30000,
    geminiKeyLabel: "Merchant's own key",
    byokEligible: true,
    recommended: false,
    features: [
      "30,000 monthly AI credits",
      "Bring Your Own Gemini API Key (BYOK)",
      "Full catalog, collection & media automation",
    ],
  },
};

export function isBillingTestMode() {
  if (typeof process === "undefined") return false;
  if (process.env.BILLING_TEST === "true") return true;
  if (process.env.BILLING_TEST === "false") return false;
  return process.env.NODE_ENV !== "production";
}

function getBackendBaseUrl() {
  if (typeof process === "undefined") return "http://127.0.0.1:8000";
  return (
    process.env.PYTHON_BACKEND_URL ||
    process.env.VITE_API_URL ||
    "http://127.0.0.1:8000"
  ).replace(/\/+$/, "");
}

const ACTIVE_SUBSCRIPTIONS_QUERY = `#graphql
  query ActiveAppSubscriptions {
    currentAppInstallation {
      activeSubscriptions {
        id
        name
        status
        test
        currentPeriodEnd
        createdAt
        lineItems {
          id
          plan {
            pricingDetails {
              ... on AppRecurringPricing {
                price {
                  amount
                  currencyCode
                }
                interval
              }
            }
          }
        }
      }
    }
  }
`;

const CREATE_SUBSCRIPTION_MUTATION = `#graphql
  mutation AppSubscriptionCreate(
    $name: String!
    $returnUrl: URL!
    $test: Boolean
    $lineItems: [AppSubscriptionLineItemInput!]!
  ) {
    appSubscriptionCreate(
      name: $name
      returnUrl: $returnUrl
      test: $test
      lineItems: $lineItems
    ) {
      appSubscription {
        id
        name
        status
        test
        currentPeriodEnd
      }
      confirmationUrl
      userErrors {
        field
        message
      }
    }
  }
`;

const CANCEL_SUBSCRIPTION_MUTATION = `#graphql
  mutation AppSubscriptionCancel($id: ID!) {
    appSubscriptionCancel(id: $id) {
      appSubscription {
        id
        name
        status
      }
      userErrors {
        field
        message
      }
    }
  }
`;

export function buildEmbeddedBillingReturnUrl({
  shop,
  requestUrl = null,
  apiKey = process.env.SHOPIFY_API_KEY,
  appUrl = process.env.SHOPIFY_APP_URL,
} = {}) {
  const cleanShop = String(shop || "").trim().toLowerCase();
  const cleanApiKey = String(apiKey || "").trim();

  if (cleanShop && cleanApiKey) {
    const storeHandle = cleanShop.replace(/\.myshopify\.com$/i, "");
    if (storeHandle && !storeHandle.includes("/") && !storeHandle.includes(":")) {
      return `https://admin.shopify.com/store/${encodeURIComponent(
        storeHandle
      )}/apps/${encodeURIComponent(cleanApiKey)}/app/billing`;
    }
  }

  const parsedReq = requestUrl ? new URL(String(requestUrl)) : null;
  const base = String(appUrl || (parsedReq ? parsedReq.origin : "")).replace(
    /\/+$/,
    ""
  );
  const url = new URL(`${base}/app/billing`);
  if (cleanShop) url.searchParams.set("shop", cleanShop);
  const host = parsedReq?.searchParams.get("host");
  if (host) url.searchParams.set("host", host);
  return url.toString();
}

const SUBSCRIPTION_BY_ID_QUERY = `#graphql
  query SubscriptionById($id: ID!) {
    node(id: $id) {
      ... on AppSubscription {
        id
        name
        status
        test
        currentPeriodEnd
      }
    }
  }
`;

export async function fetchSubscriptionStatusByChargeId(admin, chargeId) {
  const cleanId = String(chargeId || "").trim();
  if (!/^\d+$/.test(cleanId)) {
    return { valid: false, status: "INVALID", subscription: null };
  }
  const gid = `gid://shopify/AppSubscription/${cleanId}`;
  try {
    const response = await admin.graphql(SUBSCRIPTION_BY_ID_QUERY, {
      variables: { id: gid },
    });
    const json = await response.json();
    if (json?.errors?.length) {
      return { valid: false, status: "UNKNOWN", subscription: null };
    }
    const sub = json?.data?.node || null;
    if (!sub || !sub.id) {
      return { valid: false, status: "NOT_FOUND", subscription: null };
    }
    return {
      valid: true,
      status: String(sub.status || "UNKNOWN").toUpperCase(),
      subscription: sub,
    };
  } catch {
    return { valid: false, status: "UNKNOWN", subscription: null };
  }
}

export async function fetchActiveShopifySubscriptions(admin) {
  const response = await admin.graphql(ACTIVE_SUBSCRIPTIONS_QUERY);
  const json = await response.json();
  if (json?.errors?.length) {
    throw new Error(json.errors.map((e) => e.message).join("; "));
  }
  return json?.data?.currentAppInstallation?.activeSubscriptions || [];
}

export function matchVerifiedPlanFromSubscriptions(activeSubscriptions = []) {
  const candidates = [];
  for (const sub of activeSubscriptions) {
    if (!sub || String(sub.status || "").toUpperCase() !== "ACTIVE") continue;
    const subName = String(sub.name || "").trim().toLowerCase();
    const amountRaw =
      sub.lineItems?.[0]?.plan?.pricingDetails?.price?.amount ?? null;
    const amount = amountRaw != null ? Number(amountRaw) : null;

    for (const plan of Object.values(BILLING_PLANS)) {
      if (plan.id === "free") continue;
      if (
        subName === plan.id ||
        subName === String(plan.shopifyName || "").toLowerCase()
      ) {
        if (amount != null && Math.abs(amount - plan.monthlyPriceUsd) > 0.01) {
          continue;
        }
        candidates.push({ plan, sub });
      }
    }
  }
  if (!candidates.length) {
    return { plan: BILLING_PLANS.free, subscription: null };
  }
  candidates.sort((a, b) => b.plan.monthlyPriceUsd - a.plan.monthlyPriceUsd);
  return { plan: candidates[0].plan, subscription: candidates[0].sub };
}

export async function createShopifySubscription(
  admin,
  { planId, returnUrl, test = isBillingTestMode() }
) {
  const plan = BILLING_PLANS[String(planId || "").toLowerCase()];
  if (!plan || plan.id === "free") {
    throw new Error("Invalid paid plan selected.");
  }

  // Prevent duplicate subscription creation if already active on the same plan
  const currentSubs = await fetchActiveShopifySubscriptions(admin);
  const { plan: currentPlan, subscription: currentSub } =
    matchVerifiedPlanFromSubscriptions(currentSubs);
  if (currentPlan.id === plan.id && currentSub) {
    return {
      alreadyActive: true,
      confirmationUrl: null,
      subscription: currentSub,
      userErrors: [],
    };
  }

  const response = await admin.graphql(CREATE_SUBSCRIPTION_MUTATION, {
    variables: {
      name: plan.shopifyName,
      returnUrl,
      test: Boolean(test),
      lineItems: [
        {
          plan: {
            appRecurringPricingDetails: {
              price: {
                amount: plan.monthlyPriceUsd,
                currencyCode: "USD",
              },
              interval: "EVERY_30_DAYS",
            },
          },
        },
      ],
    },
  });

  const json = await response.json();
  if (json?.errors?.length) {
    throw new Error(json.errors.map((e) => e.message).join("; "));
  }

  const result = json?.data?.appSubscriptionCreate || {};
  const userErrors = result.userErrors || [];
  if (userErrors.length) {
    throw new Error(userErrors.map((e) => e.message).join("; "));
  }
  if (!result.confirmationUrl) {
    throw new Error("Shopify did not return a subscription confirmation URL.");
  }

  return {
    alreadyActive: false,
    confirmationUrl: result.confirmationUrl,
    subscription: result.appSubscription || null,
    userErrors: [],
  };
}

export async function cancelShopifySubscription(admin, subscriptionId) {
  if (!subscriptionId) {
    throw new Error("No active Shopify subscription ID found to cancel.");
  }
  const response = await admin.graphql(CANCEL_SUBSCRIPTION_MUTATION, {
    variables: { id: subscriptionId },
  });
  const json = await response.json();
  if (json?.errors?.length) {
    throw new Error(json.errors.map((e) => e.message).join("; "));
  }
  const result = json?.data?.appSubscriptionCancel || {};
  const userErrors = result.userErrors || [];
  if (userErrors.length) {
    throw new Error(userErrors.map((e) => e.message).join("; "));
  }
  return result.appSubscription || null;
}

function base64UrlEncode(input) {
  return Buffer.from(input)
    .toString("base64")
    .replace(/=/g, "")
    .replace(/\+/g, "-")
    .replace(/\//g, "_");
}

export function createSignedBackendSessionToken(
  shop,
  {
    clientId = process.env.SHOPIFY_API_KEY,
    clientSecret = process.env.SHOPIFY_API_SECRET,
    expSeconds = 60,
  } = {}
) {
  const cleanShop = String(shop || "").trim().toLowerCase();
  if (!cleanShop || !clientId || !clientSecret) {
    return null;
  }

  const now = Math.floor(Date.now() / 1000);
  const header = base64UrlEncode(JSON.stringify({ alg: "HS256", typ: "JWT" }));
  const payload = base64UrlEncode(
    JSON.stringify({
      iss: `https://${cleanShop}/admin`,
      dest: `https://${cleanShop}`,
      aud: clientId,
      sub: "shopify-billing-server",
      exp: now + expSeconds,
      nbf: now - 1,
      iat: now,
      jti: crypto.randomBytes(12).toString("hex"),
    })
  );

  const signingInput = `${header}.${payload}`;
  const signature = base64UrlEncode(
    crypto.createHmac("sha256", clientSecret).update(signingInput).digest()
  );
  return `${signingInput}.${signature}`;
}

function buildBackendAuthHeaders(shop) {
  const headers = {
    Accept: "application/json",
    "X-Shop-Domain": shop,
  };
  const apiKey = process.env.BACKEND_API_KEY;
  if (apiKey) {
    headers["X-API-Key"] = apiKey;
    return headers;
  }
  const token = createSignedBackendSessionToken(shop);
  if (!token) {
    throw new Error(
      "Missing SHOPIFY_API_KEY or SHOPIFY_API_SECRET to authenticate backend billing requests."
    );
  }
  headers.Authorization = `Bearer ${token}`;
  return headers;
}

export async function syncBillingWithBackend({
  shop,
  activeSubscriptions,
  webhookEventId = null,
}) {
  const baseUrl = getBackendBaseUrl();
  const res = await fetch(`${baseUrl}/api/v1/billing/sync`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...buildBackendAuthHeaders(shop),
    },
    body: JSON.stringify({
      active_subscriptions: activeSubscriptions,
      ...(webhookEventId ? { webhook_event_id: webhookEventId } : {}),
    }),
    signal: AbortSignal.timeout(20000),
  });
  if (!res.ok) {
    throw new Error(`Backend billing sync failed (HTTP ${res.status}).`);
  }
  return res.json();
}

export async function fetchBillingSummaryFromBackend({ shop }) {
  const baseUrl = getBackendBaseUrl();
  const res = await fetch(`${baseUrl}/api/v1/billing/status`, {
    method: "GET",
    headers: buildBackendAuthHeaders(shop),
    signal: AbortSignal.timeout(20000),
  });
  if (!res.ok) {
    throw new Error(`Backend billing status unavailable (HTTP ${res.status}).`);
  }
  return res.json();
}

export async function fetchBillingTransparencyFromBackend({
  shop,
  range = "this_period",
  startDate = "",
  endDate = "",
  tzOffsetMinutes = null,
  feature = "",
  search = "",
  page = 1,
  limit = 15,
}) {
  const baseUrl = getBackendBaseUrl();
  const params = new URLSearchParams({
    range: String(range || "this_period"),
    page: String(page || 1),
    limit: String(limit || 15),
  });
  if (startDate) params.set("start_date", String(startDate));
  if (endDate) params.set("end_date", String(endDate));
  if (tzOffsetMinutes != null) params.set("tz_offset_minutes", String(tzOffsetMinutes));
  if (feature) params.set("feature", String(feature));
  if (search) params.set("search", String(search));

  const res = await fetch(`${baseUrl}/api/v1/billing/transparency?${params.toString()}`, {
    method: "GET",
    headers: buildBackendAuthHeaders(shop),
    signal: AbortSignal.timeout(20000),
  });
  if (!res.ok) {
    throw new Error(`Backend billing transparency unavailable (HTTP ${res.status}).`);
  }
  return res.json();
}
