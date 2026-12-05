/* eslint-disable react/prop-types */
import { useState, useRef, useEffect } from "react";
import { TextField, Select, Box, InlineGrid, InlineStack, BlockStack, Text, Icon } from "@shopify/polaris";
import { SendIcon, StoreIcon, ProductIcon, CollectionIcon, EditIcon, TextIcon, SearchIcon, DiscountIcon, ImageIcon } from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";

export const SCOPE_OPTIONS = [
  { key: "all_products", label: "All Products" },
  { key: "specific_product", label: "One Product" },
  { key: "selected_products", label: "Multiple Products" },
];

export const FIELD_OPTIONS = [
  { key: "description_and_seo", label: "Description + SEO", fields: ["descriptionHtml", "seo"] },
  { key: "title", label: "Title", fields: ["title"] },
  { key: "description", label: "Description", fields: ["descriptionHtml"] },
  { key: "seo", label: "SEO", fields: ["seo"] },
  { key: "tags", label: "Tags", fields: ["tags"] },
  { key: "image", label: "Image", fields: ["image"] },
];

export function resolveMessageSendOptions(selectedScope, selectedFieldKey, selectedProductId = "") {
  const activeFieldOption = selectedFieldKey
    ? FIELD_OPTIONS.find((f) => f.key === selectedFieldKey) || null
    : null;
  const isImageMode = selectedFieldKey === "image";
  const productId = String(selectedProductId || "").trim();

  return {
    scope: isImageMode ? "specific_product" : (selectedScope || (productId ? "specific_product" : null)),
    target_fields: activeFieldOption ? activeFieldOption.fields : null,
    ...(productId && (isImageMode || selectedScope === "specific_product" || !selectedScope) ? { product_ids: [productId] } : {}),
  };
}

export function MessageInput({
  onSendMessage,
  isLoading,
  disabled,
  conversationId = null,
  products = [],
}) {
  const [input, setInput] = useState("");
  const [selectedScope, setSelectedScope] = useState(null);
  const [selectedFieldKey, setSelectedFieldKey] = useState(null);
  const [selectedProductId, setSelectedProductId] = useState("");
  const [isSending, setIsSending] = useState(false);
  const submittingRef = useRef(false);

  // Reset selections when switching or starting a new conversation
  useEffect(() => {
    setSelectedScope(null);
    setSelectedFieldKey(null);
    setSelectedProductId("");
  }, [conversationId]);

  const isBusy = isLoading || isSending || disabled;
  const isImageMode = selectedFieldKey === "image";

  const productOptions = [
    { label: "Choose a Shopify product...", value: "" },
    ...(Array.isArray(products)
      ? products
          .map((product) => {
            const rawId =
              product?.id ||
              product?.product_id ||
              product?.shopify_product_id ||
              product?.gid ||
              "";

            const value = String(rawId).trim();
            if (!value) return null;

            return {
              label: String(
                product?.title ||
                product?.name ||
                product?.product_title ||
                `Product ${value.split("/").pop()}`
              ),
              value,
            };
          })
          .filter(Boolean)
      : []),
  ];

  const handleSend = async () => {
    const trimmed = input.trim();
    if (!trimmed || isBusy || submittingRef.current) return;

    const isImageMode = selectedFieldKey === "image";

    if (isImageMode && !selectedProductId) {
      return;
    }

    const sendOptions = resolveMessageSendOptions(
      selectedScope,
      selectedFieldKey,
      selectedProductId,
    );

    submittingRef.current = true;
    setIsSending(true);
    try {
      const ok = await onSendMessage(trimmed, sendOptions);
      if (ok !== false) {
        setInput("");
        setSelectedScope(null);
        setSelectedFieldKey(null);
        setSelectedProductId("");
      }
    } finally {
      submittingRef.current = false;
      setIsSending(false);
    }
  };

  const handleKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent?.isComposing) {
      e.preventDefault();
      handleSend();
    }
  };

  return (
    <Box paddingBlockStart="300" paddingBlockEnd="200">
      <BlockStack gap="300">
        {/* Interactive Scope & Optimization Field Selectors */}
        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
          <InlineStack gap="150" blockAlign="center" wrap>
            <InlineStack gap="100" blockAlign="center">
              <Icon source={ProductIcon} tone="subdued" />
              <Text variant="bodyXs" tone="subdued" fontWeight="semibold">
                Scope:
              </Text>
            </InlineStack>
            {SCOPE_OPTIONS.map((opt) => (
              <ActionButton
                key={opt.key}
                size="micro"
                kind="filter"
                icon={opt.key === "all_products" ? StoreIcon : opt.key === "specific_product" ? ProductIcon : CollectionIcon}
                selected={selectedScope === opt.key}
                disabled={isBusy}
                onClick={() =>
                  setSelectedScope((prev) => (prev === opt.key ? null : opt.key))
                }
              >
                {opt.label}
              </ActionButton>
            ))}
          </InlineStack>

          <InlineStack gap="150" blockAlign="center" wrap>
            <InlineStack gap="100" blockAlign="center">
              <Icon source={EditIcon} tone="subdued" />
              <Text variant="bodyXs" tone="subdued" fontWeight="semibold">
                Fields:
              </Text>
            </InlineStack>
            {FIELD_OPTIONS.map((opt) => (
              <ActionButton
                key={opt.key}
                size="micro"
                kind="filter"
                icon={opt.key === "image" ? ImageIcon : opt.key === "seo" ? SearchIcon : opt.key === "tags" ? DiscountIcon : opt.key === "title" ? TextIcon : EditIcon}
                selected={selectedFieldKey === opt.key}
                disabled={isBusy}
                onClick={() =>
                  setSelectedFieldKey((prev) => (prev === opt.key ? null : opt.key))
                }
              >
                {opt.label}
              </ActionButton>
            ))}
          </InlineStack>
        </InlineStack>

        {(isImageMode || selectedScope === "specific_product") && (
          <Box
            padding="300"
            background="bg-surface-secondary"
            borderRadius="200"
          >
            <BlockStack gap="200">
              <Text variant="bodySm" fontWeight="semibold">
                Select the Shopify product for this image
              </Text>
              <Select
                label="Shopify product"
                labelHidden
                options={productOptions}
                value={selectedProductId}
                onChange={setSelectedProductId}
                disabled={isBusy}
              />
              {products.length === 0 && (
                <Text variant="bodySm" tone="subdued">
                  No products are currently available. Check that your Shopify
                  catalog has loaded.
                </Text>
              )}
            </BlockStack>
          </Box>
        )}

        <InlineGrid columns={{ xs: "1fr auto" }} gap="200" alignItems="end">
          <div role="presentation" onKeyDown={handleKeyDown}>
            <TextField
              label="Instruction to agent"
              labelHidden
              placeholder="Ask ProductRank AI to audit your store, inspect a product, or improve SEO..."
              value={input}
              onChange={setInput}
              disabled={isBusy}
              multiline={2}
              autoComplete="off"
            />
          </div>

          <ActionButton
            kind="success"
            icon={SendIcon}
            loading={isSending}
            disabled={
              !input.trim() ||
              isBusy ||
              (isImageMode && !selectedProductId)
            }
            onClick={handleSend}
          >
            Send
          </ActionButton>
        </InlineGrid>
      </BlockStack>
    </Box>
  );
}

