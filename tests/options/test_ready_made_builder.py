"""Ready-made preview for the Options builder: exits, explicit legs, tag, margin, POP."""

from __future__ import annotations

import pytest
from concurrent.futures import Future, ThreadPoolExecutor
from fastapi import FastAPI
from fastapi.testclient import TestClient
from threading import Event

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.options.api.market_router import router as options_market_router
from backend.options.strategy import ready_made
from tests.support.ready_made_chain import ReadyMadeChain

PATH = "/api/options/ready-made/preview"
MARGIN = {"required_inr": 1234.0, "available_inr": 50000.0, "source": "kite_basket"}


@pytest.fixture
def chain():
    ready_made._MARGIN_CACHE.clear()
    return ReadyMadeChain()


@pytest.fixture
def client(chain):
    app = FastAPI()
    app.include_router(options_market_router)
    app.state.options_session_manager = chain
    return TestClient(app)


def _by_key(preview):
    return {rule["key"]: rule for rule in preview["rules"]}


def test_neutral_preview_has_defaults_but_only_opted_in_entries_get_family_rules(client):
    params = {"structure": "iron_condor", "delta": 0.4, "wing_width": 1}
    legacy = client.post(PATH, json=params).json()
    assert [(r["key"], r["threshold"]) for r in legacy["rules"]] == [("stop_loss", -5)]
    target = client.post(PATH, json={**params, "target_inr": 9}).json()
    assert [(r["key"], r["threshold"]) for r in target["rules"]] == [("stop_loss", -5), ("profit_target", 9)]
    preview = client.post(PATH, json={**params, "use_family_defaults": True}).json()
    assert preview["family"] == "neutral_short_premium" and preview["bias"] == "neutral"
    defaults = preview["defaults"]
    assert defaults == legacy["defaults"]
    assert set(defaults) == {
        "index_lower", "index_upper", "premium_stop_pts", "premium_stop_pct",
        "premium_target_pts", "premium_target_pct", "mtm_stop_inr", "mtm_target_inr", "trailing",
    }
    assert defaults["index_lower"] < 100 < defaults["index_upper"]
    assert defaults["premium_stop_pct"] == 100 and defaults["premium_target_pct"] == 50
    assert defaults["trailing"] is None and defaults["mtm_stop_inr"] and defaults["mtm_target_inr"]
    metrics = sorted((rule["metric"], rule["role"]) for rule in preview["rules"])
    assert metrics == [
        ("combined_premium", "hard_stop"), ("combined_premium", "profit_target"),
        ("index_ltp", "emergency_guard"), ("index_ltp", "emergency_guard"),
        ("strategy_mtm", "hard_stop"), ("strategy_mtm", "profit_target"),
    ]
    for rule in preview["rules"]:
        assert rule["unit"] in {"index", "pts", "inr"} and rule["distance_now"] > 0
    assert preview["payload"]["protection_policy"]["rules"] == [
        {k: v for k, v in rule.items() if k not in {"unit", "distance_now"}} for rule in preview["rules"]
    ]
    # Unchanged legs and sizing.
    assert [(leg["strike"], leg["side"]) for leg in preview["legs"]] == [
        (105, "SELL"), (95, "SELL"), (110, "BUY"), (90, "BUY"),
    ]


def test_percent_premium_stop_maps_to_points_and_rupee_exits_are_used(client):
    preview = client.post(PATH, json={
        "structure": "iron_condor", "delta": 0.4, "wing_width": 1,
        "exits": {"premium_stop_pct": 50, "premium_target_pts": 1, "mtm_stop_inr": 7, "mtm_target_inr": 9,
                  "index_lower": 96, "index_upper": 104},
    }).json()
    entry = preview["net_premium"]["points"]  # credit points
    rules = _by_key(preview)
    assert rules["neutral-combined-stop"]["threshold"] == round(entry + entry * 0.5, 2)
    assert rules["neutral-combined-stop"]["distance_now"] == round(entry * 0.5, 2)
    assert rules["neutral-combined-target"]["threshold"] == round(entry - 1, 2)
    assert (rules["neutral-mtm-stop"]["threshold"], rules["neutral-mtm-target"]["threshold"]) == (-7, 9)
    assert (rules["neutral-lower-emergency"]["threshold"], rules["neutral-upper-emergency"]["threshold"]) == (96, 104)
    assert preview["exits"]["premium_stop_pts"] is None  # the percent form replaced the default pair


def test_legacy_stop_and_target_still_set_the_mtm_rules_and_null_switches_a_rule_off(client):
    preview = client.post(PATH, json={
        "structure": "iron_condor", "delta": 0.4, "wing_width": 1, "stop_inr": 12, "target_inr": 40,
        "exits": {"index_lower": None, "index_upper": None, "premium_stop_pct": None, "premium_target_pct": None},
    }).json()
    assert [(r["key"], r["threshold"]) for r in preview["rules"]] == [("neutral-mtm-stop", -12), ("neutral-mtm-target", 40)]


def test_both_units_for_one_premium_rule_is_a_422_and_an_index_exit_through_spot_is_refused(client):
    both = client.post(PATH, json={"structure": "short_straddle", "exits": {"premium_stop_pts": 5, "premium_stop_pct": 10}})
    assert both.status_code == 422
    through = client.post(PATH, json={"structure": "iron_condor", "delta": 0.4, "exits": {"index_lower": 100}})
    assert through.status_code == 422 and through.json()["detail"]["code"] == "READY_MADE_EXIT_INVALID"


def test_directional_and_long_vol_families(client):
    call = client.post(PATH, json={"structure": "buy_call", "exits": {}}).json()
    assert call["family"] == "directional" and call["bias"] == "bullish"
    assert call["defaults"]["premium_stop_pts"] is None
    assert {r["metric"] for r in call["rules"]} == {"index_ltp", "strategy_mtm"}
    straddle = client.post(PATH, json={"structure": "long_straddle", "exits": {}}).json()
    assert straddle["family"] == "long_vol"
    assert {r["metric"] for r in straddle["rules"]} == {"combined_premium", "strategy_mtm"}
    assert straddle["defaults"]["index_lower"] is None


def test_trailing_stop_rule_is_compiled_with_activation_distance(client):
    preview = client.post(PATH, json={
        "structure": "bull_call_spread",
        "exits": {"trailing": {"metric": "strategy_mtm", "activate_at_inr": 30, "trail_by_inr": 10}},
    }).json()
    trailing = _by_key(preview)["trailing_stop"]
    assert (trailing["role"], trailing["metric"], trailing["activate_at"], trailing["trail_by"]) == (
        "trailing_stop", "strategy_mtm", 30, 10)
    assert trailing["distance_now"] == 30 and trailing["unit"] == "inr"
    assert preview["payload"]["protection_policy"]["rules"][-1]["trail_by"] == 10
    bad = client.post(PATH, json={"structure": "buy_call", "exits": {"trailing": {"metric": "index_ltp", "activate_at_inr": 1, "trail_by_inr": 1}}})
    assert bad.status_code == 422


def _legs(**over):
    base = [
        {"option_type": "CE", "strike": 105, "side": "SELL", "lots": 2},
        {"option_type": "CE", "strike": 110, "side": "BUY", "lots": 2},
    ]
    return base


def test_explicit_legs_are_used_exactly(client, chain):
    expiry = chain.expiry
    legs = [{**leg, "expiry": expiry} for leg in _legs()]
    preview = client.post(PATH, json={"structure": "bull_call_spread", "legs": legs}).json()
    assert [(l["strike"], l["option_type"], l["side"], l["quantity"], l["role"]) for l in preview["legs"]] == [
        (105, "CE", "SELL", 20, "short"), (110, "CE", "BUY", 20, "hedge"),
    ]
    assert preview["expiry"] == expiry
    assert [leg["selection"]["strike"] for leg in preview["payload"]["legs"]] == [105, 110]
    assert [leg["ratio"] for leg in preview["payload"]["legs"]] == [2, 2]
    assert preview["family"] == "directional"
    assert preview["payload"]["protection_policy"]["naked"] is False
    naked = client.post(PATH, json={"structure": "short_strangle", "legs": [{**legs[0]}]}).json()
    assert naked["payload"]["protection_policy"]["naked"] is True
    assert naked["legs"][0]["role"] == "naked"


def test_preview_detects_uncovered_short_quantity_regardless_of_label(client, chain):
    short, hedge = [{**leg, "expiry": chain.expiry} for leg in _legs()]
    for wrong_hedge in ({**hedge, "option_type": "PE"}, {**hedge, "lots": 1}):
        preview = client.post(PATH, json={"structure": "iron_condor", "legs": [short, wrong_hedge]}).json()
        assert preview["risk_policy"]["naked_permitted"] is True
        assert preview["legs"][0]["role"] == "naked"


def test_explicit_defaults_use_legs_and_omit_thresholds_breached_at_entry(client, chain):
    legs = [{**leg, "expiry": chain.expiry} for leg in _legs()]
    spread = client.post(PATH, json={"structure": "long_straddle", "legs": legs, "exits": {}}).json()
    assert (spread["family"], spread["bias"]) == ("directional", "bearish")
    assert all(rule["metric"] != "combined_premium" for rule in spread["rules"])

    for row in chain.rows:
        row["ce"]["ltp"] = row["pe"]["ltp"] = 5
    condor_legs = [*legs, *[{**leg, "option_type": "PE", "strike": 200 - leg["strike"]} for leg in legs]]
    even = client.post(PATH, json={"structure": "buy_call", "legs": condor_legs, "exits": {}}).json()
    assert even["family"] == "neutral_short_premium"
    assert even["defaults"]["premium_stop_pts"] is None and even["defaults"]["premium_target_pct"] is None
    assert not any(rule["metric"] == "combined_premium" for rule in even["rules"])
    assert any("already breached at entry" in warning for warning in even["warnings"])


def test_explicit_leg_validation(client, chain):
    expiry = chain.expiry
    leg = {"option_type": "CE", "strike": 105, "side": "SELL", "expiry": expiry}
    unknown = client.post(PATH, json={"structure": "buy_call", "legs": [{**leg, "strike": 107}]})
    assert unknown.status_code == 422
    other = (__import__("datetime").date.fromisoformat(expiry) + __import__("datetime").timedelta(days=7)).isoformat()
    mixed = client.post(PATH, json={"structure": "buy_call", "legs": [leg, {**leg, "strike": 110, "expiry": other}]})
    assert mixed.status_code == 422 and mixed.json()["detail"]["code"] == "READY_MADE_MIXED_EXPIRY"
    dup = client.post(PATH, json={"structure": "buy_call", "legs": [leg, {**leg, "side": "BUY"}]})
    assert dup.status_code == 422
    with_delta = client.post(PATH, json={"structure": "buy_call", "delta": 0.3, "legs": [leg]})
    assert with_delta.status_code == 422
    assert client.post(PATH, json={"structure": "buy_call", "legs": [{**leg, "lots": 0}]}).status_code == 422


def test_tag_lands_in_the_payload_metadata(client):
    tagged = client.post(PATH, json={"structure": "buy_call", "tag": "plan"}).json()
    assert tagged["payload"]["metadata"] == {"tag": "plan"} and tagged["tag"] == "plan"
    assert "metadata" not in client.post(PATH, json={"structure": "buy_call"}).json()["payload"]
    assert client.post(PATH, json={"structure": "buy_call", "tag": "hunch"}).status_code == 422


def test_margin_comes_from_the_loader_is_cached_and_degrades_to_null_with_a_warning(chain, monkeypatch):
    from backend.app import middleware

    calls = []

    def loader(orders, *, account_scope):
        assert account_scope == "kite:system-test"
        calls.append(orders)
        return MARGIN

    monkeypatch.setattr("backend.options.api.market_router.kite_margin_loader", loader)
    monkeypatch.setattr("backend.options.api.market_router._owner_margin_scope", lambda: "kite:system-test")
    monkeypatch.setattr(middleware, "get_optional_app_user", lambda _request: {"id": "owner"})
    app = FastAPI()
    middleware.setup_middleware(app)
    app.include_router(options_market_router)
    app.state.options_session_manager = chain
    client = TestClient(app)
    first = client.post(PATH, json={"structure": "bull_call_spread"}).json()
    again = client.post(PATH, json={"structure": "bull_call_spread"}).json()
    assert first["margin"] == MARGIN == again["margin"] and len(calls) == 1
    assert [o["transaction_type"] for o in calls[0]] == ["BUY", "SELL"] or len(calls[0]) == 2
    assert all(o["variety"] == "regular" and o["order_type"] == "MARKET" for o in calls[0])

    def broken(orders, *, account_scope):
        raise RuntimeError("kite down")

    ready_made._MARGIN_CACHE.clear()
    monkeypatch.setattr("backend.options.api.market_router.kite_margin_loader", broken)
    down = client.post(PATH, json={"structure": "bull_call_spread"})
    assert down.status_code == 200
    assert down.json()["margin"] is None and "Margin preview is unavailable." in down.json()["warnings"]


def test_margin_cache_expires_after_fifteen_seconds():
    ready_made._MARGIN_CACHE.clear()
    result = {"legs": [{"exchange": "NFO", "symbol": "X", "side": "BUY", "quantity": 1}], "warnings": []}
    now = [0.0]
    calls = []

    def loader(orders):
        calls.append(1)
        return MARGIN

    ready_made.with_margin(dict(result), loader, account_scope="kite:A", clock=lambda: now[0])
    now[0] = 14.0
    ready_made.with_margin(dict(result), loader, account_scope="kite:A", clock=lambda: now[0])
    assert len(calls) == 1
    now[0] = 16.0
    ready_made.with_margin(dict(result), loader, account_scope="kite:A", clock=lambda: now[0])
    assert len(calls) == 2


def test_margin_coalesces_concurrent_reads_shares_broker_limit_and_skips_invalid_cache(chain, monkeypatch):
    from importlib import import_module
    from types import SimpleNamespace

    module = import_module("backend.options.execution.basket_margin")
    now, calls = [100.0], []
    joined = Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    def broker_basket(*_args, **_kwargs):
        calls.append(("basket", now[0]))
        return {"final": {"total": 100}}

    def broker_funds():
        calls.append(("funds", now[0]))
        balance = float("nan") if len(calls) == 3 else 200
        return {"equity": {"available": {"live_balance": balance}}}

    kite = SimpleNamespace(basket_order_margins=broker_basket, margins=broker_funds)
    monkeypatch.setattr(module, "_last_margin_read", float("-inf"))
    monkeypatch.setattr(module, "monotonic", lambda: now[0])
    monkeypatch.setattr(module, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))
    monkeypatch.setattr(ready_made, "Future", ObservedFuture)
    monkeypatch.setattr("backend.strategies.plan_pipeline._live_kite_for_account", lambda _: kite)
    result = {"legs": [{"exchange": "NFO", "symbol": "X", "side": "BUY", "quantity": 1}], "warnings": []}
    module.basket_margin(kite, [{"transaction_type": "BUY"}], consider_positions=False)

    started = Event()

    def loader(orders):
        started.set()
        assert joined.wait(5)
        return ready_made.kite_margin_loader(orders, account_scope="kite:A")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ready_made.with_margin, dict(result), loader, account_scope="kite:A")
        assert started.wait(5)
        second = pool.submit(ready_made.with_margin, dict(result), loader, account_scope="kite:A")
        assert first.result(timeout=5)["margin"] is second.result(timeout=5)["margin"] is None
    assert calls == [("basket", 100), ("basket", 101), ("funds", 102)]
    assert ready_made.with_margin(dict(result), loader, account_scope="kite:A")["margin"]["available_inr"] == 200
    assert calls[-2:] == [("basket", 103), ("funds", 104)]


def test_probability_of_profit_is_a_lognormal_chance_and_null_without_iv(client, chain):
    for row in chain.rows:
        for kind in ("ce", "pe"):
            row[kind]["iv"] = 0.8
    short = client.post(PATH, json={"structure": "short_straddle"}).json()
    long_ = client.post(PATH, json={"structure": "long_straddle"}).json()
    assert 0.3 < short["pop"] < 0.9 and 0.1 < long_["pop"] < 0.7
    assert short["pop"] + long_["pop"] == pytest.approx(1.0, abs=0.01)
    assert ready_made._probability_of_profit([], 0.0, 100.0, None, 0.05) is None
