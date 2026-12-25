import type { Tool } from "@earendil-works/pi-ai";
import { randomBytes } from "node:crypto";
import { createModels } from "@earendil-works/pi-ai/models";
import { opencodeGoProvider } from "@earendil-works/pi-ai/providers/opencode-go";

const PROVIDER = "opencode-go";
export const DEFAULT_MODEL = "deepseek-v4.1-flash";

export const models = createModels();
models.setProvider(opencodeGoProvider());

export const jev = models.getModelOfType("classifier", PROVIDER, "jev-1.14");

// Separate per-model cooldowns. Only real requests can probe recovery. No timer or replay queue.
class ProviderHealth {
  private delay = 0;
  private retryAt = 0;
  private probing = false;

  get available() {
    return this.delay === 0;
  }

  async run<T extends { stopReason: string }>(signal: AbortSignal, send: () => Promise<T>): Promise<T> {
    if (this.probing || Date.now() < this.retryAt) throw Error("Model temporarily unavailable");
    const probe = !this.available;
    this.probing = probe;
    try {
      const reply = await send();
      if (reply.stopReason === "error" || reply.stopReason === "aborted") throw Error("Provider unavailable");
      // A reachable provider may return truncated or invalid content for an individual prompt.
      this.delay = this.retryAt = 0;
      return reply;
    } catch (error) {
      if (!signal.aborted || signal.reason?.name === "TimeoutError") {
        this.delay = Math.min(300_000, this.delay ? this.delay * 2 : 30_000);
        this.retryAt = Date.now() + this.delay;
      }
      throw error;
    } finally {
      if (probe) this.probing = false;
    }
  }
}

export const jevHealth = new ProviderHealth();
const chatHealth = new Map<string, ProviderHealth>();

function health(id: string) {
  let found = chatHealth.get(id);
  if (!found) chatHealth.set(id, found = new ProviderHealth());
  return found;
}

/** A configured chat model. Classifiers and unknown names give undefined, never a substitute. */
function chatModel(id: string) {
  return models.getModelOfType("classifier", PROVIDER, id) ? undefined : models.getModel(PROVIDER, id);
}

export const isChatModel = (value: unknown): value is string =>
  typeof value === "string" && chatModel(value) !== undefined;

/**
 * `models` lists what is configured, including a model that is cooling down, so a saved choice stays valid.
 * `chat` keeps its old meaning: the default model is usable now.
 */
export function capabilities() {
  const configured = Boolean(process.env.KITE_OPENCODE_GO_KEY);
  const ids = configured ? models.getModels(PROVIDER).map(({ id }) => id).filter(isChatModel) : [];
  const unavailable = ids.filter(id => !health(id).available);
  const default_model = ids.includes(DEFAULT_MODEL) ? DEFAULT_MODEL : null;
  return {
    chat: default_model !== null && health(DEFAULT_MODEL).available,
    jev: Boolean(jev && configured && jevHealth.available),
    models: ids,
    ...(unavailable.length ? { unavailable_models: unavailable } : {}),
    default_model,
  };
}

type Options = { signal: AbortSignal; sessionId: string; model?: string; maxTokens?: number };

// OpenCode Go requires a routing ID. Keep it independent of the owner and conversation.
export const once = (signal: AbortSignal, model?: string): Options =>
  ({ signal, sessionId: randomBytes(16).toString("hex"), model });

/** The SDK proposes calls. Only the signed-in Python service can perform a read. */
export async function completeTurn(systemPrompt: string, input: Record<string, unknown>, options: Options, tools?: Tool[]) {
  const { signal, sessionId, model = DEFAULT_MODEL, maxTokens = 1536 } = options;
  const apiKey = process.env.KITE_OPENCODE_GO_KEY;
  const chat = chatModel(model);
  if (!chat || !apiKey) throw Error("Chat model unavailable");
  // Reasoning can count against the same budget as the final text.
  const reply = await health(model).run(signal, () => models.completeSimple(chat, {
    systemPrompt,
    ...(tools?.length ? { tools } : {}),
    messages: [{ role: "user", content: JSON.stringify(input), timestamp: Date.now() }],
  }, { apiKey, reasoning: "low", maxTokens, maxRetries: 0, signal, sessionId }));
  if (reply.stopReason === "toolUse" && tools?.length) {
    const calls = reply.content.filter(part => part.type === "toolCall");
    if (!calls.length || calls.length > 3 || calls.some(call =>
      call.argumentsError !== undefined || call.namespace || !tools.some(tool => tool.name === call.name)
      || !call.arguments || Array.isArray(call.arguments) || typeof call.arguments !== "object")) {
      throw Error("Invalid public read");
    }
    return { calls };
  }
  if (reply.stopReason !== "stop" || reply.content.some(part => part.type === "toolCall")) {
    console.warn("Pi assistant incomplete response", reply.stopReason);
    throw Error("Incomplete interpretation");
  }
  return { text: reply.content.filter((part) => part.type === "text").map((part) => part.text).join("").trim() };
}

export async function completeText(systemPrompt: string, input: Record<string, unknown>, options: Options) {
  const result = await completeTurn(systemPrompt, input, options);
  if (result.text === undefined) throw Error("Expected text");
  return result.text;
}

export const parseJson = (raw: string) => JSON.parse(raw.replace(/^```(?:json)?\s*|\s*```$/g, ""));

export async function complete(systemPrompt: string, input: Record<string, unknown>, options: Options) {
  return parseJson(await completeText(systemPrompt, input, options));
}
