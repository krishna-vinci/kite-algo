from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.market.deps import get_market_deps
from backend.market.option_chain_data import (
    MAX_WINDOW,
    clamp_window,
    compute_oi_profile,
    enrich_chain,
    window_rows,
)
from backend.options.api.market_router import get_options_session_manager, router
from backend.options.market.service import OptionsMarketService
from tests.market.conftest import IST

EXPIRY = (datetime.now(IST).date() + timedelta(days=7)).isoformat()
NEXT_EXPIRY = (datetime.now(IST).date() + timedelta(days=14)).isoformat()


def raw_quote(ltp: float, oi: float, volume: int = 100, prev: float = 100.0, bid=(99.0, 50), ask=(101.0, 75)) -> dict:
    return {
        "last_price": ltp, "oi": oi, "volume_traded": volume, "ohlc": {"close": prev},
        "depth": {"buy": [{"price": bid[0], "quantity": bid[1]}], "sell": [{"price": ask[0], "quantity": ask[1]}]},
    }


class Manager:
    """Option session manager with ``n`` strikes around 22500 and no live prices."""

    def __init__(self, n: int = 5, with_iv: bool = False, fallback_iv: bool = False) -> None:
        self.strikes = [22500 + 50 * (i - n // 2) for i in range(n)]

        def rows(expiry: str) -> list[dict[str, Any]]:
            out = []
            for k in self.strikes:
                def leg(kind: str) -> dict[str, Any]:
                    iv = 0.14 if with_iv else None
                    return {"tsym": f"NIFTY{expiry[-2:]}{k}{kind}", "ltp": None, "oi": None, "iv": iv,
                            "iv_source": "expiry_fallback" if fallback_iv else "strike"}
                out.append({"strike": k, "ce": leg("CE"), "pe": leg("PE")})
            return out

        self.snapshot = {
            "spot_ltp": 22510.0, "updated_at": "2026-12-11T10:00:00Z", "expiries": [EXPIRY, NEXT_EXPIRY],
            "per_expiry": {e: {"atm_strike": 22500, "rows": rows(e)} for e in (EXPIRY, NEXT_EXPIRY)},
        }

    def normalize_underlying_symbol(self, value: str) -> str:
        return value.strip().upper()

    def get_snapshot(self, _underlying: str) -> dict[str, Any]:
        return self.snapshot


def chain_of(manager: Manager, expiry: str = EXPIRY) -> dict[str, Any]:
    return OptionsMarketService(manager).get_chain("NIFTY", expiry)


def quote_all(kite, manager: Manager, expiry: str = EXPIRY, oi: float = 1000.0, ltp: float = 110.0) -> None:
    kite.raw_quotes = {
        f"NFO:NIFTY{expiry[-2:]}{k}{kind}": raw_quote(ltp, oi + (k - 22500)) for k in manager.strikes for kind in ("CE", "PE")
    }


def test_field_mapping_from_quotes(deps, fake_kite) -> None:
    manager = Manager()
    quote_all(fake_kite, manager)
    chain = asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    ce = next(r for r in chain["chain"] if r["strike"] == 22500)["ce"]
    assert ce["volume"] == 100 and ce["prev_close"] == 100.0
    assert ce["ltp"] == 110.0 and ce["change"] == pytest.approx(10.0) and ce["change_pct"] == pytest.approx(10.0)
    assert (ce["bid"], ce["bid_qty"], ce["ask"], ce["ask_qty"]) == (99.0, 50, 101.0, 75)
    assert ce["oi"] == 1000.0 and ce["tsym"] and ce["iv"] is None  # existing fields kept
    assert chain["oi_change_basis"] == "since_first_seen_today" and chain["stale"] is False


def test_existing_ltp_is_not_overwritten(deps, fake_kite) -> None:
    manager = Manager()
    manager.snapshot["per_expiry"][EXPIRY]["rows"][2]["ce"]["ltp"] = 105.0
    quote_all(fake_kite, manager)
    chain = asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    ce = next(r for r in chain["chain"] if r["strike"] == 22500)["ce"]
    assert ce["ltp"] == 105.0 and ce["change"] == pytest.approx(5.0)


def test_oi_change_is_measured_from_the_first_oi_seen_today(deps, fake_kite) -> None:
    manager = Manager()
    quote_all(fake_kite, manager)
    first = asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    assert any("first open-interest sample" in w for w in first["warnings"])
    assert all(r["ce"]["oi_change"] == 0 for r in first["chain"])
    fake_kite.raw_quotes["NFO:NIFTY" + EXPIRY[-2:] + "22500CE"]["oi"] = 1400.0
    deps.cache._memory._items = {k: v for k, v in deps.cache._memory._items.items() if "chainq" not in k}
    second = asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    assert not any("first open-interest sample" in w for w in second["warnings"])
    by = {r["strike"]: r for r in second["chain"]}
    assert by[22500]["ce"]["oi_change"] == 400.0 and by[22500]["pe"]["oi_change"] == 0


def test_window_caps_the_keys_sent_to_kite(deps, fake_kite) -> None:
    manager = Manager(n=101)
    quote_all(fake_kite, manager)
    asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager), window=2))
    assert len(fake_kite.quote_keys) == 2 * (2 * 2 + 1)
    assert clamp_window(500) == MAX_WINDOW and clamp_window(0) == DEFAULT_WINDOW_OR_ONE
    assert 2 * (2 * MAX_WINDOW + 1) <= 500
    far = [r for r in window_rows(chain_of(manager)["chain"], 22500, 2)]
    assert [r["strike"] for r in far] == [22400, 22450, 22500, 22550, 22600]


DEFAULT_WINDOW_OR_ONE = 15  # clamp_window(0) falls back to the default (falsy window)


def test_quote_failure_keeps_the_chain_with_null_fields_and_a_warning(deps, fake_kite) -> None:
    manager = Manager()
    fake_kite.fail = True
    chain = asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    assert len(chain["chain"]) == 5
    leg = chain["chain"][2]["ce"]
    assert leg["volume"] is None and leg["bid"] is None and leg["oi_change"] is None
    assert any("live option quotes unavailable" in w for w in chain["warnings"])


def test_closed_market_serves_last_traded_prices_stale_and_cached_ten_minutes(deps, fake_kite) -> None:
    async def closed() -> bool:
        return False

    deps.is_market_open = closed
    manager = Manager()
    quote_all(fake_kite, manager)
    first = asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    assert first["stale"] is True and "Market closed: last traded prices" in first["warnings"]
    assert fake_kite.calls.count("quote") == 1


def test_unknown_spot_is_filled_from_the_index_quote(deps, fake_kite) -> None:
    manager = Manager()
    manager.snapshot["spot_ltp"] = None
    manager.snapshot["per_expiry"][EXPIRY]["atm_strike"] = None
    fake_kite.index["NIFTY 50"]["ltp"] = 22520.0
    quote_all(fake_kite, manager)
    chain = asyncio.run(enrich_chain(deps, "NIFTY", chain_of(manager)))
    assert chain["spot_ltp"] == 22520.0 and chain["atm_strike"] == 22500


# -- walls, PCR, max pain -----------------------------------------------------------------

ROWS = [
    {"strike": 100, "ce": {"oi": 10, "oi_change": 1}, "pe": {"oi": 500, "oi_change": 50}},
    {"strike": 110, "ce": {"oi": 20, "oi_change": 2}, "pe": {"oi": 300, "oi_change": 30}},
    {"strike": 120, "ce": {"oi": 800, "oi_change": 80}, "pe": {"oi": 20, "oi_change": -10}},
    {"strike": 130, "ce": {"oi": 600, "oi_change": 20}, "pe": {"oi": 10, "oi_change": 0}},
]


def test_walls_pcr_and_max_pain() -> None:
    profile = compute_oi_profile(ROWS, spot=115.0)
    assert profile["call_wall"] == 120 and profile["put_wall"] == 100  # max ce_oi above, max pe_oi below spot
    assert profile["pcr_oi"] == pytest.approx(round(830 / 1430, 2))
    assert profile["pcr_oi_change"] == pytest.approx(round(70 / 103, 2))
    assert profile["strikes"][0] == {"strike": 100.0, "ce_oi": 10.0, "pe_oi": 500.0, "ce_oi_change": 1.0, "pe_oi_change": 50.0}
    assert profile["max_pain"] in (100.0, 110.0, 120.0, 130.0)


def test_walls_are_null_without_spot_or_oi_on_that_side() -> None:
    assert compute_oi_profile(ROWS, None)["call_wall"] is None
    assert compute_oi_profile(ROWS, 50.0)["put_wall"] is None  # no strike below spot
    assert compute_oi_profile([{"strike": 1, "ce": None, "pe": None}], 1.0)["pcr_oi"] is None


# -- routes -------------------------------------------------------------------------------


def client_for(manager: Manager, deps) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_options_session_manager] = lambda: manager
    app.dependency_overrides[get_market_deps] = lambda: deps
    return TestClient(app)


def test_chain_route_returns_new_fields_and_window_limit(deps, fake_kite) -> None:
    manager = Manager()
    quote_all(fake_kite, manager)
    client = client_for(manager, deps)
    body = client.get("/api/options/underlyings/NIFTY/chain").json()
    assert body["chain"][2]["ce"]["volume"] == 100 and body["window"] == 15
    assert client.get("/api/options/underlyings/NIFTY/chain?window=41").status_code == 422


def test_oi_profile_route(deps, fake_kite) -> None:
    manager = Manager()
    quote_all(fake_kite, manager)
    body = client_for(manager, deps).get("/api/options/underlyings/NIFTY/analytics/oi-profile?window=5").json()
    assert set(body) >= {"spot", "strikes", "max_pain", "call_wall", "put_wall", "pcr_oi", "pcr_oi_change", "stale", "warnings"}
    assert len(body["strikes"]) == 5 and body["strikes"][0]["ce_oi"] is not None
    assert body["call_wall"] == 22600 and body["put_wall"] == 22500  # OI grows with strike; spot 22510


def test_iv_smile_route_nulls_expiry_fallback_and_limits_expiries(deps) -> None:
    manager = Manager(with_iv=True)
    manager.snapshot["per_expiry"][NEXT_EXPIRY]["rows"][1]["ce"]["iv_source"] = "expiry_fallback"
    client = client_for(manager, deps)
    body = client.get("/api/options/underlyings/NIFTY/analytics/iv-smile").json()
    assert [e["expiry"] for e in body["expiries"]] == [EXPIRY, NEXT_EXPIRY]
    near, nxt = body["expiries"]
    assert near["atm_strike"] == 22500 and near["atm_iv"] == pytest.approx(0.14)
    assert near["strikes"][0] == {"strike": 22400.0, "ce_iv": 0.14, "pe_iv": 0.14}
    assert nxt["strikes"][1]["ce_iv"] is None and nxt["strikes"][1]["pe_iv"] == 0.14
    assert client.get("/api/options/underlyings/NIFTY/analytics/iv-smile?expiries=a,b,c").status_code == 422


def test_iv_smile_with_no_iv_is_503_then_serves_last_good_stale(deps) -> None:
    manager = Manager(with_iv=True)
    client = client_for(manager, deps)
    assert client.get("/api/options/underlyings/NIFTY/analytics/iv-smile").json()["stale"] is False
    for row in manager.snapshot["per_expiry"][EXPIRY]["rows"] + manager.snapshot["per_expiry"][NEXT_EXPIRY]["rows"]:
        row["ce"]["iv"] = row["pe"]["iv"] = None  # market closed: the session lost its prices
    for key, (expires, raw) in list(deps.cache._memory._items.items()):  # age the cached record past its TTL
        if "ivsmile" in key:
            record = json.loads(raw)
            record["at"] = "2020-01-01T00:00:00Z"
            deps.cache._memory._items[key] = (expires, json.dumps(record))
    body = client.get("/api/options/underlyings/NIFTY/analytics/iv-smile").json()
    assert body["stale"] is True and body["expiries"][0]["atm_iv"] == pytest.approx(0.14)
    fresh = client_for(Manager(), deps.__class__(**{**deps.__dict__, "cache": type(deps.cache)(None)}))
    assert fresh.get("/api/options/underlyings/NIFTY/analytics/iv-smile").status_code == 503


def test_empty_session_chain_is_rebuilt_from_the_catalog_when_the_market_is_closed(deps, fake_kite) -> None:
    async def closed() -> bool:
        return False

    deps.is_market_open = closed
    manager = Manager()
    manager.snapshot["spot_ltp"] = None
    manager.snapshot["per_expiry"][EXPIRY] = {"atm_strike": None, "rows": []}
    fake_kite.index["NIFTY 50"]["ltp"] = 22510.0
    body = client_for(manager, deps).get("/api/options/underlyings/NIFTY/chain").json()
    assert body["stale"] is True and "Market closed: last traded prices" in body["warnings"]
    assert any("instrument catalog" in w for w in body["warnings"])
    assert body["spot_ltp"] == 22510.0 and body["atm_strike"] == 22500
    ce = next(r for r in body["chain"] if r["strike"] == 22500)["ce"]
    assert ce["ltp"] == 110.0 and ce["volume"] == 7.0 and ce["bid"] == 109.0 and ce["change"] == pytest.approx(5.0)
    assert set(ce) >= {"token", "tsym", "iv", "oi", "oi_change", "bid_qty", "ask_qty", "prev_close", "change_pct"}
    profile = client_for(manager, deps).get("/api/options/underlyings/NIFTY/analytics/oi-profile").json()
    assert profile["stale"] is True and profile["pcr_oi"] == pytest.approx(round(6000 / 7000, 2))
    assert fake_kite.calls.count("option_quotes:NIFTY:15") == 1  # one catalog fetch, cached 10 min
