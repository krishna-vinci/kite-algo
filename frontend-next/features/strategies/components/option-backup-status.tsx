import type { OptionBackupProtection } from "@/lib/hosted-strategies/types";

function backupStatus(protection: OptionBackupProtection | null | undefined) {
  switch (protection?.state) {
    case "server_only":
      if (protection.reason === "trigger_reconciled") return "Kite alert triggered and retired. Run closed in platform records.";
      return protection.reason === "paper_run" ? "Paper simulation. No Kite backup." : "Server only. No confirmed Kite backup.";
    case "triggered":
      return protection.reason === "residual_exit_pending" ? "Kite alert triggered. Remaining exit pending."
        : "Kite alert triggered. Exit reconciliation pending.";
    case "retiring":
      return "Kite alert retirement unconfirmed.";
    case "unverified":
      return protection.reason === "readback_overdue" ? "Kite backup check is overdue." : "Kite backup unverified.";
    default:
      return "Backup status unavailable.";
  }
}

export function OptionBackupStatus({ protection }: Readonly<{ protection: OptionBackupProtection | null | undefined }>) {
  return <span>{backupStatus(protection)}</span>;
}
