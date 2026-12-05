/* eslint-disable react/prop-types */
import { useState, useRef } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  Badge,
  Divider,
  Box,
  Collapsible,
  Icon,
  Thumbnail,
} from "@shopify/polaris";
import {
  CheckCircleIcon,
  XCircleIcon,
  NoteIcon,
  AutomationIcon,
  ViewIcon,
  ShieldCheckMarkIcon,
  UndoIcon,
  ImageIcon,
} from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";
import { ProposalDetailsModal } from "./ProposalDetailsModal";
import { UndoComparisonModal } from "./UndoComparisonModal";
import { FormattedProposalContent } from "./FormattedProposalContent";
import {
  normalizeProposalSections,
  getProposalStatusMeta,
  getProposalMetadata,
} from "../../utils/proposalFormatters";

export function ProposalCard({
  proposal,
  onDecision,
  onRestorationProposalCreated,
  isLoading,
  disabled = false,
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [undoOpen, setUndoOpen] = useState(false);
  const [showUnchanged, setShowUnchanged] = useState(false);
  const decisionInFlightRef = useRef(false);

  if (!proposal) return null;

  const isActionDisabled = Boolean(isLoading || disabled || decisionInFlightRef.current);

  const handleDecisionClick = async (approved) => {
    if (isActionDisabled || !onDecision) return;
    decisionInFlightRef.current = true;
    try {
      await onDecision({ approved, proposalId });
    } finally {
      decisionInFlightRef.current = false;
    }
  };

  const proposalId = proposal.proposal_id || proposal.id || proposal._id;
  const productTitle =
    proposal.product_title ||
    proposal.product?.title ||
    proposal.current_values?.title ||
    proposal.title ||
    "Untitled Product";

  const statusMeta = getProposalStatusMeta(proposal);
  const meta = getProposalMetadata(proposal);
  const isNoChange = statusMeta.label === "NO CHANGES REQUIRED";
  const missingInformation = Array.isArray(proposal.missing_information)
    ? proposal.missing_information
    : [];
  const awaitingWeight = missingInformation.some((item) =>
    /actual measured.*weight|which variant was measured/i.test(String(item))
  );
  const allSections = normalizeProposalSections(proposal);
  const explicitKeys = Object.keys(proposal.proposed_updates || proposal.changes || {});
  const targetKeys = Array.isArray(proposal.target_fields) ? proposal.target_fields : [];
  const tagDetails = Array.isArray(proposal.tag_details) ? proposal.tag_details : [];
  const researchTimestamp =
    proposal.research_timestamp || proposal.research?.research_timestamp;
  const hasExplicitFieldScope = explicitKeys.length > 0 || targetKeys.length > 0;
  const CORE_PROPOSAL_KEYS = new Set([
    "title",
    "descriptionHtml",
    "description",
    "seo_title",
    "seo_description",
  ]);
  const activeSections = allSections.filter(
    (s) =>
      s.fieldStatus !== "no_change_required" ||
      (!hasExplicitFieldScope && CORE_PROPOSAL_KEYS.has(s.key))
  );
  const unchangedSections = allSections.filter(
    (s) => s.fieldStatus === "no_change_required" && !CORE_PROPOSAL_KEYS.has(s.key)
  );
  const sectionsToShow = activeSections.length > 0 ? activeSections : allSections;

  const needsExecutionStep =
    proposal.approval_status === "approved" &&
    proposal.lifecycle_status === "approved";

  const isVerifiedMutation =
    (String(proposal.lifecycle_status || "").toLowerCase() === "verified" ||
      proposal.verified === true) &&
    !proposal.is_restoration;
  const canUndo =
    isVerifiedMutation &&
    Boolean(proposal.undo_snapshot_id) &&
    proposal.restoration_status !== "restored_and_verified";

  return (
    <>
      <Card roundedAbove="sm" padding="400">
        <BlockStack gap="300">
          {/* Header: Product & Overall Status */}
          <InlineStack align="space-between" blockAlign="center" wrap gap="200">
            <InlineStack gap="200" blockAlign="center">
              <Box
                background="bg-surface-success-subdued"
                padding="150"
                borderRadius="full"
              >
                <Icon source={NoteIcon} tone="success" />
              </Box>
              <BlockStack gap="050">
                <Text variant="headingSm" as="h3">
                  PRODUCT: {productTitle}
                </Text>
                <Text variant="bodyXs" tone="subdued">
                  Overall Status: {statusMeta.label}
                </Text>
              </BlockStack>
            </InlineStack>
            <Badge tone={statusMeta.tone} progress={statusMeta.progress}>
              {statusMeta.label}
            </Badge>
          </InlineStack>

          <Divider />

          {/* Independently Scrollable Proposal Content */}
          <div style={{ maxHeight: "420px", overflowY: "auto" }}>
            <BlockStack gap="300">
              {awaitingWeight && (
                <Box
                  padding="300"
                  background="bg-surface-warning-subdued"
                  borderRadius="200"
                >
                  <BlockStack gap="100">
                    <Text variant="bodySm" fontWeight="bold">
                      Measured variant weight needed
                    </Text>
                    <Text variant="bodySm">
                      Reply in the chat with the actual measured weight and unit (g, kg, oz, or lb). The weight will be added to this proposal for your review; no estimate will be used.
                    </Text>
                  </BlockStack>
                </Box>
              )}
              {tagDetails.length > 0 && (
                <Box
                  padding="300"
                  background="bg-surface-info-subdued"
                  borderRadius="200"
                >
                  <BlockStack gap="200">
                    <Text variant="bodySm" fontWeight="bold">
                      Tag Research
                    </Text>
                    {tagDetails.map((item) => (
                      <BlockStack key={item.tag} gap="050">
                        <Text variant="bodySm" fontWeight="semibold">
                          {item.tag} · {item.relevance || "relevance unavailable"} · {item.search_intent || "search intent unavailable"}
                        </Text>
                        <Text variant="bodyXs">
                          {item.reason || "Relevant to this product."}
                        </Text>
                        <Text variant="bodyXs" tone="subdued">
                          Evidence: {item.research_evidence || "Derived from Shopify product data."}
                        </Text>
                        {(item.research_sources || []).map((source) => (
                          <Text key={source.url} variant="bodyXs" tone="subdued">
                            Source: {source.title || source.url} — {source.url}
                          </Text>
                        ))}
                      </BlockStack>
                    ))}
                    <Text variant="bodyXs" tone="subdued">
                      Research timestamp: {researchTimestamp || "unavailable"}
                    </Text>
                  </BlockStack>
                </Box>
              )}
              {sectionsToShow.map((field) => (
                <Box
                  key={field.key}
                  padding="300"
                  background="bg-surface-secondary"
                  borderRadius="200"
                >
                  <BlockStack gap="250">
                    <InlineStack align="space-between" blockAlign="center" wrap gap="150">
                      <Text variant="bodySm" fontWeight="bold">
                        {field.label}
                      </Text>
                      <InlineStack gap="150" blockAlign="center">
                        <Badge tone={field.statusBadge.tone} size="small">
                          {field.statusBadge.label}
                        </Badge>
                        {!field.isEditable && (
                          <Badge tone="info" size="small">
                            {field.category === "read_only" ? "Read-only" : "Advisory"}
                          </Badge>
                        )}
                      </InlineStack>
                    </InlineStack>

                    <Divider />

                    {field.key === "image_alt_text" && Array.isArray(field.imageItems) && field.imageItems.length > 0 ? (
                      <BlockStack gap="200">
                        {field.imageItems.map((imgItem, imgIdx) => (
                          <Box
                            key={imgItem.media_id || imgItem.image_url || imgIdx}
                            padding="200"
                            background="bg-surface"
                            borderRadius="150"
                          >
                            <BlockStack gap="200">
                              <InlineStack gap="200" blockAlign="center">
                                <Thumbnail
                                  source={imgItem.image_url || ImageIcon}
                                  alt={imgItem.after_alt || imgItem.before_alt || productTitle}
                                  size="small"
                                />
                                <Text variant="bodyXs" fontWeight="semibold" tone="subdued">
                                  {`Image ${imgIdx + 1}${imgItem.media_id ? ` · ${imgItem.media_id}` : ""}`}
                                </Text>
                              </InlineStack>
                              <InlineGrid columns={{ xs: 1, md: 2 }} gap="200">
                                <Box
                                  padding="200"
                                  background="bg-surface-critical-subdued"
                                  borderRadius="150"
                                  borderWidth="025"
                                  borderColor="border-critical"
                                >
                                  <BlockStack gap="100">
                                    <Text variant="bodyXs" fontWeight="bold" tone="critical">
                                      BEFORE
                                    </Text>
                                    <Text variant="bodySm" tone="subdued">
                                      {imgItem.before_alt ? imgItem.before_alt : "Empty (no alt text)"}
                                    </Text>
                                  </BlockStack>
                                </Box>
                                <Box
                                  padding="200"
                                  background="bg-surface-success-subdued"
                                  borderRadius="150"
                                  borderWidth="025"
                                  borderColor="border-success"
                                >
                                  <BlockStack gap="100">
                                    <Text variant="bodyXs" fontWeight="bold" tone="success">
                                      AFTER
                                    </Text>
                                    <Text variant="bodySm" fontWeight="medium">
                                      {imgItem.after_alt || imgItem.before_alt || "No existing value in Shopify"}
                                    </Text>
                                  </BlockStack>
                                </Box>
                              </InlineGrid>
                            </BlockStack>
                          </Box>
                        ))}
                      </BlockStack>
                    ) : !field.isAfterEmpty ? (
                      <InlineGrid columns={{ xs: 1, md: 2 }} gap="200">
                        <Box
                          padding="200"
                          background="bg-surface-critical-subdued"
                          borderRadius="150"
                          borderWidth="025"
                          borderColor="border-critical"
                        >
                          <BlockStack gap="100">
                            <Text variant="bodyXs" fontWeight="bold" tone="critical">
                              BEFORE
                            </Text>
                            <FormattedProposalContent
                              text={field.before}
                              html={field.beforeHtml}
                              emptyText="No existing value in Shopify"
                              tone="subdued"
                            />
                          </BlockStack>
                        </Box>

                        <Box
                          padding="200"
                          background="bg-surface-success-subdued"
                          borderRadius="150"
                          borderWidth="025"
                          borderColor="border-success"
                        >
                          <BlockStack gap="100">
                            <InlineStack align="space-between" blockAlign="center">
                              <Text variant="bodyXs" fontWeight="bold" tone="success">
                                AFTER
                              </Text>
                              {field.key === "price" && field.before === field.after && field.before && (
                                <Badge tone="info" size="small">
                                  No changes recommended
                                </Badge>
                              )}
                            </InlineStack>
                            <FormattedProposalContent
                              text={field.after}
                              html={field.afterHtml}
                              emptyText="No proposed value"
                              fontWeight="medium"
                            />
                          </BlockStack>
                        </Box>
                      </InlineGrid>
                    ) : (
                      !field.isBeforeEmpty && (
                        <Box padding="200" background="bg-surface" borderRadius="150">
                          <Text variant="bodySm" tone="subdued">
                            <strong>Current:</strong> {field.before}
                          </Text>
                        </Box>
                      )
                    )}

                    {field.reason && (
                      <BlockStack gap="100">
                        <InlineStack gap="100" blockAlign="center">
                          <Icon source={AutomationIcon} tone="success" />
                          <Text variant="bodyXs" fontWeight="bold" tone="subdued">
                            WHY THIS CHANGE:
                          </Text>
                        </InlineStack>
                        <Text variant="bodyXs" tone="subdued">
                          {field.reason}
                        </Text>
                      </BlockStack>
                    )}
                  </BlockStack>
                </Box>
              ))}

              {unchangedSections.length > 0 && activeSections.length > 0 && (
                <Box padding="200" background="bg-surface-secondary" borderRadius="200">
                  <BlockStack gap="200">
                    <InlineStack align="space-between" blockAlign="center">
                      <Text variant="bodyXs" tone="subdued">
                        {unchangedSections.length} field(s) require no changes
                      </Text>
                      <ActionButton
                        size="micro"
                        kind="secondary"
                        onClick={() => setShowUnchanged((prev) => !prev)}
                      >
                        {showUnchanged ? "Hide" : "Show"}
                      </ActionButton>
                    </InlineStack>
                    <Collapsible open={showUnchanged} id={`unchanged-${proposalId}`}>
                      <BlockStack gap="100">
                        {unchangedSections.map((s) => (
                          <InlineStack key={s.key} align="space-between" blockAlign="center">
                            <Text variant="bodyXs">{s.label}</Text>
                            <Badge size="small" tone="success">
                              No change required
                            </Badge>
                          </InlineStack>
                        ))}
                      </BlockStack>
                    </Collapsible>
                  </BlockStack>
                </Box>
              )}
            </BlockStack>
          </div>

          {/* Static Proposal Footer */}
          <Box
            position="sticky"
            insetBlockEnd="0"
            background="bg-surface"
            paddingBlockStart="200"
          >
            <BlockStack gap="300">
              <Divider />

              {/* Proposal Information & Registered Scopes */}
              {!isNoChange && (
              <Box padding="250" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="200">
                  <InlineGrid columns={{ xs: 2, sm: 3 }} gap="200">
                    <Text variant="bodyXs" tone="subdued">
                      <strong>Product:</strong> {productTitle}
                    </Text>
                    <Text variant="bodyXs" tone="subdued">
                      <strong>Modifications:</strong> {meta.modificationsCount}
                    </Text>
                    <Text variant="bodyXs" tone="subdued">
                      <strong>Affected Fields:</strong> {meta.affectedFieldsCount}
                    </Text>
                  </InlineGrid>

                  <InlineStack gap="200" blockAlign="center" wrap>
                    <InlineStack gap="100" blockAlign="center">
                      <Icon source={ShieldCheckMarkIcon} tone="success" />
                      <Text variant="bodyXs" tone="subdued">
                        <strong>Scopes:</strong> {meta.requiredScopes.join(", ")}
                      </Text>
                    </InlineStack>
                    <Badge size="small" tone={statusMeta.tone}>
                      Approval: {meta.approvalStatus}
                    </Badge>
                    <Badge
                      size="small"
                      tone={
                        meta.executionStatus === "Completed"
                          ? "success"
                          : meta.executionStatus === "Failed"
                          ? "critical"
                          : "info"
                      }
                    >
                      Execution: {meta.executionStatus}
                    </Badge>
                    <Badge
                      size="small"
                      tone={
                        meta.verificationStatus === "Verified"
                          ? "success"
                          : meta.verificationStatus === "Failed"
                          ? "critical"
                          : "info"
                      }
                    >
                      Verification: {meta.verificationStatus}
                    </Badge>
                  </InlineStack>
                </BlockStack>
              </Box>
              )}

              {/* Footer Actions */}
              <InlineStack align="space-between" blockAlign="center" wrap gap="300">
                <ActionButton
                  kind="secondary"
                  icon={ViewIcon}
                  disabled={isActionDisabled}
                  onClick={() => setDetailsOpen(true)}
                >
                  Review Details
                </ActionButton>

                {statusMeta.isPending && (
                  <InlineStack gap="400" blockAlign="center" wrap>
                    <ActionButton
                      kind="success"
                      icon={CheckCircleIcon}
                      loading={isLoading}
                      disabled={isActionDisabled}
                      onClick={() => handleDecisionClick(true)}
                    >
                      Approve
                    </ActionButton>

                    <ActionButton
                      kind="critical"
                      icon={XCircleIcon}
                      disabled={isActionDisabled}
                      onClick={() => handleDecisionClick(false)}
                    >
                      Reject
                    </ActionButton>
                  </InlineStack>
                )}

                {needsExecutionStep && (
                  <ActionButton
                    kind="success"
                    icon={CheckCircleIcon}
                    loading={isLoading}
                    disabled={isActionDisabled}
                    onClick={() => handleDecisionClick(true)}
                  >
                    Execute Approved Changes
                  </ActionButton>
                )}

                {canUndo && (
                  <ActionButton
                    kind="secondary"
                    icon={UndoIcon}
                    disabled={isActionDisabled}
                    onClick={() => setUndoOpen(true)}
                  >
                    Undo
                  </ActionButton>
                )}

                {isVerifiedMutation && proposal.restoration_status === "restored_and_verified" && (
                  <Badge tone="info">Undone ✓ (Undo unavailable — already undone)</Badge>
                )}

                {isVerifiedMutation &&
                  !proposal.undo_snapshot_id &&
                  proposal.restoration_status !== "restored_and_verified" && (
                    <Text variant="bodyXs" tone="subdued">
                      Undo unavailable (original snapshot metadata not recorded)
                    </Text>
                  )}
              </InlineStack>
            </BlockStack>
          </Box>
        </BlockStack>
      </Card>

      <ProposalDetailsModal
        open={detailsOpen}
        onClose={() => setDetailsOpen(false)}
        proposal={proposal}
        onDecision={onDecision}
        isLoading={isLoading}
      />

      <UndoComparisonModal
        open={undoOpen}
        onClose={() => setUndoOpen(false)}
        snapshotId={proposal.undo_snapshot_id}
        onRestorationProposalCreated={onRestorationProposalCreated}
      />
    </>
  );
}
