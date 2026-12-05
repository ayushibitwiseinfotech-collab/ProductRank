/**
 * Product & Catalog Audit API Service
 * 
 * Interacts with /api/v1/agent endpoints for product analysis.
 */

import { apiClient } from "./client.js";

/**
 * Retrieve AI readiness audit score and missing fields for a product.
 */
export async function getProductReadiness(productId) {
  return apiClient(`/agent/products/${productId}/readiness`, {
    method: "GET",
  });
}

/**
 * Retrieve improvement suggestions (SEO, title, description) for a product.
 */
export async function getProductSuggestions(productId) {
  return apiClient(`/agent/products/${productId}/suggestions`, {
    method: "GET",
  });
}

/**
 * Run a full catalog audit on the connected Shopify store.
 */
export async function runCatalogAudit() {
  return apiClient("/agent/audit", {
    method: "POST",
  });
}

/**
 * Retrieve AI provider status and available failover backends.
 */
export async function getAIProviders() {
  return apiClient("/agent/ai/providers", {
    method: "GET",
  });
}

/**
 * Retrieve AI token usage statistics.
 */
export async function getAIUsage() {
  return apiClient("/agent/ai/usage", {
    method: "GET",
  });
}
