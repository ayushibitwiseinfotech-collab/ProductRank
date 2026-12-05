/**
 * Proposal Lifecycle API Service
 * 
 * Interacts with /api/v1/agent/proposals endpoints.
 */

import { apiClient } from "./client.js";

/**
 * Fetch a single proposal by ID.
 * Backend returns: {"proposal": dict}
 */
export async function getProposal(proposalId) {
  const data = await apiClient(`/agent/proposals/${proposalId}`, {
    method: "GET",
  });
  return data?.proposal || data;
}

/**
 * List proposals with optional filters.
 * Backend returns: {"proposals": list[dict]}
 */
export async function listProposals({
  productId = null,
  status = null,
  limit = 20,
  skip = 0,
} = {}) {
  const data = await apiClient("/agent/proposals", {
    method: "GET",
    requestLabel: "proposals",
    params: {
      product_id: productId,
      status,
      limit,
      skip,
    },
  });
  return Array.isArray(data) ? data : data?.proposals || [];
}

/**
 * Request generation of a new description/SEO proposal for a product.
 */
export async function createProposal(productId) {
  return apiClient("/agent/proposals", {
    method: "POST",
    body: {
      product_id: productId,
    },
  });
}

/**
 * Approve a proposal and apply updates to Shopify.
 */
export async function approveProposal(proposalId) {
  return apiClient(`/agent/proposals/${proposalId}/approve`, {
    method: "POST",
  });
}

/**
 * Reject a proposal.
 */
export async function rejectProposal(proposalId) {
  return apiClient(`/agent/proposals/${proposalId}/reject`, {
    method: "POST",
  });
}

/**
 * Verify whether an applied proposal successfully matches live Shopify data.
 */
export async function verifyProposal(proposalId) {
  return apiClient(`/agent/proposals/${proposalId}/verify`, {
    method: "POST",
  });
}

/**
 * List store-scoped Undo snapshots.
 */
export async function listUndoSnapshots({ productId = null, limit = 50 } = {}) {
  const data = await apiClient("/agent-chat/undo", {
    method: "GET",
    params: { product_id: productId, limit },
  });
  return Array.isArray(data) ? data : data?.snapshots || [];
}

/**
 * Preview Previous Details vs. live Shopify Current Details for an Undo snapshot.
 */
export async function previewUndoSnapshot(snapshotId) {
  return apiClient(`/agent-chat/undo/${encodeURIComponent(snapshotId)}/preview`, {
    method: "GET",
  });
}

/**
 * Create a pending restoration proposal for merchant approval.
 */
export async function restoreUndoSnapshot(snapshotId, { forceOverride = false } = {}) {
  return apiClient(`/agent-chat/undo/${encodeURIComponent(snapshotId)}/restore`, {
    method: "POST",
    body: { force_override: forceOverride },
  });
}

/**
 * List pending proposals awaiting merchant approval.
 */
export async function getPendingProposals({ limit = 50 } = {}) {
  const data = await apiClient("/agent-chat/proposals/pending", {
    method: "GET",
    params: { limit },
  });
  return Array.isArray(data) ? data : data?.proposals || [];
}

/**
 * List approved/applied/verified/restored change history.
 */
export async function getProposalHistory({ limit = 50 } = {}) {
  const data = await apiClient("/agent-chat/proposals/history", {
    method: "GET",
    params: { limit },
  });
  return Array.isArray(data) ? data : data?.history || [];
}
