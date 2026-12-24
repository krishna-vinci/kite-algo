export class RequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function call<T>(strategyId: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api/assistant/strategies/${encodeURIComponent(strategyId)}/${path}`, {
    credentials: "same-origin",
    signal,
    ...(body === undefined
      ? {}
      : { method: "POST", headers: { "Content-Type": "application/json", "X-Kite-Assistant": "1" }, body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const detail = await response.json().then((b: { detail?: unknown }) => b?.detail, () => undefined);
    throw new RequestError(typeof detail === "string" ? detail : `Request failed (${response.status})`, response.status);
  }
  return (await response.json()) as T;
}
