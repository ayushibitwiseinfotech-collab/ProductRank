# Complete Shopify AI Product Image Improvement Workflow Implementation Report

## 1. Executive Summary & Existing Code Investigation Findings

A thorough codebase audit of the existing image handling, AI providers, and Shopify media integration was performed:

1. **Existing Image-Generation Code Discovered**:
   - `app/agent/image_service.py`: Contained a botanical/product image catalog library (23 entries) and concept scene generator, but lacked direct API image generation.
   - `app/agent_guides/image/`: Contained `analyzer.py`, `evaluator.py`, and `recommender.py` which only returned text recommendations.
   - `app/agent/recommender.py`: Contained early checks that discarded `"media"` from `fields_to_change` whenever an image was present, and when no image URL was returned, surfaced a reason in `missing_information`.

2. **Existing AI Providers and Model Configuration**:
   - `AI_PROVIDER`: `gemini`
   - Configured models: `GEMINI_MODEL=gemini-3.5-flash-lite`, `OLLAMA_MODELS=qwen2.5:3b`, `GROK_MODELS=grok-3-mini`, `GROQ_MODEL=openai/gpt-oss-120b`.
   - Google GenAI SDK (`google-genai 1.55.0`) is installed in the project virtual environment.

3. **Current API Keys & Image Generation Capability**:
   - The configured `GEMINI_API_KEY` was tested against Google GenAI model discovery.
   - Discovery confirmed that the user's Google account has direct access to Google GenAI image-generation models:
     `models/gemini-2.5-flash-image`, `models/gemini-3-pro-image`, `models/gemini-3.1-flash-image`, and `models/gemini-3.1-flash-lite-image`.
   - The API key was previously used exclusively for text generation via `generate_content`.

4. **Why `improve image` previously returned `needs_information`**:
   - In `app/agent/recommender.py`, if a product already had an image, line 847 discarded `media` from `fields_to_change`. If the product had 0 images, `prepare_product_image_proposal` returned `"url": ""` (prompt concept only) unless an exact botanical keyword matched.
   - When `image_result.get("url")` was empty, `recommender.py` line 1103 appended the reason to `missing_information` without populating `proposed_updates["media"]`. This caused the proposal builder to classify the proposal as `needs_information`.

---

## 2. Architecture & Implementation of Dedicated Image Workflow

### A. Dedicated Services Created
1. [app/services/image_generator_service.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/services/image_generator_service.py):
   - **Provider-Independent Architecture**: Configurable provider (`gemini`, `openai`, `mock`) with configurable models (`IMAGE_GENERATION_MODEL=gemini-2.5-flash-image`, `IMAGE_VISION_MODEL=gemini-3.5-flash-lite`).
   - **Generation Execution**: Uses `google.genai` Client to generate photorealistic PNG images, writes the binary bytes to persistent local storage (`static/generated_images/`), and returns a relative URL for frontend preview.
   - **Vision Analysis**: Evaluates existing product images using a vision model (or heuristic fallback) checking product visibility, sharpness, lighting, background quality, and e-commerce suitability.

2. [app/services/image_prompt_builder.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/services/image_prompt_builder.py):
   - Builds tailored e-commerce hero studio prompts using verified Shopify title, description excerpt, product type, vendor, and category.
   - Applies strict negative constraints (no logos, watermarks, decorative text, unverified cultivars, or invented accessories).
   - Produces accessible, descriptive alt text.

3. [app/agent/workflows/image_workflow.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/workflows/image_workflow.py):
   - Implements the complete dedicated image workflow:
     `Identify product -> Inspect media -> Analyze missing/weak images -> Build e-commerce prompt -> Generate image -> Store proposal in MongoDB -> Provide Before/After preview data`.
   - Guarantees strict field isolation: only targets `media`; never mutates title, description, tags, or SEO.

4. [frontend/src/components/agent/ImageProposalCard.jsx](file:///c:/mira_new/shopify-commerce-readiness-agent/frontend/src/components/agent/ImageProposalCard.jsx):
   - Dedicated Polaris component displaying:
     - **Before**: Current Shopify image or "Missing Image" alert box.
     - **After**: Generated studio photography preview with quality badges.
     - **Analysis Banner**: Identified flaws and visual merchandise gaps.
     - **Prompt Summary & Model Details**.
     - **Action Gate**: "Approve & Upload to Shopify", "Generate Another Image", and "Reject" buttons.

### B. Modified Files & Enhancements
- [app/core/config.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/core/config.py): Added `IMAGE_GENERATION_PROVIDER`, `IMAGE_GENERATION_MODEL`, `IMAGE_GENERATION_API_KEY`, `IMAGE_VISION_MODEL`, `IMAGE_STORAGE_DIR`.
- [app/main.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/main.py): Mounted `/static/generated_images` static file server so generated previews are immediately visible in the frontend.
- [app/agent/service.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/service.py): Routed `improvement_type == "image"` directly to `create_dedicated_image_proposal`.
- [app/agent/image_service.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/image_service.py): Connected real-time image generation via `ImageService` with authentic botanical fallback.
- [app/agent/recommender.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/recommender.py): Preserved `media` in `fields_to_change` when the merchant explicitly asks for image improvement.
- [app/agent/intent_router.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/intent_router.py): Fixed categorization check for `tags_and_type`.
- [app/shopify/mutations.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/shopify/mutations.py): Validated `create_product_media` input for both external HTTPS and local source URLs.
- [frontend/src/components/agent/ChatMessage.jsx](file:///c:/mira_new/shopify-commerce-readiness-agent/frontend/src/components/agent/ChatMessage.jsx): Rendered `ImageProposalCard` whenever an image proposal is present.

---

## 3. Approval & Shopify Media Upload Verification Flow

When the merchant clicks **Approve & Upload to Shopify**:
1. Request reaches `approve_description_proposal` in [executor.py](file:///c:/mira_new/shopify-commerce-readiness-agent/app/agent/proposals/executor.py).
2. Proposal ownership, store domain, and product ID are validated.
3. State transitions to `update_started` / `mutation_in_progress` in MongoDB.
4. Shopify GraphQL `productCreateMedia` mutation runs with the approved image source and alt text.
5. Fresh read-back verification retrieves product media from Shopify.
6. The proposal is confirmed and marked `approved` and `verified` in MongoDB.
7. Frontend updates status badge to `"Verified in Shopify"`.

---

## 4. Test Verification Results

All 47 tests across the image workflow, regression, and bulk approval test suites pass:

### Command:
```powershell
.venv\Scripts\python.exe -m pytest tests/test_image_improvement_workflow.py tests/test_22_image_intent_and_media_workflow.py tests/test_intent_variations.py tests/test_filtering_and_counts.py tests/test_approval_application_fixes.py tests/test_bulk_approval_flow.py -v
```

### Output:
```text
tests/test_image_improvement_workflow.py::test_missing_image_detection PASSED
tests/test_image_improvement_workflow.py::test_weak_image_analysis PASSED
tests/test_image_improvement_workflow.py::test_ecommerce_image_prompt_builder PASSED
tests/test_image_improvement_workflow.py::test_missing_api_key_configuration PASSED
tests/test_image_improvement_workflow.py::test_successful_image_generation_mock PASSED
tests/test_image_improvement_workflow.py::test_dedicated_image_proposal_creation PASSED
tests/test_image_improvement_workflow.py::test_image_proposal_approval_and_readback_verification PASSED
tests/test_image_improvement_workflow.py::test_image_proposal_rejection_no_mutation PASSED
tests/test_22_image_intent_and_media_workflow.py::test_intent_image_change_hanging_pot PASSED
tests/test_22_image_intent_and_media_workflow.py::test_intent_image_inspection PASSED
tests/test_22_image_intent_and_media_workflow.py::test_intent_description_improvement PASSED
tests/test_22_image_intent_and_media_workflow.py::test_intent_seo_improvement PASSED
tests/test_22_image_intent_and_media_workflow.py::test_intent_tags_and_type_improvement PASSED
tests/test_22_image_intent_and_media_workflow.py::test_intent_combined_improvement PASSED
tests/test_22_image_intent_and_media_workflow.py::test_intent_general_suggestions PASSED
tests/test_22_image_intent_and_media_workflow.py::test_approvable_product_fields_includes_media PASSED
tests/test_22_image_intent_and_media_workflow.py::test_validate_and_build_product_input_validates_media PASSED
tests/test_22_image_intent_and_media_workflow.py::test_validate_and_build_product_input_rejects_invalid_media_url PASSED
tests/test_22_image_intent_and_media_workflow.py::test_create_product_media_mutation PASSED
tests/test_22_image_intent_and_media_workflow.py::test_image_proposal_only_targets_media PASSED
tests/test_22_image_intent_and_media_workflow.py::test_description_proposal_only_targets_description PASSED
tests/test_22_image_intent_and_media_workflow.py::test_description_proposal_for_sgt_never_substitutes_seo PASSED
tests/test_22_image_intent_and_media_workflow.py::test_read_back_verification_matches_media PASSED
tests/test_22_image_intent_and_media_workflow.py::test_read_back_verification_fails_on_media_mismatch PASSED
tests/test_22_image_intent_and_media_workflow.py::test_mask_key PASSED
tests/test_22_image_intent_and_media_workflow.py::test_estimate_tokens PASSED
tests/test_22_image_intent_and_media_workflow.py::test_record_and_summarize_ai_usage PASSED
tests/test_22_image_intent_and_media_workflow.py::test_get_provider_status_shows_all_four_providers PASSED
tests/test_22_image_intent_and_media_workflow.py::test_distinct_product_specific_images_for_plants PASSED
tests/test_intent_variations.py::test_description_natural_language_variations PASSED
tests/test_filtering_and_counts.py::test_issue_filter_from_message_categorization PASSED
tests/test_filtering_and_counts.py::test_matches_issue_filter_distinguishes_missing_vs_weak PASSED
tests/test_filtering_and_counts.py::test_build_issue_report_counts_and_messages PASSED
tests/test_approval_application_fixes.py::test_approve_seo_proposal PASSED
tests/test_approval_application_fixes.py::test_approve_description_proposal PASSED
tests/test_approval_application_fixes.py::test_approve_tags_proposal PASSED
tests/test_approval_application_fixes.py::test_approve_all_issues_proposal PASSED
tests/test_approval_application_fixes.py::test_approve_proposal_without_task_id PASSED
tests/test_approval_application_fixes.py::test_approve_second_or_later_proposal_in_task PASSED
tests/test_approval_application_fixes.py::test_reject_proposal_without_shopify_mutation PASSED
tests/test_approval_application_fixes.py::test_wrong_store_or_product_rejection PASSED
tests/test_approval_application_fixes.py::test_duplicate_approval_prevention_idempotency PASSED
tests/test_approval_application_fixes.py::test_shopify_mutation_failure PASSED
tests/test_approval_application_fixes.py::test_shopify_readback_verification_failure PASSED
tests/test_approval_application_fixes.py::test_successful_approval_response_structure PASSED
tests/test_bulk_approval_flow.py::test_bulk_approve_eligible_keys_and_counts PASSED
tests/test_bulk_approval_flow.py::test_bulk_approve_partial_failure PASSED

============================= 47 passed in 13.50s =============================
```

---

## 5. Startup Commands for Merchant

### Backend Server
```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Frontend Application
```powershell
cd frontend
npm run dev
```
Navigate to `http://localhost:5173` in your browser.
Try asking:
- `"Inspect the image in Hibiscus Plant"`
- `"Improve the image for Hibiscus Plant"`
- `"Suggest a better image for Ceramic Hanging Pot"`
- Review the Before & After preview in the Image Proposal Review Card and click **Approve & Upload to Shopify**.
