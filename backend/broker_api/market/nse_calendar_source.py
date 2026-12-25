"""Official NSE CM holiday synchronization.

Reads the official NSE holiday master, regenerates deterministic canonical
years, merges them with the active immutable calendar version, and imports the
complete merged CSV exactly once. The active version is never touched on
failure, and unchanged canonical sessions never create a new version.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional
from zoneinfo import ZoneInfo

import requests
from lxml import etree

from backend.broker_api.market.exchange_calendar import (
    CSV_SCHEMA_VERSION,
    _require_exchange_calendar_refresh_state_schema,
    import_calendar_csv,
    require_exchange_calendar_schema,
    sha256_text,
)

EXCHANGE = "NSE"
SEGMENT = "CM"
NSE_CALENDAR_ACTOR = "system:calendar_refresh"

NSE_HOLIDAY_WARMUP_URL = "https://www.nseindia.com/resources/exchange-communication-holidays"
NSE_HOLIDAY_API_URL = "https://www.nseindia.com/api/holiday-master?type=trading"
NSE_TIMEOUT_SECONDS = 20
ZERODHA_HOLIDAY_RSS = "https://zerodha.com/marketintel/holiday-calendar/?format=xml"
NSE_CM_2027_CIRCULAR = "https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf"

# CMTR/78111 (22 Dec 2026), weekdays only. Muhurat hours require a verified SPECIAL row.
_CM_2027 = {date(2027, month, day) for month, day in (
    (1, 26), (3, 10), (3, 22), (3, 26), (4, 14), (4, 15), (4, 19), (5, 17), (6, 16), (10, 29),
)}
# The RSS has no exchange or settlement tags. These three are settlement-only
# on Zerodha's holiday page. Any other weekday difference needs review.
_SETTLEMENT_2027 = {date(2027, 2, 19), date(2027, 4, 1), date(2027, 4, 7)}

ACCEPTED_TRADING_DATE_FORMATS = ("%d-%b-%Y", "%d-%b-%y", "%d %B, %Y", "%Y-%m-%d")

REGULAR_OPEN = "09:15:00"
REGULAR_CLOSE = "15:30:00"

# NSE CM normal market windows confirmed by circular. CAS cutoffs can be earlier.
_CM_SPECIAL = {
    date(2025, 2, 1): (REGULAR_OPEN, REGULAR_CLOSE, "CMTR65729"),
    date(2026, 2, 1): (REGULAR_OPEN, REGULAR_CLOSE, "CMTR72349"),
    date(2026, 11, 8): ("14:20:00", "15:30:00", "CMTR76941"),
}


class NseCalendarSourceError(RuntimeError):
    """Raised when the official NSE source cannot be trusted (fail closed)."""


class NseCalendarSourceClient:
    """Fetches the official NSE holiday master behind its warm-up page."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self._session = session or requests.Session()
        self.timeout = NSE_TIMEOUT_SECONDS
        self.headers = {
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json,text/plain,*/*",
            "Referer": NSE_HOLIDAY_WARMUP_URL,
        }

    def fetch(self) -> bytes:
        """Return the exact official response bytes; fail closed otherwise."""
        warm_up = self._session.get(NSE_HOLIDAY_WARMUP_URL, headers=self.headers, timeout=self.timeout)
        warm_up.raise_for_status()
        response = self._session.get(NSE_HOLIDAY_API_URL, headers=self.headers, timeout=self.timeout)
        response.raise_for_status()
        content_type = str(response.headers.get("Content-Type") or "")
        if "text/html" in content_type.lower():
            raise NseCalendarSourceError("official NSE holiday endpoint returned HTML instead of JSON")
        raw = response.content
        if not raw:
            raise NseCalendarSourceError("official NSE holiday endpoint returned an empty response")
        return raw

    def fetch_zerodha(self) -> bytes:
        """Use only the public holiday feed, without the NSE session or any broker credentials."""
        with requests.get(ZERODHA_HOLIDAY_RSS, timeout=self.timeout, stream=True) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_content(16384):
                raw.extend(chunk)
                if len(raw) > 256_000:
                    raise NseCalendarSourceError("oversized Zerodha holiday feed")
            return bytes(raw)


def parse_zerodha_2027(raw: bytes) -> List[date]:
    """Cross-check the entire RSS weekday set before expanding any 2027 sessions."""
    root = etree.fromstring(raw, parser=etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    if root.tag != "rss" or root.getroottree().docinfo.doctype or "2027" not in (root.findtext("channel/title") or ""):
        raise NseCalendarSourceError("expected Zerodha's 2027 holiday RSS")
    days = set()
    for item in root.findall("channel/item"):
        stamp = parsedate_to_datetime(item.findtext("pubDate") or "")
        if stamp.utcoffset() != timedelta(hours=5, minutes=30):
            raise NseCalendarSourceError("expected IST holiday dates")
        day = stamp.date()
        if day.year == 2027 and day.weekday() < 5:
            if day in days:
                raise NseCalendarSourceError(f"duplicate Zerodha holiday {day}")
            days.add(day)
    trading = days - _SETTLEMENT_2027
    if trading != _CM_2027:
        raise NseCalendarSourceError("Zerodha weekdays disagree with NSE CMTR/78111")
    return sorted(trading)


def _parse_trading_date(value: Any) -> date:
    text = str(value or "").strip()
    if not text:
        raise NseCalendarSourceError("official holiday row has an empty tradingDate")
    for fmt in ACCEPTED_TRADING_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise NseCalendarSourceError(f"unsupported official tradingDate format: {text!r}")


def parse_cm_holidays(payload: Any, year: int) -> List[date]:
    """Return the sorted official CM holiday dates for ``year``.

    Fails closed on missing CM data, non-JSON shapes, malformed dates, and
    duplicate dates. An empty result means the year has not been released yet.
    """
    year = int(year)
    if not isinstance(payload, Mapping):
        raise NseCalendarSourceError("official holiday payload is not a JSON object")
    cm = payload.get("CM")
    if not isinstance(cm, list) or not cm:
        raise NseCalendarSourceError("official holiday payload is missing CM data")
    holidays: Dict[date, None] = {}
    for item in cm:
        if not isinstance(item, Mapping):
            raise NseCalendarSourceError("official CM holiday row is not an object")
        parsed = _parse_trading_date(item.get("tradingDate"))
        if parsed.year != year:
            continue
        if parsed in holidays:
            raise NseCalendarSourceError(f"duplicate official CM holiday date: {parsed.isoformat()}")
        holidays[parsed] = None
    return sorted(holidays)


def _special_session(day: date) -> Dict[str, Any]:
    opens, closes, _ = _CM_SPECIAL[day]
    return dict(session_date=day, session_type="SPECIAL", opens_at=opens, closes_at=closes, verified=True)


def build_canonical_year_rows(holidays: Iterable[date], year: int) -> List[Dict[str, Any]]:
    """Generate exactly 365 or 366 deterministic rows for ``year``.

    Weekdays default to verified REGULAR sessions; weekends and official CM
    holidays are closed unless an exchange circular confirms a SPECIAL session.
    """
    year = int(year)
    holiday_dates = {day if isinstance(day, date) and not isinstance(day, datetime) else _parse_trading_date(day) for day in holidays}
    rows: List[Dict[str, Any]] = []
    day = date(year, 1, 1)
    while day <= date(year, 12, 31):
        if day in _CM_SPECIAL:
            rows.append(_special_session(day))
        elif day in holiday_dates or day.weekday() >= 5:
            rows.append({"session_date": day, "session_type": "HOLIDAY", "opens_at": None, "closes_at": None, "verified": True})
        else:
            rows.append({"session_date": day, "session_type": "REGULAR", "opens_at": REGULAR_OPEN, "closes_at": REGULAR_CLOSE, "verified": True})
        day += timedelta(days=1)
    if len(rows) not in (365, 366):
        raise NseCalendarSourceError(f"generated year {year} has {len(rows)} rows; expected 365 or 366")
    return rows


def _load_active_calendar_sessions(conn: Any) -> tuple[Optional[int], List[Dict[str, Any]]]:
    with conn.cursor() as cur:
        cur.execute("SELECT MAX(calendar_version) FROM public.exchange_calendar_source_documents WHERE exchange=%s AND segment=%s", (EXCHANGE, SEGMENT))
        version_row = cur.fetchone()
        version = int(version_row[0]) if version_row and version_row[0] is not None else None
        if version is None:
            return None, []
        cur.execute(
            """SELECT session_date, session_type, opens_at, closes_at, verified
                 FROM public.exchange_calendar_sessions
                WHERE exchange=%s AND segment=%s AND calendar_version=%s ORDER BY session_date""",
            (EXCHANGE, SEGMENT, version),
        )
        rows = [
            {
                "session_date": row[0],
                "session_type": str(row[1]),
                "opens_at": row[2].isoformat() if row[2] else None,
                "closes_at": row[3].isoformat() if row[3] else None,
                "verified": bool(row[4]),
            }
            for row in cur.fetchall()
        ]
    return version, rows


def merge_with_active_calendar(conn: Any, generated_rows: List[Dict[str, Any]], refreshed_years: Iterable[int]) -> List[Dict[str, Any]]:
    """Merge regenerated years with every session of the active version.

    Preserve verified SPECIAL sessions and historical rows, except for known
    holiday misclassifications confirmed by a CM circular.
    """
    _, active_rows = _load_active_calendar_sessions(conn)
    return _merge_rows(active_rows, generated_rows, refreshed_years)


def _merge_rows(active_rows, generated_rows, refreshed_years):
    refreshed = {int(year) for year in refreshed_years}
    merged: Dict[date, Dict[str, Any]] = {}

    for row in active_rows:
        session_date = row["session_date"]
        if isinstance(session_date, str):
            session_date = date.fromisoformat(session_date)
            row = {**row, "session_date": session_date}
        if session_date.year in refreshed:
            continue
        # The scheduled refresh never regenerates previous years. Correct only
        # an existing holiday, without adding dates outside the imported range.
        if session_date in _CM_SPECIAL and row["session_type"] == "HOLIDAY":
            row = _special_session(session_date)
        merged[session_date] = row

    for row in generated_rows:
        merged[row["session_date"]] = row

    for row in active_rows:
        session_date = row["session_date"]
        if isinstance(session_date, str):
            session_date = date.fromisoformat(session_date)
        if session_date.year in refreshed and row["verified"] and row["session_type"] == "SPECIAL":
            merged[session_date] = {**row, "session_date": session_date}

    return sorted(merged.values(), key=lambda row: row["session_date"])


def render_canonical_csv(rows: List[Dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["session_date", "session_type", "opens_at", "closes_at", "verified"])
    for row in sorted(rows, key=lambda item: item["session_date"]):
        session_date = row["session_date"]
        writer.writerow([
            session_date.isoformat() if isinstance(session_date, date) else str(session_date),
            row["session_type"],
            row.get("opens_at") or "",
            row.get("closes_at") or "",
            "true" if row.get("verified") else "false",
        ])
    return buffer.getvalue()


def _next_daily_attempt(now: datetime) -> datetime:
    ist = ZoneInfo("Asia/Kolkata")
    local = now.astimezone(ist)
    next_run = local.replace(hour=5, minute=45, second=0, microsecond=0)
    if local >= next_run:
        next_run += timedelta(days=1)
    return next_run.astimezone(timezone.utc)


def _record_refresh_failure(conn: Any, now: datetime, message: str, retry_at: Optional[datetime] = None) -> None:
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO public.exchange_calendar_refresh_state
                   (exchange, segment, last_attempt_at, last_failure_at, last_error, next_attempt_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, NOW())
               ON CONFLICT (exchange, segment) DO UPDATE SET
                   last_attempt_at = EXCLUDED.last_attempt_at,
                   last_failure_at = EXCLUDED.last_failure_at,
                   last_error = EXCLUDED.last_error,
                   next_attempt_at = EXCLUDED.next_attempt_at,
                   updated_at = NOW()""",
            (EXCHANGE, SEGMENT, now, now, message[:2000], retry_at or _next_daily_attempt(now)),
        )
    conn.commit()


def _record_refresh_success(
    conn: Any,
    now: datetime,
    *,
    observed_sha: str,
    active_version: Optional[int] = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    next_attempt: Optional[datetime] = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO public.exchange_calendar_refresh_state
                   (exchange, segment, last_attempt_at, last_success_at, last_failure_at, last_error,
                    observed_source_sha256, active_calendar_version, coverage_start, coverage_end, next_attempt_at, updated_at)
               VALUES (%s, %s, %s, %s, NULL, NULL, %s, %s, %s, %s, %s, NOW())
               ON CONFLICT (exchange, segment) DO UPDATE SET
                   last_attempt_at = EXCLUDED.last_attempt_at,
                   last_success_at = EXCLUDED.last_success_at,
                   last_failure_at = NULL,
                   last_error = NULL,
                   observed_source_sha256 = EXCLUDED.observed_source_sha256,
                   active_calendar_version = COALESCE(EXCLUDED.active_calendar_version, public.exchange_calendar_refresh_state.active_calendar_version),
                   coverage_start = COALESCE(EXCLUDED.coverage_start, public.exchange_calendar_refresh_state.coverage_start),
                   coverage_end = COALESCE(EXCLUDED.coverage_end, public.exchange_calendar_refresh_state.coverage_end),
                   next_attempt_at = EXCLUDED.next_attempt_at,
                   updated_at = NOW()""",
            (EXCHANGE, SEGMENT, now, now, observed_sha, active_version, coverage_start, coverage_end, next_attempt),
        )
    conn.commit()


def _plausible_year(holidays: List[date]) -> bool:
    # All the 2027 Q3 holidays fall on weekends. Some releases omit those.
    if _CM_2027.issubset(holidays):
        return True
    # The holiday master has no release-complete flag. Reject sparse or
    # truncated lists before expanding weekdays into verified open sessions.
    return (
        sum(day.weekday() < 5 for day in holidays) >= 10
        and len({(day.month - 1) // 3 for day in holidays}) == 4
    )


def synchronize_official_calendar(
    conn: Any, years: Iterable[int], client: Optional[NseCalendarSourceClient] = None,
    now: Optional[datetime] = None, *, scheduled: bool = False, retry_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Refresh verified years, preserving operator sessions and other years.

    Manual requests keep the all-years release barrier. A scheduled refresh
    can update this year while waiting for next year's full publication.
    """
    years = sorted({int(year) for year in years})
    if not years:
        raise ValueError("at least one calendar year is required")
    now = now or datetime.now(timezone.utc)
    client = client or NseCalendarSourceClient()
    require_exchange_calendar_schema(conn)
    _require_exchange_calendar_refresh_state_schema(conn)

    try:
        raw = client.fetch()
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        message = f"official NSE source fetch failed: {exc}"
        _record_refresh_failure(conn, now, message, retry_at)
        return {"status": "failure", "released": False, "changed": False, "error": message}

    official_sha = hashlib.sha256(raw).hexdigest()
    source_reference = NSE_HOLIDAY_API_URL
    today = now.astimezone(ZoneInfo("Asia/Kolkata")).date()
    current = today.year
    try:
        published = {year: parse_cm_holidays(payload, year) for year in years}
        # The NSE API may still serve only this year after the next circular
        # has been published. RSS rolls forward, so never use a partial past year.
        if (scheduled and 2027 in published and not _plausible_year(published[2027])
                and date(2026, 12, 22) <= today <= min(_CM_2027)):
            try:
                feed = client.fetch_zerodha()
                days = parse_zerodha_2027(feed)
                if any(day.weekday() < 5 and day not in days for day in published[2027]):
                    raise NseCalendarSourceError("NSE has an additional 2027 weekday closure")
            except (requests.RequestException, ValueError, OverflowError, NseCalendarSourceError, etree.XMLSyntaxError) as exc:
                # A rejected future supplement must not stop this year's NSE updates.
                logging.warning("2027 holiday supplement unavailable: %s", exc)
            else:
                published[2027] = days
                source_reference = f"{NSE_HOLIDAY_API_URL} + {ZERODHA_HOLIDAY_RSS} + {NSE_CM_2027_CIRCULAR}"
                official_sha = hashlib.sha256(raw + b"\0" + feed).hexdigest()
        if current in published and not published[current]:
            raise NseCalendarSourceError(f"missing current year {current} CM holidays")
        missing = [year for year, days in published.items() if not days]
        released_rows = {}
        if scheduled or not missing:
            for year, holidays in published.items():
                if not holidays:
                    continue
                if not _plausible_year(holidays):
                    if scheduled and year > current:
                        missing.append(year)
                        continue
                    raise NseCalendarSourceError(f"incomplete CM holiday list for {year}")
                released_rows[year] = build_canonical_year_rows(holidays, year)
    except Exception as exc:
        message = f"official NSE source parse failed: {exc}"
        _record_refresh_failure(conn, now, message, retry_at)
        return {"status": "failure", "released": False, "changed": False, "official_source_sha256": official_sha, "error": message}

    awaiting_release_years = sorted(missing)
    if not released_rows:
        _record_refresh_success(conn, now, observed_sha=official_sha, next_attempt=_next_daily_attempt(now))
        return {
            "status": "awaiting_release",
            "released": False,
            "changed": False,
            "awaiting_release_years": awaiting_release_years,
            "official_source_sha256": official_sha,
        }

    refreshed_years = sorted(released_rows)
    generated_rows = [row for year in refreshed_years for row in released_rows[year]]
    # Keep the comparison and merge on one active version, including any
    # concurrent operator override. Readers remain unblocked.
    with conn.cursor() as cur:
        cur.execute("LOCK TABLE public.exchange_calendar_source_documents IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    active_version, active_rows = _load_active_calendar_sessions(conn)
    for row in active_rows:
        day = row["session_date"]
        if (day.year in released_rows and row["session_type"] == "HOLIDAY"
                and day.weekday() < 5 and day not in published[day.year]):
            message = f"official NSE source would reopen {day.isoformat()}; review required"
            _record_refresh_failure(conn, now, message, retry_at)
            return {"status": "failure", "released": False, "changed": False, "official_source_sha256": official_sha, "error": message}

    merged_rows = _merge_rows(active_rows, generated_rows, refreshed_years)
    for row in merged_rows:
        day = row["session_date"]
        if day in _CM_SPECIAL and row == _special_session(day):
            source_reference += f" + https://nsearchives.nseindia.com/content/circulars/{_CM_SPECIAL[day][2]}.pdf"
    canonical_csv = render_canonical_csv(merged_rows)
    canonical_sha = sha256_text(canonical_csv)

    if render_canonical_csv(active_rows) == canonical_csv:
        _record_refresh_success(
            conn, now, observed_sha=official_sha, active_version=active_version,
            coverage_start=merged_rows[0]["session_date"], coverage_end=merged_rows[-1]["session_date"],
            next_attempt=_next_daily_attempt(now),
        )
        return {
            "status": "unchanged",
            "awaiting_release_years": awaiting_release_years,
            "calendar_version": active_version,
            "released": True,
            "changed": False,
            "refreshed_years": refreshed_years,
            "official_source_sha256": official_sha,
            "canonical_csv_sha256": canonical_sha,
            "session_count": len(merged_rows),
        }

    result = import_calendar_csv(
        conn,
        canonical_csv,
        exchange=EXCHANGE,
        segment=SEGMENT,
        source_reference=source_reference,
        official_source_document_sha256=official_sha,
        parser_version=CSV_SCHEMA_VERSION,
        actor=NSE_CALENDAR_ACTOR,
        reason=f"official NSE CM holiday sync for {', '.join(str(y) for y in refreshed_years)}",
        apply=True,
    )
    _record_refresh_success(
        conn,
        now,
        observed_sha=official_sha,
        active_version=int(result["calendar_version"]),
        coverage_start=merged_rows[0]["session_date"],
        coverage_end=merged_rows[-1]["session_date"],
        next_attempt=_next_daily_attempt(now),
    )
    return {
        "status": "success",
        "awaiting_release_years": awaiting_release_years,
        "released": True,
        "changed": True,
        "refreshed_years": refreshed_years,
        "calendar_version": int(result["calendar_version"]),
        "official_source_sha256": official_sha,
        "canonical_csv_sha256": canonical_sha,
        "session_count": len(merged_rows),
        "source_document_id": result.get("source_document_id"),
    }
