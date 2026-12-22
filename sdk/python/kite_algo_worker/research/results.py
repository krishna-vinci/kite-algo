"""Metrics, comparison and first-divergence diagnosis for backtest results."""
from __future__ import annotations

import math


def summarize(timeline, initial_equity, gross_only):
    peak, max_drawdown, underwater, longest = initial_equity, 0.0, 0, 0
    fees = slippage = traded = 0.0
    skipped = {}
    for record in timeline:
        equity = record["equity"]
        if equity >= peak:
            peak, underwater = equity, 0
        else:
            underwater += 1
            longest = max(longest, underwater)
            max_drawdown = max(max_drawdown, 1 - equity / peak)
        for order in record["orders"]:
            fees += order["fee"]
            slippage += order["slippage"]
            traded += order["filled"] * (order["price"] or 0)
            if order["filled"] < order["requested"]:
                skipped[order["symbol"]] = skipped.get(order["symbol"], 0) + 1
    count = len(timeline)
    final = timeline[-1]["equity"]
    average = sum(r["equity"] for r in timeline) / count
    cash = sum(r["cash"] / r["equity"] if r["equity"] else 0 for r in timeline) / count
    return dict(
        initial_equity=initial_equity, final_equity=final,
        # Gross adds fees back on the same fills; slippage stays in the fill price.
        gross_return=(final + fees) / initial_equity - 1,
        net_return=None if gross_only else final / initial_equity - 1,
        max_drawdown=max_drawdown, longest_drawdown_sessions=longest, unrecovered_sessions=underwater,
        average_exposure=1 - cash, cash_drag=cash,
        turnover=traded / average if average else 0.0,
        costs=dict(fees=None if gross_only else fees, slippage=slippage),
        skipped=skipped,
    )


def compare(results, *, require_net=False):
    """Tabulate named results that share sessions and starting equity."""
    if not results:
        raise ValueError("Nothing to compare")
    first = next(iter(results.values()))
    table = []
    for name, result in results.items():
        if (result["sessions"] != first["sessions"]
                or result["metrics"]["initial_equity"] != first["metrics"]["initial_equity"]):
            raise ValueError("Compared results need identical sessions and starting equity")
        if require_net and result["gross_only"]:
            raise ValueError(f"{name} has no fee schedule; an after-cost comparison is unavailable")
        metrics = result["metrics"]
        table.append(dict(
            name=name, gross_return=metrics["gross_return"], net_return=metrics["net_return"],
            max_drawdown=metrics["max_drawdown"], turnover=metrics["turnover"],
            average_exposure=metrics["average_exposure"], gross_only=result["gross_only"],
            data_digest=result["reproducibility"]["data_digest"],
        ))
    return dict(rows=table, same_data=len({row["data_digest"] for row in table}) == 1)


def _same(left, right, tolerance):
    if isinstance(left, float) or isinstance(right, float):
        return (isinstance(left, (int, float)) and isinstance(right, (int, float))
                and math.isclose(left, right, rel_tol=tolerance, abs_tol=tolerance))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k], tolerance) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b, tolerance) for a, b in zip(left, right))
    return left == right


def _stages(record):
    orders = record["orders"]
    return (
        ("inputs", record["data_digest"]),
        ("fill", [[o[k] for k in ("symbol", "side", "requested", "filled", "price", "reason")] for o in orders]),
        ("cost", [[o["fee"], o["slippage"]] for o in orders]),
        ("holdings", record["holdings"]),
        ("cash", record["cash"]),
        ("state", record["state"]),
        ("target", record["targets"]),
        ("valuation", record["equity"]),
    )


def first_divergence(left, right, *, tolerance=1e-9):
    """Earliest difference, in causal order within a session, plus changed settings."""
    a, b = left["reproducibility"], right["reproducibility"]
    config = [k for k in a if k != "data_digest" and a[k] != b.get(k)]
    found = None
    for one, two in zip(left["timeline"], right["timeline"]):
        if one["session"] != two["session"]:
            found = dict(session=min(one["session"], two["session"]), stage="calendar",
                         left=one["session"], right=two["session"])
        else:
            for (stage, x), (_, y) in zip(_stages(one), _stages(two)):
                if not _same(x, y, tolerance):
                    found = dict(session=one["session"], stage=stage, left=x, right=y)
                    break
        if found:
            break
    if not found and len(left["timeline"]) != len(right["timeline"]):
        shorter, longer = sorted((left["timeline"], right["timeline"]), key=len)
        found = dict(session=longer[len(shorter)]["session"], stage="calendar",
                     left=len(left["timeline"]), right=len(right["timeline"]))
    return dict(config_differences=config, first_divergence=found)
