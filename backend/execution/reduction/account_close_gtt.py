"""Emergency-stop handling of Kite GTT triggers: cancel risk-adding ones, keep protective sells."""

from collections import defaultdict

from .metadata import SUPPORTED_EXCHANGES

PROTECTIVE_KEPT = "protective_sell_kept"
BUY_LEG = "buy_leg"
NO_HOLDING = "no_holding_to_protect"


def _group(exchange):
    return "EQ" if exchange in {"NSE", "BSE"} else exchange


def _symbol(gtt):
    condition = gtt.get("condition") or {}
    legs = [leg for leg in gtt.get("orders") or [] if isinstance(leg, dict)]
    exchange = condition.get("exchange") or next((leg.get("exchange") for leg in legs), None)
    symbol = condition.get("tradingsymbol") or next((leg.get("tradingsymbol") for leg in legs), None)
    return exchange, symbol


def covered_quantities(holdings, positions):
    """Quantity that stays in the account after the close: settled holdings and positions the close skips."""
    covered = defaultdict(int)
    for row in holdings:
        covered[_group(row.get("exchange")), row.get("tradingsymbol")] += (
            int(row.get("quantity") or 0) + int(row.get("t1_quantity") or 0))
    for row in positions.values():
        if row.quantity > 0 and row.exchange not in SUPPORTED_EXCHANGES:
            covered[_group(row.exchange), row.tradingsymbol] += row.quantity
    return covered


def classify(gtts, covered):
    """Return (cancel, keep) lists of {id, symbol, reason} for the active GTTs."""
    covered = defaultdict(int, covered)
    cancel, keep = [], []
    for gtt in sorted((row for row in gtts if row.get("status") == "active"), key=lambda row: str(row["id"])):
        exchange, symbol = _symbol(gtt)
        item = {"id": gtt["id"], "symbol": symbol}
        legs = [leg for leg in gtt.get("orders") or [] if isinstance(leg, dict)]
        key = (_group(exchange), symbol)
        if not legs or any(leg.get("transaction_type") != "SELL" for leg in legs):
            cancel.append({**item, "reason": BUY_LEG if legs else NO_HOLDING})
            continue
        demand = max(int(leg.get("quantity") or 0) for leg in legs)
        if 0 < demand <= covered[key]:
            covered[key] -= demand
            keep.append({**item, "reason": PROTECTIVE_KEPT})
        else:
            cancel.append({**item, "reason": NO_HOLDING})
    return cancel, keep
