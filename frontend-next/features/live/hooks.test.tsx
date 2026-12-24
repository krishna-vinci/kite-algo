import { act, render, renderHook, screen } from "@testing-library/react";
import { useEffect, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AlertsMarketStreamProvider } from "@/features/alerts/hooks/use-market-stream";
import { AlertsMarketStream, type SocketLike } from "@/features/alerts/lib/market-stream";
import { useInstrumentLimit, useLiveOk, useLiveQuote, useLiveQuotes } from "@/features/live/hooks";
import { LiveBadge } from "@/features/live/live-badge";
import { liveIndexQuote } from "@/features/live/merge";
import type { IndexQuote } from "@/features/market/types";

class FakeSocket implements SocketLike {
  readyState = 0;
  sent: Record<string, unknown>[] = [];
  onopen: ((event: unknown) => void) | null = null;
  onclose: ((event: unknown) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = 1;
    this.onopen?.({});
  }
  frame(payload: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
  drop() {
    this.readyState = 3;
    this.onclose?.({});
  }
}

const NIFTY = "NSE:NIFTY 50";
const tickFrame = (price: number, over: Record<string, unknown> = {}) => ({
  type: "quote", instrument_key: NIFTY, broker_token: 256265, last_price: price, change_absolute: null, change_percent: null, ohlc: { close: 25700 },
  exchange_timestamp: "2026-12-14T05:00:00+00:00", received_at: "2026-12-14T05:00:00+00:00", server_time: null, age_ms: 1, session_state: "open", freshness: "LIVE", origin: "tick", ...over,
});

let sockets: FakeSocket[];
let stream: AlertsMarketStream;

function wrapper({ children }: { children: ReactNode }) {
  return (
    <AlertsMarketStreamProvider scope={null} stream={stream}>
      {children}
    </AlertsMarketStreamProvider>
  );
}

/** Let the stream's debounce fire, connect and open the fake socket. */
async function connect() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10);
  });
  const socket = sockets.at(-1)!;
  await act(async () => {
    socket.open();
    socket.frame({ type: "welcome", limits: { max_instruments: 25 }, runtime: {} });
  });
  return socket;
}

describe("live stream with a fallback to polling", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    vi.setSystemTime(new Date("2026-12-14T05:00:00Z")); // 10:30 IST on a Monday: the market is open
    sockets = [];
    stream = new AlertsMarketStream({
      url: () => "ws://test",
      socketFactory: () => {
        const socket = new FakeSocket();
        sockets.push(socket);
        return socket;
      },
      now: () => Date.now(),
      diffDebounceMs: 0,
      baseBackoffMs: 5,
      maxBackoffMs: 5,
    });
  });
  afterEach(() => {
    stream.destroy();
    vi.useRealTimers();
  });

  it("subscribes to the instrument it shows and returns its ticks", async () => {
    const { result } = renderHook(() => useLiveQuote(NIFTY), { wrapper });
    expect(result.current).toBeUndefined();
    const socket = await connect();
    expect(socket.sent).toContainEqual({ type: "subscribe", instruments: [NIFTY] });
    await act(async () => socket.frame(tickFrame(25800)));
    expect(result.current?.last_price).toBe(25800);
    await act(async () => socket.frame(tickFrame(25805)));
    expect(result.current?.last_price).toBe(25805);
  });

  it("re-renders only the component whose instrument ticked", async () => {
    const commits = { nifty: 0, bank: 0 };
    function Nifty() {
      useLiveQuote(NIFTY);
      useEffect(() => {
        commits.nifty += 1;
      });
      return null;
    }
    function Bank() {
      useLiveQuote("NSE:NIFTY BANK");
      useEffect(() => {
        commits.bank += 1;
      });
      return null;
    }
    render(<><Nifty /><Bank /></>, { wrapper });
    const socket = await connect();
    await act(async () => socket.frame(tickFrame(25800)));
    const before = commits.bank;
    await act(async () => socket.frame(tickFrame(25801)));
    await act(async () => socket.frame(tickFrame(25802)));
    expect(commits.bank).toBe(before);
    expect(commits.nifty).toBeGreaterThan(2);
  });

  it("falls back to the polled value when the socket drops, and returns when it reconnects", async () => {
    const rest: IndexQuote = { symbol: "NIFTY 50", ltp: 25790, prev_close: 25700, open: null, high: null, low: null, change: 90, change_pct: 0.35 };
    const { result } = renderHook(() => ({ live: useLiveOk(), merged: liveIndexQuote(rest, useLiveQuote(NIFTY)) }), { wrapper });
    const socket = await connect();
    await act(async () => socket.frame(tickFrame(25800)));
    expect(result.current.live).toBe(true);
    expect(result.current.merged?.ltp).toBe(25800);

    await act(async () => socket.drop());
    expect(result.current.live).toBe(false);
    expect(result.current.merged).toBe(rest);

    const again = await connect();
    expect(again).not.toBe(socket);
    expect(result.current.live).toBe(false);
    expect(result.current.merged).toBe(rest);
    await act(async () => again.frame(tickFrame(25810)));
    expect(result.current.live).toBe(true);
    expect(result.current.merged?.ltp).toBe(25810);
  });

  it("calls the stream not flowing once ticks stop for 15 seconds", async () => {
    const { result } = renderHook(() => ({ live: useLiveOk(), quote: useLiveQuote(NIFTY) }), { wrapper });
    const socket = await connect();
    await act(async () => socket.frame(tickFrame(25800)));
    expect(result.current.live).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(result.current.live).toBe(false);
    expect(result.current.quote).toBeUndefined();
  });

  it("does not use ticks that reach us later than polling would", async () => {
    const rest: IndexQuote = { symbol: "NIFTY 50", ltp: 25790, prev_close: 25700, open: null, high: null, low: null, change: 90, change_pct: 0.35 };
    const { result } = renderHook(() => ({ live: useLiveOk(), merged: liveIndexQuote(rest, useLiveQuote(NIFTY)) }), { wrapper });
    const socket = await connect();
    // Stamped 20 s before it arrived: the stream is behind the REST path.
    await act(async () => socket.frame(tickFrame(25800, { exchange_timestamp: "2026-12-14T04:59:40+00:00" })));
    expect(result.current.live).toBe(false);
    expect(result.current.merged).toBe(rest);
    // Back to within a few seconds: the stream takes over.
    await act(async () => socket.frame(tickFrame(25805, { exchange_timestamp: "2026-12-14T04:59:58+00:00" })));
    expect(result.current.live).toBe(true);
    expect(result.current.merged?.ltp).toBe(25805);
  });

  it("keeps an independent price and polling fallback for each symbol", async () => {
    const bank = "NSE:NIFTY BANK";
    const { result } = renderHook(() => ({
      spot: useLiveQuote(NIFTY), bank: useLiveQuote(bank),
      both: useLiveOk([NIFTY, bank]), batch: useLiveQuotes([NIFTY, bank]),
    }), { wrapper });
    const socket = await connect();
    await act(async () => {
      socket.frame(tickFrame(25800));
      socket.frame(tickFrame(54000, { instrument_key: bank, exchange_timestamp: null }));
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(result.current.both).toBe(true);
    expect(result.current.batch.size).toBe(2);
    await act(async () => {
      socket.frame(tickFrame(25700, { exchange_timestamp: "2026-12-14T04:59:40Z" }));
      socket.frame(tickFrame(54005, { instrument_key: bank, exchange_timestamp: null }));
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(result.current.spot).toBeUndefined();
    expect(result.current.bank?.last_price).toBe(54005);
    expect(result.current.both).toBe(false);
    expect([...result.current.batch.keys()]).toEqual([bank]);
    await act(async () => {
      socket.frame(tickFrame(25805));
      socket.frame({ type: "state", instruments: { [bank]: { freshness: "STALE" } } });
    });
    expect(result.current.spot?.last_price).toBe(25805);
    expect(result.current.bank).toBeUndefined();
  });

  it("uses fresh option ticks even without a session calendar, and rejects late receipts", async () => {
    const key = "NFO:EXAMPLE";
    const { result } = renderHook(() => useLiveQuote(key), { wrapper });
    const socket = await connect();
    const option = { instrument_key: key, session_state: "unknown", freshness: "DELAYED", exchange_timestamp: null };
    await act(async () => socket.frame(tickFrame(21, option)));
    expect(result.current?.last_price).toBe(21);
    expect(result.current?.session_state).toBe("unknown");
    await act(async () => socket.frame(tickFrame(15, { ...option, received_at: "2026-12-14T04:59:40Z" })));
    expect(result.current).toBeUndefined();
  });

  it("reads the server's instrument cap from its welcome frame", async () => {
    const { result } = renderHook(() => useInstrumentLimit(), { wrapper });
    expect(result.current).toBe(25);
    renderHook(() => useLiveQuote(NIFTY), { wrapper });
    const socket = await connect();
    await act(async () => socket.frame({ type: "welcome", limits: { max_instruments: 40 }, runtime: {} }));
    expect(result.current).toBe(40);
  });

  it("shows Live only when all top bar indices are current", async () => {
    render(
      <>
        <LiveProbe />
        <LiveBadge holiday={null} />
      </>,
      { wrapper },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5);
    });
    expect(screen.getByText("Delayed")).toBeInTheDocument();
    const socket = await connect();
    await act(async () => socket.frame(tickFrame(25800)));
    expect(screen.getByText("Delayed")).toBeInTheDocument();
    await act(async () => {
      socket.frame(tickFrame(54000, { instrument_key: "NSE:NIFTY BANK" }));
      socket.frame(tickFrame(13, { instrument_key: "NSE:INDIA VIX" }));
    });
    expect(screen.getByText("Live")).toBeInTheDocument();
    expect(screen.queryByText("Delayed")).not.toBeInTheDocument();
    await act(async () => socket.drop());
    expect(screen.getByText("Delayed")).toBeInTheDocument();
  });

  it("shows nothing while the market is closed", async () => {
    vi.setSystemTime(new Date("2026-12-14T12:00:00Z")); // 17:30 IST
    render(<LiveBadge holiday={null} />, { wrapper });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(screen.queryByText("Live")).not.toBeInTheDocument();
    expect(screen.queryByText("Delayed")).not.toBeInTheDocument();
  });
});

/** Something on the page that wants a price, so the stream opens a socket. */
function LiveProbe() {
  useLiveQuote(NIFTY);
  useLiveQuote("NSE:NIFTY BANK");
  useLiveQuote("NSE:INDIA VIX");
  return null;
}
