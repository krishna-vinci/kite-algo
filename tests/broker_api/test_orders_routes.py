from __future__ import annotations

import os

from fastapi import FastAPI
import pytest
from starlette.routing import Route

pytest_plugins = ("tests.support.kite_writer",)
from tests.support.test_support import install_dependency_stubs, iter_mounted_routes

os.environ.setdefault("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/kite_algo_test")

install_dependency_stubs()

from backend.api.routers import orders_router  # noqa: E402
from backend.app.auth import auth_exempt_path  # noqa: E402

# Read-only routes restored after the c598871 split dropped their decorators.
READ_ROUTES = {
    ("GET", "/api/orders"),
    ("GET", "/api/trades"),
    ("GET", "/api/positions"),
    ("POST", "/api/positions/initialize"),
    ("GET", "/api/positions/realtime"),
    ("GET", "/api/positions/stream"),
    ("POST", "/api/positions/reconcile"),
    ("GET", "/api/order-runtime/status"),
    ("GET", "/api/gtt/triggers"),
    ("GET", "/api/gtt/triggers/{trigger_id}"),
}

# Broker write routes handled outside the owner orders router.
WRITE_ROUTES = {
    ("POST", "/api/orders"),
    ("POST", "/api/orders/basket"),
    ("PUT", "/api/orders/{variety}/{order_id}"),
    ("DELETE", "/api/orders/{variety}/{order_id}"),
    ("POST", "/api/positions/convert"),
    ("POST", "/api/order-runtime/process-now"),
    ("POST", "/api/gtt/triggers"),
    ("PUT", "/api/gtt/triggers/{trigger_id}"),
    ("DELETE", "/api/gtt/triggers/{trigger_id}"),
    ("POST", "/api/webhooks/orders/postback"),
    ("POST", "/api/ws/orders/updates/enable"),
    ("POST", "/api/ws/orders/updates/disable"),
}


def _mounted_http(app: FastAPI) -> set[tuple[str, str]]:
    mounted: set[tuple[str, str]] = set()
    for path, route in iter_mounted_routes(app.router):
        if isinstance(route, Route):
            for method in route.methods or set():
                if method in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                    mounted.add((method, path))
    return mounted


def test_orders_router_registers_read_only_routes_only() -> None:
    app = FastAPI()
    app.include_router(orders_router, prefix="/api")
    mounted = _mounted_http(app)

    missing = sorted(READ_ROUTES - mounted)
    assert not missing, f"Missing restored read-only routes: {missing}"

    registered_write_routes = sorted(WRITE_ROUTES & mounted)
    assert not registered_write_routes, (
        f"Broker write routes must stay unregistered: {registered_write_routes}"
    )


def test_restored_routes_are_cookie_protected() -> None:
    for _method, path in READ_ROUTES:
        assert not auth_exempt_path(path), f"{path} must not be cookie-exempt"


@pytest.fixture
def fake_claims(monkeypatch):
    from unittest.mock import AsyncMock
    from backend.broker_api.orders import service

    monkeypatch.setattr(service, "get_client_account_id", lambda *args, **kwargs: "kite:A")
    monkeypatch.setattr(service.OrdersService, "_claim_placement", lambda *args, **kwargs: "claim-test")
    monkeypatch.setattr(service.OrdersService, "_record_accepted_claim", AsyncMock())
    monkeypatch.setattr(service.OrdersService, "_finish_claim", AsyncMock())


@pytest.mark.asyncio
async def test_kite_place_payload_preserves_autoslice(started_kite_writer, fake_claims) -> None:
    from backend.broker_api.orders.models import PlaceOrderRequest
    from backend.broker_api.orders.service import OrdersService

    calls = []

    class _Kite:
        access_token = "test-token"

        def _post(self, path, *, url_args, params):
            calls.append((path, dict(url_args), dict(params)))
            return {"order_id": "PARENT-1"}

        def place_order(self, **params):
            calls.append(("place_order", {}, dict(params)))
            return "EQUITY-1"

    fno = PlaceOrderRequest.model_validate(
        {
            "exchange": "NFO",
            "tradingsymbol": "NIFTY26OCTFUT",
            "transaction_type": "BUY",
            "variety": "regular",
            "product": "NRML",
            "order_type": "MARKET",
            "quantity": 100,
            "autoslice": True,
        }
    )
    result = await OrdersService().place_order(_Kite(), fno, "corr")
    assert result.order_id == "PARENT-1"
    assert calls[0][0] == "order.place"
    assert calls[0][2]["autoslice"] == "true"

    calls.clear()
    equity = PlaceOrderRequest.model_validate(
        {
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "transaction_type": "BUY",
            "variety": "regular",
            "product": "CNC",
            "order_type": "MARKET",
            "quantity": 1,
        }
    )
    await OrdersService().place_order(_Kite(), equity, "corr")
    assert calls[0][0] == "place_order"
    assert "autoslice" not in calls[0][2]


def _order(order_type: str, **extra):
    from backend.broker_api.orders.models import PlaceOrderRequest

    body = {
        "exchange": "NSE",
        "tradingsymbol": "ITC",
        "transaction_type": "BUY",
        "variety": "regular",
        "product": "MIS",
        "order_type": order_type,
        "quantity": 1,
    }
    body.update(extra)
    return PlaceOrderRequest.model_validate(body)


def _recording_kite(calls, *, raise_exc=None):
    class _Kite:
        access_token = "test-token"

        def _post(self, path, *, url_args, params):
            calls.append((path, dict(params)))
            return {"order_id": "PARENT-1"}

        def place_order(self, **params):
            if raise_exc is not None:
                raise raise_exc
            calls.append(("place_order", dict(params)))
            return "ORDER-1"

    return _Kite()


@pytest.mark.asyncio
async def test_market_orders_get_default_market_protection(monkeypatch, started_kite_writer, fake_claims) -> None:
    """Kite refuses API MARKET orders without market protection (2026-09-30)."""
    from backend.broker_api.orders.service import OrdersService

    monkeypatch.delenv("KITE_DEFAULT_MARKET_PROTECTION", raising=False)
    calls = []

    await OrdersService().place_order(_recording_kite(calls), _order("MARKET"), "corr")
    await OrdersService().place_order(_recording_kite(calls), _order("MARKET", market_protection=5), "corr")
    await OrdersService().place_order(_recording_kite(calls), _order("LIMIT", price=265.5), "corr")
    monkeypatch.setenv("KITE_DEFAULT_MARKET_PROTECTION", "2")
    await OrdersService().place_order(_recording_kite(calls), _order("MARKET"), "corr")
    await OrdersService().place_order(
        _recording_kite(calls),
        _order("MARKET", exchange="NFO", tradingsymbol="NIFTY26OCTFUT", product="NRML", quantity=75, autoslice=True),
        "corr",
    )

    assert calls[0][1]["market_protection"] == -1
    assert calls[1][1]["market_protection"] == 5
    assert calls[2][1].get("market_protection") is None
    assert calls[3][1]["market_protection"] == 2
    assert calls[4][0] == "order.place" and calls[4][1]["market_protection"] == 2


@pytest.mark.asyncio
async def test_kite_input_exception_is_a_definite_rejection(started_kite_writer, fake_claims) -> None:
    from backend.broker_api.orders.service import KiteInputException as InputException
    from backend.broker_api.orders.service import OrdersService

    kite = _recording_kite([], raise_exc=InputException("Market orders without market protection are not allowed via API."))

    with pytest.raises(Exception) as caught:
        await OrdersService().place_order(kite, _order("MARKET"), "corr")

    assert getattr(caught.value, "definite_rejection", False) is True
    assert caught.value.status_code == 400


@pytest.mark.asyncio
async def test_writer_refusal_releases_claim_and_marks_intent_not_sent(monkeypatch, started_kite_writer, fake_claims):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from backend.broker_api.orders import live_order_intents, service
    from backend.broker_api.orders.writer import KiteWriteNotSent
    from backend.execution_accounting import kite_costs

    redis = SimpleNamespace(set=AsyncMock(return_value=True), eval=AsyncMock(return_value=1))
    create_intent = Mock()
    mark_failed = Mock()
    monkeypatch.setattr(service, "get_redis", lambda: redis)
    monkeypatch.setattr(live_order_intents, "create_live_order_intent", create_intent)
    monkeypatch.setattr(live_order_intents, "mark_live_order_intent_failed", mark_failed)
    monkeypatch.setattr(kite_costs, "build_live_order_cost_contract", lambda **_: SimpleNamespace(journal_payload=dict))
    refuse = AsyncMock(side_effect=KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT"))
    monkeypatch.setattr(service, "run_kite_write_action", refuse)
    calls = []
    order = _order("MARKET", attribution={
        "strategy_run_id": "run-1", "strategy_family": "test", "strategy_name": "test",
        "execution_mode": "live", "account_ref": "kite:A", "entry_surface": "test",
        "client_order_ref": "KA123",
    })

    with pytest.raises(KiteWriteNotSent):
        await service.OrdersService().place_order(
            _recording_kite(calls), order, "corr", "key", "session", priority="reduction",
        )

    assert not calls
    create_intent.assert_called_once()
    assert mark_failed.call_args.kwargs["error"]["not_sent"] is True
    assert refuse.await_args.kwargs["priority"] == "reduction"
    assert refuse.await_args.kwargs["deadline"] is not None
    redis.set.assert_awaited_once()
    redis.eval.assert_awaited_once()
    assert redis.eval.await_args.args[-2:] == redis.set.await_args.args


@pytest.mark.asyncio
async def test_market_protection_zero_is_never_sent_and_conversions_keep_a_band(monkeypatch, started_kite_writer):
    from unittest.mock import Mock

    from backend.broker_api.orders.models import ModifyOrderRequest
    from backend.broker_api.orders.service import OrdersService, default_market_protection

    monkeypatch.setenv("KITE_DEFAULT_MARKET_PROTECTION", "0")
    assert default_market_protection() == -1
    with pytest.raises(ValueError, match="Market protection"):
        _order("MARKET", market_protection=0)
    with pytest.raises(ValueError, match="Market protection"):
        ModifyOrderRequest(order_type="SL-M", trigger_price=20, market_protection=0)
    with pytest.raises(ValueError, match="Market protection"):
        ModifyOrderRequest(order_type="LIMIT", price=20, market_protection=2)
    service = OrdersService()
    put = Mock(return_value={"data": {"order_id": "fake"}})
    monkeypatch.setattr(service, "_raw_request", put)
    for change in ({"order_type": "MARKET"}, {"order_type": "SL-M", "trigger_price": 20, "market_protection": 3},
                   {"order_type": "LIMIT", "price": 19}):
        await service.modify_order(_recording_kite([]), "regular", "fake", ModifyOrderRequest(**change), "corr")
    assert [row.kwargs["json"].get("market_protection") for row in put.call_args_list] == [-1, 3, None]
