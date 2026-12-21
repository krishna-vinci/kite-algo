import csv
import hashlib
import io
import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

import psycopg2.extras
import requests

from backend.assistant.market_history import capture_members
from backend.broker_api.instruments import index_monthly
from backend.market.index_membership import EXPECTED_MEMBERS, REVIEWED_SOURCES, ROSTER_MAX_AGE_DAYS
from backend.app.database import SessionLocal, get_db_connection
from backend.broker_api.session.kite_session import build_kite_client, get_system_access_token


logger = logging.getLogger(__name__)

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json,text/plain,*/*",
}

SOURCE_LIST_NIFTY50 = "Nifty50"
SOURCE_LIST_NIFTY500 = "Nifty500"
SOURCE_LIST_NIFTYBANK = "NiftyBank"


@dataclass(frozen=True)
class IndexConfig:
    source_list: str
    tracker_name: Optional[str]
    constituent_csv_url: str


SUPPORTED_INDEXES: Dict[str, IndexConfig] = {
    SOURCE_LIST_NIFTY50: IndexConfig(
        source_list=SOURCE_LIST_NIFTY50,
        tracker_name="NIFTY 50",
        constituent_csv_url="https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
    ),
    SOURCE_LIST_NIFTY500: IndexConfig(
        source_list=SOURCE_LIST_NIFTY500,
        tracker_name="NIFTY 500",
        constituent_csv_url="https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
    ),
    SOURCE_LIST_NIFTYBANK: IndexConfig(
        source_list=SOURCE_LIST_NIFTYBANK,
        tracker_name="NIFTY BANK",
        constituent_csv_url="https://nsearchives.nseindia.com/content/indices/ind_niftybanklist.csv",
    ),
}


NIFTY50_MANUAL_BASELINES: Dict[str, Dict[str, float]] = {
    "ADANIENT": {"weight": 0.50, "freefloat_marketcap": 54.25},
    "ADANIPORTS": {"weight": 1.00, "freefloat_marketcap": 108.59},
    "APOLLOHOSP": {"weight": 0.72, "freefloat_marketcap": 77.35},
    "ASIANPAINT": {"weight": 0.98, "freefloat_marketcap": 105.91},
    "AXISBANK": {"weight": 3.78, "freefloat_marketcap": 408.74},
    "BAJAJ-AUTO": {"weight": 1.01, "freefloat_marketcap": 109.69},
    "BAJAJFINSV": {"weight": 0.97, "freefloat_marketcap": 104.64},
    "BAJFINANCE": {"weight": 2.21, "freefloat_marketcap": 238.48},
    "BEL": {"weight": 1.40, "freefloat_marketcap": 151.37},
    "BHARTIARTL": {"weight": 5.47, "freefloat_marketcap": 591.94},
    "CIPLA": {"weight": 0.63, "freefloat_marketcap": 68.57},
    "COALINDIA": {"weight": 0.91, "freefloat_marketcap": 98.62},
    "DRREDDY": {"weight": 0.67, "freefloat_marketcap": 72.37},
    "EICHERMOT": {"weight": 0.92, "freefloat_marketcap": 99.45},
    "ETERNAL": {"weight": 1.46, "freefloat_marketcap": 158.16},
    "GRASIM": {"weight": 0.87, "freefloat_marketcap": 94.56},
    "HCLTECH": {"weight": 1.35, "freefloat_marketcap": 146.51},
    "HDFCBANK": {"weight": 11.52, "freefloat_marketcap": 1245.26},
    "HDFCLIFE": {"weight": 0.53, "freefloat_marketcap": 57.39},
    "HINDALCO": {"weight": 1.30, "freefloat_marketcap": 140.27},
    "HINDUNILVR": {"weight": 1.77, "freefloat_marketcap": 191.09},
    "ICICIBANK": {"weight": 8.49, "freefloat_marketcap": 917.81},
    "INDIGO": {"weight": 0.95, "freefloat_marketcap": 102.87},
    "INFY": {"weight": 4.06, "freefloat_marketcap": 438.96},
    "ITC": {"weight": 2.56, "freefloat_marketcap": 277.08},
    "JIOFIN": {"weight": 0.74, "freefloat_marketcap": 79.93},
    "JSWSTEEL": {"weight": 0.97, "freefloat_marketcap": 104.97},
    "KOTAKBANK": {"weight": 2.45, "freefloat_marketcap": 265.37},
    "LT": {"weight": 4.20, "freefloat_marketcap": 454.25},
    "M&M": {"weight": 2.71, "freefloat_marketcap": 292.52},
    "MARUTI": {"weight": 1.62, "freefloat_marketcap": 175.10},
    "MAXHEALTH": {"weight": 0.63, "freefloat_marketcap": 68.18},
    "NESTLEIND": {"weight": 0.83, "freefloat_marketcap": 89.33},
    "NTPC": {"weight": 1.59, "freefloat_marketcap": 172.16},
    "ONGC": {"weight": 1.03, "freefloat_marketcap": 110.98},
    "POWERGRID": {"weight": 1.23, "freefloat_marketcap": 133.43},
    "RELIANCE": {"weight": 8.27, "freefloat_marketcap": 894.42},
    "SBILIFE": {"weight": 0.74, "freefloat_marketcap": 79.93},
    "SBIN": {"weight": 3.92, "freefloat_marketcap": 424.18},
    "SHRIRAMFIN": {"weight": 1.30, "freefloat_marketcap": 140.06},
    "SUNPHARMA": {"weight": 1.63, "freefloat_marketcap": 176.24},
    "TATACONSUM": {"weight": 0.66, "freefloat_marketcap": 71.01},
    "TATASTEEL": {"weight": 1.54, "freefloat_marketcap": 166.29},
    "TCS": {"weight": 2.38, "freefloat_marketcap": 257.65},
    "TECHM": {"weight": 0.83, "freefloat_marketcap": 89.45},
    "TITAN": {"weight": 1.52, "freefloat_marketcap": 164.59},
    "TMPV": {"weight": 0.65, "freefloat_marketcap": 70.46},
    "TRENT": {"weight": 0.75, "freefloat_marketcap": 80.89},
    "ULTRACEMCO": {"weight": 1.24, "freefloat_marketcap": 134.31},
    "WIPRO": {"weight": 0.54, "freefloat_marketcap": 58.41},
}

NIFTYBANK_MANUAL_BASELINES: Dict[str, Dict[str, float]] = {
    "HDFCBANK": {"weight": 25.77},
    "SBIN": {"weight": 20.34},
    "ICICIBANK": {"weight": 19.56},
    "AXISBANK": {"weight": 8.68},
    "KOTAKBANK": {"weight": 7.70},
    "UNIONBANK": {"weight": 2.98},
    "BANKBARODA": {"weight": 2.95},
    "PNB": {"weight": 2.65},
    "CANBK": {"weight": 2.63},
    "AUBANK": {"weight": 1.52},
    "FEDERALBNK": {"weight": 1.49},
    "INDUSINDBK": {"weight": 1.34},
    "YESBANK": {"weight": 1.24},
    "IDFCFIRSTB": {"weight": 1.18},
}

NORMALIZED_BASELINE_TOTAL = 100.0


def list_supported_index_source_lists() -> List[str]:
    return list(SUPPORTED_INDEXES.keys())


def normalize_source_list(value: str) -> str:
    raw = str(value or "").strip().lower().replace("-", "").replace("_", "")
    aliases = {
        "nifty50": SOURCE_LIST_NIFTY50,
        "nifty": SOURCE_LIST_NIFTY50,
        "nifty500": SOURCE_LIST_NIFTY500,
        "niftybank": SOURCE_LIST_NIFTYBANK,
        "banknifty": SOURCE_LIST_NIFTYBANK,
    }
    if raw in aliases:
        return aliases[raw]
    for name in SUPPORTED_INDEXES:
        if raw == name.lower():
            return name
    raise ValueError(f"Unsupported index source_list: {value}")


def parse_constituent_csv(text: str) -> List[Dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff").strip()), strict=True)
    rows: List[Dict[str, str]] = []
    for row in reader:
        symbol = str(row.get("Symbol") or "").strip().upper()
        if not symbol or None in row:
            raise ValueError("Malformed index constituent row")
        rows.append(
            {
                "symbol": symbol,
                "company_name": str(row.get("Company Name") or "").strip(),
                "industry": str(row.get("Industry") or "").strip(),
                "series": str(row.get("Series") or "").strip(),
                "isin_code": str(row.get("ISIN Code") or "").strip(),
            }
        )
    return rows


def is_tradable_constituent(item: Mapping[str, Any]) -> bool:
    """Reject NSE's synthetic corporate-action placeholders from execution universes."""
    symbol = str(item.get("symbol") or "").strip().upper()
    isin_code = str(item.get("isin_code") or "").strip().upper()
    company_name = str(item.get("company_name") or "").strip().lower()
    return not (
        symbol.startswith("DUMMY")
        or isin_code.startswith("DUM")
        or company_name.startswith("dummy ")
    )




def _validate_constituents(source_list, items):
    expected = EXPECTED_MEMBERS[source_list]
    symbols = {item["symbol"] for item in items}
    isins = {item["isin_code"] for item in items}
    if (len(items) != expected or len(symbols) != expected or len(isins) != expected
            or not all(re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin) for isin in isins)
            or not all(item["series"] and item["company_name"] for item in items)):
        raise ValueError(f"{source_list}: expected {expected} unique tradable members with valid identifiers, got {len(items)}")


def _positive(value):
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _reviewed_basket(rows):
    return bool(rows) and len({r.get("baseline_as_of_date") for r in rows}) == 1 and all(
        r.get("weight_source") in REVIEWED_SOURCES and r.get("baseline_as_of_date")
        and not r.get("needs_weight_review") and _positive(r.get("baseline_ff_factor"))
        for r in rows
    )


def _lock_index(cur, source_list):
    # Serialize the short publish step only, never the network fetch.
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("index:" + source_list,))


def compute_points_contribution(index_previous_close: Optional[float], return_attribution: Optional[float]) -> Optional[float]:
    if index_previous_close in (None, 0) or return_attribution is None:
        return None
    return round(float(index_previous_close) * float(return_attribution) / 100.0, 4)


def compute_live_weight(total_live_freefloat: float, live_freefloat_marketcap: Optional[float]) -> Optional[float]:
    if total_live_freefloat <= 0 or live_freefloat_marketcap is None:
        return None
    return round(float(live_freefloat_marketcap) * 100.0 / float(total_live_freefloat), 4)


def compute_baseline_ff_factor(baseline_freefloat_marketcap: Optional[float], baseline_close: Optional[float]) -> Optional[float]:
    if baseline_freefloat_marketcap in (None, 0) or baseline_close in (None, 0):
        return None
    return round(float(baseline_freefloat_marketcap) / float(baseline_close), 10)


class NseDataClient:
    def __init__(self) -> None:
        self._nse = requests.Session()
        self._nifty = requests.Session()
        self._nse.headers.update(NSE_HEADERS)
        self._nifty.headers.update(NSE_HEADERS)
        self._nse_bootstrapped = False
        self._nifty_bootstrapped = False

    def _bootstrap_nse(self) -> None:
        if self._nse_bootstrapped:
            return
        self._nse.get("https://www.nseindia.com", timeout=20)
        self._nse_bootstrapped = True

    def _bootstrap_nifty(self) -> None:
        if self._nifty_bootstrapped:
            return
        self._nifty_bootstrapped = True

    def fetch_text(self, url: str, *, referer: Optional[str] = None, use_nse: bool = False) -> str:
        if use_nse:
            self._bootstrap_nse()
        else:
            self._bootstrap_nifty()
        session = self._nse if use_nse else self._nifty
        headers = {"Referer": referer or ("https://www.nseindia.com" if use_nse else "https://www.niftyindices.com")}
        response = session.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        return response.text

    def fetch_json(self, url: str, *, referer: Optional[str] = None) -> Any:
        self._bootstrap_nse()
        headers = {"Referer": referer or "https://www.nseindia.com"}
        response = self._nse.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        return response.json()

    def fetch_index_overview(self, tracker_name: str) -> Dict[str, Any]:
        payload = self.fetch_json(
            f"https://www.nseindia.com/api/NextApi/apiClient/indexTrackerApi?functionName=getIndexData&&index={requests.utils.quote(tracker_name)}",
            referer=f"https://www.nseindia.com/index-tracker/{requests.utils.quote(tracker_name)}",
        )
        rows = payload.get("data") or []
        return dict(rows[0]) if rows else {}

    def fetch_equity_quote(self, symbol: str) -> Dict[str, Any]:
        payload = self.fetch_json(
            f"https://www.nseindia.com/api/quote-equity?symbol={requests.utils.quote(symbol)}",
            referer=f"https://www.nseindia.com/get-quotes/equity?symbol={requests.utils.quote(symbol)}",
        )
        return dict(payload or {})


def _resolve_nse_instrument_map(
    constituents: Sequence[Mapping[str, Any]],
    rows: Sequence[Sequence[Any]],
) -> Dict[str, Dict[str, Any]]:
    """Resolve official NSE symbols to one current NSE instrument-master row.

    Kite may suffix a cash-market trading symbol when the security moves to a
    different series (for example ``SCHNEIDER-BE``).  An NSE index must never
    fall back to an exact BSE symbol merely because the NSE row is suffixed.
    """

    candidates: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        tradingsymbol, instrument_token, exchange = row[:3]
        last_updated = row[3] if len(row) > 3 else None
        if str(exchange).strip().upper() != "NSE":
            continue
        value = {
            "tradingsymbol": str(tradingsymbol),
            "instrument_token": instrument_token,
            "exchange": "NSE",
            "_last_updated": last_updated,
        }
        for item in constituents:
            official_symbol = str(item.get("symbol") or "").strip()
            if tradingsymbol == official_symbol or re.fullmatch(re.escape(official_symbol) + r"-[A-Z0-9]{2}", str(tradingsymbol)):
                candidates.setdefault(official_symbol, []).append(value)

    resolved: Dict[str, Dict[str, Any]] = {}
    for item in constituents:
        official_symbol = str(item.get("symbol") or "").strip()
        matches = candidates.get(official_symbol, [])
        dated = [candidate for candidate in matches if candidate.get("_last_updated") is not None]
        if dated:
            newest = max(candidate["_last_updated"] for candidate in dated)
            matches = [candidate for candidate in matches if candidate.get("_last_updated") == newest]
        exact = [candidate for candidate in matches if candidate["tradingsymbol"] == official_symbol]
        selected = exact if exact else matches
        if len(selected) > 1:
            symbols = ", ".join(sorted(str(item["tradingsymbol"]) for item in selected))
            raise RuntimeError(
                f"Ambiguous NSE instrument mapping for {official_symbol}: {symbols}"
            )
        if selected:
            resolved[official_symbol] = {
                key: value for key, value in selected[0].items() if not key.startswith("_")
            }
    return resolved


def _load_instrument_map(
    conn, constituents: Sequence[Mapping[str, Any]]
) -> Dict[str, Dict[str, Any]]:
    symbols = [str(item.get("symbol") or "").strip() for item in constituents]
    symbols = [symbol for symbol in symbols if symbol]
    if not symbols:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tradingsymbol, broker_token AS instrument_token, exchange,
                   NULL AS last_updated
            FROM public.instrument_catalog_published_v
            WHERE broker = 'kite'
              AND lifecycle_status = 'active'
              AND broker_token IS NOT NULL
              AND instrument_type = 'EQ'
              AND exchange = 'NSE'
              AND (tradingsymbol = ANY(%s) OR tradingsymbol LIKE ANY(%s))
            ORDER BY tradingsymbol, broker_token
            """,
            (symbols, [f"{symbol}-%" for symbol in symbols]),
        )
        return _resolve_nse_instrument_map(constituents, cur.fetchall())


def _load_existing_rows(conn, source_list: str) -> Dict[str, Dict[str, Any]]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM kite_ticker_tickers WHERE source_list = %s", (source_list,))
        return {str(row["tradingsymbol"]): dict(row) for row in cur.fetchall()}


def _weight_basis(rows, source_list):
    if source_list == SOURCE_LIST_NIFTY500 or len(rows) != EXPECTED_MEMBERS[source_list]:
        return None
    for key in ("tradingsymbol", "instrument_token", "isin_code"):
        if len({row[key] for row in rows if row[key]}) != len(rows):
            return None
    if not _reviewed_basket(rows):
        return None
    if any(r["weight_source"] == "manual_normalized_seed" for r in rows):
        return "legacy_estimate"
    return "reviewed_estimate"


def mask_unavailable_weights(rows, source_list):
    """Keep the previous roster visible without presenting an unverified weight as current."""
    basis = _weight_basis(rows, source_list)
    weights = [_positive(row.get("index_weight")) for row in rows]
    if (not basis or not all(weights) or abs(sum(weights) - 100) > 0.5
            or len({row.get("last_updated") for row in rows}) > 1):
        for row in rows:
            row.update(index_weight=None, freefloat_marketcap=None, return_attribution=None,
                       points_contribution=None, needs_weight_review=not basis and source_list != SOURCE_LIST_NIFTY500)
            if source_list == SOURCE_LIST_NIFTY500:
                row["baseline_ff_factor"] = None
    return rows


def _load_refresh_state_row(conn, source_list: str) -> Dict[str, Any]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM public.index_refresh_state WHERE source_list = %s", (source_list,))
        row = cur.fetchone() or {"source_list": source_list}
        cur.execute(
            """SELECT tradingsymbol, instrument_token, isin_code, weight_source, baseline_as_of_date, needs_weight_review, baseline_ff_factor
               FROM public.kite_ticker_tickers WHERE source_list = %s""", (source_list,),
        )
        basket = cur.fetchall()
    state = dict(row)
    for key in ("added_symbols_json", "removed_symbols_json"):
        raw = state.get(key)
        try:
            state[key] = json.loads(raw) if raw else []
        except Exception:
            state[key] = []
    state["added_symbols"] = state.pop("added_symbols_json", [])
    state["removed_symbols"] = state.pop("removed_symbols_json", [])
    size = EXPECTED_MEMBERS[source_list]
    refreshed = state.get("last_success_at")
    recent = bool(refreshed and timedelta(0) <= datetime.now(timezone.utc) - refreshed <= timedelta(days=ROSTER_MAX_AGE_DAYS))
    state["complete"] = bool(state.get("complete") and recent and len(basket) == size
                             and state.get("expected_member_count") == state.get("actual_member_count") == size)
    basis = _weight_basis(basket, source_list)
    state["weight_basis"] = basis
    state["weights_verified"] = basis == "reviewed_estimate"
    state["baseline_as_of_date"] = basket[0]["baseline_as_of_date"] if basis else None
    state["needs_review"] = not basis and source_list != SOURCE_LIST_NIFTY500
    state["pending_review_count"] = len(basket) if state["needs_review"] else 0
    if state["needs_review"]:
        state["weight_review_hint"] = (
            "Refresh the official list, then save every current member’s previous-close weight "
            "in Settings → Index baselines. Weights must total 100%."
        )
    return state


def get_index_refresh_state(source_list: str) -> Dict[str, Any]:
    normalized = normalize_source_list(source_list)
    conn = get_db_connection()
    try:
        return _load_refresh_state_row(conn, normalized)
    finally:
        conn.close()


def refresh_single_index_constituents(source_list: str, *, client: Optional[NseDataClient] = None) -> Dict[str, Any]:
    normalized = normalize_source_list(source_list)
    config = SUPPORTED_INDEXES[normalized]
    own_client = client is None
    client = client or NseDataClient()
    conn = get_db_connection()
    try:
        constituent_csv = client.fetch_text(config.constituent_csv_url, referer="https://www.nseindia.com/all-reports/", use_nse=True)
        constituents = [
            item for item in parse_constituent_csv(constituent_csv)
            if is_tradable_constituent(item)
        ]
        _validate_constituents(normalized, constituents)
        source_checksum = hashlib.sha256(constituent_csv.encode("utf-8")).hexdigest()
        instrument_map = _load_instrument_map(conn, constituents)
        with conn.cursor() as cur:
            _lock_index(cur, normalized)
        existing_rows = _load_existing_rows(conn, normalized)
        old_symbols = set(existing_rows.keys())
        new_symbols = {
            str(instrument["tradingsymbol"])
            for instrument in instrument_map.values()
        }
        added_symbols = sorted(new_symbols - old_symbols)
        removed_symbols = sorted(old_symbols - new_symbols)
        now_utc = datetime.now(timezone.utc)

        prepared_rows: List[Dict[str, Any]] = []
        unmatched_symbols: List[str] = []
        for item in constituents:
            symbol = item["symbol"]
            instrument = instrument_map.get(symbol)
            if not instrument:
                unmatched_symbols.append(symbol)
                continue
            resolved_symbol = str(instrument["tradingsymbol"])
            existing = existing_rows.get(resolved_symbol, {})
            if (existing.get("isin_code") != item["isin_code"]
                    or existing.get("instrument_token") != instrument["instrument_token"]):
                existing = {}
            needs_review = bool(existing.get("needs_weight_review"))
            prepared_rows.append(
                {
                    "instrument_token": instrument["instrument_token"],
                    "tradingsymbol": resolved_symbol,
                    "company_name": item["company_name"],
                    "sector": item["industry"] or existing.get("sector"),
                    "exchange": instrument.get("exchange") or existing.get("exchange") or "NSE",
                    "source_list": normalized,
                    "isin_code": item.get("isin_code") or existing.get("isin_code"),
                    "series": item.get("series") or existing.get("series"),
                    "source_url": config.constituent_csv_url,
                    "weight_source": existing.get("weight_source"),
                    "open": existing.get("open"),
                    "high": existing.get("high"),
                    "low": existing.get("low"),
                    "close": existing.get("close"),
                    "ltp": existing.get("ltp"),
                    "change_1d": existing.get("change_1d"),
                    "net_change": existing.get("net_change"),
                    "net_change_percent": existing.get("net_change_percent"),
                    "return_attribution": existing.get("return_attribution"),
                    "index_weight": existing.get("index_weight"),
                    "freefloat_marketcap": existing.get("freefloat_marketcap"),
                    "points_contribution": existing.get("points_contribution"),
                    "last_updated": existing.get("last_updated"),
                    "last_refreshed_at": now_utc,
                    "baseline_close": existing.get("baseline_close"),
                    "baseline_index_weight": existing.get("baseline_index_weight"),
                    "baseline_freefloat_marketcap": existing.get("baseline_freefloat_marketcap"),
                    "baseline_ff_factor": existing.get("baseline_ff_factor"),
                    "baseline_as_of_date": existing.get("baseline_as_of_date"),
                    "needs_weight_review": needs_review,
                }
            )

        if unmatched_symbols:
            raise RuntimeError(
                f"Unmatched NSE constituents for {normalized}: {', '.join(sorted(unmatched_symbols))}"
            )
        if (len(new_symbols) != len(constituents)
                or len({r["instrument_token"] for r in prepared_rows}) != len(constituents)
                or any(r["exchange"] != "NSE" or not r["instrument_token"] for r in prepared_rows)):
            raise RuntimeError(
                f"No complete NSE constituent snapshot prepared for {normalized}; keeping previous snapshot"
            )

        # A new identity invalidates the denominator for the whole basket.
        mask_unavailable_weights(prepared_rows, normalized)
        needs_review = any(row["needs_weight_review"] for row in prepared_rows)
        with conn.cursor() as cur:
            if normalized == SOURCE_LIST_NIFTY50:
                capture_members(cur)
            cur.execute("DELETE FROM public.kite_ticker_tickers WHERE source_list = %s", (normalized,))
            insert_sql = """
                INSERT INTO public.kite_ticker_tickers (
                    instrument_token, tradingsymbol, company_name, sector, exchange, source_list,
                    isin_code, series, source_url, weight_source,
                    open, high, low, close, ltp, change_1d, net_change, net_change_percent,
                    return_attribution, index_weight, freefloat_marketcap, points_contribution,
                    last_updated, last_refreshed_at,
                    baseline_close, baseline_index_weight, baseline_freefloat_marketcap,
                    baseline_ff_factor, baseline_as_of_date, needs_weight_review
                ) VALUES (
                    %(instrument_token)s, %(tradingsymbol)s, %(company_name)s, %(sector)s, %(exchange)s, %(source_list)s,
                    %(isin_code)s, %(series)s, %(source_url)s, %(weight_source)s,
                    %(open)s, %(high)s, %(low)s, %(close)s, %(ltp)s, %(change_1d)s, %(net_change)s, %(net_change_percent)s,
                    %(return_attribution)s, %(index_weight)s, %(freefloat_marketcap)s, %(points_contribution)s,
                    %(last_updated)s, %(last_refreshed_at)s,
                    %(baseline_close)s, %(baseline_index_weight)s, %(baseline_freefloat_marketcap)s,
                    %(baseline_ff_factor)s, %(baseline_as_of_date)s, %(needs_weight_review)s
                )
            """
            psycopg2.extras.execute_batch(cur, insert_sql, prepared_rows)
            cur.execute("""
                INSERT INTO public.index_refresh_state (
                    source_list, last_constituent_refresh_at, added_symbols_json, removed_symbols_json,
                    needs_review, official_source_url, source_checksum, expected_member_count,
                    actual_member_count, complete, last_attempt_at, last_success_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s, %s)
                ON CONFLICT (source_list) DO UPDATE SET
                    last_constituent_refresh_at=EXCLUDED.last_constituent_refresh_at,
                    last_live_refresh_at=CASE WHEN NOT EXCLUDED.needs_review THEN index_refresh_state.last_live_refresh_at END,
                    added_symbols_json=EXCLUDED.added_symbols_json, removed_symbols_json=EXCLUDED.removed_symbols_json,
                    needs_review=EXCLUDED.needs_review, official_source_url=EXCLUDED.official_source_url,
                    source_checksum=EXCLUDED.source_checksum, expected_member_count=EXCLUDED.expected_member_count,
                    actual_member_count=EXCLUDED.actual_member_count, complete=TRUE, last_attempt_at=EXCLUDED.last_attempt_at,
                    last_success_at=EXCLUDED.last_success_at, last_failure_at=NULL, next_attempt_at=NULL,
                    last_error=NULL, updated_at=NOW()
            """, (normalized, now_utc, json.dumps(added_symbols), json.dumps(removed_symbols), needs_review,
                  config.constituent_csv_url, source_checksum, EXPECTED_MEMBERS[normalized], len(prepared_rows),
                  now_utc, now_utc))
            if normalized in {SOURCE_LIST_NIFTY50, SOURCE_LIST_NIFTYBANK}:
                capture_members(cur)
        conn.commit()

        return {
            "source_list": normalized,
            "status": "success",
            "updated_rows": len(prepared_rows),
            "needs_review": needs_review,
            "added_symbols": added_symbols,
            "removed_symbols": removed_symbols,
            "unmatched_symbols": unmatched_symbols,
        }
    except Exception as exc:
        conn.rollback()
        try:
            with conn.cursor() as cur:
                _lock_index(cur, normalized)
                cur.execute(
                    """INSERT INTO public.index_refresh_state
                           (source_list, last_error, last_attempt_at, last_failure_at, next_attempt_at)
                       VALUES (%s, %s, NOW(), NOW(), NOW() + INTERVAL '5 minutes')
                       ON CONFLICT (source_list) DO UPDATE SET complete=FALSE, last_error=EXCLUDED.last_error,
                         last_attempt_at=NOW(), last_failure_at=NOW(), updated_at=NOW(),
                         next_attempt_at=EXCLUDED.next_attempt_at""",
                    (normalized, str(exc)),
                )
                if normalized in {SOURCE_LIST_NIFTY50, SOURCE_LIST_NIFTYBANK}:
                    capture_members(cur)
            conn.commit()
        except Exception:
            conn.rollback()
        raise
    finally:
        conn.close()
        if own_client:
            try:
                client._nse.close()
                client._nifty.close()
            except Exception:
                pass


def _check_publish_target(cur, conn, source_list, existing):
    _lock_index(cur, source_list)
    if _load_existing_rows(conn, source_list) != existing:
        raise RuntimeError("Index data changed during quote retrieval. Retry the refresh.")


def _validate_baseline(source_list, existing, baselines):
    if (set(baselines) != set(existing) or len(existing) != EXPECTED_MEMBERS[source_list]
            or not all(_positive(item.get("weight")) for item in baselines.values())):
        raise ValueError("Enter a positive weight for each current member, with no extra symbols.")
    total = sum(float(item["weight"]) for item in baselines.values())
    if abs(total - 100) > 0.5:
        raise ValueError("Reviewed previous-close weights must total 100% (within 0.5 percentage points).")
    return total


def _publish_baseline(conn, normalized, existing, updates):
    with conn.cursor() as cur:
        _check_publish_target(cur, conn, normalized, existing)
        cur.execute(
            """UPDATE public.index_refresh_state SET needs_review=FALSE,
                   last_live_refresh_at=NULL, updated_at=NOW()
               WHERE source_list=%s AND complete""", (normalized,),
        )
        if not cur.rowcount:
            raise ValueError("Refresh the official constituent list before reviewing weights.")
        psycopg2.extras.execute_batch(cur, """
            UPDATE public.kite_ticker_tickers
            SET baseline_close=%s, baseline_index_weight=%s, baseline_freefloat_marketcap=%s,
                baseline_ff_factor=%s, baseline_as_of_date=%s, needs_weight_review=FALSE,
                weight_source=%s, index_weight=%s, freefloat_marketcap=%s,
                close=%s, return_attribution=NULL, points_contribution=NULL, last_updated=NULL
            WHERE instrument_token=%s AND source_list=%s
        """, updates)
        if normalized in {SOURCE_LIST_NIFTY50, SOURCE_LIST_NIFTYBANK}:
            capture_members(cur)
    conn.commit()


def apply_monthly_baseline(name, as_of, rows):
    """Commit a whole matched basket without presenting month-end prices as live."""
    conn = get_db_connection()
    try:
        existing = _load_existing_rows(conn, name)
        _validate_baseline(name, existing, rows)
        state = _load_refresh_state_row(conn, name)
        if not state.get("complete"):
            raise ValueError(f"Missing official roster for {name}")
        if any(r.get("weight_source") in ("manual_confirmed", "nse_monthly")
               and r.get("baseline_as_of_date") and r["baseline_as_of_date"] >= as_of
               for r in existing.values()):
            return False
        updates = []
        for symbol, r in existing.items():
            item = rows[symbol]
            close, cap = _positive(item["close"]), _positive(item["freefloat_marketcap"])
            factor = compute_baseline_ff_factor(cap, close)
            if not _positive(factor):
                raise ValueError(f"Invalid monthly factor for {symbol}")
            updates.append((close, item["weight"], cap, factor, as_of, "nse_monthly",
                            None, None, None, r["instrument_token"], name))
        _publish_baseline(conn, name, existing, updates)
        return True
    finally:
        conn.close()


def refresh_monthly_baselines(names, month):
    archive = index_monthly.download(month)
    failed = []
    for name in names:
        try:
            as_of, rows = index_monthly.read_report(archive, name, month)
            apply_monthly_baseline(name, as_of, rows)
        except Exception:
            logger.warning("Could not refresh %s monthly weights", name, exc_info=True)
            failed.append(name)
    return failed


def apply_manual_baseline_seed(
    source_list: str,
    baselines: Mapping[str, Mapping[str, float]],
    *,
    client: Optional[NseDataClient] = None,
    force: bool = False,
    normalized_total: float = NORMALIZED_BASELINE_TOTAL,
    normalize_freefloat: bool = True,
) -> Dict[str, Any]:
    """Replace one reviewed basket atomically. Never mix factors from different closes."""
    normalized = normalize_source_list(source_list)
    if normalized == SOURCE_LIST_NIFTY500:
        raise ValueError("Nifty500 is a membership-only list.")
    if not _positive(normalized_total):
        raise ValueError("The free-float total must be positive.")
    own_client = client is None
    client = client or NseDataClient()
    conn = get_db_connection()
    try:
        existing = _load_existing_rows(conn, normalized)
        total = _validate_baseline(normalized, existing, baselines)
        if not _load_refresh_state_row(conn, normalized).get("complete"):
            raise ValueError("Refresh the official constituent list before reviewing weights.")
        quotes = _fetch_quote_snapshots(list(existing.values()), client)
        confirmed = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        updates = []
        for symbol, row in existing.items():
            info = (quotes.get(symbol) or {}).get("priceInfo") or {}
            close = _positive(info.get("previousClose") or info.get("close"))
            if not close:
                raise ValueError(f"No previous close for {symbol}. Refresh quotes and retry the full basket.")
            item = baselines[symbol]
            weight = float(item["weight"])
            if normalize_freefloat:
                weight *= 100 / total
            ffm = weight * normalized_total / 100
            if not normalize_freefloat and item.get("freefloat_marketcap") is not None:
                ffm = _positive(item["freefloat_marketcap"])
            factor = compute_baseline_ff_factor(ffm, close)
            if not _positive(factor):
                raise ValueError(f"Invalid free-float factor for {symbol}.")
            updates.append((close, weight, ffm, factor, confirmed, "manual_confirmed", weight, ffm, close,
                            row["instrument_token"], normalized))
        _publish_baseline(conn, normalized, existing, updates)
        return {"source_list": normalized, "status": "success", "updated": len(updates), "missing_symbols": []}
    finally:
        conn.close()
        if own_client:
            client._nse.close()
            client._nifty.close()


def _build_live_metric_payloads(rows: Sequence[Mapping[str, Any]], quotes: Mapping[str, Mapping[str, Any]], index_previous_close: Optional[float]) -> List[Dict[str, Any]]:
    """Compute current weights and prior-close attribution using complete baskets only."""
    payloads = []
    for row in rows:
        info = (quotes.get(row["tradingsymbol"]) or {}).get("priceInfo") or {}
        intra = info.get("intraDayHighLow") or {}
        price = _positive(info.get("lastPrice"))
        close = _positive(info.get("previousClose") or info.get("close"))
        change = price - close if price and close else None
        pct = change * 100 / close if change is not None else None
        payloads.append(dict(
            instrument_token=row["instrument_token"], open=_positive(info.get("open")),
            high=_positive(intra.get("max")), low=_positive(intra.get("min")), close=close,
            ltp=price, change_1d=pct, net_change=change, net_change_percent=pct,
            freefloat_marketcap=None, index_weight=None, return_attribution=None,
            points_contribution=None,
        ))
    if not rows or not _weight_basis(rows, rows[0]["source_list"]) or any(item["change_1d"] is None for item in payloads):
        return payloads
    factors = [float(r["baseline_ff_factor"]) for r in rows]
    total_live = sum(f * item["ltp"] for f, item in zip(factors, payloads))
    total_prev = sum(f * item["close"] for f, item in zip(factors, payloads))
    for factor, item in zip(factors, payloads):
        live = factor * item["ltp"]
        attribution = factor * item["net_change"] * 100 / total_prev
        item.update(freefloat_marketcap=live, index_weight=compute_live_weight(total_live, live),
                    return_attribution=attribution,
                    points_contribution=compute_points_contribution(_positive(index_previous_close), attribution))
    return payloads


def _normalize_broker_quote_payload(quote: Mapping[str, Any]) -> Dict[str, Any]:
    ohlc = dict(quote.get("ohlc") or {})
    last_price = quote.get("last_price")
    previous_close = ohlc.get("close")
    change = None
    change_percent = None
    try:
        if last_price is not None and previous_close not in (None, 0):
            change = float(last_price) - float(previous_close)
            change_percent = change * 100.0 / float(previous_close)
    except (TypeError, ValueError, ZeroDivisionError):
        change = None
        change_percent = None
    return {
        "priceInfo": {
            "lastPrice": last_price,
            "previousClose": previous_close,
            "close": previous_close,
            "open": ohlc.get("open"),
            "change": change,
            "pChange": change_percent,
            "intraDayHighLow": {"max": ohlc.get("high"), "min": ohlc.get("low")},
        }
    }


def _fetch_quote_snapshots(rows: Sequence[Mapping[str, Any]], client: NseDataClient) -> Dict[str, Dict[str, Any]]:
    quotes: Dict[str, Dict[str, Any]] = {}
    session = SessionLocal()
    try:
        access_token = get_system_access_token(session)
    finally:
        session.close()

    missing_symbols = [str(row["tradingsymbol"]) for row in rows]
    if access_token:
        try:
            kite = build_kite_client(access_token, session_id="system")
            instrument_keys = [f"{(row.get('exchange') or 'NSE')}:{row['tradingsymbol']}" for row in rows]
            broker_quotes = kite.quote(instrument_keys)
            for row in rows:
                symbol = str(row["tradingsymbol"])
                key = f"{(row.get('exchange') or 'NSE')}:{symbol}"
                if key in broker_quotes:
                    quotes[symbol] = _normalize_broker_quote_payload(broker_quotes[key])
            missing_symbols = [str(row["tradingsymbol"]) for row in rows if str(row["tradingsymbol"]) not in quotes]
        except Exception as exc:
            logger.warning("Broker batch quote fetch failed; falling back to NSE quote API: %s", exc)

    for symbol in missing_symbols:
        try:
            quotes[symbol] = client.fetch_equity_quote(symbol)
        except Exception as exc:
            logger.warning("Missing NSE quote for %s: %s", symbol, exc)
    return quotes


def refresh_live_metrics(source_list: str, *, client: Optional[NseDataClient] = None) -> Dict[str, Any]:
    normalized = normalize_source_list(source_list)
    config = SUPPORTED_INDEXES[normalized]
    own_client = client is None
    client = client or NseDataClient()
    conn = get_db_connection()
    try:
        existing = _load_existing_rows(conn, normalized)
        rows = list(existing.values())
        if len(rows) != EXPECTED_MEMBERS[normalized]:
            raise RuntimeError("Incomplete basket. Refresh official constituents first.")
        index_previous_close = None
        if config.tracker_name:
            try:
                overview = client.fetch_index_overview(config.tracker_name)
                index_previous_close = _positive(overview.get("previousClose"))
            except Exception as exc:
                logger.warning("Index close unavailable for %s: %s", normalized, exc)

        quotes = _fetch_quote_snapshots(rows, client)
        payloads = _build_live_metric_payloads(rows, quotes, index_previous_close)
        failed_symbols = [r["tradingsymbol"] for r, item in zip(rows, payloads) if item["change_1d"] is None]
        now_utc = datetime.now(timezone.utc)
        with conn.cursor() as cur:
            _check_publish_target(cur, conn, normalized, existing)
            update_sql = """
                UPDATE public.kite_ticker_tickers
                SET open = %(open)s,
                    high = %(high)s,
                    low = %(low)s,
                    close = %(close)s,
                    ltp = %(ltp)s,
                    change_1d = %(change_1d)s,
                    net_change = %(net_change)s,
                    net_change_percent = %(net_change_percent)s,
                    freefloat_marketcap = %(freefloat_marketcap)s,
                    index_weight = %(index_weight)s,
                    return_attribution = %(return_attribution)s,
                    points_contribution = %(points_contribution)s,
                    last_updated = %(last_updated)s
                WHERE instrument_token = %(instrument_token)s AND source_list = %(source_list)s
            """
            enriched_payloads = [
                dict(item, last_updated=now_utc if item["change_1d"] is not None else None, source_list=normalized)
                for item in payloads
            ]
            psycopg2.extras.execute_batch(cur, update_sql, enriched_payloads, page_size=50)
            # A quote fetch cannot certify membership or erase an earlier CSV error.
            cur.execute("""UPDATE public.index_refresh_state SET last_live_refresh_at=%s,
                           updated_at=NOW() WHERE source_list=%s""",
                        (None if failed_symbols else now_utc, normalized))
        conn.commit()
        return {
            "source_list": normalized,
            "status": "partial_success" if failed_symbols else "success",
            "updated": len(payloads) - len(failed_symbols),
            "failed_symbols": failed_symbols,
            "index_previous_close": index_previous_close,
        }
    finally:
        conn.close()
        if own_client:
            try:
                client._nse.close()
                client._nifty.close()
            except Exception:
                pass


def ensure_fresh_live_metrics(source_list: str, *, max_age_seconds: int = 900) -> Dict[str, Any]:
    normalized = normalize_source_list(source_list)
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT CASE WHEN COUNT(*)=COUNT(last_updated) THEN MIN(last_updated) END
                   FROM public.kite_ticker_tickers WHERE source_list = %s""", (normalized,),
            )
            row = cur.fetchone()
        last_updated = row[0] if row else None
    finally:
        conn.close()
    if not last_updated:
        return refresh_live_metrics(normalized)
    age_seconds = (datetime.now(timezone.utc) - last_updated).total_seconds()
    if age_seconds >= max_age_seconds:
        return refresh_live_metrics(normalized)
    return {"source_list": normalized, "status": "success", "updated": 0, "skipped": "fresh_enough", "last_updated": last_updated.isoformat()}


def refresh_supported_indices(source_lists: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    normalized_lists = [normalize_source_list(item) for item in (source_lists or SUPPORTED_INDEXES.keys())]
    client = NseDataClient()
    results: List[Dict[str, Any]] = []
    failures: List[Dict[str, str]] = []
    try:
        for source_list in normalized_lists:
            try:
                results.append(refresh_single_index_constituents(source_list, client=client))
            except Exception as exc:
                logger.error("Index constituent refresh failed for %s: %s", source_list, exc, exc_info=True)
                failures.append({"source_list": source_list, "error": str(exc)})
    finally:
        try:
            client._nse.close()
            client._nifty.close()
        except Exception:
            pass
    return {
        "status": "success" if not failures else ("partial_success" if results else "error"),
        "results": results,
        "failures": failures,
    }


def refresh_live_metrics_for_indices(source_lists: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    normalized_lists = [normalize_source_list(item) for item in (source_lists or [SOURCE_LIST_NIFTY50, SOURCE_LIST_NIFTYBANK])]
    client = NseDataClient()
    results: List[Dict[str, Any]] = []
    failures: List[Dict[str, str]] = []
    try:
        for source_list in normalized_lists:
            try:
                result = refresh_live_metrics(source_list, client=client)
                results.append(result)
                if result["status"] == "partial_success":
                    failures.append({"source_list": source_list, "error": "Incomplete quote basket"})
            except Exception as exc:
                logger.error("Live metric refresh failed for %s: %s", source_list, exc, exc_info=True)
                failures.append({"source_list": source_list, "error": str(exc)})
    finally:
        try:
            client._nse.close()
            client._nifty.close()
        except Exception:
            pass
    return {
        "status": "success" if not failures else ("partial_success" if results else "error"),
        "results": results,
        "failures": failures,
    }


def get_worker_index_status(source_list: str) -> Dict[str, Any]:
    """Return per-list readiness without treating another index as evidence."""
    normalized = normalize_source_list(source_list)
    state = get_index_refresh_state(normalized)
    refreshed = state.get("last_success_at") or state.get("last_constituent_refresh_at")
    requires_weight_review = normalized in {SOURCE_LIST_NIFTY50, SOURCE_LIST_NIFTYBANK}
    review_blocked = requires_weight_review and bool(
        state.get("needs_review") or state.get("pending_review_count")
    )
    return {
        "schema_version": 1,
        "source": state.get("official_source_url") or "nse_official_constituent_csv",
        "source_as_of": refreshed.isoformat() if refreshed else None,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "source_list": normalized,
        "last_success_at": refreshed.isoformat() if refreshed else None,
        "last_failure": state.get("last_error"),
        "next_attempt_at": state.get("next_attempt_at").isoformat() if state.get("next_attempt_at") else None,
        "expected_member_count": state.get("expected_member_count"),
        "actual_member_count": state.get("actual_member_count"),
        "checksum": state.get("source_checksum"),
        "complete": bool(state.get("complete") and refreshed and not state.get("last_error") and not review_blocked),
    }


def index_refresh_is_due(state: Mapping[str, Any], *, month_key: str, timezone_name: str = "Asia/Kolkata") -> bool:
    """A list is ready only after its own complete success in the current month."""
    refreshed = state.get("last_success_at") or state.get("last_constituent_refresh_at")
    if not refreshed or not bool(state.get("complete")) or state.get("last_error"):
        return True
    if getattr(refreshed, "tzinfo", None) is None:
        refreshed = refreshed.replace(tzinfo=timezone.utc)
    return refreshed.astimezone(ZoneInfo(timezone_name)).strftime("%Y-%m") != month_key


def get_worker_index_snapshot(source_list: str) -> Dict[str, Any]:
    normalized = normalize_source_list(source_list)
    status = get_worker_index_status(normalized)
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""SELECT instrument_token,tradingsymbol,exchange,company_name,sector,series,source_url,last_refreshed_at
                FROM public.kite_ticker_tickers WHERE source_list=%s ORDER BY exchange,tradingsymbol,instrument_token""", (normalized,))
            members = [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()
    if not status["complete"] or not members:
        raise RuntimeError("INDEX_UNIVERSE_INCOMPLETE")
    published = datetime.fromisoformat(status["source_as_of"])
    if (len(members) != status.get("actual_member_count", len(members))
            or len({r["tradingsymbol"] for r in members}) != len(members)
            or len({r["instrument_token"] for r in members}) != len(members)
            or any(r["last_refreshed_at"] != published for r in members)):
        raise RuntimeError("INDEX_UNIVERSE_INCOMPLETE")
    effective_date = str(status["source_as_of"])[:10]
    return {
        "schema_version": 1,
        "source": status["source"],
        "source_as_of": status["source_as_of"],
        "effective_date": effective_date,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "source_list": normalized,
        "complete": True,
        "member_count": len(members),
        "checksum": status["checksum"],
        "members": members,
    }
