/* eslint-disable react/prop-types */
import { useState, useCallback, useMemo, useEffect } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  Badge,
  Button,
  Icon,
  IndexTable,
  Checkbox,
  TextField,
  Select,
  Banner,
  Text,
  Divider,
  Pagination,
  EmptyState,
  Modal,
  InlineGrid,
  Thumbnail,
} from "@shopify/polaris";
import {
  RefreshIcon,
  CheckCircleIcon,
  AlertCircleIcon,
  AlertTriangleIcon,
  InfoIcon,
  SearchIcon,
  EditIcon,
  PlusIcon,
  DeleteIcon,
  MagicIcon,
  ImageIcon,
  BarcodeIcon,
  PackageIcon,
  VariantIcon,
} from "@shopify/polaris-icons";
import {
  scanStoreSkus,
  applySkuProposals,
  verifySkuReadback,
  rejectSkuProposals,
  scanStoreWeights,
  proposeWeightUpdates,
  applyWeightProposals,
  scanVariantOpportunities,
  decideVariantRecommendations,
  addManualVariantProposal,
  removeVariantProposal,
  autoGenerateVariantSuggestions,
  proposeVariants,
  autoPrepareVariants,
  applyVariantProposal,
  listQualityJobs,
  getQualityJob,
} from "../../api/agentChat";
import { ActionButton } from "../chat/ActionButton";
import {
  SKU_PAGE_SIZE,
  formatProductDisplayLabel,
  isSkuItemEligible,
  buildSkuProductGroups,
  filterSkuProductGroups,
  buildWeightProductGroups,
  filterWeightProducts,
  getHeaderCheckboxState,
  toggleSelectAllEligible,
  syncSkuSelection,
} from "./skuSelectionHelpers";
import {
  VARIANT_PAGE_SIZE,
  filterVariantProducts,
  getVariantProductHeaderCheckboxState,
  toggleSelectAllVariantProducts,
} from "./variantSelectionHelpers";

const WEIGHT_UNIT_OPTIONS = [
  { label: "Grams (g)", value: "GRAMS" },
  { label: "Kilograms (kg)", value: "KILOGRAMS" },
  { label: "Ounces (oz)", value: "OUNCES" },
  { label: "Pounds (lb)", value: "POUNDS" },
];

function toneForStatus(status) {
  if (status === "verified" || status === "completed" || status === "approved") return "success";
  if (
    status === "pending" ||
    status === "awaiting_approval" ||
    status === "partially_completed" ||
    status === "partial_success" ||
    status === "ready_to_apply" ||
    status === "applying" ||
    status === "applied" ||
    status === "verification_pending"
  ) {
    return "attention";
  }
  if (
    status === "failed" ||
    status === "rejected" ||
    status === "verification_required" ||
    status === "verification_failed" ||
    status === "negative" ||
    status === "invalid"
  ) {
    return "critical";
  }
  if (status === "duplicate" || status === "zero" || status === "missing") return "warning";
  return "info";
}

function humanVariantLabel(status) {
  const map = {
    no_recommendations: "No recommendations",
    awaiting_approval: "Awaiting approval",
    approved: "Approved",
    rejected: "Rejected",
    ready_to_apply: "Ready to create",
    applying: "Creating",
    applied: "Created",
    created: "Created",
    verified: "Verified",
    verification_pending: "Verification pending",
    failed: "Failed",
    eligible: "Eligible",
    no_additional_opportunities: "No additional opportunities",
    needs_review: "Needs review",
  };
  return map[String(status || "").toLowerCase()] || String(status || "No recommendations");
}

function formatCombo(optionValues) {
  return (optionValues || [])
    .map((o) => `${o.optionName || o.name || ""}: ${o.name || o.value || ""}`)
    .join(" / ");
}

export function CatalogQualityPanel() {
  const [selectedTab, setSelectedTab] = useState(0);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  // Phase 2: SKU state
  const [skuJob, setSkuJob] = useState(null);
  const [skuSelected, setSkuSelected] = useState({});
  const [skuEditedSuggestions, setSkuEditedSuggestions] = useState({});
  const [skuFilter, setSkuFilter] = useState("all_products");
  const [skuQuery, setSkuQuery] = useState("");
  const [skuPage, setSkuPage] = useState(1);
  const [skuConfirmOpen, setSkuConfirmOpen] = useState(false);
  const [activeSkuProductId, setActiveSkuProductId] = useState(null);
  const [skuLoading, setSkuLoading] = useState(false);

  // Phase 3: Weight state
  const [weightJob, setWeightJob] = useState(null);
  const [weightInputs, setWeightInputs] = useState({});
  const [weightSelected, setWeightSelected] = useState({});
  const [weightFilter, setWeightFilter] = useState("all_products");
  const [weightQuery, setWeightQuery] = useState("");
  const [weightPage, setWeightPage] = useState(1);
  const [weightLoading, setWeightLoading] = useState(false);

  // Phase 4: Variant state
  const [variantJob, setVariantJob] = useState(null);
  const [variantSelectedProducts, setVariantSelectedProducts] = useState({});
  const [variantProductFilter, setVariantProductFilter] = useState("all");
  const [variantProductQuery, setVariantProductQuery] = useState("");
  const [variantPage, setVariantPage] = useState(1);
  const [activeVariantProductId, setActiveVariantProductId] = useState(null);
  const [variantSelectedRecs, setVariantSelectedRecs] = useState({});
  const [variantEditingRecId, setVariantEditingRecId] = useState(null);
  const [variantEditOptions, setVariantEditOptions] = useState([]);
  const [variantCommercialForms, setVariantCommercialForms] = useState({});
  const [variantCreationMode, setVariantCreationMode] = useState(null); // null | "manual" | "auto"
  const [variantMissingFields, setVariantMissingFields] = useState({});
  const [variantPreviewReady, setVariantPreviewReady] = useState(false);
  const [variantLoading, setVariantLoading] = useState(false);

  // Load latest persisted SKU job on mount so Verified and Verification Pending survive page reload
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const listRes = await listQualityJobs({ jobType: "sku", limit: 1 });
        const latest = listRes?.jobs?.[0];
        if (!latest?.job_id || cancelled) return;
        const fullRes = await getQualityJob(latest.job_id, { jobType: "sku" });
        if (fullRes?.job && !cancelled) {
          setSkuJob(fullRes.job);
          const edits = {};
          for (const it of fullRes.job.items || []) {
            if (it.variant_id && it.after_sku) edits[it.variant_id] = it.after_sku;
          }
          setSkuEditedSuggestions(edits);
        }
      } catch {
        // Ignore if no prior SKU job exists yet
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // ---------------- SKU Handlers ----------------
  const handleScanSkus = useCallback(async () => {
    setSkuLoading(true);
    setError(null);
    setNotice(null);
    try {
      const res = await scanStoreSkus();
      const job = res?.job || null;
      setSkuJob(job);
      setSkuFilter("all_products");
      setSkuQuery("");
      setSkuPage(1);
      const sel = {};
      const edits = {};
      for (const it of job?.items || []) {
        if (isSkuItemEligible(it)) sel[it.variant_id] = true;
        if (it.variant_id && it.after_sku) edits[it.variant_id] = it.after_sku;
      }
      setSkuSelected(sel);
      setSkuEditedSuggestions(edits);
      setNotice(
        `Products scanned: ${job?.counts?.total_products ?? 0} • Variants scanned: ${job?.counts?.total_variants ?? 0} • Issues: ${job?.items?.length ?? 0}.`
      );
    } catch (err) {
      setError(err?.message || "Failed to scan store SKUs.");
    } finally {
      setSkuLoading(false);
    }
  }, []);

  const selectedSkuProposals = useMemo(
    () =>
      (skuJob?.items || [])
        .filter((it) => isSkuItemEligible(it) && skuSelected[it.variant_id])
        .map((it) => ({
          ...it,
          after_sku: String(skuEditedSuggestions[it.variant_id] ?? it.after_sku ?? "").trim(),
        })),
    [skuJob, skuSelected, skuEditedSuggestions]
  );

  const handleApplySkus = useCallback(async () => {
    if (!skuJob?.job_id) return;
    setSkuLoading(true);
    setError(null);
    setNotice(null);
    try {
      const approvedItems = selectedSkuProposals.map((it) => ({
        variant_id: it.variant_id,
        after_sku: it.after_sku,
      }));
      if (approvedItems.length === 0) {
        setError("Select at least one eligible SKU proposal to approve.");
        setSkuLoading(false);
        return;
      }
      const res = await applySkuProposals(skuJob.job_id, {
        approved: true,
        approvedItems,
        applyAll: false,
      });
      if (res?.job) {
        setSkuJob(res.job);
        setSkuSelected((prev) => syncSkuSelection(res.job.items || [], prev));
      }
      setSkuConfirmOpen(false);
      setNotice(
        `SKU update complete: ${res?.verified_count ?? 0} verified, ${res?.verification_pending_count ?? 0} verification pending, ${res?.failed_count ?? 0} failed.`
      );
    } catch (err) {
      setError(err?.message || "Failed to apply SKU proposals.");
    } finally {
      setSkuLoading(false);
    }
  }, [skuJob, selectedSkuProposals]);

  const handleRejectSelectedSkus = useCallback(async () => {
    if (!skuJob?.job_id) return;
    const variantIds = selectedSkuProposals.map((it) => it.variant_id);
    if (variantIds.length === 0) {
      setError("Select at least one eligible SKU suggestion to reject.");
      return;
    }
    setSkuLoading(true);
    setError(null);
    setNotice(null);
    try {
      const res = await rejectSkuProposals(skuJob.job_id, { variantIds });
      if (res?.job) {
        setSkuJob(res.job);
        setSkuSelected((prev) => syncSkuSelection(res.job.items || [], prev));
      }
      setNotice(`Rejected ${res?.rejected_count ?? variantIds.length} SKU suggestion(s).`);
    } catch (err) {
      setError(err?.message || "Failed to reject selected SKU suggestions.");
    } finally {
      setSkuLoading(false);
    }
  }, [skuJob, selectedSkuProposals]);

  const handleVerifySkuReadback = useCallback(async (variantIds = null) => {
    if (!skuJob?.job_id) return;
    setSkuLoading(true);
    setError(null);
    setNotice(null);
    try {
      const res = await verifySkuReadback(skuJob.job_id, { variantIds });
      if (res?.job) {
        setSkuJob(res.job);
        setSkuSelected((prev) => syncSkuSelection(res.job.items || [], prev));
      }
      setNotice(
        `Read-back check complete: ${res?.verified_count ?? 0} verified, ${res?.verification_pending_count ?? 0} still pending.`
      );
    } catch (err) {
      setError(err?.message || "Failed to verify SKU read-back from Shopify.");
    } finally {
      setSkuLoading(false);
    }
  }, [skuJob]);

  const skuProductGroups = useMemo(() => buildSkuProductGroups(skuJob), [skuJob]);
  const filteredSkuGroups = useMemo(
    () => filterSkuProductGroups(skuProductGroups, { filter: skuFilter, query: skuQuery }),
    [skuProductGroups, skuFilter, skuQuery]
  );

  const skuTotalPages = Math.max(1, Math.ceil(filteredSkuGroups.length / SKU_PAGE_SIZE));
  const safeSkuPage = Math.min(skuPage, skuTotalPages);
  const paginatedSkuGroups = useMemo(() => {
    const start = (safeSkuPage - 1) * SKU_PAGE_SIZE;
    return filteredSkuGroups.slice(start, start + SKU_PAGE_SIZE);
  }, [filteredSkuGroups, safeSkuPage]);

  const allFilteredEligibleSkuVariants = useMemo(
    () => filteredSkuGroups.flatMap((g) => (g.variants || []).filter(isSkuItemEligible)),
    [filteredSkuGroups]
  );

  const skuHeaderCheckbox = useMemo(
    () => getHeaderCheckboxState(allFilteredEligibleSkuVariants, skuSelected),
    [allFilteredEligibleSkuVariants, skuSelected]
  );

  const handleToggleSelectAllSkus = useCallback(() => {
    setSkuSelected((prev) => toggleSelectAllEligible(allFilteredEligibleSkuVariants, prev));
  }, [allFilteredEligibleSkuVariants]);

  const activeSkuGroup = useMemo(
    () => skuProductGroups.find((g) => g.product_id === activeSkuProductId) || null,
    [skuProductGroups, activeSkuProductId]
  );

  // ---------------- Weight Handlers ----------------
  const handleScanWeights = useCallback(async () => {
    setWeightLoading(true);
    setError(null);
    setNotice(null);
    try {
      const res = await scanStoreWeights();
      const job = res?.job || null;
      setWeightJob(job);
      setWeightFilter("all_products");
      setWeightQuery("");
      const groups = buildWeightProductGroups(job);
      const initInputs = {};
      for (const g of groups) {
        initInputs[g.product_id] = { value: "", unit: "GRAMS" };
      }
      setWeightInputs(initInputs);
      setWeightSelected({});
      setWeightPage(1);
      const wc = job?.counts || {};
      setNotice(
        `Scanned ${wc.total_products ?? groups.length} products (Zero Weight: ${wc.products_zero_weight ?? 0}, Missing Weight: ${wc.products_missing_weight ?? 0}, Invalid Weight: ${(wc.products_invalid_weight ?? 0) + (wc.products_negative_weight ?? 0)}, Valid Weight: ${wc.products_valid ?? 0}).`
      );
    } catch (err) {
      setError(err?.message || "Failed to scan store weights.");
    } finally {
      setWeightLoading(false);
    }
  }, []);

  const handleProposeWeights = useCallback(async () => {
    if (!weightJob?.job_id) return;
    const groups = buildWeightProductGroups(weightJob);
    const byPid = new Map(groups.map((g) => [g.product_id, g]));
    const entries = [];
    for (const [pid, v] of Object.entries(weightInputs)) {
      if (String(v?.value || "").trim() === "") continue;
      const g = byPid.get(pid);
      const targetVids = (g?.issue_variant_ids && g.issue_variant_ids.length > 0)
        ? g.issue_variant_ids
        : (g?.variant_ids || []);
      for (const vid of targetVids) {
        entries.push({
          variant_id: vid,
          value: Number(v.value),
          unit: v.unit || "GRAMS",
        });
      }
    }
    if (entries.length === 0) {
      setError("Enter at least one actual packaged weight before creating proposals.");
      return;
    }
    setWeightLoading(true);
    setError(null);
    setNotice(null);
    try {
      const res = await proposeWeightUpdates(weightJob.job_id, entries);
      if (res?.job) {
        setWeightJob(res.job);
        const sel = {};
        for (const g of buildWeightProductGroups(res.job)) {
          if (g.approval_status === "pending") sel[g.product_id] = true;
        }
        setWeightSelected(sel);
      }
      setNotice(`Created ${res?.proposed_count ?? 0} weight proposal(s). Review and approve to apply to Shopify.`);
    } catch (err) {
      setError(err?.message || "Failed to validate weight proposals.");
    } finally {
      setWeightLoading(false);
    }
  }, [weightJob, weightInputs]);

  const handleApplyWeights = useCallback(async () => {
    if (!weightJob?.job_id) return;
    const selectedPids = new Set(
      Object.entries(weightSelected)
        .filter(([, checked]) => Boolean(checked))
        .map(([pid]) => pid)
    );
    const ids = (weightJob.items || [])
      .filter((it) => selectedPids.has(it.product_id) && it.approval_status === "pending")
      .map((it) => it.variant_id);
    if (ids.length === 0) {
      setError("Select at least one pending weight proposal to approve.");
      return;
    }
    setWeightLoading(true);
    setError(null);
    setNotice(null);
    try {
      const res = await applyWeightProposals(weightJob.job_id, {
        approved: true,
        approvedVariantIds: ids,
      });
      if (res?.job) setWeightJob(res.job);
      setNotice(`Weight update complete: ${res?.verified_count ?? 0} verified, ${res?.failed_count ?? 0} failed.`);
    } catch (err) {
      setError(err?.message || "Failed to apply weight proposals.");
    } finally {
      setWeightLoading(false);
    }
  }, [weightJob, weightSelected]);

  // ---------------- Variant Handlers ----------------
  const handleScanVariants = useCallback(async () => {
    setVariantLoading(true);
    setError(null);
    setNotice(null);
    try {
      const res = await scanVariantOpportunities();
      const job = res?.job || null;
      setVariantJob(job);
      setVariantSelectedProducts({});
      setVariantProductFilter("all");
      setVariantProductQuery("");
      setVariantPage(1);
      setActiveVariantProductId(null);
      setVariantSelectedRecs({});
      setVariantEditingRecId(null);
      setVariantEditOptions([]);
      setVariantCreationMode(null);
      setVariantMissingFields({});
      setVariantPreviewReady(false);
      const forms = {};
      for (const it of job?.items || []) {
        for (const rec of it.recommended_variants || []) {
          forms[rec.recommendation_id] = {
            price: "",
            sku: "",
            barcode: "",
            weightValue: "",
            weightUnit: "GRAMS",
            inventoryQuantity: "",
          };
        }
      }
      setVariantCommercialForms(forms);
      const recCount = job?.counts?.recommendations ?? 0;
      const eligCount = job?.counts?.eligible_products ?? 0;
      setNotice(`Scanned ${job?.counts?.products_scanned ?? 0} product(s); found ${eligCount} eligible product(s) with ${recCount} AI recommendation(s).`);
    } catch (err) {
      setError(err?.message || "Failed to scan variant opportunities.");
    } finally {
      setVariantLoading(false);
    }
  }, []);

  const filteredVariantProducts = useMemo(
    () => filterVariantProducts(variantJob?.items || [], { status: variantProductFilter, query: variantProductQuery }),
    [variantJob, variantProductFilter, variantProductQuery]
  );

  const variantTotalPages = Math.max(1, Math.ceil(filteredVariantProducts.length / VARIANT_PAGE_SIZE));
  const safeVariantPage = Math.min(variantPage, variantTotalPages);
  const paginatedVariantProducts = useMemo(() => {
    const start = (safeVariantPage - 1) * VARIANT_PAGE_SIZE;
    return filteredVariantProducts.slice(start, start + VARIANT_PAGE_SIZE);
  }, [filteredVariantProducts, safeVariantPage]);

  const variantHeaderCheckbox = useMemo(
    () => getVariantProductHeaderCheckboxState(paginatedVariantProducts, variantSelectedProducts),
    [paginatedVariantProducts, variantSelectedProducts]
  );

  const handleToggleSelectAllVariantProducts = useCallback(() => {
    setVariantSelectedProducts((prev) => toggleSelectAllVariantProducts(paginatedVariantProducts, prev));
  }, [paginatedVariantProducts]);

  const activeVariantItem = useMemo(
    () => (variantJob?.items || []).find((it) => it.product_id === activeVariantProductId) || null,
    [variantJob, activeVariantProductId]
  );

  const handleOpenProductModal = useCallback((productId) => {
    setActiveVariantProductId(productId);
    setVariantSelectedRecs({});
    setVariantEditingRecId(null);
    setVariantEditOptions([]);
    setVariantCreationMode(null);
    setVariantMissingFields({});
    setVariantPreviewReady(false);
  }, []);

  const handleAutoPrepareVariants = useCallback(
    async (item) => {
      if (!variantJob?.job_id || !item?.product_id) return;
      setVariantLoading(true);
      setError(null);
      setNotice(null);
      try {
        const res = await autoPrepareVariants(variantJob.job_id, { productId: item.product_id });
        const drafts = res?.draft_variants || [];
        setVariantCommercialForms((prev) => {
          const next = { ...prev };
          for (const d of drafts) {
            const cur = next[d.recommendation_id] || {};
            next[d.recommendation_id] = {
              price: cur.price || d.price || "",
              sku: cur.sku || d.sku || "",
              barcode: cur.barcode ?? d.barcode ?? "",
              weightValue: cur.weightValue || "",
              weightUnit: cur.weightUnit || "GRAMS",
              inventoryQuantity: cur.inventoryQuantity ?? "",
            };
          }
          return next;
        });
        setVariantMissingFields(res?.missing_fields_by_rec || {});
        setVariantCreationMode("auto");
        setVariantPreviewReady(false);
        setNotice("Auto-Create generated collision-checked SKUs. Confirm remaining required commercial fields to preview.");
      } catch (err) {
        setError(err?.message || "Failed to auto-prepare variants.");
      } finally {
        setVariantLoading(false);
      }
    },
    [variantJob]
  );

  const handleVariantDecision = useCallback(
    async ({ action, recommendationIds = [], productId = null, selectAllEligible = false, editedOptionValues = null }) => {
      if (!variantJob?.job_id) return;
      setVariantLoading(true);
      setError(null);
      setNotice(null);
      try {
        const res = await decideVariantRecommendations(variantJob.job_id, {
          action,
          recommendationIds,
          productId,
          selectAllEligible,
          editedOptionValues,
        });
        if (res?.job) setVariantJob(res.job);
        if (action === "edit") {
          setVariantEditingRecId(null);
          setVariantEditOptions([]);
          setNotice("Recommendation updated.");
        } else if (action === "approve") {
          setNotice("Recommendation approved. Enter required commercial fields before applying to Shopify.");
        } else if (action === "reject") {
          setNotice("Recommendation rejected and recorded in audit history.");
        }
      } catch (err) {
        setError(err?.message || "Failed to update variant recommendation.");
      } finally {
        setVariantLoading(false);
      }
    },
    [variantJob]
  );

  const handleSaveCommercialDetails = useCallback(
    async (item) => {
      if (!variantJob?.job_id) return;
      const approvedRecs = (item.recommended_variants || []).filter(
        (r) => r.recommendation_status === "approved" && r.shopify_status !== "verified"
      );
      if (approvedRecs.length === 0) {
        setError("Approve at least one recommendation before saving commercial fields.");
        return;
      }
      setVariantLoading(true);
      setError(null);
      setNotice(null);
      try {
        const variantsSpec = approvedRecs.map((rec) => {
          const f = variantCommercialForms[rec.recommendation_id] || {};
          return {
            recommendation_id: rec.recommendation_id,
            optionValues: rec.optionValues,
            price: f.price,
            sku: f.sku,
            barcode: f.barcode ?? "",
            weight: { value: Number(f.weightValue), unit: f.weightUnit || "GRAMS" },
            inventory_quantity: f.inventoryQuantity === "" ? null : Number(f.inventoryQuantity),
          };
        });
        const res = await proposeVariants(variantJob.job_id, {
          productId: item.product_id,
          variantsSpec,
        });
        if (res?.job) setVariantJob(res.job);
        setVariantPreviewReady(true);
        setNotice("Commercial details validated. Review the final Before & After preview and click Approve & Create Variants.");
      } catch (err) {
        setError(err?.message || "Failed to validate variant commercial details.");
      } finally {
        setVariantLoading(false);
      }
    },
    [variantJob, variantCommercialForms]
  );

  const handleApplyVariants = useCallback(
    async ({ productId = null, approvedProductIds = null }) => {
      if (!variantJob?.job_id) return;
      setVariantLoading(true);
      setError(null);
      setNotice(null);
      try {
        const res = await applyVariantProposal(variantJob.job_id, {
          productId,
          approvedProductIds,
          approved: true,
        });
        if (res?.job) setVariantJob(res.job);
        setNotice(
          res?.verified
            ? `Created and verified ${res?.verified_count ?? 1} product variant batch(es) via Shopify read-back.`
            : "Variant creation completed with partial or pending verification status."
        );
      } catch (err) {
        setError(err?.message || "Failed to create variants on Shopify.");
      } finally {
        setVariantLoading(false);
      }
    },
    [variantJob]
  );

  const [manualVariantDraft, setManualVariantDraft] = useState({
    option1Name: "Size",
    option1Value: "",
    showOption2: false,
    option2Name: "Flavor",
    option2Value: "",
    showOption3: false,
    option3Name: "Pack Size",
    option3Value: "",
    price: "",
    compareAtPrice: "",
    costPerItem: "",
    sku: "",
    barcode: "",
    tracked: false,
    inventoryQuantity: "",
    physicalProduct: true,
    weightValue: "",
    weightUnit: "GRAMS",
    length: "",
    width: "",
    height: "",
  });

  const handleClearManualVariantForm = useCallback(() => {
    setManualVariantDraft({
      option1Name: "Size",
      option1Value: "",
      showOption2: false,
      option2Name: "Flavor",
      option2Value: "",
      showOption3: false,
      option3Name: "Pack Size",
      option3Value: "",
      price: "",
      compareAtPrice: "",
      costPerItem: "",
      sku: "",
      barcode: "",
      tracked: false,
      inventoryQuantity: "",
      physicalProduct: true,
      weightValue: "",
      weightUnit: "GRAMS",
      length: "",
      width: "",
      height: "",
    });
  }, []);

  const handleAddManualVariant = useCallback(
    async (item) => {
      if (!variantJob?.job_id || !item) return;
      const opts = [];
      if (manualVariantDraft.option1Name.trim() && manualVariantDraft.option1Value.trim()) {
        opts.push({ optionName: manualVariantDraft.option1Name.trim(), name: manualVariantDraft.option1Value.trim() });
      }
      if (manualVariantDraft.showOption2 && manualVariantDraft.option2Name.trim() && manualVariantDraft.option2Value.trim()) {
        opts.push({ optionName: manualVariantDraft.option2Name.trim(), name: manualVariantDraft.option2Value.trim() });
      }
      if (manualVariantDraft.showOption3 && manualVariantDraft.option3Name.trim() && manualVariantDraft.option3Value.trim()) {
        opts.push({ optionName: manualVariantDraft.option3Name.trim(), name: manualVariantDraft.option3Value.trim() });
      }
      if (opts.length === 0) {
        setError("Enter at least Option 1 Name and Value before adding a variant.");
        return;
      }
      const hasDims = manualVariantDraft.length || manualVariantDraft.width || manualVariantDraft.height;
      setVariantLoading(true);
      setError(null);
      setNotice(null);
      try {
        const res = await addManualVariantProposal(variantJob.job_id, {
          productId: item.product_id,
          optionValues: opts,
          commercialFields: {
            price: manualVariantDraft.price,
            compare_at_price: manualVariantDraft.compareAtPrice,
            cost: manualVariantDraft.costPerItem,
            sku: manualVariantDraft.sku,
            barcode: manualVariantDraft.barcode,
            tracked: Boolean(manualVariantDraft.tracked),
            physical_product: Boolean(manualVariantDraft.physicalProduct),
            inventory_quantity: manualVariantDraft.inventoryQuantity === "" ? null : Number(manualVariantDraft.inventoryQuantity),
            weight_value: manualVariantDraft.weightValue === "" ? null : Number(manualVariantDraft.weightValue),
            weight_unit: manualVariantDraft.weightUnit || "GRAMS",
            dimensions: hasDims
              ? {
                  length: manualVariantDraft.length || null,
                  width: manualVariantDraft.width || null,
                  height: manualVariantDraft.height || null,
                }
              : null,
          },
        });
        if (res?.job) setVariantJob(res.job);
        if (res?.recommendation?.recommendation_id) {
          setVariantCommercialForms((prev) => ({
            ...prev,
            [res.recommendation.recommendation_id]: {
              price: manualVariantDraft.price || "",
              sku: manualVariantDraft.sku || "",
              barcode: manualVariantDraft.barcode || "",
              weightValue: manualVariantDraft.weightValue || "",
              weightUnit: manualVariantDraft.weightUnit || "GRAMS",
              inventoryQuantity: manualVariantDraft.inventoryQuantity || "",
            },
          }));
        }
        setManualVariantDraft((prev) => ({
          ...prev,
          option1Value: "",
          option2Value: "",
          option3Value: "",
          price: "",
          sku: "",
          barcode: "",
          inventoryQuantity: "",
          weightValue: "",
        }));
        setNotice("Variant saved for review. It has not yet been created in Shopify.");
      } catch (err) {
        setError(err?.message || "Failed to add manual variant proposal.");
      } finally {
        setVariantLoading(false);
      }
    },
    [variantJob, manualVariantDraft]
  );

  const handleRemoveVariantProposal = useCallback(
    async (item, recommendationId) => {
      if (!variantJob?.job_id || !item) return;
      setVariantLoading(true);
      setError(null);
      try {
        const res = await removeVariantProposal(variantJob.job_id, {
          productId: item.product_id,
          recommendationId,
        });
        if (res?.job) setVariantJob(res.job);
        setNotice("Removed unapproved variant proposal.");
      } catch (err) {
        setError(err?.message || "Failed to remove variant proposal.");
      } finally {
        setVariantLoading(false);
      }
    },
    [variantJob]
  );

  const handleAutoGenerateVariants = useCallback(
    async (item) => {
      if (!variantJob?.job_id || !item) return;
      setVariantLoading(true);
      setError(null);
      setNotice(null);
      try {
        const res = await autoGenerateVariantSuggestions(variantJob.job_id, {
          productId: item.product_id,
        });
        if (res?.job) setVariantJob(res.job);
        setNotice(res?.message || "Checked product metadata for supported variant suggestions.");
      } catch (err) {
        setError(err?.message || "Failed to auto-generate variant suggestions.");
      } finally {
        setVariantLoading(false);
      }
    },
    [variantJob]
  );

  return (
    <Card padding="400">
      <BlockStack gap="300">
        <Text variant="headingMd" as="h2">
          Catalog Quality & Variant Management
        </Text>

        {error && (
          <Banner tone="critical" icon={AlertCircleIcon} onDismiss={() => setError(null)}>
            <p>{error}</p>
          </Banner>
        )}
        {notice && (
          <Banner tone="success" icon={CheckCircleIcon} onDismiss={() => setNotice(null)}>
            <p>{notice}</p>
          </Banner>
        )}

        <InlineStack gap="200" wrap>
          <Button
            variant={selectedTab === 0 ? "primary" : "secondary"}
            tone={selectedTab === 0 ? undefined : "success"}
            icon={BarcodeIcon}
            pressed={selectedTab === 0}
            onClick={() => setSelectedTab(0)}
          >
            SKU Management
          </Button>
          <Button
            variant={selectedTab === 1 ? "primary" : "secondary"}
            tone={selectedTab === 1 ? undefined : "success"}
            icon={PackageIcon}
            pressed={selectedTab === 1}
            onClick={() => setSelectedTab(1)}
          >
            Weight Management
          </Button>
          <Button
            variant={selectedTab === 2 ? "primary" : "secondary"}
            tone={selectedTab === 2 ? undefined : "success"}
            icon={VariantIcon}
            pressed={selectedTab === 2}
            onClick={() => setSelectedTab(2)}
          >
            Variant Management
          </Button>
        </InlineStack>

        <Divider />

          {selectedTab === 0 && (
            <BlockStack gap="300">
              <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                <Text variant="bodySm" tone="subdued">
                  Scan Shopify products and variants for missing, duplicate, or invalid SKUs and apply verified suggestions.
                </Text>
                <InlineStack gap="200">
                  <Button variant="primary" onClick={handleScanSkus} loading={skuLoading}>
                    Generate SKU Suggestions
                  </Button>
                  <Button icon={RefreshIcon} onClick={handleScanSkus} loading={skuLoading}>
                    Refresh Scan
                  </Button>
                </InlineStack>
              </InlineStack>

              {skuJob && (
                <>
                  <InlineGrid columns={{ xs: 2, sm: 4, md: 4 }} gap="300">
                    {[
                      { label: "Total Products", value: skuJob.counts?.total_products ?? skuProductGroups.length, tone: "info" },
                      { label: "Missing SKU", value: skuJob.counts?.products_with_missing ?? skuJob.counts?.missing ?? 0, tone: "warning" },
                      {
                        label: "Duplicate SKU",
                        value: skuJob.counts?.products_with_duplicate ?? skuJob.counts?.duplicate ?? 0,
                        tone: (skuJob.counts?.products_with_duplicate ?? skuJob.counts?.duplicate ?? 0) > 0 ? "critical" : "warning",
                      },
                      { label: "Invalid SKU", value: skuJob.counts?.products_with_invalid ?? skuJob.counts?.invalid ?? 0, tone: "critical" },
                      { label: "Valid SKU", value: skuJob.counts?.products_with_valid ?? 0, tone: "info" },
                      { label: "Verified", value: skuJob.counts?.products_verified ?? skuJob.counts?.verified ?? 0, tone: "success" },
                      { label: "Verification Pending", value: skuJob.counts?.products_verification_pending ?? skuJob.counts?.verification_pending ?? 0, tone: "attention" },
                      { label: "Failed", value: skuJob.counts?.products_failed ?? skuJob.counts?.failed ?? 0, tone: "critical" },
                    ].map((card) => (
                      <Card key={card.label} padding="300">
                        <BlockStack gap="100">
                          <Text variant="bodyXs" tone="subdued">{card.label}</Text>
                          <InlineStack align="start">
                            <Badge tone={card.tone}>{String(card.value)}</Badge>
                          </InlineStack>
                        </BlockStack>
                      </Card>
                    ))}
                  </InlineGrid>

                  <InlineStack gap="200" wrap blockAlign="center">
                    <Button
                      icon={InfoIcon}
                      pressed={skuFilter === "all_products"}
                      onClick={() => { setSkuFilter("all_products"); setSkuPage(1); }}
                    >
                      All Products
                    </Button>
                    <Button
                      icon={AlertTriangleIcon}
                      pressed={skuFilter === "missing"}
                      onClick={() => { setSkuFilter("missing"); setSkuPage(1); }}
                    >
                      Missing SKU
                    </Button>
                    <Button
                      icon={(skuJob.counts?.products_with_duplicate ?? skuJob.counts?.duplicate ?? 0) > 0 ? AlertCircleIcon : AlertTriangleIcon}
                      pressed={skuFilter === "duplicate"}
                      onClick={() => { setSkuFilter("duplicate"); setSkuPage(1); }}
                    >
                      Duplicate SKU
                    </Button>
                    <Button
                      icon={AlertCircleIcon}
                      pressed={skuFilter === "invalid"}
                      onClick={() => { setSkuFilter("invalid"); setSkuPage(1); }}
                    >
                      Invalid SKU
                    </Button>
                    <Button
                      icon={CheckCircleIcon}
                      pressed={skuFilter === "valid"}
                      onClick={() => { setSkuFilter("valid"); setSkuPage(1); }}
                    >
                      Valid SKU
                    </Button>
                    <Button
                      icon={CheckCircleIcon}
                      pressed={skuFilter === "verified"}
                      onClick={() => { setSkuFilter("verified"); setSkuPage(1); }}
                    >
                      Verified
                    </Button>
                    <Button
                      icon={AlertTriangleIcon}
                      pressed={skuFilter === "verification_pending"}
                      onClick={() => { setSkuFilter("verification_pending"); setSkuPage(1); }}
                    >
                      Verification Pending
                    </Button>
                    <Button
                      icon={AlertCircleIcon}
                      pressed={skuFilter === "failed"}
                      onClick={() => { setSkuFilter("failed"); setSkuPage(1); }}
                    >
                      Failed
                    </Button>
                  </InlineStack>

                  <Text variant="bodyXs" tone="subdued">
                    {`Products scanned: ${skuJob.counts?.total_products ?? skuProductGroups.length} • Variants scanned: ${skuJob.counts?.total_variants ?? 0}${skuJob.scanned_at ? ` • Scanned at: ${new Date(skuJob.scanned_at).toLocaleString()}` : ""}`}
                  </Text>

                  <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                    <TextField
                      label="Search SKU products"
                      labelHidden
                      placeholder="Search by product title, variant title, or SKU"
                      prefix={<Icon source={SearchIcon} />}
                      value={skuQuery}
                      onChange={(val) => { setSkuQuery(val); setSkuPage(1); }}
                      clearButton
                      onClearButtonClick={() => { setSkuQuery(""); setSkuPage(1); }}
                      autoComplete="off"
                    />
                    <InlineStack gap="200" wrap>
                      <Button
                        variant="primary"
                        onClick={handleToggleSelectAllSkus}
                        disabled={skuLoading || skuHeaderCheckbox.eligibleCount === 0}
                      >
                        Select All Eligible
                      </Button>
                      <Button
                        variant="primary"
                        tone="success"
                        onClick={() => setSkuConfirmOpen(true)}
                        disabled={skuLoading || selectedSkuProposals.length === 0}
                      >
                        {`Approve & Apply Selected (${selectedSkuProposals.length})`}
                      </Button>
                      <Button
                        tone="critical"
                        onClick={handleRejectSelectedSkus}
                        disabled={skuLoading || selectedSkuProposals.length === 0}
                      >
                        Reject Selected
                      </Button>
                      {(skuJob.counts?.verification_pending ?? 0) > 0 && (
                        <Button
                          variant="primary"
                          icon={RefreshIcon}
                          onClick={() => handleVerifySkuReadback()}
                          loading={skuLoading}
                        >
                          {`Verify Pending (${skuJob.counts?.verification_pending})`}
                        </Button>
                      )}
                    </InlineStack>
                  </InlineStack>

                  {skuHeaderCheckbox.eligibleCount === 0 && (
                    <Banner tone="info">
                      <Text variant="bodyXs">
                        All scanned products already have valid, unique SKUs (Missing: {skuJob.counts?.missing ?? 0}, Duplicate: {skuJob.counts?.duplicate ?? 0}, Invalid: {skuJob.counts?.invalid ?? 0}). No SKU replacements are required, so Select All Eligible, Approve &amp; Apply Selected, and Reject Selected are disabled.
                      </Text>
                    </Banner>
                  )}

                  <Divider />

                  {paginatedSkuGroups.length === 0 ? (
                    <EmptyState
                      heading={skuFilter === "verified" ? "No verified SKUs yet" : "No matching SKU products found"}
                      image=""
                    >
                      <Text variant="bodySm" tone="subdued">
                        {`Products scanned: ${skuJob.counts?.total_products ?? skuProductGroups.length} • Missing: ${skuJob.counts?.products_with_missing ?? 0} • Duplicate: ${skuJob.counts?.products_with_duplicate ?? 0} • Invalid: ${skuJob.counts?.products_with_invalid ?? 0} • Verified: ${skuJob.counts?.products_verified ?? 0}`}
                      </Text>
                    </EmptyState>
                  ) : (
                    <>
                      <IndexTable
                        resourceName={{ singular: "product", plural: "products" }}
                        itemCount={paginatedSkuGroups.length}
                        selectable={false}
                        headings={[
                          {
                            id: "select",
                            title: (
                              <Checkbox
                                label="Select all eligible SKU products"
                                labelHidden
                                checked={skuHeaderCheckbox.checked}
                                disabled={skuHeaderCheckbox.eligibleCount === 0}
                                onChange={handleToggleSelectAllSkus}
                              />
                            ),
                          },
                          { title: "Product" },
                          { title: "Variants" },
                          { title: "SKU Status" },
                          { title: "Current SKU" },
                          { title: "Suggested SKU" },
                          { title: "Inventory" },
                          { title: "Verification" },
                          { title: "Actions" },
                        ]}
                      >
                        {paginatedSkuGroups.map((group, idx) => {
                          const vs = group.variants || [];
                          const isSingle = vs.length === 1;
                          const singleVar = isSingle ? vs[0] : null;
                          const eligibleVars = vs.filter(isSkuItemEligible);
                          const allGroupSelected =
                            eligibleVars.length > 0 && eligibleVars.every((v) => Boolean(skuSelected[v.variant_id]));
                          const someGroupSelected =
                            eligibleVars.some((v) => Boolean(skuSelected[v.variant_id])) && !allGroupSelected;
                          const primaryIssueVar = vs.find((v) => v.issue_type || v.verification_status === "verified" || v.verification_status === "verification_pending") || singleVar;

                          return (
                            <IndexTable.Row id={group.product_id || String(idx)} key={group.product_id || idx} position={idx}>
                              <IndexTable.Cell>
                                {eligibleVars.length > 0 ? (
                                  <Checkbox
                                    label={`Select ${group.product_title}`}
                                    labelHidden
                                    checked={allGroupSelected ? true : someGroupSelected ? "indeterminate" : false}
                                    onChange={(checked) => {
                                      setSkuSelected((prev) => {
                                        const next = { ...prev };
                                        for (const ev of eligibleVars) {
                                          if (checked) next[ev.variant_id] = true;
                                          else delete next[ev.variant_id];
                                        }
                                        return next;
                                      });
                                    }}
                                  />
                                ) : (
                                  <Text variant="bodyXs" tone="subdued">—</Text>
                                )}
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <BlockStack gap="050">
                                  <Text variant="bodySm" fontWeight="semibold">
                                    {group.product_title}
                                  </Text>
                                  {isSingle && singleVar?.variant_title && singleVar.variant_title.toLowerCase() !== "default title" && (
                                    <Text variant="bodyXs" tone="subdued">
                                      {singleVar.variant_title}
                                    </Text>
                                  )}
                                </BlockStack>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                {group.variant_count > 1 ? (
                                  <Badge tone="info">{`${group.variant_count} variants`}</Badge>
                                ) : (
                                  <Text variant="bodyXs" tone="subdued">Single</Text>
                                )}
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Badge tone={toneForStatus(group.sku_status)}>
                                  {group.sku_status}
                                </Badge>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Text variant="bodySm">
                                  {isSingle
                                    ? singleVar?.before_sku || "(empty)"
                                    : `${vs.filter((v) => v.before_sku).length}/${vs.length} set`}
                                </Text>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                {isSingle && isSkuItemEligible(singleVar) ? (
                                  <TextField
                                    label={`Suggested SKU for ${group.product_title}`}
                                    labelHidden
                                    value={skuEditedSuggestions[singleVar.variant_id] ?? singleVar.after_sku ?? ""}
                                    onChange={(val) =>
                                      setSkuEditedSuggestions((prev) => ({ ...prev, [singleVar.variant_id]: val }))
                                    }
                                    autoComplete="off"
                                  />
                                ) : (
                                  <Text variant="bodySm">
                                    {isSingle && singleVar?.issue_type ? singleVar.after_sku : "—"}
                                  </Text>
                                )}
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Text variant="bodySm">
                                  {group.has_inventory ? group.total_inventory : "—"}
                                </Text>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Badge tone={toneForStatus(primaryIssueVar?.verification_status)}>
                                  {primaryIssueVar?.verification_status === "verification_pending"
                                    ? "Verification Pending"
                                    : primaryIssueVar?.verification_status === "valid_unmodified"
                                      ? "Valid (Unmodified)"
                                      : primaryIssueVar?.verification_status || "valid"}
                                </Badge>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <InlineStack gap="150">
                                  {!isSingle && (
                                    <Button onClick={() => setActiveSkuProductId(group.product_id)}>
                                      View Variants
                                    </Button>
                                  )}
                                  {primaryIssueVar?.verification_status === "verification_pending" && (
                                    <Button
                                      variant="primary"
                                      onClick={() => handleVerifySkuReadback(vs.filter((v) => v.verification_status === "verification_pending").map((v) => v.variant_id))}
                                      loading={skuLoading}
                                    >
                                      Retry Verification
                                    </Button>
                                  )}
                                </InlineStack>
                              </IndexTable.Cell>
                            </IndexTable.Row>
                          );
                        })}
                      </IndexTable>

                      {skuTotalPages > 1 && (
                        <InlineStack align="center">
                          <Pagination
                            hasPrevious={safeSkuPage > 1}
                            onPrevious={() => setSkuPage((p) => Math.max(1, p - 1))}
                            hasNext={safeSkuPage < skuTotalPages}
                            onNext={() => setSkuPage((p) => Math.min(skuTotalPages, p + 1))}
                          />
                        </InlineStack>
                      )}
                    </>
                  )}
                </>
              )}

              <Modal
                open={Boolean(activeSkuGroup)}
                onClose={() => setActiveSkuProductId(null)}
                title={activeSkuGroup ? `Variants — ${activeSkuGroup.product_title}` : "Variants"}
                size="large"
              >
                {activeSkuGroup && (
                  <Modal.Section>
                    <BlockStack gap="300">
                      {(activeSkuGroup.variants || []).map((v) => (
                        <Card key={v.variant_id} padding="200">
                          <BlockStack gap="150">
                            <InlineStack align="space-between" blockAlign="center" wrap>
                              <InlineStack gap="200" blockAlign="center">
                                {isSkuItemEligible(v) && (
                                  <Checkbox
                                    label={formatProductDisplayLabel(activeSkuGroup.product_title, v.variant_title)}
                                    checked={Boolean(skuSelected[v.variant_id])}
                                    onChange={(checked) =>
                                      setSkuSelected((prev) => ({ ...prev, [v.variant_id]: checked }))
                                    }
                                  />
                                )}
                                <Text variant="bodySm" fontWeight="semibold">
                                  {formatProductDisplayLabel(activeSkuGroup.product_title, v.variant_title)}
                                </Text>
                                {v.duplicate_group && (
                                  <Badge tone="warning">{`Duplicate group (${v.duplicate_count})`}</Badge>
                                )}
                              </InlineStack>
                              <Badge tone={toneForStatus(v.verification_status)}>
                                {v.verification_status === "valid_unmodified" ? "Valid (Unmodified)" : v.verification_status}
                              </Badge>
                            </InlineStack>
                            {v.invalid_reason && (
                              <Text variant="bodyXs" tone="critical">{v.invalid_reason}</Text>
                            )}
                            <InlineStack gap="200" wrap blockAlign="center">
                              <Text variant="bodyXs">{`Current SKU: ${v.before_sku || "(empty)"}`}</Text>
                              <Text variant="bodyXs">{`Inventory: ${v.inventory_quantity ?? "—"}`}</Text>
                              {isSkuItemEligible(v) && (
                                <TextField
                                  label="Suggested SKU"
                                  value={skuEditedSuggestions[v.variant_id] ?? v.after_sku ?? ""}
                                  onChange={(val) =>
                                    setSkuEditedSuggestions((prev) => ({ ...prev, [v.variant_id]: val }))
                                  }
                                  autoComplete="off"
                                />
                              )}
                            </InlineStack>
                          </BlockStack>
                        </Card>
                      ))}
                    </BlockStack>
                  </Modal.Section>
                )}
              </Modal>

              <Modal
                open={skuConfirmOpen}
                onClose={() => setSkuConfirmOpen(false)}
                title="Confirm SKU Updates to Shopify"
                primaryAction={{
                  content: "Approve & Apply Selected",
                  tone: "success",
                  loading: skuLoading,
                  onAction: handleApplySkus,
                }}
                secondaryActions={[
                  {
                    content: "Cancel",
                    onAction: () => setSkuConfirmOpen(false),
                  },
                ]}
              >
                <Modal.Section>
                  <BlockStack gap="200">
                    <Text variant="bodySm">
                      {`Apply ${selectedSkuProposals.length} approved SKU update(s) to Shopify and verify each via read-back?`}
                    </Text>
                    {selectedSkuProposals.slice(0, 10).map((it) => (
                      <Text key={it.variant_id} variant="bodyXs" tone="subdued">
                        {`${formatProductDisplayLabel(it.product_title, it.variant_title)}: ${it.before_sku || "(empty)"} -> ${it.after_sku}`}
                      </Text>
                    ))}
                  </BlockStack>
                </Modal.Section>
              </Modal>
            </BlockStack>
          )}

          {selectedTab === 1 && (
            <BlockStack gap="300">
              <InlineStack align="space-between" blockAlign="center">
                <Text variant="bodySm" tone="subdued">
                  Detect missing, zero, negative, or invalid weights. Weights are never guessed—enter actual packaged weights.
                </Text>
                <ActionButton kind="primary" icon={RefreshIcon} onClick={handleScanWeights} loading={weightLoading}>
                  Scan Store Weights
                </ActionButton>
              </InlineStack>

              {weightJob && (() => {
                const filteredWeights = filterWeightProducts(weightJob, { filter: weightFilter, query: weightQuery });
                const weightTotalPages = Math.max(1, Math.ceil(filteredWeights.length / SKU_PAGE_SIZE));
                const safeWPage = Math.min(weightPage, weightTotalPages);
                const paginatedWeights = filteredWeights.slice((safeWPage - 1) * SKU_PAGE_SIZE, safeWPage * SKU_PAGE_SIZE);
                const wCounts = weightJob.counts || {};
                const weightStatusLabel = (ws) => {
                  if (ws === "zero") return "Zero Weight";
                  if (ws === "missing") return "Missing Weight";
                  if (ws === "negative" || ws === "invalid") return "Invalid Weight";
                  if (ws === "verified") return "Verified";
                  return "Valid Weight";
                };
                return (
                <>
                  <InlineGrid columns={{ xs: 2, sm: 3, md: 5 }} gap="300">
                    <Card padding="300">
                      <BlockStack gap="100">
                        <Text variant="bodyXs" tone="subdued">Total Products</Text>
                        <InlineStack align="start">
                          <Badge tone="info">{String(wCounts.total_products ?? 0)}</Badge>
                        </InlineStack>
                      </BlockStack>
                    </Card>
                    <Card padding="300">
                      <BlockStack gap="100">
                        <Text variant="bodyXs" tone="subdued">Zero-Weight Products</Text>
                        <InlineStack align="start">
                          <Badge tone="warning">{String(wCounts.products_zero_weight ?? 0)}</Badge>
                        </InlineStack>
                      </BlockStack>
                    </Card>
                    <Card padding="300">
                      <BlockStack gap="100">
                        <Text variant="bodyXs" tone="subdued">Invalid-Weight Products</Text>
                        <InlineStack align="start">
                          <Badge tone="critical">{String((wCounts.products_invalid_weight ?? 0) + (wCounts.products_negative_weight ?? 0))}</Badge>
                        </InlineStack>
                      </BlockStack>
                    </Card>
                    <Card padding="300">
                      <BlockStack gap="100">
                        <Text variant="bodyXs" tone="subdued">Valid-Weight Products</Text>
                        <InlineStack align="start">
                          <Badge tone="info">{String(wCounts.products_valid ?? 0)}</Badge>
                        </InlineStack>
                      </BlockStack>
                    </Card>
                    <Card padding="300">
                      <BlockStack gap="100">
                        <Text variant="bodyXs" tone="subdued">Verified Products</Text>
                        <InlineStack align="start">
                          <Badge tone="success">{String(wCounts.products_verified ?? 0)}</Badge>
                        </InlineStack>
                      </BlockStack>
                    </Card>
                  </InlineGrid>

                  <InlineStack gap="200" wrap blockAlign="center">
                    <Button
                      icon={InfoIcon}
                      pressed={weightFilter === "all_products"}
                      onClick={() => { setWeightFilter("all_products"); setWeightPage(1); }}
                    >
                      All Products
                    </Button>
                    <Button
                      icon={AlertTriangleIcon}
                      pressed={weightFilter === "zero"}
                      onClick={() => { setWeightFilter("zero"); setWeightPage(1); }}
                    >
                      Zero-Weight Products
                    </Button>
                    <Button
                      icon={AlertCircleIcon}
                      pressed={weightFilter === "invalid"}
                      onClick={() => { setWeightFilter("invalid"); setWeightPage(1); }}
                    >
                      Invalid-Weight Products
                    </Button>
                    <Button
                      icon={CheckCircleIcon}
                      pressed={weightFilter === "valid"}
                      onClick={() => { setWeightFilter("valid"); setWeightPage(1); }}
                    >
                      Valid-Weight Products
                    </Button>
                    <Button
                      icon={CheckCircleIcon}
                      pressed={weightFilter === "verified"}
                      onClick={() => { setWeightFilter("verified"); setWeightPage(1); }}
                    >
                      Verified Products
                    </Button>
                  </InlineStack>

                  {weightJob.scanned_at && (
                    <Text variant="bodyXs" tone="subdued">
                      {`Products scanned: ${wCounts.total_products ?? 0} • Scanned at: ${new Date(weightJob.scanned_at).toLocaleString()}`}
                    </Text>
                  )}

                  <TextField
                    label="Search products"
                    labelHidden
                    placeholder="Search by product title"
                    prefix={<Icon source={SearchIcon} />}
                    value={weightQuery}
                    onChange={(val) => { setWeightQuery(val); setWeightPage(1); }}
                    clearButton
                    onClearButtonClick={() => { setWeightQuery(""); setWeightPage(1); }}
                    autoComplete="off"
                  />

                  <Divider />
                  {paginatedWeights.length === 0 ? (
                    <EmptyState heading="No products match this weight filter" image="">
                      <Text variant="bodySm" tone="subdued">
                        {`Total Products: ${wCounts.total_products ?? 0} • Zero-Weight Products: ${wCounts.products_zero_weight ?? 0} • Missing-Weight Products: ${wCounts.products_missing_weight ?? 0} • Invalid-Weight Products: ${(wCounts.products_invalid_weight ?? 0) + (wCounts.products_negative_weight ?? 0)} • Valid-Weight Products: ${wCounts.products_valid ?? 0}`}
                      </Text>
                    </EmptyState>
                  ) : (
                    <>
                      <IndexTable
                        resourceName={{ singular: "product", plural: "products" }}
                        itemCount={paginatedWeights.length}
                        selectable={false}
                        headings={[
                          { title: "Approve" },
                          { title: "Image" },
                          { title: "Product" },
                          { title: "Weight Status" },
                          { title: "Current Weight" },
                          { title: "Recommended Correction" },
                          { title: "Unit" },
                          { title: "Approval / Status" },
                        ]}
                      >
                        {paginatedWeights.map((prod, idx) => {
                          const inp = weightInputs[prod.product_id] || { value: "", unit: "GRAMS" };
                          const isIssue = prod.weight_status && prod.weight_status !== "valid" && prod.weight_status !== "verified";
                          return (
                            <IndexTable.Row id={prod.product_id || String(idx)} key={prod.product_id || idx} position={idx}>
                              <IndexTable.Cell>
                                {prod.approval_status === "pending" ? (
                                  <Checkbox
                                    label={`Select ${formatProductDisplayLabel(prod.product_title)}`}
                                    labelHidden
                                    checked={Boolean(weightSelected[prod.product_id])}
                                    onChange={(checked) =>
                                      setWeightSelected((prev) => ({ ...prev, [prod.product_id]: checked }))
                                    }
                                  />
                                ) : (
                                  <Text variant="bodyXs" tone="subdued">—</Text>
                                )}
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Thumbnail
                                  source={prod.product_image_url || ImageIcon}
                                  alt={formatProductDisplayLabel(prod.product_title)}
                                  size="small"
                                />
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Text variant="bodySm" fontWeight="semibold">
                                  {formatProductDisplayLabel(prod.product_title)}
                                </Text>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Badge tone={toneForStatus(prod.weight_status)}>
                                  {weightStatusLabel(prod.weight_status)}
                                </Badge>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Text variant="bodySm">
                                  {prod.before_weight
                                    ? `${prod.before_weight.value} ${prod.before_weight.unit || ""}`.trim()
                                    : "(missing)"}
                                </Text>
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                {isIssue ? (
                                  <TextField
                                    label={`Recommended weight for ${formatProductDisplayLabel(prod.product_title)}`}
                                    labelHidden
                                    type="number"
                                    value={String(inp.value)}
                                    onChange={(val) =>
                                      setWeightInputs((prev) => ({
                                        ...prev,
                                        [prod.product_id]: { ...inp, value: val },
                                      }))
                                    }
                                    placeholder="Enter packaged weight"
                                    autoComplete="off"
                                  />
                                ) : (
                                  <Text variant="bodyXs" tone="subdued">—</Text>
                                )}
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                {isIssue ? (
                                  <Select
                                    label={`Weight unit for ${formatProductDisplayLabel(prod.product_title)}`}
                                    labelHidden
                                    options={WEIGHT_UNIT_OPTIONS}
                                    value={inp.unit}
                                    onChange={(unit) =>
                                      setWeightInputs((prev) => ({
                                        ...prev,
                                        [prod.product_id]: { ...inp, unit },
                                      }))
                                    }
                                  />
                                ) : (
                                  <Text variant="bodyXs" tone="subdued">—</Text>
                                )}
                              </IndexTable.Cell>
                              <IndexTable.Cell>
                                <Badge tone={toneForStatus(prod.verification_status)}>
                                  {prod.verification_status === "valid_unmodified"
                                    ? "Valid"
                                    : prod.verification_status === "verified"
                                      ? "Verified"
                                      : prod.approval_status === "pending"
                                        ? "Ready to Apply"
                                        : "Awaiting Input"}
                                </Badge>
                              </IndexTable.Cell>
                            </IndexTable.Row>
                          );
                        })}
                      </IndexTable>
                      {weightTotalPages > 1 && (
                        <InlineStack align="center">
                          <Pagination
                            hasPrevious={safeWPage > 1}
                            onPrevious={() => setWeightPage((p) => Math.max(1, p - 1))}
                            hasNext={safeWPage < weightTotalPages}
                            onNext={() => setWeightPage((p) => Math.min(weightTotalPages, p + 1))}
                          />
                        </InlineStack>
                      )}
                    </>
                  )}
                  <InlineStack align="end" gap="200">
                    <ActionButton onClick={handleProposeWeights} loading={weightLoading}>
                      Create Weight Proposals
                    </ActionButton>
                    {(weightJob.items || []).some((it) => it.approval_status === "pending") && (
                      <Button variant="primary" tone="success" onClick={handleApplyWeights} loading={weightLoading}>
                        Approve & Apply Selected
                      </Button>
                    )}
                  </InlineStack>
                </>
                );
              })()}
            </BlockStack>
          )}

          {selectedTab === 2 && (
            <BlockStack gap="300">
              <InlineStack align="space-between" blockAlign="center">
                <Text variant="bodySm" tone="subdued">
                  Review evidence-backed product variant opportunities, edit proposed options and commercial information, and approve variants before Shopify creation.
                </Text>
                <Button variant="primary" icon={RefreshIcon} onClick={handleScanVariants} loading={variantLoading}>
                  Scan Variant Opportunities
                </Button>
              </InlineStack>

              {variantJob && (() => {
                const vc = variantJob.counts || {};
                const variantFilterButtons = [
                  { id: "all", label: "All Products", icon: InfoIcon },
                  { id: "recommendations_available", label: "Recommendations Available", icon: MagicIcon },
                  { id: "no_opportunities", label: "No Additional Opportunities", icon: InfoIcon },
                  { id: "needs_review", label: "Needs Review", icon: AlertTriangleIcon },
                  { id: "awaiting_approval", label: "Awaiting Approval", icon: AlertTriangleIcon },
                  { id: "approved", label: "Approved", icon: CheckCircleIcon },
                  { id: "created", label: "Created", icon: CheckCircleIcon },
                  { id: "verified", label: "Verified", icon: CheckCircleIcon },
                  { id: "verification_pending", label: "Verification Pending", icon: AlertTriangleIcon },
                  { id: "failed", label: "Failed", icon: AlertCircleIcon },
                ];
                return (
                <>
                  <InlineGrid columns={{ xs: 2, sm: 4, md: 6 }} gap="300">
                    {[
                      { label: "Products Scanned", value: vc.products_scanned ?? 0, tone: "info" },
                      { label: "Products With Additional Opportunities", value: vc.eligible_products ?? vc.opportunities ?? 0, tone: "attention" },
                      { label: "No Additional Opportunities", value: vc.products_no_additional_opportunities ?? 0, tone: "info" },
                      { label: "Needs Review", value: vc.needs_review ?? 0, tone: "warning" },
                      { label: "AI Recommendations", value: vc.recommendations ?? 0, tone: "attention" },
                      { label: "Awaiting Approval", value: vc.awaiting_approval ?? 0, tone: "attention" },
                      { label: "Approved", value: vc.approved ?? 0, tone: "success" },
                      { label: "Created", value: vc.created ?? 0, tone: "success" },
                      { label: "Verified", value: vc.verified ?? 0, tone: "success" },
                      { label: "Verification Pending", value: vc.verification_pending ?? 0, tone: "attention" },
                      { label: "Failed", value: vc.failed ?? 0, tone: "critical" },
                    ].map((card) => (
                      <Card key={card.label} padding="300">
                        <BlockStack gap="100">
                          <Text variant="bodyXs" tone="subdued">{card.label}</Text>
                          <InlineStack align="start">
                            <Badge tone={card.tone}>{String(card.value)}</Badge>
                          </InlineStack>
                        </BlockStack>
                      </Card>
                    ))}
                  </InlineGrid>

                  {variantJob.scanned_at && (
                    <Text variant="bodyXs" tone="subdued">
                      {`Scanned at: ${new Date(variantJob.scanned_at).toLocaleString()} • Products scanned: ${vc.products_scanned ?? 0}`}
                    </Text>
                  )}

                  <InlineStack gap="200" wrap blockAlign="center">
                    {variantFilterButtons.map((fb) => (
                      <Button
                        key={fb.id}
                        icon={fb.icon}
                        pressed={variantProductFilter === fb.id}
                        onClick={() => {
                          setVariantProductFilter(fb.id);
                          setVariantPage(1);
                        }}
                      >
                        {fb.label}
                      </Button>
                    ))}
                  </InlineStack>

                  <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                    <TextField
                      label="Search scanned products"
                      labelHidden
                      placeholder="Search by product title or product type"
                      prefix={<Icon source={SearchIcon} />}
                      value={variantProductQuery}
                      onChange={(val) => {
                        setVariantProductQuery(val);
                        setVariantPage(1);
                      }}
                      clearButton
                      onClearButtonClick={() => {
                        setVariantProductQuery("");
                        setVariantPage(1);
                      }}
                      autoComplete="off"
                    />
                    <InlineStack gap="200" wrap>
                      <Button
                        variant="primary"
                        onClick={handleToggleSelectAllVariantProducts}
                        disabled={paginatedVariantProducts.length === 0}
                      >
                        {variantHeaderCheckbox.checked === true ? "Deselect All" : "Select All"}
                      </Button>
                      <Button
                        variant="primary"
                        tone="success"
                        onClick={() => {
                          const selectedIds = Object.keys(variantSelectedProducts).filter((id) => variantSelectedProducts[id]);
                          const recIds = (variantJob.items || [])
                            .filter((it) => selectedIds.includes(it.product_id))
                            .flatMap((it) => (it.recommended_variants || []).filter((r) => r.recommendation_status === "awaiting_approval").map((r) => r.recommendation_id));
                          if (recIds.length > 0) handleVariantDecision({ action: "approve", recommendationIds: recIds });
                        }}
                        disabled={variantLoading || variantHeaderCheckbox.selectedCount === 0}
                      >
                        Approve Selected
                      </Button>
                      <Button
                        tone="critical"
                        onClick={() => {
                          const selectedIds = Object.keys(variantSelectedProducts).filter((id) => variantSelectedProducts[id]);
                          const recIds = (variantJob.items || [])
                            .filter((it) => selectedIds.includes(it.product_id))
                            .flatMap((it) => (it.recommended_variants || []).filter((r) => r.recommendation_status === "awaiting_approval").map((r) => r.recommendation_id));
                          if (recIds.length > 0) handleVariantDecision({ action: "reject", recommendationIds: recIds });
                        }}
                        disabled={variantLoading || variantHeaderCheckbox.selectedCount === 0}
                      >
                        Reject Selected
                      </Button>
                    </InlineStack>
                  </InlineStack>

                  <Divider />

                  {paginatedVariantProducts.length === 0 ? (
                    <EmptyState heading="No products match this filter" image="">
                      <Text variant="bodySm" tone="subdued">
                        No scanned products match the current filter or search query.
                      </Text>
                    </EmptyState>
                  ) : (
                    <>
                      <IndexTable
                        resourceName={{ singular: "product", plural: "products" }}
                        itemCount={paginatedVariantProducts.length}
                        selectable={false}
                        headings={[
                          { title: "Select" },
                          { title: "Product" },
                          { title: "Product Type" },
                          { title: "Opportunities" },
                          { title: "Recommendation Status" },
                          { title: "Action" },
                        ]}
                      >
                        {paginatedVariantProducts.map((it, idx) => (
                          <IndexTable.Row id={it.product_id} key={it.product_id} position={idx}>
                            <IndexTable.Cell>
                              <Checkbox
                                label={`Select ${formatProductDisplayLabel(it.product_title)}`}
                                labelHidden
                                checked={Boolean(variantSelectedProducts[it.product_id])}
                                onChange={(checked) =>
                                  setVariantSelectedProducts((prev) => ({ ...prev, [it.product_id]: checked }))
                                }
                              />
                            </IndexTable.Cell>
                            <IndexTable.Cell>
                              <Text variant="bodySm" fontWeight="semibold">
                                {formatProductDisplayLabel(it.product_title)}
                              </Text>
                            </IndexTable.Cell>
                            <IndexTable.Cell>
                              <Text variant="bodySm">{it.product_type || "—"}</Text>
                            </IndexTable.Cell>
                            <IndexTable.Cell>
                              <Badge tone={(it.recommended_variants || []).length > 0 ? "attention" : "info"}>
                                {`${(it.recommended_variants || []).length} opportunity(s)`}
                              </Badge>
                            </IndexTable.Cell>
                            <IndexTable.Cell>
                              <InlineStack gap="100">
                                <Badge tone={toneForStatus(it.recommendation_status)}>
                                  {humanVariantLabel(it.recommendation_status || "no_recommendations")}
                                </Badge>
                                {it.shopify_status && (
                                  <Badge tone={toneForStatus(it.shopify_status)}>
                                    {humanVariantLabel(it.shopify_status)}
                                  </Badge>
                                )}
                              </InlineStack>
                            </IndexTable.Cell>
                            <IndexTable.Cell>
                              <Button onClick={() => handleOpenProductModal(it.product_id)}>
                                Review
                              </Button>
                            </IndexTable.Cell>
                          </IndexTable.Row>
                        ))}
                      </IndexTable>

                      {variantTotalPages > 1 && (
                        <InlineStack align="center">
                          <Pagination
                            hasPrevious={safeVariantPage > 1}
                            onPrevious={() => setVariantPage((p) => Math.max(1, p - 1))}
                            hasNext={safeVariantPage < variantTotalPages}
                            onNext={() => setVariantPage((p) => Math.min(variantTotalPages, p + 1))}
                          />
                        </InlineStack>
                      )}
                    </>
                  )}
                </>
                );
              })()}

              <Modal
                open={Boolean(activeVariantItem)}
                onClose={() => setActiveVariantProductId(null)}
                title={activeVariantItem ? `Review Product — ${formatProductDisplayLabel(activeVariantItem.product_title)}` : "Review Product"}
                size="large"
              >
                {activeVariantItem && (
                  <Modal.Section>
                    <BlockStack gap="400">
                      {error && (
                        <Banner tone="critical" icon={AlertCircleIcon} onDismiss={() => setError(null)}>
                          <p>{error}</p>
                        </Banner>
                      )}
                      {notice && (
                        <Banner tone="success" icon={CheckCircleIcon} onDismiss={() => setNotice(null)}>
                          <p>{notice}</p>
                        </Banner>
                      )}

                      <Card padding="300">
                        <BlockStack gap="150">
                          <Text variant="headingSm" as="h3">Product Information</Text>
                          <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                            <BlockStack gap="050">
                              <Text variant="bodyXs" tone="subdued">Product Title</Text>
                              <Text variant="bodySm" fontWeight="semibold">{formatProductDisplayLabel(activeVariantItem.product_title)}</Text>
                            </BlockStack>
                            <BlockStack gap="050">
                              <Text variant="bodyXs" tone="subdued">Product Type</Text>
                              <Text variant="bodySm">{activeVariantItem.product_type || "—"}</Text>
                            </BlockStack>
                            <BlockStack gap="050">
                              <Text variant="bodyXs" tone="subdued">Product Handle</Text>
                              <Text variant="bodySm">{activeVariantItem.product_handle || "—"}</Text>
                            </BlockStack>
                            <BlockStack gap="050">
                              <Text variant="bodyXs" tone="subdued">Description</Text>
                              <Text variant="bodyXs">{activeVariantItem.product_description || "No description provided."}</Text>
                            </BlockStack>
                          </InlineGrid>
                        </BlockStack>
                      </Card>

                      <Card padding="300">
                        <BlockStack gap="150">
                          <Text variant="headingSm" as="h3">Variant Opportunity Analysis</Text>
                          {(activeVariantItem.recommended_variants || []).length === 0 ? (
                            <Banner tone="info">
                              <p>
                                {activeVariantItem.is_default_only
                                  ? "No additional product options are currently configured."
                                  : activeVariantItem.eligibility_reason || "No evidence of additional variants."}
                              </p>
                            </Banner>
                          ) : (
                            <BlockStack gap="100">
                              <Text variant="bodyXs">
                                {`Evidence found: ${activeVariantItem.evidence || activeVariantItem.eligibility_reason}`}
                              </Text>
                              <Text variant="bodyXs" tone="subdued">
                                {`Source of evidence: ${activeVariantItem.evidence_source || "Verified product metadata"}`}
                              </Text>
                              <Text variant="bodyXs">
                                {`Proposed option name(s): ${(activeVariantItem.proposed_option_names || []).join(", ") || "—"}`}
                              </Text>
                              <Text variant="bodyXs">
                                {`Proposed option values: ${(activeVariantItem.proposed_option_values || []).join(", ") || "—"}`}
                              </Text>
                              <Text variant="bodyXs" tone="subdued">
                                {`Explanation: ${activeVariantItem.reason || "Supported by verified product options/metadata."}`}
                              </Text>
                              <InlineStack align="start">
                                <Badge tone="info">{`Confidence: ${activeVariantItem.confidence || "medium"}`}</Badge>
                              </InlineStack>
                            </BlockStack>
                          )}
                        </BlockStack>
                      </Card>

                      <Card padding="300">
                        <BlockStack gap="300">
                          <InlineStack align="space-between" blockAlign="center" wrap>
                            <Text variant="headingSm" as="h3">
                              Proposed Variants
                            </Text>
                            <InlineStack gap="200">
                              <Button
                                variant="primary"
                                tone="success"
                                onClick={() => {
                                  const ids = Object.keys(variantSelectedRecs).filter((id) => variantSelectedRecs[id]);
                                  handleVariantDecision({ action: "approve", recommendationIds: ids, productId: activeVariantItem.product_id });
                                }}
                                disabled={variantLoading || !Object.values(variantSelectedRecs).some(Boolean)}
                              >
                                Approve Selected
                              </Button>
                              <Button
                                tone="critical"
                                onClick={() => {
                                  const ids = Object.keys(variantSelectedRecs).filter((id) => variantSelectedRecs[id]);
                                  handleVariantDecision({ action: "reject", recommendationIds: ids, productId: activeVariantItem.product_id });
                                }}
                                disabled={variantLoading || !Object.values(variantSelectedRecs).some(Boolean)}
                              >
                                Reject Selected
                              </Button>
                            </InlineStack>
                          </InlineStack>

                          {(activeVariantItem.recommended_variants || []).length === 0 ? (
                            <Text variant="bodyXs" tone="subdued">
                              No proposed variants yet. Add a variant manually below or click Auto-Generate Variant Suggestions.
                            </Text>
                          ) : (
                            <IndexTable
                              resourceName={{ singular: "proposed variant", plural: "proposed variants" }}
                              itemCount={(activeVariantItem.recommended_variants || []).length}
                              selectable={false}
                              headings={[
                                { title: "Select" },
                                { title: "Option Combination" },
                                { title: "Price" },
                                { title: "SKU" },
                                { title: "Barcode" },
                                { title: "Inventory" },
                                { title: "Weight" },
                                { title: "Approval Status" },
                                { title: "Action" },
                              ]}
                            >
                              {(activeVariantItem.recommended_variants || []).map((rec, rIdx) => {
                                const cForm = variantCommercialForms[rec.recommendation_id] || rec.commercial_fields || {};
                                const isEditing = variantEditingRecId === rec.recommendation_id;
                                const locked = rec.shopify_status === "verified" || rec.shopify_status === "verification_pending";
                                return (
                                  <IndexTable.Row id={rec.recommendation_id} key={rec.recommendation_id} position={rIdx}>
                                    <IndexTable.Cell>
                                      {rec.recommendation_status === "awaiting_approval" ? (
                                        <Checkbox
                                          label={`Select ${formatCombo(rec.optionValues)}`}
                                          labelHidden
                                          checked={Boolean(variantSelectedRecs[rec.recommendation_id])}
                                          onChange={(checked) =>
                                            setVariantSelectedRecs((prev) => ({
                                              ...prev,
                                              [rec.recommendation_id]: checked,
                                            }))
                                          }
                                        />
                                      ) : (
                                        <Text variant="bodyXs" tone="subdued">—</Text>
                                      )}
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      {isEditing ? (
                                        <BlockStack gap="100">
                                          {variantEditOptions.map((opt, optIdx) => (
                                            <InlineStack key={optIdx} gap="100">
                                              <TextField
                                                label="Option"
                                                labelHidden
                                                value={opt.optionName || ""}
                                                onChange={(v) => {
                                                  const next = [...variantEditOptions];
                                                  next[optIdx] = { ...next[optIdx], optionName: v };
                                                  setVariantEditOptions(next);
                                                }}
                                                autoComplete="off"
                                              />
                                              <TextField
                                                label="Value"
                                                labelHidden
                                                value={opt.name || ""}
                                                onChange={(v) => {
                                                  const next = [...variantEditOptions];
                                                  next[optIdx] = { ...next[optIdx], name: v };
                                                  setVariantEditOptions(next);
                                                }}
                                                autoComplete="off"
                                              />
                                            </InlineStack>
                                          ))}
                                          <InlineStack gap="100">
                                            <Button
                                              size="micro"
                                              variant="primary"
                                              onClick={() =>
                                                handleVariantDecision({
                                                  action: "edit",
                                                  recommendationIds: [rec.recommendation_id],
                                                  productId: activeVariantItem.product_id,
                                                  editedOptionValues: variantEditOptions,
                                                })
                                              }
                                            >
                                              Save
                                            </Button>
                                            <Button
                                              size="micro"
                                              onClick={() => {
                                                setVariantEditingRecId(null);
                                                setVariantEditOptions([]);
                                              }}
                                            >
                                              Cancel
                                            </Button>
                                          </InlineStack>
                                        </BlockStack>
                                      ) : (
                                        <Text variant="bodySm" fontWeight="semibold">{formatCombo(rec.optionValues)}</Text>
                                      )}
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      <Text variant="bodyXs">{cForm.price || "Required"}</Text>
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      <Text variant="bodyXs">{cForm.sku || "—"}</Text>
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      <Text variant="bodyXs">{cForm.barcode || "—"}</Text>
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      <Text variant="bodyXs">
                                        {cForm.inventoryQuantity !== undefined && cForm.inventoryQuantity !== "" && cForm.inventoryQuantity !== null
                                          ? String(cForm.inventoryQuantity)
                                          : cForm.inventory_quantity ?? "—"}
                                      </Text>
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      <Text variant="bodyXs">
                                        {cForm.weightValue || cForm.weight_value
                                          ? `${cForm.weightValue ?? cForm.weight_value} ${cForm.weightUnit || cForm.weight_unit || "g"}`
                                          : "—"}
                                      </Text>
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      <InlineStack gap="100">
                                        <Badge tone={toneForStatus(rec.recommendation_status)}>
                                          {humanVariantLabel(rec.recommendation_status)}
                                        </Badge>
                                        {rec.shopify_status && (
                                          <Badge tone={toneForStatus(rec.shopify_status)}>
                                            {humanVariantLabel(rec.shopify_status)}
                                          </Badge>
                                        )}
                                      </InlineStack>
                                    </IndexTable.Cell>
                                    <IndexTable.Cell>
                                      {!locked && (
                                        <InlineStack gap="100">
                                          <Button
                                            size="micro"
                                            icon={EditIcon}
                                            onClick={() => {
                                              setVariantEditingRecId(rec.recommendation_id);
                                              setVariantEditOptions(
                                                (rec.optionValues || []).map((o) => ({
                                                  optionName: o.optionName || "",
                                                  name: o.name || "",
                                                }))
                                              );
                                            }}
                                          >
                                            Edit
                                          </Button>
                                          {rec.recommendation_status !== "approved" && (
                                            <Button
                                              size="micro"
                                              tone="critical"
                                              icon={DeleteIcon}
                                              onClick={() => handleRemoveVariantProposal(activeVariantItem, rec.recommendation_id)}
                                            >
                                              Remove
                                            </Button>
                                          )}
                                        </InlineStack>
                                      )}
                                    </IndexTable.Cell>
                                  </IndexTable.Row>
                                );
                              })}
                            </IndexTable>
                          )}
                        </BlockStack>
                      </Card>

                      <Card padding="300">
                        <BlockStack gap="300">
                          <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                            <Text variant="headingSm" as="h3">Add Variant</Text>
                            <Button
                              icon={MagicIcon}
                              loading={variantLoading}
                              onClick={() => handleAutoGenerateVariants(activeVariantItem)}
                            >
                              Auto-Generate Variant Suggestions
                            </Button>
                          </InlineStack>

                          <BlockStack gap="150">
                            <Text variant="headingXs" as="h4">Which options make this product different?</Text>
                            <Text variant="bodyXs" tone="subdued">
                              Add options such as size, flavor, color, or pack size. Use only options that genuinely apply to this product.
                            </Text>
                            <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                              <TextField
                                label="Option 1 — Option name (example: Size)"
                                value={manualVariantDraft.option1Name}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, option1Name: v }))}
                                placeholder="e.g. Size"
                                autoComplete="off"
                              />
                              <TextField
                                label="Option 1 — Option value (example: 300ml)"
                                value={manualVariantDraft.option1Value}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, option1Value: v }))}
                                placeholder="e.g. 300ml"
                                autoComplete="off"
                              />
                            </InlineGrid>
                            {manualVariantDraft.showOption2 && (
                              <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                                <TextField
                                  label="Option 2 (Optional) — Option name (example: Flavor)"
                                  value={manualVariantDraft.option2Name}
                                  onChange={(v) => setManualVariantDraft((p) => ({ ...p, option2Name: v }))}
                                  placeholder="e.g. Flavor"
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Option 2 (Optional) — Option value (example: Mango)"
                                  value={manualVariantDraft.option2Value}
                                  onChange={(v) => setManualVariantDraft((p) => ({ ...p, option2Value: v }))}
                                  placeholder="e.g. Mango"
                                  autoComplete="off"
                                />
                              </InlineGrid>
                            )}
                            {manualVariantDraft.showOption3 && (
                              <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                                <TextField
                                  label="Option 3 (Optional) — Option name (example: Pack Size)"
                                  value={manualVariantDraft.option3Name}
                                  onChange={(v) => setManualVariantDraft((p) => ({ ...p, option3Name: v }))}
                                  placeholder="e.g. Pack Size"
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Option 3 (Optional) — Option value (example: Pack of 2)"
                                  value={manualVariantDraft.option3Value}
                                  onChange={(v) => setManualVariantDraft((p) => ({ ...p, option3Value: v }))}
                                  placeholder="e.g. Pack of 2"
                                  autoComplete="off"
                                />
                              </InlineGrid>
                            )}
                            <InlineStack gap="200" wrap>
                              {!manualVariantDraft.showOption2 && (
                                <Button size="slim" icon={PlusIcon} onClick={() => setManualVariantDraft((p) => ({ ...p, showOption2: true }))}>
                                  Add Option 2
                                </Button>
                              )}
                              {manualVariantDraft.showOption2 && !manualVariantDraft.showOption3 && (
                                <Button size="slim" icon={PlusIcon} onClick={() => setManualVariantDraft((p) => ({ ...p, showOption3: true }))}>
                                  Add Option 3
                                </Button>
                              )}
                              {manualVariantDraft.showOption2 && (
                                <Button size="slim" onClick={() => setManualVariantDraft((p) => ({ ...p, showOption2: false, option2Value: "" }))}>
                                  Remove Option 2
                                </Button>
                              )}
                              {manualVariantDraft.showOption3 && (
                                <Button size="slim" onClick={() => setManualVariantDraft((p) => ({ ...p, showOption3: false, option3Value: "" }))}>
                                  Remove Option 3
                                </Button>
                              )}
                            </InlineStack>
                          </BlockStack>

                          <Divider />

                          <BlockStack gap="150">
                            <Text variant="headingXs" as="h4">Set the selling price</Text>
                            <Text variant="bodyXs" tone="subdued">
                              Store currency: USD. The selling price must be confirmed before creating the Shopify variant.
                            </Text>
                            <InlineGrid columns={{ xs: 1, sm: 3 }} gap="200">
                              <TextField
                                label="Selling Price (Required)"
                                type="number"
                                prefix="USD"
                                value={manualVariantDraft.price}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, price: v }))}
                                autoComplete="off"
                              />
                              <TextField
                                label="Compare-at Price (Optional)"
                                type="number"
                                prefix="USD"
                                value={manualVariantDraft.compareAtPrice}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, compareAtPrice: v }))}
                                autoComplete="off"
                              />
                              <TextField
                                label="Cost per Item (Optional)"
                                type="number"
                                prefix="USD"
                                value={manualVariantDraft.costPerItem}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, costPerItem: v }))}
                                autoComplete="off"
                              />
                            </InlineGrid>
                          </BlockStack>

                          <Divider />

                          <BlockStack gap="150">
                            <Text variant="headingXs" as="h4">Inventory and Identification</Text>
                            <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                              <TextField
                                label="SKU (Optional)"
                                value={manualVariantDraft.sku}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, sku: v }))}
                                helpText="Unique stock keeping unit checked across your store."
                                autoComplete="off"
                              />
                              <TextField
                                label="Barcode (Optional)"
                                value={manualVariantDraft.barcode}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, barcode: v }))}
                                helpText="ISBN, UPC, GTIN, or EAN if applicable."
                                autoComplete="off"
                              />
                            </InlineGrid>
                            <InlineStack gap="300" blockAlign="center" wrap>
                              <Checkbox
                                label="Track Inventory (Merchant Controlled)"
                                checked={Boolean(manualVariantDraft.tracked)}
                                onChange={(checked) => setManualVariantDraft((p) => ({ ...p, tracked: checked }))}
                              />
                              <TextField
                                label="Inventory Quantity (Optional)"
                                type="number"
                                value={manualVariantDraft.inventoryQuantity}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, inventoryQuantity: v }))}
                                autoComplete="off"
                              />
                            </InlineStack>
                          </BlockStack>

                          <Divider />

                          <BlockStack gap="150">
                            <Text variant="headingXs" as="h4">Shipping Information</Text>
                            <Checkbox
                              label="This is a physical product"
                              checked={Boolean(manualVariantDraft.physicalProduct)}
                              onChange={(checked) => setManualVariantDraft((p) => ({ ...p, physicalProduct: checked }))}
                            />
                            <InlineGrid columns={{ xs: 1, sm: 5 }} gap="200">
                              <TextField
                                label="Product Weight"
                                type="number"
                                value={manualVariantDraft.weightValue}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, weightValue: v }))}
                                autoComplete="off"
                              />
                              <Select
                                label="Weight Unit"
                                options={WEIGHT_UNIT_OPTIONS}
                                value={manualVariantDraft.weightUnit}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, weightUnit: v }))}
                              />
                              <TextField
                                label="Length (Optional)"
                                type="number"
                                value={manualVariantDraft.length}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, length: v }))}
                                autoComplete="off"
                              />
                              <TextField
                                label="Width (Optional)"
                                type="number"
                                value={manualVariantDraft.width}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, width: v }))}
                                autoComplete="off"
                              />
                              <TextField
                                label="Height (Optional)"
                                type="number"
                                value={manualVariantDraft.height}
                                onChange={(v) => setManualVariantDraft((p) => ({ ...p, height: v }))}
                                autoComplete="off"
                              />
                            </InlineGrid>
                          </BlockStack>

                          <Divider />

                          <Card padding="200">
                            <BlockStack gap="100">
                              <Text variant="headingXs" as="h4">Review</Text>
                              <Text variant="bodyXs" fontWeight="semibold">
                                {`Product: ${formatProductDisplayLabel(activeVariantItem.product_title)}`}
                              </Text>
                              <Text variant="bodyXs">
                                {`Variant Options: ${
                                  [
                                    manualVariantDraft.option1Name && manualVariantDraft.option1Value
                                      ? `${manualVariantDraft.option1Name}: ${manualVariantDraft.option1Value}`
                                      : null,
                                    manualVariantDraft.showOption2 && manualVariantDraft.option2Name && manualVariantDraft.option2Value
                                      ? `${manualVariantDraft.option2Name}: ${manualVariantDraft.option2Value}`
                                      : null,
                                    manualVariantDraft.showOption3 && manualVariantDraft.option3Name && manualVariantDraft.option3Value
                                      ? `${manualVariantDraft.option3Name}: ${manualVariantDraft.option3Value}`
                                      : null,
                                  ]
                                    .filter(Boolean)
                                    .join(" · ") || "Not entered yet"
                                }`}
                              </Text>
                              <Text variant="bodyXs">
                                {`Selling Price: ${manualVariantDraft.price ? `USD ${manualVariantDraft.price}` : "Requires merchant confirmation"}`}
                              </Text>
                              <Text variant="bodyXs">
                                {`SKU: ${manualVariantDraft.sku || "Not provided"} • Barcode: ${manualVariantDraft.barcode || "Not provided"} • Inventory: ${manualVariantDraft.inventoryQuantity || "Not provided"} • Weight: ${manualVariantDraft.weightValue ? `${manualVariantDraft.weightValue} ${manualVariantDraft.weightUnit}` : "Not provided"}`}
                              </Text>
                            </BlockStack>
                          </Card>

                          <InlineStack gap="200">
                            <Button
                              variant="primary"
                              icon={PlusIcon}
                              loading={variantLoading}
                              onClick={() => handleAddManualVariant(activeVariantItem)}
                            >
                              Add Variant
                            </Button>
                            <Button onClick={handleClearManualVariantForm}>
                              Clear Form
                            </Button>
                          </InlineStack>
                        </BlockStack>
                      </Card>

                      {(activeVariantItem.recommended_variants || []).some(
                        (r) => r.recommendation_status === "approved" && r.shopify_status !== "verified"
                      ) && (
                        <Card padding="300">
                          <BlockStack gap="300">
                            <InlineStack align="space-between" blockAlign="center" wrap>
                              <Text variant="headingSm" as="h3">
                                Create Approved Variants
                              </Text>
                              <InlineStack gap="200">
                                <Button
                                  onClick={() => {
                                    setVariantCreationMode("manual");
                                    setVariantPreviewReady(false);
                                  }}
                                  disabled={variantLoading}
                                >
                                  Confirm Commercial Details
                                </Button>
                                <Button
                                  variant="primary"
                                  tone="success"
                                  onClick={() => handleAutoPrepareVariants(activeVariantItem)}
                                  loading={variantLoading}
                                >
                                  Auto-Prepare SKUs
                                </Button>
                              </InlineStack>
                            </InlineStack>

                            {variantCreationMode && (
                              <BlockStack gap="300">
                                {(activeVariantItem.recommended_variants || [])
                                  .filter((r) => r.recommendation_status === "approved" && r.shopify_status !== "verified")
                                  .map((rec) => {
                                    const cForm = variantCommercialForms[rec.recommendation_id] || {};
                                    const missingList = variantMissingFields[rec.recommendation_id] || [];
                                    const updateCommercial = (key, val) => {
                                      setVariantPreviewReady(false);
                                      setVariantCommercialForms((prev) => ({
                                        ...prev,
                                        [rec.recommendation_id]: {
                                          ...(prev[rec.recommendation_id] || {}),
                                          [key]: val,
                                        },
                                      }));
                                    };
                                    return (
                                      <Card key={`form-${rec.recommendation_id}`} padding="200">
                                        <BlockStack gap="200">
                                          <Text variant="bodySm" fontWeight="semibold">
                                            {formatCombo(rec.optionValues)}
                                          </Text>
                                          {variantCreationMode === "auto" && missingList.length > 0 && (
                                            <Text variant="bodyXs" tone="subdued">
                                              {`Missing fields requiring merchant confirmation: ${missingList.join(", ")}`}
                                            </Text>
                                          )}
                                          <InlineStack gap="200" wrap>
                                            <TextField
                                              label="Price"
                                              value={cForm.price || ""}
                                              onChange={(v) => updateCommercial("price", v)}
                                              autoComplete="off"
                                            />
                                            <TextField
                                              label="SKU"
                                              value={cForm.sku || ""}
                                              onChange={(v) => updateCommercial("sku", v)}
                                              autoComplete="off"
                                            />
                                            <TextField
                                              label="Barcode"
                                              value={cForm.barcode || ""}
                                              onChange={(v) => updateCommercial("barcode", v)}
                                              autoComplete="off"
                                            />
                                            <TextField
                                              label="Packaged Weight"
                                              type="number"
                                              value={cForm.weightValue || ""}
                                              onChange={(v) => updateCommercial("weightValue", v)}
                                              autoComplete="off"
                                            />
                                            <Select
                                              label="Unit"
                                              options={WEIGHT_UNIT_OPTIONS}
                                              value={cForm.weightUnit || "GRAMS"}
                                              onChange={(v) => updateCommercial("weightUnit", v)}
                                            />
                                            <TextField
                                              label="Inventory Qty"
                                              type="number"
                                              value={cForm.inventoryQuantity || ""}
                                              onChange={(v) => updateCommercial("inventoryQuantity", v)}
                                              autoComplete="off"
                                            />
                                          </InlineStack>
                                        </BlockStack>
                                      </Card>
                                    );
                                  })}

                                <InlineStack gap="200" align="end">
                                  <Button
                                    variant="primary"
                                    onClick={() => handleSaveCommercialDetails(activeVariantItem)}
                                    loading={variantLoading}
                                  >
                                    Validate &amp; Preview Before Creation
                                  </Button>
                                </InlineStack>

                                {(variantPreviewReady || activeVariantItem.shopify_status === "ready_to_apply") && (
                                  <Card padding="200">
                                    <BlockStack gap="200">
                                      <Text variant="bodySm" fontWeight="semibold">
                                        Final Creation Preview
                                      </Text>
                                      {(activeVariantItem.proposed_variants || []).map((pv, pIdx) => (
                                        <Text key={pIdx} variant="bodyXs">
                                          {`New Variant: ${formatCombo(pv.optionValues)} • SKU: ${pv.sku} • Price: ${pv.price} • Weight: ${pv.weight?.value} ${pv.weight?.unit} • Qty: ${pv.inventory_quantity}`}
                                        </Text>
                                      ))}
                                      <InlineStack align="end">
                                        <Button
                                          variant="primary"
                                          tone="success"
                                          onClick={() => handleApplyVariants({ productId: activeVariantItem.product_id })}
                                          loading={variantLoading}
                                        >
                                          Create Approved Variants in Shopify
                                        </Button>
                                      </InlineStack>
                                    </BlockStack>
                                  </Card>
                                )}
                              </BlockStack>
                            )}
                          </BlockStack>
                        </Card>
                      )}

                      {activeVariantItem.error && (
                        <Banner tone="critical">
                          <Text variant="bodyXs">{activeVariantItem.error}</Text>
                        </Banner>
                      )}
                    </BlockStack>
                  </Modal.Section>
                )}
              </Modal>
            </BlockStack>
          )}
      </BlockStack>
    </Card>
  );
}
