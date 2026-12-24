import { randomBytes } from "node:crypto";
import { createModels } from "@earendil-works/pi-ai/models";
import { opencodeGoProvider } from "@earendil-works/pi-ai/providers/opencode-go";

import { intents, newsTriage, notebookPeriods, notebookSchedules, notebookSections, skill, tools } from "./skills";

const models = createModels();
models.setProvider(opencodeGoProvider());

const chat = models.getModel("opencode-go", "deepseek-v4.1-flash");
const jev = models.getModelOfType("classifier", "opencode-go", "jev-1.14");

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

const deepseekHealth = new ProviderHealth();
const jevHealth = new ProviderHealth();

export function capabilities() {
  return {
    chat: Boolean(chat && process.env.KITE_OPENCODE_GO_KEY && deepseekHealth.available),
    jev: Boolean(jev && process.env.KITE_OPENCODE_GO_KEY && jevHealth.available),
  };
}

/** One JSON reply from a fixed prompt. The model gets no tools and no other context. */
async function complete(systemPrompt: string, input: Record<string, unknown>, options: { signal: AbortSignal; sessionId?: string }) {
  const apiKey = process.env.KITE_OPENCODE_GO_KEY;
  if (!chat || !apiKey) throw Error("DeepSeek unavailable");
  // DeepSeek counts reasoning against the same budget as the final JSON.
  const reply = await deepseekHealth.run(options.signal, () => models.completeSimple(chat, {
    systemPrompt,
    messages: [{ role: "user", content: JSON.stringify(input), timestamp: Date.now() }],
  }, { apiKey, reasoning: "low", maxTokens: 1536, maxRetries: 0, ...options }));
  if (reply.stopReason !== "stop") {
    console.warn("Pi assistant incomplete response", reply.stopReason);
    throw Error("Incomplete interpretation");
  }
  const raw = reply.content.filter((part) => part.type === "text").map((part) => part.text).join("");
  return JSON.parse(raw.trim().replace(/^```(?:json)?\s*|\s*```$/g, ""));
}

// OpenCode Go requires a routing ID. Keep it independent of the owner and conversation.
const once = (signal: AbortSignal) => ({ signal, sessionId: randomBytes(16).toString("hex") });

export function interpret(input: Record<string, unknown>, signal: AbortSignal, sessionId: string) {
  return complete(skill("market_question", String(input.text ?? "")), input, { signal, sessionId });
}

type Fact = { id: string; type: string; text: string };

export function isFact(value: unknown): value is Fact {
  if (typeof value !== "object" || !value || Object.keys(value).length !== 3) return false;
  const { id, type, text } = value as Partial<Fact>;
  return typeof id === "string" && /^f\d{1,2}$/.test(id) &&
    typeof type === "string" && /^[a-z_]{1,32}$/.test(type) &&
    typeof text === "string" && text.trim().length > 0 && text.length <= 160;
}

export async function explain(question: string, facts: Fact[], signal: AbortSignal) {
  const reply = await complete(
    skill("evidence_explanation", facts.map(f => f.type).join(" ")), { question, facts }, once(signal),
  );
  const { focus, lead, support } = reply ?? {};
  const ids = new Set(facts.map(f => f.id));
  if (!["overview", "drivers", "contrast", "breadth", "unanswerable"].includes(focus) ||
      Object.keys(reply).length !== 3 || !ids.has(lead) || !Array.isArray(support) ||
      support.length > 2 || !support.every(id => ids.has(id)) ||
      new Set([lead, ...support]).size !== 1 + support.length) throw Error("Invalid evidence selection");
  return { focus, lead, support };
}

export const isIntent = (value: unknown): value is keyof typeof intents =>
  typeof value === "string" && Object.hasOwn(intents, value);

const claim = /\b(?:i|you|your|yours|we|our|my|me|buy|sell|should|must|recommend\w*|consider|avoid|will|predict\w*|forecast\w*|guarantee\w*|today|yesterday|tomorrow|currently|now|click|visit|run|http\w*|www|percent|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|lakh|crore|(?:the|this|that) (?:strategy|position|trade|holding|account|run)s?|it (?:bought|sold|entered|exited|held|traded|lost|made))\b/i;

/** General ideas only: anything that looks like a figure, link, claim or advice is dropped, not repaired. */
function general(note: unknown): string {
  if (typeof note !== "string" || note.length > 320) return "";
  return /^[A-Z](?:[A-Za-z&,;:'() -]|[.](?= |$))*[.]$/.test(note) && !claim.test(note) ? note : "";
}

export async function planStrategy(input: { text: string; previous: string | null; previous_text: string | null }, signal: AbortSignal) {
  const reply = await complete(
    skill("strategy_review", `${input.text} ${input.previous_text ?? ""}`), input, once(signal),
  );
  const found: unknown = reply?.intents;
  if (!Array.isArray(found) || found.length < 1 || found.length > 3 || !found.every(isIntent)) throw Error("Unknown intent");
  return { intents: [...new Set(found)], explanation: general(reply.explanation) };
}

type Tool = keyof typeof tools;
type ResearchFact = Fact & { tool: Tool };

const isTool = (value: unknown): value is Tool => typeof value === "string" && Object.hasOwn(tools, value);

/** Distinct known tool names. An empty list is valid. */
export const isToolList = (value: unknown): value is Tool[] =>
  Array.isArray(value) && value.every(isTool) && new Set(value).size === value.length;

export function isResearchFact(value: unknown): value is ResearchFact {
  if (typeof value !== "object" || !value) return false;
  const { tool, ...fact } = value as Partial<ResearchFact>;
  return isTool(tool) && isFact(fact);
}

/** Names only. The backend decides how each check runs. */
export async function planResearch(topics: Tool[], signal: AbortSignal) {
  const reply = await complete(skill("research_plan"), { topics }, once(signal));
  const chosen: unknown = reply?.tools;
  if (!isToolList(chosen) || Object.keys(reply).length !== 1 || chosen.length < (topics.length ? 1 : 2) ||
      !topics.every(topic => chosen.includes(topic))) throw Error("Invalid research plan");
  return { tools: chosen };
}

// Causes, motives, forecasts, trade talk and number words that `claim` does not cover.
const overreach = /\b(?:because|due to|owing to|thanks to|caus\w+|driv\w+|drove|therefore|as a result|likely|expect\w*|may|might|could|would|going to|poised|outlook|bullish|bearish|sentiment|investors?|traders?|buyers?|sellers?|buying|selling|trades?|stop loss|targets?|eleven|twelve|\w+teen|(?:twen|thir|for|fif|six|seven|eigh|nine)ty|half|dozen)\b/i;

/** Plain sentences with capitals only at the start. `names` holds the symbols in the supplied facts. */
function observation(text: string, names: Set<string>) {
  return /^[A-Z][a-z,'() -]*(?:[.] [A-Z][a-z,'() -]*)*[.]$/.test(text) && !claim.test(text) && !overreach.test(text) &&
    !text.toLowerCase().split(/[^a-z]+/).some(word => names.has(word));
}

/** A malformed reply is refused. A well-formed line with unsafe wording is dropped, not repaired. */
export async function synthesise(facts: ResearchFact[], signal: AbortSignal) {
  const reply = await complete(
    skill("research_synthesis", facts.map(f => f.tool).join(" ")), { facts }, once(signal),
  );
  const ids = new Set(facts.map(f => f.id));
  const valid = (line: unknown): line is { text: string; refs: string[] } => {
    if (typeof line !== "object" || !line || Object.keys(line).length !== 2) return false;
    const { text, refs } = line as { text?: unknown; refs?: unknown };
    return typeof text === "string" && text.length <= 160 && Array.isArray(refs) &&
      refs.length >= 2 && refs.length <= 3 && refs.every(id => ids.has(id)) && new Set(refs).size === refs.length;
  };
  const lines: unknown = reply?.lines;
  if (!Array.isArray(lines) || Object.keys(reply).length !== 1 || lines.length > 3 || !lines.every(valid)) throw Error("Invalid synthesis");
  const names = new Set(facts.flatMap(f => f.text.match(/[A-Z][A-Z0-9&-]{2,}/g) ?? []).map(name => name.toLowerCase()));
  const safe = lines.filter(line => observation(line.text, names));
  if (!safe.length) throw Error("No usable observation");
  return { lines: safe.map(({ text, refs }) => ({ text, refs })) };
}

const listed = (names: object, name: unknown) => typeof name === "string" && Object.hasOwn(names, name);

/** Unsafe or long wording becomes a fixed line, so the user still learns that something was left out. */
const gap = (text: string) =>
  text.length <= 80 && /^[A-Za-z][A-Za-z ,'()&-]*[.]?$/.test(text) && !claim.test(text) ? text : "Part of the request is not supported";

/** Format names only. The backend sets the title and nothing is saved here. */
export async function suggestNotebook(instruction: string, signal: AbortSignal) {
  const reply = await complete(skill("notebook_format"), { instruction }, once(signal));
  const { sections, schedule, gaps } = reply ?? {};
  if (!Array.isArray(sections) || !sections.length || new Set(sections).size !== sections.length ||
      !listed(notebookSchedules, schedule) || !Array.isArray(gaps) || gaps.length > 4 ||
      !gaps.every(text => typeof text === "string") || Object.keys(reply).length !== 3) throw Error("Invalid notebook format");
  const review = sections.length === 1 && listed(notebookPeriods, sections[0]);
  const supported = review
    ? schedule === "manual" || schedule === notebookPeriods[sections[0] as keyof typeof notebookPeriods]
    : sections.every(name => listed(notebookSections, name));
  if (!supported) throw Error("Invalid notebook format");
  return { sections: sections as string[], schedule: schedule as string, gaps: [...new Set(gaps.map(text => gap(text)))] };
}

export async function classify(titles: string[], signal: AbortSignal) {
  const apiKey = process.env.KITE_OPENCODE_GO_KEY;
  if (!jev || !apiKey) throw Error("Jev unavailable");
  const { criteria, instructions } = newsTriage;
  const questions = Object.fromEntries(titles.map((_, i) => [`q${i}`, {
    type: "choice" as const, criteria, instructions: instructions(i),
  }]));
  const result = await jevHealth.run(signal, () => models.classify(jev, { state: { titles }, questions }, { apiKey, signal, maxRetries: 0 }));
  if (result.stopReason !== "stop") throw Error("Classification failed");
  return { labels: titles.map((_, i) => {
    const a = result.answers?.[`q${i}`];
    return a?.type === "choice" && Number.isFinite(a.confidence) && a.confidence >= 0.85 &&
      a.confidence <= 1 && Object.hasOwn(criteria, a.choice) ? a.choice : null;
  }) };
}
