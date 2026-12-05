import test from "node:test";
import assert from "node:assert/strict";
import {
  getProposalFieldLabel,
  normalizeProposalFields,
  normalizeProposalSections,
} from "../proposalFormatters.js";

test("getProposalFieldLabel formats Product Price and Product Image Alt Text", () => {
  assert.equal(getProposalFieldLabel("price"), "Product Price");
  assert.equal(getProposalFieldLabel("image_alt_text"), "Product Image Alt Text");
});

test("normalizeProposalSections preserves Price and Image Alt Text with imageItems", () => {
  const proposal = {
    current_values: {
      title: "Tropical Fruit Juice",
      price: "250.00 INR",
    },
    proposed_updates: {
      seo: { title: "Tropical Fruit Juice 500ml", description: "Fresh tropical juice." },
      image_alt_text: [
        {
          media_id: "gid://shopify/MediaImage/1",
          image_url: "https://cdn.shopify.com/img1.jpg",
          before_alt: "",
          after_alt: "Tropical Fruit Juice bottle",
        },
      ],
    },
    field_assessments: [
      {
        key: "seo_title",
        label: "SEO Title",
        is_editable: true,
        field_status: "needs_improvement",
        before: "Old SEO",
        after: "Tropical Fruit Juice 500ml",
        reason: "Clearer SEO title",
      },
      {
        key: "price",
        label: "Product Price",
        is_editable: false,
        field_status: "no_change_required",
        before: "250.00 INR",
        after: "250.00 INR",
        reason: "No changes recommended.",
      },
      {
        key: "image_alt_text",
        label: "Product Image Alt Text",
        is_editable: true,
        field_status: "needs_improvement",
        before: "No existing value in Shopify",
        after: "Tropical Fruit Juice bottle",
        image_items: [
          {
            media_id: "gid://shopify/MediaImage/1",
            image_url: "https://cdn.shopify.com/img1.jpg",
            before_alt: "",
            after_alt: "Tropical Fruit Juice bottle",
          },
        ],
        reason: "Descriptive alt text",
      },
    ],
  };

  const sections = normalizeProposalSections(proposal);
  const price = sections.find((s) => s.key === "price");
  const alt = sections.find((s) => s.key === "image_alt_text");

  assert.equal(price.before, "250.00 INR");
  assert.equal(price.after, "250.00 INR");
  assert.equal(alt.imageItems.length, 1);
  assert.equal(alt.imageItems[0].image_url, "https://cdn.shopify.com/img1.jpg");

  const modalFields = normalizeProposalFields({
    current_values: { price: "500ml: 250.00 INR | 1L: 450.00 INR" },
    proposed_updates: {
      price: [{ title: "500ml", after_price: "299.00 INR" }, { title: "1L", after_price: "499.00 INR" }],
      image_alt_text: proposal.proposed_updates.image_alt_text,
    },
  });
  const modalPrice = modalFields.find((f) => f.key === "price");
  const modalAlt = modalFields.find((f) => f.key === "image_alt_text");
  assert.ok(modalPrice.after.includes("299.00 INR"));
  assert.equal(modalAlt.imageItems.length, 1);
});
