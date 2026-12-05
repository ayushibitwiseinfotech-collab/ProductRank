/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import {
  Box,
  InlineStack,
  InlineGrid,
  BlockStack,
  Text,
  Badge,
  Banner,
  Divider,
  Icon,
} from "@shopify/polaris";
import {
  AutomationIcon,
  PersonIcon,
  AlertCircleIcon,
  StoreIcon,
  ReplayIcon,
  DeleteIcon,
} from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";
import { MarkdownContent } from "./MarkdownContent";
import { ProductInspectionCard } from "./ProductInspectionCard";
import { AuditProductCard } from "./AuditProductCard";
import { ProposalCard } from "./ProposalCard";
import {
  getGeneratedImageBlob,
  getGeneratedImageUploadStatus,
  getMessageAuditDetails,
  uploadGeneratedImageToShopify,
  verifyGeneratedImageUpload,
  undoGeneratedImageUpload,
} from "../../api/agentChat.js";


function GeneratedImageCard({
  image,
  onRegenerate,
  disabled,
}) {
  const [imageUrl, setImageUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [uploading, setUploading] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [undoing, setUndoing] = useState(false);
  const [statusChecked, setStatusChecked] = useState(false);
  const [actionError, setActionError] = useState("");
  const [actionNotice, setActionNotice] = useState("");

  const [uploadState, setUploadState] = useState({
    status: "none",
    undoAvailable: false,
    canUpload: false,
    statusLabel: "Checking upload status...",
    auditId: null,
    productId: null,
    productTitle: null,
    mediaId: null,
    featuredImageVerified: false,
    reviewReason: null,
  });

  const boundProductId = String(
    image?.shopify_product_gid || image?.shopify_product_id || image?.product_id || ""
  ).trim();
  const boundProductTitle = String(image?.product_title || "").trim();

  const refreshUploadStatus = async () => {
    const statusRes = await getGeneratedImageUploadStatus(image?.id);

    if (!statusRes) {
      throw new Error("Could not verify the Shopify upload status.");
    }

    setUploadState({
      status: statusRes.status || "manual_review",
      undoAvailable: Boolean(statusRes.undo_available),
      canUpload:
        ["none", "released"].includes(statusRes.status) &&
        statusRes.can_upload === true &&
        !(statusRes.status === "released" && Boolean(statusRes.media_id)),
      statusLabel: statusRes.status_label || "Upload status requires review",
      auditId: statusRes.audit_id || null,
      productId: statusRes.product_id || null,
      productTitle: statusRes.product_title || null,
      mediaId: statusRes.media_id || null,
      featuredImageVerified: statusRes.featured_image_verified === true,
      reviewReason: statusRes.review_reason || null,
      canVerify:
        Boolean(statusRes.can_verify) ||
        (["verification_pending", "manual_review", "reordering"].includes(statusRes.status) &&
          Boolean(statusRes.media_id)),
    });

    setStatusChecked(true);
    return statusRes;
  };

  useEffect(() => {
    let cancelled = false;
    let objectUrl = "";

    async function loadImage() {
      setLoading(true);
      setError("");
      setImageUrl("");

      try {
        const blob = await getGeneratedImageBlob(image?.id);

        if (!blob.type.startsWith("image/")) {
          throw new Error("The server did not return a valid image.");
        }

        objectUrl = URL.createObjectURL(blob);

        if (!cancelled) {
          setImageUrl(objectUrl);
        } else {
          URL.revokeObjectURL(objectUrl);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err.message || "Could not load the generated image.");
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }

    async function loadUploadStatus() {
      try {
        const statusRes = await getGeneratedImageUploadStatus(image?.id);

        if (!cancelled && statusRes) {
          setUploadState({
            status: statusRes.status || "manual_review",
            undoAvailable: Boolean(statusRes.undo_available),
            canUpload:
              ["none", "released"].includes(statusRes.status) &&
              statusRes.can_upload === true &&
              !(statusRes.status === "released" && Boolean(statusRes.media_id)),
            statusLabel:
              statusRes.status_label || "Upload status requires review",
            auditId: statusRes.audit_id || null,
            productId: statusRes.product_id || null,
            productTitle: statusRes.product_title || null,
            mediaId: statusRes.media_id || null,
            featuredImageVerified: statusRes.featured_image_verified === true,
            reviewReason: statusRes.review_reason || null,
            canVerify:
              Boolean(statusRes.can_verify) ||
              (["verification_pending", "manual_review", "reordering"].includes(statusRes.status) &&
                Boolean(statusRes.media_id)),
          });
          setStatusChecked(true);
        }
      } catch {
        if (!cancelled) {
          setActionError(
            "Could not verify the previous upload status. Upload is disabled for safety."
          );
        }
      }
    }

    if (image?.id) {
      loadImage();
      loadUploadStatus();
    } else {
      setLoading(false);
      setError("Generated image information is missing.");
    }

    return () => {
      cancelled = true;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [image?.id]);

  const handleUploadToShopify = async () => {
    setActionError("");
    setActionNotice("");

    if (!boundProductId) {
      setActionError(
        "This image is not linked to a Shopify product. Generate it again after selecting a product."
      );
      return;
    }

    if (
      !statusChecked ||
      !uploadState.canUpload ||
      !["none", "released"].includes(uploadState.status)
    ) {
      setActionError(
        "The upload status does not permit another upload. Refresh the status before proceeding."
      );
      return;
    }

    setUploading(true);

    // Lock the button immediately to prevent repeated clicks.
    setUploadState((prev) => ({
      ...prev,
      canUpload: false,
      statusLabel: "Upload request in progress...",
    }));

    try {
      const res = await uploadGeneratedImageToShopify(image?.id, {
        productId: boundProductId,
        approved: true,
        altText: image?.prompt || "",
      });

      // Never show success unless Shopify confirms the image is first.
      if (
        res?.status !== "applied" ||
        res?.featured_image_verified !== true
      ) {
        try {
          await refreshUploadStatus();
        } catch {
          setStatusChecked(false);
        }

        setUploadState((prev) => ({
          ...prev,
          canUpload: false,
          undoAvailable: false,
          status: "manual_review",
          statusLabel: "Main image verification is incomplete - do not retry",
        }));

        setActionError(
          "Shopify did not confirm the generated image as the main image. Manual review is required. Do not upload this image again."
        );
        return;
      }

      setUploadState({
        status: "applied",
        undoAvailable: res.undo_available === true,
        canUpload: false,
        statusLabel: "Approved and verified as the main image",
        auditId: res.audit_id || null,
        productId: res.product_id || boundProductId,
        productTitle: res.product_title || boundProductTitle,
        mediaId: res.media_id || null,
        featuredImageVerified: true,
        reviewReason: null,
      });

      setActionNotice(
        "Your new product image is live! It's now the main image in your Shopify gallery."
      );
    } catch (err) {
      // Never automatically retry a mutation whose result is uncertain.
      // First check if Shopify actually applied & set the main image.
      try {
        const refreshed = await refreshUploadStatus();
        if (
          refreshed?.status === "applied" &&
          refreshed?.featured_image_verified === true
        ) {
          setActionError("");
          setActionNotice(
            "Success — Verified in Shopify as the main product image."
          );
          return;
        }
        if (
          ["verification_pending", "manual_review", "reordering"].includes(
            refreshed?.status
          ) &&
          refreshed?.media_id
        ) {
          // Single clear status banner is rendered via uploadState; avoid duplicate error banners.
          setActionError("");
          return;
        }
      } catch {
        setStatusChecked(false);
        setUploadState((prev) => ({
          ...prev,
          canUpload: false,
          statusLabel: "Temporary connection issue - do not retry upload",
        }));
      }
      setActionError(
        err?.message ||
        "Upload result could not be confirmed. Check the upload status before taking further action."
      );
    } finally {
      setUploading(false);
    }
  };

  const handleVerifyUpload = async () => {
    setActionError("");
    setActionNotice("");
    if (!image?.id || verifying) return;
    setVerifying(true);
    try {
      const res = await verifyGeneratedImageUpload(image.id);
      setUploadState((prev) => ({
        ...prev,
        status: res?.status || prev.status,
        undoAvailable: res?.undo_available === true,
        canUpload: false,
        canVerify: Boolean(res?.can_verify),
        featuredImageVerified: res?.featured_image_verified === true,
        reviewReason:
          res?.status === "applied" ? null : res?.message || prev.reviewReason,
        statusLabel:
          res?.status === "applied" && res?.featured_image_verified === true
            ? "Success — Verified in Shopify"
            : res?.status === "verification_pending"
            ? "Verification pending - retry verification without re-uploading"
            : res?.message || prev.statusLabel,
      }));
      if (res?.status === "applied" && res?.featured_image_verified === true) {
        setActionNotice(
          res?.message || "Success — Verified in Shopify as the main product image."
        );
      }
    } catch (err) {
      setActionError(
        err?.message ||
          "Verification pending: could not reach Shopify to confirm the main image."
      );
    } finally {
      setVerifying(false);
    }
  };

  const handleUndoUpload = async () => {
    setActionError("");
    setActionNotice("");

    if (!uploadState.auditId || !uploadState.undoAvailable) {
      setActionError("A confirmed upload audit reference is required for Undo.");
      return;
    }

    setUndoing(true);

    try {
      const res = await undoGeneratedImageUpload(uploadState.auditId);

      setUploadState((prev) => ({
        ...prev,
        status: "undone",
        undoAvailable: false,
        canUpload: false,
        statusLabel: res?.status_label || "Undone",
      }));

      setActionNotice(
        "Removed the exact uploaded image from the Shopify gallery. The original generated image is preserved."
      );
    } catch (err) {
      setActionError(
        err?.message ||
        "Undo result could not be confirmed. Refresh the upload status before trying again."
      );

      try {
        await refreshUploadStatus();
      } catch {
        setActionError(
          "Undo result could not be confirmed, and the latest status is unavailable. Do not repeat the action until it has been checked."
        );
      }
    } finally {
      setUndoing(false);
    }
  };

  const statusBadge =
    uploadState.status === "undone" ? (
      <Badge tone="info">Undone</Badge>
    ) : uploadState.status === "applied" &&
      uploadState.featuredImageVerified ? (
      <Badge tone="success">Success — Verified in Shopify</Badge>
    ) : uploadState.status === "verification_pending" ? (
      <Badge tone="attention">Verification pending</Badge>
    ) : uploadState.status === "pending" ||
      uploadState.status === "manual_review" ||
      (uploadState.status === "applied" && !uploadState.featuredImageVerified) ? (
      <Badge tone="warning">Needs verification</Badge>
    ) : uploadState.undoAvailable ? (
      <Badge tone="success">Undo available</Badge>
    ) : uploadState.status === "rejected" ? (
      <Badge tone="critical">Upload rejected</Badge>
    ) : null;

  const uploadBlocked =
    disabled ||
    uploading ||
    verifying ||
    undoing ||
    !boundProductId ||
    !statusChecked ||
    !uploadState.canUpload ||
    !["none", "released"].includes(uploadState.status);

  return (
    <BlockStack gap="200">
      {loading && (
        <Text variant="bodySm" tone="subdued">
          Loading generated image...
        </Text>
      )}

      {error && (
        <Banner tone="critical">
          <Text variant="bodySm">{error}</Text>
        </Banner>
      )}

      {imageUrl && (
        <>
          <Box borderRadius="200" overflow="hidden">
            <img
              src={imageUrl}
              alt={image?.prompt || "AI-generated image"}
              style={{
                display: "block",
                width: "100%",
                maxWidth: "320px",
                maxHeight: "240px",
                height: "auto",
                objectFit: "contain",
                borderRadius: "8px",
              }}
            />
          </Box>

          <InlineStack gap="200" wrap blockAlign="center">
            <ActionButton
              kind="secondary"
              size="slim"
              onClick={() => {
                const link = document.createElement("a");
                link.href = imageUrl;
                link.download = "productrank-generated-image.png";
                document.body.appendChild(link);
                link.click();
                link.remove();
              }}
            >
              Download Image
            </ActionButton>

            {onRegenerate && (
              <ActionButton
                kind="secondary"
                size="slim"
                icon={ReplayIcon}
                disabled={disabled || uploading || undoing}
                onClick={onRegenerate}
              >
                Regenerate
              </ActionButton>
            )}

            {statusBadge}
          </InlineStack>

          <Box
            padding="300"
            background="bg-surface-secondary"
            borderRadius="200"
          >
            <BlockStack gap="200">
              <Text variant="bodySm" fontWeight="semibold">
                Shopify product gallery
              </Text>

              {boundProductId ? (
                <BlockStack gap="050">
                  <Text variant="bodySm" fontWeight="medium">
                    {boundProductTitle || "Selected Shopify product"}
                  </Text>
                  <Text variant="bodySm" tone="subdued">
                    Product ID: {boundProductId}
                  </Text>
                </BlockStack>
              ) : (
                <Banner tone="critical">
                  <Text variant="bodySm">
                    No Shopify product is bound to this generated image.
                    Generate a new image after selecting a product.
                  </Text>
                </Banner>
              )}

              <Text variant="bodySm" tone="subdued">
                {uploadState.statusLabel}
              </Text>

              <InlineStack gap="200" wrap blockAlign="center">
                <ActionButton
                  kind="primary"
                  size="slim"
                  loading={uploading}
                  disabled={uploadBlocked}
                  onClick={handleUploadToShopify}
                >
                  {uploading
                    ? "Uploading..."
                    : uploadState.status === "applied" &&
                      uploadState.featuredImageVerified
                      ? "? Approved & Set as Main Image"
                      : "Approve & Upload to Shopify"}
                </ActionButton>

                {uploadState.canVerify && uploadState.mediaId && (
                  <ActionButton
                    kind="secondary"
                    size="slim"
                    loading={verifying}
                    disabled={disabled || uploading || verifying || undoing}
                    onClick={handleVerifyUpload}
                  >
                    {verifying ? "Verifying..." : "Retry verification"}
                  </ActionButton>
                )}

                {uploadState.undoAvailable && uploadState.auditId ? (
                  <ActionButton
                    kind="secondary"
                    size="slim"
                    loading={undoing}
                    disabled={disabled || uploading || undoing}
                    onClick={handleUndoUpload}
                  >
                    {undoing ? "Undoing..." : "Undo"}
                  </ActionButton>
                ) : uploadState.status === "undone" ? (
                  <ActionButton kind="secondary" size="slim" disabled>
                    âœ“ Undone
                  </ActionButton>
                ) : uploadState.status === "applied" ? (
                  <ActionButton kind="secondary" size="slim" disabled>
                    Undo unavailable
                  </ActionButton>
                ) : null}
              </InlineStack>

              {(uploadState.status === "verification_pending" ||
                uploadState.status === "manual_review" ||
                (uploadState.status === "applied" &&
                  !uploadState.featuredImageVerified)) && (
                <Banner tone="warning">
                  <Text variant="bodySm">
                    {uploadState.reviewReason ||
                      "Verification pending: the image was uploaded, but its main-image position is not confirmed yet. Use Retry verification without re-uploading."}
                  </Text>
                </Banner>
              )}

              {actionError && (
                <Banner tone="critical">
                  <Text variant="bodySm">{actionError}</Text>
                </Banner>
              )}

              {actionNotice && (
                <Banner tone="success">
                  <Text variant="bodySm">{actionNotice}</Text>
                </Banner>
              )}
            </BlockStack>
          </Box>
        </>
      )}
    </BlockStack>
  );
}

export function MessageItem({
  conversationId = null,
  message,
  products = [],
  inlineProposals = [],
  onActionClick,
  onProductAction,
  onViewDetails,
  onDecision,
  onRestorationProposalCreated,
  onDeleteMessage,
  isLoading = false,
  confirmingProposalId = null,
  disabled,
  suppressAuditResults = false,
  namesOnly = false,
}) {
  const [visibleLimit, setVisibleLimit] = useState(10);
  const [isHydrated, setIsHydrated] = useState(false);
  const [loadedAuditItems, setLoadedAuditItems] = useState(null);
  const [auditDetailMeta, setAuditDetailMeta] = useState(null);
  const [loadingAuditDetails, setLoadingAuditDetails] = useState(false);
  const [auditDetailError, setAuditDetailError] = useState("");

  useEffect(() => {
    setIsHydrated(true);
  }, []);

  const isMerchant = message.role === "merchant";
  const isError = Boolean(message.isError);
  const timeStr =
    isHydrated && message.created_at
      ? new Date(message.created_at).toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
        })
      : "";

  const msgId = message.id || message._id;
  const isWelcomeMessage = msgId === "welcome-msg";

  const embeddedAuditResults =
    !isMerchant && !suppressAuditResults
      ? Array.isArray(message.result?.audit_results)
        ? message.result.audit_results
        : Array.isArray(message.result?.candidates)
        ? message.result.candidates
        : null
      : null;

  const rawAuditResults = embeddedAuditResults ?? loadedAuditItems;
  const hasDeferredAuditDetails =
    !isMerchant &&
    !suppressAuditResults &&
    !rawAuditResults &&
    Boolean(message.result?.has_audit_details);

  const targetConvId =
    conversationId || message.result?.audit_detail_ref?.conversation_id || "";
  const targetMsgId =
    msgId || message.result?.audit_detail_ref?.message_id || "";

  const loadAuditDetails = async (pageNum = 1, { append = false } = {}) => {
    if (!targetConvId || !targetMsgId || loadingAuditDetails) return;
    setLoadingAuditDetails(true);
    setAuditDetailError("");
    try {
      const res = await getMessageAuditDetails(targetConvId, targetMsgId, {
        page: pageNum,
        limit: 20,
      });
      const nextItems = Array.isArray(res?.items) ? res.items : [];
      setLoadedAuditItems((prev) =>
        append && Array.isArray(prev) ? [...prev, ...nextItems] : nextItems
      );
      setAuditDetailMeta({
        total: res?.total ?? nextItems.length,
        page: res?.page ?? pageNum,
        total_pages: res?.total_pages ?? 1,
        has_more: Boolean(res?.has_more),
      });
      if (append) {
        setVisibleLimit((prev) => prev + nextItems.length);
      } else {
        setVisibleLimit(20);
      }
    } catch (err) {
      setAuditDetailError(
        err?.message || "Unable to load detailed audit results. Please retry."
      );
    } finally {
      setLoadingAuditDetails(false);
    }
  };

  const isNamesOnly =
    namesOnly || message.result?.display_mode === "names_only";

  const resultTitle = message.result?.title || "Audit Results";
  const filterLabel =
    message.result?.issue_filter || message.result?.filterField || "";

  // Summary counts
  const totalInspected =
    message.result?.audit_summary?.total_products ??
    message.result?.catalog_summary?.total_products ??
    message.result?.total_products ??
    null;

  const affectedCount = rawAuditResults
    ? (auditDetailMeta?.total ?? rawAuditResults.length)
    : (message.result?.audit_summary?.products_with_issues ??
       message.result?.catalog_summary?.products_with_issues ??
       null);

  return (
    <Box paddingBlock="100">
      <InlineStack
        align={isMerchant ? "end" : "start"}
        blockAlign="start"
        gap="200"
      >
        {!isMerchant && (
          <Box
            background={isError ? "bg-surface-critical-subdued" : "bg-surface-success-subdued"}
            padding="150"
            borderRadius="full"
          >
            {isError ? (
              <Icon source={AlertCircleIcon} tone="critical" />
            ) : (
              <Icon source={AutomationIcon} tone="success" />
            )}
          </Box>
        )}

        <Box
          maxWidth="85%"
          borderRadius="300"
          borderWidth="025"
          borderColor={isMerchant ? "border-info" : isError ? "border-critical" : "border"}
          background={
            isMerchant
              ? "bg-surface-info-subdued"
              : isError
              ? "bg-surface-critical-subdued"
              : "bg-surface"
          }
          padding="400"
        >
          <BlockStack gap="300">
              <InlineStack align="space-between" blockAlign="center" gap="200">
                <InlineStack gap="150" blockAlign="center">
                  <Text variant="bodyXs" fontWeight="bold" tone="subdued">
                    {isMerchant ? "Merchant" : "ProductRank Agent"}
                  </Text>
                  {!isMerchant && (
                    <Badge tone="success" size="small">
                      Verified AI
                    </Badge>
                  )}
                </InlineStack>

                <InlineStack gap="150" blockAlign="center">
                  {timeStr && (
                    <Text variant="bodyXs" tone="subdued">
                      {timeStr}
                    </Text>
                  )}
                  {!isWelcomeMessage && onDeleteMessage && (
                    <ActionButton
                      size="micro"
                      kind="critical"
                      icon={DeleteIcon}
                      accessibilityLabel="Delete message"
                      disabled={disabled}
                      onClick={() => onDeleteMessage(msgId)}
                    />
                  )}
                </InlineStack>
              </InlineStack>

              {/* Main message content: Product Inspection Card OR Markdown Content */}
              {!isMerchant &&
              message.result?.task_type === "actual_image_generation_completed" ? (
                <BlockStack gap="200">
                  <MarkdownContent
                    content={message.content}
                    tone={isError ? "critical" : "base"}
                  />
                  <GeneratedImageCard
                    image={message.result?.image}
                    products={products}
                    disabled={disabled || isLoading}
                    onRegenerate={
                      onActionClick && message.result?.image?.prompt
                        ? () => {
                            const regenProductId =
                              message.result?.image?.shopify_product_gid ||
                              message.result?.image?.shopify_product_id ||
                              message.result?.image?.product_id ||
                              "";
                            return onActionClick(
                              message.result.image.prompt,
                              regenProductId
                                ? {
                                    scope: "specific_product",
                                    product_ids: [regenProductId],
                                    target_fields: ["image"],
                                  }
                                : { target_fields: ["image"] }
                            );
                          }
                        : undefined
                    }
                  />
                </BlockStack>
              ) : !isMerchant &&
              message.result?.task_type === "inspect_product" ? (
                <ProductInspectionCard
                  result={message.result}
                  onActionClick={onActionClick}
                />
              ) : (
                <MarkdownContent
                  content={message.content}
                  tone={isError ? "critical" : "base"}
                />
              )}

              {/* Retry button for recoverable errors */}
              {isError && message.retryText && onActionClick && (
                <InlineStack align="start">
                  <ActionButton
                    size="slim"
                    kind="secondary"
                    icon={ReplayIcon}
                    disabled={disabled}
                    onClick={() => onActionClick(message.retryText, message.retryOptions)}
                  >
                    Retry
                  </ActionButton>
                </InlineStack>
              )}

              {/* Task Confirmation Structured Status Card */}
              {!isMerchant && message.result?.task_confirmation && (
                <Box
                  padding="300"
                  background={
                    message.result.task_confirmation.confirmation_status === "Confirmation failed"
                      ? "bg-surface-critical-subdued"
                      : "bg-surface-secondary"
                  }
                  borderRadius="200"
                >
                  <BlockStack gap="200">
                    <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                      <Text variant="headingSm" as="h4">
                        Task Confirmation
                      </Text>
                      <InlineStack gap="150" wrap>
                        <Badge
                          tone={
                            message.result.task_confirmation.confirmation_status === "Confirmation failed"
                              ? "critical"
                              : message.result.task_confirmation.confirmation_status === "Declined"
                              ? "warning"
                              : "success"
                          }
                          size="small"
                        >
                          {message.result.task_confirmation.confirmation_status}
                        </Badge>
                        <Badge
                          tone={
                            message.result.task_confirmation.execution_status === "Applied"
                              ? "success"
                              : message.result.task_confirmation.execution_status === "Execution failed"
                              ? "critical"
                              : "info"
                          }
                          size="small"
                        >
                          Execution: {message.result.task_confirmation.execution_status}
                        </Badge>
                        <Badge
                          tone={
                            message.result.task_confirmation.verification_status === "Verified"
                              ? "success"
                              : message.result.task_confirmation.verification_status === "Failed"
                              ? "critical"
                              : message.result.task_confirmation.verification_status === "Verification pending"
                              ? "warning"
                              : "info"
                          }
                          size="small"
                        >
                          Verification: {message.result.task_confirmation.verification_status}
                        </Badge>
                      </InlineStack>
                    </InlineStack>

                    <InlineGrid columns={{ xs: 1, sm: 2 }} gap="150">
                      <Text variant="bodyXs">
                        <strong>Task:</strong> {message.result.task_confirmation.task_name}
                      </Text>
                      {message.result.task_confirmation.task_id && (
                        <Text variant="bodyXs" tone="subdued">
                          <strong>Task ID:</strong> {message.result.task_confirmation.task_id}
                        </Text>
                      )}
                      {message.result.task_confirmation.product_title && (
                        <Text variant="bodyXs">
                          <strong>Product:</strong> {message.result.task_confirmation.product_title}
                        </Text>
                      )}
                      <Text variant="bodyXs" tone="subdued">
                        <strong>Operation:</strong> {message.result.task_confirmation.requested_operation}
                      </Text>
                    </InlineGrid>

                    {message.result.task_confirmation.error && (
                      <Text variant="bodyXs" tone="critical">
                        <strong>Reason:</strong> {message.result.task_confirmation.error}
                      </Text>
                    )}

                    {isError && message.retryDecision && onDecision && (
                      <InlineStack align="start">
                        <ActionButton
                          size="slim"
                          kind="secondary"
                          icon={ReplayIcon}
                          disabled={disabled}
                          onClick={() => onDecision(message.retryDecision)}
                        >
                          Retry Confirmation
                        </ActionButton>
                      </InlineStack>
                    )}
                  </BlockStack>
                </Box>
              )}

              {/* Deferred Audit Summary (On-Demand Details) */}
              {hasDeferredAuditDetails && (
                <Box paddingBlockStart="100">
                  <BlockStack gap="300">
                    <Divider />
                    <Box
                      padding="300"
                      background="bg-surface-secondary"
                      borderRadius="200"
                    >
                      <BlockStack gap="200">
                        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                          <InlineStack gap="150" blockAlign="center">
                            <Icon source={StoreIcon} tone="success" />
                            <Text variant="headingSm" as="h4">
                              {resultTitle}
                            </Text>
                          </InlineStack>
                          <Badge tone="success" size="small">
                            Audit Complete
                          </Badge>
                        </InlineStack>

                        <InlineStack gap="200" wrap>
                          {totalInspected !== null && (
                            <Badge tone="info" size="small">
                              {totalInspected} Inspected
                            </Badge>
                          )}
                          {affectedCount !== null && (
                            <Badge tone={affectedCount > 0 ? "critical" : "success"} size="small">
                              {affectedCount} Issues Identified
                            </Badge>
                          )}
                          {totalInspected !== null && affectedCount !== null && (
                            <Badge tone="success" size="small">
                              {Math.max(0, totalInspected - affectedCount)} Without Issues
                            </Badge>
                          )}
                        </InlineStack>

                        {targetConvId && targetMsgId && (
                          <InlineStack align="start">
                            <ActionButton
                              size="slim"
                              kind="secondary"
                              loading={loadingAuditDetails}
                              disabled={loadingAuditDetails}
                              onClick={() => loadAuditDetails(1)}
                            >
                              View Detailed Results
                            </ActionButton>
                          </InlineStack>
                        )}
                      </BlockStack>
                    </Box>

                    {auditDetailError && (
                      <Banner
                        tone="critical"
                        action={{
                          content: "Retry",
                          onAction: () => loadAuditDetails(1),
                        }}
                      >
                        {auditDetailError}
                      </Banner>
                    )}
                  </BlockStack>
                </Box>
              )}

              {/* Audit Results Section */}
              {rawAuditResults && (
                <Box paddingBlockStart="100">
                  {isNamesOnly ? (
                    /* Names-Only Mode: Simple numbered product-name list without details */
                    <BlockStack gap="200">
                      <Divider />
                      <Text variant="headingSm" as="h4">
                        {resultTitle}
                      </Text>

                      {rawAuditResults.length === 0 ? (
                        <Text variant="bodySm" tone="subdued">
                          No matching products found.
                        </Text>
                      ) : (
                        <BlockStack gap="100">
                          {rawAuditResults.map((product, idx) => {
                            const pTitle =
                              product.product_title ||
                              product.title ||
                              "Untitled product";
                            return (
                              <Text
                                key={product.product_id || idx}
                                variant="bodyMd"
                                as="p"
                              >
                                {idx + 1}. {pTitle}
                              </Text>
                            );
                          })}
                        </BlockStack>
                      )}
                    </BlockStack>
                  ) : (
                    /* Clean Audit Summary + Interactive Per-Product Cards */
                    <BlockStack gap="300">
                      <Divider />
                      <Box
                        padding="300"
                        background="bg-surface-secondary"
                        borderRadius="200"
                      >
                        <BlockStack gap="200">
                          <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                            <InlineStack gap="150" blockAlign="center">
                              <Icon source={StoreIcon} tone="success" />
                              <Text variant="headingSm" as="h4">
                                {resultTitle}
                              </Text>
                            </InlineStack>

                            <InlineStack gap="150" blockAlign="center" wrap>
                              <Badge
                                tone={message.result?.scan_complete === false ? "warning" : "success"}
                                size="small"
                              >
                                {message.result?.scan_complete === false ? "Partial Scan" : "Audit Complete"}
                              </Badge>
                              {filterLabel && (
                                <Badge tone="info" size="small">
                                  {filterLabel.replace(/_/g, " ")}
                                </Badge>
                              )}
                            </InlineStack>
                          </InlineStack>

                          <InlineStack gap="200" wrap>
                            {totalInspected !== null && (
                              <Badge tone="info" size="small">
                                {totalInspected} Inspected
                              </Badge>
                            )}
                            {affectedCount !== null && filterLabel === "ready" ? (
                              <>
                                <Badge tone={affectedCount > 0 ? "success" : "warning"} size="small">
                                  {affectedCount} Ready
                                </Badge>
                                {totalInspected !== null && (
                                  <Badge
                                    tone={totalInspected - affectedCount > 0 ? "critical" : "success"}
                                    size="small"
                                  >
                                    {Math.max(0, totalInspected - affectedCount)} Need Improvement
                                  </Badge>
                                )}
                              </>
                            ) : (
                              <>
                                {affectedCount !== null && (
                                  <Badge tone={affectedCount > 0 ? "critical" : "success"} size="small">
                                    {affectedCount} Affected
                                  </Badge>
                                )}
                                {totalInspected !== null && affectedCount !== null && (
                                  <Badge tone="success" size="small">
                                    {Math.max(0, totalInspected - affectedCount)} Without Issues
                                  </Badge>
                                )}
                              </>
                            )}
                          </InlineStack>
                        </BlockStack>
                      </Box>

                      {/* List of Affected or Ready Products as Interactive Cards */}
                      {rawAuditResults.length === 0 ? (
                        <Box
                          padding="300"
                          background={
                            filterLabel === "ready"
                              ? "bg-surface-warning-subdued"
                              : "bg-surface-success-subdued"
                          }
                          borderRadius="200"
                        >
                          <Text
                            variant="bodySm"
                            tone={filterLabel === "ready" ? "caution" : "success"}
                          >
                            {filterLabel === "ready"
                              ? "No products currently pass all commerce-readiness checks out of the inspected catalog."
                              : "No products found with this issue out of the inspected catalog. All products meet commerce standards."}
                          </Text>
                        </Box>
                      ) : (
                        <BlockStack gap="250">
                          <InlineGrid columns={{ xs: 1, sm: 2, lg: 3 }} gap="300">
                            {rawAuditResults.slice(0, visibleLimit).map((product, idx) => (
                              <AuditProductCard
                                key={product.product_id || idx}
                                product={product}
                                index={idx}
                                onProductAction={onProductAction || onActionClick}
                                onViewDetails={onViewDetails}
                                disabled={disabled}
                              />
                            ))}
                          </InlineGrid>

                          <Banner tone="info">
                            Showing {Math.min(visibleLimit, rawAuditResults.length)} of {rawAuditResults.length} product(s). Review individual cards or click an action above.
                          </Banner>

                          {rawAuditResults.length > visibleLimit && (
                            <InlineStack align="center">
                              <ActionButton
                                size="slim"
                                kind="secondary"
                                onClick={() => setVisibleLimit((prev) => prev + 18)}
                              >
                                Show more ({rawAuditResults.length - visibleLimit} remaining)
                              </ActionButton>
                            </InlineStack>
                          )}

                          {auditDetailMeta?.has_more && (
                            <InlineStack align="center">
                              <ActionButton
                                size="slim"
                                kind="secondary"
                                loading={loadingAuditDetails}
                                disabled={loadingAuditDetails}
                                onClick={() =>
                                  loadAuditDetails((auditDetailMeta.page || 1) + 1, {
                                    append: true,
                                  })
                                }
                              >
                                Load more results ({auditDetailMeta.total - rawAuditResults.length} remaining)
                              </ActionButton>
                            </InlineStack>
                          )}
                        </BlockStack>
                      )}
                    </BlockStack>
                  )}
                </Box>
              )}

              {/* Inline Improvement Proposal Cards associated with this agent message */}
              {!isMerchant && inlineProposals.length > 0 && (
                <BlockStack gap="300">
                  {inlineProposals.map((prop, idx) => {
                    const propKey = prop.proposal_id || prop.id || prop._id;
                    const isThisConfirming =
                      Boolean(confirmingProposalId) &&
                      (confirmingProposalId === propKey ||
                        confirmingProposalId === message.task_id ||
                        confirmingProposalId === "batch");
                    return (
                    <ProposalCard
                      key={propKey || idx}
                      proposal={prop}
                      onDecision={(decision) =>
                        onDecision?.({
                          ...decision,
                          taskId: decision.taskId || message.task_id,
                        })
                      }
                      onRestorationProposalCreated={onRestorationProposalCreated}
                      isLoading={isThisConfirming}
                      disabled={isLoading || isThisConfirming}
                    />
                    );
                  })}
                </BlockStack>
              )}

              {message.status && (
                <InlineStack align="end">
                  <Badge
                    size="small"
                    tone={message.status === "completed" ? "success" : "info"}
                  >
                    {message.status.replace(/_/g, " ")}
                  </Badge>
                </InlineStack>
              )}
            </BlockStack>
        </Box>

        {isMerchant && (
          <Box
            background="bg-surface-info-subdued"
            padding="150"
            borderRadius="full"
          >
            <Icon source={PersonIcon} tone="info" />
          </Box>
        )}
      </InlineStack>
    </Box>
  );
}

