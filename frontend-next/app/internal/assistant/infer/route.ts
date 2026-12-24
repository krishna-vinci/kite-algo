import { timingSafeEqual } from "node:crypto";

export const runtime = "nodejs";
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
  if (busy >= 2) return failure(429);
  const length = Number(request.headers.get("content-length"));
  if (!Number.isInteger(length) || length <= 0 || length > 8192) return failure(413);
  const body = await request.json().catch(() => null);
  if (!body || typeof body !== "object") return failure(400);
  busy++;
  try {
    const pi = await import("@/lib/server/assistant/pi");
    const signal = AbortSignal.any([request.signal, AbortSignal.timeout(15000)]);
    if (body.kind === "status") return Response.json(pi.capabilities());
    if (body.kind === "interpret" && typeof body.session === "string" && /^[a-f0-9]{32}$/.test(body.session) && typeof body.text === "string" && body.text.length <= 800) {
      const { text, scope, previous } = body;
      return Response.json(await pi.interpret({ text, scope, previous }, signal, body.session));
    }
    // Already redacted by the backend. Digits, capitals and other symbols mean it was not, so refuse them.
    const redacted = (value: unknown) => typeof value === "string" && /^[a-z'&#_ ]{1,1200}$/.test(value);
    if (body.kind === "strategy" && redacted(body.text) && (body.previous === null || pi.isIntent(body.previous)) &&
        (body.previous_text === null || redacted(body.previous_text))) {
      const { text, previous, previous_text } = body;
      return Response.json(await pi.planStrategy({ text, previous, previous_text }, signal));
    }
    if (body.kind === "classify" && Array.isArray(body.titles) && body.titles.length > 0 &&
        body.titles.length <= 8 && body.titles.every((t: unknown) => typeof t === "string" && t.length <= 240)) {
      return Response.json(await pi.classify(body.titles, signal));
    }
    return failure(400);
  } catch {
    return failure(503);
  } finally {
    busy--;
  }
}
