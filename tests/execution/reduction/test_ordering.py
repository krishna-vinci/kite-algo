import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.execution.reduction.models import BrokerPosition


def row(token, symbol, kind, name="", exchange="NFO", lot=1):
    return dict(instrument_token=token, tradingsymbol=symbol, exchange=exchange,
                instrument_type=kind, name=name, lot_size=lot)


@pytest.mark.asyncio
async def test_underlying_uses_kite_name_and_cash_symbol():
    from backend.execution.reduction.metadata import InstrumentMetadataResolver
    from backend.execution.reduction.ordering import phase_of

    kite = SimpleNamespace(instruments=lambda exchange: [value for value in (
        row(1, "ITC", "EQ", "ITC LTD", "NSE"), row(2, "ITC26DEC500CE", "CE", "ITC"),
        row(3, "NIFTY26DEC25000PE", "PE", "NIFTY"), row(4, "NIFTY26DECFUT", "FUT", "NIFTY"),
        row(5, "NIFTYNXT5026DEC50000CE", "CE", "NIFTYNXT50"),
    ) if value["exchange"] == exchange])
    resolver = InstrumentMetadataResolver(SimpleNamespace(health=lambda: {}))
    specs = [(1, "NSE", "ITC", 1), (2, "NFO", "ITC26DEC500CE", -1),
             (3, "NFO", "NIFTY26DEC25000PE", 1), (4, "NFO", "NIFTY26DECFUT", 1),
             (5, "NFO", "NIFTYNXT5026DEC50000CE", -1)]
    results = []
    for token, exchange, symbol, quantity in specs:
        position = BrokerPosition(exchange, symbol, token, "MIS", quantity, 0, 0)
        descriptor = await resolver.resolve(kite, token, exchange, symbol)
        results.append((descriptor.underlying_key, phase_of(position, descriptor)))
    assert results == [("ITC", 2), ("ITC", 1), ("NIFTY", 3), ("NIFTY", 2), ("NIFTYNXT50", 1)]


@pytest.mark.asyncio
async def test_retained_catalog_uses_single_flight_and_refreshes_each_day():
    from backend.execution.reduction.metadata import InstrumentMetadataResolver, MetadataMissing

    now = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)
    published = SimpleNamespace(broker_token=1, tradingsymbol="ITC-FUT", exchange="NFO",
                                instrument_type="FUT", name="ITC", lot_size=99, catalog_generation="old")
    catalog = SimpleNamespace(health=lambda: dict(generation="old", published_at=now, accepted_exchanges=[]),
                              resolve_broker_token=lambda _: published)
    kite = SimpleNamespace(instruments=Mock(return_value=[row(1, "ITC-FUT", "FUT", "ITC", lot=7),
                                                         row(2, "BAD", "PE", lot=2)]))
    resolver = InstrumentMetadataResolver(catalog, clock=lambda: now)
    results = await asyncio.gather(*(resolver.resolve(kite, 1, "NFO", "ITC-FUT") for _ in range(8)))
    assert {value.lot_size for value in results} == {7}
    assert kite.instruments.call_count == 1
    with pytest.raises(MetadataMissing):
        await resolver.resolve(kite, 2, "NFO", "BAD")
    now += timedelta(days=1)
    kite.instruments.side_effect = OSError("unavailable")
    assert (await resolver.resolve(kite, 1, "NFO", "ITC-FUT")).lot_size == 99
    with pytest.raises(MetadataMissing):
        await resolver.resolve(kite, 1, "NFO", "WRONG")
    assert kite.instruments.call_count == 2


@pytest.mark.asyncio
async def test_accepted_current_catalog_avoids_fetch_but_missing_token_uses_kite():
    from backend.execution.reduction.metadata import InstrumentMetadataResolver

    now = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)
    published = SimpleNamespace(broker_token=1, tradingsymbol="ITC-FUT", exchange="NFO",
                                instrument_type="FUT", name="ITC", lot_size=99, catalog_generation="new")
    catalog = SimpleNamespace(health=lambda: dict(generation="new", published_at=now, accepted_exchanges=["NFO"]),
                              resolve_broker_token=lambda token: published if token == 1 else None)
    kite = SimpleNamespace(instruments=Mock(return_value=[row(2, "ITC-CE", "CE", "ITC", lot=5)]))
    resolver = InstrumentMetadataResolver(catalog, clock=lambda: now)
    assert (await resolver.resolve(kite, 1, "NFO", "ITC-FUT")).lot_size == 99
    kite.instruments.assert_not_called()
    assert (await resolver.resolve(kite, 2, "NFO", "ITC-CE")).lot_size == 5
