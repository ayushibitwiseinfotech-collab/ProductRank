import test from "node:test";
import assert from "node:assert/strict";
import { applyCollectionProductProposals, mapWithConcurrency } from "../collectionApplyBatch.js";

test("reconciles timed-out proposal via read-only verify without repeating mutation", async () => {
  let approveCalls = 0;
  let verifyCalls = 0;

  const chosen = [
    { proposalId: "p1", productId: "gid://shopify/Product/1", product: "San Pellegrino", taskId: null },
  ];
  const rows = [
    { id: "p1:seo_title:0", proposalId: "p1", field: "seo_title", before: "", after: "New Title" },
  ];

  const summary = await applyCollectionProductProposals({
    chosen,
    rows,
    confirmTask: async () => {
      throw new Error("Should not call confirmTask");
    },
    approveProposal: async () => {
      approveCalls += 1;
      await new Promise((r) => setTimeout(r, 80));
      return { verified: true };
    },
    getProposal: async () => ({
      proposal: {
        proposal_id: "p1",
        approval_status: "update_started",
        lifecycle_status: "mutation_in_progress",
      },
    }),
    verifyProposal: async () => {
      verifyCalls += 1;
      return {
        verified: true,
        lifecycle_status: "verified",
        product: { id: "gid://shopify/Product/1", seo: { title: "New Title" } },
      };
    },
    findLive: () => ({ id: "gid://shopify/Product/1", title: "San Pellegrino" }),
    requestTimeoutMs: 20,
    concurrency: 2,
  });

  assert.equal(approveCalls, 1);
  assert.equal(verifyCalls, 1);
  assert.equal(summary.appliedProductsCount, 1);
  assert.equal(summary.failedProductsCount, 0);
  assert.equal(summary.results[0].outcome, "verified");
});

test("deduplicates 8 proposals across 5 products and reports accurate partial counts", async () => {
  const products = [
    { id: "gid://shopify/Product/1", title: "San Pellegrino" },
    { id: "gid://shopify/Product/2", title: "Crystal Alpine" },
    { id: "gid://shopify/Product/3", title: "Perrier" },
    { id: "gid://shopify/Product/4", title: "Topo Chico" },
    { id: "gid://shopify/Product/5", title: "Essentia" },
  ];

  // 8 proposals across 5 unique products (products 1, 2, 3 each have 2 proposals)
  const chosen = [
    { proposalId: "p1a", productId: products[0].id, product: products[0].title, taskId: "t1" },
    { proposalId: "p1b", productId: products[0].id, product: products[0].title, taskId: "t1" },
    { proposalId: "p2a", productId: products[1].id, product: products[1].title, taskId: "t2" },
    { proposalId: "p2b", productId: products[1].id, product: products[1].title, taskId: "t2" },
    { proposalId: "p3a", productId: products[2].id, product: products[2].title, taskId: "t3" },
    { proposalId: "p3b", productId: products[2].id, product: products[2].title, taskId: "t3" },
    { proposalId: "p4", productId: products[3].id, product: products[3].title, taskId: "t4" },
    { proposalId: "p5", productId: products[4].id, product: products[4].title, taskId: "t5" },
  ];

  const rows = chosen.map((c) => ({
    id: `${c.proposalId}:seo_title:0`,
    proposalId: c.proposalId,
    field: "seo_title",
    before: "",
    after: "Updated",
  }));

  const sentProposalIdsByTask = {};
  const summary = await applyCollectionProductProposals({
    chosen,
    rows,
    confirmTask: async (taskId, approved, proposalId, proposalIds) => {
      assert.equal(approved, true);
      assert.equal(proposalId, null);
      assert.ok(Array.isArray(proposalIds));
      sentProposalIdsByTask[taskId] = [...proposalIds].sort();

      if (taskId === "t1") {
        assert.deepEqual([...proposalIds].sort(), ["p1a", "p1b"]);

        return {
          result: {
            bulk_approval_result: {
              approved: [],
              failed: [
                { proposal_id: "p1a", error: "Rejected by Shopify" },
                { proposal_id: "p1b", error: "Rejected by Shopify" },
              ],
              skipped: [],
            },
          },
        };
      }

      if (taskId === "t2") {
        assert.deepEqual([...proposalIds].sort(), ["p2a", "p2b"]);
        throw new Error("TIMEOUT");
      }

      return {
        result: {
          bulk_approval_result: {
            approved: proposalIds.map((id) => ({
              proposal_id: id,
              status: "approved",
              verified: true,
            })),
            failed: [],
            skipped: [],
          },
        },
      };
    },
    getProposal: async () => ({
      proposal: { approval_status: "approving", lifecycle_status: "approved" },
    }),
    verifyProposal: async () => ({}),
    findLive: (p) => products.find((x) => x.id === p.productId) || null,
    requestTimeoutMs: 500,
    reconcilePollIntervalMs: 5,
    reconcileMaxWaitMs: 100,
    concurrency: 2,
  });

  assert.deepEqual(sentProposalIdsByTask.t3, ["p3a", "p3b"]);
  assert.deepEqual(sentProposalIdsByTask.t4, ["p4"]);
  assert.deepEqual(sentProposalIdsByTask.t5, ["p5"]);
  assert.equal(summary.totalProposals, 8);
  assert.equal(summary.totalProducts, 5);
  assert.equal(summary.appliedProductsCount, 3); // Perrier, Topo Chico, Essentia
  assert.equal(summary.pendingProductsCount, 1); // Crystal Alpine (still approving -> pending, not failed)
  assert.equal(summary.failedProductsCount, 1);  // San Pellegrino (once, not duplicated!)
  assert.equal(summary.failedProducts.length, 1);
  assert.match(summary.failedProducts[0], /^San Pellegrino:/);
});

test("verification pending never becomes failed when read-only verify is temporarily unavailable", async () => {
  let approveCalls = 0;

  const summary = await applyCollectionProductProposals({
    chosen: [
      { proposalId: "p_pend", productId: "gid://shopify/Product/99", product: "Sparkling Water", taskId: null },
    ],
    rows: [
      { id: "p_pend:seo_title:0", proposalId: "p_pend", field: "seo_title", before: "", after: "New" },
    ],
    confirmTask: async () => {
      throw new Error("Should not be called");
    },
    approveProposal: async () => {
      approveCalls += 1;
      throw new Error("TIMEOUT");
    },
    getProposal: async () => ({
      proposal: {
        proposal_id: "p_pend",
        approval_status: "verification_required",
        lifecycle_status: "verification_required",
      },
    }),
    verifyProposal: async () => {
      throw new Error("Temporary 503");
    },
    findLive: () => ({ id: "gid://shopify/Product/99", title: "Sparkling Water" }),
    requestTimeoutMs: 50,
    reconcilePollIntervalMs: 5,
    reconcileMaxWaitMs: 100,
    concurrency: 2,
  });

  assert.equal(approveCalls, 1);
  assert.equal(summary.pendingProductsCount, 1);
  assert.equal(summary.failedProductsCount, 0);
  assert.equal(summary.appliedProductsCount, 0);
  assert.equal(summary.results[0].outcome, "pending");
  assert.notEqual(summary.results[0].outcome, "failed");
});

test("mapWithConcurrency enforces concurrency limit, preserves order, and handles empty input", async () => {
  assert.deepEqual(await mapWithConcurrency([], 3, async () => 1), []);

  let active = 0;
  let maxActive = 0;
  const items = ["a", "b", "c", "d", "e", "f"];
  const results = await mapWithConcurrency(items, 2, async (item, index) => {
    active += 1;
    maxActive = Math.max(maxActive, active);
    await new Promise((r) => setTimeout(r, 15));
    active -= 1;
    return `${index}:${item}`;
  });

  assert.equal(maxActive <= 2, true);
  assert.equal(maxActive, 2);
  assert.deepEqual(results, ["0:a", "1:b", "2:c", "3:d", "4:e", "5:f"]);
});
