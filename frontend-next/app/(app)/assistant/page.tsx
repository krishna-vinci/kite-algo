import { Suspense } from "react";

import { AssistantHome } from "@/features/assistant/components/assistant-home";

export const metadata = { title: "Assistant" };

/** Today, Chat, Workflows, Tools and Memory. The assistant is absent for accounts where it is disabled. */
export default function AssistantPage() {
  return (
    <Suspense fallback={<p role="status" className="text-[13px] text-muted-foreground">Loading…</p>}>
      <AssistantHome />
    </Suspense>
  );
}
