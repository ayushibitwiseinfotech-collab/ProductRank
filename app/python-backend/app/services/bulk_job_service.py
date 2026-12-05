"""
Bulk Product Improvement Service.

Provides managed catalog-wide proposal generation and approval orchestration:
- Batched proposal generation using verified Shopify product data.
- Job state tracking in MongoDB (bulk_jobs collection).
- Tracks completed, pending, failed, and skipped products.
- Duplicate proposal prevention.
- Safe resume of interrupted bulk jobs.
- Explicit bulk approval and rejection workflows with Shopify read-back verification.
- Strictly guards protected fields (price, SKU, barcode, inventory).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Callable

from bson import ObjectId
from bson.errors import InvalidId

from app.catalog_expansion.reliability.guards import (
    IdempotencyGuard,
    classify_failure,
    compute_backoff_seconds,
)
from app.core.config import settings
from app.db.mongodb import database
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

_BATCH_PROCESS_GUARD = IdempotencyGuard()

def get_collection(name: str):
    """Retrieve collection from MongoDB database."""
    return database[name]

bulk_job_collection = database["bulk_jobs"]
proposal_collection = database["description_proposals"]


def _ensure_bulk_job_indexes():
    """Ensure indexes for bulk jobs collection."""
    try:
        bulk_job_collection.create_index(
            [("store", 1), ("status", 1), ("updated_at", -1)],
            name="bulk_store_status_idx",
        )
        bulk_job_collection.create_index(
            [("task_id", 1)],
            name="bulk_task_id_idx",
        )
    except Exception as exc:
        logger.warning("Could not create bulk job indexes: %s", exc)


class BulkJobService:
    """Manages batching, resume, duplicate prevention, and approval for bulk jobs."""

    @classmethod
    def create_or_resume_bulk_job(
        cls,
        task_id: str,
        conversation_id: str,
        store: str,
        *,
        application_id: str | None = None,
        improvement_type: str = "general",
        target_fields: list[str] | None = None,
        candidates: list[dict[str, Any]] | None = None,
        batch_size: int = 10,
    ) -> dict[str, Any]:
        """
        Create a new bulk job or resume an existing in-progress job for the task.
        """
        resolved_store = normalize_shop_domain(store) if store else settings.SHOPIFY_STORE_DOMAIN
        target_fields_list = target_fields or []
        candidates_list = candidates or []

        # Check for existing in-progress job for this task to support resume
        existing_job = bulk_job_collection.find_one({
            "task_id": task_id,
            "store": resolved_store,
            "status": "in_progress",
        })

        if existing_job:
            existing_job["job_id"] = str(existing_job["_id"])
            return existing_job

        # Build clean candidate list
        candidate_items = [
            {
                "product_id": c.get("product_id"),
                "product_title": c.get("product_title") or "Product",
                "product": c.get("product"),
            }
            for c in candidates_list
            if isinstance(c, dict) and c.get("product_id")
        ]

        now = datetime.now(timezone.utc)
        job_doc = {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "store": resolved_store,
            "application_id": application_id,
            "improvement_type": improvement_type,
            "target_fields": target_fields_list,
            "status": "in_progress",
            "total_products": len(candidate_items),
            "total_candidates": len(candidate_items),
            "candidate_products": candidate_items,
            "current_index": 0,
            "batch_size": max(1, batch_size),
            "completed_product_ids": [],
            "skipped_product_ids": [],
            "needing_info_product_ids": [],
            "failed_product_ids": [],
            "proposal_ids": [],
            "proposals": [],
            "created_at": now,
            "updated_at": now,
        }

        res = bulk_job_collection.insert_one(job_doc)
        job_doc["job_id"] = str(res.inserted_id)
        return job_doc

    @classmethod
    async def process_next_batch(
        cls,
        job_id: str,
        *,
        create_proposal_fn: Callable[..., Any] | None = None,
        proposal_creator_fn: Callable[..., Any] | None = None,
        message: str | None = None,
        batch_size: int | None = None,
        guard: IdempotencyGuard | None = None,
        max_transient_retries: int = 1,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Process the next batch of candidate products in the bulk job.
        Prevents duplicate proposals, tracks progress, guards concurrent batch
        runs in-memory, retries confirmed transient item failures with async
        backoff, and saves state to MongoDB.
        """
        effective_create_fn = create_proposal_fn or proposal_creator_fn
        if not effective_create_fn:
            raise ValueError("create_proposal_fn or proposal_creator_fn is required")
        try:
            oid = ObjectId(job_id)
        except (InvalidId, TypeError):
            raise ValueError(f"Invalid bulk job ID: {job_id}")

        job = bulk_job_collection.find_one({"_id": oid})
        if not job:
            raise ValueError(f"Bulk job not found: {job_id}")

        store = job.get("store")
        application_id = job.get("application_id")
        guard_store = str(store or "")
        guard_app_id = str(application_id or "")
        guard_op = "bulk_process_next_batch"
        guard_target = str(oid)
        active_guard = guard or _BATCH_PROCESS_GUARD

        if not active_guard.acquire(guard_store, guard_app_id, guard_op, guard_target):
            job["job_id"] = str(job["_id"])
            counts = {
                "completed": len(job.get("completed_product_ids", [])),
                "skipped": len(job.get("skipped_product_ids", [])),
                "needing_info": len(job.get("needing_info_product_ids", [])),
                "failed": len(job.get("failed_product_ids", [])),
            }
            return {
                "started": False,
                "reason": "duplicate_active_job",
                "job": job,
                "batch_proposals": [],
                "counts": counts,
                **job,
            }

        try:
            candidates = job.get("candidate_products") or []
            current_idx = job.get("current_index", 0)
            total = job.get("total_products", len(candidates))
            effective_batch_size = batch_size or job.get("batch_size", 10)

            if current_idx >= total:
                bulk_job_collection.update_one(
                    {"_id": oid},
                    {"$set": {"status": "completed", "updated_at": datetime.now(timezone.utc)}},
                )
                job["status"] = "completed"
                job["job_id"] = str(job["_id"])
                return {
                    "started": True,
                    "job": job,
                    "batch_proposals": [],
                    **job,
                }

            batch_slice = candidates[current_idx : current_idx + effective_batch_size]

            task_id = job.get("task_id")
            conversation_id = job.get("conversation_id")
            imp_type = job.get("improvement_type")
            tgt_fields = job.get("target_fields") or []

            completed_ids = list(job.get("completed_product_ids", []))
            skipped_ids = list(job.get("skipped_product_ids", []))
            needing_info_ids = list(job.get("needing_info_product_ids", []))
            failed_ids = list(job.get("failed_product_ids", []))
            proposal_ids = list(job.get("proposal_ids", []))
            proposals_list = list(job.get("proposals", []))
            current_batch_proposals = []

            def _find_existing_pending_summary(
                item: dict[str, Any],
                pid: str,
                pid_str: str,
                pid_num: str,
                pid_gid: str,
            ) -> dict[str, Any] | None:
                status_filter = ["pending", "prompt_generated", "prompt_ready"] if imp_type == "image" else "pending"
                dup_query = {
                    "product_id": pid,
                    "store": store,
                    "application_id": application_id,
                    "improvement_type": imp_type,
                    "approval_status": {"$in": status_filter} if isinstance(status_filter, list) else status_filter,
                }

                existing_pending = proposal_collection.find_one(dup_query)
                if existing_pending is None and len({pid_str, pid_num, pid_gid}) > 1:
                    dup_query_norm = {
                        **dup_query,
                        "product_id": {"$in": list({pid_str, pid_num, pid_gid})},
                    }
                    existing_pending = proposal_collection.find_one(dup_query_norm)
                requested_bulk_fields = set(tgt_fields or [])
                existing_bulk_fields = (
                    set((existing_pending.get("proposed_updates") or {}).keys())
                    if isinstance(existing_pending, dict)
                    else set()
                )
                scope_matches = (
                    imp_type == "image"
                    or (
                        bool(requested_bulk_fields)
                        and existing_bulk_fields == requested_bulk_fields
                    )
                )
                if not (
                    existing_pending
                    and scope_matches
                    and (
                        existing_pending.get("proposed_updates")
                        or existing_pending.get("generation_prompt")
                        or existing_pending.get("prompt")
                    )
                ):
                    return None

                p_id = str(existing_pending["_id"])
                try:
                    proposal_collection.update_one(
                        {
                            "_id": existing_pending["_id"],
                            "application_id": application_id,
                            "store": store,
                            "approval_status": existing_pending.get("approval_status"),
                        },
                        {"$set": {
                            "task_id": task_id,
                            "job_id": str(oid),
                            "conversation_id": conversation_id,
                            "updated_at": datetime.now(timezone.utc),
                        }},
                    )
                except Exception as update_err:
                    logger.warning("Could not update adopted proposal %s context: %s", p_id, update_err)

                return {
                    "proposal_id": p_id,
                    "job_id": str(oid),
                    "task_id": task_id,
                    "product_id": pid,
                    "product_title": existing_pending.get("product_title") or item.get("product_title"),
                    "improvement_type": existing_pending.get("improvement_type") or imp_type,
                    "target_fields": existing_pending.get("target_fields") or tgt_fields,
                    "approval_status": existing_pending.get("approval_status"),
                    "lifecycle_status": existing_pending.get("lifecycle_status", existing_pending.get("approval_status")),
                    "status": existing_pending.get("status") or existing_pending.get("approval_status"),
                    "proposal_version": existing_pending.get("proposal_version", 1),
                    "current_values": existing_pending.get("current_values", {}),
                    "proposed_updates": existing_pending.get("proposed_updates", {}),
                    "before_and_after": existing_pending.get("before_and_after", {}),
                    "missing_information": existing_pending.get("missing_information", []),
                    "explanations": existing_pending.get("explanations", []),
                    "field_reasons": existing_pending.get("field_reasons", {}),
                    "seo_metadata": existing_pending.get("seo_metadata", {}),
                    # Image Prompt fields
                    "generation_prompt": existing_pending.get("generation_prompt") or existing_pending.get("prompt"),
                    "prompt": existing_pending.get("prompt") or existing_pending.get("generation_prompt"),
                    "negative_prompt": existing_pending.get("negative_prompt"),
                    "alt_text": existing_pending.get("alt_text"),
                    "image_status": existing_pending.get("image_status"),
                    "prompt_status": existing_pending.get("prompt_status") or "Prompt Generated",
                    "is_read_only": existing_pending.get("is_read_only", imp_type == "image"),
                    "shopify_admin_url": existing_pending.get("shopify_admin_url"),
                    "image_analysis": existing_pending.get("image_analysis"),
                    "is_fallback": existing_pending.get("is_fallback", False),
                    "current_image_urls": existing_pending.get("current_image_urls")
                    or existing_pending.get("current_values", {}).get("media", {}).get("urls", []),
                }

            async def _process_item(item: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
                pid = item.get("product_id")
                if not pid:
                    return ("skip", "", None)

                # Check if this product was already processed in a previous run of this job
                pid_str = str(pid)
                pid_num = pid_str.rstrip("/").split("/")[-1]
                pid_gid = f"gid://shopify/Product/{pid_num}"
                known_ids = {str(x) for x in (*completed_ids, *skipped_ids)}
                if pid_str in known_ids or pid_num in known_ids or pid_gid in known_ids:
                    return ("already_processed", pid, None)

                attempt = 0
                while True:
                    # Check for an existing pending proposal before each attempt (including retries)
                    # so partial persistence before a transient error is adopted rather than duplicated.
                    adopted_summary = _find_existing_pending_summary(item, pid, pid_str, pid_num, pid_gid)
                    if adopted_summary is not None:
                        return ("completed", pid, adopted_summary)

                    try:
                        proposal_kwargs = {
                            "task_id": task_id,
                            "conversation_id": conversation_id,
                            "improvement_type": imp_type,
                            "target_fields": tgt_fields,
                            "message": message,
                            "application_id": application_id,
                            "shop_domain": store,
                        }
                        if item.get("product"):
                            proposal_kwargs["product_data"] = item["product"]

                        try:
                            proposal = await effective_create_fn(pid, **proposal_kwargs)
                        except TypeError as te:
                            clean_kwargs = dict(proposal_kwargs)
                            clean_kwargs.pop("product_data", None)
                            for dup_k in ("application_id", "shop_domain", "shopify_client"):
                                if dup_k in str(te):
                                    clean_kwargs.pop(dup_k, None)
                            proposal = await effective_create_fn(pid, **clean_kwargs)

                        # Persist job_id association on the proposal document if created in DB
                        created_p_id = proposal.get("proposal_id")
                        if created_p_id:
                            try:
                                p_oid = ObjectId(created_p_id)
                                proposal_collection.update_one(
                                    {"_id": p_oid},
                                    {"$set": {"job_id": str(oid), "task_id": task_id}},
                                )
                            except Exception:
                                pass

                        proposal_summary = {
                            "proposal_id": proposal.get("proposal_id"),
                            "job_id": str(oid),
                            "task_id": task_id,
                            "product_id": proposal.get("product_id") or pid,
                            "product_title": proposal.get("product_title") or item.get("product_title"),
                            "improvement_type": proposal.get("improvement_type") or imp_type,
                            "target_fields": proposal.get("target_fields") or tgt_fields,
                            "approval_status": proposal.get("approval_status"),
                            "lifecycle_status": proposal.get("lifecycle_status", proposal.get("approval_status")),
                            "status": proposal.get("status") or proposal.get("approval_status"),
                            "proposal_version": proposal.get("proposal_version", 1),
                            "current_values": proposal.get("current_values", {}),
                            "proposed_updates": proposal.get("proposed_updates", {}),
                            "before_and_after": proposal.get("before_and_after", {}),
                            "missing_information": proposal.get("missing_information", []),
                            "explanations": proposal.get("explanations", []),
                            "field_reasons": proposal.get("field_reasons", {}),
                            "seo_metadata": proposal.get("seo_metadata", {}),
                            # Image Prompt fields
                            "generation_prompt": proposal.get("generation_prompt") or proposal.get("prompt"),
                            "prompt": proposal.get("prompt") or proposal.get("generation_prompt"),
                            "negative_prompt": proposal.get("negative_prompt"),
                            "alt_text": proposal.get("alt_text"),
                            "image_status": proposal.get("image_status"),
                            "prompt_status": proposal.get("prompt_status") or "Prompt Generated",
                            "is_read_only": proposal.get("is_read_only", imp_type == "image"),
                            "shopify_admin_url": proposal.get("shopify_admin_url"),
                            "image_analysis": proposal.get("image_analysis"),
                            "is_fallback": proposal.get("is_fallback", False),
                            "current_image_urls": proposal.get("current_image_urls")
                            or proposal.get("current_values", {}).get("media", {}).get("urls", []),
                        }

                        p_status = proposal.get("approval_status")
                        is_image = (
                            imp_type == "image"
                            or tgt_fields == ["media"]
                            or proposal.get("improvement_type") == "image"
                        )

                        if is_image:
                            prompt_val = proposal.get("generation_prompt") or proposal.get("prompt")
                            if prompt_val and str(prompt_val).strip():
                                return ("completed", pid, proposal_summary)
                            proposal_summary["prompt_status"] = "Failed"
                            proposal_summary["status"] = "failed"
                            proposal_summary["approval_status"] = "failed"
                            return ("failed", pid, proposal_summary)
                        if p_status == "pending" and proposal.get("proposed_updates"):
                            return ("completed", pid, proposal_summary)
                        if p_status in {"already_good", "completed"} or proposal.get("is_already_good"):
                            return ("skipped", pid, proposal_summary)
                        if p_status in {"needs_information", "conflicting_information"}:
                            return ("needing_info", pid, proposal_summary)
                        return ("skipped", pid, proposal_summary)
                    except Exception as exc:
                        failure_kind = classify_failure(exc)
                        if failure_kind == "transient" and attempt < max(0, max_transient_retries):
                            delay = compute_backoff_seconds(attempt)
                            attempt += 1
                            logger.warning(
                                "Transient bulk job item failure for product %s (attempt %s/%s); retrying in %.2fs: %s",
                                pid,
                                attempt,
                                max_transient_retries + 1,
                                delay,
                                exc,
                            )
                            if delay > 0:
                                await asyncio.sleep(delay)
                            continue

                        logger.warning("Bulk job item failure for product %s (%s): %s", pid, failure_kind, exc)
                        fail_summary = {
                            "proposal_id": f"failed_{pid}",
                            "product_id": pid,
                            "product_title": item.get("product_title") or "Product",
                            "improvement_type": imp_type,
                            "target_fields": tgt_fields,
                            "approval_status": "failed",
                            "lifecycle_status": "failed",
                            "status": "failed",
                            "prompt_status": "Failed",
                            "failure_classification": failure_kind,
                            "attempts": attempt + 1,
                            "error": str(exc),
                            "explanations": [f"Could not generate image prompt: {str(exc)}"],
                            "missing_information": [f"Error: {str(exc)}"],
                        }
                        return ("failed", pid, fail_summary)

            item_results = await asyncio.gather(*[_process_item(item) for item in batch_slice], return_exceptions=False)

            for status_cat, pid, prop_summary in item_results:
                if status_cat == "completed":
                    if pid not in completed_ids:
                        completed_ids.append(pid)
                    if prop_summary:
                        if prop_summary.get("proposal_id") and prop_summary["proposal_id"] not in proposal_ids:
                            proposal_ids.append(prop_summary["proposal_id"])
                        proposals_list.append(prop_summary)
                        current_batch_proposals.append(prop_summary)
                elif status_cat == "skipped":
                    if pid not in skipped_ids:
                        skipped_ids.append(pid)
                    if prop_summary:
                        proposals_list.append(prop_summary)
                        current_batch_proposals.append(prop_summary)
                elif status_cat == "needing_info":
                    if pid not in needing_info_ids:
                        needing_info_ids.append(pid)
                    if prop_summary:
                        proposals_list.append(prop_summary)
                        current_batch_proposals.append(prop_summary)
                elif status_cat == "failed":
                    if pid not in failed_ids:
                        failed_ids.append(pid)
                    if prop_summary:
                        proposals_list.append(prop_summary)
                        current_batch_proposals.append(prop_summary)

            new_index = current_idx + len(batch_slice)
            new_status = "completed" if new_index >= total else "in_progress"

            now = datetime.now(timezone.utc)
            update_doc = {
                "current_index": new_index,
                "status": new_status,
                "completed_product_ids": completed_ids,
                "skipped_product_ids": skipped_ids,
                "needing_info_product_ids": needing_info_ids,
                "failed_product_ids": failed_ids,
                "proposal_ids": proposal_ids,
                "proposals": proposals_list,
                "updated_at": now,
            }

            bulk_job_collection.update_one({"_id": oid}, {"$set": update_doc})

            job.update(update_doc)
            job["job_id"] = str(job["_id"])
            counts = {
                "completed": len(completed_ids),
                "skipped": len(skipped_ids),
                "needing_info": len(needing_info_ids),
                "failed": len(failed_ids),
            }
            job["counts"] = counts
            return {
                "started": True,
                "job": job,
                "batch_proposals": current_batch_proposals,
                "counts": counts,
                **job,
            }
        finally:
            active_guard.release(guard_store, guard_app_id, guard_op, guard_target)

    @classmethod
    async def bulk_approve_eligible(
        cls,
        task_id: str | None = None,
        *,
        proposal_ids: list[str] | None = None,
        shopify_client: Any = None,
        shop_domain: str,
        application_id: str | None = None,
        approve_fn: Callable[..., Any] | None = None,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Approve all eligible pending proposals for a task or store.
        Strictly re-verifies current Shopify data and read-back before committing.
        Excludes read-only proposals (such as image prompt briefs) from mutating Shopify.
        """
        import asyncio as _asyncio
        import inspect as _inspect
        import time as _time
        from app.agent.proposals.executor import approve_description_proposal
        from app.core.blocking import run_blocking
        effective_approve = approve_fn or approve_description_proposal
        _timing_log = logging.getLogger("timing")
        _job_t0 = _time.perf_counter()
        _op_log_id = operation_id or "n/a"

        resolved_store = normalize_shop_domain(shop_domain) if shop_domain else settings.SHOPIFY_STORE_DOMAIN

        # If client not provided, obtain using application_id and resolved_store
        if shopify_client is None:
            try:
                from app.agent.confirmation import get_shopify_client_for_store
                shopify_client = get_shopify_client_for_store(application_id, resolved_store)
            except Exception:
                try:
                    from app.shopify.access import shopify_client as default_shopify_client
                    shopify_client = default_shopify_client
                except Exception:
                    shopify_client = None

        # Clean task_id if string literal "null", "undefined", or "all"
        effective_task_id = None if str(task_id).strip() in {"", "None", "null", "undefined", "all"} else task_id

        # Look up pending proposals
        query: dict[str, Any] = {
            "store": resolved_store,
            "approval_status": "pending",
        }
        if application_id:
            query["application_id"] = application_id

        clean_proposal_ids = [str(pid).strip() for pid in (proposal_ids or []) if str(pid).strip()]
        if clean_proposal_ids:
            obj_ids = []
            str_ids = []
            for pid in clean_proposal_ids:
                str_ids.append(pid)
                try:
                    obj_ids.append(ObjectId(pid))
                except Exception:
                    pass
            query["$or"] = [
                {"_id": {"$in": obj_ids}},
                {"_id": {"$in": str_ids}},
                {"proposal_id": {"$in": str_ids}},
            ]
        elif effective_task_id:
            query["task_id"] = effective_task_id

        pending_cursor = proposal_collection.find(query)
        pending_proposals = await run_blocking(
            "bulk_find_pending_proposals",
            lambda: list(pending_cursor.max_time_ms(20000)),
            pool="bg",
            operation_id=operation_id,
            timeout=25.0,
        )

        # Fallback: if no proposals found by task_id alone, check if task/job document in mongo lists proposal_ids
        if not pending_proposals and effective_task_id and not clean_proposal_ids:
            from app.db.mongodb import database
            task_query = {"task_id": effective_task_id}
            task_id_query = {"_id": effective_task_id}
            if application_id:
                task_query["application_id"] = application_id
                task_id_query["application_id"] = application_id

            def _load_fallback_proposals():
                task_doc = (
                    database["agent_tasks"].find_one(task_query)
                    or database["agent_tasks"].find_one(task_id_query)
                )
                if not task_doc:
                    try:
                        object_id_query = {"_id": ObjectId(effective_task_id)}
                        if application_id:
                            object_id_query["application_id"] = application_id
                        task_doc = database["agent_tasks"].find_one(object_id_query)
                    except Exception:
                        pass
                p_ids = []
                if task_doc:
                    res_proposals = (task_doc.get("result") or {}).get("proposals", [])
                    p_ids = [p.get("proposal_id") for p in res_proposals if isinstance(p, dict) and p.get("proposal_id")]
                    if not p_ids:
                        p_ids = (task_doc.get("result") or {}).get("proposal_ids", [])

                if not p_ids:
                    job_query = {"task_id": effective_task_id}
                    if application_id:
                        job_query["application_id"] = application_id
                    job_doc = bulk_job_collection.find_one(job_query)
                    if job_doc:
                        p_ids = job_doc.get("proposal_ids", [])

                if p_ids:
                    obj_ids = []
                    str_ids = []
                    for pid in p_ids:
                        str_ids.append(str(pid))
                        try:
                            obj_ids.append(ObjectId(pid))
                        except Exception:
                            pass
                    fallback_query = {
                        "store": resolved_store,
                        "approval_status": "pending",
                        "$or": [
                            {"_id": {"$in": obj_ids}},
                            {"_id": {"$in": str_ids}},
                            {"proposal_id": {"$in": str_ids}},
                        ],
                    }
                    if application_id:
                        fallback_query["application_id"] = application_id
                    return list(proposal_collection.find(fallback_query))
                return []

            pending_proposals = await run_blocking(
                "bulk_load_fallback_proposals",
                _load_fallback_proposals,
                pool="bg",
                operation_id=operation_id,
                timeout=25.0,
            )

        if clean_proposal_ids and not pending_proposals:
            logger.warning(
                "Bulk approval found no pending proposals for explicitly selected IDs. "
                "task_id=%s proposal_count=%s store=%s",
                effective_task_id,
                len(clean_proposal_ids),
                resolved_store,
            )

        approved_results = []
        failed_results = []
        skipped_results = []
        applied_count = 0
        already_applied_count = 0

        try:
            _accepts_op_id = False
            try:
                _sig = _inspect.signature(effective_approve)
                _accepts_op_id = "operation_id" in _sig.parameters or any(
                    p.kind == _inspect.Parameter.VAR_KEYWORD for p in _sig.parameters.values()
                )
            except Exception:
                _accepts_op_id = False

            for prop in pending_proposals:
                prop_id = str(prop["_id"])
                prod_id = prop.get("product_id")
                prod_title = prop.get("product_title") or "Product"
                imp_type = prop.get("improvement_type")
                is_read_only = bool(prop.get("is_read_only")) or (imp_type == "image")
                proposed_updates = prop.get("proposed_updates") or {}

                # Check if proposal has proposed updates or is read-only image prompt
                if is_read_only or not proposed_updates:
                    skipped_results.append({
                        "proposal_id": prop_id,
                        "product_id": prod_id,
                        "product_title": prod_title,
                        "status": "skipped",
                        "reason": "read_only" if is_read_only else "no_proposed_updates",
                    })
                    continue

                _prop_t0 = _time.perf_counter()
                _timing_log.warning(
                    "[TIMING] bulk_approve proposal_start proposal_id=%s operation_id=%s",
                    prop_id,
                    _op_log_id,
                )
                try:
                    target_task_id = prop.get("task_id") or effective_task_id or task_id
                    _approve_kwargs: dict[str, Any] = {
                        "shopify_client": shopify_client,
                        "shop_domain": resolved_store,
                        "application_id": application_id,
                        "task_id": target_task_id,
                        "proposal_collection": proposal_collection,
                        "settings": settings,
                    }
                    if _accepts_op_id:
                        _approve_kwargs["operation_id"] = operation_id
                    res = await _asyncio.wait_for(
                        effective_approve(prop_id, **_approve_kwargs),
                        timeout=120.0,
                    )
                    is_verified = bool(res.get("verified", True)) if isinstance(res, dict) else False
                    resp_status = str(res.get("approval_status") or "").lower() if isinstance(res, dict) else ""
                    if (
                        not isinstance(res, dict)
                        or is_verified is False
                        or resp_status in {"verification_failed", "verification_required", "failed", "rejected", "declined"}
                    ):
                        err_msg = (
                            (res.get("detail") or res.get("message") or f"Proposal verification did not pass ({resp_status or 'unverified'}).")
                            if isinstance(res, dict)
                            else "Proposal approval returned invalid response."
                        )
                        failed_results.append({
                            "proposal_id": prop_id,
                            "product_id": prod_id,
                            "product_title": prod_title,
                            "status": "failed",
                            "approval_status": resp_status or "verification_required",
                            "verified": False,
                            "error": err_msg,
                            "field_results": res.get("per_field_results") or res.get("field_results") or {} if isinstance(res, dict) else {},
                            "userErrors": res.get("mutation_user_errors") or [] if isinstance(res, dict) else [],
                        })
                        _timing_log.warning(
                            "[TIMING] bulk_approve proposal_end status=failed proposal_id=%s operation_id=%s %.3fs",
                            prop_id,
                            _op_log_id,
                            _time.perf_counter() - _prop_t0,
                        )
                        continue

                    is_idempotent = bool(res.get("idempotent"))
                    if is_idempotent:
                        already_applied_count += 1
                    else:
                        applied_count += 1

                    approved_results.append({
                        "proposal_id": prop_id,
                        "product_id": prod_id,
                        "product_title": prod_title,
                        "status": "approved",
                        "verified": True,
                        "idempotent": is_idempotent,
                        "field_results": res.get("per_field_results") or res.get("field_results") or {},
                        "userErrors": res.get("mutation_user_errors") or [],
                    })
                    _timing_log.warning(
                        "[TIMING] bulk_approve proposal_end status=approved proposal_id=%s operation_id=%s %.3fs",
                        prop_id,
                        _op_log_id,
                        _time.perf_counter() - _prop_t0,
                    )
                except _asyncio.TimeoutError:
                    logger.error("Proposal %s timed out after 120s (operation_id=%s)", prop_id, _op_log_id)
                    watchdog_reason = "step timeout: proposal_watchdog_120s"
                    partial_field_results = {}
                    live_prod = None
                    any_applied = False
                    if shopify_client is not None and prod_id:
                        try:
                            from app.agent.proposals.verifier import _compare_approved_fields
                            live_prod = await _asyncio.wait_for(
                                shopify_client.get_product_by_id(prod_id),
                                timeout=20.0,
                            )
                            comps = _compare_approved_fields(live_prod, proposed_updates)
                            for fk, comp in (comps or {}).items():
                                st = str((comp or {}).get("status") or "").lower()
                                if st == "successful":
                                    any_applied = True
                                    partial_field_results[fk] = {
                                        "status": "applied",
                                        "reason": None,
                                        "userErrors": [],
                                    }
                                else:
                                    partial_field_results[fk] = {
                                        "status": "failed",
                                        "reason": watchdog_reason,
                                        "userErrors": [],
                                    }
                        except Exception as live_exc:
                            logger.warning("Watchdog live read-back failed for %s: %s", prop_id, live_exc)

                    if any_applied:
                        applied_count += 1
                        approved_results.append({
                            "proposal_id": prop_id,
                            "product_id": prod_id,
                            "product_title": prod_title,
                            "status": "partially_applied",
                            "partially_applied": True,
                            "verified": False,
                            "error": f"{watchdog_reason} (partially applied)",
                            "reason": f"{watchdog_reason} (partially applied)",
                            "field_results": partial_field_results,
                            "userErrors": [],
                            "product": live_prod,
                        })
                    else:
                        failed_results.append({
                            "proposal_id": prop_id,
                            "product_id": prod_id,
                            "product_title": prod_title,
                            "status": "failed",
                            "verified": False,
                            "error": watchdog_reason,
                            "reason": watchdog_reason,
                            "field_results": partial_field_results,
                            "userErrors": [],
                            "product": live_prod,
                        })
                    _timing_log.warning(
                        "[TIMING] bulk_approve proposal_end status=%s proposal_id=%s operation_id=%s %.3fs",
                        "partially_applied" if any_applied else "step_timeout",
                        prop_id,
                        _op_log_id,
                        _time.perf_counter() - _prop_t0,
                    )
                except Exception as exc:
                    logger.error("Failed to approve proposal %s: %s", prop_id, exc)
                    failed_results.append({
                        "proposal_id": prop_id,
                        "product_id": prod_id,
                        "product_title": prod_title,
                        "status": "failed",
                        "error": str(exc),
                    })
                    _timing_log.warning(
                        "[TIMING] bulk_approve proposal_end status=error proposal_id=%s operation_id=%s %.3fs err=%s",
                        prop_id,
                        _op_log_id,
                        _time.perf_counter() - _prop_t0,
                        exc,
                    )
        except Exception as job_exc:
            _timing_log.warning(
                "[TIMING] bulk_approve job_failed operation_id=%s %.3fs err=%s",
                _op_log_id,
                _time.perf_counter() - _job_t0,
                job_exc,
            )
            raise

        _timing_log.warning(
            "[TIMING] bulk_approve job_finished operation_id=%s approved=%s failed=%s skipped=%s %.3fs",
            _op_log_id,
            len(approved_results),
            len(failed_results),
            len(skipped_results),
            _time.perf_counter() - _job_t0,
        )

        total_eligible = len(pending_proposals) - len(skipped_results)
        verified_count = sum(1 for a in approved_results if a.get("verified"))

        return {
            "total_eligible": total_eligible,
            "submitted_for_approval": len(pending_proposals),
            "total_reviewed": len(pending_proposals),
            "total_approved": len(approved_results),
            "total_failed": len(failed_results),
            "approved_count": len(approved_results),
            "verified_count": verified_count,
            "failed_count": len(failed_results),
            "skipped_count": len(skipped_results),
            "applied_count": applied_count,
            "already_applied_count": already_applied_count,
            "approved": approved_results,
            "approved_proposals": approved_results,
            "failed": failed_results,
            "failed_proposals": failed_results,
            "skipped": skipped_results,
            "skipped_proposals": skipped_results,
        }

    @classmethod
    def bulk_reject_all(
        cls,
        task_id: str | None = None,
        *,
        proposal_ids: list[str] | None = None,
        shop_domain: str,
        application_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Reject all pending proposals for a task or store without mutating Shopify.
        """
        from app.agent.proposals.executor import reject_description_proposal
        resolved_store = normalize_shop_domain(shop_domain) if shop_domain else settings.SHOPIFY_STORE_DOMAIN

        query: dict[str, Any] = {
            "store": resolved_store,
            "approval_status": "pending",
        }
        if application_id:
            query["application_id"] = application_id

        clean_proposal_ids = [str(pid).strip() for pid in (proposal_ids or []) if str(pid).strip()]
        if clean_proposal_ids:
            obj_ids = []
            str_ids = []
            for pid in clean_proposal_ids:
                str_ids.append(pid)
                try:
                    obj_ids.append(ObjectId(pid))
                except Exception:
                    pass
            query["$or"] = [
                {"_id": {"$in": obj_ids}},
                {"_id": {"$in": str_ids}},
                {"proposal_id": {"$in": str_ids}},
            ]
        elif task_id and str(task_id).strip() not in {"", "None", "null", "undefined", "all"}:
            query["task_id"] = task_id

        pending_cursor = proposal_collection.find(query)
        pending_proposals = list(pending_cursor)

        if not pending_proposals and task_id and str(task_id).strip() not in {"", "None", "null", "undefined", "all"}:
            from app.db.mongodb import database
            task_query = {"task_id": task_id}
            task_id_query = {"_id": task_id}
            if application_id:
                task_query["application_id"] = application_id
                task_id_query["application_id"] = application_id
            task_doc = (
                database["agent_tasks"].find_one(task_query)
                or database["agent_tasks"].find_one(task_id_query)
            )
            if task_doc:
                res_proposals = (task_doc.get("result") or {}).get("proposals", [])
                p_ids = [p.get("proposal_id") for p in res_proposals if isinstance(p, dict) and p.get("proposal_id")]
                if p_ids:
                    obj_ids = []
                    str_ids = []
                    for pid in p_ids:
                        str_ids.append(str(pid))
                        try:
                            obj_ids.append(ObjectId(pid))
                        except Exception:
                            pass
                    fallback_query = {
                        "store": resolved_store,
                        "approval_status": "pending",
                        "$or": [
                            {"_id": {"$in": obj_ids}},
                            {"_id": {"$in": str_ids}},
                            {"proposal_id": {"$in": str_ids}},
                        ],
                    }
                    if application_id:
                        fallback_query["application_id"] = application_id
                    pending_cursor = proposal_collection.find(fallback_query)
                    pending_proposals = list(pending_cursor)

        rejected_results = []
        for prop in pending_proposals:
            prop_id = str(prop["_id"])
            try:
                res = reject_description_proposal(
                    prop_id,
                    proposal_collection=proposal_collection,
                    settings=settings,
                    task_id=task_id,
                    shop_domain=resolved_store,
                    application_id=application_id,
                )
                rejected_results.append({
                    "proposal_id": prop_id,
                    "status": "declined",
                })
            except Exception as exc:
                logger.warning("Could not reject proposal %s: %s", prop_id, exc)

        return {
            "total_pending": len(pending_proposals),
            "total_rejected": len(rejected_results),
            "rejected_count": len(rejected_results),
            "rejected": rejected_results,
        }
