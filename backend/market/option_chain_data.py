"""Chain enrichment, OI profile and IV smile for the options page.

Quotes come only from the shared ``QuoteBatcher`` (through ``deps.kite.quote``), so the chain
view adds no Kite request rate of its own. Quotes are fetched for a window of strikes around
ATM only (default +-15, max 40), at most 2 * (2 * 40 + 1) = 162 keys per underlying.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Any

from backend.market.candles import IST
from backend.market.deps import MarketDeps
from backend.market.envelope import MarketSourceUnavailable
from backend.market.sources.kite_source import parse_option_quote
from backend.market.options_snapshot import (
    CLOSED_WARNING,
    UNDERLYING_INDEX,
    baseline_name,
    baseline_ttl_seconds,
)
from backend.options.market.analytics import compute_bounded_max_pain, compute_put_call_ratio

logger = logging.getLogger(__name__)

DEFAULT_WINDOW = 15
MAX_WINDOW = 40
#: Quotes are re-fetched at the batch interval while open; last traded prices are kept 10 min.
OPEN_QUOTE_TTL = 3
CLOSED_QUOTE_TTL = 600
SESSION_START_TIMEOUT = 2.0
OI_BASIS = "since_first_seen_today"

NEW_FIELDS = (
    "oi_change", "volume", "prev_close", "change", "change_pct", "bid", "ask", "bid_qty", "ask_qty",
)


def _num(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


parse_quote = parse_option_quote


def window_rows(rows: list[dict[str, Any]], atm: float | None, window: int) -> list[dict[str, Any]]:
    """Rows within ``window`` strikes either side of ATM (all rows if ATM is unknown and few)."""
    strikes = sorted(r["strike"] for r in rows if r.get("strike") is not None)
    if not strikes:
        return []
    ref = atm if atm is not None else strikes[len(strikes) // 2]
    center = min(range(len(strikes)), key=lambda i: abs(strikes[i] - float(ref)))
    keep = set(strikes[max(0, center - window): center + window + 1])
    return [r for r in rows if r.get("strike") in keep]


def clamp_window(window: int | None) -> int:
    return max(1, min(int(window or DEFAULT_WINDOW), MAX_WINDOW))


async def _spot_and_atm(deps: MarketDeps, underlying: str, chain: dict[str, Any]) -> None:
    """Fill ``spot_ltp`` / ``atm_strike`` from the index quote when the session has none."""
    if chain.get("spot_ltp") is None:
        from backend.market import indices

        try:
            rows = (await indices.get_indices(deps, [UNDERLYING_INDEX[underlying]])).data
            if rows:
                chain["spot_ltp"] = rows[0]["ltp"]
        except Exception:  # noqa: BLE001 - spot is a nicety here
            logger.debug("index spot unavailable for %s", underlying, exc_info=True)
    if chain.get("atm_strike") is None and chain.get("spot_ltp") is not None:
        strikes = [r["strike"] for r in chain.get("chain") or [] if r.get("strike") is not None]
        if strikes:
            chain["atm_strike"] = min(strikes, key=lambda s: abs(s - float(chain["spot_ltp"])))


async def enrich_chain(
    deps: MarketDeps, underlying: str, chain: dict[str, Any], window: int | None = None
) -> dict[str, Any]:
    """Add OI change, volume, change %, bid/ask to each leg; never raises.

    Adds ``warnings`` (list) and ``stale`` (bool) to the chain. On any quote failure the new
    leg fields stay ``None`` and a warning explains why.
    """
    window = clamp_window(window)
    warnings: list[str] = []
    rows = chain.get("chain") or []
    for row in rows:
        for leg_key in ("ce", "pe"):
            if row.get(leg_key) is not None:
                row[leg_key].update({name: None for name in NEW_FIELDS})
    chain.update(warnings=warnings, stale=False, oi_change_basis=OI_BASIS, window=window)
    try:
        await _spot_and_atm(deps, underlying, chain)
        market_open = await deps.is_market_open()
        ttl = OPEN_QUOTE_TTL if market_open else CLOSED_QUOTE_TTL
        from backend.broker_api.instruments.instruments_repository import options_exchange_for

        exchange = options_exchange_for(underlying)
        quotes: dict[str, dict[str, Any]] = {}
        result_warnings: list[str] = []
        stale = False
        if not any(r.get("ce") or r.get("pe") for r in rows):
            # The option session has no rows (market closed): rebuild the window from the catalog.
            if chain.get("spot_ltp") is None or not chain.get("expiry"):
                raise MarketSourceUnavailable("kite", "no spot or expiry to build the strike window")

            async def fetch_catalog() -> dict[str, Any]:
                return await deps.kite.option_quotes(
                    underlying, date.fromisoformat(chain["expiry"]), float(chain["spot_ltp"]), window
                )

            cached = await deps.cache.get_or_fetch(
                f"chainq:cat:{underlying}:{chain['expiry']}:{window}", ttl, fetch_catalog, source="kite"
            )
            rows = []
            for row in cached.data["chain"]:
                built = {"strike": row["strike"]}
                for kind in ("ce", "pe"):
                    leg = row.get(kind)
                    built[kind] = blank_leg(leg["tsym"]) if leg else None
                    if leg:
                        quotes[leg["tsym"]] = leg
                rows.append(built)
            chain.update(chain=rows, strikes=[r["strike"] for r in rows], atm_strike=cached.data["atm_strike"])
            chosen = rows
            result_warnings, stale = list(cached.warnings), cached.stale
            warnings.append("option session has no chain; strikes and prices come from the instrument catalog")
        else:
            chosen = window_rows(rows, chain.get("atm_strike"), window)
            tsyms = sorted(
                {leg["tsym"] for r in chosen for leg in (r.get("ce"), r.get("pe")) if leg and leg.get("tsym")}
            )
            if not tsyms:
                warnings.append("no option symbols in the chain window; live quotes skipped")
                return chain

            async def fetch() -> dict[str, dict[str, Any]]:
                raw = await deps.kite.quote([f"{exchange}:{t}" for t in tsyms])
                return {t: parse_quote(raw[f"{exchange}:{t}"]) for t in tsyms if f"{exchange}:{t}" in raw}

            result = await deps.cache.get_or_fetch(
                f"chainq:{underlying}:{chain.get('expiry')}:{window}", ttl, fetch, source="kite"
            )
            quotes, result_warnings, stale = result.data, list(result.warnings), result.stale
        now = datetime.now(IST)
        current = {
            baseline_name(r["strike"], kind): quotes[leg["tsym"]]["oi"]
            for r in chosen
            for kind, leg in (("CE", r.get("ce")), ("PE", r.get("pe")))
            if leg and leg.get("tsym") in quotes and quotes[leg["tsym"]]["oi"] is not None
        }
        baseline, existed = await deps.cache.merge_baseline(
            f"oibase:{underlying}:{chain.get('expiry')}:{now.date().isoformat()}", current, baseline_ttl_seconds(now)
        )
        for r in chosen:
            for kind, leg in (("CE", r.get("ce")), ("PE", r.get("pe"))):
                quote = quotes.get(leg["tsym"]) if leg and leg.get("tsym") else None
                if quote is None:
                    continue
                _apply(leg, quote, baseline.get(baseline_name(r["strike"], kind)))
        if not existed:
            warnings.append("first open-interest sample of the day: oi_change is 0 until open interest moves")
        warnings.extend(result_warnings)
        chain["stale"] = bool(stale or not market_open)
        if not market_open:
            warnings.append(CLOSED_WARNING)
    except Exception as exc:  # noqa: BLE001 - the chain itself must still be served
        logger.warning("option chain quotes unavailable for %s: %s", underlying, exc)
        warnings.append(f"live option quotes unavailable ({exc}); volume, change and bid/ask are null")
    return chain


def blank_leg(tsym: str) -> dict[str, Any]:
    """Contract view with the chain's usual keys, all empty, for strikes built from the catalog."""
    leg: dict[str, Any] = {
        "token": None, "tsym": tsym, "lot_size": None, "ltp": None, "iv": None, "iv_source": None,
        "stale_age_sec": None, "oi": None, "delta": None, "gamma": None, "theta": None, "vega": None,
        "rho": None, "updated_at": None,
    }
    leg.update({name: None for name in NEW_FIELDS})
    return leg


def _apply(leg: dict[str, Any], quote: dict[str, Any], base_oi: float | None) -> None:
    if leg.get("ltp") is None:
        leg["ltp"] = quote["ltp"]
    if leg.get("oi") is None:
        leg["oi"] = quote["oi"]
    ltp = leg.get("ltp")
    prev = quote["prev_close"]
    leg["prev_close"] = prev
    if ltp is not None and prev:
        leg["change"] = ltp - prev
        leg["change_pct"] = (ltp - prev) / prev * 100.0
    leg["volume"] = quote["volume"]
    for name in ("bid", "ask", "bid_qty", "ask_qty"):
        leg[name] = quote[name]
    if quote["oi"] is not None and base_oi is not None:
        leg["oi_change"] = quote["oi"] - base_oi


# -- OI profile ---------------------------------------------------------------------------


def _sum(values: list[float | None]) -> float:
    return float(sum(v for v in values if v is not None))


def compute_oi_profile(rows: list[dict[str, Any]], spot: float | None) -> dict[str, Any]:
    """Per-strike OI and OI change, walls, max pain and PCRs from (enriched) chain rows."""
    strikes = []
    for row in sorted((r for r in rows if r.get("strike") is not None), key=lambda r: r["strike"]):
        ce, pe = row.get("ce") or {}, row.get("pe") or {}
        strikes.append(
            {
                "strike": float(row["strike"]),
                "ce_oi": _num(ce.get("oi")),
                "pe_oi": _num(pe.get("oi")),
                "ce_oi_change": _num(ce.get("oi_change")),
                "pe_oi_change": _num(pe.get("oi_change")),
            }
        )
    call_wall = put_wall = None
    if spot is not None:
        above = [s for s in strikes if s["strike"] > spot and s["ce_oi"]]
        below = [s for s in strikes if s["strike"] < spot and s["pe_oi"]]
        call_wall = max(above, key=lambda s: s["ce_oi"])["strike"] if above else None
        put_wall = max(below, key=lambda s: s["pe_oi"])["strike"] if below else None
    ce_change, pe_change = _sum([s["ce_oi_change"] for s in strikes]), _sum([s["pe_oi_change"] for s in strikes])
    return {
        "spot": spot,
        "strikes": strikes,
        "max_pain": compute_bounded_max_pain(
            [{"strike": s["strike"], "ce": {"oi": s["ce_oi"]}, "pe": {"oi": s["pe_oi"]}} for s in strikes]
        ),
        "call_wall": call_wall,
        "put_wall": put_wall,
        "pcr_oi": compute_put_call_ratio(
            [{"ce": {"oi": s["ce_oi"]}, "pe": {"oi": s["pe_oi"]}} for s in strikes]
        ),
        "pcr_oi_change": round(pe_change / ce_change, 2) if ce_change else None,
        "oi_change_basis": OI_BASIS,
    }


async def build_oi_profile(
    deps: MarketDeps, underlying: str, chain: dict[str, Any], window: int | None
) -> dict[str, Any]:
    chain = await enrich_chain(deps, underlying, chain, window)
    rows = window_rows(chain.get("chain") or [], chain.get("atm_strike"), chain["window"])
    profile = compute_oi_profile(rows, chain.get("spot_ltp"))
    profile.update(
        underlying=chain.get("underlying"),
        expiry=chain.get("expiry"),
        atm_strike=chain.get("atm_strike"),
        window=chain["window"],
        updated_at=chain.get("updated_at"),
        stale=chain["stale"],
        warnings=chain["warnings"],
    )
    return profile


# -- IV smile -----------------------------------------------------------------------------


def smile_for_chain(chain: dict[str, Any]) -> dict[str, Any]:
    """Per-strike IVs (null when the IV is the expiry fallback) plus ATM strike/IV."""
    points, atm_ivs = [], []
    atm = chain.get("atm_strike")
    for row in chain.get("chain") or []:
        if row.get("strike") is None:
            continue
        ivs = {}
        for kind in ("ce", "pe"):
            leg = row.get(kind) or {}
            iv = _num(leg.get("iv"))
            real = iv is not None and leg.get("iv_source") != "expiry_fallback"
            ivs[kind] = iv if real else None
            if atm is not None and row["strike"] == atm and iv is not None:
                atm_ivs.append(iv)
        points.append({"strike": float(row["strike"]), "ce_iv": ivs["ce"], "pe_iv": ivs["pe"]})
    return {
        "expiry": chain.get("expiry"),
        "atm_strike": atm,
        "atm_iv": sum(atm_ivs) / len(atm_ivs) if atm_ivs else None,
        "strikes": points,
    }


async def build_iv_smile(
    service: Any, manager: Any, underlying: str, expiries: list[str] | None, today: date | None = None
) -> dict[str, Any]:
    from backend.options.api.market_router import ensure_option_session

    today = today or datetime.now(IST).date()
    warnings: list[str] = []
    if not expiries:
        listed = [e for e in service.list_expiries(underlying)["expiries"] if str(e) >= today.isoformat()]
        expiries = [str(e) for e in listed[:2]]
    out = []
    for expiry in expiries[:2]:
        try:
            chain = service.get_chain(underlying, expiry)
            if not any((r.get("ce") or {}).get("iv") is not None or (r.get("pe") or {}).get("iv") is not None
                       for r in chain.get("chain") or []):
                # The session may not carry this expiry yet: start it, but never wait over 2 s.
                try:
                    await asyncio.wait_for(ensure_option_session(manager, underlying), SESSION_START_TIMEOUT)
                except asyncio.TimeoutError:
                    warnings.append(f"{expiry}: option session start timed out")
                chain = service.get_chain(underlying, expiry)
            smile = smile_for_chain(chain)
        except Exception as exc:  # noqa: BLE001 - one expiry unavailable must not sink the other
            warnings.append(f"{expiry}: unavailable ({getattr(exc, 'detail', exc)})")
            out.append({"expiry": expiry, "available": False, "atm_strike": None, "atm_iv": None, "strikes": []})
            continue
        smile["available"] = any(p["ce_iv"] is not None or p["pe_iv"] is not None for p in smile["strikes"])
        if not smile["available"]:
            warnings.append(f"{expiry}: no live implied volatility (market closed or no session)")
        out.append(smile)
    return {"underlying": underlying, "expiries": out, "iv_unit": "decimal (0.14 = 14%)", "warnings": warnings}
