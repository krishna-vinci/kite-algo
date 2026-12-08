"use client";

/**
 * Settings: what may trade with real money, and the account's loss limit.
 *
 * Switching a kind of trade on, or removing or raising the loss limit, asks
 * first. Switching one off never does, because selling is never blocked.
 */

import { useState } from "react";
import { toast } from "sonner";

import { LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  usePlatformLiveSettings,
  useUpdatePlatformLiveSettings,
} from "@/features/platform/hooks/use-platform-queries";
import { dayAndTime, rupees } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";
import type { PlatformLaneKey, PlatformLiveSettings } from "@/lib/platform/types";

const LANES: { key: PlatformLaneKey; label: string; help: string }[] = [
  { key: "cnc", label: "Delivery", help: "Buy shares with cash and keep them (CNC)." },
  { key: "mis", label: "Intraday", help: "Bought and sold the same day, with borrowed margin (MIS)." },
  { key: "futures", label: "Futures", help: "Losses can be larger than the margin you put up." },
  { key: "options", label: "Options", help: "Sold options can lose more than you receive." },
];

type Change = { lane: PlatformLaneKey; on: boolean } | { cap: number | null };

function LossLimit({
  settings,
  saving,
  onSave,
}: Readonly<{ settings: PlatformLiveSettings; saving: boolean; onSave: (cap: number | null) => void }>) {
  const current = settings.account_daily_loss_cap_inr ?? null;
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? (current == null ? "" : String(current));
  const value = Number(text.replaceAll(",", "").trim());
  const empty = text.trim() === "";
  const valid = empty ? current != null : Number.isFinite(value) && value > 0;
  const changed = empty ? current != null : value !== current;

  return (
    <form
      className="flex flex-wrap items-end gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && changed) onSave(empty ? null : value);
        setDraft(null);
      }}
    >
      <div className="grid gap-1.5">
        <Label htmlFor="account-loss-cap">Loss limit for a day (₹)</Label>
        <Input
          id="account-loss-cap"
          inputMode="decimal"
          className="w-48"
          placeholder="No limit"
          value={text}
          onChange={(event) => setDraft(event.target.value)}
          aria-describedby="account-loss-cap-help"
        />
      </div>
      <Button type="submit" variant="outline" disabled={!changed || !valid || saving}>
        {empty && current != null ? "Remove limit" : "Save limit"}
      </Button>
      <p id="account-loss-cap-help" className="w-full max-w-prose text-muted-foreground">
        When your Kite account is down this much in a day, no strategy can buy any more that day. They can still
        sell. {current == null ? "No limit is set now." : `The limit now is ${rupees(current)}.`}
      </p>
    </form>
  );
}

export function LiveTradingPanel() {
  const now = useNow();
  const query = usePlatformLiveSettings();
  const mutation = useUpdatePlatformLiveSettings();
  const [asking, setAsking] = useState<Change | null>(null);
  const settings = query.data;

  if (query.isLoading) {
    return (
      <Surface>
        <LoadingRows rows={4} />
      </Surface>
    );
  }
  if (!settings) {
    return (
      <Surface>
        <LoadError what="the real-money settings" onRetry={() => void query.refetch()} />
      </Surface>
    );
  }

  async function apply(change: Change) {
    if (!settings) return;
    const lanes = "lane" in change ? { ...settings.lanes, [change.lane]: change.on } : settings.lanes;
    try {
      await mutation.mutateAsync({
        lanes,
        ...("cap" in change ? { account_daily_loss_cap_inr: change.cap } : {}),
        reason: "Changed in Settings",
      });
      const lane = "lane" in change ? LANES.find((item) => item.key === change.lane) : null;
      toast.success(
        lane
          ? `${lane.label} with real money is ${"on" in change && change.on ? "on" : "off"}.`
          : "Loss limit saved.",
      );
    } catch {
      toast.error("It was not saved. Check the setting and try again.");
      void query.refetch();
    } finally {
      setAsking(null);
    }
  }

  function saveCap(cap: number | null) {
    const current = settings?.account_daily_loss_cap_inr ?? null;
    const looser = current != null && (cap == null || cap > current);
    if (looser) setAsking({ cap });
    else void apply({ cap });
  }

  const askingLane = asking && "lane" in asking ? LANES.find((item) => item.key === asking.lane) : null;

  return (
    <div className="flex flex-col gap-8">
      <Section title="What may trade with real money">
        {settings.live_enabled ? null : (
          <p className="mb-3 text-warn">
            Real-money trading is switched off on the server, so none of these has any effect now.
          </p>
        )}
        <Surface>
          <ul className="divide-y">
            {LANES.map((lane) => (
              <li key={lane.key}>
                <label className="flex cursor-pointer items-center justify-between gap-6 px-4 py-3">
                  <span>
                    <span className="font-medium">{lane.label}</span>
                    <span className="block text-muted-foreground">{lane.help}</span>
                  </span>
                  <Switch
                    checked={settings.lanes[lane.key]}
                    disabled={mutation.isPending}
                    onCheckedChange={(on) =>
                      on ? setAsking({ lane: lane.key, on }) : void apply({ lane: lane.key, on })
                    }
                    aria-label={`${lane.label} with real money`}
                    className="data-[state=checked]:bg-live"
                  />
                </label>
              </li>
            ))}
          </ul>
        </Surface>
        <p className="mt-2 text-muted-foreground">
          Switching one off stops new trades of that kind. Strategies can always sell what they hold.
        </p>
      </Section>

      <Section title="Account loss limit">
        <LossLimit settings={settings} saving={mutation.isPending} onSave={saveCap} />
      </Section>

      <p className="text-sm text-muted-foreground">
        Account {settings.account.scope.replace(/^kite:/, "")}
        {settings.account.allowed ? "" : ", not allowed to trade from this app"}. Last changed{" "}
        {settings.updated_at ? dayAndTime(settings.updated_at, now) : "never"}.
      </p>

      <Dialog open={asking !== null} onOpenChange={(open) => !open && setAsking(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {askingLane ? `Allow ${askingLane.label.toLowerCase()} trades with real money?` : "Allow larger losses?"}
            </DialogTitle>
            <DialogDescription>
              {askingLane
                ? `Strategies you approved for real money will be able to open new ${askingLane.label.toLowerCase()} trades in your Kite account. ${askingLane.help}`
                : asking && "cap" in asking
                  ? asking.cap == null
                    ? "Without a limit, strategies can keep buying however much the account loses in a day."
                    : `Strategies will be able to buy until the account is down ${rupees(asking.cap)} in a day.`
                  : ""}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAsking(null)}>
              Cancel
            </Button>
            <Button
              className="bg-live text-primary-foreground hover:bg-live/90"
              disabled={mutation.isPending}
              onClick={() => asking && void apply(asking)}
            >
              {askingLane ? `Allow ${askingLane.label.toLowerCase()}` : "Change limit"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
