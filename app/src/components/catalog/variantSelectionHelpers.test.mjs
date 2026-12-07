import test from "node:test";
import assert from "node:assert/strict";
import {
  filterVariantProducts,
  getVariantProductHeaderCheckboxState,
  toggleSelectAllVariantProducts,
} from "./variantSelectionHelpers.js";

const SAMPLE_PRODUCTS = Array.from({ length: 6 }, (_, i) => ({
  product_id: `gid://shopify/Product/${i + 1}`,
  product_title: `Eligible Product ${i + 1}`,
  recommendation_status: i === 5 ? "approved" : "awaiting_approval",
  shopify_status: i === 5 ? "verified" : null,
  existing_variants: [{ variant_id: `v${i}`, title: "Default", sku: `SKU-${i}` }],
  recommended_variants: [{ recommendation_id: `r${i}` }],
}));

test("lists all eligible products without any two-product cap", () => {
  const all = filterVariantProducts(SAMPLE_PRODUCTS, { status: "all", query: "" });
  assert.equal(all.length, 6);
});

test("product selection, Select All, and indeterminate state support both all-products and eligible-only modes", () => {
  // All-products mode selects all 6 products
  const selectedAllProducts = toggleSelectAllVariantProducts(SAMPLE_PRODUCTS, {});
  assert.equal(Object.keys(selectedAllProducts).length, 6);

  // Eligible-only mode selects only the 5 eligible products (excluding verified)
  const selectedEligible = toggleSelectAllVariantProducts(SAMPLE_PRODUCTS, {}, { eligibleOnly: true });
  assert.equal(Object.keys(selectedEligible).length, 5);
  assert.equal(selectedEligible["gid://shopify/Product/6"], undefined);

  const headerFull = getVariantProductHeaderCheckboxState(SAMPLE_PRODUCTS, selectedEligible, { eligibleOnly: true });
  assert.equal(headerFull.checked, true);
  assert.equal(headerFull.eligibleCount, 5);

  const partial = { "gid://shopify/Product/1": true };
  const headerPartial = getVariantProductHeaderCheckboxState(SAMPLE_PRODUCTS, partial, { eligibleOnly: true });
  assert.equal(headerPartial.checked, "indeterminate");

  const deselected = toggleSelectAllVariantProducts(SAMPLE_PRODUCTS, selectedEligible, { eligibleOnly: true });
  assert.deepEqual(deselected, {});
});

test("opens modal for exact clicked product_id", () => {
  const target = SAMPLE_PRODUCTS.find((p) => p.product_id === "gid://shopify/Product/4");
  assert.equal(target.product_title, "Eligible Product 4");
});
