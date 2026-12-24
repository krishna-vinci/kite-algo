"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { useWorkspace } from "@/components/workspace/workspace-provider";
import { useRunDrawer } from "@/features/ideas/components/run-drawer";
import { DayView } from "@/features/journal/components/day-view";
import { istDate } from "@/features/journal/lib/ranges";

/**
 * The journal's day view: one trade for each strategy run, written by the app. Real money and practice are never mixed.
 * A link with `environment` and `trade_id` (from Ask Journal) opens that trade's drawer, but only in a mode the owner can see:
 * if the workspace is in the other mode, they are asked first.
 */
export default function JournalDayPage() {
  const searchParams = useSearchParams();
  const { selectedMode } = useWorkspace();
  const { openRun } = useRunDrawer();
  const date = searchParams?.get("date") ?? istDate(new Date());
  const workspace = selectedMode === "paper" ? "paper" : "live";
  const asked = searchParams?.get("environment");
  const linked = asked === "live" || asked === "paper" ? asked : null;
  const tradeId = searchParams?.get("trade_id") || null;
  const key = `${linked}|${date}|${tradeId}`;
  const [accepted, setAccepted] = useState<string | null>(null);
  const mismatch = linked !== null && linked !== workspace && accepted !== key;
  const environment = linked && !mismatch ? linked : workspace;
  const opened = useRef<string | null>(null);

  useEffect(() => {
    if (!tradeId || mismatch || opened.current === key) return;
    opened.current = key;
    openRun({ environment, date, tradeId });
  }, [tradeId, mismatch, key, environment, date, openRun]);

  return (
    <>
      {mismatch ? (
        <div role="alert" className="mb-4 flex flex-col items-start gap-2 rounded-xl border p-4 text-[13px]">
          <p>
            This link is for your <b>{linked}</b> journal, but your workspace is in <b>{workspace}</b> mode.
          </p>
          <button type="button" onClick={() => setAccepted(key)} className="rounded-md border px-2.5 py-1 font-medium hover:bg-secondary">
            Show the {linked} journal
          </button>
          <p className="text-xs text-muted-foreground">Your workspace mode stays {workspace}. Use the mode switch to change it.</p>
        </div>
      ) : null}
      {linked && !mismatch && linked !== workspace ? (
        <p role="status" className="mb-4 rounded-xl border p-3 text-[13px]">
          Showing the <b>{linked}</b> journal. Your workspace is in {workspace} mode.
        </p>
      ) : null}
      <DayView environment={environment} date={date} />
    </>
  );
}
