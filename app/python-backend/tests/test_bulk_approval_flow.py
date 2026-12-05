import pytest
from unittest.mock import AsyncMock, MagicMock
from app.services.bulk_job_service import BulkJobService

@pytest.mark.asyncio
async def test_bulk_approve_eligible_keys_and_counts(monkeypatch):
    """
    Test that BulkJobService.bulk_approve_eligible returns:
    - total_eligible, total_reviewed, total_approved, total_failed
    - approved_proposals and approved keys (preventing the frontend/workflow key mismatch bug)
    - applied_count and already_applied_count (for idempotency and reporting)
    """
    fake_proposals = [
        {
            "_id": "prop_1",
            "product_id": "gid://shopify/Product/1",
            "product_title": "Product One",
            "proposed_updates": {"descriptionHtml": "<p>Updated description</p>"},
            "approval_status": "pending",
        },
        {
            "_id": "prop_2",
            "product_id": "gid://shopify/Product/2",
            "product_title": "Product Two",
            "proposed_updates": {"title": "Updated Title"},
            "approval_status": "pending",
        },
    ]

    mock_collection = MagicMock()
    mock_collection.find.return_value = fake_proposals
    monkeypatch.setattr("app.services.bulk_job_service.proposal_collection", mock_collection)

    async def mock_approve(prop_id, **kwargs):
        if prop_id == "prop_1":
            return {"verified": True, "idempotent": False}
        elif prop_id == "prop_2":
            return {"verified": True, "idempotent": True}
        raise RuntimeError("Unexpected prop_id")

    res = await BulkJobService.bulk_approve_eligible(
        task_id="task_123",
        shop_domain="test-store.myshopify.com",
        approve_fn=mock_approve,
    )

    assert res["total_eligible"] == 2
    assert res["total_reviewed"] == 2
    assert res["total_approved"] == 2
    assert res["total_failed"] == 0
    assert res["applied_count"] == 1
    assert res["already_applied_count"] == 1
    assert "approved" in res
    assert "approved_proposals" in res
    assert len(res["approved_proposals"]) == 2
    assert res["approved_proposals"][0]["proposal_id"] == "prop_1"
    assert res["approved_proposals"][0]["idempotent"] is False
    assert res["approved_proposals"][1]["idempotent"] is True

@pytest.mark.asyncio
async def test_bulk_approve_partial_failure(monkeypatch):
    """
    Test that bulk approval handles errors gracefully without stopping remaining proposals.
    """
    fake_proposals = [
        {
            "_id": "prop_1",
            "product_id": "gid://shopify/Product/1",
            "product_title": "Product One",
            "proposed_updates": {"descriptionHtml": "<p>Updated description</p>"},
            "approval_status": "pending",
        },
        {
            "_id": "prop_2",
            "product_id": "gid://shopify/Product/2",
            "product_title": "Product Two",
            "proposed_updates": {"title": "Updated Title"},
            "approval_status": "pending",
        },
    ]

    mock_collection = MagicMock()
    mock_collection.find.return_value = fake_proposals
    monkeypatch.setattr("app.services.bulk_job_service.proposal_collection", mock_collection)

    async def mock_approve(prop_id, **kwargs):
        if prop_id == "prop_1":
            raise RuntimeError("Shopify mutation error on product 1")
        return {"verified": True, "idempotent": False}

    res = await BulkJobService.bulk_approve_eligible(
        task_id="task_123",
        shop_domain="test-store.myshopify.com",
        approve_fn=mock_approve,
    )

    assert res["total_eligible"] == 2
    assert res["total_approved"] == 1
    assert res["total_failed"] == 1
    assert res["applied_count"] == 1
    assert len(res["failed_proposals"]) == 1
    assert res["failed_proposals"][0]["proposal_id"] == "prop_1"
    assert "Shopify mutation error on product 1" in res["failed_proposals"][0]["error"]


@pytest.mark.asyncio
async def test_bulk_approve_excludes_read_only_image_prompt_proposals(monkeypatch):
    """
    Test that image prompt proposals (which have proposed_updates = {} and is_read_only = True)
    are strictly excluded from Shopify mutations, recorded in skipped results, and reflected in counts.
    """
    fake_proposals = [
        {
            "_id": "prop_desc_1",
            "product_id": "gid://shopify/Product/1",
            "product_title": "Product One",
            "improvement_type": "description",
            "proposed_updates": {"descriptionHtml": "<p>Enhanced description</p>"},
            "approval_status": "pending",
        },
        {
            "_id": "prop_img_2",
            "product_id": "gid://shopify/Product/2",
            "product_title": "Product Two",
            "improvement_type": "image",
            "is_read_only": True,
            "proposed_updates": {},
            "prompt": "Studio shot on white background",
            "approval_status": "pending",
        },
    ]

    mock_collection = MagicMock()
    mock_collection.find.return_value = fake_proposals
    monkeypatch.setattr("app.services.bulk_job_service.proposal_collection", mock_collection)

    called_props = []

    async def mock_approve(prop_id, **kwargs):
        called_props.append(prop_id)
        return {"verified": True, "idempotent": False}

    res = await BulkJobService.bulk_approve_eligible(
        task_id="task_img_desc_mix",
        shop_domain="test-store.myshopify.com",
        approve_fn=mock_approve,
    )

    # Only the description proposal should have executed Shopify mutation
    assert called_props == ["prop_desc_1"]
    assert res["total_eligible"] == 1
    assert res["submitted_for_approval"] == 2
    assert res["total_reviewed"] == 2
    assert res["approved_count"] == 1
    assert res["verified_count"] == 1
    assert res["failed_count"] == 0
    assert res["skipped_count"] == 1
    assert len(res["skipped"]) == 1
    assert res["skipped"][0]["proposal_id"] == "prop_img_2"
    assert res["skipped"][0]["reason"] == "read_only"


@pytest.mark.asyncio
async def test_bulk_approve_with_explicit_proposal_ids(monkeypatch):
    """
    Test that passing proposal_ids queries specifically by those IDs.
    """
    from bson import ObjectId
    id_1 = str(ObjectId())
    id_2 = str(ObjectId())

    fake_proposals = [
        {
            "_id": id_1,
            "product_id": "gid://shopify/Product/1",
            "product_title": "Product One",
            "proposed_updates": {"descriptionHtml": "<p>Test 1</p>"},
            "approval_status": "pending",
        },
        {
            "_id": id_2,
            "product_id": "gid://shopify/Product/2",
            "product_title": "Product Two",
            "proposed_updates": {"descriptionHtml": "<p>Test 2</p>"},
            "approval_status": "pending",
        },
    ]

    mock_collection = MagicMock()
    mock_collection.find.return_value = fake_proposals
    monkeypatch.setattr("app.services.bulk_job_service.proposal_collection", mock_collection)

    async def mock_approve(prop_id, **kwargs):
        return {"verified": True, "idempotent": False}

    res = await BulkJobService.bulk_approve_eligible(
        proposal_ids=[id_1, id_2],
        shop_domain="test-store.myshopify.com",
        approve_fn=mock_approve,
    )

    assert res["total_eligible"] == 2
    assert res["total_approved"] == 2
    assert res["approved_count"] == 2
    assert res["verified_count"] == 2
    assert res["skipped_count"] == 0


@pytest.mark.asyncio
async def test_list_proposals_endpoint_logic(monkeypatch):
    """
    Test that list_proposals in routes.py properly queries and serializes proposals for the active store.
    """
    from app.api.v1.routes import list_proposals
    from app.integrations.merchant_context import StoreContext

    mock_collection = MagicMock()
    mock_collection.find.return_value.sort.return_value.skip.return_value.limit.return_value = [
        {
            "_id": "6741234567890abcdef12345",
            "product_id": "gid://shopify/Product/1",
            "product_title": "Product One",
            "approval_status": "pending",
            "store": "test-store.myshopify.com",
            "improvement_type": "description",
        }
    ]
    mock_collection.count_documents.return_value = 1
    monkeypatch.setattr("app.db.mongodb.proposal_collection", mock_collection)

    ctx = StoreContext(
        application_id="app_1",
        shop_domain="test-store.myshopify.com",
        shopify_client=MagicMock(),
        connection={"shop_domain": "test-store.myshopify.com", "status": "active"},
    )

    res = await list_proposals(context=ctx)
    assert "proposals" in res
    assert res["total"] == 1
    assert len(res["proposals"]) == 1
    assert res["proposals"][0]["proposal_id"] == "6741234567890abcdef12345"
    assert res["proposals"][0]["product_title"] == "Product One"


@pytest.mark.asyncio
async def test_image_prompt_bulk_batch_no_multiple_kwargs_error(monkeypatch):
    """
    Test BUG 2 fix:
    Verify that BulkJobService.process_next_batch does not crash with
    'got multiple values for keyword argument application_id' when using wrapped create_proposal_fn.
    """
    from bson import ObjectId

    job_id = ObjectId()
    fake_items = [
        {"product_id": f"gid://shopify/Product/{i}", "product_title": f"Product {i}", "missing_fields": ["media"]}
        for i in range(1, 7)
    ]
    job_doc = {
        "_id": job_id,
        "task_id": "task_bulk_image_123",
        "conversation_id": "conv_123",
        "application_id": "app_test",
        "store": "test-store.myshopify.com",
        "improvement_type": "image",
        "target_fields": ["media"],
        "batch_size": 6,
        "current_index": 0,
        "total_products": 6,
        "status": "pending",
        "candidate_products": fake_items,
        "completed_product_ids": [],
        "skipped_product_ids": [],
        "needing_info_product_ids": [],
        "failed_product_ids": [],
        "proposal_ids": [],
        "proposals": [],
    }

    mock_bulk_coll = MagicMock()
    mock_bulk_coll.find_one.return_value = job_doc
    monkeypatch.setattr("app.services.bulk_job_service.bulk_job_collection", mock_bulk_coll)

    mock_prop_coll = MagicMock()
    mock_prop_coll.find_one.return_value = None  # No existing proposal
    monkeypatch.setattr("app.services.bulk_job_service.proposal_collection", mock_prop_coll)

    # Wrap create_proposal_fn similarly to orchestrator.py
    app_id = "app_test"
    shop_domain = "test-store.myshopify.com"
    shopify_client = MagicMock()

    async def mock_create_facts(product_id, **kwargs):
        return {
            "proposal_id": f"prop_{product_id.split('/')[-1]}",
            "product_id": product_id,
            "product_title": f"Product {product_id.split('/')[-1]}",
            "improvement_type": "image",
            "target_fields": ["media"],
            "approval_status": "prompt_generated",
            "prompt_status": "Prompt Generated",
            "generation_prompt": f"Professional commercial product photograph of Product {product_id.split('/')[-1]}",
            "prompt": f"Professional commercial product photograph of Product {product_id.split('/')[-1]}",
            "is_read_only": True,
        }

    wrapped_create_fn = lambda product_id, **kwargs: mock_create_facts(
        product_id,
        application_id=kwargs.pop("application_id", app_id),
        shop_domain=kwargs.pop("shop_domain", shop_domain),
        shopify_client=kwargs.pop("shopify_client", shopify_client),
        **kwargs,
    )

    batch_res = await BulkJobService.process_next_batch(
        str(job_id),
        create_proposal_fn=wrapped_create_fn,
        message="Improve images for all 6 products with missing images",
    )

    assert batch_res["counts"]["completed"] == 6
    assert batch_res["counts"]["failed"] == 0
    assert len(batch_res["batch_proposals"]) == 6
    for p in batch_res["batch_proposals"]:
        assert "Professional commercial product photograph" in p["generation_prompt"]
        assert p["is_read_only"] is True


@pytest.mark.asyncio
async def test_is_task_associated_with_proposal_and_validation(monkeypatch):
    """
    Test BUG 1 fix:
    Verify that _is_task_associated_with_proposal properly recognizes direct matches,
    bulk job ownership, and task result references, and rejects unrelated tasks.
    """
    from bson import ObjectId
    from app.agent.proposals.verifier import _is_task_associated_with_proposal, _validate_proposal_action_context

    prop_oid = ObjectId()
    prop = {
        "_id": prop_oid,
        "proposal_id": str(prop_oid),
        "task_id": "parent_task_123",
        "job_id": "job_456",
        "product_id": "gid://shopify/Product/1",
        "store": "test-store.myshopify.com",
        "approval_status": "pending",
        "proposed_updates": {"descriptionHtml": "<p>New</p>"},
        "proposal_version": 1,
    }

    # 1. Direct task_id match
    assert _is_task_associated_with_proposal(prop, "parent_task_123") is True

    # 2. Job ID match
    assert _is_task_associated_with_proposal(prop, "job_456") is True

    # 3. Confirmation task that references the proposal in result.proposals
    confirmation_task = {
        "_id": ObjectId(),
        "task_id": "confirm_task_789",
        "store": "test-store.myshopify.com",
        "result": {
            "proposals": [{"proposal_id": str(prop_oid)}],
            "proposal_ids": [str(prop_oid)],
        },
    }
    mock_tasks_coll = MagicMock()
    mock_jobs_coll = MagicMock()
    mock_tasks_coll.find_one.return_value = confirmation_task
    mock_jobs_coll.find_one.return_value = None

    mock_db = MagicMock()
    mock_db.__getitem__.side_effect = lambda key: mock_tasks_coll if key == "agent_tasks" else mock_jobs_coll
    monkeypatch.setattr("app.db.mongodb.database", mock_db)

    assert _is_task_associated_with_proposal(prop, "confirm_task_789") is True

    # Context validation should succeed with confirm_task_789
    _validate_proposal_action_context(
        prop,
        prop_oid,
        task_id="confirm_task_789",
        product_id="gid://shopify/Product/1",
    )

    # 4. Unrelated task from a different store / scope should fail
    mock_tasks_coll.find_one.return_value = None
    mock_jobs_coll.find_one.return_value = None

    assert _is_task_associated_with_proposal(prop, "unrelated_task_999") is False

    with pytest.raises(ValueError, match="Proposal task does not match this action"):
        _validate_proposal_action_context(
            prop,
            prop_oid,
            task_id="unrelated_task_999",
            product_id="gid://shopify/Product/1",
        )


@pytest.mark.asyncio
async def test_bulk_approval_failed_message_and_status(monkeypatch):
    """
    Test BUG 5 fix:
    When applied_count == 0 and failed_count > 0, confirmation should report:
    'Bulk approval failed. No Shopify products were updated.'
    and NOT 'Bulk approval completed.'
    """
    from bson import ObjectId
    from app.agent.confirmation import confirm_merchant_task

    task_oid = ObjectId()
    task_doc = {
        "_id": task_oid,
        "task_id": str(task_oid),
        "status": "awaiting_proposal_approval",
        "store": "test-store.myshopify.com",
        "application_id": "app_test",
        "result": {
            "proposals": [
                {"proposal_id": "prop_1", "product_title": "Product One", "approval_status": "pending"},
                {"proposal_id": "prop_2", "product_title": "Product Two", "approval_status": "pending"},
            ],
            "current_proposal_id": "all",
        },
    }

    mock_db = MagicMock()
    mock_db["agent_tasks"].find_one.return_value = task_doc
    monkeypatch.setattr("app.db.mongodb.database", mock_db)
    monkeypatch.setattr("app.agent.confirmation.get_task", lambda tid, **kwargs: task_doc)

    transition_calls = []
    def mock_transition(task_id, expected_status, new_status, result, **kwargs):
        transition_calls.append({"new_status": new_status, "result": result})
        return {**task_doc, "status": new_status, "result": result}
    monkeypatch.setattr("app.agent.confirmation.transition_task", mock_transition)

    # Mock bulk_approve_eligible to return all failed
    async def mock_bulk_approve(**kwargs):
        return {
            "total_eligible": 2,
            "submitted_for_approval": 2,
            "total_reviewed": 2,
            "total_approved": 0,
            "total_failed": 2,
            "approved_count": 0,
            "verified_count": 0,
            "failed_count": 2,
            "skipped_count": 0,
            "applied_count": 0,
            "already_applied_count": 0,
            "approved": [],
            "approved_proposals": [],
            "failed": [
                {"proposal_id": "prop_1", "product_title": "Product One", "status": "failed", "error": "Mutation failed"},
                {"proposal_id": "prop_2", "product_title": "Product Two", "status": "failed", "error": "Mutation failed"},
            ],
            "failed_proposals": [
                {"proposal_id": "prop_1", "product_title": "Product One", "status": "failed", "error": "Mutation failed"},
                {"proposal_id": "prop_2", "product_title": "Product Two", "status": "failed", "error": "Mutation failed"},
            ],
            "skipped": [],
        }
    monkeypatch.setattr("app.services.bulk_job_service.BulkJobService.bulk_approve_eligible", mock_bulk_approve)

    res = await confirm_merchant_task(
        task_id=str(task_oid),
        approved=True,
        proposal_id="all",
        application_id="app_test",
        shop_domain="test-store.myshopify.com",
    )

    result_data = res.get("result", {})
    msg = result_data.get("message", "")
    assert "Bulk approval failed. No Shopify products were updated." in msg
    assert "Bulk approval completed." not in msg
    assert result_data.get("shopify_updated") is False
    assert res.get("status") == "failed"


@pytest.mark.asyncio
async def test_bulk_approval_task_fallback_is_application_scoped(monkeypatch):
    from app.agent.proposals.executor import approve_description_proposal
    from unittest.mock import AsyncMock

    application_id = "app_test_approval"
    task_doc = {
        "task_id": "task_app_scope",
        "application_id": application_id,
        "result": {
            "proposals": [{"proposal_id": "proposal_other_app"}]
        },
    }

    task_queries = []
    proposal_queries = []

    class FakeTaskCollection:
        def find_one(self, query):
            task_queries.append(query)
            if query.get("application_id") == application_id:
                return task_doc
            return None

    class FakeDatabase:
        def __getitem__(self, name):
            if name == "agent_tasks":
                return FakeTaskCollection()
            raise KeyError(name)

    class FakeProposalCollection:
        def find(self, query):
            proposal_queries.append(query)
            return []

    approve_fn = AsyncMock()

    monkeypatch.setattr("app.db.mongodb.database", FakeDatabase())
    monkeypatch.setattr(
        "app.services.bulk_job_service.proposal_collection",
        FakeProposalCollection(),
    )

    result = await BulkJobService.bulk_approve_eligible(
        task_id="task_app_scope",
        shop_domain="test-store.myshopify.com",
        application_id=application_id,
        shopify_client=MagicMock(),
        approve_fn=approve_fn,
    )

    assert task_queries
    assert all(q.get("application_id") == application_id for q in task_queries)
    assert len(proposal_queries) == 2
    assert proposal_queries[1]["application_id"] == application_id
    assert result["total_eligible"] == 0
    approve_fn.assert_not_awaited()


@pytest.mark.asyncio
async def test_bulk_approval_bulk_job_fallback_is_application_scoped(monkeypatch):
    from app.agent.proposals.executor import approve_description_proposal
    from unittest.mock import AsyncMock

    application_id = "app_test_bulk_job"
    task_queries = []
    job_queries = []
    proposal_queries = []

    class FakeTaskCollection:
        def find_one(self, query):
            task_queries.append(query)
            return None

    class FakeDatabase:
        def __getitem__(self, name):
            if name == "agent_tasks":
                return FakeTaskCollection()
            raise KeyError(name)

    class FakeBulkJobCollection:
        def find_one(self, query):
            job_queries.append(query)
            if query.get("application_id") == application_id:
                return {"proposal_ids": ["proposal_other_app"]}
            return None

    class FakeProposalCollection:
        def find(self, query):
            proposal_queries.append(query)
            return []

    approve_fn = AsyncMock()

    monkeypatch.setattr("app.db.mongodb.database", FakeDatabase())
    monkeypatch.setattr(
        "app.services.bulk_job_service.bulk_job_collection",
        FakeBulkJobCollection(),
    )
    monkeypatch.setattr(
        "app.services.bulk_job_service.proposal_collection",
        FakeProposalCollection(),
    )

    result = await BulkJobService.bulk_approve_eligible(
        task_id="task_bulk_fallback",
        shop_domain="test-store.myshopify.com",
        application_id=application_id,
        shopify_client=MagicMock(),
        approve_fn=approve_fn,
    )

    assert task_queries
    assert all(q.get("application_id") == application_id for q in task_queries)
    assert len(job_queries) == 1
    assert job_queries[0]["application_id"] == application_id
    assert len(proposal_queries) == 2
    assert proposal_queries[1]["application_id"] == application_id
    assert result["total_eligible"] == 0
    approve_fn.assert_not_awaited()


def test_bulk_rejection_task_fallback_is_application_scoped(monkeypatch):
    from app.agent.proposals.executor import reject_description_proposal
    application_id = "app_test_rejection"
    task_doc = {
        "task_id": "task_reject_scope",
        "application_id": application_id,
        "result": {
            "proposals": [{"proposal_id": "proposal_other_app"}]
        },
    }

    task_queries = []
    proposal_queries = []

    class FakeTaskCollection:
        def find_one(self, query):
            task_queries.append(query)
            if query.get("application_id") == application_id:
                return task_doc
            return None

    class FakeDatabase:
        def __getitem__(self, name):
            if name == "agent_tasks":
                return FakeTaskCollection()
            raise KeyError(name)

    class FakeProposalCollection:
        def find(self, query):
            proposal_queries.append(query)
            return []

    monkeypatch.setattr("app.db.mongodb.database", FakeDatabase())
    monkeypatch.setattr(
        "app.services.bulk_job_service.proposal_collection",
        FakeProposalCollection(),
    )

    result = BulkJobService.bulk_reject_all(
        task_id="task_reject_scope",
        shop_domain="test-store.myshopify.com",
        application_id=application_id,
    )

    assert task_queries
    assert all(q.get("application_id") == application_id for q in task_queries)
    assert len(proposal_queries) == 2
    assert proposal_queries[1]["application_id"] == application_id
    assert result["total_pending"] == 0
    assert result["total_rejected"] == 0


