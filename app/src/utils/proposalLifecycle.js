export function getProposalLifecycleStatus(proposal) {
    if (proposal?.lifecycle_status) {
        return proposal.lifecycle_status
    }
    if (
        proposal?.approval_status === 'approved' &&
        proposal?.verification_result === 'matched'
    ) {
        return 'verified'
    }
    if (proposal?.approval_status === 'update_started') {
        return 'mutation_in_progress'
    }
    return proposal?.approval_status || 'unknown'
}

export function getProposalAction(proposal) {
    const status = getProposalLifecycleStatus(proposal)
    if (status === 'pending') {
        return 'approve_or_reject'
    }
    if (['verification_required', 'mutation_in_progress'].includes(status)) {
        return 'verify'
    }
    return 'none'
}
