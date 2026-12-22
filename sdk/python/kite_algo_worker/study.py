"""Bridge an authored daily targets callback to local data. Validation is static."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from . import __version__
from .research.data import load_data


def _symbols(source):
    for assignment in ast.parse(source).body:
        if isinstance(assignment, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SYMBOLS" for t in assignment.targets):
            symbols = ast.literal_eval(assignment.value)
            if (isinstance(symbols, (list, tuple)) and symbols and
                    all(isinstance(s, str) and s for s in symbols) and len(set(symbols)) == len(symbols)):
                return symbols
            raise ValueError("Use a literal SYMBOLS tuple of unique instrument names.")
    raise ValueError("Daily studies need SYMBOLS and targets(inputs). Option fills are unsupported.")


def _load(source, path, *, mapping, start, end):
    symbols = _symbols(source)
    # The NSE archive stores exchange-local names. Other inputs retain their exact identities.
    archive = not callable(path) and (Path(path).is_dir() or Path(path).parts[-2:] == ("raw", "cash_prices.parquet"))
    names = {s.removeprefix("NSE:") if archive else s: s for s in symbols}
    if len(names) != len(symbols):
        raise ValueError("Ambiguous symbols after NSE normalization")
    rows, coverage = load_data(path, symbols=list(names), mapping=mapping, start=start, end=end)
    for row in rows:
        row["symbol"] = names[row["symbol"]]
    return rows, coverage


def inspect_data(source, path, *, mapping=None, start=None, end=None):
    return _load(source, path, mapping=mapping, start=start, end=end)[1]


def run_study(source_path, path, *, params=None, capital=100000, mapping=None, start=None, end=None,
              fees=None, slippage_bps=0):
    """Execute trusted Python in this process, on the research machine only."""
    from .research.runner import backtest

    filename = Path(source_path)
    raw = filename.read_bytes()
    source = raw.decode("utf-8")
    rows, coverage = _load(source, path, mapping=mapping, start=start, end=end)
    if coverage["missing_symbols"] or coverage["symbol_changes"] or coverage["price_jumps"]:
        raise ValueError("Unresolved missing symbols, identity changes or price jumps. Run validate --data first.")
    count = len(_symbols(source))
    if len(rows) != count * len({row["session"] for row in rows}):
        raise ValueError("Missing bars within the selected universe. Supply complete daily sessions.")
    namespace = {"__name__": "kite_research", "__file__": str(filename)}
    exec(compile(source, str(filename), "exec", dont_inherit=True), namespace)
    callback = namespace.get("targets")
    if not callable(callback):
        raise ValueError("Define targets(inputs) returning whole units by symbol or None to hold.")
    cadence = namespace.get("RESEARCH_CADENCE", "daily")
    if cadence not in ("daily", "monthly"):
        raise ValueError("Only daily and monthly decision clocks are supported.")
    previous = None

    def decide(inputs):
        nonlocal previous
        month = inputs["snapshot"]["input"]["session"][:7]
        if cadence == "monthly" and month == previous:
            return None
        previous = month
        return callback(inputs)

    result = backtest(rows, decide, params=params, capital=capital, fees=fees, slippage_bps=slippage_bps,
                      metadata={"sdk_version": __version__, "cadence": cadence, "digests": coverage["digests"]})
    result["reproducibility"]["targets_digest"] = hashlib.sha256(raw).hexdigest()
    result["limitations"].extend(coverage["warnings"])
    if cadence == "monthly":
        result["limitations"].append("First observed close each month. Hosted schedules use the exchange clock.")
    result["trial_count"] = 1
    result["coverage"] = coverage
    return result
