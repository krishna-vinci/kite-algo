from datetime import date
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.broker_api.mutual_funds.kite_mutual_funds import router
from backend.broker_api.session.kite_session import get_kite


def _client(**reads):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_kite] = lambda: SimpleNamespace(**reads)
    return TestClient(app)


def test_reads_holdings_sips_orders_and_funds():
    client = _client(
        mf_holdings=lambda: [{"tradingsymbol": "INF1", "fund": "Index", "quantity": 10.123, "last_price": 50.5}],
        mf_sips=lambda: [{"sip_id": "S1", "instalment_amount": 1000, "status": "ACTIVE"}],
        mf_orders=lambda: [{"order_id": "O1", "amount": 2500, "provider_only": "kept"}],
        mf_instruments=lambda: [{"tradingsymbol": "INF1", "last_price_date": date(2026, 12, 8)}],
    )
    assert client.get("/api/mf/holdings").json()[0]["quantity"] == 10.123
    assert client.get("/api/mf/sips").json()[0]["instalment_amount"] == 1000
    assert client.get("/api/mf/orders").json()[0]["provider_only"] == "kept"
    assert client.get("/api/mf/instruments").json()[0]["last_price_date"] == "2026-12-08"


def test_no_write_routes_and_kite_errors_are_reported():
    def down():
        raise RuntimeError("provider down")

    client = _client(mf_sips=down)
    assert client.get("/api/mf/sips").status_code == 502
    assert {method for route in router.routes for method in route.methods} == {"GET"}
