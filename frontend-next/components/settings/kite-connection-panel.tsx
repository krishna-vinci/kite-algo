"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api/client";
import { dayAndTime, sentenceCase } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";

type LoginHealth = {
  connected: boolean;
  automation?: { enabled?: boolean };
  system_session?: { updated_at?: string | null };
  last_login?: { last_error?: string | null };
  scheduler?: { next_run?: string | null };
};

/** The app logs in to Kite by itself every morning. This says whether it worked. */
export function KiteConnectionPanel() {
  const now = useNow();
  const [leaving, setLeaving] = useState(false);
  const query = useQuery({
    queryKey: ["system", "broker-login-health"],
    queryFn: ({ signal }) => apiFetch<LoginHealth>("/api/system/broker-login-health", { signal }),
    refetchInterval: 300_000,
  });
  const health = query.data;

  async function logOut() {
    setLeaving(true);
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
      window.location.assign("/login");
    } catch {
      setLeaving(false);
      toast.error("Could not log out. Try again.");
    }
  }

  const rows = health
    ? [
        ["Kite", health.connected ? "Connected" : "Not connected"],
        ["Last login", sentenceCase(dayAndTime(health.system_session?.updated_at, now)) || "Not known"],
        [
          "Next login",
          health.automation?.enabled === false
            ? "Automatic login is off"
            : sentenceCase(dayAndTime(health.scheduler?.next_run, now)) || "Not known",
        ],
      ]
    : [];

  return (
    <div className="flex flex-col gap-8">
      <Section title="Kite login">
        <Surface>
          {query.isLoading ? (
            <LoadingRows rows={2} />
          ) : !health ? (
            <LoadError what="the Kite login" onRetry={() => void query.refetch()} />
          ) : (
            <dl className="divide-y">
              {rows.map(([label, value]) => (
                <div key={label} className="flex justify-between gap-6 px-4 py-2.5">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className={label === "Kite" ? (health.connected ? "text-gain" : "text-loss") : undefined}>
                    {value}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </Surface>
        {health && !health.connected && health.last_login?.last_error ? (
          <p className="mt-2 text-loss">The last login failed: {health.last_login.last_error}</p>
        ) : null}
        <p className="mt-2 text-muted-foreground">The app logs in to Kite by itself every morning. You do not need to do anything.</p>
      </Section>
      <Section title="This device">
        <Button variant="outline" onClick={() => void logOut()} disabled={leaving}>
          Log out of Kite Algo
        </Button>
        <p className="mt-2 text-muted-foreground">Strategies keep running after you log out.</p>
      </Section>
    </div>
  );
}
