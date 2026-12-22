"""Read daily bars in place from CSV, Parquet, a Python reader or a known layout.

A descriptor (``mapping``) is either ``{source_column: canonical}`` or::

    {"columns": {...}, "session": "date", "timezone": "Asia/Kolkata",
     "interval": "day", "adjustment": "...", "units": {...}}

``session: "date"`` states that naive midnight values are session date labels.
``timezone`` converts timezone-aware timestamps to exchange session dates.
Neither is ever guessed. Source files are never modified.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from datetime import date, datetime, time, timedelta
from pathlib import Path

CANONICAL = ("session", "symbol", "open", "close", "volume", "instrument_id", "interval")
REQUIRED = ("session", "symbol", "open", "close")
INDEX_SYMBOLS = ("NIFTY 50", "NIFTY 500", "NIFTY BANK")
_DESCRIPTOR_KEYS = {"columns", "session", "timezone", "interval", "adjustment", "units"}
_SUGGESTIONS = {
    "date": "session", "trade_date": "session", "timestamp": "session",
    "tradingsymbol": "symbol", "ticker": "symbol", "open": "open", "close": "close",
    "volume": "volume", "instrument_token": "instrument_id", "isin": "instrument_id",
}
_DAILY = {"day", "1d", "1day", "daily"}


class EmptyDataError(ValueError):
    """The requested study has no observations. This is not evidence of no trades."""


def load_data(path, *, symbols=None, start=None, end=None, mapping=None, sessions=None):
    """Return ``(rows, coverage)`` for daily bars, sorted by session and symbol.

    ``path`` is a layout root, a .csv/.parquet file, or a callable reader invoked as
    ``reader(symbols=..., start=..., end=...)`` that returns mappings.
    ``sessions`` is the verified exchange calendar (ISO dates) used to find gaps.
    Missing prices and sessions are never filled.
    """
    symbols = _symbols(symbols)
    start, end = _bound(start, "start"), _bound(end, "end")
    if start and end and start > end:
        raise ValueError("start is after end")
    calendar = None if sessions is None else sorted({_bound(s, "sessions") for s in sessions})
    warnings, partitions, source_digests = [], [], {}
    exclude, known = (), False

    if callable(path):
        kind, file = "reader", None
    else:
        file = Path(path)
        root = None
        if file.is_dir():
            root, file = file, file / "raw" / "cash_prices.parquet"
            if not file.is_file():
                raise ValueError(
                    "Unrecognized directory: expected raw/cash_prices.parquet. "
                    "Pass one .csv/.parquet file with a mapping, or a reader."
                )
        elif not file.is_file():
            raise FileNotFoundError(f"Data file not found: {file.name}")
        elif file.name == "cash_prices.parquet" and file.parent.name == "raw":
            root = file.parent.parent
        known = root is not None
        kind = "quant_ml_india" if known else file.suffix.lower().lstrip(".")
        if file.suffix.lower() not in (".csv", ".parquet"):
            raise ValueError("Only .csv and .parquet files are supported")
        partitions = [file.relative_to(root).as_posix() if known else file.name]
        source_digests[partitions[0]] = _file_digest(file)

    descriptor = _descriptor(mapping, known)
    if known:
        roster_file = root / "raw" / "universe.parquet"
        indexes = set(INDEX_SYMBOLS)
        if roster_file.is_file():
            indexes |= _roster_indexes(roster_file)
            source_digests["raw/universe.parquet"] = _file_digest(roster_file)
        if symbols is None:
            exclude = tuple(sorted(indexes))
        elif indexes.intersection(symbols):
            warnings.append("index rows explicitly requested; they are benchmarks, not companies")
        warnings.append(
            "survivorship-biased: the roster has no historical membership intervals"
        )

    if file is None:
        records = path(symbols=symbols, start=start, end=end)
        if hasattr(records, "to_dict"):
            records = records.to_dict("records")
        columns = None
    elif file.suffix.lower() == ".csv":
        with file.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            header = reader.fieldnames or []
            if not header:
                raise EmptyDataError(f"Empty data file: {file.name}")
            if len(set(header)) != len(header):
                raise ValueError("CSV has duplicate column names")
            columns = _columns(header, descriptor["columns"])
            records = list(reader)
    else:
        records, columns = _parquet(file, descriptor, symbols, exclude, start, end)

    wanted = None if symbols is None else set(symbols)
    seen, ids = {}, {}
    duplicates = invalid = 0
    for record in records:
        if columns is None:
            columns_here = _columns(list(record), descriptor["columns"])
        else:
            columns_here = columns
        value = {name: record.get(source) for name, source in columns_here.items()}
        symbol = value["symbol"]
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Every row needs a non-empty string symbol")
        if symbol in exclude or (wanted is not None and symbol not in wanted):
            continue
        day = _session(value["session"], descriptor)
        if (start and day < start) or (end and day > end):
            continue
        interval = value.get("interval")
        if interval not in (None, "") and str(interval).lower() not in _DAILY:
            raise ValueError(f"Daily bars only; found interval {interval!r}")
        opened, closed = _number(value["open"]), _number(value["close"])
        if opened is None or closed is None or opened <= 0 or closed <= 0:
            invalid += 1
            continue
        row = {"session": day, "symbol": symbol, "open": opened, "close": closed}
        if "volume" in value:
            volume = _number(value["volume"])
            row["volume"] = volume if volume is not None and volume >= 0 else None
        previous = seen.get((day, symbol))
        if previous is not None:
            if previous != row:
                raise ValueError(f"Conflicting duplicate bars for {symbol} on {day}")
            duplicates += 1
            continue
        seen[(day, symbol)] = row
        identity = value.get("instrument_id")
        if identity not in (None, "") and identity == identity:
            ids.setdefault(str(identity), set()).add(symbol)

    if not seen:
        raise EmptyDataError("No usable daily bars for the requested symbols and dates")
    rows = [seen[key] for key in sorted(seen)]
    first, last = rows[0]["session"], rows[-1]["session"]
    by_symbol = {}
    for row in rows:
        by_symbol.setdefault(row["symbol"], []).append(row)

    if duplicates:
        warnings.append(f"dropped {duplicates} identical duplicate rows")
    if invalid:
        warnings.append(f"dropped {invalid} rows with missing or non-positive open/close")
    if "adjustment" not in descriptor:
        warnings.append("price adjustment policy unknown; splits and bonuses are not verified")
    if not ids:
        warnings.append("no stable instrument identity; symbol changes cannot be verified")
    warnings.append("bars carry no publication time; known-at cutoffs are not verified")
    jumps = [
        {"symbol": symbol, "session": after["session"], "ratio": round(after["open"] / before["close"], 4)}
        for symbol, bars in sorted(by_symbol.items())
        for before, after in zip(bars, bars[1:])
        if not 0.6 < after["open"] / before["close"] < 1.8
    ]
    if jumps:
        warnings.append("large overnight price jumps: check for splits or other corporate actions")

    gaps, missing = None, sorted(set(symbols or ()) - set(by_symbol))
    unexpected = []
    if calendar is None:
        warnings.append("gap detection skipped: no verified exchange sessions supplied")
    else:
        low, high = start or first, end or last
        if not calendar or calendar[0] > low or calendar[-1] < high:
            warnings.append("supplied sessions do not cover the whole requested range")
        expected = [day for day in calendar if low <= day <= high]
        gaps = {}
        for symbol in sorted(set(by_symbol) | set(missing)):
            present = {row["session"] for row in by_symbol.get(symbol, ())}
            absent = [day for day in expected if day not in present]
            if absent:
                gaps[symbol] = absent
        unexpected = sorted({row["session"] for row in rows} - set(calendar))
        if unexpected:
            warnings.append("bars exist outside the supplied exchange sessions")
    if missing:
        warnings.append("some requested symbols have no bars")

    has_volume = any(row.get("volume") is not None for row in rows)
    coverage = {
        "identity": {
            "kind": kind, "interval": "day", "partitions": partitions, "descriptor": descriptor,
            "first_session": first, "last_session": last, "rows": len(rows),
            "symbols": sorted(by_symbol),
            "features": ["open", "close"] + (["volume"] if has_volume else []),
        },
        "gaps": gaps,
        "missing_symbols": missing,
        "unexpected_sessions": unexpected,
        "duplicates": duplicates,
        "symbol_changes": {key: sorted(names) for key, names in sorted(ids.items()) if len(names) > 1},
        "price_jumps": jumps,
        "warnings": warnings,
        "digests": {
            "source": source_digests,
            "mapping": _digest(descriptor),
            "data": _digest(rows),
        },
    }
    return rows, coverage


def point_in_time(records, *, session, known_at, key="instrument_id"):
    """Select the observations that were effective on ``session`` and known by ``known_at``.

    Records need ``effective_from`` (ISO date), optional exclusive ``effective_to``,
    and a timezone-aware ``known_at``. ``key`` is one field name or a tuple of them.
    A later observation with the same key and ``effective_from`` is a correction.
    """
    session = _bound(session, "session")
    if session is None:
        raise ValueError("session is required")
    cutoff = _aware(known_at, "known_at")
    keys = (key,) if isinstance(key, str) else tuple(key)
    versions = {}
    for record in records:
        published = _aware(record.get("known_at"), "record known_at")
        identity = tuple(record.get(name) for name in keys)
        if any(part in (None, "") for part in identity):
            raise ValueError(f"Records need a stable identity in {keys}")
        if published > cutoff:
            continue
        since = _bound(record.get("effective_from"), "effective_from")
        if since is None:
            raise ValueError("Records need effective_from")
        current = versions.get((identity, since))
        if current is None or published > current[0]:
            versions[(identity, since)] = (published, record)
        elif published == current[0] and dict(record) != dict(current[1]):
            raise ValueError(f"Conflicting observations for {identity} at the same known_at")
    selected = {}
    for (identity, since), (_, record) in sorted(versions.items(), key=lambda item: item[0][1]):
        until = _bound(record.get("effective_to") or None, "effective_to")
        if since <= session and (until is None or session < until):
            selected[identity] = dict(record)
    return [selected[identity] for identity in sorted(selected, key=repr)]


def _symbols(symbols):
    if symbols is None:
        return None
    if isinstance(symbols, str):
        raise ValueError("symbols must be a list of strings")
    symbols = list(symbols)
    if not symbols or not all(isinstance(s, str) and s for s in symbols):
        raise ValueError("symbols must be a non-empty list of non-empty strings")
    return symbols


def _bound(value, name):
    if value is None:
        return None
    if isinstance(value, str) and len(value) == 10:
        return date.fromisoformat(value).isoformat()
    raise ValueError(f"{name} must be an ISO date string (YYYY-MM-DD)")


def _aware(value, name):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware timestamp")
    return value


def _descriptor(mapping, known):
    mapping = dict(mapping or {})
    if mapping and all(isinstance(v, str) and v in CANONICAL for v in mapping.values()):
        mapping = {"columns": mapping}
    unknown = set(mapping) - _DESCRIPTOR_KEYS
    if unknown:
        raise ValueError(f"Unknown descriptor keys: {sorted(unknown)}")
    columns = dict(mapping.get("columns") or {})
    if known:
        mapping.setdefault("session", "date")
        mapping.setdefault("interval", "day")
        if "session" not in columns.values():
            columns.setdefault("date", "session")
        if "symbol" not in columns.values():
            columns.setdefault("tradingsymbol", "symbol")
    if set(columns.values()) - set(CANONICAL) or len(set(columns.values())) != len(columns):
        raise ValueError(f"Columns must map one-to-one onto {CANONICAL}")
    if mapping.get("session", "date") != "date":
        raise ValueError('Descriptor session must be "date"')
    if str(mapping.get("interval", "day")).lower() not in _DAILY:
        raise ValueError("Daily data only")
    mapping["columns"] = columns
    return mapping


def _columns(header, mapped):
    """Return ``{canonical: source}`` for one source schema."""
    absent = sorted(set(mapped) - set(header))
    if absent:
        raise ValueError(f"Mapped columns not in source: {absent}")
    columns = {canonical: source for source, canonical in mapped.items()}
    for name in header:
        if name in CANONICAL and name not in mapped:
            columns.setdefault(name, name)
    missing = [name for name in REQUIRED if name not in columns]
    if missing:
        suggested = {
            str(name): _SUGGESTIONS[str(name).lower()]
            for name in header
            if _SUGGESTIONS.get(str(name).lower()) in missing
        }
        raise ValueError(
            f"Missing columns {missing}; source has {list(header)}. Suggested mapping to review: {suggested}"
        )
    return columns


def _session(value, descriptor):
    if isinstance(value, str):
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(value, datetime) and value == value:  # NaT is unequal to itself
        if value.utcoffset() is not None:
            if "timezone" not in descriptor:
                raise ValueError("Timezone-aware timestamps need a descriptor timezone")
            from zoneinfo import ZoneInfo

            return value.astimezone(ZoneInfo(descriptor["timezone"])).date().isoformat()
        if descriptor.get("session") != "date" or value.time() != time(0):
            raise ValueError(
                'Ambiguous timestamp: only midnight date labels with descriptor session="date" are accepted'
            )
        return value.date().isoformat()
    if type(value) is date:
        return value.isoformat()
    raise ValueError(f"Invalid session value: {value!r}")


def _number(value):
    if value is None or value == "":
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _pyarrow():
    try:
        import pyarrow
        import pyarrow.dataset
        import pyarrow.parquet
    except ImportError as exc:
        raise ImportError("Parquet needs pyarrow: install kite-algo-worker[research] or pyarrow") from exc
    return pyarrow


def _parquet(file, descriptor, symbols, exclude, start, end):
    pa = _pyarrow()
    dataset = pa.dataset.dataset(str(file), format="parquet")
    header = list(dataset.schema.names)
    mapped = dict(descriptor["columns"])
    if "instrument_token" in header and "instrument_id" not in [*header, *mapped.values()]:
        if "instrument_token" not in mapped:
            mapped["instrument_token"] = descriptor["columns"]["instrument_token"] = "instrument_id"
    columns = _columns(header, mapped)
    field = pa.dataset.field
    filters = []
    if symbols is not None:
        filters.append(field(columns["symbol"]).isin(symbols))
    elif exclude:
        filters.append(~field(columns["symbol"]).isin(list(exclude)))
    # String dates are filtered after parsing, so a malformed value cannot vanish silently.
    kind = dataset.schema.field(columns["session"]).type
    zone = None
    if pa.types.is_timestamp(kind) and kind.tz:
        if "timezone" not in descriptor:
            raise ValueError("Timezone-aware timestamps need a descriptor timezone")
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(descriptor["timezone"])
    if pa.types.is_date(kind) or pa.types.is_timestamp(kind):
        for bound, after in ((start, False), (end, True)):
            if bound is None:
                continue
            day = date.fromisoformat(bound) + timedelta(days=int(after))
            if pa.types.is_timestamp(kind):
                day = datetime.combine(day, time(0), tzinfo=zone)
            column, limit = field(columns["session"]), pa.scalar(day, type=kind)
            filters.append(column < limit if after else column >= limit)
    expression = None
    for item in filters:
        expression = item if expression is None else expression & item
    table = dataset.to_table(columns=list(columns.values()), filter=expression)
    return table.to_pylist(), columns


def _roster_indexes(file):
    pa = _pyarrow()
    if not {"tradingsymbol", "is_index"} <= set(pa.parquet.read_schema(file).names):
        return set()
    table = pa.parquet.read_table(file, columns=["tradingsymbol", "is_index"])
    return {row["tradingsymbol"] for row in table.to_pylist() if row["is_index"]}


def _file_digest(file):
    digest = hashlib.sha256()
    with file.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()
