import assert from "node:assert/strict";
import test from "node:test";

const numericId = (gid) => {
  const raw = String(gid ?? "").trim();
  if (!raw) return "";
  return raw.split("/").pop() || "";
};

function pick(obj, keys) {
  if (!obj || typeof obj !== "object") return undefined;
  for (const k of keys) {
    if (obj[k] !== undefined && obj[k] !== null && obj[k] !== "") return obj[k];
  }
  return undefined;
}

function normalizeProposal(p) {
  const proposalId = pick(p, ["id", "_id", "proposal_id"]);
  const rawStatus = pick(p, ["status", "approval_status"]);
  const normalizedStatus = rawStatus == null ? "" : String(rawStatus).trim().toLowerCase();

  return {
    id: proposalId,
    proposalId,
    taskId: pick(p, ["task_id", "source_task_id"]) ?? p?.metadata?.task_id ?? null,
    productId: String(
      pick(p, ["product_id", "shopify_product_id", "product_gid", "shopify_product_gid", "target_id"]) ?? ""
    ),
    productHandle: String(pick(p, ["product_handle", "handle"]) ?? "").trim().toLowerCase(),
    product: pick(p, ["product_title", "title", "product_name"]) ?? "Product",
    status: normalizedStatus,
  };
}

function filterPendingProposals(rawProposals, selectedProducts, runTaskIds = new Set()) {
  const wantedIds = new Set(selectedProducts.map((p) => numericId(p.id)).filter(Boolean));
  const wantedHandles = new Set(
    selectedProducts.map((p) => String(p.handle || "").trim().toLowerCase()).filter(Boolean)
  );
  const isPendingStatus = (status) => status === "pending" || status === "proposed";
  const matchesSelectedProduct = (r) =>
    wantedIds.has(numericId(r.productId)) ||
    (Boolean(r.productHandle) && wantedHandles.has(r.productHandle));

  const normalized = rawProposals
    .map(normalizeProposal)
    .filter((r) => r.id && isPendingStatus(r.status) && matchesSelectedProduct(r));

  if (runTaskIds.size > 0) {
    const taskMatched = normalized.filter((r) => runTaskIds.has(String(r.taskId ?? "")));
    if (taskMatched.length > 0) return taskMatched;
  }
  return normalized;
}

test("matches proposals by numeric product ID and GraphQL GID", () => {
  const selected = [
    { id: "gid://shopify/Product/1001", handle: "blue-lagoon" },
    { id: "1002", handle: "spiced-cider" },
  ];
  const raw = [
    { id: "p1", product_id: "1001", approval_status: "pending", task_id: "t1" },
    { id: "p2", product_gid: "gid://shopify/Product/1002", status: "Proposed", task_id: "t2" },
  ];
  const matched = filterPendingProposals(raw, selected, new Set(["t1", "t2"]));
  assert.deepEqual(matched.map((m) => m.id), ["p1", "p2"]);
});

test("matches proposals by handle when product_id is absent", () => {
  const selected = [{ id: "gid://shopify/Product/2001", handle: "virgin-mojito" }];
  const raw = [{ id: "p3", handle: "Virgin-Mojito", status: "pending" }];
  const matched = filterPendingProposals(raw, selected);
  assert.deepEqual(matched.map((m) => m.id), ["p3"]);
});

test("falls back to matching selected product when runTaskIds does not match proposal task_id", () => {
  const selected = [{ id: "gid://shopify/Product/3001", handle: "tropical-sunrise" }];
  const raw = [
    { id: "p4", product_id: "3001", status: "pending", metadata: { task_id: "older-task" } },
  ];
  const matched = filterPendingProposals(raw, selected, new Set(["new-task"]));
  assert.deepEqual(matched.map((m) => m.id), ["p4"]);
});

test("rejects missing status, unknown status, and already-applied proposals", () => {
  const selected = [{ id: "gid://shopify/Product/4001", handle: "berry-hibiscus" }];
  const raw = [
    { id: "p-missing", product_id: "4001" },
    { id: "p-unknown", product_id: "4001", status: "archived" },
    { id: "p-applied", product_id: "4001", status: "applied" },
    { id: "p-valid", product_id: "4001", status: "pending" },
  ];
  const matched = filterPendingProposals(raw, selected);
  assert.deepEqual(matched.map((m) => m.id), ["p-valid"]);
});

test("returns empty array when no pending proposal genuinely exists", () => {
  const selected = [{ id: "gid://shopify/Product/5001", handle: "watermelon-mint" }];
  const raw = [{ id: "p-other", product_id: "9999", status: "pending" }];
  const matched = filterPendingProposals(raw, selected);
  assert.equal(matched.length, 0);
});
