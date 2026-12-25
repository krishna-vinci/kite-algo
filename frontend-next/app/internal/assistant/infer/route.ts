import { timingSafeEqual } from "node:crypto";

export const runtime = "nodejs";
// One turn can ask three specialists at once.
const SLOTS = 4;
let busy = 0;

function failure(status: number) {
  return new Response(null, { status });
}

export async function POST(request: Request) {
  const secret = process.env.KITE_ASSISTANT_SECRET;
  if (!secret || secret.length < 32) return failure(404);
  const token = Buffer.from(request.headers.get("authorization") ?? "");
  const expected = Buffer.from(`Bearer ${secret}`);
  if (token.length !== expected.length || !timingSafeEqual(token, expected)) return failure(403);
  const length = Number(request.headers.get("content-length"));
  if (!Number.isInteger(length) || length <= 0 || length > 16384) return failure(413);
  const parsed = await request.json().catch(() => null);
  if (!parsed || typeof parsed !== "object") return failure(400);
  // The model choice is separate, so the exact envelopes below stay unchanged.
  const { model: requested, ...body } = parsed;
  if (body.kind !== "converse" && length > 8192) return failure(413);
  const inference = body.kind !== "status";
  if (inference && busy >= SLOTS) return failure(429);
  if (inference) busy++;
  try {
    const pi = await import("@/lib/server/assistant/pi");
    const signal = AbortSignal.any([request.signal, AbortSignal.timeout(15000)]);
    if (body.kind === "status") return Response.json(pi.capabilities());
    // An unknown choice is refused, never replaced. Classification always uses Jev and ignores it.
    const model = requested ?? undefined;
    if (body.kind !== "classify" && model !== undefined && !pi.isChatModel(model)) return failure(400);
    if (body.kind === "converse") {
      const { converse, parseConversation } = await import("@/lib/server/assistant/conversation");
      const input = parseConversation(body);
      return input ? Response.json(await converse(input, signal, model)) : failure(400);
    }
    if (body.kind === "explain") {
      const { question, facts } = body;
      if (typeof question !== "string" || !question.trim() || question.length > 300 ||
          !Array.isArray(facts) || facts.length < 3 || facts.length > 12 ||
          !facts.every(pi.isFact) || new Set(facts.map(f => f.id)).size !== facts.length) return failure(400);
      return Response.json(await pi.explain(question, facts, signal, model));
    }
    if (body.kind === "plan_research" && Object.keys(body).length === 2 && pi.isToolList(body.topics)) {
      return Response.json(await pi.planResearch(body.topics, signal, model));
    }
    if (body.kind === "synthesise") {
      const { facts } = body;
      if (Object.keys(body).length !== 2 || !Array.isArray(facts) || facts.length < 2 || facts.length > 12 ||
          !facts.every(pi.isResearchFact) || new Set(facts.map(f => f.id)).size !== facts.length) return failure(400);
      return Response.json(await pi.synthesise(facts, signal, model));
    }
    if (body.kind === "notebook" && Object.keys(body).length === 2 && typeof body.instruction === "string" &&
        body.instruction.trim() && body.instruction.length <= 800) {
      return Response.json(await pi.suggestNotebook(body.instruction, signal, model));
    }
    if (body.kind === "interpret" && typeof body.session === "string" && /^[a-f0-9]{32}$/.test(body.session) && typeof body.text === "string" && body.text.length <= 800) {
      const { text, scope, previous } = body;
      return Response.json(await pi.interpret({ text, scope, previous }, signal, body.session, model));
    }
    // Already redacted by the backend. Digits, capitals and other symbols mean it was not, so refuse them.
    const redacted = (value: unknown) => typeof value === "string" && /^[a-z'&#_ ]{1,1200}$/.test(value);
    if (body.kind === "strategy" && redacted(body.text) && (body.previous === null || pi.isIntent(body.previous)) &&
        (body.previous_text === null || redacted(body.previous_text))) {
      const { text, previous, previous_text } = body;
      return Response.json(await pi.planStrategy({ text, previous, previous_text }, signal, model));
    }
    if (body.kind === "classify" && Array.isArray(body.titles) && body.titles.length > 0 &&
        body.titles.length <= 8 && body.titles.every((t: unknown) => typeof t === "string" && t.length <= 240)) {
      return Response.json(await pi.classify(body.titles, signal));
    }
    return failure(400);
  } catch {
    return failure(503);
  } finally {
    if (inference) busy--;
  }
}
