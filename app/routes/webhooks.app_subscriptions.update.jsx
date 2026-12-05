import { authenticate } from "../shopify.server";
import {
  fetchActiveShopifySubscriptions,
  syncBillingWithBackend,
} from "../src/utils/billing.server";

export const action = async ({ request }) => {
  const { shop, admin, topic } = await authenticate.webhook(request);
  const webhookEventId =
    request.headers.get("X-Shopify-Webhook-Id") ||
    request.headers.get("x-shopify-webhook-id") ||
    null;

  console.log(`Received ${topic} webhook for ${shop}`);

  if (admin) {
    try {
      const activeSubscriptions = await fetchActiveShopifySubscriptions(admin);
      await syncBillingWithBackend({
        shop,
        activeSubscriptions,
        webhookEventId,
      });
    } catch (err) {
      console.error("Failed to sync subscription webhook with backend:", err?.message || err);
    }
  }

  return new Response();
};
