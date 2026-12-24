"""Local historical data adapter checks on small synthetic files."""
import json
from datetime import date, datetime, timezone

import pytest

from kite_algo_worker.research import EmptyDataError, load_data, point_in_time
from kite_algo_worker.research import quant_ml_india as quant

DAYS = ["2024-01-01", "2024-01-02", "2024-01-03"]
MAPPING = {"when": "session", "ticker": "symbol", "o": "open", "c": "close"}


def write_csv(tmp_path, *lines, header="when,ticker,o,c"):
    path = tmp_path / "bars.csv"
    path.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")
    return path


def test_mapped_csv_reports_coverage_without_filling(tmp_path):
    path = write_csv(tmp_path, "2024-01-03,M&M,11,12", "2024-01-01,M&M,10,11", "2024-01-01,M&M,10,11")
    rows, coverage = load_data(path, mapping=MAPPING, sessions=DAYS, symbols=["M&M", "gone"])
    assert rows == [
        {"session": DAYS[0], "symbol": "M&M", "open": 10.0, "close": 11.0},
        {"session": DAYS[2], "symbol": "M&M", "open": 11.0, "close": 12.0},
    ]
    assert coverage["gaps"] == {"M&M": [DAYS[1]], "gone": DAYS}
    assert coverage["missing_symbols"] == ["gone"]
    assert coverage["duplicates"] == 1
    json.dumps(coverage, allow_nan=False)
    again = load_data(path, mapping=MAPPING, sessions=DAYS, symbols=["M&M", "gone"])[1]
    assert again["digests"] == coverage["digests"]


def test_future_bar_and_invalid_price_are_excluded(tmp_path):
    path = write_csv(tmp_path, "2024-01-01,A,10,11", "2024-01-02,A,,11", "2024-01-03,A,99,99")
    rows, coverage = load_data(path, mapping=MAPPING, end=DAYS[1])
    assert [row["session"] for row in rows] == DAYS[:1]
    assert coverage["gaps"] is None
    assert any("missing or non-positive" in warning for warning in coverage["warnings"])


def test_explicit_errors(tmp_path):
    path = write_csv(tmp_path, "2024-01-01,A,10,11", "2024-01-01,A,10,12")
    with pytest.raises(ValueError, match="Conflicting"):
        load_data(path, mapping=MAPPING)
    with pytest.raises(ValueError, match="Suggested mapping"):
        load_data(write_csv(tmp_path, header="date,tradingsymbol,open,close"))
    with pytest.raises(EmptyDataError):
        load_data(write_csv(tmp_path), mapping=MAPPING)
    with pytest.raises(ValueError, match="list of strings"):
        load_data(path, symbols="A", mapping=MAPPING)


def test_reader_needs_explicit_time_semantics():
    stamp = datetime(2024, 1, 1, 18, 30, tzinfo=timezone.utc)

    def reader(**_):
        return [{"session": stamp, "symbol": "A", "open": 1, "close": 2, "volume": float("nan")}]

    with pytest.raises(ValueError, match="timezone"):
        load_data(reader)
    rows, _ = load_data(reader, mapping={"timezone": "Asia/Kolkata"})
    assert rows[0]["session"] == DAYS[1]
    assert rows[0]["volume"] is None
    stamp = datetime(2024, 1, 1)
    with pytest.raises(ValueError, match="Ambiguous"):
        load_data(reader)
    assert load_data(reader, mapping={"session": "date"})[0][0]["session"] == DAYS[0]


def test_split_and_rename_are_surfaced():
    records = [
        {"session": DAYS[0], "symbol": "OLD", "open": 100, "close": 100, "instrument_id": 1},
        {"session": DAYS[1], "symbol": "NEW", "open": 100, "close": 100, "instrument_id": 1},
        {"session": DAYS[2], "symbol": "NEW", "open": 50, "close": 51, "instrument_id": 1},
    ]
    coverage = load_data(lambda **_: records)[1]
    assert coverage["symbol_changes"] == {"1": ["NEW", "OLD"]}
    assert coverage["price_jumps"] == [{"symbol": "NEW", "session": DAYS[2], "ratio": 0.5}]


def test_point_in_time_ignores_later_knowledge():
    first = {"instrument_id": 1, "effective_from": DAYS[0], "known_at": "2024-01-01T10:00:00+05:30", "value": 1}
    revision = dict(first, known_at="2024-01-02T10:00:01+05:30", value=2)
    removal = dict(revision, known_at="2024-01-03T10:00:00+05:30", effective_to=DAYS[2])
    records = [removal, revision, first]

    def select(known_at, session=DAYS[2]):
        return point_in_time(records, session=session, known_at=known_at)

    assert select("2024-01-02T10:00:00+05:30") == [first]
    assert select("2024-01-02T10:00:01+05:30") == [revision]
    assert select("2024-01-03T10:00:00+05:30") == []
    with pytest.raises(ValueError, match="timezone-aware"):
        select("2024-01-02T10:00:00")


@pytest.fixture
def archive(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")

    def write(name, data):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table(data), path)
        return path

    stamps = [datetime(2024, 1, day) for day in (1, 2, 3)]
    write("raw/cash_prices.parquet", {
        "date": pa.array(stamps * 2, type=pa.timestamp("ns")),
        "tradingsymbol": ["A"] * 3 + ["NIFTY 500"] * 3,
        "open": [10.0, 11.0, 12.0] * 2,
        "close": [10.0, 11.0, 12.0] * 2,
        "volume": [1, 2, 3] * 2,
    })
    write("derived/index_levels.parquet", {"date": stamps, "index_close": [1.0, 2.0, 3.0]})
    write("raw/index_futures_continuous.parquet", {"date": pa.array([], type=pa.timestamp("ns"))})
    write("raw/options/manifest/options_contract_catalog.parquet", {
        "stock_code": ["NIFTY"], "exchange_code": ["NFO"], "expiry_date": [datetime(2024, 1, 25)],
        "right": ["call"], "strike_price": [21000.0], "contract_id": ["id"], "interval": ["1minute"],
    })
    write("raw/options/expiries/2024-01-25/ints/1minute/bars.parquet", {"close": [1.0]})
    return tmp_path


def test_known_layout_reads_slice_and_separates_index(archive):
    original = (archive / "raw/cash_prices.parquet").read_bytes()
    rows, coverage = load_data(archive, start=DAYS[1], end=DAYS[1])
    assert rows == [{"session": DAYS[1], "symbol": "A", "open": 11.0, "close": 11.0, "volume": 2.0}]
    assert any("survivorship" in warning for warning in coverage["warnings"])
    assert quant.load_benchmark(archive, start=DAYS[2]) == [{"session": DAYS[2], "close": 3.0}]
    assert (archive / "raw/cash_prices.parquet").read_bytes() == original


def test_parquet_date_type_and_tz_pushdown(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    base = {"symbol": ["A", "A"], "open": [1.0, 2.0], "close": [1.0, 2.0]}
    path = tmp_path / "bars.parquet"
    pq.write_table(pa.table(dict(base, session=[date(2024, 1, 1), date(2024, 1, 2)])), path)
    assert load_data(path, start=DAYS[1])[0][0]["open"] == 2.0
    stamps = pa.array(
        [datetime(2023, 12, 31, 18, 30), datetime(2024, 1, 1, 18, 30)], type=pa.timestamp("us", tz="UTC")
    )
    pq.write_table(pa.table(dict(base, session=stamps)), path)
    rows = load_data(path, start=DAYS[1], end=DAYS[1], mapping={"timezone": "Asia/Kolkata"})[0]
    assert [(row["session"], row["open"]) for row in rows] == [(DAYS[1], 2.0)]


def test_futures_and_option_partitions(archive):
    with pytest.raises(EmptyDataError):
        quant.futures_path(archive)
    contract = dict(stock_code="nifty", expiry="2024-01-25", right="CALL", strike=21000, interval="1minute")
    found = quant.options_partition(archive, **contract)
    assert found["contract_id"] == "id" and found["path"].is_file()
    with pytest.raises(EmptyDataError):
        quant.options_partition(archive, **dict(contract, strike=1))
