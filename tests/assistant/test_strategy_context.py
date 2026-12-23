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
