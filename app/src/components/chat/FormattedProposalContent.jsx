/* eslint-disable react/prop-types */
import { BlockStack, Text, List } from "@shopify/polaris";
import { parseFormattedHtmlBlocks } from "../../utils/proposalFormatters";

/**
 * Renders sanitized HTML or plain text using native Shopify Polaris components
 * (Text paragraphs, headings, and List / List.Item) so raw HTML tags are never visible.
 */
export function FormattedProposalContent({
  text,
  html,
  emptyText = "No existing value in Shopify",
  tone = "base",
  fontWeight = "regular",
}) {
  if (!text || !text.trim()) {
    return (
      <Text variant="bodySm" tone="subdued">
        {emptyText}
      </Text>
    );
  }

  const blocks = html ? parseFormattedHtmlBlocks(html) : [];
  if (blocks.length > 0) {
    return (
      <BlockStack gap="200">
        {blocks.map((block, idx) => {
          if (block.type === "list") {
            return (
              <List key={idx} type={block.ordered ? "number" : "bullet"}>
                {block.items.map((item, itemIdx) => (
                  <List.Item key={itemIdx}>
                    <Text variant="bodySm" as="span" tone={tone} fontWeight={fontWeight}>
                      {item}
                    </Text>
                  </List.Item>
                ))}
              </List>
            );
          }
          if (block.type === "heading") {
            return (
              <Text key={idx} variant="bodySm" as="h4" fontWeight="bold" tone={tone}>
                {block.text}
              </Text>
            );
          }
          return (
            <Text key={idx} variant="bodySm" as="p" tone={tone} fontWeight={fontWeight}>
              {block.text}
            </Text>
          );
        })}
      </BlockStack>
    );
  }

  return (
    <Text variant="bodySm" as="p" tone={tone} fontWeight={fontWeight}>
      {text}
    </Text>
  );
}
