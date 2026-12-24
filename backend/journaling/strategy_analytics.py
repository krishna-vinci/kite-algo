"""Performance metrics from finalized strategy trades."""

from collections import defaultdict

from backend.journaling.strategy_replay import ZERO, local_day


def _eligible(trades):
    return sorted(
        (trade for trade in trades if trade["status"] == "closed" and trade["pnl"]["net"] is not None),
        key=lambda trade: (trade["closed_at"], trade["id"]),
    )


def _breakdown(trades, key):
    results = {}
    for trade in trades:
        bucket = results.setdefault(key(trade), {"trades": 0, "wins": 0, "net": ZERO})
        net = trade["pnl"]["net"]
        bucket["trades"] += 1
        bucket["wins"] += int(net > 0)
        bucket["net"] += net
    return results


def _exit_reason(trade):
    return (trade["exit"] or {}).get("reason") or "unknown"


def _total(trades, field):
    return sum((trade["pnl"][field] for trade in trades), ZERO)


def _trade_ref(trade):
    return {"trade_id": trade["id"], "net": trade["pnl"]["net"]}


def performance_metrics(trades):
    closed = _eligible(trades)
    excluded = sum(
        trade.get("closed_at") is not None and trade["status"] != "open"
        and (trade["status"] != "closed" or trade["pnl"]["net"] is None)
        for trade in trades
    )
    wins, losses = [], []
    by_day = defaultdict(lambda: ZERO)
    per_trade, per_day = [], []
    peak = equity = drawdown = ZERO
    for trade in closed:
        net = trade["pnl"]["net"]
        if net > 0:
            wins.append(net)
        elif net < 0:
            losses.append(net)
        equity += net
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
        at = trade["closed_at"]
        by_day[local_day(at)] += net
        per_trade.append({**_trade_ref(trade), "at": at, "equity": equity})
    day_equity = ZERO
    for day, net in sorted(by_day.items()):
        day_equity += net
        per_day.append({"date": day, "net": net, "equity": day_equity})
    count = len(closed)
    slippage = [trade["slippage"] for trade in closed if trade["slippage"] is not None]
    return {
        "trades": count, "wins": len(wins), "win_rate": len(wins) / count if count else None,
        "gross": _total(closed, "gross"), "charges": _total(closed, "charges"), "net": equity,
        "expectancy": equity / count if count else None,
        "avg_win": sum(wins, ZERO) / len(wins) if wins else None,
        "avg_loss": sum(losses, ZERO) / len(losses) if losses else None,
        "profit_factor": sum(wins, ZERO) / abs(sum(losses, ZERO)) if losses else None,
        "max_drawdown": drawdown,
        # Both terms use the same closed-trade INR curve, starting at zero.
        "recovery_factor": equity / drawdown if drawdown else None,
        "excluded_trades": excluded,
        "avg_holding_seconds": sum(trade["holding_seconds"] for trade in closed) / count if count else None,
        "slippage": sum(slippage, ZERO) if slippage else None,
        "by_exit_reason": _breakdown(closed, _exit_reason),
        "best_trade": _trade_ref(max(closed, key=lambda trade: trade["pnl"]["net"])) if count else None,
        "worst_trade": _trade_ref(min(closed, key=lambda trade: trade["pnl"]["net"])) if count else None,
        "equity_curve": {"per_trade": per_trade, "per_day": per_day},
    }


def day_summary(trades):
    closed = _eligible(trades)
    wins = sum(trade["pnl"]["net"] > 0 for trade in closed)
    count = len(closed)
    net = _total(closed, "net")
    return {
        "trades": len(trades), "closed": count, "open": sum(trade["status"] == "open" for trade in trades),
        "wins": wins, "win_rate": wins / count if count else None, "expectancy": net / count if count else None,
        "gross": _total(closed, "gross"), "charges": _total(closed, "charges"), "net": net,
        "by_strategy": _breakdown(closed, lambda trade: trade["strategy_id"]),
        "by_exit_reason": _breakdown(closed, _exit_reason),
    }


def strategy_comparison(trades, group):
    groups = defaultdict(list)
    for trade in trades:
        key = {"template": trade["template_key"], "idea": trade.get("idea_id")}.get(group)
        groups[key or trade["strategy_id"]].append(trade)
    rows = []
    for key, group_trades in sorted(groups.items()):
        first = group_trades[0]
        name = first["strategy_name"]
        if group == "idea" and first.get("idea_id"):
            name = first["idea_name"]
        elif group == "template" and key == first["template_key"]:
            underlying, family = key.split(":", 1)
            name = f"{underlying} {family.replace('_', ' ')}"
        rows.append({
            "key": key, "name": name, "strategy_type": first["strategy_type"],
            "strategy_ids": sorted({trade["strategy_id"] for trade in group_trades}),
            "metrics": performance_metrics(group_trades),
        })
    return {"rows": rows, "account_total": performance_metrics(trades)}
