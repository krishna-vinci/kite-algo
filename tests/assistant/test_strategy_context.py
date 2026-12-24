from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.auth import AppUser, require_app_user
from backend.assistant import router, strategy_context as sc
from backend.assistant.strategy_routes import DutyDraft

NOW = datetime(2026, 12, 21, 6, tzinfo=timezone.utc)


def row(**values):
    return SimpleNamespace(
        **{
            **dict(
                evaluation_id="e",
                trigger_key="t",
                status="noop",
                at=NOW,
                decided_at=NOW,
                target_kind=None,
                plan_id=None,
                proposal_status=None,
                reason_code=None,
                request_status=None,
                refusal_code=None,
                request_decided_at=None,
            ),
            **values,
        }
    )


@pytest.mark.parametrize(
    "state,quantity,filled,expected",
    [
        ("filled", 10, 10, ("filled", 0)),
        ("filled", 10, None, ("unknown", None)),
        ("partially_filled", 10, 4, ("partial", 6)),
        ("open", 10, 0, ("pending", 10)),
        ("pending", 10, None, ("pending", None)),
        ("residual_abandoned", 10, 4, ("partial", 0)),
        ("repair_required", 10, 4, ("partial", 0)),
        ("repair_required", 10, None, ("failed", None)),
        ("partial", 10, None, ("partial", None)),
        ("finalizing", 10, 10, ("pending", None)),
        ("rejected", 10, None, ("failed", None)),
        ("no_op", None, None, ("no_change", None)),
        ("failed", 10, None, ("unknown", None)),
        (None, 10, None, ("unknown", None)),
    ],
)
def test_only_recorded_evidence_becomes_a_quantity(state, quantity, filled, expected):
    assert sc._step(state, quantity, filled) == expected


def test_hold_undecided_and_refused_are_different():
    hold = sc._decision(row())
    claimed = sc._decision(row(status="claimed", decided_at=None))
    refused = sc._decision(
        row(status="delivered", proposal_status="refused", reason_code="SLOT_MISSED")
    )
    rejected = sc._decision(
        row(
            status="plan",
            plan_id="p",
            proposal_status="validated",
            request_status="rejected",
        )
    )
    assert [d["outcome"] for d in (hold, claimed, refused, rejected)] == [
        "hold",
        "undecided",
        "refused",
        "refused",
    ]
    assert refused["explanation"] == "The scheduled run missed its trading window."
    assert sc._execution(hold, [], "live")["status"] == "not_applicable"


def test_sent_without_steps_is_unknown_and_named_missing():
    decision = sc._decision(
        row(
            status="delivered",
            plan_id="p",
            proposal_status="validated",
            request_status="executed",
        )
    )
    execution = sc._execution(decision, [], "live")
    assert execution["status"] == "unknown"
    job = SimpleNamespace(id="job")
    missing = sc._missing(job, "run", decision, [], execution, "live")
    assert [m["code"] for m in missing] == ["no_reason", "no_execution"]
    missing = sc._missing(job, "run", None, [], execution, "live")
    assert [m["code"] for m in missing] == ["no_decision"]


def test_problem_steps_come_first():
    steps = [dict(status="filled", n=n) for n in range(60)] + [dict(status="failed")]
    execution = sc._execution(None, steps, "paper")
    assert execution["status"] == "partial" and execution["truncated"]
    assert execution["steps"][0]["status"] == "failed" and len(execution["steps"]) == 50


def test_a_repair_asks_for_action_without_changing_the_step_shape():
    execution = sc._execution(None, [dict(status="failed", needs_action=True)], "live")
    assert execution["status"] == "failed"
    assert execution["message"].endswith("An order needs your action.")
    assert execution["steps"] == [dict(status="failed")]
    execution = sc._execution(None, [dict(status="pending")], "live")
    assert "No fill" not in execution["message"]


def test_many_missed_runs_never_hide_an_older_order_problem():
    issues = [dict(code="run_missed", at=NOW - timedelta(minutes=n)) for n in range(20)]
    assert sc._exceptions(issues) == (issues, False)
    refused = dict(code="refused", at=NOW - timedelta(hours=5))
    shown, truncated = sc._exceptions([*issues, refused])
    assert truncated and shown == [refused, *issues[:19]]


def test_nested_secrets_are_hidden_but_instruments_are_not():
    legs = [{"api_key": "abc", "instrument_token": 5, "note": '{"password": "abc"}'}]
    shown = sc._shown("params.legs", legs)
    assert "abc" not in shown and '"instrument_token": 5' in shown
    assert sc._shown("params.instrument_tokens", [1, 2]) == "[1, 2]"
    assert sc._shown("params.access_token", 5) == "[hidden]"
    # A changed secret still counts as a difference.
    found = sc._mismatches(side(x=[{"token": "a"}]), side(x=[{"token": "b"}]))
    assert [m["field"] for m in found] == ["params.x"]
    assert found[0]["paper"] == found[0]["live"] == '[{"token": "[hidden]"}]'


def side(sha="a" * 64, at=NOW, count=2, **params):
    return dict(
        job=SimpleNamespace(
            source_sha256=sha,
            version=1,
            params_snapshot=params,
            policy_snapshot={},
            risk_policy=None,
            job_kind="finite",
            max_duration_s=60,
            progress_deadline_s=60,
        ),
        view=dict(
            first_decision_at=NOW - timedelta(hours=1),
            last_decision_at=at,
            sample=dict(decisions=count, truncated=False),
        ),
        triggers={"t": {}},
    )


def test_comparison_flags_every_kind_of_difference():
    assert sc._mismatches(side(lookback=5), side(lookback=5)) == []
    found = sc._mismatches(
        side(lookback=5, api_key="one", nested={"x": 1}),
        side("b" * 64, NOW - timedelta(hours=1), 1, lookback=6, api_key="two"),
    )
    assert {m["kind"] for m in found} == {"version", "settings", "cutoff", "sample"}
    fields = {m["field"]: m for m in found}
    assert (fields["params.lookback"]["paper"], fields["params.lookback"]["live"]) == (
        5,
        6,
    )
    assert fields["params.api_key"]["paper"] == "[hidden]"
    assert fields["params.nested.x"]["live"] is None


OPEN = datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc)  # 09:15 IST
CLOSE = OPEN + timedelta(minutes=375)


class Market:
    """Answers the three reads. `closes` maps minutes after the open to a closing level."""

    def __init__(self, closes=None, tokens=(256265,), session=True):
        self.closes, self.tokens = closes or {}, tokens
        self.session = SimpleNamespace(opens_at=OPEN, closes_at=CLOSE) if session else None
        self.bars = []

    def begin_nested(self):
        return nullcontext()

    def scalars(self, _):
        return SimpleNamespace(all=lambda: list(self.tokens))

    def execute(self, query, args):
        if "exchange_calendar_sessions" in str(query):
            return SimpleNamespace(first=lambda: self.session)
        self.bars = args["bars"]
        stored = {OPEN + timedelta(minutes=m - 1): x for m, x in self.closes.items()}
        return [(ts, stored[ts]) for ts in self.bars if ts in stored]


def after(minutes, seconds=0):
    return OPEN + timedelta(minutes=minutes, seconds=seconds)


@pytest.mark.parametrize(
    "decided,first",
    [(after(0), 1), (after(0, 20), 1), (after(45), 45), (after(45, 1), 46)],
)
def test_nifty_move_starts_at_the_first_close_not_before_the_decision(decided, first):
    market = Market({first: 25000, first + 15: 25100, first + 60: 24900})
    move = sc._nifty_after(market, decided, CLOSE)
    assert move["start"] == dict(at=after(first), level=25000)
    assert [(p["at"], p["level"], p["change_pct"]) for p in move["points"]] == [
        (after(first + 15), 25100, 0.4),
        (after(first + 60), 24900, -0.4),
    ]
    assert market.bars == [after(first + m - 1) for m in (0, 15, 60)]


def test_nifty_points_that_cannot_be_measured_say_why():
    def statuses(market, decided, now):
        points = sc._nifty_after(market, decided, now)["points"]
        assert all((p["level"] is None) == (p["status"] != "ready") for p in points)
        return [p["status"] for p in points]

    full = {m: 25000 for m in range(1, 376)}
    market = Market(full)
    assert statuses(market, after(45), after(60)) == ["ready", "pending"]
    assert market.bars == [after(44), after(59)]  # Nothing unfinished is read.
    assert statuses(Market(full), after(45), after(59, 59)) == ["pending"] * 2
    assert statuses(Market(full), after(360), CLOSE) == ["ready", "after_close"]
    assert statuses(Market(full), after(361), CLOSE) == ["after_close"] * 2
    assert statuses(Market({45: 25000, 105: 25000}), after(45), CLOSE) == [
        "missing",
        "ready",
    ]
    flat = sc._nifty_after(Market(full), after(45), CLOSE)["points"]
    assert [p["change_pct"] for p in flat] == [0, 0]


@pytest.mark.parametrize(
    "market,decided,now,message",
    [
        (Market(), None, CLOSE, "time is not recorded"),
        (Market(session=False), after(45), CLOSE, "No verified NSE session"),
        (Market(), after(-1), CLOSE, "outside NSE market hours"),
        (Market(), CLOSE, CLOSE, "outside NSE market hours"),
        (Market(), after(45, 1), after(45, 30), "has not finished"),
        (Market(tokens=()), after(45), CLOSE, "could not be identified"),
        (Market(tokens=(1, 2)), after(45), CLOSE, "could not be identified"),
        # A later price never stands in for the missing first one.
        (Market({46: 25000, 60: 25100}), after(45), CLOSE, "No NIFTY 50 price"),
        (Market({45: float("nan"), 60: 25100}), after(45), CLOSE, "No NIFTY 50 price"),
    ],
)
def test_nifty_move_is_refused_without_a_sound_start(market, decided, now, message):
    move = sc._nifty_after(market, decided, now)
    assert message in move["message"]
    assert move["start"] is None and move["points"] == []


def test_a_failed_nifty_read_becomes_a_message(monkeypatch):
    def fail(*_):
        raise RuntimeError("no table")

    monkeypatch.setattr(sc, "_nifty_after", fail)
    move = sc._optional_nifty_after(Market(), after(45), CLOSE)
    assert move["message"] == "NIFTY 50 prices could not be read."
    assert move["start"] is None and move["points"] == []


def test_duties_reject_repeats_and_permissions():
    for duties in (["since_entry", "since_entry"], ["place_orders"]):
        with pytest.raises(ValidationError):
            DutyDraft(mode="live", version_id="v", duties=duties)


def test_routes_need_the_enabled_signed_in_app(monkeypatch):
    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[router.factory] = lambda: None
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    client = TestClient(app)
    url = "/api/assistant/strategies/s"
    monkeypatch.delenv("KITE_ASSISTANT_ENABLED", raising=False)
    assert client.get(url + "/context?mode=paper").status_code == 404
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    for path in ("/compare", "/duties/preview", "/duties/confirm"):
        assert client.post(url + path, json={}).status_code == 403
    assert client.get(url + "/context").status_code == 422
    asked = []
    monkeypatch.setattr(
        sc, "context", lambda *_, **options: asked.append(options["include_entry"])
    )
    for query in ("", "&include_entry=true"):
        assert client.get(url + "/context?mode=paper" + query).status_code == 200
    assert asked == [False, True]
