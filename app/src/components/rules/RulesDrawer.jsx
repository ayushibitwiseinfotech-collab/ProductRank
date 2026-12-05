/* eslint-disable react/prop-types */
import { useState } from "react";
import {
  Modal,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  TextField,
  Select,
  Divider,
  Box,
  Badge,
  Banner,
  Icon,
} from "@shopify/polaris";
import {
  PlusIcon,
  CheckCircleIcon,
  CheckIcon,
  DeleteIcon,
  EditIcon,
  XIcon,
  InfoIcon,
} from "@shopify/polaris-icons";
import {
  createMerchantRule,
  updateMerchantRule,
  deleteMerchantRule,
} from "../../api/agentChat";
import { ActionButton } from "../chat/ActionButton";
import { buildMerchantRuleViewModel } from "../../utils/ruleMetadata";

export const RULE_CATEGORIES = [
  { label: "Product Title Rules", value: "title" },
  { label: "Product Description Rules", value: "description" },
  { label: "SEO Rules", value: "seo" },
  { label: "Brand Voice Rules", value: "brand_voice" },
  { label: "Image Guidelines", value: "image" },
  { label: "General Store Rules", value: "general" },
];

function getCategoryLabel(value) {
  const found = RULE_CATEGORIES.find((c) => c.value === value);
  return found ? found.label : "General Store Rules";
}

export function RulesDrawer({ open, onClose, rules = [], onToggleRule, onRefreshRules }) {
  const [newRuleText, setNewRuleText] = useState("");
  const [newCategory, setNewCategory] = useState("general");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [feedback, setFeedback] = useState(null);

  const [editingRuleId, setEditingRuleId] = useState(null);
  const [editRuleText, setEditRuleText] = useState("");
  const [editCategory, setEditCategory] = useState("general");

  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [confirmDisableId, setConfirmDisableId] = useState(null);
  const [busyRuleId, setBusyRuleId] = useState(null);

  const handleAddRule = async () => {
    const text = newRuleText.trim();
    if (!text) return;

    if (text.length < 3) {
      setFeedback({ tone: "critical", text: "Rule must be at least 3 characters long." });
      return;
    }

    const isDuplicate = rules.some(
      (r) => (r.rule_text || r.text || "").trim().toLowerCase() === text.toLowerCase()
    );
    if (isDuplicate) {
      setFeedback({ tone: "warning", text: "This rule already exists for your store." });
      return;
    }

    setIsSubmitting(true);
    setFeedback(null);
    try {
      await createMerchantRule({
        rule_text: text,
        category: newCategory,
        is_active: true,
      });
      setNewRuleText("");
      setFeedback({ tone: "success", text: "Store guideline added and activated." });
      await onRefreshRules?.();
    } catch (err) {
      setFeedback({
        tone: "critical",
        text: err?.message || "Failed to add store guideline.",
      });
    } finally {
      setIsSubmitting(false);
    }
  };

  const startEdit = (rule) => {
    const id = rule.rule_id || rule.id || rule._id;
    setEditingRuleId(id);
    setEditRuleText(rule.rule_text || rule.text || "");
    setEditCategory(rule.category || "general");
    setFeedback(null);
  };

  const handleSaveEdit = async (ruleId) => {
    const clean = editRuleText.trim();
    if (clean.length < 3) {
      setFeedback({ tone: "critical", text: "Rule must be at least 3 characters long." });
      return;
    }
    setBusyRuleId(ruleId);
    setFeedback(null);
    try {
      await updateMerchantRule(ruleId, {
        rule_text: clean,
        category: editCategory,
      });
      setEditingRuleId(null);
      setFeedback({ tone: "success", text: "Store guideline updated." });
      await onRefreshRules?.();
    } catch (err) {
      setFeedback({
        tone: "critical",
        text: err?.message || "Failed to update store guideline.",
      });
    } finally {
      setBusyRuleId(null);
    }
  };

  const handleConfirmDelete = async (ruleId) => {
    setBusyRuleId(ruleId);
    setFeedback(null);
    try {
      await deleteMerchantRule(ruleId);
      setConfirmDeleteId(null);
      setFeedback({ tone: "success", text: "Store guideline deleted." });
      await onRefreshRules?.();
    } catch (err) {
      setFeedback({
        tone: "critical",
        text: err?.message || "Failed to delete store guideline.",
      });
    } finally {
      setBusyRuleId(null);
    }
  };

  const handleToggle = async (vm) => {
    if (!vm.isConfigurable || !onToggleRule) return;
    if (vm.status.isActive && confirmDisableId !== vm.ruleId) {
      setConfirmDisableId(vm.ruleId);
      setFeedback(null);
      return;
    }
    setBusyRuleId(vm.ruleId);
    setConfirmDisableId(null);
    setFeedback(null);
    try {
      const ok = await onToggleRule(vm.ruleId, !vm.status.isActive);
      if (ok !== false) {
        setFeedback({
          tone: "success",
          text: `${vm.displayName} is now ${!vm.status.isActive ? "Active" : "Inactive"}.`,
        });
        await onRefreshRules?.();
      } else {
        setFeedback({
          tone: "critical",
          text: `Failed to update ${vm.displayName}. Please try again.`,
        });
      }
    } catch (err) {
      setFeedback({
        tone: "critical",
        text: err?.message || `Failed to update ${vm.displayName}.`,
      });
    } finally {
      setBusyRuleId(null);
    }
  };

  const activeCount = rules.filter((r) => r.is_active !== false).length;

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Store Guidelines & Agent Rules"
      size="large"
      primaryAction={{
        content: "Done",
        onAction: onClose,
      }}
    >
      <Modal.Section>
        <BlockStack gap="400">
          <Text variant="bodyMd" tone="subdued">
            Store Guidelines allow you to define instructions that ProductRank AI must follow when analyzing products, generating descriptions, recommending SEO improvements, and modifying product content.
          </Text>

          <Box padding="250" background="bg-surface-info-subdued" borderRadius="200">
            <InlineStack gap="150" blockAlign="start">
              <Icon source={InfoIcon} tone="info" />
              <Text variant="bodyXs" tone="subdued">
                <strong>Where rules are applied:</strong> Active rules are strictly isolated to your Shopify store and automatically enforced during product audits, description rewriting, SEO title & meta description generation, and image recommendations.
              </Text>
            </InlineStack>
          </Box>

          {feedback && (
            <Banner tone={feedback.tone} onDismiss={() => setFeedback(null)}>
              {feedback.text}
            </Banner>
          )}

          {/* Add Rule Form */}
          <Box padding="300" background="bg-surface-secondary" borderRadius="200">
            <BlockStack gap="250">
              <Text variant="headingSm" as="h4">
                Add New Store Guideline
              </Text>
              <Select
                label="Rule Category"
                options={RULE_CATEGORIES}
                value={newCategory}
                onChange={setNewCategory}
                disabled={isSubmitting}
              />
              <InlineGrid columns={{ xs: "1fr auto" }} gap="200" alignItems="end">
                <TextField
                  label="Guideline Instruction"
                  placeholder="e.g., Never use superlatives such as Best or Number One."
                  value={newRuleText}
                  onChange={setNewRuleText}
                  autoComplete="off"
                  disabled={isSubmitting}
                />
                <ActionButton
                  kind="primary"
                  icon={PlusIcon}
                  onClick={handleAddRule}
                  disabled={!newRuleText.trim() || isSubmitting}
                  loading={isSubmitting}
                >
                  Add Rule
                </ActionButton>
              </InlineGrid>
            </BlockStack>
          </Box>

          <Divider />

          {/* Existing Rules List */}
          <BlockStack gap="250">
            <InlineStack align="space-between" blockAlign="center">
              <Text variant="headingSm" as="h4">
                Store Rules ({rules.length})
              </Text>
              <Badge tone="success">{activeCount} Active</Badge>
            </InlineStack>

            {rules.length === 0 ? (
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <Text variant="bodySm" tone="subdued">
                  No custom store guidelines defined yet. Add a rule above to customize how ProductRank AI writes and optimizes your catalog.
                </Text>
              </Box>
            ) : (
              <BlockStack gap="250">
                {rules.map((rule, idx) => {
                  const vm = buildMerchantRuleViewModel(rule);
                  const ruleId = vm.ruleId || `rule-${idx}`;
                  const isEnabled = vm.status.isActive;
                  const isEditing = editingRuleId === ruleId;
                  const isConfirmingDelete = confirmDeleteId === ruleId;
                  const isConfirmingDisable = confirmDisableId === ruleId;
                  const isBusy = busyRuleId === ruleId;

                  return (
                    <Box
                      key={ruleId}
                      padding="300"
                      background="bg-surface-secondary"
                      borderRadius="200"
                      borderWidth="025"
                      borderColor="border"
                    >
                      {isEditing ? (
                        <BlockStack gap="200">
                          <Select
                            label="Category"
                            options={RULE_CATEGORIES}
                            value={editCategory}
                            onChange={setEditCategory}
                            disabled={isBusy}
                          />
                          <TextField
                            label="Rule Text"
                            value={editRuleText}
                            onChange={setEditRuleText}
                            autoComplete="off"
                            disabled={isBusy}
                          />
                          <InlineStack gap="200">
                            <ActionButton
                              size="slim"
                              kind="primary"
                              loading={isBusy}
                              onClick={() => handleSaveEdit(ruleId)}
                            >
                              Save
                            </ActionButton>
                            <ActionButton
                              size="slim"
                              kind="secondary"
                              icon={XIcon}
                              disabled={isBusy}
                              onClick={() => setEditingRuleId(null)}
                            >
                              Cancel
                            </ActionButton>
                          </InlineStack>
                        </BlockStack>
                      ) : isConfirmingDelete ? (
                        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                          <Text variant="bodySm" tone="critical" fontWeight="semibold">
                            Delete this guideline permanently?
                          </Text>
                          <InlineStack gap="150">
                            <ActionButton
                              size="slim"
                              kind="critical"
                              loading={isBusy}
                              onClick={() => handleConfirmDelete(ruleId)}
                            >
                              Confirm Delete
                            </ActionButton>
                            <ActionButton
                              size="slim"
                              kind="secondary"
                              disabled={isBusy}
                              onClick={() => setConfirmDeleteId(null)}
                            >
                              Cancel
                            </ActionButton>
                          </InlineStack>
                        </InlineStack>
                      ) : isConfirmingDisable ? (
                        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                          <Text variant="bodySm" tone="critical" fontWeight="semibold">
                            Disable {vm.displayName}? It will no longer guide AI proposals.
                          </Text>
                          <InlineStack gap="150">
                            <ActionButton
                              size="slim"
                              kind="critical"
                              loading={isBusy}
                              onClick={() => handleToggle(vm)}
                            >
                              Confirm Disable
                            </ActionButton>
                            <ActionButton
                              size="slim"
                              kind="secondary"
                              disabled={isBusy}
                              onClick={() => setConfirmDisableId(null)}
                            >
                              Cancel
                            </ActionButton>
                          </InlineStack>
                        </InlineStack>
                      ) : (
                        <BlockStack gap="200">
                          <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                            <InlineStack gap="150" blockAlign="center" wrap>
                              <Icon source={CheckCircleIcon} tone={isEnabled ? "success" : "subdued"} />
                              <Text variant="bodyMd" fontWeight="semibold">
                                {vm.displayName}
                              </Text>
                              <Badge size="small" tone="info">
                                {getCategoryLabel(rule.category)}
                              </Badge>
                              <Badge size="small" tone={vm.status.tone}>
                                {vm.status.label}
                              </Badge>
                            </InlineStack>

                            {vm.createdLabel && (
                              <Text variant="bodyXs" tone="subdued">
                                {vm.createdLabel}
                              </Text>
                            )}
                          </InlineStack>

                          <Text
                            variant="bodySm"
                            tone={isEnabled ? "base" : "subdued"}
                          >
                            {vm.description}
                          </Text>

                          <Divider />

                          <BlockStack gap="100">
                            <Text variant="bodyXs" tone="subdued">
                              <strong>Where it applies:</strong> {vm.appliesTo.join(", ")}
                            </Text>
                            <Text variant="bodyXs" tone="subdued">
                              <strong>When it runs:</strong> {vm.whenItRuns}
                            </Text>
                            <Text variant="bodyXs" tone="subdued">
                              <strong>Implementation area:</strong> {vm.implementationArea}
                            </Text>
                          </BlockStack>

                          {vm.isConfigurable && (
                            <InlineStack gap="150" blockAlign="center" wrap>
                              <ActionButton
                                size="slim"
                                kind={isEnabled ? "secondary" : "primary"}
                                icon={CheckIcon}
                                loading={isBusy}
                                disabled={isBusy}
                                onClick={() => handleToggle(vm)}
                              >
                                {isEnabled ? "Disable" : "Enable"}
                              </ActionButton>

                              <ActionButton
                                size="slim"
                                kind="secondary"
                                icon={EditIcon}
                                disabled={isBusy}
                                accessibilityLabel={`Edit ${vm.displayName}`}
                                onClick={() => startEdit(rule)}
                              >
                                Edit
                              </ActionButton>

                              <ActionButton
                                size="slim"
                                kind="critical"
                                icon={DeleteIcon}
                                disabled={isBusy}
                                accessibilityLabel={`Delete ${vm.displayName}`}
                                onClick={() => setConfirmDeleteId(ruleId)}
                              >
                                Delete
                              </ActionButton>
                            </InlineStack>
                          )}
                        </BlockStack>
                      )}
                    </Box>
                  );
                })}
              </BlockStack>
            )}
          </BlockStack>
        </BlockStack>
      </Modal.Section>
    </Modal>
  );
}
