/**
 * Agent Chat API Service
 * 
 * Interacts with /api/v1/agent-chat endpoints.
 */

import { apiClient, apiClientBlob } from "./client.js";

/**
 * Send a natural-language instruction or query to the agent.
 * Backend Schema: AgentMessageRequest
 */
export async function sendAgentMessage({
  message,
  conversation_id = null,
  scope = null,
  product_ids = null,
  target_fields = null,
  async_mode = false,
  client_request_id = null,
  timeoutMs,
  signal,
}) {
  return apiClient("/agent-chat/message", {
    method: "POST",
    allowAuthRetry: Boolean(client_request_id),
    ...(timeoutMs !== undefined ? { timeoutMs } : {}),
    ...(signal ? { signal } : {}),
    body: {
      message,
      conversation_id,
      scope,
      product_ids,
      target_fields,
      async_mode,
      client_request_id,
    },
  });
}

/**
 * Confirm, approve, or reject an awaiting agent task or proposal.
 * Backend Schema: AgentConfirmationRequest
 */
export async function confirmAgentTask({
  task_id = null,
  approved,
  proposal_id = null,
  proposal_ids = null,
  conversation_id = null,
  async_mode = false,
  client_request_id = null,
  timeoutMs,
  signal,
}) {
  return apiClient("/agent-chat/confirm", {
    method: "POST",
    requestLabel: "confirm start",
    ...(timeoutMs !== undefined ? { timeoutMs } : {}),
    ...(signal ? { signal } : {}),
    body: {
      task_id,
      approved,
      proposal_id,
      proposal_ids,
      conversation_id,
      async_mode,
      client_request_id,
    },
  });
}

export async function getOperationStatus(operationId, { signal } = {}) {
  return apiClient(`/agent-chat/operations/${encodeURIComponent(operationId)}`, {
    method: "GET",
    requestLabel: "status polling",
    signal,
  });
}

export async function getOperationByClientRequestId(clientRequestId, { signal } = {}) {
  return apiClient(
    `/agent-chat/operations/by-client-request/${encodeURIComponent(clientRequestId)}`,
    {
      method: "GET",
      requestLabel: "status polling",
      signal,
    }
  );
}

export async function getConversationOperations(conversationId, { limit = 10, signal } = {}) {
  return apiClient(
    `/agent-chat/conversations/${encodeURIComponent(conversationId)}/operations`,
    {
      method: "GET",
      params: { limit },
      signal,
    }
  );
}

/**
 * Retrieve list of recent conversations.
 * Backend returns: {"conversations": list[dict]}
 */
export async function getConversations({ limit = 30, signal } = {}) {
  const data = await apiClient("/agent-chat/conversations", {
    method: "GET",
    params: { limit },
    signal,
  });
  return Array.isArray(data) ? data : data?.conversations || [];
}

/**
 * Retrieve paginated messages in a specific conversation.
 * Backend returns: {"conversation_id": str, "messages": list[dict], "has_more": bool, "next_before_id": str | null}
 */
export async function getConversationMessagesPage(
  conversationId,
  { limit = 25, before_id = null, signal } = {}
) {
  const data = await apiClient(`/agent-chat/conversations/${encodeURIComponent(conversationId)}/messages`, {
    method: "GET",
    params: { limit, before_id },
    signal,
  });
  const messages = Array.isArray(data) ? data : data?.messages || [];
  const hasMore =
    typeof data?.has_more === "boolean"
      ? data.has_more
      : messages.length >= limit && Boolean(messages[0]?.id);
  const nextBeforeId = data?.next_before_id || (hasMore ? messages[0]?.id || null : null);
  return {
    messages,
    has_more: hasMore,
    next_before_id: nextBeforeId,
  };
}

/**
 * Retrieve messages in a specific conversation.
 * Backend returns: {"conversation_id": str, "messages": list[dict]}
 */
export async function getConversationMessages(conversationId, { limit = 25, before_id = null, signal } = {}) {
  const page = await getConversationMessagesPage(conversationId, { limit, before_id, signal });
  return page.messages;
}

/**
 * Retrieve paginated full audit details for a single persisted message on demand.
 */
export async function getMessageAuditDetails(
  conversationId,
  messageId,
  { page = 1, limit = 20, signal } = {}
) {
  return apiClient(
    `/agent-chat/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/details`,
    {
      method: "GET",
      params: { page, limit },
      signal,
    }
  );
}

/**
 * Retrieve current agent tasks.
 * Backend returns: {"tasks": list[dict]}
 */
export async function getAgentTasks({ limit = 20 } = {}) {
  const data = await apiClient("/agent-chat/tasks", {
    method: "GET",
    params: { limit },
  });
  return Array.isArray(data) ? data : data?.tasks || [];
}

/**
 * Search live Shopify catalog products by keyword or title.
 */
export async function searchCatalogProducts({ query, limit = 10 } = {}) {
  return apiClient("/agent-chat/products/search", {
    method: "GET",
    params: { query, limit },
  });
}

/**
 * Retrieve merchant rules and guidelines.
 * Backend returns: {"rules": list[dict], "count": int}
 */
export async function getMerchantRules({ active_only = false, signal } = {}) {
  const data = await apiClient("/agent-chat/rules", {
    method: "GET",
    params: { active_only },
    signal,
  });
  return Array.isArray(data) ? data : data?.rules || [];
}

/**
 * Toggle rule active status.
 * Backend PATCH /rules/{rule_id}/status expects: {"is_active": bool}
 */
export async function toggleMerchantRule(ruleId, active) {
  return apiClient(`/agent-chat/rules/${ruleId}/status`, {
    method: "PATCH",
    body: { is_active: active },
  });
}

/**
 * Create a new merchant rule.
 */
export async function createMerchantRule({ rule_text, category = "general", is_active = true }) {
  return apiClient("/agent-chat/rules", {
    method: "POST",
    body: { rule_text, category, is_active },
  });
}

/**
 * Update an existing merchant rule's text, category, or active status.
 */
export async function updateMerchantRule(ruleId, { rule_text, category, is_active }) {
  return apiClient(`/agent-chat/rules/${ruleId}`, {
    method: "PUT",
    body: { rule_text, category, is_active },
  });
}

/**
 * Permanently delete a merchant rule.
 */
export async function deleteMerchantRule(ruleId) {
  return apiClient(`/agent-chat/rules/${ruleId}`, {
    method: "DELETE",
  });
}

/**
 * Retrieve complete live Shopify product details for View Details modal.
 */
export async function getProductDetails(productId) {
  const cleanId = String(productId || "").trim().replace(/^gid:\/\/shopify\/Product\//i, "");
  if (!cleanId) {
    throw new Error("A valid product ID is required to view details.");
  }
  return apiClient(`/agent-chat/products/${encodeURIComponent(cleanId)}/details`, {
    method: "GET",
  });
}

/**
 * Retrieve Product Intelligence Center health scores, priorities, and improvement tracking.
 */
export async function getCatalogIntelligence({ refresh = false, cacheOnly = false, signal } = {}) {
  const params = {};
  if (refresh) params.refresh = "true";
  if (cacheOnly) params.cache_only = "true";
  return apiClient("/agent-chat/intelligence", {
    method: "GET",
    params: Object.keys(params).length ? params : undefined,
    signal,
  });
}

/**
 * Permanently delete a conversation and its messages.
 */
export async function deleteConversation(conversationId) {
  return apiClient(`/agent-chat/conversations/${conversationId}`, {
    method: "DELETE",
  });
}

/**
 * Permanently delete an individual message in a conversation.
 */
export async function deleteMessage(conversationId, messageId) {
  return apiClient(`/agent-chat/conversations/${conversationId}/messages/${messageId}`, {
    method: "DELETE",
  });
}

/**
 * Retrieve complete Shopify workspace overview (product totals, optimization & workflow stats).
 */
export async function getWorkspaceOverview() {
  return apiClient("/agent-chat/workspace/overview", {
    method: "GET",
  });
}

/**
 * Analyze existing product tags and get grounded tag recommendations.
 */
export async function analyzeProductTags(productId) {
  const cleanId = String(productId || "").trim().replace(/^gid:\/\/shopify\/Product\//i, "");
  return apiClient(`/agent-chat/products/${encodeURIComponent(cleanId)}/tags/analyze`, {
    method: "POST",
  });
}

/**
 * Run live product research or reuse fresh saved research for a product.
 */
export async function runLiveProductResearch(productId, { forceRefresh = false } = {}) {
  const cleanId = String(productId || "").trim().replace(/^gid:\/\/shopify\/Product\//i, "");
  return apiClient(`/agent-chat/products/${encodeURIComponent(cleanId)}/research`, {
    method: "POST",
    body: { force_refresh: forceRefresh },
  });
}


/**
 * Retrieve a generated chat image using the authenticated store session.
 */
export async function getGeneratedImageBlob(imageId) {
  const cleanId = String(imageId || "").trim();

  if (!/^[a-f0-9]{24}$/i.test(cleanId)) {
    throw new Error("Invalid generated image identifier.");
  }

  return apiClientBlob(
    `/agent-chat/generated-images/${encodeURIComponent(cleanId)}`
  );
}


/**
 * Fetch latest Shopify gallery upload and undo status for a generated image.
 */
export async function getGeneratedImageUploadStatus(imageId) {
  const cleanId = String(imageId || "").trim();

  if (!/^[a-f0-9]{24}$/i.test(cleanId)) {
    throw new Error("Invalid generated image identifier.");
  }

  return apiClient(
    `/agent-chat/generated-images/${encodeURIComponent(cleanId)}/status`
  );
}

/**
 * Upload a generated GridFS image to its bound Shopify product,
 * set it as the first gallery image, and verify the result after approval.
 */
export async function uploadGeneratedImageToShopify(
  imageId,
  { productId, approved = false, altText = "" } = {}
) {
  const cleanId = String(imageId || "").trim();
  const cleanProductId = String(productId || "").trim();

  if (!/^[a-f0-9]{24}$/i.test(cleanId)) {
    throw new Error("Invalid generated image identifier.");
  }
  if (!cleanProductId) {
    throw new Error("Please select a Shopify product before uploading.");
  }
  if (!approved) {
    throw new Error("Please confirm approval before uploading to Shopify.");
  }

  return apiClient(
    `/agent-chat/generated-images/${encodeURIComponent(cleanId)}/upload-to-shopify`,
    {
      method: "POST",
      body: {
        product_id: cleanProductId,
        approved: true,
        alt_text: String(altText || "").trim(),
      },
    }
  );
}

/**
 * Perform a read-only Shopify media verification for an existing generated image upload.
 * Never re-uploads or mutates Shopify.
 */
export async function verifyGeneratedImageUpload(imageId) {
  const cleanId = String(imageId || "").trim();

  if (!/^[a-f0-9]{24}$/i.test(cleanId)) {
    throw new Error("Invalid generated image identifier.");
  }

  return apiClient(
    `/agent-chat/generated-images/${encodeURIComponent(cleanId)}/verify`,
    {
      method: "POST",
    }
  );
}

/**
 * Undo a prior Shopify gallery image upload by audit ID while preserving
 * the original generated image in GridFS.
 */
export async function undoGeneratedImageUpload(auditId) {
  const cleanAuditId = String(auditId || "").trim();

  if (!cleanAuditId) {
    throw new Error("Upload audit ID is required for undo.");
  }

  return apiClient(
    `/agent-chat/generated-images/undo/${encodeURIComponent(cleanAuditId)}`,
    {
      method: "POST",
    }
  );
}

/**
 * Generate collection-level SEO proposals while capturing original Shopify values.
 */
export async function proposeCollectionSeo({
  collectionIds = [],
  targetFields = [],
  instructions = "",
} = {}) {
  return apiClient("/agent-chat/collections/propose", {
    method: "POST",
    body: {
      collection_ids: collectionIds,
      target_fields: targetFields,
      instructions,
    },
  });
}

/**
 * Apply explicitly approved collection SEO changes and verify saved Shopify values.
 */
export async function applyCollectionSeo({
  auditId,
  approved = false,
  approvedFields = {},
} = {}) {
  return apiClient("/agent-chat/collections/apply", {
    method: "POST",
    body: {
      audit_id: auditId,
      approved: Boolean(approved),
      approved_fields: approvedFields,
    },
  });
}

/**
 * Restore only the fields changed by a collection optimization audit record.
 */
export async function undoCollectionSeo(
  auditId,
  { approved = false, forceOverride = false } = {}
) {
  return apiClient(`/agent-chat/collections/undo/${encodeURIComponent(auditId)}`, {
    method: "POST",
    body: {
      approved: Boolean(approved),
      force_override: Boolean(forceOverride),
    },
  });
}

/**
 * Fetch persisted collection optimization Before & After history.
 */
export async function getCollectionSeoHistory({ limit = 50, signal, timeoutMs = 25000 } = {}) {
  return apiClient("/agent-chat/collections/history", {
    method: "GET",
    requestLabel: "history",
    timeoutMs,
    ...(signal ? { signal } : {}),
    params: { limit },
  });
}

/**
 * Permanently delete ALL conversations and messages for the current store.
 */
export async function deleteAllConversations() {
  return apiClient("/agent-chat/conversations", {
    method: "DELETE",
  });
}
