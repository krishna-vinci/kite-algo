"""Exercise the examples through the SDK with synthetic worker API replies."""

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from backend.options.market.service import OptionsMarketService
from backend.options.strategy.ready_made import ReadyMadeRequest, build_ready_made
from backend.strategies import cadence as calendar
from backend.strategies.session_decisions import Begin, Commit
from examples.hosted_platform.autonomy import h1_paper_spread, monthly_etf
from kite_algo_worker.cadence import IST, Cadence
from kite_algo_worker.client import AlgoWorkerConfig, KiteAlgoWorkerClient
from kite_algo_worker.hosted import ChildContext
from kite_algo_worker.managed_run import ManagedRun
from kite_algo_worker.run_config import RunConfig
from tests.support.ready_made_chain import ReadyMadeChain


PAPER_BOOK = {"coverage": "known", "pending": [], "positions": [], "option_runs": []}
ACCOUNT = "kite:paper"


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    monkeypatch.setattr(calendar.market_session, "verified_session_window",
                        lambda *_: (time(9, 15), time(15, 30)))

    def create(params, respond, *, binding=None, mode="paper"):
        client = KiteAlgoWorkerClient(AlgoWorkerConfig(base_url="http://fixture.invalid", token="fixture"))

        def request(method, url, **kwargs):
            path = urlsplit(url).path.removeprefix("/api/algo-workers")
            data = kwargs.get("json", {})
            if method == "POST" and path == "/worker/market/cadence/preview":
                payload = calendar.preview_cadence(data["trigger"], date.fromisoformat(data["day"]))
            else:
                payload = respond(method, path, data, kwargs.get("headers"))
            return SimpleNamespace(status_code=200, content=b"{}", json=lambda: payload)

        monkeypatch.setattr(client.session, "request", request)
        config = RunConfig(template_id="hosted:pilot", account_scope=ACCOUNT, execution_mode=mode,
                           runtime_state={"hosted": binding or {"occurrence_key": "manual:pilot"}})
        run = ManagedRun(client, config, {
            "strategy_run_id": "run-pilot",
            "strategy_attribution": {"strategy_id": "pilot", "account_id": ACCOUNT,
                                     "execution_environment": mode, "binding_source": "hosted_job"},
        }, session_nonce="fixture-nonce")
        return ChildContext(params, client, run, tmp_path, config.template_id, mode, run.run_id)

    return create


@pytest.mark.parametrize(("enter_above", "prior_runs", "enters"), [
    (99, [], True), (101, [], False), (99, [{"status": "exited"}], False),
])
def test_spread_requests_one_frozen_protected_basket(hosted, monkeypatch, enter_above, prior_runs, enters):
    chain = ReadyMadeChain()
    moment = chain.now.astimezone(IST).replace(hour=10)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(h1_paper_spread, "datetime", Clock)
    requests = []

    def respond(method, path, data, headers):
        if (method, path) == ("GET", "/worker/runs/run-pilot/positions"):
            return {**PAPER_BOOK, "option_runs": prior_runs}
        if (method, path) == ("POST", "/worker/options/strategies/preview"):
            return build_ready_made(OptionsMarketService(chain), ReadyMadeRequest.model_validate(data), now=chain.now)
        if (method, path) == ("POST", "/worker/proposals"):
            assert data["strategy_id"] == "pilot" and data["account_scope"] == ACCOUNT
            assert data["evaluation_kind"] == "run_now" and data["target_kind"] == "option_structure"
            payload = data["payload"]
            assert payload["structure_id"] == "bull_call_spread" and payload["structure_units"] == 2
            assert [leg["role"] for leg in payload["legs"]] == ["hedge", "short"]
            assert all(leg["reference_price"] > 0 for leg in payload["legs"])
            policy = payload["protection_policy"]
            assert policy["naked"] is False
            assert {rule["key"] for rule in policy["rules"]} == {"premium_stop", "time_exit"}
            assert any(rule["key"] == "premium_stop" and rule["threshold"] == -20 for rule in policy["rules"])
            assert any(rule["key"] == "time_exit" and rule["threshold"] == 910 for rule in policy["rules"])
            assert headers == {"X-Worker-Session-Nonce": "fixture-nonce"}
            return {"status": "validated", "plan": {"plan_id": "frozen"}}
        if (method, path) == ("GET", "/worker/executions/request-pilot"):
            assert len(requests) == 1
            return {"request_id": "request-pilot", "status": "executed", "terminal": True}
        assert (method, path) == ("POST", "/worker/executions")
        assert data["plan_id"] == "frozen" and data["strategy_run_id"] == "run-pilot"
        assert headers == {"X-Worker-Session-Nonce": "fixture-nonce"}
        requests.append(data)
        return {"request_id": "request-pilot", "status": "queued"}

    ctx = hosted({"enter_above": enter_above, "lots": 2, "expiry": chain.expiry}, respond)
    h1_paper_spread.main(ctx)
    assert len(requests) == int(enters)


@pytest.mark.parametrize("evidence", ["fresh", "stale", "already_completed", "not_due"])
def test_etf_uses_fresh_owned_units_and_one_period_claim(hosted, monkeypatch, evidence):
    opened = datetime(2026, 12, 2 if evidence == "not_due" else 1, 9, 15, tzinfo=IST)
    now = opened + timedelta(minutes=7)
    clock_driver = Cadence.run_clock
    monkeypatch.setattr(Cadence, "run_clock", lambda self, callback, **kwargs:
                        clock_driver(self, callback, clock=lambda: now, **kwargs))
    day = opened.date().isoformat()
    evaluation_id = f"session:monthly:{day}:0"
    binding = {
        "evaluation_kind": "session_occurrence", "occurrence_key": f"monthly:{day}",
        "schedule_id": "monthly", "evaluation_id": evaluation_id, "session_date": day,
        "due_at": opened.isoformat(), "opens_at": opened.isoformat(),
        "stop_at": opened.replace(hour=15, minute=30).isoformat(),
        "closes_at": opened.replace(hour=15, minute=30).isoformat(),
    }
    position = {"instrument_token": 99, "tradingsymbol": "NIFTYBEES", "exchange": "NSE", "product": "CNC"}
    quote = {**position, "symbol": monthly_etf.SYMBOL, "instrument_type": "EQ", "last_price": 210,
             "received_at": (now - timedelta(seconds=6 if evidence == "stale" else 0)).isoformat()}
    executions = []

    def respond(method, path, data, headers):
        assert evidence != "not_due", f"Non-due session unexpectedly called {path}"
        if (method, path) == ("GET", "/worker/runs/run-pilot/positions"):
            return {**PAPER_BOOK, "positions": [{**position, "net_quantity": 7}]}
        if path == "/worker/runs/run-pilot/progress":
            return {"recorded": True}
        if path == "/worker/market/quotes":
            assert data["symbols"] == [monthly_etf.SYMBOL]
            return {"missing": [], "quotes": [quote]}
        if (method, path) == ("GET", "/worker/executions/request-pilot"):
            assert len(executions) == 1
            return {"request_id": "request-pilot", "status": "executed", "terminal": True}
        assert headers == {"X-Worker-Session-Nonce": "fixture-nonce"}
        if path == "/worker/decisions/checkpoint":
            return {"watermark": {"slot": 0} if evidence == "already_completed" else {}}
        assert evidence == "fresh"
        if path == "/worker/decisions/begin":
            Begin.model_validate(data)
            assert data["trigger_key"] == "monthly:2026-12" and data["watermark"]["catch_up"]
            assert data["snapshot"]["input"]["owned_units"] == 7
            return {**data, "status": "claimed", "evaluation_id": evaluation_id, "lease_epoch": 1,
                    "revision": 0, "state": {}, "decision_time": now.isoformat()}
        if path == "/worker/decisions/commit":
            Commit.model_validate(data)
            assert data["proposal"] == {"target_kind": "single_instrument", "payload": {
                **position, "target_quantity": 9, "reference_price": 210,
            }}
            return {
                "status": "delivered", "evaluation_id": evaluation_id,
                "strategy_run_id": "run-pilot", "execution_environment": "paper",
                "proposal_result": {"status": "validated", "proposal_id": "etf-proposal",
                                    "plan": {"plan_id": "etf-plan", "proposal_id": "etf-proposal",
                                             "strategy_id": "pilot", "account_id": ACCOUNT}},
            }
        assert (method, path) == ("POST", "/worker/executions")
        assert data["plan_id"] == "etf-plan" and data["idempotency_key"].startswith("session-decision:")
        executions.append(data)
        return {"request_id": "request-pilot", "status": "queued"}

    monthly_etf.main(hosted({"units_per_month": 2}, respond, binding=binding))
    assert len(executions) == int(evidence == "fresh")


@pytest.mark.parametrize("example", [h1_paper_spread, monthly_etf])
def test_examples_refuse_live_before_requesting_data(example):
    with pytest.raises(ValueError, match="paper"):
        example.main(SimpleNamespace(execution_mode="live"))
