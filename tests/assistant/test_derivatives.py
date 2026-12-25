from datetime import timedelta
import json

import pytest
from backend.assistant.derivatives import Selection, report
from tests.assistant.test_observations import NOW


def snapshot(t=NOW, atm=25000, total=100):
    expiry = (t.date() + timedelta(days=1)).isoformat()
    legs = []
    for strike in range(24900, 25151, 50):
        for side in ["CE", "PE"]:
            symbol = f"NIFTY{expiry}{strike}{side}"
            legs.append(
                dict(
                    symbol=symbol,
                    identity=symbol,
                    strike=strike,
                    side=side,
                    expiry=expiry,
                    ltp=total / 2 if strike == 25000 else 90,
                    iv=0.17 - (strike - 25000) / 10000,
                    iv_source="per_strike",
                    theta=-2.5,
                    oi=120,
                    oi_first_seen=100,
                    book={"bid": 45, "ask": 46},
                    updated_at=t.isoformat(),
                )
            )
    return (t, t, dict(status="ok", spot=atm + 1, atm=atm, expiry=expiry, legs=legs))


def test_fixed_pair_and_comparables_do_not_roll():
    data = [
        snapshot(NOW - timedelta(minutes=10)),
        snapshot(NOW - timedelta(minutes=5), total=110),
        snapshot(atm=25050, total=90),
    ]
    previous = [
        snapshot(NOW - timedelta(days=7)),
        snapshot(NOW - timedelta(days=14, minutes=5)),
    ]
    r = report(
        data, previous, Selection(expiry="2026-12-22", strike=25000, stop=25070), NOW
    )
    m = r["metrics"]
    assert (
        m["premium"] == 90
        and m["premium_change"] == -10
        and m["adverse_excursion"] == 10
    )
    assert m["range"] == 50 and m["comparables"] == 1
    assert m["oi_change"] == 40 and m["theta"] == -5 and m["spread"] == 2
    assert m["skew"] == pytest.approx(1)
    assert "25,070" in json.dumps(r["card"])
    assert report(data, [], Selection(), NOW)["metrics"]["premium"] == 180


def test_missing_leg_and_stale_greeks():
    s = snapshot()
    for leg in s[2]["legs"]:
        leg.update(iv_source="expiry_fallback", theta=None, oi=None)
    r = report([s], [], Selection(), NOW + timedelta(hours=2))
    assert (
        r["metrics"]["skew"]
        is r["metrics"]["theta"]
        is r["metrics"]["oi_change"]
        is None
    )
    assert "stale" in str(r["card"]["warnings"]).lower()
    s[2]["legs"] = [leg for leg in s[2]["legs"] if leg["side"] == "CE"]
    assert report([s], [], Selection(), NOW)["metrics"]["premium"] is None
    with pytest.raises(ValueError):
        Selection(strike=25000)


def test_atm_window_distinguishes_missing_oi_zero_and_fallback_iv():
    sample = snapshot()
    legs = sample[2]["legs"]
    legs[0].update(oi=0, iv_source="expiry_fallback")
    legs[1].update(oi=-1, iv=float("inf"))
    legs[2].update(oi=None, in_window=False)
    legs[3].update(oi="unknown", source="pinned_tick")
    result = report([sample], [], Selection(), NOW)
    coverage = next(r for r in result["card"]["rows"] if r["label"].startswith("ATM window"))
    assert coverage["value"] == "10 quoted · 8 with per-strike IV · 9 with OI"
    assert result["metrics"]["oi_change"] == 40
