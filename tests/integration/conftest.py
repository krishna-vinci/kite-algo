"""Shared setup for the integration suites."""

import pytest


@pytest.fixture(autouse=True)
def open_live_entry_gate(monkeypatch):
    """These suites drive live entries without Redis, a broker probe or ticks.

    The readiness gate itself is covered in tests/platform and tests/strategies.
    """
    from backend.platform import trading_readiness

    async def entry_gate():
        return True, {"failing": [], "checks": {}}

    monkeypatch.setattr(trading_readiness, "entry_gate", entry_gate)
    monkeypatch.setattr(trading_readiness, "entry_gate_cached", lambda: (True, {"failing": [], "checks": {}}))
