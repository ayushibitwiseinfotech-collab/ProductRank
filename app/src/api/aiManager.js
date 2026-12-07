/**
 * Universal AI Provider Manager API Client (PRO Plan Exclusive).
 *
 * All requests go through apiClient with Shopify App Bridge Session Token (JWT)
 * and X-Shop-Domain headers. API keys are never stored or returned in plaintext.
 */

import { apiClient } from "./client";

export async function getAiManagerEligibility() {
  return apiClient("/agent/ai-manager/eligibility", { method: "GET" });
}

export async function getAiManagerAnalytics({
  range = "30d",
  startDate,
  endDate,
  tzOffsetMinutes = typeof Date !== "undefined" ? new Date().getTimezoneOffset() : undefined,
  page = 1,
  limit = 20,
} = {}) {
  return apiClient("/agent/ai-manager/analytics", {
    method: "GET",
    params: {
      range,
      start_date: startDate,
      end_date: endDate,
      tz_offset_minutes: tzOffsetMinutes,
      page,
      limit,
    },
  });
}

export async function verifyDraftAiProvider(payload) {
  return apiClient("/agent/ai-manager/providers/verify-draft", {
    method: "POST",
    body: payload,
  });
}

export async function addAiProvider(payload) {
  return apiClient("/agent/ai-manager/providers", {
    method: "POST",
    body: payload,
  });
}

export async function updateAiProvider(providerId, payload) {
  return apiClient(`/agent/ai-manager/providers/${encodeURIComponent(providerId)}`, {
    method: "PATCH",
    body: payload,
  });
}

export async function verifySavedAiProvider(providerId) {
  return apiClient(`/agent/ai-manager/providers/${encodeURIComponent(providerId)}/verify`, {
    method: "POST",
    body: {},
  });
}

export async function toggleAiProvider(providerId, enabled) {
  return apiClient(`/agent/ai-manager/providers/${encodeURIComponent(providerId)}/toggle`, {
    method: "POST",
    body: { enabled },
  });
}

export async function setDefaultAiProvider(providerId) {
  return apiClient(`/agent/ai-manager/providers/${encodeURIComponent(providerId)}/default`, {
    method: "POST",
    body: {},
  });
}

export async function deleteAiProvider(providerId) {
  return apiClient(`/agent/ai-manager/providers/${encodeURIComponent(providerId)}`, {
    method: "DELETE",
  });
}

export async function saveAiCostSettings(payload) {
  return apiClient("/agent/ai-manager/cost-settings", {
    method: "PUT",
    body: payload,
  });
}

export async function getBillingTransparency({
  range = "this_period",
  startDate,
  endDate,
  tzOffsetMinutes = typeof Date !== "undefined" ? new Date().getTimezoneOffset() : undefined,
  feature,
  search,
  page = 1,
  limit = 15,
} = {}) {
  return apiClient("/billing/transparency", {
    method: "GET",
    params: {
      range,
      start_date: startDate,
      end_date: endDate,
      tz_offset_minutes: tzOffsetMinutes,
      feature,
      search,
      page,
      limit,
    },
  });
}

export async function getBillingConversations({ limit = 25 } = {}) {
  return apiClient("/billing/conversations", {
    method: "GET",
    params: { limit },
  });
}
