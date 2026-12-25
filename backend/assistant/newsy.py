import asyncio
import json
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

MAX_FILE = 16384
MAX_BYTES = 2 * 1024 * 1024
MARKET_CATEGORY = "Markets & Economy"
TIME = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)$")
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PRIVATE = re.compile(
    r"^(?:10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)$"
)
ALIASES = {
    "INFY": ("Infosys",),
    "TCS": ("Tata Consultancy Services",),
    "RELIANCE": ("Reliance Industries", "Reliance", "RIL"),
    "HDFCBANK": ("HDFC Bank",),
    "ICICIBANK": ("ICICI Bank",),
    "SBIN": ("State Bank of India", "SBI"),
    "AXISBANK": ("Axis Bank",),
    "KOTAKBANK": ("Kotak Mahindra Bank", "Kotak Bank"),
    "BHARTIARTL": ("Bharti Airtel", "Airtel"),
    "ITC": ("ITC",),
    "LT": ("Larsen & Toubro", "Larsen and Toubro", "L&T"),
    "HINDUNILVR": ("Hindustan Unilever", "HUL"),
    "MARUTI": ("Maruti Suzuki",),
    "TATAMOTORS": ("Tata Motors",),
    "TATASTEEL": ("Tata Steel",),
    "SUNPHARMA": ("Sun Pharma",),
    "WIPRO": ("Wipro",),
    "TECHM": ("Tech Mahindra",),
}


def _config():
    path = os.environ.get("KITE_ASSISTANT_NEWSY_FILE")
    if not path or not os.path.isfile(path) or os.stat(path).st_size > MAX_FILE:
        raise ValueError("Newsy unavailable")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if (
        not isinstance(cfg, dict)
        or not isinstance(cfg.get("url"), str)
        or not isinstance(cfg.get("http_headers"), dict)
    ):
        raise ValueError("Newsy unavailable")
    p = urlsplit(cfg["url"])
    host = p.hostname or ""
    try:
        port = p.port
    except ValueError:
        raise ValueError("Newsy unavailable") from None
    if (
        p.scheme not in ("http", "https")
        or p.username is not None
        or p.password is not None
        or port != 8766
        or p.path != "/mcp"
        or p.query
        or p.fragment
        or not host
        or (p.scheme == "http" and not PRIVATE.fullmatch(host))
    ):
        raise ValueError("Newsy unavailable")
    auth = next(
        (
            v
            for k, v in cfg["http_headers"].items()
            if isinstance(k, str) and k.lower() == "authorization"
        ),
        None,
    )
    if not isinstance(auth, str) or not re.fullmatch(
        r"Bearer nsy_\S+", auth, re.IGNORECASE
    ):
        raise ValueError("Newsy unavailable")
    origin = f"{p.scheme}://{('[' + host + ']') if ':' in host else host}:8765"
    return origin, auth[7:]


async def _get(origin, token, now, query, *, category=None):
    params = {
        "include_content": "false",
        "limit": "30",
        "since": (now - timedelta(days=1)).isoformat().replace("+00:00", "Z"),
    }
    if query:
        params["q"] = query
    if category:
        params["category"] = category
    async with httpx.AsyncClient(
        timeout=8.0, follow_redirects=False, trust_env=False
    ) as client:
        async with client.stream(
            "GET",
            origin + "/api/external/articles",
            params=params,
            headers={"Authorization": "Bearer " + token},
        ) as response:
            if response.status_code != 200:
                raise ValueError("Newsy unavailable")
            payload = bytearray()
            async for chunk in response.aiter_bytes():
                if len(payload) + len(chunk) > MAX_BYTES:
                    raise ValueError("Newsy unavailable")
                payload.extend(chunk)
    data = json.loads(payload)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("Newsy unavailable")
    return data["items"]


def _matcher(symbol):
    if not isinstance(symbol, str):
        return None
    s = symbol.strip().upper()
    for prefix in ("NSE:", "BSE:"):
        if s.startswith(prefix):
            s = s[4:]
    for suffix in (".NS", ".BO"):
        if s.endswith(suffix):
            s = s[:-3]
    if not s:
        return None
    words = sorted({s, *ALIASES.get(s, ())}, key=len, reverse=True)
    return re.compile(
        r"(?<!\w)(?:%s)(?!\w)" % "|".join(re.escape(w) for w in words), re.IGNORECASE
    )


def _clean(raw, now):
    if not isinstance(raw, dict):
        return None
    rid, title, link, at = (
        raw.get("id"),
        raw.get("title"),
        raw.get("link"),
        raw.get("published_at"),
    )
    if isinstance(rid, bool) or not isinstance(rid, (str, int)):
        return None
    sid = str(rid)
    if (
        not ID.fullmatch(sid)
        or not isinstance(title, str)
        or not title.strip()
        or len(title) > 240
    ):
        return None
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in title):
        return None
    if (
        not isinstance(link, str)
        or len(link) > 2048
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in link)
    ):
        return None
    try:
        u = urlsplit(link)
        _ = u.port
    except ValueError:
        return None
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or u.username is not None
        or u.password is not None
    ):
        return None
    if not isinstance(at, str) or not TIME.fullmatch(at):
        return None
    try:
        dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or not (now - timedelta(days=1) <= dt <= now):
        return None
    return {
        "id": sid,
        "title": title.strip(),
        "url": link,
        "published_at": at,
        "_at": dt,
    }


async def fetch_news(symbol: str) -> list[dict]:
    pattern = _matcher(symbol)
    if pattern is None:
        return []
    try:
        origin, token = await asyncio.to_thread(_config)
        now = datetime.now(timezone.utc)
        async with asyncio.timeout(9):
            raw_items = await _get(
                origin, token, now, ALIASES.get(symbol, (symbol,))[0]
            )
    except Exception:
        raise ValueError("Newsy unavailable") from None
    seen_ids, seen_titles, rows = set(), set(), []
    for raw in raw_items[:30]:
        item = _clean(raw, now)
        if not item:
            continue
        title_key = " ".join(item["title"].casefold().split())
        if item["id"] in seen_ids or title_key in seen_titles:
            continue
        seen_ids.add(item["id"])
        seen_titles.add(title_key)
        if pattern.search(item["title"]):
            rows.append(item)
    rows.sort(key=lambda x: x["_at"], reverse=True)
    return [{k: v for k, v in item.items() if k != "_at"} for item in rows[:8]]


async def member_headlines(symbols, now, *, with_symbols=False):
    """Match locally. Never send the requested holdings or constituents to Newsy."""
    origin, token = await asyncio.to_thread(_config)
    raw = await _get(origin, token, now, "", category=MARKET_CATEGORY)
    if not raw:  # Self-hosters without the category still get their normal sample.
        raw = await _get(origin, token, now, "")
    patterns = {symbol: _matcher(symbol) for symbol in symbols}
    rows = [row for item in raw[:30] if (row := _clean(item, now))]
    matches, seen = [], set()
    for row in sorted(rows, key=lambda r: r["_at"], reverse=True):
        names = [s for s, p in patterns.items() if p and p.search(row["title"])]
        if not names:
            continue
        keys = {("id", row["id"]), ("title", " ".join(row["title"].casefold().split()))}
        if with_symbols:
            row["symbols"] = names
            keys.add(("link", row["url"].split("#", 1)[0]))
        if seen.isdisjoint(keys):
            seen.update(keys)
            row.pop("_at")
            matches.append(row)
    return matches[:8]
