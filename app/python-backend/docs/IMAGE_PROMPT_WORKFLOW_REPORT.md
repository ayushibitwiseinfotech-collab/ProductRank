# Shopify AI Image Improvement: Transition to Prompt-Only Workflow Report

## 1. Existing Image-Generation Code Discovered
During the initial investigation, the following image-generation and static suggestion execution paths were identified:
- **`app/services/image_generator_service.py`**: Contained `ImageService.generate_product_image` and `_generate_with_gemini` which attempted to invoke Gemini/Imagen `generate_images` model calls and save generated image bytes locally to `static/generated_images/{filename}`.
- **`app/agent/image_service.py`**: Contained `BOTANICAL_AND_PRODUCT_IMAGE_LIBRARY` with 18 static Unsplash stock photography image URLs and `_match_curated_image()` which matched products like Red Rose, ZZ Plant, Aloe Vera, and Areca Palm to hardcoded sample image URLs.
- **`app/agent/workflows/image_workflow.py`**: Contained proposal creation logic proposing mutations to `proposed_updates["media"]` with generated or fallback URLs, prompting merchant approval to upload to Shopify.
- **`frontend/src/components/agent/ImageProposalCard.jsx`**: Rendered fake "AFTER: Generated Studio Image" previews, fake generation placeholders, and "Approve & Upload to Shopify" mutation action buttons.

---

## 2. Static / Sample Images Discovered and Removed
- **`BOTANICAL_AND_PRODUCT_IMAGE_LIBRARY`**: Emptied completely in `app/agent/image_service.py`. No Unsplash stock images, demo URLs, or hardcoded botanical catalogues are used.
- **`_match_curated_image`**: Removed.
- **Static preview placeholders**: Removed from frontend component `ImageProposalCard.jsx`.

---

## 3. Image-Generation API Calls Removed or Disabled
- **`ImageService.generate_product_image`**: Automatic generation execution path removed. Raises an explicit `ImageGenerationError` if called, preventing any automatic image generation attempts.
- **`_generate_with_gemini`**: Completely removed.
- **Automatic Image Upload Execution**: `proposed_updates` in image proposals is strictly set to `{}` (empty). No Shopify `create_product_media` mutation is ever invoked in this workflow.

---

## 4. Confirmation of Existing AI Text-Generation Credentials
- Existing `GEMINI_API_KEY` and multi-provider failover configurations (Groq, Ollama, Grok) remain **100% untouched and preserved**.
- The AI text-generation provider (`app.agent.gemini_client.generate_gemini_text` powered by `ProviderManager`) is used directly to craft high-converting, professional e-commerce image generation prompts.

---

## 5. New AI Prompt-Generation Workflow
When a merchant queries e.g.:
`Improve image for black rose`
or clicks **"Generate Another Prompt"**:

1. **Intent Recognition**: Recognized as `improvement_type: "image"` and `target_fields: ["media"]` in `app/agent/intent_router.py`.
2. **Product Resolution**: Live Shopify product data is dynamically resolved (no hardcoded names or mock products).
3. **Media & Readiness Inspection**: Live Shopify media nodes are inspected (`is_missing` if 0 images, or `is_weak` if existing image lacks resolution/alt text).
4. **Dynamic AI Prompt Generation**:
   - `generate_ai_image_prompt()` in `app/services/image_prompt_builder.py` constructs a professional art-director request using verified Shopify product attributes: title, verified description, product type, category, vendor, tags, and image status.
   - It enforces professional studio requirements: centered composition, uncropped framing, softbox lighting, clean seamless neutral background, and realistic botanical details (if plant) without fictional cultivars.
   - It enforces strict negative constraints: no text, typography, watermarks, logos, decorative borders, clutter, or invented accessories.
   - Calls `generate_gemini_text()` from the existing AI text provider.
5. **Read-Only Proposal Delivery**:
   - Persists a prompt proposal with `proposed_updates: {}`, `status: "prompt_generated"`, `prompt_status: "Prompt Generated"`, and `is_read_only: True`.
   - The frontend renders the real Shopify image (or clear `Missing Product Image` banner) and the complete generated prompt with instant copy controls.

---

## 6. Backend Files Changed
- [app/services/image_prompt_builder.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/services/image_prompt_builder.py): Added `generate_ai_image_prompt` using the text AI provider and deterministic fact-based fallback with negative constraints.
- [app/services/image_generator_service.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/services/image_generator_service.py): Removed automatic generation API calls and local file writes; kept vision and heuristic analysis of live Shopify images.
- [app/agent/image_service.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/image_service.py): Emptied static botanical catalog; updated `prepare_product_image_proposal` to return prompt-only guidance.
- [app/agent/workflows/image_workflow.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/workflows/image_workflow.py): Converted `create_dedicated_image_proposal` to a strictly read-only prompt generation proposal (`proposed_updates = {}`).
- [app/agent/workflows/task_execution.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/workflows/task_execution.py): Handled image prompt proposals with `task_status = "completed"` and guidance to copy prompt for external generation.
- [app/agent/intent_router.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/intent_router.py): Expanded image intent detection to recognize `"Generate another prompt for ..."`, `"image prompt"`, and variations.
- [app/agent/recommender.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/recommender.py): Supported read-only image prompt returns without raising `ValueError`.
- [app/agent/confirmation.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/confirmation.py): Refined zero-proposals reviewed text formatting.

---

## 7. Frontend Files Changed
- [frontend/src/components/agent/ImageProposalCard.jsx](file:///c:/mira_new/shopify-commerce-readiness-agent/frontend/src/components/agent/ImageProposalCard.jsx):
  - **BEFORE section**: Displays the real Shopify catalog image if present; displays a clear `Missing Product Image` banner if 0 images. Never displays static or sample images.
  - **AI IMAGE PROMPT section**: Displays product name, ID, status, and full AI-generated prompt in a readable container.
  - **Action 1: Copy Image Prompt**: Copies prompt to clipboard with temporary feedback ("✓ Prompt Copied to Clipboard!").
  - **Action 2: Generate Another Prompt**: Sends message to request an alternative prompt without invoking an image generation API.
  - **Action 3: View Product in Shopify**: Opens the product in Shopify Admin.
  - **Removed**: Fake AFTER studio image preview, generated image placeholders, "Approve & Upload to Shopify" buttons, and fake generation states.

---

## 8. Focused Test Results
All 66 automated tests pass across the entire test suite:
- `tests/test_image_improvement_workflow.py`: 11 passed (covers all 12 task requirements).
- `tests/test_phase2_6_bugs.py`: 8 passed.
- `tests/test_stability_and_bulk_fixes.py`: 8 passed.
- `tests/test_phase3_individual_improvements.py`: 9 passed.
- `tests/test_bulk_description_workflow.py`: 5 passed.
- `tests/test_intent_variations.py`: 1 passed.
- `tests/test_filtering_and_counts.py`: 3 passed.
- `tests/test_22_image_intent_and_media_workflow.py`: 21 passed.
- **Frontend Vite build**: Passed (`✓ built in 816ms`).

---

## 9. Confirmation: No Shopify Product Data Modified
This workflow is strictly **read-only**:
- `proposed_updates` is `{}`.
- No GraphQL product update or media upload mutations (`productCreateMedia`, `update_product_fields`) are executed.
- Titles, descriptions, SEO metadata, tags, product types, categories, prices, inventory, barcodes, and existing Shopify media are never altered.

---

## 10. Startup and Test Commands

### Backend
```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Frontend
```powershell
cd frontend
npm run dev
```

### Run Automated Tests
```powershell
.venv\Scripts\python.exe -m pytest tests/test_image_improvement_workflow.py tests/test_phase2_6_bugs.py tests/test_stability_and_bulk_fixes.py tests/test_phase3_individual_improvements.py tests/test_bulk_description_workflow.py tests/test_intent_variations.py tests/test_filtering_and_counts.py tests/test_22_image_intent_and_media_workflow.py -v
```
