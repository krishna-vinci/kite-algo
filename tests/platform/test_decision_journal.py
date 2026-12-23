from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.api.routers import strategy_performance
from backend.api.routers.strategies import _strategies_db, require_strategy_owner
from backend.platform import decision_journal as dj

NOW = datetime(2026, 12, 21, 6, tzinfo=timezone.utc)


def row(**values):
    return SimpleNamespace(**{**dict(
        evaluation_id="e", trigger_key="t", job_id="job", status="delivered", at=NOW, decided_at=NOW,
        version=3, target_kind="target_weights", exchange=None, symbol=None, product="CNC", quantity=None,
        momentum={"NSE:ABC": 5, "NSE:NEW": 2}, pullback={"NSE:ABC": 1},
        before_momentum={"NSE:ABC": 4, "NSE:OLD": 3}, before_pullback={},
        plan_id="p", proposal_status="validated", reason_code=None, request_status="rejected",
        refusal_code=None, request_decided_at=NOW,
    ), **values})


def held(symbol, quantity, product="CNC", **values):
    return SimpleNamespace(**{**dict(
        exchange="NSE", tradingsymbol=symbol, product=product, net_quantity=quantity,
        identity_kind="canonical", unresolved_reason=None,
    ), **values})


def compare(positions, target=None, product="CNC", whole=True):
    rows = dj._compare(target or {"NSE:ABC": 6}, product, whole, positions)
    return {r["instrument"]: (r["target"], r["held"], r["status"]) for r in rows}


def test_a_refused_target_lists_planned_changes_and_never_a_fill():
    entry = dj._entry(row(), [], "paper")
    assert entry["outcome"] == "refused"
    assert entry["changes"] == [
        dict(instrument="NSE:ABC", previous=4, target=6),
        dict(instrument="NSE:NEW", previous=0, target=2),
        dict(instrument="NSE:OLD", previous=3, target=0),
    ]
    assert entry["execution"]["status"] == "not_started" and entry["execution"]["steps"] == []
    assert not {"momentum", "next_state", "payload", "reason_code"} & entry.keys()


def test_holds_and_unfinished_decisions_do_not_invent_changes():
    hold = dj._entry(row(status="noop", target_kind=None, plan_id=None, proposal_status=None,
                         request_status=None), [], "paper")
    assert hold["outcome"] == "hold" and hold["changes"] is None
    claimed = row(status="claimed", target_kind=None)
    assert dj._target(claimed) == (None, None)
    assert dj._entry(claimed, [], "paper")["outcome"] == "undecided"


@pytest.mark.parametrize("values", [
    dict(pullback=None), dict(momentum={"ABC": 5}), dict(momentum={"NSE:ABC": "5"}),
    dict(momentum={"NSE:ABC": True}), dict(momentum={"NSE:ABC": -1}), dict(target_kind="option_structure"),
    dict(target_kind="single_instrument"),
])
def test_partial_or_unclear_targets_are_not_recorded(values):
    assert dj._target(row(**values))[0] is None


def test_other_decisions_and_missing_prior_targets_stay_honest():
    single = row(target_kind="single_instrument", exchange="NSE", symbol="XYZ", quantity=0)
    assert dj._changes(*dj._target(single)) == [dict(instrument="NSE:XYZ", previous=None, target=0)]
    first = row(before_momentum=None, before_pullback=None)
    assert {c["previous"] for c in dj._changes(*dj._target(first))} == {None}


def test_compares_only_with_a_verified_book():
    assert compare([held("ABC", 6)]) == {"NSE:ABC": (6, 6, "matched")}
    assert compare([]) == {"NSE:ABC": (6, 0, "different")}
    assert compare(None) == {"NSE:ABC": (6, None, "unknown")}
    # An unmatched row could be the missing share, so its absence proves nothing.
    raw = held("RAW", 6, identity_kind="raw", unresolved_reason="NO_MAPPING")
    assert compare([raw]) == {"NSE:ABC": (6, None, "unknown"), "NSE:RAW": (None, None, "not_in_target")}
    assert compare([raw], whole=False) == {"NSE:ABC": (6, None, "unknown")}


def test_product_is_exact_or_unambiguous():
    both = [held("ABC", 6), held("ABC", 2, "MIS")]
    assert compare(both, product=None) == {"NSE:ABC": (6, None, "unknown")}
    rows = dj._compare({"NSE:ABC": 6}, "CNC", True, both)
    assert [(r["product"], r["held"], r["status"]) for r in rows] == [
        ("MIS", 2, "not_in_target"), ("CNC", 6, "matched"),
    ]


def test_an_unpublished_book_is_unknown():
    db = SimpleNamespace(scalar=lambda *_: None)
    result = dj._comparison(db, dict(sid="s", account="a", mode="paper"), row())
    assert result["holdings_known"] is False and result["matched"] == 0
    assert {r["held"] for r in result["rows"]} == {None}


def test_route_uses_the_signed_in_owner_and_an_explicit_mode(monkeypatch):
    calls = []

    def fake(factory, **kwargs):
        calls.append(kwargs)
        if kwargs["strategy_id"] == "other":
            raise HTTPException(404, "Strategy not found")
        return {"decisions": []}

    monkeypatch.setattr(strategy_performance, "decision_journal", fake)
    app = FastAPI()
    app.include_router(strategy_performance.router, prefix="/api")
    app.dependency_overrides[_strategies_db] = lambda: None
    app.dependency_overrides[require_strategy_owner] = lambda: "app:owner"
    client = TestClient(app)
    assert client.get("/api/strategies/s/decisions?environment=paper&owner=x").json() == {"decisions": []}
    assert calls == [dict(owner="app:owner", strategy_id="s", environment="paper")]
    assert client.get("/api/strategies/other/decisions?environment=live").status_code == 404
    for query in ("", "?environment=dry_run"):
        assert client.get(f"/api/strategies/s/decisions{query}").status_code == 422
