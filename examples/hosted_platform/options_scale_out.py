"""Paper NSE/NFO market session. Use a dedicated fresh setup with data and trade.

Set enter_above (NIFTY points) and step_inr (positive gross INR per stage).
The first observation above the level enters three bull call spreads. Each
additional step of whole-trade gross profit closes one lot. Each worker can
own only one structure. Set max_entries (default 1 across the schedule's
checkpoint) to allow later workers to enter after confirmed closure, a new
crossing and cooldown_seconds (default 0). Expiry defaults to next_week. A later
roll_to_expiry date requests one whole roll before the first reduction if below
the first target. A rolled structure exits whole at the third target because
residual breakeven is unavailable across a contract change.

Only the Python worker initiates profit stages, rolls and re-entries. Server
rules cover the gross loss of one step, a one-step trailing giveback after the
first step of gross profit (peak per generation), and 15:10 IST or five minutes
before an earlier session close. No percentage triggers. The server owns time
exits even when a profit stage is due at the same instant.

These are gross rupee marks. residual_mtm compares open lots with each leg's
priced entry VWAP. A zero threshold moves their stop to entry. strategy_mtm
includes realized and open P&L across the run. A positive threshold asks the
server to start closing at that gross floor. Both exclude fees and slippage.
A cost allowance raises the requested floor and cannot guarantee the net fill.
Neither rule replaces the independent guard when prices or fills are missing.

Preview estimates use paper fallback rates (premium for buys, 1.25 times
premium for shorts, 0.05% charges on turnover). Positive cash is a credit.
Acquisition margin precedes release of the old expiry. No hedge offsets,
broker quotes or slippage are assumed. A refused or interrupted proposal
requires reconciliation. Only resume against the same worker book.
"""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite

from kite_algo_worker.cadence import IST, Trigger, _plain
from kite_algo_worker.decisions import checkpoint


def scale_out_policy(*, guard: dict, remaining_units: int, gross_floor_inr: float, cost_allowance_inr: float = 0):
    """Example for the adjust proposal's payload.protection_policy field."""
    if remaining_units not in (2, 1) or gross_floor_inr < 0 or cost_allowance_inr < 0:
        raise ValueError("Expected a two- or one-unit target and non-negative INR amounts")
    rules = [
        dict(guard),
        {"key": "remaining_at_entry", "role": "hard_stop", "metric": "residual_mtm",
         "operator": "lte", "threshold": 0},
    ]
    if remaining_units == 1:
        rules.append({"key": "run_floor", "role": "hard_stop", "metric": "strategy_mtm",
                      "operator": "lte", "threshold": gross_floor_inr + cost_allowance_inr})
    return {"rules": rules, "precedence": ["emergency_guard", "hard_stop"]}


def _policy(units, step, cutoff):
    guard = dict(key="loss", metric="strategy_mtm", role="emergency_guard", operator="lte", threshold=-step)
    policy = (scale_out_policy(guard=guard, remaining_units=units, gross_floor_inr=step)
              if units < 3 else {"rules": [guard]})
    policy["rules"].extend([
        dict(key="time_exit", metric="nse_minutes", role="hard_stop", operator="gte", threshold=cutoff),
        dict(key="trail", metric="strategy_mtm", role="trailing_stop", operator="lte",
             threshold=step, activate_at=step, trail_by=step),
    ])
    policy["naked"] = False
    policy["precedence"] = ["emergency_guard", "hard_stop", "trailing_stop"]
    return policy


def _confirmed_units(run, pnl):
    """Check the same two signed quantities against the paper fill projection."""
    legs = run["legs"]
    # A roll records completion of the old releases as well as the new entries.
    current_ids = {leg["leg_id"] for leg in legs}
    if (run["status"] != "entered" or run["pending_legs"] or run["failed_legs"]
            or run["structure_id"] != "bull_call_spread" or run["underlying"] != "NIFTY"
            or run["product"] != "NRML" or len(legs) != 2
            or len(current_ids) != 2 or not current_ids.issubset(run["completed_legs"])
            or {leg["transaction_type"] for leg in legs} != {"BUY", "SELL"}
            or len(pnl["legs"]) != 2 or pnl["is_stale"]):
        return None
    units = set()
    for leg in legs:
        lot, qty = leg["lot_size"], leg["quantity"]
        if (not lot or lot <= 0 or qty <= 0 or qty % lot or leg["expiry_key"] != run["expiry"]
                or leg["option_type"] != "CE" or leg["metadata"]["ratio"] != 1):
            return None
        signed = qty if leg["transaction_type"] == "BUY" else -qty
        if not any(not row["is_stale"] and row["net_quantity"] == signed and all(
            row[key] == leg[key] for key in ("exchange", "tradingsymbol", "product", "instrument_token")
        ) for row in pnl["legs"]):
            return None
        units.add(qty // lot)
    return units.pop() if len(units) == 1 else None


def _estimate(before, after):
    """Estimate an NFO roll, excluding hedge offsets and slippage."""
    def values(legs):
        return {leg["symbol"]: (leg["quantity"] * (1 if leg["side"] == "BUY" else -1),
                                Decimal(str(leg["price"]))) for leg in legs}

    old, new = values(before), values(after)
    cash = charges = margin = peak_add = Decimal(0)
    for symbol in old.keys() | new.keys():
        qty, price = new.get(symbol, (0, None))
        prior, old_price = old.get(symbol, (0, None))
        change = (qty - prior) * (price or old_price)
        cash -= change
        if change:
            # This example also runs standalone without imports from the server.
            premium = abs(change)
            exchange = premium * Decimal("0.0003553")
            sebi = premium * Decimal("0.000001")
            levy = premium * Decimal("0.0015" if change < 0 else "0.00003")
            gst = (20 + exchange + sebi) * Decimal("0.18")
            charges += 20 + sum(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                                for value in (exchange, sebi, levy, gst))
        delta = change if (qty or prior) > 0 else -change * Decimal("1.25")
        margin += delta
        peak_add += max(0, delta)
    return dict(credit_inr=float(cash), estimated_cost_inr=float(charges),
                estimated_margin_change_inr=float(margin), estimated_acquire_margin_inr=float(peak_add))


def _price(value):
    return type(value) in (int, float) and isfinite(value) and value > 0


def _preview(ctx, run, expiry, units):
    request = dict(structure="bull_call_spread", underlying="NIFTY", expiry=expiry, lots=units)
    if run:
        request["legs"] = [dict(option_type="CE", strike=leg["strike"], side=leg["transaction_type"],
                                expiry=expiry) for leg in run["legs"]]
    preview = ctx.client.options.preview_strategy(request)
    if (preview["payload"]["protection_policy"]["naked"] or len(preview["legs"]) != 2
            or (run and preview["expiry"] != expiry)):
        raise ValueError("A covered two-leg spread at the requested expiry is required")
    if not all(_price(leg.get("price")) for leg in preview["legs"]):
        raise ValueError("A fresh positive price is required for each leg")
    return preview


def _observe(ctx, *, step, exit_at):
    """Read outside the callback. Reject an observation if its checkpoint changes."""
    saved = checkpoint(ctx)
    state = dict(saved["state"])
    work = ctx.ready_book()
    if work is None or work["option_runs_coverage"]["coverage"] != "known":
        return None
    runs = work["option_runs"]
    if any(r["coverage"] != "known" or r["protective_exit_unresolved"] or r["pending_legs"]
           or r["failed_legs"] for r in runs):
        return None
    active = [r for r in runs if r["status"] != "exited"]
    if len(active) > 1:
        return None
    pnl = ctx.client.get_run_pnl(ctx.run_id)
    if pnl.get("strategy_run_id") != ctx.run_id or pnl.get("execution_mode") != "paper":
        return None
    totals = pnl["totals"]
    if not isfinite(totals["realized_pnl"]):
        return None
    evidence = dict(realized_pnl=totals["realized_pnl"], charges=totals["charges"], unrealized_pnl=None)
    run = active[0] if active else None
    now = datetime.now(IST)
    result = {"revision": saved["revision"], "state": state, "proposal": None, "pnl_inr": evidence}
    if run:
        units = _confirmed_units(run, pnl)
        if (not units or run["worker_run_id"] != ctx.run_id or state.get("worker") != ctx.run_id
                or state.get("active") not in (None, run["option_run_id"])
                or (units, run["structure_generation"]) != (state.get("expected"), state.get("generation"))
                or run["expiry"] != state.get("expiry")):
            print("Waiting for both fills and the expected generation.")
            return None
        if now >= exit_at:
            return result
        if not all(_price(row.get("average_price")) for row in pnl["legs"]):
            print("Waiting for priced entry fills.")
            return None
        current = _preview(ctx, run, run["expiry"], units)
        held = {(leg["tradingsymbol"], leg["transaction_type"], leg["quantity"]) for leg in run["legs"]}
        if {(leg["symbol"], leg["side"], leg["quantity"]) for leg in current["legs"]} != held:
            raise ValueError("Held contracts no longer match the preview")
        # Account marks can fall back to entry even on a reconciled book.
        marks = {leg["symbol"]: leg["price"] for leg in current["legs"]}
        evidence["unrealized_pnl"] = sum(
            (marks[row["tradingsymbol"]] - row["average_price"]) * row["net_quantity"]
            for row in pnl["legs"]
        )
        gross = totals["realized_pnl"] + evidence["unrealized_pnl"] - state["baseline"]
        if not isfinite(gross):
            return None
        print("Worker INR", evidence)
        state.update(active=run["option_run_id"], remaining=units, completed=3 - units,
                     best=max(state.get("best", gross), gross))
        if gross <= -step:
            return result
        roll = ctx.params.get("roll_to_expiry")
        if gross >= (3 if state.get("rolled") else 4 - units) * step:
            target = 0 if state.get("rolled") else units - 1
            expiry = run["expiry"]
        elif units == 3 and not state.get("rolled") and roll and roll > run["expiry"]:
            target, expiry = units, roll
        else:
            return result
        preview = _preview(ctx, run, expiry, target) if target else current
        new_symbols = {leg["symbol"] for leg in preview["legs"]}
        old_symbols = {leg["symbol"] for leg in current["legs"]}
        if expiry == run["expiry"] and new_symbols != old_symbols:
            raise ValueError("Resize requires the original contracts")
        if expiry == run["expiry"] and any(leg["price"] != marks[leg["symbol"]] for leg in preview["legs"]):
            print("Prices changed while sizing the reduction. Recheck on the next observation.")
            return None
        if expiry != run["expiry"] and new_symbols & old_symbols:
            raise ValueError("Roll requires new contracts for both legs")
        state.update(expected=target, generation=run["structure_generation"] + int(bool(target)),
                     expiry=expiry, rolled=expiry != run["expiry"])
    else:
        if work["positions"] or pnl["is_stale"] or pnl["legs"] or now >= exit_at:
            return None
        evidence["unrealized_pnl"] = 0
        if state.get("active") or state.get("expected"):
            # A stop can finish before the first observation after entry.
            closed = [r for r in runs if r["worker_run_id"] == state["worker"]]
            if len(closed) != 1 or state.get("active") not in (None, closed[0]["option_run_id"]):
                return None
            print("Worker INR", evidence)
            state.update(active=None, expected=0, remaining=0, completed=3,
                         closed_at=now.timestamp(), above=True)
            return result
        # Paper protection resolves by worker ID, including already exited runs.
        if state.get("worker") == ctx.run_id or any(r["worker_run_id"] == ctx.run_id for r in runs):
            return result
        if runs and not state.get("closed_at"):
            return None
        count = state.get("count", 0)
        if count >= ctx.positive_int("max_entries", default=1):
            return result
        preview = _preview(ctx, None, ctx.params.get("expiry", "next_week"), 3)
        above = preview["spot"] > ctx.positive_number("enter_above")
        crossed = above and not state.get("above")
        state["above"] = above
        if (not crossed or preview["expiry"] <= ctx.session.date
                or now.timestamp() - state.get("closed_at", 0) < ctx.params.get("cooldown_seconds", 0)):
            return result
        target, current = 3, {"legs": []}
        state.update(worker=ctx.run_id, count=count + 1, generation=1, expected=3,
                     expiry=preview["expiry"], baseline=totals["realized_pnl"], best=0, rolled=False,
                     closed_at=0, completed=0, remaining=0)

    payload = preview["payload"]
    if run:
        payload.update(option_run_id=run["option_run_id"], phase="adjust" if target else "exit")
    if target:
        payload["protection_policy"] = _policy(target, step, exit_at.hour * 60 + exit_at.minute)
    else:
        payload.pop("protection_policy")
        for leg in payload["legs"]:
            leg["side"], leg["role"] = ("SELL", "short") if leg["side"] == "BUY" else ("BUY", "hedge")
    if run and target:
        payload["based_on_generation"] = run["structure_generation"]
    after = preview["legs"] if target else []
    result["preview"] = dict(target=target, contracts=[
        (leg["symbol"], leg["side"], leg["quantity"]) for leg in after
    ], greeks=preview["net_greeks"] if target else {}, expiry_loss_inr=preview["max_loss_inr"] if target else 0,
        **_estimate(current["legs"], after))
    print("Paper preview", result["preview"])
    result["proposal"] = {"target_kind": "option_structure", "payload": payload}
    return result


def _decide(inputs):
    observed = inputs["snapshot"]["input"]
    if inputs["revision"] != observed["revision"]:
        raise RuntimeError("State changed during preview. Reconcile before resuming.")
    return {"next_state": dict(observed["state"]), "proposal": _plain(observed["proposal"])}


def main(ctx):
    if ctx.execution_mode != "paper" or ctx.session is None:
        raise ValueError("Use a paper market session")
    step = ctx.positive_number("step_inr")
    cooldown = ctx.params.get("cooldown_seconds", 0)
    if type(cooldown) is not int or cooldown < 0:
        raise ValueError("Use a nonnegative cooldown in seconds")
    exit_at = ctx.entry_deadline("NFO", exit_by="15:10", close_buffer_seconds=300)
    if not exit_at:
        return
    timer = ctx.cadence(Trigger(1, "session", "NFO", every=60))
    for decision in timer.run_clock(_decide, data_reader=lambda _: _observe(ctx, step=step, exit_at=exit_at)):
        proposal = decision.get("proposal_result") or {}
        if decision["status"] == "delivered":
            if proposal.get("status") != "validated" or datetime.now(IST) >= exit_at:
                print("No request:", proposal.get("refusal") or "time exit due")
                return 1
            if ctx.report_execution(ctx.request_decision_execution(decision), exit_at=exit_at):
                return 1
