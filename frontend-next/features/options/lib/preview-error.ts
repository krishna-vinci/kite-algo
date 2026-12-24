import { ApiClientError } from "@/lib/api/client";
import { hostedErrorMessage } from "@/features/strategies/lib/format";

/**
 * One sentence for a failed preview. The server answers with `{code, message}` for its own refusals and with a list of
 * validation errors (pydantic) for a malformed request; the list's first message is used, without its "Value error, " lead.
 */
export function previewErrorMessage(error: unknown): string {
  if (error instanceof ApiClientError) {
    const detail = (error.body as { detail?: unknown } | null)?.detail;
    if (Array.isArray(detail)) {
      const first = detail.find((item): item is { msg: string } => typeof (item as { msg?: unknown })?.msg === "string");
      if (first) return first.msg.replace(/^Value error,\s*/i, "");
    }
  }
  return hostedErrorMessage(error);
}
