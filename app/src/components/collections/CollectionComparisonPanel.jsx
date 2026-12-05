/* eslint-disable react/prop-types */
import ComparisonPopup from "./ComparisonPopup";
import { useMemo, useState } from "react";
import {
  Badge,
  Banner,
  BlockStack,
  Box,
  Button,
  Card,
  Checkbox,
  Collapsible,
  Divider,
  InlineGrid,
  InlineStack,
  Tabs,
  Text,
  Thumbnail,
} from "@shopify/polaris";
import {
  ChevronDownIcon,
  ChevronUpIcon,
  ImageIcon,
  ReplayIcon,
} from "@shopify/polaris-icons";

const COLLECTION_FIELD_LABELS = {
  title: "Collection title",
  descriptionHtml: "Collection description",
  seo_title: "SEO title",
  seo_description: "Meta description",
  handle: "Handle",
};

const PRODUCT_FIELD_LABELS = {
  title: "Product title",
  seo_title: "SEO title",
  seo_description: "Meta description",
  descriptionHtml: "Description",
  alt: "Image alt text",
  tags: "Tags",
};

function statusTone(status) {
  switch (status) {
    case "Verified":
    case "Applied":
      return "success";
    case "Proposed":
    case "Approved":
    case "Selected for approval":
      return "info";
    case "Verification required":
    case "Needs attention":
      return "attention";
    case "Failed":
      return "critical";
    default:
      return undefined;
  }
}

function stripHtml(html = "") {
  return String(html || "").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
}

function ExpandableText({ text, emptyLabel = "Missing" }) {
  const [open, setOpen] = useState(false);
  const clean = stripHtml(text);
  if (!clean) {
    return (
      <Text as="span" variant="bodySm" tone="subdued">
        {emptyLabel}
      </Text>
    );
  }
  const isLong = clean.length > 140;
  return (
    <BlockStack gap="100">
      <Text as="span" variant="bodySm">
        {open || !isLong ? clean : `${clean.slice(0, 140)}…`}
      </Text>
      {isLong && (
        <div>
          <Button variant="plain" size="micro" onClick={() => setOpen((v) => !v)}>
            {open ? "Show less" : "Show more"}
          </Button>
        </div>
      )}
    </BlockStack>
  );
}

function TagsDiffView({ beforeTags = [], afterTags = [] }) {
  const beforeSet = new Set(beforeTags.map((t) => String(t).trim()).filter(Boolean));
  const afterSet = new Set(afterTags.map((t) => String(t).trim()).filter(Boolean));
  const added = [...afterSet].filter((t) => !beforeSet.has(t));
  const removed = [...beforeSet].filter((t) => !afterSet.has(t));

  return (
    <BlockStack gap="100">
      <Text as="span" variant="bodySm">
        {afterTags.length ? afterTags.join(", ") : "Missing"}
      </Text>
      {(added.length > 0 || removed.length > 0) && (
        <InlineStack gap="150" wrap>
          {added.length > 0 && (
            <Badge tone="success">{`Added: ${added.join(", ")}`}</Badge>
          )}
          {removed.length > 0 && (
            <Badge tone="critical">{`Removed: ${removed.join(", ")}`}</Badge>
          )}
        </InlineStack>
      )}
    </BlockStack>
  );
}

function matchesFilter(status, filterMode) {
  if (filterMode === "all") return true;
  if (filterMode === "changed") {
    return ["Proposed", "Selected for approval", "Approved", "Applied", "Verified", "Verification required"].includes(status);
  }
  if (filterMode === "unchanged") {
    return status === "Unchanged" || status === "Not modified";
  }
  if (filterMode === "failed") {
    return status === "Failed";
  }
  return true;
}

const tableStyle = {
  width: "100%",
  borderCollapse: "collapse",
  tableLayout: "fixed",
};

const thStyle = {
  textAlign: "left",
  padding: "8px 12px",
  fontSize: "12px",
  fontWeight: 600,
  color: "#616161",
  background: "#f6f6f7",
  borderBottom: "1px solid #e1e3e5",
};

const tdStyle = {
  padding: "10px 12px",
  verticalAlign: "top",
  borderTop: "1px solid #e1e3e5",
  fontSize: "13px",
};

export function CollectionComparisonPanel({
  selectedCollectionObjects = [],
  collectionAudits = {},
  collectionApprovedFields = {},
  onToggleCollectionField,
  onApplyCollectionAudit,
  onUndoCollectionAudit,
  applyingCollectionId = null,
  undoingAuditId = null,
  products = [],
  productComparisons = {},
  collectionHistory = [],
  optimizationSummary = null,
}) {
  const [selectedTab, setSelectedTab] = useState(0);
  const [filterMode, setFilterMode] = useState("all");
  const [expandedProducts, setExpandedProducts] = useState({});

  const productsByCollectionId = useMemo(() => {
    const map = new Map();
    for (const p of products) {
      for (const cid of p.collectionIds || []) {
        let list = map.get(cid);
        if (!list) {
          list = [];
          map.set(cid, list);
        }
        list.push(p);
      }
    }
    return map;
  }, [products]);

  const toggleProduct = (key) =>
    setExpandedProducts((prev) => ({ ...prev, [key]: !prev[key] }));

  const expandAllProducts = () => {
    const next = {};
    for (const col of selectedCollectionObjects) {
      const colProds = productsByCollectionId.get(col.id) || [];
      for (const p of colProds) {
        next[`${col.id}:${p.id}`] = true;
      }
    }
    setExpandedProducts(next);
  };

  const collapseAllProducts = () => setExpandedProducts({});

  const tabs = [
    { id: "all", content: "All Before & After" },
    { id: "collection", content: "Collection Before & After" },
    { id: "products", content: "Product Before & After" },
    { id: "history", content: `Optimization History (${collectionHistory.length})` },
  ];

  const showCollectionSection = selectedTab === 0 || selectedTab === 1;
  const showProductSection = selectedTab === 0 || selectedTab === 2;
  const showHistorySection = selectedTab === 3;

  return (
    <Card padding="400">
      <BlockStack gap="400">
        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
          <BlockStack gap="050">
            <Text as="h2" variant="headingMd">
              Before & After Comparison & Verification
            </Text>
            <Text as="p" variant="bodyXs" tone="subdued">
              Original Shopify values are preserved alongside AI proposals and verified Shopify saves.
            </Text>
          </BlockStack>

          <InlineStack gap="200" wrap>
            <Button size="slim" onClick={expandAllProducts}>
              Expand all products
            </Button>
            <Button size="slim" onClick={collapseAllProducts}>
              Collapse all products
            </Button>
          </InlineStack>
        </InlineStack>

        <Tabs tabs={tabs} selected={selectedTab} onSelect={setSelectedTab} />

        {/* Viewing Filter Controls */}
        {!showHistorySection && (
          <InlineStack gap="200" wrap blockAlign="center">
            <Text as="span" variant="bodyXs" tone="subdued" fontWeight="semibold">
              Filter fields:
            </Text>
            {[
              { key: "all", label: "View all changes" },
              { key: "changed", label: "Changed fields only" },
              { key: "unchanged", label: "Unchanged fields" },
              { key: "failed", label: "Failed changes" },
            ].map((f) => (
              <Button
                key={f.key}
                size="micro"
                variant={filterMode === f.key ? "primary" : "secondary"}
                onClick={() => setFilterMode(f.key)}
              >
                {f.label}
              </Button>
            ))}
          </InlineStack>
        )}

        {/* Optimization Summary */}
        {optimizationSummary && (
          <Box padding="300" background="bg-surface-secondary" borderRadius="200">
            <BlockStack gap="200">
              <Text as="h3" variant="headingSm">
                Optimization Summary
              </Text>
              <InlineGrid columns={{ xs: 1, md: 2 }} gap="300">
                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" fontWeight="semibold">
                    Collection changes
                  </Text>
                  <InlineStack gap="150" wrap>
                    <Badge tone="info">{`Proposed: ${optimizationSummary.collection.proposed}`}</Badge>
                    <Badge tone="info">{`Selected for approval: ${optimizationSummary.collection.selectedForApproval ?? 0}`}</Badge>
                    <Badge tone="info">{`Approved: ${optimizationSummary.collection.approved}`}</Badge>
                    <Badge tone="success">{`Saved & verified: ${optimizationSummary.collection.saved}`}</Badge>
                    <Badge tone={optimizationSummary.collection.failed > 0 ? "critical" : undefined}>
                      {`Failed: ${optimizationSummary.collection.failed}`}
                    </Badge>
                  </InlineStack>
                </BlockStack>
                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" fontWeight="semibold">
                    Product changes
                  </Text>
                  <InlineStack gap="150" wrap>
                    <Badge>{`Analyzed: ${optimizationSummary.products.analyzed}`}</Badge>
                    <Badge tone="info">{`With changes: ${optimizationSummary.products.withChanges}`}</Badge>
                    <Badge tone="success">{`Updated & verified: ${optimizationSummary.products.updated}`}</Badge>
                    <Badge>{`Unchanged: ${optimizationSummary.products.unchanged}`}</Badge>
                    <Badge tone={optimizationSummary.products.failed > 0 ? "critical" : undefined}>
                      {`Failed: ${optimizationSummary.products.failed}`}
                    </Badge>
                  </InlineStack>
                </BlockStack>
              </InlineGrid>
            </BlockStack>
          </Box>
        )}

        {/* History Tab */}
        {showHistorySection ? (
          collectionHistory.length === 0 ? (
            <Banner tone="info">
              <Text as="p" variant="bodySm">
                No collection optimization history recorded yet for this store.
              </Text>
            </Banner>
          ) : (
            <BlockStack gap="300">
              {collectionHistory.map((rec) => {
                const isVerified = rec.verification_status === "verified";
                const isFailed = rec.shopify_mutation_status === "failed";
                const canUndo = rec.restoration_status === "available_to_undo";
                const isRestored = rec.restoration_status === "restored_and_verified";
                return (
                  <Box
                    key={rec.audit_id}
                    padding="300"
                    borderRadius="200"
                    borderWidth="025"
                    borderColor="border"
                  >
                    <BlockStack gap="200">
                      <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                        <BlockStack gap="050">
                          <Text as="h4" variant="headingSm">
                            {rec.collection_title || rec.collection_id}
                          </Text>
                          <Text as="p" variant="bodyXs" tone="subdued">
                            Operation: {rec.operation_id} • {String(rec.created_at || "").slice(0, 19).replace("T", " ")} UTC
                          </Text>
                        </BlockStack>
                        <InlineStack gap="150" blockAlign="center">
                          <Badge tone={isFailed ? "critical" : isVerified ? "success" : "info"}>
                            {isFailed
                              ? "Failed"
                              : isVerified
                              ? "Applied & verified"
                              : rec.approval_status === "pending"
                              ? "Proposed"
                              : rec.verification_status}
                          </Badge>
                          {canUndo && (
                            <Button
                              size="slim"
                              icon={ReplayIcon}
                              loading={undoingAuditId === rec.audit_id}
                              onClick={() => onUndoCollectionAudit?.(rec.audit_id)}
                            >
                              {undoingAuditId === rec.audit_id ? "Undoing..." : "Undo"}
                            </Button>
                          )}
                          {isRestored && <Badge tone="info">✓ Undone</Badge>}
                        </InlineStack>
                      </InlineStack>

                      <InlineStack gap="150" wrap>
                        {(rec.changed_fields || []).map((f) => (
                          <Badge key={f}>{COLLECTION_FIELD_LABELS[f] || f}</Badge>
                        ))}
                      </InlineStack>

                      {rec.error && (
                        <Banner tone="critical">
                          <Text as="p" variant="bodyXs">{rec.error}</Text>
                        </Banner>
                      )}
                    </BlockStack>
                  </Box>
                );
              })}
            </BlockStack>
          )
        ) : selectedCollectionObjects.length === 0 ? (
          <Banner tone="info">
            <Text as="p" variant="bodySm">
              Select one or more collections above to view Collection and Product Before & After comparisons.
            </Text>
          </Banner>
        ) : (
          <BlockStack gap="400">
            {selectedCollectionObjects.map((col) => {
              const audit = collectionAudits[col.id] || null;
              const approvedMap = collectionApprovedFields[col.id] || {};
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
              const targetFields = new Set(audit?.target_fields || []);

              const colFields = Object.keys(COLLECTION_FIELD_LABELS).map((key) => {
                const beforeVal = orig[key] ?? "";
                const hasProposal = key in proposed;
                const hasVerified = key in verified && audit?.shopify_mutation_status === "applied";
                const afterVal = hasVerified ? verified[key] : hasProposal ? proposed[key] : beforeVal;

                let status = "Not modified";
                if (failedFields.has(key) || (audit?.shopify_mutation_status === "failed" && key in (audit?.approved_values || {}))) {
                  status = "Failed";
                } else if (audit?.verification_status === "verified" && (audit?.changed_fields || []).includes(key)) {
                  status = "Verified";
                } else if (audit?.verification_status === "verification_required" && (audit?.changed_fields || []).includes(key)) {
                  status = "Verification required";
                } else if (hasProposal) {
                  status = approvedMap[key] ? "Selected for approval" : "Proposed";
                } else if (targetFields.has(key)) {
                  status = "Unchanged";
                }

                return { key, label: COLLECTION_FIELD_LABELS[key], beforeVal, afterVal, status, hasProposal };
              });

              const visibleColFields = colFields.filter((row) => matchesFilter(row.status, filterMode));
              const colProds = productsByCollectionId.get(col.id) || [];

              return (
                <Box
                  key={col.id}
                  padding="400"
                  borderRadius="200"
                  borderWidth="025"
                  borderColor="border"
                >
                  <BlockStack gap="400">
                    <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                      <BlockStack gap="050">
                        <Text as="h3" variant="headingMd">
                          Collection: {col.title}
                        </Text>
                        <Text as="p" variant="bodyXs" tone="subdued">
                          ID: {col.id} • /{col.handle} • {colProds.length} loaded product(s)
                        </Text>
                      </BlockStack>

                      {audit && (
                        <InlineStack gap="200" blockAlign="center">
                          {audit.approval_status === "pending" && (
                            <Button
                              variant="primary"
                              size="slim"
                              loading={applyingCollectionId === col.id}
                              disabled={
                                applyingCollectionId === col.id ||
                                !Object.values(approvedMap).some(Boolean)
                              }
                              onClick={() => onApplyCollectionAudit?.(col.id, audit)}
                            >
                              Approve & Save Collection SEO
                            </Button>
                          )}
                          {audit.restoration_status === "available_to_undo" && (
                            <Button
                              size="slim"
                              icon={ReplayIcon}
                              loading={undoingAuditId === audit.audit_id}
                              onClick={() => onUndoCollectionAudit?.(audit.audit_id)}
                            >
                              {undoingAuditId === audit.audit_id ? "Undoing..." : "Undo"}
                            </Button>
                          )}
                          {audit.restoration_status === "restored_and_verified" && (
                            <Badge tone="info">✓ Undone</Badge>
                          )}
                        </InlineStack>
                      )}
                    </InlineStack>

                    {audit?.error && (
                      <Banner tone="critical">
                        <Text as="p" variant="bodySm">{audit.error}</Text>
                      </Banner>
                    )}

                    {/* Collection Before & After Table */}
                    {showCollectionSection && (
                      <BlockStack gap="200">
                        <Text as="h4" variant="headingSm">
                          Collection SEO — Before & After
                        </Text>
                        {visibleColFields.length === 0 ? (
                          <Text as="p" variant="bodyXs" tone="subdued">
                            No collection fields match the active filter.
                          </Text>
                        ) : (
                          <div style={{ overflowX: "auto" }}>
                            <table style={tableStyle}>
                              <thead>
                                <tr>
                                  {audit?.approval_status === "pending" && <th style={{ ...thStyle, width: 44 }}>Approve</th>}
                                  <th style={{ ...thStyle, width: "18%" }}>Field</th>
                                  <th style={{ ...thStyle, width: "32%" }}>Before (Original)</th>
                                  <th style={{ ...thStyle, width: "32%" }}>After ({audit?.verification_status === "verified" ? "Verified" : "Proposed"})</th>
                                  <th style={{ ...thStyle, width: "18%" }}>Status</th>
                                </tr>
                              </thead>
                              <tbody>
                                {visibleColFields.map((row) => (
                                  <tr key={row.key}>
                                    {audit?.approval_status === "pending" && (
                                      <td style={tdStyle}>
                                        {row.hasProposal && (
                                          <Checkbox
                                            label={`Approve ${row.label}`}
                                            labelHidden
                                            checked={Boolean(approvedMap[row.key])}
                                            onChange={() => onToggleCollectionField?.(col.id, row.key)}
                                          />
                                        )}
                                      </td>
                                    )}
                                    <td style={tdStyle}>
                                      <Text as="span" variant="bodySm" fontWeight="semibold">
                                        {row.label}
                                      </Text>
                                    </td>
                                    <td style={{ ...tdStyle, background: "#f6f6f7" }}>
                                      <ExpandableText text={row.beforeVal} />
                                    </td>
                                    <td
                                      style={{
                                        ...tdStyle,
                                        background:
                                          row.status === "Verified"
                                            ? "#e3f1df"
                                            : row.status === "Failed"
                                            ? "#fbeae5"
                                            : row.hasProposal
                                            ? "#eef6ff"
                                            : "#ffffff",
                                      }}
                                    >
                                      <ExpandableText
                                        text={row.status === "Failed" ? row.beforeVal : row.afterVal}
                                      />
                                    </td>
                                    <td style={tdStyle}>
                                      <Badge tone={statusTone(row.status)}>{row.status}</Badge>
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </BlockStack>
                    )}

                    {/* Collection Products Before & After */}
                    {showProductSection && (
                      <BlockStack gap="200">
                        <Divider />
                        <Text as="h4" variant="headingSm">
                          Collection Products — Before & After
                        </Text>
                        {colProds.length === 0 ? (
                          <Text as="p" variant="bodyXs" tone="subdued">
                            This collection has 0 loaded products. Collection-level SEO can still be optimized independently above.
                          </Text>
                        ) : (
                          <BlockStack gap="200">
                            {colProds.map((p) => {
                              const expandKey = `${col.id}:${p.id}`;
                              const isOpen = Boolean(expandedProducts[expandKey]);
                              const comp = productComparisons[p.id] || null;
                              const origP = comp?.original || {
                                title: p.title || "",
                                seo_title: p.seoTitle || "",
                                seo_description: p.seoDescription || "",
                                descriptionHtml: p.description || "",
                                alt: p.alt || "",
                                tags: p.tags || [],
                              };
                              const fieldRows = Object.keys(PRODUCT_FIELD_LABELS).map((fkey) => {
                                const fState = comp?.fields?.[fkey];
                                const beforeVal = fState ? fState.before : origP[fkey];
                                const afterVal = fState ? fState.after : origP[fkey];
                                const status = fState ? fState.status : "Not modified";
                                return {
                                  key: fkey,
                                  label: PRODUCT_FIELD_LABELS[fkey],
                                  beforeVal,
                                  afterVal,
                                  status,
                                };
                              });
                              const visibleProdFields = fieldRows.filter((r) => matchesFilter(r.status, filterMode));
                              const overallTone = comp?.failed
                                ? "critical"
                                : comp?.verified
                                ? "success"
                                : comp?.proposed
                                ? "info"
                                : undefined;
                              const overallLabel = comp?.failed
                                ? "Failed"
                                : comp?.verified
                                ? "Applied & verified"
                                : comp?.proposed
                                ? "Proposed"
                                : "Unchanged";

                              return (
                                <Box
                                  key={expandKey}
                                  padding="300"
                                  background="bg-surface-secondary"
                                  borderRadius="200"
                                >
                                  <BlockStack gap="200">
                                    <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                                      <InlineStack gap="200" blockAlign="center">
                                        <Thumbnail
                                          source={p.imageUrl || ImageIcon}
                                          alt={p.title}
                                          size="extraSmall"
                                        />
                                        <BlockStack gap="050">
                                          <Text as="span" variant="bodySm" fontWeight="semibold">
                                            {p.title}
                                          </Text>
                                          <Text as="span" variant="bodyXs" tone="subdued">
                                            ID: {p.id} • /{p.handle}
                                          </Text>
                                        </BlockStack>
                                      </InlineStack>
                                      <InlineStack gap="150" blockAlign="center">
                                        <Badge tone={overallTone}>{overallLabel}</Badge>
                                        <Button
                                          size="micro"
                                          icon={isOpen ? ChevronUpIcon : ChevronDownIcon}
                                          onClick={() => toggleProduct(expandKey)}
                                        >
                                          {isOpen ? "Collapse" : "Inspect Before & After"}
                                        </Button>
                                      </InlineStack>
                                    </InlineStack>

                                    <Collapsible open={isOpen} id={`prod-comp-${expandKey}`}>
                                      <Box paddingBlockStart="200">
                                        {visibleProdFields.length === 0 ? (
                                          <Text as="p" variant="bodyXs" tone="subdued">
                                            No product fields match the active filter.
                                          </Text>
                                        ) : (
                                          <div style={{ overflowX: "auto" }}>
                                            <table style={tableStyle}>
                                              <thead>
                                                <tr>
                                                  <th style={{ ...thStyle, width: "18%" }}>Field</th>
                                                  <th style={{ ...thStyle, width: "33%" }}>Before (Original)</th>
                                                  <th style={{ ...thStyle, width: "33%" }}>After (Verified / Proposed)</th>
                                                  <th style={{ ...thStyle, width: "16%" }}>Status</th>
                                                </tr>
                                              </thead>
                                              <tbody>
                                                {visibleProdFields.map((r) => (
                                                  <tr key={r.key}>
                                                    <td style={tdStyle}>
                                                      <Text as="span" variant="bodySm" fontWeight="semibold">
                                                        {r.label}
                                                      </Text>
                                                    </td>
                                                    <td style={{ ...tdStyle, background: "#f6f6f7" }}>
                                                      {r.key === "tags" ? (
                                                        <Text as="span" variant="bodySm">
                                                          {Array.isArray(r.beforeVal) && r.beforeVal.length
                                                            ? r.beforeVal.join(", ")
                                                            : "Missing"}
                                                        </Text>
                                                      ) : (
                                                        <ExpandableText text={r.beforeVal} />
                                                      )}
                                                    </td>
                                                    <td
                                                      style={{
                                                        ...tdStyle,
                                                        background:
                                                          r.status === "Verified"
                                                            ? "#e3f1df"
                                                            : r.status === "Failed"
                                                            ? "#fbeae5"
                                                            : "#ffffff",
                                                      }}
                                                    >
                                                      {r.key === "tags" ? (
                                                        <TagsDiffView
                                                          beforeTags={Array.isArray(r.beforeVal) ? r.beforeVal : []}
                                                          afterTags={
                                                            r.status === "Failed"
                                                              ? (Array.isArray(r.beforeVal) ? r.beforeVal : [])
                                                              : (Array.isArray(r.afterVal) ? r.afterVal : [])
                                                          }
                                                        />
                                                      ) : (
                                                        <ExpandableText
                                                          text={r.status === "Failed" ? r.beforeVal : r.afterVal}
                                                        />
                                                      )}
                                                    </td>
                                                    <td style={tdStyle}>
                                                      <Badge tone={statusTone(r.status)}>{r.status}</Badge>
                                                    </td>
                                                  </tr>
                                                ))}
                                              </tbody>
                                            </table>
                                          </div>
                                        )}
                                      </Box>
                                    </Collapsible>
                                  </BlockStack>
                                </Box>
                              );
                            })}
                          </BlockStack>
                        )}
                      </BlockStack>
                    )}
                  </BlockStack>
                </Box>
              );
            })}
          </BlockStack>
        )}
        <ComparisonPopup
          collections={selectedCollectionObjects}
          collectionAudits={collectionAudits}
          products={products}
          productComparisons={productComparisons}
          collectionLabels={COLLECTION_FIELD_LABELS}
          productLabels={PRODUCT_FIELD_LABELS}
        />
      </BlockStack>
    </Card>
  );
}


