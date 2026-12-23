from datetime import datetime, timedelta
import json
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from backend.assistant import since_entry as se
from backend.market.market_hours import IST

ENTRY = datetime(2026, 12, 21, 9, 21, tzinfo=IST)
SLOT = datetime(2026, 12, 21, 9, 25, tzinfo=IST)
NOW = datetime(2026, 12, 21, 9, 36, tzinfo=IST)
EXPIRY = "2026-12-22"
JOB = dict(
    strategy_id="s",
    owner_id="app:a",
    account_scope="acc",
    execution_mode="paper",
    run_id="worker",
    options=True,
)


def symbol(token):
    return f"NIFTY26D22{token}"


def fill(token, side="SELL", at=ENTRY, plan="p1", price=100, run="run", quantity=75):
    return dict(
        instrument_token=token,
        symbol=symbol(token),
        side=side,
        quantity=quantity,
        price=price,
        at=at,
        plan={"plan_id": plan} if plan else None,
        option_run_id=run,
    )


def leg(token, side="SELL"):
    return dict(
        tradingsymbol=symbol(token),
        transaction_type=side,
        quantity=75,
        expiry_key=EXPIRY,
    )


def run(tokens=(1, 2), status="entered", **metadata):
    return dict(
        strategy_run_id="run",
        plan_id="p1",
        status=status,
        legs=[leg(t) for t in tokens],
        metadata=metadata,
        protection=None,
        updated_at=NOW,
    )


def sample(step, prices, spot=25000, atm=25000, **changes):
    at = SLOT + step * se.STEP
    legs = [
        {
            "token": token,
            "symbol": symbol(token),
            "expiry": EXPIRY,
            "ltp": price,
            "iv": 0.12 + step / 100,
            "iv_source": "per_strike",
            "updated_at": at.isoformat(),
            **changes,
        }
        for token, price in prices.items()
    ]
    return SimpleNamespace(slot=at, observed_at=at, spot=spot, atm=atm, legs=legs)


@pytest.fixture
def card(monkeypatch):
    def build(fills, samples=(), runs=None, job=None, links=None, underlying="NIFTY"):
        runs = runs or {"run": run()}
        plans = {"p1": {"resolved_plan": {"underlying": underlying}}}
        monkeypatch.setattr(se, "_job", lambda *a: {**JOB, **(job or {})})
        monkeypatch.setattr(
            se, "_links", lambda *a: set(runs) if links is None else links
        )
        monkeypatch.setattr(
            se,
            "_samples",
            lambda db, start, end, tokens: [
                s for s in samples if start <= s.observed_at <= end
            ],
        )

        def evidence(db, **scope):
            assert scope == dict(
                environment="paper", cutoff=NOW, owner="app:a", strategy_id="s"
            )
            yield "acc", {}, runs, plans, fills, {}, {}

        monkeypatch.setattr(se, "load_strategy_evidence", evidence)
        result = se.for_job(None, "job", NOW)
        json.dumps(result)
        return result

    return build


def row(card, label):
    return next(r["value"] for r in card["rows"] if r["label"].startswith(label))


def test_pinned_pair_spot_atm_and_iv_since_entry(card):
    result = card(
        [fill(1, price=110), fill(2, price=95)],
        [
            sample(0, {1: 100, 2: 90}),
            sample(1, {1: 90, 2: 85}, spot=25030),
            sample(2, {1: 80, 2: 82}, spot=25060, atm=25050),
        ],
    )
    premium = row(result, "Combined premium · sold legs")
    assert premium == (
        "190.00 at 21 Dec 09:25 IST → 162.00 at 21 Dec 09:35 IST · change -28.00 pts"
    )
    assert "change +60.00" in row(result, "NIFTY spot")
    assert row(result, "ATM") == (
        "25,000 from 21 Dec 09:25 IST → 25,050 from 21 Dec 09:35 IST"
    )
    contract = row(result, symbol(1))
    assert f"expiry {EXPIRY}" in contract
    assert "average SELL fill 110.00 · quote 100.00 → 80.00" in contract
    assert "IV 12.00% → 14.00%" in contract
    assert result["as_of"] == NOW.replace(minute=35).isoformat()
    assert result["warnings"] == []


def test_missing_leg_late_quotes_and_iv_fallback_are_disclosed(card):
    result = card(
        [fill(1), fill(2)],
        [
            sample(0, {1: 100}),
            sample(2, {1: 80, 2: 82}, iv_source="expiry_fallback"),
        ],
    )
    assert "only one observation" in row(result, "Combined premium")
    assert "IV unavailable → unavailable" in row(result, symbol(1))
    warnings = " ".join(result["warnings"])
    assert "First complete set of quotes came at 21 Dec 09:35" in warnings
    assert "1 samples missing within a day, 1 without every leg" in warnings


@pytest.mark.parametrize(
    "changes",
    [
        {"expiry": "2026-12-29"},
        {"symbol": "OTHER"},
        {"updated_at": (SLOT - timedelta(minutes=2)).isoformat()},
    ],
)
def test_wrong_contract_or_old_quote_is_never_used(card, changes):
    result = card([fill(1), fill(2)], [sample(0, {1: 100, 2: 90}, **changes)])
    assert not [r for r in result["rows"] if "premium" in r["label"].lower()]
    assert any("premium is unavailable" in w for w in result["warnings"])


def test_adjustment_starts_new_premium_baseline_and_keeps_old_legs(card):
    changed = ENTRY + timedelta(minutes=7)
    result = card(
        [
            fill(1),
            fill(2),
            fill(3, at=changed, plan="p2"),
            fill(2, "BUY", at=changed, plan="p2"),
        ],
        [
            sample(0, {1: 100, 2: 90, 3: 50}),
            sample(1, {1: 90, 2: 95, 3: 60}),
            sample(2, {1: 80, 2: 99, 3: 65}),
        ],
        {
            "run": run(
                (1, 3),
                structure_generation=2,
                structure_generation_history=[
                    {"generation": 1, "legs": [leg(1), leg(2)]}
                ],
            )
        },
    )
    assert row(result, "Combined premium").startswith("150.00 at 21 Dec 09:30")
    assert "saved generation 2" in row(result, "Option run")
    earlier = row(result, "Earlier legs · 21 Dec 09:21 IST to 21 Dec 09:28 IST")
    assert "generation 1" in earlier and "190.00" in earlier
    assert not any("differ" in w for w in result["warnings"])


def test_mixed_sides_and_ratio_use_net_premium():
    held = {1: -150, 2: 75}
    assert se._premium(held, {1: {"ltp": 50}, 2: {"ltp": 20}}) == 80
    assert se._premium({1: 75, 2: 75}, {1: {"ltp": 50}, 2: {"ltp": 20}}) == 70


def test_closed_run_stops_at_exit(card):
    closed = SLOT + timedelta(minutes=6)
    result = card(
        [fill(1), fill(2)]
        + [fill(t, "BUY", at=closed, plan=None, price=5) for t in (1, 2)],
        [sample(i, {1: 100 - i, 2: 90}) for i in range(3)],
        {"run": run(status="exited")},
    )
    assert result["summary"].startswith("Last held")
    assert "189.00 at 21 Dec 09:30" in row(result, "Combined premium")
    assert row(result, "Position closed") == "21 Dec 09:31 IST"


def test_terminal_run_without_closing_fill_is_not_shown_as_held(card):
    ended = run(status="settled")
    ended["updated_at"] = SLOT + timedelta(minutes=1)
    result = card(
        [fill(1), fill(2)],
        [sample(i, {1: 100, 2: 90}) for i in range(3)],
        {"run": ended},
    )
    assert result["summary"].startswith("Last held")
    assert result["as_of"] == SLOT.isoformat()
    assert "closing fills are missing" in result["warnings"][0]


def test_round_trip_inside_one_step_has_no_comparison(card):
    result = card(
        [
            fill(1, plan=None),
            fill(1, "BUY", at=ENTRY + timedelta(minutes=1), plan=None),
        ],
        runs={"run": run(status="exited")},
    )
    assert "too soon" in result["summary"]


def test_unsupported_underlying_keeps_fills_without_quotes(card):
    result = card(
        [fill(1), fill(2)], [sample(0, {1: 100, 2: 90})], underlying="BANKNIFTY"
    )
    assert "average SELL fill" in row(result, symbol(1))
    assert not [r for r in result["rows"] if "spot" in r["label"]]
    assert "NIFTY only" in result["warnings"][0]


def test_run_selection_never_guesses(card):
    both = {"run": run(), "other": {**run(), "strategy_run_id": "other"}}
    fills = [fill(1), fill(2, run="other")]
    assert "2 open option runs" in card(fills, runs=both)["summary"]
    # Another job's run in the same strategy ledger stays out of the evidence.
    scoped = card(fills, runs=both, links={"other"})
    assert "other" in row(scoped, "Option run")
    both["run"]["status"] = "exited"
    assert "other" in row(card(fills, runs=both), "Option run")


def test_job_without_options_dry_run_or_fill(card):
    assert card([], links=set(), job={"options": False}) is None
    assert "Dry runs" in card([], job={"execution_mode": "dry_run"})["summary"]
    # A fill of another run never becomes this job's entry.
    result = card([fill(1)], links=set())
    assert result["summary"] == "No recorded entry fill for this job."
    assert result["rows"] == []


@pytest.mark.skipif(os.getenv("ASSISTANT_TEST_PG") != "1", reason="disposable PG only")
def test_queries_scope_runs_and_project_exact_tokens():
    engine = create_engine("postgresql://postgres:testonly@127.0.0.1:15433/postgres")
    with engine.connect() as conn:
        conn.execute(
            text("""
            CREATE TEMP TABLE strategy_jobs AS
              SELECT id, 's' strategy_id, 'app:a' owner_id, 'acc' account_scope,
                'paper' execution_mode, run_id
              FROM (VALUES ('job','worker'), ('plain',NULL)) t(id,run_id);
            CREATE TEMP TABLE strategy_plans AS
              SELECT n plan_id, 's' strategy_id, 'option_structure' target_kind,
                CASE WHEN n IN (1,4,5,6) THEN 'job' ELSE 'old' END job_id
              FROM generate_series(1,6) n;
            CREATE TEMP TABLE strategy_plan_option_runs AS
              SELECT * FROM (VALUES
                (1,'planned','x','s','acc','paper'), (2,'executed','worker','s','acc','paper'),
                (3,'unrelated','x','s','acc','paper'), (4,'live','worker','s','acc','live'),
                (5,'account','worker','s','else','paper'), (6,'strategy','worker','t','acc','paper'))
                t(plan_id,option_run_id,worker_run_id,strategy_id,account_id,execution_environment);
            CREATE TEMP TABLE option_protection_owners AS
              SELECT * FROM (VALUES ('protected','worker','acc'), ('foreign','worker','else'))
                t(option_run_id,owner_run_id,account_id),
                (VALUES ('s','paper')) u(strategy_id,execution_environment);
            CREATE TEMP TABLE assistant_option_samples
              (slot timestamptz, observed_at timestamptz, payload jsonb);
        """)
        )
        payload = json.dumps(
            dict(spot=25001.5, atm=25000, legs=[{"token": 1}, {"token": 11}])
        )
        for at, body in (
            (ENTRY - timedelta(minutes=1), payload),
            (SLOT, payload),
            (SLOT + se.STEP, '{"status":"gap","legs":[]}'),
            (NOW + timedelta(minutes=1), payload),
        ):
            conn.execute(
                text(
                    "INSERT INTO assistant_option_samples VALUES (:at,:at,CAST(:body AS jsonb))"
                ),
                dict(at=at, body=body),
            )
        job = se._job(conn, "job")
        assert job["options"] is True
        assert se._links(conn, "job", job) == {"planned", "executed", "protected"}
        plain = se._job(conn, "plain")
        assert plain["options"] is False and se._links(conn, "plain", plain) == set()
        assert se.for_job(conn, "plain", NOW) is None
        assert se.for_job(conn, "missing", NOW) is None

        found = se._samples(conn, ENTRY, NOW, {1: "x"})
        assert [s.observed_at for s in found] == [SLOT, SLOT + se.STEP]
        assert found[0].spot == 25001.5 and found[0].legs == [{"token": 1}]
        assert found[1].spot is None and found[1].legs == []
        conn.rollback()
    engine.dispose()
