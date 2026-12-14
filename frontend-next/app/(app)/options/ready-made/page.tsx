import { redirect } from "next/navigation";

import { readyMadeRedirect } from "@/features/options/lib/redirect";

/** The ready-made trades now live in the Options page builder. */
export default async function ReadyMadeOptionsPage({ searchParams }: Readonly<{ searchParams: Promise<Record<string, string | string[] | undefined>> }>) {
  redirect(readyMadeRedirect(await searchParams));
}
