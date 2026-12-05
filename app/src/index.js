/**
 * ProductRank AI Frontend Barrel Export
 */

export { AgentChatWorkspace } from "./components/chat/AgentChatWorkspace";
export { ChatHeader } from "./components/chat/ChatHeader";
export { MessageList } from "./components/chat/MessageList";
export { MessageItem } from "./components/chat/MessageItem";
export { MessageInput } from "./components/chat/MessageInput";
export { ProposalCard } from "./components/chat/ProposalCard";
export { TaskBanner } from "./components/chat/TaskBanner";
export { QuickActionChips } from "./components/chat/QuickActionChips";
export { ConversationList } from "./components/sidebar/ConversationList";
export { RulesDrawer } from "./components/rules/RulesDrawer";

export { useAgentChat } from "./hooks/useAgentChat";

export * as agentApi from "./api/agentChat";
export * as productApi from "./api/products";
export * as proposalApi from "./api/proposals";
export { apiClient } from "./api/client";
