"""Straddle, PCR, max pain and OI build-up from the live option chain session.

The chain, PCR and max-pain maths stay in ``backend.options`` (``OptionsMarketService`` and
``backend.options.market.analytics``); this module only reads them and shapes the snapshot.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import HTTPException

from backend.market.candles import IST
from backend.market.cache import Fetched
from backend.market.deps import MarketDeps
from backend.market.market_hours import live_ttl
from backend.market.envelope import MarketInputError, MarketResult, MarketSourceUnavailable
from backend.options.market.analytics import compute_bounded_max_pain, compute_put_call_ratio

TTL_SECONDS = 5
UNDERLYINGS = ("NIFTY", "BANKNIFTY")
TOP_N = 5


def _oi(leg: dict[str, Any] | None) -> float | None:
    if not leg or leg.get("oi") is None:
        return None
    return float(leg["oi"])


#: Index whose quote gives the spot when the option session has no prices.
UNDERLYING_INDEX = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}
FALLBACK_WINDOW = 15
CLOSED_WARNING = "Market closed: last traded prices"


def has_prices(rows: list[dict[str, Any]]) -> bool:
    return any(
        (row.get(leg) or {}).get("ltp") is not None for row in rows for leg in ("ce", "pe")
    )


async def closed_market_chain(deps: MarketDeps, underlying: str, chain: dict[str, Any]) -> dict[str, Any]:
    """Chain view rebuilt from one batched Kite quote of the strikes around ATM."""
    from backend.market import indices

    index = await indices.get_indices(deps, [UNDERLYING_INDEX[underlying]])
    spot = index.data[0]["ltp"] if index.data else None
    if spot is None:
        raise MarketSourceUnavailable("kite", f"no index quote for {underlying}")
    quoted = await deps.kite.option_quotes(
        underlying, date.fromisoformat(chain["expiry"]), float(spot), FALLBACK_WINDOW
    )
    return {**chain, "spot_ltp": spot, "atm_strike": quoted["atm_strike"], "chain": quoted["chain"]}


def baseline_ttl_seconds(now: datetime) -> int:
    """Seconds until the per-day OI baseline may expire (next IST midnight plus an hour)."""
    midnight = datetime.combine(now.date() + timedelta(days=1), time.min, IST)
    return int((midnight - now).total_seconds()) + 3600


def baseline_name(strike: float, option_type: str) -> str:
    return f"{float(strike):g}|{option_type}"


def current_oi(rows: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in rows:
        if row.get("strike") is None:
            continue
        for leg_key, option_type in (("ce", "CE"), ("pe", "PE")):
            oi = _oi(row.get(leg_key))
            if oi is not None:
                out[baseline_name(row["strike"], option_type)] = oi
    return out


def top_oi(
    rows: list[dict[str, Any]], leg_key: str, option_type: str, baseline: dict[str, float]
) -> list[dict[str, Any]]:
    entries = []
    for row in rows:
        oi = _oi(row.get(leg_key))
        if row.get("strike") is not None and oi:
            base = baseline.get(baseline_name(row["strike"], option_type))
            entries.append(
                {
                    "strike": float(row["strike"]),
                    "type": option_type,
                    "oi": oi,
                    "oi_change": oi - base if base is not None else None,
                }
            )
    entries.sort(key=lambda e: -e["oi"])
    return entries[:TOP_N]


def build_snapshot(
    chain: dict[str, Any], today: date, baseline: dict[str, float], baseline_existed: bool
) -> tuple[dict[str, Any], list[str]]:
    rows = chain.get("chain") or []
    spot = chain.get("spot_ltp")
    warnings: list[str] = []
    strikes = [float(r["strike"]) for r in rows if r.get("strike") is not None]
    atm = chain.get("atm_strike")
    if atm is None and strikes and spot is not None:
        atm = min(strikes, key=lambda s: abs(s - float(spot)))
    atm_row = next((r for r in rows if atm is not None and r.get("strike") == float(atm)), None)
    ce_ltp = ((atm_row or {}).get("ce") or {}).get("ltp")
    pe_ltp = ((atm_row or {}).get("pe") or {}).get("ltp")
    straddle = float(ce_ltp) + float(pe_ltp) if ce_ltp is not None and pe_ltp is not None else None
    if straddle is None:
        warnings.append("ATM option prices unavailable; straddle not computed")
    expiry = chain["expiry"]
    data = {
        "underlying": chain.get("underlying"),
        "expiry": expiry,
        "days_to_expiry": max((date.fromisoformat(expiry) - today).days, 0),
        "spot": spot,
        "atm_strike": atm,
        "straddle": straddle,
        "expected_move_pct": (straddle / float(spot) * 100.0) if straddle is not None and spot else None,
        "pcr": compute_put_call_ratio(rows),
        "max_pain": compute_bounded_max_pain(rows),
        "oi_buildup": top_oi(rows, "ce", "CE", baseline) + top_oi(rows, "pe", "PE", baseline),
        "oi_change_basis": "since_first_seen_today",
    }
    if not baseline_existed:
        warnings.append("first open-interest sample of the day: oi_change is 0 until open interest moves")
    return data, warnings


async def get_options_snapshot(
    deps: MarketDeps, request: Any, underlying: str, expiry: str | None = None
) -> MarketResult:
    underlying = str(underlying or "").strip().upper()
    if underlying not in UNDERLYINGS:
        raise MarketInputError(f"underlying must be one of {', '.join(UNDERLYINGS)}")
    if expiry:
        try:
            date.fromisoformat(expiry)
        except ValueError as exc:
            raise MarketInputError("expiry must be YYYY-MM-DD") from exc

    async def fetch() -> Fetched:
        from backend.options.market.service import OptionsMarketService

        manager = await deps.options_manager(request, underlying)
        service = OptionsMarketService(manager)
        try:
            chain = service.get_chain(underlying, expiry)
        except HTTPException as exc:
            if exc.status_code == 422:
                raise MarketInputError("invalid expiry for this underlying") from exc
            raise MarketSourceUnavailable("kite", "option chain unavailable") from exc
        now = datetime.now(IST)
        closed = not has_prices(chain.get("chain") or [])
        if closed:
            chain = await closed_market_chain(deps, underlying, chain)
        baseline, existed = await deps.cache.merge_baseline(
            f"oibase:{underlying}:{chain['expiry']}:{now.date().isoformat()}",
            current_oi(chain.get("chain") or []),
            baseline_ttl_seconds(now),
        )
        data, warnings = build_snapshot(chain, now.date(), baseline, existed)
        if closed:
            warnings.append(CLOSED_WARNING)
        return Fetched(data, warnings)

    result = await deps.cache.get_or_fetch(
        f"options:{underlying}:{expiry or 'nearest'}", await live_ttl(deps, TTL_SECONDS), fetch, source="kite"
    )
    return MarketResult(result.data, "derived", result.as_of, result.stale, result.warnings)
