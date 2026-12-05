/* eslint-disable react/prop-types */
import { useMemo, useState } from "react";
import {
  Badge,
  Banner,
  BlockStack,
  Box,
  Button,
  Card,
  Divider,
  EmptyState,
  Icon,
  InlineGrid,
  InlineStack,
  ProgressBar,
  Tabs,
  Text,
} from "@shopify/polaris";
import {
  AlertCircleIcon,
  ChartVerticalFilledIcon,
  CheckCircleIcon,
  SearchIcon,
} from "@shopify/polaris-icons";

export default function CollectionIntelligencePanel({
  collections = [],
  products = [],
  onOptimizeCollection,
}) {
  const [selectedTab, setSelectedTab] = useState(0);

  const intelligence = useMemo(() => {
    const colList = Array.isArray(collections) ? collections : [];
    const prodList = Array.isArray(products) ? products : [];

    // 1. Collection Health & SEO Opportunities
    const collectionHealth = colList.map((col) => {
      const hasTitle = Boolean(String(col?.title || "").trim());
      const hasDesc = Boolean(String(col?.descriptionHtml || col?.description || "").trim());
      const hasSeoTitle = Boolean(String(col?.seo?.title || "").trim());
      const hasSeoDesc = Boolean(String(col?.seo?.description || "").trim());
      const handle = String(col?.handle || "").trim();
      const goodHandle = handle.length > 0 && !/-\d+$/.test(handle);

      const checks = [hasTitle, hasDesc, hasSeoTitle, hasSeoDesc, goodHandle];
      const passed = checks.filter(Boolean).length;
      const score = Math.round((passed / checks.length) * 100);

      const issues = [];
      if (!hasDesc) issues.push({ priority: "High", issue: "Missing collection description" });
      if (!hasSeoTitle) issues.push({ priority: "Critical", issue: "Missing SEO title" });
      if (!hasSeoDesc) issues.push({ priority: "Critical", issue: "Missing meta description" });
      if (!goodHandle) issues.push({ priority: "Low", issue: "Handle could be improved" });

      return {
        id: col?.id,
        title: col?.title || "Untitled Collection",
        handle,
        score,
        issues,
      };
    });

    const avgHealthScore =
      collectionHealth.length > 0
        ? Math.round(
            collectionHealth.reduce((acc, c) => acc + c.score, 0) / collectionHealth.length
          )
        : null;

    // 2. Product Completeness Intelligence
    let missingSku = 0;
    let missingWeight = 0;
    let missingDesc = 0;
    let missingSeo = 0;
    let missingTags = 0;
    let missingAlt = 0;
    let completeProducts = 0;

    for (const p of prodList) {
      const descOk = Boolean(String(p?.descriptionHtml || p?.description || "").trim());
      const seoOk = Boolean(String(p?.seo?.title || "").trim() && String(p?.seo?.description || "").trim());
      const tagsOk = Array.isArray(p?.tags) && p.tags.length > 0;
      const variants = p?.variants?.nodes || p?.variants || [];
      const skuOk = variants.some((v) => Boolean(String(v?.sku || "").trim()));
      const weightOk = variants.some((v) => Number(v?.weight || 0) > 0 || Number(v?.inventoryItem?.measurement?.weight?.value || 0) > 0);
      const media = p?.media?.nodes || p?.images?.nodes || [];
      const altOk = media.length === 0 || media.every((m) => Boolean(String(m?.alt || m?.altText || m?.image?.altText || "").trim()));

      if (!descOk) missingDesc += 1;
      if (!seoOk) missingSeo += 1;
      if (!tagsOk) missingTags += 1;
      if (!skuOk) missingSku += 1;
      if (!weightOk) missingWeight += 1;
      if (!altOk) missingAlt += 1;
      if (descOk && seoOk && tagsOk && skuOk && altOk) completeProducts += 1;
    }

    // 3. Duplicate / Overlapping Collection Detection
    const titleMap = new Map();
    const duplicates = [];
    for (const col of colList) {
      const norm = String(col?.title || "").trim().toLowerCase();
      if (!norm) continue;
      if (titleMap.has(norm)) {
        duplicates.push({
          title: col?.title,
          firstId: titleMap.get(norm),
          secondId: col?.id,
          reason: "Identical normalized collection title",
        });
      } else {
        titleMap.set(norm, col?.id);
      }
    }

    return {
      collectionHealth,
      avgHealthScore,
      completeness: {
        total: prodList.length,
        complete: completeProducts,
        incomplete: Math.max(0, prodList.length - completeProducts),
        missingSku,
        missingWeight,
        missingDesc,
        missingSeo,
        missingTags,
        missingAlt,
      },
      duplicates,
    };
  }, [collections, products]);

  const tabs = [
    { id: "health", content: "Collection Health & SEO" },
    { id: "completeness", content: "Product Completeness" },
    { id: "duplicates", content: "Duplicate Detection" },
    { id: "performance", content: "Performance Insights" },
  ];

  return (
    <Card>
      <BlockStack gap="400">
        <InlineStack align="space-between" blockAlign="center">
          <InlineStack gap="200" blockAlign="center">
            <Icon source={ChartVerticalFilledIcon} tone="base" />
            <Text as="h2" variant="headingMd">
              Collection Intelligence Workspace
            </Text>
          </InlineStack>
          {intelligence.avgHealthScore !== null && (
            <Badge tone={intelligence.avgHealthScore >= 80 ? "success" : "attention"}>
              Avg Health: {intelligence.avgHealthScore}/100
            </Badge>
          )}
        </InlineStack>

        <Tabs tabs={tabs} selected={selectedTab} onSelect={setSelectedTab} />
        <Divider />

        {selectedTab === 0 && (
          <BlockStack gap="300">
            {intelligence.collectionHealth.length === 0 ? (
              <EmptyState heading="No collections loaded" image="">
                <p>Select or load Shopify collections to view health and SEO opportunities.</p>
              </EmptyState>
            ) : (
              <BlockStack gap="250">
                {intelligence.collectionHealth.slice(0, 8).map((col) => (
                  <Box key={col.id} padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                    <BlockStack gap="200">
                      <InlineStack align="space-between" blockAlign="center">
                        <Text as="p" variant="bodyMd" fontWeight="semibold">
                          {col.title}
                        </Text>
                        <InlineStack gap="200" blockAlign="center">
                          <Badge tone={col.score >= 80 ? "success" : col.score >= 50 ? "attention" : "critical"}>
                            {col.score}/100
                          </Badge>
                          {onOptimizeCollection && col.issues.length > 0 && (
                            <Button size="slim" onClick={() => onOptimizeCollection(col.id)}>
                              Generate Proposal
                            </Button>
                          )}
                        </InlineStack>
                      </InlineStack>
                      <ProgressBar progress={col.score} size="small" />
                      {col.issues.length > 0 ? (
                        <InlineStack gap="150" wrap>
                          {col.issues.map((iss, idx) => (
                            <Badge
                              key={idx}
                              tone={iss.priority === "Critical" ? "critical" : iss.priority === "High" ? "warning" : "info"}
                            >
                              {iss.priority}: {iss.issue}
                            </Badge>
                          ))}
                        </InlineStack>
                      ) : (
                        <InlineStack gap="100" blockAlign="center">
                          <Icon source={CheckCircleIcon} tone="success" />
                          <Text as="span" variant="bodySm" tone="subdued">
                            All collection SEO and metadata checks passed.
                          </Text>
                        </InlineStack>
                      )}
                    </BlockStack>
                  </Box>
                ))}
              </BlockStack>
            )}
          </BlockStack>
        )}

        {selectedTab === 1 && (
          <InlineGrid columns={{ xs: 2, md: 4 }} gap="300">
            {[
              { label: "Products Analyzed", value: intelligence.completeness.total },
              { label: "Complete Products", value: intelligence.completeness.complete },
              { label: "Missing SKUs", value: intelligence.completeness.missingSku },
              { label: "Missing Weights", value: intelligence.completeness.missingWeight },
              { label: "Missing Descriptions", value: intelligence.completeness.missingDesc },
              { label: "Missing SEO", value: intelligence.completeness.missingSeo },
              { label: "Missing Tags", value: intelligence.completeness.missingTags },
              { label: "Missing Alt Text", value: intelligence.completeness.missingAlt },
            ].map((item) => (
              <Box key={item.label} padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                <BlockStack gap="100">
                  <Text as="p" variant="bodySm" tone="subdued">{item.label}</Text>
                  <Text as="p" variant="headingMd">{item.value}</Text>
                </BlockStack>
              </Box>
            ))}
          </InlineGrid>
        )}

        {selectedTab === 2 && (
          <BlockStack gap="200">
            {intelligence.duplicates.length === 0 ? (
              <InlineStack gap="150" blockAlign="center">
                <Icon source={SearchIcon} tone="success" />
                <Text as="p" variant="bodySm">
                  No duplicate collection titles detected across {collections.length} collections.
                </Text>
              </InlineStack>
            ) : (
              intelligence.duplicates.map((dup, idx) => (
                <Banner key={idx} tone="warning" title={`Potential duplicate: ${dup.title}`}>
                  <Text as="p" variant="bodySm">{dup.reason}</Text>
                </Banner>
              ))
            )}
          </BlockStack>
        )}

        {selectedTab === 3 && (
          <Banner tone="info" icon={AlertCircleIcon} title="Collection Performance Insights">
            <Text as="p" variant="bodySm">
              Collection-level traffic, conversion, and search ranking metrics are not provided by the connected Shopify Admin API scopes and are therefore marked Unavailable rather than estimated.
            </Text>
          </Banner>
        )}
      </BlockStack>
    </Card>
  );
}
