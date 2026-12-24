"""Compare one downloaded strategy decision with your own local research run.

Needs the separately installed SDK (kite-algo-worker; pyarrow for Parquet bars).
Reads local files and prints JSON. No network, credentials, broker or orders.

    python compare_portfolio.py decision.json --bars bars.csv --mapping mapping.json --result result.json

Prepare your research run like this:
  * --bars/--mapping: exactly the bars you passed to backtest(), loaded by load_data().
    Set the mapping's "adjustment" to the report's price_basis only if it is true of your bars.
  * backtest(..., metadata={"strategy_version": <strategy_version in decision.json>}),
    only if you ran that version's logic. Save the result with json.dump.
  * Optional: inside targets(), rewrite inputs["state"]["ranking"] = [symbols, best first]
    and inputs["state"]["allocation"] = {symbol: fraction of 1} every session.

The strategy's report supplies metrics data_cutoff (YYYY-MM-DD, last daily bar used),
price_basis, universe_digest (see universe_digest below), and per-symbol columns close,
rank, target_weight, target_quantity, side, filled_quantity, fill_price, fee.
Anything not recorded is "unknown"; nothing is inferred.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from kite_algo_worker.research import load_data
from kite_algo_worker.research.runner import backtest

NUMBERS = ("close", "rank", "target_weight", "target_quantity", "filled_quantity", "fill_price", "fee")
NO_FILL = (None, 0, None)
MAX_ROWS = 500
LIMITATIONS = [
    "Strategy version and price basis are matching declarations, not proof of identical code or data.",
    "The report is strategy-written commentary, not verified holdings, fills or fees.",
    "Closes and ranking are compared only for symbols the report lists.",
    "Daily bars only; research fills are simulated on the next session.",
    "Universe means every symbol with a supplied bar on or before the cutoff.",
]


def _symbol(name):
    return name[4:] if name.startswith("NSE:") else name


def universe_digest(symbols):
    """SHA-256 of the sorted, unique symbols (without "NSE:") joined by newlines."""
    return hashlib.sha256("\n".join(sorted({_symbol(s) for s in symbols})).encode()).hexdigest()


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check(export):
    if not isinstance(export, dict) or export.get("format") != "portfolio-decision/1":
        raise ValueError("Not a portfolio-decision/1 download")
    rows = export.get("rows")
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError(f"rows must be a list of at most {MAX_ROWS}")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
            raise ValueError("Every row needs a symbol")
        if any(row.get(name) is not None and not _is_number(row[name]) for name in NUMBERS):
            raise ValueError("Row figures must be numbers")


def _column(rows, name):
    """{symbol: (value,)}; None when unrecorded or when rows contradict each other."""
    found = {}
    for row in rows:
        if row.get(name) is None:
            continue
        if found.setdefault(_symbol(row["symbol"]), (row[name],)) != (row[name],):
            return None
    return found or None


def _reported_fills(rows):
    found = {}
    for row in rows:
        quantity = row.get("filled_quantity")
        if quantity is None:
            continue
        value = NO_FILL if quantity == 0 else (row.get("side"), quantity, row.get("fill_price"))
        if quantity != 0 and None in value:
            return None
        if found.setdefault(_symbol(row["symbol"]), value) != value:
            return None
    return found or None


def _reported(export):
    rows, digest = export["rows"], export.get("universe_digest")
    weights = _column(rows, "target_weight")
    if weights and not all(0 <= value <= 1 for (value,) in weights.values()):
        weights = None  # percentages or negative weights are not the documented unit
    return dict(
        universe={"all": (digest,)} if digest else None,
        closes=_column(rows, "close"), ranking=_column(rows, "rank"), allocation=weights,
        rounding=_column(rows, "target_quantity"), fills=_reported_fills(rows), fees=_column(rows, "fee"),
    )


def _researched(result, bars, cutoff):
    """Stage values from the SDK result, or None when it has no session at the cutoff."""
    timeline = result["timeline"]
    index = next((i for i, record in enumerate(timeline) if record["session"] == cutoff), None)
    if index is None:
        return None
    record = timeline[index]
    known = [bar for bar in bars if bar["session"] <= cutoff]
    # The SDK's own rolling digest ties these bars to the result, without running your strategy.
    if (not any(bar["session"] == cutoff for bar in known)
            or backtest(known, lambda _: None, start=cutoff)["timeline"][0]["data_digest"] != record["data_digest"]):
        raise ValueError("--bars are not the bars this result used up to the cutoff")

    state = record.get("state") or {}
    ranking, allocation = state.get("ranking"), state.get("allocation")
    orders = None
    if index + 1 < len(timeline):
        orders = [o for o in timeline[index + 1]["orders"] if o["decided_on"] == cutoff and o["filled"] > 0]
    # Unlisted symbols keep their quantity, so the decision is holdings overlaid with targets.
    quantities = {**record["holdings"], **(record["targets"] or {})}
    return dict(
        universe={"all": (universe_digest(bar["symbol"] for bar in known),)},
        closes={_symbol(bar["symbol"]): (bar["close"],) for bar in known if bar["session"] == cutoff},
        ranking={_symbol(s): (i,) for i, s in enumerate(ranking, 1)} if isinstance(ranking, list) else None,
        allocation={_symbol(s): (w,) for s, w in allocation.items()} if isinstance(allocation, dict) else None,
        rounding={_symbol(s): (q,) for s, q in quantities.items()},
        fills=None if orders is None else {
            _symbol(o["symbol"]): (o["side"].upper(), o["filled"], o["price"]) for o in orders},
        fees=None if orders is None or result["gross_only"] else {
            _symbol(o["symbol"]): (o["fee"],) for o in orders},
    )


def _equal(left, right, tolerance):
    return all(abs(a - b) <= tolerance if _is_number(a) and _is_number(b) else a == b
               for a, b in zip(left, right))


#: stage: (value when a symbol is absent, absolute tolerance, report must list every non-absent symbol)
STAGES = {
    "universe": ((None,), 0, False),
    "closes": ((None,), 0.005, False),
    "ranking": ((None,), 0, False),
    "allocation": ((0,), 0.0001, True),
    "rounding": ((0,), 0, True),
    "fills": (NO_FILL, 0.005, True),
    "fees": ((0,), 0.005, True),
}


def _stage(name, reported, researched):
    absent, tolerance, complete = STAGES[name]
    if reported is None or researched is None:
        reason = "not recorded in the report" if reported is None else "not available from research"
        return dict(stage=name, status="unknown", reason=reason)
    differences = [
        dict(symbol=symbol, report=value, research=researched.get(symbol, absent))
        for symbol, value in sorted(reported.items())
        if not _equal(value, researched.get(symbol, absent), tolerance)
    ]
    if differences:
        return dict(stage=name, status="differs", compared=len(reported), differences=differences[:5])
    unlisted = sorted(s for s, value in researched.items()
                      if s not in reported and not _equal(value, absent, tolerance)) if complete else []
    if unlisted:
        return dict(stage=name, status="unknown", reason="the report does not list every research entry",
                    unlisted=unlisted[:5])
    return dict(stage=name, status="match", compared=len(reported))


def _declared(left, right):
    if not all(isinstance(v, str) and v.strip() for v in (left, right)):
        return "unknown"
    return "match" if left.strip() == right.strip() else "differs"


def compare(export, result, bars, coverage):
    """``bars`` and ``coverage`` are what ``load_data`` returned."""
    _check(export)
    cutoff = export.get("cutoff")
    researched = _researched(result, bars, cutoff) if cutoff else None
    preconditions = dict(
        strategy_version=_declared(export.get("strategy_version"),
                                   result["reproducibility"]["metadata"].get("strategy_version")),
        cutoff="unknown" if not cutoff else "differs" if researched is None else "match",
        price_basis=_declared(export.get("price_basis"), coverage["identity"]["descriptor"].get("adjustment")),
    )
    out = dict(preconditions=preconditions, stages=[], first_divergence="unknown",
               first_observed_difference=None, limitations=LIMITATIONS)
    if "differs" in preconditions.values():
        out["first_divergence"] = "not_comparable"
        return out
    reported = _reported(export)
    out["stages"] = [_stage(name, reported[name], (researched or {}).get(name)) for name in STAGES]
    out["first_observed_difference"] = next(
        (s["stage"] for s in out["stages"] if s["status"] == "differs"), None)
    if set(preconditions.values()) == {"match"}:
        # An unknown stage ahead of a difference could be its cause, so it wins.
        out["first_divergence"] = next(
            (s["stage"] if s["status"] == "differs" else "unknown"
             for s in out["stages"] if s["status"] != "match"), "none")
    return out


def _reject(constant):
    raise ValueError(f"Non-finite number in JSON: {constant}")


def _file(path, limit):
    file = Path(path)
    if not file.is_file() or file.stat().st_size > limit:
        raise ValueError(f"{file.name} must be a file of at most {limit // 1_000_000} MB")
    return file


def _json_file(path, limit):
    return json.loads(_file(path, limit).read_text(encoding="utf-8"), parse_constant=_reject)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("decision", help="JSON downloaded from the strategy report")
    parser.add_argument("--bars", required=True, help="CSV or Parquet bars given to backtest()")
    parser.add_argument("--mapping", help="JSON descriptor given to load_data()")
    parser.add_argument("--result", required=True, help="JSON saved from backtest()")
    args = parser.parse_args(argv)
    try:
        export = _json_file(args.decision, 1_000_000)
        mapping = _json_file(args.mapping, 1_000_000) if args.mapping else None
        bars, coverage = load_data(_file(args.bars, 200_000_000), mapping=mapping)
        output = compare(export, _json_file(args.result, 100_000_000), bars, coverage)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError) as exc:
        parser.error(f"Cannot compare: {exc}")
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
