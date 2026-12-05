/**
 * AI Agent Chat & Task Confirmation Service.
 *
 * Connects to /api/v1/agent-chat endpoints for natural language interactions.
 */

import {
    sendAgentMessage,
    confirmAgentTask,
    fetchNextBulkBatch,
    getConversationMessages,
    deleteConversationMessage,
    getAgentHealth,
    testShopifyConnection,
    generateProductReport,
    generateBulkReport,
} from './api'

export {
    sendAgentMessage,
    confirmAgentTask,
    fetchNextBulkBatch,
    getConversationMessages,
    deleteConversationMessage,
    getAgentHealth,
    testShopifyConnection,
    generateProductReport,
    generateBulkReport,
}