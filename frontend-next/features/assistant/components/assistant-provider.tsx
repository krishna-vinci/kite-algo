"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { clearHistory, forgetPreference, getHistory, getPreferences, getStatus, savePreference, sendTurn, type Skill, type Status, type Turn } from "@/features/assistant/lib/api";
import { randomId } from "@/lib/ids";

export type Outgoing = { message_id: string; text: string; scope: string; skill?: Skill; model?: string; failure: string | null };

const MODEL_KEY = "assistant.v1.model";
/** The model picked on this device. Null when none was, or when storage is blocked. */
function savedModel(): string | null {
  try {
    return window.localStorage.getItem(MODEL_KEY);
  } catch {
    return null;
  }
}

/** loading until the status answers; disabled when the server says so; offline when it cannot be reached. */
export type Phase = "loading" | "ready" | "disabled" | "offline";

type Assistant = {
  status: Status | null;
  phase: Phase;
  open: boolean;
  scope: string;
  threadId: string;
  turns: Turn[];
  outgoing: Outgoing | null;
  loadError: boolean;
  /** Open the conversation. The same scope follows up in the current chat; another one starts a new chat. */
  ask: (scope?: string) => void;
  close: () => void;
  setScope: (scope: string) => void;
  /** `as` sends this one message about another scope (the NIFTY brief) without moving the selector. */
  send: (text: string, skill?: Skill, as?: string) => void;
  retry: () => void;
  cancel: () => void;
  /** The model questions go to: the user's choice, else the server default. Null when the server names none. */
  model: string | null;
  /** That model is no longer offered. Questions wait for a new choice instead of moving to another model. */
  modelGone: boolean;
  setModel: (model: string) => void;
  refreshStatus: () => Promise<void>;
  /** The answer that just arrived and may read private data once by itself. Never set for loaded history. */
  freshLocal: string | null;
  takeLocal: () => void;
  newChat: () => void;
  /** Continue a saved thread: its scope, its turns, and new messages go to the same thread. */
  resume: (thread: { id: string; scope: string }, turns: Turn[]) => void;
  /** A deleted thread leaves no turns behind in this session. */
  dropThread: (id: string) => void;
  clear: () => Promise<boolean>;
  /** Saved "prefer published results" scopes. Only loaded when the server enables memory. */
  prefs: string[];
  savePref: (scope: string) => Promise<boolean>;
  forgetPref: (scope: string) => Promise<boolean>;
  refreshPrefs: () => void;
};

const Context = createContext<Assistant | null>(null);

/** Null outside the signed-in shell (e.g. the charts pop-out), so callers render nothing there. */
export const useAssistant = () => useContext(Context);

/** Union by message ID, oldest first: a late history reply never drops a turn sent meanwhile. */
function merge(a: Turn[], b: Turn[]): Turn[] {
  const byId = new Map<string, Turn>();
  for (const turn of [...a, ...b]) byId.set(turn.message_id, turn);
  return [...byId.values()].sort((x, y) => Date.parse(x.created_at) - Date.parse(y.created_at) || 0).slice(-40);
}

export function AssistantProvider({ children }: Readonly<{ children: ReactNode }>) {
  const [status, setStatus] = useState<Status | null>(null);
  const [phase, setPhase] = useState<Phase>("loading");
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState("NIFTY");
  const [threadId, setThreadId] = useState(randomId);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [outgoing, setOutgoing] = useState<Outgoing | null>(null);
  const [loadError, setLoadError] = useState(false);
  const abort = useRef<AbortController | null>(null); // set only while a request is in flight
  const epoch = useRef(0); // bumped by clear so a late history reply cannot resurrect it
  const touched = useRef(false); // the user already sent or started over: keep their thread
  const chosen = useRef("NIFTY"); // the scope the user picked last; an answer may move `scope`, a new chat returns here
  const live = useRef(true);
  const [freshLocal, setFreshLocal] = useState<string | null>(null);
  const [pickedModel, setPickedModel] = useState(savedModel);
  const models = status?.models;
  const model = models ? (pickedModel ?? status?.default_model ?? null) : null;
  const modelGone = Boolean(model && models?.length && !models.includes(model));
  const chatAvailable = model && status?.unavailable_models
    ? !status.unavailable_models.includes(model) && !modelGone
    : status?.chat;
  // Only a direct source check can be sent while the model is gone, and it goes without one.
  const sendModel = modelGone ? undefined : (model ?? undefined);
  const [prefs, setPrefs] = useState<string[]>([]);
  const prefSeq = useRef(0); // the newest preference request wins
  const memory = status?.memory === true;

  const refreshPrefs = useCallback(() => {
    const id = ++prefSeq.current;
    getPreferences()
      .then((r) => id === prefSeq.current && Array.isArray(r?.scopes) && setPrefs(r.scopes))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (open && memory) refreshPrefs();
  }, [open, memory, refreshPrefs]);

  const changePref = useCallback(async (call: () => Promise<{ scopes: string[] }>) => {
    const id = ++prefSeq.current;
    try {
      const r = await call();
      if (!Array.isArray(r?.scopes)) return false;
      if (id === prefSeq.current) setPrefs(r.scopes);
      return true;
    } catch {
      return false;
    }
  }, []);

  useEffect(() => {
    live.current = true;
    const start = epoch.current;
    getStatus()
      .then(async (s) => {
        if (!live.current) return;
        if (!s.enabled) return setPhase("disabled");
        setStatus(s);
        setPhase("ready");
        const history = await getHistory().catch(() => null);
        if (!live.current) return;
        if (!history) return setLoadError(true);
        if (epoch.current !== start) return;
        setTurns((now) => merge(history, now));
        const last = history.at(-1);
        if (last && !touched.current) {
          setThreadId(last.thread_id);
          setScope(last.scope);
        }
      })
      .catch(() => live.current && setPhase("offline")); // status unreachable: the assistant stays absent
    return () => {
      live.current = false;
      abort.current?.abort();
    };
  }, []);

  const drop = useCallback(() => {
    abort.current?.abort();
    abort.current = null;
    touched.current = true;
    setOutgoing(null);
    setFreshLocal(null);
    setThreadId(randomId());
    setScope(chosen.current);
  }, []);

  const statusRequest = useRef(0);
  // Status checks only read local configuration and cooldowns. Never retry a question.
  const refreshStatus = useCallback(async () => {
    const seq = ++statusRequest.current;
    const next = await getStatus().catch(() => null);
    if (!next?.enabled || !live.current || statusRequest.current !== seq) return;
    setStatus((prior) => prior && { ...prior, chat: next.chat, jev: next.jev, models: next.models, default_model: next.default_model, unavailable_models: next.unavailable_models });
  }, []);
  const post = useCallback((message: Outgoing, thread: string) => {
    const controller = new AbortController();
    abort.current = controller;
    setOutgoing({ ...message, failure: null });
    sendTurn({ message_id: message.message_id, thread_id: thread, text: message.text, scope: message.scope, skill: message.skill, model: message.model }, controller.signal)
      .then((turn) => {
        if (abort.current !== controller) return;
        abort.current = null;
        setTurns((all) => merge(all, [turn]));
        setFreshLocal(turn.local_tool ? turn.message_id : null);
        statusRequest.current += 1; // a status read before this answer is out of date
        if (!chatAvailable || turn.skill === "unsupported" || turn.explained_by === "local" || turn.skill === "news") void refreshStatus();
        setScope((current) => current === message.scope ? turn.scope : current);
        setOutgoing(null);
      })
      .catch((error: unknown) => {
        if (abort.current !== controller) return;
        abort.current = null;
        setOutgoing({ ...message, failure: controller.signal.aborted ? "Cancelled" : error instanceof Error ? error.message : "Failed" });
        if (!controller.signal.aborted) void refreshStatus(); // the model may have gone away
      });
  }, [chatAvailable, refreshStatus]);

  const value = useMemo<Assistant>(
    () => ({
      status: status && chatAvailable !== undefined && status.chat !== chatAvailable ? { ...status, chat: chatAvailable } : status,
      phase,
      open,
      scope,
      threadId,
      turns,
      outgoing,
      loadError,
      ask: (next) => {
        if (next) {
          touched.current = true;
          chosen.current = next;
          // The server reads a thread's previous topic, so another instrument must not inherit it.
          const subject = outgoing?.scope ?? turns.filter((t) => t.thread_id === threadId).at(-1)?.scope;
          if (subject && subject !== next) drop();
          setScope(next);
        }
        setOpen(true);
      },
      close: () => setOpen(false),
      setScope: (next) => {
        touched.current = true; // a late history reply must not move the choice back
        chosen.current = next;
        setScope(next);
      },
      send: (text, skill, as) => {
        if (abort.current || (modelGone && !skill)) return; // one turn at a time, even on a double Enter
        touched.current = true;
        post({ message_id: randomId(), text, scope: as ?? scope, skill, model: sendModel, failure: null }, threadId);
      },
      // Same message ID: the server returns the recorded result if the first try did land.
      // The model is the one selected now, so a user can switch after a failure.
      retry: () => {
        if (outgoing?.failure && !abort.current && !(modelGone && !outgoing.skill)) post({ ...outgoing, model: sendModel }, threadId);
      },
      cancel: () => abort.current?.abort(),
      model,
      modelGone,
      setModel: (next) => {
        setPickedModel(next);
        try {
          window.localStorage.setItem(MODEL_KEY, next);
        } catch {
          // Storage is blocked: the choice lasts until the page closes.
        }
      },
      refreshStatus,
      freshLocal,
      takeLocal: () => setFreshLocal(null),
      newChat: drop,
      resume: (thread, loaded) => {
        abort.current?.abort();
        abort.current = null;
        touched.current = true;
        setOutgoing(null);
        epoch.current += 1;
        setFreshLocal(null);
        setTurns(loaded);
        setThreadId(thread.id);
        setScope(thread.scope);
      },
      dropThread: (id) => {
        epoch.current += 1;
        setTurns((all) => all.filter((t) => t.thread_id !== id));
        if (id === threadId) drop();
      },
      clear: async () => {
        try {
          await clearHistory();
        } catch {
          return false;
        }
        epoch.current += 1;
        chosen.current = "NIFTY";
        drop();
        setTurns([]);
        return true;
      },
      prefs,
      savePref: (s) => changePref(() => savePreference(s)),
      forgetPref: (s) => changePref(() => forgetPreference(s)),
      refreshPrefs,
    }),
    [status, phase, refreshPrefs, open, scope, threadId, turns, outgoing, loadError, post, drop, prefs, changePref, model, modelGone, sendModel, refreshStatus, chatAvailable, freshLocal],
  );

  return <Context.Provider value={value}>{children}</Context.Provider>;
}
