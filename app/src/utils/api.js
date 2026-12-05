import { getBaseUrl } from '../api/client'

function buildApiUrl(path) {
    const base = getBaseUrl()
    const cleanPath = String(path || '').startsWith('/') ? path : `/${path}`
    const cleanPrefix = cleanPath.startsWith('/api/v1') ? cleanPath : `/api/v1${cleanPath}`
    return `${base}${cleanPrefix}`
}

async function getShopifySessionToken() {
    if (typeof window === 'undefined') return null
    try {
        if (window.shopify && typeof window.shopify.idToken === 'function') {
            const token = await window.shopify.idToken()
            if (token) return token
            return null
        }
        if (window.__SHOPIFY_DEV_SESSION_TOKEN__) {
            return window.__SHOPIFY_DEV_SESSION_TOKEN__
        }
    } catch {
        // Ignore App Bridge token lookup errors and let the server-side route authenticate
    }
    return null
}

function getShopifyDomain() {
    if (typeof window === 'undefined') return ''
    try {
        const params = new URLSearchParams(window.location.search)
        const shop = params.get('shop')
        if (shop) return shop
        if (window.shopify?.config?.shop) return window.shopify.config.shop
    } catch {
        // ignore
    }
    return ''
}

async function request(method, path, { params, data, headers = {}, signal } = {}) {
    const baseUrl = typeof window !== 'undefined' ? window.location.origin : 'http://localhost'
    const resolvedTarget = buildApiUrl(path)
    const url = new URL(resolvedTarget, baseUrl)
    if (params) {
        Object.entries(params).forEach(([key, value]) => {
            if (value !== undefined && value !== null && value !== '') {
                url.searchParams.set(key, String(value))
            }
        })
    }

    const reqHeaders = {
        'Content-Type': 'application/json',
        ...headers,
    }

    const shopDomain = getShopifyDomain()
    if (shopDomain && !reqHeaders['X-Shop-Domain']) {
        reqHeaders['X-Shop-Domain'] = shopDomain
    }

    const hasExplicitAuthHeader = Boolean(headers.Authorization || headers.authorization)
    const token = hasExplicitAuthHeader ? null : await getShopifySessionToken()
    if (token && !reqHeaders.Authorization) {
        reqHeaders.Authorization = `Bearer ${token}`
    }

    let response
    try {
        response = await fetch(url.pathname + url.search, {
            method,
            headers: reqHeaders,
            body: data !== undefined ? JSON.stringify(data) : undefined,
            credentials: 'same-origin',
            signal,
        })
    } catch (networkError) {
        const err = new Error(networkError?.message || 'Network Error')
        err.friendlyMessage = 'Cannot reach the app server. Please ensure both the Shopify app and Python backend are running.'
        throw err
    }

    const upperMethod = String(method || 'GET').toUpperCase()
    const isSafeRead = upperMethod === 'GET' || upperMethod === 'HEAD'
    if (
        response.status === 401 &&
        isSafeRead &&
        !hasExplicitAuthHeader &&
        typeof window !== 'undefined' &&
        typeof window.shopify?.idToken === 'function'
    ) {
        try {
            const freshToken = await window.shopify.idToken()
            if (freshToken) {
                response = await fetch(url.pathname + url.search, {
                    method,
                    headers: { ...reqHeaders, Authorization: `Bearer ${freshToken}` },
                    body: data !== undefined ? JSON.stringify(data) : undefined,
                    credentials: 'same-origin',
                    signal,
                })
            }
        } catch {
            // keep the original 401 response; the normal error handling below runs
        }
    }

    let responseData = null
    const contentType = response.headers.get('content-type') || ''
    if (contentType.includes('application/json')) {
        try {
            responseData = await response.json()
        } catch {
            responseData = null
        }
    } else {
        const text = await response.text()
        responseData = text ? { detail: text } : null
    }

    if (!response.ok) {
        const err = new Error(responseData?.detail || `Request failed with status ${response.status}`)
        err.status = response.status
        err.isAuthError = response.status === 401
        err.response = {
            status: response.status,
            data: responseData,
        }
        throw err
    }

    return responseData
}

const api = {
    get: async (path, config = {}) => ({ data: await request('GET', path, config) }),
    post: async (path, data, config = {}) => ({ data: await request('POST', path, { ...config, data }) }),
    put: async (path, data, config = {}) => ({ data: await request('PUT', path, { ...config, data }) }),
    patch: async (path, data, config = {}) => ({ data: await request('PATCH', path, { ...config, data }) }),
    delete: async (path, config = {}) => ({ data: await request('DELETE', path, config) }),
}

export default api

export const isValidMongoId = (id) =>
    typeof id === 'string' && /^[0-9a-fA-F]{24}$/.test(id.trim())

export const getAgentHealth = async () => request('GET', '/agent/health')

export const testShopifyConnection = async (shopDomain = null) => {
    const config = {}
    if (shopDomain) {
        config.headers = { 'X-Shop-Domain': shopDomain }
        config.params = { shop: shopDomain }
    }
    return request('GET', '/agent/shopify/test', config)
}

export const runCatalogAudit = async () => request('POST', '/agent/audit')

export const getProductSuggestions = async (productId) =>
    request('GET', `/agent/products/${encodeURIComponent(productId)}/suggestions`)

export const createDescriptionProposal = async (productId) =>
    request('POST', '/agent/proposals', { data: { product_id: productId } })

export const listProposals = async (params = {}) =>
    request('GET', '/agent/proposals', { params })

export const getDescriptionProposal = async (proposalId) =>
    request('GET', `/agent/proposals/${encodeURIComponent(proposalId)}`)

export const approveDescriptionProposal = async (proposalId, actionContext) =>
    request('POST', `/agent/proposals/${encodeURIComponent(proposalId)}/approve`, { data: actionContext })

export const rejectDescriptionProposal = async (proposalId, actionContext) =>
    request('POST', `/agent/proposals/${encodeURIComponent(proposalId)}/reject`, { data: actionContext })

export const verifyDescriptionProposal = async (proposalId, actionContext) =>
    request('POST', `/agent/proposals/${encodeURIComponent(proposalId)}/verify`, { data: actionContext })

export const sendAgentMessage = async (message, conversationId = null, options = {}) => {
    const validConvId = isValidMongoId(conversationId) ? conversationId.trim() : null
    const payload = {
        message,
        conversation_id: validConvId,
    }
    if (options.scope) payload.scope = options.scope
    if (options.product_ids && options.product_ids.length > 0) payload.product_ids = options.product_ids
    if (options.target_fields && options.target_fields.length > 0) payload.target_fields = options.target_fields

    return request('POST', '/agent-chat/message', { data: payload })
}

export const searchShopifyProducts = async (query = '') => {
    const data = await request('GET', '/agent-chat/products/search', { params: { query } })
    return data?.products || []
}

export const getConversationMessages = async (conversationId, limit = 50, options = {}) => {
    if (!isValidMongoId(conversationId)) {
        return { conversation_id: conversationId, messages: [] }
    }
    const params = { limit }
    if (options?.beforeId) params.before_id = options.beforeId
    if (options?.skip) params.skip = options.skip

    return request(
        'GET',
        `/agent-chat/conversations/${encodeURIComponent(conversationId.trim())}/messages`,
        { params, signal: options?.signal }
    )
}

export const deleteConversationMessage = async (conversationId, messageId) => {
    if (!isValidMongoId(conversationId) || !isValidMongoId(messageId)) {
        return { status: 'success', deleted: true, localOnly: true }
    }
    return request(
        'DELETE',
        `/agent-chat/conversations/${encodeURIComponent(conversationId.trim())}/messages/${encodeURIComponent(messageId.trim())}`
    )
}
export const deleteConversation = async (conversationId) => {
    if (!isValidMongoId(conversationId)) {
        return { status: 'success', deleted: true, localOnly: true }
    }
    return request(
        'DELETE',
        `/agent-chat/conversations/${encodeURIComponent(conversationId.trim())}`
    )
}
export const listStoreConversations = async (limit = 20) =>
    request('GET', '/agent-chat/conversations', { params: { limit } })

export const listStoreTasks = async (limit = 20) =>
    request('GET', '/agent-chat/tasks', { params: { limit } })

export const confirmAgentTask = async (taskId, approved, proposalId = null, proposalIds = null) => {
    const payload = { approved }
    if (taskId && taskId !== 'null' && taskId !== 'undefined') {
        payload.task_id = taskId
    }
    if (proposalId && proposalId !== 'null' && proposalId !== 'undefined') {
        payload.proposal_id = proposalId
    }
    if (Array.isArray(proposalIds) && proposalIds.length > 0) {
        payload.proposal_ids = proposalIds
    }
    return request('POST', '/agent-chat/confirm', { data: payload })
}

export const fetchNextBulkBatch = async (taskId, jobId = null, conversationId = null) => {
    const payload = {}
    if (taskId && taskId !== 'null' && taskId !== 'undefined') {
        payload.task_id = taskId
    }
    if (jobId && jobId !== 'null' && jobId !== 'undefined') {
        payload.job_id = jobId
    }
    if (isValidMongoId(conversationId)) {
        payload.conversation_id = conversationId.trim()
    }
    return request('POST', '/agent-chat/next-batch', { data: payload })
}

export const getActiveShopifyStore = async () =>
    request('GET', '/shopify/active-store')

export const listShopifyConnections = async (status = null) =>
    request('GET', '/shopify/connections', { params: { status: status || undefined } })

export const generateProductReport = async (productId, conversationId = null) => {
    return request('POST', '/report/product', {
        data: {
            product_id: productId,
            conversation_id: conversationId,
        },
    })
}

export const generateBulkReport = async (productIds, conversationId = null) => {
    return request('POST', '/report/bulk', {
        data: {
            product_ids: productIds,
            conversation_id: conversationId,
        },
    })
}

export const verifyShopifyStore = async (shopDomain) =>
    request('POST', `/shopify/connections/${encodeURIComponent(shopDomain)}/verify`)