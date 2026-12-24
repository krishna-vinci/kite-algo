"use client";

/**
 * Save-only import of a `.kite.json` file into a NEW Practice setup. It never
 * runs, schedules or grants, and never attaches to a setup it did not create.
 */

import Link from "next/link";
import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { SdkDraftGuide } from "./sdk-draft-guide";
import { Panel } from "@/components/operator/panel";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ideaKeys } from "@/features/ideas/hooks/use-ideas";
import { ReadinessView, type ReadinessState } from "@/features/strategies/components/hosted-composer-parts";
import {
  isSameVersion,
  MAX_SDK_FILE_BYTES,
  parseSdkFile,
  type SdkImport,
} from "@/features/strategies/components/sdk-import";
import { hostedKeys } from "@/features/strategies/hooks/keys";
import { useHostedOptions } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { isModeSupported, PAPER_MODE } from "@/features/strategies/lib/modes";
import { ApiClientError } from "@/lib/api/client";
import {
  checkSourceReadiness,
  createHostedStrategy,
  createHostedVersion,
  fetchHostedVersions,
} from "@/lib/hosted-strategies/api";
import type { HostedVersion, SourceReadiness } from "@/lib/hosted-strategies/types";

type Classify = (source: string, result: SourceReadiness) => ReadinessState;

export function SdkImportPanel({ classify }: Readonly<{ classify: Classify }>) {
  const client = useQueryClient();
  const options = useHostedOptions().data;
  const [file, setFile] = useState<SdkImport | null>(null);
  const [name, setName] = useState("");
  const [readiness, setReadiness] = useState<ReadinessState>({ kind: "idle" });
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [strategyId, setStrategyId] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<HostedVersion | null>(null);
  const request = useRef(0);
  const saving = useRef(false);

  async function choose(chosen: File | undefined) {
    if (!chosen || saving.current) return;
    const current = ++request.current;
    setFile(null);
    setStrategyId(null);
    setReceipt(null);
    setMessage(null);
    setReadiness({ kind: "idle" });
    try {
      if (!chosen.name.toLowerCase().endsWith(".kite.json")) throw new Error("Choose a .kite.json file.");
      if (chosen.size > MAX_SDK_FILE_BYTES) throw new Error("That file is too large.");
      const parsed = await parseSdkFile(await chosen.text());
      if (request.current !== current) return;
      setFile(parsed);
      setName(chosen.name.slice(0, -".kite.json".length));
      setReadiness({ kind: "checking", source: parsed.source });
      const result = await checkSourceReadiness(parsed.source);
      if (request.current === current) setReadiness(classify(parsed.source, result));
    } catch (error) {
      if (request.current === current) {
        setReadiness({ kind: "idle" });
        setMessage(hostedErrorMessage(error));
      }
    }
  }

  /** Creates the version, reading back before any retry and after a lost response. */
  async function saveVersion(id: string, reviewed: SdkImport, retry: boolean): Promise<HostedVersion> {
    const readBack = async () => {
      const { versions } = await fetchHostedVersions(id);
      for (const row of versions) {
        if (await isSameVersion(row, id, reviewed)) return row;
      }
      if (versions.length > 0) {
        throw new Error("This setup holds a different version. Nothing more was saved. Check it in Strategies.");
      }
      return null;
    };
    if (retry) {
      const existing = await readBack();
      if (existing) return existing;
    }
    const payload = {
      source: reviewed.source,
      parameters_schema: reviewed.parameters_schema,
      capabilities: reviewed.capabilities,
      ...(reviewed.risk_policy ? { risk_policy: reviewed.risk_policy } : {}),
      sdk_payload: reviewed.sdk_payload,
      sdk_sha256: reviewed.sdk_sha256,
    };
    let version: HostedVersion;
    try {
      version = await createHostedVersion(id, payload);
    } catch (error) {
      const saved = await readBack();
      if (saved) return saved;
      throw error;
    }
    if (!(await isSameVersion(version, id, reviewed))) {
      throw new Error("The saved version does not match the reviewed file. Check it in Strategies.");
    }
    return version;
  }

  const paperOffered = isModeSupported(options, PAPER_MODE);
  const scopes = options?.account_scopes ?? [];
  const accountScope = scopes.find((scope) => scope.toLowerCase().includes("paper")) ?? scopes[0];
  const ready = readiness.kind === "ready";

  async function save() {
    if (!file || !ready || !name.trim() || !paperOffered || !accountScope || saving.current) return;
    saving.current = true;
    setBusy(true);
    setMessage(null);
    try {
      // The verdict on screen may be old: the runner has to be ready now.
      const current = classify(file.source, await checkSourceReadiness(file.source));
      setReadiness(current);
      if (current.kind !== "ready") return;
      let id = strategyId;
      if (!id) {
        try {
          const created = await createHostedStrategy({
            name: name.trim(),
            description: null,
            execution_mode: PAPER_MODE,
            job_kind: options?.job_kinds?.[0] ?? "finite",
            account_scope: accountScope,
            max_duration_s: 21600,
            progress_deadline_s: 600,
            stale_exit_policy: options?.stale_exit_policies?.[0] ?? "none",
          });
          id = created.strategy_id;
        } catch (error) {
          if (error instanceof ApiClientError && error.status === 409) {
            setMessage("That name is already taken. Nothing was changed. Choose another name.");
          } else {
            setMessage(
              `${hostedErrorMessage(error)} Check Strategies: an empty setup may have been created. The import will not attach to it.`,
            );
          }
          return;
        }
        setStrategyId(id);
      }
      setReceipt(await saveVersion(id, file, Boolean(strategyId)));
      void client.invalidateQueries({ queryKey: hostedKeys.strategies() });
      void client.invalidateQueries({ queryKey: ideaKeys.all });
    } catch (error) {
      setMessage(hostedErrorMessage(error));
    } finally {
      saving.current = false;
      setBusy(false);
    }
  }

  const imports = readiness.kind === "ready" ? readiness.result.imports : null;

  return (
    <Panel title="Import from your computer">
      <div className="flex flex-col gap-3 text-sm">
        <p className="text-muted-foreground">
          Choose a .kite.json file to review its code and permissions before saving a new Practice setup.
        </p>
        {!file ? <SdkDraftGuide /> : null}
        <Label htmlFor="sdk-file">Choose a .kite.json file</Label>
        <Input
          id="sdk-file"
          type="file"
          accept=".json,application/json"
          disabled={busy}
          onChange={(event) => {
            void choose(event.target.files?.[0]);
            event.target.value = "";
          }}
        />
        {file ? (
          <>
            <Label htmlFor="sdk-name">Setup name</Label>
            <Input
              id="sdk-name"
              value={name}
              disabled={busy || Boolean(strategyId)}
              onChange={(event) => setName(event.target.value)}
            />
            <p className="font-medium">Exact source</p>
            <pre aria-label="Imported source" tabIndex={0} className="max-h-64 overflow-auto rounded-md border p-3 text-xs">
              {file.source}
            </pre>
            <p>
              Permissions: read data {file.capabilities.data ? "yes" : "no"} · request trades{" "}
              {file.capabilities.trade ? "yes" : "no"} · alerts {file.capabilities.notify ? "yes" : "no"}
            </p>
            {file.capabilities.trade ? (
              <p className="text-muted-foreground">Permission to request trades gives no live trading approval.</p>
            ) : null}
            <p className="font-medium">Settings and risk policy</p>
            <pre className="max-h-48 overflow-auto rounded-md border p-3 text-xs">
              {JSON.stringify({ parameters_schema: file.parameters_schema, risk_policy: file.risk_policy }, null, 2)}
            </pre>
            {imports ? (
              <p>
                Dependencies:{" "}
                {[...imports.available, ...imports.optional_available].join(", ") || "no extra packages reported"}
              </p>
            ) : null}
            <p className="break-all">
              SHA-256: <code>{file.sdk_sha256}</code>
            </p>
            <ReadinessView state={readiness} stale={false} />
            {options && !paperOffered ? <p role="alert">Practice is not available right now.</p> : null}
          </>
        ) : null}
        {message ? (
          <p role="alert" className="text-destructive">
            {message}
          </p>
        ) : null}
        {receipt ? (
          <div role="status" className="break-all rounded-md border p-3">
            <p className="font-medium">
              Saved {name.trim()} as version v{receipt.version} in Practice.
            </p>
            <p>Version ID: {receipt.version_id}</p>
            <p>Source SHA-256: {receipt.source_sha256}</p>
            <p>Nothing was started, scheduled or approved. Each of those needs your separate authorization.</p>
            <Link href={`/strategies/${receipt.strategy_id}?tab=advanced#strategy-code`} className="underline">
              Open the saved setup
            </Link>
          </div>
        ) : file ? (
          <Button
            type="button"
            className="self-start"
            disabled={busy || !ready || !name.trim() || !paperOffered || !accountScope}
            onClick={() => void save()}
          >
            {busy ? "Saving…" : "Save imported version to Practice"}
          </Button>
        ) : null}
      </div>
    </Panel>
  );
}
