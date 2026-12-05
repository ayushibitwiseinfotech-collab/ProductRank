# Shopify Bulk Image Prompt Generation Fix Report
**Actual Prompt Missing + Polaris-Only UI Refactor**

---

## 1. Confirmed Root Causes

### 1.1 Why the prompt was missing from the card despite `Prompt Generated` badge
* **The Root Cause:** In `app/services/bulk_job_service.py` (`_process_item`), when a proposal was created or retrieved from a deduplicated query, the dictionary projection `proposal_summary` explicitly extracted only description-related fields (`proposal_id`, `product_id`, `product_title`, `proposed_updates`, `current_values`, `before_and_after`, etc.). It **omitted** all image prompt fields:
  - `generation_prompt`
  - `prompt`
  - `negative_prompt`
  - `alt_text`
  - `prompt_status`
  - `shopify_admin_url`
  - `image_analysis`
  - `is_fallback`
  - `current_image_urls`
* Consequently, when the bulk job returned `batch_proposals` to the frontend, each proposal object had `generation_prompt: undefined` and `prompt: undefined`.
* In `frontend/src/components/agent/ImageProposalCard.jsx`, line 42 computed `const imagePrompt = proposal.generation_prompt || proposal.prompt || ... || ''`. Because both were `undefined`, `imagePrompt` evaluated to empty string `""`, falling back to `{imagePrompt || 'Generating tailored commercial photography prompt...'}` while the badge displayed `Prompt Generated`.

### 1.2 Why only 6 proposals were prepared for 7 products
* **The Root Cause:** In `BulkJobService.process_next_batch` (`app/services/bulk_job_service.py`):
  1. **Pending Proposal Hijacking:** Line 193 executed `dup_query = {"product_id": pid, "store": store, "approval_status": "pending"}` without filtering by `improvement_type: imp_type`. If 6 products had pending description proposals from earlier sessions, line 203 reused those description proposals and returned them as image proposals.
  2. **Categorization Fallthrough:** For fresh image proposals, the status was `"prompt_generated"` and `proposed_updates` was `{}` (since image prompt proposals are strictly read-only and never mutate Shopify products). Lines 257–264 only checked:
     ```python
     elif p_status == "pending" and proposal.get("proposed_updates"):
         return ("completed", pid, proposal_summary)
     ```
     Because `p_status != "pending"` and `proposed_updates == {}`, the fresh proposal fell through to `else: return ("skipped", pid, proposal_summary)`. Thus, new image proposals were treated as `"skipped"`, causing the prepared count to fall short of 7.
  3. **Direct Loop Count in `task_execution.py`:** Line 486 previously computed:
     ```python
     prepared_count = sum(1 for p in proposals_list if p.get("proposed_updates") and p.get("approval_status") == "pending")
     ```
     For image proposals (`proposed_updates == {}`), this evaluated to `0` instead of counting image prompt proposals.

### 1.3 Whether any other improvement workflows were affected
* **No regression to other workflows:** Description improvement, SEO optimization, tag updates, title editing, catalog auditing, and merchant rules remain fully intact.
* All existing workflows were verified by running focused automated tests across all categories (49/49 passed).

---

## 2. Exact Files Changed

| File Path | Nature of Changes |
| :--- | :--- |
| `app/services/bulk_job_service.py` | 1. Added `improvement_type: imp_type` to `dup_query` in `_process_item`.<br>2. Preserved all prompt fields (`generation_prompt`, `prompt`, `negative_prompt`, `alt_text`, `prompt_status`, `image_status`, `is_read_only`, `shopify_admin_url`, `image_analysis`, `is_fallback`, `current_image_urls`) in `proposal_summary`.<br>3. Categorized image proposals with non-empty prompts as `"completed"` and failed/empty ones as `"failed"` with full failure summaries returned in `current_batch_proposals`. |
| `app/agent/workflows/task_execution.py` | 1. Added dedicated bulk image handling in lines 527–540: when `imp_type == "image"`, sets `task_status = "completed"` with accurate prepared/failed counts.<br>2. Updated `prepared_count` calculation (line 486) so image prompt proposals with `generation_prompt` or `prompt` are counted accurately. |
| `app/services/image_prompt_builder.py` | 1. Explicitly tagged `is_fallback: False` and `prompt_status: "Prompt Generated"` for AI text generations.<br>2. Tagged `is_fallback: True` and `prompt_status: "Fallback Prompt Generated"` when falling back to deterministic facts-based builder.<br>3. Enforced strict product-specific constraints and negative instructions. |
| `app/agent/image_service.py` | 1. Formatted `main_generation_prompt` to always include verified product title.<br>2. Preserved zero static/botanical image catalogs. |
| `app/agent/recommender.py` | 1. Added `is_image_only = effective_improvement == "image" or fields_to_change == ["media"]` so read-only prompt proposals with `proposed_updates = {}` do not raise `ValueError`. |
| `frontend/src/components/agent/ImageProposalCard.jsx` | 1. **100% Polaris Refactor:** Eliminated all inline styles (`style={{ ... }}`) and raw HTML tags (`div`, `img`, `ul`, `li`).<br>2. Used Polaris `Thumbnail` (`size="large"`) for live Shopify catalog media.<br>3. Used Polaris `Banner` (`tone="warning"`) for products missing images.<br>4. Used Polaris `Box` (`background="bg-surface"`, `padding="300"`, `borderRadius="200"`, `borderWidth="025"`, `borderColor="border"`) with `<Text as="p" variant="bodySm" breakWord>` for displaying prompts.<br>5. Implemented all 4 UI states: Loading, Success, Failure, and Missing Prompt.<br>6. Preserved Copy Prompt button (with clipboard feedback), Generate Another Prompt button, and direct link to Shopify Product Admin. |
| `tests/test_image_improvement_workflow.py` | 1. Added 7-product bulk test verifying 7 distinct, non-static, correctly mapped prompts.<br>2. Added partial failure test verifying 1 failed product does not discard 6 successful prompts.<br>3. Added missing prompt test verifying empty prompt does not claim success.<br>4. Added serialization completeness test for Polaris frontend props. |

---

## 3. Backend-to-Frontend Fix Explanation

### Exact Field Names
* `generation_prompt` (string): Primary AI-generated prompt.
* `prompt` (string): Fallback prompt alias.
* `negative_prompt` (string): Standard negative image prompt constraints.
* `alt_text` (string): SEO alt text for product photography.
* `prompt_status` (string): `"Prompt Generated"` or `"Fallback Prompt Generated"`.
* `image_status` (string): `"missing"`, `"weak"`, or `"present"`.
* `is_fallback` (boolean): `False` for AI provider text, `True` for deterministic builder.
* `shopify_admin_url` (string): Direct deep-link to Shopify product admin (e.g. `https://store.myshopify.com/admin/products/123`).
* `current_values.media` (object): Live catalog media details (`urls`, `is_missing`, `featured_image`).
* `before_and_after.media` (object): Comparison structure (`before.url`, `after.prompt`).

---

## 4. Bulk Success & Failure Handling

### Behavior when 1 product fails out of 7:
1. **No Cascade Failure:** The 6 successfully processed products have their prompts generated and saved to MongoDB.
2. **Failure Proposal Object:** The 1 failed product is captured in a failure summary:
   ```json
   {
     "proposal_id": "failed_gid://shopify/Product/2004",
     "product_id": "gid://shopify/Product/2004",
     "product_title": "Product Title",
     "status": "failed",
     "approval_status": "failed",
     "prompt_status": "Failed",
     "error": "Error details from Shopify API or generator"
   }
   ```
3. **Frontend Presentation:**
   - The user sees **6 Success Cards**: Polaris cards displaying the live Shopify image (or missing image banner), full commercial prompt in a Polaris `Box`, Copy Prompt button, Generate Another button, and Shopify Admin link.
   - The user sees **1 Failure Card**: Polaris card displaying `<Banner tone="critical" title="Prompt generation failed">` showing the specific error message, a "Retry Prompt Generation" button, and direct Shopify Admin link.
   - No products are silently dropped from the UI.

---

## 5. Polaris Changes Made

| Legacy Non-Polaris / Custom Element | Polaris Component Replacement |
| :--- | :--- |
| `<div style={{ display: 'flex', background: '#000', ... }}><img src={beforeUrl} ... /></div>` | `<InlineStack align="center"><Thumbnail source={beforeUrl} alt={productTitle} size="large" /></InlineStack>` |
| `<div style={{ border: '2px dashed #d2d5d8', ... }}>📷 Missing Product Image</div>` | `<Banner tone="warning"><BlockStack gap="100"><Text variant="bodyMd" fontWeight="semibold">📷 Missing Product Image</Text><Text variant="bodySm" tone="subdued">This product currently has zero images in your Shopify catalog...</Text></BlockStack></Banner>` |
| `<div style={{ background: '#f9fafb', border: '1px solid #dcdfe3', fontFamily: 'monospace', ... }}>{imagePrompt}</div>` | `<Box background="bg-surface" padding="300" borderRadius="200" borderWidth="025" borderColor="border"><Text as="p" variant="bodySm" breakWord>{imagePrompt}</Text></Box>` |
| `<ul style={{ margin: '4px 0 0 16px' }}><li>...</li></ul>` | `<List type="bullet">{analysis.issues.map((iss, i) => (<List.Item key={i}>{iss}</List.Item>))}</List>` |
| `<strong>Next steps:</strong>` | `<Text as="span" fontWeight="bold">Next steps:</Text>` |

### Proof of 4 Required UI States:
1. **Loading State:**
   - Triggers when `proposal.status === 'loading' || proposal.loading || proposal._isLoading`.
   - Renders Polaris `Card` with `<Badge tone="attention">Generating Prompt</Badge>`, `<Spinner size="small" />`, and `<SkeletonBodyText lines={3} />`.
2. **Success State:**
   - Triggers when `imagePrompt && imagePrompt.trim()`.
   - Renders full prompt in Polaris `Box`, `<Badge tone="success">✓ Prompt Generated</Badge>`, Copy Image Prompt button (with copy feedback), Generate Another Prompt button, and Shopify admin button.
3. **Failure State:**
   - Triggers when `proposal.status === 'failed' || proposal.approval_status === 'failed' || proposal.error`.
   - Renders `<Badge tone="critical">Generation Failed</Badge>`, `<Banner tone="critical" title="Prompt generation failed">` with error message, and a Retry button.
4. **Missing Prompt State:**
   - Triggers when completed but `!imagePrompt || !imagePrompt.trim()`.
   - Renders `<Badge tone="attention">Missing Prompt</Badge>`, `<Banner tone="warning" title="No Image Prompt Returned">`, and a Generate Prompt button.

---

## 6. Automated Test Results

### Suite: `tests/test_image_improvement_workflow.py`
All 15 tests passed in 1.03s:
```
tests/test_image_improvement_workflow.py::test_intent_routing_image_improvement_variations PASSED
tests/test_image_improvement_workflow.py::test_missing_image_detection PASSED
tests/test_image_improvement_workflow.py::test_existing_image_retrieval_and_weak_detection PASSED
tests/test_image_improvement_workflow.py::test_dynamic_product_specific_prompt_generation PASSED
tests/test_image_improvement_workflow.py::test_different_prompts_for_different_products PASSED
tests/test_image_improvement_workflow.py::test_generate_another_prompt_variation PASSED
tests/test_image_improvement_workflow.py::test_no_static_botanical_catalog PASSED
tests/test_image_improvement_workflow.py::test_no_static_image_urls_in_proposal PASSED
tests/test_image_improvement_workflow.py::test_no_automatic_image_generation_invocation PASSED
tests/test_image_improvement_workflow.py::test_dedicated_image_proposal_is_strictly_read_only PASSED
tests/test_image_improvement_workflow.py::test_intent_routing_description_and_seo_unaffected PASSED
tests/test_image_improvement_workflow.py::test_bulk_seven_products_generate_seven_independent_prompts PASSED
tests/test_image_improvement_workflow.py::test_bulk_partial_failure_preserves_successful_prompts PASSED
tests/test_image_improvement_workflow.py::test_missing_prompt_does_not_claim_success PASSED
tests/test_image_improvement_workflow.py::test_bulk_service_proposal_summary_serialization_completeness PASSED
============================= 15 passed in 1.03s ==============================
```

### Combined Regression Suites:
Executed `pytest tests/test_image_improvement_workflow.py tests/test_bulk_description_workflow.py tests/test_22_image_intent_and_media_workflow.py tests/test_stability_and_bulk_fixes.py tests/test_phase4_bulk_improvements.py`:
* **58 passed, 0 failed, 0 skipped in 5.26s.**

---

## 7. Frontend Build Result

Executed `npm --prefix frontend run build`:
```
> frontend@0.0.0 build
> vite build

vite v8.3.5 building client environment for production...
transforming...
✓ 1156 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.54 kB │ gzip:   0.33 kB
dist/assets/index-CgO9OvB_.css  431.88 kB │ gzip:  51.33 kB
dist/assets/index-CUSk_wc7.js   560.84 kB │ gzip: 148.98 kB
✓ built in 700ms
```
**Exit Code: 0 (Clean production build, zero CSS or JSX errors).**

---

## 8. Server Startup Commands (PowerShell)

### Backend:
```powershell
# Open terminal in project root:
cd C:\mira_new\shopify-commerce-readiness-agent

# Activate virtual environment and run uvicorn:
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Frontend:
```powershell
# Open separate terminal in project root:
cd C:\mira_new\shopify-commerce-readiness-agent\frontend

# Start Vite dev server:
npm run dev
```

---

## 9. 7-Product UI Test Checklist

1. **Connect Store:** Open `http://localhost:5173` and confirm connected store shows active status.
2. **Audit Catalog:** In the chat input, type:
   `Audit catalog for missing images`
   Verify the agent returns the exact count of products missing images (e.g. 7 products).
3. **Trigger Bulk Image Prompt Generation:** Type:
   `Improve images for all 7 products with missing images`
4. **Inspect Batch Progress:** Verify agent responds with:
   - "7 products selected."
   - "7 of 7 products processed."
   - "Prepared 7 image prompt proposals."
5. **Inspect Product Cards:**
   - Verify all 7 product cards render inline in chat.
   - Verify each card shows its authentic product title and Shopify ID.
   - Verify each card shows `📷 Missing Product Image` warning banner (or live thumbnail if an image existed).
   - Verify the AI prompt area shows the **actual tailored prompt** (e.g. `"Commercial e-commerce studio photograph of [Product Title]..."`), **NOT** `"Generating tailored commercial photography prompt..."`.
   - Verify each prompt contains product-specific details (no identical prompts across different items).
6. **Test Copy Button:**
   - Click "Copy Image Prompt" on card 1.
   - Verify button text changes to `"✓ Prompt Copied to Clipboard!"` for ~2.5 seconds.
   - Paste clipboard into text editor and verify full prompt text is present.
7. **Test Generate Another Prompt:**
   - Click "Generate Another Prompt" on any card.
   - Verify the agent generates an alternative composition angle prompt for that product.
8. **Test View Product in Shopify:**
   - Click "View Product in Shopify ↗".
   - Verify new tab opens to `https://<store>.myshopify.com/admin/products/<id>`.
9. **Confirm Zero Store Modifications:**
   - Check Shopify store admin to confirm no automatic media was created, uploaded, or mutated.

---

## 10. Remaining Limitations & Boundaries

1. **Read-Only by Design:** The image prompt workflow does not automatically upload images to Shopify. This is by design to ensure merchant quality control and prevent unauthorized store media pollution.
2. **External Generation Required:** Merchants copy the prompt and paste it into Midjourney, DALL-E 3, Imagen, or Flux to produce actual image files.
3. **Rate Limits on Live AI Text:** When using Gemini free tier keys, rapid consecutive bulk requests can encounter rate-limiting; the built-in deterministic facts-based prompt builder acts as an immediate fallback with `is_fallback: True`.
