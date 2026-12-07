import test from "node:test";
import assert from "node:assert/strict";
import {
  formatProductDisplayLabel,
  isSkuItemEligible,
  buildSkuProductGroups,
  filterSkuProductGroups,
  filterSkuItems,
  filterWeightItems,
  filterWeightProducts,
  getHeaderCheckboxState,
  toggleSelectAllEligible,
  syncSkuSelection,
} from "./skuSelectionHelpers.js";

const SAMPLE_ITEMS = [
  {
    variant_id: "v1",
    product_id: "p1",
    product_title: "Almond Milk",
    variant_title: "250ml",
    issue_type: "missing",
    before_sku: "",
    after_sku: "ALM-250",
    approval_status: "pending",
    verification_status: "pending",
  },
  {
    variant_id: "v2",
    product_id: "p2",
    product_title: "Rose Water",
    variant_title: "500ml",
    issue_type: "missing",
    before_sku: "",
    after_sku: "ROSE-500",
    approval_status: "pending",
    verification_status: "pending",
  },
  {
    variant_id: "v3",
    product_id: "p3",
    product_title: "Already Verified Item",
    variant_title: "Default Title",
    issue_type: "missing",
    before_sku: "VER-001",
    after_sku: "VER-001",
    approval_status: "approved",
    verification_status: "verified",
  },
  {
    variant_id: "v4",
    product_id: "p4",
    product_title: "Pending Readback Item",
    variant_title: "Default Title",
    issue_type: "duplicate",
    before_sku: "DUP-1",
    after_sku: "UNIQ-4",
    approval_status: "approved",
    verification_status: "verification_pending",
  },
];

test("header select-all selects and deselects only eligible rows", () => {
  assert.equal(isSkuItemEligible(SAMPLE_ITEMS[0]), true);
  assert.equal(isSkuItemEligible(SAMPLE_ITEMS[2]), false); // verified excluded
  assert.equal(isSkuItemEligible(SAMPLE_ITEMS[3]), false); // verification_pending excluded

  const selectedAll = toggleSelectAllEligible(SAMPLE_ITEMS, {});
  assert.deepEqual(selectedAll, { v1: true, v2: true });
  assert.equal(selectedAll.v3, undefined);
  assert.equal(selectedAll.v4, undefined);

  const headerAfterAll = getHeaderCheckboxState(SAMPLE_ITEMS, selectedAll);
  assert.equal(headerAfterAll.checked, true);
  assert.equal(headerAfterAll.eligibleCount, 2);
  assert.equal(headerAfterAll.selectedCount, 2);

  // Clicking again deselects all eligible rows
  const deselectedAll = toggleSelectAllEligible(SAMPLE_ITEMS, selectedAll);
  assert.deepEqual(deselectedAll, {});
  assert.equal(getHeaderCheckboxState(SAMPLE_ITEMS, deselectedAll).checked, false);
});

test("indeterminate selection state when only some eligible rows are selected", () => {
  const partialSelection = { v1: true };
  const state = getHeaderCheckboxState(SAMPLE_ITEMS, partialSelection);
  assert.equal(state.checked, "indeterminate");
  assert.equal(state.selectedCount, 1);
  assert.equal(state.eligibleCount, 2);

  // Clicking header when indeterminate selects all remaining eligible rows
  const allSelected = toggleSelectAllEligible(SAMPLE_ITEMS, partialSelection);
  assert.deepEqual(allSelected, { v1: true, v2: true });
});

test("resolved verified variants disappear from missing/all issues and appear in verified filter", () => {
  const activeAll = filterSkuItems(SAMPLE_ITEMS, { filter: "all", query: "" });
  assert.deepEqual(
    activeAll.map((i) => i.variant_id),
    ["v1", "v2", "v4"]
  );

  const missingOnly = filterSkuItems(SAMPLE_ITEMS, { filter: "missing", query: "" });
  assert.deepEqual(
    missingOnly.map((i) => i.variant_id),
    ["v1", "v2"]
  );

  const verifiedOnly = filterSkuItems(SAMPLE_ITEMS, { filter: "verified", query: "" });
  assert.deepEqual(
    verifiedOnly.map((i) => i.variant_id),
    ["v3"]
  );
});

test("empty state condition when all issues are verified and selection sync drops verified rows", () => {
  const allResolved = SAMPLE_ITEMS.slice(0, 3).map((it) => ({
    ...it,
    approval_status: "approved",
    verification_status: "verified",
  }));

  assert.deepEqual(filterSkuItems(allResolved, { filter: "all" }), []);
  assert.deepEqual(filterSkuItems(allResolved, { filter: "missing" }), []);
  assert.equal(filterSkuItems(allResolved, { filter: "verified" }).length, 3);

  const synced = syncSkuSelection(allResolved, { v1: true, v2: true });
  assert.deepEqual(synced, {});
});

test("all_variants filter displays all 87 valid variants when there are 0 SKU issues and never marks valid_unmodified as verified", () => {
  const valid87 = Array.from({ length: 87 }, (_, i) => ({
    variant_id: `v_${i + 1}`,
    product_id: `p_${i + 1}`,
    product_title: `Store Product ${i + 1}`,
    variant_title: "Default Title",
    barcode: `BAR-${i + 1}`,
    inventory_quantity: 10,
    issue_type: null,
    before_sku: `SKU-${i + 1}`,
    after_sku: `SKU-${i + 1}`,
    approval_status: "not_needed",
    verification_status: "valid_unmodified",
  }));
  const job = { items: [], all_variants: valid87 };

  const allView = filterSkuItems(job, { filter: "all_variants", query: "" });
  assert.equal(allView.length, 87);
  assert.equal(filterSkuItems(job, { filter: "verified", query: "" }).length, 0);
  assert.equal(filterSkuItems(job, { filter: "missing", query: "" }).length, 0);
  assert.equal(filterSkuItems(job, { filter: "all_variants", query: "SKU-87" }).length, 1);
});

test("weight zero filter and missing filter stay strictly separated", () => {
  const weights = [
    { variant_id: "w1", product_title: "Milk", variant_title: "250ml", issue_type: "zero", verification_status: "not_applicable" },
    { variant_id: "w2", product_title: "Tea", variant_title: "100g", issue_type: "missing", verification_status: "not_applicable" },
    { variant_id: "w3", product_title: "Honey", variant_title: "500g", issue_type: "valid", verification_status: "valid_unmodified" },
  ];
  assert.deepEqual(
    filterWeightItems({ all_variants: weights }, { filter: "zero" }).map((w) => w.variant_id),
    ["w1"]
  );
  assert.deepEqual(
    filterWeightItems({ all_variants: weights }, { filter: "missing" }).map((w) => w.variant_id),
    ["w2"]
  );
  assert.equal(filterWeightItems({ all_variants: weights }, { filter: "all_variants" }).length, 3);
});

test("formatProductDisplayLabel hides Default Title and never exposes Shopify GIDs", () => {
  assert.equal(formatProductDisplayLabel("Almond Milk", "Default Title"), "Almond Milk");
  assert.equal(formatProductDisplayLabel("Classic Coca Cola Soda (Default Title)", "Default Title"), "Classic Coca Cola Soda");
  assert.equal(formatProductDisplayLabel("Mango Fruit Juice (Default Title)", ""), "Mango Fruit Juice");
  assert.equal(formatProductDisplayLabel("BodyArmor SuperDrink Fruit Punch 473ml (Default Title)"), "BodyArmor SuperDrink Fruit Punch 473ml");
  assert.equal(formatProductDisplayLabel("Almond Milk", "250ml"), "Almond Milk — 250ml");
  assert.equal(formatProductDisplayLabel("Almond Milk", "").includes("gid://"), false);
});

test("product grouping preserves multi-variant references and filters across all 8 categories", () => {
  const job = {
    all_variants: [
      { product_id: "p1", product_title: "Multi Tea", variant_id: "v1a", variant_title: "100g", issue_type: "missing", before_sku: "", after_sku: "TEA-1", approval_status: "pending", verification_status: "pending", inventory_quantity: 10 },
      { product_id: "p1", product_title: "Multi Tea", variant_id: "v1b", variant_title: "250g", issue_type: null, before_sku: "TEA-250", after_sku: "TEA-250", approval_status: "not_needed", verification_status: "valid_unmodified", inventory_quantity: 15 },
      { product_id: "p2", product_title: "Honey Jar", variant_id: "v2", variant_title: "Default Title", issue_type: "invalid", before_sku: "BAD SKU!", after_sku: "HON-2", approval_status: "pending", verification_status: "pending" },
      { product_id: "p3", product_title: "Oat Milk", variant_id: "v3", variant_title: "Default Title", issue_type: null, before_sku: "OAT-1", after_sku: "OAT-1", approval_status: "not_needed", verification_status: "valid_unmodified" },
      { product_id: "p4", product_title: "Verified Juice", variant_id: "v4", variant_title: "Default Title", issue_type: "missing", before_sku: "JUI-4", after_sku: "JUI-4", approval_status: "approved", verification_status: "verified" },
      { product_id: "p5", product_title: "Pending Milk", variant_id: "v5", variant_title: "Default Title", issue_type: "missing", before_sku: "", after_sku: "MLK-5", approval_status: "approved", verification_status: "verification_pending" },
      { product_id: "p6", product_title: "Failed Bar", variant_id: "v6", variant_title: "Default Title", issue_type: "duplicate", duplicate_group: "dup-1", before_sku: "DUP-1", after_sku: "BAR-6", approval_status: "failed", verification_status: "failed" },
    ],
  };

  const groups = buildSkuProductGroups(job);
  assert.equal(groups.length, 6);
  const multi = groups.find((g) => g.product_id === "p1");
  assert.equal(multi.variant_count, 2);
  assert.equal(multi.total_inventory, 25);

  assert.equal(filterSkuProductGroups(groups, { filter: "all_products" }).length, 6);
  assert.equal(filterSkuProductGroups(groups, { filter: "missing" }).map((g) => g.product_id).join(","), "p1,p5");
  assert.equal(filterSkuProductGroups(groups, { filter: "invalid" }).map((g) => g.product_id).join(","), "p2");
  assert.equal(filterSkuProductGroups(groups, { filter: "valid" }).map((g) => g.product_id).join(","), "p3");
  assert.equal(filterSkuProductGroups(groups, { filter: "verified" }).map((g) => g.product_id).join(","), "p4");
  assert.equal(filterSkuProductGroups(groups, { filter: "verification_pending" }).map((g) => g.product_id).join(","), "p5");
  assert.equal(filterSkuProductGroups(groups, { filter: "duplicate" }).map((g) => g.product_id).join(","), "p6");
  assert.equal(filterSkuProductGroups(groups, { filter: "failed" }).map((g) => g.product_id).join(","), "p6");
  assert.equal(filterSkuProductGroups(groups, { filter: "all_products", query: "OAT-1" }).length, 1);
});

test("filterWeightProducts counts multi-variant products once and separates zero, missing, invalid, and valid weights", () => {
  const job = {
    all_variants: [
      { product_id: "p1", product_title: "Multi Zero Soda", variant_id: "v1a", issue_type: "zero", before_weight: { value: 0, unit: "GRAMS" }, verification_status: "not_applicable" },
      { product_id: "p1", product_title: "Multi Zero Soda", variant_id: "v1b", issue_type: "zero", before_weight: { value: 0, unit: "GRAMS" }, verification_status: "not_applicable" },
      { product_id: "p2", product_title: "Missing Weight Juice", variant_id: "v2", issue_type: "missing", before_weight: null, verification_status: "not_applicable" },
      { product_id: "p3", product_title: "Negative Weight Tea", variant_id: "v3", issue_type: "negative", before_weight: { value: -5, unit: "GRAMS" }, verification_status: "not_applicable" },
      { product_id: "p4", product_title: "Valid Weight Coffee", variant_id: "v4", issue_type: "valid", before_weight: { value: 250, unit: "GRAMS" }, verification_status: "valid_unmodified" },
    ],
  };
  const all = filterWeightProducts(job, { filter: "all_products" });
  assert.equal(all.length, 4);
  assert.equal(filterWeightProducts(job, { filter: "zero" }).map((p) => p.product_id).join(","), "p1");
  assert.equal(filterWeightProducts(job, { filter: "missing" }).map((p) => p.product_id).join(","), "p2");
  assert.equal(filterWeightProducts(job, { filter: "invalid" }).map((p) => p.product_id).join(","), "p3");
  assert.equal(filterWeightProducts(job, { filter: "valid" }).map((p) => p.product_id).join(","), "p4");
});
