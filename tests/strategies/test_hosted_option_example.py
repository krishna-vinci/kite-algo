"""The options example's own decision rules, without a broker or a database.

The Phase 5 harness proves the whole path end to end on disposable PostgreSQL.
These are the targeted regressions for the specific ways this example could
silently do the wrong thing:

* a queued AUTONOMOUS close is not a finished close (only ``executed`` is);
* a refused or rejected close is never reported as submitted;
* ANY outstanding work blocks a repeat adjustment, including a state the example
  does not recognise;
* stale chain/Greeks data, a missing live premium and a missing lot size are
  named refusals rather than a guessed price or size;
* a terminal REQUEST is not a closed STRUCTURE: an unknown run status or a
  leftover open leg keeps the child honest.
"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "hosted_platform" / (
    "options_index_setup_adjustment.py"
)
DYNAMIC_EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "hosted_platform" / (
    "options_dynamic_straddle.py"
)


def _load_example():
    spec = importlib.util.spec_from_file_location("phase5_options_example", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def example(monkeypatch):
    module = _load_example()
    # The wait loop's pacing is not what these tests exercise.
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


def _stamp(seconds_ago: float = 1.0) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


class _OptionsApi:
    def __init__(self, chain=None, greeks=None):
        self.chain = chain if chain is not None else {
            "updated_at": _stamp(),
            "expiry": "2026-10-29",
            "spot_ltp": 22520.0,
            "chain": [
                {
                    "strike": 22500.0,
                    "ce": {"token": 50004, "tsym": "NIFTY26OCT22500CE", "ltp": 120.0, "delta": 0.5},
                }
            ],
        }
        self.greeks = greeks if greeks is not None else {
            "updated_at": _stamp(),
            "expiry": "2026-10-29",
            "contracts": [{"strike": 22500.0, "ce": {"delta": 0.5}}],
        }

    def get_chain(self, underlying, expiry=None):  # noqa: ANN001, ARG002
        return dict(self.chain)

    def get_greeks(self, underlying, expiry=None):  # noqa: ANN001, ARG002
        return dict(self.greeks)


class _Client:
    def __init__(self, api):
        self.options = api


class _Run:
    def __init__(self, *, statuses, owned_work, submitted=None, attribution=None):
        self._statuses = list(statuses)
        self._owned_work = owned_work
        self.submitted = dict(submitted or {})
        self._attribution = attribution or {
            "attributed": True,
            "strategy_id": "stg-1",
            "account_id": "kite:paper-options",
        }
        self.config = type("Cfg", (), {"account_scope": "kite:paper-options"})()

    def execution_request(self, request_id):  # noqa: ANN001
        status = self._statuses.pop(0) if self._statuses else "dispatching"
        return {"request_id": request_id, "status": status, "authorization_mode": "autonomous"}

    def owned_work(self):
        return self._owned_work

    def attribution(self):
        return dict(self._attribution)

    def submit_and_request_execution(self, payload, idempotency_key=None):  # noqa: ANN001
        self.last_payload = payload
        return dict(self.submitted)


class _Ctx:
    def __init__(self, client, run, params=None):
        self.client = client
        self.run = run
        self.params = dict(params or {})
        self.run_id = "run-1"
        self.said = []

    def progress(self, text):  # noqa: ANN001
        self.said.append(text)


def _run_row(**overrides):
    row = {
        "option_run_id": "opt-1",
        "status": "entered",
        "expiry": "2026-10-29",
        "expiry_policy": "exit_before_cutoff",
        "structure_id": "structure-1",
        "legs": [
            {
                "tradingsymbol": "NIFTY26OCT22500CE",
                "transaction_type": "BUY",
                "quantity": 50,
                "lot_size": 50,
                "instrument_token": 50004,
            }
        ],
        "pending_legs": [],
        "failed_legs": [],
    }
    row.update(overrides)
    return row


def _close_submitted(request_id: str = "req-close-1", status: str = "queued"):
    return {"execution_request": {"request_id": request_id, "status": status}}


# -- pending work blocks, whatever it is called -----------------------------


@pytest.mark.parametrize(
    "state",
    ["withheld", "releasing", "pending", "partial", "finalizing", "uncertain", "queued", "unfamiliar"],
)
def test_any_pending_state_blocks_a_repeat_adjustment(example, state):
    snapshot = {"pending": [{"plan_id": "p1", "state": state, "remaining_quantity": 25}]}
    assert example._pending_adjustment(snapshot) is snapshot["pending"][0]
    assert example._pending_adjustment({"pending": []}) is None


# -- the close waits in EVERY mode ------------------------------------------


def test_autonomous_queued_close_waits_for_the_executed_outcome(example):
    run = _Run(
        statuses=["queued", "dispatching", "executed"],
        owned_work={"coverage": "known", "pending": [], "option_runs": []},
        submitted=_close_submitted(),
    )
    ctx = _Ctx(_Client(_OptionsApi()), run)

    assert example._submit_close(ctx, "NIFTY", _run_row(), "NRML", 30.0) is True


def test_rejected_close_is_not_reported_as_submitted(example):
    run = _Run(
        statuses=["rejected"],
        owned_work={"coverage": "known", "pending": [], "option_runs": []},
        submitted=_close_submitted(),
    )
    ctx = _Ctx(_Client(_OptionsApi()), run)

    assert example._submit_close(ctx, "NIFTY", _run_row(), "NRML", 30.0) is False
    assert any("did not reach an executed outcome" in line for line in ctx.said)


def test_awaiting_approval_close_times_out_as_not_submitted(example):
    run = _Run(
        statuses=["awaiting_approval"],
        owned_work={"coverage": "known", "pending": [], "option_runs": []},
        submitted=_close_submitted(status="awaiting_approval"),
    )
    ctx = _Ctx(_Client(_OptionsApi()), run)

    assert example._submit_close(ctx, "NIFTY", _run_row(), "NRML", 0.0) is False


# -- freshness and sizing are evidence, never guesses ------------------------


def test_stale_chain_is_a_named_refusal(example):
    api = _OptionsApi(chain={"updated_at": _stamp(3600), "expiry": "2026-10-29", "chain": []})
    run = _Run(statuses=["executed"], owned_work={}, submitted=_close_submitted())
    ctx = _Ctx(_Client(api), run, params={"quote_max_age_seconds": 60})

    assert example._submit_close(ctx, "NIFTY", _run_row(), "NRML", 30.0) is False
    assert any("not fresh" in line for line in ctx.said)


def test_missing_updated_at_is_not_treated_as_fresh(example):
    api = _OptionsApi(chain={"expiry": "2026-10-29", "chain": []}, greeks={"contracts": []})
    run = _Run(statuses=["executed"], owned_work={}, submitted=_close_submitted())
    ctx = _Ctx(_Client(api), run)

    assert example._submit_close(ctx, "NIFTY", _run_row(), "NRML", 30.0) is False
    assert any("no updated_at stamp" in line for line in ctx.said)


def test_resource_error_is_not_treated_as_fresh(example):
    api = _OptionsApi(chain={"updated_at": _stamp(), "resource_error": "rate_limited", "chain": []})
    run = _Run(statuses=["executed"], owned_work={}, submitted=_close_submitted())
    ctx = _Ctx(_Client(api), run)

    assert example._submit_close(ctx, "NIFTY", _run_row(), "NRML", 30.0) is False
    assert any("resource_error" in line for line in ctx.said)


def test_missing_lot_size_refuses_instead_of_guessing_the_unit(example):
    run = _Run(statuses=["executed"], owned_work={}, submitted=_close_submitted())
    ctx = _Ctx(_Client(_OptionsApi()), run)
    leg = _run_row()["legs"][0]
    leg.pop("lot_size")
    leg.pop("quantity")

    assert example._submit_close(ctx, "NIFTY", _run_row(legs=[leg]), "NRML", 30.0) is False
    assert any("no lot size" in line for line in ctx.said)


def test_missing_live_premium_does_not_fall_back_to_the_stored_price(example):
    api = _OptionsApi(
        chain={
            "updated_at": _stamp(),
            "expiry": "2026-10-29",
            "chain": [
                {
                    "strike": 22500.0,
                    "ce": {"token": 50004, "tsym": "NIFTY26OCT22500CE"},
                }
            ],
        }
    )
    run = _Run(statuses=["executed"], owned_work={}, submitted=_close_submitted())
    ctx = _Ctx(_Client(api), run)
    row = _run_row()
    row["legs"][0]["ltp"] = 120.0  # history: must not be used as the price

    assert example._submit_close(ctx, "NIFTY", row, "NRML", 30.0) is False
    assert any("no usable live premium" in line for line in ctx.said)


# -- a terminal request is not a closed structure ---------------------------


def test_unknown_run_status_is_never_reported_as_closed(example):
    snapshot = {
        "coverage": "known",
        "pending": [],
        "positions": [],
        "option_runs": [_run_row(status="teleported")],
    }
    verdict, reason = example._close_evidence(snapshot, snapshot["option_runs"])
    assert verdict == "unknown"
    assert "known vocabulary" in reason
    assert example._open_run(snapshot["option_runs"]) is not None


def test_open_leg_work_keeps_the_close_unproven(example):
    snapshot = {
        "coverage": "known",
        "pending": [],
        "positions": [],
        "option_runs": [_run_row(status="exited", pending_legs=[{"leg_id": "leg-1"}])],
    }
    verdict, reason = example._close_evidence(snapshot, snapshot["option_runs"])
    assert verdict == "open"
    assert "leg work" in reason


def test_unpublished_book_keeps_the_close_unproven(example):
    snapshot = {
        "coverage": "unknown",
        "pending": [],
        "positions": [],
        "option_runs": [_run_row(status="exited")],
    }
    verdict, reason = example._close_evidence(snapshot, snapshot["option_runs"])
    assert verdict == "unknown"
    assert "not published" in reason


def test_remaining_own_quantity_keeps_the_close_unproven(example):
    snapshot = {
        "coverage": "known",
        "pending": [],
        "positions": [{"tradingsymbol": "NIFTY26OCT22500CE", "net_quantity": 50}],
        "option_runs": [_run_row(status="settled")],
    }
    verdict, reason = example._close_evidence(snapshot, snapshot["option_runs"])
    assert verdict == "open"
    assert "open leg" in reason


def test_closed_run_with_no_outstanding_work_is_closed(example):
    snapshot = {
        "coverage": "known",
        "pending": [],
        "positions": [],
        "option_runs": [_run_row(status="settled", completed_legs=[{"leg_id": "leg-1"}])],
    }
    verdict, _reason = example._close_evidence(snapshot, snapshot["option_runs"])
    assert verdict == "closed"


# -- the observation loop does not re-submit while work is outstanding -------


def _spread_chain(strikes=(22500.0, 22600.0)):
    return {
        "updated_at": _stamp(),
        "expiry": "2026-10-29",
        "spot_ltp": 22520.0,
        "chain": [
            {
                "strike": strike,
                "ce": {
                    "token": 50000 + int(strike / 100),
                    "tsym": f"NIFTY26OCT{int(strike)}CE",
                    "ltp": 120.0,
                    "delta": 0.5,
                    "iv": 0.14,
                },
            }
            for strike in strikes
        ],
    }


def _ready_index_reads(ctx):  # noqa: ANN001
    ctx.client.get_candles = lambda *a, **k: {
        "candles": [
            {"timestamp": "2026-09-23T03:45:00Z", "open": 1, "high": 1, "low": 1, "close": 22520}
        ]
        * 30
    }
    ctx.client.calculate_indicator = lambda payload: {
        "ready": True,
        "values": {"rsi": [60.0, 60.0]},
    }


def test_the_duplicate_probe_is_skipped_when_it_is_not_the_held_structure(example):
    """A probe that could open something NEW is not a probe: it is refused."""
    run = _Run(
        statuses=["refused"],
        owned_work={"coverage": "known", "pending": [], "option_runs": []},
        submitted=_close_submitted(),
    )
    ctx = _Ctx(_Client(_OptionsApi(chain=_spread_chain())), run)
    # The run holds a structure the frozen selection no longer describes.
    held = _run_row(
        legs=[
            {
                "tradingsymbol": "NIFTY26OCT22400CE",
                "transaction_type": "BUY",
                "quantity": 50,
                "lot_size": 50,
            }
        ]
    )

    report = example._duplicate_entry_probe(ctx, "NIFTY", held, "NRML", "exit_before_cutoff", 1.0)

    assert "skipped" in report
    assert not hasattr(run, "last_payload"), "the probe submitted an order it should not have"


def test_the_duplicate_probe_reports_the_platforms_own_refusal(example):
    run = _Run(
        statuses=["refused"],
        owned_work={"coverage": "known", "pending": [], "option_runs": []},
        submitted=_close_submitted(),
    )
    run.execution_request = lambda request_id: {  # type: ignore[assignment]
        "request_id": request_id,
        "status": "refused",
        "refusal_code": "OPTION_STRUCTURE_ALREADY_OPEN",
    }
    ctx = _Ctx(_Client(_OptionsApi(chain=_spread_chain())), run)
    held = _run_row(
        legs=[
            {"tradingsymbol": "NIFTY26OCT22500CE", "transaction_type": "BUY", "quantity": 50},
            {"tradingsymbol": "NIFTY26OCT22600CE", "transaction_type": "SELL", "quantity": 50},
        ]
    )

    report = example._duplicate_entry_probe(ctx, "NIFTY", held, "NRML", "exit_before_cutoff", 1.0)

    assert "OPTION_STRUCTURE_ALREADY_OPEN" in report
    # The probe submits an ENTRY plan and nothing else: no close, no orders.
    assert run.last_payload["payload"]["phase"] == "entry"
    assert "-probe" in run.last_payload["evaluation_id"]


def test_hold_after_entry_finishes_with_the_structure_held_and_no_close(example):
    run = _Run(
        statuses=["executed"],
        owned_work={
            "coverage": "known",
            "pending": [],
            "option_runs_coverage": {"coverage": "known", "truncated": False, "reason": ""},
            "option_runs": [],
        },
        submitted=_close_submitted(),
    )
    ctx = _Ctx(
        _Client(_OptionsApi(chain=_spread_chain())),
        run,
        params={"hold_after_entry": True, "deadline_seconds": 1.0},
    )
    _ready_index_reads(ctx)

    assert example.main(ctx) == 0

    assert run.last_payload["payload"]["phase"] == "entry"
    assert any("hold_after_entry=true" in line for line in ctx.said)
    assert not any("close requested" in line for line in ctx.said)


def test_a_repeat_observation_with_pending_work_submits_nothing(example):
    run = _Run(
        statuses=["executed"],
        owned_work={
            "coverage": "known",
            "option_runs_coverage": {"coverage": "known", "truncated": False, "reason": ""},
            # A state the example does not recognise still blocks.
            "pending": [{"plan_id": "p-entry", "state": "some-new-state", "remaining_quantity": 50}],
            "option_runs": [],
        },
    )
    ctx = _Ctx(_Client(_OptionsApi()), run, params={"deadline_seconds": 0.01})
    ctx.client.get_candles = lambda *a, **k: {
        "candles": [
            {"timestamp": "2026-09-23T03:45:00Z", "open": 1, "high": 1, "low": 1, "close": 22520}
        ]
        * 30
    }
    ctx.client.calculate_indicator = lambda payload: {"ready": True, "values": {"rsi": [60.0, 60.0]}}

    # The loop's deadline expires with outstanding work: it must NOT submit.
    assert example.main(ctx) == 2
    assert not hasattr(run, "last_payload")


# =========================================================================
# Example 3: the dynamic straddle's own decision rule
# =========================================================================
#
# The structure manager is a four-way decision (entry / resize / roll / exit)
# read from the run the strategy already holds plus one fresh chain/Greeks read.
# These regressions pin the ways that decision could silently do the wrong
# thing: resize without a declared size, roll onto the expiry it already holds,
# exit by omission, and - the one the platform depends on - freezing an
# adjustment against a generation the run has already moved past.


def _load_dynamic_example():
    spec = importlib.util.spec_from_file_location("phase5_dynamic_straddle", DYNAMIC_EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def dynamic(monkeypatch):
    module = _load_dynamic_example()
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


FRONT_EXPIRY = "2026-10-29"
NEXT_EXPIRY = "2026-11-26"
DYNAMIC_STRIKES = (22400, 22450, 22500, 22550, 22600, 22650, 22700, 22750)
_OPTION_LOT = 50


def _month_code(expiry: str) -> str:
    return f"{expiry[2:4]}{date.fromisoformat(expiry).strftime('%b').upper()}"


def _dynamic_chain_rows(expiry: str) -> list:
    code = _month_code(expiry)
    spot = 22520.0
    rows = []
    for strike in DYNAMIC_STRIKES:
        distance = abs(float(strike) - spot)
        delta = round(max(0.05, 1.0 - distance / 500.0), 4)
        rows.append(
            {
                "strike": float(strike),
                "ce": {
                    "token": 60000 + strike,
                    "tsym": f"NIFTY{code}{strike}CE",
                    "ltp": max(5.0, 250.0 - distance),
                    "delta": delta,
                    "iv": 0.14,
                },
                "pe": {
                    "token": 65000 + strike,
                    "tsym": f"NIFTY{code}{strike}PE",
                    "ltp": max(5.0, (250.0 - distance) * 0.9),
                    "delta": -delta,
                    "iv": 0.15,
                },
            }
        )
    return rows


class _DynamicOptionsApi:
    def __init__(self, *, expiries=(FRONT_EXPIRY, NEXT_EXPIRY), strikes=DYNAMIC_STRIKES):
        self.expiries = list(expiries)
        self.strikes = tuple(strikes)

    def _rows(self, expiry):
        return [row for row in _dynamic_chain_rows(expiry) if row["strike"] in self.strikes]

    def list_expiries(self, underlying):  # noqa: ANN001, ARG002
        return {"underlying": underlying, "expiries": list(self.expiries)}

    def get_chain(self, underlying, expiry=None):  # noqa: ANN001, ARG002
        selected = str(expiry or self.expiries[0])
        return {
            "underlying": underlying,
            "expiry": selected,
            "spot_ltp": 22520.0,
            "chain": self._rows(selected),
            "updated_at": _stamp(),
        }

    def get_greeks(self, underlying, expiry=None):  # noqa: ANN001, ARG002
        selected = str(expiry or self.expiries[0])
        return {
            "underlying": underlying,
            "expiry": selected,
            "contracts": [
                {
                    "strike": row["strike"],
                    "ce": {"delta": row["ce"]["delta"]},
                    "pe": {"delta": row["pe"]["delta"]},
                }
                for row in self._rows(selected)
            ],
            "updated_at": _stamp(),
        }


def _held_legs(*, expiry=FRONT_EXPIRY, units=1):
    code = _month_code(expiry)
    legs = []
    for index, (side, strike, option_type) in enumerate(
        [
            ("SELL", 22500, "CE"),
            ("SELL", 22500, "PE"),
            ("BUY", 22750, "CE"),
            ("BUY", 22400, "PE"),
        ]
    ):
        legs.append(
            {
                "leg_id": f"entry-plan:{index + 1}",
                "tradingsymbol": f"NIFTY{code}{strike}{option_type}",
                "transaction_type": side,
                "quantity": _OPTION_LOT * units,
                "lot_size": _OPTION_LOT,
                "lots": units,
                "exchange": "NFO",
                "expiry_key": expiry,
                "strike": float(strike),
                "option_type": option_type,
                "metadata": {"ratio": 1, "instrument_id": f"opt-{expiry}-{strike}-{option_type}"},
            }
        )
    return legs


def _held_run(*, generation=1, units=1, expiry=FRONT_EXPIRY, status="entered"):
    return {
        "option_run_id": "opt-dynamic-1",
        "plan_ids": ["entry-plan"],
        "phase": "entry",
        "originating_phase": "entry",
        "underlying": "NIFTY",
        "expiry": expiry,
        "expiry_policy": "exit_before_cutoff",
        "product": "NRML",
        "structure_id": "dynamic-straddle-NIFTY-" + expiry,
        "structure_digest": "digest-1",
        "structure_generation": generation,
        "status": status,
        "legs": _held_legs(expiry=expiry, units=units),
        "completed_legs": [],
        "pending_legs": [],
        "failed_legs": [],
        "protective_exit_unresolved": False,
        "coverage": "known",
    }


def _decision(dynamic, *, params=None, run=None, runs=None, net_delta=None, expiries=None):
    return dynamic._decide(
        params=dict(params or {}),
        run=run,
        runs=list(runs if runs is not None else ([run] if run else [])),
        held_expiry=dynamic._run_expiry(run) if run else "",
        held_units=dynamic._run_units(run) if run else 0,
        net_delta=net_delta,
        expiries=list(expiries or [FRONT_EXPIRY, NEXT_EXPIRY]),
        today=date(2026, 10, 20),
    )


# -- entry -------------------------------------------------------------------


def test_nothing_held_decides_an_entry_at_the_declared_size(dynamic):
    decision = _decision(dynamic, params={"base_units": 3})
    assert decision["action"] == "entry"
    assert decision["units"] == 3


def test_a_closed_run_is_never_re_entered_in_the_same_evaluation(dynamic):
    closed = _held_run(status="exited")
    decision = _decision(dynamic, run=None, runs=[closed], params={"base_units": 1})
    assert decision["action"] == "none"
    assert "already closed" in decision["reason"]


def test_an_unknown_status_is_never_managed_as_open(dynamic):
    decision = _decision(dynamic, run=_held_run(status="teleported"))
    assert decision["action"] == "none"
    assert "known vocabulary" in decision["reason"]


# -- resize ------------------------------------------------------------------


def test_a_net_delta_beyond_the_threshold_resizes_to_the_declared_size(dynamic):
    run = _held_run(generation=1, units=1)
    decision = _decision(
        dynamic,
        run=run,
        params={"resize_units": 2, "resize_delta_threshold": 0.5},
        net_delta=0.9,
    )
    assert decision["action"] == "resize"
    assert decision["units"] == 2
    assert decision["expiry"] == FRONT_EXPIRY
    assert decision["based_on_generation"] == 1


def test_a_net_delta_inside_the_threshold_does_not_resize(dynamic):
    decision = _decision(
        dynamic,
        run=_held_run(generation=1, units=1),
        params={"resize_units": 2, "resize_delta_threshold": 0.5},
        net_delta=0.1,
    )
    assert decision["action"] == "none"


def test_an_undeclared_resize_size_never_resizes(dynamic):
    """No ``resize_units`` means no target: a delta print alone is not a size."""
    decision = _decision(
        dynamic,
        run=_held_run(generation=1, units=1),
        params={"resize_delta_threshold": 0.0},
        net_delta=5.0,
    )
    assert decision["action"] == "none"


def test_the_harness_lever_fires_the_resize_without_a_delta_print(dynamic):
    decision = _decision(
        dynamic,
        run=_held_run(generation=2, units=1),
        params={"resize_units": 3, "force_resize": True},
        net_delta=None,
    )
    assert decision["action"] == "resize"
    assert decision["units"] == 3
    assert decision["based_on_generation"] == 2


def test_a_resize_at_the_size_already_held_is_not_re_submitted(dynamic):
    decision = _decision(
        dynamic,
        run=_held_run(generation=2, units=2),
        params={"resize_units": 2, "force_resize": True},
        net_delta=9.0,
    )
    assert decision["action"] == "none"


# -- roll --------------------------------------------------------------------


def test_the_calendar_trigger_rolls_to_the_next_listed_expiry(dynamic):
    decision = _decision(
        dynamic,
        run=_held_run(generation=1, units=2),
        params={"roll_days_to_expiry": 40},
    )
    assert decision["action"] == "roll"
    assert decision["expiry"] == NEXT_EXPIRY
    assert decision["units"] == 2  # a roll preserves the size it holds
    assert decision["based_on_generation"] == 1


def test_an_explicit_roll_target_wins_over_the_calendar(dynamic):
    decision = _decision(
        dynamic,
        run=_held_run(generation=1, units=1),
        params={"roll_to_expiry": NEXT_EXPIRY, "roll_days_to_expiry": 0},
    )
    assert decision["action"] == "roll"
    assert decision["expiry"] == NEXT_EXPIRY


def test_a_roll_target_equal_to_the_held_expiry_is_not_a_roll(dynamic):
    decision = _decision(
        dynamic,
        run=_held_run(generation=1, units=1),
        params={"roll_to_expiry": FRONT_EXPIRY},
    )
    assert decision["action"] == "none"


def test_no_roll_trigger_means_no_calendar_roll(dynamic):
    decision = _decision(dynamic, run=_held_run(generation=1, units=1), params={})
    assert decision["action"] == "none"


# -- exit --------------------------------------------------------------------


def test_exit_position_wins_over_every_other_declared_action(dynamic):
    decision = _decision(
        dynamic,
        run=_held_run(generation=2, units=2),
        params={"exit_position": True, "roll_to_expiry": NEXT_EXPIRY, "resize_units": 3},
    )
    assert decision["action"] == "exit"
    assert decision["units"] == 2


# -- the basis is never stale ------------------------------------------------


def test_every_adjustment_freezes_the_generation_it_just_read(dynamic):
    """The basis is the run's OWN generation, whatever it has already reached."""
    for generation in (1, 2, 3, 7):
        resize = _decision(
            dynamic,
            run=_held_run(generation=generation, units=1),
            params={"resize_units": 2, "force_resize": True},
        )
        assert resize["based_on_generation"] == generation
        roll = _decision(
            dynamic,
            run=_held_run(generation=generation, units=1),
            params={"roll_to_expiry": NEXT_EXPIRY},
        )
        assert roll["based_on_generation"] == generation
        assert roll["expiry"] == NEXT_EXPIRY


# -- legs and roles ----------------------------------------------------------


def test_the_entry_is_a_straddle_with_both_wings_on_the_same_expiry(dynamic):
    api = _DynamicOptionsApi()
    chain = api.get_chain("NIFTY")
    legs, why = dynamic._entry_legs(
        {"rows": chain["chain"], "spot": chain["spot_ltp"], "expiry": chain["expiry"]},
        api.get_greeks("NIFTY"),
        short_offset_points=0.0,
        wing_width_points=100.0,
    )
    assert legs is not None, why
    assert len(legs) == 4
    assert [leg["ratio"] for leg in legs] == [1, 1, 1, 1]
    sides = [(leg["option_type"], leg["side"]) for leg in legs]
    assert sides == [("CE", "SELL"), ("PE", "SELL"), ("CE", "BUY"), ("PE", "BUY")]
    # Never naked: each option type's protective long covers its short.
    for option_type in ("CE", "PE"):
        bought = sum(leg["ratio"] for leg in legs if leg["option_type"] == option_type and leg["side"] == "BUY")
        sold = sum(leg["ratio"] for leg in legs if leg["option_type"] == option_type and leg["side"] == "SELL")
        assert bought >= sold
    assert legs[0]["strike"] == 22500.0
    assert legs[2]["strike"] == 22600.0
    assert legs[3]["strike"] == 22400.0


def test_a_chain_too_narrow_for_the_wings_refuses_rather_than_going_naked(dynamic):
    api = _DynamicOptionsApi(strikes=(22400, 22500, 22600))
    chain = api.get_chain("NIFTY")
    legs, why = dynamic._entry_legs(
        {"rows": chain["chain"], "spot": chain["spot_ltp"], "expiry": chain["expiry"]},
        api.get_greeks("NIFTY"),
        short_offset_points=0.0,
        wing_width_points=1000.0,
    )
    assert legs is None
    assert "cannot be hedged" in why


def test_a_missing_delta_is_a_named_no_action(dynamic):
    api = _DynamicOptionsApi()
    chain = api.get_chain("NIFTY")
    greeks = api.get_greeks("NIFTY")
    for contract in greeks["contracts"]:
        contract.pop("ce", None)
    legs, why = dynamic._entry_legs(
        {"rows": chain["chain"], "spot": chain["spot_ltp"], "expiry": chain["expiry"]},
        greeks,
        short_offset_points=0.0,
        wing_width_points=100.0,
    )
    assert legs is None
    assert "delta" in why


def test_a_roll_keeps_the_same_legs_and_roles_on_the_new_expiry(dynamic):
    api = _DynamicOptionsApi()
    chain = api.get_chain("NIFTY", expiry=NEXT_EXPIRY)
    legs, why = dynamic._legs_from_run(
        _held_run(generation=2, units=2)["legs"],
        chain={"rows": chain["chain"], "spot": chain["spot_ltp"], "expiry": chain["expiry"]},
        rolling=True,
    )
    assert legs is not None, why
    assert [(leg["option_type"], leg["side"], leg["strike"]) for leg in legs] == [
        ("CE", "SELL", 22500.0),
        ("PE", "SELL", 22500.0),
        ("CE", "BUY", 22750.0),
        ("PE", "BUY", 22400.0),
    ]
    code = _month_code(NEXT_EXPIRY)
    assert all(leg["tradingsymbol"].startswith(f"NIFTY{code}") for leg in legs)


def test_the_exit_closes_every_held_leg_in_the_opposite_direction(dynamic):
    api = _DynamicOptionsApi()
    chain = api.get_chain("NIFTY")
    legs, why = dynamic._exit_legs(
        _held_run(generation=3, units=2)["legs"],
        {"rows": chain["chain"], "spot": chain["spot_ltp"], "expiry": chain["expiry"]},
    )
    assert legs is not None, why
    assert [(leg["option_type"], leg["side"], leg["ratio"]) for leg in legs] == [
        ("CE", "BUY", 2),
        ("PE", "BUY", 2),
        ("CE", "SELL", 2),
        ("PE", "SELL", 2),
    ]


# -- the market-session loop --------------------------------------------------


class _FakeSession:
    """A bound market session that stays open for a fixed number of iterations."""

    def __init__(self, open_iterations: int):
        self.schedule_id = "sched-1"
        self.date = "2026-09-26"
        self._remaining = open_iterations
        self._next_seq = 0

    def market_open(self, *, now=None):  # noqa: ANN001, ARG002
        if self._remaining <= 0:
            return False
        self._remaining -= 1
        return True

    def next_evaluation_id(self) -> str:
        evaluation_id = f"session:{self.schedule_id}:{self.date}:{self._next_seq}"
        self._next_seq += 1
        return evaluation_id


class _SessionCtx(_Ctx):
    def __init__(self, *, client, run, session, params=None):
        super().__init__(client, run, params)
        self.session = session


def test_a_bound_session_makes_one_fresh_decision_per_iteration_then_stops(dynamic, monkeypatch):
    """Three open iterations decide against three distinct session ids, then stop."""
    calls = []

    def _spy(ctx, params, *, evaluation_id=None, evaluation_kind="run_now"):  # noqa: ANN001, ARG001
        calls.append((evaluation_id, evaluation_kind))
        return 0

    monkeypatch.setattr(dynamic, "_evaluate_once", _spy)
    session = _FakeSession(open_iterations=3)
    ctx = _SessionCtx(
        client=None, run=None, session=session, params={"session_loop_seconds": 0}
    )

    assert dynamic.main(ctx) == 0
    assert len(calls) == 3
    ids = [evaluation_id for evaluation_id, _ in calls]
    assert len(set(ids)) == 3  # a fresh id every iteration, never reused
    assert all(kind == "session_occurrence" for _, kind in calls)
    # The loop stopped because the session closed, not because of a call budget.
    assert session.market_open() is False


def test_no_session_binding_makes_exactly_one_run_now_decision(dynamic, monkeypatch):
    """Without ``ctx.session`` the example is unchanged: one decision, ``run_now``."""
    calls = []

    def _spy(ctx, params, *, evaluation_id=None, evaluation_kind="run_now"):  # noqa: ANN001, ARG001
        calls.append((evaluation_id, evaluation_kind))
        return 0

    monkeypatch.setattr(dynamic, "_evaluate_once", _spy)
    ctx = _Ctx(client=None, run=None, params={})

    assert dynamic.main(ctx) == 0
    assert calls == [(None, "run_now")]


def test_outstanding_work_skips_proposing_in_an_evaluation(dynamic):
    """A held run still mid-transition blocks a fresh proposal, session or not."""
    held = _held_run(generation=2, units=1, status="adjusting")
    run = _Run(
        statuses=[],
        owned_work={
            "option_runs": [held],
            "option_runs_coverage": {"coverage": "known"},
        },
    )
    ctx = _Ctx(client=_Client(_DynamicOptionsApi()), run=run, params={})

    result = dynamic._evaluate_once(ctx, dict(ctx.params))

    assert result == 0
    assert not hasattr(run, "last_payload")
    assert any("outstanding work" in text for text in ctx.said)


@pytest.mark.parametrize("held_days", [None, 4, 1, "stopped"])
def test_ready_made_uses_occurrence_and_makes_one_decision(held_days):
    from types import SimpleNamespace

    path = DYNAMIC_EXAMPLE.with_name("options_ready_made.py")
    spec = importlib.util.spec_from_file_location("options_ready_made", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    today = datetime.now(script.IST).date()
    positions = []
    option_runs = []
    if held_days == "stopped":
        option_runs.append({"status": "exited", "expiry": (today + timedelta(days=7)).isoformat()})
    elif held_days is not None:
        held_expiry = (today + timedelta(days=held_days)).isoformat()
        positions.append({"net_quantity": -20})
        option_runs.append({
            "option_run_id": "held", "status": "entered", "underlying": "NIFTY", "product": "NRML",
            "legs": [{
                "expiry_key": held_expiry, "exchange": "NFO", "tradingsymbol": "NIFTY100CE",
                "lot_size": 10, "quantity": 20, "transaction_type": "SELL",
            }],
        })

    run = _Run(
        statuses=["executed"],
        owned_work={
            "coverage": "known", "pending": [], "positions": positions,
            "option_runs_coverage": {"coverage": "known"}, "option_runs": option_runs,
        },
        submitted={"execution_request": {"request_id": "request"}},
    )
    entry = {"legs": [{"selection": {"option_type": "CE", "strike": 100}}]}
    previews = []

    def preview(params):
        previews.append(params)
        return {"expiry": (today + timedelta(days=7)).isoformat(), "payload": entry}

    ctx = _Ctx(SimpleNamespace(
        options=SimpleNamespace(preview_strategy=preview),
        resolve_ticker=lambda _: {"instrument": {"instrument_token": 1, "tradingsymbol": "NIFTY100CE"}},
    ), run, params={"structure": "short_straddle"})
    ctx.execution_mode = "paper"
    ctx.occurrence = {"evaluation_id": "server-occurrence", "evaluation_kind": "scheduled_occurrence"}
    assert script.main(ctx) == 0
    if held_days in (4, "stopped"):
        assert not hasattr(run, "last_payload")
    else:
        assert run.last_payload["evaluation_id"] == "server-occurrence"
        assert run.last_payload["evaluation_kind"] == "scheduled_occurrence"
        if held_days is None:
            assert run.last_payload["payload"] == entry
        else:
            payload = run.last_payload["payload"]
            assert payload["phase"] == "exit"
            assert payload["option_run_id"] == "held"
            assert [(leg["side"], leg["ratio"]) for leg in payload["legs"]] == [("BUY", 2)]
    assert len(previews) == int(held_days in (None, "stopped"))


def _ready_made_script():
    path = DYNAMIC_EXAMPLE.with_name("options_ready_made.py")
    spec = importlib.util.spec_from_file_location("options_ready_made", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_ready_made_counts_trading_days_not_calendar_days():
    from types import SimpleNamespace

    script = _ready_made_script()
    friday, monday = date(2026, 12, 4), date(2026, 12, 7)
    no_calendar = SimpleNamespace(client=SimpleNamespace())
    assert script.trading_days_to(no_calendar, friday, monday) == 1  # weekend skipped
    holiday = SimpleNamespace(client=SimpleNamespace(get_market_calendar=lambda *_: {
        "sessions": [{"session_date": "2026-12-07", "session_type": "HOLIDAY"}],
    }))
    assert script.trading_days_to(holiday, friday, date(2026, 12, 8)) == 1  # the Monday holiday is skipped


def test_ready_made_closes_held_legs_of_a_partial_run_instead_of_returning():
    from types import SimpleNamespace

    script = _ready_made_script()
    today = datetime.now(script.IST).date()
    legs = [
        {"expiry_key": (today + timedelta(days=30)).isoformat(), "exchange": "NFO", "tradingsymbol": sym,
         "lot_size": 10, "quantity": 10, "transaction_type": side}
        for sym, side in (("NIFTY100CE", "SELL"), ("NIFTY200CE", "BUY"))
    ]
    run = _Run(
        statuses=["executed"],
        owned_work={
            "coverage": "known", "pending": [], "positions": [{"tradingsymbol": "NIFTY200CE", "net_quantity": 10}],
            "option_runs_coverage": {"coverage": "known"},
            "option_runs": [{"option_id": "x", "option_run_id": "held", "status": "partial_entry",
                             "underlying": "NIFTY", "product": "NRML", "legs": legs}],
        },
        submitted={"execution_request": {"request_id": "request"}},
    )
    ctx = _Ctx(SimpleNamespace(resolve_ticker=lambda ref: {"instrument": {
        "instrument_token": 1, "tradingsymbol": ref.split(":")[1]}}), run)
    ctx.execution_mode = "paper"
    ctx.occurrence = {}
    assert script.main(ctx) == 0
    payload = run.last_payload["payload"]
    assert payload["phase"] == "exit"
    assert [(leg["tradingsymbol"], leg["side"]) for leg in payload["legs"]] == [("NIFTY200CE", "SELL")]


def _live_ctx(script, run, params=None, preview_payload=None):
    from types import SimpleNamespace

    today = datetime.now(script.IST).date()
    payload = preview_payload or {"legs": [{"side": "SELL"}, {"side": "BUY"}]}
    ctx = _Ctx(SimpleNamespace(options=SimpleNamespace(
        preview_strategy=lambda _p: {"expiry": (today + timedelta(days=7)).isoformat(), "payload": payload},
    )), run, params=params or {"structure": "iron_condor", "lots": 1})
    ctx.execution_mode = "live"
    ctx.occurrence = {}
    return ctx


class _LiveRun(_Run):
    """Owned work changes between reads, the way fills arrive after dispatch."""

    def __init__(self, work_reads, **kwargs):
        super().__init__(owned_work=work_reads[0], **kwargs)
        self._reads = list(work_reads)

    def owned_work(self):
        return self._reads.pop(0) if len(self._reads) > 1 else self._reads[0]


def _flat_work(option_runs):
    return {"coverage": "known", "pending": [], "positions": [],
            "option_runs_coverage": {"coverage": "known"}, "option_runs": option_runs}


def test_explicit_ready_made_launch_enters_once_even_if_the_closed_run_changed_expiry():
    script = _ready_made_script()
    today = datetime.now(script.IST).date()
    params = {"structure": "iron_condor", "legs": [{"expiry": (today + timedelta(days=7)).isoformat()}]}
    run = _Run(statuses=["executed"], owned_work=_flat_work([]), submitted={"execution_request": {"request_id": "r"}})
    ctx = _live_ctx(script, run, params)
    ctx.execution_mode = "paper"
    assert script.main(ctx) == 0
    assert run.last_payload

    closed = {"option_run_id": "first", "status": "exited", "expiry": (today + timedelta(days=14)).isoformat()}
    next_run = _Run(statuses=[], owned_work=_flat_work([closed]))
    next_ctx = _live_ctx(script, next_run, params)
    next_ctx.execution_mode = "paper"
    next_ctx.client.options.preview_strategy = lambda _: pytest.fail("One-shot entry must stop before preview")
    assert script.main(next_ctx) == 0
    assert not hasattr(next_run, "last_payload")


def test_ready_made_live_refuses_naked_short_and_more_than_one_lot(monkeypatch):
    script = _ready_made_script()
    monkeypatch.setattr(script.time, "sleep", lambda _s: None)
    for params in ({"structure": "short_straddle", "lots": 1}, {"structure": "iron_condor", "lots": 2}):
        run = _Run(statuses=[], owned_work=_flat_work([]), submitted={"execution_request": {"request_id": "r"}})
        assert script.main(_live_ctx(script, run, params)) == 1
        assert not hasattr(run, "last_payload")


def test_ready_made_live_waits_for_fills_not_just_dispatch(monkeypatch):
    script = _ready_made_script()
    monkeypatch.setattr(script.time, "sleep", lambda _s: None)
    pending = {"option_run_id": "new", "status": "entered", "pending_legs": [{"x": 1}], "failed_legs": []}
    filled = {**pending, "pending_legs": []}
    run = _LiveRun(
        [_flat_work([]), _flat_work([pending]), _flat_work([filled])],
        statuses=["awaiting_approval", "executed"],
        submitted={"execution_request": {"request_id": "r"}},
    )
    ctx = _live_ctx(script, run)
    assert script.main(ctx) == 0
    assert ctx.said.count("Waiting for the legs to fill") == 1
    assert any("waiting for your approval" in text for text in ctx.said)


def test_ready_made_live_reports_a_partial_entry_after_dispatch(monkeypatch):
    script = _ready_made_script()
    monkeypatch.setattr(script.time, "sleep", lambda _s: None)
    partial = {"option_run_id": "new", "status": "partial_entry", "pending_legs": [], "failed_legs": []}
    run = _LiveRun([_flat_work([]), _flat_work([partial])], statuses=["executed"],
                   submitted={"execution_request": {"request_id": "r"}})
    assert script.main(_live_ctx(script, run)) == 1


def test_ready_made_still_refuses_other_modes():
    script = _ready_made_script()
    ctx = _live_ctx(script, _Run(statuses=[], owned_work=_flat_work([])))
    ctx.execution_mode = "dry_run"
    assert script.main(ctx) == 1


@pytest.fixture
def scale_session(monkeypatch):
    """Use real spread previews, replaying the serialized checkpoint before every decision."""
    import json
    from types import SimpleNamespace

    from backend.options.market.service import OptionsMarketService
    from backend.options.protection.runtime import normalize_protection_config
    from backend.options.strategy.ready_made import ReadyMadeRequest, build_ready_made
    from examples.hosted_platform import options_scale_out as recipe
    from kite_algo_worker.cadence import IST, _readonly
    from kite_algo_worker.hosted import ChildContext
    from tests.support.ready_made_chain import ReadyMadeChain

    chain = ReadyMadeChain()
    now = chain.now.astimezone(IST).replace(hour=10, minute=0)
    book = dict(positions=[], option_runs=[], option_runs_coverage={"coverage": "known"})
    totals = dict(realized_pnl=0, unrealized_pnl=0, charges=2)
    pnl = dict(strategy_run_id="paper", execution_mode="paper", legs=[], is_stale=False, totals=totals)
    saved = {"revision": 0, "state": {}}
    monkeypatch.setattr(recipe, "checkpoint", lambda ctx: json.loads(json.dumps(saved)))

    def preview(data):
        return build_ready_made(OptionsMarketService(chain), ReadyMadeRequest.model_validate(data), now=chain.now)

    ctx = SimpleNamespace(session=SimpleNamespace(date=now.date().isoformat()), run_id="paper",
                          params=dict(enter_above=99, expiry=chain.expiry, max_entries=2, cooldown_seconds=120),
                          ready_book=lambda: book, client=SimpleNamespace(
                              options=SimpleNamespace(preview_strategy=preview), get_run_pnl=lambda _: pnl))
    ctx.positive_number = ChildContext.positive_number.__get__(ctx)
    ctx.positive_int = ChildContext.positive_int.__get__(ctx)

    def decide(minutes=0):
        clock = SimpleNamespace(now=lambda tz: (now + timedelta(minutes=minutes)).astimezone(tz))
        monkeypatch.setattr(recipe, "datetime", clock)
        observation = recipe._observe(ctx, step=10, exit_at=now + timedelta(hours=5))
        if observation is None:
            return None
        inputs = _readonly({**saved, "snapshot": {"input": observation}})
        result = recipe._decide(inputs)
        assert recipe._decide(inputs) == result
        saved.update(state=json.loads(json.dumps(result["next_state"])), revision=saved["revision"] + 1)
        if result["proposal"]:
            payload = result["proposal"]["payload"]
            if "protection_policy" in payload:
                normalize_protection_config(payload["protection_policy"])
            return payload

    def confirm(payload, units, generation):
        legs = []
        pnl["legs"] = []
        for i, leg in enumerate(payload["legs"]):
            packet = next(row["ce"] for row in chain.rows if row["strike"] == leg["selection"]["strike"])
            fields = dict(instrument_token=packet["token"], tradingsymbol=packet["tsym"], exchange="NFO", product="NRML")
            legs.append(dict(fields, leg_id=str(i), transaction_type=leg["side"], lot_size=10, quantity=units * 10,
                             expiry_key=chain.expiry, metadata={"ratio": 1}, **leg["selection"]))
            pnl["legs"].append(dict(fields, average_price=packet["ltp"], is_stale=False,
                                    net_quantity=units * (10 if leg["side"] == "BUY" else -10)))
        book["option_runs"] = [dict(coverage="known", protective_exit_unresolved=False, worker_run_id="paper",
                                    option_run_id="owned", status="entered", underlying="NIFTY", product="NRML",
                                    structure_id="bull_call_spread", expiry=chain.expiry, structure_generation=generation,
                                    pending_legs=[], failed_legs=[], completed_legs=["0", "1"], legs=legs)]

    return SimpleNamespace(decide=decide, confirm=confirm, ctx=ctx, book=book, pnl=pnl, totals=totals, saved=saved)


def test_scale_out_waits_for_both_legs_at_every_stage_and_a_new_crossing(scale_session):
    s = scale_session
    proposal = s.decide()
    assert proposal["structure_units"] == 3
    for generation, units in enumerate((3, 2, 1), 1):
        s.confirm(proposal, units, generation)
        s.totals.update(realized_pnl=(generation - 1) * 10, unrealized_pnl=-100)
        s.pnl["legs"][0]["average_price"] -= 1
        short = s.pnl["legs"][1]
        short["net_quantity"] += 5
        assert s.decide() is None
        short["net_quantity"] -= 5
        proposal = s.decide()
        assert s.saved["state"]["remaining"] == units and s.saved["state"]["completed"] == 3 - units
        assert s.saved["state"]["best"] == 30
        if units > 1:
            assert (proposal["based_on_generation"], proposal["structure_units"]) == (generation, units - 1)
            assert "remaining_at_entry" in {rule["key"] for rule in proposal["protection_policy"]["rules"]}
            assert s.decide() is None  # same generation after dispatch
    assert proposal["phase"] == "exit" and [leg["side"] for leg in proposal["legs"]] == ["SELL", "BUY"]
    s.book["option_runs"][0]["status"] = "exited"
    assert s.decide() is None  # paper quantities still open
    s.pnl["legs"] = []
    assert s.decide() is None
    assert s.saved["state"]["completed"] == 3
    s.ctx.run_id = s.pnl["strategy_run_id"] = "next-worker"
    for minute, level in [(1, 101), (1, 99), (3, 99), (4, 101)]:
        s.ctx.params["enter_above"] = level
        assert s.decide(minute) is None
    s.ctx.params["enter_above"] = 99
    assert s.decide(5)["structure_units"] == 3
    assert s.saved["state"]["count"] == 2


def test_time_exit_wins_over_profit_or_roll_and_partial_exit_freezes_manager(scale_session):
    s = scale_session
    s.confirm(s.decide(), 3, 1)
    s.pnl["legs"][0]["average_price"] -= 1
    s.ctx.params["roll_to_expiry"] = "2099-01-01"
    assert s.decide(300) is None
    s.book["option_runs"][0]["status"] = "partial_exit"
    assert s.decide() is None


def test_paper_roll_estimate_matches_platform_fallback_cost_and_margin():
    from decimal import Decimal

    from backend.paper_runtime.charges import PaperChargesCalculator
    from backend.paper_runtime.margin_engine import PaperMarginEngine
    from examples.hosted_platform.options_scale_out import _estimate

    legs = [dict(symbol="old", quantity=20, price=5, side="SELL"),
            dict(symbol="next", quantity=20, price=6, side="SELL")]
    estimate = _estimate(legs[:1], legs[1:])
    margins = [PaperMarginEngine().required_margin(
        side="SELL", product="NRML", quantity=20, reference_price=Decimal(row["price"]), instrument_type="CE"
    ) for row in legs]
    costs = [PaperChargesCalculator().estimate(price=Decimal(row["price"]), quantity=20, instrument_type="CE")
             for row in legs]
    assert estimate == dict(credit_inr=20, estimated_margin_change_inr=float(margins[1] - margins[0]),
                            estimated_acquire_margin_inr=float(margins[1]), estimated_cost_inr=float(sum(costs)))


def test_scale_out_roll_replaces_both_contracts_at_observed_generation(scale_session):
    from backend.options.market.service import OptionsMarketService
    from backend.options.strategy.ready_made import ReadyMadeRequest, build_ready_made
    from tests.support.ready_made_chain import ReadyMadeChain

    s = scale_session
    entry = s.decide()
    s.confirm(entry, 3, 1)
    replacement = ReadyMadeChain()
    replacement.expiry = (date.fromisoformat(entry["expiry"]) + timedelta(days=7)).isoformat()
    for row in replacement.rows:
        for kind in ("ce", "pe"):
            packet = row[kind]
            contract = replacement.symbols.pop(packet["tsym"])
            packet["tsym"] += "NEXT"
            packet["token"] += 100
            replacement.symbols[packet["tsym"]] = (packet["token"], *contract[1:])
    original = s.ctx.client.options.preview_strategy

    def preview(data):
        if data["expiry"] != replacement.expiry:
            return original(data)
        return build_ready_made(OptionsMarketService(replacement), ReadyMadeRequest.model_validate(data),
                                now=replacement.now)

    s.ctx.client.options.preview_strategy = preview
    s.ctx.params["roll_to_expiry"] = replacement.expiry
    roll = s.decide()
    assert roll["phase"] == "adjust" and roll["based_on_generation"] == 1
    assert roll["expiry"] == replacement.expiry and roll["structure_units"] == 3
    assert [(leg["side"], leg["selection"]) for leg in roll["legs"]] == [
        (leg["side"], leg["selection"]) for leg in entry["legs"]
    ]
    assert s.decide() is None  # the old expiry still holds


def test_scale_out_uses_held_contract_marks_for_resize_and_roll(scale_session):
    s = scale_session
    s.confirm(s.decide(), 3, 1)
    s.totals["unrealized_pnl"] = 100
    assert s.decide() is None  # fresh marks are still at entry
    assert s.saved["state"]["best"] == 0
    s.ctx.params["roll_to_expiry"] = "2099-01-01"
    s.pnl["legs"][1]["average_price"] -= 1  # short has lost INR 30
    assert s.decide() is None
    assert s.saved["state"]["generation"] == 1


def test_scale_out_requires_priced_fills_and_finite_marks(scale_session):
    s = scale_session
    s.confirm(s.decide(), 3, 1)
    s.totals["realized_pnl"] = 100
    row = s.pnl["legs"][0]
    price = row.pop("average_price")
    assert s.decide() is None
    row["average_price"] = price
    preview = s.ctx.client.options.preview_strategy

    def missing_price(request):
        result = preview(request)
        result["legs"][1]["price"] = float("nan")
        return result

    s.ctx.client.options.preview_strategy = missing_price
    with pytest.raises(ValueError, match="fresh positive price"):
        s.decide()
    assert s.saved["state"]["generation"] == 1


def test_scale_out_never_binds_a_second_structure_to_one_worker(scale_session):
    s = scale_session
    s.confirm(s.decide(), 3, 1)
    # A server stop completes before Python ever observes the open structure.
    s.book["option_runs"][0]["status"] = "exited"
    s.pnl["legs"] = []
    assert s.decide() is None
    assert s.saved["state"]["completed"] == 3
    s.ctx.params["enter_above"] = 101
    assert s.decide(3) is None
    s.ctx.params["enter_above"] = 99
    assert s.decide(4) is None
    assert s.saved["state"]["count"] == 1
