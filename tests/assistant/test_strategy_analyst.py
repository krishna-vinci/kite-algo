from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from backend.assistant import journal_review as jr
from backend.assistant import strategy_analyst as sa
from backend.market.market_hours import IST

NOW = datetime(2026, 12, 18, 16, tzinfo=IST)
ROWS = [
    dict(id="a1", name="Morning", idea_id="i1", idea_name="Trend"),
    dict(id="a2", name="Iron and Gold", idea_id="i1", idea_name="Trend"),
    dict(id="b1", name="Evening", idea_id=None, idea_name=None),
]


def trade(net, sid="a1", shape="short_straddle", days=0, charges=10, **extra):
    closed = NOW - timedelta(days=days, hours=1)
    return {
        **dict(
            id=str(uuid4()),
            strategy_id=sid,
            strategy_name=sid,
            template_key=f"NIFTY:{shape}" if shape else None,
            status="closed",
            opened_at=closed - timedelta(hours=1),
            closed_at=closed,
            holding_seconds=3600,
            exit={"reason": "stop" if net < 0 else "target"},
            slippage=None,
            index={"symbol": "NIFTY"},
            pnl=dict(
                net=Decimal(net),
                gross=Decimal(net) + charges,
                charges=Decimal(charges),
            ),
        ),
        **extra,
    }


@pytest.fixture
def ask(monkeypatch):
    calls = []

    def run(question, trades=(), mode="paper", **query):
        def load(db, **scope):
            calls.append(scope)
            return list(trades), []

        monkeypatch.setattr(jr, "load_trades", load)
        monkeypatch.setattr(sa, "setups", lambda db, owner, names: ROWS)
        return jr.build(
            None, "app:a", jr.JournalQuery(mode=mode, question=question, **query), NOW
        )

    run.calls = calls
    return run


def test_shapes_compare_after_cost_within_the_asked_month(ask):
    trades = [trade(100, days=n % 5) for n in range(10)]
    trades += [trade(-20, "b1", "long_strangle", n % 5, charges=30) for n in range(10)]
    trades += [trade(9999, days=25), trade(500, shape=None), trade(500, shape="iron_fly")]
    result = ask("Compare straddle and strangle this month?", trades)
    straddle, strangle = result["analysis"]
    assert (straddle["settled"], straddle["net"]) == (10, 1000)
    assert (strangle["net"], strangle["charges"], strangle["max_drawdown"]) == (-200, 300, 200)
    assert "Straddle averaged ₹120.00 more per trade" in result["summary"]
    rows = {r["label"]: r["value"] for r in result["card"]["rows"]}
    assert "₹100.00 from gross P&L, ₹20.00 from charges" in rows["Average gap per trade"]
    assert "not counted: 1" in " ".join(result["card"]["warnings"])
    assert all("environment=paper" in t["url"] for t in result["trades"])
    scope = ask.calls[0]
    assert (scope["environment"], scope["owner"]) == ("paper", "app:a")
    assert scope["cutoff"] == NOW and scope["observations"] is False


def test_named_setups_for_thirty_days_and_names_containing_a_joiner(ask):
    trades = [trade(50), trade(-10, "a2"), trade(30, "b1", days=29), trade(7, "b1", days=30)]
    result = ask("Compare Iron and Gold with evening in the same mode for 30 days", trades)
    assert [(r["label"], r["net"]) for r in result["analysis"]] == [
        ("Iron and Gold", -10),
        ("Evening", 30),
    ]
    assert "too few trades" in result["summary"]
    assert "Small sample" in " ".join(result["card"]["warnings"])


def test_unknown_results_stay_unknown_and_missing_costs_are_not_ranked(ask):
    still_open = trade(5, "b1", status="open", closed_at=None)
    result = ask("Morning vs Evening", [trade(50), still_open])
    evening = result["analysis"][1]
    assert evening["net"] is None and evening["max_drawdown"] is None
    assert evening["excluded"] == {"open": 1}
    assert "nothing to compare" in result["summary"]
    free = [trade(50, charges=0) for _ in range(10)]
    result = ask("Morning vs Evening", free + [trade(5, "b1") for _ in range(10)])
    assert result["analysis"][0]["uncosted"] == 10
    assert "cannot be ranked" in result["summary"]


def test_single_setup_loads_only_that_setup(ask):
    result = ask("How did this setup do in the last 7 days?", [trade(5, "b1")], strategy="b1")
    assert [r["label"] for r in result["analysis"]] == ["Evening"]
    assert ask.calls[-1]["strategy_id"] == "b1"


@pytest.mark.parametrize(
    "question, query, message",
    [
        ("Compare straddle and strangle in low volatility", {}, "low volatility"),
        ("Compare straddle and strangle on expiry days this month", {}, "expiry days"),
        ("How did straddles do when vix was high?", {}, "vix was high"),
        ("Compare Morning and Someone else's setup", {}, "Someone else's"),
        ("Compare straddle and strangle in live", {}, "stay separate"),
        ("Compare straddle and strangle for 200 days", {}, "1–93 days"),
        ("Compare straddle and strangle this month", {"date": date(2026, 12, 1)}, "differ"),
        ("Compare straddle and strangle", {"as_of": "10:15"}, "cutoff"),
        ("Compare straddle and strangle", {"strategy": "Morning"}, "Clear the Strategy"),
        ("Compare Morning and Trend", {}, "do not overlap"),
        ("How did this setup do?", {}, "Strategy field"),
    ],
)
def test_refuses_what_it_cannot_answer_exactly(ask, question, query, message):
    with pytest.raises(ValueError, match=message):
        ask(question, [trade(5)], **query)


def test_shared_names_are_refused_or_disclosed(monkeypatch):
    rows = [
        dict(id="x", name="Trend", idea_id="i1", idea_name="Trend"),
        dict(id="y", name="Other", idea_id="i1", idea_name="Trend"),
        dict(id="z", name="Straddle", idea_id=None, idea_name=None),
    ]
    with pytest.raises(ValueError, match="more than one"):
        sa._resolve("Trend", rows)
    assert sa._resolve("x", rows).ids == {"x"}
    assert sa._resolve("straddle", rows).shares_name
    assert sa._resolve('"Straddle"', rows).ids == {"z"}


@pytest.mark.parametrize(
    "words",
    [
        "Compare my straddles",
        "How did I do",
        "How did my trades do at 10:15",
        "Analyse straddles when breadth diverged",
        "What happened when I took this setup before",
    ],
)
def test_other_questions_stay_with_the_journal_review(words):
    assert sa._options(words) == []


def test_period_in_a_general_question_sets_the_window():
    q, words = sa.interpret(
        jr.JournalQuery(mode="paper", question="How did I do last month?"), NOW
    )
    assert words == "How did I do"
    assert (q.period, q.from_date, q.date) == ("range", date(2026, 11, 1), date(2026, 11, 30))


def test_this_week_starts_on_monday_and_incomplete_comparisons_do_not_fall_back(ask):
    result = ask("Compare straddle and strangle this week", [trade(5, days=4), trade(6, days=5)])
    assert result["analysis"][0]["net"] == 5
    with pytest.raises(ValueError, match="two setups"):
        ask("Compare Morning during high volatility")
