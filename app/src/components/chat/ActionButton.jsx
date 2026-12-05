/* eslint-disable react/prop-types */
import { Button } from "@shopify/polaris";

/**
 * Standardized ActionButton matching Shopify / ProductRank AI screenshot design:
 * - primary: Dark charcoal background, white text, rounded corners
 * - secondary: White background, subtle border, dark text
 * - success: Green appearance for approval and affirmative actions
 * - critical: Red appearance for rejection and destructive actions
 * - filter / chip / compact: Compact pill-like button for issue filters, scopes, and fields
 */
export function ActionButton({
  children,
  kind = "secondary", // 'primary' | 'secondary' | 'success' | 'critical' | 'filter'
  selected = false,
  size = "medium",
  icon,
  onClick,
  disabled = false,
  loading = false,
  fullWidth = false,
  accessibilityLabel,
}) {
  let variant = "secondary";
  let tone = undefined;

  switch (kind) {
    case "primary":
      variant = "primary";
      break;
    case "success":
      variant = "primary";
      tone = "success";
      break;
    case "critical":
      variant = "secondary";
      tone = "critical";
      break;
    case "filter":
      // If selected in filter/scope/field mode, highlight as primary dark charcoal
      variant = selected ? "primary" : "secondary";
      break;
    case "secondary":
    default:
      variant = "secondary";
      break;
  }

  return (
    <Button
      size={size}
      variant={variant}
      tone={tone}
      icon={icon}
      onClick={onClick}
      disabled={disabled}
      loading={loading}
      fullWidth={fullWidth}
      accessibilityLabel={accessibilityLabel}
      pressed={selected}
    >
      {children}
    </Button>
  );
}
