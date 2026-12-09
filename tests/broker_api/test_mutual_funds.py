from types import SimpleNamespace


def test_shared_copy_survives_a_kite_failure_and_never_calls_unknown_empty(monkeypatch):
    from backend.broker_api.mutual_funds import snapshot

    moment, calls = [0.0], []
    monkeypatch.setattr(snapshot.clock, "monotonic", lambda: moment[0])

    def holdings():
        calls.append(1)
        return [{"tradingsymbol": "INF1", "quantity": 2, "average_price": 10, "last_price": 12}]

    def down():
        raise RuntimeError("down")

    good = SimpleNamespace(mf_holdings=holdings, mf_sips=list, mf_orders=list)
    bad = SimpleNamespace(mf_holdings=down)
    cache = snapshot.MutualFundCache()
    assert cache.read(bad, "kite:A")["available"] is False
    moment[0] = 61
    assert cache.read(good, "A")["holdings"][0]["pnl"] == 4
    cache.read(good, "kite:A")
    assert len(calls) == 1
    moment[0] = 400
    old = cache.read(bad, "A")
    assert (old["available"], old["stale"], len(old["holdings"])) == (True, True, 1)
