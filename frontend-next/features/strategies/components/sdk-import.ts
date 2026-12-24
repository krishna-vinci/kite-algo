/** Parser and identity checks for inert `.kite.json` (`kite-algo/v1`) files. Nothing here runs the source. */

import { versionCapabilities } from "@/features/strategies/lib/modes";
import type { HostedVersion } from "@/lib/hosted-strategies/types";

export const MAX_SDK_FILE_BYTES = 2 * 1024 * 1024;
const MAX_SOURCE_BYTES = 256 * 1024;

export type SdkImport = {
  source: string;
  parameters_schema: Record<string, unknown>;
  capabilities: { data: boolean; trade: boolean; notify: boolean };
  risk_policy: Record<string, unknown> | null;
  sdk_payload: string;
  sdk_sha256: string;
};

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function exactObject(value: unknown, keys: string[], label: string): Record<string, unknown> {
  if (!isObject(value) || Object.keys(value).sort().join() !== [...keys].sort().join()) {
    throw new Error(`${label} must have exactly these fields: ${keys.join(", ")}.`);
  }
  return value;
}

function parseJson(text: string, label: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(`${label} is not valid JSON.`);
  }
}

export async function sha256Hex(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function parseSdkFile(text: string): Promise<SdkImport> {
  const file = exactObject(parseJson(text, "The file"), ["format", "payload", "sha256"], "The file");
  const { format, payload, sha256 } = file;
  if (format !== "kite-algo/v1") throw new Error("The file format must be kite-algo/v1.");
  if (typeof payload !== "string" || typeof sha256 !== "string" || !/^[0-9a-f]{64}$/.test(sha256)) {
    throw new Error("The file needs a text payload and a lowercase SHA-256 digest.");
  }
  if ((await sha256Hex(payload)) !== sha256) {
    throw new Error("The digest does not match the payload. The file was changed or damaged.");
  }
  const body = exactObject(
    parseJson(payload, "The payload"),
    ["target", "source", "parameters_schema", "capabilities", "risk_policy"],
    "The payload",
  );
  const { target, source, parameters_schema, risk_policy } = body;
  if (target !== "hosted") throw new Error("Only files made for the hosted target can be imported.");
  if (typeof source !== "string" || !source.trim()) throw new Error("The source is missing.");
  if (new TextEncoder().encode(source).length > MAX_SOURCE_BYTES) {
    throw new Error(`The source is larger than ${MAX_SOURCE_BYTES / 1024} KB.`);
  }
  if (!isObject(parameters_schema)) throw new Error("parameters_schema must be an object.");
  const capabilities = exactObject(body.capabilities, ["data", "trade", "notify"], "capabilities");
  if (Object.values(capabilities).some((value) => typeof value !== "boolean")) {
    throw new Error("Each permission must be true or false.");
  }
  if (risk_policy !== null && !isObject(risk_policy)) {
    throw new Error("risk_policy must be an object or null.");
  }
  return {
    source,
    parameters_schema,
    capabilities: capabilities as SdkImport["capabilities"],
    risk_policy,
    sdk_payload: payload,
    sdk_sha256: sha256,
  };
}

/** Key order is not identity: JSON columns may return keys in another order. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (isObject(value)) {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value ?? null);
}

/** True only when a saved version is exactly what the reviewed file describes. */
export async function isSameVersion(
  row: HostedVersion,
  strategyId: string,
  file: SdkImport,
): Promise<boolean> {
  const granted = versionCapabilities(row);
  return (
    row.strategy_id === strategyId &&
    row.source === file.source &&
    row.source_sha256 === (await sha256Hex(file.source)) &&
    canonical(row.parameters_schema) === canonical(file.parameters_schema) &&
    canonical(granted) === canonical(file.capabilities) &&
    canonical(row.risk_policy ?? row.capabilities_snapshot?.risk_policy ?? null) ===
      canonical(file.risk_policy)
  );
}
