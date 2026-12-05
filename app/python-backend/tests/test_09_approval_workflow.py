
import pytest
from unittest.mock import AsyncMock, Mock

from app.agent.workflows.proposal_approval import handle_pending_proposal


# ---------------------------------------------------------
# Shared test data and fixtures
# ---------------------------------------------------------

TASK_ID = "task-test-001"
CONVERSATION_ID = "conversation-test-001"
PROPOSAL_ID = "proposal-test-001"


@pytest.fixture
def active_task():
    return {
        "_id": TASK_ID,
        "status": "awaiting_proposal_approval",
        "result": {
            "current_proposal_id": PROPOSAL_ID,
            "product_id": "gid://shopify/Product/123456",
            "product_title": "Hanging Pot",
        },
    }


@pytest.fixture
def dependencies(active_task):
    approve_fn = AsyncMock(
        return_value={
            "approval_status": "approved",
            "verified": True,
            "message": "Proposal successfully applied and verified.",
            "lifecycle_status": "verified",
        }
    )

    reject_fn = Mock(
        return_value={
            "approval_status": "rejected",
            "message": "Proposal rejected. No Shopify changes were made.",
        }
    )

    verify_fn = AsyncMock(
        return_value={
            "approval_status": "approved",
            "verified": True,
            "message": "Shopify update verified.",
            "lifecycle_status": "verified",
        }
    )

    def transition_side_effect(**kwargs):
     active_task["status"] = kwargs["new_status"]
     active_task["result"] = kwargs["result"]
     return True
    transition_fn = Mock(side_effect=transition_side_effect)

    get_task_fn = Mock(return_value=active_task)

    save_response_fn = Mock(
        side_effect=lambda task_id, conversation_id, message, status, result: {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "message": message,
            "status": status,
            "result": result,
        }
    )

    task_result_fn = Mock(
        side_effect=lambda task: task.get("result", {})
    )

    is_approve_fn = Mock(
        side_effect=lambda message: message.strip().lower() == "approve"
    )

    is_reject_fn = Mock(
        side_effect=lambda message: message.strip().lower() == "reject"
    )

    update_decision_fn = Mock(
        side_effect=lambda result, proposal_id, status: {
            **result,
            "proposal_lifecycle": status,
        }
    )

    return {
        "approve_fn": approve_fn,
        "reject_fn": reject_fn,
        "verify_fn": verify_fn,
        "transition_fn": transition_fn,
        "get_task_fn": get_task_fn,
        "save_response_fn": save_response_fn,
        "task_result_fn": task_result_fn,
        "is_approve_fn": is_approve_fn,
        "is_reject_fn": is_reject_fn,
        "update_decision_fn": update_decision_fn,
    }


async def run_handler(message, active_task, dependencies):
    return await handle_pending_proposal(
        message=message,
        conversation_id=CONVERSATION_ID,
        active_task=active_task,
        **dependencies,
    )


# ---------------------------------------------------------
# 1. Successful proposal approval
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_success(active_task, dependencies):
    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["approve_fn"].assert_awaited_once_with(
        PROPOSAL_ID,
        task_id=TASK_ID,
    )

    dependencies["transition_fn"].assert_called_once()

    transition_args = dependencies["transition_fn"].call_args.kwargs

    assert transition_args["task_id"] == TASK_ID
    assert transition_args["expected_status"] == "awaiting_proposal_approval"
    assert transition_args["new_status"] == "awaiting_next_product"
    assert transition_args["result"]["shopify_updated"] is True

    assert result["status"] == "awaiting_next_product"
    assert "verified" in result["message"].lower() or "updated" in result["message"].lower()


# ---------------------------------------------------------
# 2. Proposal approval must require verification
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_without_verification_does_not_advance(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].return_value = {
        "approval_status": "approved",
        "verified": False,
        "message": "Shopify update has not been verified.",
    }

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["transition_fn"].assert_not_called()

    assert result["status"] == "awaiting_proposal_approval"
    assert result["result"]["current_proposal_id"] == PROPOSAL_ID


# ---------------------------------------------------------
# 3. Rejection success
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_rejection_success(active_task, dependencies):
    result = await run_handler(
        "Reject",
        active_task,
        dependencies,
    )

    dependencies["reject_fn"].assert_called_once_with(
        PROPOSAL_ID,
        task_id=TASK_ID,
    )

    dependencies["approve_fn"].assert_not_awaited()

    transition_args = dependencies["transition_fn"].call_args.kwargs

    assert transition_args["new_status"] == "awaiting_next_product"
    assert transition_args["result"]["shopify_updated"] is False

    assert result["status"] == "awaiting_next_product"
    assert result["result"]["proposal_lifecycle"] == "rejected"


# ---------------------------------------------------------
# 4. Rejection not confirmed
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_rejection_not_confirmed_does_not_advance(
    active_task,
    dependencies,
):
    dependencies["reject_fn"].return_value = {
        "approval_status": "pending",
        "message": "Rejection could not be confirmed.",
    }

    result = await run_handler(
        "Reject",
        active_task,
        dependencies,
    )

    dependencies["transition_fn"].assert_not_called()

    assert result["status"] == "awaiting_proposal_approval"
    assert "could not be confirmed" in result["message"].lower()


# ---------------------------------------------------------
# 5. Unclear merchant decision
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_unclear_decision_asks_merchant(
    active_task,
    dependencies,
):
    result = await run_handler(
        "Tell me more",
        active_task,
        dependencies,
    )

    dependencies["approve_fn"].assert_not_awaited()
    dependencies["reject_fn"].assert_not_called()
    dependencies["transition_fn"].assert_not_called()

    assert result["status"] == "awaiting_proposal_approval"
    assert "approve" in result["message"].lower()
    assert "reject" in result["message"].lower()


# ---------------------------------------------------------
# 6. Missing proposal ID
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_missing_proposal_id_does_not_mutate(
    active_task,
    dependencies,
):
    active_task["result"]["current_proposal_id"] = None

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["approve_fn"].assert_not_awaited()
    dependencies["reject_fn"].assert_not_called()
    dependencies["transition_fn"].assert_not_called()

    assert result["status"] == "awaiting_proposal_approval"
    assert "could not find" in result["message"].lower()
    assert "have not made any shopify changes" in result["message"].lower()


# ---------------------------------------------------------
# 7. Approval service raises an error, verification succeeds
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_exception_reconciles_using_verification(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].side_effect = RuntimeError(
        "Temporary approval service error"
    )

    dependencies["verify_fn"].return_value = {
        "approval_status": "approved",
        "verified": True,
        "message": "Existing Shopify update was verified.",
        "lifecycle_status": "verified",
    }

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["verify_fn"].assert_awaited_once_with(
        PROPOSAL_ID,
        task_id=TASK_ID,
    )

    assert result["status"] == "awaiting_next_product"
    assert result["result"]["shopify_updated"] is True


# ---------------------------------------------------------
# 8. Approval exception and no verification state
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_exception_with_no_verification_state(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].side_effect = RuntimeError(
        "Approval failed before mutation"
    )

    dependencies["verify_fn"].side_effect = ValueError(
        "No verification state exists"
    )

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["transition_fn"].assert_not_called()

    assert result["status"] == "awaiting_proposal_approval"
    assert "no automatic retry" in result["message"].lower()


# ---------------------------------------------------------
# 9. Approval exception and verification also fails
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_uncertain_update_requires_manual_verification(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].side_effect = RuntimeError(
        "Approval operation failed"
    )

    dependencies["verify_fn"].side_effect = RuntimeError(
        "Shopify verification unavailable"
    )

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    transition_args = dependencies["transition_fn"].call_args.kwargs

    assert transition_args["new_status"] == "verification_required"
    assert transition_args["result"]["shopify_updated"] is False
    assert transition_args["result"]["next_action"] == "manual_update_verification"

    assert result["status"] == "verification_required"
    assert "will not retry" in result["message"].lower()


# ---------------------------------------------------------
# 10. Approval service reports verification required
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_result_verification_required(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].return_value = {
        "approval_status": "verification_required",
        "verified": False,
        "lifecycle_status": "verification_required",
        "message": "Manual verification is required.",
    }

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    transition_args = dependencies["transition_fn"].call_args.kwargs

    assert transition_args["new_status"] == "verification_required"
    assert transition_args["result"]["shopify_updated"] is False
    assert result["status"] == "verification_required"

    dependencies["approve_fn"].assert_awaited_once()


# ---------------------------------------------------------
# 11. Approval service reports verification failed
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_result_verification_failed(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].return_value = {
        "approval_status": "verification_failed",
        "verified": False,
        "lifecycle_status": "verification_failed",
        "message": "Shopify verification failed.",
    }

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    transition_args = dependencies["transition_fn"].call_args.kwargs

    assert transition_args["new_status"] == "verification_failed"
    assert transition_args["result"]["next_action"] == "create_new_proposal"
    assert result["status"] == "verification_failed"


# ---------------------------------------------------------
# 12. Approval service reports update started
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_update_started_requires_verification(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].return_value = {
        "approval_status": "update_started",
        "verified": False,
        "message": "Shopify update started but not verified.",
    }

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    transition_args = dependencies["transition_fn"].call_args.kwargs

    assert transition_args["new_status"] == "verification_required"
    assert transition_args["result"]["shopify_updated"] is False
    assert result["status"] == "verification_required"


# ---------------------------------------------------------
# 13. Concurrent approval transition failure
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrent_approval_transition_failure(
    active_task,
    dependencies,
):
    dependencies["transition_fn"].side_effect = None
    dependencies["transition_fn"].return_value = False

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    assert result["status"] == "awaiting_proposal_approval"
    assert "concurrently" in result["message"].lower()

    dependencies["approve_fn"].assert_awaited_once()


# ---------------------------------------------------------
# 14. Concurrent rejection transition failure
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrent_rejection_transition_failure(
    active_task,
    dependencies,
):
    dependencies["transition_fn"].side_effect = None
    dependencies["transition_fn"].return_value = False

    result = await run_handler(
        "Reject",
        active_task,
        dependencies,
    )

    assert result["status"] == "awaiting_proposal_approval"
    assert "concurrently" in result["message"].lower()

    dependencies["reject_fn"].assert_called_once()


# ---------------------------------------------------------
# 15. Approval must use the task's proposal ID
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_uses_saved_proposal_id(
    active_task,
    dependencies,
):
    active_task["result"]["current_proposal_id"] = "saved-proposal-789"

    await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["approve_fn"].assert_awaited_once_with(
        "saved-proposal-789",
        task_id=TASK_ID,
    )


# ---------------------------------------------------------
# 16. Approval does not call rejection service
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_does_not_call_rejection_service(
    active_task,
    dependencies,
):
    await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["reject_fn"].assert_not_called()


# ---------------------------------------------------------
# 17. Rejection does not call approval service
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_rejection_does_not_call_approval_service(
    active_task,
    dependencies,
):
    await run_handler(
        "Reject",
        active_task,
        dependencies,
    )

    dependencies["approve_fn"].assert_not_awaited()


# ---------------------------------------------------------
# 18. No Shopify update after rejection
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_rejection_records_no_shopify_update(
    active_task,
    dependencies,
):
    result = await run_handler(
        "Reject",
        active_task,
        dependencies,
    )

    assert result["result"]["shopify_updated"] is False
    assert result["result"]["proposal_lifecycle"] == "rejected"


# ---------------------------------------------------------
# 19. Approval result with non-approved status
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_non_approved_result_does_not_advance(
    active_task,
    dependencies,
):
    dependencies["approve_fn"].return_value = {
        "approval_status": "pending",
        "verified": False,
        "message": "Proposal is still pending.",
    }

    result = await run_handler(
        "Approve",
        active_task,
        dependencies,
    )

    dependencies["transition_fn"].assert_not_called()

    assert result["status"] == "awaiting_proposal_approval"


# ---------------------------------------------------------
# 20. Response is saved against the correct conversation
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_response_uses_correct_task_and_conversation(
    active_task,
    dependencies,
):
    await run_handler(
        "Tell me more",
        active_task,
        dependencies,
    )

    dependencies["save_response_fn"].assert_called_once()

    args = dependencies["save_response_fn"].call_args.args

    assert args[0] == TASK_ID
    assert args[1] == CONVERSATION_ID


# ---------------------------------------------------------
# 21. confirm_merchant_task handles awaiting_proposal_approval
# ---------------------------------------------------------

@pytest.mark.asyncio
async def test_confirm_merchant_task_approves_awaiting_proposal_approval(monkeypatch):
    from app.agent.confirmation import confirm_merchant_task

    mock_task = {
        "_id": "507f1f77bcf86cd799439011",
        "conversation_id": "conv-1",
        "store": "test-store.myshopify.com",
        "status": "awaiting_proposal_approval",
        "plan": {"task_type": "improve_catalog"},
        "result": {
            "current_proposal_id": "6afd7f2d8746cc28e90ce9cd",
            "current_product_title": "Grand Duke of Tuscany",
        },
    }

    mock_approve = AsyncMock(
        return_value={
            "approval_status": "approved",
            "verified": True,
            "product_title": "Grand Duke of Tuscany",
        }
    )
    mock_transition = Mock(return_value=mock_task)

    monkeypatch.setattr("app.agent.confirmation.get_task", Mock(return_value=mock_task))
    monkeypatch.setattr("app.agent.confirmation.approve_description_proposal", mock_approve)
    monkeypatch.setattr("app.agent.confirmation.transition_task", mock_transition)

    result = await confirm_merchant_task(
        task_id="507f1f77bcf86cd799439011",
        approved=True,
        application_id="app-1",
        shop_domain="test-store.myshopify.com",
    )

    assert result["status"] == "completed"
    assert result["result"]["shopify_updated"] is True
    assert result["result"]["proposal_status"] == "approved"
    mock_approve.assert_awaited_once_with(
        "6afd7f2d8746cc28e90ce9cd",
        shopify_client=None,
        shop_domain="test-store.myshopify.com",
        application_id="app-1",
    )
    mock_transition.assert_called_once()


@pytest.mark.asyncio
async def test_confirm_merchant_task_declines_awaiting_proposal_approval(monkeypatch):
    from app.agent.confirmation import confirm_merchant_task

    mock_task = {
        "_id": "507f1f77bcf86cd799439011",
        "conversation_id": "conv-1",
        "store": "test-store.myshopify.com",
        "status": "awaiting_proposal_approval",
        "plan": {"task_type": "improve_catalog"},
        "result": {
            "current_proposal_id": "6afd7f2d8746cc28e90ce9cd",
            "current_product_title": "Grand Duke of Tuscany",
        },
    }

    mock_reject = Mock(return_value={"approval_status": "rejected"})
    mock_transition = Mock(return_value=mock_task)

    monkeypatch.setattr("app.agent.confirmation.get_task", Mock(return_value=mock_task))
    monkeypatch.setattr("app.agent.confirmation.reject_description_proposal_bound", mock_reject)
    monkeypatch.setattr("app.agent.confirmation.transition_task", mock_transition)

    result = await confirm_merchant_task(
        task_id="507f1f77bcf86cd799439011",
        approved=False,
        application_id="app-1",
        shop_domain="test-store.myshopify.com",
    )

    assert result["status"] == "declined"
    assert result["result"]["shopify_updated"] is False
    assert result["result"]["proposal_status"] == "declined"
    mock_reject.assert_called_once_with(
        "6afd7f2d8746cc28e90ce9cd",
        shop_domain="test-store.myshopify.com",
        application_id="app-1",
        task_id="507f1f77bcf86cd799439011",
    )
    mock_transition.assert_called_once()
