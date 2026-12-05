/* eslint-disable react/prop-types */
import { useState, useEffect } from "react";
import {
  Modal,
  BlockStack,
  InlineStack,
  Text,
  Box,
  Badge,
  Banner,
  Divider,
  Spinner,
} from "@shopify/polaris";
import { previewUndoSnapshot, restoreUndoSnapshot } from "../../api/proposals";
import { getProposalFieldLabel } from "../../utils/proposalFormatters";
import { FormattedProposalContent } from "./FormattedProposalContent";

function formatFieldValueForDisplay(fieldKey, val) {
  if (Array.isArray(val)) {
    return val.join(", ");
  }
  return String(val || "");
}

function isHtmlField(fieldKey, val) {
  return (
    (fieldKey === "descriptionHtml" || fieldKey === "description") &&
    /<\/?[a-z][a-z0-9]*(?:\s[^>]*)?>/i.test(String(val || ""))
  );
}

export function UndoComparisonModal({
  open,
  onClose,
  snapshotId,
  onRestorationProposalCreated,
}) {
  const [preview, setPreview] = useState(null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);
  const [acknowledgeConflict, setAcknowledgeConflict] = useState(false);

  useEffect(() => {
    if (!open || !snapshotId) {
      setPreview(null);
      setError(null);
      setAcknowledgeConflict(false);
      return;
    }
    let mounted = true;
    setLoading(true);
    setError(null);
    previewUndoSnapshot(snapshotId)
      .then((res) => {
        if (mounted) setPreview(res);
      })
      .catch((err) => {
        if (mounted) {
          setError(err?.message || "Unable to load live Shopify comparison for Undo.");
        }
      })
      .finally(() => {
        if (mounted) setLoading(false);
      });
    return () => {
      mounted = false;
    };
  }, [open, snapshotId]);

  const handleRestore = async () => {
    if (!snapshotId || submitting || loading) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await restoreUndoSnapshot(snapshotId, {
        forceOverride: acknowledgeConflict,
      });
      onRestorationProposalCreated?.(res?.proposal, res?.preview);
      onClose?.();
    } catch (err) {
      const msg = err?.message || "Unable to prepare restoration proposal.";
      if (msg.toLowerCase().includes("changed after the original update")) {
        setAcknowledgeConflict(true);
      }
      setError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const changedFields = Array.isArray(preview?.changed_fields)
    ? preview.changed_fields
    : [];

  return (
    <Modal
      open={open}
      onClose={() => {
        if (!submitting) onClose?.();
      }}
      title="Undo Product Changes"
      size="large"
      primaryAction={{
        content: submitting
          ? "Preparing Restoration..."
          : preview?.conflict_detected && acknowledgeConflict
          ? "Confirm & Prepare Restoration"
          : "Restore Previous Details",
        onAction: handleRestore,
        loading: submitting,
        disabled: loading || submitting || !preview || changedFields.length === 0,
      }}
      secondaryActions={[
        {
          content: "Cancel",
          onAction: () => {
            if (!submitting) onClose?.();
          },
          disabled: submitting,
        },
      ]}
    >
      <Modal.Section>
        <BlockStack gap="400">
          {error && (
            <Banner tone="critical" onDismiss={() => setError(null)}>
              {error}
            </Banner>
          )}

          {loading ? (
            <Box padding="400">
              <InlineStack gap="200" align="center" blockAlign="center">
                <Spinner size="small" accessibilityLabel="Loading live Shopify details" />
                <Text variant="bodySm" tone="subdued">
                  Fetching live Shopify product details for comparison...
                </Text>
              </InlineStack>
            </Box>
          ) : preview ? (
            <>
              <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                <BlockStack gap="050">
                  <Text variant="headingMd" as="h3">
                    {preview.product_title}
                  </Text>
                  {preview.product_handle && (
                    <Text variant="bodyXs" tone="subdued">
                      /{preview.product_handle}
                    </Text>
                  )}
                </BlockStack>
                <Badge tone="info">{changedFields.length} changed field(s)</Badge>
              </InlineStack>

              {preview.conflict_detected && (
                <Banner tone="warning">
                  Live Shopify values changed after this update ({(preview.conflict_fields || []).join(", ")}). Automatic restoration is blocked until you review the differences and confirm preparing a restoration proposal.
                </Banner>
              )}

              <Banner tone="info">
                Clicking Restore Previous Details prepares a restoration proposal that requires your approval before updating live Shopify.
              </Banner>

              {/* A. PREVIOUS DETAILS — Yellow warning-subdued Polaris styling */}
              <Box
                padding="300"
                background="bg-surface-warning-subdued"
                borderRadius="200"
                borderWidth="025"
                borderColor="border-warning"
              >
                <BlockStack gap="300">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text variant="headingSm" as="h4">
                      PREVIOUS DETAILS
                    </Text>
                    <Badge tone="warning" size="small">
                      Before Approved Update
                    </Badge>
                  </InlineStack>
                  <Divider />
                  {changedFields.map((fieldKey) => {
                    const rawVal = preview.previous_details?.[fieldKey];
                    const displayStr = formatFieldValueForDisplay(fieldKey, rawVal);
                    return (
                      <BlockStack key={`prev-${fieldKey}`} gap="100">
                        <Text variant="bodyXs" fontWeight="bold">
                          {getProposalFieldLabel(fieldKey)}:
                        </Text>
                        <FormattedProposalContent
                          text={displayStr}
                          html={isHtmlField(fieldKey, displayStr) ? displayStr : null}
                          emptyText="Empty before update"
                        />
                      </BlockStack>
                    );
                  })}
                </BlockStack>
              </Box>

              {/* B. CURRENT DETAILS — Blue info-subdued Polaris styling */}
              <Box
                padding="300"
                background="bg-surface-info-subdued"
                borderRadius="200"
                borderWidth="025"
                borderColor="border-info"
              >
                <BlockStack gap="300">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text variant="headingSm" as="h4">
                      CURRENT DETAILS
                    </Text>
                    <Badge tone="info" size="small">
                      Live on Shopify
                    </Badge>
                  </InlineStack>
                  <Divider />
                  {changedFields.map((fieldKey) => {
                    const rawVal = preview.current_details?.[fieldKey];
                    const displayStr = formatFieldValueForDisplay(fieldKey, rawVal);
                    return (
                      <BlockStack key={`curr-${fieldKey}`} gap="100">
                        <Text variant="bodyXs" fontWeight="bold">
                          {getProposalFieldLabel(fieldKey)}:
                        </Text>
                        <FormattedProposalContent
                          text={displayStr}
                          html={isHtmlField(fieldKey, displayStr) ? displayStr : null}
                          emptyText="Empty on Shopify"
                        />
                      </BlockStack>
                    );
                  })}
                </BlockStack>
              </Box>
            </>
          ) : null}
        </BlockStack>
      </Modal.Section>
    </Modal>
  );
}
