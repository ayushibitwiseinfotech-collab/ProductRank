/**
 * Production-safe batch applier for Collections page product optimization proposals.
 *
 * - Uses bounded concurrency instead of unbounded parallelism or slow sequential loops.
 * - Uses a 75s request timeout (above the 45s Shopify GraphQL timeout) so in-flight
 *   backend mutations are not prematurely aborted at 30s.
 * - Never blindly retries a mutation after a timeout or uncertain error: performs
 *   read-only proposal + Shopify reconciliation first and marks still-running or
 *   uncertain items as "Verification pending" rather than "Failed".
 * - Aggregates counts by unique product IDs and unique proposals without duplicate names.
 */

const withTimeout = (promise, ms) =>
  Promise.race([
    promise,
    new Promise((_, reject) =>
      setTimeout(() => {
        const err = new Error("Timed out at page limit (600s)");
        err.isTimeout = true;
        err.status = 504;
        reject(err);
      }, ms)
    ),
  ]);

const isUncertainOrTimeoutError = (err) => {
  const msg = String(err?.message ?? err ?? "").toLowerCase();
  const status = err?.status;
  return (
    msg === "timeout" ||
    msg.includes("timed out") ||
    msg.includes("timeout") ||
    msg.includes("network") ||
    msg.includes("cannot reach") ||
    status === 502 ||
    status === 503 ||
    status === 504
  );
};

const RECONCILE_POLL_INTERVAL_MS = 3000;
const RECONCILE_POLL_TIMEOUT_MS = 20000;
const RECONCILE_MAX_WAIT_MS = 300000; // 5 minutes

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function pollWithAbort(fn, externalSignal) {
  const controller = new AbortController();
  const onAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onAbort, { once: true });
    }
  }
  const timer = setTimeout(() => controller.abort(), RECONCILE_POLL_TIMEOUT_MS);
  try {
    return await fn(controller.signal);
  } finally {
    clearTimeout(timer);
    if (externalSignal) externalSignal.removeEventListener("abort", onAbort);
  }
}

async function reconcileTimedOutProposal({
  proposalId,
  getProposal,
  verifyProposal,
  getOperationStatus,
  getOperationByClientRequestId,
  operationId = null,
  clientRequestId = null,
  signal = null,
  reconcilePollIntervalMs = RECONCILE_POLL_INTERVAL_MS,
  reconcileMaxWaitMs = RECONCILE_MAX_WAIT_MS,
}) {
  let opId = operationId || null;
  const deadline = Date.now() + reconcileMaxWaitMs;

  while (Date.now() < deadline) {
    if (signal?.aborted) {
      return {
        outcome: "pending",
        reason: "Cancelled on unmount",
        response: null,
        fieldResults: null,
        userErrors: [],
      };
    }

    if (!opId && clientRequestId && typeof getOperationByClientRequestId === "function") {
      try {
        const resolved = await pollWithAbort(
          (sig) => getOperationByClientRequestId(clientRequestId, { signal: sig }),
          signal
        );
        if (resolved?.operation_id) {
          opId = resolved.operation_id;
        }
      } catch {
        // Operation may not be visible yet; keep polling until deadline.
      }
    }

    if (opId && typeof getOperationStatus === "function") {
      try {
        const op = await pollWithAbort(
          (sig) => getOperationStatus(opId, { signal: sig }),
          signal
        );
        const opStatus = String(op?.operation_status || op?.status || "").toLowerCase();
        if (opStatus && opStatus !== "running" && opStatus !== "queued") {
          const bulkMatch = getBulkProposalResult(op, proposalId);
          if (bulkMatch && bulkMatch.item) {
            return {
              outcome: bulkMatch.outcome,
              reason: bulkMatch.item?.error || bulkMatch.item?.reason || null,
              response: op,
              fieldResults: bulkMatch.item?.field_results || null,
              userErrors: bulkMatch.item?.userErrors || [],
            };
          }
          if (opStatus === "completed") {
            const approvalRes = op?.result?.approval_result;
            const verified =
              String(op?.verification_status || "").toLowerCase() === "verified" ||
              op?.result?.shopify_updated === true;
            return {
              outcome: verified ? "verified" : "failed",
              reason: verified ? null : op?.error_details || op?.result?.message || "Verification failed",
              response: op,
              fieldResults: approvalRes?.per_field_results || null,
              userErrors: approvalRes?.mutation_user_errors || [],
            };
          }
          if (opStatus === "failed" || opStatus === "cancelled") {
            return {
              outcome: "failed",
              reason: op?.error_details || op?.result?.message || "Confirmation failed",
              response: op,
              fieldResults: op?.result?.approval_result?.per_field_results || null,
              userErrors: op?.result?.approval_result?.mutation_user_errors || [],
            };
          }
        }
      } catch {
        // Transient poll error; continue polling.
      }
    }

    if (typeof getProposal === "function") {
      try {
        const raw = await getProposal(proposalId);
        const latest = raw?.proposal ?? raw ?? null;
        const approval = String(latest?.approval_status || "").toLowerCase();
        const lifecycle = String(latest?.lifecycle_status || "").toLowerCase();

        if (lifecycle === "verified" || latest?.verified === true) {
          return {
            outcome: "verified",
            reason: null,
            response: {
              ...latest,
              verified: true,
              lifecycle_status: "verified",
              verified_product: latest?.updated_product || latest?.verified_product || latest?.product,
            },
            fieldResults: latest?.per_field_results || null,
            userErrors: latest?.mutation_user_errors || [],
          };
        }

        if (
          approval === "verification_failed" ||
          approval === "failed" ||
          approval === "rejected" ||
          lifecycle === "verification_failed" ||
          lifecycle === "failed"
        ) {
          return {
            outcome: "failed",
            reason: latest?.verification_error || latest?.mutation_error || "Verification failed",
            response: latest,
            fieldResults: latest?.per_field_results || null,
            userErrors: latest?.mutation_user_errors || [],
          };
        }

        if (
          (approval === "update_started" ||
            approval === "verification_required" ||
            lifecycle === "mutation_in_progress" ||
            lifecycle === "verification_required") &&
          typeof verifyProposal === "function"
        ) {
          try {
            const verifiedRes = await verifyProposal(proposalId);
            if (
              verifiedRes?.verified === true ||
              String(verifiedRes?.lifecycle_status || "").toLowerCase() === "verified"
            ) {
              return {
                outcome: "verified",
                reason: null,
                response: verifiedRes,
                fieldResults: verifiedRes?.per_field_results || null,
                userErrors: verifiedRes?.mutation_user_errors || [],
              };
            }
          } catch {
            // Keep polling.
          }
        }
      } catch {
        // Keep polling.
      }
    }

    await sleep(reconcilePollIntervalMs);
  }

  return {
    outcome: "pending",
    reason: "Timed out at status polling limit (5m); refresh to check Shopify",
    response: null,
    fieldResults: null,
    userErrors: [],
  };
}
function getBulkProposalResult(response, proposalId) {
  const bulk = response?.result?.bulk_approval_result;

  if (!bulk || typeof bulk !== "object") {
    return null;
  }

  const targetId = String(proposalId);

  const groups = [
    {
      items: bulk.approved || bulk.approved_proposals || [],
      outcome: "verified",
    },
    {
      items: bulk.failed || bulk.failed_proposals || [],
      outcome: "failed",
    },
    {
      items: bulk.skipped || bulk.skipped_proposals || [],
      outcome: "failed",
    },
  ];

  for (const group of groups) {
    const match = group.items.find((item) => {
      const id = item?.proposal_id || item?._id || item?.id;
      return id != null && String(id) === targetId;
    });

    if (match) {
      const hasAppliedField = Object.values(match.field_results || {}).some(
        (f) => String(f?.status || "").toLowerCase() === "applied"
      );
      return {
        item: match,
        outcome:
          group.outcome === "verified" && match.verified === true
            ? "verified"
            : match.partially_applied === true || match.status === "partially_applied" || hasAppliedField
              ? "partial"
              : group.outcome === "verified"
                ? "pending"
                : "failed",
      };
    }
  }

  // Missing result must never be treated as successful.
  return {
    item: null,
    outcome: "pending",
  };
}
export async function applyCollectionProductProposals({
  chosen,
  rows,
  confirmTask,
  approveProposal,
  getProposal,
  verifyProposal,
  getOperationStatus,
  getOperationByClientRequestId,
  findLive,
  signal = null,
  requestTimeoutMs = 600000,
  reconcilePollIntervalMs = RECONCILE_POLL_INTERVAL_MS,
  reconcileMaxWaitMs = RECONCILE_MAX_WAIT_MS,
  concurrency = 2,
  onProgress,
}) {
  // Deduplicate by proposalId
  const uniqueProposals = [
    ...new Map(
      (chosen || []).map((p) => [p.proposalId || p.id, p])
    ).values(),
  ];

  const results = new Array(uniqueProposals.length);
  const productLocks = new Map();
  const confirmedTasks = new Map();

  // Group only the proposals explicitly selected by the merchant.
  const taskProposalIds = new Map();

  for (const proposal of uniqueProposals) {
    if (!proposal.taskId) continue;

    const taskKey = String(proposal.taskId);
    const proposalId = proposal.proposalId || proposal.id;

    if (proposalId == null) continue;

    if (!taskProposalIds.has(taskKey)) {
      taskProposalIds.set(taskKey, new Set());
    }

    taskProposalIds.get(taskKey).add(String(proposalId));
  }

  // One bulk confirmation per task, containing all selected proposal IDs.
  const confirmTaskOnce = (taskId) => {
    const key = String(taskId);

    if (!confirmedTasks.has(key)) {
      const proposalIds = [...(taskProposalIds.get(key) || [])];

      confirmedTasks.set(
        key,
        withTimeout(
          confirmTask(taskId, true, null, proposalIds),
          requestTimeoutMs
        )
      );
    }

    return confirmedTasks.get(key);
  };
  const withProductLock = async (key, fn) => {
    const prev = productLocks.get(key) || Promise.resolve();
    let release;
    const next = new Promise((resolve) => {
      release = resolve;
    });
    productLocks.set(key, prev.then(() => next));
    await prev;
    try {
      return await fn();
    } finally {
      release();
    }
  };
  let cursor = 0;
  let completed = 0;

  const runWorker = async () => {
    while (cursor < uniqueProposals.length) {
      const idx = cursor;
      cursor += 1;
      const proposal = uniqueProposals[idx];
      const proposalId = proposal.proposalId || proposal.id;
      const proposalRows = (rows || []).filter(
        (r) => (r.proposalId || r.id) === proposalId
      );
      const live = typeof findLive === "function" ? findLive(proposal) : null;
      const productKey = String(
        live?.id || proposal.productId || proposal.product || proposalId
      );
      const productTitle = String(
        live?.title || proposal.product || "Selected product"
      );

      if (typeof onProgress === "function") {
        onProgress(
          `Applying ${completed + 1} / ${uniqueProposals.length}: ${productTitle}`
        );
      }

      await withProductLock(productKey, async () => {
        try {
          const res = proposal.taskId
            ? await confirmTaskOnce(proposal.taskId)
            : await withTimeout(
                approveProposal(proposalId, true),
                requestTimeoutMs
              );

          const bulkMatch = proposal.taskId
            ? getBulkProposalResult(res, proposalId)
            : null;

          const isVerified = bulkMatch
            ? bulkMatch.outcome === "verified"
            : Boolean(
                res?.verified === true ||
                  res?.lifecycle_status === "verified" ||
                  res?.result?.shopify_updated === true
              );

          const outcome = bulkMatch
            ? bulkMatch.outcome
            : isVerified
              ? "verified"
              : "pending";

          const reason = bulkMatch
            ? bulkMatch.item?.error ||
              bulkMatch.item?.reason ||
              (outcome === "pending"
                ? "No individual verification result was returned for this proposal."
                : null)
            : isVerified
              ? null
              : "Verification required";
          const vp =
            bulkMatch?.item?.product ||
            res?.verified_product ||
            res?.product ||
            res?.result?.updated_product ||
            null;

          results[idx] = {
            proposal,
            proposalId,
            proposalRows,
            live,
            productKey,
            productTitle,
            outcome,
            reason,
            response: res,
            verifiedProduct: vp,
            isVerified,
            fieldResults:
              bulkMatch?.item?.field_results ||
              res?.per_field_results ||
              res?.result?.approval_result?.per_field_results ||
              null,
            userErrors:
              bulkMatch?.item?.userErrors ||
              res?.userErrors ||
              [],
          };
        } catch (err) {
          if (isUncertainOrTimeoutError(err)) {
            const reconciled = await reconcileTimedOutProposal({
              proposalId,
              getProposal,
              verifyProposal,
              getOperationStatus,
              getOperationByClientRequestId,
              operationId: err?.operationId || null,
              clientRequestId: err?.clientRequestId || null,
              signal,
              reconcilePollIntervalMs,
              reconcileMaxWaitMs,
            });
            const vp =
              reconciled.response?.verified_product ||
              reconciled.response?.product ||
              reconciled.response?.updated_product ||
              reconciled.response?.result?.updated_product ||
              null;
            results[idx] = {
              proposal,
              proposalId,
              proposalRows,
              live,
              productKey,
              productTitle,
              outcome: reconciled.outcome,
              reason: reconciled.reason,
              response: reconciled.response,
              verifiedProduct: vp,
              isVerified: reconciled.outcome === "verified",
              fieldResults: reconciled.fieldResults || null,
              userErrors: reconciled.userErrors || [],
            };
          } else {
            results[idx] = {
              proposal,
              proposalId,
              proposalRows,
              live,
              productKey,
              productTitle,
              outcome: "failed",
              reason: err?.message || (typeof err === "string" ? err : "") || "Failed",
              response: null,
              verifiedProduct: null,
              isVerified: false,
            };
          }
        } finally {
          completed += 1;
        }
      });
    }
  };

  const workerCount = Math.max(1, Math.min(concurrency, uniqueProposals.length || 1));
  await Promise.all(Array.from({ length: workerCount }, () => runWorker()));

  // Aggregate by unique productKey (no duplicate product names in summary)
  const productMap = new Map();
  let proposalsApplied = 0;
  let proposalsPending = 0;
  let proposalsFailed = 0;

  for (const item of results) {
    if (!item) continue;
    if (item.outcome === "verified") proposalsApplied += 1;
    else if (item.outcome === "pending") proposalsPending += 1;
    else proposalsFailed += 1;

    const existing = productMap.get(item.productKey) || {
      productKey: item.productKey,
      productTitle: item.productTitle,
      outcomes: new Set(),
      reasons: new Set(),
    };
    existing.outcomes.add(item.outcome);
    if (item.reason) existing.reasons.add(item.reason);
    productMap.set(item.productKey, existing);
  }

  const appliedProducts = [];
  const pendingProducts = [];
  const failedProducts = [];

  for (const entry of productMap.values()) {
    if (entry.outcomes.has("failed")) {
      failedProducts.push(
        `${entry.productTitle}: ${[...entry.reasons].join("; ")}`
      );
    } else if (entry.outcomes.has("pending")) {
      pendingProducts.push(
        `${entry.productTitle}: ${[...entry.reasons].join("; ")}`
      );
    } else {
      appliedProducts.push(entry.productTitle);
    }
  }

  return {
    results,
    totalProposals: uniqueProposals.length,
    proposalsApplied,
    proposalsPending,
    proposalsFailed,
    totalProducts: productMap.size,
    appliedProductsCount: appliedProducts.length,
    pendingProductsCount: pendingProducts.length,
    failedProductsCount: failedProducts.length,
    pendingProducts,
    failedProducts,
  };
}

/**
 * Run async work over `items` with bounded concurrency while preserving item order.
 */
export async function mapWithConcurrency(items, concurrency = 3, fn) {
  if (!Array.isArray(items) || items.length === 0) return [];
  const limit = Math.max(1, Math.min(concurrency, items.length));
  const results = new Array(items.length);
  let nextIndex = 0;

  const runWorker = async () => {
    while (nextIndex < items.length) {
      const idx = nextIndex;
      nextIndex += 1;
      results[idx] = await fn(items[idx], idx);
    }
  };

  await Promise.all(Array.from({ length: limit }, () => runWorker()));
  return results;
}
