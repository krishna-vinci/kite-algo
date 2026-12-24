"use client";

/**
 * Settings: what may trade with real money, and the account's loss limit.
 *
 * Switching a kind of trade on, or removing or raising the loss limit, asks
 * first. Switching one off keeps the existing exit controls active.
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
import type { AccountLossMode, PlatformLaneKey, PlatformLiveSettings } from "@/lib/platform/types";

const LANES: { key: PlatformLaneKey; label: string; help: string }[] = [
  { key: "cnc", label: "Delivery", help: "Buy shares with cash and keep them (CNC)." },
  { key: "mis", label: "Intraday", help: "Bought and sold the same day, with borrowed margin (MIS)." },
  { key: "futures", label: "Futures", help: "Losses can be larger than the margin you put up." },
  { key: "options", label: "Options", help: "Sold options can lose more than you receive." },
];

const LOSS_MODES: Record<AccountLossMode, { label: string; help: string }> = {
  disabled: { label: "Disabled", help: "The account loss policy takes no action." },
  alert_only: { label: "Alert only", help: "Send an alert when the account reaches this loss. Strategy permissions stay in effect." },
  automatic: { label: "Automatic intervention", help: "Block new exposure if the threshold is reached or account P&L is unavailable. Existing exits stay active." },
};
type LossChange = { mode: AccountLossMode; cap: number | null; previousMode: AccountLossMode; previousCap: number | null };
type Change = { lane: PlatformLaneKey; on: boolean } | { cap: number | null } | LossChange;

function isAccountLossMode(mode: unknown): mode is AccountLossMode {
  return mode === "disabled" || mode === "alert_only" || mode === "automatic";
}

function AccountLossPolicy({
  mode, cap, saving, onSave,
}: Readonly<{ mode: AccountLossMode; cap: number | null; saving: boolean; onSave: (change: LossChange) => void }>) {
  const [selected, setSelected] = useState(mode);
  const [threshold, setThreshold] = useState(cap === null ? "" : String(cap));
  const text = threshold.trim().replaceAll(",", "");
  const value = Number(text);
  const disabled = selected === "disabled";
  const nextCap = disabled ? null : value;
  const valid = disabled || (/^\d+(\.\d{1,2})?$/.test(text) && Number.isFinite(value));
  const changed = selected !== mode || nextCap !== cap;

  return (
    <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
      event.preventDefault();
      if (valid && changed && !saving) onSave({ mode: selected, cap: nextCap, previousMode: mode, previousCap: cap });
    }}>
      <div className="grid gap-1.5">
        <Label htmlFor="account-loss-mode">Account loss response</Label>
        <select id="account-loss-mode" value={selected} disabled={saving} className="h-9 rounded-md border bg-background px-3"
          onChange={(event) => {
            if (isAccountLossMode(event.target.value)) setSelected(event.target.value);
          }}>
          {Object.entries(LOSS_MODES).map(([key, value]) => <option key={key} value={key}>{value.label}</option>)}
        </select>
      </div>
      {!disabled ? (
        <div className="grid gap-1.5">
          <Label htmlFor="account-loss-cap">Loss limit for a day (₹)</Label>
          <Input id="account-loss-cap" inputMode="decimal" className="w-48" value={threshold} disabled={saving}
            onChange={(event) => setThreshold(event.target.value)} />
        </div>
      ) : null}
      <Button type="submit" variant="outline" disabled={!changed || !valid || saving}>Save loss policy</Button>
      <p className="w-full max-w-prose text-muted-foreground">{LOSS_MODES[selected].help}</p>
    </form>
  );
}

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
        When your Kite account is down this much in a day, the limit blocks new buying. Existing exit controls stay
        active. {current == null ? "No limit is set now." : `The limit now is ${rupees(current)}.`}
      </p>
    </form>
  );
}

export function LiveTradingPanel() {
  const now = useNow();
  const query = usePlatformLiveSettings();
  const mutation = useUpdatePlatformLiveSettings();
  const [confirmation, setConfirmation] = useState<{ change: Change; version: string | null } | null>(null);
  const asking = confirmation?.change ?? null;
  function setAsking(change: Change | null) {
    setConfirmation(change ? { change, version: query.data?.updated_at ?? null } : null);
  }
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
    if (!settings || query.isError || query.isFetching || mutation.isPending) return;
    if ("mode" in change &&
      (settings.account_daily_loss_mode !== change.previousMode ||
        (settings.account_daily_loss_cap_inr ?? null) !== change.previousCap)) {
      toast.error("The account loss policy changed. Review the current setting.");
      setAsking(null);
      return;
    }
    const lanes = "lane" in change ? { ...settings.lanes, [change.lane]: change.on } : settings.lanes;
    try {
      await mutation.mutateAsync({
        expected_updated_at: confirmation ? confirmation.version : settings.updated_at,
        lanes,
        ...("cap" in change ? { account_daily_loss_cap_inr: change.cap } : {}),
        ...("mode" in change ? { account_daily_loss_mode: change.mode } : {}),
        reason: "Changed in Settings",
      });
      const lane = "lane" in change ? LANES.find((item) => item.key === change.lane) : null;
      toast.success(
        lane
          ? `${lane.label} with real money is ${"on" in change && change.on ? "on" : "off"}.`
          : "mode" in change ? "Loss policy saved." : "Loss limit saved.",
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
  const askingMode = asking && "mode" in asking && isAccountLossMode(asking.mode) ? asking.mode : null;
  const mode = settings.account_daily_loss_mode;
  const cap = settings.account_daily_loss_cap_inr ?? null;
  const saving = mutation.isPending || query.isFetching || query.isError;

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
                    disabled={saving}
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
          Switching a lane off blocks new exposure. Existing exit controls stay active.
        </p>
      </Section>

      <Section title="Account loss limit">
        {isAccountLossMode(mode) ? (
          <AccountLossPolicy key={`${mode}:${cap}`} mode={mode} cap={cap} saving={saving} onSave={(change) => {
            if (change.mode !== mode || (cap !== null && (change.cap === null || change.cap > cap))) setAsking(change);
            else void apply(change);
          }} />
        ) : mode === undefined ? (
          <LossLimit settings={settings} saving={saving} onSave={saveCap} />
        ) : (
          <p role="status" className="text-warn">The server could not read the account loss policy. Refresh before changing it.</p>
        )}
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
              {askingLane ? `Allow ${askingLane.label.toLowerCase()} trades with real money?`
                : askingMode ? `Use ${LOSS_MODES[askingMode].label.toLowerCase()}?` : "Allow larger losses?"}
            </DialogTitle>
            <DialogDescription>
              {askingLane
                ? `Strategies you approved for real money will be able to open new ${askingLane.label.toLowerCase()} trades in your Kite account. ${askingLane.help}`
                : askingMode && asking && "cap" in asking
                  ? `${LOSS_MODES[askingMode].help}${asking.cap === null ? "" : ` Threshold ${rupees(asking.cap)}.`}`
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
              disabled={saving}
              onClick={() => asking && void apply(asking)}
            >
              {askingLane ? `Allow ${askingLane.label.toLowerCase()}` : askingMode ? "Confirm loss policy" : "Change limit"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
