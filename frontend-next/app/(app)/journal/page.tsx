"use client";

import { useSearchParams } from "next/navigation";

import { useWorkspace } from "@/components/workspace/workspace-provider";
import { DayView } from "@/features/journal/components/day-view";
import { istDate } from "@/features/journal/lib/ranges";

/** The journal's day view: one trade for each strategy run, written by the app. Real money and practice are never mixed. */
export default function JournalDayPage() {
  const searchParams = useSearchParams();
  const { selectedMode } = useWorkspace();
  const date = searchParams?.get("date") ?? istDate(new Date());
  return <DayView environment={selectedMode === "paper" ? "paper" : "live"} date={date} />;
}
