/* eslint-disable react/prop-types */
import { useState, useMemo, useEffect, useCallback } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  TextField,
  Select,
  Badge,
  Box,
  Thumbnail,
  IndexTable,
  Pagination,
  ProgressBar,
  Banner,
  SkeletonBodyText,
  EmptyState,
  ButtonGroup,
  Icon,
} from "@shopify/polaris";
import {
  ImageIcon,
  RefreshIcon,
  ViewIcon,
  AutomationIcon,
} from "@shopify/polaris-icons";
import { getCatalogIntelligence } from "../../api/agentChat";
import { ActionButton } from "../chat/ActionButton";

const PAGE_SIZE = 15;

function getFieldOk(product, fieldNames) {
  const fields = Array.isArray(product.fields) ? product.fields : [];
  for (const name of fieldNames) {
    const f = fields.find(
      (item) => String(item?.field || "").toLowerCase() === name.toLowerCase()
    );
    if (f) return f.status === "ok";
  }
  const issues = Array.isArray(product.issues) ? product.issues : [];
  const hasIssue = issues.some((i) =>
    fieldNames.includes(String(i?.field || "").toLowerCase())
  );
  return !hasIssue;
}

export function CatalogOverview({ onViewDetails, onInspectProduct }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [issueFilter, setIssueFilter] = useState("all");
  const [sortBy, setSortBy] = useState("health_asc");
  const [page, setPage] = useState(1);

  const loadCatalog = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getCatalogIntelligence();
      setData(res);
    } catch (err) {
      setError(err?.message || "Unable to load Shopify catalog overview.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadCatalog();
  }, [loadCatalog]);

  const products = useMemo(
    () => (Array.isArray(data?.products) ? data.products : []),
    [data]
  );

  const filtered = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    let list = products.filter((p) => {
      if (q) {
        const titleMatch = String(p.title || "").toLowerCase().includes(q);
        const idMatch = String(p.product_id || "").toLowerCase().includes(q);
        if (!titleMatch && !idMatch) return false;
      }
      if (issueFilter === "needs_attention")
        return ["critical", "warning"].includes(p.health_category);
      if (issueFilter === "healthy")
        return p.health_category === "healthy";
      if (issueFilter === "missing_description")
        return !getFieldOk(p, ["description", "descriptionhtml"]);
      if (issueFilter === "missing_seo")
        return !getFieldOk(p, ["seo_title", "seo_description"]);
      if (issueFilter === "low_inventory")
        return typeof p.inventory === "number" && p.inventory <= 5;
      return true;
    });

    list = [...list].sort((a, b) => {
      if (sortBy === "health_asc") return (a.health_score ?? 0) - (b.health_score ?? 0);
      if (sortBy === "health_desc") return (b.health_score ?? 0) - (a.health_score ?? 0);
      return String(a.title || "").localeCompare(String(b.title || ""));
    });
    return list;
  }, [products, searchQuery, issueFilter, sortBy]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const pageItems = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  return (
    <Card roundedAbove="sm" padding="400">
      <BlockStack gap="400">
        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
          <BlockStack gap="050">
            <Text variant="headingMd" as="h2">
              Complete Product Catalog
            </Text>
            <Text variant="bodyXs" tone="subdued">
              Live Shopify catalog readiness, SEO status, inventory, and health scores
            </Text>
          </BlockStack>
          <ActionButton
            size="slim"
            kind="secondary"
            icon={RefreshIcon}
            loading={loading}
            onClick={loadCatalog}
          >
            Refresh Catalog
          </ActionButton>
        </InlineStack>

        {error && (
          <Banner tone="critical" onDismiss={() => setError(null)}>
            {error}
          </Banner>
        )}

        {/* Search, Filter, Sort */}
        <InlineGrid columns={{ xs: 1, sm: 3 }} gap="300">
          <TextField
            label="Search products"
            labelHidden
            placeholder="Search by product title or ID..."
            value={searchQuery}
            onChange={(val) => {
              setSearchQuery(val);
              setPage(1);
            }}
            autoComplete="off"
            clearButton
            onClearButtonClick={() => setSearchQuery("")}
          />
          <Select
            label="Filter by status"
            labelHidden
            options={[
              { label: "All Products", value: "all" },
              { label: "Needs Attention", value: "needs_attention" },
              { label: "Missing Description", value: "missing_description" },
              { label: "Missing SEO", value: "missing_seo" },
              { label: "Low Inventory (≤5)", value: "low_inventory" },
              { label: "Healthy Products", value: "healthy" },
            ]}
            value={issueFilter}
            onChange={(val) => {
              setIssueFilter(val);
              setPage(1);
            }}
          />
          <Select
            label="Sort by"
            labelHidden
            options={[
              { label: "Health Score (Lowest First)", value: "health_asc" },
              { label: "Health Score (Highest First)", value: "health_desc" },
              { label: "Title (A–Z)", value: "title_asc" },
            ]}
            value={sortBy}
            onChange={setSortBy}
          />
        </InlineGrid>

        {loading && !data ? (
          <SkeletonBodyText lines={6} />
        ) : pageItems.length === 0 ? (
          <EmptyState
            heading="No matching products found"
            image=""
          >
            <Text variant="bodySm" tone="subdued">
              Try adjusting your search query or filter selection.
            </Text>
          </EmptyState>
        ) : (
          <>
            <IndexTable
              resourceName={{ singular: "product", plural: "products" }}
              itemCount={pageItems.length}
              selectable={false}
              headings={[
                { title: "Product" },
                { title: "Status" },
                { title: "Price" },
                { title: "Inventory" },
                { title: "Description" },
                { title: "SEO" },
                { title: "Health Score" },
                { title: "Actions" },
              ]}
            >
              {pageItems.map((item, idx) => {
                const descOk = getFieldOk(item, ["description", "descriptionhtml"]);
                const seoOk = getFieldOk(item, ["seo_title", "seo_description"]);
                const score = item.health_score ?? item.readiness_score ?? 0;

                return (
                  <IndexTable.Row
                    id={String(item.product_id || idx)}
                    key={item.product_id || idx}
                    position={idx}
                  >
                    <IndexTable.Cell>
                      <InlineStack gap="200" blockAlign="center" wrap={false}>
                        {item.image_url ? (
                          <Thumbnail
                            source={item.image_url}
                            alt={item.image_alt_text || item.title}
                            size="small"
                          />
                        ) : (
                          <Box
                            padding="150"
                            background="bg-surface-secondary"
                            borderRadius="150"
                          >
                            <Icon source={ImageIcon} tone="subdued" />
                          </Box>
                        )}
                        <BlockStack gap="050">
                          <Text variant="bodySm" fontWeight="semibold">
                            {item.title}
                          </Text>
                          {item.handle && (
                            <Text variant="bodyXs" tone="subdued">
                              /{item.handle}
                            </Text>
                          )}
                        </BlockStack>
                      </InlineStack>
                    </IndexTable.Cell>

                    <IndexTable.Cell>
                      <Badge
                        size="small"
                        tone={
                          String(item.status || "").toUpperCase() === "ACTIVE"
                            ? "success"
                            : "info"
                        }
                      >
                        {item.status ? String(item.status).toUpperCase() : "—"}
                      </Badge>
                    </IndexTable.Cell>

                    <IndexTable.Cell>
                      <Text variant="bodySm">
                        {item.price !== null && item.price !== undefined
                          ? `$${item.price}`
                          : "—"}
                      </Text>
                    </IndexTable.Cell>

                    <IndexTable.Cell>
                      <Text variant="bodySm">
                        {typeof item.inventory === "number" ? item.inventory : "—"}
                      </Text>
                    </IndexTable.Cell>

                    <IndexTable.Cell>
                      <Badge size="small" tone={descOk ? "success" : "critical"}>
                        {descOk ? "OK" : "Issue"}
                      </Badge>
                    </IndexTable.Cell>

                    <IndexTable.Cell>
                      <Badge size="small" tone={seoOk ? "success" : "warning"}>
                        {seoOk ? "OK" : "Issue"}
                      </Badge>
                    </IndexTable.Cell>

                    <IndexTable.Cell>
                      <BlockStack gap="100">
                        <Text variant="bodyXs" fontWeight="bold">
                          {score}%
                        </Text>
                        <ProgressBar
                          progress={score}
                          size="small"
                          tone={score >= 80 ? "success" : "primary"}
                        />
                      </BlockStack>
                    </IndexTable.Cell>

                    <IndexTable.Cell>
                      <ButtonGroup>
                        <ActionButton
                          size="micro"
                          kind="secondary"
                          icon={ViewIcon}
                          onClick={() => onViewDetails?.(item.product_id, item)}
                        >
                          View Details
                        </ActionButton>
                        <ActionButton
                          size="micro"
                          kind="primary"
                          icon={AutomationIcon}
                          onClick={() => onInspectProduct?.(item)}
                        >
                          Inspect
                        </ActionButton>
                      </ButtonGroup>
                    </IndexTable.Cell>
                  </IndexTable.Row>
                );
              })}
            </IndexTable>

            <InlineStack align="space-between" blockAlign="center">
              <Text variant="bodyXs" tone="subdued">
                Showing {(safePage - 1) * PAGE_SIZE + 1}–
                {Math.min(safePage * PAGE_SIZE, filtered.length)} of {filtered.length}{" "}
                products
              </Text>
              <Pagination
                hasPrevious={safePage > 1}
                onPrevious={() => setPage((p) => Math.max(1, p - 1))}
                hasNext={safePage < totalPages}
                onNext={() => setPage((p) => Math.min(totalPages, p + 1))}
              />
            </InlineStack>
          </>
        )}
      </BlockStack>
    </Card>
  );
}
