import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useFetcher, useLoaderData, useRevalidator, useSearchParams } from "react-router";
import {
  Badge,
  Banner,
  BlockStack,
  Box,
  Button,
  Card,
  Checkbox,
  Divider,
  EmptyState,
  IndexTable,
  InlineGrid,
  InlineStack,
  Layout,
  Modal,
  Page,
  Pagination,
  Select,
  Spinner,
  Text,
  TextField,
  Thumbnail,
  useIndexResourceState,
} from "@shopify/polaris";
import {
  CollectionIcon,
  ImageIcon,
  PlusIcon,
  RefreshIcon,
  SearchIcon,
  ViewIcon,
} from "@shopify/polaris-icons";
import polarisStyles from "@shopify/polaris/build/esm/styles.css?url";
import { authenticate } from "../shopify.server";
import {
  createCollection,
  getCollectionProductsDetailed,
  getCollections,
} from "../src/utils/collections.server";
import {
  approveDescriptionProposal,
  getDescriptionProposal,
  listProposals,
  verifyDescriptionProposal,
} from "../src/utils/proposalService";
import { applyCollectionProductProposals, mapWithConcurrency } from "../src/utils/collectionApplyBatch";
import { confirmAgentTaskAsync } from "../src/utils/confirmAsync";
import {
  applyCollectionSeo,
  getCollectionSeoHistory,
  getOperationByClientRequestId,
  getOperationStatus,
  proposeCollectionSeo,
  sendAgentMessage as sendAgentMessageAsyncApi,
  undoCollectionSeo,
} from "../src/api/agentChat";
import { CollectionComparisonPanel } from "../src/components/collections/CollectionComparisonPanel";
import CollectionIntelligencePanel from "../src/components/collections/CollectionIntelligencePanel";

export const links = () => [{ rel: "stylesheet", href: polarisStyles }];

const FIELD_OPTIONS = [
  { key: "description", label: "Description", command: "improve description", checks: ["description"] },
  { key: "seo", label: "SEO", command: "improve seo", checks: ["seoTitle", "seoDescription"] },
  { key: "images", label: "Image alt text", command: "add alt text", checks: ["alt"] },
  { key: "tags", label: "Tags", command: "improve tags", checks: ["tags"] },
];

const PAGE_SIZE = 10;

const stripHtml = (html = "") => String(html || "").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();

const toProduct = (p) => ({
  id: p.id,
  title: p.title,
  handle: p.handle,
  productType: p.productType ?? "",
  description: stripHtml(p.descriptionHtml),
  tags: p.tags ?? [],
  seoTitle: p.seo?.title ?? "",
  seoDescription: p.seo?.description ?? "",
  imageUrl: p.featuredMedia?.preview?.image?.url ?? "",
  alt:
    p.media?.nodes?.[0]?.alt ??
    p.media?.nodes?.[0]?.image?.altText ??
    p.featuredMedia?.preview?.image?.altText ??
    "",
});

export const loader = async ({ request }) => {
  const { admin } = await authenticate.admin(request);
  const url = new URL(request.url);
  const ids = (url.searchParams.get("collections") || "").split(",").filter(Boolean);

  let collections = [];
  let error = null;

  try {
    const res = await getCollections(admin);
    collections = res?.nodes ?? [];
  } catch (e) {
    error = e?.message || "Failed to load Shopify collections.";
  }

  const collectionResults = await mapWithConcurrency(ids, 3, async (id) => {
    try {
      const items = await getCollectionProductsDetailed(admin, id);
      return { id, items, err: null };
    } catch (e) {
      return { id, items: [], err: e?.message || "Failed to load collection products." };
    }
  });

  const byId = new Map();
  for (const { id, items, err } of collectionResults) {
    if (err && !error) error = err;
    items.forEach((p) => {
      const existing = byId.get(p.id);
      if (existing) {
        if (!existing.collectionIds.includes(id)) {
          existing.collectionIds.push(id);
        }
      } else {
        byId.set(p.id, { ...toProduct(p), collectionIds: [id] });
      }
    });
  }

  return { collections, products: [...byId.values()], error };
};

export const action = async ({ request }) => {
  const { admin } = await authenticate.admin(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");

  if (intent === "create_collection") {
    const title = String(formData.get("title") || "").trim();
    const descriptionHtml = String(formData.get("description") || "").trim();
    const seoTitle = String(formData.get("seoTitle") || "").trim();
    const seoDescription = String(formData.get("seoDescription") || "").trim();

    if (!title) {
      return { ok: false, error: "Collection title is required." };
    }

    try {
      const input = {
        title,
        ...(descriptionHtml ? { descriptionHtml } : {}),
        ...(seoTitle || seoDescription
          ? { seo: { title: seoTitle, description: seoDescription } }
          : {}),
      };
      const result = await createCollection(admin, input);
      if (!result.ok) {
        return {
          ok: false,
          error: result.errors?.map((e) => e.message).join("; ") || "Shopify rejected collection creation.",
        };
      }
      return { ok: true, collection: result.collection };
    } catch (e) {
      return { ok: false, error: e?.message || "Failed to create collection." };
    }
  }

  return { ok: false, error: "Unsupported action." };
};

const numericId = (gid) => String(gid ?? "").split("/").pop();
const asText = (v) => (typeof v === "string" ? v : v == null ? "" : JSON.stringify(v));
const pick = (o, keys) => keys.map((k) => o?.[k]).find((v) => v != null);
const toList = (res) => (Array.isArray(res) ? res : res?.proposals ?? res?.items ?? []);

const missingOf = (p) => {
  const description = p?.description ?? "";
  const tags = p?.tags ?? [];
  return {
    description: description.length < 30,
    seoTitle: !p?.seoTitle,
    seoDescription: !p?.seoDescription,
    image: !p?.imageUrl,
    alt: Boolean(p?.imageUrl) && !p?.alt,
    tags: tags.length === 0,
  };
};

const hasAnyMissing = (p) => Object.values(missingOf(p)).some(Boolean);

function liveValue(p, field = "") {
  if (!p) return "";

  const canonical = canonicalProposalField(field);

  switch (canonical) {
    case "title":
      return p.title ?? "";
    case "descriptionHtml":
      return p.description ?? "";
    case "seo_title":
      return p.seoTitle ?? "";
    case "seo_description":
      return p.seoDescription ?? "";
    case "tags":
      return Array.isArray(p.tags)
        ? p.tags.join(", ")
        : String(p.tags ?? "");
    case "productType":
      return p.productType ?? "";
    case "alt":
      return p.alt ?? "";
    case "media":
      return p.imageUrl ?? "";
    default:
      return "";
  }
}

function fieldLabel(field = "") {
  const canonical = canonicalProposalField(field);

  const labels = {
    title: "Product Title",
    descriptionHtml: "Description",
    seo_title: "SEO Title",
    seo_description: "SEO Description",
    tags: "Tags",
    productType: "Product Type",
    alt: "Image Alt",
    media: "Image",
  };

  return labels[canonical] || "Other";
}

const findDeep = (obj, re, depth = 0) => {
  if (!obj || typeof obj !== "object" || depth > 4) return undefined;
  for (const [k, v] of Object.entries(obj)) {
    if (re.test(k) && typeof v === "string" && v.trim()) return v;
  }
  for (const v of Object.values(obj)) {
    const hit = findDeep(v, re, depth + 1);
    if (hit !== undefined) return hit;
  }
  return undefined;
};

function canonicalProposalField(field = "") {
  const key = String(field)
    .trim()
    .replace(/([a-z])([A-Z])/g, "$1_$2")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^success_?/, "")
    .replace(/^_+|_+$/g, "");

  if (key === "seo" || key.includes("seo_title") || key === "meta_title") {
    return "seo_title";
  }
  if (key.includes("seo_description") || key === "meta_description") {
    return "seo_description";
  }
  if (key === "title" || key === "product_title") return "title";
  if (key.includes("description") || key === "body_html") return "descriptionHtml";
  if (key.includes("tag")) return "tags";
  if (key.includes("product_type") || key === "type") return "productType";
  if (key.includes("alt")) return "alt";
  if (key.includes("media") || key.includes("image")) return "media";

  return null;
}

function proposalValueText(value) {
  if (value === null || value === undefined) return "";

  if (Array.isArray(value)) {
    return value.map((item) => String(item ?? "")).join(", ");
  }

  if (typeof value === "object") {
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }

  return stripHtml(asText(value));
}

function proposalFieldRows(p) {
  const beforeAndAfter = p?.before_and_after ?? p?.beforeAndAfter ?? {};
  const proposedUpdates = p?.proposed_updates ?? p?.proposedUpdates ?? {};
  const currentValues = p?.current_values ?? p?.currentValues ?? {};
  const values = new Map();

  const addField = (field, before, after) => {
    const canonical = canonicalProposalField(field);
    if (!canonical) return;

    const previous = values.get(canonical) || {};

    values.set(canonical, {
      field: canonical,
      before: before !== undefined ? before : previous.before,
      after: after !== undefined ? after : previous.after,
    });
  };

  // First use the backend's explicit Before / After comparisons.
  for (const [field, comparison] of Object.entries(beforeAndAfter)) {
    if (comparison && typeof comparison === "object" && !Array.isArray(comparison)) {
      addField(
        field,
        comparison.before,
        comparison.after ?? comparison.proposed ?? comparison.new_value
      );
    } else {
      addField(field, undefined, comparison);
    }
  }

  // Then fill missing fields from proposed_updates.
  for (const [field, proposed] of Object.entries(proposedUpdates)) {
    if (field === "seo" && proposed && typeof proposed === "object") {
      addField("seo_title", currentValues.seo_title, proposed.title);
      addField("seo_description", currentValues.seo_description, proposed.description);
      continue;
    }

    if (field === "image_alt_text" && Array.isArray(proposed)) {
      const beforeAlt = proposed.map((item) => item?.before_alt || "(missing)").join(" | ");
      const afterAlt = proposed.map((item) => item?.after_alt || "").filter(Boolean).join(" | ");
      addField("alt", beforeAlt, afterAlt);
      continue;
    }

    const canonical = canonicalProposalField(field);
    if (!canonical) continue;

    addField(
      canonical,
      currentValues[field] ?? currentValues[canonical],
      proposed
    );
  }

  // Compatibility with older single-field proposal documents.
  if (values.size === 0) {
    const field = canonicalProposalField(
      pick(p, ["field", "updated_field", "target_field"]) ?? "description"
    );

    if (field) {
      const after =
        pick(p, [
          "proposed_value",
          "new_value",
          "after",
          "suggested_value",
          "proposed_description",
        ]) ??
        findDeep(p, /proposed|suggest|after|new_?(value|desc)/i);

      const before =
        pick(p, ["current_value", "original_value", "before", "old_value"]) ??
        findDeep(p, /current|original|before|old_?(value|desc)/i);

      addField(field, before, after);
    }
  }

  return [...values.values()]
    .filter((item) => item.after !== undefined && item.after !== null)
    .map((item) => ({
      field: item.field,
      before: proposalValueText(item.before),
      after: proposalValueText(item.after),
    }))
    .filter((item) => item.before !== item.after);
}

function normalizeProposal(p) {
  const proposalId = pick(p, ["id", "_id", "proposal_id"]);
  const fieldRows = proposalFieldRows(p);
  const rawStatus = pick(p, ["status", "approval_status"]);
  const normalizedStatus = rawStatus == null ? "" : String(rawStatus).trim().toLowerCase();

  return {
    id: proposalId,
    proposalId,
    taskId: pick(p, ["task_id", "source_task_id"]) ?? p?.metadata?.task_id ?? null,
    productId: String(
      pick(p, ["product_id", "shopify_product_id", "product_gid", "shopify_product_gid", "target_id"]) ?? ""
    ),
    productHandle: String(pick(p, ["product_handle", "handle"]) ?? "").trim().toLowerCase(),
    product: pick(p, ["product_title", "title", "product_name"]) ?? "Product",
    status: normalizedStatus,
    fieldRows,
    field: fieldRows[0]?.field ?? "description",
    before: fieldRows[0]?.before ?? "",
    after: fieldRows[0]?.after ?? "",
    match: pick(p, ["confidence", "match_score"]),
  };
}

function formatUtcDate(isoString) {
  if (!isoString) return "—";
  const d = new Date(isoString);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toISOString().slice(0, 10);
}

function getCollectionMeta(c) {
  const isAutomated = Boolean(c?.ruleSet);
  const count = Number(c?.productsCount?.count ?? 0);
  const seoTitle = String(c?.seo?.title || "").trim();
  const seoDescription = String(c?.seo?.description || "").trim();
  const hasCompleteSeo = Boolean(seoTitle && seoDescription);
  const hasPartialSeo = Boolean(seoTitle || seoDescription) && !hasCompleteSeo;
  const isActive = count > 0;
  return {
    isAutomated,
    typeLabel: isAutomated ? "Automated" : "Manual",
    count,
    seoTitle,
    seoDescription,
    hasCompleteSeo,
    hasPartialSeo,
    isActive,
    statusLabel: isActive ? "Active" : "Empty",
  };
}

// eslint-disable-next-line react/prop-types
function StatusBadge({ ok, partial, label }) {
  if (ok) return <Badge tone="success">OK</Badge>;
  return <Badge tone={partial ? "attention" : "critical"}>{label}</Badge>;
}

const thStyle = {
  textAlign: "left",
  padding: "10px 14px",
  fontSize: 13,
  fontWeight: 600,
  color: "#616161",
  background: "#f6f6f7",
  borderBottom: "1px solid #e1e3e5",
};
const tdStyle = { padding: "14px", verticalAlign: "top", fontSize: 14, borderTop: "1px solid #e1e3e5" };
const clamp3 = {
  display: "-webkit-box",
  WebkitLineClamp: 3,
  WebkitBoxOrient: "vertical",
  overflow: "hidden",
};

export default function CollectionsAgentPage() {
  const { collections: loaderCollections = [], products: loaderProducts = [], error } = useLoaderData();
  const [searchParams, setSearchParams] = useSearchParams();
  const revalidator = useRevalidator();
  const createFetcher = useFetcher();

  const [collections, setCollections] = useState(loaderCollections);
  const [products, setProducts] = useState(loaderProducts);
  const [verifiedCollectionOverrides, setVerifiedCollectionOverrides] = useState({});
  const [verifiedProductOverrides, setVerifiedProductOverrides] = useState({});
  const unmountAbortRef = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    unmountAbortRef.current = controller;
    return () => {
      controller.abort();
    };
  }, []);

  useEffect(() => {
    setCollections(
      loaderCollections.map((c) =>
        verifiedCollectionOverrides[c.id] ? { ...c, ...verifiedCollectionOverrides[c.id] } : c
      )
    );
  }, [loaderCollections, verifiedCollectionOverrides]);

  useEffect(() => {
    setProducts(
      loaderProducts.map((p) =>
        verifiedProductOverrides[p.id] ? { ...p, ...verifiedProductOverrides[p.id] } : p
      )
    );
  }, [loaderProducts, verifiedProductOverrides]);

  const selectedCollections = (searchParams.get("collections") || "").split(",").filter(Boolean);

  // Collection-level SEO optimization state (independent of product SEO)
  const [collectionFields, setCollectionFields] = useState(["seo_title", "seo_description"]);
  const [collectionInstructions, setCollectionInstructions] = useState("");
  const [collectionAudits, setCollectionAudits] = useState({});
  const [collectionApprovedFields, setCollectionApprovedFields] = useState({});
  const [collectionHistory, setCollectionHistory] = useState([]);
  const [proposingCollections, setProposingCollections] = useState(false);
  const [applyingCollectionId, setApplyingCollectionId] = useState(null);
  const [undoingAuditId, setUndoingAuditId] = useState(null);
  const [productComparisons, setProductComparisons] = useState({});

  // Filters, search, sorting, pagination
  const [searchQuery, setSearchQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [seoFilter, setSeoFilter] = useState("all");
  const [sortBy, setSortBy] = useState("title_asc");
  const [page, setPage] = useState(1);

  // Details & Create modals
  const [detailCollection, setDetailCollection] = useState(null);
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [newSeoTitle, setNewSeoTitle] = useState("");
  const [newSeoDescription, setNewSeoDescription] = useState("");

  // Agent product optimization state
  const [fields, setFields] = useState(["description"]);
  const [onlyMissing, setOnlyMissing] = useState(true);
  const [prompt, setPrompt] = useState("");
  const [rows, setRows] = useState([]);
  const [approved, setApproved] = useState(new Set());
  const [expanded, setExpanded] = useState(new Set());
  const [busy, setBusy] = useState(false);
  const [applying, setApplying] = useState(false);
  const [progress, setProgress] = useState("");
  const [message, setMessage] = useState(null);
  const [historyError, setHistoryError] = useState(null);
  const busyRef = useRef(false);
  busyRef.current = busy || applying;

  const loadCollectionHistory = useCallback(async () => {
    if (busyRef.current) return;
    const signal = unmountAbortRef.current?.signal;
    try {
      const res = await getCollectionSeoHistory({ limit: 50, signal, timeoutMs: 25000 });
      if (signal?.aborted || !Array.isArray(res?.history)) return;
      setHistoryError(null);
      setCollectionHistory(res.history);
      setCollectionAudits((prev) => {
        const next = { ...prev };
        for (const rec of res.history) {
          if (rec?.collection_id && !next[rec.collection_id]) {
            next[rec.collection_id] = rec;
          }
        }
        return next;
      });
    } catch (error) {
      if (error?.isAbort || signal?.aborted) return;
      console.error("Collection SEO history failed to load:", error);
      setHistoryError(error?.message || "Could not load collection history.");
    }
  }, []);

  useEffect(() => {
    loadCollectionHistory();
  }, [loadCollectionHistory]);

  useEffect(() => {
    if (createFetcher.data?.ok) {
      setCreateModalOpen(false);
      setNewTitle("");
      setNewDescription("");
      setNewSeoTitle("");
      setNewSeoDescription("");
      setMessage({ tone: "success", text: `Created collection "${createFetcher.data.collection?.title || ""}".` });
      revalidator.revalidate();
    }
  }, [createFetcher.data, revalidator]);

  const stats = useMemo(() => {
    let active = 0;
    let automated = 0;
    let manual = 0;
    let missingSeo = 0;
    for (const c of collections) {
      const m = getCollectionMeta(c);
      if (m.isActive) active += 1;
      if (m.isAutomated) automated += 1;
      else manual += 1;
      if (!m.hasCompleteSeo) missingSeo += 1;
    }
    return {
      total: collections.length,
      active,
      automated,
      manual,
      missingSeo,
    };
  }, [collections]);

  const filteredCollections = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = collections.filter((c) => {
      const m = getCollectionMeta(c);
      if (q) {
        const hay = `${c.title || ""} ${c.handle || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (typeFilter === "automated" && !m.isAutomated) return false;
      if (typeFilter === "manual" && m.isAutomated) return false;
      if (statusFilter === "active" && !m.isActive) return false;
      if (statusFilter === "empty" && m.isActive) return false;
      if (seoFilter === "complete" && !m.hasCompleteSeo) return false;
      if (seoFilter === "missing" && m.hasCompleteSeo) return false;
      return true;
    });

    list.sort((a, b) => {
      const ma = getCollectionMeta(a);
      const mb = getCollectionMeta(b);
      if (sortBy === "title_desc") return String(b.title || "").localeCompare(String(a.title || ""));
      if (sortBy === "products_desc") return mb.count - ma.count;
      if (sortBy === "updated_desc") return String(b.updatedAt || "").localeCompare(String(a.updatedAt || ""));
      return String(a.title || "").localeCompare(String(b.title || ""));
    });

    return list;
  }, [collections, searchQuery, typeFilter, statusFilter, seoFilter, sortBy]);

  const totalPages = Math.max(1, Math.ceil(filteredCollections.length / PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const pagedCollections = filteredCollections.slice(
    (currentPage - 1) * PAGE_SIZE,
    currentPage * PAGE_SIZE
  );

  const collectionSel = useIndexResourceState(pagedCollections);

  const hasActiveFilters =
    Boolean(searchQuery.trim()) ||
    typeFilter !== "all" ||
    statusFilter !== "all" ||
    seoFilter !== "all" ||
    sortBy !== "title_asc";

  const clearFilters = () => {
    setSearchQuery("");
    setTypeFilter("all");
    setStatusFilter("all");
    setSeoFilter("all");
    setSortBy("title_asc");
    setPage(1);
  };

  const visibleProducts = onlyMissing ? products.filter(hasAnyMissing) : products;
  const byNumeric = new Map(products.map((p) => [numericId(p.id), p]));
  const byTitle = new Map(
    products.map((p) => [String(p.title || "").trim().toLowerCase(), p])
  );
  const byHandle = new Map(
    products.map((p) => [String(p.handle || "").trim().toLowerCase(), p])
  );
  const findLive = (r) =>
    byNumeric.get(numericId(r.productId)) ??
    byHandle.get(String(r.productHandle || "").trim().toLowerCase()) ??
    byTitle.get(String(r.product || "").trim().toLowerCase());

  const productSel = useIndexResourceState(visibleProducts);

  const toggleCollectionInspection = (id) => {
    const next = selectedCollections.includes(id)
      ? selectedCollections.filter((c) => c !== id)
      : [...selectedCollections, id];
    setSearchParams(next.length ? { collections: next.join(",") } : {});
    setRows([]);
    setApproved(new Set());
    productSel.clearSelection();
  };

  const toggleField = (key) =>
    setFields((prev) => (prev.includes(key) ? prev.filter((f) => f !== key) : [...prev, key]));

  const toggleApproved = (id) =>
    setApproved((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const toggleAllApproved = () => {
    const proposalIds = [...new Set(rows.map((r) => r.proposalId || r.id))];

    setApproved(
      approved.size === proposalIds.length
        ? new Set()
        : new Set(proposalIds)
    );
  };

  const toggleExpanded = (id) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const discard = () => {
    setRows([]);
    setApproved(new Set());
  };

  const runPreview = async () => {
    const extra = prompt.trim();
    const productJobs = products
      .filter((p) => productSel.selectedResources.includes(p.id))
      .map((p) => {
        const missing = missingOf(p);
        const selectedFields = FIELD_OPTIONS.filter(
          (f) => fields.includes(f.key) && f.checks.some((c) => missing[c])
        );
        return { p, selectedFields };
      })
      .filter(({ selectedFields }) => selectedFields.length > 0);

    if (!productJobs.length) {
      setMessage({ tone: "info", text: "Select products that have missing data in the ticked fields." });
      return;
    }

    setBusy(true);
    setMessage(null);
    discard();
    const failed = [];
    const runTaskIds = new Set();
    const allBuiltRows = [];
    const signal = unmountAbortRef.current?.signal || null;

    const toTargetFields = (selectedFields) => {
      const out = [];
      for (const f of selectedFields) {
        if (f.key === "description") out.push("descriptionHtml");
        else if (f.key === "seo") out.push("seo_title", "seo_description");
        else if (f.key === "images") out.push("image_alt_text");
        else if (f.key === "tags") out.push("tags");
      }
      return out;
    };

    const appendProductProposals = (proposalsForProduct) => {
      if (!proposalsForProduct.length) return;
      const expandedRows = proposalsForProduct.flatMap((proposal) => {
        const fieldRows = proposal.fieldRows?.length
          ? proposal.fieldRows
          : [{
              field: proposal.field || "description",
              before: proposal.before || "",
              after: proposal.after || "",
            }];

        return fieldRows.map((fieldRow, index) => ({
          ...proposal,
          ...fieldRow,
          proposalId: proposal.proposalId || proposal.id,
          id: `${proposal.proposalId || proposal.id}:${fieldRow.field}:${index}`,
        }));
      });
      if (!expandedRows.length) return;

      allBuiltRows.push(...expandedRows);
      setRows((prev) => [...prev, ...expandedRows]);
      setApproved((prev) => {
        const next = new Set(prev);
        for (const r of expandedRows) next.add(r.proposalId || r.id);
        return next;
      });
      setProductComparisons((prev) => {
        const next = { ...prev };
        for (const r of expandedRows) {
          const live = findLive(r);
          if (!live) continue;
          const prevEntry = next[live.id] || {
            original: {
              title: live.title || "",
              seo_title: live.seoTitle || "",
              seo_description: live.seoDescription || "",
              descriptionHtml: live.description || "",
              alt: live.alt || "",
              media: live.imageUrl || "",
              productType: live.productType || "",
              tags: live.tags || [],
            },
            fields: {},
            proposed: false,
            verified: false,
            failed: false,
          };
          const fKey = canonicalProposalField(r.field) || r.field;
          const liveOriginalValue = liveValue(live, fKey);
          const originalValue =
            prevEntry.original[fKey] !== undefined
              ? prevEntry.original[fKey]
              : liveOriginalValue !== ""
                ? liveOriginalValue
                : r.before;
          const afterValue = fKey === "tags"
            ? String(r.after || "")
                .split(",")
                .map((tag) => tag.trim())
                .filter(Boolean)
            : r.after;
          prevEntry.fields[fKey] = {
            before: originalValue,
            after: afterValue,
            status: "Proposed",
          };
          prevEntry.proposed = true;
          next[live.id] = { ...prevEntry };
        }
        return next;
      });
    };

    try {
      let completedProducts = 0;
      setProgress(`Generating proposals (0/${productJobs.length})...`);

      const results = await mapWithConcurrency(productJobs, 3, async ({ p, selectedFields }) => {
        const targetFields = toTargetFields(selectedFields);
        const commands = selectedFields.map((f) => f.command).join(", ");
        const text = `${commands} for this product ${p.title}.${extra ? ` Note: ${extra}` : ""}`;
        const clientRequestId = `collections-preview-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;

        let started = null;
        let jobError = null;
        for (let attempt = 1; attempt <= 2; attempt += 1) {
          try {
            started = await sendAgentMessageAsyncApi({
              message: text,
              conversation_id: null,
              scope: "specific_product",
              product_ids: [p.id],
              target_fields: targetFields,
              async_mode: true,
              client_request_id: clientRequestId,
              timeoutMs: 20000,
              signal,
            });
            jobError = null;
            break;
          } catch (err) {
            if (err?.isAbort || signal?.aborted) throw err;
            jobError = err;
            if (attempt < 2 && !err?.isAuthError) {
              await new Promise((r) => setTimeout(r, 1500));
            }
          }
        }

        let op = started;
        const opId = started?.operation_id;
        if (!jobError && opId) {
          const deadline = Date.now() + 180000;
          const isOpRunning = (o) => {
            const s = String(o?.operation_status || o?.status || "").toLowerCase();
            return s === "running" || s === "queued" || s === "";
          };
          while (isOpRunning(op) && Date.now() < deadline && !signal?.aborted) {
            await new Promise((r) => setTimeout(r, 3000));
            if (signal?.aborted) break;
            const pollController = new AbortController();
            const pollTimer = setTimeout(() => pollController.abort(), 20000);
            try {
              op = await getOperationStatus(opId, { signal: pollController.signal });
            } catch {
              // Transient poll error; keep polling until deadline.
            } finally {
              clearTimeout(pollTimer);
            }
          }
          const finalStatus = String(op?.operation_status || op?.status || "").toLowerCase();
          if (finalStatus === "failed" || finalStatus === "cancelled") {
            jobError = new Error(op?.error_details || op?.result?.message || "Preview failed");
          } else if (isOpRunning(op)) {
            jobError = new Error("Preview timed out at status polling limit");
          }
        }

        const reply = op?.result ? { ...op, ...op.result } : op;
        const replyTaskId = reply?.task_id ?? op?.linked_task_id ?? op?.task_id;
        if (replyTaskId) runTaskIds.add(String(replyTaskId));

        if (!jobError) {
          const inlineProps = Array.isArray(reply?.proposals) ? reply.proposals : [];
          let mappedProps = inlineProps
            .map((rawProp) =>
              normalizeProposal({
                ...rawProp,
                task_id: rawProp?.task_id || replyTaskId || null,
              })
            )
            .filter((r) => r.id && r.fieldRows?.length);

          if (!mappedProps.length && replyTaskId) {
            try {
              const raw = await listProposals({
                task_id: String(replyTaskId),
                status: "pending",
                limit: 20,
                compact: true,
              });
              mappedProps = toList(raw)
                .map(normalizeProposal)
                .filter((r) => r.id && (r.status === "pending" || r.status === "proposed"));
            } catch {
              // Fallback below after loop
            }
          }

          if (mappedProps.length) {
            appendProductProposals(mappedProps);
          }
        }

        completedProducts += 1;
        setProgress(`Generating proposals (${completedProducts}/${productJobs.length}): ${p.title}`);
        return { p, reply, error: jobError, taskId: replyTaskId };
      });

      for (const { p, reply, error: jobError } of results) {
        if (jobError) {
          failed.push(`${p.title} (${jobError?.message || "request failed"})`);
          continue;
        }
        const status = String(reply?.status ?? reply?.operation_status ?? "");
        if (/not_found|error|fail/i.test(status)) {
          failed.push(`${p.title} (${status})`);
        }
      }

      if (!allBuiltRows.length && !signal?.aborted) {
        setProgress("Loading agent proposals...");
        const wantedIds = new Set(productJobs.map((j) => numericId(j.p.id)).filter(Boolean));
        const raw = await listProposals({
          status: "pending",
          limit: Math.max(20, productJobs.length * 3),
          compact: true,
        });
        const matched = toList(raw)
          .map(normalizeProposal)
          .filter(
            (r) =>
              r.id &&
              (r.status === "pending" || r.status === "proposed") &&
              wantedIds.has(numericId(r.productId)) &&
              (!runTaskIds.size || runTaskIds.has(String(r.taskId ?? "")))
          );
        appendProductProposals(matched);
      }

      const finalRowCount = allBuiltRows.length;
      if (failed.length && !finalRowCount) {
        setMessage({ tone: "critical", text: `Agent could not generate proposals: ${failed.join(", ")}` });
      } else if (!finalRowCount) {
        setMessage({
          tone: "warning",
          text: fields.length === 1 && fields[0] === "images"
            ? "No image alt-text proposals were generated. All selected products may already have suitable alt text or may not contain eligible images."
            : "No pending proposals matched the selected products.",
        });
      } else if (failed.length) {
        setMessage({
          tone: "warning",
          text: `Proposals ready. Skipped: ${failed.join(", ")}.`,
        });
      }
    } catch (e) {
      if (!e?.isAbort && !signal?.aborted) {
        setMessage({ tone: "critical", text: e?.message || "Agent preview failed." });
      }
    } finally {
      setBusy(false);
      setProgress("");
    }
  };

  const applyApproved = async () => {
    const chosen = [
      ...new Map(
        rows
          .filter((r) => approved.has(r.proposalId || r.id))
          .map((r) => [r.proposalId || r.id, r])
      ).values(),
    ];

    if (!chosen.length) return;

    setApplying(true);
    setMessage(null);

    try {
      let summary;
      try {
        summary = await applyCollectionProductProposals({
          chosen,
          rows,
          confirmTask: confirmAgentTaskAsync,
          approveProposal: approveDescriptionProposal,
          getProposal: getDescriptionProposal,
          verifyProposal: verifyDescriptionProposal,
          getOperationStatus,
          getOperationByClientRequestId,
          findLive,
          signal: unmountAbortRef.current?.signal || null,
          requestTimeoutMs: 600000,
          concurrency: 3,
          onProgress: setProgress,
        });
      } catch (err) {
        setMessage({
          tone: "critical",
          text: err?.message || "Failed to apply approved proposals.",
        });
        return;
      }

      for (const item of summary.results) {
        if (!item?.live) continue;
        const { live, proposalRows, outcome, verifiedProduct: vp, isVerified, fieldResults } = item;

        if (isVerified && vp) {
          setVerifiedProductOverrides((prev) => ({
            ...prev,
            [live.id]: {
              title: vp.title ?? live.title,
              description: stripHtml(
                vp.descriptionHtml ?? vp.description ?? live.description
              ),
              seoTitle: vp.seo?.title ?? live.seoTitle,
              seoDescription: vp.seo?.description ?? live.seoDescription,
              tags: Array.isArray(vp.tags) ? vp.tags : live.tags,
              alt:
                vp.media?.nodes?.[0]?.alt ??
                vp.media?.nodes?.[0]?.image?.altText ??
                vp.featuredImage?.altText ??
                live.alt,
            },
          }));
        }

        setProductComparisons((prev) => {
          const entry = prev[live.id] || {
            original: {
              title: live.title || "",
              seo_title: live.seoTitle || "",
              seo_description: live.seoDescription || "",
              descriptionHtml: live.description || "",
              alt: live.alt || "",
              media: live.imageUrl || "",
              productType: live.productType || "",
              tags: live.tags || [],
            },
            fields: {},
          };

          const updatedFields = { ...entry.fields };

          for (const row of proposalRows) {
            const field = row.field;
            const backendFieldKey =
              field === "seo_title"
                ? "seo.title"
                : field === "seo_description"
                  ? "seo.description"
                  : field === "alt"
                    ? "image_alt_text"
                    : field;
            const perField = fieldResults?.[backendFieldKey] || fieldResults?.[field];
            const perFieldStatus = String(perField?.status || "").toLowerCase();

            if (perFieldStatus === "failed" || (outcome === "failed" && perFieldStatus !== "applied")) {
              updatedFields[field] = {
                before: entry.original[field] ?? row.before,
                after: entry.original[field] ?? row.before,
                status: "Failed",
                reason: perField?.reason || item.reason || "Shopify update failed",
              };
              continue;
            }
            if (perFieldStatus === "skipped") {
              updatedFields[field] = {
                before: entry.original[field] ?? row.before,
                after: entry.original[field] ?? row.before,
                status: "Skipped",
                reason: perField?.reason || "Skipped",
              };
              continue;
            }
            if (outcome === "pending" && perFieldStatus !== "applied") {
              updatedFields[field] = {
                before: entry.original[field] ?? row.before,
                after: row.after,
                status: "Verification pending",
              };
              continue;
            }

            let verifiedValue = row.after;
            if (field === "title") {
              verifiedValue = vp?.title ?? row.after;
            } else if (field === "descriptionHtml") {
              verifiedValue = stripHtml(vp?.descriptionHtml ?? row.after);
            } else if (field === "seo_title") {
              verifiedValue = vp?.seo?.title ?? row.after;
            } else if (field === "seo_description") {
              verifiedValue = vp?.seo?.description ?? row.after;
            } else if (field === "tags") {
              verifiedValue = Array.isArray(vp?.tags)
                ? vp.tags
                : String(row.after || "")
                    .split(",")
                    .map((tag) => tag.trim())
                    .filter(Boolean);
            } else if (field === "productType") {
              verifiedValue = vp?.productType ?? row.after;
            } else if (field === "alt") {
              verifiedValue =
                vp?.media?.nodes?.[0]?.alt ??
                vp?.media?.nodes?.[0]?.image?.altText ??
                vp?.featuredImage?.altText ??
                row.after;
            }

            updatedFields[field] = {
              before: entry.original[field] ?? row.before,
              after: verifiedValue,
              status: isVerified ? "Verified" : "Verification pending",
            };
          }

          return {
            ...prev,
            [live.id]: {
              ...entry,
              verified: outcome === "verified" && prev[live.id]?.failed !== true,
              failed: outcome === "failed" || prev[live.id]?.failed === true,
              fields: updatedFields,
            },
          };
        });
      }

      revalidator.revalidate();

      if (summary.failedProducts.length || summary.pendingProducts.length) {
        const parts = [
          `Applied ${summary.appliedProductsCount} of ${summary.totalProducts} product(s) (${summary.proposalsApplied} of ${summary.totalProposals} proposal(s)).`,
        ];
        if (summary.pendingProducts.length) {
          parts.push(`Verification pending: ${summary.pendingProducts.join(" | ")}`);
        }
        if (summary.failedProducts.length) {
          parts.push(`Failed: ${summary.failedProducts.join(" | ")}`);
        }
        setMessage({
          tone: "warning",
          text: parts.join(" "),
        });
      } else {
        setMessage({
          tone: "success",
          text: `Applied ${summary.appliedProductsCount} of ${summary.totalProducts} product(s) (${summary.proposalsApplied} approved proposal(s) verified in Shopify).`,
        });
        discard();
      }
    } finally {
      setApplying(false);
      setProgress("");
    }
  };

  const selectedCollectionObjects = useMemo(
    () => collections.filter((c) => selectedCollections.includes(c.id)),
    [collections, selectedCollections]
  );

  const toggleCollectionFieldOption = (fieldKey) =>
    setCollectionFields((prev) =>
      prev.includes(fieldKey) ? prev.filter((f) => f !== fieldKey) : [...prev, fieldKey]
    );

  const handleProposeCollectionSeo = async () => {
    if (!selectedCollections.length || !collectionFields.length) return;
    setProposingCollections(true);
    setMessage(null);
    try {
      const res = await proposeCollectionSeo({
        collectionIds: selectedCollections,
        targetFields: collectionFields,
        instructions: collectionInstructions,
      });
      const proposals = Array.isArray(res?.proposals) ? res.proposals : [];
      setCollectionAudits((prev) => {
        const next = { ...prev };
        for (const rec of proposals) {
          if (rec?.collection_id) next[rec.collection_id] = rec;
        }
        return next;
      });
      setCollectionApprovedFields((prev) => {
        const next = { ...prev };
        for (const rec of proposals) {
          const cid = rec?.collection_id;
          if (!cid) continue;
          const map = {};
          for (const k of Object.keys(rec.proposed_values || {})) {
            map[k] = false;
          }
          next[cid] = map;
        }
        return next;
      });

      setCollectionHistory((prev) => {
        const incoming = proposals.filter((rec) => rec?.audit_id);
        const incomingIds = new Set(incoming.map((rec) => rec.audit_id));
        return [
          ...incoming,
          ...prev.filter((rec) => !incomingIds.has(rec.audit_id)),
        ];
      });

      setMessage({
        tone: "info",
        text: `Generated collection SEO proposals for ${proposals.length} collection(s). Review Before & After and approve before saving to Shopify.`,
      });
    } catch (e) {
      setMessage({ tone: "critical", text: e?.message || "Failed to generate collection SEO proposals." });
    } finally {
      setProposingCollections(false);
    }
  };

  const handleToggleCollectionField = (collectionId, fieldKey) => {
    setCollectionApprovedFields((prev) => ({
      ...prev,
      [collectionId]: {
        ...(prev[collectionId] || {}),
        [fieldKey]: !(prev[collectionId] || {})[fieldKey],
      },
    }));
  };

  const handleApplyCollectionAudit = async (collectionId, audit) => {
    const approvedMap = collectionApprovedFields[collectionId] || {};
    const approvedFieldsPayload = {};
    for (const [k, v] of Object.entries(audit?.proposed_values || {})) {
      if (approvedMap[k]) approvedFieldsPayload[k] = v;
    }
    if (!Object.keys(approvedFieldsPayload).length) return;

    setApplyingCollectionId(collectionId);
    setMessage(null);
    try {
      const res = await applyCollectionSeo({
        auditId: audit.audit_id,
        approved: true,
        approvedFields: approvedFieldsPayload,
      });
      const updated = res?.record;
      if (updated) {
        setCollectionAudits((prev) => ({ ...prev, [collectionId]: updated }));
        setCollectionHistory((prev) => [
          updated,
          ...prev.filter((h) => h.audit_id !== updated.audit_id),
        ]);
        const v = updated.verified_values || {};
        if (updated.verification_status === "verified") {
          setVerifiedCollectionOverrides((prev) => ({
            ...prev,
            [collectionId]: {
              title: v.title || undefined,
              handle: v.handle || undefined,
              description: v.description || undefined,
              updatedAt: v.updated_at || new Date().toISOString(),
              seo: {
                title: v.seo_title ?? "",
                description: v.seo_description ?? "",
              },
            },
          }));
          setMessage({
            tone: "success",
            text: `Collection "${updated.collection_title}" saved and verified in Shopify.`,
          });
        } else {
          setMessage({
            tone: "warning",
            text: updated.error || "Collection saved, but live Shopify verification requires attention.",
          });
        }
      }
      revalidator.revalidate();
    } catch (e) {
      setMessage({ tone: "critical", text: e?.message || "Collection update failed in Shopify." });
    } finally {
      setApplyingCollectionId(null);
    }
  };

  const handleUndoCollectionAudit = async (auditId) => {
    setUndoingAuditId(auditId);
    setMessage(null);
    try {
      const res = await undoCollectionSeo(auditId, { approved: true });
      const updated = res?.record;
      if (updated) {
        setCollectionAudits((prev) => ({ ...prev, [updated.collection_id]: updated }));
        setCollectionHistory((prev) =>
          prev.map((h) => (h.audit_id === updated.audit_id ? updated : h))
        );
        const v = updated.verified_values || {};
        setVerifiedCollectionOverrides((prev) => ({
          ...prev,
          [updated.collection_id]: {
            title: v.title || undefined,
            handle: v.handle || undefined,
            description: v.description || undefined,
            updatedAt: v.updated_at || new Date().toISOString(),
            seo: {
              title: v.seo_title ?? "",
              description: v.seo_description ?? "",
            },
          },
        }));
        setMessage({
          tone: "success",
          text: `Restored original fields for "${updated.collection_title}" and verified in Shopify.`,
        });
      }
      revalidator.revalidate();
    } catch (e) {
      setMessage({ tone: "critical", text: e?.message || "Collection Undo failed." });
    } finally {
      setUndoingAuditId(null);
    }
  };

  const optimizationSummary = useMemo(() => {
    const colRecs = selectedCollectionObjects
      .map((c) => collectionAudits[c.id])
      .filter(Boolean);
    const prodEntries = Object.values(productComparisons);
    return {
      collection: {
        proposed: colRecs.reduce((acc, r) => acc + Object.keys(r.proposed_values || {}).length, 0),
        approved: colRecs.reduce((acc, r) => acc + Object.keys(r.approved_values || {}).length, 0),
        selectedForApproval: colRecs.reduce((acc, r) => {
          const selected = collectionApprovedFields[r.collection_id] || {};
          return acc + Object.values(selected).filter(Boolean).length;
        }, 0),
        saved: colRecs
          .filter((r) => r.verification_status === "verified")
          .reduce((acc, r) => acc + (r.changed_fields || []).length, 0),
        failed: colRecs
          .filter((r) => r.shopify_mutation_status === "failed")
          .reduce((acc, r) => acc + (r.failed_fields || []).length, 0),
      },
      products: {
        analyzed: products.length,
        withChanges: prodEntries.filter((e) => e.proposed || e.verified || e.failed).length,
        updated: prodEntries.filter((e) => e.verified && !e.failed).length,
        unchanged: Math.max(0, products.length - prodEntries.filter((e) => e.proposed || e.verified || e.failed).length),
        failed: prodEntries.filter((e) => e.failed).length,
      },
    };
  }, [selectedCollectionObjects, collectionAudits, collectionApprovedFields, productComparisons, products.length]);

  const isRevalidating = revalidator.state === "loading";

  return (
    <Page
      title="Collections"
      subtitle={`Manage Shopify collections, SEO readiness, and AI-assisted product improvements (${stats.total} total)`}
      primaryAction={{
        content: "Create collection",
        icon: PlusIcon,
        onAction: () => setCreateModalOpen(true),
      }}
      secondaryActions={[
        {
          content: isRevalidating ? "Refreshing..." : "Refresh",
          icon: RefreshIcon,
          loading: isRevalidating,
          onAction: () => revalidator.revalidate(),
        },
      ]}
    >
      <Layout>
        <Layout.Section>
          <BlockStack gap="400">
            {error && (
              <Banner tone="critical" title="Unable to load Shopify collections">
                <Text as="p" variant="bodySm">{error}</Text>
              </Banner>
            )}

            {message && (
              <Banner tone={message.tone} onDismiss={() => setMessage(null)}>
                <Text as="p" variant="bodySm">{message.text}</Text>
              </Banner>
            )}

            {/* Overview Statistics */}
            <InlineGrid columns={{ xs: 1, sm: 2, md: 5 }} gap="300">
              <Card padding="300">
                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" tone="subdued">Total collections</Text>
                  <Text as="p" variant="headingLg">{stats.total}</Text>
                </BlockStack>
              </Card>
              <Card padding="300">
                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" tone="subdued">Active (with products)</Text>
                  <Text as="p" variant="headingLg">{stats.active}</Text>
                </BlockStack>
              </Card>
              <Card padding="300">
                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" tone="subdued">Automated collections</Text>
                  <Text as="p" variant="headingLg">{stats.automated}</Text>
                </BlockStack>
              </Card>
              <Card padding="300">
                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" tone="subdued">Manual collections</Text>
                  <Text as="p" variant="headingLg">{stats.manual}</Text>
                </BlockStack>
              </Card>
              <Card padding="300">
                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" tone="subdued">Missing SEO info</Text>
                  <Text as="p" variant="headingLg" tone={stats.missingSeo > 0 ? "critical" : "success"}>
                    {stats.missingSeo}
                  </Text>
                </BlockStack>
              </Card>
            </InlineGrid>

            {/* Search, Filters & Sorting */}
            <Card padding="400">
              <BlockStack gap="300">
                <InlineGrid columns={{ xs: 1, sm: 2, lg: "2fr 1fr 1fr 1fr 1fr" }} gap="300" alignItems="end">
                  <TextField
                    label="Search collections"
                    placeholder="Search by collection name or handle..."
                    prefix={<SearchIcon />}
                    value={searchQuery}
                    onChange={(v) => {
                      setSearchQuery(v);
                      setPage(1);
                    }}
                    clearButton
                    onClearButtonClick={() => {
                      setSearchQuery("");
                      setPage(1);
                    }}
                    autoComplete="off"
                  />
                  <Select
                    label="Collection type"
                    options={[
                      { label: "All types", value: "all" },
                      { label: "Automated", value: "automated" },
                      { label: "Manual", value: "manual" },
                    ]}
                    value={typeFilter}
                    onChange={(v) => {
                      setTypeFilter(v);
                      setPage(1);
                    }}
                  />
                  <Select
                    label="Status"
                    options={[
                      { label: "All statuses", value: "all" },
                      { label: "Active (has products)", value: "active" },
                      { label: "Empty (0 products)", value: "empty" },
                    ]}
                    value={statusFilter}
                    onChange={(v) => {
                      setStatusFilter(v);
                      setPage(1);
                    }}
                  />
                  <Select
                    label="SEO status"
                    options={[
                      { label: "All SEO", value: "all" },
                      { label: "Complete SEO", value: "complete" },
                      { label: "Missing SEO", value: "missing" },
                    ]}
                    value={seoFilter}
                    onChange={(v) => {
                      setSeoFilter(v);
                      setPage(1);
                    }}
                  />
                  <Select
                    label="Sort by"
                    options={[
                      { label: "Title (A–Z)", value: "title_asc" },
                      { label: "Title (Z–A)", value: "title_desc" },
                      { label: "Product count", value: "products_desc" },
                      { label: "Last updated", value: "updated_desc" },
                    ]}
                    value={sortBy}
                    onChange={(v) => {
                      setSortBy(v);
                      setPage(1);
                    }}
                  />
                </InlineGrid>

                {hasActiveFilters && (
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="p" variant="bodyXs" tone="subdued">
                      Showing {filteredCollections.length} of {collections.length} collections
                    </Text>
                    <Button variant="plain" onClick={clearFilters}>
                      Clear filters
                    </Button>
                  </InlineStack>
                )}
              </BlockStack>
            </Card>

            {/* Collections IndexTable */}
            <Card padding="0">
              {isRevalidating && collections.length === 0 ? (
                <Box padding="600">
                  <InlineStack align="center" blockAlign="center" gap="200">
                    <Spinner size="small" accessibilityLabel="Loading collections" />
                    <Text as="p" variant="bodySm" tone="subdued">
                      Loading Shopify collections...
                    </Text>
                  </InlineStack>
                </Box>
              ) : filteredCollections.length === 0 ? (
                <Box padding="400">
                  <EmptyState
                    heading={collections.length === 0 ? "No collections found in this store" : "No collections match your filters"}
                    action={
                      collections.length === 0
                        ? { content: "Create collection", onAction: () => setCreateModalOpen(true) }
                        : { content: "Clear filters", onAction: clearFilters }
                    }
                    image=""
                  >
                    <Text as="p" variant="bodySm" tone="subdued">
                      {collections.length === 0
                        ? "Create your first Shopify collection or refresh to sync existing collections."
                        : "Try adjusting your search query or filter selections."}
                    </Text>
                  </EmptyState>
                </Box>
              ) : (
                <>
                  <IndexTable
                    resourceName={{ singular: "collection", plural: "collections" }}
                    itemCount={pagedCollections.length}
                    selectedItemsCount={
                      collectionSel.allResourcesSelected ? "All" : collectionSel.selectedResources.length
                    }
                    onSelectionChange={collectionSel.handleSelectionChange}
                    headings={[
                      { title: "Image" },
                      { title: "Collection name" },
                      { title: "Collection type" },
                      { title: "Product count" },
                      { title: "SEO title" },
                      { title: "Meta description" },
                      { title: "SEO status" },
                      { title: "Last updated" },
                      { title: "Actions" },
                    ]}
                  >
                    {pagedCollections.map((c, idx) => {
                      const meta = getCollectionMeta(c);
                      const isInspected = selectedCollections.includes(c.id);
                      return (
                        <IndexTable.Row
                          id={c.id}
                          key={c.id}
                          position={idx}
                          selected={collectionSel.selectedResources.includes(c.id)}
                        >
                          <IndexTable.Cell>
                            <Thumbnail
                              source={c.image?.url || ImageIcon}
                              alt={c.image?.altText || c.title}
                              size="extraSmall"
                            />
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <BlockStack gap="050">
                              <Text as="span" variant="bodySm" fontWeight="semibold">
                                {c.title}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                /{c.handle}
                              </Text>
                            </BlockStack>
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <Badge tone={meta.isAutomated ? "info" : undefined}>
                              {meta.typeLabel}
                            </Badge>
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <InlineStack gap="150" blockAlign="center">
                              <Text as="span" variant="bodySm">{meta.count}</Text>
                              {!meta.isActive && <Badge tone="attention">Empty</Badge>}
                            </InlineStack>
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <Text as="span" variant="bodySm" tone={meta.seoTitle ? "base" : "subdued"}>
                              {meta.seoTitle ? meta.seoTitle.slice(0, 40) + (meta.seoTitle.length > 40 ? "…" : "") : "Missing"}
                            </Text>
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <Text as="span" variant="bodySm" tone={meta.seoDescription ? "base" : "subdued"}>
                              {meta.seoDescription
                                ? meta.seoDescription.slice(0, 45) + (meta.seoDescription.length > 45 ? "…" : "")
                                : "Missing"}
                            </Text>
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            {meta.hasCompleteSeo ? (
                              <Badge tone="success">Optimized</Badge>
                            ) : meta.hasPartialSeo ? (
                              <Badge tone="attention">Needs attention</Badge>
                            ) : (
                              <Badge tone="critical">Missing SEO</Badge>
                            )}
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <Text as="span" variant="bodyXs" tone="subdued">
                              {formatUtcDate(c.updatedAt)}
                            </Text>
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <InlineStack gap="150" wrap={false}>
                              <Button
                                size="micro"
                                icon={ViewIcon}
                                onClick={() => setDetailCollection(c)}
                              >
                                Details
                              </Button>
                              <Button
                                size="micro"
                                variant={isInspected ? "primary" : "secondary"}
                                icon={CollectionIcon}
                                onClick={() => toggleCollectionInspection(c.id)}
                              >
                                {isInspected ? "Loaded" : "Products"}
                              </Button>
                            </InlineStack>
                          </IndexTable.Cell>
                        </IndexTable.Row>
                      );
                    })}
                  </IndexTable>

                  {totalPages > 1 && (
                    <Box padding="300">
                      <InlineStack align="center" blockAlign="center" gap="300">
                        <Pagination
                          hasPrevious={currentPage > 1}
                          onPrevious={() => setPage((p) => Math.max(1, p - 1))}
                          hasNext={currentPage < totalPages}
                          onNext={() => setPage((p) => Math.min(totalPages, p + 1))}
                          label={`Page ${currentPage} of ${totalPages}`}
                        />
                      </InlineStack>
                    </Box>
                  )}
                </>
              )}
            </Card>

            {/* Independent Collection SEO Optimization & Before/After Comparison */}
            {selectedCollections.length > 0 && (
              <Card padding="400">
                <BlockStack gap="300">
                  <BlockStack gap="050">
                    <Text as="h3" variant="headingMd">
                      Collection-Level SEO Optimization
                    </Text>
                    <Text as="p" variant="bodyXs" tone="subdued">
                      Optimize collection title, description, SEO title, meta description, and handle independently from products (works even for collections with 0 products).
                    </Text>
                  </BlockStack>
                  <InlineStack gap="300" wrap>
                    {[
                      { key: "title", label: "Collection title" },
                      { key: "descriptionHtml", label: "Collection description" },
                      { key: "seo_title", label: "SEO title" },
                      { key: "seo_description", label: "Meta description" },
                      { key: "handle", label: "Handle" },
                    ].map((opt) => (
                      <Checkbox
                        key={opt.key}
                        label={opt.label}
                        checked={collectionFields.includes(opt.key)}
                        onChange={() => toggleCollectionFieldOption(opt.key)}
                      />
                    ))}
                  </InlineStack>
                  <InlineGrid columns={{ xs: 1, md: "1fr auto" }} gap="300" alignItems="end">
                    <TextField
                      label="Collection SEO instructions (optional)"
                      value={collectionInstructions}
                      onChange={setCollectionInstructions}
                      placeholder="e.g. Highlight organic ingredients and fast shipping"
                      autoComplete="off"
                    />
                    <Button
                      variant="primary"
                      loading={proposingCollections}
                      disabled={collectionFields.length === 0 || proposingCollections}
                      onClick={handleProposeCollectionSeo}
                    >
                      {`Generate Collection SEO Proposals (${selectedCollections.length})`}
                    </Button>
                  </InlineGrid>
                  {historyError && (
                    <Banner
                      tone="warning"
                      action={{ content: "Retry", onAction: loadCollectionHistory }}
                      onDismiss={() => setHistoryError(null)}
                    >
                      {`Could not load collection history. ${historyError}`}
                    </Banner>
                  )}
                </BlockStack>
              </Card>
            )}

            <CollectionComparisonPanel
              selectedCollectionObjects={selectedCollectionObjects}
              collectionAudits={collectionAudits}
              collectionApprovedFields={collectionApprovedFields}
              onToggleCollectionField={handleToggleCollectionField}
              onApplyCollectionAudit={handleApplyCollectionAudit}
              onUndoCollectionAudit={handleUndoCollectionAudit}
              applyingCollectionId={applyingCollectionId}
              undoingAuditId={undoingAuditId}
              products={products}
              productComparisons={productComparisons}
              collectionHistory={collectionHistory}
              optimizationSummary={
                selectedCollectionObjects.length > 0 ? optimizationSummary : null
              }
            />

            {/* Agent Product Optimization Section (Preserved) */}
            {selectedCollections.length > 0 && (
              <BlockStack gap="400">
                <Card padding="400">
                  <BlockStack gap="300">
                    <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                      <BlockStack gap="050">
                        <Text as="h3" variant="headingMd">
                          Collection Products & AI Optimization
                        </Text>
                        <Text as="p" variant="bodyXs" tone="subdued">
                          {products.length} product(s) loaded from {selectedCollections.length} selected collection(s).
                        </Text>
                      </BlockStack>
                      <Checkbox
                        label="Only products with missing data"
                        checked={onlyMissing}
                        onChange={(v) => {
                          setOnlyMissing(v);
                          productSel.clearSelection();
                        }}
                      />
                    </InlineStack>

                    <InlineStack gap="300" wrap>
                      {FIELD_OPTIONS.map((f) => (
                        <Checkbox
                          key={f.key}
                          label={f.label}
                          checked={fields.includes(f.key)}
                          onChange={() => toggleField(f.key)}
                        />
                      ))}
                    </InlineStack>

                    <InlineGrid columns={{ xs: 1, md: "1fr auto" }} gap="300" alignItems="end">
                      <TextField
                        label="Additional instructions (optional)"
                        value={prompt}
                        onChange={setPrompt}
                        placeholder="e.g. Keep tone concise and include key product benefits"
                        autoComplete="off"
                      />
                      <Button
                        variant="primary"
                        loading={busy}
                        disabled={productSel.selectedResources.length === 0 || fields.length === 0 || applying}
                        onClick={runPreview}
                      >
                        Run Agent Preview ({productSel.selectedResources.length})
                      </Button>
                    </InlineGrid>

                    {progress && (
                      <Text as="p" variant="bodyXs" tone="subdued">
                        {progress}
                      </Text>
                    )}
                  </BlockStack>
                </Card>

                <Card padding="0">
                  <IndexTable
                    resourceName={{ singular: "product", plural: "products" }}
                    itemCount={visibleProducts.length}
                    selectedItemsCount={
                      productSel.allResourcesSelected ? "All" : productSel.selectedResources.length
                    }
                    onSelectionChange={productSel.handleSelectionChange}
                    headings={[
                      { title: "Product" },
                      { title: "Description" },
                      { title: "SEO" },
                      { title: "Image" },
                      { title: "Tags" },
                    ]}
                    emptyState={
                      <Box padding="400">
                        <Text as="p" tone="subdued">No products with missing data in the selected collections.</Text>
                      </Box>
                    }
                  >
                    {visibleProducts.map((p, index) => {
                      const m = missingOf(p);
                      return (
                        <IndexTable.Row
                          id={p.id}
                          key={p.id}
                          position={index}
                          selected={productSel.selectedResources.includes(p.id)}
                        >
                          <IndexTable.Cell>
                            <InlineStack gap="200" blockAlign="center" wrap={false}>
                              <Thumbnail source={p.imageUrl || ImageIcon} alt={p.title} size="extraSmall" />
                              <Text as="span" fontWeight="semibold">{p.title}</Text>
                            </InlineStack>
                          </IndexTable.Cell>
                          <IndexTable.Cell><StatusBadge ok={!m.description} label="Missing" /></IndexTable.Cell>
                          <IndexTable.Cell>
                            <StatusBadge
                              ok={!m.seoTitle && !m.seoDescription}
                              partial={!(m.seoTitle && m.seoDescription)}
                              label="Missing"
                            />
                          </IndexTable.Cell>
                          <IndexTable.Cell>
                            <StatusBadge ok={!m.image && !m.alt} partial={m.alt} label={m.alt ? "No alt" : "Missing"} />
                          </IndexTable.Cell>
                          <IndexTable.Cell><StatusBadge ok={!m.tags} label="Missing" /></IndexTable.Cell>
                        </IndexTable.Row>
                      );
                    })}
                  </IndexTable>
                </Card>

                {rows.length > 0 && (
                  <Card padding="0">
                    <Box padding="400">
                      <Text as="h3" variant="headingMd">Before vs. After Review</Text>
                    </Box>
                    <div style={{ overflowX: "auto" }}>
                      <table style={{ width: "100%", borderCollapse: "collapse", tableLayout: "fixed", minWidth: 720 }}>
                        <thead>
                          <tr>
                            <th style={{ ...thStyle, width: 44 }}>
                              <input
                                type="checkbox"
                                checked={rows.length > 0 && approved.size === new Set(rows.map((r) => r.proposalId || r.id)).size}
                                onChange={toggleAllApproved}
                                aria-label="Select all"
                              />
                            </th>
                            <th style={{ ...thStyle, width: "22%" }}>Product</th>
                            <th style={{ ...thStyle, width: "30%" }}>Before</th>
                            <th style={thStyle}>After</th>
                            <th style={{ ...thStyle, width: 110 }}>Field</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((r) => {
                            const live = findLive(r);
                            const liveBefore = liveValue(live, r.field);
                            const before = r.before !== "" ? r.before : liveBefore;
                            const beforeDisplay = before || (live ? "(empty)" : "(unavailable)");
                            const isOpen = expanded.has(r.id);
                            const isLong = (r.after ?? "").length > 160;
                            return (
                              <tr key={r.id}>
                                <td style={tdStyle}>
                                  <input
                                    type="checkbox"
                                    checked={approved.has(r.proposalId || r.id)}
                                    onChange={() => toggleApproved(r.proposalId || r.id)}
                                    aria-label={`Approve ${r.product}`}
                                  />
                                </td>
                                <td style={tdStyle}>
                                  <InlineStack gap="200" blockAlign="start" wrap={false}>
                                    <Thumbnail source={live?.imageUrl || ImageIcon} alt={r.product} size="small" />
                                    <Text as="span" fontWeight="semibold">{live?.title ?? r.product}</Text>
                                  </InlineStack>
                                </td>
                                <td style={{ ...tdStyle, background: "#f6f6f7", color: before ? "inherit" : "#8a8a8a" }}>
                                  <div style={isOpen ? undefined : clamp3}>{beforeDisplay}</div>
                                </td>
                                <td style={{ ...tdStyle, background: "#e3f1df" }}>
                                  <div style={isOpen ? undefined : clamp3}>{r.after || "(no text returned)"}</div>
                                  {isLong && (
                                    <Button variant="plain" onClick={() => toggleExpanded(r.id)}>
                                      {isOpen ? "Show less" : "Show more"}
                                    </Button>
                                  )}
                                </td>
                                <td style={tdStyle}>
                                  <Badge tone="success">{fieldLabel(r.field)}</Badge>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                    <Divider />
                    <Box padding="300">
                      <InlineStack align="space-between" blockAlign="center">
                        <Button onClick={discard} disabled={!rows.length || applying}>Discard</Button>
                        <Button
                          variant="primary"
                          loading={applying}
                          disabled={approved.size === 0}
                          onClick={applyApproved}
                        >
                          {`Apply ${approved.size} Approved Proposals`}
                        </Button>
                      </InlineStack>
                    </Box>
                  </Card>
                )}
              </BlockStack>
            )}
          </BlockStack>
        </Layout.Section>
      </Layout>

      {/* Collection Details Modal */}
      <Modal
        open={Boolean(detailCollection)}
        onClose={() => setDetailCollection(null)}
        title={detailCollection?.title || "Collection details"}
        primaryAction={{
          content: selectedCollections.includes(detailCollection?.id)
            ? "Unload products"
            : "Inspect collection products",
          onAction: () => {
            if (detailCollection?.id) {
              toggleCollectionInspection(detailCollection.id);
              setDetailCollection(null);
            }
          },
        }}
        secondaryActions={[
          { content: "Close", onAction: () => setDetailCollection(null) },
        ]}
      >
        {detailCollection && (() => {
          const meta = getCollectionMeta(detailCollection);
          return (
            <Modal.Section>
              <BlockStack gap="400">
                <InlineStack gap="300" blockAlign="center">
                  <Thumbnail
                    source={detailCollection.image?.url || ImageIcon}
                    alt={detailCollection.image?.altText || detailCollection.title}
                    size="large"
                  />
                  <BlockStack gap="100">
                    <Text as="h3" variant="headingMd">{detailCollection.title}</Text>
                    <Text as="p" variant="bodyXs" tone="subdued">/{detailCollection.handle}</Text>
                    <InlineStack gap="150">
                      <Badge tone={meta.isAutomated ? "info" : undefined}>{meta.typeLabel}</Badge>
                      <Badge tone={meta.isActive ? "success" : "attention"}>{meta.statusLabel}</Badge>
                      <Badge>{`${meta.count} products`}</Badge>
                    </InlineStack>
                  </BlockStack>
                </InlineStack>

                <Divider />

                <BlockStack gap="100">
                  <Text as="p" variant="bodyXs" fontWeight="semibold" tone="subdued">Description</Text>
                  <Text as="p" variant="bodySm">
                    {stripHtml(detailCollection.description) || "No description provided."}
                  </Text>
                </BlockStack>

                <InlineGrid columns={{ xs: 1, sm: 2 }} gap="300">
                  <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                    <BlockStack gap="100">
                      <Text as="p" variant="bodyXs" fontWeight="semibold" tone="subdued">SEO title</Text>
                      <Text as="p" variant="bodySm">{meta.seoTitle || "Missing"}</Text>
                    </BlockStack>
                  </Box>
                  <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                    <BlockStack gap="100">
                      <Text as="p" variant="bodyXs" fontWeight="semibold" tone="subdued">Meta description</Text>
                      <Text as="p" variant="bodySm">{meta.seoDescription || "Missing"}</Text>
                    </BlockStack>
                  </Box>
                </InlineGrid>

                <Text as="p" variant="bodyXs" tone="subdued">
                  Last updated: {formatUtcDate(detailCollection.updatedAt)}
                </Text>
              </BlockStack>
            </Modal.Section>
          );
        })()}
      </Modal>

      {/* Create Collection Modal */}
      <Modal
        open={createModalOpen}
        onClose={() => setCreateModalOpen(false)}
        title="Create collection"
        primaryAction={{
          content: "Create",
          loading: createFetcher.state !== "idle",
          disabled: !newTitle.trim() || createFetcher.state !== "idle",
          onAction: () => {
            createFetcher.submit(
              {
                intent: "create_collection",
                title: newTitle.trim(),
                description: newDescription.trim(),
                seoTitle: newSeoTitle.trim(),
                seoDescription: newSeoDescription.trim(),
              },
              { method: "post" }
            );
          },
        }}
        secondaryActions={[{ content: "Cancel", onAction: () => setCreateModalOpen(false) }]}
      >
        <Modal.Section>
          <BlockStack gap="300">
            {createFetcher.data?.error && (
              <Banner tone="critical">
                <Text as="p" variant="bodySm">{createFetcher.data.error}</Text>
              </Banner>
            )}
            <TextField
              label="Collection title"
              value={newTitle}
              onChange={setNewTitle}
              autoComplete="off"
              requiredIndicator
            />
            <TextField
              label="Description"
              value={newDescription}
              onChange={setNewDescription}
              multiline={3}
              autoComplete="off"
            />
            <TextField
              label="SEO title"
              value={newSeoTitle}
              onChange={setNewSeoTitle}
              autoComplete="off"
            />
            <TextField
              label="Meta description"
              value={newSeoDescription}
              onChange={setNewSeoDescription}
              multiline={2}
              autoComplete="off"
            />
          </BlockStack>
        </Modal.Section>
      </Modal>
      <Box paddingBlockStart="400">
        <CollectionIntelligencePanel
          collections={collections}
          products={products}
        />
      </Box>
    </Page>
  );
}
