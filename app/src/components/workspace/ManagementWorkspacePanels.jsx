/* eslint-disable react/prop-types */
import { useState, useEffect, useCallback } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  Badge,
  Box,
  Tabs,
  Select,
  Checkbox,
  Divider,
  Banner,
  Spinner,
  EmptyState,
} from "@shopify/polaris";
import {
  RefreshIcon,
  UndoIcon,
  CheckCircleIcon,
  XCircleIcon,
  SearchIcon,
  HashtagIcon,
} from "@shopify/polaris-icons";
import {
  getWorkspaceOverview,
  analyzeProductTags,
  runLiveProductResearch,
} from "../../api/agentChat";
import {
  getPendingProposals,
  getProposalHistory,
  listUndoSnapshots,
} from "../../api/proposals";
import { ActionButton } from "../chat/ActionButton";
import { UndoComparisonModal } from "../chat/UndoComparisonModal";

export function ManagementWorkspacePanels({
  onDecision,
  onRestorationProposalCreated,
  onViewDetails,
  onProductAction,
  isActionLoading = false,
}) {
  const [selectedTab, setSelectedTab] = useState(0);
  const [overview, setOverview] = useState(null);
  const [pending, setPending] = useState([]);
  const [history, setHistory] = useState([]);
  const [undoSnapshots, setUndoSnapshots] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const [selectedProductId, setSelectedProductId] = useState("");
  const [tagResult, setTagResult] = useState(null);
  const [selectedTagValues, setSelectedTagValues] = useState([]);
  const [isSubmittingTagProposal, setIsSubmittingTagProposal] = useState(false);
  const [tagLoading, setTagLoading] = useState(false);
  const [researchResult, setResearchResult] = useState(null);
  const [researchLoading, setResearchLoading] = useState(false);

  const [undoModal, setUndoModal] = useState({ open: false, snapshotId: null });

  const loadWorkspace = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [ov, pend, hist, undos] = await Promise.all([
        getWorkspaceOverview(),
        getPendingProposals({ limit: 50 }),
        getProposalHistory({ limit: 50 }),
        listUndoSnapshots({ limit: 50 }),
      ]);
      setOverview(ov);
      setPending(pend);
      setHistory(hist);
      setUndoSnapshots(undos);
      const prods = ov?.products || [];
      if (!selectedProductId && prods.length > 0) {
        setSelectedProductId(String(prods[0].product_id || ""));
      }
    } catch (err) {
      setError(err?.message || "Unable to load Shopify management workspace.");
    } finally {
      setLoading(false);
    }
  }, [selectedProductId]);

  useEffect(() => {
    loadWorkspace();
  }, [loadWorkspace]);

  const products = overview?.products || [];
  const productOptions = products.map((p) => ({
    label: p.title || "Untitled Product",
    value: String(p.product_id || ""),
  }));

  const handleAnalyzeTags = async () => {
    if (!selectedProductId || tagLoading) return;
    setTagLoading(true);
    setError(null);
    try {
      const res = await analyzeProductTags(selectedProductId);
      setTagResult(res);
      setSelectedTagValues([]);
    } catch (err) {
      setError(err?.message || "Failed to analyze product tags.");
    } finally {
      setTagLoading(false);
    }
  };

  const handleApplySelectedTags = async () => {
    if (!tagResult || !selectedTagValues.length || !onProductAction || isSubmittingTagProposal) {
      return;
    }

    const productId = String(selectedProductId).replace(
      /^gid:\/\/shopify\/Product\//i,
      ""
    );
    const message = [
      `Improve tags for ${tagResult.product_title}`,
      `PRODUCTRANK_SELECTED_TAGS=${JSON.stringify(selectedTagValues)}`,
    ].join("\n");

    setIsSubmittingTagProposal(true);
    setError(null);
    try {
      await onProductAction(message, {
        scope: "specific_product",
        product_ids: productId ? [productId] : undefined,
        target_fields: ["tags"],
      });
    } catch (err) {
      setError(err?.message || "Failed to create a tag proposal.");
    } finally {
      setIsSubmittingTagProposal(false);
    }
  };

  const handleRunResearch = async (forceRefresh = false) => {
    if (!selectedProductId || researchLoading) return;
    setResearchLoading(true);
    setError(null);
    try {
      const res = await runLiveProductResearch(selectedProductId, { forceRefresh });
      setResearchResult(res);
    } catch (err) {
      setError(err?.message || "Failed to run live product research.");
    } finally {
      setResearchLoading(false);
    }
  };

  const tabs = [
    { id: "overview", content: "Product Overview" },
    { id: "pending", content: `Pending Proposals (${pending.length})` },
    { id: "history", content: `Approved Changes (${history.length})` },
    { id: "undo", content: `Undo History (${undoSnapshots.length})` },
    { id: "tags-research", content: "Tags & Live Research" },
  ];

  const totals = overview?.product_totals || {};
  const optStats = overview?.optimization_statistics || {};
  const wfStats = overview?.workflow_statistics || {};

  return (
    <>
      <Card roundedAbove="sm" padding="400">
        <BlockStack gap="400">
          <InlineStack align="space-between" blockAlign="center" wrap gap="200">
            <BlockStack gap="050">
              <Text variant="headingMd" as="h2">
                Shopify Optimization Workspace
              </Text>
              <Text variant="bodyXs" tone="subdued">
                {overview?.last_synchronized_at
                  ? `Last synchronized: ${new Date(overview.last_synchronized_at).toLocaleString()}`
                  : "Live store synchronization"}
              </Text>
            </BlockStack>

            <ActionButton
              size="slim"
              kind="secondary"
              icon={RefreshIcon}
              loading={loading}
              disabled={loading}
              onClick={loadWorkspace}
            >
              Refresh Store Data
            </ActionButton>
          </InlineStack>

          {error && (
            <Banner tone="critical" onDismiss={() => setError(null)}>
              {error}
            </Banner>
          )}

          <Tabs tabs={tabs} selected={selectedTab} onSelect={setSelectedTab}>
            <Box paddingBlockStart="400">
              {loading && !overview ? (
                <Box padding="400">
                  <InlineStack gap="200" align="center">
                    <Spinner size="small" />
                    <Text variant="bodySm" tone="subdued">
                      Synchronizing Shopify catalog, proposals, and Undo history...
                    </Text>
                  </InlineStack>
                </Box>
              ) : (
                <>
                  {selectedTab === 0 && (
                    <BlockStack gap="400">
                      <Text variant="headingSm" as="h3">
                        Product Totals (Unique Shopify Products)
                      </Text>
                      <InlineGrid columns={{ xs: 2, sm: 4 }} gap="300">
                        <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                          <Text variant="bodyXs" tone="subdued">All Products</Text>
                          <Text variant="headingLg" as="p">{totals.all_products ?? 0}</Text>
                        </Box>
                        <Box padding="300" background="bg-surface-success-subdued" borderRadius="200">
                          <Text variant="bodyXs" tone="success">Active</Text>
                          <Text variant="headingLg" as="p">{totals.active_products ?? 0}</Text>
                        </Box>
                        <Box padding="300" background="bg-surface-warning-subdued" borderRadius="200">
                          <Text variant="bodyXs" tone="caution">Draft</Text>
                          <Text variant="headingLg" as="p">{totals.draft_products ?? 0}</Text>
                        </Box>
                        <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                          <Text variant="bodyXs" tone="subdued">Archived</Text>
                          <Text variant="headingLg" as="p">{totals.archived_products ?? 0}</Text>
                        </Box>
                      </InlineGrid>

                      <Divider />

                      <Text variant="headingSm" as="h3">
                        Optimization & Workflow Statistics
                      </Text>
                      <InlineGrid columns={{ xs: 2, sm: 4 }} gap="300">
                        <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                          <Text variant="bodyXs" tone="subdued">Optimized Products</Text>
                          <Text variant="headingMd" as="p">{optStats.optimized_products ?? 0}</Text>
                        </Box>
                        <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                          <Text variant="bodyXs" tone="subdued">Ready Products</Text>
                          <Text variant="headingMd" as="p">{optStats.ready_products ?? 0}</Text>
                        </Box>
                        <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                          <Text variant="bodyXs" tone="subdued">Pending Proposals</Text>
                          <Text variant="headingMd" as="p">{wfStats.pending_proposals ?? 0}</Text>
                        </Box>
                        <Box padding="300" background="bg-surface-info-subdued" borderRadius="200">
                          <Text variant="bodyXs" tone="info">Available Undo Actions</Text>
                          <Text variant="headingMd" as="p">{wfStats.available_undo_actions ?? 0}</Text>
                        </Box>
                      </InlineGrid>
                    </BlockStack>
                  )}

                  {selectedTab === 1 && (
                    pending.length === 0 ? (
                      <EmptyState heading="No pending proposals" image="">
                        <p>All product improvement proposals have been reviewed.</p>
                      </EmptyState>
                    ) : (
                      <BlockStack gap="250">
                        {pending.map((p) => (
                          <Box
                            key={p.proposal_id}
                            padding="300"
                            background="bg-surface-secondary"
                            borderRadius="200"
                            borderWidth="025"
                            borderColor="border"
                          >
                            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                              <BlockStack gap="100">
                                <Text variant="bodyMd" fontWeight="semibold">
                                  {p.product_title || "Untitled Product"}
                                </Text>
                                <InlineStack gap="150" wrap>
                                  <Badge tone="attention" size="small">
                                    {p.display_status || "Pending Approval"}
                                  </Badge>
                                  <Text variant="bodyXs" tone="subdued">
                                    Fields: {Object.keys(p.proposed_updates || {}).join(", ")}
                                  </Text>
                                </InlineStack>
                              </BlockStack>
                              <InlineStack gap="200">
                                {onViewDetails && (
                                  <ActionButton
                                    size="slim"
                                    kind="secondary"
                                    onClick={() => onViewDetails(p.product_id, p)}
                                  >
                                    View Product
                                  </ActionButton>
                                )}
                                {onDecision && (
                                  <>
                                    <ActionButton
                                      size="slim"
                                      kind="success"
                                      icon={CheckCircleIcon}
                                      disabled={isActionLoading}
                                      onClick={async () => {
                                        await onDecision({ approved: true, proposalId: p.proposal_id });
                                        await loadWorkspace();
                                      }}
                                    >
                                      Approve
                                    </ActionButton>
                                    <ActionButton
                                      size="slim"
                                      kind="critical"
                                      icon={XCircleIcon}
                                      disabled={isActionLoading}
                                      onClick={async () => {
                                        await onDecision({ approved: false, proposalId: p.proposal_id });
                                        await loadWorkspace();
                                      }}
                                    >
                                      Reject
                                    </ActionButton>
                                  </>
                                )}
                              </InlineStack>
                            </InlineStack>
                          </Box>
                        ))}
                      </BlockStack>
                    )
                  )}

                  {selectedTab === 2 && (
                    history.length === 0 ? (
                      <EmptyState heading="No approved changes yet" image="">
                        <p>Approved and verified Shopify updates will appear here.</p>
                      </EmptyState>
                    ) : (
                      <BlockStack gap="250">
                        {history.map((h) => (
                          <Box
                            key={h.proposal_id}
                            padding="300"
                            background="bg-surface-secondary"
                            borderRadius="200"
                            borderWidth="025"
                            borderColor="border"
                          >
                            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                              <BlockStack gap="100">
                                <Text variant="bodyMd" fontWeight="semibold">
                                  {h.product_title || "Untitled Product"}
                                </Text>
                                <InlineStack gap="150" wrap>
                                  <Badge
                                    tone={
                                      h.display_status === "Applied and Verified" ||
                                      h.display_status === "Restored and Verified"
                                        ? "success"
                                        : h.display_status === "Failed" || h.display_status === "Rejected"
                                        ? "critical"
                                        : "info"
                                    }
                                    size="small"
                                  >
                                    {h.display_status}
                                  </Badge>
                                  <Text variant="bodyXs" tone="subdued">
                                    Fields: {Object.keys(h.proposed_updates || {}).join(", ")}
                                  </Text>
                                </InlineStack>
                              </BlockStack>
                              {h.undo_snapshot_id && h.display_status === "Applied and Verified" && (
                                <ActionButton
                                  size="slim"
                                  kind="secondary"
                                  icon={UndoIcon}
                                  onClick={() =>
                                    setUndoModal({ open: true, snapshotId: h.undo_snapshot_id })
                                  }
                                >
                                  Undo
                                </ActionButton>
                              )}
                            </InlineStack>
                          </Box>
                        ))}
                      </BlockStack>
                    )
                  )}

                  {selectedTab === 3 && (
                    undoSnapshots.length === 0 ? (
                      <EmptyState heading="No Undo history" image="">
                        <p>Verified Shopify updates create immutable Undo snapshots automatically.</p>
                      </EmptyState>
                    ) : (
                      <BlockStack gap="250">
                        {undoSnapshots.map((snap) => (
                          <Box
                            key={snap.snapshot_id}
                            padding="300"
                            background="bg-surface-secondary"
                            borderRadius="200"
                            borderWidth="025"
                            borderColor="border"
                          >
                            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                              <BlockStack gap="100">
                                <Text variant="bodyMd" fontWeight="semibold">
                                  {snap.product_title}
                                </Text>
                                <InlineStack gap="150" wrap>
                                  <Badge
                                    tone={
                                      snap.restoration_status === "restored_and_verified"
                                        ? "success"
                                        : snap.restoration_status === "available_to_undo"
                                        ? "info"
                                        : "warning"
                                    }
                                    size="small"
                                  >
                                    {String(snap.restoration_status || "").replace(/_/g, " ")}
                                  </Badge>
                                  <Text variant="bodyXs" tone="subdued">
                                    Changed: {(snap.changed_fields || []).join(", ")}
                                  </Text>
                                </InlineStack>
                              </BlockStack>
                              {snap.restoration_status === "available_to_undo" && (
                                <ActionButton
                                  size="slim"
                                  kind="secondary"
                                  icon={UndoIcon}
                                  onClick={() =>
                                    setUndoModal({ open: true, snapshotId: snap.snapshot_id })
                                  }
                                >
                                  Undo
                                </ActionButton>
                              )}
                            </InlineStack>
                          </Box>
                        ))}
                      </BlockStack>
                    )
                  )}

                  {selectedTab === 4 && (
                    <BlockStack gap="400">
                      <Select
                        label="Select Shopify Product"
                        options={productOptions}
                        value={selectedProductId}
                        onChange={setSelectedProductId}
                      />
                      <InlineStack gap="200" wrap>
                        <ActionButton
                          kind="secondary"
                          icon={HashtagIcon}
                          loading={tagLoading}
                          disabled={!selectedProductId || tagLoading}
                          onClick={handleAnalyzeTags}
                        >
                          Analyze Product Tags
                        </ActionButton>
                        <ActionButton
                          kind="primary"
                          icon={SearchIcon}
                          loading={researchLoading}
                          disabled={!selectedProductId || researchLoading}
                          onClick={() => handleRunResearch(false)}
                        >
                          Run Live Research (Reuse if Fresh)
                        </ActionButton>
                        <ActionButton
                          kind="secondary"
                          icon={RefreshIcon}
                          loading={researchLoading}
                          disabled={!selectedProductId || researchLoading}
                          onClick={() => handleRunResearch(true)}
                        >
                          Force Fresh Research
                        </ActionButton>
                      </InlineStack>

                      {tagResult && (
                        <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                          <BlockStack gap="200">
                            <InlineStack align="space-between" blockAlign="center">
                              <Text variant="headingSm" as="h4">
                                Tag Analysis — {tagResult.product_title}
                              </Text>
                              <Badge tone="info" size="small">
                                {tagResult.research_source_indicator || "Shopify Product Facts"}
                              </Badge>
                            </InlineStack>
                            <Text variant="bodyXs">
                              <strong>Existing Tags:</strong> {(tagResult.existing_tags || []).join(", ") || "None"}
                            </Text>
                            <Text variant="bodyXs">
                              <strong>Current Tags:</strong> {(tagResult.existing_tags || []).join(", ") || "None"}
                            </Text>
                            <BlockStack gap="150">
                              <InlineStack align="space-between" blockAlign="center" wrap gap="150">
                                <Text variant="bodySm" fontWeight="semibold">
                                  Suggested Tags
                                </Text>
                                {(tagResult.tag_details || []).length > 0 && (
                                  <ActionButton
                                    size="slim"
                                    kind="secondary"
                                    disabled={isActionLoading || isSubmittingTagProposal}
                                    onClick={() => {
                                      const allTags = tagResult.tag_details.map((item) => item.tag);
                                      setSelectedTagValues((current) =>
                                        current.length === allTags.length ? [] : allTags
                                      );
                                    }}
                                  >
                                    {selectedTagValues.length === (tagResult.tag_details || []).length
                                      ? "Clear selection"
                                      : "Select all"}
                                  </ActionButton>
                                )}
                              </InlineStack>
                              {(tagResult.tag_details || []).length === 0 ? (
                                <Text variant="bodyXs" tone="subdued">
                                  No additional high-relevance tags were found in the available product and validated research data.
                                </Text>
                              ) : (
                                <BlockStack gap="150">
                                  {tagResult.tag_details.map((item) => (
                                    <Box
                                      key={item.tag}
                                      padding="200"
                                      background="bg-surface"
                                      borderRadius="150"
                                    >
                                      <BlockStack gap="100">
                                        <Checkbox
                                          label={item.tag}
                                          checked={selectedTagValues.includes(item.tag)}
                                          onChange={(checked) =>
                                            setSelectedTagValues((current) =>
                                              checked
                                                ? [...current, item.tag]
                                                : current.filter((tag) => tag !== item.tag)
                                            )
                                          }
                                          disabled={isSubmittingTagProposal || isActionLoading}
                                        />
                                        <Text variant="bodyXs" tone="subdued">
                                          Relevance: {item.relevance || "unavailable"} · Search intent: {item.search_intent || "unavailable"} · Type: {item.keyword_type || "related"}
                                        </Text>
                                        <Text variant="bodyXs">
                                          {item.reason || "Relevant to this product."}
                                        </Text>
                                        <Text variant="bodyXs" tone="subdued">
                                          Research evidence: {item.research_evidence || "Derived from Shopify product data."}
                                        </Text>
                                        {(item.research_sources || []).map((source) => (
                                          <Text key={source.url} variant="bodyXs" tone="subdued">
                                            Source: {source.title || source.url} — {source.url}
                                          </Text>
                                        ))}
                                      </BlockStack>
                                    </Box>
                                  ))}
                                </BlockStack>
                              )}
                            </BlockStack>
                            <InlineStack gap="150" blockAlign="center" wrap>
                              <Text variant="bodyXs" tone="subdued">
                                Research timestamp: {tagResult.research_timestamp || "unavailable"}
                              </Text>
                              {onProductAction && (
                                <ActionButton
                                  size="slim"
                                  kind="primary"
                                  loading={isSubmittingTagProposal}
                                  disabled={
                                    !selectedTagValues.length ||
                                    isSubmittingTagProposal ||
                                    isActionLoading
                                  }
                                  onClick={handleApplySelectedTags}
                                >
                                  Create Proposal for Selected Tags
                                </ActionButton>
                              )}
                            </InlineStack>
                          </BlockStack>
                        </Box>
                      )}

                      {researchResult && (
                        <Box padding="300" background="bg-surface-info-subdued" borderRadius="200">
                          <BlockStack gap="200">
                            <InlineStack align="space-between" blockAlign="center">
                              <Text variant="headingSm" as="h4">
                                Product Research — {researchResult.product_title}
                              </Text>
                              <Badge tone="info" size="small">
                                {researchResult.research_source_indicator || "Fresh Live Research"}
                              </Badge>
                            </InlineStack>
                            <Text variant="bodyXs" tone="subdued">
                              Validation: {researchResult.evidence?.validation_status || "unverified"}
                            </Text>
                            <Text variant="bodyXs" tone="subdued">
                              Research timestamp: {researchResult.research?.research_timestamp || "unavailable"}
                            </Text>
                            <Text variant="bodySm">
                              {researchResult.research?.research_summary || "No external research summary was returned."}
                            </Text>
                            {(researchResult.research?.keywords || []).length > 0 && (
                              <BlockStack gap="100">
                                <Text variant="bodySm" fontWeight="semibold">Research Keywords</Text>
                                {researchResult.research.keywords.map((keyword, index) => (
                                  <Text key={`${keyword.phrase || "keyword"}-${index}`} variant="bodyXs">
                                    {keyword.phrase} · {keyword.keyword_type || "related"} · {keyword.search_intent || "intent unavailable"}
                                  </Text>
                                ))}
                              </BlockStack>
                            )}
                            {(researchResult.research?.sources || []).map((source) => (
                              <Text key={source.url} variant="bodyXs" tone="subdued">
                                Source: {source.title || source.url} — {source.url} ({source.fetch_status || "not inspected"})
                              </Text>
                            ))}
                          </BlockStack>
                        </Box>
                      )}
                    </BlockStack>
                  )}
                </>
              )}
            </Box>
          </Tabs>
        </BlockStack>
      </Card>

      <UndoComparisonModal
        open={undoModal.open}
        snapshotId={undoModal.snapshotId}
        onClose={() => setUndoModal({ open: false, snapshotId: null })}
        onRestorationProposalCreated={(prop) => {
          onRestorationProposalCreated?.(prop);
          loadWorkspace();
        }}
      />
    </>
  );
}
