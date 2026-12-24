"""Read-only helpers for the other datasets in the Quant ML India layout.

Daily cash bars are read with ``load_data(root)``. ``root`` here is that same directory.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from .data import EmptyDataError, _bound, _pyarrow, _session

_OPTIONS = Path("raw/options")
_CATALOG = _OPTIONS / "manifest" / "options_contract_catalog.parquet"


def load_benchmark(root, *, start=None, end=None):
    """Return ``[{"session", "close"}]`` from derived/index_levels.parquet."""
    start, end = _bound(start, "start"), _bound(end, "end")
    table = _read(Path(root) / "derived" / "index_levels.parquet", ["date", "index_close"])
    rows = {}
    for record in table:
        day = _session(record["date"], {"session": "date"})
        close = record["index_close"]
        if (start and day < start) or (end and day > end) or close is None or not close > 0:
            continue
        if rows.get(day, close) != close:
            raise ValueError(f"Conflicting benchmark levels on {day}")
        rows[day] = float(close)
    if not rows:
        raise EmptyDataError("No benchmark levels for the requested dates")
    return [{"session": day, "close": rows[day]} for day in sorted(rows)]


def futures_path(root):
    """Return the continuous futures file, or fail explicitly when it has no rows."""
    path = Path(root) / "raw" / "index_futures_continuous.parquet"
    if not path.is_file() or not _pyarrow().parquet.read_metadata(path).num_rows:
        raise EmptyDataError("Futures data is empty: the futures study cannot run")
    return path


def options_partition(root, *, stock_code, expiry, right, strike, interval, exchange_code=None):
    """Resolve one contract from the catalog, then locate its expiry/interval partition.

    ``right`` must use the catalog's spelling (case-insensitive). No bars are read.
    """
    root = Path(root)
    expiry = _bound(expiry, "expiry")
    if expiry is None:
        raise ValueError("expiry is required")
    interval = str(interval).strip().lower()
    if not interval.isalnum():
        raise ValueError("Invalid interval")
    matches = {}
    for record in _read(root / _CATALOG):
        if (
            str(record["stock_code"]).upper() == stock_code.upper()
            and _label(record["expiry_date"]) == expiry
            and str(record["right"]).lower() == right.lower()
            and float(record["strike_price"]) == float(strike)
            and str(record["interval"]).lower() == interval
            and (exchange_code is None or str(record["exchange_code"]).upper() == exchange_code.upper())
        ):
            matches[str(record["exchange_code"]).upper()] = record
    if not matches:
        raise EmptyDataError("Contract not found in the options catalog")
    if len(matches) > 1:
        raise ValueError(f"Ambiguous contract; pass exchange_code from {sorted(matches)}")
    exchange, record = next(iter(matches.items()))
    folder = root / _OPTIONS / "expiries" / expiry
    path = folder / "ints" / interval / "bars.parquet"
    if not path.is_file():
        path = folder / f"bars_{interval}.parquet"
    if not path.is_file():
        raise EmptyDataError(f"No {interval} partition for expiry {expiry}")
    return {
        "contract_id": record.get("contract_id"),
        "stock_code": stock_code.upper(),
        "exchange_code": exchange,
        "expiry": expiry,
        "right": str(record["right"]).lower(),
        "strike": float(strike),
        "interval": interval,
        "path": path,
        "warnings": ["OHLCV/OI only, no bid/ask: not suitable for execution-sensitive conclusions"],
    }


def _label(value):
    if isinstance(value, datetime) and value.utcoffset() is not None:
        raise ValueError("Catalog expiry dates must be naive date labels")
    return value.isoformat()[:10] if isinstance(value, date) else str(value)[:10]


def _read(path, columns=None):
    if not path.is_file():
        raise EmptyDataError(f"Missing dataset: {path.name}")
    return _pyarrow().parquet.read_table(path, columns=columns).to_pylist()
