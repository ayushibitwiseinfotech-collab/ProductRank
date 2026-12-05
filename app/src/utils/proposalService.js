/**
 * Proposals & Approval Center Service.
 *
 * Connects to /api/v1/agent/proposals endpoints for proposal review and actions.
 */

import {
    listProposals,
    createDescriptionProposal,
    getDescriptionProposal,
    approveDescriptionProposal,
    rejectDescriptionProposal,
    verifyDescriptionProposal,
} from './api'
import {
    getProposalLifecycleStatus,
    getProposalAction,
} from './proposalLifecycle'

export {
    listProposals,
    createDescriptionProposal,
    getDescriptionProposal,
    approveDescriptionProposal,
    rejectDescriptionProposal,
    verifyDescriptionProposal,
    getProposalLifecycleStatus,
    getProposalAction,
}
