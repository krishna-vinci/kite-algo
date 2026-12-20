from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from backend.assistant import journal_review as jr
from backend.market.market_hours import IST

NOW = datetime(2026, 12, 18, 16, tzinfo=IST)


def trade(net, minutes=0, **extra):
    t = NOW - timedelta(hours=2) + timedelta(minutes=minutes)
    return dict(
        id=str(uuid4()),
        opened_at=t,
        closed_at=t + timedelta(minutes=10),
        strategy_name="S",
        strategy_id="st",
        status="closed",
        holding_seconds=600,
        template_key="NIFTY:short_straddle",
        exit={"reason": "manual"},
        slippage=None,
        pnl={"net": Decimal(net), "gross": Decimal(net) + 10, "charges": Decimal(10)},
        **extra,
    )


def test_ledger_charge_drawdown_and_divergence():
    a, b, c = trade("80"), trade("-50", 20), trade("40", 40)
    c["status"] = "unreconciled"
    metrics = jr.metrics([a, b, c])
    assert (
        metrics["net"] == 30
        and metrics["charges"] == 20
        and metrics["max_drawdown"] == 50
    )
    assert (
        metrics["trades"] == 2
        and metrics["excluded"] == 1
        and metrics["slippage"] is None
    )
    assert jr.diverged(
        dict(index_change_pct=0.3, breadth={"advancing": {"count": 14, "known": 50}})
    )
    assert not jr.diverged(
        dict(index_change_pct=0.3, breadth={"advancing": {"count": 14, "known": 37}})
    )


def test_explicit_as_of_never_returns_revised_ledger(monkeypatch):
    q = jr.JournalQuery(mode="paper", question="What did I know at 10:15?")
    cutoff = NOW.replace(hour=10, minute=15)
    monkeypatch.setattr(
        jr, "load_trades", lambda *a, **kw: pytest.fail("mutable ledger used")
    )
    monkeypatch.setattr(jr, "decisions", lambda *a, **kw: [])
    monkeypatch.setattr(jr, "prior_candle", lambda *a, **kw: "unknown")
    monkeypatch.setattr(
        jr,
        "market_context",
        lambda db, t: "NIFTY at 10:14" if t == cutoff else pytest.fail("wrong cutoff"),
    )
    result = jr.build(None, "app:a", q, NOW)
    assert result["metrics"] is None and "10:14" in str(result)
    with pytest.raises(ValueError):
        jr.build(None, "app:a", jr.JournalQuery(mode="paper", as_of="17:00"), NOW)


def test_straddle_comparison_includes_counterexample_and_splits_modes(monkeypatch):
    args = dict(index={"symbol": "NIFTY"}, environment="paper")
    a, b, c, d = (
        trade("80", **args),
        trade("-50", 20, **args),
        trade("120", 40, **args),
        trade("70", -8 * 1440, **args),
    )
    c["template_key"] = "NIFTY:short_strangle"
    for t in (a, b, d):
        t["idea_id"] = "group1"

    def scoped(db, *, environment, owner, **kwargs):
        assert environment == "paper" and owner == "app:a"
        return [a, b, c, d], []

    monkeypatch.setattr(jr, "load_trades", scoped)
    result = jr.build(
        None,
        "app:a",
        jr.JournalQuery(mode="paper", period="week", question="Compare my straddles"),
        NOW,
    )
    assert result["metrics"]["net"] == 30 and result["metrics"]["charges"] == 20
    assert result["previous"]["net"] == 70
    category = jr.build(
        None,
        "app:a",
        jr.JournalQuery(mode="paper", strategy="group1", question="Compare straddles"),
        NOW,
    )
    assert category["metrics"]["trades"] == 2
    assert [r["id"] for r in result["trades"]] == [b["id"], a["id"]]
    assert all(
        "environment=paper" in r["url"] and r["id"] in r["url"]
        for r in result["trades"]
    )
    assert result["watch_request"] == "Paper journal review after close"
    with pytest.raises(ValueError, match="unavailable"):
        jr.build(None, "app:a", jr.JournalQuery(mode="paper", trade_id=uuid4()), NOW)


def test_trade_timeline_keeps_original_note_and_exit_evidence(monkeypatch):
    t = trade(
        "80",
        index={"symbol": "NIFTY"},
        environment="paper",
        entry={"parameters": {"exit_time": "14:05"}, "reason": "approved"},
        legs=[],
        incidents=[],
        notes=[dict(text="Original thesis")],
    )
    monkeypatch.setattr(jr, "load_trades", lambda *a, **kw: ([t], []))
    monkeypatch.setattr(jr, "decisions", lambda *a, **kw: [])
    monkeypatch.setattr(jr, "market_context", lambda *a, **kw: "Unknown")
    monkeypatch.setattr(jr, "prior_candle", lambda *a, **kw: "Prior 5m")
    result = jr.build(
        None, "app:a", jr.JournalQuery(mode="paper", trade_id=t["id"]), NOW
    )
    rows = str(result["card"]["rows"])
    assert all(
        v in rows
        for v in [
            "14:05",
            "Plan check",
            "Original thesis",
            "Exit · manual",
            "Prior 5m",
            "dashboard?index=NIFTY",
        ]
    )
