/**
 * Collections-page confirm that never holds one HTTP request open.
 * 1) Starts the backend job (async_mode). The backend de-duplicates by client_request_id,
 *    so a lost response can be retried safely with the same id.
 * 2) Polls /agent-chat/operations/{id} with short, abortable requests.
 * Uncertain outcomes are thrown as Error with status 504 so collectionApplyBatch runs its
 * read-only reconcile instead of reporting a failure.
 */
import {
  confirmAgentTask as rawStartConfirm,
  getOperationStatus as rawGetOperationStatus,
} from "../api/agentChat.js";

const POLL_INTERVAL_MS = 3000;
const POLL_REQUEST_TIMEOUT_MS = 20000;
const MAX_WAIT_MS = 540000; // below the page-level requestTimeoutMs (600000)
const MAX_CONSECUTIVE_POLL_ERRORS = 15;
const START_ATTEMPTS = 3;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// client.js can reject with the plain string "timeout"; turn that into a real Error.
const asError = (err, fallback) => {
  if (err instanceof Error) return err;
  const wrapped = new Error(`${fallback}${err ? `: ${String(err)}` : ""}`);
  wrapped.status = 504;
  return wrapped;
};

const isRetriable = (err) =>
  err.status === 502 ||
  err.status === 503 ||
  err.status === 504 ||
  err.isTimeout === true ||
  /timed out|timeout|unable to reach|network/i.test(String(err.message || ""));

const uncertainError = (message, { operationId = null, clientRequestId = null } = {}) => {
  const err = new Error(message);
  err.status = 504;
  err.isTimeout = true;
  err.operationId = operationId;
  err.clientRequestId = clientRequestId;
  return err;
};

const cleanId = (v) => (v && v !== "null" && v !== "undefined" ? v : null);

const isRunning = (op) => {
  const s = String(op?.operation_status || op?.status || "").toLowerCase();
  return s === "running" || s === "queued" || s === "";
};

const START_REQUEST_TIMEOUT_MS = 20000;

async function startWithRetry(payload) {
  for (let attempt = 1; attempt <= START_ATTEMPTS; attempt += 1) {
    const t0 = Date.now();
    try {
      return await rawStartConfirm({ ...payload, timeoutMs: START_REQUEST_TIMEOUT_MS });
    } catch (raw) {
      const err = asError(raw, "Request timed out at start call (20s x 3)");
      err.clientRequestId = payload.client_request_id || null;
      err.operationId = err.operationId || null;
      if (isRetriable(err)) {
        err.isTimeout = true;
        err.status = 504;
      }
      if (attempt === START_ATTEMPTS || !isRetriable(err)) {
        if (isRetriable(err)) {
          const startTimeoutErr = uncertainError("Timed out at start call (20s x 3)", {
            operationId: null,
            clientRequestId: payload.client_request_id || null,
          });
          throw startTimeoutErr;
        }
        throw err;
      }
      await sleep(2000 * attempt);
    } finally {
      console.info("[confirmAsync] start attempt", {
        client_request_id: payload.client_request_id,
        attempt,
        elapsed_ms: Date.now() - t0,
      });
    }
  }
  return null;
}

async function pollOnce(operationId) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), POLL_REQUEST_TIMEOUT_MS);
  try {
    return await rawGetOperationStatus(operationId, { signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export async function confirmAgentTaskAsync(
  taskId,
  approved,
  proposalId = null,
  proposalIds = null
) {
  const clientRequestId = `collections-${Date.now()}-${Math.random()
    .toString(36)
    .slice(2, 10)}`;

  const started = await startWithRetry({
    task_id: cleanId(taskId),
    approved,
    proposal_id: cleanId(proposalId),
    proposal_ids: Array.isArray(proposalIds) && proposalIds.length ? proposalIds : null,
    async_mode: true,
    client_request_id: clientRequestId,
  });

  const operationId = started?.operation_id || null;
  // Backend answered with a normal (non-operation) result: pass it through unchanged.
  if (!operationId) return started;

  let op = started;
  let pollErrors = 0;
  const deadline = Date.now() + MAX_WAIT_MS;

  while (isRunning(op) && Date.now() < deadline) {
    await sleep(POLL_INTERVAL_MS);
    try {
      op = await pollOnce(operationId);
      pollErrors = 0;
    } catch {
      pollErrors += 1;
      if (pollErrors >= MAX_CONSECUTIVE_POLL_ERRORS) {
        throw uncertainError(
          "Timed out at status polling limit while checking Shopify status",
          { operationId, clientRequestId }
        );
      }
    }
  }

  if (isRunning(op)) {
    throw uncertainError(
      "Timed out at status polling limit waiting for Shopify",
      { operationId, clientRequestId }
    );
  }

  const status = String(op.operation_status || op.status || "").toLowerCase();
  const result = op.result && typeof op.result === "object" ? op.result : {};

  if (status === "failed" || status === "cancelled") {
    const message = op.error_details || result.message || "Confirmation failed";
    if (/timed out|interrupted/i.test(message)) {
      throw uncertainError(message, { operationId, clientRequestId });
    }
    const failErr = new Error(message);
    failErr.operationId = operationId;
    failErr.clientRequestId = clientRequestId;
    throw failErr;
  }

  if (!approved) {
    return {
      status,
      operation_id: operationId,
      task_id: op.task_id,
      conversation_id: op.conversation_id,
      result,
    };
  }

  const hasBulkResults =
    result.bulk_approval_result &&
    typeof result.bulk_approval_result === "object";

  if (hasBulkResults) {
    return {
      status,
      operation_id: operationId,
      task_id: op.task_id,
      conversation_id: op.conversation_id,
      verified:
        String(op.verification_status || "").toLowerCase() === "verified",
      lifecycle_status: op.verification_status || "partial",
      result,
    };
  }

  const verified =
    String(op.verification_status || "").toLowerCase() === "verified" ||
    result.shopify_updated === true;

  if (!verified) {
    throw uncertainError("Timed out at status polling limit; Shopify verification pending", {
      operationId,
      clientRequestId,
    });
  }

  return {
    status: "completed",
    operation_id: operationId,
    task_id: op.task_id,
    conversation_id: op.conversation_id,
    verified: true,
    lifecycle_status: "verified",
    result,
    verified_product: result.updated_product || null,
  };
}