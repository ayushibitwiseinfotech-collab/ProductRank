/* eslint-disable react/prop-types */
import { BlockStack, InlineStack, Text, Box, Icon } from "@shopify/polaris";
import {
  AutomationIcon,
  ProductIcon,
  SettingsIcon,
} from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";

const AUDIT_CHIPS = [
  { label: "All Issues", query: "Audit all issues in my store" },
  { label: "Description", query: "Find products with missing descriptions" },
  { label: "SEO", query: "Show products with poor SEO" },
  { label: "Image", query: "Find products with missing images" },
  { label: "Title", query: "Find products missing SEO titles" },
  { label: "Tags", query: "Find products needing tag improvements" },
];

const SCOPE_CHIPS = [
  { label: "All Products", query: "Inspect all products in my catalog" },
  { label: "One Product", query: "Inspect one product" },
  { label: "Multiple Products", query: "Inspect multiple products with issues" },
];

const FIELD_CHIPS = [
  { label: "Description + SEO", query: "Improve descriptions and SEO for products with low readiness scores" },
  { label: "Description", query: "Improve descriptions for products with low readiness scores" },
  { label: "SEO", query: "Optimize SEO metadata for products with low readiness scores" },
];

export function QuickActionChips({ onSelect, disabled }) {
  return (
    <BlockStack gap="200">
      {/* Category 1: Audit Result / Quick Issues */}
      <Box paddingBlock="100">
        <BlockStack gap="150">
          <InlineStack gap="100" blockAlign="center">
            <Icon source={AutomationIcon} tone="success" />
            <Text variant="bodyXs" tone="subdued" fontWeight="medium">
              Audit Filters & Actions
            </Text>
          </InlineStack>
          <InlineStack gap="150" wrap>
            {AUDIT_CHIPS.map((chip, idx) => (
              <ActionButton
                key={idx}
                size="slim"
                kind="filter"
                disabled={disabled}
                onClick={() => onSelect(chip.query)}
              >
                {chip.label}
              </ActionButton>
            ))}
          </InlineStack>
        </BlockStack>
      </Box>

      {/* Category 2: Scope Selection */}
      <Box paddingBlock="100">
        <BlockStack gap="150">
          <InlineStack gap="100" blockAlign="center">
            <Icon source={ProductIcon} />
            <Text variant="bodyXs" tone="subdued" fontWeight="medium">
              Scope Selection
            </Text>
          </InlineStack>
          <InlineStack gap="150" wrap>
            {SCOPE_CHIPS.map((chip, idx) => (
              <ActionButton
                key={idx}
                size="slim"
                kind="filter"
                disabled={disabled}
                onClick={() => onSelect(chip.query)}
              >
                {chip.label}
              </ActionButton>
            ))}
          </InlineStack>
        </BlockStack>
      </Box>

      {/* Category 3: Field Selection */}
      <Box paddingBlock="100">
        <BlockStack gap="150">
          <InlineStack gap="100" blockAlign="center">
            <Icon source={SettingsIcon} />
            <Text variant="bodyXs" tone="subdued" fontWeight="medium">
              Field Selection
            </Text>
          </InlineStack>
          <InlineStack gap="150" wrap>
            {FIELD_CHIPS.map((chip, idx) => (
              <ActionButton
                key={idx}
                size="slim"
                kind="filter"
                disabled={disabled}
                onClick={() => onSelect(chip.query)}
              >
                {chip.label}
              </ActionButton>
            ))}
          </InlineStack>
        </BlockStack>
      </Box>
    </BlockStack>
  );
}
