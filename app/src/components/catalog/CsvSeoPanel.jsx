/* eslint-disable react/prop-types */
import { useState, useCallback, useEffect, useMemo } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  DropZone,
  Banner,
  Badge,
  Checkbox,
  IndexTable,
  Text,
  TextField,
  Divider,
  Spinner,
  Box,
  Button,
  InlineGrid,
  Modal,
  Tabs,
  Thumbnail,
  Select,
} from "@shopify/polaris";
import {
  CheckCircleIcon,
  AlertCircleIcon,
  ExportIcon,
  RefreshIcon,
  ImageIcon,
  PlusIcon,
  DeleteIcon,
  ViewIcon,
  MagicIcon,
  UploadIcon,
} from "@shopify/polaris-icons";
import {
  uploadCsvSeoContent,
  listCsvSeoJobs,
  getCsvSeoJob,
  decideCsvSeoJob,
  applyCsvSeoJob,
  createNewProductsFromCsvJob,
  verifyCsvNewProductsReadback,
  aiFillCsvNewProducts,
  downloadCsvSeoShopifyExport,
  getGeneratedImageBlob,
  generateCsvProductImages,
  attachCsvProductImage,
  decideCsvProductImages,
  uploadCsvApprovedImagesToShopify,
  saveCsvProductVariants,
  suggestCsvVariantSku,
  autoAddCsvProductVariants,
  decideCsvProductVariants,
  createCsvApprovedVariantsOnShopify,
} from "../../api/agentChat";
import { ActionButton } from "../chat/ActionButton";

function triggerBlobDownload(blob, filename) {
  if (typeof window === "undefined" || !blob) return;
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
}

function statusTone(status) {
  if (status === "verified" || status === "completed" || status === "approved" || status === "matched" || status === "created") {
    return "success";
  }
  if (
    status === "pending" ||
    status === "pending_approval" ||
    status === "awaiting_approval" ||
    status === "partially_approved" ||
    status === "partially_completed" ||
    status === "ready_to_apply" ||
    status === "ready_to_update" ||
    status === "ready_to_create" ||
    status === "ready_to_upload" ||
    status === "creating" ||
    status === "verification_pending"
  ) {
    return "attention";
  }
  if (status === "failed" || status === "verification_failed" || status === "rejected" || status === "manual_review") {
    return "critical";
  }
  if (status === "unmatched") return "warning";
  return "info";
}

function humanStatusLabel(status) {
  const map = {
    pending: "Awaiting Approval",
    pending_approval: "Awaiting Approval",
    awaiting_approval: "Awaiting Approval",
    approved: "Approved",
    partially_approved: "Partially Approved",
    rejected: "Rejected",
    matched: "Matched",
    unmatched: "Not Matched",
    ready_to_apply: "Ready to Update",
    ready_to_update: "Ready to Update",
    ready_to_create: "Ready to Create",
    ready_to_upload: "Ready to Upload",
    creating: "Creating in Shopify",
    applying: "Creating in Shopify",
    applied: "Applied",
    created: "Created",
    uploaded: "Uploaded",
    verified: "Verified in Shopify",
    verification_pending: "Verification Pending",
    failed: "Failed",
    manual_review: "Needs Review",
    completed: "Completed",
    attached: "Attached",
    no_changes: "No Changes",
    none: "Not Set",
  };
  return map[String(status || "").toLowerCase()] || String(status || "Not Set");
}

function MetricCard({ label, value, tone = "info" }) {
  return (
    <Card padding="300">
      <BlockStack gap="100">
        <Text variant="bodyXs" tone="subdued">
          {label}
        </Text>
        <InlineStack align="start">
          <Badge tone={tone}>{String(value ?? 0)}</Badge>
        </InlineStack>
      </BlockStack>
    </Card>
  );
}

function formatFieldVal(val) {
  if (Array.isArray(val)) return val.join(", ") || "(empty)";
  const str = String(val ?? "").trim();
  return str || "(empty)";
}

const COMPARISON_FIELDS = [
  { key: "title", label: "Title" },
  { key: "descriptionHtml", label: "Description" },
  { key: "seo_title", label: "SEO Title" },
  { key: "seo_description", label: "Meta Description" },
  { key: "tags", label: "Tags" },
  { key: "productType", label: "Product Type" },
];

export function CsvSeoPanel() {
  const [selectedFile, setSelectedFile] = useState(null);
  const [instructions, setInstructions] = useState("");
  const [uploading, setUploading] = useState(false);
  const [deciding, setDeciding] = useState(false);
  const [applying, setApplying] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [error, setError] = useState(null);
  const [statusMessage, setStatusMessage] = useState(null);
  const [activeJob, setActiveJob] = useState(null);
  const [recentJobs, setRecentJobs] = useState([]);
  const [selectedRows, setSelectedRows] = useState({});
  const [fieldSelections, setFieldSelections] = useState({});
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [createRowSelected, setCreateRowSelected] = useState({});
  const [createInputs, setCreateInputs] = useState({});
  const [creatingProducts, setCreatingProducts] = useState(false);
  const [aiFilling, setAiFilling] = useState(false);
  const [aiFillSummary, setAiFillSummary] = useState(null);
  const [reviewAiRowId, setReviewAiRowId] = useState(null);
  const [showRecentJobs, setShowRecentJobs] = useState(false);
  const [detailRowId, setDetailRowId] = useState(null);
  const [detailTab, setDetailTab] = useState(0);
  const [imagePreviewUrls, setImagePreviewUrls] = useState({});
  const [generatingImages, setGeneratingImages] = useState(false);
  const [uploadingImages, setUploadingImages] = useState(false);
  const [imagePromptInput, setImagePromptInput] = useState("");
  const [savingVariants, setSavingVariants] = useState(false);
  const [autoAddingVariants, setAutoAddingVariants] = useState(false);
  const [creatingVariants, setCreatingVariants] = useState(false);
  const [selectedVariantIds, setSelectedVariantIds] = useState({});
  const [seoDrafts, setSeoDrafts] = useState({});
  const [variantEdits, setVariantEdits] = useState({});
  const [variantSavedNotice, setVariantSavedNotice] = useState(null);
  const [variantDraft, setVariantDraft] = useState({
    option1Name: "Size",
    option1Value: "",
    showOption2: false,
    option2Name: "Flavor",
    option2Value: "",
    showOption3: false,
    option3Name: "Pack Size",
    option3Value: "",
    price: "",
    compare_at_price: "",
    cost: "",
    sku: "",
    barcode: "",
    tracked: false,
    inventory_quantity: "",
    physical_product: true,
    weight: "",
    weight_unit: "GRAMS",
    length: "",
    width: "",
    height: "",
  });

  const persistActiveJobId = useCallback((jobId) => {
    if (typeof window === "undefined" || !jobId) return;
    try {
      window.sessionStorage.setItem("csv_seo_active_job_id", String(jobId));
    } catch {
      // ignore storage errors
    }
  }, []);

  const syncJobState = useCallback(
    (job) => {
      if (!job) return;
      setActiveJob(job);
      persistActiveJobId(job.job_id);
      setRecentJobs((prev) => {
        const idx = prev.findIndex((j) => j.job_id === job.job_id);
        if (idx === -1) return [job, ...prev];
        const next = [...prev];
        next[idx] = { ...next[idx], ...job };
        return next;
      });
    },
    [persistActiveJobId]
  );

  const loadRecentJobs = useCallback(async () => {
    setLoadingJobs(true);
    try {
      const res = await listCsvSeoJobs({ limit: 10 });
      const raw = Array.isArray(res?.jobs) ? res.jobs : [];
      const seen = new Set();
      const deduped = [];
      for (const j of raw) {
        if (j?.job_id && !seen.has(j.job_id)) {
          seen.add(j.job_id);
          deduped.push(j);
        }
      }
      setRecentJobs(deduped);
      return deduped;
    } catch {
      // non-fatal
      return [];
    } finally {
      setLoadingJobs(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      await loadRecentJobs();
      if (cancelled || typeof window === "undefined") return;
      let savedJobId = null;
      try {
        savedJobId = window.sessionStorage.getItem("csv_seo_active_job_id");
      } catch {
        savedJobId = null;
      }
      if (!savedJobId) return;
      try {
        const res = await getCsvSeoJob(savedJobId);
        if (!cancelled && res?.job) {
          syncJobState(res.job);
          resetSelectionsForJob(res.job);
        }
      } catch {
        // If saved job no longer exists or belongs to another store, clear stale id
        try {
          window.sessionStorage.removeItem("csv_seo_active_job_id");
        } catch {
          // ignore
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadRecentJobs]); // eslint-disable-line react-hooks/exhaustive-deps

  const resetSelectionsForJob = useCallback((job) => {
    // Never auto-approve recommendations; initialize field checkboxes unchecked
    const nextRows = {};
    const nextFields = {};
    for (const item of job?.items || []) {
      const fMap = {};
      for (const k of Object.keys(item.proposed_values || {})) {
        fMap[k] = Boolean((item.approved_fields || {})[k]);
      }
      nextFields[item.row_id] = fMap;
      nextRows[item.row_id] = false;
    }
    setSelectedRows(nextRows);
    setFieldSelections(nextFields);
  }, []);

  const handleDropZoneDrop = useCallback((_dropFiles, acceptedFiles) => {
    setError(null);
    const file = acceptedFiles?.[0];
    if (!file) return;
    if (!String(file.name || "").toLowerCase().endsWith(".csv")) {
      setError("Please select a valid .csv file.");
      return;
    }
    setSelectedFile(file);
  }, []);

  const handleUploadAndAnalyze = useCallback(async () => {
    if (!selectedFile) {
      setError("Please choose a CSV file first.");
      return;
    }
    setUploading(true);
    setError(null);
    setStatusMessage(null);
    try {
      const csvContent = await selectedFile.text();
      const res = await uploadCsvSeoContent({
        filename: selectedFile.name,
        csvContent,
        contentType: selectedFile.type || "text/csv",
        instructions,
        chunkSize: 50,
      });
      const job = res?.job || null;
      syncJobState(job);
      resetSelectionsForJob(job);
      setStatusMessage(
        `Analyzed ${job?.csv_counts?.analyzed ?? 0} row(s) and generated ${job?.csv_counts?.recommendations_generated ?? 0} recommendation(s). Review and approve changes before downloading or applying to Shopify.`
      );
      loadRecentJobs();
    } catch (err) {
      setError(err?.message || "Failed to upload and analyze CSV.");
    } finally {
      setUploading(false);
    }
  }, [selectedFile, instructions, syncJobState, resetSelectionsForJob, loadRecentJobs]);

  const handleOpenJob = useCallback(
    async (jobId) => {
      setError(null);
      try {
        const res = await getCsvSeoJob(jobId);
        const job = res?.job || null;
        syncJobState(job);
        resetSelectionsForJob(job);
      } catch (err) {
        setError(err?.message || "Could not load CSV job.");
      }
    },
    [syncJobState, resetSelectionsForJob]
  );

  const handleSelectAllEligible = useCallback(() => {
    if (!activeJob) return;
    const nextRows = {};
    const nextFields = { ...fieldSelections };
    for (const item of activeJob.items || []) {
      const keys = Object.keys(item.proposed_values || {});
      if (keys.length > 0 && item.shopify_sync_status !== "verified") {
        nextRows[item.row_id] = true;
        const fMap = {};
        for (const k of keys) fMap[k] = true;
        nextFields[item.row_id] = fMap;
      }
    }
    setSelectedRows(nextRows);
    setFieldSelections(nextFields);
  }, [activeJob, fieldSelections]);

  const submitDecision = useCallback(
    async (decisions, successLabel) => {
      if (!activeJob?.job_id || decisions.length === 0) return;
      setDeciding(true);
      setError(null);
      setStatusMessage(null);
      try {
        const res = await decideCsvSeoJob(activeJob.job_id, decisions);
        if (res?.job) {
          syncJobState(res.job);
          resetSelectionsForJob(res.job);
        }
        setStatusMessage(successLabel);
        loadRecentJobs();
      } catch (err) {
        setError(err?.message || "Failed to save approval decision.");
      } finally {
        setDeciding(false);
      }
    },
    [activeJob, resetSelectionsForJob, loadRecentJobs, syncJobState]
  );

  const handleApproveSelected = useCallback(() => {
    if (!activeJob) return;
    const decisions = [];
    for (const item of activeJob.items || []) {
      const proposed = item.proposed_values || {};
      const fMap = fieldSelections[item.row_id] || {};
      const chosenFields = {};
      for (const [k, v] of Object.entries(proposed)) {
        if (fMap[k] || selectedRows[item.row_id]) {
          // If individual fields were toggled, honor them; otherwise whole row
          if (Object.values(fMap).some(Boolean)) {
            if (fMap[k]) chosenFields[k] = v;
          } else if (selectedRows[item.row_id]) {
            chosenFields[k] = v;
          }
        }
      }
      if (Object.keys(chosenFields).length > 0) {
        decisions.push({
          row_id: item.row_id,
          action: "approve",
          approved_fields: chosenFields,
        });
      }
    }
    if (decisions.length === 0) {
      setError("Select at least one row or field recommendation to approve.");
      return;
    }
    submitDecision(decisions, `Approved recommendations for ${decisions.length} row(s). Ready to Download Optimized CSV or Apply to Shopify.`);
  }, [activeJob, fieldSelections, selectedRows, submitDecision]);

  const handleRejectSelected = useCallback(() => {
    if (!activeJob) return;
    const decisions = [];
    for (const item of activeJob.items || []) {
      if (selectedRows[item.row_id] && Object.keys(item.proposed_values || {}).length > 0) {
        decisions.push({ row_id: item.row_id, action: "reject" });
      }
    }
    if (decisions.length === 0) {
      setError("Select at least one row to reject.");
      return;
    }
    submitDecision(decisions, `Rejected recommendations for ${decisions.length} row(s).`);
  }, [activeJob, selectedRows, submitDecision]);

  const handleDownloadOptimizedCsv = useCallback(async () => {
    if (!activeJob?.job_id) return;
    setExporting(true);
    setError(null);
    try {
      const blob = await downloadCsvSeoShopifyExport(activeJob.job_id);
      triggerBlobDownload(blob, `optimized_seo_${activeJob.job_id}.csv`);
      const approvedCnt = activeJob.csv_counts?.approved ?? 0;
      setStatusMessage(`Downloaded Optimized CSV (${approvedCnt} approved row(s) updated; unapproved values preserved).`);
      handleOpenJob(activeJob.job_id);
    } catch (err) {
      setError(err?.message || "Failed to download Optimized CSV.");
    } finally {
      setExporting(false);
    }
  }, [activeJob, handleOpenJob]);

  const handleApplyToShopify = useCallback(async () => {
    if (!activeJob?.job_id) return;
    setApplying(true);
    setError(null);
    setStatusMessage(null);
    try {
      const res = await applyCsvSeoJob(activeJob.job_id, { approved: true });
      if (res?.job) {
        syncJobState(res.job);
        resetSelectionsForJob(res.job);
      }
      setStatusMessage(
        `Shopify update: ${res?.verified_count ?? 0} verified, ${res?.failed_count ?? 0} failed/pending, ${res?.unmatched_count ?? 0} unmatched.`
      );
      loadRecentJobs();
    } catch (err) {
      setError(err?.message || "Failed to apply approved changes to Shopify.");
    } finally {
      setApplying(false);
    }
  }, [activeJob, resetSelectionsForJob, loadRecentJobs, syncJobState]);

  const handleVerifyCsvReadback = useCallback(async () => {
    if (!activeJob?.job_id) return;
    setApplying(true);
    setError(null);
    try {
      const res = await verifyCsvNewProductsReadback(activeJob.job_id);
      if (res?.job) {
        syncJobState(res.job);
        resetSelectionsForJob(res.job);
      }
      setStatusMessage(
        `Read-back verification: ${res?.verified_count ?? 0} verified, ${res?.verification_pending_count ?? 0} still pending.`
      );
      loadRecentJobs();
    } catch (err) {
      setError(err?.message || "Failed to verify CSV products via Shopify read-back.");
    } finally {
      setApplying(false);
    }
  }, [activeJob, syncJobState, resetSelectionsForJob, loadRecentJobs]);

  const handleOpenCreateModal = useCallback(() => {
    if (!activeJob) return;
    const unmatchedApproved = (activeJob.items || []).filter(
      (it) =>
        it.shopify_match_status === "unmatched" &&
        (it.csv_approval_status === "approved" || it.csv_approval_status === "partially_approved") &&
        it.shopify_sync_status !== "verified" &&
        it.shopify_sync_status !== "created"
    );
    const sel = {};
    const inputs = {};
    for (const it of unmatchedApproved) {
      sel[it.row_id] = true;
      const aiFields = it.ai_suggestions?.fields || {};
      inputs[it.row_id] = {
        handle: aiFields.handle || it.handle || "",
        price: aiFields.price || "",
        sku: aiFields.sku || it.csv_values?.sku || "",
        barcode: aiFields.barcode || "",
        inventory_quantity: aiFields.inventory_quantity || "",
      };
    }
    setCreateRowSelected(sel);
    setCreateInputs(inputs);
    setAiFillSummary(null);
    setReviewAiRowId(null);
    setCreateModalOpen(true);
  }, [activeJob]);

  const handleAiFillUnmatched = useCallback(
    async (rowIds = null) => {
      if (!activeJob?.job_id) return;
      setAiFilling(true);
      setError(null);
      try {
        const res = await aiFillCsvNewProducts(activeJob.job_id, {
          rowIds,
          existingInputs: createInputs,
        });
        if (res?.job) {
          syncJobState(res.job);
          setCreateInputs((prev) => {
            const next = { ...prev };
            for (const it of res.job.items || []) {
              const ai = it.ai_suggestions?.fields;
              if (!ai) continue;
              const cur = next[it.row_id] || {};
              next[it.row_id] = {
                handle: cur.handle || ai.handle || it.handle || "",
                price: cur.price || ai.price || "",
                sku: cur.sku || ai.sku || "",
                barcode: cur.barcode || ai.barcode || "",
                inventory_quantity: cur.inventory_quantity || ai.inventory_quantity || "",
              };
            }
            return next;
          });
        }
        setAiFillSummary({
          completed: res?.completed_count ?? 0,
          failed: res?.failed_count ?? 0,
        });
      } catch (err) {
        setError(err?.message || "Failed to AI fill unmatched product details.");
      } finally {
        setAiFilling(false);
      }
    },
    [activeJob, createInputs, syncJobState]
  );

  const handleCreateNewProducts = useCallback(async () => {
    if (!activeJob?.job_id) return;
    const rowIds = Object.keys(createRowSelected).filter((id) => createRowSelected[id]);
    if (rowIds.length === 0) {
      setError("Select at least one unmatched product to create in Shopify.");
      return;
    }
    setCreatingProducts(true);
    setError(null);
    setStatusMessage(null);
    try {
      const productInputs = {};
      for (const rid of rowIds) {
        productInputs[rid] = createInputs[rid] || {};
      }
      const res = await createNewProductsFromCsvJob(activeJob.job_id, {
        approved: true,
        rowIds,
        productInputs,
      });
      if (res?.job) {
        syncJobState(res.job);
        resetSelectionsForJob(res.job);
      }
      setCreateModalOpen(false);
      setStatusMessage(
        `New Shopify products: ${res?.created_count ?? 0} created, ${res?.verified_count ?? 0} verified via read-back, ${res?.verification_pending_count ?? 0} verification pending, ${res?.failed_count ?? 0} failed.`
      );
      loadRecentJobs();
    } catch (err) {
      setError(err?.message || "Failed to create new products in Shopify.");
    } finally {
      setCreatingProducts(false);
    }
  }, [activeJob, createRowSelected, createInputs, syncJobState, resetSelectionsForJob, loadRecentJobs]);

  useEffect(() => {
    let cancelled = false;
    const neededIds = (activeJob?.items || [])
      .map((it) => it?.image_state?.generated_image_id)
      .filter((id) => id && /^[a-f0-9]{24}$/i.test(id) && !imagePreviewUrls[id]);
    if (neededIds.length === 0) return undefined;

    (async () => {
      for (const imgId of neededIds) {
        try {
          const blob = await getGeneratedImageBlob(imgId);
          if (cancelled || !blob) continue;
          const url = window.URL.createObjectURL(blob);
          setImagePreviewUrls((prev) => (prev[imgId] ? prev : { ...prev, [imgId]: url }));
        } catch {
          // ignore preview fetch failures
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [activeJob, imagePreviewUrls]);

  const handleGenerateImages = useCallback(
    async ({ rowIds = null, forceRegenerate = false } = {}) => {
      if (!activeJob?.job_id) return;
      setGeneratingImages(true);
      setError(null);
      setStatusMessage(null);
      try {
        const res = await generateCsvProductImages(activeJob.job_id, {
          rowIds,
          instructions: imagePromptInput,
          forceRegenerate,
        });
        if (res?.job) syncJobState(res.job);
        setStatusMessage(
          `Image generation: ${res?.generated_count ?? 0} generated, ${res?.skipped_existing_count ?? 0} skipped (existing image preserved), ${res?.failed_count ?? 0} failed.`
        );
      } catch (err) {
        setError(err?.message || "Failed to generate product images.");
      } finally {
        setGeneratingImages(false);
      }
    },
    [activeJob, imagePromptInput, syncJobState]
  );

  const handleAttachImageFile = useCallback(
    async (rowId, acceptedFiles) => {
      const file = acceptedFiles?.[0];
      if (!file || !activeJob?.job_id) return;
      setGeneratingImages(true);
      setError(null);
      try {
        const dataUrl = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result || ""));
          reader.onerror = () => reject(new Error("Failed to read image file."));
          reader.readAsDataURL(file);
        });
        const res = await attachCsvProductImage(activeJob.job_id, {
          rowId,
          imageBase64: dataUrl,
          filename: file.name || "upload.png",
        });
        if (res?.job) syncJobState(res.job);
        setStatusMessage("Attached image for preview and approval.");
      } catch (err) {
        setError(err?.message || "Failed to attach image.");
      } finally {
        setGeneratingImages(false);
      }
    },
    [activeJob, syncJobState]
  );

  const handleDecideImage = useCallback(
    async (rowId, action) => {
      if (!activeJob?.job_id) return;
      setDeciding(true);
      setError(null);
      try {
        const res = await decideCsvProductImages(activeJob.job_id, [{ row_id: rowId, action }]);
        if (res?.job) syncJobState(res.job);
        setStatusMessage(action === "approve" ? "Image approved for Shopify upload." : "Image rejected.");
      } catch (err) {
        setError(err?.message || "Failed to update image approval.");
      } finally {
        setDeciding(false);
      }
    },
    [activeJob, syncJobState]
  );

  const handleUploadApprovedImages = useCallback(
    async (rowIds = null) => {
      if (!activeJob?.job_id) return;
      setUploadingImages(true);
      setError(null);
      setStatusMessage(null);
      try {
        const res = await uploadCsvApprovedImagesToShopify(activeJob.job_id, {
          approved: true,
          rowIds,
        });
        if (res?.job) syncJobState(res.job);
        setStatusMessage(
          `Shopify image upload: ${res?.uploaded_count ?? 0} uploaded, ${res?.verified_count ?? 0} verified via read-back, ${res?.failed_count ?? 0} failed.`
        );
      } catch (err) {
        setError(err?.message || "Failed to upload approved images to Shopify.");
      } finally {
        setUploadingImages(false);
      }
    },
    [activeJob, syncJobState]
  );

  const handleClearVariantForm = useCallback(() => {
    setVariantSavedNotice(null);
    setVariantDraft({
      option1Name: "Size",
      option1Value: "",
      showOption2: false,
      option2Name: "Flavor",
      option2Value: "",
      showOption3: false,
      option3Name: "Pack Size",
      option3Value: "",
      price: "",
      compare_at_price: "",
      cost: "",
      sku: "",
      barcode: "",
      tracked: false,
      inventory_quantity: "",
      physical_product: true,
      weight: "",
      weight_unit: "GRAMS",
      length: "",
      width: "",
      height: "",
    });
  }, []);

  const handleAddVariantToRow = useCallback(
    async (item) => {
      if (!activeJob?.job_id || !item) return;
      const opts = [];
      if (variantDraft.option1Name.trim() && variantDraft.option1Value.trim()) {
        opts.push({ optionName: variantDraft.option1Name.trim(), name: variantDraft.option1Value.trim() });
      }
      if (variantDraft.showOption2 && variantDraft.option2Name.trim() && variantDraft.option2Value.trim()) {
        opts.push({ optionName: variantDraft.option2Name.trim(), name: variantDraft.option2Value.trim() });
      }
      if (variantDraft.showOption3 && variantDraft.option3Name.trim() && variantDraft.option3Value.trim()) {
        opts.push({ optionName: variantDraft.option3Name.trim(), name: variantDraft.option3Value.trim() });
      }
      if (opts.length === 0) {
        setError("Enter at least one option name and value before adding a variant.");
        return;
      }
      const hasDims = variantDraft.length || variantDraft.width || variantDraft.height;
      const nextVariants = [
        ...(item.proposed_variants || []),
        {
          source: "manual",
          optionValues: opts,
          price: variantDraft.price.trim() || null,
          compare_at_price: variantDraft.compare_at_price.trim() || null,
          cost: variantDraft.cost.trim() || null,
          sku: variantDraft.sku.trim(),
          barcode: variantDraft.barcode.trim(),
          tracked: Boolean(variantDraft.tracked),
          inventory_quantity: variantDraft.inventory_quantity.trim() || null,
          physical_product: Boolean(variantDraft.physical_product),
          weight: variantDraft.weight.trim() || null,
          weight_unit: variantDraft.weight_unit || "GRAMS",
          dimensions: hasDims
            ? {
                length: variantDraft.length.trim() || null,
                width: variantDraft.width.trim() || null,
                height: variantDraft.height.trim() || null,
              }
            : null,
          approval_status: "pending",
        },
      ];
      setSavingVariants(true);
      setError(null);
      try {
        const res = await saveCsvProductVariants(activeJob.job_id, {
          rowId: item.row_id,
          variants: nextVariants,
        });
        if (res?.job) syncJobState(res.job);
        setVariantDraft((prev) => ({
          ...prev,
          option1Value: "",
          option2Value: "",
          option3Value: "",
          price: "",
          compare_at_price: "",
          cost: "",
          sku: "",
          barcode: "",
          inventory_quantity: "",
          weight: "",
          length: "",
          width: "",
          height: "",
        }));
        setVariantSavedNotice("Variant saved for review. It has not yet been created in Shopify.");
        setStatusMessage("Variant saved for review. It has not yet been created in Shopify.");
      } catch (err) {
        setError(err?.message || "Failed to save variant.");
      } finally {
        setSavingVariants(false);
      }
    },
    [activeJob, variantDraft, syncJobState]
  );

  const handleAutoAddVariants = useCallback(
    async (item) => {
      if (!activeJob?.job_id || !item) return;
      setAutoAddingVariants(true);
      setError(null);
      setStatusMessage(null);
      try {
        const res = await autoAddCsvProductVariants(activeJob.job_id, {
          rowId: item.row_id,
        });
        if (res?.job) {
          syncJobState(res.job);
          const updatedItem = (res.job.items || []).find((it) => it.row_id === item.row_id);
          const firstProp = (updatedItem?.proposed_variants || [])[0];
          if (firstProp && Array.isArray(firstProp.optionValues)) {
            const o1 = firstProp.optionValues[0] || {};
            const o2 = firstProp.optionValues[1] || {};
            const o3 = firstProp.optionValues[2] || {};
            setVariantDraft((prev) => ({
              ...prev,
              option1Name: o1.optionName || prev.option1Name,
              option1Value: o1.name || "",
              option2Name: o2.optionName || "",
              option2Value: o2.name || "",
              option3Name: o3.optionName || "",
              option3Value: o3.name || "",
              sku: firstProp.sku || "",
            }));
          }
        }
        setStatusMessage(res?.message || "Prepared variant suggestions from verified product details.");
      } catch (err) {
        setError(err?.message || "Failed to auto-add variants.");
      } finally {
        setAutoAddingVariants(false);
      }
    },
    [activeJob, syncJobState]
  );

  const handleSaveVariantEdits = useCallback(
    async (item) => {
      if (!activeJob?.job_id || !item) return;
      const rowEdits = variantEdits[item.row_id] || {};
      const updated = (item.proposed_variants || []).map((pv) => {
        const ed = rowEdits[pv.variant_id];
        if (!ed || ["created", "verified", "verification_pending"].includes(pv.shopify_status)) return pv;
        return {
          ...pv,
          price: ed.price !== undefined ? (String(ed.price).trim() || null) : pv.price,
          sku: ed.sku !== undefined ? String(ed.sku).trim() : pv.sku,
          barcode: ed.barcode !== undefined ? String(ed.barcode).trim() : pv.barcode,
          inventory_quantity: ed.inventory_quantity !== undefined ? (String(ed.inventory_quantity).trim() || null) : pv.inventory_quantity,
          weight: ed.weight !== undefined ? (String(ed.weight).trim() || null) : pv.weight,
        };
      });
      setSavingVariants(true);
      setError(null);
      try {
        const res = await saveCsvProductVariants(activeJob.job_id, {
          rowId: item.row_id,
          variants: updated,
        });
        if (res?.job) syncJobState(res.job);
        setVariantEdits((prev) => ({ ...prev, [item.row_id]: {} }));
        setStatusMessage("Saved variant edits.");
      } catch (err) {
        setError(err?.message || "Failed to save variant edits.");
      } finally {
        setSavingVariants(false);
      }
    },
    [activeJob, variantEdits, syncJobState]
  );

  const handleSelectAllVariants = useCallback((item) => {
    if (!item) return;
    const next = {};
    for (const pv of item.proposed_variants || []) {
      if (!["created", "verified", "verification_pending"].includes(pv.shopify_status)) {
        next[pv.variant_id] = true;
      }
    }
    setSelectedVariantIds((prev) => ({ ...prev, [item.row_id]: next }));
  }, []);

  const handleRemoveVariant = useCallback(
    async (item, variantId) => {
      if (!activeJob?.job_id || !item) return;
      const nextVariants = (item.proposed_variants || []).filter((v) => v.variant_id !== variantId);
      setSavingVariants(true);
      setError(null);
      try {
        const res = await saveCsvProductVariants(activeJob.job_id, {
          rowId: item.row_id,
          variants: nextVariants,
        });
        if (res?.job) syncJobState(res.job);
      } catch (err) {
        setError(err?.message || "Failed to remove variant.");
      } finally {
        setSavingVariants(false);
      }
    },
    [activeJob, syncJobState]
  );

  const handleSuggestDraftSku = useCallback(
    async (item) => {
      if (!activeJob?.job_id || !item) return;
      const opts = [];
      if (variantDraft.option1Name.trim() && variantDraft.option1Value.trim()) {
        opts.push({ optionName: variantDraft.option1Name.trim(), name: variantDraft.option1Value.trim() });
      }
      if (variantDraft.option2Name.trim() && variantDraft.option2Value.trim()) {
        opts.push({ optionName: variantDraft.option2Name.trim(), name: variantDraft.option2Value.trim() });
      }
      try {
        const res = await suggestCsvVariantSku(activeJob.job_id, {
          rowId: item.row_id,
          optionValues: opts,
        });
        if (res?.suggested_sku) {
          setVariantDraft((prev) => ({ ...prev, sku: res.suggested_sku }));
          setStatusMessage(
            res.collision_checked
              ? `Suggested collision-checked SKU: ${res.suggested_sku}`
              : `Suggested SKU: ${res.suggested_sku}`
          );
        }
      } catch (err) {
        setError(err?.message || "Failed to suggest SKU.");
      }
    },
    [activeJob, variantDraft]
  );

  const handleDecideVariants = useCallback(
    async (rowId, variantIds, action) => {
      if (!activeJob?.job_id) return;
      setSavingVariants(true);
      setError(null);
      try {
        const rowEdits = variantEdits[rowId] || {};
        if (action === "approve" && Object.keys(rowEdits).length > 0) {
          const item = (activeJob.items || []).find((it) => it.row_id === rowId);
          if (item) {
            const updated = (item.proposed_variants || []).map((pv) => {
              const ed = rowEdits[pv.variant_id];
              if (!ed || ["created", "verified", "verification_pending"].includes(pv.shopify_status)) return pv;
              return {
                ...pv,
                price: ed.price !== undefined ? (String(ed.price).trim() || null) : pv.price,
                sku: ed.sku !== undefined ? String(ed.sku).trim() : pv.sku,
                barcode: ed.barcode !== undefined ? String(ed.barcode).trim() : pv.barcode,
                inventory_quantity: ed.inventory_quantity !== undefined ? (String(ed.inventory_quantity).trim() || null) : pv.inventory_quantity,
                weight: ed.weight !== undefined ? (String(ed.weight).trim() || null) : pv.weight,
              };
            });
            await saveCsvProductVariants(activeJob.job_id, { rowId, variants: updated });
            setVariantEdits((prev) => ({ ...prev, [rowId]: {} }));
          }
        }
        const res = await decideCsvProductVariants(activeJob.job_id, {
          rowId,
          variantIds,
          action,
        });
        if (res?.job) syncJobState(res.job);
        setStatusMessage(action === "approve" ? "Selected variants approved." : "Selected variants rejected.");
      } catch (err) {
        setError(err?.message || "Failed to update variant approval.");
      } finally {
        setSavingVariants(false);
      }
    },
    [activeJob, variantEdits, syncJobState]
  );

  const handleCreateApprovedVariants = useCallback(
    async (rowIds = null) => {
      if (!activeJob?.job_id) return;
      setCreatingVariants(true);
      setError(null);
      setStatusMessage(null);
      try {
        const res = await createCsvApprovedVariantsOnShopify(activeJob.job_id, {
          approved: true,
          rowIds,
        });
        if (res?.job) syncJobState(res.job);
        setStatusMessage(
          `Shopify variants: ${res?.created_count ?? 0} created, ${res?.verified_count ?? 0} verified via read-back, ${res?.failed_count ?? 0} failed.`
        );
      } catch (err) {
        setError(err?.message || "Failed to create variants on Shopify.");
      } finally {
        setCreatingVariants(false);
      }
    },
    [activeJob, syncJobState]
  );

  const items = useMemo(() => activeJob?.items || [], [activeJob?.items]);
  const csvCounts = activeJob?.csv_counts || {};
  const shopifyCounts = activeJob?.shopify_counts || {};
  const imageCounts = activeJob?.image_counts || {};
  const variantCounts = activeJob?.variant_counts || {};
  const detailItem = useMemo(
    () => items.find((it) => it.row_id === detailRowId) || null,
    [items, detailRowId]
  );
  const selectedAnyRowIds = items.filter((it) => selectedRows[it.row_id]).map((it) => it.row_id);
  const hasApprovedImagesReady = items.some(
    (it) =>
      it.product_id &&
      it.image_state?.image_approval_status === "approved" &&
      !["verified", "verification_pending", "manual_review"].includes(it.image_state?.image_upload_status)
  );
  const hasApprovedVariantsReady = items.some(
    (it) =>
      it.product_id &&
      (it.proposed_variants || []).some(
        (pv) => pv.approval_status === "approved" && !["created", "verified", "verification_pending"].includes(pv.shopify_status)
      )
  );
  const eligibleDecisionRows = items.filter(
    (it) =>
      Object.keys(it.proposed_values || {}).length > 0 &&
      it.csv_approval_status !== "rejected" &&
      it.shopify_sync_status !== "verified"
  );
  const selectedEligibleCount = eligibleDecisionRows.filter((it) => selectedRows[it.row_id]).length;
  const allEligibleSelected = eligibleDecisionRows.length > 0 && selectedEligibleCount === eligibleDecisionRows.length;
  const hasMatchedReady = (shopifyCounts.ready_to_update ?? shopifyCounts.ready_to_apply ?? 0) > 0;
  const unmatchedApprovedItems = items.filter(
    (it) =>
      it.shopify_match_status === "unmatched" &&
      (it.csv_approval_status === "approved" || it.csv_approval_status === "partially_approved") &&
      it.shopify_sync_status !== "verified" &&
      it.shopify_sync_status !== "created"
  );
  const hasAnyRecommendations = items.some((it) => Object.keys(it.proposed_values || {}).length > 0);

  return (
    <BlockStack gap="400">
      <Card padding="400">
        <BlockStack gap="300">
          <InlineStack align="space-between" blockAlign="center">
            <BlockStack gap="100">
              <Text variant="headingMd" as="h2">
                CSV SEO Management
              </Text>
              <Text variant="bodySm" tone="subdued">
                Upload any product CSV, generate Before/After SEO recommendations independently of Shopify, approve selected fields, download the Optimized CSV, or apply matched updates to Shopify.
              </Text>
            </BlockStack>
            <ActionButton size="slim" icon={RefreshIcon} onClick={loadRecentJobs} loading={loadingJobs}>
              Refresh Jobs
            </ActionButton>
          </InlineStack>

          {error && (
            <Banner tone="critical" icon={AlertCircleIcon} onDismiss={() => setError(null)}>
              <p>{error}</p>
            </Banner>
          )}
          {statusMessage && (
            <Banner tone="success" icon={CheckCircleIcon} onDismiss={() => setStatusMessage(null)}>
              <p>{statusMessage}</p>
            </Banner>
          )}

          <DropZone allowMultiple={false} accept=".csv,text/csv" onDrop={handleDropZoneDrop}>
            {selectedFile ? (
              <Box padding="300">
                <InlineStack gap="200" blockAlign="center">
                  <Badge tone="info">CSV Ready</Badge>
                  <Text variant="bodyMd" fontWeight="semibold">
                    {selectedFile.name} ({Math.max(1, Math.round(selectedFile.size / 1024))} KB)
                  </Text>
                </InlineStack>
              </Box>
            ) : (
              <DropZone.FileUpload actionTitle="Add CSV file" actionHint="Accepts Shopify or generic product .csv files up to 10 MB" />
            )}
          </DropZone>

          <TextField
            label="Optional SEO instructions"
            value={instructions}
            onChange={setInstructions}
            placeholder="e.g. Emphasize verified product attributes without adding unverified claims"
            autoComplete="off"
          />

          <InlineStack gap="200">
            <ActionButton
              kind="primary"
              onClick={handleUploadAndAnalyze}
              disabled={!selectedFile || uploading}
              loading={uploading}
            >
              {uploading ? "Analyzing CSV..." : "Validate & Generate Proposals"}
            </ActionButton>
          </InlineStack>
        </BlockStack>
      </Card>

      {activeJob && (
        <Card padding="400">
          <BlockStack gap="300">
            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
              <BlockStack gap="050">
                <InlineStack gap="200" blockAlign="center">
                  <Text variant="headingSm" as="h3">
                    {activeJob.filename}
                  </Text>
                  <Badge tone={statusTone(activeJob.status)}>{activeJob.status}</Badge>
                </InlineStack>
                {(activeJob.updated_at || activeJob.created_at) && (
                  <Text variant="bodyXs" tone="subdued">
                    {`Updated: ${new Date(activeJob.updated_at || activeJob.created_at).toLocaleString()}`}
                  </Text>
                )}
              </BlockStack>
              <InlineStack gap="200" wrap>
                <Button
                  variant="primary"
                  icon={ExportIcon}
                  onClick={handleDownloadOptimizedCsv}
                  loading={exporting}
                >
                  Download Optimized CSV
                </Button>
                <Button
                  onClick={handleApplyToShopify}
                  disabled={!hasMatchedReady || applying}
                  loading={applying}
                >
                  Update Matched Products
                </Button>
                <Button
                  variant="primary"
                  tone="success"
                  onClick={handleOpenCreateModal}
                  disabled={unmatchedApprovedItems.length === 0 || creatingProducts}
                >
                  Create New Products in Shopify
                </Button>
                {(shopifyCounts.verification_pending ?? 0) > 0 && (
                  <Button
                    variant="primary"
                    icon={RefreshIcon}
                    onClick={handleVerifyCsvReadback}
                    loading={applying}
                  >
                    {`Retry Verification (${shopifyCounts.verification_pending})`}
                  </Button>
                )}
              </InlineStack>
            </InlineStack>

            {activeJob.missing_image_notice && (
              <Banner tone="info">
                <p>{activeJob.missing_image_notice}</p>
              </Banner>
            )}

            <BlockStack gap="200">
              <Text variant="headingXs" as="h4">
                CSV Optimization
              </Text>
              <InlineGrid columns={{ xs: 2, sm: 4, md: 7 }} gap="300">
                <MetricCard label="Uploaded Rows" value={csvCounts.uploaded_rows ?? 0} tone="info" />
                <MetricCard label="Analyzed" value={csvCounts.analyzed ?? 0} tone="info" />
                <MetricCard label="Recommendations" value={csvCounts.recommendations_generated ?? 0} tone="info" />
                <MetricCard label="Awaiting Approval" value={csvCounts.awaiting_approval ?? 0} tone="attention" />
                <MetricCard label="Approved" value={csvCounts.approved ?? 0} tone="success" />
                <MetricCard label="Rejected" value={csvCounts.rejected ?? 0} tone="critical" />
                <MetricCard label="Exported" value={csvCounts.exported ?? 0} tone="info" />
              </InlineGrid>
            </BlockStack>

            <BlockStack gap="200">
              <Text variant="headingXs" as="h4">
                Shopify Sync
              </Text>
              <InlineGrid columns={{ xs: 2, sm: 3, md: 5 }} gap="300">
                <MetricCard label="Matched" value={shopifyCounts.matched ?? 0} tone="success" />
                <MetricCard label="Unmatched" value={shopifyCounts.unmatched ?? 0} tone="warning" />
                <MetricCard label="Ready to Update" value={shopifyCounts.ready_to_update ?? shopifyCounts.ready_to_apply ?? 0} tone="attention" />
                <MetricCard label="Ready to Create" value={shopifyCounts.ready_to_create ?? 0} tone="attention" />
                <MetricCard label="Applied" value={shopifyCounts.applied ?? 0} tone="info" />
                <MetricCard label="Created" value={shopifyCounts.created ?? 0} tone="success" />
                <MetricCard label="Verified" value={shopifyCounts.verified ?? 0} tone="success" />
                <MetricCard label="Verification Pending" value={shopifyCounts.verification_pending ?? 0} tone="attention" />
                <MetricCard label="Failed" value={shopifyCounts.failed ?? 0} tone="critical" />
              </InlineGrid>
            </BlockStack>

            <BlockStack gap="200">
              <Text variant="headingXs" as="h4">
                Product Images
              </Text>
              <InlineGrid columns={{ xs: 2, sm: 3, md: 5 }} gap="300">
                <MetricCard label="Products With Images" value={imageCounts.products_with_images ?? 0} tone="success" />
                <MetricCard label="Products Missing Images" value={imageCounts.products_missing_images ?? 0} tone="attention" />
                <MetricCard label="Images Generated" value={imageCounts.images_generated ?? 0} tone="info" />
                <MetricCard label="Images Awaiting Approval" value={imageCounts.images_awaiting_approval ?? 0} tone="attention" />
                <MetricCard label="Images Uploaded" value={imageCounts.images_uploaded ?? 0} tone="success" />
              </InlineGrid>
            </BlockStack>

            <BlockStack gap="200">
              <Text variant="headingXs" as="h4">
                Product Variants
              </Text>
              <InlineGrid columns={{ xs: 2, sm: 3, md: 5 }} gap="300">
                <MetricCard label="Products With Variants" value={variantCounts.products_with_variants ?? 0} tone="info" />
                <MetricCard label="Proposed Variants" value={variantCounts.proposed_variants ?? 0} tone="attention" />
                <MetricCard label="Approved Variants" value={variantCounts.approved_variants ?? 0} tone="success" />
                <MetricCard label="Variants Created" value={variantCounts.variants_created ?? 0} tone="info" />
                <MetricCard label="Variants Verified" value={variantCounts.variants_verified ?? 0} tone="success" />
              </InlineGrid>
            </BlockStack>

            <InlineStack gap="200" wrap>
              {hasAnyRecommendations && (
                <>
                  <Button
                    variant="primary"
                    onClick={() => {
                      if (allEligibleSelected) {
                        setSelectedRows({});
                      } else {
                        handleSelectAllEligible();
                      }
                    }}
                    disabled={deciding || eligibleDecisionRows.length === 0}
                  >
                    {allEligibleSelected ? "Deselect All" : "Select All"}
                  </Button>
                  <Button
                    variant="primary"
                    tone="success"
                    onClick={handleApproveSelected}
                    loading={deciding}
                    disabled={deciding || selectedEligibleCount === 0}
                  >
                    Approve Selected
                  </Button>
                  <Button
                    tone="critical"
                    onClick={handleRejectSelected}
                    loading={deciding}
                    disabled={deciding || selectedEligibleCount === 0}
                  >
                    Reject Selected
                  </Button>
                </>
              )}
              <Button
                icon={MagicIcon}
                onClick={() => handleGenerateImages({ rowIds: selectedAnyRowIds })}
                loading={generatingImages}
                disabled={generatingImages || selectedAnyRowIds.length === 0}
              >
                Generate Images for Selected Products
              </Button>
              {hasApprovedImagesReady && (
                <Button
                  variant="primary"
                  tone="success"
                  icon={UploadIcon}
                  onClick={() => handleUploadApprovedImages(null)}
                  loading={uploadingImages}
                  disabled={uploadingImages}
                >
                  Upload Approved Images to Shopify
                </Button>
              )}
              {hasApprovedVariantsReady && (
                <Button
                  variant="primary"
                  tone="success"
                  icon={PlusIcon}
                  onClick={() => handleCreateApprovedVariants(null)}
                  loading={creatingVariants}
                  disabled={creatingVariants}
                >
                  Create Approved Variants in Shopify
                </Button>
              )}
            </InlineStack>

            <Divider />

            <IndexTable
              resourceName={{ singular: "CSV row", plural: "CSV rows" }}
              itemCount={items.length}
              selectable={false}
              headings={[
                { title: "Select" },
                { title: "Row" },
                { title: "Image" },
                { title: "Product" },
                { title: "Variants" },
                { title: "CSV Approval" },
                { title: "Details" },
              ]}
            >
              {items.map((item, idx) => {
                const imgState = item.image_state || {};
                const genId = imgState.generated_image_id;
                const previewSrc = (genId && imagePreviewUrls[genId]) || imgState.existing_image_url || "";
                const existingVars = (item.existing_variants || []).filter((v) => !v.is_default);
                const propVars = item.proposed_variants || [];
                const approvedVarCount = propVars.filter((v) => v.approval_status === "approved").length;
                return (
                  <IndexTable.Row id={item.row_id || String(idx)} key={item.row_id || idx} position={idx}>
                    <IndexTable.Cell>
                      <Checkbox
                        label=""
                        labelHidden
                        checked={Boolean(selectedRows[item.row_id])}
                        onChange={(checked) =>
                          setSelectedRows((prev) => ({ ...prev, [item.row_id]: checked }))
                        }
                      />
                    </IndexTable.Cell>
                    <IndexTable.Cell>
                      <Text variant="bodySm">#{item.row_number}</Text>
                    </IndexTable.Cell>
                    <IndexTable.Cell>
                      <InlineStack gap="150" blockAlign="center">
                        <Thumbnail
                          source={previewSrc || ImageIcon}
                          alt={item.title || "Product image"}
                          size="small"
                        />
                        {!previewSrc && <Badge tone="warning">No Image</Badge>}
                      </InlineStack>
                    </IndexTable.Cell>
                    <IndexTable.Cell>
                      <BlockStack gap="050">
                        <Text variant="bodySm" fontWeight="semibold">
                          {item.title || item.handle || `Row ${item.row_number}`}
                        </Text>
                        {item.handle && (
                          <Text variant="bodyXs" tone="subdued">
                            {item.handle}
                          </Text>
                        )}
                      </BlockStack>
                    </IndexTable.Cell>
                    <IndexTable.Cell>
                      <BlockStack gap="050">
                        <Text variant="bodyXs">
                          {`${existingVars.length} existing · ${propVars.length} proposed`}
                        </Text>
                        {approvedVarCount > 0 && (
                          <Badge tone="success">{`${approvedVarCount} approved`}</Badge>
                        )}
                      </BlockStack>
                    </IndexTable.Cell>
                    <IndexTable.Cell>
                      <Badge tone={statusTone(item.csv_approval_status)}>
                        {humanStatusLabel(item.csv_approval_status)}
                      </Badge>
                    </IndexTable.Cell>
                    <IndexTable.Cell>
                      <ActionButton
                        size="slim"
                        icon={ViewIcon}
                        onClick={() => {
                          setDetailRowId(item.row_id);
                          setDetailTab(0);
                        }}
                      >
                        Details
                      </ActionButton>
                    </IndexTable.Cell>
                  </IndexTable.Row>
                );
              })}
            </IndexTable>
          </BlockStack>
        </Card>
      )}

      {recentJobs.length > 0 && (
        <Card padding="400">
          <BlockStack gap="200">
            <InlineStack align="space-between" blockAlign="center">
              <InlineStack gap="200" blockAlign="center">
                <Text variant="headingSm" as="h3">
                  {`Recent CSV SEO Jobs (${recentJobs.length})`}
                </Text>
                {loadingJobs && <Spinner size="small" />}
              </InlineStack>
              <Button onClick={() => setShowRecentJobs((v) => !v)}>
                {showRecentJobs ? "Hide Recent Jobs" : "Show Recent Jobs"}
              </Button>
            </InlineStack>
            {showRecentJobs &&
              recentJobs.slice(0, 3).map((j) => (
                <InlineStack key={j.job_id} align="space-between" blockAlign="center">
                  <InlineStack gap="200" blockAlign="center" wrap>
                    <Text variant="bodySm" fontWeight="semibold">
                      {j.filename}
                    </Text>
                    <Badge tone={statusTone(j.status)}>{j.status}</Badge>
                    <Text variant="bodyXs" tone="subdued">
                      {`Rows: ${j.csv_counts?.uploaded_rows ?? 0} | Approved: ${j.csv_counts?.approved ?? 0} | Verified: ${j.shopify_counts?.verified ?? 0}${j.created_at ? ` • ${new Date(j.created_at).toLocaleString()}` : ""}`}
                    </Text>
                  </InlineStack>
                  <ActionButton size="slim" onClick={() => handleOpenJob(j.job_id)}>
                    Open
                  </ActionButton>
                </InlineStack>
              ))}
          </BlockStack>
        </Card>
      )}

      <Modal
        open={createModalOpen}
        onClose={() => setCreateModalOpen(false)}
        title="Create New Products in Shopify"
        size="large"
        primaryAction={{
          content: "Approve & Create in Shopify",
          tone: "success",
          loading: creatingProducts,
          disabled:
            creatingProducts ||
            aiFilling ||
            unmatchedApprovedItems.filter((it) => createRowSelected[it.row_id]).length === 0 ||
            unmatchedApprovedItems
              .filter((it) => createRowSelected[it.row_id])
              .some((it) => {
                const p = String(createInputs[it.row_id]?.price ?? "").trim();
                const n = Number(p);
                return !p || !Number.isFinite(n) || n < 0;
              }),
          onAction: handleCreateNewProducts,
        }}
        secondaryActions={[
          {
            content: "Cancel",
            onAction: () => setCreateModalOpen(false),
          },
        ]}
      >
        <Modal.Section>
          <BlockStack gap="300">
            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
              <Text variant="bodySm" tone="subdued">
                AI can populate available CSV/SEO fields and collision-checked SKUs, but never invents price, barcode, inventory, or weight.
              </Text>
              <Button
                variant="primary"
                onClick={() => handleAiFillUnmatched(unmatchedApprovedItems.map((it) => it.row_id))}
                loading={aiFilling}
                disabled={aiFilling || creatingProducts || unmatchedApprovedItems.length === 0}
              >
                AI Fill All Products
              </Button>
            </InlineStack>

            {aiFillSummary && (
              <Banner tone="info" onDismiss={() => setAiFillSummary(null)}>
                <Text variant="bodyXs">
                  {`AI Fill complete: ${aiFillSummary.completed} completed, ${aiFillSummary.failed} failed. Review suggestions and enter any required selling prices.`}
                </Text>
              </Banner>
            )}

            {unmatchedApprovedItems.map((it) => {
              const inp = createInputs[it.row_id] || {};
              const app = it.approved_fields || {};
              const orig = it.original_values || {};
              const ai = it.ai_suggestions || null;
              const fieldSources = ai?.field_sources || {};
              const priceMissing = !String(inp.price || "").trim();
              const updateInp = (k, v) =>
                setCreateInputs((prev) => ({
                  ...prev,
                  [it.row_id]: { ...(prev[it.row_id] || {}), [k]: v },
                }));
              return (
                <Card key={it.row_id} padding="300">
                  <BlockStack gap="200">
                    <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                      <Checkbox
                        label={app.title || it.title}
                        checked={Boolean(createRowSelected[it.row_id])}
                        onChange={(checked) =>
                          setCreateRowSelected((prev) => ({ ...prev, [it.row_id]: checked }))
                        }
                      />
                      <InlineStack gap="150" blockAlign="center">
                        <Badge tone="warning">New Product</Badge>
                        {ai && (
                          <Button
                            onClick={() =>
                              setReviewAiRowId((cur) => (cur === it.row_id ? null : it.row_id))
                            }
                          >
                            Review AI Suggestions
                          </Button>
                        )}
                        <Button
                          variant="primary"
                          onClick={() => handleAiFillUnmatched([it.row_id])}
                          loading={aiFilling}
                          disabled={aiFilling || creatingProducts}
                        >
                          AI Fill Details
                        </Button>
                      </InlineStack>
                    </InlineStack>
                    <Text variant="bodyXs" tone="subdued">
                      {`Before: ${orig.title || "(empty)"} | Approved After: ${app.title || orig.title || "(empty)"} | SEO Title: ${app.seo_title || orig.seo_title || "(empty)"}`}
                    </Text>

                    {priceMissing && (
                      <Banner tone="warning">
                        <Text variant="bodyXs">
                          Merchant input required: AI cannot determine the selling price from the available product data.
                        </Text>
                      </Banner>
                    )}

                    {reviewAiRowId === it.row_id && ai && (
                      <Card padding="200">
                        <BlockStack gap="200">
                          <Text variant="bodySm" fontWeight="semibold">
                            AI Suggestion Sources & Confidence
                          </Text>
                          <IndexTable
                            resourceName={{ singular: "field", plural: "fields" }}
                            itemCount={Object.keys(fieldSources).length}
                            selectable={false}
                            headings={[
                              { title: "Field" },
                              { title: "Value" },
                              { title: "Source" },
                              { title: "Confidence" },
                              { title: "Confirmation" },
                            ]}
                          >
                            {Object.entries(fieldSources).map(([fname, meta], fIdx) => {
                              const rawVal = Array.isArray(meta.value)
                                ? meta.value.join(", ")
                                : String(meta.value || "").replace(/<[^>]+>/g, " ").trim();
                              const shortVal = rawVal.length > 70 ? `${rawVal.slice(0, 67)}...` : rawVal || "(empty)";
                              return (
                                <IndexTable.Row id={`${it.row_id}-${fname}`} key={fname} position={fIdx}>
                                  <IndexTable.Cell>
                                    <Text variant="bodyXs" fontWeight="semibold">{fname}</Text>
                                  </IndexTable.Cell>
                                  <IndexTable.Cell>
                                    <Text variant="bodyXs">{shortVal}</Text>
                                  </IndexTable.Cell>
                                  <IndexTable.Cell>
                                    <Text variant="bodyXs" tone="subdued">{meta.source}</Text>
                                  </IndexTable.Cell>
                                  <IndexTable.Cell>
                                    <Badge tone={meta.confidence === "high" ? "success" : meta.confidence === "medium" ? "attention" : "warning"}>
                                      {meta.confidence || "none"}
                                    </Badge>
                                  </IndexTable.Cell>
                                  <IndexTable.Cell>
                                    <Badge tone={meta.requires_confirmation ? "attention" : "info"}>
                                      {meta.requires_confirmation ? "Required" : "No"}
                                    </Badge>
                                  </IndexTable.Cell>
                                </IndexTable.Row>
                              );
                            })}
                          </IndexTable>
                        </BlockStack>
                      </Card>
                    )}

                    <InlineGrid columns={{ xs: 1, sm: 2 }} gap="300">
                      <TextField
                        label="Handle"
                        value={inp.handle || ""}
                        onChange={(v) => updateInp("handle", v)}
                        helpText={fieldSources.handle?.source}
                        autoComplete="off"
                      />
                      <TextField
                        label="Price (Required)"
                        value={inp.price || ""}
                        onChange={(v) => updateInp("price", v)}
                        error={priceMissing ? "Merchant input required" : undefined}
                        autoComplete="off"
                      />
                      <TextField
                        label="SKU (Optional)"
                        value={inp.sku || ""}
                        onChange={(v) => updateInp("sku", v)}
                        helpText={fieldSources.sku?.source}
                        autoComplete="off"
                      />
                      <TextField
                        label="Barcode (Optional)"
                        value={inp.barcode || ""}
                        onChange={(v) => updateInp("barcode", v)}
                        helpText={fieldSources.barcode?.source}
                        autoComplete="off"
                      />
                      <TextField
                        label="Inventory Qty (Optional)"
                        type="number"
                        value={inp.inventory_quantity || ""}
                        onChange={(v) => updateInp("inventory_quantity", v)}
                        helpText={fieldSources.inventory_quantity?.source}
                        autoComplete="off"
                      />
                    </InlineGrid>
                  </BlockStack>
                </Card>
              );
            })}
          </BlockStack>
        </Modal.Section>
      </Modal>

      <Modal
        open={Boolean(detailItem)}
        onClose={() => setDetailRowId(null)}
        title="Review Product"
        size="large"
      >
        {detailItem && (() => {
          const orig = detailItem.original_values || {};
          const prop = detailItem.proposed_values || {};
          const rowDraft = seoDrafts[detailItem.row_id] || {};
          const fSel = fieldSelections[detailItem.row_id] || {};
          const imgState = detailItem.image_state || {};
          const genId = imgState.generated_image_id;
          const mainImageSrc = (genId && imagePreviewUrls[genId]) || imgState.existing_image_url || "";
          const imgStatusRaw =
            imgState.image_upload_status && imgState.image_upload_status !== "none"
              ? imgState.image_upload_status
              : genId
                ? imgState.image_approval_status
                : imgState.existing_image_url
                  ? "existing"
                  : "none";
          const imgStatusLabel =
            imgStatusRaw === "existing"
              ? "Existing Image"
              : imgStatusRaw === "none"
                ? "No Image"
                : humanStatusLabel(imgStatusRaw);

          const existingVars = (detailItem.existing_variants || []).filter((v) => !v.is_default);
          const propVars = detailItem.proposed_variants || [];
          const rowSelVarMap = selectedVariantIds[detailItem.row_id] || {};
          const rowVarEdits = variantEdits[detailItem.row_id] || {};
          const hasUnsavedVarEdits = Object.keys(rowVarEdits).length > 0;
          const chosenVarIds = propVars
            .filter((v) => rowSelVarMap[v.variant_id] && !["created", "verified", "verification_pending"].includes(v.shopify_status))
            .map((v) => v.variant_id);
          const tabs = [
            { id: "seo", content: "SEO Before & After" },
            { id: "image", content: "Product Image" },
            { id: "variants", content: `Variants (${existingVars.length + propVars.length})` },
          ];

          return (
            <Modal.Section>
              <BlockStack gap="300">
                <Card padding="300">
                  <BlockStack gap="200">
                    <InlineStack align="space-between" blockAlign="start" wrap gap="200">
                      <BlockStack gap="050">
                        <Text variant="headingMd" as="h3">
                          {detailItem.title || detailItem.handle || `Row #${detailItem.row_number}`}
                        </Text>
                        <Text variant="bodyXs" tone="subdued">
                          {`Row #${detailItem.row_number}${detailItem.handle ? ` · Handle: ${detailItem.handle}` : ""}`}
                        </Text>
                      </BlockStack>
                      <InlineStack gap="150" wrap>
                        <Badge tone={statusTone(detailItem.csv_approval_status)}>
                          {`CSV Approval: ${humanStatusLabel(detailItem.csv_approval_status)}`}
                        </Badge>
                        <Badge tone={statusTone(imgStatusRaw)}>
                          {`Image: ${imgStatusLabel}`}
                        </Badge>
                      </InlineStack>
                    </InlineStack>
                  </BlockStack>
                </Card>

                <Tabs tabs={tabs} selected={detailTab} onSelect={setDetailTab}>
                  <Box paddingBlockStart="300">
                    {detailTab === 0 && (
                      <BlockStack gap="300">
                        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                          <Text variant="bodyXs" tone="subdued">
                            Edit proposed SEO values below if needed, select fields to approve, or approve/reject the row. Product handles are preserved unless manually changed.
                          </Text>
                          <InlineStack gap="200">
                            <Button
                              variant="primary"
                              tone="success"
                              loading={deciding}
                              onClick={() => {
                                const chosen = {};
                                const useAll = !Object.values(fSel).some(Boolean);
                                for (const [k, v] of Object.entries(prop)) {
                                  if (fSel[k] || useAll) {
                                    const edited = rowDraft[k];
                                    chosen[k] =
                                      edited !== undefined
                                        ? k === "tags"
                                          ? String(edited).split(",").map((t) => t.trim()).filter(Boolean)
                                          : edited
                                        : v;
                                  }
                                }
                                submitDecision(
                                  [{ row_id: detailItem.row_id, action: "approve", approved_fields: chosen }],
                                  `Approved SEO for Row #${detailItem.row_number}.`
                                );
                              }}
                            >
                              Approve SEO
                            </Button>
                            <Button
                              tone="critical"
                              loading={deciding}
                              onClick={() =>
                                submitDecision([{ row_id: detailItem.row_id, action: "reject" }], `Rejected Row #${detailItem.row_number}.`)
                              }
                            >
                              Reject SEO
                            </Button>
                          </InlineStack>
                        </InlineStack>

                        {COMPARISON_FIELDS.map(({ key, label }) => {
                          const hasRec = key in prop;
                          const draftVal =
                            rowDraft[key] !== undefined
                              ? rowDraft[key]
                              : Array.isArray(prop[key])
                                ? prop[key].join(", ")
                                : String(prop[key] ?? "");
                          const isLong = key === "descriptionHtml" || key === "seo_description";
                          return (
                            <Card key={key} padding="300">
                              <BlockStack gap="200">
                                <InlineStack align="space-between" blockAlign="center">
                                  <InlineStack gap="200" blockAlign="center">
                                    {hasRec && (
                                      <Checkbox
                                        label=""
                                        labelHidden
                                        checked={Boolean(fSel[key])}
                                        onChange={(checked) =>
                                          setFieldSelections((prev) => ({
                                            ...prev,
                                            [detailItem.row_id]: { ...(prev[detailItem.row_id] || {}), [key]: checked },
                                          }))
                                        }
                                      />
                                    )}
                                    <Text variant="bodySm" fontWeight="semibold">{label}</Text>
                                  </InlineStack>
                                  {detailItem.approved_fields && key in detailItem.approved_fields && (
                                    <Badge tone="success">Approved</Badge>
                                  )}
                                </InlineStack>
                                <InlineGrid columns={{ xs: 1, sm: 2 }} gap="300">
                                  <Box>
                                    <BlockStack gap="050">
                                      <Text variant="bodyXs" fontWeight="semibold" tone="subdued">Original</Text>
                                      <Text variant="bodyXs" breakWord>{formatFieldVal(orig[key])}</Text>
                                    </BlockStack>
                                  </Box>
                                  <Box>
                                    <BlockStack gap="050">
                                      <Text variant="bodyXs" fontWeight="semibold" tone="subdued">AI Recommendation</Text>
                                      {hasRec ? (
                                        <TextField
                                          label={label}
                                          labelHidden
                                          multiline={isLong ? 3 : false}
                                          value={draftVal}
                                          onChange={(val) =>
                                            setSeoDrafts((prev) => ({
                                              ...prev,
                                              [detailItem.row_id]: { ...(prev[detailItem.row_id] || {}), [key]: val },
                                            }))
                                          }
                                          autoComplete="off"
                                        />
                                      ) : (
                                        <Text variant="bodyXs" tone="subdued">No change recommended</Text>
                                      )}
                                    </BlockStack>
                                  </Box>
                                </InlineGrid>
                              </BlockStack>
                            </Card>
                          );
                        })}

                        <Card padding="300">
                          <InlineGrid columns={{ xs: 1, sm: 2 }} gap="300">
                            <BlockStack gap="050">
                              <Text variant="bodySm" fontWeight="semibold">Product Handle</Text>
                              <Text variant="bodyXs" tone="subdued">{detailItem.handle || "(empty)"}</Text>
                            </BlockStack>
                            <BlockStack gap="050">
                              <Text variant="bodyXs" fontWeight="semibold" tone="subdued">Recommendation</Text>
                              <Text variant="bodyXs">Unchanged (preserved automatically)</Text>
                            </BlockStack>
                          </InlineGrid>
                        </Card>
                      </BlockStack>
                    )}

                    {detailTab === 1 && (
                      <BlockStack gap="300">
                        <Card padding="300">
                          <BlockStack gap="300">
                            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                              <InlineStack gap="300" blockAlign="center">
                                <Thumbnail
                                  source={mainImageSrc || ImageIcon}
                                  alt={detailItem.title || "Product image"}
                                  size="large"
                                />
                                <BlockStack gap="100">
                                  <Text variant="headingXs" as="h4">Primary Product Image</Text>
                                  <InlineStack gap="150">
                                    <Badge tone={statusTone(imgStatusRaw)}>{imgStatusLabel}</Badge>
                                    {genId && (
                                      <Badge tone="info">
                                        {imgState.image_source === "merchant_uploaded" ? "Merchant Uploaded" : "AI Generated"}
                                      </Badge>
                                    )}
                                  </InlineStack>
                                  <Text variant="bodyXs" tone="subdued">
                                    {genId
                                      ? "Generated/attached image stored safely in GridFS. Shopify is not updated until you explicitly approve and upload."
                                      : imgState.existing_image_url
                                        ? "Existing image preserved from CSV or Shopify."
                                        : "No image attached yet. Generate an image or upload a file below."}
                                  </Text>
                                </BlockStack>
                              </InlineStack>
                            </InlineStack>

                            {imgState.image_error && (
                              <Banner tone="critical">
                                <p>{imgState.image_error}</p>
                              </Banner>
                            )}

                            {!detailItem.product_id && (
                              <Banner tone="info">
                                <p>
                                  Unmatched CSV product: you can generate, attach, preview, and approve an image now. Create the Shopify product first before uploading to Shopify.
                                </p>
                              </Banner>
                            )}

                            <TextField
                              label="Optional Image Generation Instructions"
                              value={imagePromptInput}
                              onChange={setImagePromptInput}
                              placeholder="e.g. Clean studio lighting on a white background"
                              autoComplete="off"
                            />

                            <DropZone
                              allowMultiple={false}
                              accept="image/png,image/jpeg,image/webp,image/gif"
                              onDrop={(_drop, accepted) => handleAttachImageFile(detailItem.row_id, accepted)}
                            >
                              <DropZone.FileUpload actionHint="Attach a PNG, JPEG, WebP, or GIF image file" />
                            </DropZone>

                            <InlineStack gap="200" wrap>
                              <Button
                                variant="primary"
                                icon={genId ? RefreshIcon : MagicIcon}
                                loading={generatingImages}
                                onClick={() =>
                                  handleGenerateImages({
                                    rowIds: [detailItem.row_id],
                                    forceRegenerate: Boolean(genId || imgState.existing_image_url),
                                  })
                                }
                              >
                                {genId ? "Regenerate Image" : "Generate Image"}
                              </Button>
                              {genId && imgState.image_approval_status !== "approved" && (
                                <Button
                                  variant="primary"
                                  tone="success"
                                  loading={deciding}
                                  onClick={() => handleDecideImage(detailItem.row_id, "approve")}
                                >
                                  Approve Image
                                </Button>
                              )}
                              {genId && imgState.image_approval_status === "pending_approval" && (
                                <Button
                                  tone="critical"
                                  loading={deciding}
                                  onClick={() => handleDecideImage(detailItem.row_id, "reject")}
                                >
                                  Reject Image
                                </Button>
                              )}
                              {detailItem.product_id &&
                                imgState.image_approval_status === "approved" &&
                                !["verified", "verification_pending", "manual_review"].includes(imgState.image_upload_status) && (
                                  <Button
                                    variant="primary"
                                    tone="success"
                                    icon={UploadIcon}
                                    loading={uploadingImages}
                                    onClick={() => handleUploadApprovedImages([detailItem.row_id])}
                                  >
                                    Approve & Upload to Shopify
                                  </Button>
                                )}
                            </InlineStack>
                          </BlockStack>
                        </Card>
                      </BlockStack>
                    )}

                    {detailTab === 2 && (
                      <BlockStack gap="300">
                        <Card padding="300">
                          <BlockStack gap="150">
                            <Text variant="headingXs" as="h4">Before — Existing Shopify Variants</Text>
                            {detailItem.shopify_match_status !== "matched" || existingVars.length === 0 ? (
                              <Text variant="bodyXs" tone="subdued">
                                {detailItem.shopify_match_status === "matched"
                                  ? "This matched Shopify product has only a default variant."
                                  : "No Shopify variants exist yet."}
                              </Text>
                            ) : (
                              existingVars.map((ev, eIdx) => (
                                <Card key={ev.variant_key || eIdx} padding="200">
                                  <BlockStack gap="050">
                                    <Text variant="bodySm" fontWeight="semibold">{ev.title}</Text>
                                    <Text variant="bodyXs" tone="subdued">
                                      {[
                                        ev.optionValues?.length
                                          ? ev.optionValues.map((o) => `${o.optionName}: ${o.name}`).join(" · ")
                                          : null,
                                        ev.price ? `Price: ${ev.price}` : null,
                                        ev.sku ? `SKU: ${ev.sku}` : null,
                                        ev.barcode ? `Barcode: ${ev.barcode}` : null,
                                        ev.inventory_quantity !== null && ev.inventory_quantity !== undefined
                                          ? `Inventory: ${ev.inventory_quantity}`
                                          : null,
                                        ev.weight !== null && ev.weight !== undefined ? `Weight: ${ev.weight}g` : null,
                                      ]
                                        .filter(Boolean)
                                        .join(" • ")}
                                    </Text>
                                  </BlockStack>
                                </Card>
                              ))
                            )}
                          </BlockStack>
                        </Card>

                        <Card padding="300">
                          <BlockStack gap="300">
                            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                              <Text variant="headingXs" as="h4">Add Product Variant</Text>
                              <Button
                                icon={MagicIcon}
                                loading={autoAddingVariants}
                                onClick={() => handleAutoAddVariants(detailItem)}
                              >
                                Auto-Add Variant with All Details
                              </Button>
                            </InlineStack>

                            {variantSavedNotice && (
                              <Banner tone="info" onDismiss={() => setVariantSavedNotice(null)}>
                                <p>{variantSavedNotice}</p>
                              </Banner>
                            )}

                            <BlockStack gap="150">
                              <Text variant="headingXs" as="h5">Which options make this product different?</Text>
                              <Text variant="bodyXs" tone="subdued">
                                Add options such as size, flavor, color, or pack size. Use only options that genuinely apply to this product.
                              </Text>
                              <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                                <TextField
                                  label="Option 1 — Option name (example: Size)"
                                  value={variantDraft.option1Name}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, option1Name: v }))}
                                  placeholder="e.g. Size"
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Option 1 — Option value (example: 300ml)"
                                  value={variantDraft.option1Value}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, option1Value: v }))}
                                  placeholder="e.g. 300ml"
                                  autoComplete="off"
                                />
                              </InlineGrid>

                              {variantDraft.showOption2 && (
                                <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                                  <TextField
                                    label="Option 2 (Optional) — Option name (example: Flavor)"
                                    value={variantDraft.option2Name}
                                    onChange={(v) => setVariantDraft((p) => ({ ...p, option2Name: v }))}
                                    placeholder="e.g. Flavor"
                                    autoComplete="off"
                                  />
                                  <TextField
                                    label="Option 2 (Optional) — Option value (example: Mango)"
                                    value={variantDraft.option2Value}
                                    onChange={(v) => setVariantDraft((p) => ({ ...p, option2Value: v }))}
                                    placeholder="e.g. Mango"
                                    autoComplete="off"
                                  />
                                </InlineGrid>
                              )}

                              {variantDraft.showOption3 && (
                                <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                                  <TextField
                                    label="Option 3 (Optional) — Option name (example: Pack Size)"
                                    value={variantDraft.option3Name}
                                    onChange={(v) => setVariantDraft((p) => ({ ...p, option3Name: v }))}
                                    placeholder="e.g. Pack Size"
                                    autoComplete="off"
                                  />
                                  <TextField
                                    label="Option 3 (Optional) — Option value (example: Pack of 2)"
                                    value={variantDraft.option3Value}
                                    onChange={(v) => setVariantDraft((p) => ({ ...p, option3Value: v }))}
                                    placeholder="e.g. Pack of 2"
                                    autoComplete="off"
                                  />
                                </InlineGrid>
                              )}

                              <InlineStack gap="200" wrap>
                                {!variantDraft.showOption2 && (
                                  <Button size="slim" icon={PlusIcon} onClick={() => setVariantDraft((p) => ({ ...p, showOption2: true }))}>
                                    Add Option 2
                                  </Button>
                                )}
                                {variantDraft.showOption2 && !variantDraft.showOption3 && (
                                  <Button size="slim" icon={PlusIcon} onClick={() => setVariantDraft((p) => ({ ...p, showOption3: true }))}>
                                    Add Option 3
                                  </Button>
                                )}
                                {variantDraft.showOption2 && (
                                  <Button size="slim" onClick={() => setVariantDraft((p) => ({ ...p, showOption2: false, option2Value: "" }))}>
                                    Remove Option 2
                                  </Button>
                                )}
                                {variantDraft.showOption3 && (
                                  <Button size="slim" onClick={() => setVariantDraft((p) => ({ ...p, showOption3: false, option3Value: "" }))}>
                                    Remove Option 3
                                  </Button>
                                )}
                              </InlineStack>
                            </BlockStack>

                            <Divider />

                            <BlockStack gap="150">
                              <Text variant="headingXs" as="h5">Set the selling price</Text>
                              <Text variant="bodyXs" tone="subdued">
                                Store currency: USD. The selling price must be confirmed before creating the Shopify variant.
                              </Text>
                              <InlineGrid columns={{ xs: 1, sm: 3 }} gap="200">
                                <TextField
                                  label="Selling Price (Required)"
                                  type="number"
                                  prefix="USD"
                                  value={variantDraft.price}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, price: v }))}
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Compare-at Price (Optional)"
                                  type="number"
                                  prefix="USD"
                                  value={variantDraft.compare_at_price}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, compare_at_price: v }))}
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Cost per Item (Optional)"
                                  type="number"
                                  prefix="USD"
                                  value={variantDraft.cost}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, cost: v }))}
                                  autoComplete="off"
                                />
                              </InlineGrid>
                            </BlockStack>

                            <Divider />

                            <BlockStack gap="150">
                              <Text variant="headingXs" as="h5">Inventory and Identification</Text>
                              <InlineGrid columns={{ xs: 1, sm: 2 }} gap="200">
                                <TextField
                                  label="SKU (Optional)"
                                  value={variantDraft.sku}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, sku: v }))}
                                  helpText="Unique stock keeping unit checked across your store."
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Barcode (Optional)"
                                  value={variantDraft.barcode}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, barcode: v }))}
                                  helpText="ISBN, UPC, GTIN, or EAN if applicable."
                                  autoComplete="off"
                                />
                              </InlineGrid>
                              <InlineStack gap="300" blockAlign="center" wrap>
                                <Checkbox
                                  label="Track Inventory (Merchant Controlled)"
                                  checked={Boolean(variantDraft.tracked)}
                                  onChange={(checked) => setVariantDraft((p) => ({ ...p, tracked: checked }))}
                                />
                                <TextField
                                  label="Inventory Quantity (Optional)"
                                  type="number"
                                  value={variantDraft.inventory_quantity}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, inventory_quantity: v }))}
                                  helpText="Available stock count if tracked."
                                  autoComplete="off"
                                />
                              </InlineStack>
                            </BlockStack>

                            <Divider />

                            <BlockStack gap="150">
                              <Text variant="headingXs" as="h5">Shipping Information</Text>
                              <Checkbox
                                label="This is a physical product"
                                checked={Boolean(variantDraft.physical_product)}
                                onChange={(checked) => setVariantDraft((p) => ({ ...p, physical_product: checked }))}
                              />
                              <InlineGrid columns={{ xs: 1, sm: 5 }} gap="200">
                                <TextField
                                  label="Product Weight"
                                  type="number"
                                  value={variantDraft.weight}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, weight: v }))}
                                  autoComplete="off"
                                />
                                <Select
                                  label="Weight Unit"
                                  options={[
                                    { label: "Grams (g)", value: "GRAMS" },
                                    { label: "Kilograms (kg)", value: "KILOGRAMS" },
                                    { label: "Ounces (oz)", value: "OUNCES" },
                                    { label: "Pounds (lb)", value: "POUNDS" },
                                  ]}
                                  value={variantDraft.weight_unit}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, weight_unit: v }))}
                                />
                                <TextField
                                  label="Length (Optional)"
                                  type="number"
                                  value={variantDraft.length}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, length: v }))}
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Width (Optional)"
                                  type="number"
                                  value={variantDraft.width}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, width: v }))}
                                  autoComplete="off"
                                />
                                <TextField
                                  label="Height (Optional)"
                                  type="number"
                                  value={variantDraft.height}
                                  onChange={(v) => setVariantDraft((p) => ({ ...p, height: v }))}
                                  autoComplete="off"
                                />
                              </InlineGrid>
                            </BlockStack>

                            <Divider />

                            <Card padding="200">
                              <BlockStack gap="100">
                                <Text variant="headingXs" as="h5">Review</Text>
                                <Text variant="bodyXs" fontWeight="semibold">
                                  {`Product: ${detailItem.title || detailItem.handle || `Row #${detailItem.row_number}`}`}
                                </Text>
                                <Text variant="bodyXs">
                                  {`Variant Options: ${
                                    [
                                      variantDraft.option1Name && variantDraft.option1Value
                                        ? `${variantDraft.option1Name}: ${variantDraft.option1Value}`
                                        : null,
                                      variantDraft.showOption2 && variantDraft.option2Name && variantDraft.option2Value
                                        ? `${variantDraft.option2Name}: ${variantDraft.option2Value}`
                                        : null,
                                      variantDraft.showOption3 && variantDraft.option3Name && variantDraft.option3Value
                                        ? `${variantDraft.option3Name}: ${variantDraft.option3Value}`
                                        : null,
                                    ]
                                      .filter(Boolean)
                                      .join(" · ") || "Not entered yet"
                                  }`}
                                </Text>
                                <Text variant="bodyXs">
                                  {`Selling Price: ${variantDraft.price ? `USD ${variantDraft.price}` : "Requires merchant confirmation"}`}
                                </Text>
                                <Text variant="bodyXs">
                                  {`SKU: ${variantDraft.sku || "Not provided"} • Barcode: ${variantDraft.barcode || "Not provided"} • Inventory: ${variantDraft.inventory_quantity || "Not provided"} • Weight: ${variantDraft.weight ? `${variantDraft.weight} ${variantDraft.weight_unit}` : "Not provided"}`}
                                </Text>
                              </BlockStack>
                            </Card>

                            <InlineStack gap="200" wrap>
                              <Button
                                variant="primary"
                                icon={PlusIcon}
                                loading={savingVariants}
                                onClick={() => handleAddVariantToRow(detailItem)}
                              >
                                Add Variant
                              </Button>
                              <Button onClick={() => handleSuggestDraftSku(detailItem)}>
                                Suggest SKU
                              </Button>
                              <Button onClick={handleClearVariantForm}>
                                Clear Form
                              </Button>
                            </InlineStack>
                          </BlockStack>
                        </Card>

                        <Card padding="300">
                          <BlockStack gap="250">
                            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                              <Text variant="headingXs" as="h4">After — Proposed Variants</Text>
                              <InlineStack gap="150" wrap>
                                {propVars.length > 0 && (
                                  <Button size="slim" onClick={() => handleSelectAllVariants(detailItem)}>
                                    Select All
                                  </Button>
                                )}
                                {hasUnsavedVarEdits && (
                                  <Button
                                    size="slim"
                                    variant="primary"
                                    loading={savingVariants}
                                    onClick={() => handleSaveVariantEdits(detailItem)}
                                  >
                                    Save Edits
                                  </Button>
                                )}
                                <Button
                                  variant="primary"
                                  tone="success"
                                  size="slim"
                                  loading={savingVariants}
                                  disabled={chosenVarIds.length === 0}
                                  onClick={() => handleDecideVariants(detailItem.row_id, chosenVarIds, "approve")}
                                >
                                  Approve Selected Variants
                                </Button>
                                <Button
                                  tone="critical"
                                  size="slim"
                                  loading={savingVariants}
                                  disabled={chosenVarIds.length === 0}
                                  onClick={() => handleDecideVariants(detailItem.row_id, chosenVarIds, "reject")}
                                >
                                  Reject Selected
                                </Button>
                                {detailItem.product_id &&
                                  propVars.some(
                                    (v) =>
                                      v.approval_status === "approved" &&
                                      !["created", "verified", "verification_pending"].includes(v.shopify_status)
                                  ) && (
                                    <Button
                                      variant="primary"
                                      size="slim"
                                      loading={creatingVariants}
                                      onClick={() => handleCreateApprovedVariants([detailItem.row_id])}
                                    >
                                      Create Approved Variants in Shopify
                                    </Button>
                                  )}
                              </InlineStack>
                            </InlineStack>

                            {propVars.length === 0 ? (
                              <Banner tone="info">
                                <p>
                                  No proposed variants yet. Add variants manually or use Auto-Add Variant with All Details to prepare suggestions from verified product information.
                                </p>
                              </Banner>
                            ) : (
                              <IndexTable
                                resourceName={{ singular: "proposed variant", plural: "proposed variants" }}
                                itemCount={propVars.length}
                                selectable={false}
                                headings={[
                                  { title: "Select" },
                                  { title: "Variant" },
                                  { title: "Option Values" },
                                  { title: "Price" },
                                  { title: "SKU" },
                                  { title: "Inventory" },
                                  { title: "Status" },
                                  { title: "Actions" },
                                ]}
                              >
                                {propVars.map((pv, pIdx) => {
                                  const locked = ["created", "verified", "verification_pending"].includes(pv.shopify_status);
                                  const ed = rowVarEdits[pv.variant_id] || {};
                                  const priceVal = ed.price !== undefined ? ed.price : (pv.price ?? "");
                                  const skuVal = ed.sku !== undefined ? ed.sku : (pv.sku ?? "");
                                  const invVal =
                                    ed.inventory_quantity !== undefined
                                      ? ed.inventory_quantity
                                      : (pv.inventory_quantity ?? "");
                                  const setVarEdit = (field, val) =>
                                    setVariantEdits((prev) => ({
                                      ...prev,
                                      [detailItem.row_id]: {
                                        ...(prev[detailItem.row_id] || {}),
                                        [pv.variant_id]: {
                                          ...((prev[detailItem.row_id] || {})[pv.variant_id] || {}),
                                          [field]: val,
                                        },
                                      },
                                    }));

                                  return (
                                    <IndexTable.Row id={pv.variant_id} key={pv.variant_id} position={pIdx}>
                                      <IndexTable.Cell>
                                        {!locked ? (
                                          <Checkbox
                                            label=""
                                            labelHidden
                                            checked={Boolean(rowSelVarMap[pv.variant_id])}
                                            onChange={(checked) =>
                                              setSelectedVariantIds((prev) => ({
                                                ...prev,
                                                [detailItem.row_id]: {
                                                  ...(prev[detailItem.row_id] || {}),
                                                  [pv.variant_id]: checked,
                                                },
                                              }))
                                            }
                                          />
                                        ) : (
                                          <Text variant="bodyXs" tone="subdued">—</Text>
                                        )}
                                      </IndexTable.Cell>
                                      <IndexTable.Cell>
                                        <BlockStack gap="050">
                                          <Text variant="bodySm" fontWeight="semibold">{pv.title}</Text>
                                          {!priceVal && <Badge tone="attention">Price required</Badge>}
                                          {pv.error && <Text variant="bodyXs" tone="critical">{pv.error}</Text>}
                                        </BlockStack>
                                      </IndexTable.Cell>
                                      <IndexTable.Cell>
                                        <Text variant="bodyXs">
                                          {(pv.optionValues || []).map((o) => `${o.optionName}: ${o.name}`).join(" · ") || pv.title}
                                        </Text>
                                      </IndexTable.Cell>
                                      <IndexTable.Cell>
                                        <TextField
                                          label="Price"
                                          labelHidden
                                          type="number"
                                          disabled={locked}
                                          value={String(priceVal)}
                                          onChange={(v) => setVarEdit("price", v)}
                                          placeholder="Required"
                                          autoComplete="off"
                                        />
                                      </IndexTable.Cell>
                                      <IndexTable.Cell>
                                        <TextField
                                          label="SKU"
                                          labelHidden
                                          disabled={locked}
                                          value={String(skuVal)}
                                          onChange={(v) => setVarEdit("sku", v)}
                                          autoComplete="off"
                                        />
                                      </IndexTable.Cell>
                                      <IndexTable.Cell>
                                        <TextField
                                          label="Inventory"
                                          labelHidden
                                          type="number"
                                          disabled={locked}
                                          value={String(invVal)}
                                          onChange={(v) => setVarEdit("inventory_quantity", v)}
                                          autoComplete="off"
                                        />
                                      </IndexTable.Cell>
                                      <IndexTable.Cell>
                                        <BlockStack gap="050">
                                          <Badge tone={statusTone(pv.approval_status)}>
                                            {humanStatusLabel(pv.approval_status)}
                                          </Badge>
                                          {pv.shopify_status && pv.shopify_status !== "pending" && (
                                            <Badge tone={statusTone(pv.shopify_status)}>
                                              {humanStatusLabel(pv.shopify_status)}
                                            </Badge>
                                          )}
                                        </BlockStack>
                                      </IndexTable.Cell>
                                      <IndexTable.Cell>
                                        {!locked && pv.approval_status !== "approved" ? (
                                          <Button
                                            size="micro"
                                            tone="critical"
                                            icon={DeleteIcon}
                                            onClick={() => handleRemoveVariant(detailItem, pv.variant_id)}
                                          >
                                            Remove
                                          </Button>
                                        ) : (
                                          <Text variant="bodyXs" tone="subdued">—</Text>
                                        )}
                                      </IndexTable.Cell>
                                    </IndexTable.Row>
                                  );
                                })}
                              </IndexTable>
                            )}
                          </BlockStack>
                        </Card>
                      </BlockStack>
                    )}
                  </Box>
                </Tabs>
              </BlockStack>
            </Modal.Section>
          );
        })()}
      </Modal>
    </BlockStack>
  );
}
