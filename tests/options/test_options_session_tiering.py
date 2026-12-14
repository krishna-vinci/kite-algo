"""Tiered option-chain streaming: nearest expiries streamed, later ones from REST quotes."""
from __future__ import annotations

import asyncio
import sys
import types
from datetime import date, datetime, timezone
from typing import Any, Dict, cast

import pytest

if "numba" not in sys.modules:
    numba_stub: Any = types.ModuleType("numba")
    numba_stub.njit = lambda *_a, **_k: (lambda fn: fn)
    sys.modules["numba"] = numba_stub

from backend.broker_api.options import options_sessions as sessions_module
from backend.broker_api.options.options_sessions import OptionsSession, OptionsSessionManager
from backend.options.market import session_pins

SPOT_TOKEN = 256265
EXPIRIES = [date(2026, 12, 15), date(2026, 12, 22), date(2026, 12, 29), date(2027, 1, 26)]
STRIKES = [18000.0 + 50 * i for i in range(81)]  # 18000..22000, ATM 20000


class _Repo:
    def __init__(self) -> None:
        self.tsyms: Dict[int, str] = {}

    @staticmethod
    def nearest_strike(values, value):
        return min(values, key=lambda strike: abs(strike - value))

    def get_option_instruments_for_strikes(self, _underlying, expiry, requested):
        rows = []
        base = (EXPIRIES.index(expiry) + 1) * 1_000_000
        for strike in requested:
            for offset, kind in ((0, "CE"), (1, "PE")):
                token = base + int(strike) * 2 + offset
                tsym = f"NIFTY{expiry.isoformat()}{int(strike)}{kind}"
                self.tsyms[token] = tsym
                rows.append(
                    {"strike": strike, "option_type": kind, "instrument_token": token,
                     "tradingsymbol": tsym, "lot_size": 75}
                )
        return rows


class _Market:
    def __init__(self, ticks: Dict[int, Dict[str, Any]]) -> None:
        self.latest_ticks = ticks


class _Manager:
    def __init__(self, ticks, quote_fn=None) -> None:
        self.market_data = _Market(ticks)
        self.instrument_repo = _Repo()
        self.dropped_tokens: Dict[str, int] = {}
        self.rest_calls: list[list[str]] = []
        self._quote_fn = quote_fn

    async def on_session_update(self, _session) -> None:
        return None

    async def rest_quote(self, keys):
        self.rest_calls.append(list(keys))
        if self._quote_fn is not None:
            return await self._quote_fn(keys)
        return {
            key: {"last_price": 100.0, "oi": 5000, "timestamp": datetime.now(timezone.utc)} for key in keys
        }


def make_session(monkeypatch, **env) -> tuple[OptionsSession, _Manager]:
    for name, value in env.items():
        monkeypatch.setenv(name, str(value))
    manager = _Manager({SPOT_TOKEN: {"last_price": 20000.0}})
    session = OptionsSession("NIFTY", cast(Any, manager))
    session.spot_token = SPOT_TOKEN
    session.expiries = list(EXPIRIES)
    session.strikes_by_expiry = {e: list(STRIKES) for e in EXPIRIES}
    monkeypatch.setattr(session, "_time_to_expiry", lambda _e: 0.05)
    return session, manager


def test_default_tiering_streams_two_expiries_and_the_spot(monkeypatch) -> None:
    session, _ = make_session(monkeypatch)
    per_expiry, tokens, _spot, ranks = session._run_computation()
    # spot + 2 expiries * (2 * 15 + 1 strikes) * 2 legs
    assert len(tokens) == 1 + 2 * 31 * 2 == 125
    assert SPOT_TOKEN in tokens and ranks[SPOT_TOKEN] == (0, 0, 0)
    assert per_expiry[EXPIRIES[0].isoformat()]["source"] == "stream"
    assert per_expiry[EXPIRIES[2].isoformat()]["source"] == "rest"
    assert session.streamed_token_count == 125 and session.rest_token_count > 0
    # nothing of the REST tier is subscribed
    rest_tokens = {t for toks in session._rest_tokens.values() for t in toks}
    assert rest_tokens and not (rest_tokens & tokens)


@pytest.mark.parametrize(
    "expiries,strikes,expected",
    [(1, 15, 1 + 31 * 2), (2, 5, 1 + 2 * 11 * 2), (3, 15, 1 + 3 * 31 * 2), (4, 10, 1 + 4 * 21 * 2)],
)
def test_token_count_follows_the_env_values(monkeypatch, expiries, strikes, expected) -> None:
    session, _ = make_session(
        monkeypatch, OPTIONS_STREAM_EXPIRIES=expiries, OPTIONS_STREAM_STRIKES=strikes
    )
    _, tokens, _, _ = session._run_computation()
    assert len(tokens) == expected


def test_bad_env_values_fall_back_to_the_defaults(monkeypatch) -> None:
    monkeypatch.setenv("OPTIONS_STREAM_EXPIRIES", "many")
    monkeypatch.setenv("OPTIONS_STREAM_STRIKES", "")
    assert sessions_module.stream_expiries() == 2 and sessions_module.stream_strikes() == 15


def test_far_expiry_rows_come_from_rest_quotes_with_source_and_age(monkeypatch) -> None:
    session, manager = make_session(monkeypatch)
    session._run_computation()
    far = EXPIRIES[2].isoformat()
    session.note_read(far)
    assert asyncio.run(session.refresh_rest([far])) is True
    per_expiry, *_ = session._run_computation()
    rows = per_expiry[far]["rows"]
    legs = [row[k] for row in rows for k in ("CE", "PE") if row[k]]
    assert legs and all(leg["source"] == "rest" and leg["ltp"] == 100.0 for leg in legs)
    assert all(leg["age_sec"] is not None and leg["age_sec"] >= 0 for leg in legs)
    assert all(leg["oi"] == 5000 for leg in legs)
    near = per_expiry[EXPIRIES[0].isoformat()]["rows"]
    assert all(row[k]["source"] == "stream" and row[k]["age_sec"] is None for row in near for k in ("CE", "PE") if row[k])
    assert all(key.startswith("NFO:") for key in manager.rest_calls[0]) and len(manager.rest_calls[0]) <= 500


def test_rest_refresh_only_while_the_expiry_was_read_in_the_last_60_seconds(monkeypatch) -> None:
    session, _ = make_session(monkeypatch)
    session._run_computation()
    far = EXPIRIES[2].isoformat()
    assert session._rest_due() == []  # nobody read it
    clock = {"t": 1000.0}
    monkeypatch.setattr(sessions_module.time, "monotonic", lambda: clock["t"])
    session._rest_read_at[far] = clock["t"]
    assert session._rest_due() == [far]
    asyncio.run(session.refresh_rest([far]))
    assert session._rest_due() == []  # fetched just now: 5 s cadence
    clock["t"] += 5.1
    assert session._rest_due() == [far]
    clock["t"] += 61
    assert session._rest_due() == []  # the read is older than 60 s


def test_streamed_expiry_never_uses_the_rest_path(monkeypatch) -> None:
    session, manager = make_session(monkeypatch)
    session._run_computation()
    near = EXPIRIES[0].isoformat()
    session.note_read(near)
    assert session._rest_due() == []
    assert asyncio.run(session.ensure_expiry_data(near)) is True
    assert manager.rest_calls == []


def test_preview_on_a_non_streamed_expiry_fetches_the_strikes_once(monkeypatch) -> None:
    session, manager = make_session(monkeypatch)
    asyncio.run(session._compute_and_publish())  # session start: learns the REST-tier strikes
    far = EXPIRIES[3].isoformat()
    assert asyncio.run(session.ensure_expiry_data(far)) is True
    assert len(manager.rest_calls) == 1
    rows = session.snapshot["per_expiry"][far]["rows"]
    assert any(row["CE"] and row["CE"]["ltp"] == 100.0 for row in rows)
    asyncio.run(session.ensure_expiry_data(far))  # inside the 5 s cadence: no second fetch
    assert len(manager.rest_calls) == 1


def test_manager_resolves_selectors_and_survives_a_failed_fetch(monkeypatch) -> None:
    async def boom(_keys):
        raise RuntimeError("kite down")

    market = _Market({SPOT_TOKEN: {"last_price": 20000.0}})
    manager = OptionsSessionManager(cast(Any, market), cast(Any, object()), rest_quote_fn=boom)
    session, _ = make_session(monkeypatch)
    session.manager = cast(Any, manager)
    manager.market_data = cast(Any, market)
    manager.instrument_repo = _Repo()
    manager.sessions = {"NIFTY": session}
    session._run_computation()  # learns the REST-tier strikes
    assert asyncio.run(manager.ensure_expiry_data("NIFTY", EXPIRIES[3].isoformat())) is False
    assert asyncio.run(manager.ensure_expiry_data("BANKNIFTY", "nearest")) is False


def test_service_read_touches_the_expiry(monkeypatch) -> None:
    from backend.options.market.service import OptionsMarketService

    session, manager = make_session(monkeypatch)
    far = EXPIRIES[2].isoformat()
    touched: list[tuple[str, str]] = []
    manager.note_expiry_read = lambda u, e: touched.append((u, e))
    manager.normalize_underlying_symbol = lambda v: v.upper()
    manager.get_snapshot = lambda _u: {
        "expiries": [far], "per_expiry": {far: {"rows": []}}, "spot_ltp": 1,
    }
    OptionsMarketService(manager).get_chain("nifty", far)
    assert touched == [("NIFTY", far)]


# -- every leg of an open or pending run stays subscribed -------------------------------------


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _FakeDb:
    def __init__(self, rows, fail=False):
        self.rows, self.fail, self.statuses = rows, fail, None

    def execute(self, _stmt, params=None):
        if self.fail:
            raise RuntimeError("db down")
        self.statuses = params["statuses"]
        return _FakeResult(self.rows)

    def close(self):
        pass


class _PinRepo:
    def get_instrument_by_exchange_symbol(self, exchange, symbol):
        return {"instrument_token": 777} if (exchange, symbol) == ("NFO", "NIFTY26DEC20000CE") else None

    def get_spot_token(self, underlying):
        return 256265 if underlying == "NIFTY" else None


def test_open_and_pending_run_legs_and_underlying_are_pinned() -> None:
    legs = [
        {"underlying": "NIFTY", "instrument_token": 111, "tradingsymbol": "A"},
        {"underlying": "NIFTY", "tradingsymbol": "NIFTY26DEC20000CE", "exchange": "NFO"},
        {"underlying": "NIFTY", "tradingsymbol": "UNKNOWN"},
    ]
    db = _FakeDb([{"legs": legs}, {"legs": '[{"underlying": "NIFTY", "instrument_token": 222}]'}])
    found = session_pins.open_run_legs(lambda: db)
    assert not found.read_failed and found.tokens == {111, 222}
    assert ("NFO", "NIFTY26DEC20000CE") in found.symbols
    assert {"entering", "entered", "partial_entry", "exiting", "partial_exit"} <= set(db.statuses)
    assert "exited" not in db.statuses and "settled" not in db.statuses
    assert session_pins.resolve_pinned_tokens(found, _PinRepo()) == {111, 222, 777, 256265}


def test_pin_read_failure_is_flagged_so_the_last_good_set_is_kept() -> None:
    assert session_pins.open_run_legs(lambda: _FakeDb([], fail=True)).read_failed is True


class _Subscribing:
    def __init__(self):
        self.subscriptions: Dict[int, str] = {}

    async def set_owner_subscriptions(self, _owner, subs):
        self.subscriptions = dict(subs)

    async def delete_owner(self, _owner):
        self.subscriptions = {}


def test_converge_subscribes_only_streamed_tokens_and_logs_before_after(monkeypatch, caplog) -> None:
    session, _ = make_session(monkeypatch)
    _, tokens, _, ranks = session._run_computation()
    session.desired_tokens, session.token_ranks = tokens, ranks
    market = _Subscribing()
    manager = OptionsSessionManager(cast(Any, market), cast(Any, object()))
    manager.sessions = {"NIFTY": session}
    with caplog.at_level("INFO", logger=sessions_module.logger.name):
        asyncio.run(manager._converge_subscriptions())
    assert len(market.subscriptions) == 125 and set(market.subscriptions.values()) == {"full"}
    message = next(r.getMessage() for r in caplog.records if "options subscriptions" in r.getMessage())
    assert "125 streamed" in message and f"{session.rest_token_count} more tokens are REST-only" in message
    assert f"~{125 + session.rest_token_count} streamed" in message
