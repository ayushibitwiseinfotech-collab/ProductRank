import { useState } from "react";
import PropTypes from "prop-types";
import { Modal, BlockStack, InlineStack, Box, Badge, Button, Text, Banner, Divider } from "@shopify/polaris";

const asText = (v) => {
  if (Array.isArray(v)) return v.length ? v.join(", ") : "(empty)";
  if (v === null || v === undefined || v === "") return "(empty)";
  const t = String(v).replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
  return t || "(empty)";
};

const toneFor = (s) =>
  s === "Verified" ? "success"
    : s === "Failed" ? "critical"
    : s === "Verification required" ? "warning"
    : s === "Proposed" || s === "Selected for approval" ? "info"
    : undefined;

function RowView({ label, before, after, status }) {
  const cell = { flex: 1, minWidth: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontSize: 13 };
  return (
    <Box padding="200" borderRadius="200" background="bg-surface-secondary">
      <BlockStack gap="100">
        <InlineStack align="space-between" blockAlign="center">
          <Text as="span" variant="bodySm" fontWeight="semibold">{label}</Text>
          <Badge tone={toneFor(status)}>{status}</Badge>
        </InlineStack>
        <div style={{ display: "flex", gap: 12 }}>
          <div style={cell}><Text as="p" variant="bodyXs" tone="subdued">Before</Text>{asText(before)}</div>
          <div style={cell}><Text as="p" variant="bodyXs" tone="subdued">After</Text>{asText(after)}</div>
        </div>
      </BlockStack>
    </Box>
  );
}

export default function ComparisonPopup({
  collections = [],
  collectionAudits = {},
  products = [],
  productComparisons = {},
  collectionLabels = {},
  productLabels = {},
}) {
  const [open, setOpen] = useState(false);

  return (
    <>
      <InlineStack align="end">
        <Button onClick={() => setOpen(true)} disabled={!collections.length}>
          View Before &amp; After in popup
        </Button>
      </InlineStack>
      <Modal open={open} onClose={() => setOpen(false)} title="Before & After comparison" size="large">
        <Modal.Section>
          <BlockStack gap="500">
            {collections.map((col) => {
              const audit = collectionAudits[col.id] || null;
              const orig = audit?.original_values || {
                title: col.title || "",
                descriptionHtml: col.description || "",
                seo_title: col.seo?.title || "",
                seo_description: col.seo?.description || "",
                handle: col.handle || "",
              };
              const proposed = audit?.proposed_values || {};
              const verified = audit?.verified_values || {};
              const failedFields = new Set(audit?.failed_fields || []);
              const changed = audit?.changed_fields || [];

              const colRows = Object.keys(collectionLabels).map((key) => {
                const before = orig[key] ?? "";
                const hasProposal = key in proposed;
                const hasVerified = key in verified && audit?.shopify_mutation_status === "applied";
                const after = hasVerified ? verified[key] : hasProposal ? proposed[key] : before;
                let status = "Not modified";
                if (failedFields.has(key)) status = "Failed";
                else if (audit?.verification_status === "verified" && changed.includes(key)) status = "Verified";
                else if (audit?.verification_status === "verification_required" && changed.includes(key)) status = "Verification required";
                else if (hasProposal) status = "Proposed";
                return { key, label: collectionLabels[key], before, after, status };
              });

              const colProds = products.filter((p) => (p.collectionIds || []).includes(col.id));

              return (
                <BlockStack gap="300" key={col.id}>
                  <Text as="h3" variant="headingMd">Collection: {col.title}</Text>
                  {audit?.error ? (
                    <Banner tone="critical"><Text as="p" variant="bodyXs">{String(audit.error)}</Text></Banner>
                  ) : null}
                  {colRows.map((r) => (
                    <RowView key={r.key} label={r.label} before={r.before} after={r.after} status={r.status} />
                  ))}

                  <Divider />
                  <Text as="h4" variant="headingSm">Products in this collection</Text>
                  {colProds.length === 0 ? (
                    <Text as="p" variant="bodyXs" tone="subdued">No loaded products.</Text>
                  ) : (
                    colProds.map((p) => {
                      const comp = productComparisons[p.id] || null;
                      const overall = comp?.failed ? "Failed" : comp?.verified ? "Applied & verified" : comp?.proposed ? "Proposed" : "Unchanged";
                      const rows = Object.keys(productLabels)
                        .map((k) => {
                          const st = comp?.fields?.[k];
                          return st ? { key: k, label: productLabels[k], before: st.before, after: st.after, status: st.status } : null;
                        })
                        .filter(Boolean);
                      return (
                        <Box key={p.id} padding="300" borderRadius="200" borderWidth="025" borderColor="border">
                          <BlockStack gap="200">
                            <InlineStack align="space-between" blockAlign="center">
                              <Text as="span" variant="bodySm" fontWeight="semibold">{p.title}</Text>
                              <Badge tone={toneFor(overall === "Applied & verified" ? "Verified" : overall)}>{overall}</Badge>
                            </InlineStack>
                            {rows.length === 0 ? (
                              <Text as="p" variant="bodyXs" tone="subdued">No field changes recorded.</Text>
                            ) : (
                              rows.map((r) => (
                                <RowView key={r.key} label={r.label} before={r.before} after={r.after} status={r.status} />
                              ))
                            )}
                          </BlockStack>
                        </Box>
                      );
                    })
                  )}
                </BlockStack>
              );
            })}
          </BlockStack>
        </Modal.Section>
      </Modal>
    </>
  );
}

const cellValueType = PropTypes.oneOfType([
  PropTypes.string,
  PropTypes.number,
  PropTypes.arrayOf(PropTypes.string),
]);

const comparisonRowShape = PropTypes.shape({
  key: PropTypes.string,
  label: PropTypes.string,
  before: cellValueType,
  after: cellValueType,
  status: PropTypes.string,
});

RowView.propTypes = {
  label: PropTypes.string.isRequired,
  before: cellValueType,
  after: cellValueType,
  status: PropTypes.string.isRequired,
};

ComparisonPopup.propTypes = {
  collections: PropTypes.arrayOf(
    PropTypes.shape({
      id: PropTypes.string,
      title: PropTypes.string,
    }),
  ),
  collectionAudits: PropTypes.objectOf(
    PropTypes.shape({
      rows: PropTypes.arrayOf(comparisonRowShape),
    }),
  ),
  products: PropTypes.arrayOf(
    PropTypes.shape({
      id: PropTypes.string,
      title: PropTypes.string,
    }),
  ),
  productComparisons: PropTypes.objectOf(
    PropTypes.shape({
      rows: PropTypes.arrayOf(comparisonRowShape),
    }),
  ),
  collectionLabels: PropTypes.objectOf(PropTypes.string),
  productLabels: PropTypes.objectOf(PropTypes.string),
};
