"""Unit tests for journal v3 analytics, replay and daily review scheduling."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from backend.journaling.strategy_analytics import day_summary, performance_metrics, strategy_comparison
from backend.journaling.strategy_journal import review_refresh_due
from backend.journaling.strategy_replay import ZERO, allocate_charges, exit_evidence, fold_episodes
from backend.options.protection.evaluator import trailing_state_key


def _dt(hour, minute=0):
    return datetime(2026, 12, 16, hour, minute, tzinfo=timezone.utc)


def _trade(index, net, *, closed_at=None, reason="target", status="closed", **extra):
    net = Decimal(str(net))
    trade = {
        "id": f"trade-{index}",
        "status": status,
        "closed_at": closed_at or _dt(5, index),
        "pnl": {"net": net, "gross": net + Decimal("10"), "charges": Decimal("10"),
                "realized": net + Decimal("10"), "unrealized": ZERO},
        "exit": {"reason": reason},
        "holding_seconds": 600 * index,
        "slippage": None,
        "strategy_id": "hs_a",
        "strategy_name": "Strategy A",
        "strategy_type": "options",
        "template_key": "NIFTY:iron_condor",
    }
    trade.update(extra)
    return trade


def test_paper_replay_uses_each_fill_estimate_only_when_the_fact_is_missing():
    fills = [
        {"order_id": "o", "quantity": 50, "charges": fact,
         "cost": {"raw": {"scope": "fill"}, "total_charges": estimate}}
        for fact, estimate in [(None, "33.21"), (None, "8.50"), (Decimal("7"), "8.00")]
    ]
    allocate_charges(fills, "paper")
    assert [fill["charges"] for fill in fills] == [Decimal("33.21"), Decimal("8.50"), Decimal("7")]


def test_performance_metrics_use_net_returns_and_fraction_win_rate():
    trades = [
        _trade(1, 200, reason="target", holding_seconds=600, slippage=-26),
        _trade(2, -50, reason="stop", holding_seconds=900, slippage=-4),
        _trade(3, 100, reason="target", holding_seconds=300, slippage=None),
    ]
    metrics = performance_metrics(trades)
    assert metrics["trades"] == 3
    assert metrics["wins"] == 2
    assert metrics["win_rate"] == 2 / 3
    assert metrics["net"] == Decimal("250")
    assert metrics["gross"] == Decimal("280")
    assert metrics["charges"] == Decimal("30")
    assert metrics["expectancy"] == Decimal("250") / 3
    assert metrics["avg_win"] == Decimal("150")
    assert metrics["avg_loss"] == Decimal("-50")
    assert metrics["profit_factor"] == Decimal("6")
    assert metrics["max_drawdown"] == Decimal("50")
    assert metrics["recovery_factor"] == Decimal("5")
    assert metrics["excluded_trades"] == 0
    assert metrics["avg_holding_seconds"] == 600
    assert metrics["slippage"] == -30
    assert metrics["best_trade"] == {"trade_id": "trade-1", "net": Decimal("200")}
    assert metrics["worst_trade"] == {"trade_id": "trade-2", "net": Decimal("-50")}
    assert metrics["by_exit_reason"]["target"] == {"trades": 2, "wins": 2, "net": Decimal("300")}
    assert [point["equity"] for point in metrics["equity_curve"]["per_trade"]] == [
        Decimal("200"), Decimal("150"), Decimal("250"),
    ]
    assert metrics["equity_curve"]["per_day"] == [
        {"date": metrics["equity_curve"]["per_day"][0]["date"], "net": Decimal("250"), "equity": Decimal("250")}
    ]


def test_performance_metrics_null_when_no_closed_trades():
    metrics = performance_metrics([_trade(1, 0, status="open", closed_at=None)])
    assert metrics["trades"] == 0
    assert metrics["win_rate"] is None and metrics["expectancy"] is None
    assert metrics["avg_win"] is None and metrics["avg_loss"] is None
    assert metrics["profit_factor"] is None and metrics["best_trade"] is None
    assert metrics["max_drawdown"] == 0 and metrics["net"] == 0
    assert metrics["recovery_factor"] is None and metrics["excluded_trades"] == 0


def test_comparison_discloses_unpriced_closes_and_does_not_invent_recovery():
    missing = _trade(2, 100)
    missing["pnl"]["net"] = None
    report = strategy_comparison([_trade(1, 50), missing, _trade(3, -20, strategy_id="hs_b")], "strategy")
    first, second = [row["metrics"] for row in report["rows"]]
    assert first["excluded_trades"] == 1 and first["recovery_factor"] is None
    assert second["excluded_trades"] == 0 and second["recovery_factor"] == -1
    assert report["account_total"]["recovery_factor"] == Decimal("1.5")
    assert report["account_total"]["excluded_trades"] == 1


def test_day_summary_win_rate_is_a_fraction():
    trades = [
        _trade(1, 100),
        _trade(2, -40),
        _trade(3, 0, closed_at=None, status="open"),
    ]
    summary = day_summary(trades)
    assert summary["trades"] == 3 and summary["closed"] == 2 and summary["open"] == 1
    assert summary["win_rate"] == 0.5
    assert summary["expectancy"] == Decimal("30")
    assert summary["net"] == Decimal("60")
    assert summary["by_strategy"]["hs_a"] == {"trades": 2, "wins": 1, "net": Decimal("60")}


def test_strategy_comparison_groups_templates_and_keeps_code_strategies():
    trades = [
        _trade(1, 100, strategy_id="hs_1", template_key="NIFTY:iron_condor"),
        _trade(2, -20, strategy_id="hs_2", template_key="NIFTY:iron_condor"),
        _trade(3, 50, strategy_id="hs_code", strategy_type="code", template_key=None, strategy_name="Trend code"),
    ]
    result = strategy_comparison(trades, "template")
    rows = {row["key"]: row for row in result["rows"]}
    assert set(rows) == {"NIFTY:iron_condor", "hs_code"}
    assert rows["NIFTY:iron_condor"]["name"] == "NIFTY iron condor"
    assert rows["NIFTY:iron_condor"]["strategy_ids"] == ["hs_1", "hs_2"]
    assert rows["NIFTY:iron_condor"]["metrics"]["net"] == Decimal("80")
    assert rows["hs_code"]["metrics"]["trades"] == 1
    assert result["account_total"]["trades"] == 3
    assert result["account_total"]["win_rate"] == 2 / 3


def test_review_refresh_is_due_after_market_close():
    before = datetime(2026, 12, 16, 9, 50, tzinfo=timezone.utc)  # 15:20 IST
    after = datetime(2026, 12, 16, 10, 5, tzinfo=timezone.utc)   # 15:35 IST
    ten_minutes = timedelta(minutes=10)
    assert review_refresh_due(after, None, ten_minutes)
    assert review_refresh_due(after, before, ten_minutes)
    assert not review_refresh_due(before, before, ten_minutes)
    assert review_refresh_due(before + timedelta(minutes=11), before, ten_minutes)


def test_fold_episodes_splits_a_crossing_code_fill_at_zero():
    fills = [
        {"strategy_id": "code", "option_run_id": None, "source_key": "t1", "instrument_token": 1,
         "product": "CNC", "side": "BUY", "quantity": 2, "price": 100, "at": _dt(4, 0),
         "charges": 0, "plan": None, "correction": None},
        {"strategy_id": "code", "option_run_id": None, "source_key": "t2", "instrument_token": 1,
         "product": "CNC", "side": "SELL", "quantity": 3, "price": 110, "at": _dt(4, 1),
         "charges": 0, "plan": None, "correction": None},
        {"strategy_id": "code", "option_run_id": None, "source_key": "t3", "instrument_token": 1,
         "product": "CNC", "side": "BUY", "quantity": 1, "price": 105, "at": _dt(4, 2),
         "charges": 0, "plan": None, "correction": None},
    ]
    episodes = fold_episodes(fills, {}, _dt(10))
    assert len(episodes) == 2
    assert sum(episodes[0].realized.values(), ZERO) == Decimal("20")
    assert episodes[0].closed_at == _dt(4, 1)
    assert sum(episodes[1].realized.values(), ZERO) == Decimal("5")
    assert episodes[1].closed_at == _dt(4, 2)


def test_exit_evidence_reads_trailing_stop_and_rule_levels():
    rule = {
        "key": "trailing_stop", "metric": "premium_change_pct", "role": "trailing_stop",
        "operator": "lte", "threshold": 10.0, "activate_at": 10.0, "trail_by": 3.0,
    }
    trigger = {
        "triggered_at": _dt(5),
        "state": {"details": {"option_rule": rule, "option_metrics": {"premium_change_pct": 23.65}}},
        "trailing_stops": {trailing_state_key(rule): {"best": 27.43, "stop_level": 24.43}},
    }
    evidence = exit_evidence(trigger, {"metadata": {}}, {"order_id": "exit-order"})
    assert evidence == {
        "reason": "trailing", "rule": "trailing_stop", "level": 24.43, "value": 23.65,
        "unit": "percent", "triggered_at": _dt(5),
    }
    boundary = {
        "triggered_at": _dt(5),
        "state": {"details": {"option_rule": {"key": "index_lower_boundary", "metric": "index_ltp",
                                              "threshold": 25700}, "option_metrics": {"index_ltp": 25690}}},
    }
    boundary_evidence = exit_evidence(boundary, {"metadata": {}}, {"order_id": "exit-order"})
    assert boundary_evidence["reason"] == "range"
    assert boundary_evidence["unit"] == "points"


def test_exit_evidence_distinguishes_flat_confirmation_from_exit_reason():
    run = {"metadata": {"protection_exit_evidence": "broker_and_ledger_flat"}}
    fill = {"order_id": "exit-order"}
    assert exit_evidence(None, run, fill)["reason"] == "unknown"
    run["orders"] = [{"reason": "manual", "legs": [fill]}]
    assert exit_evidence(None, run, fill)["reason"] == "owner"
    run["metadata"]["protection_exit_evidence"] = {"reason": "stoploss"}
    assert exit_evidence(None, run, fill)["reason"] == "stop"


def test_exit_evidence_reads_backend_expiry_trigger():
    trigger = {
        "triggered_at": _dt(5),
        "state": {"triggered_rule": "expiry", "details": {}},
    }
    evidence = exit_evidence(trigger, {"metadata": {"exit_reason": "expiry"}}, {"order_id": "exit-order"})
    assert evidence["reason"] == "expiry"
    assert evidence["rule"] == "expiry"
