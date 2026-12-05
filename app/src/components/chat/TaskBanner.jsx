/* eslint-disable react/prop-types */
import { Banner, BlockStack, InlineStack, Text } from "@shopify/polaris";
import { Clock, CheckCircle2, AlertTriangle, ArrowRight, XCircle } from "lucide-react";
import { ActionButton } from "./ActionButton";

export function TaskBanner({ task, onApprove, onReject, isLoading }) {
  if (!task) return null;

  const status = task.status || "in_progress";
  const taskId = task.task_id;
  const taskType = task.task_type || "Autonomous Task";
  const formattedType = String(taskType).replace(/_/g, " ").toUpperCase();

  const isAwaiting = status === "awaiting_merchant_approval";
  const isCompleted = status === "completed";

  let tone = "info";
  if (isAwaiting) tone = "warning";
  if (isCompleted) tone = "success";

  return (
    <Banner
      title={`${formattedType} ${status.replace(/_/g, " ")}`}
      tone={tone}
      icon={isAwaiting ? AlertTriangle : isCompleted ? CheckCircle2 : Clock}
    >
      <BlockStack gap="200">
        <Text variant="bodySm">
          Task ID: <code>{taskId}</code>
        </Text>

        {isAwaiting && (
          <InlineStack gap="200" align="end" wrap>
            <ActionButton
              size="slim"
              kind="secondary"
              icon={<ArrowRight size={14} />}
              disabled={isLoading}
              onClick={() => {}}
            >
              Continue
            </ActionButton>

            <ActionButton
              size="slim"
              kind="critical"
              icon={<XCircle size={14} />}
              disabled={isLoading}
              onClick={() => onReject({ taskId, approved: false })}
            >
              Reject
            </ActionButton>

            <ActionButton
              size="slim"
              kind="success"
              icon={<CheckCircle2 size={14} />}
              loading={isLoading}
              disabled={isLoading}
              onClick={() => onApprove({ taskId, approved: true })}
            >
              Approve
            </ActionButton>
          </InlineStack>
        )}
      </BlockStack>
    </Banner>
  );
}
