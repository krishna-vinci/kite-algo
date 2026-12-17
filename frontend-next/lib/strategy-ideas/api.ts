import { apiFetch } from "@/lib/api/client";
import type {
  IdeaDetail,
  IdeaList,
  IdeaRow,
  LaunchBody,
  LaunchResult,
  SetupMatch,
  SetupMatchBody,
} from "@/lib/strategy-ideas/types";

const BASE = "/api/strategy-ideas";

export function fetchIdeas(params: { status?: "active" | "archived" | "all"; structure?: string } = {}, signal?: AbortSignal) {
  const query = new URLSearchParams();
  if (params.status) query.set("status", params.status);
  if (params.structure) query.set("structure", params.structure);
  const text = query.toString();
  return apiFetch<IdeaList>(`${BASE}${text ? `?${text}` : ""}`, { signal });
}

export function fetchIdea(ideaId: string, signal?: AbortSignal) {
  return apiFetch<IdeaDetail>(`${BASE}/${encodeURIComponent(ideaId)}`, { signal });
}

export function patchIdea(ideaId: string, body: { name?: string; status?: "active" | "archived"; notes?: string | null }) {
  return apiFetch<IdeaRow>(`${BASE}/${encodeURIComponent(ideaId)}`, { method: "PATCH", json: body });
}

export function matchSetup(ideaId: string, body: SetupMatchBody, signal?: AbortSignal) {
  return apiFetch<SetupMatch>(`${BASE}/${encodeURIComponent(ideaId)}/setup-match`, { method: "POST", json: body, signal });
}

export function launchIdea(body: LaunchBody) {
  return apiFetch<LaunchResult>(`${BASE}/launch`, { method: "POST", json: body });
}
