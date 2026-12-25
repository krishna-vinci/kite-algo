"use client";

import { AlertsScopeGate } from "@/features/alerts/components/alerts-scope-gate";
import { ScanForm } from "@/features/alerts/components/scan-form";

export default function NewScanPage() {
  return <AlertsScopeGate>{(scope) => <ScanForm scope={scope} />}</AlertsScopeGate>;
}
