from __future__ import annotations

import asyncio
from datetime import date, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.market.deps import get_market_deps
from backend.options.api.market_router import get_options_session_manager, router as market_router
from tests.options.test_options_execution_routes import OPTIONS, _client as _worker_client


# Expiries are derived from today so the ``nearest`` selector keeps resolving
# instead of matching a fixture date that has since expired.
_TODAY = date.today()
_NEAREST_EXPIRY = _TODAY + timedelta(days=7)
_MID_EXPIRY = _TODAY + timedelta(days=14)
_FAR_EXPIRY = _TODAY + timedelta(days=28)

_NEAREST_EXPIRY_ISO = _NEAREST_EXPIRY.isoformat()
_MID_EXPIRY_ISO = _MID_EXPIRY.isoformat()
_FAR_EXPIRY_ISO = _FAR_EXPIRY.isoformat()

_MONTH_CODES = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def _contract_tsym(expiry: date, strike: int, option_type: str) -> str:
    return f"NIFTY{expiry:%y}{_MONTH_CODES[expiry.month - 1]}{strike}{option_type}"


class _FakeInstrumentRepo:
    def normalize_underlying_symbol(self, value: str):
        return value.strip().upper(), None


class _FakeManager:
    def __init__(self, snapshot: dict | None):
        self.instrument_repo = _FakeInstrumentRepo()
        self._snapshot = snapshot
        self.start_sessions_calls: list[tuple[list[dict], bool]] = []

    def normalize_underlying_symbol(self, value: str):
        return value.strip().upper()

    def get_snapshot(self, _underlying: str):
        return self._snapshot

    async def start_sessions(self, items: list[dict], replace: bool = False):
        self.start_sessions_calls.append((items, replace))

    def get_watchlist(self):
        return [{"underlying": self._snapshot.get("underlying", "NIFTY"), "is_running": True}] if self._snapshot else []


class _StartingManager(_FakeManager):
    """Starts the session inside ensure_session, mirroring the live manager."""

    def __init__(self, snapshot: dict):
        super().__init__(None)
        self._ready_snapshot = snapshot
        self.ensure_calls: list[str] = []

    async def ensure_session(self, underlying: str) -> bool:
        self.ensure_calls.append(underlying)
        await asyncio.sleep(0)
        self._snapshot = self._ready_snapshot
        return True


class _NeverReadyManager(_FakeManager):
    def __init__(self):
        super().__init__(None)

    async def ensure_session(self, _underlying: str) -> bool:
        await asyncio.Event().wait()
        return False


class _OfflineDeps:
    """Minimal market deps so route tests never open Redis or Kite."""

    class _Cache:
        async def get_or_fetch(self, *_args, **_kwargs):
            raise RuntimeError("offline")

        async def merge_baseline(self, *_args, **_kwargs):
            return {}, True

    def __init__(self):
        self.cache = self._Cache()

    async def is_market_open(self) -> bool:
        return False


def _build_snapshot() -> dict:
    return {
        "underlying": "NIFTY",
        "spot_ltp": 22520.0,
        "updated_at": "2026-04-29T10:00:00Z",
        "expiries": [_NEAREST_EXPIRY_ISO, _MID_EXPIRY_ISO, _FAR_EXPIRY_ISO],
        "per_expiry": {
            _NEAREST_EXPIRY_ISO: {
                "atm_strike": 22500,
                "rows": [
                    {
                        "strike": 22450,
                        "CE": {
                            "token": 1001,
                            "tsym": _contract_tsym(_NEAREST_EXPIRY, 22450, "CE"),
                            "ltp": 121.0,
                            "oi": 100,
                            "delta": 0.58,
                            "lot_size": 75,
                        },
                        "PE": {
                            "token": 2001,
                            "tsym": _contract_tsym(_NEAREST_EXPIRY, 22450, "PE"),
                            "ltp": 84.0,
                            "oi": 140,
                            "delta": -0.42,
                            "lot_size": 75,
                        },
                    },
                    {
                        "strike": 22500,
                        "CE": {
                            "token": 1002,
                            "tsym": _contract_tsym(_NEAREST_EXPIRY, 22500, "CE"),
                            "ltp": 101.0,
                            "oi": 130,
                            "delta": 0.51,
                            "lot_size": 75,
                        },
                        "PE": {
                            "token": 2002,
                            "tsym": _contract_tsym(_NEAREST_EXPIRY, 22500, "PE"),
                            "ltp": 96.0,
                            "oi": 160,
                            "delta": -0.49,
                            "lot_size": 75,
                        },
                    },
                    {
                        "strike": 22550,
                        "CE": {
                            "token": 1003,
                            "tsym": _contract_tsym(_NEAREST_EXPIRY, 22550, "CE"),
                            "ltp": 86.0,
                            "oi": 90,
                            "delta": 0.44,
                            "lot_size": 75,
                        },
                        "PE": {
                            "token": 2003,
                            "tsym": _contract_tsym(_NEAREST_EXPIRY, 22550, "PE"),
                            "ltp": 115.0,
                            "oi": 170,
                            "delta": -0.56,
                            "lot_size": 75,
                        },
                    },
                ],
            },
            _MID_EXPIRY_ISO: {"atm_strike": 22500, "rows": []},
            _FAR_EXPIRY_ISO: {"atm_strike": 22500, "rows": []},
        },
    }


def _client(snapshot: dict | None):
    app = FastAPI()
    app.include_router(market_router)
    app.dependency_overrides[get_options_session_manager] = lambda: _FakeManager(snapshot)
    client, _ = _worker_client(app)
    return client


def _client_for(manager):
    app = FastAPI()
    app.include_router(market_router)
    app.dependency_overrides[get_options_session_manager] = lambda: manager
    app.dependency_overrides[get_market_deps] = lambda: _OfflineDeps()
    client, _ = _worker_client(app)
    return client


def test_market_session_route_returns_snapshot_packet():
    response = _client(_build_snapshot()).get("/api/options/underlyings/NIFTY/session")
    assert response.status_code == 200
    body = response.json()
    assert body["underlying"] == "NIFTY"
    assert "expiries" in body
    assert body["snapshot"]["updated_at"] == "2026-04-29T10:00:00Z"


def test_start_sessions_route_delegates_to_manager():
    snapshot = _build_snapshot()
    manager = _FakeManager(snapshot)
    app = FastAPI()
    app.include_router(market_router)
    app.dependency_overrides[get_options_session_manager] = lambda: manager
    client = TestClient(app)

    response = client.post(
        "/api/options/sessions",
        json={
            "replace": False,
            "items": [
                {"underlying": "NIFTY", "window": 12, "cadence_sec": 5},
                {"underlying": "BANKNIFTY", "window": 12, "cadence_sec": 5},
            ],
        },
    )

    assert response.status_code == 200
    assert manager.start_sessions_calls == [([
        {"underlying": "NIFTY", "window": 12, "cadence_sec": 5},
        {"underlying": "BANKNIFTY", "window": 12, "cadence_sec": 5},
    ], False)]


def test_start_sessions_route_rejects_window_over_30():
    snapshot = _build_snapshot()
    manager = _FakeManager(snapshot)
    app = FastAPI()
    app.include_router(market_router)
    app.dependency_overrides[get_options_session_manager] = lambda: manager
    client = TestClient(app)

    response = client.post("/api/options/sessions", json={"items": [{"underlying": "NIFTY", "window": 31}]})
    assert response.status_code == 422


def test_market_routes_return_option_session_not_found_when_missing():
    response = _client(None).get("/api/options/underlyings/NIFTY/session")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "OPTION_SESSION_NOT_FOUND"


def test_market_chain_route_uses_selector_consistently():
    response = _client(_build_snapshot()).get("/api/options/underlyings/NIFTY/chain", params={"expiry": "nearest"})
    assert response.status_code == 200
    body = response.json()
    assert body["underlying"] == "NIFTY"
    assert body["expiry"] == _NEAREST_EXPIRY_ISO
    assert isinstance(body["chain"], list)


def test_market_session_scoped_routes_await_ensure_on_first_call():
    paths = [
        "/api/options/underlyings/NIFTY/session",
        "/api/options/underlyings/NIFTY/expiries",
        "/api/options/underlyings/NIFTY/chain?expiry=nearest",
        "/api/options/underlyings/NIFTY/analytics/oi-profile?expiry=nearest",
        "/api/options/underlyings/NIFTY/analytics/pcr?expiry=nearest",
        "/api/options/underlyings/NIFTY/analytics/max-pain?expiry=nearest",
    ]
    for path in paths:
        manager = _StartingManager(_build_snapshot())
        response = _client_for(manager).get(path)
        assert response.status_code == 200, (path, response.text)
        assert manager.ensure_calls == ["NIFTY"], path


def test_market_chain_route_bounds_a_stuck_session_start(monkeypatch):
    import backend.options.api.market_router as market_router_module

    monkeypatch.setattr(market_router_module, "OPTION_SESSION_READY_TIMEOUT_S", 0.05)
    response = _client_for(_NeverReadyManager()).get("/api/options/underlyings/NIFTY/chain")
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail["code"] == "OPTION_SESSION_NOT_FOUND"
    assert detail["retry_after_s"] == 2


def test_market_chain_route_keeps_the_unavailable_runtime_error():
    app = FastAPI()
    app.include_router(market_router)
    response = TestClient(app).get("/api/options/underlyings/NIFTY/chain")
    assert response.status_code == 503
    assert response.json()["detail"] == "Market runtime not available"


def test_market_mini_chain_route_with_window_2():
    response = _client(_build_snapshot()).get(
        f"{OPTIONS}/underlyings/NIFTY/mini-chain",
        params={"expiry": "nearest", "window": 2},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["underlying"] == "NIFTY"
    assert body["expiry"] == _NEAREST_EXPIRY_ISO
    assert "contracts" in body


def test_market_mini_chain_route_rejects_invalid_window():
    response = _client(_build_snapshot()).get(
        f"{OPTIONS}/underlyings/NIFTY/mini-chain",
        params={"expiry": "nearest", "window": 0},
    )
    assert response.status_code == 422


def test_market_greeks_route_returns_contracts():
    response = _client(_build_snapshot()).get(f"{OPTIONS}/underlyings/NIFTY/greeks", params={"expiry": "nearest"})
    assert response.status_code == 200
    body = response.json()
    assert body["underlying"] == "NIFTY"
    assert body["expiry"] == _NEAREST_EXPIRY_ISO
    assert "contracts" in body


def test_market_selection_resolve_exact_strike():
    response = _client(_build_snapshot()).post(
        f"{OPTIONS}/underlyings/NIFTY/selection/resolve",
        json={
            "expiry": "nearest",
            "legs": [{"option_type": "CE", "strike": 22500}],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["underlying"] == "NIFTY"
    assert body["expiry"] == _NEAREST_EXPIRY_ISO
    assert body["resolved"][0]["resolver"] == "exact"
    assert body["resolved"][0]["strike"] == 22500.0


def test_market_selection_resolves_delta_target_from_snapshot_greeks():
    response = _client(_build_snapshot()).post(
        f"{OPTIONS}/underlyings/NIFTY/selection/resolve",
        json={
            "expiry": "nearest",
            "legs": [{"option_type": "CE", "delta_target": 0.3}],
        },
    )
    assert response.status_code == 200
    body = response.json()
    resolved = body["resolved"][0]
    assert resolved["resolver"] == "delta"
    assert resolved["strike"] == 22550.0
    assert resolved["resolution_meta"]["resolved_delta"] == 0.44


def test_market_selection_resolves_target_delta_alias():
    response = _client(_build_snapshot()).post(
        f"{OPTIONS}/underlyings/NIFTY/selection/resolve",
        json={
            "expiry": "nearest",
            "legs": [{"option_type": "PE", "target_delta": 0.42}],
        },
    )
    assert response.status_code == 200
    resolved = response.json()["resolved"][0]
    assert resolved["resolver"] == "delta"
    assert resolved["strike"] == 22450.0
    assert resolved["resolution_meta"]["delta_comparison"] == "magnitude"


def test_market_selection_returns_delta_unresolvable_when_snapshot_lacks_deltas():
    snapshot = _build_snapshot()
    for row in snapshot["per_expiry"][_NEAREST_EXPIRY_ISO]["rows"]:
        row["CE"].pop("delta", None)
    response = _client(snapshot).post(
        f"{OPTIONS}/underlyings/NIFTY/selection/resolve",
        json={
            "expiry": "nearest",
            "legs": [{"option_type": "CE", "delta_target": 0.3}],
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "OPTION_DELTA_SELECTION_UNRESOLVABLE"


def test_market_selection_rejects_malformed_offset_contract_token():
    snapshot = _build_snapshot()
    snapshot["per_expiry"][_NEAREST_EXPIRY_ISO]["rows"][2]["CE"]["token"] = "bad-token"
    response = _client(snapshot).post(
        f"{OPTIONS}/underlyings/NIFTY/selection/resolve",
        json={
            "expiry": "nearest",
            "legs": [{"option_type": "CE", "offset": "OTM1"}],
        },
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "OPTION_SELECTION_UNRESOLVABLE"
    assert "Invalid instrument token" in detail["message"]


def test_market_analytics_routes_return_value_packets():
    client = _client(_build_snapshot())
    pcr = client.get("/api/options/underlyings/NIFTY/analytics/pcr", params={"expiry": "nearest"})
    max_pain = client.get("/api/options/underlyings/NIFTY/analytics/max-pain", params={"expiry": "nearest"})

    assert pcr.status_code == 200
    assert max_pain.status_code == 200
    assert pcr.json()["underlying"] == "NIFTY"
    assert max_pain.json()["underlying"] == "NIFTY"
    assert pcr.json()["expiry"] == _NEAREST_EXPIRY_ISO
    assert max_pain.json()["expiry"] == _NEAREST_EXPIRY_ISO


def test_market_routes_reject_unavailable_expiry_selector():
    response = _client(_build_snapshot()).get(
        "/api/options/underlyings/NIFTY/chain",
        params={"expiry": date(2026, 6, 4).isoformat()},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "OPTION_INVALID_EXPIRY_SELECTOR"
