/* eslint-disable react/prop-types */
import { Text } from "@shopify/polaris";
import { renderMarkdownToSafeHtml } from "../../utils/markdownRenderer";

export function MarkdownContent({ content, tone = "base" }) {
  if (!content) return null;
  const safeHtml = renderMarkdownToSafeHtml(String(content));

  return (
    <Text variant="bodyMd" as="div" tone={tone}>
      <div dangerouslySetInnerHTML={{ __html: safeHtml }} />
    </Text>
  );
}
