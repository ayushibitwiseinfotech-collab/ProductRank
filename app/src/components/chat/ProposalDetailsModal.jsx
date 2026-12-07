/* eslint-disable react/prop-types */
import {
  Modal,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  Badge,
  Divider,
  Box,
  Icon,
  Thumbnail,
} from "@shopify/polaris";
import { NoteIcon, AutomationIcon, ImageIcon } from "@shopify/polaris-icons";
import {
  normalizeProposalFields,
  getProposalStatusMeta,
} from "../../utils/proposalFormatters";
import { FormattedProposalContent } from "./FormattedProposalContent";

function FormattedFieldValue({ text, html, emptyText, tone = "base" }) {
  return <FormattedProposalContent text={text} html={html} emptyText={emptyText} tone={tone} />;
}

export function ProposalDetailsModal({
  open,
  onClose,
  proposal,
  onDecision,
  isLoading,
}) {
  if (!proposal) return null;

  const proposalId = proposal.proposal_id || proposal.id || proposal._id;
  const productTitle =
    proposal.product_title ||
    proposal.product?.title ||
    proposal.current_values?.title ||
    proposal.title ||
    "Untitled Product";

  const statusMeta = getProposalStatusMeta(proposal);
  const fields = normalizeProposalFields(proposal);

  const handleClose = () => {
    if (!isLoading) {
      onClose?.();
    }
  };

  const handleDecision = async (approved) => {
    if (isLoading || typeof onDecision !== "function") {
      return;
    }

    const succeeded = await onDecision({
      approved,
      proposalId,
    });

    if (succeeded === true) {
      onClose?.();
    }
  };

  const primaryAction = statusMeta.isPending
    ? {
        content: "Approve",
        tone: "success",
        onAction: () => handleDecision(true),
        loading: isLoading,
        disabled: isLoading,
      }
    : {
        content: "Close",
        onAction: handleClose,
      };

  const secondaryActions = statusMeta.isPending
    ? [
        {
          content: "Reject",
          tone: "critical",
          destructive: true,
          onAction: () => handleDecision(false),
          disabled: isLoading,
        },
        {
          content: "Close",
          onAction: handleClose,
          disabled: isLoading,
        },
      ]
    : [];

  return (
    <Modal
      open={open}
      onClose={handleClose}
      title="Proposal Details"
      size="large"
      primaryAction={primaryAction}
      secondaryActions={secondaryActions}
    >
      <Modal.Section>
        <BlockStack gap="400">
          {/* Product Header */}
          <Box
            padding="300"
            background="bg-surface-secondary"
            borderRadius="200"
          >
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
                  <Text variant="headingMd" as="h2">
                    {productTitle}
                  </Text>
                </BlockStack>
              </InlineStack>

              <Badge
                tone={statusMeta.tone}
                progress={statusMeta.progress}
              >
                {statusMeta.label}
              </Badge>
            </InlineStack>
          </Box>

          <Divider />

          {/* Field-by-Field Two-Column Comparison */}
          {fields.length === 0 ? (
            <Box
              padding="400"
              background="bg-surface-secondary"
              borderRadius="200"
            >
              <Text variant="bodyMd" tone="subdued" alignment="center">
                No field changes are available for this proposal.
              </Text>
            </Box>
          ) : (
            <BlockStack gap="400">
              {fields.map((field) => (
                <Box
                  key={field.key}
                  padding="300"
                  background="bg-surface-secondary"
                  borderRadius="200"
                >
                  <BlockStack gap="300">
                    <InlineStack align="space-between" blockAlign="center">
                      <Text variant="headingSm" as="h3">
                        {field.label}
                      </Text>
                      <Badge tone="info" size="small">
                        {field.label}
                      </Badge>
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
                                  {`Image ${imgIdx + 1}`}
                                </Text>
                              </InlineStack>
                              <InlineGrid columns={{ xs: 1, md: 2 }} gap="300">
                                <Box
                                  padding="300"
                                  background="bg-surface-critical-subdued"
                                  borderRadius="200"
                                  borderWidth="025"
                                  borderColor="border-critical"
                                >
                                  <BlockStack gap="150">
                                    <Text variant="bodyXs" fontWeight="bold" tone="critical">
                                      BEFORE
                                    </Text>
                                    <Text variant="bodySm" tone="subdued">
                                      {imgItem.before_alt ? imgItem.before_alt : "No existing value in Shopify"}
                                    </Text>
                                  </BlockStack>
                                </Box>
                                <Box
                                  padding="300"
                                  background="bg-surface-success-subdued"
                                  borderRadius="200"
                                  borderWidth="025"
                                  borderColor="border-success"
                                >
                                  <BlockStack gap="150">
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
                    ) : (
                      /* Responsive Two-Column Comparison: Side-by-side on md+, stacked on xs */
                      <InlineGrid columns={{ xs: 1, md: 2 }} gap="300">
                        {/* LEFT SIDE — BEFORE (Red visual treatment) */}
                        <Box
                          padding="300"
                          background="bg-surface-critical-subdued"
                          borderRadius="200"
                          borderWidth="025"
                          borderColor="border-critical"
                        >
                          <BlockStack gap="150">
                            <Text
                              variant="bodyXs"
                              fontWeight="bold"
                              tone="critical"
                            >
                              BEFORE
                            </Text>
                            <FormattedFieldValue
                              text={field.before}
                              html={field.beforeHtml}
                              emptyText="No existing value in Shopify"
                            />
                          </BlockStack>
                        </Box>

                        {/* RIGHT SIDE — AFTER (Green visual treatment) */}
                        <Box
                          padding="300"
                          background="bg-surface-success-subdued"
                          borderRadius="200"
                          borderWidth="025"
                          borderColor="border-success"
                        >
                          <BlockStack gap="150">
                            <Text
                              variant="bodyXs"
                              fontWeight="bold"
                              tone="success"
                            >
                              AFTER
                            </Text>
                            <FormattedFieldValue
                              text={field.after}
                              html={field.afterHtml}
                              emptyText="No proposed value available"
                            />
                          </BlockStack>
                        </Box>
                      </InlineGrid>
                    )}

                    {/* WHY THIS CHANGE */}
                    <Box
                      padding="200"
                      background="bg-surface"
                      borderRadius="150"
                    >
                      <BlockStack gap="100">
                        <InlineStack gap="100" blockAlign="center">
                          <Icon source={AutomationIcon} tone="success" />
                          <Text variant="bodyXs" fontWeight="bold" tone="subdued">
                            WHY THIS CHANGE
                          </Text>
                        </InlineStack>
                        <Text variant="bodySm" tone="subdued">
                          {field.reason}
                        </Text>
                      </BlockStack>
                    </Box>
                  </BlockStack>
                </Box>
              ))}
            </BlockStack>
          )}
        </BlockStack>
      </Modal.Section>
    </Modal>
  );
}
