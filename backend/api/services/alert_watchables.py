"""What the alert form can offer besides single instruments.

Open positions, running option strategies with their exits, and option chains.
Read-only: these are the platform's own records.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

from sqlalchemy import text

from backend.workflows.watch import LEG_EXCHANGES, spot_key
from backend.workflows.watch_sources import CLOSED_RUN, OptionChains, PositionBook, distance, exit_rules, _float, _json

_BOOKS = (("live", "account_positions", "account_id"), ("paper", "paper_positions", "account_scope"))


def list_positions(session_factory: Callable[[], Any]) -> List[Dict[str, Any]]:
    """Option strategies first, then single positions, live before paper."""
    book = PositionBook(session_factory)
    items: List[Dict[str, Any]] = []
    with session_factory() as session:
        runs = session.execute(text(
            "SELECT strategy_run_id, protection, metadata, legs, status FROM option_run_states ORDER BY updated_at DESC"
        )).all()
        rows = [
            (name, *row) for name, table, account in _BOOKS
            for row in session.execute(text(
                f"SELECT {account}, exchange, tradingsymbol, product, net_quantity, average_price "  # noqa: S608 - fixed names
                f"FROM {table} WHERE net_quantity <> 0 ORDER BY tradingsymbol"
            )).all()
        ]
    for run_id, protection, metadata, legs, status in runs:
        if status not in CLOSED_RUN:
            items.append(_run(run_id, _json(protection, {}), _json(metadata, {}), _json(legs, [])))
    for name, account, exchange, symbol, product, quantity, average in rows:
        if exchange not in LEG_EXCHANGES:
            continue
        spec = {"kind": "position", "book": name, "account": account, "instrument": f"{exchange}:{symbol}",
                "product": product}
        exits = {}
        for measure in ("stop", "target"):
            held = book.position({**spec, "measure": measure})
            exits[measure] = held["level"] if held else None
        items.append({
            "watch": spec, "label": symbol, "book": name, "quantity": int(quantity),
            "average": _float(average), "stop": exits["stop"], "target": exits["target"], "rules": [],
        })
    return sorted(items, key=lambda item: (item["book"] != "live", item["watch"]["kind"] != "run"))


def _run(run_id: str, protection: dict, metadata: dict, legs: list) -> Dict[str, Any]:
    metrics = _json(metadata.get("protection_metrics"), {})
    shape = str(protection.get("structure_id") or "option strategy").replace("_", " ")
    rules = []
    for rule in exit_rules(protection):
        value = _float(metrics.get(rule["metric"]))
        rules.append({
            "key": rule["key"], "label": rule["label"], "unit": rule["unit"], "level": rule["threshold"],
            "distance": None if value is None else distance(value, rule["threshold"], rule["operator"]),
        })
    return {
        "watch": {"kind": "run", "run_id": run_id},
        "label": f"{protection.get('underlying') or ''} {shape}".strip(),
        "book": "live" if metadata.get("execution_environment") == "live" else "paper",
        "legs": [leg.get("tradingsymbol") for leg in legs if isinstance(leg, dict)],
        "pnl": _float(metrics.get("strategy_mtm")), "premium": _float(metrics.get("combined_premium")),
        "rules": rules,
    }


def option_chain(
    session_factory: Callable[[], Any], underlying: str,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> Dict[str, Any]:
    """Expiries and the strikes that have both a call and a put."""
    name = underlying.strip().upper()
    chains = OptionChains(session_factory, clock).chains(name)
    return {
        "underlying": name, "spot": spot_key(name),
        "expiries": [
            {"expiry": day.isoformat(), "strikes": [
                {"strike": strike, **pair} for strike, pair in sorted(chain.items()) if len(pair) == 2
            ]}
            for day, chain in sorted(chains.items())
        ],
    }
