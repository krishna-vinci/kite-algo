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


def test_neutral_preview_freezes_defaults_but_legacy_entries_keep_mtm_rules(client):
    params = {"structure": "iron_condor", "delta": 0.4, "wing_width": 1}
    legacy = client.post(PATH, json=params).json()
    assert [(r["key"], r["threshold"]) for r in legacy["rules"]] == [("stop_loss", -5)]
    null_stop = client.post(PATH, json={**params, "stop_inr": None}).json()
    assert null_stop["rules"] == legacy["rules"]
    assert null_stop["exits"]["mtm_stop_inr"] == 5
    target = client.post(PATH, json={**params, "target_inr": 9}).json()
    assert [(r["key"], r["threshold"]) for r in target["rules"]] == [("stop_loss", -5), ("profit_target", 9)]
    preview = client.post(PATH, json={**params, "use_family_defaults": True}).json()
    assert preview["family"] == "neutral_short_premium" and preview["bias"] == "neutral"
    defaults = preview["defaults"]
    assert defaults == legacy["defaults"]
    assert defaults == {
        "index_lower": 90, "index_upper": 110,
        "premium_stop_pct": 100, "premium_target_pct": 50,
        "trailing_pct": {"activate_pct": 30, "giveback_pct": 15},
        "time_exit": "15:15", "max_loss_inr": None,
    }
    assert preview["exits"] == defaults == preview["payload"]["protection_policy"]["exits"]
    rules = _by_key(preview)
    assert {rule["unit"] for rule in rules.values()} == {"index", "pct", "time"}
    assert rules["premium_stop"]["inr_at_trigger"] == -40
    assert rules["premium_target"]["inr_at_trigger"] == 20
    assert rules["trailing_stop"]["inr_at_trigger"] == 6
    assert rules["neutral-lower-emergency"]["inr_at_trigger"] is None
    assert rules["time_exit"]["inr_at_trigger"] is None
    assert all(rules[key]["role"] in {"hard_stop", "emergency_guard"} for key in (
        "neutral-lower-emergency", "neutral-upper-emergency",
    ))
    assert all({"key", "label", "role", "unit", "threshold", "distance_now", "inr_at_trigger",
                "metric", "operator", "action"} <= set(rule)
               for rule in rules.values())
    # Unchanged legs and sizing.
    assert [(leg["strike"], leg["side"]) for leg in preview["legs"]] == [
        (105, "SELL"), (95, "SELL"), (110, "BUY"), (90, "BUY"),
    ]


def test_percent_stop_uses_fills_and_legacy_point_and_rupee_exits_still_compile(client):
    preview = client.post(PATH, json={
        "structure": "iron_condor", "delta": 0.4, "wing_width": 1, "use_family_defaults": True,
        "exits": {"premium_stop_pct": 50, "premium_target_pts": 1, "mtm_stop_inr": 7, "mtm_target_inr": 9,
                  "index_lower": 96, "index_upper": 104},
    }).json()
    rules = _by_key(preview)
    frozen = {rule["key"]: rule for rule in preview["payload"]["protection_policy"]["rules"]}
    assert (frozen["premium_stop"]["metric"], frozen["premium_stop"]["threshold"]) == ("premium_change_pct", -50)
    assert rules["premium_stop"]["distance_now"] == 50
    assert frozen["neutral-combined-target"]["threshold"] == 3
    assert rules["neutral-combined-target"]["unit"] == "pct"
    assert rules["neutral-combined-target"]["inr_at_trigger"] == 10
    assert (rules["neutral-mtm-stop"]["threshold"], rules["neutral-mtm-target"]["threshold"]) == (-7, 9)
    assert (rules["neutral-lower-emergency"]["threshold"], rules["neutral-upper-emergency"]["threshold"]) == (96, 104)
    assert preview["exits"]["premium_target_pct"] is None


def test_legacy_stop_and_target_still_set_the_mtm_rules_and_null_switches_a_rule_off(client):
    preview = client.post(PATH, json={
        "structure": "iron_condor", "delta": 0.4, "wing_width": 1, "stop_inr": 12, "target_inr": 40,
        "exits": dict.fromkeys({"index_lower", "index_upper", "premium_stop_pct", "premium_target_pct"}),
    }).json()
    assert [(r["key"], r["threshold"]) for r in preview["rules"]] == [("neutral-mtm-stop", -12), ("neutral-mtm-target", 40)]


def test_legacy_only_directional_exits_keep_inr_rules_and_no_new_defaults(client):
    exits = {"mtm_stop_inr": 7, "mtm_target_inr": 9, "trailing": {"activate_at_inr": 30, "trail_by_inr": 10}}
    preview = client.post(PATH, json={"structure": "bull_call_spread", "exits": exits}).json()
    assert preview["exits"]["trailing"] == {**exits["trailing"], "metric": "strategy_mtm"}
    assert preview["exits"]["mtm_stop_inr"] == 7 and preview["exits"]["mtm_target_inr"] == 9
    assert preview["defaults"]["time_exit"] == "15:15"
    rules = _by_key(preview)
    assert {rule["metric"] for rule in rules.values()} == {"index_ltp", "strategy_mtm"}
    assert rules["trailing_stop"]["inr_at_trigger"] == 20
    assert not {"time_exit", "trailing_pct"} & preview["exits"].keys()


def test_legacy_percentage_with_mtm_fields_keeps_an_absolute_premium_threshold(client):
    preview = client.post(PATH, json={
        "structure": "iron_condor", "wing_width": 1,
        "exits": {"premium_stop_pct": 50, "mtm_stop_inr": None},
    }).json()
    rule = _by_key(preview)["neutral-combined-stop"]
    frozen = next(rule for rule in preview["payload"]["protection_policy"]["rules"] if rule["key"] == "neutral-combined-stop")
    assert (frozen["metric"], frozen["operator"], frozen["threshold"]) == ("combined_premium", "gte", 6)
    assert (rule["unit"], rule["threshold"], rule["distance_now"], rule["inr_at_trigger"]) == ("pct", -50, 50, -20)
    assert preview["exits"]["premium_stop_pct"] == 50
    assert preview["exits"]["mtm_stop_inr"] is None
    assert "time_exit" not in _by_key(preview)


def test_both_units_for_one_premium_rule_is_a_422_and_an_index_exit_through_spot_is_refused(client):
    both = client.post(PATH, json={"structure": "short_straddle", "exits": {"premium_stop_pts": 5, "premium_stop_pct": 10}})
    assert both.status_code == 422
    through = client.post(PATH, json={"structure": "iron_condor", "delta": 0.4, "exits": {"index_lower": 100}})
    assert through.status_code == 422 and through.json()["detail"]["code"] == "READY_MADE_EXIT_INVALID"


@pytest.mark.parametrize(("structure", "family", "bias", "stop", "target"), [
    ("buy_call", "directional", "bullish", 40, 100),
    ("buy_put", "directional", "bearish", 40, 100),
    ("bull_call_spread", "directional", "bullish", 40, 50),
    ("bear_put_spread", "directional", "bearish", 40, 50),
    ("long_straddle", "long_vol", "long_volatility", 30, 50),
    ("long_strangle", "long_vol", "long_volatility", 30, 50),
    ("short_straddle", "neutral_short_premium", "neutral", 100, 50),
    ("short_strangle", "neutral_short_premium", "neutral", 100, 50),
    ("iron_fly", "neutral_short_premium", "neutral", 100, 50),
])
def test_defaults_for_each_other_structure(client, structure, family, bias, stop, target):
    response = client.post(PATH, json={"structure": structure, "exits": {}})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert (preview["family"], preview["bias"]) == (family, bias)
    defaults = preview["defaults"]
    assert (defaults["premium_stop_pct"], defaults["premium_target_pct"]) == (stop, target)
    assert defaults["trailing_pct"] == {"activate_pct": 30, "giveback_pct": 15}
    assert defaults["time_exit"] == "15:15" and defaults["max_loss_inr"] is None
    index_rules = [rule for rule in preview["rules"] if rule["unit"] == "index"]
    if family == "long_vol":
        assert defaults["index_lower"] is None and defaults["index_upper"] is None
        assert not index_rules
    elif family == "directional":
        expected = ["hard_stop", "profit_target"] if bias == "bullish" else ["profit_target", "hard_stop"]
        assert [rule["role"] for rule in index_rules] == expected
    else:
        shorts = {leg["option_type"]: leg["strike"] for leg in preview["legs"] if leg["side"] == "SELL"}
        assert (defaults["index_lower"], defaults["index_upper"]) == (shorts["PE"] - 5, shorts["CE"] + 5)


def test_bull_spread_inr_uses_max_profit_for_target_and_net_debit_for_stop(client):
    preview = client.post(PATH, json={"structure": "bull_call_spread", "exits": {"max_loss_inr": 28}}).json()
    rules = _by_key(preview)
    assert preview["net_premium"]["amount_inr"] == 60
    assert preview["max_profit_inr"] == 40
    assert rules["premium_stop"]["inr_at_trigger"] == -24
    assert rules["premium_target"]["inr_at_trigger"] == 20
    assert rules["max_loss_inr"]["inr_at_trigger"] == -28


def test_explicit_nulls_switch_off_every_v2_rule(client):
    exits = dict.fromkeys({
        "index_lower", "index_upper", "premium_stop_pct", "premium_target_pct",
        "trailing_pct", "time_exit", "max_loss_inr",
    })
    preview = client.post(PATH, json={"structure": "buy_call", "exits": exits}).json()
    assert preview["rules"] == []
    assert preview["payload"]["protection_policy"]["exits"] == exits
    for invalid in ("15:60", "24:00", "9:30", 915):
        assert client.post(PATH, json={"structure": "buy_call", "exits": {"time_exit": invalid}}).status_code == 422


def test_trailing_stop_rule_is_compiled_with_activation_distance(client):
    preview = client.post(PATH, json={
        "structure": "bull_call_spread",
        "exits": {"trailing": {"metric": "strategy_mtm", "activate_at_inr": 30, "trail_by_inr": 10}},
    }).json()
    trailing = _by_key(preview)["trailing_stop"]
    frozen = next(rule for rule in preview["payload"]["protection_policy"]["rules"] if rule["key"] == "trailing_stop")
    assert (frozen["role"], frozen["metric"], frozen["activate_at"], frozen["trail_by"]) == (
        "trailing_stop", "strategy_mtm", 30, 10)
    assert trailing["distance_now"] == 30 and trailing["unit"] == "inr"
    assert preview["exits"]["trailing"]["trail_by_inr"] == 10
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


def test_explicit_defaults_follow_leg_geometry_and_skip_percent_targets_at_zero_entry(client, chain):
    legs = [{**leg, "expiry": chain.expiry} for leg in _legs()]
    spread = client.post(PATH, json={"structure": "long_straddle", "legs": legs, "exits": {}}).json()
    assert (spread["family"], spread["bias"]) == ("directional", "bearish")
    assert _by_key(spread)["premium_stop"]["threshold"] == -40

    for row in chain.rows:
        row["ce"]["ltp"] = row["pe"]["ltp"] = 5
    condor_legs = [*legs, *[{**leg, "option_type": "PE", "strike": 200 - leg["strike"]} for leg in legs]]
    even = client.post(PATH, json={"structure": "buy_call", "legs": condor_legs, "exits": {}}).json()
    assert even["family"] == "neutral_short_premium"
    assert even["defaults"]["premium_stop_pct"] is None and even["defaults"]["premium_target_pct"] is None
    assert {"premium_stop", "premium_target"}.isdisjoint(_by_key(even))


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


@pytest.mark.parametrize(("style", "entries"), [("one_off", 1), ("time", 0), (None, 0)])
def test_ready_made_worker_reenters_same_expiry_only_for_one_off(style, entries, monkeypatch):
    from datetime import date
    from types import SimpleNamespace

    from examples.hosted_platform import options_ready_made as worker

    calls = []
    params = {"structure": "bull_call_spread", "legs": [{"lots": 1}]}
    if style is not None:
        params["builder_entry_style"] = style
    run = SimpleNamespace(
        attribution=lambda: {"attributed": True, "strategy_id": "setup-A", "account_id": "kite:paper"},
        owned_work=lambda: {
            "coverage": "known", "option_runs_coverage": {"coverage": "known"},
            "positions": [], "option_runs": [{"option_run_id": "closed-first", "status": "exited", "expiry": "2026-12-29"}],
        },
        submit_and_request_execution=lambda plan, **_: calls.append(plan) or {"execution_request": {"request_id": "req"}},
        execution_request=lambda _: {"status": "executed"},
    )
    monkeypatch.setattr(worker, "trading_days_to", lambda *_: 5)
    ctx = SimpleNamespace(
        execution_mode="paper", run=run, params=params, occurrence={}, run_id="second",
        client=SimpleNamespace(options=SimpleNamespace(preview_strategy=lambda values: {
            "expiry": date(2026, 12, 29).isoformat(), "payload": {"structure_id": values["structure"]},
        })),
    )
    assert worker.main(ctx) == 0
    assert len(calls) == entries
    if entries:
        assert calls[0]["strategy_id"] == "setup-A" and calls[0]["strategy_run_id"] == "second"


def test_hedged_preview_uses_one_quote_for_depth_and_signed_stress(chain):
    from kite_algo_worker.options.analysis import assess_preview

    for row in chain.rows:
        for kind in ("ce", "pe"):
            leg = row[kind]
            leg.update(
                book={"bid": 1, "ask": 2, "bid_qty": 100, "ask_qty": 100},
                theta=-leg["ltp"], gamma=leg["ltp"] / 100, vega=leg["ltp"],
            )
    chain.rows[1]["pe"]["book"]["ask_qty"] = 7  # put wing
    preview = ready_made.build_ready_made(
        ready_made.OptionsMarketService(chain),
        ready_made.ReadyMadeRequest(structure="iron_condor", delta=.4, wing_width=1, lots=2),
    )
    result = assess_preview(preview, scenarios=[(5, 2)], require_depth=True)
    assert result["min_depth_ratio"] == .35
    assert result["reasons"] == ["insufficient displayed quantity"]
    assert result["premium_inr"] == 80
    assert result["theta_inr_per_day"] == 80
    assert result["vega_inr_per_iv_point"] == -80
    assert result["gamma"] == pytest.approx(-.8)
    assert result["delta"] == pytest.approx(0)
    assert result["worst_scenario_loss_inr"] == pytest.approx(170)


def test_paper_comparison_selects_only_with_complete_depth(chain, capsys):
    from types import SimpleNamespace
    from examples.hosted_platform.options_compare import main

    def preview_strategy(payload):
        return ready_made.build_ready_made(
            ready_made.OptionsMarketService(chain), ready_made.ReadyMadeRequest(**payload),
        )

    ctx = SimpleNamespace(
        execution_mode="paper", params={"expiry": chain.expiry, "scenarios": [[1, 1], [-1, 1]]},
        client=SimpleNamespace(options=SimpleNamespace(preview_strategy=preview_strategy)),
    )
    main(ctx)
    report = capsys.readouterr().out
    assert "No candidate qualified" in report and "book unavailable" in report
    for row in chain.rows:
        for kind in ("ce", "pe"):
            row[kind]["book"] = {"bid": 1, "ask": 2, "bid_qty": 10, "ask_qty": 10}
    main(ctx)
    assert "Lowest estimated scenario loss" in capsys.readouterr().out
    ctx.execution_mode = "live"
    with pytest.raises(ValueError, match="paper"):
        main(ctx)


def test_assessment_prices_explicit_put_credit_and_long_straddle(chain):
    from kite_algo_worker.options.analysis import assess_preview

    market = ready_made.OptionsMarketService(chain)
    legs = [{**leg, "expiry": chain.expiry, "option_type": "PE", "strike": 200 - leg["strike"]}
            for leg in _legs()]
    credit = ready_made.build_ready_made(market, ready_made.ReadyMadeRequest(structure="bear_put_spread", legs=legs))
    assert credit["bias"] == "bullish" and not credit["risk_policy"]["naked_permitted"]
    assert assess_preview(credit)["premium_inr"] == 40
    debit = ready_made.build_ready_made(market, ready_made.ReadyMadeRequest(structure="long_straddle"))
    row = assess_preview(debit)
    assert row["premium_inr"] == -160 and row["theta_inr_per_day"] == -20
    assert row["vega_inr_per_iv_point"] == 40
