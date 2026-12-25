from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.app import admin_credentials
from backend.app.auth import ACCESS_COOKIE_NAME, AppUser, auth_exempt_path, create_access_token, get_optional_app_user
from backend.market.deps import get_market_deps
from backend.market.router import router, worker_router
from backend.shared.serialization import _hash_token
from tests.market.conftest import FakeYahoo

ENVELOPE_KEYS = {"data", "as_of", "source", "stale", "warnings"}


@pytest.fixture(autouse=True)
def _jwt_secret(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APP_JWT_SECRET", "test-app-jwt-secret")
    monkeypatch.setenv("JWT_SECRET", "test-app-jwt-secret")
    admin_credentials.reset_cache()
    monkeypatch.setattr(admin_credentials, "read", lambda: admin_credentials.Credential())
    yield
    admin_credentials.reset_cache()


class _WorkerRepo:
    def __init__(self, raw_token: str, actions: list[str]) -> None:
        self._hash = _hash_token(raw_token)
        self._token = SimpleNamespace(token_id="tok-1", status="active", expires_at=None, allowed_actions=actions)

    async def get_token_by_hash(self, token_hash: str):
        return self._token if token_hash == self._hash else None

    async def touch_token(self, _token_id: str):
        return datetime.now(timezone.utc)


def build_client(deps, worker_actions=("market:read",)) -> TestClient:
    app = FastAPI()
    app.state.algo_worker_repository = _WorkerRepo("kwa_ok", list(worker_actions))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api") or auth_exempt_path(path):
            return await call_next(request)
        if get_optional_app_user(request) is None:
            return JSONResponse(status_code=401, content={"detail": "App authentication required"})
        return await call_next(request)

    app.include_router(router)
    app.include_router(worker_router)
    app.dependency_overrides[get_market_deps] = lambda: deps
    client = TestClient(app)
    client.cookies.set(ACCESS_COOKIE_NAME, create_access_token(AppUser(username="admin", role="admin")))
    return client


@pytest.fixture()
def client(deps, fake_biquote):
    async def constituents(_source_list):
        return [{"tradingsymbol": "AAA", "sector": "IT", "index_weight": 100.0, "ltp": 1.0, "close": 1.0, "change_1d": 0.0}], []

    deps.constituents = constituents
    fake_biquote.events_payload = [{"id": "e1", "time": "2026-12-12T00:00:00Z", "timeMode": "day", "countryCode": "IN", "name": "CPI", "importance": "high"}]
    return build_client(deps)


GOOD_CALLS = [
    "/api/market/indices",
    "/api/market/indices?symbols=NIFTY 50,INDIA VIX",
    "/api/market/candles?symbol=NIFTY 50&interval=5m",
    "/api/market/candles?symbol=NIFTY 50&interval=1D&from=2026-06-01&to=2026-12-01",
    "/api/market/movers?index=NIFTY 50",
    "/api/market/volatility?symbol=NIFTY 50&lookback_years=1&windows=5,22&custom_days=30",
    "/api/market/volatility?symbol=NIFTY 50&lookback_years=1&mode=iv",
    "/api/market/returns?symbols=NIFTY 50&periods=1D,1W",
    "/api/market/options-snapshot?underlying=NIFTY",
    "/api/market/global",
    "/api/market/calendar?from=2026-12-12&to=2026-12-18",
]


@pytest.mark.parametrize("url", GOOD_CALLS)
def test_every_endpoint_returns_200_with_the_envelope(client, url) -> None:
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert set(response.json()) == ENVELOPE_KEYS


def test_options_snapshot_content(client) -> None:
    data = client.get("/api/market/options-snapshot?underlying=NIFTY").json()["data"]
    assert data["atm_strike"] == 22500 and data["straddle"] == pytest.approx(200.0)
    assert data["expected_move_pct"] == pytest.approx(200.0 / 22510.0 * 100)
    assert data["pcr"] == pytest.approx(round(6000 / 7000, 2)) and data["max_pain"] == 22500
    assert data["days_to_expiry"] == 7 and data["oi_change_basis"] == "since_first_seen_today"
    ce = [x for x in data["oi_buildup"] if x["type"] == "CE"]
    assert [x["strike"] for x in ce] == [22600.0, 22500.0, 22400.0]  # by OI desc


def test_unauthenticated_requests_are_refused(deps) -> None:
    anonymous = build_client(deps)
    anonymous.cookies.clear()
    assert anonymous.get("/api/market/global").status_code == 401


@pytest.mark.parametrize(
    "url",
    [
        "/api/market/indices?symbols=NOPE",
        "/api/market/candles?symbol=NIFTY 50&interval=7m",
        "/api/market/candles?symbol=NIFTY 50&interval=1m&from=2020-01-01&to=2026-01-01",
        "/api/market/candles",
        "/api/market/movers?index=NIFTY IT",
        "/api/market/volatility?symbol=NIFTY 50&lookback_years=2",
        "/api/market/volatility?symbol=NSE:RELIANCE&mode=iv",
        "/api/market/returns?periods=9Y",
        "/api/market/options-snapshot?underlying=SENSEX",
        "/api/market/calendar?from=bad&to=2026-12-18",
    ],
)
def test_bad_input_is_422(client, url) -> None:
    assert client.get(url).status_code == 422


def test_source_outage_is_503_with_code_and_stale_is_served(client, fake_kite, deps) -> None:
    fake_kite.fail = True
    response = client.get("/api/market/indices")
    assert response.status_code == 503
    assert response.json() == {"code": "MARKET_SOURCE_UNAVAILABLE", "source": "kite"}

    fake_kite.fail = False
    assert client.get("/api/market/indices").status_code == 200
    import backend.market.indices as indices_mod

    original = indices_mod.TTL_SECONDS
    indices_mod.TTL_SECONDS = 0
    try:
        fake_kite.fail = True
        stale = client.get("/api/market/indices")
    finally:
        indices_mod.TTL_SECONDS = original
    assert stale.status_code == 200 and stale.json()["stale"] is True
    assert any("kite unavailable" in w for w in stale.json()["warnings"])


def test_worker_twin_needs_a_worker_token_with_market_read(deps) -> None:
    client = build_client(deps)
    client.cookies.clear()
    url = "/api/algo-workers/worker/market-data/global"
    assert client.get(url).status_code == 401
    ok = client.get(url, headers={"Authorization": "Bearer kwa_ok"})
    assert ok.status_code == 200 and set(ok.json()) == ENVELOPE_KEYS

    limited = build_client(deps, worker_actions=("orders:read",))
    limited.cookies.clear()
    assert limited.get(url, headers={"Authorization": "Bearer kwa_ok"}).status_code == 403


def test_yahoo_outage_serves_503_source_yfinance(client, deps) -> None:
    deps.yahoo = FakeYahoo()
    deps.yahoo.fail = True
    response = client.get("/api/market/global")
    assert response.status_code == 503 and response.json()["source"] == "yfinance"


def test_oi_change_is_measured_from_the_first_oi_seen_today(deps) -> None:
    import asyncio

    import backend.market.options_snapshot as snap
    from tests.market.conftest import FakeOptionsManager

    manager = FakeOptionsManager()

    async def provider(_request, _underlying):
        return manager

    deps.options_manager = provider
    original = snap.TTL_SECONDS
    snap.TTL_SECONDS = 0
    try:
        first = asyncio.run(snap.get_options_snapshot(deps, None, "NIFTY"))
        assert any("first open-interest sample" in w for w in first.warnings)
        assert all(x["oi_change"] == 0 for x in first.data["oi_buildup"])
        rows = manager.snapshot["per_expiry"][manager.expiry]["rows"]
        rows[2]["ce"]["oi"] = 4500  # 22600 CE: 4000 -> 4500
        rows[0]["pe"]["oi"] = 2000  # 22400 PE: 3000 -> 2000
        second = asyncio.run(snap.get_options_snapshot(deps, None, "NIFTY"))
    finally:
        snap.TTL_SECONDS = original
    assert not any("first open-interest sample" in w for w in second.warnings)
    by = {(x["strike"], x["type"]): x for x in second.data["oi_buildup"]}
    assert by[(22600.0, "CE")]["oi_change"] == 500 and by[(22400.0, "PE")]["oi_change"] == -1000
    assert by[(22500.0, "CE")]["oi_change"] == 0
    assert second.data["oi_change_basis"] == "since_first_seen_today"


def test_closed_market_snapshot_uses_one_batched_quote_of_last_traded_prices(deps, fake_kite) -> None:
    import asyncio

    import backend.market.options_snapshot as snap
    from tests.market.conftest import FakeOptionsManager

    manager = FakeOptionsManager()
    for row in manager.snapshot["per_expiry"][manager.expiry]["rows"]:  # session has no prices off-hours
        row["ce"] = row["pe"] = None
    manager.snapshot["spot_ltp"] = None
    manager.snapshot["per_expiry"][manager.expiry]["atm_strike"] = None

    async def provider(_request, _underlying):
        return manager

    async def closed() -> bool:
        return False

    deps.options_manager, deps.is_market_open = provider, closed
    fake_kite.index["NIFTY 50"]["ltp"] = 22510.0
    result = asyncio.run(snap.get_options_snapshot(deps, None, "NIFTY"))
    data = result.data
    assert "Market closed: last traded prices" in result.warnings
    assert not any("ATM option prices unavailable" in w for w in result.warnings)
    assert data["spot"] == 22510.0 and data["atm_strike"] == 22500 and data["straddle"] == pytest.approx(200.0)
    assert data["expected_move_pct"] == pytest.approx(200.0 / 22510.0 * 100)
    assert data["pcr"] == pytest.approx(round(6000 / 7000, 2)) and data["max_pain"] == 22500
    assert [x["strike"] for x in data["oi_buildup"] if x["type"] == "PE"][0] == 22400.0  # highest PE OI
    assert fake_kite.calls.count("option_quotes:NIFTY:15") == 1
    asyncio.run(snap.get_options_snapshot(deps, None, "NIFTY"))  # served from the 10 minute cache
    assert fake_kite.calls.count("option_quotes:NIFTY:15") == 1


def test_calendar_route_without_dates_returns_200(client) -> None:
    assert client.get("/api/market/calendar").status_code == 200


def test_zerodha_notices_are_cached_read_only_and_restricted(client, monkeypatch):
    calls = []

    async def download(feed):
        calls.append(feed)
        return b"""<rss><channel>
        <item><title>Expiry update</title><link>https://nsearchives.nseindia.in/a.pdf</link>
          <pubDate>Wed, 23 Dec 2026 20:30:00 +0000</pubDate><description>ignored</description></item>
        <item><title>Unknown</title><link>https://zerodha.com@example.com/</link>
          <pubDate>Wed, 23 Dec 2026 19:30:00 +0000</pubDate></item>
        </channel></rss>"""

    monkeypatch.setattr("backend.market.sources.zerodha._download", download)
    url = "/api/market/zerodha/circulars"
    for _ in range(2):
        result = client.get(url).json()
        assert result["source"] == "zerodha"
        assert result["data"] == [{"day": "2026-12-24", "title": "Expiry update", "url": "https://nsearchives.nseindia.in/a.pdf"}]
    assert client.get("/api/market/zerodha/unknown").status_code == 422
    client.cookies.clear()
    assert client.get(url).status_code == 401
    assert calls == ["circulars"]


def test_a_failed_zerodha_feed_is_not_downloaded_again_at_once(client, monkeypatch):
    calls = []

    async def download(feed):
        calls.append(feed)
        raise TimeoutError("down")

    monkeypatch.setattr("backend.market.sources.zerodha._download", download)
    for feed in ("bulletin", "bulletin", "circulars"):
        assert client.get(f"/api/market/zerodha/{feed}").status_code == 503
    assert calls == ["bulletin", "circulars"]


def test_zerodha_india_preserves_date_only_and_rejects_layout_drift(client, monkeypatch):
    async def download(feed):
        return b"""<table><tr data-country="IN" data-date="Fri, 01 Jan 2100">
          <td class="event-name">GDP<button>Remind me</button></td><td><span class="importance h">High</span></td>
          <td class="prev">0</td><td class="actual ">-</td><td class="unit">%</td></tr>
          <tr data-country="US"><td class="event-name">Other</td></tr></table>"""

    monkeypatch.setattr("backend.market.sources.zerodha._download", download)
    result = client.get("/api/market/zerodha/india").json()
    assert result["data"] == [{"day": "2100-01-01", "title": "GDP", "importance": "High", "prev": "0",
                               "unit": "%", "url": "https://zerodha.com/markets/"}]
    assert client.get("/api/market/zerodha/bulletin").status_code == 503


def test_zerodha_low_only_calendar_is_empty_but_missing_importance_is_an_error(client, monkeypatch):
    from backend.market.sources import zerodha

    page = b"""<table><tr data-country="IN" data-date="Fri, 01 Jan 2100">
        <td class="event-name">Survey</td><td><span class="importance l">Low</span></td></tr></table>"""

    async def download(feed):
        return page

    monkeypatch.setattr(zerodha, "_download", download)
    result = client.get("/api/market/zerodha/india")
    assert result.status_code == 200 and result.json()["data"] == []
    with pytest.raises(ValueError, match="missing event importance"):
        zerodha._india(page.replace(b"Low", b""))
