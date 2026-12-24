"""Exercise the examples through the SDK with synthetic worker API replies."""

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from backend.options.market.service import OptionsMarketService
from backend.options.strategy.ready_made import ReadyMadeRequest, build_ready_made
from backend.strategies import cadence as calendar
from backend.strategies.session_decisions import Begin, Commit
from examples.hosted_platform.autonomy import h1_paper_spread, monthly_etf, monthly_rotation
from kite_algo_worker import hosted as sdk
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


@pytest.fixture
def receipt(monkeypatch):
    """Owner approval followed by a receipt, or a pending request past the deadline."""
    def simulate(status):
        elapsed = 0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        monkeypatch.setattr(sdk, "sleep", advance)
        monkeypatch.setattr(sdk, "monotonic", lambda: elapsed)

        def read():
            pending = not elapsed or status == "timeout"
            return {"request_id": "request-pilot", "terminal": not pending,
                    "status": "awaiting_approval" if pending else status,
                    "outcome_state": "submitted" if not pending and status == "executed" else None}

        return read

    return simulate


def check_result(main, ctx, status):
    if status == "timeout":
        with pytest.raises(TimeoutError, match="request-pilot is still awaiting_approval"):
            main(ctx)
    else:
        assert main(ctx) == {"executed": 0, "refused": 1}.get(status)


@pytest.mark.parametrize(("enter_above", "prior_runs", "status"), [
    (99, [], "executed"), (99, [], "refused"), (99, [], "timeout"),
    (101, [], None), (99, [{"status": "exited"}], None),
])
def test_spread_requests_one_frozen_protected_basket(hosted, monkeypatch, enter_above, prior_runs, status, receipt):
    read = receipt(status)
    chain = ReadyMadeChain()
    moment = chain.now.astimezone(IST).replace(hour=10)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(h1_paper_spread, "datetime", Clock)
    monkeypatch.setattr(sdk, "datetime", Clock)
    requests = []

    def respond(method, path, data, headers):
        if (method, path) == ("GET", "/worker/runs/run-pilot/positions"):
            return {**PAPER_BOOK, "option_runs": prior_runs}
        if path == "/worker/runs/run-pilot/progress":
            return {"recorded": True}
        if (method, path) == ("POST", "/worker/options/strategies/preview"):
            assert data["expiry"] == chain.expiry
            return build_ready_made(OptionsMarketService(chain), ReadyMadeRequest.model_validate(data), now=chain.now)
        if (method, path) == ("POST", "/worker/proposals"):
            assert data["strategy_id"] == "pilot" and data["account_scope"] == ACCOUNT
            assert data["evaluation_id"] == "run:run-pilot"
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
            return read()
        assert (method, path) == ("POST", "/worker/executions")
        assert data["plan_id"] == "frozen" and data["strategy_run_id"] == "run-pilot"
        assert headers == {"X-Worker-Session-Nonce": "fixture-nonce"}
        requests.append(data)
        return {"request_id": "request-pilot", "status": "awaiting_approval"}

    ctx = hosted({"enter_above": enter_above, "lots": 2, "expiry": chain.expiry}, respond)
    check_result(h1_paper_spread.main, ctx, status)
    assert len(requests) == int(status is not None)


@pytest.mark.parametrize("evidence", ["executed", "refused", "timeout", "stale", "already_completed", "not_due"])
def test_etf_uses_fresh_owned_units_and_one_period_claim(hosted, monkeypatch, evidence, receipt):
    status = evidence if evidence in ("executed", "refused", "timeout") else None
    read = receipt(status)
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
            return read()
        assert headers == {"X-Worker-Session-Nonce": "fixture-nonce"}
        if path == "/worker/decisions/checkpoint":
            return {"watermark": {"slot": 0} if evidence == "already_completed" else {}}
        assert status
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
        return {"request_id": "request-pilot", "status": "awaiting_approval"}

    check_result(monthly_etf.main, hosted({"units_per_month": 2}, respond, binding=binding), status)
    assert len(executions) == int(status is not None)


@pytest.mark.parametrize("example", [h1_paper_spread, monthly_etf, monthly_rotation])
def test_examples_refuse_live_before_requesting_data(example):
    with pytest.raises(ValueError, match="paper"):
        example.main(SimpleNamespace(execution_mode="live"))


def test_verified_zero_units_differ_from_unknown_or_pending_work(hosted, capsys):
    book = dict(PAPER_BOOK)
    symbol = monthly_etf.SYMBOL

    def respond(method, path, data, headers):
        if path.endswith("/positions"):
            return book
        assert path == "/worker/market/quotes" and book == PAPER_BOOK
        return {"missing": [], "quotes": [{"symbol": symbol, "instrument_type": "EQ",
                "exchange": "NSE", "tradingsymbol": "NIFTYBEES", "instrument_token": 99}]}

    ctx = hosted({}, respond)
    assert ctx.owned_cnc_quote(symbol)["owned_units"] == 0
    book["coverage"] = "unknown"
    assert ctx.owned_cnc_quote(symbol) is None
    assert "ownership unknown" in capsys.readouterr().out
    book.update(coverage="known", pending=[{"status": "dispatching"}])
    assert ctx.owned_cnc_quote(symbol) is None
    assert "pending work" in capsys.readouterr().out


def test_entry_deadline_respects_short_session_and_excludes_cutoff(hosted, monkeypatch):
    moment = datetime(2026, 12, 1, 11, 54, tzinfo=IST)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(sdk, "datetime", Clock)
    monkeypatch.setattr(calendar.market_session, "verified_session_window", lambda *_: (time(9, 15), time(12)))
    ctx = hosted({}, pytest.fail)
    assert ctx.entry_deadline("NFO", exit_by="15:10", close_buffer_seconds=300) == moment.replace(minute=55)
    moment += timedelta(minutes=1)
    assert ctx.entry_deadline("NFO", exit_by="15:10", close_buffer_seconds=300) is None


def test_report_shows_pending_then_submitted_without_claiming_fills(hosted, receipt, capsys):
    read = receipt("executed")
    ctx = hosted({}, lambda method, path, *_: {"recorded": True} if path.endswith("/progress") else read())
    assert ctx.report_execution({"request_id": "request-pilot", "status": "awaiting_approval"}) == 0
    output = capsys.readouterr().out
    assert "request-pilot: awaiting_approval" in output
    assert "executed (submitted)" in output and "Check the strategy book or option run for fills" in output


@pytest.mark.parametrize("issue", [None, "changed_pool", "changed_workflow", "old_quote", "unowned", "pending",
                                   "missing_exchange_time", "stale_exchange_time"])
def test_monthly_rotation_uses_only_verified_full_pool(hosted, receipt, monkeypatch, issue):
    from backend.strategies.compiler.target_weights import _screen_snapshot
    from kite_algo_worker.screening import read_scan

    opened = datetime(2026, 12, 1, 9, 15, tzinfo=IST)
    now = opened + timedelta(minutes=6)
    day = opened.date().isoformat()
    close = opened.replace(hour=15, minute=30).isoformat()
    binding = dict(evaluation_kind="session_occurrence", occurrence_key=f"rotation:{day}",
                   schedule_id="rotation", session_date=day, opens_at=opened.isoformat(),
                   due_at=opened.isoformat(), closes_at=close, stop_at=close)
    driver = Cadence.run_clock
    monkeypatch.setattr(Cadence, "run_clock", lambda self, callback, **kw:
                        driver(self, callback, clock=lambda: now, **kw))
    monkeypatch.setattr(monthly_rotation, "read_scan", lambda ctx, name: read_scan(ctx, name, now=now))
    members = ["NSE:A", "NSE:B", "NSE:C", "NSE:D"]
    source = dict(source_workflow_id="w", workflow_revision_id="other" if issue == "changed_workflow" else "v",
                  source_run_id="r", source_run_universe_revision=7,
                  input_members_sha256=monthly_rotation._digest(members if issue != "changed_pool" else members[:3] + ["NSE:E"]),
                  coverage=dict(expected=4, evaluated=4, qualifying=3, complete=True),
                  as_of="2026-11-30T15:30:00+05:30", completed_at="2026-11-30T15:31:00+05:30",
                  candle_dates=["2026-11-30"], weekly_close_dates=["2026-11-20", "2026-11-27"],
                  ranked=["NSE:B", "NSE:A", "NSE:C"])
    position = dict(exchange="NSE", tradingsymbol="D", product="CNC", net_quantity=4,
                    instrument_token=99 if issue == "unowned" else 4)
    calls = []
    read = receipt("executed")

    def respond(method, path, data, headers):
        if path.endswith("/progress"):
            return {"recorded": True}
        if path.endswith("/positions"):
            return {**PAPER_BOOK, "positions": [position], "pending": [{}] if issue == "pending" else []}
        if path == "/api/worker/universes/rotation-ranked":
            return dict(kind="screener", enabled=True, latest_members=members[:3],
                        latest_coverage=dict(rejected=0, source_freshness=source))
        if path == "/api/worker/universes/rotation-pool":
            return dict(enabled=True, universe_id="p", latest_members=members)
        if path == "/api/worker/universes/rotation-pool/revisions":
            return dict(universe_id="p", revisions=[dict(revision_id="uuid", revision=7,
                        members=members, member_count=4, coverage={"rejected": 0})])
        if path == "/worker/market/calendar":
            days = [now.date() - timedelta(days=i) for i in reversed(range(21))]
            return dict(schema_version=1, source="fixture", retrieved_at=now.isoformat(), exchange="NSE",
                        segment="CM", sessions=[dict(session_date=d.isoformat(), verified=True,
                        session_type="HOLIDAY" if d.weekday() >= 5 else "REGULAR", closes_at="15:30") for d in days])
        if path == "/worker/market/quotes":
            return dict(missing=[], quotes=[dict(symbol=k, instrument_token=i, exchange="NSE", tradingsymbol=k[4:],
                        instrument_type="EQ", last_price=100, is_stale=False,
                        exchange_timestamp=None if issue == "missing_exchange_time" else (
                            now - timedelta(days=1 if issue == "stale_exchange_time" else 0)).isoformat(),
                        received_at=(now - timedelta(seconds=6 if issue == "old_quote" and i == 4 else 0)).isoformat())
                        for i, k in enumerate(members, 1)])
        if path == "/worker/decisions/checkpoint":
            return {"watermark": {}}
        if path == "/worker/decisions/begin":
            Begin.model_validate(data)
            assert data["trigger_key"] == "monthly:2026-12"
            return {**data, "status": "claimed", "evaluation_id": f"session:rotation:{day}:0", "lease_epoch": 1,
                    "revision": 0, "state": {}, "decision_time": now.isoformat()}
        if path == "/worker/decisions/commit":
            proposal = Commit.model_validate(data).proposal
            if issue in {"old_quote", "stale_exchange_time"}:
                assert proposal is None
                return {"status": "noop"}
            assert not issue and proposal.target_kind == "target_weights"
            payload = proposal.payload
            assert payload["universe_revision_id"] == "uuid" and payload["product"] == "CNC"
            assert payload["target_weights"] == dict(zip(members, [0.5, 0.5, 0, 0]))
            assert payload["reference_prices"] == dict.fromkeys(members, 100)
            screen = _screen_snapshot(payload["screen_snapshot"], members, dict(zip(members, members)),
                                      payload["target_weights"])
            assert screen["ranked"] == ["NSE:B", "NSE:A"]
            assert "ROCE" in screen["exclusions"]["NSE:D"] and "weekly" in screen["exclusions"]["NSE:C"]
            return {"status": "delivered", "evaluation_id": f"session:rotation:{day}:0",
                    "strategy_run_id": "run-pilot", "execution_environment": "paper",
                    "proposal_result": {"status": "validated", "proposal_id": "p", "plan": {
                        "proposal_id": "p", "plan_id": "plan", "strategy_id": "pilot", "account_id": ACCOUNT}}}
        if path == "/worker/executions/request-pilot":
            return read()
        assert path == "/worker/executions"
        calls.append(data["plan_id"])
        return {"request_id": "request-pilot", "status": "awaiting_approval"}

    check_result(monthly_rotation.main, hosted({"workflow_revision_id": "v"}, respond, binding=binding),
                 None if issue else "executed")
    assert calls == ([] if issue else ["plan"])
